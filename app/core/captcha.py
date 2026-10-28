"""Optional Turnstile validation for public authentication forms only."""

from dataclasses import dataclass, field
import json
import os
import re

import httpx
from fastapi import HTTPException

from app.core.rate_limits import client_address, request_limiter


SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")


@dataclass(frozen=True)
class CaptchaSettings:
    enabled: bool = False
    site_key: str = ""
    secret_key: str = field(default="", repr=False)
    allowed_hostnames: tuple[str, ...] = ()
    login_threshold: int = 3


def get_captcha_settings():
    enabled = os.getenv("CAPTCHA_ENABLED", "false").strip().lower()
    if enabled not in {"true", "false"}:
        raise RuntimeError("CAPTCHA_ENABLED must be true or false.")
    if enabled == "false":
        return CaptchaSettings()
    site = os.getenv("TURNSTILE_SITE_KEY", "").strip()
    secret = os.getenv("TURNSTILE_SECRET_KEY", "").strip()
    hosts = tuple(dict.fromkeys(part.strip().lower() for part in os.getenv("TURNSTILE_ALLOWED_HOSTNAMES", "").split(",") if part.strip()))
    threshold = os.getenv("CAPTCHA_LOGIN_THRESHOLD", "3")
    if not site or not secret or len(site) > 200 or len(secret) > 200 or not site.isascii() or not secret.isascii():
        raise RuntimeError("Enabled CAPTCHA requires valid Turnstile site and secret keys.")
    if not hosts or any(not _HOST.fullmatch(host) or ".." in host for host in hosts):
        raise RuntimeError("Enabled CAPTCHA requires exact TURNSTILE_ALLOWED_HOSTNAMES without schemes, ports or wildcards.")
    if not threshold.isascii() or not threshold.isdigit() or not 1 <= int(threshold) <= 10:
        raise RuntimeError("CAPTCHA_LOGIN_THRESHOLD must be between 1 and 10.")
    if os.getenv("APP_ENV", "development").strip().lower() in {"production", "staging"}:
        if site.startswith(("1x000", "2x000", "3x000")) or secret.startswith(("1x000", "2x000", "3x000")):
            raise RuntimeError("Turnstile testing keys are not permitted in production or staging.")
    return CaptchaSettings(True, site, secret, hosts, int(threshold))


def settings_for(request):
    settings = getattr(request.app.state, "captcha_settings", None)
    return settings if settings is not None else get_captcha_settings()


def configure_captcha(app):
    app.state.captcha_settings = get_captcha_settings()


def public_config(request):
    settings = settings_for(request)
    return {"enabled": settings.enabled, "site_key": settings.site_key if settings.enabled else None}


def _challenge(code):
    return HTTPException(403, detail={"code": code, "message": "Complete the security check and try again."})


def _verify_token(settings, token, action):
    """Never log tokens, secrets, provider errors or request contents."""
    try:
        # Fixed destination, verified TLS, no redirects/proxy environment overrides.
        with httpx.Client(timeout=5.0, verify=True, follow_redirects=False, trust_env=False) as client:
            with client.stream("POST", SITEVERIFY_URL, data={"secret": settings.secret_key, "response": token}) as response:
                if response.status_code != 200:
                    raise ValueError("CAPTCHA provider unavailable")
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > 16384:
                        raise ValueError("Invalid CAPTCHA response")
                result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError("Invalid CAPTCHA response")
        errors = result.get("error-codes", [])
        if not isinstance(errors, list) or any(not isinstance(code, str) for code in errors):
            raise ValueError("Invalid CAPTCHA response")
    except (httpx.HTTPError, ValueError, TypeError):
        raise HTTPException(503, "The security check is temporarily unavailable. Please try again.", headers={"Retry-After": "5"}) from None
    if any(code in {"missing-input-secret", "invalid-input-secret", "internal-error"} for code in errors):
        raise HTTPException(503, "The security check is temporarily unavailable. Please try again.", headers={"Retry-After": "5"})
    if (result.get("success") is not True or bool(errors) or result.get("action") != action
            or result.get("hostname") not in settings.allowed_hostnames):
        raise _challenge("captcha_invalid")


def verify_captcha(request, token, *, action, username=None):
    settings = settings_for(request)
    if not settings.enabled:
        return
    required = action == "register"
    if action == "login":
        limiter = request_limiter(request)
        required = (
            limiter.attempts("login_account", username, 900) >= settings.login_threshold
            or limiter.attempts("login_ip", client_address(request.scope), 60) >= settings.login_threshold
        )
    if not required and token is None:
        return
    if not token:
        raise _challenge("captcha_required")
    if not isinstance(token, str) or len(token) > 2048 or any(not "!" <= character <= "~" for character in token):
        raise _challenge("captcha_invalid")
    _verify_token(settings, token, action)
