"""Install and reinstall a built Novex wheel in a disposable uv tool directory and user home."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--previous", type=Path, help="Optional earlier release to test an upgrade.")
    args = parser.parse_args()
    wheels = [(args.previous or args.wheel).resolve(), args.wheel.resolve()]
    if not all(path.is_file() and path.suffix == ".whl" for path in wheels):
        parser.error("Supply paths to local wheel files.")
    with TemporaryDirectory(prefix="novex-install-") as directory:
        root = Path(directory)
        home, tools, bin_dir = root / "Novex home", root / "tools", root / "bin"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("VOICE_AGENT_", "NOVEX_"))}
        env.update(NOVEX_HOME=str(home), UV_TOOL_DIR=str(tools), UV_TOOL_BIN_DIR=str(bin_dir))
        exe = bin_dir / ("novex.exe" if os.name == "nt" else "novex")
        for index, wheel in enumerate(wheels):
            subprocess.run(["uv", "tool", "install", "--force", "--python", sys.executable, str(wheel)],
                           cwd=root, env=env, check=True)
            subprocess.run([str(exe), "--help"], cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)
            subprocess.run([str(exe), "init"], cwd=root, env=env, check=True)
            settings, profile = home / ".env", home / "config.json"
            if index == 0:
                if "VOICE_AGENT_TOKEN=" not in settings.read_text(encoding="utf-8"):
                    raise RuntimeError("No generated service credential.")
                skill = next((home / "skills").glob("*/SKILL.md"))
                skill.write_text("Personal instructions", encoding="utf-8")
                profile.write_text(json.dumps({"name": "Personal"}), encoding="utf-8")
                files = {path: path.read_bytes() for path in (settings, profile, skill)}
            elif any(path.read_bytes() != previous for path, previous in files.items()):
                raise RuntimeError("Installation replaced user configuration.")
        print("Verified packaged CLI, bundled skills and preservation of credentials and settings.")


if __name__ == "__main__":
    main()
