"""Shared, bounded SQLite request quotas for both application entrypoints."""

from dataclasses import dataclass, field
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import ipaddress
import math
import os
import re
import sqlite3
import threading
import time

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse


PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Each window starts on its first accepted request. All windows apply together.
# Account quotas use the database user ID, never tokens or authentication versions.
DEFAULT_RULES = {
    "api_ip": ((300, 60),),
    "login_ip": ((20, 60), (100, 3600)),
    "login_account": ((30, 900),),
    "register_ip": ((5, 3600), (20, 86400)),
    "username_ip": ((30, 60),),
    "ai_ip": ((60, 60), (600, 3600)),
    "ai_user": ((10, 60), (100, 3600), (500, 86400)),
    "upload_ip": ((30, 60), (300, 3600)),
    "upload_user": ((10, 60), (100, 3600)),
    "write_user": ((60, 60),),
}
_WINDOW_NAMES = {60: "MINUTE", 900: "15_MINUTES", 3600: "HOUR", 86400: "DAY"}
_AI_CHAT_PATH = re.compile(r"^/api/general-assistant/chats/[^/]+/messages$")
_UPLOAD_PATHS = frozenset({"/api/documents/upload", "/api/personal-document/upload", "/documents"})
_LOGIN_PATHS = frozenset({"/api/auth/login", "/api/auth/admin/login", "/login"})


def _positive_setting(name, default):
    raw = os.getenv(name, str(default))
    if not raw.isascii() or not raw.isdigit() or not 0 < int(raw) <= 2**31 - 1:
        raise RuntimeError(f"{name} must be a positive integer no greater than 2147483647.")
    return int(raw)


@dataclass(frozen=True)
class RateLimitSettings:
    rules: dict = field(default_factory=lambda: dict(DEFAULT_RULES))
    max_buckets: int = 100000


def get_rate_limit_settings():
    rules = {
        group: tuple((
            _positive_setting(f"RATE_LIMIT_{group.upper()}_PER_{_WINDOW_NAMES[window]}", count), window,
        ) for count, window in windows)
        for group, windows in DEFAULT_RULES.items()
    }
    return RateLimitSettings(rules, _positive_setting("RATE_LIMIT_MAX_BUCKETS", 100000))


class RateLimitUnavailable(Exception):
    """A full or unavailable store must not silently disable quotas."""


class SQLiteRateStore:
    def __init__(self, path, *, max_buckets=100000, clock=time.time):
        self.path = Path(path).expanduser().resolve()
        self.max_buckets = max_buckets
        self.clock = clock
        self._initialized = False
        self._initialize_lock = threading.Lock()

    def _initialize(self):
        if self._initialized:
            return
        with self._initialize_lock:
            if self._initialized:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=1)) as connection:
                connection.execute("""CREATE TABLE IF NOT EXISTS rate_limit_buckets (
                    key TEXT PRIMARY KEY, used INTEGER NOT NULL, expires REAL NOT NULL
                )""")
                connection.execute("CREATE INDEX IF NOT EXISTS rate_limit_expiry ON rate_limit_buckets(expires)")
                connection.commit()
            self._initialized = True

    def consume(self, buckets):
        """Atomically consume all buckets, or return seconds until a retry is allowed."""
        connection = None
        try:
            self._initialize()
            connection = sqlite3.connect(self.path, timeout=1, isolation_level=None)
            connection.execute("BEGIN IMMEDIATE")
            # Read the clock after acquiring the shared lock, not before a wait.
            now = self.clock()
            connection.execute("DELETE FROM rate_limit_buckets WHERE expires <= ?", (now,))
            rows, retry_after, missing = [], 0, 0
            for key, count, window in buckets:
                row = connection.execute("SELECT used, expires FROM rate_limit_buckets WHERE key = ?", (key,)).fetchone()
                if row is None:
                    missing += 1
                    rows.append((key, 1, now + window))
                else:
                    used, expires = row
                    if used >= count:
                        retry_after = max(retry_after, max(1, math.ceil(expires - now)))
                    rows.append((key, used + 1, expires))
            if retry_after:
                connection.commit()
                return retry_after
            if missing and connection.execute("SELECT COUNT(*) FROM rate_limit_buckets").fetchone()[0] + missing > self.max_buckets:
                raise RateLimitUnavailable()
            connection.executemany(
                "INSERT INTO rate_limit_buckets(key, used, expires) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET used=excluded.used, expires=excluded.expires", rows,
            )
            connection.commit()
            return 0
        except (sqlite3.Error, OSError, ValueError, OverflowError) as exc:
            raise RateLimitUnavailable() from exc
        finally:
            if connection is not None:
                connection.close()  # An uncommitted failure rolls back all counters.

    def used(self, keys):
        """Read shared attempt counts for adaptive challenges without resetting them."""
        try:
            self._initialize()
            with closing(sqlite3.connect(self.path, timeout=1)) as connection:
                now = self.clock()
                return max((
                    (connection.execute("SELECT used FROM rate_limit_buckets WHERE key = ? AND expires > ?", (key, now)).fetchone() or (0,))[0]
                    for key in keys
                ), default=0)
        except (sqlite3.Error, OSError):
            raise RateLimitUnavailable() from None


class RateLimiter:
    def __init__(self, store, settings=None):
        self.store = store
        self.settings = settings or RateLimitSettings()

    def check(self, *principals):
        buckets = []
        for group, identity in dict.fromkeys(principals):
            # Persist no raw addresses, usernames, tokens, questions or filenames.
            digest = sha256(str(identity).encode("utf-8")).hexdigest()
            for count, window in self.settings.rules[group]:
                buckets.append((f"{group}:{window}:{digest}", count, window))
        try:
            retry_after = self.store.consume(buckets)
        except RateLimitUnavailable:
            raise HTTPException(503, "Request protection is temporarily unavailable. Please try again shortly.", headers={"Retry-After": "1"}) from None
        if retry_after:
            raise HTTPException(429, "Too many requests. Please try again later.", headers={"Retry-After": str(retry_after)})

    def attempts(self, group, identity, window):
        digest = sha256(str(identity).encode("utf-8")).hexdigest()
        try:
            return self.store.used([f"{group}:{window}:{digest}"])
        except RateLimitUnavailable:
            raise HTTPException(503, "Request protection is temporarily unavailable.", headers={"Retry-After": "1"}) from None


def create_rate_limiter():
    settings = get_rate_limit_settings()
    path = os.getenv("RATE_LIMIT_DB_PATH", "").strip() or str(PROJECT_ROOT / "data" / "rate_limits.sqlite3")
    return RateLimiter(SQLiteRateStore(path, max_buckets=settings.max_buckets), settings)


def route_path(scope):
    path = scope.get("path", "")
    root = scope.get("root_path", "").rstrip("/")
    if root and (path == root or path.startswith(root + "/")):
        path = path[len(root):]
    return path.rstrip("/") or "/"


def request_group(scope):
    path = route_path(scope)
    method = scope.get("method", "GET")
    if method == "POST":
        if path in _LOGIN_PATHS:
            return "login"
        if path == "/api/auth/register":
            return "register"
        if path in {"/query", "/api/query", "/api/personal-document/query"} or _AI_CHAT_PATH.fullmatch(path):
            return "ai"
        if path in _UPLOAD_PATHS:
            return "upload"
    if method in {"GET", "HEAD"} and path.startswith("/api/auth/check-username/"):
        return "username"
    return None


def _is_api(scope):
    path = route_path(scope)
    return path.startswith(("/api/", "/data/uploads/")) or path in {
        "/query", "/login", "/users", "/documents",
    } or path.startswith(("/users/", "/documents/"))


def client_address(scope):
    # ASGI's client is set by the server. Never parse browser-controlled forwarded
    # headers here; only a configured, trusted proxy may change the server scope.
    host = (scope.get("client") or ("unknown", 0))[0]
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return str(address)
    except ValueError:
        return str(host)[:255]


def request_limiter(request):
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        limiter = create_rate_limiter()
        request.app.state.rate_limiter = limiter
    return limiter


def enforce_user_rate_limit(request: Request, user):
    group = request_group(request.scope)
    principals = []
    if group in {"ai", "upload"}:
        principals.append((group + "_user", user.id))
    # Bound cheap writes as well as paid/expensive work. Login/logout are excluded
    # so account recovery and session revocation are not blocked by this quota.
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not route_path(request.scope).startswith("/api/auth/"):
        principals.append(("write_user", user.id))
    if principals and not getattr(request.state, "user_rate_checked", False):
        request_limiter(request).check(*principals)
        request.state.user_rate_checked = True


def enforce_login_rate_limit(request: Request, username):
    # User/admin login aliases share an account budget, including unknown names.
    request_limiter(request).check(("login_account", username))


class RateLimitMiddleware:
    def __init__(self, app, owner):
        self.app, self.owner = app, owner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") == "OPTIONS" or not _is_api(scope):
            await self.app(scope, receive, send)
            return
        principals = [("api_ip", client_address(scope))]
        group = request_group(scope)
        if group:
            principals.append((group + "_ip", client_address(scope)))
        try:
            # SQLite operations must not block the ASGI event loop, and happen
            # before receiving/parsing a potentially expensive request body.
            await run_in_threadpool(self.owner.state.rate_limiter.check, *principals)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def configure_rate_limiting(app):
    app.state.rate_limiter = create_rate_limiter()
    app.add_middleware(RateLimitMiddleware, owner=app)
