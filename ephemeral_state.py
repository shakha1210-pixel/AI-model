"""Short-lived, one-time state shared across Apeiron application replicas.

Redis is used whenever REDIS_URL is configured. A configured but unavailable
Redis backend fails closed; process-local storage is only a development fallback.
"""
import os
import threading
import time

REDIS_URL = os.getenv("REDIS_URL", "").strip()
_KEY_PREFIX = "apeiron:ephemeral:"
_GET_DELETE_SCRIPT = """
local value = redis.call('GET', KEYS[1])
if value then
  redis.call('DEL', KEYS[1])
end
return value
"""

_redis_client = None
_redis_lock = threading.Lock()
_memory: dict[str, tuple[str, float]] = {}
_memory_lock = threading.Lock()


class StateStoreUnavailable(Exception):
    """The configured shared state backend cannot safely serve a request."""


def _get_redis():
    global _redis_client
    if not REDIS_URL:
        return None
    if _redis_client is None:
        with _redis_lock:
            if _redis_client is None:
                try:
                    from redis import Redis
                    _redis_client = Redis.from_url(
                        REDIS_URL,
                        decode_responses=True,
                        socket_connect_timeout=2,
                        socket_timeout=2,
                        retry_on_timeout=False,
                        health_check_interval=30,
                    )
                except Exception as exc:
                    raise StateStoreUnavailable("Shared state backend is unavailable.") from exc
    return _redis_client


def put(key: str, value: str, ttl_seconds: int) -> None:
    if not key or ttl_seconds <= 0:
        raise ValueError("A non-empty key and positive TTL are required.")
    redis = _get_redis()
    if redis is not None:
        try:
            redis.set(_KEY_PREFIX + key, value, ex=ttl_seconds)
            return
        except Exception as exc:
            raise StateStoreUnavailable("Shared state backend is unavailable.") from exc
    with _memory_lock:
        _memory[key] = (value, time.monotonic() + ttl_seconds)


def get(key: str) -> str | None:
    redis = _get_redis()
    if redis is not None:
        try:
            return redis.get(_KEY_PREFIX + key)
        except Exception as exc:
            raise StateStoreUnavailable("Shared state backend is unavailable.") from exc
    with _memory_lock:
        item = _memory.get(key)
        if item is None:
            return None
        value, expires_at = item
        if time.monotonic() >= expires_at:
            _memory.pop(key, None)
            return None
        return value


def consume(key: str) -> str | None:
    """Atomically read and delete a value so it can only be used once."""
    redis = _get_redis()
    if redis is not None:
        try:
            return redis.eval(_GET_DELETE_SCRIPT, 1, _KEY_PREFIX + key)
        except Exception as exc:
            raise StateStoreUnavailable("Shared state backend is unavailable.") from exc
    with _memory_lock:
        item = _memory.pop(key, None)
        if item is None:
            return None
        value, expires_at = item
        return value if time.monotonic() < expires_at else None
