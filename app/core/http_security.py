"""HTTP protections independent of the retrieval and AI services."""

from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import logging
import os
import re

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from app.core.browser_security import browser_security_headers, configure_documentation_csp, new_docs_nonce


PROJECT_ROOT = Path(__file__).resolve().parents[2]
_ENVIRONMENTS = {"development", "test", "staging", "production"}
_HOSTNAME = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
logger = logging.getLogger(__name__)
_PUBLIC_ASSET_PATHS = frozenset({
    "/style_user.css", "/loader.css", "/style_neo.css", "/style_admin.css",
    "/style_assistant.css", "/style_general.css", "/script_user.js", "/script.js",
    "/script_assistant.js", "/script_general.js", "/script_admin.js",
})
_PUBLIC_ASSET_EXTENSIONS = frozenset({".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".woff2", ".ico"})
_ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e\x80-\xff]*"')
_ETAG_LIST = re.compile(r'\s*(?:W/)?"[\x21\x23-\x7e\x80-\xff]*"\s*(?:,\s*(?:W/)?"[\x21\x23-\x7e\x80-\xff]*"\s*)*')
_PUBLIC_CACHE_CONTROL = "public, max-age=0, must-revalidate"


@dataclass(frozen=True)
class HttpSecuritySettings:
    environment: str = "development"
    allowed_hosts: tuple[str, ...] = ()
    max_upload_bytes: int = 10 * 1024 * 1024
    max_request_bytes: int = 64 * 1024
    max_auth_request_bytes: int = 8 * 1024
    multipart_overhead_bytes: int = 1024 * 1024

    @property
    def production(self) -> bool:
        return self.environment in {"production", "staging"}


def _positive_integer(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise RuntimeError(f"{name} must be a positive integer.") from None
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer.")
    return value


def get_http_security_settings() -> HttpSecuritySettings:
    # Loading only dotenv avoids importing or initializing any AI/database code.
    load_dotenv(PROJECT_ROOT / ".env")
    environment = os.getenv("APP_ENV", "development").strip().lower()
    if environment not in _ENVIRONMENTS:
        raise RuntimeError("APP_ENV must be development, test, staging, or production.")
    hosts = tuple(dict.fromkeys(
        host.strip().lower() for host in os.getenv("ALLOWED_HOSTS", "").split(",") if host.strip()
    ))
    if any(not _HOSTNAME.fullmatch(host) or ".." in host for host in hosts):
        raise RuntimeError("ALLOWED_HOSTS must contain exact hostnames or IPv4 addresses, without ports or wildcards.")
    settings = HttpSecuritySettings(
        environment, hosts,
        max_upload_bytes=_positive_integer("MAX_UPLOAD_BYTES", 10 * 1024 * 1024),
        max_request_bytes=_positive_integer("MAX_REQUEST_BYTES", 64 * 1024),
        max_auth_request_bytes=_positive_integer("MAX_AUTH_REQUEST_BYTES", 8 * 1024),
        multipart_overhead_bytes=_positive_integer("MAX_MULTIPART_OVERHEAD_BYTES", 1024 * 1024),
    )
    if settings.production and not hosts:
        raise RuntimeError("ALLOWED_HOSTS must be explicitly configured in staging and production.")
    return settings


def _security_headers(settings: HttpSecuritySettings, scheme: str) -> dict[str, str]:
    headers = {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }
    headers.update(browser_security_headers(production=settings.production))
    if settings.production and scheme == "https":
        headers["Strict-Transport-Security"] = "max-age=31536000"
    return headers


def _public_asset_path(path: str) -> bool:
    if path in _PUBLIC_ASSET_PATHS:
        return True
    return (
        path.startswith("/assets/") and "\\" not in path
        and all(part not in {".", "..", ""} for part in path[len("/assets/"):].split("/"))
        and Path(path).suffix.lower() in _PUBLIC_ASSET_EXTENSIONS
    )


def _asset_not_modified(request_headers: Headers, response_headers: Headers) -> bool:
    if "if-none-match" in request_headers:
        value = ",".join(request_headers.getlist("if-none-match"))
        if value.strip() == "*":
            return True
        etag = response_headers.get("etag", "").strip()
        if not _ETAG.fullmatch(etag) or not _ETAG_LIST.fullmatch(value):
            return False
        # GET/HEAD use weak comparison, including comma-separated entity tags.
        normalized = etag.removeprefix("W/")
        return any(match.group().removeprefix("W/") == normalized for match in _ETAG.finditer(value))
    modified_since = request_headers.get("if-modified-since")
    last_modified = response_headers.get("last-modified")
    if not modified_since or not last_modified:
        return False
    try:
        requested = parsedate_to_datetime(modified_since)
        modified = parsedate_to_datetime(last_modified)
        requested = requested.replace(tzinfo=timezone.utc) if requested.tzinfo is None else requested
        modified = modified.replace(tzinfo=timezone.utc) if modified.tzinfo is None else modified
        return requested >= modified
    except (TypeError, ValueError, OverflowError):
        return False


class TransportSecurityMiddleware:
    """Use the ASGI scheme, which only the server's trusted proxy may adjust."""

    def __init__(self, app, settings: HttpSecuritySettings, docs_paths=()):
        self.app = app
        self.settings = settings
        self.docs_paths = frozenset(docs_paths)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = _security_headers(self.settings, scope.get("scheme", "http"))
        if self.settings.production and scope.get("scheme") != "https":
            # Redirecting a POST would forward credentials that arrived insecurely.
            response = JSONResponse(
                {"detail": "HTTPS is required."}, status_code=400, headers=headers
            )
            await response(scope, receive, send)
            return

        path = scope.get("path", "")
        upload_paths = {"/api/documents/upload", "/api/personal-document/upload", "/documents"}
        auth_paths = {
            "/auth/login", "/auth/register", "/login", "/register", "/api/login", "/api/register",
            "/api/auth/login", "/api/auth/register", "/api/auth/admin/login",
        }
        if scope.get("method") == "POST" and path in upload_paths:
            body_limit = self.settings.max_upload_bytes + self.settings.multipart_overhead_bytes
        elif path in auth_paths:
            body_limit = self.settings.max_auth_request_bytes
        else:
            body_limit = self.settings.max_request_bytes

        length_values = [value for name, value in scope.get("headers", []) if name.lower() == b"content-length"]
        if len(length_values) > 1 or (length_values and not length_values[0].isdigit()):
            response = JSONResponse({"detail": "Invalid request."}, status_code=400, headers=headers)
            await response(scope, receive, send)
            return
        declared_length = int(length_values[0]) if length_values else None
        if declared_length is not None and declared_length > body_limit:
            response = JSONResponse({"detail": "Request body is too large."}, status_code=413, headers=headers)
            await response(scope, receive, send)
            return
        received_bytes = 0

        async def limited_receive():
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > body_limit:
                    raise StarletteHTTPException(status_code=413, detail="Request body is too large.")
                if not message.get("more_body", False) and declared_length is not None and received_bytes != declared_length:
                    raise StarletteHTTPException(status_code=400, detail="Invalid request.")
            return message

        route_path = path
        root_path = scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            route_path = path[len(root_path):]
        if route_path in self.docs_paths and scope.get("method") in {"GET", "HEAD"}:
            nonce = new_docs_nonce()
            scope.setdefault("state", {})["docs_csp_nonce"] = nonce
            headers.update(browser_security_headers(docs_nonce=nonce))
        request_headers = Headers(scope=scope)
        public_asset = (
            scope.get("method") in {"GET", "HEAD"}
            and _public_asset_path(path) and "authorization" not in request_headers
        )
        downstream_scope = scope
        if scope.get("method") in {"GET", "HEAD"}:
            # Decide revalidation here, after seeing response cookies/disposition.
            # StaticFiles must not emit an early 304 for a no-store response.
            downstream_scope = {**scope, "headers": [
                (name, value) for name, value in scope.get("headers", [])
                if name.lower() not in {b"if-none-match", b"if-modified-since"}
            ]}
        suppress_body = False
        empty_body_sent = False

        async def send_with_headers(message):
            nonlocal suppress_body, empty_body_sent
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                for name, value in headers.items():
                    response_headers[name] = value
                cacheable = (
                    public_asset and message["status"] in {200, 304}
                    and "set-cookie" not in response_headers
                    and response_headers.get("content-disposition", "").split(";", 1)[0].strip().lower() != "attachment"
                )
                if cacheable:
                    response_headers["Cache-Control"] = _PUBLIC_CACHE_CONTROL
                    if message["status"] == 304 or _asset_not_modified(request_headers, response_headers):
                        message["status"] = 304
                        suppress_body = True
                        for name in ("content-length", "content-type", "content-encoding", "content-range", "transfer-encoding"):
                            if name in response_headers:
                                del response_headers[name]
            elif suppress_body:
                complete = (
                    message["type"] == "http.response.pathsend"
                    or (message["type"] in {"http.response.body", "http.response.zerocopysend"} and not message.get("more_body", False))
                )
                if complete and not empty_body_sent:
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                    empty_body_sent = True
                return
            await send(message)

        await self.app(downstream_scope, limited_receive, send_with_headers)


def configure_http_security(app: FastAPI, settings: HttpSecuritySettings | None = None) -> HttpSecuritySettings:
    settings = settings or get_http_security_settings()
    if settings.production:
        if not settings.allowed_hosts:
            raise RuntimeError("Production requires explicit ALLOWED_HOSTS.")
        app.debug = False
        # FastAPI registers documentation during construction. Changing only its
        # URL attributes afterward leaves those existing routes accessible.
        documentation_paths = {app.openapi_url, app.docs_url, app.redoc_url}
        if app.docs_url:
            documentation_paths.add(app.swagger_ui_oauth2_redirect_url)
        documentation_names = {"openapi", "swagger_ui_html", "swagger_ui_redirect", "redoc_html"}
        app.router.routes[:] = [
            route for route in app.router.routes
            if not (getattr(route, "path", None) in documentation_paths
                    and getattr(route, "name", None) in documentation_names)
        ]
        app.openapi_url = app.docs_url = app.redoc_url = None
        app.swagger_ui_oauth2_redirect_url = None
    if settings.allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts), www_redirect=False)
    docs_paths = () if settings.production else configure_documentation_csp(app)
    app.add_middleware(TransportSecurityMiddleware, settings=settings, docs_paths=docs_paths)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # Pydantic error objects may include submitted passwords and tokens.
        return JSONResponse(
            {"detail": "Invalid request."}, status_code=422,
            headers=_security_headers(settings, request.scope.get("scheme", "http")),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        detail = "The service could not complete this request." if exc.status_code >= 500 else exc.detail
        headers = dict(exc.headers or {})
        headers.update(_security_headers(settings, request.scope.get("scheme", "http")))
        return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=headers)

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception):
        # Do not include request URLs, payloads, exception text, or credentials.
        logger.error("Unhandled request exception (%s).", type(exc).__name__)
        return JSONResponse(
            {"detail": "The service could not complete this request."}, status_code=500,
            headers=_security_headers(settings, request.scope.get("scheme", "http")),
        )

    return settings
