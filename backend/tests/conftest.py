"""Shared test setup: safe test database, fast fake embeddings, a rule-based fake LLM, helpers.

Run from the backend folder:   python -m pytest -q
Needs a PostgreSQL with the pgvector extension (CI uses the pgvector/pgvector:pg16 image).
"""
import hashlib
import io
import json
import os
import re
import sys
import time
import types
import uuid
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# ---- Force a safe, isolated configuration BEFORE the app is imported ----
# (real environment values and your local .env must never leak into tests)
TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/ragtest")
_host = urlparse(TEST_DATABASE_URL).hostname or ""
if _host not in {"localhost", "127.0.0.1", "::1", "postgres"} and os.getenv("ALLOW_REMOTE_TEST_DB") != "1":
    raise RuntimeError(
        f"Refusing to run tests against database host '{_host}'. "
        "Tests must use a local/disposable database (set TEST_DATABASE_URL)."
    )
os.environ.update(
    DATABASE_URL=TEST_DATABASE_URL,
    JWT_SECRET="test-secret-test-secret-test-secret-123456",
    GROQ_API_KEY="test-key",
    TAVILY_API_KEY="",
    SENTRY_DSN="",
    ALLOWED_ORIGINS="http://localhost:5173",
    REGISTRATION_OPEN="true",
    TRUST_PROXY="true",
    LOG_JSON="false",
    ENVIRONMENT="test",
    MAX_UPLOAD_MB="20",
)


# ---- Fast fake embeddings (hashed bag of words) so tests never download a model ----
def _vec(text: str) -> np.ndarray:
    v = np.zeros(384, dtype=np.float32)
    for word in re.findall(r"\w+", text.lower()):
        v[int(hashlib.md5(word.encode()).hexdigest(), 16) % 384] += 1.0
    norm = np.linalg.norm(v)
    return v / norm if norm else v


class FakeTextEmbedding:
    def __init__(self, model_name=None):
        pass

    def embed(self, texts, batch_size=32):
        for text in texts:
            yield _vec(text)

    def query_embed(self, query):
        yield _vec(query)


sys.modules["fastembed"] = types.SimpleNamespace(TextEmbedding=FakeTextEmbedding)

from langchain_core.language_models.chat_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult  # noqa: E402

LLM_LOG: list[list[str]] = []  # every prompt the fake model received (for history tests)
FAKE_USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}  # per fake LLM call


class RuleChat(BaseChatModel):
    """Deterministic stand-in for Groq: refund/policy -> search tool -> cited answer."""

    @property
    def _llm_type(self):
        return "rule"

    def bind_tools(self, tools, **kwargs):
        return self

    def _decide(self, messages):
        LLM_LOG.append([str(getattr(m, "content", "")) for m in messages])
        last = messages[-1]
        if isinstance(last, ToolMessage):
            if "No relevant" in str(last.content):
                return AIMessage(content="I couldn't find this in your documents.")
            return AIMessage(content="The refund window is **30 days** from delivery [1].")
        human = [m for m in messages if isinstance(m, HumanMessage)][-1].content.lower()
        if "boom" in human:
            raise RuntimeError("tool_use_failed")
        if "calc" in human:
            return AIMessage(content="", tool_calls=[{"name": "calculator", "args": {"expression": "1200*0.18+45"}, "id": "c2", "type": "tool_call"}])
        if "refund" in human or "policy" in human or "shipping" in human:
            return AIMessage(content="", tool_calls=[{"name": "search_documents", "args": {"query": human[:60]}, "id": "c1", "type": "tool_call"}])
        return AIMessage(content="Hello! Ask me about your documents.")

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self._decide(messages))])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        message = self._decide(messages)
        if message.tool_calls:
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {"name": tc["name"], "args": json.dumps(tc["args"]), "id": tc["id"], "index": 0}
                        for tc in message.tool_calls
                    ],
                    usage_metadata=FAKE_USAGE,
                )
            )
        else:
            for word in re.findall(r"\S+\s*", message.content):
                yield ChatGenerationChunk(message=AIMessageChunk(content=word))
            yield ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=FAKE_USAGE))


class _FakeGroqResponse:
    def __init__(self, text):
        self.choices = [types.SimpleNamespace(message=types.SimpleNamespace(content=text))]


class FakeGroqClient:
    class chat:
        class completions:
            @staticmethod
            def create(**kwargs):
                return _FakeGroqResponse("Fallback answer: the refund window is 30 days [1].")


# ---- fixtures ----
@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, client):
    import app.agent as agent
    import app.limits as limits
    import app.rag as rag

    limits.limiter.clear()
    LLM_LOG.clear()
    monkeypatch.setattr(agent, "make_llm", lambda: RuleChat())
    monkeypatch.setattr(rag, "get_client", lambda: FakeGroqClient())
    yield
    limits.limiter.clear()


_created_users: list[str] = []


@pytest.fixture(scope="session", autouse=True)
def _cleanup_users(client):
    yield
    from sqlalchemy import delete

    import app.auth as auth
    from app.chat_store import Conversation
    from app.db import Document, SessionLocal

    with SessionLocal() as db:
        for user_id in _created_users:
            db.execute(delete(Document).where(Document.owner_id == user_id))
            db.execute(delete(Conversation).where(Conversation.user_id == user_id))
            db.execute(delete(auth.User).where(auth.User.id == user_id))
        db.commit()


PASSWORD = "correct-horse-9"
_ip_counter = {"n": 0}


@pytest.fixture
def make_user(client):
    """Factory: registers a fresh user (unique email + IP) and returns tokens + auth headers."""

    def _make(name="Test User"):
        _ip_counter["n"] += 1
        email = f"user-{uuid.uuid4().hex[:10]}@example.com"
        response = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": PASSWORD, "name": name},
            headers={"X-Forwarded-For": f"10.1.{_ip_counter['n'] // 250}.{_ip_counter['n'] % 250 + 1}"},
        )
        assert response.status_code == 201, response.text
        data = response.json()
        _created_users.append(data["user"]["id"])
        return {
            "id": data["user"]["id"],
            "email": email,
            "access": data["access_token"],
            "refresh": data["refresh_token"],
            "headers": {"Authorization": f"Bearer {data['access_token']}"},
        }

    return _make


def make_pdf(pages: list[str]) -> bytes:
    """Build a small real PDF with one text line per page ('' = a page with no text)."""
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for text in pages:
        if text:
            pdf.drawString(72, 750, text)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = block.split("\n")
        events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


def wait_until_ready(client, headers, doc_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        doc = client.get(f"/api/v1/documents/{doc_id}", headers=headers).json()
        if doc["status"] != "processing":
            return doc
        time.sleep(0.2)
    raise AssertionError("document stayed in 'processing'")
