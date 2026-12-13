"""Change files in, and run approved commands from, the local folder shared with a chat."""
from collections import deque
from hashlib import sha256
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
from threading import Thread

from voice_agent.application.ports import Tool
from voice_agent.infrastructure.chat_files import ChatFileRegistry, open_target


MAX_FILE_BYTES = 1_000_000
OUTPUT_HEAD = OUTPUT_TAIL = 3000
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH|COOKIE|^VOICE_AGENT_|^OPIK_|^MODAL_", re.I)
SHELL = "Windows PowerShell" if os.name == "nt" else "POSIX sh"


class Unchanged(ValueError):
    """Signals a refused change that left the shared selection untouched."""


def write_bytes(target, data, *, create_only, expected=None):
    """Replace or create one regular file while its ancestors are held, refusing links and special files."""
    with open_target(target.parent, True) as directory:
        if os.name == "nt":
            import msvcrt
            import pywintypes
            import win32con
            import win32file

            try:
                handle = win32file.CreateFile(str(target), win32con.GENERIC_READ | win32con.GENERIC_WRITE, 0, None,
                    win32con.CREATE_NEW if create_only else (win32con.OPEN_EXISTING if expected is not None else win32con.OPEN_ALWAYS),
                    win32con.FILE_ATTRIBUTE_NORMAL | win32file.FILE_FLAG_OPEN_REPARSE_POINT, None)
            except pywintypes.error as exc:
                if exc.winerror in (80, 183):
                    raise Unchanged("The file already exists. Set overwrite to true or use repo__edit.") from None
                raise Unchanged("The file is unavailable, read-only or in use.") from None
            try:
                attrs = win32file.GetFileInformationByHandle(handle)[0]
                if (attrs & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)
                        or win32file.GetFileType(handle) != win32file.FILE_TYPE_DISK):
                    raise Unchanged("Choose a regular file inside the shared selection.")
                fd = msvcrt.open_osfhandle(handle.Detach(), os.O_RDWR | os.O_BINARY)
            except BaseException:
                handle.Close()
                raise
        else:
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_EXCL if create_only else 0)
            if expected is None:
                flags |= os.O_CREAT
            try:
                fd = os.open(target.name, flags, 0o666, dir_fd=directory)
            except FileExistsError:
                raise Unchanged("The file already exists. Set overwrite to true or use repo__edit.") from None
            except OSError:
                raise Unchanged("Choose a regular, writable file inside the shared selection.") from None
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise Unchanged("Choose a regular file inside the shared selection.")
            os.set_blocking(fd, True)
        with os.fdopen(fd, "r+b") as stream:
            if expected is not None:
                if stream.read(MAX_FILE_BYTES + 1) != expected:
                    raise Unchanged("The file changed while preparing the edit. Read it again.")
                stream.seek(0)
            stream.truncate(0)
            stream.write(data)


def read_text(target):
    with open_target(target, False) as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES or b"\0" in data:
        raise Unchanged("Editing supports UTF-8 text files up to 1 MB.")
    try:
        return data.decode("utf-8")
    except UnicodeError:
        raise Unchanged("Editing supports UTF-8 text files up to 1 MB.") from None


def command_environment():
    """Inherit the operator's environment without service credentials or other secret-named variables."""
    return {name: value for name, value in os.environ.items() if not SECRET_NAME.search(name)}


def run_command(command, cwd, timeout):
    """Run one approved command, keep bounded head and tail output, and kill its process tree on timeout."""
    if os.name == "nt":
        script = "try{[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)}catch{}\n" + command
        args = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-Command", script]
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    else:
        args = ["/bin/sh", "-c", command]
        options = {"start_new_session": True}
    return run_process(args, cwd, command_environment(), timeout, options)


def run_process(args, cwd, env, timeout, options=None, on_timeout=None):
    """Run a process with bounded head and tail output; on timeout kill its tree and call on_timeout."""
    if options is None:
        options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                   if os.name == "nt" else {"start_new_session": True})
    process = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options)
    head, tail, total = bytearray(), deque(), [0]

    def collect():
        kept = 0
        while chunk := process.stdout.read(65536):
            total[0] += len(chunk)
            room = OUTPUT_HEAD * 4 - len(head)
            if room > 0:
                head.extend(chunk[:room])
                chunk = chunk[room:]
            if chunk:
                tail.append(chunk)
                kept += len(chunk)
                while kept - len(tail[0]) > OUTPUT_TAIL * 4:
                    kept -= len(tail.popleft())

    def kill_tree():
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    reader = Thread(target=collect, daemon=True)
    reader.start()
    timed_out = False
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if on_timeout:
            on_timeout()
        kill_tree()
        process.wait()
    reader.join(5)
    if reader.is_alive():
        # A background child kept the output pipe open after the command itself finished.
        kill_tree()
        reader.join(5)
    process.stdout.close()
    first = head.decode("utf-8", errors="replace")
    last = b"".join(tail).decode("utf-8", errors="replace")
    if not tail and len(first) <= OUTPUT_HEAD + OUTPUT_TAIL:
        text = first
    else:
        text = (first[:OUTPUT_HEAD] + f"\n[... {total[0]} bytes of output, middle omitted ...]\n"
                + (last or first)[-OUTPUT_TAIL:])
    return {"exit_code": process.returncode, "output": text, "timed_out": timed_out}


class EditableChatFileRegistry(ChatFileRegistry):
    """Adds approval-gated write, edit and command tools scoped to one operator-selected file or folder."""

    editing = True

    def __init__(self, base, selection):
        super().__init__(base, selection)
        identity = self.tools["repo__read"].identity.split(":")[1]
        path = {"type": "string", "minLength": 1, "maxLength": 1024,
                "description": "Relative path inside the shared selection."}
        def tool(name, description, properties, required):
            schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
            return Tool(name, description, schema, "confirm", f"chat-edits-v1:{identity}:{name}", "checkout")
        self.edit_tools = {
            "repo__write": tool("repo__write", "Create a UTF-8 text file in the user's shared selection, creating missing "
                "folders. Set overwrite to replace an existing file. Waits for the user's approval.",
                {"path": path, "text": {"type": "string", "maxLength": 200000},
                 "overwrite": {"type": "boolean"}}, ["path", "text"]),
            "repo__edit": tool("repo__edit", "Replace exact text in a UTF-8 file in the user's shared selection. "
                "old_text must match once unless replace_all is true. Read the file first. Waits for the user's approval.",
                {"path": path, "old_text": {"type": "string", "minLength": 1, "maxLength": 100000},
                 "new_text": {"type": "string", "maxLength": 100000}, "replace_all": {"type": "boolean"}},
                ["path", "old_text", "new_text"]),
        }
        if self.is_folder:
            self.edit_tools["repo__shell"] = tool("repo__shell", f"Run a {SHELL} command on the user's computer with the "
                "shared folder as the working directory. Returns exit code and bounded output. Waits for the user's approval.",
                {"command": {"type": "string", "minLength": 1, "maxLength": 8000},
                 "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 600}}, ["command"])
        self.tools.update(self.edit_tools)

    def _create_folders(self, target, *, base=None):
        if not self.is_folder:
            return
        current = base or self.root
        for part in target.relative_to(current).parts[:-1]:
            # Hold the validated parent so a link cannot redirect the new folder outside the selection.
            with open_target(current, True) as parent:
                try:
                    if os.name == "nt":
                        os.mkdir(current / part)
                    else:
                        os.mkdir(part, mode=0o700 if base else 0o755, dir_fd=parent)
                except FileExistsError:
                    pass
                except OSError:
                    raise ValueError(f"Could not create the folder {part!r} inside the shared selection.") from None
            current = current / part

    def edit_version(self, path):
        """Fingerprint the reviewed file using the same checked path and size limits as the edit."""
        return sha256(read_text(self._target(path)).encode("utf-8")).hexdigest()

    def invoke(self, tool, arguments):
        if tool.name not in self.edit_tools:
            return super().invoke(tool, arguments)
        try:
            if tool.name == "repo__shell":
                return run_command(arguments["command"], self.root, arguments.get("timeout_seconds", 120))
            label = arguments["path"]
            target = self._target(label)
            if tool.name == "repo__write":
                data = arguments["text"].encode("utf-8")
                self._create_folders(target)
                write_bytes(target, data, create_only=not arguments.get("overwrite", False))
                return {"path": label, "written": True, "bytes": len(data)}
            text = read_text(target)
            old, new = arguments["old_text"], arguments["new_text"]
            if old not in text and "\r\n" in text and "\r\n" not in old:
                old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
            count = text.count(old)
            if count == 0:
                raise Unchanged("old_text was not found. Read the file and copy the exact text.")
            if count > 1 and not arguments.get("replace_all"):
                raise Unchanged(f"old_text matches {count} times. Add surrounding text or set replace_all.")
            write_bytes(target, text.replace(old, new).encode("utf-8"), create_only=False, expected=text.encode("utf-8"))
            return {"path": label, "edited": True, "replacements": count}
        except ValueError as exc:
            # Path checks and refused writes fail before any byte changes. OSError during a write still
            # propagates, so the harness reports that outcome as uncertain.
            return {"error": str(exc), "changed": False}
