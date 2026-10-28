"""Bounded, account-scoped caching for public-knowledge scheme answers only."""

import hashlib
import json
import math
import os
from pathlib import Path

from app.config import CHROMA_COLLECTION_NAME, CHROMA_DB_PATH, SCHEME_STORE_PATH, GROQ_MODEL
from app.core.cache import BoundedTTLCache
from app.core.models import SchemeCacheRevision
from app.core.scheme_relevance import RETRIEVAL_VERSION
from app.core.scheme_output import OUTPUT_VERSION


def _positive(name, default, cast=int):
    try:
        value = cast(os.getenv(name, str(default)))
    except (ValueError, TypeError, OverflowError):
        raise RuntimeError(f"{name} must be a positive finite number.") from None
    if value <= 0 or not math.isfinite(value):
        raise RuntimeError(f"{name} must be a positive finite number.")
    return value


def _enabled():
    value = os.getenv("CACHE_ENABLED", "true").strip().lower()
    if value not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
        raise RuntimeError("CACHE_ENABLED must be true or false.")
    return value in {"true", "1", "yes", "on"}


# Configuration is validated at startup. Disabling the cache is also checked on
# every request, so a cache bypass never serves an older retained answer.
_enabled()
scheme_cache = BoundedTTLCache(
    ttl_seconds=_positive("CACHE_TTL_SECONDS", 300, float),
    max_entries=_positive("CACHE_MAX_ENTRIES", 256),
    max_bytes=_positive("CACHE_MAX_BYTES", 16 * 1024 * 1024),
    max_entry_bytes=_positive("CACHE_MAX_ENTRY_BYTES", 1024 * 1024),
)


def clear_scheme_cache():
    """Drop local answers and prevent in-flight old results from repopulating them."""
    scheme_cache.clear()


def scheme_knowledge_revision(db):
    counter = db.get(SchemeCacheRevision, "schemes")
    return counter.revision if counter is not None else 0


def bump_scheme_knowledge_revision(db):
    """Call inside the same transaction/SQLite storage lock as a library change."""
    counter = db.get(SchemeCacheRevision, "schemes")
    if counter is None:
        db.add(SchemeCacheRevision(namespace="schemes", revision=1))
    else:
        counter.revision += 1


def _knowledge_signature():
    # Changes to a local Chroma SQLite database/WAL invalidate cached retrieval.
    # External Neo4j updates are bounded by TTL; SCHEME_CACHE_VERSION can also be
    # bumped by an ingestion/deployment process to identify a knowledge release.
    exported = Path(SCHEME_STORE_PATH)
    if exported.is_file():
        stat = exported.stat()
        return (str(exported.resolve()), stat.st_size, stat.st_mtime_ns, os.getenv("SCHEME_CACHE_VERSION", "1"))
    directory = Path(CHROMA_DB_PATH)
    files = []
    for name in ("chroma.sqlite3", "chroma.sqlite3-wal"):
        try:
            stat = (directory / name).stat()
            files.append((name, stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            files.append((name, None, None))
    return (str(directory.resolve()), CHROMA_COLLECTION_NAME, files, os.getenv("SCHEME_CACHE_VERSION", "1"))


def _cacheable(result):
    return (
        isinstance(result, dict)
        and not result.get("error")
        and result.get("route") != "error"
        and isinstance(result.get("final_answer"), str)
        and bool(result["final_answer"].strip())
    )


def cached_scheme_query(query, language="auto", use_langgraph=True, *, user_id, auth_version, knowledge_revision=0):
    """Authenticate at the route first; never cache private/chat/provider requests."""
    cleaned_query = query.strip()
    if not cleaned_query:
        raise ValueError("Query must not be empty.")
    if type(user_id) is not int or user_id <= 0 or type(auth_version) is not int or auth_version < 0:
        raise ValueError("An authenticated account and session version are required.")
    language = language if language in {"en", "hi"} else "auto"

    def compute():
        # A cache hit must not initialize Chroma, Neo4j, or an AI model.
        from app.core.workflow import run_workflow
        return run_workflow(
            query=cleaned_query,
            force_language=None if language == "auto" else language,
            use_langgraph=bool(use_langgraph),
        )

    if not _enabled():
        clear_scheme_cache()
        return compute()

    # Keys contain a digest rather than query text, credentials, or document IDs.
    parts = (3, RETRIEVAL_VERSION, OUTPUT_VERSION, user_id, auth_version, cleaned_query, language, bool(use_langgraph),
             GROQ_MODEL, knowledge_revision, _knowledge_signature())
    key = hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).digest()
    return scheme_cache.get_or_compute(key, compute, cache_if=_cacheable)
