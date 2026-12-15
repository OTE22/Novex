"""Content-addressed copies of files before and after each approved edit, so a session can rewind them."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

from voice_agent.infrastructure.chat_edits import write_bytes
from voice_agent.infrastructure.chat_files import open_target

MAX_BYTES = 5_000_000


class FileCheckpoints:
    """Stores file versions under ``<data>/checkpoints/<session>/<sha256>`` and restores them on rewind.

    Only edits made through repo__write and repo__edit are captured; shell commands are not. A missing
    file is recorded as None, so rewinding a created file deletes it. Reads and writes refuse links and
    special files, like the edit tools. The session record keeps the hashes; this store keeps the bytes.
    """

    def __init__(self, root):
        self.root = Path(root)

    def _dir(self, sid):
        if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid):
            raise ValueError("Invalid session ID.")
        return self.root / sid

    @staticmethod
    def read(target):
        """Return the file's bytes, None when it does not exist; refuse folders, links and large files."""
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("Only regular files up to 5 MB have checkpoints.")
        with open_target(Path(target), False) as stream:
            return stream.read(MAX_BYTES + 1)

    @staticmethod
    def digest(target):
        data = FileCheckpoints.read(target)
        return None if data is None else sha256(data).hexdigest()

    def capture(self, sid, target):
        """Keep the file's current bytes and return their hash, or None when the file does not exist."""
        data = self.read(target)
        if data is None:
            return None
        digest = sha256(data).hexdigest()
        folder = self._dir(sid)
        blob = folder / digest
        if not blob.exists():
            folder.mkdir(parents=True, exist_ok=True)
            partial = folder / f".{uuid4().hex}.tmp"
            partial.write_bytes(data)
            os.replace(partial, blob)
        return digest

    def content(self, sid, digest):
        """The stored bytes for ``digest``, or None when the copy is missing or damaged."""
        try:
            data = (self._dir(sid) / digest).read_bytes()
        except (OSError, ValueError):
            return None
        return data if sha256(data).hexdigest() == digest else None

    def restore(self, sid, target, digest):
        """Put back the version with this hash; None deletes a file that an edit created."""
        target = Path(target)
        if digest is None:
            if self.read(target) is not None:
                os.remove(target)
            return
        data = (self._dir(sid) / digest).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError("A checkpoint copy is damaged; nothing was restored for this file.")
        target.parent.mkdir(parents=True, exist_ok=True)
        write_bytes(target, data, create_only=False)

    def forget(self, sid):
        try:
            shutil.rmtree(self._dir(sid), ignore_errors=True)
        except ValueError:
            pass
