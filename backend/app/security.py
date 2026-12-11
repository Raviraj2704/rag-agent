"""Day 7 - security hardening: response headers, request size limits, upload quotas, docs lock-down."""
import logging
from typing import Callable, Optional

import anyio
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import func, select
from starlette.responses import JSONResponse

from app.db import Document, SessionLocal
from app.db import settings as db_settings
from app.observability import obs_settings

log = logging.getLogger("security")

UPLOAD_PATH = "/api/v1/documents"
DOC_PATHS = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
BODY_METHODS = {"POST", "PUT", "PATCH"}


class SecuritySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    max_docs_per_user: int = 50
    max_storage_mb_per_user: int = 200
    max_json_body_kb: int = 128


sec_settings = SecuritySettings()


def _is_production() -> bool:
    return obs_settings.environment == "production"


# ---------- response headers ----------
class SecurityHeadersMiddleware:
    """Adds browser-hardening headers to every response, and stops API data being cached."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                existing = {name.lower() for name, _ in message.get("headers", [])}
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                ]
                if _is_production():
                    extra.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                    extra.append((b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))
                if path.startswith("/api/") and b"cache-control" not in existing:
                    extra.append((b"cache-control", b"no-store"))
                message = {
                    **message,
                    "headers": [*message.get("headers", []), *[h for h in extra if h[0] not in existing]],
                }
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ---------- request size limits ----------
class _BodyTooLarge(BaseException):
    """BaseException on purpose: FastAPI turns ordinary exceptions raised while reading a body
    into a vague '400 error parsing the body', which would hide the real reason."""


class BodySizeLimitMiddleware:
    """Rejects oversized bodies early: by Content-Length, and by counting bytes for chunked uploads."""

    def __init__(self, app):
        self.app = app

    @staticmethod
    def _limit_for(path: str) -> Optional[int]:
        if path == UPLOAD_PATH:
            return (db_settings.max_upload_mb + 1) * 1024 * 1024  # +1 MB for multipart overhead
        if path.startswith("/api/"):
            return sec_settings.max_json_body_kb * 1024
        return None

    @staticmethod
    def _message(path: str) -> str:
        if path == UPLOAD_PATH:
            return f"File too large (max {db_settings.max_upload_mb} MB)"
        return "Request body too large"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in BODY_METHODS:
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        limit = self._limit_for(path)
        if limit is None:
            await self.app(scope, receive, send)
            return

        reject = JSONResponse(status_code=413, content={"detail": self._message(path)})
        headers = dict(scope.get("headers") or [])
        declared = headers.get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await reject(scope, receive, send)
            return

        received = 0
        started = False

        async def counting_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if not started:
                await reject(scope, receive, send)


# ---------- per-user upload quota ----------
def _usage(user_id: str) -> tuple[int, int]:
    with SessionLocal() as db:
        row = db.execute(
            select(func.count(Document.id), func.coalesce(func.sum(Document.size_bytes), 0)).where(
                Document.owner_id == user_id
            )
        ).one()
    return int(row[0]), int(row[1])


class UploadQuotaMiddleware:
    """Stops one account from filling the database: a cap on file count and total storage."""

    def __init__(self, app, user_resolver: Optional[Callable[[Optional[str]], Optional[str]]] = None):
        self.app = app
        self.user_resolver = user_resolver

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != UPLOAD_PATH:
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        user_id = None
        if self.user_resolver is not None:
            user_id = self.user_resolver(headers.get(b"authorization", b"").decode("latin-1") or None)
        if user_id:
            declared = headers.get(b"content-length", b"")
            incoming = int(declared) if declared.isdigit() else 0
            try:
                doc_count, used_bytes = await anyio.to_thread.run_sync(_usage, user_id)
            except Exception:  # noqa: BLE001 - if the check itself fails, let the normal route answer
                log.exception("Quota check failed")
            else:
                if doc_count >= sec_settings.max_docs_per_user:
                    await JSONResponse(
                        status_code=409,
                        content={"detail": f"Document limit reached ({sec_settings.max_docs_per_user}). Delete a file first."},
                    )(scope, receive, send)
                    return
                if used_bytes + incoming > sec_settings.max_storage_mb_per_user * 1024 * 1024:
                    await JSONResponse(
                        status_code=413,
                        content={"detail": f"Storage limit reached ({sec_settings.max_storage_mb_per_user} MB). Delete a file first."},
                    )(scope, receive, send)
                    return

        await self.app(scope, receive, send)


# ---------- docs lock-down ----------
def harden_app(app) -> bool:
    """In production, remove the public Swagger UI / OpenAPI schema. Returns True if removed."""
    if not _is_production():
        return False
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) not in DOC_PATHS]
    log.info("API docs endpoints disabled (production)")
    return True
