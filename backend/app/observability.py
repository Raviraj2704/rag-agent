"""Day 6 - structured logs, request IDs, access logs, Sentry error tracking, health probes."""
import contextvars
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Callable, Optional

from fastapi import APIRouter, HTTPException
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from app.db import SessionLocal

log = logging.getLogger("observability")

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
RELEASE = (os.getenv("RENDER_GIT_COMMIT") or os.getenv("APP_VERSION") or "dev")[:12]
_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,64}$")  # only accept sane incoming request ids


class ObsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"
    log_json: bool = False  # set LOG_JSON=true in production so log tools can parse lines
    log_level: str = "INFO"
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.1


obs_settings = ObsSettings()


# ---------- logging ----------
class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    EXTRA_FIELDS = (
        "method", "path", "status", "duration_ms", "user",
        "tokens_in", "tokens_out", "llm_calls", "first_token_ms", "tools",
    )

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        for key in self.EXTRA_FIELDS:
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging() -> None:
    """One handler on the root logger; uvicorn's own loggers are routed through it."""
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RequestIdFilter())
    if obs_settings.log_json:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s")
        )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(obs_settings.log_level.upper())

    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # replaced by our own access log
    for noisy in ("httpx", "httpcore", "groq", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ---------- Sentry ----------
_SENSITIVE_HEADERS = {"authorization", "cookie", "x-forwarded-for", "x-real-ip"}


def scrub_event(event: dict, hint=None) -> dict:
    """Never send tokens, cookies, IPs or request bodies to the error tracker."""
    request = event.get("request")
    if isinstance(request, dict):
        request.pop("data", None)
        request.pop("cookies", None)
        request.pop("query_string", None)
        headers = request.get("headers")
        if isinstance(headers, dict):
            for key in list(headers):
                if key.lower() in _SENSITIVE_HEADERS:
                    headers[key] = "[redacted]"
    user = event.get("user")
    if isinstance(user, dict):
        user.pop("ip_address", None)
        user.pop("email", None)
    return event


def init_sentry() -> bool:
    if not obs_settings.sentry_dsn:
        return False
    try:
        import sentry_sdk
    except ImportError:
        log.warning("SENTRY_DSN is set but sentry-sdk is not installed")
        return False
    sentry_sdk.init(
        dsn=obs_settings.sentry_dsn,
        environment=obs_settings.environment,
        release=RELEASE,
        traces_sample_rate=obs_settings.sentry_traces_sample_rate,
        send_default_pii=False,
        before_send=scrub_event,
    )
    log.info("Sentry error tracking enabled")
    return True


def _capture(exc: BaseException) -> None:
    if not obs_settings.sentry_dsn:
        return
    try:
        import sentry_sdk

        sentry_sdk.capture_exception(exc)
    except Exception:  # noqa: BLE001 - error reporting must never break a request
        pass


# ---------- request context middleware ----------
class RequestContextMiddleware:
    """Pure ASGI middleware: request id, access log, and a safe 500 response.

    Placed INSIDE the CORS middleware so even error responses carry CORS headers
    (otherwise browsers hide the real error behind a CORS failure).
    """

    def __init__(self, app, user_resolver: Optional[Callable[[Optional[str]], Optional[str]]] = None):
        self.app = app
        self.user_resolver = user_resolver

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        incoming = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _ID_PATTERN.match(incoming) else uuid.uuid4().hex[:16]
        token = request_id_var.set(request_id)
        started_at = time.perf_counter()
        state = {"status": 500, "started": False}

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["started"] = True
                message = {**message, "headers": [*message.get("headers", []), (b"x-request-id", request_id.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except ClientDisconnect:
            state["status"] = 499  # the client went away; nothing to answer
        except Exception as exc:  # noqa: BLE001
            log.exception("Unhandled error")
            _capture(exc)
            if not state["started"]:
                state["status"] = 500
                response = JSONResponse(
                    status_code=500,
                    content={"detail": "Internal server error", "request_id": request_id},
                    headers={"X-Request-ID": request_id},
                )
                await response(scope, receive, send)
            else:
                raise  # response already started (a stream): all we can do is close it
        finally:
            path = scope["path"]
            duration_ms = round((time.perf_counter() - started_at) * 1000, 1)
            level = logging.DEBUG if path.startswith("/health") else (logging.ERROR if state["status"] >= 500 else logging.INFO)
            user = None
            if self.user_resolver is not None:
                user = self.user_resolver(headers.get(b"authorization", b"").decode("latin-1") or None)
            log.log(
                level,
                "%s %s -> %s (%s ms)",
                scope["method"],
                path,
                state["status"],
                duration_ms,
                extra={"method": scope["method"], "path": path, "status": state["status"], "duration_ms": duration_ms, "user": user},
            )
            request_id_var.reset(token)


# ---------- health probes ----------
health_router = APIRouter(tags=["health"])


@health_router.get("/health/live")
def live():
    """Liveness: the process is up. No database call, so it is safe to poll often."""
    return {"status": "ok"}


@health_router.get("/health/ready")
def ready():
    """Readiness: the database answers. Returns the running release for debugging."""
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        log.exception("Readiness check failed")
        raise HTTPException(503, "Database not ready")
    return {"status": "ok", "release": RELEASE, "environment": obs_settings.environment}
