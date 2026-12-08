# Render deployment guide

This guide deploys the **current FastAPI runtime**. It does not configure the separate Vite scaffold under src/.

## 1. Create the Web Service

In Render:

1. Choose **New → Web Service** and connect shakha1210-pixel/AI-model.
2. Select the branch containing the changes you intend to deploy.
3. Set the root directory to the repository root.
4. Use these settings:

| Setting | Value |
|---|---|
| Runtime | Python |
| Build command | pip install -r requirements.txt |
| Start command | uvicorn main:app --host 0.0.0.0 --port $PORT |
| Health check path | /health |

The app serves the static UI from frontend/; do not set a Vite npm run build command for this runtime.

## 2. Configure persistent storage

The current database layer defaults to SQLite. A Render service's ordinary filesystem is not a durable database location across redeploys.

If using SQLite:

1. Add a persistent disk to the Web Service.
2. Use a mount path such as /var/data.
3. Set this environment variable:

~~~env
DATABASE_URL=sqlite:////var/data/apeiron.db
~~~

Keep a single service instance when using this SQLite setup. Do not scale it horizontally.

For a managed PostgreSQL database, first add and verify a compatible PostgreSQL driver and connection-string handling in the application; the current requirements.txt does not include a PostgreSQL driver. Do not paste a PostgreSQL URL into Render and assume it is ready.

## Shared rate limiting (recommended for production)

The app supports a Redis-backed atomic sliding-window limiter. Add a Redis instance and set its private connection URL as `REDIS_URL` in Render Environment. The same Redis instance must be used by every web-service instance so login, registration, and chat limits are shared across workers.

If `REDIS_URL` is configured but Redis becomes unavailable, protected requests fail closed with HTTP 503 rather than silently falling back to per-process counters. If `REDIS_URL` is empty, the app retains the in-memory development/single-instance fallback; its counters reset on restart and are not shared across replicas.

## 3. Required environment configuration

Set these in **Render → Environment**. Do not commit them to GitHub. Enabling cookie mode invalidates existing browser Bearer sessions; users will need to sign in again.

~~~env
ENABLE_DATABASE=true
ENABLE_AUTH=true
ENABLE_RATE_LIMIT=true
ENABLE_PROJECTS=true
ENABLE_TOOLS=false
AUTH_COOKIE_MODE=true
AUTH_COOKIE_SECURE=true
DATABASE_URL=sqlite:////var/data/apeiron.db
~~~

Generate a unique JWT secret locally and add it as JWT_SECRET:

~~~bash
python -c "import secrets; print(secrets.token_hex(32))"
~~~

The provider gateway also requires a Fernet key before users can save provider credentials. Generate it locally:

~~~bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
~~~

Add the result as PROVIDER_CREDENTIALS_ENCRYPTION_KEY. Keep the same value across deploys and back it up securely. Changing or losing it makes previously stored provider credentials undecryptable.

Set ALLOWED_ORIGINS to the exact public origin, for example:

~~~env
ALLOWED_ORIGINS=https://your-service-name.onrender.com
~~~

The application now fails at startup if `ENABLE_AUTH=true` and `ALLOWED_ORIGINS=*`. Use one or more exact origins (scheme + hostname + optional port only); paths and query strings are rejected. The CORS middleware also limits methods and request headers to those used by the app.


Cookie sessiyalari `auth_sessions` jadvalida saqlanadi. Ilova har bir so'rovda sessiyaning bekor qilinmaganini tekshiradi. `/auth/sessions` faol sessiyalarni ko'rsatadi, `DELETE /auth/sessions/{id}` bitta sessiyani, `/auth/logout-all` esa barcha sessiyalarni bekor qiladi. Parol tiklanganda ham barcha avvalgi sessiyalar bekor qilinadi. Cookie autentifikatsiyasiga o'tishda eski, `jti` maydonisiz JWTlar qayta kirishni talab qiladi.

## 4. AI provider credentials

Add only the providers you plan to use:

- ANTHROPIC_API_KEY
- GEMINI_API_KEY
- LEONARDO_API_KEY

Provider credentials entered by end users through Provider Manager are encrypted at rest with PROVIDER_CREDENTIALS_ENCRYPTION_KEY.

## 5. Email verification and password reset

The email/password registration flow on the email-verification branch requires SMTP. It fails closed when SMTP is not configured; it must not silently create an unverified account. Password-reset tokens are stored in the database only as HMAC hashes, expire after one hour, are single-use, and are invalidated after a successful reset. The email link carries the raw token in its URL fragment (not its query string); the reset page removes the fragment from browser history after reading it.

When ready, set Gmail SMTP in Render Environment:

~~~env
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your-address@gmail.com
SMTP_PASSWORD=<Google App Password>
SMTP_FROM_EMAIL=your-address@gmail.com
~~~

Use a Google **App Password**, not the normal Gmail password. Also configure any public frontend callback/reset URLs to the deployed HTTPS origin. Never send credentials through chat or commit them.

## 6. Google OAuth (optional)

If Google login or Google Docs integration is enabled, configure the relevant client ID and secret in Render Environment. In Google Cloud Console, register the exact HTTPS callback URL(s) used by the deployed service. Do not reuse localhost callback URLs in production.

If Google login is used, update these values to the deployed origin:

~~~env
GOOGLE_REDIRECT_URI=https://your-service-name.onrender.com/auth/google/callback
FRONTEND_LOGIN_SUCCESS_URL=https://your-service-name.onrender.com/login.html
FRONTEND_RESET_PASSWORD_URL=https://your-service-name.onrender.com/reset-password.html
~~~

For Google Docs, if enabled, also set GOOGLE_DOCS_REDIRECT_URI to the exact deployed callback URL and FRONTEND_DOCS_SUCCESS_URL to the deployed settings page. Register every callback URL exactly in Google Cloud Console.

## 7. Keep dangerous tools disabled

Keep the following values:

~~~env
ENABLE_TOOLS=false
CODE_EXECUTION_SANDBOX_CONFIRMED=false
ENABLE_GITHUB_TOOL=false
ENABLE_GOOGLE_DOCS_TOOL=false
ENABLE_COLLAB_TOOL=false
ENABLE_PROJECT_FILES_TOOL=false
~~~

Do not enable arbitrary code execution by setting a confirmation flag. A real isolated sandbox with CPU, memory, time, filesystem, and network controls must be implemented and independently verified first.

## 8. Verify deployment

After deploy:

1. Open https://your-service-name.onrender.com/health; expect JSON containing "status": "ok".
2. Open the root URL and verify the landing page and static assets load.
3. Test registration, login, project isolation, provider connection, and agent run using non-production test accounts first.
4. Confirm the logs contain no secrets or full authorization headers.
5. Confirm data survives a redeploy before inviting real users.

## Current limitations to resolve before public production

- SQLite on a persistent disk is a single-instance MVP setup, not a horizontally scalable database.
- In-memory rate limiting and OAuth state are not shared across multiple instances.
- HttpOnly cookie authentication is available behind AUTH_COOKIE_MODE=true; enable it only after deploying the matching frontend and verifying HTTPS cookies and CSRF-protected requests.
- Email verification requires SMTP configuration.
- Arbitrary code execution is not production-safe until a genuine isolated sandbox exists.
- The repository's current database dependencies do not yet include a PostgreSQL driver.
