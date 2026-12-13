"""Bounded local PDF conversion with optional page-level OCR and no shell or service credentials."""
from importlib.util import find_spec
import os
from pathlib import Path
import re
import subprocess
import sys
from subprocess import DEVNULL, PIPE, Popen
from tempfile import TemporaryDirectory
from threading import Timer
from time import monotonic

from voice_agent.domain.knowledge.models import SourceRejected


def _installed(name, locations):
    override = os.environ.get("NOVEX_" + name.upper())
    if override:
        locations = [Path(override)]
    for candidate in locations:
        if candidate.is_absolute() and candidate.is_file():
            path = candidate.resolve(strict=True)
            if path.name.casefold() == name + (".exe" if os.name == "nt" else ""):
                return str(path)
    return None


def pdf_tools():
    """Use fixed installation locations or explicit operator paths. Never search a checkout or PATH."""
    if os.name == "nt":
        home = Path.home()
        roots = [home / "anaconda3/Library/bin", home / "miniconda3/Library/bin",
                 Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "poppler/Library/bin",
                 Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Tesseract-OCR"]
        suffix = ".exe"
    else:
        roots = [Path("/usr/bin"), Path("/usr/local/bin"), Path("/opt/homebrew/bin")]
        suffix = ""
    tools = {name: _installed(name, [root / (name + suffix) for root in roots])
             for name in ("pdfinfo", "pdftotext", "pdftoppm", "tesseract")}
    if not (tools["pdfinfo"] and tools["pdftotext"]) and find_spec("pypdf"):
        tools["pypdf"] = sys.executable
    return tools


def _convert(binary, args, directory, deadline, limit):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("PDF conversion deadline exceeded.")
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    env.update(HOME=directory, TMP=directory, TEMP=directory, TMPDIR=directory,
               OMP_THREAD_LIMIT="1", LC_ALL="C", PATH=str(Path(binary).parent))
    with Popen([binary, *args], cwd=directory, env=env, stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL,
               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        watchdog = Timer(remaining, process.kill)
        watchdog.start()
        try:
            data = process.stdout.read(limit + 1)
            if len(data) > limit:
                process.kill()
                raise ValueError("PDF output exceeds the approved size.")
            status = process.wait()
            if monotonic() >= deadline:
                raise TimeoutError("PDF conversion deadline exceeded.")
            if status:
                raise ValueError("Local PDF conversion failed.")
            return data
        finally:
            watchdog.cancel()


def extract_pdf(raw, *, limit, timeout, tools):
    """Use text where available and OCR only blank pages. Fail closed on incomplete conversion."""
    if not raw.startswith(b"%PDF-") or len(raw) > limit:
        raise ValueError("Invalid or oversized PDF.")
    end = monotonic() + timeout
    with TemporaryDirectory(prefix="novex-pdf-") as directory:
        source = "source.pdf"
        Path(directory, source).write_bytes(raw)
        if not tools["pdfinfo"] or not tools["pdftotext"]:
            if not tools.get("pypdf"):
                raise SourceRejected("Install Poppler or pypdf for PDF support.")
            # Keep existing text-only installations working under the same watchdog.
            reader = ("from pypdf import PdfReader\nimport sys\n"
                      "doc = PdfReader('source.pdf', strict=True)\n"
                      "if doc.is_encrypted or len(doc.pages) > 100: sys.exit(1)\n"
                      "for page in doc.pages:\n"
                      "    sys.stdout.buffer.write(((page.extract_text() or '') + '\\n').encode())")
            return _convert(sys.executable, ["-I", "-c", reader], directory, end, limit).decode()
        info = _convert(tools["pdfinfo"], [source], directory, end, 64000)
        pages = re.search(rb"(?m)^Pages:\s+(\d+)", info)
        if (not pages or not 1 <= int(pages[1]) <= 100 or
                not re.search(rb"(?m)^Encrypted:\s+no\b", info)):
            raise ValueError("Use an unencrypted PDF with at most 100 pages.")
        text = _convert(tools["pdftotext"], ["-enc", "UTF-8", source, "-"], directory, end, limit)
        sections = text.decode("utf-8-sig").split("\f")
        count = int(pages[1])
        if len(sections) < count:
            raise ValueError("Incomplete PDF text.")
        result, total = [], 0
        for i in range(count):
            page = sections[i].strip()
            if not page:
                if not tools["pdftoppm"] or not tools["tesseract"]:
                    raise SourceRejected("Install Poppler and Tesseract to read scanned pages.")
                number = str(i + 1)
                image = _convert(tools["pdftoppm"], ["-gray", "-scale-to", "1800", "-f", number, "-l",
                                                     number, "-singlefile", source], directory, end, 4000000)
                Path(directory, "scan.pgm").write_bytes(image)
                page = _convert(tools["tesseract"], ["scan.pgm", "stdout", "-l", "eng", "--psm", "6"],
                                directory, end, limit - total).decode("utf-8-sig").strip()
            total += len(page.encode()) + 1
            if total > limit:
                raise ValueError("PDF text exceeds the approved size.")
            result.append(page)
        return "\n".join(result)
