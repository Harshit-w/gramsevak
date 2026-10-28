"""Browser policies and nonce handling for FastAPI's development-only docs."""

import re
import secrets

from starlette.routing import request_response


def browser_security_headers(*, production=False, docs_nonce=None):
    scripts = "'self' https://challenges.cloudflare.com"
    styles = "'self' 'unsafe-inline' https://fonts.googleapis.com"
    images = "'self' data: blob: https://images.unsplash.com"
    if docs_nonce:
        scripts += f" 'nonce-{docs_nonce}' https://cdn.jsdelivr.net"
        styles += " https://cdn.jsdelivr.net"
        images += " https://fastapi.tiangolo.com"
    policy = [
        "default-src 'none'",
        f"script-src {scripts}",
        "script-src-attr 'none'",
        f"style-src {styles}",
        "font-src 'self' https://fonts.gstatic.com",
        f"img-src {images}",
        "connect-src 'self' https://challenges.cloudflare.com",
        "frame-src 'self' blob: https://challenges.cloudflare.com",
        "media-src 'self' blob:",
        "worker-src 'none'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
    if production:
        policy.append("upgrade-insecure-requests")
    return {
        "Content-Security-Policy": "; ".join(policy),
        "X-Frame-Options": "DENY",
        # Voice input is intentional; other powerful features are unused.
        "Permissions-Policy": "camera=(), geolocation=(), payment=(), usb=(), microphone=(self)",
        "X-Permitted-Cross-Domain-Policies": "none",
    }


def new_docs_nonce():
    return secrets.token_urlsafe(24)


def configure_documentation_csp(app):
    """Nonce only the built-in trusted documentation HTML, never uploaded HTML."""
    paths = []
    for route in app.router.routes:
        if getattr(route, "name", None) not in {"swagger_ui_html", "swagger_ui_redirect", "redoc_html"}:
            continue
        paths.append(route.path)
        if getattr(route.endpoint, "_docs_csp_wrapped", False):
            continue

        def wrap(endpoint):
            async def documentation(request):
                response = await endpoint(request)
                nonce = request.scope.get("state", {}).get("docs_csp_nonce")
                if nonce and response.headers.get("content-type", "").startswith("text/html"):
                    html = response.body.decode("utf-8")
                    html = re.sub(r"<script(?=[\s>])", f'<script nonce="{nonce}"', html, flags=re.IGNORECASE)
                    response.body = html.encode("utf-8")
                    response.headers["content-length"] = str(len(response.body))
                return response

            documentation._docs_csp_wrapped = True
            return documentation

        route.endpoint = wrap(route.endpoint)
        route.app = request_response(route.endpoint)
    return tuple(paths)
