"""Operator-invoked terminal filesystem, Git and clipboard commands."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from voice_agent.domain.entities.conversation_turn import MAX_TURN_CHARACTERS


def git(root, *args):
    result = subprocess.run(["git", "--no-pager", "--no-optional-locks", "--literal-pathspecs", *args],
                            cwd=root, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Git command failed.")
    return result.stdout


def working_diff(root, path=""):
    scope = ["--", path] if path else ["--"]
    chunks = []
    for label, args in (("Staged", ["diff", "--cached"]), ("Unstaged", ["diff"])):
        diff = git(root, *args, "--no-ext-diff", "--no-textconv", *scope)
        if diff:
            chunks.append(label + "\n" + diff)
    files = git(root, "ls-files", "--others", "--exclude-standard", *scope)
    if files:
        chunks.append("Untracked filenames\n" + files)
    return "\n".join(chunks)


def transcript(state):
    chunks = ["# " + state.get("name", "Session " + state["id"])]
    for message in state["history"]:
        chunks.extend(["## " + message["role"].capitalize(), message.get("content") or ""])
        for call in message.get("tool_calls", []):
            chunks.append(json.dumps(call["function"], ensure_ascii=False))
    return "\n\n".join(chunks) + "\n"


def apply_response(root, state, check):
    """Apply one Git patch from the last assistant answer to the operator's local checkout."""
    latest = next((m["content"] for m in reversed(state["history"]) if m["role"] == "assistant" and m.get("content")), "")
    blocks = re.findall(r"(?ms)^```(?:diff|patch)[ \t]*\r?\n(.+?)^```[ \t]*$", latest)
    patch = blocks[0] if len(blocks) == 1 else latest
    if not patch.startswith(("diff --git ", "--- ")):
        raise ValueError("The latest assistant answer must contain a single unified Git patch.")
    if git(root, "rev-parse", "--is-inside-work-tree").strip() != "true":
        raise ValueError("Run apply inside a Git working tree.")
    args = ["git", "apply", "--whitespace=nowarn"]
    if check:
        args.append("--check")
    checkout = Path(git(root, "rev-parse", "--show-toplevel").strip())
    result = subprocess.run([*args, "-"], cwd=checkout, input=patch.rstrip("\n") + "\n", capture_output=True,
                            encoding="utf-8", timeout=30)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Git could not apply this patch.")


def clipboard(text):
    if sys.platform == "win32":
        program, args, encoding = "clip.exe", [], "utf-16le"
    elif sys.platform == "darwin":
        program, args, encoding = "pbcopy", [], "utf-8"
    elif shutil.which("wl-copy"):
        program, args, encoding = "wl-copy", [], "utf-8"
    else:
        program, args, encoding = "xclip", ["-selection", "clipboard"], "utf-8"
    executable = shutil.which(program)
    if not executable:
        raise ValueError(f"Clipboard helper {program} is unavailable.")
    subprocess.run([executable, *args], input=text.encode(encoding), check=True, timeout=10)


IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
MAX_IMAGES, IMAGE_BYTES = 4, 2 * 1024 * 1024


class TerminalWorkspace:
    """Tracks client-local working directories, unsent file mentions and images attached to the next message,
    by harness session."""

    def __init__(self):
        self.directories = {}
        self.mentions = {}
        self.images = {}

    def attach(self, sid, value):
        """Queue an image file for the session's next message; returns the queued images."""
        target = (self.root(sid) / Path(value.strip().strip("\"'")).expanduser()).resolve(strict=True)
        media = IMAGE_TYPES.get(target.suffix.lower())
        if not target.is_file() or not media:
            raise ValueError("Attach a PNG, JPEG or WebP image file.")
        queued = self.images.setdefault(sid, [])
        if len(queued) >= MAX_IMAGES:
            raise ValueError(f"Attach at most {MAX_IMAGES} images to one message.")
        with target.open("rb") as source:
            data = source.read(IMAGE_BYTES + 1)
        if not data or len(data) > IMAGE_BYTES:
            raise ValueError(f"{target.name} is empty or larger than 2 MiB.")
        import base64
        queued.append({"media_type": media, "data": base64.b64encode(data).decode(), "name": target.name})
        return queued

    def root(self, sid):
        return self.directories.get(sid, Path.cwd())

    def change(self, sid, value):
        target = (self.root(sid) / value).resolve(strict=True)
        if not target.is_dir():
            raise ValueError("Choose a directory.")
        self.directories[sid] = target
        self.mentions.pop(sid, None)
        return target

    def mention(self, sid, value):
        root = self.root(sid)
        target = (root / value).resolve(strict=True)
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError("Choose a regular text file inside the terminal workspace.")
        with target.open("rb") as source:
            data = source.read(MAX_TURN_CHARACTERS + 1)
        if len(data) > MAX_TURN_CHARACTERS:
            raise ValueError("File is too large for one harness turn.")
        body = f"\n\nFile {target.relative_to(root)}\n" + data.decode("utf-8-sig")
        if len(body) >= MAX_TURN_CHARACTERS:
            raise ValueError("File is too large for one harness turn.")
        self.mentions[sid] = body

    def compose(self, sid, text):
        body = text + self.mentions.get(sid, "")
        if len(body) > MAX_TURN_CHARACTERS:
            raise ValueError(f"The prompt and attachment exceed the {MAX_TURN_CHARACTERS}-character turn limit.")
        return body

    def write_new(self, sid, filename, content):
        target = self.root(sid) / filename
        with target.open("x", encoding="utf-8") as output:
            output.write(content)
        return target
