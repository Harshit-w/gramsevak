"""Fail closed on unsafe public-registration and production database settings."""

import os


def registration_enabled() -> bool:
    production = os.getenv("APP_ENV", "development").strip().lower() in {"staging", "production"}
    value = os.getenv("REGISTRATION_ENABLED", "false" if production else "true").strip().lower()
    if value not in {"true", "false"}:
        raise RuntimeError("REGISTRATION_ENABLED must be true or false.")
    return value == "true"


def validate_production_settings():
    enabled = registration_enabled()
    if os.getenv("APP_ENV", "development").strip().lower() not in {"staging", "production"}:
        return
    if enabled and os.getenv("CAPTCHA_ENABLED", "false").strip().lower() != "true":
        raise RuntimeError("Public registration in production requires CAPTCHA_ENABLED=true.")
    # Remote databases must authenticate and verify the server certificate.
    uri = os.getenv("NEO4J_URI", "").strip()
    if uri and not uri.startswith(("neo4j+s://", "bolt+s://")):
        raise RuntimeError("Production Neo4j requires a certificate-verified neo4j+s:// or bolt+s:// URI.")

