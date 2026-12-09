"""Authenticated encryption for provider API credentials.

The encryption key is supplied by deployment configuration and is never
stored in the database. A missing or malformed key fails closed.
"""
from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken


class CredentialEncryptionError(RuntimeError):
    """Raised when credentials cannot be safely encrypted or decrypted."""


def _fernet(env_var: str = "PROVIDER_CREDENTIALS_ENCRYPTION_KEY") -> Fernet:
    key = os.getenv(env_var, "").strip()
    if not key:
        raise CredentialEncryptionError(
            "Provider credential encryption is not configured"
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError):
        raise CredentialEncryptionError(
            "Provider credential encryption key is invalid"
        ) from None


def validate_encryption_key(env_var: str) -> None:
    """Fail fast when a required Fernet key is missing or malformed."""
    _fernet(env_var)


def encrypt_secret(secret: str, env_var: str) -> str:
    """Encrypt an arbitrary UTF-8 secret using a dedicated deployment key."""
    if not isinstance(secret, str) or not secret:
        raise CredentialEncryptionError("Secret must not be empty")
    try:
        return _fernet(env_var).encrypt(secret.encode("utf-8")).decode("ascii")
    except CredentialEncryptionError:
        raise
    except Exception:
        raise CredentialEncryptionError("Could not encrypt secret") from None


def decrypt_secret(ciphertext: str, env_var: str) -> str:
    """Decrypt a secret; never return ciphertext as a fallback."""
    if not ciphertext:
        raise CredentialEncryptionError("Encrypted secret is missing")
    try:
        return _fernet(env_var).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except CredentialEncryptionError:
        raise
    except (InvalidToken, ValueError, UnicodeEncodeError, UnicodeDecodeError):
        raise CredentialEncryptionError("Secret could not be decrypted") from None


def encrypt_api_key(api_key: str) -> str:
    """Encrypt an API key using the deployment-managed Fernet key."""
    if not isinstance(api_key, str) or not api_key.strip():
        raise CredentialEncryptionError("API key must not be empty")
    try:
        return encrypt_secret(api_key, "PROVIDER_CREDENTIALS_ENCRYPTION_KEY")
    except CredentialEncryptionError:
        raise
    except Exception:
        raise CredentialEncryptionError("Could not encrypt provider credential") from None


def decrypt_api_key(encrypted_api_key: str) -> str:
    """Decrypt an API key; never return ciphertext as a fallback."""
    if not encrypted_api_key:
        raise CredentialEncryptionError("Encrypted provider credential is missing")
    try:
        return decrypt_secret(encrypted_api_key, "PROVIDER_CREDENTIALS_ENCRYPTION_KEY")
    except CredentialEncryptionError:
        raise
    except (InvalidToken, ValueError, UnicodeEncodeError, UnicodeDecodeError):
        raise CredentialEncryptionError(
            "Provider credential could not be decrypted"
        ) from None
