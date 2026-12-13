"""Load operator-installed skills at turn time: a short index in the prompt, full instructions on request."""
from copy import copy
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from voice_agent.application.ports import Tool
from voice_agent.home import novex_home
from .retrieval import PAGE_ARGS, page, rank
from .knowledge import ranked, record_selection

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
PROJECT_NOTE = " Skills marked (project) come from the shared folder's .novex/skills and apply to this project only."
# A project's own Novex folder: <project>/.novex/skills and <project>/.novex/settings.json.
PROJECT_DIR = ".novex"
SETTINGS_BYTES = 64 * 1024


def project_settings(folder):
    """Skill settings from ``<folder>/.novex/settings.json``: ``user_skills`` (bool) and ``disable_skills`` (names).

    Only settings that narrow what the model sees are read: a cloned repository must not be able to grant itself
    tools, permissions or a model. A missing file means the defaults; an invalid one is ignored and reported."""
    settings = {"user_skills": True, "disable_skills": [], "error": None}
    path = Path(folder) / PROJECT_DIR / "settings.json"
    try:
        if not path.is_file() or path.is_symlink():
            return settings
        with path.open("rb") as handle:
            raw = handle.read(SETTINGS_BYTES + 1)
        if len(raw) > SETTINGS_BYTES:
            raise ValueError("larger than 64 KB")
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        unknown = sorted(set(data) - {"user_skills", "disable_skills"})
        if unknown:
            raise ValueError("unknown setting " + ", ".join(unknown))
        user, disabled = data.get("user_skills", True), data.get("disable_skills", [])
        if not isinstance(user, bool):
            raise ValueError("user_skills must be true or false")
        if not isinstance(disabled, list) or not all(isinstance(n, str) and NAME.fullmatch(n) for n in disabled):
            raise ValueError("disable_skills must be a list of skill names")
        settings.update(user_skills=user, disable_skills=disabled[:500])
    except (OSError, ValueError) as exc:
        settings["error"] = f".novex/settings.json was ignored: {str(exc)[:200]}"
    return settings


def project_skills_root(folder):
    """``<folder>/.novex/skills`` when it is a real folder inside the project, else None."""
    folder = Path(folder)
    root = folder / PROJECT_DIR / "skills"
    try:
        if os.path.islink(folder / PROJECT_DIR) or root.is_symlink() or not root.is_dir():
            return None
        resolved = root.resolve()
        return resolved if resolved.is_relative_to(folder.resolve()) else None
    except (OSError, RuntimeError, ValueError):
        return None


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
    so an installed or edited skill applies from the next model call. ``for_project`` gives the view for one
    shared project folder: its ``.novex/skills`` first, filtered by its ``.novex/settings.json``."""

    def __init__(self, *roots, home=None, vectors=None):
        self.vectors = vectors
        self.roots = []
        for root in [*roots, *([home] if home else [])]:
            path = Path(root).expanduser().resolve()
            if path not in self.roots:
                self.roots.append(path)
        self.home = Path(home).expanduser().resolve() if home else None
        self.project = None
        self.hidden = frozenset()
        self.settings_error = None
        self._cache = {}

    def for_project(self, folder):
        """The skills seen in a chat that shares ``folder``. Shares the file cache with this manager."""
        if Path(folder) / PROJECT_DIR == novex_home():
            return self
        settings = project_settings(folder)
        view = copy(self)
        project = project_skills_root(folder)
        roots = [root for root in self.roots if root != project
                 and (settings["user_skills"] or root != self.home)]
        view.roots = ([project] if project else []) + roots
        view.project = project
        view.hidden = frozenset(settings["disable_skills"])
        view.settings_error = settings["error"]
        return view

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
                if name in found or name in self.hidden or not NAME.fullmatch(name):
                    continue
                try:
                    if not path.resolve().is_relative_to(root) or not path.is_file():
                        continue
                    entry = self._read(path)
                except (OSError, RuntimeError, ValueError):
                    # A skill can disappear or be replaced during a reload.
                    continue
                found[name] = {**entry, "folder": path.parent, "root": root, "project": root == self.project}
        return found

    def listing(self):
        """Name, origin and description of every skill this view offers, for /skills."""
        skills = self._skills()
        offered = set(self.names())
        return [{"name": name, "origin": "project" if entry["project"] else
                 ("home" if entry["root"] == self.home else "profile"), "description": entry["description"]}
                for name, entry in skills.items() if name in offered]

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

    def instructions(self, query=None, report=None):
        skills = self._skills()
        text = "".join(f"\nSkill {name}:\n{body}" for name, body in self._inline(skills))
        pinned = {name for name, _ in self._inline(skills)}
        described = [(name + (" (project)" if entry["project"] else ""), entry["description"])
                     for name, entry in skills.items() if entry["description"] and name not in pinned]
        if report is not None:
            report.update(inline_skills=sorted(pinned), skills_available=len(described), skills_matched=0)
        if not described:
            return text
        total = len(described)
        if query is not None:
            entries = {name: entry["description"] for name, entry in skills.items()
                       if name not in pinned and entry["description"]}
            matches, result = self.find(query, entries)
            selected = matches[:4]
            described = [(name + (" (project)" if skills[name]["project"] else ""), entries[name])
                         for name in selected]
            if report is not None:
                report.update(skills_matched=len(selected), selected_skills=selected)
                record_selection(report, "skill", result, len(selected))
        lines, size = [], 0
        for name, description in described:
            line = f"\n- {name}: {description}"
            if size + len(line) > INDEX_CHARS:
                break
            lines.append(line)
            size += len(line)
        more = total - len(lines)
        tail = f"\n({more} more skills: use skill__search.)" if more else ""
        guide = GUIDE.replace("\nSkills:", PROJECT_NOTE + "\nSkills:") if self.project else GUIDE
        return text + guide + "".join(lines) + tail

    def find(self, query, entries=None, action="search"):
        if entries is None:
            entries = {n: e["description"] for n, e in self._skills().items() if e["description"]}
        keywords = rank(query, entries.items()) if action == "search" else []
        return ranked(entries, keywords, query, self.vectors, action)

    def search(self, query, limit=10):
        entries = {n: e["description"] for n, e in self._skills().items() if e["description"]}
        names, _ = self.find(query, entries)
        return [{"name": n, "description": entries[n]} for n in names[:limit]]

    def load(self, name, file=None, *, section=None, offset=0, limit=None):
        # The index marks project skills with a suffix that the model may copy into the name.
        name = name.removesuffix(" (project)").strip()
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
                    label = path.relative_to(folder).as_posix()
                    if len(label) <= 256 and len(json.dumps(files + [label])) <= 2400:
                        files.append(label)
            if limit or section or offset:
                return page(text, "instructions", section, offset, limit or 4000, skill=name, files=files)
            return {"skill": name, "instructions": text[:LOAD_CHARS], "truncated": len(text) > LOAD_CHARS,
                    "files": files}
        target = (folder / file).resolve()
        if (not target.is_relative_to(folder.resolve()) or not target.is_file()
                or target.suffix.lower() not in TEXT_SUFFIXES):
            raise ValueError("Name a text file inside the skill's folder, as listed by skill__load.")
        with target.open("rb") as handle:
            text = handle.read(SKILL_FILE).decode("utf-8", errors="replace")
        if limit or section or offset:
            return page(text, "text", section, offset, limit or 4000, skill=name, file=file)
        return {"skill": name, "file": file, "text": text[:LOAD_CHARS], "truncated": len(text) > LOAD_CHARS}

    def tools(self):
        """Read-only tools, (Tool, handler) by name, offered while at least one described skill is installed."""
        if not any(entry["description"] for entry in self._skills().values()):
            return {}
        def tool(name, description, properties, required):
            schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
            identity = sha256(json.dumps(["novex-skill-v1", name, schema], sort_keys=True).encode()).hexdigest()
            return Tool(name, description, schema, "read", identity)
        skill = {"type": "string", "minLength": 1, "maxLength": 80}
        return {
            "skill__load": (tool("skill__load", "Read a skill or reference file. Select a Markdown heading with "
                                 "section. Continue with offset=next_offset until you have the required steps.",
                                 {"name": skill, "file": {"type": "string", "minLength": 1, "maxLength": 256},
                                  **PAGE_ARGS},
                                 ["name"]),
                            lambda name, file=None, limit=4000, **kw: self.load(name, file, limit=limit, **kw)),
            "skill__search": (tool("skill__search", "Find installed skills by topic, e.g. 'react performance' "
                                   "or 'sql injection'. Returns names and descriptions.",
                                   {"query": {"type": "string", "minLength": 1, "maxLength": 200}}, ["query"]),
                              lambda query: {"skills": self.search(query)}),
        }
