"""
auth.py — Ro'yxatdan o'tish, kirish va JWT token boshqaruvi

Yoqish uchun main.py yoki .env faylida ENABLE_AUTH=true qiling. Bu modul
database.py dagi User jadvalidan foydalanadi — shuning uchun ENABLE_DATABASE
ham yoqilgan bo'lishi kerak.
"""

import datetime
import hashlib
import hmac
import logging
import os
import secrets
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel, EmailStr

from database import AuthSession, PasswordResetToken, PendingEmailVerification, SessionLocal, User, init_db
from rate_limiter import RateLimitBackendUnavailable, RateLimitExceeded, check_auth_rate_limit
from ephemeral_state import StateStoreUnavailable
import ephemeral_state


# TODO: bu maxfiy kalitni albatta o'zgartiring va faqat .env faylida saqlang!
_DEFAULT_JWT_SECRET = "CHANGE_ME_random_secret_key"
JWT_SECRET = os.getenv("JWT_SECRET", _DEFAULT_JWT_SECRET)
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24  # 1 kun
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
AUTH_COOKIE_MODE = os.getenv(
    "AUTH_COOKIE_MODE", "true" if APP_ENV == "production" else "false"
).lower() == "true"
AUTH_COOKIE_NAME = "apeiron_session"
CSRF_COOKIE_NAME = "apeiron_csrf"
AUTH_COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "true").lower() == "true"
if APP_ENV == "production" and not AUTH_COOKIE_MODE:
    raise RuntimeError("Production muhitida AUTH_COOKIE_MODE=true bo'lishi shart.")
if APP_ENV == "production" and not AUTH_COOKIE_SECURE:
    raise RuntimeError("Production muhitida AUTH_COOKIE_SECURE=true bo'lishi shart.")

# FAIL-SAFE: agar ENABLE_AUTH=true bo'lsa-yu, JWT_SECRET hali standart
# (o'zgartirilmagan) qiymatda qolgan bo'lsa, server sukut bilan ishga
# tushmasligi kerak — aks holda har kim o'zi token soxtalashtira oladi.
# Faqat aniq ravishda ALLOW_INSECURE_JWT_SECRET=true qilingandagina (masalan
# lokal sinov uchun) bu tekshiruv chetlab o'tiladi.
_jwt_secret_insecure = (not JWT_SECRET) or JWT_SECRET == _DEFAULT_JWT_SECRET or len(JWT_SECRET) < 32
if _jwt_secret_insecure and os.getenv("ALLOW_INSECURE_JWT_SECRET", "false").lower() != "true":
    raise RuntimeError(
        "XAVFSIZLIK XATOSI: JWT_SECRET yo'q, standart qiymatda qolgan yoki "
        "juda qisqa (kamida 32 belgi bo'lishi kerak). Terminalda "
        "`openssl rand -hex 32` buyrug'i bilan tasodifiy qiymat yarating va "
        "uni .env faylidagi JWT_SECRET ga yozing. (Faqat lokal sinov uchun, "
        "xavfni tushungan holda, ALLOW_INSECURE_JWT_SECRET=true qo'yib bu "
        "tekshiruvni vaqtincha chetlab o'tishingiz mumkin.)"
    )

# ---------------------------------------------------------------------------
# Google OAuth sozlamalari — console.cloud.google.com'dan olinadi
# ---------------------------------------------------------------------------
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/auth/google/callback"
)
# Google login muvaffaqiyatli bo'lgach foydalanuvchi shu sahifaga qaytariladi
FRONTEND_LOGIN_SUCCESS_URL = os.getenv(
    "FRONTEND_LOGIN_SUCCESS_URL", "http://127.0.0.1:8000/login.html"
)

logger = logging.getLogger("agent.auth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

# ---------------------------------------------------------------------------
# Parolni tiklash (forgot password) — SMTP orqali email yuborish.
# Gmail bilan ishlatish uchun: SMTP_HOST=smtp.gmail.com, SMTP_PORT=587,
# SMTP_USER=sizning-emailingiz@gmail.com, SMTP_PASSWORD=<App Password —
# myaccount.google.com/apppasswords orqali yaratiladi, oddiy Gmail
# parolingiz EMAS>, SMTP_FROM_EMAIL (bo'sh qolsa SMTP_USER ishlatiladi).
# Bu sozlamalar bo'sh bo'lsa, /auth/forgot-password so'rovga 500 qaytaradi
# (server ishga tushishini to'xtatmaydi — email ixtiyoriy qo'shimcha).
# ---------------------------------------------------------------------------
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM_EMAIL = os.getenv("SMTP_FROM_EMAIL", SMTP_USER)
FRONTEND_RESET_PASSWORD_URL = os.getenv(
    "FRONTEND_RESET_PASSWORD_URL", "http://127.0.0.1:8000/reset-password.html"
)
_RESET_TOKEN_TTL_SECONDS = 60 * 60  # 1 soat

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)

router = APIRouter()

# ---------------------------------------------------------------------------
# XAVFSIZLIK: Google login yakunida to'liq JWT tokenni URL orqali (?token=)
# yuborish xavfli — u brauzer tarixida, server (proxy) loglarida va Referer
# headerda qolib ketishi mumkin. Shuning uchun URL orqali FAQAT qisqa
# muddatli, bir martalik "almashish kodi" yuboriladi; frontend keyin uni
# POST /auth/google/exchange orqali haqiqiy tokenga almashtiradi.
# Kodlar va OAuth state qisqa TTL bilan Redis'da umumiy saqlanadi; Redis
# sozlanmagan lokal muhitda esa bir jarayonli xotira fallback'i ishlaydi.
# ---------------------------------------------------------------------------
_EXCHANGE_CODE_TTL_SECONDS = 60
_GOOGLE_OAUTH_STATE_TTL_SECONDS = 600
_EMAIL_OTP_TTL_SECONDS = 300
_EMAIL_OTP_MAX_ATTEMPTS = 5
_EMAIL_OTP_RESEND_COOLDOWN_SECONDS = 60


def _create_exchange_code(access_token: str) -> str:
    import secrets

    code = secrets.token_urlsafe(32)
    try:
        ephemeral_state.put(f"google:exchange:{code}", access_token, _EXCHANGE_CODE_TTL_SECONDS)
    except StateStoreUnavailable as exc:
        logger.error("Google exchange-code storage is unavailable.")
        raise HTTPException(status_code=503, detail="Google kirish xizmati vaqtincha mavjud emas.") from exc
    return code


class ExchangeRequest(BaseModel):
    code: str


class RegisterRequest(BaseModel):
    ism: str
    email: EmailStr
    password: str
    accepted_terms: bool = False


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UpdateProfileRequest(BaseModel):
    ism: str


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return pwd_context.verify(password, password_hash)


def create_access_token(user_id: str, db=None) -> str:
    now = datetime.datetime.utcnow()
    expire = now + datetime.timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    session_id = secrets.token_urlsafe(32)
    payload = {"sub": user_id, "exp": expire, "jti": session_id}
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    session_record = AuthSession(
        id=session_id,
        user_id=user_id,
        created_at=now,
        expires_at=expire,
    )
    if db is not None:
        db.add(session_record)
        db.commit()
    else:
        with SessionLocal() as session_db:
            session_db.add(session_record)
            session_db.commit()
    return token


def _decode_active_session(token: str, db):
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except JWTError:
        return None
    user_id = payload.get("sub")
    session_id = payload.get("jti")
    if not user_id or not session_id:
        return None
    now = datetime.datetime.utcnow()
    session = db.get(AuthSession, session_id)
    if (
        not session
        or session.user_id != user_id
        or session.revoked_at is not None
        or session.expires_at <= now
    ):
        return None
    user = db.get(User, user_id)
    if not user or not user.email_verified:
        return None
    return user, session


def _token_from_request(request: Request) -> str | None:
    if AUTH_COOKIE_MODE:
        return request.cookies.get(AUTH_COOKIE_NAME)
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


def _revoke_user_sessions(db, user_id: str, except_session_id: str | None = None) -> int:
    now = datetime.datetime.utcnow()
    query = db.query(AuthSession).filter(
        AuthSession.user_id == user_id,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > now,
    )
    if except_session_id:
        query = query.filter(AuthSession.id != except_session_id)
    sessions = query.all()
    for session in sessions:
        session.revoked_at = now
    return len(sessions)



def _set_auth_cookies(response: Response, token: str) -> None:
    if not AUTH_COOKIE_MODE:
        return
    csrf = hmac.new(JWT_SECRET.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()
    common = {"secure": AUTH_COOKIE_SECURE, "samesite": "lax", "path": "/", "max_age": ACCESS_TOKEN_EXPIRE_MINUTES * 60}
    response.set_cookie(AUTH_COOKIE_NAME, token, httponly=True, **common)
    response.set_cookie(CSRF_COOKIE_NAME, csrf, httponly=False, **common)
    response.set_cookie("apeiron_session_hint", "1", httponly=False, **common)

def _clear_auth_cookies(response: Response) -> None:
    for name in (AUTH_COOKIE_NAME, CSRF_COOKIE_NAME, "apeiron_session_hint"):
        response.delete_cookie(name, path="/", secure=AUTH_COOKIE_SECURE, samesite="lax")

def _validate_cookie_csrf(request: Request, cookie_auth: bool) -> None:
    if not AUTH_COOKIE_MODE or not cookie_auth or request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    cookie = request.cookies.get(CSRF_COOKIE_NAME, "")
    header = request.headers.get("X-CSRF-Token", "")
    session_token = request.cookies.get(AUTH_COOKIE_NAME, "")
    expected = hmac.new(
        JWT_SECRET.encode("utf-8"), session_token.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if (
        not cookie
        or not header
        or not session_token
        or not hmac.compare_digest(cookie, header)
        or not hmac.compare_digest(cookie, expected)
    ):
        raise HTTPException(status_code=403, detail="CSRF tekshiruvi muvaffaqiyatsiz.")

def get_current_user(
    request: Request, token: str | None = Depends(oauth2_scheme)
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Avtorizatsiyadan o'tilmagan"
    )
    cookie_auth = AUTH_COOKIE_MODE
    if AUTH_COOKIE_MODE:
        # Cookie rejimida faqat HttpOnly cookie qabul qilinadi.
        token = request.cookies.get(AUTH_COOKIE_NAME)
    if not token:
        raise unauthorized
    _validate_cookie_csrf(request, cookie_auth)

    with SessionLocal() as db:
        active = _decode_active_session(token, db)
        if not active:
            raise unauthorized
        return active[0]


def get_current_user_optional(
    request: Request, token: str | None = Depends(oauth2_scheme)
) -> User | None:
    """Yaroqsiz yoki bekor qilingan sessiya bo'lsa None qaytaradi."""
    cookie_auth = AUTH_COOKIE_MODE
    if AUTH_COOKIE_MODE:
        token = request.cookies.get(AUTH_COOKIE_NAME)
    if not token:
        return None
    _validate_cookie_csrf(request, cookie_auth)

    with SessionLocal() as db:
        active = _decode_active_session(token, db)
        return active[0] if active else None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "noma'lum"


def _enforce_auth_rate_limit(request: Request) -> None:
    try:
        check_auth_rate_limit(_client_ip(request))
    except RateLimitExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except RateLimitBackendUnavailable as exc:
        logger.error("Rate limit backend unavailable; rejecting authentication request.")
        raise HTTPException(status_code=503, detail="Autentifikatsiya vaqtincha mavjud emas. Keyinroq urinib ko'ring.") from exc


def _email_otp_hash(email: str, code: str) -> str:
    message = f"{email.lower()}:{code}".encode("utf-8")
    return hmac.new(JWT_SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()


@router.post("/register/start")
def register_start(payload: RegisterRequest, request: Request) -> dict:
    """Yangi hisob uchun OTP yuboradi; bu bosqichda User yoki JWT yaratilmaydi."""
    _enforce_auth_rate_limit(request)

    if not payload.accepted_terms:
        raise HTTPException(status_code=400, detail="Ro'yxatdan o'tish uchun foydalanish shartlariga rozilik shart")
    if not payload.ism.strip() or len(payload.ism.strip()) > 80:
        raise HTTPException(status_code=400, detail="Ism 1–80 belgi oralig'ida bo'lishi kerak")
    if len(payload.password) < 6:
        raise HTTPException(status_code=400, detail="Parol kamida 6 belgidan iborat bo'lishi kerak")
    if len(payload.password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Parol 72 baytdan oshmasligi kerak")
    if not (SMTP_HOST and SMTP_USER and SMTP_PASSWORD):
        raise HTTPException(status_code=503, detail="Email tasdiqlash xizmati sozlanmagan. SMTP sozlamalarini administrator tekshirishi kerak.")

    email = str(payload.email).strip().lower()
    init_db()
    with SessionLocal() as db:
        if db.query(User).filter(User.email == email).first():
            raise HTTPException(status_code=409, detail="Bu email allaqachon ro'yxatdan o'tgan")
        now = datetime.datetime.utcnow()
        existing_pending = db.get(PendingEmailVerification, email)
        if (
            existing_pending
            and now - existing_pending.created_at
            < datetime.timedelta(seconds=_EMAIL_OTP_RESEND_COOLDOWN_SECONDS)
        ):
            raise HTTPException(status_code=429, detail="Yangi kod so'rashdan oldin 60 soniya kuting.")
        code = f"{secrets.randbelow(1_000_000):06d}"
        pending = PendingEmailVerification(
            email=email,
            ism=payload.ism.strip()[:80],
            parol_hash=hash_password(payload.password),
            otp_hash=_email_otp_hash(email, code),
            expires_at=now + datetime.timedelta(seconds=_EMAIL_OTP_TTL_SECONDS),
            attempts=0,
            terms_accepted_at=now,
        )
        db.query(PendingEmailVerification).filter(
            PendingEmailVerification.email == email
        ).delete()
        db.add(pending)
        db.commit()

    try:
        _send_email(
            email,
            "Apeiron — email manzilini tasdiqlash",
            f"Salom, {payload.ism}!\n\nApeiron hisobingizni tasdiqlash kodi: {code}\n\nKod 5 daqiqa amal qiladi. Uni hech kimga bermang.",
        )
    except Exception:
        with SessionLocal() as db:
            db.query(PendingEmailVerification).filter(
                PendingEmailVerification.email == email
            ).delete()
            db.commit()
        raise
    return {"message": "Tasdiqlash kodi emailingizga yuborildi.", "expires_in": _EMAIL_OTP_TTL_SECONDS}


@router.post("/register/verify-email", response_model=TokenResponse)
def register_verify_email(payload: VerifyEmailRequest, request: Request, response: Response) -> TokenResponse:
    _enforce_auth_rate_limit(request)

    email = str(payload.email).strip().lower()
    if not payload.code.isdigit() or len(payload.code) != 6:
        raise HTTPException(status_code=400, detail="Tasdiqlash kodi noto'g'ri")
    init_db()
    with SessionLocal() as db:
        pending = db.get(PendingEmailVerification, email)
        if not pending:
            raise HTTPException(status_code=400, detail="Kod yaroqsiz yoki muddati o'tgan")
        now = datetime.datetime.utcnow()
        if now > pending.expires_at:
            db.delete(pending)
            db.commit()
            raise HTTPException(status_code=400, detail="Kod muddati o'tgan. Qaytadan ro'yxatdan o'ting.")
        if pending.attempts >= _EMAIL_OTP_MAX_ATTEMPTS:
            db.delete(pending)
            db.commit()
            raise HTTPException(status_code=429, detail="Urinishlar limiti tugadi. Qaytadan ro'yxatdan o'ting.")
        expected = _email_otp_hash(email, payload.code)
        if not hmac.compare_digest(pending.otp_hash, expected):
            pending.attempts += 1
            db.commit()
            raise HTTPException(status_code=400, detail="Tasdiqlash kodi noto'g'ri")
        if db.query(User).filter(User.email == email).first():
            db.delete(pending)
            db.commit()
            raise HTTPException(status_code=409, detail="Bu email allaqachon ro'yxatdan o'tgan")
        user = User(
            ism=pending.ism,
            email=email,
            parol_hash=pending.parol_hash,
            terms_accepted_at=pending.terms_accepted_at,
            email_verified=True,
        )
        db.add(user)
        db.delete(pending)
        db.commit()
        db.refresh(user)
        token = create_access_token(user.id, db)
        _set_auth_cookies(response, token)
        return TokenResponse(access_token="" if AUTH_COOKIE_MODE else token)


@router.post("/register", response_model=TokenResponse)
def register_legacy_disabled(payload: RegisterRequest) -> TokenResponse:
    """Eski bevosita ro'yxatdan o'tish yo'li email tasdiqlashni chetlab o'tmasin."""
    if not payload.accepted_terms:
        raise HTTPException(status_code=400, detail="Ro'yxatdan o'tish uchun foydalanish shartlariga rozilik shart")
    raise HTTPException(status_code=410, detail="Email tasdiqlash talab qilinadi. /auth/register/start dan foydalaning.")


@router.post("/login", response_model=TokenResponse)
def login(request: Request, response: Response, form_data: OAuth2PasswordRequestForm = Depends()) -> TokenResponse:
    # Brute-force himoyasi: bir IP manzil belgilangan vaqt oynasida cheklangan
    # sondagina login urinishi qila oladi — ENABLE_AUTH yoqilgan bo'lsa HAR
    # DOIM faol (ENABLE_RATE_LIMIT bayrog'iga bog'liq emas).
    _enforce_auth_rate_limit(request)

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == form_data.username).first()
        if not user or not user.parol_hash:
            # Foydalanuvchi topilmadi, yoki Google orqali ro'yxatdan o'tgan
            # (demak parol umuman qo'yilmagan) — shu sabab bir xil xabar
            # qaytariladi (email mavjudligini oshkor qilmaslik uchun).
            raise HTTPException(status_code=401, detail="Email yoki parol noto'g'ri")
        if not user.email_verified:
            raise HTTPException(status_code=403, detail="Email manzili tasdiqlanmagan")
        if not verify_password(form_data.password, user.parol_hash):
            raise HTTPException(status_code=401, detail="Email yoki parol noto'g'ri")
        token = create_access_token(user.id, db)
        _set_auth_cookies(response, token)
        return TokenResponse(access_token="" if AUTH_COOKIE_MODE else token)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


def _password_reset_token_hash(token: str) -> str:
    return hmac.new(
        JWT_SECRET.encode("utf-8"), token.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def _send_email(to_email: str, subject: str, body: str) -> None:
    if not (SMTP_HOST and SMTP_USER and SMTP_PASSWORD):
        raise HTTPException(
            status_code=500,
            detail="Email yuborish sozlanmagan. SMTP_HOST/SMTP_USER/SMTP_PASSWORD'ni .env fayliga qo'shing.",
        )
    import smtplib
    from email.mime.text import MIMEText

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = SMTP_FROM_EMAIL or SMTP_USER
    msg["To"] = to_email

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.sendmail(SMTP_FROM_EMAIL or SMTP_USER, [to_email], msg.as_string())


@router.post("/forgot-password")
def forgot_password(payload: ForgotPasswordRequest, request: Request) -> dict:
    """Email mavjudligini oshkor qilmasdan, bazada bir martalik reset token yaratadi."""
    _enforce_auth_rate_limit(request)
    generic_response = {
        "message": "Agar bu email ro'yxatdan o'tgan bo'lsa, parolni tiklash havolasi yuborildi."
    }

    import secrets

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == str(payload.email).lower()).first()
        if not user or not user.parol_hash:
            return generic_response

        now = datetime.datetime.utcnow()
        # Oldingi linklarni va muddati o'tgan yozuvlarni bekor qilamiz.
        db.query(PasswordResetToken).filter(
            (PasswordResetToken.user_id == user.id)
            & (PasswordResetToken.used_at.is_(None))
        ).delete(synchronize_session=False)
        db.query(PasswordResetToken).filter(
            PasswordResetToken.expires_at <= now
        ).delete(synchronize_session=False)

        token = secrets.token_urlsafe(32)
        token_hash = _password_reset_token_hash(token)
        expires = now + datetime.timedelta(seconds=_RESET_TOKEN_TTL_SECONDS)
        db.add(
            PasswordResetToken(
                token_hash=token_hash,
                user_id=user.id,
                created_at=now,
                expires_at=expires,
            )
        )
        db.commit()

    # Fragment brauzer/server URL loglariga query token sifatida tushmaydi.
    reset_link = f"{FRONTEND_RESET_PASSWORD_URL}#token={token}"
    try:
        _send_email(
            str(payload.email),
            "Apeiron — parolni tiklash",
            (
                "Salom!\n\nHisobingiz uchun parolni tiklash so'rovi yuborildi. "
                f"Quyidagi havola orqali yangi parol o'rnating (1 soat amal qiladi):\n\n{reset_link}\n\n"
                "Agar bu so'rovni siz yubormagan bo'lsangiz, bu xabarni e'tiborsiz qoldiring."
            ),
        )
    except Exception:
        with SessionLocal() as db:
            db.query(PasswordResetToken).filter(
                PasswordResetToken.token_hash == token_hash
            ).delete(synchronize_session=False)
            db.commit()
        raise
    return generic_response


@router.post("/reset-password")
def reset_password(payload: ResetPasswordRequest, request: Request) -> dict:
    _enforce_auth_rate_limit(request)
    if len(payload.new_password) < 6:
        raise HTTPException(status_code=400, detail="Parol kamida 6 belgidan iborat bo'lishi kerak")
    if len(payload.new_password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Parol 72 baytdan oshmasligi kerak")

    token_hash = _password_reset_token_hash(payload.token)
    now = datetime.datetime.utcnow()
    with SessionLocal() as db:
        # Atomik compare-and-set: parallel so'rovlardan faqat bittasi tokenni sarflaydi.
        consumed = db.query(PasswordResetToken).filter(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        ).update({PasswordResetToken.used_at: now}, synchronize_session=False)
        if consumed != 1:
            raise HTTPException(status_code=400, detail="Havola yaroqsiz yoki muddati o'tgan")

        reset_record = db.get(PasswordResetToken, token_hash)
        user = db.get(User, reset_record.user_id) if reset_record else None
        if not user:
            raise HTTPException(status_code=400, detail="Foydalanuvchi topilmadi")

        user.parol_hash = hash_password(payload.new_password)
        revoked_count = _revoke_user_sessions(db, user.id)
        # Bir marta muvaffaqiyatli reset qilingach, shu userning qolgan linklari ham bekor bo'ladi.
        other_tokens = db.query(PasswordResetToken).filter(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.token_hash != token_hash,
            PasswordResetToken.used_at.is_(None),
        ).all()
        for item in other_tokens:
            item.used_at = now
        db.commit()

    return {
        "message": "Parol muvaffaqiyatli o'zgartirildi",
        "revoked_sessions": revoked_count,
    }


@router.get("/me")
def me(current_user: User = Depends(get_current_user)) -> dict:
    return {
        "id": current_user.id,
        "ism": current_user.ism,
        "email": current_user.email,
        "terms_accepted": current_user.terms_accepted_at is not None,
    }


@router.patch("/me")
def update_profile(payload: UpdateProfileRequest, current_user: User = Depends(get_current_user)) -> dict:
    ism = payload.ism.strip()
    if not ism:
        raise HTTPException(status_code=400, detail="Ism bo'sh bo'lishi mumkin emas")
    if len(ism) > 80:
        raise HTTPException(status_code=400, detail="Ism juda uzun (ko'pi bilan 80 belgi)")

    with SessionLocal() as db:
        user = db.get(User, current_user.id)
        user.ism = ism
        db.commit()
        return {"id": user.id, "ism": user.ism, "email": user.email}


@router.post("/accept-terms")
def accept_terms(current_user: User = Depends(get_current_user)) -> dict:
    with SessionLocal() as db:
        user = db.get(User, current_user.id)
        user.terms_accepted_at = datetime.datetime.utcnow()
        db.commit()
        return {"terms_accepted": True}


# ---------------------------------------------------------------------------
# Google orqali kirish
# ---------------------------------------------------------------------------

def _verified_google_email(info: dict) -> str:
    """Google identifikatsiyasidagi email faqat Google verified=true bo'lsa qabul qilinadi."""
    email = str(info.get("email", "")).strip().lower()
    if info.get("email_verified") is not True or not email:
        raise HTTPException(status_code=403, detail="Google email manzili tasdiqlanmagan.")
    return email


@router.get("/google/login")
def google_login() -> RedirectResponse:
    """Foydalanuvchini Google'ning o'z login sahifasiga yo'naltiradi."""
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(
            status_code=500,
            detail="GOOGLE_CLIENT_ID sozlanmagan. .env faylini to'ldiring.",
        )
    state = secrets.token_urlsafe(32)
    try:
        ephemeral_state.put(f"google:login-state:{state}", "1", _GOOGLE_OAUTH_STATE_TTL_SECONDS)
    except StateStoreUnavailable as exc:
        logger.error("Google OAuth state storage is unavailable.")
        raise HTTPException(status_code=503, detail="Google kirish xizmati vaqtincha mavjud emas.") from exc
    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "access_type": "online",
        "prompt": "select_account",
        "state": state,
    }
    return RedirectResponse(f"{GOOGLE_AUTH_URL}?{urlencode(params)}")


@router.get("/google/callback")
async def google_callback(
    code: str | None = None, state: str | None = None, error: str | None = None
):
    """Google callback; state bir martalik CSRF himoyasi uchun tekshiriladi."""
    if error or not code or not state:
        raise HTTPException(status_code=400, detail="Google kirish bekor qilindi yoki noto'g'ri so'rov.")

    try:
        state_value = ephemeral_state.consume(f"google:login-state:{state}")
    except StateStoreUnavailable as exc:
        logger.error("Google OAuth state storage is unavailable.")
        raise HTTPException(status_code=503, detail="Google kirish xizmati vaqtincha mavjud emas.") from exc
    if state_value is None:
        raise HTTPException(status_code=400, detail="OAuth state yaroqsiz yoki muddati o'tgan.")

    init_db()

    async with httpx.AsyncClient(timeout=20) as client:
        # 1) 'code'ni haqiqiy tokenga almashtiramiz
        token_response = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "redirect_uri": GOOGLE_REDIRECT_URI,
                "grant_type": "authorization_code",
            },
        )
        if token_response.status_code != 200:
            # Google'ning aniq sababini (masalan "redirect_uri_mismatch",
            # "invalid_client") loglab qo'yamiz — foydalanuvchiga umumiy
            # xabar ko'rsatiladi, lekin Render Logs'da haqiqiy sabab
            # ko'rinadi (redirect_uri quyida ham loglanadi — Google
            # Console'dagi ro'yxat bilan solishtirish uchun).
            logger.error(
                "Google token almashinuvi xato: %s %s | redirect_uri=%s",
                token_response.status_code, token_response.text, GOOGLE_REDIRECT_URI,
            )
            raise HTTPException(
                status_code=502, detail="Google token olishda xatolik yuz berdi."
            )
        google_token = token_response.json()["access_token"]

        # 2) Token orqali foydalanuvchi ma'lumotlarini (ism, email) olamiz
        userinfo_response = await client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {google_token}"},
        )
        if userinfo_response.status_code != 200:
            logger.error(
                "Google userinfo xato: %s %s",
                userinfo_response.status_code, userinfo_response.text,
            )
            raise HTTPException(
                status_code=502, detail="Google foydalanuvchi ma'lumotini olib bo'lmadi."
            )
        info = userinfo_response.json()

    email = _verified_google_email(info)
    google_id = info["sub"]
    ism = info.get("name", email.split("@")[0])

    with SessionLocal() as db:
        user = db.query(User).filter(User.google_id == google_id).first()
        if not user:
            # Google email bilan avval oddiy ro'yxatdan o'tgan bo'lsa, hisoblarni
            # bog'laymiz (bir xil emailga ikkita alohida foydalanuvchi bo'lmasin)
            user = db.query(User).filter(User.email == email).first()
            if user:
                user.google_id = google_id
                user.email_verified = True
            else:
                user = User(ism=ism, email=email, google_id=google_id, parol_hash=None, email_verified=True)
                db.add(user)
            db.commit()
            db.refresh(user)

        access_token = create_access_token(user.id, db)

    # To'liq tokenni URL'ga qo'shish o'rniga qisqa muddatli bir martalik
    # kod yuboramiz — login.html buni POST /auth/google/exchange orqali
    # haqiqiy tokenga almashtiradi (pastdagi login.html o'zgarishiga qarang).
    exchange_code = _create_exchange_code(access_token)
    redirect_url = f"{FRONTEND_LOGIN_SUCCESS_URL}?exchange_code={exchange_code}"
    return RedirectResponse(redirect_url)


@router.post("/google/exchange", response_model=TokenResponse)
def exchange_google_code(payload: ExchangeRequest, response: Response) -> TokenResponse:
    """login.html shu endpointga bir martalik kodni yuborib, haqiqiy JWT
    tokenni oladi. Kod faqat bir marta va TTL ichida ishlaydi."""
    try:
        access_token = ephemeral_state.consume(f"google:exchange:{payload.code}")
    except StateStoreUnavailable as exc:
        logger.error("Google exchange-code storage is unavailable.")
        raise HTTPException(status_code=503, detail="Google kirish xizmati vaqtincha mavjud emas.") from exc
    if access_token is None:
        raise HTTPException(status_code=400, detail="Kod yaroqsiz yoki muddati o'tgan")
    _set_auth_cookies(response, access_token)
    return TokenResponse(access_token="" if AUTH_COOKIE_MODE else access_token)


@router.get("/session-config")
def session_config() -> dict:
    """Frontend uchun xavfsiz autentifikatsiya rejimini bildiradi; token qaytarmaydi."""
    return {"cookie_auth_enabled": AUTH_COOKIE_MODE}


@router.get("/sessions")
def list_auth_sessions(
    request: Request, current_user: User = Depends(get_current_user)
) -> dict:
    token = _token_from_request(request)
    current_session_id = None
    if token:
        try:
            current_session_id = jwt.decode(
                token, JWT_SECRET, algorithms=[JWT_ALGORITHM]
            ).get("jti")
        except JWTError:
            pass
    now = datetime.datetime.utcnow()
    with SessionLocal() as db:
        sessions = (
            db.query(AuthSession)
            .filter(
                AuthSession.user_id == current_user.id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
            )
            .order_by(AuthSession.created_at.desc())
            .all()
        )
        return {
            "sessions": [
                {
                    "id": item.id,
                    "created_at": item.created_at.isoformat() + "Z",
                    "expires_at": item.expires_at.isoformat() + "Z",
                    "current": item.id == current_session_id,
                }
                for item in sessions
            ]
        }


@router.delete("/sessions/{session_id}")
def revoke_auth_session(
    session_id: str,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
) -> dict:
    token = _token_from_request(request)
    current_session_id = None
    if token:
        try:
            current_session_id = jwt.decode(
                token, JWT_SECRET, algorithms=[JWT_ALGORITHM]
            ).get("jti")
        except JWTError:
            pass
    with SessionLocal() as db:
        session = db.get(AuthSession, session_id)
        if not session or session.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Sessiya topilmadi.")
        if session.revoked_at is None:
            session.revoked_at = datetime.datetime.utcnow()
            db.commit()
    if session_id == current_session_id:
        _clear_auth_cookies(response)
    return {"message": "Sessiya bekor qilindi.", "current_session": session_id == current_session_id}


@router.post("/logout-all")
def logout_all(
    response: Response, current_user: User = Depends(get_current_user)
) -> dict:
    with SessionLocal() as db:
        revoked_count = _revoke_user_sessions(db, current_user.id)
        db.commit()
    _clear_auth_cookies(response)
    return {"message": "Barcha sessiyalar yakunlandi.", "revoked_sessions": revoked_count}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    _validate_cookie_csrf(request, AUTH_COOKIE_NAME in request.cookies)
    token = _token_from_request(request)
    revoked = False
    if token:
        with SessionLocal() as db:
            active = _decode_active_session(token, db)
            if active:
                active[1].revoked_at = datetime.datetime.utcnow()
                db.commit()
                revoked = True
    _clear_auth_cookies(response)
    return {"message": "Sessiya yakunlandi.", "revoked": revoked}
