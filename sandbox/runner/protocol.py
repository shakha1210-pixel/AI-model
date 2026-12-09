"""Strict validation helpers for future sandbox worker capabilities.

This module is deliberately not wired to the API, queue, or runner. Verifying
an HMAC does not consume a nonce: callers must atomically claim the nonce and
job lease in shared durable storage before releasing any job payload.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any, Mapping

PROTOCOL_VERSION = 1
EXPECTED_AUDIENCE = "sandbox-worker"
ALLOWED_PERMISSIONS = frozenset({"claim", "read_payload", "write_result"})
MAX_CAPABILITY_TTL_SECONDS = 120
DEFAULT_CLOCK_SKEW_SECONDS = 30

_TOP_LEVEL_KEYS = {"protocol_version", "job_id", "payload_sha256", "capability"}
_CAPABILITY_KEYS = {
    "key_id", "issued_at", "expires_at", "nonce", "audience",
    "permissions", "signature",
}
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


def _reject() -> None:
    # Keep errors generic: never include untrusted payload fields in exceptions.
    raise ValueError("invalid_job_capability")


def _decode_canonical_base64url(value: str) -> bytes:
    """Decode unpadded base64url and reject non-canonical encodings."""
    try:
        decoded = base64.b64decode(value + "=", altchars=b"-_", validate=True)
    except (ValueError, base64.binascii.Error):
        _reject()
    if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != value:
        _reject()
    return decoded


def _canonical_signing_bytes(message: Mapping[str, Any]) -> bytes:
    """Return deterministic bytes for the envelope excluding the signature."""
    capability = message["capability"]
    unsigned_capability = {
        key: value for key, value in capability.items() if key != "signature"
    }
    unsigned = {
        "protocol_version": message["protocol_version"],
        "job_id": message["job_id"],
        "payload_sha256": message["payload_sha256"],
        "capability": unsigned_capability,
    }
    return json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def sign_job_message(message: Mapping[str, Any], secret: bytes) -> str:
    """Create the base64url HMAC-SHA256 signature for a prepared envelope.

    The message must already contain all required fields except capability.signature.
    This helper does not validate timestamps or authorize/consume a job.
    """
    if not isinstance(secret, bytes) or len(secret) < 32:
        _reject()
    if not isinstance(message, Mapping):
        _reject()
    capability = message.get("capability")
    if not isinstance(capability, Mapping) or "signature" in capability:
        _reject()
    try:
        digest = hmac.new(secret, _canonical_signing_bytes(message), hashlib.sha256).digest()
    except (KeyError, TypeError, ValueError):
        _reject()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def verify_job_message(
    message: Any,
    keyring: Mapping[str, bytes],
    *,
    now: int | None = None,
    max_clock_skew_seconds: int = DEFAULT_CLOCK_SKEW_SECONDS,
    max_ttl_seconds: int = MAX_CAPABILITY_TTL_SECONDS,
) -> dict[str, Any]:
    """Validate and authenticate a versioned job capability.

    A successful result is authenticated metadata only. The caller must
    atomically consume (job_id, nonce) and claim the job/lease in shared storage
    before fetching source or starting any runtime.
    """
    if not isinstance(message, dict) or set(message) != _TOP_LEVEL_KEYS:
        _reject()
    version = message["protocol_version"]
    if type(version) is not int or version != PROTOCOL_VERSION:
        _reject()
    job_id = message["job_id"]
    payload_digest = message["payload_sha256"]
    capability = message["capability"]
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
        _reject()
    if not isinstance(payload_digest, str) or not _DIGEST_RE.fullmatch(payload_digest):
        _reject()
    if not isinstance(capability, dict) or set(capability) != _CAPABILITY_KEYS:
        _reject()

    key_id = capability["key_id"]
    issued_at = capability["issued_at"]
    expires_at = capability["expires_at"]
    nonce = capability["nonce"]
    audience = capability["audience"]
    permissions = capability["permissions"]
    signature = capability["signature"]

    if not isinstance(key_id, str) or not _KEY_ID_RE.fullmatch(key_id):
        _reject()
    if type(issued_at) is not int or type(expires_at) is not int:
        _reject()
    if not isinstance(nonce, str) or not _NONCE_RE.fullmatch(nonce):
        _reject()
    if len(_decode_canonical_base64url(nonce)) != 32:
        _reject()
    if audience != EXPECTED_AUDIENCE:
        _reject()
    if (
        not isinstance(permissions, list)
        or not permissions
        or any(not isinstance(item, str) for item in permissions)
        or len(set(permissions)) != len(permissions)
        or not set(permissions).issubset(ALLOWED_PERMISSIONS)
    ):
        _reject()
    if not isinstance(signature, str) or not _SIGNATURE_RE.fullmatch(signature):
        _reject()
    if not isinstance(keyring, Mapping):
        _reject()
    secret = keyring.get(key_id)
    if not isinstance(secret, bytes) or len(secret) < 32:
        _reject()

    current_time = int(time.time()) if now is None else now
    if type(current_time) is not int or type(max_clock_skew_seconds) is not int:
        _reject()
    if type(max_ttl_seconds) is not int or max_clock_skew_seconds < 0 or max_ttl_seconds <= 0:
        _reject()
    if issued_at > current_time + max_clock_skew_seconds:
        _reject()
    if expires_at <= current_time or expires_at <= issued_at:
        _reject()
    if expires_at - issued_at > max_ttl_seconds:
        _reject()

    try:
        expected = hmac.new(
            secret, _canonical_signing_bytes(message), hashlib.sha256
        ).digest()
        supplied = _decode_canonical_base64url(signature)
    except (KeyError, TypeError, ValueError):
        _reject()
    if len(supplied) != hashlib.sha256().digest_size:
        _reject()
    if not hmac.compare_digest(expected, supplied):
        _reject()

    # Return only authenticated, bounded fields; no source or secret is present.
    return {
        "protocol_version": version,
        "job_id": job_id,
        "payload_sha256": payload_digest,
        "key_id": key_id,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "nonce": nonce,
        "audience": audience,
        "permissions": tuple(permissions),
    }
