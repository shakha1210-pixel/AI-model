import copy
import base64
import hashlib
import pytest

from sandbox.runner.protocol import sign_job_message, verify_job_message


SECRET = b"test-only-capability-secret-32-bytes-minimum"
KEYRING = {"key-v1": SECRET}
NOW = 1_800_000_000


def make_message():
    message = {
        "protocol_version": 1,
        "job_id": "job_123",
        "payload_sha256": hashlib.sha256(b"source").hexdigest(),
        "capability": {
            "key_id": "key-v1",
            "issued_at": NOW - 5,
            "expires_at": NOW + 55,
            "nonce": base64.urlsafe_b64encode(b"n" * 32).rstrip(b"=").decode(),
            "audience": "sandbox-worker",
            "permissions": ["claim", "read_payload"],
        },
    }
    message["capability"]["signature"] = sign_job_message(message, SECRET)
    return message


def test_valid_capability_verifies_and_returns_only_authenticated_metadata():
    result = verify_job_message(make_message(), KEYRING, now=NOW)
    assert result["job_id"] == "job_123"
    assert result["payload_sha256"] == hashlib.sha256(b"source").hexdigest()
    assert result["permissions"] == ("claim", "read_payload")
    assert "signature" not in result
    assert "source" not in result


@pytest.mark.parametrize("field,value", [
    ("job_id", "../etc/passwd"),
    ("job_id", "job\nforged"),
    ("payload_sha256", "g" * 64),
    ("protocol_version", True),
    ("protocol_version", 2),
])
def test_rejects_invalid_or_mutated_envelope_fields(field, value):
    message = make_message()
    message[field] = value
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)


@pytest.mark.parametrize("field,value", [
    ("audience", "public-api"),
    ("permissions", ["claim", "admin"]),
    ("permissions", ["claim", "claim"]),
    ("nonce", "short"),
    ("expires_at", NOW - 1),
    ("issued_at", NOW + 100),
    ("key_id", "unknown-key"),
])
def test_rejects_invalid_capability_claims(field, value):
    message = make_message()
    message["capability"][field] = value
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)


def test_rejects_signature_tampering():
    message = make_message()
    message["capability"]["signature"] = "A" * 43
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)


def test_rejects_extra_fields_at_both_levels():
    message = make_message()
    message["user_id"] = "must-not-be-trusted"
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)

    message = make_message()
    message["capability"]["user_id"] = "must-not-be-trusted"
    # Re-signing cannot make an unknown capability field part of the protocol.
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)


def test_rejects_expired_and_overlong_capability_windows():
    message = make_message()
    message["capability"]["expires_at"] = NOW
    message["capability"]["signature"] = sign_job_message(
        {**message, "capability": {k: v for k, v in message["capability"].items() if k != "signature"}},
        SECRET,
    )
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)

    message = make_message()
    message["capability"]["expires_at"] = NOW + 1000
    message["capability"]["signature"] = sign_job_message(
        {**message, "capability": {k: v for k, v in message["capability"].items() if k != "signature"}},
        SECRET,
    )
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)


def test_signature_binds_permissions_and_payload_digest():
    message = make_message()
    message["capability"]["permissions"] = ["claim", "write_result"]
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)

    message = make_message()
    message["payload_sha256"] = hashlib.sha256(b"other source").hexdigest()
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)



@pytest.mark.parametrize("field", ["nonce", "signature"])
def test_rejects_noncanonical_base64url_encoding(field):
    message = make_message()
    value = message["capability"][field]
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    last = alphabet.index(value[-1])
    # The low four bits in the final base64url character are unused for
    # 32-byte values. Changing them can preserve decoded bytes but is not
    # the one canonical unpadded representation.
    message["capability"][field] = value[:-1] + alphabet[last + 1]
    with pytest.raises(ValueError, match="invalid_job_capability"):
        verify_job_message(message, KEYRING, now=NOW)

def test_signer_rejects_short_keys():
    message = make_message()
    unsigned = copy.deepcopy(message)
    del unsigned["capability"]["signature"]
    with pytest.raises(ValueError, match="invalid_job_capability"):
        sign_job_message(unsigned, b"short")
