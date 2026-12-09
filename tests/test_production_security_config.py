from security_config import production_security_errors, validate_production_security_config


def _secure_production_env():
    return {
        "APP_ENV": "production", "ENABLE_DATABASE": "true", "ENABLE_AUTH": "true",
        "ENABLE_RATE_LIMIT": "true", "AUTH_COOKIE_MODE": "true",
        "AUTH_COOKIE_SECURE": "true", "REDIS_URL": "redis://redis.internal:6379/0",
        "JWT_SECRET": "a-unique-production-secret-that-is-long-enough",
        "ALLOWED_ORIGINS": "https://apeiron.example.com,https://www.apeiron.example.com",
    }


def test_development_environment_keeps_local_setup_flexible():
    assert production_security_errors({"APP_ENV": "development"}) == []


def test_valid_production_configuration_passes():
    env = _secure_production_env()
    assert production_security_errors(env) == []
    validate_production_security_config(env)


def test_production_fails_closed_when_auth_storage_and_rate_limits_are_missing():
    errors = production_security_errors({"APP_ENV": "production"})
    assert any("ENABLE_AUTH=true" in item for item in errors)
    assert any("ENABLE_DATABASE=true" in item for item in errors)
    assert any("REDIS_URL" in item for item in errors)
    assert any("JWT_SECRET" in item for item in errors)


def test_production_rejects_insecure_cookie_and_wildcard_origins():
    env = _secure_production_env()
    env.update(AUTH_COOKIE_MODE="false", AUTH_COOKIE_SECURE="false", ALLOWED_ORIGINS="*")
    errors = production_security_errors(env)
    assert any("AUTH_COOKIE_MODE=true" in item for item in errors)
    assert any("AUTH_COOKIE_SECURE=true" in item for item in errors)
    assert any("exact HTTPS origins" in item for item in errors)


def test_google_oauth_credentials_must_be_paired_and_use_https_redirects():
    env = _secure_production_env()
    env["GOOGLE_CLIENT_ID"] = "client-id"
    assert any("configured together" in item for item in production_security_errors(env))
    env["GOOGLE_CLIENT_SECRET"] = "client-secret"
    env["GOOGLE_REDIRECT_URI"] = "http://apeiron.example.com/auth/google/callback"
    env["FRONTEND_LOGIN_SUCCESS_URL"] = "http://apeiron.example.com/login.html"
    errors = production_security_errors(env)
    assert any("GOOGLE_REDIRECT_URI must be an HTTPS URL" in item for item in errors)
    assert any("FRONTEND_LOGIN_SUCCESS_URL must be an HTTPS URL" in item for item in errors)
