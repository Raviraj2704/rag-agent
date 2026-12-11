"""Day 7 security tests: headers, size limits, quotas, docs lock-down, housekeeping, leak guard."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import FAKE_USAGE, PASSWORD, parse_sse
from tests.test_api import chat, ready_doc, upload


# ---------------- response headers ----------------
def test_api_responses_carry_security_headers_and_are_not_cached(client):
    response = client.get("/api/v1/auth/me")  # 401 is fine: headers apply to every response
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "x-request-id" in response.headers


def test_streaming_responses_keep_their_own_cache_control(client, make_user):
    user = make_user()
    response = client.post("/api/v1/chat", json={"message": "hello"}, headers=user["headers"])
    assert response.headers["cache-control"] == "no-cache"  # SSE value is not overwritten


def test_production_adds_hsts_and_csp(monkeypatch):
    import app.observability as obs
    from app.security import SecurityHeadersMiddleware

    mini = FastAPI()
    mini.add_middleware(SecurityHeadersMiddleware)
    mini.get("/api/x")(lambda: {"ok": True})
    http = TestClient(mini)
    assert "strict-transport-security" not in http.get("/api/x").headers

    monkeypatch.setattr(obs.obs_settings, "environment", "production")
    headers = http.get("/api/x").headers
    assert "max-age=31536000" in headers["strict-transport-security"]
    assert "frame-ancestors 'none'" in headers["content-security-policy"]


# ---------------- docs lock-down ----------------
def test_docs_are_open_in_development_and_removed_in_production(client, monkeypatch):
    import app.observability as obs
    from app.security import harden_app

    assert client.get("/docs").status_code == 200  # test/dev environment keeps them

    mini = FastAPI()
    mini.get("/ping")(lambda: {"ok": True})
    assert TestClient(mini).get("/docs").status_code == 200
    monkeypatch.setattr(obs.obs_settings, "environment", "production")
    assert harden_app(mini) is True
    http = TestClient(mini)
    assert http.get("/docs").status_code == 404
    assert http.get("/redoc").status_code == 404
    assert http.get("/openapi.json").status_code == 404
    assert http.get("/ping").status_code == 200


# ---------------- request size limits ----------------
def test_oversized_json_body_is_rejected(client, make_user):
    user = make_user()
    big = {"message": "x" * 200_000}
    response = client.post("/api/v1/chat", json=big, headers=user["headers"])
    assert response.status_code == 413 and "too large" in response.json()["detail"].lower()
    assert "x-request-id" in response.headers  # still logged and traceable


def test_oversized_upload_is_rejected_by_content_length(client, make_user, monkeypatch):
    import app.db as db

    monkeypatch.setattr(db.settings, "max_upload_mb", 1)
    user = make_user()
    response = client.post(
        "/api/v1/documents", files={"file": ("big.txt", b"a" * (3 * 1024 * 1024), "text/plain")}, headers=user["headers"]
    )
    assert response.status_code == 413 and "max 1 MB" in response.json()["detail"]


def test_chunked_upload_without_content_length_is_stopped(client, make_user, monkeypatch):
    """A client that hides the size (chunked encoding) is still cut off while streaming."""
    import app.db as db

    monkeypatch.setattr(db.settings, "max_upload_mb", 1)
    user = make_user()
    boundary = "xBOUNDARYx"
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="big.txt"\r\nContent-Type: text/plain\r\n\r\n'.encode()
    tail = f"\r\n--{boundary}--\r\n".encode()

    def body():
        yield head
        for _ in range(60):  # ~3.9 MB in 64 KB pieces
            yield b"a" * 65536
        yield tail

    response = client.post(
        "/api/v1/documents",
        content=body(),
        headers={**user["headers"], "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert response.status_code == 413, response.text


def test_body_limit_middleware_counts_streamed_bytes_at_asgi_level():
    from app.security import BodySizeLimitMiddleware

    sent = []

    async def app(scope, receive, send):
        while True:
            message = await receive()
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    chunks = [{"type": "http.request", "body": b"a" * 100_000, "more_body": True} for _ in range(3)]
    chunks.append({"type": "http.request", "body": b"", "more_body": False})

    async def run():
        queue = iter(chunks)

        async def receive():
            return next(queue)

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "POST", "path": "/api/v1/chat", "headers": []}  # no content-length
        await BodySizeLimitMiddleware(app)(scope, receive, send)

    asyncio.run(run())
    assert sent[0]["status"] == 413


# ---------------- upload quotas ----------------
def test_document_count_quota(client, make_user, monkeypatch):
    import app.security as security

    monkeypatch.setattr(security.sec_settings, "max_docs_per_user", 2)
    user = make_user()
    upload(client, user, name="a.txt")
    upload(client, user, name="b.txt")
    third = client.post("/api/v1/documents", files={"file": ("c.txt", b"third", "text/plain")}, headers=user["headers"])
    assert third.status_code == 409 and "limit" in third.json()["detail"].lower()
    other = make_user()
    assert client.post("/api/v1/documents", files={"file": ("c.txt", b"fine", "text/plain")}, headers=other["headers"]).status_code == 202


def test_storage_quota(client, make_user, monkeypatch):
    import app.security as security
    from app.db import Document, SessionLocal

    monkeypatch.setattr(security.sec_settings, "max_storage_mb_per_user", 1)
    user = make_user()
    with SessionLocal() as db:  # pretend this user already stores 900 KB
        db.add(Document(owner_id=user["id"], filename="old.txt", size_bytes=900 * 1024, status="ready"))
        db.commit()
    big = client.post("/api/v1/documents", files={"file": ("new.txt", b"a" * (200 * 1024), "text/plain")}, headers=user["headers"])
    assert big.status_code == 413 and "storage limit" in big.json()["detail"].lower()
    small = client.post("/api/v1/documents", files={"file": ("small.txt", b"tiny file", "text/plain")}, headers=user["headers"])
    assert small.status_code == 202


# ---------------- housekeeping ----------------
def test_stuck_documents_are_marked_failed(client, make_user):
    from app.db import Document, SessionLocal
    from app.maintenance import STALE_MESSAGE, sweep_stale_documents

    user = make_user()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        old = Document(owner_id=user["id"], filename="old.pdf", size_bytes=1, status="processing", created_at=now - timedelta(minutes=30))
        fresh = Document(owner_id=user["id"], filename="fresh.pdf", size_bytes=1, status="processing", created_at=now - timedelta(minutes=1))
        done = Document(owner_id=user["id"], filename="done.pdf", size_bytes=1, status="ready", created_at=now - timedelta(minutes=30))
        db.add_all([old, fresh, done])
        db.commit()
        ids = (old.id, fresh.id, done.id)

    assert sweep_stale_documents(15) >= 1
    with SessionLocal() as db:
        status = lambda i: db.scalar(select(Document.status).where(Document.id == i))  # noqa: E731
        assert status(ids[0]) == "failed" and status(ids[1]) == "processing" and status(ids[2]) == "ready"
        assert db.scalar(select(Document.error).where(Document.id == ids[0])) == STALE_MESSAGE
    assert sweep_stale_documents(0) >= 1  # startup mode: everything still processing is stale
    with SessionLocal() as db:
        assert db.scalar(select(Document.status).where(Document.id == ids[1])) == "failed"


# ---------------- client IP header ----------------
def test_trusted_ip_header_beats_spoofable_forwarded_for(client, monkeypatch):
    import app.limits as limits

    monkeypatch.setattr(limits.limit_settings, "client_ip_header", "cf-connecting-ip")
    statuses = []
    for i in range(6):
        r = client.post(
            "/api/v1/auth/register",
            json={"email": f"cf{i}-{uuid.uuid4().hex[:6]}@example.com", "password": PASSWORD},
            headers={"CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": f"1.1.1.{i}"},  # attacker rotates X-Forwarded-For
        )
        statuses.append(r.status_code)
        if r.status_code == 201:
            from tests.conftest import _created_users

            _created_users.append(r.json()["user"]["id"])
    assert statuses == [201] * 5 + [429]


# ---------------- usage metrics + query cache ----------------
def test_done_event_reports_usage_and_timing(client, make_user):
    user = make_user()
    ready_doc(client, user)
    events = chat(client, user, "What is the refund policy?")
    done = events[-1][1]
    assert done["usage"]["llm_calls"] == 2  # one to pick the tool, one to answer
    assert done["usage"]["input_tokens"] == 2 * FAKE_USAGE["input_tokens"]
    assert done["usage"]["output_tokens"] == 2 * FAKE_USAGE["output_tokens"]
    assert done["first_token_ms"] is not None and done["elapsed_ms"] >= done["first_token_ms"]


def test_history_is_trimmed_to_save_tokens():
    from app.chat_store import HISTORY_CHARS, HISTORY_MESSAGES, _strip_refs

    assert HISTORY_MESSAGES <= 6
    assert len(_strip_refs("word " * 2000)) <= HISTORY_CHARS


def test_query_embeddings_are_cached():
    from app.ingestion import embed_query

    assert embed_query("same question") is embed_query("same question")


# ---------------- leak guard unit test ----------------
def test_web_query_copying_private_text_is_detected():
    from app.tools import SourceCollector, _quotes_private_text

    collector = SourceCollector()
    secret = "Project Falcon launch budget is 4.2 million dollars and the codename for the partner is BLUEBIRD."
    collector.add(("doc", 1), type="document", content=secret)
    collector.add(("web", "https://x.test"), type="web", content="public page text that should not count at all here")
    assert _quotes_private_text("search for: " + secret[:70], collector) is True
    assert _quotes_private_text("falcon launch budget", collector) is False  # short, general keywords are fine
    assert _quotes_private_text("what is the capital of france and why is it famous for food", collector) is False
