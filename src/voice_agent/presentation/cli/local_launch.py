"""Connect a terminal to its installed checkout without reading the caller's local files."""
from contextlib import closing
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from time import monotonic, sleep

from dotenv import dotenv_values


LOCAL_URL = "http://127.0.0.1:8765"


def installed_checkout():
    source = Path(__file__).resolve()
    for root in source.parents:
        if (root / "src/voice_agent/presentation/cli/local_launch.py") == source and (root / "pyproject.toml").is_file():
            return root
    return None


def launch_root():
    """The source checkout when running from one, else the Novex home that ``novex init`` prepares."""
    from voice_agent.home import novex_home
    return installed_checkout() or novex_home()


def client_settings(root):
    values = dotenv_values(root / ".env", interpolate=False) if root and (root / ".env").is_file() else {}
    saved_url = (values.get("VOICE_AGENT_URL") or LOCAL_URL).rstrip("/")
    base = (os.environ.get("VOICE_AGENT_URL") or saved_url).rstrip("/")
    token = os.environ.get("VOICE_AGENT_TOKEN") or (values.get("VOICE_AGENT_TOKEN") if base == saved_url else None)
    return base, token


def public_url(root):
    """The operator's public HTTPS origin from the environment or the checkout's .env, or None."""
    from voice_agent.config import public_origin
    values = dotenv_values(root / ".env", interpolate=False) if root and (root / ".env").is_file() else {}
    return public_origin(os.environ.get("VOICE_AGENT_PUBLIC_URL") or values.get("VOICE_AGENT_PUBLIC_URL"))


def open_in_browser(request, base, session=None, launch=True, public=None):
    """Open the web workspace signed in through a two-minute, single-use link; never put the token in a URL.

    The link is minted by the service at ``base``; with a public origin it opens there instead, so a phone or
    another computer reaches the same service through the operator's domain.
    """
    import webbrowser
    link = request("/auth/link", {"session": session} if session else {})
    url = (public or base).rstrip("/") + link["path"]
    return url, bool(launch and webbrowser.open(url))


def qr_text(url):
    """Render a URL as a QR code for the terminal, so a phone can open a sign-in link by scanning it."""
    import io
    import segno
    out = io.StringIO()
    try:
        "\u2588\u2580\u2584".encode(sys.stdout.encoding or "ascii")
        compact = True
    except (LookupError, UnicodeError):
        compact = False
    # Half-block characters keep the code square and small; a console that cannot print them gets ANSI colours.
    segno.make(url, error="m").terminal(out=out, compact=compact, border=2)
    return out.getvalue()


def show_link(url, opened, public, qr=False):
    """Describe where a sign-in link went: opened in the browser, printed, or printed with a QR code."""
    if opened:
        return f"Opened {public or url.split('/auth/')[0]} in your browser; it stays signed in for 30 days."
    lines = []
    if qr:
        lines.append(qr_text(url))
        if not public:
            lines.append("Your phone cannot open 127.0.0.1. Set VOICE_AGENT_PUBLIC_URL to your HTTPS address first; "
                         "see the README section 'Open Novex at your own domain'.")
    lines.append(f"Open this link within two minutes (it works once):\n{url}")
    return "\n".join(lines)


def _listening():
    try:
        with socket.create_connection(("127.0.0.1", 8765), timeout=1):
            return True
    except (ConnectionRefusedError, TimeoutError):
        return False


def ensure_local_service(root):
    """Reuse the shared service or start one detached worker under the checkout or the Novex home."""
    if _listening():
        return
    from voice_agent.home import novex_home
    home = root.resolve() == novex_home().resolve()
    # A checkout keeps its data beside the code; an installed Novex keeps it in its home.
    data = root / ("data" if home else ".voice-agent")
    data.mkdir(parents=True, exist_ok=True)
    log = data / "service.log"
    with closing(sqlite3.connect(data / "launch.sqlite3", timeout=40)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        if _listening():
            return
        env = {key: value for key, value in dotenv_values(root / ".env", interpolate=False).items() if value is not None}
        env.update(os.environ)
        if home and "VOICE_AGENT_CONFIG" not in env and (root / "config.json").is_file():
            env["VOICE_AGENT_CONFIG"] = str(root / "config.json")
        kwargs = ({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True})
        with log.open("ab") as output:
            process = subprocess.Popen([sys.executable, "-I", "-m", "voice_agent.cli", "serve", "--no-access-log",
                                        "--data", str(data)],
                                       cwd=root, env=env, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, **kwargs)
        deadline = monotonic() + 30
        while monotonic() < deadline:
            if _listening():
                return
            if process.poll() is not None:
                break
            sleep(0.2)
    raise RuntimeError(f"Local service did not start. See {log}.")
