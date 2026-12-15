"""Regression checks for local search, cold caches and active project boundaries."""
import json
import os
from threading import Event
from time import time_ns
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from voice_agent.application.harness.knowledge import ranked
from voice_agent.application.harness.retrieval import rank
from voice_agent.bootstrap import build_harness
from voice_agent.config import AgentConfig
from voice_agent.home import novex_home
from voice_agent.infrastructure.embeddings import OllamaEmbeddings
from voice_agent.infrastructure.observability.opik import OpikExporter
from voice_agent.infrastructure.persistence.vectors import VectorIndex
from voice_agent.presentation.cli.render import wiki_display
from voice_agent.presentation.cli.terminal import run_terminal


def provider():
    def embed(texts, *, query, timeout):
        rows = [[1, 0] if any(word in text for word in ("car", "automobile")) else [0, 1] for text in texts]
        return rows, len(texts) * 3
    fake = Mock(model="offline")
    fake.fingerprint.return_value = "mock:v1"
    fake.embed.side_effect = embed
    return fake


def test_hybrid_vs_keyword_incremental_cache_restart_and_model_change(tmp_path):
    fake = provider()
    index = VectorIndex(tmp_path, fake, 0.55)
    entries = {"repair": "maintain an automobile", "pasta": "boil water"}
    query = "car broken"
    assert rank(query, entries.items()) == []
    names, info = ranked(entries, [], query, index)
    assert names == ["repair"] and info["stats"]["embedded"] == 2
    assert info["matches"][0]["similarity"] == 1
    assert fake.embed.call_count == 2
    assert index.search(entries, query)[1]["cached"] == 2
    assert fake.embed.call_count == 2
    assert all(s.encode() not in index.path.read_bytes() for s in [query, *entries.values()])
    index = VectorIndex(tmp_path, fake, 0.55)
    assert index.search(entries, query)[1]["cached"] == 2
    entries["repair"] = "replace a roof"
    scores, stats = index.search(entries, query)
    assert scores == {} and stats["cached"] == stats["embedded"] == 1
    del entries["repair"]
    assert index.search(entries, query)[0] == {}
    fake.fingerprint.return_value = "mock:v2"
    assert index.search(entries, query)[1]["embedded"] == 1
    assert index.search(entries, "", action="rebuild")[1]["embedded"] == 1
    assert index.search(entries, "", action="status")[1]["pending"] == 0


def test_exact_keyword_wins_and_batches_are_bounded(tmp_path):
    assert rank("what is 2+2", [("clean-code", "Code is readable")]) == []
    fake = provider()
    index = VectorIndex(tmp_path, fake, 0.55)
    entries = {str(i): "automobile" for i in range(50)}
    entries["car"] = "irrelevant"
    names, info = ranked(entries, ["car"], "car", index)
    assert names[0] == "car" and info["matches"][0]["exact"]
    assert info["stats"]["embedded"] == 32 and info["stats"]["pending"] == 19
    assert index.search(entries, "car")[1]["pending"] == 0
    assert index.search({"long": "b" * 1800 + " automobile"}, "car")[0] == {"long": 1}


@pytest.mark.parametrize("bad", [[], [[0, 0]], [[float("nan")]], [[1], [2]], [["oops"]], [[0] * 5000]])
def test_malformed_vectors_preserve_keyword_ranking(tmp_path, bad):
    fake = provider()
    fake.embed.side_effect = None
    fake.embed.return_value = bad, 100
    index = VectorIndex(tmp_path, fake, 0.55)
    names, info = ranked({"good": "ok"}, ["good"], "good", index)
    assert names == ["good"] and info["stats"]["mode"] == "keyword"
    assert info["stats"]["problem"] and index.search({"good": "ok"}, "good")[0] == {}
    assert fake.embed.call_count == 1


def test_failed_or_corrupt_index_keeps_keyword_order_and_redacts_errors(tmp_path):
    fake = provider()
    fake.embed.side_effect = TimeoutError("private failure")
    index = VectorIndex(tmp_path, fake, 0.55)
    docs = {"alpha": "text"}
    names, info = ranked(docs, ["alpha"], "text", index)
    assert names == ["alpha"] and "private failure" not in str(info)
    index.path.write_bytes(b"corrupt sqlite")
    names, info = ranked(docs, ["alpha"], "text", VectorIndex(tmp_path, provider(), 0.55))
    assert names == ["alpha"] and info["stats"]["problem"] == "cache unavailable"


def test_local_transport_prefixes_and_no_redirects(tmp_path):
    calls = []
    def handle(request):
        assert request.url.host == "127.0.0.1" and request.url.port == 11434
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "nomic-embed-text:latest", "digest": "abc"}]})
        calls.append(json.loads(request.content)["input"][0])
        return httpx.Response(200, json={"embeddings": [[1, 2]], "prompt_eval_count": 4})
    local = OllamaEmbeddings("nomic-embed-text", transport=httpx.MockTransport(handle))
    index = VectorIndex(tmp_path, local, 0.55)
    scores, stats = index.search({"one": "first"}, "query")
    assert scores["one"] == pytest.approx(1) and stats["embedding_tokens"] == 8
    assert calls == ["search_document: one\nfirst", "search_query: query"]
    local.transport = httpx.MockTransport(lambda req: httpx.Response(302, headers={"location": "https://example.org"}))
    assert index.search({"one": "first"}, "next")[1]["mode"] == "keyword"
    with pytest.raises(ValueError):
        AgentConfig(embedding_model="external:cloud")


@pytest.fixture
def service(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"embedding_model": "nomic-embed-text", "chat_file_browsing": True,
                               "workspace_folder": "project"}))
    folder = tmp_path / "project"
    (folder / ".novex/wiki").mkdir(parents=True)
    (folder / ".novex/wiki/guide.md").write_text("# Automobile\nPrivate automobile repair instructions.")
    (folder / ".novex/wiki/invalid.md").write_text("password=private automobile")
    skill = novex_home() / "skills" / "repair"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\ndescription: Fix an automobile\n---\nsecret_body")
    h = build_harness(tmp_path / "data", cfg)
    h.skills.vectors.provider = provider()
    h.model = Mock()
    h.model.respond.return_value = {"content": "Done"}
    try:
        yield h, h.start("local", "UTC", "start")["id"], folder
    finally:
        h.store.close()


def send(h, sid, text, remote=False):
    key = uuid4().hex
    rev = h.get("local", sid)["revision"]
    receipt = h.submit("local", sid, text, rev, key, remote=remote)
    assert h.submit("local", sid, text, rev, key, remote=remote) == receipt
    assert h.dispatch_one()
    if h.get("local", sid)["status"] == "approved":
        assert h.dispatch_one()
    return h.get("local", sid)


def test_operator_commands_automatic_context_and_scope_switch(service, tmp_path):
    h, sid, folder = service
    start = send(h, sid, "/knowledge")
    assert "1 available" in wiki_display(start)
    assert json.loads(start["message"])["wiki"]["stats"]["pending"] == 1
    assert not h.skills.vectors.provider.embed.called
    for op in ("rebuild", "status"):
        report = json.loads(send(h, sid, "/knowledge " + op)["message"])
        assert report["skill"]["stats"]["pending"] == report["wiki"]["stats"]["pending"] == 0
    result = send(h, sid, "/knowledge search car")
    assert "repair" in wiki_display(result) and "@team/guide.md" in wiki_display(result)
    assert "cosine 1.000" in wiki_display(result)
    assert json.loads(send(h, sid, "/wiki search car")["message"])["pages"] == ["@team/guide.md"]
    assert "repair" in send(h, sid, '/tool skill__search {"query":"car"}')["message"]
    h.model.respond.assert_not_called()
    state = send(h, sid, "car")
    assert state["retrieval"]["selected_skills"] == ["repair"]
    assert state["retrieval"]["wiki_semantic_selected"] == 1
    prompt = json.dumps(h.model.respond.call_args.args[0])
    assert "secret_body" not in prompt and "Private automobile" not in prompt
    assert "password=private" not in str(h.skills.vectors.provider.embed.call_args_list)
    explain = send(h, sid, "/knowledge explain")
    assert "repair" in wiki_display(explain) and "guide.md" in wiki_display(explain)
    assert send(h, sid, "/knowledge rebuild", remote=True)["status"] == "failed"
    other = tmp_path / "other"
    (other / ".novex").mkdir(parents=True)
    (other / ".novex/settings.json").write_text('{"disable_skills":["repair"]}')
    h.share_repository("local", sid, str(other), h.get("local", sid)["revision"], "switch")
    assert "No model selection" in wiki_display(send(h, sid, "/knowledge explain"))
    assert "No matching" in wiki_display(send(h, sid, "/knowledge search car"))
    assert "knowledge__inspect" not in {t["name"] for t in h.tools("local", sid)}
    with pytest.raises(ValueError):
        h.submit("local", sid, "/knowledge search", h.get("local", sid)["revision"], "wrong")


def test_terminal_renders_completed_search_beside_activity(service, monkeypatch, capsys):
    h, sid, _ = service
    path = "/sessions/" + sid
    events, rendered = [], [Event(), Event()]

    def request(url, body=None):
        if url == "/configuration":
            return {}
        if url == path:
            return h.get("local", sid)
        if url.startswith(path + "/events?after="):
            cursor = int(url.rsplit("=", 1)[1])
            if events and cursor == events[-1]["state"]["sequence"]:
                rendered[len(events) - 1].set()
                return []
            return [event for event in events if event["state"]["sequence"] > cursor]
        if url == path + "/progress":
            return {}
        assert url == path + "/turns" and body["text"].startswith("/knowledge ")
        receipt = h.submit("local", sid, body["text"], body["revision"], body["command_id"])
        assert h.dispatch_one() and h.dispatch_one()
        events.append({"kind": "tool_completed", "state": h.get("local", sid)})
        return receipt

    commands = iter(["/knowledge status", "/knowledge search car", "/exit"])

    def respond(prompt):
        command = next(commands)
        if command != "/knowledge status":
            # The prompt was already open when the previous tool completed and advanced the revision.
            assert rendered[1 if command == "/exit" else 0].wait(6)
        return command

    monkeypatch.setattr("builtins.input", respond)
    run_terminal(request, sid, "UTC")
    output = capsys.readouterr().out
    assert "pending" in output and output.count("cosine 1.000") == 2
    assert "@team/guide.md" in output and "knowledge__inspect" in output


def test_retrieval_metadata_in_opik_without_content(service):
    h, sid, _ = service
    exporter = OpikExporter("http://127.0.0.1:5173/api/v1/private/traces/batch")
    h.exporter = exporter
    exporter._put = Mock()
    send(h, sid, "/knowledge search car")
    spans = [c.args[1] for c in exporter._put.call_args_list if c.args[0] == "spans"]
    assert spans[-1]["metadata"]["wiki_embedded"] == 1 and "guide.md" not in str(spans)
    state = send(h, sid, "car")
    span = exporter.model_call(state, time_ns())
    assert span["metadata"]["skill_semantic_selected"] == 1
    assert "wiki_elapsed_ms" in span["metadata"] and "skill_embedding_tokens" in span["metadata"]
    assert "guide.md" not in str(span)


@pytest.mark.skipif(os.environ.get("HARNESS_TEST_EMBEDDINGS") != "1", reason="requires local Ollama with nomic-embed-text")
def test_local_semantic_recall_vs_keywords(tmp_path):
    index = VectorIndex(tmp_path, OllamaEmbeddings("nomic-embed-text"), AgentConfig().embedding_threshold)
    docs = {"mobile": "Responsive website CSS layout for smartphones and small screens",
            "vehicle": "Auto mechanic maintenance and automobile engine repair",
            "database": "SQL schema migrations, relational data and transactions"}
    cases = [("make the site work on a phone", "mobile"), ("how to fix my car", "vehicle"),
             ("SQL", "database"), ("mobile", "mobile")]
    # Load the model with the explicit indexing budget. Test normal query latency and ranking separately.
    _, built = index.search(docs, "", action="rebuild")
    assert built["mode"] == "hybrid" and built["embedded"] == len(docs), built
    keyword_hits = hybrid_hits = 0
    for query, expected in cases:
        lexical = rank(query, docs.items())
        names, info = ranked(docs, lexical, query, index)
        assert info["stats"]["mode"] == "hybrid" and info["stats"]["cached"] == len(docs), info["stats"]
        keyword_hits += lexical[:1] == [expected]
        hybrid_hits += names[:1] == [expected]
    assert hybrid_hits == 4 and hybrid_hits > keyword_hits
