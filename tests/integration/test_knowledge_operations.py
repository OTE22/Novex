"""Regression checks for document conversion, recovery, external inputs and approved model routes."""
import json
import os
from pathlib import Path
from uuid import uuid4
import zlib

import pytest

from voice_agent.domain.knowledge.models import KnowledgeConfig
from voice_agent.infrastructure.chat_files import ChatFileRegistry, select_path
from voice_agent.infrastructure.knowledge.adapters import ApprovedSources
from voice_agent.infrastructure.knowledge.pdf import _convert, pdf_tools


def sample_pdf(pixels=None):
    """Build a synthetic PDF with selectable text or a raster-only equivalent."""
    if pixels is None:
        resource = b"/Font << /F1 5 0 R >>"
        body = b"BT /F1 32 Tf 20 55 Td (ORCHID 4321) Tj ET"
        asset = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    else:
        resource = b"/XObject << /Im 5 0 R >>"
        body = b"q 360 0 0 120 0 0 cm /Im Do Q"
        data = zlib.compress(pixels)
        asset = (b"<< /Type /XObject /Subtype /Image /Width 1080 /Height 360 /ColorSpace /DeviceGray "
                 b"/BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n" % len(data) +
                 data + b"\nendstream")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 360 120] /Resources << " +
               resource + b" >> /Contents 4 0 R >>",
               b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream", asset]
    pdf = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    start = len(pdf)
    pdf += b"xref\n0 6\n0000000000 65535 f \n"
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return pdf + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start


def test_text_pdf_and_scan_use_local_converters(tmp_path, monkeypatch):
    from time import monotonic
    tools = pdf_tools()
    if not all(tools.values()):
        pytest.skip("Requires Poppler and English Tesseract")
    document = tmp_path / "example.pdf"
    document.write_bytes(sample_pdf())
    adapter = ApprovedSources(ChatFileRegistry(None, select_path(str(tmp_path))), KnowledgeConfig())
    desc, = adapter.discover(document.name)
    assert desc["local_pdf_tools"] == tools
    assert "ORCHID 4321" in adapter.acquire(desc)[1]
    data = _convert(tools["pdftoppm"], ["-gray", "-singlefile", "-scale-to", "1080", document.name],
                    str(tmp_path), monotonic() + 30, 500000)
    assert data.startswith(b"P5") and len(data) > 1080 * 360
    document.write_bytes(sample_pdf(data[-1080 * 360:]))
    desc, = adapter.discover(document.name)
    raw, text, _ = adapter.acquire(desc)
    assert "ORCHID 4321" in text and b"ORCHID" not in raw
    monkeypatch.setenv("NOVEX_TESSERACT", "relative/tesseract")
    with pytest.raises(ValueError, match="changed"):
        adapter.acquire(desc)


def test_extensionless_docs_and_missing_captions(tmp_path, monkeypatch):
    from voice_agent.infrastructure.knowledge import adapters
    (tmp_path / "README").write_text("hello")
    (tmp_path / "executable").write_text("skip")
    adapter = ApprovedSources(ChatFileRegistry(None, select_path(str(tmp_path))), KnowledgeConfig())
    desc, = adapter.discover(".")
    assert adapter.acquire(desc)[1] == "hello"
    desc, = adapter.discover("https://youtu.be/abcdefghijk")
    monkeypatch.setattr(adapters, "fetch", lambda *a: b'{"captionTracks":[]}')
    with pytest.raises(ValueError, match="VTT"):
        adapter.acquire(desc)


@pytest.mark.parametrize("provider,host", [
    ("openrouter", "openrouter.ai"), ("nvidia", "integrate.api.nvidia.com"),
    ("openai", "api.openai.com"), ("deepseek", "api.deepseek.com"),
    ("ollama", "127.0.0.1"), ("vllm", "127.0.0.1"), ("sglang", "127.0.0.1")])
def test_model_route_stays_pinned_without_fallback_or_tools(provider, host, tmp_path, monkeypatch):
    from urllib.parse import urlsplit
    import httpx
    from voice_agent.application.knowledge.ingestion import KnowledgeExtractor
    from voice_agent.bootstrap import build_agent
    from voice_agent.config import AgentConfig
    from voice_agent.infrastructure.knowledge.adapters import protect

    config = AgentConfig(chat_file_browsing=True, model=provider + "/fixture", fallbacks=["groq/other"])
    h = build_agent(config, config_dir=tmp_path, database=tmp_path / "sessions.db")
    calls = []

    def reply(url, **kwargs):
        request = kwargs["json"]
        calls.append(url)
        assert urlsplit(url).hostname == host
        assert request["model"] == "fixture" and "tools" not in request
        if len(calls) == 2:
            raise httpx.ReadTimeout("Unavailable")
        extract = dict(title="Route", summary="Sample", claims=[dict(text="Ready", quote="Ready", line=1)],
                       concepts=[], entities=[], questions=[], contradictions=[], relationships=[])
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": json.dumps(extract)}}]})

    monkeypatch.setattr(httpx, "post", reply)
    try:
        primary = h.model.providers[0]
        if primary.config.token_env:
            monkeypatch.setenv(primary.config.token_env, "fake-route-token")
        destination, model = h.knowledge.provider()
        h.model.providers = h.model.providers[::-1]
        assert "fake-route-token" not in str(destination)
        extractor = KnowledgeExtractor(model, protect)
        assert extractor.extract("Ready")[0].title == "Route"
        with pytest.raises(httpx.ReadTimeout):
            extractor.extract("Ready")
        assert calls == [destination["endpoint"]] * 2
    finally:
        h.store.close()


@pytest.mark.skipif(os.environ.get("HARNESS_TEST_PUBLIC_SOURCES") != "1", reason="public HTTPS opt-in")
@pytest.mark.parametrize("url,marker", [
    ("https://example.com/", "Example Domain"),
    ("https://github.com/octocat/Hello-World", "Hello World")])
def test_public_example_sources(url, marker):
    adapter = ApprovedSources(None, KnowledgeConfig())
    desc, = adapter.discover(url)
    raw, text, revision = adapter.acquire(desc)
    assert marker.casefold() in text.casefold() and revision and raw


def test_large_batch_stays_bounded_and_incremental(tmp_path, monkeypatch):
    from voice_agent.bootstrap import build_agent
    from voice_agent.config import AgentConfig
    from voice_agent.infrastructure.llm.chat import ChatModel
    from tests.integration.test_compiled_knowledge import ingest, view

    project = tmp_path / "project"
    project.mkdir()
    for i in range(40):
        (project / f"entry-{i}.md").write_text(f"Record {i}")
    cfg = AgentConfig(chat_file_browsing=True, workspace_folder="project", model="ollama/fixture",
                      knowledge={"workers": 3, "max_sources": 40})
    h = build_agent(cfg, config_dir=tmp_path, database=tmp_path / "jobs.sqlite3")
    calls = []

    def respond(self, messages, tools):
        line = json.loads(messages[-1]["content"])[0][1]
        calls.append(line)
        return {"content": json.dumps(dict(title=line, summary=line, claims=[dict(text=line, quote=line, line=1)],
                                           concepts=["Directory"], entities=[], questions=[],
                                           contradictions=[], relationships=[]))}

    monkeypatch.setattr(ChatModel, "respond", respond)
    try:
        sid = h.start("local", "UTC", uuid4().hex)["id"]
        job = ingest(h, sid)["jobs"][0]
        assert job["status"] == "complete" and job["metrics"]["peak_workers"] <= 3
        assert len(view(h, sid).page("concepts/directory").sources) == 40
        (project / "entry-13.md").write_text("Updated record")
        replay = ingest(h, sid)["jobs"][0]
        assert replay["metrics"]["duplicates"] == 39 and len(calls) == 41
        assert view(h, sid).page("concepts/directory").revision == 2
    finally:
        h.store.close()
