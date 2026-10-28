"""A bounded in-process TTL/LRU cache with copy isolation and single-flight loads."""

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
import json
import math
from threading import Event, RLock, get_ident
from time import monotonic
from typing import Any, Callable, Hashable


@dataclass(frozen=True)
class _Entry:
    payload: bytes
    expires_at: float
    size: int


@dataclass
class _Flight:
    owner: int
    generation: int
    event: Event = field(default_factory=Event)
    cancelled: bool = False
    result: Any = None
    error: BaseException | None = None


def _positive_seconds(value: float, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive finite number.")
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a positive finite number.") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"{name} must be a positive finite number.")
    return seconds


class BoundedTTLCache:
    """Cache successful JSON-serializable values within encoded byte/count limits.

    Factories and optional ``cache_if(value)`` predicates run outside the lock.
    Predicates can reject application error responses. Exceptions are delivered to
    the current flight's callers and never retained as cached entries. Values are
    serialized to bounded UTF-8 JSON bytes for storage. Every caller receives a
    fresh value, including copies of uncached flight results. Cached values use
    JSON's native types, matching their representation in an API response.

    Invalidation cancels the old flight's insertion and makes its waiters retry.
    An already running factory still returns its result to its original caller.
    Byte accounting measures compact UTF-8 JSON; ``evictions`` counts removals
    required by capacity limits, while expiration/invalidation do not count.
    """

    def __init__(
        self,
        *,
        max_entries: int = 256,
        max_bytes: int = 16 * 1024 * 1024,
        max_entry_bytes: int = 1024 * 1024,
        ttl_seconds: float = 300,
        clock: Callable[[], float] = monotonic,
    ):
        for name, value in (("max_entries", max_entries), ("max_bytes", max_bytes), ("max_entry_bytes", max_entry_bytes)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer.")
        if not callable(clock):
            raise TypeError("clock must be callable.")
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.max_entry_bytes = max_entry_bytes
        self.ttl_seconds = _positive_seconds(ttl_seconds, "ttl_seconds")
        self._clock = clock
        self._lock = RLock()
        self._entries: OrderedDict[Hashable, _Entry] = OrderedDict()
        self._flights: dict[Hashable, _Flight] = {}
        self._generation = 0
        self._bytes = 0
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    def _expire(self, now: float) -> None:
        for key in [key for key, entry in self._entries.items() if entry.expires_at <= now]:
            self._bytes -= self._entries.pop(key).size

    def _encode(self, value: Any) -> bytes | None:
        """Stop encoding once an entry cannot fit; unsupported values stay uncached."""
        limit = min(self.max_bytes, self.max_entry_bytes)
        size = 0
        chunks = []
        try:
            encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            for chunk in encoder.iterencode(value):
                encoded = chunk.encode("utf-8")
                size += len(encoded)
                if size > limit:
                    return None
                chunks.append(encoded)
        except (TypeError, ValueError, UnicodeError, RecursionError):
            return None
        return b"".join(chunks)

    def _fail(self, key: Hashable, flight: _Flight, error: BaseException) -> None:
        with self._lock:
            flight.error = error
            if self._flights.get(key) is flight:
                self._flights.pop(key)
            flight.event.set()

    def get_or_compute(
        self,
        key: Hashable,
        factory: Callable[[], Any],
        ttl: float | None = None,
        cache_if: Callable[[Any], bool] | None = None,
    ) -> Any:
        if not callable(factory):
            raise TypeError("factory must be callable.")
        if cache_if is not None and not callable(cache_if):
            raise TypeError("cache_if must be callable.")
        duration = self.ttl_seconds if ttl is None else _positive_seconds(ttl, "ttl")
        counted = False
        while True:
            with self._lock:
                self._expire(self._clock())
                entry = self._entries.get(key)
                if entry is not None:
                    self._entries.move_to_end(key)
                    if not counted:
                        self._hits += 1
                    payload = entry.payload
                    owner = False
                    cached = True
                else:
                    if not counted:
                        self._misses += 1
                        counted = True
                    cached = False
                    flight = self._flights.get(key)
                    owner = flight is None
                    if owner:
                        self._generation += 1
                        flight = _Flight(get_ident(), self._generation)
                        self._flights[key] = flight
                    elif flight.owner == get_ident():
                        raise RuntimeError("A cache factory cannot recursively load its own key.")
            if cached:
                return json.loads(payload)
            if owner:
                break
            flight.event.wait()
            with self._lock:
                if flight.cancelled:
                    continue
                error, snapshot = flight.error, flight.result
            if error is not None:
                raise error
            return deepcopy(snapshot)

        try:
            value = factory()
            eligible = cache_if(value) if cache_if is not None else True
            snapshot = deepcopy(value)
            payload = self._encode(snapshot) if eligible else None
            if payload is not None:
                snapshot = json.loads(payload)
            with self._lock:
                if not flight.cancelled and self._flights.get(key) is flight:
                    if payload is not None:
                        now = self._clock()
                        self._expire(now)
                        previous = self._entries.pop(key, None)
                        if previous is not None:
                            self._bytes -= previous.size
                        self._entries[key] = _Entry(payload, now + duration, len(payload))
                        self._bytes += len(payload)
                        while len(self._entries) > self.max_entries or self._bytes > self.max_bytes:
                            _, removed = self._entries.popitem(last=False)
                            self._bytes -= removed.size
                            self._evictions += 1
                    self._flights.pop(key)
                flight.result = snapshot
                flight.event.set()
        except BaseException as error:
            # KeyboardInterrupt/SystemExit from a loader must also release waiters.
            self._fail(key, flight, error)
            raise
        return deepcopy(snapshot)

    def invalidate(self, key: Hashable) -> bool:
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is not None:
                self._bytes -= entry.size
            flight = self._flights.pop(key, None)
            if flight is not None:
                flight.cancelled = True
                flight.event.set()
            return entry is not None or flight is not None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
            for flight in self._flights.values():
                flight.cancelled = True
                flight.event.set()
            self._flights.clear()

    def info(self) -> dict[str, int]:
        with self._lock:
            self._expire(self._clock())
            return {
                "hits": self._hits,
                "misses": self._misses,
                "entries": len(self._entries),
                "bytes": self._bytes,
                "evictions": self._evictions,
            }
