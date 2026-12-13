"""Project snapshots, immutable evidence and safe Markdown frontmatter."""
from contextlib import contextmanager
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
from time import sleep
from uuid import uuid4

from pydantic import TypeAdapter

from voice_agent.domain.knowledge.models import Page, PageId, digest, timestamp
from voice_agent.infrastructure.chat_files import open_target


def safe(root, relative):
    path = root / relative
    if (not path.is_relative_to(root) or ".." in path.parts or path.resolve() != path
            or any(PureWindowsPath(p).is_reserved() or ":" in p for p in path.relative_to(root).parts)):
        raise ValueError("Unsafe knowledge path.")
    return path


def read(path, limit=8000000):
    with open_target(path, False) as handle:
        data = handle.read(limit + 1)
        if len(data) > limit or os.fstat(handle.fileno()).st_nlink != 1:
            raise ValueError("Invalid knowledge file.")
        return data


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(uuid4().hex + ".tmp")
    with tmp.open("xb") as stream:
        stream.write(data.encode() if isinstance(data, str) else data)
        stream.flush()
        os.fsync(stream.fileno())
    # Windows readers hold a non-delete-sharing handle just long enough to pin CURRENT.
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 5:
                raise
            sleep(.01 * (attempt + 1))


@contextmanager
def exclusive(root):
    """The OS releases the cross-process writer lock even on process death."""
    root.mkdir(parents=True, exist_ok=True)
    with safe(root, "writer.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def markdown(page):
    # One JSON flow value per key is a safe subset of YAML 1.2.
    header = "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}"
                       for k, v in page.model_dump(exclude={"body"}).items())
    return f"---\n{header}\n---\n{page.body}"


def parse(text):
    head, sep, body = text.partition("\n---\n")
    if not head.startswith("---\n") or not sep:
        raise ValueError("Invalid frontmatter.")
    data = {"body": body}
    for line in head[4:].split("\n"):
        key, _, value = line.partition(": ")
        if key in data:
            raise ValueError("Duplicate field.")
        data[key] = json.loads(value)
    return Page.model_validate(data)


def filename(key):
    TypeAdapter(PageId).validate_python(key)
    return key + ("/ARCHITECTURE.md" if key.startswith("repos/") else ".md")


def index_text(title, rows):
    return "# " + title + "\n\n" + "\n".join(
        f"- [[{r['id']}]] {r['title']} · {r.get('description', r.get('count'))}" for r in rows
    ) + "\n\n~~~json\n" + json.dumps(rows, ensure_ascii=False) + "\n~~~\n"


def index_files(pages):
    groups = {}
    for key, p in sorted(pages.items()):
        groups.setdefault(p.type, []).append(dict(id=key, title=p.title, description=p.description[:320],
                                                 aliases=p.aliases, status=p.status))
    root = []
    for category, rows in sorted(groups.items()):
        root.append(dict(id=category, count=len(rows), title=category,
                         keywords=sorted(set(re.findall(r"\w+", " ".join(
                             r["title"] + " " + r["description"] for r in rows).casefold())))))
        yield category + "/index.md", index_text(category, rows)
    yield "index.md", index_text("Knowledge", root)
    yield "overview.md", "# Overview\n\n" + "\n".join(
        f"- [[{k}]] {p.description}" for k, p in sorted(pages.items()) if p.type in ("concepts", "entities"))
    yield "open-questions.md", "# Unresolved\n\n" + "\n".join(
        f"- [[{k}]] {p.title}" for k, p in sorted(pages.items()) if p.status == "gap")


class MarkdownKnowledgeRepository:
    """Pin one generation and compare its version before publishing the next complete tree."""

    def __init__(self, root):
        self.root = Path(root).absolute()
        self.generation = self.current()
        # With no committed pointer there is no generation directory to resolve. An initial
        # writer may still be creating its private directory as this empty view is pinned.
        self.base = safe(self.root, "revisions/" + self.generation) if self.generation else None
        self._manifest = None

    def current(self):
        # A concurrent first publication can create a missing parent or replace CURRENT
        # during path resolution on Windows. Revalidate the fixed name from scratch.
        # Never open the mismatched path. read() also pins each component without links.
        for attempt in range(3):
            try:
                path = safe(self.root, "CURRENT")
                break
            except ValueError:
                if attempt == 2:
                    raise
                sleep(.01)
        if not path.exists():
            return ""
        value = read(path, 64).decode()
        if not re.fullmatch("[0-9a-f]{32}", value):
            raise ValueError("Invalid knowledge generation.")
        return value

    @property
    def manifest(self):
        if self._manifest is None:
            self._manifest = json.loads(read(safe(self.base, "metadata.json"))) if self.generation else {}
        return self._manifest

    def _checked(self, name):
        data = read(safe(self.base, "wiki/" + name))
        if digest(data) != self.manifest["checksums"].get(name):
            raise ValueError("Knowledge checksum mismatch.")
        return data.decode()

    def page(self, key):
        name = filename(key)
        if key not in self.manifest.get("pages", []):
            raise ValueError("Unknown knowledge page.")
        page = parse(self._checked(name))
        if page.id != key:
            raise ValueError("Misfiled knowledge page.")
        return page

    def pages(self):
        return {key: self.page(key) for key in self.manifest.get("pages", [])}

    def index(self, category=""):
        if not self.generation:
            return []
        if category and category not in ("sources", "repos", "concepts", "entities", "questions", "notes"):
            raise ValueError("Invalid category.")
        data = self._checked((category + "/" if category else "") + "index.md")
        return json.loads(data.rsplit("\n~~~json\n", 1)[1].removesuffix("\n~~~\n"))

    def preserve(self, source, raw, text):
        if digest(raw) != source.checksum or digest(text) != source.normalized:
            raise ValueError("Evidence revision mismatch.")
        for suffix, data in ((".bin", raw), (".txt", text.encode())):
            path = safe(self.root, f"raw/{source.kind}/{source.key}/{source.checksum}" + suffix)
            if not path.exists():
                atomic(path, data)
            elif read(path) != data:
                raise ValueError("Corrupt original evidence.")

    def excerpt(self, key, line):
        source = self.page(key).evidence
        if not source or line < 1:
            raise ValueError("Expected an original source.")
        data = read(safe(self.root, f"raw/{source.kind}/{source.key}/{source.checksum}.txt"))
        if digest(data) != source.normalized:
            raise ValueError("Corrupt evidence.")
        return data.decode().splitlines()[line - 1][:500]

    def checkpoint(self, job, key, data=None):
        if not re.fullmatch("[0-9a-f]{32}", job) or not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("Invalid checkpoint.")
        path = safe(self.root, f"staging/{job}/{key}.json")
        if data is not None:
            atomic(path, data)
        elif path.exists():
            return read(path)

    def publish(self, pages, job, fence, *, purge=False, receipt=None):
        revision = uuid4().hex
        base = safe(self.root, "revisions/" + revision)
        checksums = {}

        def write(name, data):
            if name in checksums:
                raise ValueError("Page ID collides with an index.")
            if len(data.encode()) > 8000000:
                raise ValueError("Knowledge file too large.")
            atomic(safe(base, "wiki/" + name), data)
            checksums[name] = digest(data)

        with exclusive(self.root):
            if self.current() != self.generation:
                raise ValueError("The project knowledge changed. Review the new version.")
            for key, page in pages.items():
                if key != page.id or not set(page.sources + page.related).issubset(pages):
                    raise ValueError("Broken knowledge link.")
                data = markdown(page)
                if parse(data) != page:
                    raise ValueError("Page failed validation.")
                write(filename(key), data)
            for name, content in index_files(pages):
                write(name, content)
            metadata = dict(job=job, pages=sorted(pages), checksums=checksums, at=timestamp(),
                            previous="" if purge else self.generation)
            if receipt is not None:
                metadata["receipt"] = receipt
            atomic(base / "metadata.json", json.dumps(metadata))
            with fence():
                atomic(self.root / "CURRENT", revision)
            with safe(self.root, "log.md").open("a", encoding="utf8") as log:
                log.write(f"- {metadata['at']} {job} {revision} pages={len(pages)}\n")
            if purge:
                self._purge(revision, pages)
        return revision

    def _purge(self, revision, pages):
        """Explicit erasure also retires prior snapshots, checkpoints and orphan evidence."""
        keep = {p.evidence.key for p in pages.values() if p.evidence}
        for folder in ("revisions", "staging", "raw"):
            directory = safe(self.root, folder)
            if not directory.exists():
                continue
            for child in directory.glob("*/*" if folder == "raw" else "*"):
                if child.name in keep or child.name == revision:
                    continue
                if child.is_dir() and re.fullmatch("[a-f0-9]{24,32}", child.name):
                    shutil.rmtree(safe(self.root, child.relative_to(self.root)))
