"""Load operator-installed skills at turn time: a short index in the prompt, full instructions on request."""
from hashlib import sha256
import json
from pathlib import Path
import re

from voice_agent.application.ports import Tool

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# Skills without a description (legacy) are added whole to every prompt, within these limits.
INLINE_FILE = 8192
INLINE_TOTAL = 16384
# Described skills appear in the prompt only as one index line each.
DESCRIPTION_CHARS = 160
INDEX_CHARS = 16000
SKILL_FILE = 512 * 1024
LOAD_CHARS = 60000
LISTED_FILES = 60
TEXT_SUFFIXES = {".md", ".txt", ".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".sh", ".ps1", ".html",
                 ".css", ".sql", ".csv", ".xml", ".ini", ".cfg"}
GUIDE = ("\n\nInstalled skills hold tested, step-by-step instructions. Before your first other tool call for a "
         "request, check this list: if a skill matches the task, call skill__load with its name first and follow its "
         "steps exactly, including which tools to use and how to report. If none fits, you may call skill__search. "
         "Never install or copy skills yourself: new skills are added with `novex skills add`, which scans them first."
         "\nSkills:")


def front_matter(text):
    """``name`` and ``description`` from a leading ``---`` block, including folded (``>``/``|``) values."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    fields, key = {}, None
    for line in text[3:end].splitlines():
        match = re.match(r"([A-Za-z_][\w-]*):\s*(.*)$", line)
        if match:
            key, value = match.group(1).lower(), match.group(2).strip()
            fields[key] = "" if value in {">", "|", ">-", "|-"} else value.strip("\"'")
        elif key and line.startswith((" ", "\t")):
            fields[key] = (fields[key] + " " + line.strip()).strip()
    return fields


def body(text):
    if front_matter(text):
        # Skip the closing --- line, whatever its line ending.
        newline = text.find("\n", text.find("\n---", 3) + 1)
        return text[newline + 1:].lstrip("\r\n") if newline >= 0 else ""
    return text


class SkillManager:
    """Indexes skills from operator folders (a profile's ``skills_dir`` and the shared Novex home) and loads one
    on request. The first folder wins when two hold a skill of the same name. Files are re-read when they change,
    so an installed or edited skill applies from the next model call."""

    def __init__(self, *roots):
        self.roots = []
        for root in roots:
            path = Path(root).expanduser().resolve()
            if path not in self.roots:
                self.roots.append(path)
        self._cache = {}

    def _read(self, path):
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._cache.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        with path.open("rb") as handle:
            text = handle.read(SKILL_FILE).decode("utf-8", errors="replace")
        fields = front_matter(text)
        entry = {"text": text, "size": stat.st_size, "always": fields.get("always", "").lower() == "true",
                 "description": " ".join(fields.get("description", "").split())[:DESCRIPTION_CHARS]}
        self._cache[path] = (stamp, entry)
        return entry

    def _skills(self):
        found = {}
        for root in self.roots:
            if not root.is_dir():
                continue
            for path in sorted(root.glob("*/SKILL.md")):
                name = path.parent.name
                if name in found or not NAME.fullmatch(name):
                    continue
                try:
                    if not path.resolve().is_relative_to(root) or not path.is_file():
                        continue
                    entry = self._read(path)
                except (OSError, RuntimeError, ValueError):
                    # A skill can disappear or be replaced during a reload.
                    continue
                found[name] = {**entry, "folder": path.parent, "root": root}
        return found

    def _inline(self, skills):
        size = 0
        # Pinned skills (front matter ``always: true``) and legacy ones without a description are followed every time.
        for name, entry in skills.items():
            if (entry["description"] and not entry["always"]) or entry["size"] > INLINE_FILE:
                continue
            text = body(entry["text"]) if entry["always"] else entry["text"]
            if size + len(text) > INLINE_TOTAL:
                break
            size += len(text)
            yield name, text

    def names(self):
        skills = self._skills()
        inline = {name for name, _ in self._inline(skills)}
        return [name for name, entry in skills.items() if entry["description"] or name in inline]

    def instructions(self):
        skills = self._skills()
        text = "".join(f"\nSkill {name}:\n{body}" for name, body in self._inline(skills))
        pinned = {name for name, _ in self._inline(skills)}
        described = [(name, entry["description"]) for name, entry in skills.items()
                     if entry["description"] and name not in pinned]
        if not described:
            return text
        lines, size = [], 0
        for name, description in described:
            line = f"\n- {name}: {description}"
            if size + len(line) > INDEX_CHARS:
                break
            lines.append(line)
            size += len(line)
        more = len(described) - len(lines)
        tail = f"\n({more} more skills: use skill__search.)" if more else ""
        return text + GUIDE + "".join(lines) + tail

    def search(self, query, limit=10):
        terms = [term for term in re.findall(r"[a-z0-9]+", query.lower()) if len(term) > 1]
        scored = []
        for name, entry in self._skills().items():
            if not entry["description"]:
                continue
            haystack = name.lower() + " " + entry["description"].lower()
            score = sum(3 if term in name.lower() else 1 for term in terms if term in haystack)
            if score:
                scored.append((-score, name, entry["description"]))
        return [{"name": name, "description": description} for _, name, description in sorted(scored)[:limit]]

    def load(self, name, file=None):
        entry = self._skills().get(name)
        if entry is None:
            raise ValueError(f"No skill named {name!r}. Use skill__search to find one.")
        folder = entry["folder"]
        if file is None:
            text = body(entry["text"])
            files = []
            for path in sorted(folder.rglob("*")):
                if len(files) >= LISTED_FILES:
                    break
                if path.is_file() and path.name != "SKILL.md" and not path.is_symlink():
                    files.append(path.relative_to(folder).as_posix())
            return {"skill": name, "instructions": text[:LOAD_CHARS], "truncated": len(text) > LOAD_CHARS,
                    "files": files}
        target = (folder / file).resolve()
        if (not target.is_relative_to(folder.resolve()) or not target.is_file()
                or target.suffix.lower() not in TEXT_SUFFIXES):
            raise ValueError("Name a text file inside the skill's folder, as listed by skill__load.")
        with target.open("rb") as handle:
            text = handle.read(LOAD_CHARS + 1).decode("utf-8", errors="replace")
        return {"skill": name, "file": file, "text": text[:LOAD_CHARS], "truncated": len(text) > LOAD_CHARS}

    def tools(self):
        """Read-only tools, (Tool, handler) by name, offered while at least one described skill is installed."""
        if not any(entry["description"] for entry in self._skills().values()):
            return {}
        def tool(name, description, properties, required):
            schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
            identity = sha256(json.dumps(["novex-skill-v1", name, schema], sort_keys=True).encode()).hexdigest()
            return Tool(name, description, schema, "read", identity)
        skill = {"type": "string", "minLength": 1, "maxLength": 64}
        return {
            "skill__load": (tool("skill__load", "Load an installed skill's full instructions, or one of its "
                                 "reference files, before doing the work it covers.",
                                 {"name": skill, "file": {"type": "string", "minLength": 1, "maxLength": 256}},
                                 ["name"]),
                            lambda name, file=None: self.load(name, file)),
            "skill__search": (tool("skill__search", "Find installed skills by keywords, e.g. 'react performance' "
                                   "or 'sql injection'. Returns names and descriptions.",
                                   {"query": {"type": "string", "minLength": 1, "maxLength": 200}}, ["query"]),
                              lambda query: {"skills": self.search(query)}),
        }
