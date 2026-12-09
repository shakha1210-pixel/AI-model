import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "sandbox_runner", Path(__file__).parents[1] / "sandbox" / "runner" / "runner.py"
)
_runner = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_runner)


def test_valid_job_is_still_fail_closed():
    result = _runner.handle_request(
        {"job_id": "job-1", "language": "python", "source": "print('hello')"}
    )
    assert result == {
        "status": "unavailable",
        "error": "execution_disabled",
        "job_id": "job-1",
    }


def test_rejects_extra_fields():
    result = _runner.handle_request(
        {"job_id": "job-1", "language": "python", "source": "x", "command": "id"}
    )
    assert result["error"] == "invalid_job_envelope"


def test_rejects_unsupported_language():
    result = _runner.handle_request(
        {"job_id": "job-1", "language": "bash", "source": "echo unsafe"}
    )
    assert result["error"] == "unsupported_language"


def test_rejects_oversized_source():
    result = _runner.handle_request(
        {"job_id": "job-1", "language": "python", "source": "x" * (_runner.MAX_SOURCE_BYTES + 1)}
    )
    assert result["error"] == "source_too_large"


def test_never_echoes_submitted_source():
    source = "SECRET_MARKER_DO_NOT_ECHO"
    result = _runner.handle_request(
        {"job_id": "job-1", "language": "python", "source": source}
    )
    assert source not in str(result)
    assert result["error"] == "execution_disabled"
