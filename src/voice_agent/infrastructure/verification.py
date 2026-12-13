"""Run a shared folder's checks in a disposable Docker container, away from the user's real files."""
from fnmatch import fnmatch
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
from tempfile import mkdtemp
from threading import Lock
from time import monotonic
from uuid import uuid4

from voice_agent.infrastructure.chat_edits import run_process
from voice_agent.home import novex_home

# Folders that are rebuilt by tools, belong to the service, or hold version-control internals.
SKIPPED_FOLDERS = {".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache",
                   ".mypy_cache", ".ruff_cache", ".tox", ".voice-agent", ".idea", ".next", ".turbo", ".parcel-cache"}
# Files that commonly hold credentials never enter the container.
SECRET_FILES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.kdbx", "id_rsa*", "id_ed25519*",
                "id_ecdsa*", ".npmrc", ".pypirc", ".netrc", "credentials*.json", "*.tfstate", "*.tfvars")
KEEP_FILES = (".env.example", ".env.sample", ".env.template")
MAX_FILES, MAX_BYTES = 20000, 300 * 1024 * 1024
BUILD_SECONDS = 1800


class VerifyRefused(ValueError):
    """The request cannot run; nothing was started."""


def _secret(name):
    return name not in KEEP_FILES and any(fnmatch(name.lower(), pattern) for pattern in SECRET_FILES)


def copy_project(root, dest, extra_exclude=()):
    """Copy the shared folder's regular files, skipping links, tool caches, the service data and credential files."""
    home = novex_home()
    if Path(root).resolve().is_relative_to(home):
        raise VerifyRefused("The Novex home cannot be copied into a sandbox.")
    files = size = 0
    stack = [(Path(root), Path(dest))]
    while stack:
        source, target = stack.pop()
        target.mkdir(exist_ok=True)
        with os.scandir(source) as entries:
            for entry in entries:
                name = entry.name
                if any(fnmatch(name, pattern) for pattern in extra_exclude):
                    continue
                info = entry.stat(follow_symlinks=False)
                if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if name not in SKIPPED_FOLDERS and Path(entry.path).absolute() != home:
                        stack.append((Path(entry.path), target / name))
                elif entry.is_file(follow_symlinks=False) and not _secret(name):
                    files += 1
                    size += info.st_size
                    if files > MAX_FILES or size > MAX_BYTES:
                        raise VerifyRefused("The shared folder is too large to verify (over 20,000 files or 300 MB "
                                            "after exclusions). Add large folders to verify.exclude.")
                    shutil.copyfile(entry.path, target / name)
    return files, size


def _inside(dest, path):
    parts = PurePosixPath(str(path).replace("\\", "/")).parts
    if not parts or str(path).startswith(("/", "\\")) or any(p in {"..", ""} or ":" in p for p in parts):
        raise VerifyRefused(f"Use a relative path inside the shared folder: {path!r}.")
    return Path(dest).joinpath(*parts)


def apply_changes(dest, edits=(), files=()):
    """Apply candidate edits and whole files to the copy only, so a change can be checked before it is proposed."""
    for change in files:
        target = _inside(dest, change["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(change["text"], encoding="utf-8", newline="")
    for change in edits:
        target = _inside(dest, change["path"])
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise VerifyRefused(f"Cannot edit {change['path']} in the copy: it is missing or not UTF-8 text.") from None
        old, new = change["old_text"], change["new_text"]
        if old not in text and "\r\n" in text:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        if text.count(old) != 1:
            raise VerifyRefused(f"old_text must match exactly once in {change['path']}; it matches {text.count(old)} times.")
        target.write_text(text.replace(old, new), encoding="utf-8", newline="")
    return len(edits) + len(files)


def _remove(path):
    """Delete a scratch folder, clearing read-only flags that copied files may carry on Windows."""
    def unlock(function, name, _):
        os.chmod(name, stat.S_IWRITE)
        function(name)
    if os.path.isdir(path):
        shutil.rmtree(path, onerror=unlock)


class DockerVerifier:
    """Builds a cached dependency image and runs named checks on a copy of the shared folder.

    Runs use ``--network none`` unless the profile allows network, drop all capabilities, forbid privilege
    escalation, and bound memory, CPU and process count. The real folder is never mounted: a filtered copy
    is mounted read-only and copied into the container's own filesystem, so a check cannot change the
    user's files and credential files never enter it. Docker must be running; there is no fallback to the host.
    """

    def __init__(self, config, scratch, docker="docker"):
        self.config = config
        self.scratch = Path(scratch)
        self.docker = docker
        self.locks = {}
        self.lock = Lock()

    def schema(self):
        names = sorted(self.config.commands)
        path = {"type": "string", "minLength": 1, "maxLength": 1024}
        return {"type": "object", "additionalProperties": False, "properties": {
            "check": {"type": "string", "enum": names, "description": "A configured check: " + ", ".join(
                f"{n} ({self.config.commands[n]})" for n in names)},
            "command": {"type": "string", "minLength": 1, "maxLength": 2000,
                        "description": "A POSIX shell command to run instead of a configured check, such as one test file."},
            "edits": {"type": "array", "maxItems": 20, "description": "Candidate exact-text edits applied to the copy only.",
                      "items": {"type": "object", "additionalProperties": False, "required": ["path", "old_text", "new_text"],
                                "properties": {"path": path, "old_text": {"type": "string", "minLength": 1, "maxLength": 100000},
                                               "new_text": {"type": "string", "maxLength": 100000}}}},
            "files": {"type": "array", "maxItems": 20, "description": "Candidate whole files written to the copy only.",
                      "items": {"type": "object", "additionalProperties": False, "required": ["path", "text"],
                                "properties": {"path": path, "text": {"type": "string", "maxLength": 200000}}}},
        }}

    def _docker(self, *args, timeout=60):
        return subprocess.run([self.docker, *args], capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def available(self):
        try:
            return self._docker("version", "--format", "{{.Server.Version}}", timeout=20).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def image_tag(self, root):
        manifests = {}
        for name in self.config.setup_files:
            path = _inside(root, name)
            manifests[name] = sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if not self.config.setup and not self.config.setup_files:
            return self.config.image, manifests
        key = json.dumps([self.config.image, self.config.setup, manifests], sort_keys=True)
        return "novex-verify:" + sha256(key.encode()).hexdigest()[:16], manifests

    def prepare(self, root):
        """Return the image to run, building it once per base image, setup commands and manifest contents."""
        tag, manifests = self.image_tag(root)
        with self.lock:
            lock = self.locks.setdefault(tag, Lock())
        with lock:
            if self._docker("image", "inspect", tag).returncode == 0:
                return tag, None
            if tag == self.config.image:
                if not self.config.network:
                    return None, f"Image {tag} is unavailable locally. Preload it with docker pull {tag}."
                pulled = self._docker("pull", tag, timeout=BUILD_SECONDS)
                return (tag, None) if pulled.returncode == 0 else (None, pulled.stdout[-3000:] + pulled.stderr[-3000:])
            context = Path(mkdtemp(prefix="build-", dir=self.scratch))
            try:
                for name, digest in manifests.items():
                    if digest:
                        target = context / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(_inside(root, name), target)
                lines = [f"FROM {self.config.image}", "WORKDIR /work", "COPY . /work/"]
                lines += ["RUN " + command for command in self.config.setup]
                (context / "Dockerfile").write_text("\n".join(lines) + "\n", encoding="utf-8")
                built = run_process([self.docker, "build", "--label", "novex.verify=1", "-t", tag, str(context)],
                                    None, dict(os.environ), BUILD_SECONDS)
            finally:
                _remove(context)
            return (tag, None) if built["exit_code"] == 0 and not built["timed_out"] else (None, built["output"])

    def run(self, root, arguments):
        check, command = arguments.get("check"), arguments.get("command")
        if bool(check) == bool(command):
            raise VerifyRefused("Choose either check or command.")
        if check and check not in self.config.commands:
            raise VerifyRefused("Choose one of the configured checks: " + ", ".join(sorted(self.config.commands)) + ".")
        script = self.config.commands[check] if check else command
        if not self.available():
            raise VerifyRefused("Docker is not running, so nothing was verified. Start Docker Desktop and retry; "
                                "Novex never falls back to running checks on this computer.")
        self.scratch.mkdir(parents=True, exist_ok=True)
        started = monotonic()
        image, failure = self.prepare(root)
        if image is None:
            return {"passed": False, "stage": "setup", "output": failure,
                    "detail": "Building the verification image failed. Check verify.image and verify.setup."}
        copy = Path(mkdtemp(prefix="run-", dir=self.scratch))
        name = "novex-verify-" + uuid4().hex[:12]
        try:
            files, size = copy_project(root, copy, self.config.exclude)
            changed = apply_changes(copy, arguments.get("edits", ()), arguments.get("files", ()))
            if "," in str(copy):
                raise VerifyRefused("The service data folder path contains a comma, which Docker mounts cannot use.")
            args = [self.docker, "run", "--rm", "--pull=never", "--name", name, "--label", "novex.verify=1",
                    "--network", "bridge" if self.config.network else "none",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
                    "--memory", f"{self.config.memory_mb}m", "--memory-swap", f"{self.config.memory_mb}m",
                    "--cpus", str(self.config.cpus), "-e", "HOME=/tmp", "-e", "CI=1",
                    "--mount", f"type=bind,source={copy},target=/src,readonly",
                    image, "sh", "-c", "mkdir -p /work && cp -a /src/. /work/ && cd /work && " + script]
            result = run_process(args, None, dict(os.environ), self.config.timeout_seconds,
                                 on_timeout=lambda: self._docker("rm", "-f", name, timeout=60))
        finally:
            _remove(copy)
        return {"check": check or "custom", "command": script, "passed": result["exit_code"] == 0 and not result["timed_out"],
                "exit_code": result["exit_code"], "timed_out": result["timed_out"],
                "seconds": round(monotonic() - started, 1), "output": result["output"],
                "sandbox": {"image": image, "network": "on" if self.config.network else "off", "files": files,
                            "bytes": size, "candidate_changes": changed}}
