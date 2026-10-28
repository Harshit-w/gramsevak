"""Prepare Scheme Assistant retrieval before the user application serves requests."""

from contextlib import asynccontextmanager
from time import perf_counter
import os

from starlette.concurrency import run_in_threadpool


def _preload_scheme_assistant():
    # Importing the workflow opens the configured Chroma collection and prepares
    # the existing retrieval graph. Do this at startup, not on the first query.
    from app.core.workflow import warmup_scheme_assistant
    return warmup_scheme_assistant()


@asynccontextmanager
async def scheme_assistant_lifespan(app):
    started = perf_counter()
    print("[STARTUP] Loading Scheme Assistant vector database and embedding model...", flush=True)
    try:
        status = await run_in_threadpool(_preload_scheme_assistant)
    except Exception as exc:
        # A missing model/database must not prevent login or the other portals.
        print(f"[WARN] Scheme Assistant startup preload failed: {type(exc).__name__}", flush=True)
        status = {"status": "unavailable", "vector_ready": False, "keyword_ready": False}
    app.state.scheme_assistant_startup = {**status, "seconds": round(perf_counter() - started, 2)}
    if status.get("vector_ready"):
        print(f"[STARTUP] Scheme Assistant vector search ready in {perf_counter() - started:.2f}s", flush=True)
    else:
        if os.getenv("APP_ENV", "development").strip().lower() in {"production", "staging"}:
            raise RuntimeError("Production scheme retrieval is unavailable. Verify SCHEME_STORE_PATH and the embedding model before starting the public server.")
        print("[WARN] Scheme Assistant vector search is unavailable; existing fallback remains enabled.", flush=True)
    # Uvicorn waits for this yield before announcing application startup complete.
    yield
