"""Read bounded local inputs or explicitly scoped public HTTPS resources. Never run repository code."""
from base64 import b64encode
from html.parser import HTMLParser
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import socket
from time import monotonic
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from voice_agent.domain.knowledge.models import SourceRejected, digest
from voice_agent.infrastructure.chat_files import open_target
from voice_agent.infrastructure.project_wiki import SECRET, valid_part
from .pdf import extract_pdf, pdf_tools
from .repository import read

EXTENSIONS = set(".md .mdx .txt .rst .py .ts .tsx .js .jsx .go .java .sql .c .cpp .rs .cs .sh .rb .php "
                 ".html .css .swift .kt .toml .yaml .yml .json .srt .vtt .pdf".split())
SKIP = {"node_modules", "dist", "build", "vendor", "__pycache__", "venv", "target"}
PRIVATE = re.compile(r"(?i)(^|[/_.-])(credentials?|secrets?|passwords?|private|tokens?|id_rsa|env)([/_.-]|$)")
SENSITIVE = re.compile(r'(?i)(?:password|secret|api[_-]?key|authorization|token)["\']?\s*[:=]\s*\S+'
                       r'|(?:eyJ[\w-]{8,}\.[\w-]+\.[\w-]+)|(?:xox[baprs]-|github_pat_)[\w-]{8,}')


def protect(text):
    if SECRET.search(text) or SENSITIVE.search(text) or "\0" in text:
        raise SourceRejected("Remove credentials, secrets or binary material before importing.")
    return text


def public_url(url):
    parts = urlsplit(url)
    maximum = 4096 if url.startswith("https://www.youtube.com/api/timedtext?") else 500
    if (parts.scheme != "https" or not parts.hostname or parts.netloc != parts.hostname
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", parts.hostname)
            or not url.isprintable() or "\\" in url or parts.fragment or len(url) > maximum):
        raise ValueError("Use a public HTTPS URL without credentials, ports or fragments.")
    return parts


def fetch(url, limit, timeout):
    """Pin the public address through TLS, verify the original host and reject redirects and compression."""
    host = public_url(url).hostname
    addresses = [ip_address(a[4][0]) for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
        raise ValueError("Network destination denied.")
    target = httpx.URL(url).copy_with(host=str(addresses[0]))
    start = monotonic()
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        with client.stream("GET", target, headers={"Host": host, "Accept-Encoding": "identity"},
                           extensions={"sni_hostname": host}) as response:
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("Encoded responses are disabled.")
            data = bytearray()
            for chunk in response.iter_raw():
                if len(data) + len(chunk) > limit or monotonic() - start > timeout:
                    raise ValueError("Acquisition limit exceeded.")
                data.extend(chunk)
            return bytes(data)


class ArticleText(HTMLParser):
    """Extract visible article text without scripts, embeds, external requests or styles."""
    def __init__(self):
        super().__init__()
        self.blocks, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        self.hidden += int(tag in {"script", "style", "noscript", "iframe", "svg"})

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "iframe", "svg"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.blocks.append(data.strip())


def normalize(raw, name, *, limit=128000, timeout=60, tools=None):
    if name.lower().endswith(".pdf"):
        text = extract_pdf(raw, limit=limit, timeout=timeout, tools=tools or pdf_tools())
    else:
        text = protect(raw.decode("utf-8-sig"))
        if name.lower().endswith(".html"):
            parser = ArticleText()
            parser.feed(text)
            text = "\n".join(parser.blocks)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ValueError("No readable text.")
    return protect(text)


def allowed(path):
    return (all(valid_part(p) and p.casefold() not in SKIP for p in path.split("/"))
            and not PRIVATE.search(path) and (Path(path).suffix.lower() in EXTENSIONS or
            Path(path).name.casefold() in {"readme", "license", "changelog", "contributing", "authors"}))


class ApprovedSources:
    """Discover a bounded local manifest before approval and verify each byte revision on acquisition."""

    def __init__(self, files, config):
        self.files, self.cfg = files, config

    def discover(self, value):
        items = self._manifest(value)
        for item in items:
            paths = [p["path"] for p in item.get("files", [])] or [item["origin"]]
            if any(p.lower().endswith(".pdf") for p in paths):
                item["local_pdf_tools"] = pdf_tools()
        return items

    def _manifest(self, value):
        value = protect(value.strip())
        if value.startswith("https://"):
            if not self.cfg.network:
                raise ValueError("Network imports disabled.")
            u = public_url(value)
            hosts = [u.hostname]
            kind = "articles"
            if u.hostname in ("youtube.com", "www.youtube.com", "youtu.be"):
                video = u.path[1:] if u.hostname == "youtu.be" else parse_qs(u.query).get("v", [""])[0]
                if not re.fullmatch(r"[\w-]{11}", video):
                    raise ValueError("Supply a YouTube video URL.")
                kind, value = "transcripts", "https://www.youtube.com/watch?v=" + video
                hosts = ["www.youtube.com"]
            elif u.query:
                raise ValueError("Remove query strings from source URLs.")
            elif u.hostname == "github.com":
                if not re.fullmatch(r"/[\w.-]+/[\w.-]+/?", u.path) or ".." in u.path:
                    raise ValueError("Use a public GitHub repository root URL.")
                kind, value = "repositories", value.rstrip("/").removesuffix(".git")
                hosts = ["api.github.com", "raw.githubusercontent.com"]
            return [dict(origin=value, kind=kind, network=hosts)]
        repo = value.startswith("repo:")
        target = self.files._target(value.removeprefix("repo:"))
        paths = []
        stack = [target]
        visited = 0
        while stack:
            node = stack.pop()
            rel = node.relative_to(self.files.root).as_posix()
            if rel != "." and (not all(valid_part(p) and p.lower() not in SKIP for p in rel.split("/"))
                               or PRIVATE.search(rel)):
                continue
            if node.is_dir():
                with open_target(node, True) as fd, os.scandir(fd) as entries:
                    for entry in entries:
                        visited += 1
                        if visited > 4096:
                            raise ValueError("Select a smaller folder.")
                        if entry.name == ".git" and node == target:
                            repo = True
                        if not entry.is_symlink() and not entry.name.startswith("."):
                            stack.append(node / entry.name)
            elif allowed(rel):
                raw = read(self.files._target(rel), self.cfg.max_bytes)
                protect(rel)
                if len(rel) > 400:
                    raise ValueError("Source path too long.")
                if not rel.lower().endswith(".pdf"):
                    protect(raw.decode("utf8", "ignore"))
                paths.append(dict(path=rel, checksum=digest(raw), bytes=len(raw)))
                if len(paths) > self.cfg.max_sources:
                    raise ValueError("Too many files. Select a smaller folder.")
        if not paths:
            raise ValueError("No supported files in this scope.")
        paths.sort(key=lambda p: p["path"])
        if repo:
            if sum(p["bytes"] for p in paths) > self.cfg.max_bytes:
                raise ValueError("Repository exceeds the per-source limit. Select a smaller subtree.")
            origin = "repo:" + target.relative_to(self.files.root).as_posix()
            return [dict(origin=origin, kind="repositories", files=paths)]
        return [dict(origin=p["path"], kind="transcripts" if p["path"].endswith((".srt", ".vtt"))
                     else "documents", files=[p]) for p in paths]

    def acquire(self, descriptor):
        origin, kind = descriptor["origin"], descriptor["kind"]
        limit, timeout = self.cfg.max_bytes, self.cfg.timeout
        pdf = descriptor.get("local_pdf_tools")
        paths = [p["path"] for p in descriptor.get("files", [])] or [origin]
        if any(p.lower().endswith(".pdf") for p in paths) and not pdf:
            raise ValueError("Review the PDF conversion tools before importing.")
        if pdf and pdf != pdf_tools():
            raise ValueError("Local PDF tooling changed after approval.")
        if descriptor.get("network"):
            if self.discover(origin) != [descriptor]:
                raise ValueError("Network scope changed.")
            if kind == "repositories":
                return self.github(origin)
            if kind == "transcripts":
                return self.transcript(origin)
            raw = fetch(origin, limit, timeout)
            name = origin if origin.lower().endswith(".pdf") else ".html"
            return raw, normalize(raw, name, limit=limit, timeout=timeout, tools=pdf), digest(raw)
        data = {}
        for file in descriptor["files"]:
            path = file["path"]
            raw = read(self.files._target(path), limit)
            if digest(raw) != file["checksum"]:
                raise ValueError("Source changed. Review a fresh import.")
            data[path] = raw
        if kind == "repositories":
            return bundle(data, digest(json.dumps(descriptor["files"])), limit=limit, timeout=timeout, tools=pdf)
        return raw, normalize(raw, origin, limit=limit, timeout=timeout, tools=pdf), digest(raw)

    def github(self, origin):
        repo = origin.removeprefix("https://github.com/")
        base = "https://api.github.com/repos/" + repo
        revision = json.loads(fetch(base + "/commits/HEAD", 1000000, self.cfg.timeout))["sha"]
        if not re.fullmatch("[a-f0-9]{40}", revision):
            raise ValueError("No pinned revision.")
        tree = json.loads(fetch(base + "/git/trees/" + revision + "?recursive=1", 2000000, self.cfg.timeout))
        # Remote repositories never grant permission to launch a local document converter.
        paths = sorted(r["path"] for r in tree["tree"] if r["mode"] in ("100644", "100755")
                       and allowed(r["path"]) and not r["path"].lower().endswith(".pdf"))
        if tree["truncated"] or not 0 < len(paths) <= self.cfg.max_sources:
            raise SourceRejected("Use a smaller repository or a local subtree with supported text files.")
        data, left, started = {}, self.cfg.max_bytes, monotonic()
        for path in paths:
            if monotonic() - started > self.cfg.timeout:
                raise TimeoutError()
            data[path] = fetch(f"https://raw.githubusercontent.com/{repo}/{revision}/" + quote(path),
                               left, self.cfg.timeout)
            left -= len(data[path])
        return bundle(data, revision)

    def transcript(self, origin):
        html = fetch(origin, 4000000, self.cfg.timeout).decode()
        _, _, payload = html.partition('"captionTracks":')
        tracks = json.JSONDecoder().raw_decode(payload)[0] if payload else []
        if not tracks:
            raise SourceRejected("Captions unavailable. Import a local SRT or VTT transcript.")
        track = min(tracks, key=lambda t: (t.get("languageCode") != "en", t.get("kind") == "asr"))
        url = track["baseUrl"]
        if not url.startswith("https://www.youtube.com/api/timedtext?"):
            raise ValueError("Invalid caption destination.")
        raw = fetch(url + "&fmt=json3", min(self.cfg.max_bytes * 8, 4000000), self.cfg.timeout)
        if not raw.strip():
            raise SourceRejected("Caption service returned no text. Import a local SRT or VTT transcript.")
        text = "\n".join(str(e["tStartMs"]) + "ms " + "".join(s["utf8"] for s in e["segs"])
                         for e in json.loads(raw)["events"] if e.get("segs"))
        return raw, normalize(text.encode(), ".txt"), digest(raw)


def bundle(data, revision, **options):
    raw = json.dumps({path: b64encode(body).decode() for path, body in data.items()}, sort_keys=True).encode()
    text = "\n".join(f"## {path}\n{normalize(body, path, **options)}" for path, body in data.items())
    return raw, protect(text), revision
