"""Fail-closed validation for production authentication and browser security."""
from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlsplit


def production_security_errors(environ: Mapping[str, str] | None = None) -> list[str]:
    """Return actionable errors for an unsafe production environment."""
    env = os.environ if environ is None else environ
    if env.get("APP_ENV", "development").strip().lower() != "production":
        return []

    errors: list[str] = []
    for name in ("ENABLE_DATABASE", "ENABLE_AUTH", "ENABLE_RATE_LIMIT"):
        if env.get(name, "false").strip().lower() != "true":
            errors.append(f"{name}=true is required in production")

    if env.get("AUTH_COOKIE_MODE", "true").strip().lower() != "true":
        errors.append("AUTH_COOKIE_MODE=true is required in production")
    if env.get("AUTH_COOKIE_SECURE", "true").strip().lower() != "true":
        errors.append("AUTH_COOKIE_SECURE=true is required in production")
    if not env.get("REDIS_URL", "").strip():
        errors.append("REDIS_URL is required for shared rate limits and OAuth state")

    jwt_secret = env.get("JWT_SECRET", "")
    if len(jwt_secret) < 32 or jwt_secret == "CHANGE_ME_random_secret_key":
        errors.append("JWT_SECRET must be a unique secret of at least 32 characters")

    origins = [item.strip() for item in env.get("ALLOWED_ORIGINS", "").split(",") if item.strip()]
    if not origins:
        errors.append("ALLOWED_ORIGINS must contain at least one HTTPS origin")
    for origin in origins:
        try:
            parsed = urlsplit(origin)
            valid = (
                origin != "*" and parsed.scheme == "https" and bool(parsed.hostname)
                and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
                and parsed.username is None and parsed.password is None
            )
        except ValueError:
            valid = False
        if not valid:
            errors.append("ALLOWED_ORIGINS entries must be exact HTTPS origins without wildcard, path, or credentials")
            break

    google_id = env.get("GOOGLE_CLIENT_ID", "").strip()
    google_secret = env.get("GOOGLE_CLIENT_SECRET", "").strip()
    if bool(google_id) != bool(google_secret):
        errors.append("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be configured together")
    if google_id and google_secret:
        for name in ("GOOGLE_REDIRECT_URI", "FRONTEND_LOGIN_SUCCESS_URL"):
            try:
                parsed = urlsplit(env.get(name, "").strip())
                valid = parsed.scheme == "https" and bool(parsed.hostname)
            except ValueError:
                valid = False
            if not valid:
                errors.append(f"{name} must be an HTTPS URL when Google OAuth is enabled")
    return errors


def validate_production_security_config(environ: Mapping[str, str] | None = None) -> None:
    errors = production_security_errors(environ)
    if errors:
        raise RuntimeError("Production security configuration is incomplete: " + "; ".join(errors))
