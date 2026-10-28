"""Validate future server configuration without opening the application DB.

Run in a clean runtime environment: python -m scripts.check_production
This does not provision certificates or prove network/firewall configuration.
"""

import importlib.metadata
import os

from app.config import SCHEME_STORE_PATH
from app.core.captcha import get_captcha_settings
from app.core.deployment import validate_production_settings
from app.core.http_security import get_http_security_settings
from app.core.readonly_scheme_store import ReadOnlySchemeStore


def main():
    settings = get_http_security_settings()
    if not settings.production:
        raise RuntimeError("Set APP_ENV=production or staging in the deployment environment.")
    validate_production_settings()
    get_captcha_settings()
    # Importing this module also validates independent production signing keys.
    from app.core import security
    assert security.APP_ENV in {"production", "staging"}
    try:
        importlib.metadata.version("chromadb")
    except importlib.metadata.PackageNotFoundError:
        pass
    else:
        raise RuntimeError("ChromaDB is installed. Build a clean runtime from requirements.txt, excluding offline ingestion tools.")
    for name in ("GROQ_API_KEY", "TAVILY_API_KEY"):
        if not os.getenv(name, "").strip():
            raise RuntimeError(f"{name} must be configured before enabling the public assistants.")
    store = ReadOnlySchemeStore(SCHEME_STORE_PATH)
    print(f"Production configuration checks passed; {store.count()} knowledge chunks. Verify live TLS, proxy trust, file permissions and backups on the target server.")


if __name__ == "__main__":
    main()
