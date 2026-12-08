"""Guest command, bounded artifact collector and filename validation."""
import json
import re
from pathlib import Path


# Bound stdout inside the guest before transferring any output to the worker.
RUN = ('ulimit -f 128; mkdir -p /tmp/artifacts && cd /tmp/artifacts || exit 1; '
       'python -I -c "$1" > /tmp/output 2>&1; status=$?; python -I -c "$2" "$status" "$3"')
COLLECT = """import base64,json,os,sys
result={"exit_code":int(sys.argv[1]),"output":open("/tmp/output","rb").read(8000).decode(errors="replace")}
names=json.loads(sys.argv[2])
if names:
    files=[]
    for name in names:
        if os.path.islink(name) or not os.path.isfile(name):
            raise ValueError("Requested artifact unavailable")
        with open(name,"rb") as stream:
            data=stream.read(65537)
        if len(data)>65536:
            raise ValueError("Artifact exceeds 64 KiB")
        files.append({"name":name,"base64":base64.b64encode(data).decode()})
    result["artifacts"]=files
print(json.dumps(result))
"""


def filenames(names):
    if len(names)>4 or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}",n) for n in names):
        raise ValueError("Use up to four simple artifact filenames.")
    return json.dumps(names)


def bash_guest(command, snapshot):
    script = Path(__file__).with_name("workspace_guest.py").read_text(encoding="utf-8")
    return ["python", "-I", "-c", script], json.dumps({"command": command, "snapshot": snapshot}).encode()
