"""Day 4 - rate limiting: in-memory sliding window + ASGI middleware (single-instance safe)."""
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.responses import JSONResponse

_MAX_WINDOW = 86400  # longest window we ever use (1 day)


class LimitSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # True when the app runs behind a proxy (Render, Vercel, Nginx) that sets X-Forwarded-For.
    trust_proxy: bool = True
    # Name of a header your CDN/proxy sets to the real client IP and that clients cannot forge,
    # for example "cf-connecting-ip" behind Cloudflare. Empty = use X-Forwarded-For.
    client_ip_header: str = ""


limit_settings = LimitSettings()


class SlidingWindowLimiter:
    """Counts hits per key inside a time window. Thread-safe; memory is pruned automatically.

    Note: state lives in this process. Running several server instances needs Redis instead.
    """

    def __init__(self) -> None:
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()
        self._last_prune = time.monotonic()

    def _prune(self, now: float) -> None:
        if now - self._last_prune < 300:
            return
        self._last_prune = now
        for key in [k for k, dq in self._hits.items() if not dq or now - dq[-1] > _MAX_WINDOW]:
            del self._hits[key]

    @staticmethod
    def _live(dq: deque, now: float, window: float) -> int:
        while dq and dq[0] <= now - window:
            dq.popleft()
        return len(dq)

    def _retry_after(self, dq: deque, now: float, window: float) -> int:
        return max(1, int(dq[0] + window - now) + 1)

    def hit_many(self, rules: list[tuple[str, int, int]]) -> int:
        """rules = [(key, limit, window_seconds)]. Records a hit on all keys only if ALL allow it.
        Returns 0 when allowed, otherwise the number of seconds to wait."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            retry = 0
            for key, limit, window in rules:
                dq = self._hits.setdefault(key, deque(maxlen=1000))
                if self._live(dq, now, window) >= limit:
                    retry = max(retry, self._retry_after(dq, now, window))
            if retry:
                return retry
            for key, _, _ in rules:
                self._hits[key].append(now)
            return 0

    def blocked(self, key: str, limit: int, window: int) -> int:
        """Peek without recording. Returns seconds to wait, or 0 if not blocked."""
        now = time.monotonic()
        with self._lock:
            dq = self._hits.get(key)
            if dq is None or self._live(dq, now, window) < limit:
                return 0
            return self._retry_after(dq, now, window)

    def record(self, key: str) -> None:
        with self._lock:
            self._hits.setdefault(key, deque(maxlen=1000)).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindowLimiter()


@dataclass(frozen=True)
class Rule:
    name: str
    methods: tuple
    pattern: "re.Pattern[str]"
    limit: int
    window: int  # seconds
    scope: str  # "ip" or "user"


def _rule(name, methods, pattern, limit, window, scope) -> Rule:
    return Rule(name, tuple(methods), re.compile(pattern), limit, window, scope)


_CHAT_PATH = r"^/api/v1/(chat|ask|conversations/[^/]+/messages)$"

RULES = [
    _rule("register", ["POST"], r"^/api/v1/auth/register$", 5, 3600, "ip"),
    _rule("login", ["POST"], r"^/api/v1/auth/login$", 20, 900, "ip"),
    _rule("refresh", ["POST"], r"^/api/v1/auth/refresh$", 30, 600, "ip"),
    _rule("upload", ["POST"], r"^/api/v1/documents$", 20, 3600, "user"),
    _rule("chat-minute", ["POST"], _CHAT_PATH, 15, 60, "user"),
    _rule("chat-day", ["POST"], _CHAT_PATH, 300, 86400, "user"),
    _rule("retrieve", ["POST"], r"^/api/v1/retrieve$", 60, 60, "user"),
    _rule("api-all", ["GET", "POST", "PATCH", "DELETE"], r"^/api/v1/", 240, 60, "user"),
]


class RateLimitMiddleware:
    """Pure ASGI middleware (safe with streaming responses)."""

    def __init__(self, app, user_resolver: Optional[Callable[[Optional[str]], Optional[str]]] = None):
        self.app = app
        self.user_resolver = user_resolver

    @staticmethod
    def _client_ip(scope, headers: dict) -> str:
        if limit_settings.client_ip_header:
            value = headers.get(limit_settings.client_ip_header.lower().encode(), b"").decode("latin-1").strip()
            if value:
                return value[:64]
        if limit_settings.trust_proxy:
            forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1")
            if forwarded:
                return forwarded.split(",")[0].strip()[:64] or "unknown"
        client = scope.get("client")
        return client[0] if client else "unknown"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method, path = scope["method"], scope["path"]
        matching = [r for r in RULES if method in r.methods and r.pattern.match(path)]
        if matching:
            headers = dict(scope.get("headers") or [])
            ip = self._client_ip(scope, headers)
            user_id = None
            if self.user_resolver is not None:
                auth = headers.get(b"authorization", b"").decode("latin-1") or None
                user_id = self.user_resolver(auth)
            who_user = f"u:{user_id}" if user_id else f"ip:{ip}"
            checks = [
                (f"{r.name}:{who_user if r.scope == 'user' else 'ip:' + ip}", r.limit, r.window)
                for r in matching
            ]
            retry = limiter.hit_many(checks)
            if retry:
                response = JSONResponse(
                    status_code=429,
                    content={"detail": f"Too many requests. Try again in {retry} seconds."},
                    headers={"Retry-After": str(retry)},
                )
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)
