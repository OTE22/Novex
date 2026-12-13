"""Copy a trusted legacy checkout to one Novex home, with explicit conflict and journal checks."""
from contextlib import ExitStack, closing
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from dotenv import dotenv_values

from voice_agent.config import AgentConfig
from voice_agent.home import novex_home, prepare_home, project_home
from voice_agent.infrastructure.workers.lease import dispatcher_lease


def _checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").digest()


def _regular(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"Expected a regular, unlinked file at {path.name}.")
    return path


def _snapshot(source, target):
    """Use SQLite's backup protocol so committed WAL content and all journal tables migrate together."""
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old, \
            closing(sqlite3.connect(target)) as new:
        old.execute("BEGIN")
        tables = [row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        if "sessions" in tables and old.execute(
                "SELECT 1 FROM sessions WHERE status NOT IN ('ready','done','failed','ended','cancelled') LIMIT 1"
        ).fetchone():
            raise ValueError("Resolve outstanding sessions before migrating.")
        if "jobs" in tables and old.execute(
                "SELECT 1 FROM jobs WHERE json_extract(result, '$.status') = 'running' LIMIT 1"
        ).fetchone():
            raise ValueError("Finish running sandbox jobs before migrating.")
        old.backup(new)
        if new.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError(f"SQLite integrity check failed for {source.name}.")
        totals = {}
        for table in tables:
            if not re.fullmatch(r"\w+", table):
                raise ValueError("Unexpected table name in the source database.")
            sql = f'SELECT count(*) FROM "{table}"'
            count = old.execute(sql).fetchone()[0]
            if new.execute(sql).fetchone()[0] != count:
                raise ValueError(f"Record count mismatch for {table}.")
            totals[table] = count
        return totals


def _settings(checkout):
    """Preserve the operator's credential and rebase profile-relative paths before changing the working directory."""
    source = _regular(checkout / ".env")
    settings = dotenv_values(source, interpolate=False, encoding="utf-8-sig")
    if not settings.get("VOICE_AGENT_TOKEN"):
        raise ValueError("The legacy .env has no service token.")
    if settings.get("VOICE_AGENT_DATABASE_URL"):
        raise ValueError("An external database is configured. Use its existing connection instead of importing SQLite.")
    data = (checkout / (settings.get("VOICE_AGENT_DATA") or ".voice-agent")).resolve()
    if data != checkout / ".voice-agent":
        raise ValueError("Expected an unlinked .voice-agent directory in the selected checkout.")
    profile = settings.get("VOICE_AGENT_CONFIG")
    generated = {}
    env = source.read_text(encoding="utf-8-sig")
    if profile:
        path = (checkout / profile).absolute()
        if not path.resolve().is_relative_to(checkout):
            raise ValueError("The old profile must be inside the trusted checkout.")
        try:
            raw = json.loads(_regular(path).read_text(encoding="utf-8-sig"))
            AgentConfig.model_validate(raw)
        except ValueError:
            raise ValueError("The legacy profile failed validation.") from None
        for field in ("workspace_folder", "skills_dir"):
            if raw.get(field):
                raw[field] = str((path.parent / raw[field]).resolve())
        generated["config.json"] = json.dumps(raw, ensure_ascii=False, indent=2) + "\n"
    for key, new in (("VOICE_AGENT_CONFIG", "config.json"), ("VOICE_AGENT_DATA", "data")):
        if settings.get(key):
            env, matches = re.subn(r"(?m)^[ \t]*(?:export[ \t]+)?" + key + r"[ \t]*=.*$", key + "=" + new, env)
            if matches != 1:
                raise ValueError(f"Expected one assignment for {key}.")
    generated[".env"] = env
    return generated


def _inventory(checkout, home):
    files = {}
    data = checkout / ".voice-agent"
    for source, prefix in ((data, "data"), (checkout / ".novex/wiki", project_home(checkout, home).relative_to(home) / "wiki")):
        if not source.exists():
            continue
        if source.resolve() != source or not source.is_dir():
            raise ValueError("The legacy runtime or wiki redirects outside its folder.")
        for path in source.rglob("*"):
            if path.resolve() != path:
                raise ValueError("Resolve linked legacy entries before migration.")
            if path.is_dir():
                continue
            rel = path.relative_to(source)
            target = Path(prefix) / rel
            if source == data:
                if path.name == "launch.sqlite3" or path.name.endswith(
                        (".dispatcher", ".dispatcher-journal", ".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal")):
                    continue
                if rel.parts[0] in {"provider-keys", "evaluations", "sessions"}:
                    target = Path("credentials" if rel.parts[0] == "provider-keys" else rel.parts[0], *rel.parts[1:])
                elif len(rel.parts) == 1 and path.suffix == ".log":
                    target = Path("logs") / rel
            files[target.as_posix()] = _regular(path)
    client = Path.home() / ".voice-agent-client/terminal.sqlite3"
    if client.exists() and home == Path.home().resolve() / ".novex":
        files["memory/terminal.sqlite3"] = _regular(client)
    return files


def migrate_home(checkout, *, apply=False):
    """Preview or install a verified, non-overwriting snapshot. Original files stay available for rollback."""
    checkout, home = Path(checkout).resolve(strict=True), novex_home()
    if home.is_relative_to(checkout) or checkout.is_relative_to(home):
        raise ValueError("Choose a checkout separate from the Novex home.")
    generated = _settings(checkout)
    files = _inventory(checkout, home)
    names = [*files, *generated]
    if "data/harness.sqlite3" not in files:
        raise ValueError("No legacy harness.sqlite3 in that checkout.")
    conflicts = [key for key in names if (home / key).exists() or (home / key).resolve() != home / key]
    result = {"home": str(home), "project": str(project_home(checkout)), "files": len(names),
              "existing_skills": len(list((home / "skills").glob("*/SKILL.md"))), "conflicts": conflicts,
              "applied": False}
    if not apply:
        return result
    if conflicts:
        raise ValueError("Destination files already exist. No changes made. Preview conflicts without --apply.")
    prepare_home(home)
    with ExitStack() as guards:
        for key in ("data/harness.sqlite3", "data/sandbox/jobs.sqlite3"):
            if key in files:
                guards.enter_context(dispatcher_lease(files[key]))
        if files != _inventory(checkout, home) or generated != _settings(checkout):
            raise ValueError("Legacy inventory changed. Retry after stopping the old runtime.")
        stage = Path(guards.enter_context(TemporaryDirectory(prefix=".migration-", dir=home)))
        counts = {}
        for key, source in files.items():
            path = stage / key
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if source.suffix == ".sqlite3":
                counts[key] = _snapshot(source, path)
            else:
                shutil.copyfile(source, path)
                if _checksum(path) != _checksum(source):
                    raise ValueError("Copy verification failed.")
            path.chmod(0o600)
        for key, value in generated.items():
            (stage / key).write_text(value, encoding="utf-8")
            (stage / key).chmod(0o600)
        # Publish the token last. Hard-linking from the same volume refuses any concurrent replacement.
        for key in names:
            dest = home / key
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if dest.resolve() != dest:
                raise ValueError("Refusing a redirected destination.")
            os.link(stage / key, dest)
        return {**result, "applied": True, "counts": counts}
