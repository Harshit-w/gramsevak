"""Web Based Assistant cache with local and cross-worker request coalescing."""

import hashlib
import json
import os
from functools import lru_cache
from time import monotonic, sleep, time
from uuid import uuid4

from app.core.cache import BoundedTTLCache


local_cache = BoundedTTLCache(ttl_seconds=300, max_entries=128,
                             max_bytes=4 * 1024 * 1024, max_entry_bytes=128 * 1024)

# Longer than the maximum configured Groq read/connect timeouts. A
# crashed worker's lease expires so another worker can generate the answer.
_LOCK_SECONDS = 120
_WAIT_SECONDS = 125
_POLL_SECONDS = 0.1


class GeneralCacheWaitTimeout(RuntimeError):
    pass


@lru_cache(maxsize=4)
def _redis_client(url):
    # Optional dependency: the website must still start without Redis installed.
    from redis import Redis
    return Redis.from_url(url, socket_connect_timeout=0.3, socket_timeout=0.3,
                          decode_responses=True, retry_on_timeout=False,
                          max_connections=8)


def cached_general_reply(parts, compute):
    enabled = os.getenv("GENERAL_CACHE_ENABLED", os.getenv("CACHE_ENABLED", "true"))
    if enabled.strip().lower() not in {"true", "1", "yes", "on"}:
        local_cache.clear()
        return compute()
    key = "gramsevak:general:groq-web:v2:" + hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    try:
        ttl = max(1, min(3600, int(os.getenv("GENERAL_CACHE_TTL_SECONDS", "300"))))
    except ValueError:
        ttl = 300

    def load():
        url = os.getenv("GENERAL_REDIS_URL", os.getenv("REDIS_URL", "")).strip()
        if url:
            try:
                client = _redis_client(url)
            except Exception:
                # Redis remains optional. Local single-flight caching still works.
                return _fresh_reply(compute, ttl)
            return _redis_reply(client, key, compute, ttl)
        return _fresh_reply(compute, ttl)

    value = local_cache.get_or_compute(key, load, ttl=ttl, cache_if=_cacheable)
    # A Redis hit near expiry must not acquire a fresh full local TTL.
    if value.get("expires_at", 0) <= time():
        local_cache.invalidate(key)
        value = local_cache.get_or_compute(key, load, ttl=ttl, cache_if=_cacheable)
    return value


def _fresh_reply(compute, ttl):
    return {**compute(), "expires_at": time() + ttl}


def _read_reply(client, key):
    raw = client.get(key)
    if raw and len(raw) <= 128 * 1024:
        try:
            value = json.loads(raw)
            if _cacheable(value) and value.get("expires_at", 0) > time():
                return value
        except (ValueError, TypeError):
            pass
    return None


def _finish_lease(client, lock_key, token, *, key=None, value=None, ttl=None):
    """Publish and release atomically, only while this worker owns the lease.

    WATCH also protects against expiration/replacement between GET and EXEC.
    A late worker must not overwrite a newer reply or delete a new owner's lock.
    """
    try:
        encoded = json.dumps(value, ensure_ascii=False) if _cacheable(value) else None
        if encoded is not None and len(encoded.encode()) > 128 * 1024:
            encoded = None
        with client.pipeline() as pipe:
            pipe.watch(lock_key)
            if pipe.get(lock_key) != token:
                return False
            pipe.multi()
            if encoded is not None:
                pipe.setex(key, ttl, encoded)
            pipe.delete(lock_key)
            pipe.execute()
        return True
    except Exception:
        # Redis outages must not discard an answer already generated successfully.
        return False


def _redis_reply(client, key, compute, ttl):
    """One generation per key across workers, while Redis is available."""
    lock_key, token = key + ":lock", uuid4().hex
    deadline = monotonic() + _WAIT_SECONDS
    try:
        while True:
            value = _read_reply(client, key)
            if value is not None:
                return value
            if client.set(lock_key, token, nx=True, ex=_LOCK_SECONDS):
                break
            if monotonic() >= deadline:
                raise GeneralCacheWaitTimeout("Timed out waiting for a Web Based Assistant answer")
            sleep(_POLL_SECONDS)
    except GeneralCacheWaitTimeout:
        raise
    except Exception:
        # Fail open to local generation when coordination is unavailable.
        return _fresh_reply(compute, ttl)

    released = False
    try:
        # The previous owner may have published between our GET and SET NX.
        try:
            value = _read_reply(client, key)
        except Exception:
            value = None
        if value is not None:
            return value
        # Keep compute outside Redis error handlers: a provider failure must not
        # accidentally trigger a second generation or be stored as an answer.
        value = _fresh_reply(compute, ttl)
        released = _finish_lease(client, lock_key, token, key=key, value=value, ttl=ttl)
        return value
    finally:
        if not released:
            _finish_lease(client, lock_key, token)


def _cacheable(value):
    return (isinstance(value, dict) and value.get("cacheable") is True
            and value.get("provider") == "groq" and value.get("mode") == "web"
            and isinstance(value.get("content"), str) and bool(value["content"].strip()))
