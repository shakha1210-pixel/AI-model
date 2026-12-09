# Production authentication and browser security

Apeiron keeps local development permissive. Set `APP_ENV=production` to
activate fail-closed startup validation.

Production requires:
- `ENABLE_DATABASE=true` and `ENABLE_AUTH=true` for persisted, authenticated
  user accounts.
- `ENABLE_RATE_LIMIT=true` and `REDIS_URL` for shared rate limits and
  short-lived Google OAuth state/exchange codes across workers.
- `AUTH_COOKIE_MODE=true` and `AUTH_COOKIE_SECURE=true`. Production defaults
  to HttpOnly cookie sessions with CSRF protection and rejects insecure overrides.
- A unique `JWT_SECRET` of at least 32 characters.
- Exact HTTPS entries in `ALLOWED_ORIGINS`; wildcards, HTTP, URL paths, and
  embedded credentials are rejected.
- If Google OAuth is enabled, both client credentials and HTTPS callback/success
  URLs are required.

## Existing account boundaries

Google OAuth checks the verified-email claim and uses a one-time state value.
Provider connections are owned by the authenticated user, and API keys are
encrypted at rest and never returned in API responses. Agent and connection
endpoints scope operations to the current user.

## Before public launch

This is not a security certification. Review every route for tenant ownership
gaps, enforce outbound network policy against SSRF/DNS rebinding, test durable
database backup/restore, add account deletion/export and retention controls,
set inference abuse quotas, and run dependency/SAST/DAST/penetration tests.
Configure Google OAuth and email secrets directly in the deployment environment.

Python code execution remains disabled. A remote model gateway does not need a
code-execution sandbox; arbitrary user code is a separate, higher-risk feature
and must remain disabled until an isolated runner is independently reviewed.
