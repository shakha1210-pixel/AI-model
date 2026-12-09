import ast
import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
RUNNER_PATH = ROOT / "sandbox" / "runner" / "runner.py"
DOCKERFILE_PATH = ROOT / "sandbox" / "runner" / "Dockerfile"

_SPEC = importlib.util.spec_from_file_location("sandbox_runner", RUNNER_PATH)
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


def test_rejects_job_ids_that_could_be_paths_or_log_injections():
    for job_id in ("../etc/passwd", "job\nforged-log", "job/1", ""):
        result = _runner.handle_request(
            {"job_id": job_id, "language": "python", "source": ""}
        )
        assert result["error"] == "invalid_job_id"


def test_rejects_unpaired_unicode_surrogates_without_crashing():
    result = _runner.handle_request(
        {"job_id": "job-1", "language": "python", "source": "\ud800"}
    )
    assert result["error"] == "invalid_source_encoding"


def test_runner_source_has_no_execution_or_host_access_primitives():
    tree = ast.parse(RUNNER_PATH.read_text(encoding="utf-8"))
    forbidden_modules = {"subprocess", "os", "socket", "pty", "ctypes"}
    forbidden_calls = {"exec", "eval", "compile", "__import__"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = (
                [alias.name.split(".")[0] for alias in node.names]
                if isinstance(node, ast.Import)
                else [(node.module or "").split(".")[0]]
            )
            assert not forbidden_modules.intersection(names)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in forbidden_calls


def test_worker_image_uses_non_root_user_and_isolated_python_mode():
    dockerfile = DOCKERFILE_PATH.read_text(encoding="utf-8")
    assert "USER 10001:10001" in dockerfile
    assert 'ENTRYPOINT ["python", "-I", "/app/runner.py"]' in dockerfile
    assert "USER root" not in dockerfile
