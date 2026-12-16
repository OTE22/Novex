"""Read only the local file or directory explicitly shared with a chat."""
from contextlib import contextmanager, ExitStack
import codecs
import errno
from hashlib import sha256
from heapq import nsmallest
import json
import os
from pathlib import Path, PureWindowsPath
import stat

from voice_agent.application.ports import Tool
from voice_agent.home import novex_home
from voice_agent.infrastructure.mcp.registry import DiscoveryUnavailable


INSTRUCTION_FILES = ("AGENTS.md", "NOVEX.md", "CLAUDE.md")
INSTRUCTION_CHARACTERS = 12000


def project_instructions(selection):
    """Project instruction files at the root of a shared folder, as (name, text) pairs.

    Read from disk on every call, like coding assistants do, so they survive compaction. Links, junctions and
    special files are skipped, and the total text is bounded."""
    if not selection or selection.get("kind") != "folder":
        return []
    found, left = [], INSTRUCTION_CHARACTERS
    root = Path(selection["path"])
    for name in INSTRUCTION_FILES:
        path = root / name
        try:
            info = os.lstat(path)
            # realpath resolves links and junctions, so anything pointing elsewhere fails the comparison.
            inside = os.path.normcase(os.path.join(os.path.realpath(root), name))
            if not stat.S_ISREG(info.st_mode) or os.path.normcase(os.path.realpath(path)) != inside:
                continue
            with open(path, "rb") as handle:
                text = handle.read(left * 4).decode("utf-8", errors="replace")
        except OSError:
            continue
        text = text.lstrip("\ufeff").strip()[:left]
        if text:
            found.append((name, text))
            left -= len(text)
        if left <= 0:
            break
    return found


def select_path(value):
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    path = Path(value)
    if not path.is_absolute() or not value.isprintable():
        raise ValueError("Supply an absolute file or folder path on the Novex service computer.")
    if os.name == "nt" and (len(path.drive) != 2 or ":" in str(path)[2:]
                            or any(PureWindowsPath(part).is_reserved() for part in path.parts[1:])):
        raise ValueError("Choose a regular file or directory on a local drive.")
    try:
        path = path.resolve(strict=True)
        mode = path.stat().st_mode
    except (OSError, RuntimeError, ValueError):
        raise ValueError("The selected path is unavailable to the Novex service.") from None
    if (os.name == "nt" and len(path.drive) != 2) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
        raise ValueError("Choose a local directory or regular file.")
    if path.is_relative_to(novex_home()):
        raise ValueError("The Novex home contains private runtime data. Share a project folder instead.")
    return {"path": str(path), "kind": "folder" if stat.S_ISDIR(mode) else "file", "name": path.name or path.anchor}


@contextmanager
def open_target(target, directory):
    """Hold each path component while opening its child, without traversing links or special files."""
    with ExitStack() as stack:
        if os.name == "nt":
            import msvcrt
            import ntsecuritycon
            import win32con
            import win32file
            import pywintypes

            # Holding all ancestor handles without write/delete sharing prevents a junction or rename
            # from redirecting the path between validation and directory enumeration.
            current = Path(target.anchor)
            for index in range(len(target.parts)):
                if index:
                    current = current / target.parts[index]
                is_dir = index < len(target.parts) - 1 or directory
                try:
                    handle = win32file.CreateFile(str(current), ntsecuritycon.FILE_READ_ATTRIBUTES if is_dir else win32con.GENERIC_READ,
                        win32con.FILE_SHARE_READ if is_dir else win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                        None, win32con.OPEN_EXISTING,
                        win32file.FILE_FLAG_BACKUP_SEMANTICS | win32file.FILE_FLAG_OPEN_REPARSE_POINT, None)
                    stack.callback(handle.Close)
                    attrs = win32file.GetFileInformationByHandle(handle)[0]
                    if (attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT or bool(attrs & stat.FILE_ATTRIBUTE_DIRECTORY) != is_dir
                            or win32file.GetFileType(handle) != win32file.FILE_TYPE_DISK):
                        raise ValueError("Choose a regular file or directory inside the shared selection.")
                except pywintypes.error:
                    raise ValueError("The requested path is unavailable or in use.") from None
            if directory:
                yield target
            else:
                with os.fdopen(msvcrt.open_osfhandle(handle.Detach(), os.O_RDONLY | os.O_BINARY), "rb") as stream:
                    yield stream
        else:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(target.anchor, flags | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            for index, part in enumerate(target.parts[1:], 1):
                is_dir = directory or index < len(target.parts) - 1
                try:
                    fd = os.open(part, flags | (os.O_DIRECTORY if is_dir else 0), dir_fd=fd)
                except OSError as exc:
                    # O_NOFOLLOW reports a link as ELOOP, or ENOTDIR when a directory is expected.
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise ValueError("Choose a regular file or directory inside the shared selection.") from None
                    raise
                stack.callback(os.close, fd)
            if directory:
                yield fd
            elif stat.S_ISREG(os.fstat(fd).st_mode):
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    yield stream
            else:
                raise ValueError("Choose a regular text file.")


class ChatFileRegistry:
    """Scope reads and optional approval-gated Docker checks to the selection in one session."""

    select = staticmethod(select_path)
    instructions = staticmethod(project_instructions)
    # A DockerVerifier when the profile configures verify; it adds repo__verify to shared folders.
    verifier = None
    # The service's SkillManager; a shared folder's .novex/skills and .novex/settings.json shape its skill tools.
    skills = None
    wiki_index = None
    wiki = None
    reviewed_sources = None

    @classmethod
    def verification_details(cls, arguments):
        """Build the review card from operator configuration. Model arguments cannot set these flags."""
        config = cls.verifier.config
        check = arguments.get("check")
        if bool(check) == bool(arguments.get("command")):
            raise ValueError("Choose exactly one configured check or custom command.")
        return {"image": config.image, "network": config.network, "setup": bool(config.setup or config.setup_files),
                "command": config.commands[check] if check else arguments["command"]}

    def __init__(self, base, selection):
        self.base = base
        self.root = Path(selection["path"])
        self.is_folder = selection["kind"] == "folder"
        # skill__load and skill__search for this folder's view, replacing the service-wide ones; None keeps those.
        self.skill_tools = self.skills.for_project(self.root).tools() if self.skills and self.is_folder else None
        identity = sha256(os.fsencode(self.root)).hexdigest()
        path = {"type": "string", "maxLength": 1024, "description": "Relative path. Use . for the selected item."}
        def tool(name, description, properties):
            schema = {"type": "object", "properties": {"path": path, **properties}, "additionalProperties": False}
            return Tool(name, description, schema, "read", f"chat-files-v1:{identity}:{name}", "checkout")
        self.tools = {"repo__read": tool("repo__read", "Read a UTF-8 text file from the user's shared selection. "
            "Pass next_offset from the previous result to continue.", {"offset": {"type": "integer", "minimum": 0}})}
        if self.is_folder:
            self.tools["repo__ls"] = tool("repo__ls", "List files and directories in the user's shared folder. "
                "Pass next_after from the previous result to continue.", {"after": {"type": "string", "maxLength": 1024}})
            if self.wiki_index is not None:
                from voice_agent.infrastructure.project_wiki import ProjectWiki
                self.wiki = ProjectWiki(self, self.wiki_index)
                self.tools.update(self.wiki.tools(identity))
        if self.is_folder and self.verifier:
            config = self.verifier.config
            # after_edits only decides when a check is proposed, not what runs, so it keeps approvals valid.
            setup = sha256(config.model_dump_json(exclude={"after_edits"}).encode()).hexdigest()[:16]
            network = "enabled" if config.network else "disabled"
            self.tools["repo__verify"] = Tool("repo__verify", "Run a configured check (tests, lint, build) or a shell "
                f"command on a disposable Docker copy of the shared folder. Container network is {network}. "
                "Optional edits and files change only the copy. Custom commands require approval. "
                "Returns passed, exit code and bounded output.",
                self.verifier.schema(), "confirm", f"chat-files-v2:{identity}:repo__verify:{setup}", "docker")

    def discover(self):
        try:
            base = self.base.discover()
        except DiscoveryUnavailable:
            base = {}
        if self.tools.keys() & base.keys():
            raise ValueError("The repo tool namespace is already in use.")
        if self.skill_tools is None:
            return {**base, **self.tools}
        base = {name: tool for name, tool in base.items() if not name.startswith("skill__")}
        return {**base, **self.tools, **{name: tool for name, (tool, _) in self.skill_tools.items()}}

    def _own(self, name):
        return name in self.tools or (self.skill_tools is not None and name.startswith("skill__"))

    def discover_call(self, name):
        """Resolve a selected call without querying unrelated tool servers: local tools directly, others through
        the base registry's fresh per-server listing."""
        if name in self.tools:
            return self.tools
        if self._own(name):
            return {key: tool for key, (tool, _) in self.skill_tools.items()}
        return self.base.discover_call(name) if hasattr(self.base, "discover_call") else self.discover()

    def _target(self, path):
        home = novex_home()
        if self.root.is_relative_to(home):
            raise ValueError("The Novex home is private.")
        if path in {".", ""} or (not self.is_folder and path == self.root.name):
            return self.root
        relative = path.replace("\\", "/")
        parts = [part for part in relative.split("/") if part not in {"", "."}]
        if (not self.is_folder or relative.startswith("/") or any(part == ".." or not part.isprintable()
                or (os.name == "nt" and (":" in part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()))
                for part in parts)):
            raise ValueError("Use a relative path inside the shared selection.")
        target = self.root.joinpath(*parts)
        if target.is_relative_to(home):
            raise ValueError("The Novex home is private.")
        return target

    def invoke(self, tool, arguments):
        if self._own(tool.name) and tool.name not in self.tools:
            if tool.name not in self.skill_tools:
                return {"error": "No skills are available in this project."}
            try:
                return self.skill_tools[tool.name][1](**arguments)
            except ValueError as exc:
                return {"error": str(exc)[:500]}
        if tool.name not in self.tools:
            return self.base.invoke(tool, arguments)
        if self.wiki and tool.name.startswith("wiki__"):
            if tool.name in {"wiki__propose", "wiki__promote"}:
                try:
                    return self.wiki.save(arguments, self.reviewed_sources, tool.name == "wiki__promote")
                except ValueError as exc:
                    return {"error": str(exc)[:300], "saved": False}
            return self.wiki.invoke(tool.name, arguments)
        if tool.name == "repo__verify":
            from voice_agent.infrastructure.verification import VerifyRefused
            try:
                return self.verifier.run(self.root, arguments)
            except VerifyRefused as exc:
                return {"error": str(exc), "passed": False}
            except OSError:
                return {"error": "Could not copy the shared folder for verification.", "passed": False}
        try:
            return self._read(tool, arguments)
        except ValueError as exc:
            # A refused or failed read changes nothing, so the model receives the reason and can correct its next call.
            return {"error": str(exc), "path": arguments.get("path", ".")}

    def _read(self, tool, arguments):
        target = self._target(arguments.get("path", "."))
        if tool.name == "repo__read" and self.is_folder and target.is_dir():
            raise ValueError("This path is a folder. Use repo__ls to list it, then read one of its files.")
        try:
            if tool.name == "repo__ls":
                after = arguments.get("after", "")
                with open_target(target, True) as directory, os.scandir(directory) as entries:
                    page = nsmallest(21, self._entries(entries, after))
                return {"entries": [{"name": name, "type": kind} for name, kind in page[:20]],
                        "next_after": page[19][0] if len(page) > 20 else None}
            offset = arguments.get("offset", 0)
            with open_target(target, False) as stream:
                stream.seek(offset)
                data = stream.read(6001)
            if b"\0" in data:
                raise ValueError("Repository reading supports text files.")
            decoder = codecs.getincrementaldecoder("utf-8")()
            text = decoder.decode(data[:6000], final=len(data) <= 6000)
            # Leave room for the harness's bounded JSON tool-result envelope even with escaped controls.
            if len(json.dumps(text, ensure_ascii=False)) > 10000:
                text = text[:1600]
            consumed = len(text.encode("utf-8"))
            return {"text": text, "next_offset": offset + consumed if len(data) > consumed else None}
        except (OSError, OverflowError, UnicodeError):
            raise ValueError("Could not read this path as a local directory or UTF-8 text file.") from None

    @staticmethod
    def _entries(entries, after):
        for entry in entries:
            if entry.name <= after or not entry.name.isprintable():
                continue
            if os.name == "nt" and entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if entry.is_dir(follow_symlinks=False):
                yield entry.name, "directory"
            elif entry.is_file(follow_symlinks=False):
                yield entry.name, "file"

    def invoke_with_progress(self, tool, arguments, progress, **options):
        if not self._own(tool.name) and hasattr(self.base, "invoke_with_progress"):
            return self.base.invoke_with_progress(tool, arguments, progress, **options)
        return self.invoke(tool, arguments)

    def invoke_observed(self, tool, arguments, progress, observe_child, observe_model=None, **options):
        if not self._own(tool.name) and hasattr(self.base, "invoke_observed"):
            return self.base.invoke_observed(tool, arguments, progress, observe_child, observe_model=observe_model,
                                             **options)
        return self.invoke_with_progress(tool, arguments, progress)
