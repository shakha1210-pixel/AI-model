"""
google_docs_tool.py — Claude uchun Google Docs bilan ishlash tool'i va
unga bog'liq OAuth ulanish oqimi.

Bu tool ENABLE_AUTH'ga BOG'LIQ EMAS, ammo shifrlangan tokenlarni saqlash
uchun ENABLE_DATABASE=true bo'lishi SHART. U sessiya (session_id) darajasida
ishlaydi: har bir brauzer sessiyasi o'z Google hisobini
GET /google-docs/connect/{session_id} orqali bir marta ulaydi, so'ng shu
sessiyada Claude google_docs_* tool'laridan foydalana oladi.

Yoqish: .env faylida ENABLE_GOOGLE_DOCS_TOOL=true qiling. GOOGLE_CLIENT_ID
va GOOGLE_CLIENT_SECRET auth.py bilan BIR XIL OAuth client'dan qayta
ishlatiladi (Google Cloud Console'da alohida client yaratish shart emas).
DIQQAT: shu OAuth client'ning Cloud Console > Clients > Authorized redirect
URIs ro'yxatiga quyidagi GOOGLE_DOCS_REDIRECT_URI qiymatini QO'SHISH kerak —
mavjud login redirect URI'ni o'chirmang, ikkalasi ham kerak bo'ladi.

Google OAuth state Redis sozlangan bo'lsa server nusxalari orasida umumiy
saqlanadi. Access va refresh tokenlar esa ma'lumotlar bazasida Fernet bilan
shifrlangan holda saqlanadi.
"""

import asyncio
import datetime
import hashlib
import json
import os
import re
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from database import GoogleDocsCredential, SessionLocal
import rate_limiter
from rate_limiter import RateLimitBackendUnavailable, RateLimitExceeded, check_rate_limit

ENABLE_AUTH = os.getenv("ENABLE_AUTH", "false").lower() == "true"
if ENABLE_AUTH:
    from auth import get_current_user
    from database import get_session_owner

    def _current_user(user=Depends(get_current_user)):
        return user
else:
    def _current_user():
        return None
from workspace.credentials.encryption import CredentialEncryptionError, decrypt_secret, encrypt_secret
from ephemeral_state import StateStoreUnavailable
import ephemeral_state
from fastapi.responses import RedirectResponse

# auth.py dagi bilan bir xil OAuth client (aylanma import'dan qochish uchun
# .env orqali mustaqil o'qiladi).
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_DOCS_REDIRECT_URI = os.getenv(
    "GOOGLE_DOCS_REDIRECT_URI", "http://127.0.0.1:8000/google-docs/callback"
)
FRONTEND_DOCS_SUCCESS_URL = os.getenv(
    "FRONTEND_DOCS_SUCCESS_URL", "http://127.0.0.1:8000/settings.html"
)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
DOCS_API_URL = "https://docs.googleapis.com/v1/documents"
DOCS_SCOPE = "https://www.googleapis.com/auth/documents"

router = APIRouter()

GOOGLE_DOCS_TOOLS = [
    {
        "name": "google_docs_read",
        "description": "Google Docs hujjatining matnini o'qiydi (document_id orqali).",
        "input_schema": {
            "type": "object",
            "properties": {
                "document_id": {
                    "type": "string",
                    "description": "Google Docs hujjat ID'si (hujjat URL'idagi /d/...../edit orasidagi qism)",
                },
            },
            "required": ["document_id"],
        },
    },
    {
        "name": "google_docs_create",
        "description": (
            "Yangi Google Docs hujjatini beriladigan sarlavha va matn bilan "
            "yaratadi va hujjat havolasini qaytaradi."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Hujjat sarlavhasi"},
                "content": {"type": "string", "description": "Hujjatga yoziladigan matn"},
            },
            "required": ["title", "content"],
        },
    },
]

_OAUTH_STATE_TTL_SECONDS = 600
_TOKEN_ENCRYPTION_KEY_ENV = "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY"
_DOCUMENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,200}$")
_LOCAL_REFRESH_LOCKS: dict[str, asyncio.Lock] = {}


def _valid_document_id(document_id: str) -> bool:
    return isinstance(document_id, str) and _DOCUMENT_ID_RE.fullmatch(document_id) is not None


def _load_credential(session_id: str) -> GoogleDocsCredential | None:
    with SessionLocal() as db:
        row = db.get(GoogleDocsCredential, session_id)
        if row is None:
            return None
        return GoogleDocsCredential(
            session_id=row.session_id,
            encrypted_access_token=row.encrypted_access_token,
            encrypted_refresh_token=row.encrypted_refresh_token,
            access_token_expires_at=row.access_token_expires_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


def _persist_tokens(session_id: str, access_token: str, expires_at: datetime.datetime,
                    refresh_token: str | None = None) -> None:
    try:
        encrypted_access = encrypt_secret(access_token, _TOKEN_ENCRYPTION_KEY_ENV)
        encrypted_refresh = (
            encrypt_secret(refresh_token, _TOKEN_ENCRYPTION_KEY_ENV)
            if refresh_token else None
        )
        with SessionLocal() as db:
            row = db.get(GoogleDocsCredential, session_id)
            if row is None:
                row = GoogleDocsCredential(
                    session_id=session_id,
                    encrypted_access_token=encrypted_access,
                    encrypted_refresh_token=encrypted_refresh,
                    access_token_expires_at=expires_at,
                )
                db.add(row)
            else:
                row.encrypted_access_token = encrypted_access
                if encrypted_refresh is not None:
                    row.encrypted_refresh_token = encrypted_refresh
                row.access_token_expires_at = expires_at
            db.commit()
    except CredentialEncryptionError:
        raise
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Google Docs tokenlarini saqlash imkoni bo'lmadi.") from None


def _decrypt_access_token(row: GoogleDocsCredential) -> str:
    try:
        return decrypt_secret(row.encrypted_access_token, _TOKEN_ENCRYPTION_KEY_ENV)
    except CredentialEncryptionError as exc:
        raise HTTPException(
            status_code=503,
            detail="Google Docs tokenini ochish imkoni yo'q. Shifrlash kalitini tekshiring."
        ) from exc


def _decrypt_refresh_token(row: GoogleDocsCredential) -> str | None:
    if not row.encrypted_refresh_token:
        return None
    try:
        return decrypt_secret(row.encrypted_refresh_token, _TOKEN_ENCRYPTION_KEY_ENV)
    except CredentialEncryptionError as exc:
        raise HTTPException(
            status_code=503,
            detail="Google Docs tokenini ochish imkoni yo'q. Shifrlash kalitini tekshiring."
        ) from exc


def is_connected(session_id: str) -> bool:
    row = _load_credential(session_id)
    if row is None:
        return False
    # Status endpoint ham noto'g'ri kalit bilan ulangan deb yolg'on ko'rsatmasin.
    _decrypt_access_token(row)
    return True


def _assert_session_owner(session_id: str, user) -> None:
    """Authenticated Google Docs operations must target an existing owned chat."""
    if not ENABLE_AUTH:
        return
    owner_id = get_session_owner(session_id)
    if user is None or owner_id is None or owner_id != user.id:
        raise HTTPException(status_code=403, detail="Bu sessiyaga Google Docs ulash huquqingiz yo'q.")


@router.post("/google-docs/connect/{session_id}")
def google_docs_connect(session_id: str, user=Depends(_current_user)) -> dict:
    _assert_session_owner(session_id, user)
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=500, detail="GOOGLE_CLIENT_ID sozlanmagan. .env faylini to'ldiring.")
    state = secrets.token_urlsafe(32)
    state_payload = json.dumps({
        "session_id": session_id,
        "user_id": user.id if ENABLE_AUTH else None,
    })
    try:
        ephemeral_state.put(f"google:docs-state:{state}", state_payload, _OAUTH_STATE_TTL_SECONDS)
    except StateStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail="Google Docs ulash xizmati vaqtincha mavjud emas.") from exc
    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": GOOGLE_DOCS_REDIRECT_URI,
        "response_type": "code",
        "scope": DOCS_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return {"authorization_url": f"{GOOGLE_AUTH_URL}?{urlencode(params)}"}


@router.get("/google-docs/status/{session_id}")
def google_docs_status(session_id: str, user=Depends(_current_user)) -> dict:
    _assert_session_owner(session_id, user)
    return {"connected": is_connected(session_id)}


@router.delete("/google-docs/connection/{session_id}")
def google_docs_disconnect(session_id: str, user=Depends(_current_user)) -> dict:
    _assert_session_owner(session_id, user)
    with SessionLocal() as db:
        row = db.get(GoogleDocsCredential, session_id)
        if row is not None:
            db.delete(row)
            db.commit()
    return {"status": "ok"}


@router.get("/google-docs/callback")
async def google_docs_callback(code: str | None = None, state: str | None = None, error: str | None = None):
    """Google callback verifies the one-time state and original session owner."""
    if error or not code or not state:
        raise HTTPException(status_code=400, detail="Google Docs ulash bekor qilindi yoki noto'g'ri so'rov.")

    try:
        raw_state = ephemeral_state.consume(f"google:docs-state:{state}")
    except StateStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail="Google Docs ulash xizmati vaqtincha mavjud emas.") from exc
    if raw_state is None:
        raise HTTPException(status_code=400, detail="OAuth state yaroqsiz yoki muddati o'tgan.")
    try:
        state_data = json.loads(raw_state)
        session_id = state_data["session_id"]
        state_user_id = state_data.get("user_id")
    except (TypeError, ValueError, KeyError):
        raise HTTPException(status_code=400, detail="OAuth state formati noto'g'ri.") from None
    if ENABLE_AUTH:
        owner_id = get_session_owner(session_id)
        if not state_user_id or owner_id is None or owner_id != state_user_id:
            raise HTTPException(status_code=403, detail="Google Docs ulash boshlangan sessiya egasi o'zgargan yoki sessiya mavjud emas.")
    elif state_user_id is not None:
        raise HTTPException(status_code=400, detail="OAuth state noto'g'ri.")

    async with httpx.AsyncClient(timeout=20) as client:
        token_response = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "redirect_uri": GOOGLE_DOCS_REDIRECT_URI,
                "grant_type": "authorization_code",
            },
        )
    if token_response.status_code != 200:
        raise HTTPException(status_code=502, detail="Google token olishda xatolik yuz berdi.")
    data = token_response.json()

    expires_at = datetime.datetime.utcnow() + datetime.timedelta(seconds=data.get("expires_in", 3600))
    refresh_token = data.get("refresh_token")
    # Google refresh_token'ni keyingi ulanishlarda qaytarmasligi mumkin;
    # mavjud shifrlangan refresh tokenni saqlab qolamiz.
    if not refresh_token:
        previous = _load_credential(session_id)
        if previous:
            refresh_token = _decrypt_refresh_token(previous)
    _persist_tokens(session_id, data["access_token"], expires_at, refresh_token)

    return RedirectResponse(f"{FRONTEND_DOCS_SUCCESS_URL}?google_docs=connected")


@asynccontextmanager
async def _session_refresh_lock(session_id: str):
    """Serialize refreshes across workers when Redis is configured."""
    if rate_limiter.REDIS_URL:
        try:
            client = rate_limiter._get_redis_client()
            digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
            lock = client.lock(
                f"apeiron:google-docs-refresh:{digest}",
                timeout=40,
                blocking_timeout=10,
                thread_local=False,
            )
            acquired = await asyncio.to_thread(lock.acquire, blocking=True)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Google Docs token yangilash xizmati vaqtincha mavjud emas.",
            ) from exc
        if not acquired:
            raise HTTPException(
                status_code=503,
                detail="Google Docs token yangilanishi band. Birozdan so'ng qayta urinib ko'ring.",
            )
        try:
            yield
        finally:
            try:
                await asyncio.to_thread(lock.release)
            except Exception:
                # The Redis lease expires automatically if the connection is lost.
                pass
        return

    # Single-process development fallback. Multi-instance deployments should configure REDIS_URL.
    lock = _LOCAL_REFRESH_LOCKS.setdefault(session_id, asyncio.Lock())
    async with lock:
        yield


async def _refresh_access_token(session_id: str, row: GoogleDocsCredential) -> str | None:
    refresh_token = _decrypt_refresh_token(row)
    if not refresh_token:
        return None
    async with httpx.AsyncClient(timeout=20) as client:
        res = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "refresh_token": refresh_token,
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "grant_type": "refresh_token",
            },
        )
    if res.status_code != 200:
        return None
    data = res.json()
    expires_at = datetime.datetime.utcnow() + datetime.timedelta(seconds=data.get("expires_in", 3600))
    _persist_tokens(session_id, data["access_token"], expires_at)
    return data["access_token"]


async def _get_access_token(session_id: str) -> str | None:
    row = _load_credential(session_id)
    if row is None:
        return None
    if datetime.datetime.utcnow() < row.access_token_expires_at - datetime.timedelta(seconds=30):
        return _decrypt_access_token(row)

    async with _session_refresh_lock(session_id):
        # Another worker may have refreshed the token while this request waited.
        row = _load_credential(session_id)
        if row is None:
            return None
        if datetime.datetime.utcnow() < row.access_token_expires_at - datetime.timedelta(seconds=30):
            return _decrypt_access_token(row)
        return await _refresh_access_token(session_id, row)


def _docs_error(res: httpx.Response) -> dict:
    return {"error": f"Google Docs API xatosi ({res.status_code}): {res.text}"}


async def google_docs_read(session_id: str, document_id: str) -> dict:
    if not _valid_document_id(document_id):
        return {"error": "Google Docs document_id formati noto'g'ri."}
    token = await _get_access_token(session_id)
    if not token:
        return {"error": "Google Docs ulanmagan. Avval sozlamalar sahifasidan ulang."}
    async with httpx.AsyncClient(timeout=20) as client:
        res = await client.get(f"{DOCS_API_URL}/{document_id}", headers={"Authorization": f"Bearer {token}"})
    if res.status_code != 200:
        return _docs_error(res)
    data = res.json()
    text_parts: list[str] = []
    for element in data.get("body", {}).get("content", []):
        paragraph = element.get("paragraph")
        if not paragraph:
            continue
        for run in paragraph.get("elements", []):
            text_run = run.get("textRun")
            if text_run:
                text_parts.append(text_run.get("content", ""))
    return {"title": data.get("title", ""), "content": "".join(text_parts)[:8000]}


async def google_docs_create(session_id: str, title: str, content: str) -> dict:
    token = await _get_access_token(session_id)
    if not token:
        return {"error": "Google Docs ulanmagan. Avval sozlamalar sahifasidan ulang."}
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=20) as client:
        create_res = await client.post(DOCS_API_URL, headers=headers, json={"title": title})
        if create_res.status_code != 200:
            return _docs_error(create_res)
        document_id = create_res.json().get("documentId", "")
        if not _valid_document_id(document_id):
            return {"error": "Google Docs API noto'g'ri document_id qaytardi."}

        if content:
            update_res = await client.post(
                f"{DOCS_API_URL}/{document_id}:batchUpdate",
                headers=headers,
                json={"requests": [{"insertText": {"location": {"index": 1}, "text": content}}]},
            )
            if update_res.status_code != 200:
                return _docs_error(update_res)

    return {
        "status": "ok",
        "document_id": document_id,
        "url": f"https://docs.google.com/document/d/{document_id}/edit",
    }


_HANDLERS = {
    "google_docs_read": google_docs_read,
    "google_docs_create": google_docs_create,
}


async def dispatch(name: str, tool_input: dict, session_id: str) -> dict:
    if ENABLE_AUTH:
        owner_id = get_session_owner(session_id)
        if owner_id is None:
            return {"error": "Google Docs faqat autentifikatsiyadan o'tgan foydalanuvchining mavjud sessiyasida ishlaydi."}
    handler = _HANDLERS.get(name)
    if not handler:
        return {"error": f"Noma'lum Google Docs tool: {name}"}
    try:
        check_rate_limit(f"google-docs:{session_id}")
    except RateLimitExceeded as exc:
        return {"error": str(exc)}
    except RateLimitBackendUnavailable:
        return {"error": "So'rovlarni cheklash xizmati vaqtincha mavjud emas."}
    try:
        return await handler(session_id=session_id, **tool_input)
    except TypeError as exc:
        return {"error": f"Noto'g'ri parametrlar: {exc}"}
