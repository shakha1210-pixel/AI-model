"""Validation-only sandbox worker prototype.

This process deliberately DOES NOT execute submitted source code. It validates a
small JSON job envelope and returns execution_disabled until a separately
reviewed gVisor/Firecracker runtime adapter is implemented.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

MAX_REQUEST_BYTES = 128 * 1024
MAX_SOURCE_BYTES = 64 * 1024
ALLOWED_KEYS = {"job_id", "language", "source"}
JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def handle_request(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != ALLOWED_KEYS:
        return {"status": "rejected", "error": "invalid_job_envelope"}
    job_id = payload.get("job_id")
    language = payload.get("language")
    source = payload.get("source")
    if not isinstance(job_id, str) or not JOB_ID_PATTERN.fullmatch(job_id):
        return {"status": "rejected", "error": "invalid_job_id"}
    if language != "python":
        return {"status": "rejected", "error": "unsupported_language"}
    if not isinstance(source, str):
        return {"status": "rejected", "error": "invalid_source"}
    try:
        source_size = len(source.encode("utf-8"))
    except UnicodeEncodeError:
        return {"status": "rejected", "error": "invalid_source_encoding"}
    if source_size > MAX_SOURCE_BYTES:
        return {"status": "rejected", "error": "source_too_large"
        }
    # Never log or echo source. This prototype intentionally performs no exec,
    # eval, subprocess, shell, or runtime invocation.
    return {
        "status": "unavailable",
        "error": "execution_disabled",
        "job_id": job_id,
    }


def main() -> int:
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        result = {"status": "rejected", "error": "request_too_large"}
    else:
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            result = {"status": "rejected", "error": "invalid_json"}
        else:
            result = handle_request(payload)
    sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
