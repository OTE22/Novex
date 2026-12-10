"""Persist operator-entered API keys for the exact provider route on the service host."""
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile


def key_file(directory, name, provider):
    route = json.dumps([name, provider.base_url.rstrip("/"), provider.token_env]).encode()
    return Path(directory) / (sha256(route).hexdigest() + ".key")


def read_key(path):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    if os.name == "nt":
        import win32crypt
        _, data = win32crypt.CryptUnprotectData(data, None, None, None, 1)
    return data.decode("ascii")


def write_key(path, value):
    data = value.encode("ascii")
    if os.name == "nt":
        import win32crypt
        data = win32crypt.CryptProtectData(data, "Novex provider key", None, None, None, 1)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
