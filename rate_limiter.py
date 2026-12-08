"""Shared, Redis-backed sliding-window rate limits with a local development fallback."""

import hashlib
import os
import threading
import time
import uuid
from collections import defaultdict, deque

MAX_REQUESTS = int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "20"))
WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))
AUTH_MAX_REQUESTS = int(os.getenv("AUTH_RATE_LIMIT_MAX_REQUESTS", "8"))
AUTH_WINDOW_SECONDS = int(os.getenv("AUTH_RATE_LIMIT_WINDOW_SECONDS", "300"))
REDIS_URL = os.getenv("REDIS_URL", "").strip()

_buckets: dict[str, dict[str, deque]] = defaultdict(lambda: defaultdict(deque))
_redis_client = None
_redis_client_lock = threading.Lock()

SLIDING_WINDOW_SCRIPT = r'''
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local max_requests = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local used = redis.call('ZCARD', key)
if used >= max_requests then
  return {0, used}
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return {1, used + 1}
'''


class RateLimitExceeded(Exception):
    pass


class RateLimitBackendUnavailable(Exception):
    pass


def _get_redis_client():
    global _redis_client
    if not REDIS_URL:
        return None
    if _redis_client is None:
        with _redis_client_lock:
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
                    raise RateLimitBackendUnavailable("Rate limit Redis backend is unavailable.") from exc
    return _redis_client


def _redis_key(bucket: str, client_key: str) -> str:
    digest = hashlib.sha256(client_key.encode("utf-8")).hexdigest()
    return f"apeiron:rate-limit:{bucket}:{digest}"


def _memory_check(bucket: str, client_key: str, max_requests: int, window_seconds: int) -> None:
    now = time.monotonic()
    window = _buckets[bucket][client_key]
    while window and now - window[0] > window_seconds:
        window.popleft()
    if len(window) >= max_requests:
        raise RateLimitExceeded(
            f"Juda ko'p so'rov yubordingiz. {window_seconds} soniyada "
            f"ko'pi bilan {max_requests} ta so'rov yuborish mumkin."
        )
    window.append(now)


def _check(bucket: str, client_key: str, max_requests: int, window_seconds: int) -> None:
    redis_client = _get_redis_client()
    if redis_client is None:
        _memory_check(bucket, client_key, max_requests, window_seconds)
        return
    now_ms = int(time.time() * 1000)
    try:
        allowed, _used = redis_client.eval(
            SLIDING_WINDOW_SCRIPT,
            1,
            _redis_key(bucket, client_key),
            now_ms,
            window_seconds * 1000,
            max_requests,
            uuid.uuid4().hex,
        )
    except Exception as exc:
        raise RateLimitBackendUnavailable("Rate limit Redis backend is unavailable.") from exc
    if int(allowed) != 1:
        raise RateLimitExceeded(
            f"Juda ko'p so'rov yubordingiz. {window_seconds} soniyada "
            f"ko'pi bilan {max_requests} ta so'rov yuborish mumkin."
        )


def check_rate_limit(client_key: str) -> None:
    """Apply the /chat cost-control limit."""
    _check("chat", client_key, MAX_REQUESTS, WINDOW_SECONDS)


def get_status(client_key: str) -> dict:
    """Return current /chat usage without consuming a request."""
    redis_client = _get_redis_client()
    if redis_client is None:
        now = time.monotonic()
        window = _buckets["chat"][client_key]
        while window and now - window[0] > WINDOW_SECONDS:
            window.popleft()
        used = len(window)
    else:
        now_ms = int(time.time() * 1000)
        key = _redis_key("chat", client_key)
        try:
            redis_client.zremrangebyscore(key, "-inf", now_ms - WINDOW_SECONDS * 1000)
            used = int(redis_client.zcard(key))
        except Exception as exc:
            raise RateLimitBackendUnavailable("Rate limit Redis backend is unavailable.") from exc
    return {
        "remaining": max(0, MAX_REQUESTS - used),
        "max_requests": MAX_REQUESTS,
        "window_seconds": WINDOW_SECONDS,
    }


def check_auth_rate_limit(client_key: str) -> None:
    """Apply the mandatory login/registration brute-force limit."""
    _check("auth", client_key, AUTH_MAX_REQUESTS, AUTH_WINDOW_SECONDS)
