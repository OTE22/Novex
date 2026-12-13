"""Private project notes, optional team overrides and explicitly promoted global knowledge."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath, PureWindowsPath
import re
import sqlite3
import stat
from threading import RLock

from voice_agent.application.harness.retrieval import PAGE_ARGS, page, rank, terms
from voice_agent.application.harness.knowledge import ranked
from voice_agent.application.ports import Tool
from voice_agent.infrastructure.chat_files import open_target
from voice_agent.home import novex_home, project_home


ROOT = ".novex/wiki/"
PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}")
SECRET = re.compile(r"(?i)-----BEGIN [^\n]*PRIVATE KEY|(?:api[_-]?key|password|secret|token|authorization)"
                    r"\s*[=:]\s*\S+|bearer\s+[\w.-]{8,}|(?:sk-|gh[pousr]_|AKIA)[\w-]{14,}|://\S+:\S+@")
LINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+\.md)(?:#[^)]*)?\)|\[\[([^]|#]+)(?:[|#][^]]*)?\]\]", re.I)
HEADER = "<!-- novex-evidence "
LIMIT = 128 * 1024


def valid_part(name):
    return bool(PART.fullmatch(name) and not name.endswith(".") and not PureWindowsPath(name).is_reserved())


def label(name):
    if (not isinstance(name, str) or not name.endswith(".md") or len(name) > 180 or name.count("/") > 4
            or not all(valid_part(p) for p in name.split("/"))):
        raise ValueError("Use a relative Markdown page such as architecture/tools.md.")
    return name


def links(name, text):
    found = set()
    for relative, wiki in LINK.findall(text):
        path = (wiki if wiki.endswith(".md") else wiki + ".md") if wiki else os.path.normpath(
            str(PurePosixPath(name).parent / relative)).replace("\\", "/")
        if "://" not in path:
            found.add(path[:180])
    return sorted(found)[:50]


def metadata(text):
    if not text.startswith(HEADER):
        return {}
    try:
        info = json.loads(text.splitlines()[0][len(HEADER):-4])
        if isinstance(info, dict) and isinstance(info.get("sources"), dict) and len(info["sources"]) <= 6:
            return info
    except (ValueError, RecursionError):
        pass
    return None


def read_bytes(target, limit=LIMIT):
    with open_target(target, False) as handle:
        if os.fstat(handle.fileno()).st_nlink != 1:
            raise ValueError("Wiki files and sources must be regular files without additional links.")
        data = handle.read(limit + 1)
    if len(data) > limit or b"\0" in data:
        raise ValueError("File is binary or exceeds the wiki size limit.")
    return data


class WikiIndex:
    """Keep one bounded, rebuildable SQLite index in service memory, keyed by checkout and checked file stamps."""

    def __init__(self, home=None, vectors=None):
        self.home = home or novex_home()
        self.vectors = vectors
        self.lock = RLock()
        self.db = self.stamp = None
        self.pages = {}

    def refresh(self, wiki, force=False):
        files = wiki.files()
        stamp = (wiki.filesystem.root, wiki.root, files)
        if not force and stamp == self.stamp:
            return
        if self.db:
            self.db.close()
        self.db = None
        self.stamp = None
        pages = {}
        for name, *_ in files:
            try:
                text = wiki.text(name, exact=True)
            except (ValueError, OSError):
                continue
            pages[name] = text
        db = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            db.execute("CREATE VIRTUAL TABLE docs USING fts5(name, body)")
            db.executemany("INSERT INTO docs VALUES (?, ?)", pages.items())
            self.db = db
        except sqlite3.OperationalError:
            # Some Python distributions omit FTS5.
            db.close()
        self.pages, self.stamp = pages, stamp

    def search(self, query):
        words = terms(query)
        if not query.strip():
            return sorted(self.pages)
        if self.db and words:
            expr = " OR ".join('"' + word + '"*' for word in words)
            return [row[0] for row in self.db.execute(
                "SELECT name FROM docs WHERE docs MATCH ? ORDER BY bm25(docs, 6, 1), name", (expr,))]
        return rank(query, self.pages.items())


class ProjectWiki:
    """Merge a single checkout's private and team knowledge with global pages, enforcing reviewed writes."""

    def __init__(self, files, index):
        self.filesystem, self.index = files, index
        self.home = index.home
        self.root = project_home(files.root, self.home) / "wiki"
        self.roots = {"": self.root, "@global/": self.home / "wiki"}
        if files.root / ".novex" != self.home:
            self.roots["@team/"] = files.root / ROOT

    def address(self, name, *, exact=False):
        """Qualified names select an explicit layer. A bare read prefers the team's override."""
        for prefix in ("@private/", "@team/", "@global/"):
            if name.startswith(prefix):
                key = "" if prefix == "@private/" else prefix
                if key not in self.roots:
                    raise ValueError("This knowledge scope is unavailable.")
                return key, label(name[len(prefix):])
        name = label(name)
        if not exact:
            for prefix in ("@team/", "", "@global/"):
                if prefix in self.roots and (self.roots[prefix] / name).is_file():
                    return prefix, name
        return "", name

    def destination(self, args, promote=False):
        if promote:
            _, name = self.address(args["page"])
            return self.roots["@global/"] / name
        prefix, name = self.address(args["page"], exact=True)
        if prefix == "@global/":
            raise ValueError("Use /wiki promote PAGE to share verified knowledge across projects.")
        return self.roots[prefix] / name

    def files(self):
        result, size, visited = [], 0, 0
        stack = [(scope, "", root) for scope, root in self.roots.items()]
        while stack:
            scope, prefix, folder = stack.pop()
            try:
                with open_target(folder, True) as parent:
                    with os.scandir(parent) as entries:
                        for item in entries:
                            visited += 1
                            if visited > 4096:
                                raise OverflowError
                            if not valid_part(item.name):
                                continue
                            info = item.stat(follow_symlinks=False)
                            name = prefix + item.name
                            if stat.S_ISDIR(info.st_mode) and name.count("/") < 4:
                                stack.append((scope, name + "/", folder / item.name))
                            elif stat.S_ISREG(info.st_mode) and name.endswith(".md") and len(name) <= 180:
                                size += info.st_size
                                if size > 8_000_000 or len(result) >= 1024:
                                    raise OverflowError
                                result.append((scope + name, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino))
            except (OSError, ValueError):
                continue
            except OverflowError:
                raise ValueError("Wiki exceeds the index limit (1024 pages, 8 MB, 4096 entries).") from None
        overrides = {name.removeprefix("@team/") for name, *_ in result if name.startswith("@team/")}
        return sorted((("@private/" + name) if name in overrides else name, *stamp)
                      for name, *stamp in result)

    def text(self, name, *, exact=False):
        scope, relative = self.address(name, exact=exact)
        raw = read_bytes(self.roots[scope] / relative).decode("utf-8")
        if SECRET.search(raw):
            raise ValueError("Page contains a possible credential. Remove it before indexing.")
        return raw

    def evidence(self, sources):
        hashes = {}
        for path in sources:
            if (not path or len(path) > 240 or not all(valid_part(p) for p in path.split("/"))
                    or re.search(r"(?i)(?:secret|credential|password|\.pem$|\.key$|\.env|\.pfx$)", path)):
                raise ValueError("Cite non-sensitive project source files by relative path.")
            data = read_bytes(self.filesystem._target(path), 1_000_000)
            hashes[path] = sha256(data).hexdigest()
        return hashes

    def stale(self, text):
        info = metadata(text)
        if info is None:
            return True
        try:
            return bool(info and self.evidence(info["sources"]) != info["sources"])
        except (OSError, ValueError):
            return True

    def read(self, page_name, **options):
        scope, key = self.address(page_name)
        text = self.text(scope + key, exact=True)
        return page(text, "text", **options, page=scope + key, scope=scope.strip("@/") or "private",
                    stale=self.stale(text) if scope != "@global/" else False)

    def related(self, name, text):
        scope, key = self.address(name, exact=True)
        return [("@private/" if not scope and "@private/" + target in self.index.pages else scope) + target
                for target in links(key, text)]

    def find(self, query, *, action="search", refresh=False):
        # Refresh replaces the page dictionary. Keep this project's snapshot and release the lock before inference.
        with self.index.lock:
            self.index.refresh(self, refresh or action == "rebuild")
            entries = self.index.pages
            keywords = self.index.search(query) if action == "search" else []
        return ranked(entries, keywords, query, self.index.vectors, action)

    def query(self, operation, args):
        if operation == "wiki__search":
            names, _ = self.find(args.get("query", ""), refresh=args.get("rebuild", False))
            start = args.get("offset", 0)
            end = start + 10
            return {"pages": names[start:end], "total": len(names),
                    "next_offset": end if end < len(names) else None}
        with self.index.lock:
            self.index.refresh(self, args.get("rebuild", False))
            pages = self.index.pages
            if operation == "wiki__links":
                scope, relative = self.address(args["page"])
                key = scope + relative
                if not scope and "@private/" + relative in pages:
                    key = "@private/" + relative
                if key not in pages:
                    raise ValueError("Page unavailable.")
                return {"links": self.related(key, pages[key])[:20],
                        "backlinks": [n for n, text in pages.items() if key in self.related(n, text)][:20]}
            issues, titles = [], {}
            for name, text in pages.items():
                if not name.startswith("@global/") and self.stale(text):
                    issues.append([name, "changed or unavailable evidence"])
                if not metadata(text):
                    issues.append([name, "missing evidence"])
                for link in self.related(name, text):
                    if link not in pages:
                        issues.append([name, "missing link", link])
                title = re.search(r"^# (.+)$", text, re.M)
                if title:
                    key = self.address(name, exact=True)[0], title[1].strip().casefold()
                    if key in titles:
                        issues.append([name, "review duplicate topic", titles[key]])
                    titles[key] = name
            return {"pages": len(pages), "skipped": len(self.index.stamp[-1]) - len(pages),
                    "issues": issues[:20], "issue_count": len(issues)}

    def tools(self, identity):
        name = {"type": "string", "minLength": 1, "maxLength": 190}
        identity = sha256(os.fsencode(self.home) + identity.encode()).hexdigest()
        query = {"type": "string", "maxLength": 300}
        def tool(op, description, fields, required=()):
            schema = {"type": "object", "properties": fields, "required": list(required), "additionalProperties": False}
            return Tool(op, description, schema, "confirm" if op in {"wiki__propose", "wiki__promote"} else "read",
                        f"wiki-v2:{identity}:{op}", "global wiki" if op == "wiki__promote" else "checkout")
        tools = [
            tool("wiki__search", "Search private project, @team/ and @global/ knowledge. Empty query lists pages.",
                 {"query": query, "offset": PAGE_ARGS["offset"], "rebuild": {"type": "boolean"}}),
            tool("wiki__read", "Read a page or Markdown heading. Use next_offset to continue. Recheck stale sources.",
                 {"page": name, **PAGE_ARGS}, ["page"]),
            tool("wiki__links", "List links and backlinks for a project wiki page.", {"page": name}, ["page"]),
            tool("wiki__lint", "Check links, evidence and duplicate topics.", {}),
        ]
        if getattr(self.filesystem, "editing", False):
            tools.append(tool("wiki__propose", "Save private project knowledge with approval. Only use @team/ to "
                              "write in the checkout when explicitly requested. Cite source paths. "
                              "Use version from wiki__read to replace a page. Omit for new pages. Never include secrets.",
                              {"page": name, "text": {"type": "string", "minLength": 1, "maxLength": 4000},
                               "sources": {"type": "array", "items": {"type": "string", "maxLength": 240},
                                           "minItems": 1, "maxItems": 6, "uniqueItems": True},
                               "version": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
                              ["page", "text", "sources"]))
            tools.append(tool("wiki__promote", "Ask to copy a verified project page into the global wiki for every "
                              "project. Only when the user requests promotion. Supply the source page.",
                              {"page": name, "text": {"type": "string", "maxLength": 4000}}, ["page"]))
        return {t.name: t for t in tools}

    def review(self, args, promote=False):
        target = self.destination(args, promote)
        if promote:
            if target.exists():
                raise ValueError("A global page with this name already exists. Promotion never replaces it.")
            scope, key = self.address(args["page"])
            if scope == "@global/":
                raise ValueError("Choose a project page to promote.")
            try:
                text = self.text(scope + key, exact=True)
            except OSError:
                raise ValueError("Project page unavailable.") from None
            info = metadata(text)
            if not info or not info["sources"] or self.stale(text):
                raise ValueError("Promotion requires current, verified project sources.")
            body = text.partition("\n")[2]
            if (not body.strip() or HEADER in body or len(body) > 4000 or args.get("text", body) != body
                    or any(ord(c) < 32 and c not in "\r\n\t" for c in body)):
                raise ValueError("Review a current project page of at most 4,000 characters.")
            args["text"] = body
            return {"source_version": sha256(text.encode()).hexdigest(), "scope": scope or "private"}
        if not args["page"].startswith("@") and self.address(args["page"])[0] == "@team/":
            raise ValueError("A team override exists. Choose @private/ or @team/ explicitly.")
        if (not args["text"].strip() or HEADER in args["text"] or SECRET.search(args["text"])
                or any(ord(c) < 32 and c not in "\r\n\t" for c in args["text"])):
            raise ValueError("Provide a nonempty, credential-free Markdown page.")
        try:
            return self.evidence(args["sources"])
        except (ValueError, OSError):
            raise ValueError("Cite accessible, non-sensitive project source files under 1 MB.") from None

    def save(self, args, approved, promote=False):
        from voice_agent.infrastructure.chat_edits import write_bytes
        hashes = self.review(args, promote)
        if not approved or approved != hashes:
            raise ValueError("Sources changed. Request a new review.")
        target = self.destination(args, promote)
        expected = None
        if args.get("version"):
            expected = read_bytes(target)
            if sha256(expected).hexdigest() != args["version"]:
                raise ValueError("Page changed. Read it again before proposing a replacement.")
        header = {"sources": {} if promote else hashes, "reviewed_at": datetime.now(timezone.utc).isoformat()}
        if promote:
            header["promoted_version"] = hashes["source_version"]
        data = (HEADER + json.dumps(header, sort_keys=True) + " -->\n" + args["text"]).encode()
        if target.is_relative_to(self.home):
            self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.filesystem._create_folders(target, base=self.home)
        else:
            self.filesystem._create_folders(target)
        write_bytes(target, data, create_only=expected is None, expected=expected)
        name = "@global/" + target.relative_to(self.roots["@global/"]).as_posix() if promote else args["page"]
        return {"page": name, "saved": True, "version": sha256(data).hexdigest()}

    def invoke(self, name, args):
        try:
            if name == "wiki__read":
                return self.read(args["page"], **{k: v for k, v in args.items() if k != "page"})
            return self.query(name, args)
        except ValueError as exc:
            return {"error": str(exc)[:300]}
        except OSError:
            return {"error": "Wiki page unavailable in the current shared folder."}
