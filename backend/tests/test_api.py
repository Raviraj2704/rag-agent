"""API tests: health/observability, auth, ingestion, retrieval, isolation, chat, rate limits."""
import json
import logging
import os
import time

import jwt as pyjwt
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from tests.conftest import LLM_LOG, PASSWORD, make_pdf, parse_sse, wait_until_ready

SECRET = os.environ["JWT_SECRET"]
REFUND_TEXT = "The refund window is 30 days from delivery. Refund requests need an order number."


def upload(client, user, name="policy.txt", content=REFUND_TEXT, mime="text/plain"):
    data = content.encode() if isinstance(content, str) else content
    response = client.post("/api/v1/documents", files={"file": (name, data, mime)}, headers=user["headers"])
    assert response.status_code == 202, response.text
    return response.json()


def ready_doc(client, user, **kwargs):
    doc = upload(client, user, **kwargs)
    done = wait_until_ready(client, user["headers"], doc["id"])
    assert done["status"] == "ready", done
    return done


def chat(client, user, message, **extra):
    response = client.post("/api/v1/chat", json={"message": message, **extra}, headers=user["headers"])
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


# ======================= health + observability =======================
def test_health_probes(client):
    assert client.get("/health").json() == {"status": "ok", "database": "up"}
    assert client.get("/health/live").json() == {"status": "ok"}
    ready = client.get("/health/ready").json()
    assert ready["status"] == "ok" and "release" in ready and ready["environment"] == "test"


def test_request_id_is_generated_and_propagated(client):
    generated = client.get("/health/live").headers["x-request-id"]
    assert len(generated) >= 8
    assert client.get("/health/live", headers={"X-Request-ID": "trace-abc-12345"}).headers["x-request-id"] == "trace-abc-12345"
    # unsafe ids (log injection) are replaced
    assert client.get("/health/live", headers={"X-Request-ID": "bad id\twith spaces"}).headers["x-request-id"] != "bad id\twith spaces"


def test_unhandled_error_returns_clean_json_with_request_id_and_cors(client):
    from app.main import app

    def boom():
        raise RuntimeError("secret internal detail")

    if not any(getattr(r, "path", "") == "/__boom" for r in app.routes):
        app.add_api_route("/__boom", boom, methods=["GET"])
    response = client.get("/__boom", headers={"Origin": "http://localhost:5173"})
    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "Internal server error" and "secret" not in response.text
    assert body["request_id"] == response.headers["x-request-id"]
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"  # browser can read the error


def test_database_outage_returns_503(client):
    from app.main import app, get_db

    def broken():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    app.dependency_overrides[get_db] = broken
    try:
        response = client.get("/health")
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code == 503 and "unavailable" in response.json()["detail"].lower()
    assert client.get("/health").status_code == 200


def test_access_log_records_status_and_request_id(client, caplog):
    with caplog.at_level(logging.INFO, logger="observability"):
        response = client.get("/api/v1/documents")  # no token -> 401
    records = [r for r in caplog.records if getattr(r, "path", None) == "/api/v1/documents"]
    assert records and records[-1].status == 401 and records[-1].method == "GET"
    assert records[-1].request_id == response.headers["x-request-id"]


def test_json_formatter_and_sentry_scrubbing():
    from app.observability import JsonFormatter, scrub_event

    record = logging.LogRecord("api", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    record.request_id = "abc"
    record.status = 200
    parsed = json.loads(JsonFormatter().format(record))
    assert parsed["msg"] == "hello world" and parsed["request_id"] == "abc" and parsed["status"] == 200 and parsed["level"] == "INFO"

    event = {
        "request": {
            "headers": {"Authorization": "Bearer secret", "User-Agent": "x"},
            "data": {"password": "hunter2"},
            "cookies": {"a": "b"},
            "query_string": "q=secret",
        },
        "user": {"id": "1", "email": "a@b.c", "ip_address": "1.2.3.4"},
    }
    clean = scrub_event(event)
    assert clean["request"]["headers"]["Authorization"] == "[redacted]" and clean["request"]["headers"]["User-Agent"] == "x"
    assert "data" not in clean["request"] and "cookies" not in clean["request"] and "query_string" not in clean["request"]
    assert clean["user"] == {"id": "1"}


def test_sentry_is_off_without_dsn_and_configured_safely_with_one(monkeypatch):
    import sentry_sdk

    import app.observability as obs

    assert obs.init_sentry() is False
    captured, reported = {}, []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr(sentry_sdk, "capture_exception", lambda exc: reported.append(exc))
    monkeypatch.setattr(obs.obs_settings, "sentry_dsn", "https://public@example.invalid/1")
    assert obs.init_sentry() is True
    assert captured["send_default_pii"] is False and captured["before_send"] is obs.scrub_event
    assert captured["environment"] == "test"
    obs._capture(RuntimeError("boom"))
    assert len(reported) == 1


# ======================= auth =======================
def test_register_login_me(client, make_user):
    user = make_user("Ravi")
    me = client.get("/api/v1/auth/me", headers=user["headers"]).json()
    assert me["email"] == user["email"] and me["name"] == "Ravi"
    login = client.post("/api/v1/auth/login", json={"email": user["email"].upper(), "password": PASSWORD})
    assert login.status_code == 200 and login.json()["token_type"] == "bearer"


def test_register_validation_and_duplicates(client, make_user):
    user = make_user()
    dup = client.post("/api/v1/auth/register", json={"email": user["email"], "password": PASSWORD}, headers={"X-Forwarded-For": "10.50.0.1"})
    assert dup.status_code == 409
    assert client.post("/api/v1/auth/register", json={"email": "a@example.com", "password": "short"}).status_code == 422
    assert client.post("/api/v1/auth/register", json={"email": "not-an-email", "password": PASSWORD}).status_code == 422


def test_login_failures_are_generic(client, make_user):
    user = make_user()
    wrong = client.post("/api/v1/auth/login", json={"email": user["email"], "password": "wrong-password"})
    unknown = client.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"})
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()


def test_login_lockout_after_repeated_failures(client, make_user):
    user = make_user()
    for i in range(8):
        r = client.post("/api/v1/auth/login", json={"email": user["email"], "password": "bad-password"}, headers={"X-Forwarded-For": f"9.9.{i}.1"})
        assert r.status_code == 401
    locked = client.post("/api/v1/auth/login", json={"email": user["email"], "password": PASSWORD}, headers={"X-Forwarded-For": "9.9.99.1"})
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) > 0


def test_token_security(client, make_user):
    user = make_user()
    me = "/api/v1/auth/me"
    assert client.get("/api/v1/documents").status_code == 401
    assert client.get("/api/v1/documents", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert client.get(me, headers={"Authorization": f"Bearer {user['refresh']}"}).status_code == 401  # refresh != access
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": user["access"]}).status_code == 401  # access != refresh
    claims = {"sub": user["id"], "type": "access", "tv": 0}
    forged = pyjwt.encode({**claims, "exp": int(time.time()) + 600}, "wrong-secret-wrong-secret-wrong-secret", algorithm="HS256")
    expired = pyjwt.encode({**claims, "exp": int(time.time()) - 10}, SECRET, algorithm="HS256")
    ghost = pyjwt.encode({**claims, "sub": "00000000-0000-0000-0000-000000000000", "exp": int(time.time()) + 600}, SECRET, algorithm="HS256")
    for token in (forged, expired, ghost):
        assert client.get(me, headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": user["refresh"]}).status_code == 200


def test_logout_all_revokes_every_token(client, make_user):
    user = make_user()
    assert client.post("/api/v1/auth/logout-all", headers=user["headers"]).status_code == 204
    assert client.get("/api/v1/auth/me", headers=user["headers"]).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": user["refresh"]}).status_code == 401


def test_register_rate_limit_per_ip(client):
    for i in range(5):
        r = client.post("/api/v1/auth/register", json={"email": f"rl{i}-{time.time_ns()}@example.com", "password": PASSWORD}, headers={"X-Forwarded-For": "7.7.7.7"})
        assert r.status_code == 201
        from tests.conftest import _created_users

        _created_users.append(r.json()["user"]["id"])
    blocked = client.post("/api/v1/auth/register", json={"email": "late@example.com", "password": PASSWORD}, headers={"X-Forwarded-For": "7.7.7.7"})
    assert blocked.status_code == 429


# ======================= ingestion =======================
def test_upload_text_file_becomes_ready(client, make_user):
    user = make_user()
    done = ready_doc(client, user)
    assert done["page_count"] == 1 and done["chunk_count"] >= 1 and done["error"] is None
    listed = client.get("/api/v1/documents", headers=user["headers"]).json()
    assert [d["id"] for d in listed] == [done["id"]]


def test_upload_pdf_keeps_page_numbers(client, make_user):
    user = make_user()
    pdf = make_pdf(["Onboarding covers equipment for new hires.", REFUND_TEXT, "Shipping is free for orders over 50 dollars."])
    done = ready_doc(client, user, name="handbook.pdf", content=pdf, mime="application/pdf")
    assert done["page_count"] == 3
    hits = client.post("/api/v1/retrieve", json={"query": "refund window"}, headers=user["headers"]).json()
    assert hits[0]["page"] == 2 and hits[0]["filename"] == "handbook.pdf"


def test_upload_rejects_bad_files(client, make_user, monkeypatch):
    user = make_user()
    post = lambda name, data, mime="application/octet-stream": client.post(  # noqa: E731
        "/api/v1/documents", files={"file": (name, data, mime)}, headers=user["headers"]
    )
    assert post("virus.exe", b"MZ....").status_code == 415
    assert post("fake.pdf", b"this is not a pdf", "application/pdf").status_code == 415
    assert post("empty.txt", b"", "text/plain").status_code == 400
    import app.db as db

    monkeypatch.setattr(db.settings, "max_upload_mb", 1)
    assert post("big.txt", b"a" * (1024 * 1024 + 1), "text/plain").status_code == 413


def test_pdf_without_text_is_marked_failed(client, make_user):
    user = make_user()
    doc = upload(client, user, name="scan.pdf", content=make_pdf(["", ""]), mime="application/pdf")
    done = wait_until_ready(client, user["headers"], doc["id"])
    assert done["status"] == "failed" and "No extractable text" in done["error"]


def test_delete_document_removes_its_chunks(client, make_user):
    from app.db import Chunk, SessionLocal

    user = make_user()
    doc = ready_doc(client, user)
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Chunk).where(Chunk.document_id == doc["id"])) > 0
    assert client.delete(f"/api/v1/documents/{doc['id']}", headers=user["headers"]).status_code == 204
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Chunk).where(Chunk.document_id == doc["id"])) == 0
    assert client.get(f"/api/v1/documents/{doc['id']}", headers=user["headers"]).status_code == 404


# ======================= retrieval =======================
def test_hybrid_retrieval_exact_token_and_filters(client, make_user):
    user = make_user()
    a = ready_doc(client, user, name="manual.txt", content="Part number XJ-4471 is the replacement valve for the pump.")
    b = ready_doc(client, user, name="other.txt", content="Completely unrelated text about quarterly marketing plans.")
    hits = client.post("/api/v1/retrieve", json={"query": "XJ-4471", "k": 3}, headers=user["headers"]).json()
    assert hits[0]["filename"] == "manual.txt" and "keyword" in hits[0]["matched_by"]
    scoped = client.post("/api/v1/retrieve", json={"query": "XJ-4471", "document_ids": [b["id"]]}, headers=user["headers"]).json()
    assert all(h["filename"] == "other.txt" for h in scoped)
    assert a["id"] != b["id"]
    assert client.post("/api/v1/retrieve", json={"query": "a"}, headers=user["headers"]).status_code == 422


def test_ask_returns_cited_sources(client, make_user):
    user = make_user()
    ready_doc(client, user)
    out = client.post("/api/v1/ask", json={"question": "What is the refund window?"}, headers=user["headers"]).json()
    assert "refund window" in out["answer"].lower() and out["sources"] and any(s["cited"] for s in out["sources"])
    empty = client.post("/api/v1/ask", json={"question": "anything at all"}, headers=make_user()["headers"]).json()
    assert empty["sources"] == []


# ======================= isolation =======================
def test_users_cannot_see_each_others_data(client, make_user):
    alice, bob = make_user(), make_user()
    doc = ready_doc(client, alice)
    assert client.get("/api/v1/documents", headers=bob["headers"]).json() == []
    assert client.get(f"/api/v1/documents/{doc['id']}", headers=bob["headers"]).status_code == 404
    assert client.delete(f"/api/v1/documents/{doc['id']}", headers=bob["headers"]).status_code == 404
    assert client.post("/api/v1/retrieve", json={"query": "refund window"}, headers=bob["headers"]).json() == []
    assert client.post("/api/v1/retrieve", json={"query": "refund window", "document_ids": [doc["id"]]}, headers=bob["headers"]).json() == []
    assert client.get("/api/v1/search?q=refund", headers=bob["headers"]).json() == []
    events = chat(client, bob, "What is the refund policy?")
    sources = [e for e in events if e[0] == "sources"][0][1]["sources"]
    assert sources == []
    assert client.get(f"/api/v1/documents/{doc['id']}", headers=alice["headers"]).status_code == 200


def test_conversations_are_private(client, make_user):
    alice, bob = make_user(), make_user()
    cid = client.post("/api/v1/conversations", json={}, headers=alice["headers"]).json()["id"]
    url = f"/api/v1/conversations/{cid}"
    assert client.get(url, headers=bob["headers"]).status_code == 404
    assert client.patch(url, json={"title": "x"}, headers=bob["headers"]).status_code == 404
    assert client.delete(url, headers=bob["headers"]).status_code == 404
    assert client.post(f"{url}/messages", json={"message": "hi"}, headers=bob["headers"]).status_code == 404
    assert client.get("/api/v1/conversations", headers=bob["headers"]).json() == []
    assert client.get(url).status_code == 401


# ======================= chat =======================
def test_agent_chat_streams_steps_tokens_and_citations(client, make_user):
    user = make_user()
    ready_doc(client, user)
    events = chat(client, user, "What is the refund policy?")
    names = [e[0] for e in events]
    assert names[0] == "status" and "token" in names and names[-2:] == ["sources", "done"]
    assert any(e[0] == "status" and e[1].get("tool") == "search_documents" for e in events)
    sources = [e for e in events if e[0] == "sources"][0][1]["sources"]
    assert sources[0]["cited"] is True and sources[0]["filename"] == "policy.txt"
    assert events[-1][1]["fallback"] is False


def test_agent_uses_calculator_and_handles_small_talk(client, make_user):
    user = make_user()
    events = chat(client, user, "please calc the total")
    assert events[-1][1]["used_tools"] == ["calculator"]
    events = chat(client, user, "hello")
    assert events[-1][1]["used_tools"] == [] and events[-1][0] == "done"


def test_agent_failure_falls_back_to_simple_rag(client, make_user):
    user = make_user()
    ready_doc(client, user)
    events = chat(client, user, "boom what is the refund window")
    assert events[-1][0] == "done" and events[-1][1]["fallback"] is True
    assert "Fallback answer" in events[-1][1]["answer"]


def test_chat_requires_login_and_validates_input(client, make_user):
    user = make_user()
    assert client.post("/api/v1/chat", json={"message": "hi"}).status_code == 401
    post = lambda body: client.post("/api/v1/chat", json=body, headers=user["headers"]).status_code  # noqa: E731
    assert post({"message": ""}) == 422
    assert post({"message": "   "}) == 422
    assert post({"message": "x" * 2001}) == 422
    assert post({"message": "hi", "history": [{"role": "system", "content": "x"}]}) == 422
    assert post({"message": "hi", "history": [{"role": "user", "content": "x"}] * 11}) == 422


def test_conversation_flow_persists_messages_and_history(client, make_user):
    user = make_user()
    ready_doc(client, user)
    cid = client.post("/api/v1/conversations", json={}, headers=user["headers"]).json()["id"]
    assert client.get(f"/api/v1/conversations/{cid}", headers=user["headers"]).json()["title"] == "New chat"

    first = client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "What is the refund window?"}, headers=user["headers"])
    events = parse_sse(first.text)
    assert events[0][0] == "meta" and events[0][1]["conversation_id"] == cid and events[-1][0] == "done"
    message_id = events[-1][1]["message_id"]
    assert message_id

    conv = client.get(f"/api/v1/conversations/{cid}", headers=user["headers"]).json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]
    assert conv["messages"][1]["id"] == message_id and conv["messages"][1]["sources"][0]["cited"] is True
    assert conv["title"] == "What is the refund window?"

    LLM_LOG.clear()
    client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "and a follow up?"}, headers=user["headers"])
    prompt = " | ".join(" ".join(p) for p in LLM_LOG)
    assert "What is the refund window?" in prompt  # earlier turn is sent as history
    assert "30 days** from delivery [1]" not in prompt  # old [1] markers are stripped
    assert len(client.get(f"/api/v1/conversations/{cid}", headers=user["headers"]).json()["messages"]) == 4

    assert client.patch(f"/api/v1/conversations/{cid}", json={"title": "Refunds"}, headers=user["headers"]).json()["title"] == "Refunds"
    assert client.patch(f"/api/v1/conversations/{cid}", json={"title": ""}, headers=user["headers"]).status_code == 422
    assert [c["id"] for c in client.get("/api/v1/conversations", headers=user["headers"]).json()] == [cid]
    assert client.delete(f"/api/v1/conversations/{cid}", headers=user["headers"]).status_code == 204
    assert client.get(f"/api/v1/conversations/{cid}", headers=user["headers"]).status_code == 404


def test_full_conversation_is_rejected(client, make_user, monkeypatch):
    import app.chat_store as chat_store

    monkeypatch.setattr(chat_store, "MAX_MESSAGES_PER_CONVERSATION", 2)
    user = make_user()
    cid = client.post("/api/v1/conversations", json={}, headers=user["headers"]).json()["id"]
    client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "hello"}, headers=user["headers"])
    full = client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "again"}, headers=user["headers"])
    assert full.status_code == 409


# ======================= rate limits =======================
def test_chat_rate_limit_returns_429_with_cors(client, make_user):
    user = make_user()
    for i in range(15):
        assert client.post("/api/v1/chat", json={"message": f"hello {i}"}, headers=user["headers"]).status_code == 200
    blocked = client.post("/api/v1/chat", json={"message": "one too many"}, headers={**user["headers"], "Origin": "http://localhost:5173"})
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0
    assert blocked.headers["access-control-allow-origin"] == "http://localhost:5173"
    other = make_user()
    assert client.post("/api/v1/chat", json={"message": "hi"}, headers=other["headers"]).status_code == 200


# ======================= account deletion =======================
def test_delete_account_wipes_everything(client, make_user):
    from app.chat_store import Conversation, Message
    from app.db import Chunk, Document, SessionLocal
    import app.auth as auth

    user = make_user()
    ready_doc(client, user)
    cid = client.post("/api/v1/conversations", json={}, headers=user["headers"]).json()["id"]
    client.post(f"/api/v1/conversations/{cid}/messages", json={"message": "hello"}, headers=user["headers"])

    wrong = client.post("/api/v1/auth/delete-account", json={"password": "WRONG-password"}, headers=user["headers"])
    assert wrong.status_code == 403
    ok = client.post("/api/v1/auth/delete-account", json={"password": PASSWORD}, headers=user["headers"])
    assert ok.status_code == 204

    with SessionLocal() as db:
        count = lambda model, col: db.scalar(select(func.count()).select_from(model).where(col == user["id"]))  # noqa: E731
        assert count(Document, Document.owner_id) == 0
        assert count(Chunk, Chunk.owner_id) == 0
        assert count(Conversation, Conversation.user_id) == 0
        assert db.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == cid)) == 0
        assert count(auth.User, auth.User.id) == 0
    assert client.get("/api/v1/auth/me", headers=user["headers"]).status_code == 401
