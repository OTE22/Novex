"""Signed device requests, regional isolation, quotas and worker takeover through the real harness."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from time import time, sleep
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from voice_agent.bootstrap import build_agent
from voice_agent.infrastructure.persistence.sessions import SessionStore
from voice_agent.presentation.api import create_app
from voice_agent.regional import RegionalAccess, RegionalPolicy


@pytest.fixture
def regional(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    policy = RegionalPolicy(tenant="org", workspace="project", region="eu", issuer="https://issuer.example",
                            audience="api", client_id="app", origin="https://app.example", user_commands=3,
                            grants=[dict(subject=subject, device=device, role=role) for subject, device, role in
                                    [("alice", "pc", "approver"), ("alice", "laptop", "member"),
                                     ("alice", "phone", "viewer"), ("bob", "browser", "member")]],
                            endpoints=["http://localhost/chat/completions"],
                            agent=dict(user_skills=False, retention_days=7, budget={"session_tokens": 2000},
                                       model=dict(url="http://localhost/chat/completions", model="fixture")))
    def headers(sub="alice", device="pc", **extra):
        now = int(time())
        claims = dict(iss=policy.issuer, aud="api", client_id="app", sub=sub, jti=uuid4().hex,
                      iat=now, exp=now+120, tenant_id="org", device_id=device, workspace_id="project", region="eu")
        token = jwt.encode({**claims, **extra}, key, algorithm="RS256", headers={"typ": "at+jwt"})
        return {"Authorization": "Bearer " + token}
    db = tmp_path / "regional.db"
    h = build_agent(policy.agent, database=db, config_dir=tmp_path, regional_workspace=policy.binding)
    h.model = SimpleNamespace(respond=lambda *_: {"content": "done"})
    access = RegionalAccess(policy, key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
                            h.store)
    yield h, access, headers
    h.store.close()


def test_workspace_isolation_role_revoke_and_quota(regional):
    h, access, headers = regional
    with TestClient(create_app(h, {}, worker=False, regional=access), base_url="https://app.example") as api:
        a, b, laptop = headers(), headers("bob", "browser"), headers(device="laptop")
        for changes in ({"region": "us"}, {"tenant_id": "org2"}, {"workspace_id": "other"}, {"device": "unknown"}):
            assert api.get("/sessions", headers=headers(**changes)).status_code == 403
        for changes in ({"iss": "wrong"}, {"aud": "wrong"}, {"exp": 1}, {"exp": int(time()) + 5000}):
            assert api.get("/sessions", headers=headers(**changes)).status_code == 401
        payload = {"timezone": "UTC", "command_id": "one"}
        state = api.post("/sessions", headers=a, json=payload).json()
        path = "/sessions/" + state["id"]
        assert api.get(path, headers=b).status_code == 404
        assert api.get(path, headers=laptop).json() == state
        assert api.post("/sessions", headers=headers(device="phone"), json=payload).status_code == 403
        assert api.post(path+"/decisions", headers=laptop, json=dict(action="approve", revision=0, command_id="x")).status_code == 403
        assert api.post("/configuration/model", headers=a, json={"model": "other"}).status_code == 403
        assert api.put(path+"/cursor?sequence=1", headers=laptop).json() == {"sequence": 1}
        assert api.put(path+"/cursor?sequence=0", headers=laptop).json() == {"sequence": 1}
        assert api.put(path+"/cursor?sequence=2", headers=laptop).status_code == 409
        assert api.get(path+"/cursor", headers=a).json() == {"sequence": 0}
        assert api.delete("/devices/laptop", headers=a).status_code == 200
        assert api.get(path, headers=laptop).status_code == 403
        for key, status in (("two", 200), ("three", 200), ("four", 409), ("one", 200)):
            assert api.post("/sessions", headers=a, json={**payload, "command_id": key}).status_code == status
        assert api.post("/sessions", headers=b, json=payload).json()["id"] != state["id"]
        assert api.post("/auth/login", json={"token": a["Authorization"][7:]},
                        headers={"origin": "https://app.example"}).status_code == 200
        assert api.get(path).json() == state
        assert api.post("/sessions", json=payload, headers={"origin": "https://evil.example"}).status_code == 403


def test_lease_exclusion_and_recovery(regional):
    h, access, _ = regional
    with pytest.raises(ValueError, match="different workspace"):
        SessionStore(h.store.path, workspace=("other", 3, 5))
    peer = SessionStore(h.store.path, workspace=access.policy.binding)
    sid = h.start("user", "UTC", "start")["id"]
    h.turn("user", sid, "hello", 0, "turn")
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda s: s.coordination.claim(), [peer, h.store]))
        (job, token), = [c for c in claims if c]
        with peer._connection(write=True) as db:
            db.execute("UPDATE worker_claims SET expires=0")
        next_job, current = peer.coordination.claim()
        assert token != current
        assert not h.store.advance("user", job[1], job[1]["sequence"], "late", lease=token)
        h.store.coordination.release(sid, token)
        assert not peer.coordination.claim()
        state = next_job[1]
        state.update(status="executing", pending={"id":"call", "policy":"confirm", "tool":"send"})
        assert peer.advance("user", state, state["sequence"], "tool_started", lease=current)
        h.store.recover()
        assert h.get("user", sid)["status"] == "executing"
        peer.coordination.release(sid, current)
        h.store.recover()
        assert h.get("user", sid)["status"] == "uncertain"
        assert not h.store.coordination.claim()
    finally:
        peer.close()


def test_live_regional_dispatch(regional):
    h, access, headers = regional
    with TestClient(create_app(h, {}, regional=access), headers=headers()) as api:
        state = api.post("/sessions", json=dict(timezone="UTC", command_id="start")).json()
        path = "/sessions/" + state["id"]
        body = dict(text="hello", revision=0, command_id="task")
        first = api.post(path+"/turns", json=body)
        assert first.json()["status"] == "queued"
        for _ in range(100):
            if api.get(path).json()["status"] == "done":
                break
            sleep(.05)
        assert api.get(path).json()["message"] == "done"
        assert api.post(path+"/turns", json=body).json() == first.json()
        assert api.get("/health/ready").status_code == 200


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_PG"), reason="requires disposable PostgreSQL")
def test_two_regional_replicas_use_one_journal(regional, tmp_path, monkeypatch):
    import psycopg
    from psycopg import sql
    from voice_agent.regional import create_regional_service
    _, access, headers = regional
    schema = "region_" + uuid4().hex
    database = os.environ["HARNESS_TEST_PG"]
    with psycopg.connect(database) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    separator = "&" if "?" in database else "?"
    monkeypatch.setenv("VOICE_AGENT_DATABASE_URL", database + separator + "options=-csearch_path%3D" + schema)
    key = tmp_path / "issuer.pem"
    key.write_bytes(access.key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    path = tmp_path / "policy.json"
    path.write_text(access.policy.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("NOVEX_REGIONAL_POLICY", str(path))
    monkeypatch.setenv("NOVEX_ISSUER_KEY", str(key))
    monkeypatch.setenv("NOVEX_REGION", "wrong")
    with pytest.raises(ValueError, match="region mismatch"):
        create_regional_service()
    monkeypatch.setenv("NOVEX_REGION", "eu")
    calls = []
    def respond(*args, **kwargs):
        calls.append(1)
        return {"content": "complete"}
    monkeypatch.setattr("voice_agent.infrastructure.llm.chat.ChatModel.respond", respond)
    with TestClient(create_regional_service(), base_url=access.policy.origin, headers=headers()) as first, \
            TestClient(create_regional_service(), base_url=access.policy.origin, headers=headers(device="laptop")) as second:
        created = first.post("/sessions", json={"timezone":"UTC", "command_id":"id"}).json()
        session = "/sessions/" + created["id"]
        payload = dict(text="hello", revision=0, command_id="once")
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda c: c.post(session+"/turns", json=payload).json(), [first, second]))
        assert receipts[0] == receipts[1] and receipts[0]["status"] == "queued"
        for _ in range(50):
            state = second.get(session).json()
            if state["status"] == "done":
                break
            sleep(.1)
        assert state["message"] == "complete" and calls == [1]
        assert first.put("/quality/consent?enabled=true&revision=0").json()["enabled"]
        feedback = second.post(session+"/turns", json=dict(text="/rate bad بطيء", revision=state["revision"],
                                                          command_id="feedback")).json()
        assert feedback["learning_result"]["reason"] == "speed"
        assert len(first.get(session+"/events").json()) == feedback["sequence"]
        assert first.get("/health/ready").status_code == second.get("/health/ready").status_code == 200
