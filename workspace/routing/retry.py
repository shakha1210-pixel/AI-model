"""Provider retry-hint parsing ported from FreeLLMAPI's provider base layer.

Only bounded numeric delays leave this module. Upstream error bodies are never
stored in exceptions or logs, and malformed/hostile hints cannot create
unbounded cooldowns.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

MAX_RETRY_AFTER_SECONDS = 24 * 60 * 60

_PROTOBUF_DURATION = re.compile(r"^(\d+(?:\.\d+)?)s$")
_PROSE_RETRY = re.compile(
    r"(?:try again|retry)\s+(?:in|after)\s+"
    r"(\d+(?:\.\d+)?\s*[a-z]+(?:\s*\d+(?:\.\d+)?\s*[a-z]+)*)",
    re.IGNORECASE,
)
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]+)", re.IGNORECASE)
_UNIT_SECONDS = {
    "ms": 0.001,
    "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0,
    "m": 60.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0,
    "h": 3600.0, "hour": 3600.0, "hours": 3600.0,
}


def _bounded(value: float) -> float | None:
    if value < 0:
        return None
    if value != value or value == float("inf"):
        return None
    return min(value, float(MAX_RETRY_AFTER_SECONDS))


def parse_retry_after_header(value: str | None, *, now: datetime | None = None) -> float | None:
    """Parse delta-seconds or an HTTP date, clamped to 24 hours."""
    if not value:
        return None
    raw = value.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return _bounded(float(raw))
    try:
        target = parsedate_to_datetime(raw)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return _bounded((target - current).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _find_structured_delay(value: Any, depth: int = 0) -> float | None:
    if depth > 6 or value is None:
        return None
    if isinstance(value, list):
        for item in value:
            found = _find_structured_delay(item, depth + 1)
            if found is not None:
                return found
        return None
    if not isinstance(value, dict):
        return None

    for key, item in value.items():
        normalized = str(key).lower().replace("_", "").replace("-", "")
        if normalized in {"retrydelay", "retryafter", "retryafterseconds"}:
            if isinstance(item, (int, float)) and not isinstance(item, bool):
                parsed = _bounded(float(item))
                if parsed is not None:
                    return parsed
            if isinstance(item, str):
                raw = item.strip()
                duration = _PROTOBUF_DURATION.fullmatch(raw)
                if duration:
                    parsed = _bounded(float(duration.group(1)))
                    if parsed is not None:
                        return parsed
                if re.fullmatch(r"\d+(?:\.\d+)?", raw):
                    parsed = _bounded(float(raw))
                    if parsed is not None:
                        return parsed
        found = _find_structured_delay(item, depth + 1)
        if found is not None:
            return found
    return None


def parse_stated_retry_after(body: Any) -> float | None:
    """Read structured RetryInfo or an explicit retry phrase from an error."""
    structured = _find_structured_delay(body)
    if structured is not None:
        return structured
    if isinstance(body, str):
        text = body
    else:
        try:
            import json
            text = json.dumps(body, ensure_ascii=False) if body is not None else ""
        except (TypeError, ValueError):
            text = ""
    match = _PROSE_RETRY.search(text)
    if not match:
        return None
    total = 0.0
    found = False
    for amount, unit_name in _DURATION_PART.findall(match.group(1)):
        unit = _UNIT_SECONDS.get(unit_name.lower())
        if unit is None:
            break
        total += float(amount) * unit
        found = True
    return _bounded(total) if found else None


def retry_delay_from_response(header: str | None, body: Any = None) -> float | None:
    """Standard Retry-After wins; structured/prose body is the fallback."""
    header_delay = parse_retry_after_header(header)
    return header_delay if header_delay is not None else parse_stated_retry_after(body)



# Provider rejection classes ported from FreeLLMAPI's error-classify layer.
# Authentication failures and ambiguous 403s remain fatal; only statuses that
# indicate a route/model-specific limitation or transient upstream failure may
# advance to another explicitly configured user-owned route.
_FALLBACK_ELIGIBLE_STATUSES = frozenset({
    402, 404, 405, 408, 409, 410, 413, 422, 425, 429,
})


def is_fallback_eligible_status(status_code: int | None) -> bool:
    """Whether an upstream HTTP status permits trying the next configured route.

    401/403/400 are intentionally excluded: they can indicate invalid
    credentials, model-tier access restrictions, or a client request problem.
    A later classifier may safely distinguish model-tier 403s from auth errors.
    """
    if status_code is None:
        return False
    return status_code in _FALLBACK_ELIGIBLE_STATUSES or status_code >= 500
