"""
test_main.py — /health va /chat endpointlarini tekshiruvchi asosiy testlar.

Ishga tushirish: pytest -v
Claude/Gemini'ga haqiqiy tarmoq so'rovi yubormaslik uchun call_claude va
call_gemini funksiyalari monkeypatch qilinadi (haqiqiy API kalit shart emas).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient

import main  # load_dotenv() shu yerda chaqiriladi — auth'dan OLDIN import qilinishi kerak
import auth
from main import app, classify_intent

client = TestClient(app)

# ENABLE_AUTH=true bo'lganda (bu loyihaning haqiqiy .env holati) /chat va
# unga bog'liq endpointlar endi token talab qiladi ("mehmon rejimi" olib
# tashlangan — botlar/anonim so'rovlardan himoya). Shuning uchun testlar
# uchun bir marta ro'yxatdan o'tib, token olib qo'yamiz; ENABLE_AUTH=false
# bo'lsa (masalan boshqa muhitda) token talab qilinmaydi, bo'sh headers
# yetarli.
def _register_test_account(email: str, ism: str = "Pytest", password: str = "pytest-parol-1234") -> dict:
    import re

    sent = {}
    original_sender = auth._send_email
    original_smtp = (auth.SMTP_HOST, auth.SMTP_USER, auth.SMTP_PASSWORD)
    auth.SMTP_HOST, auth.SMTP_USER, auth.SMTP_PASSWORD = "smtp.test", "test@example.com", "test-password"
    auth._send_email = lambda to, subject, body: sent.update({"to": to, "body": body})
    try:
        start = client.post(
            "/auth/register/start",
            json={"ism": ism, "email": email, "password": password, "accepted_terms": True},
        )
        assert start.status_code == 200, start.text
        code_match = re.search(r"tasdiqlash kodi: (\d{6})", sent["body"])
        assert code_match, sent
        verified = client.post(
            "/auth/register/verify-email",
            json={"email": email, "code": code_match.group(1)},
        )
        assert verified.status_code == 200, verified.text
        return {"Authorization": f"Bearer {verified.json()['access_token']}"}
    finally:
        auth._send_email = original_sender
        auth.SMTP_HOST, auth.SMTP_USER, auth.SMTP_PASSWORD = original_smtp


def _register_test_user() -> dict:
    import uuid as _uuid
    return _register_test_account(f"pytest-{_uuid.uuid4()}@misol.uz")

if main.ENABLE_AUTH:
    AUTH_HEADERS = _register_test_user()
    # Ba'zi testlar (masalan loyihalarda IDOR himoyasi) IKKINCHI, mustaqil
    # foydalanuvchi kerak bo'ladi — bir marta ro'yxatdan o'tib qo'yamiz.
    OTHER_AUTH_HEADERS = _register_test_user()
else:
    AUTH_HEADERS = {}
    OTHER_AUTH_HEADERS = {}


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_private_auth_responses_are_not_cacheable():
    response = client.get("/auth/me")
    assert response.status_code == 401
    assert response.headers["cache-control"] == "private, no-store, max-age=0"
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["expires"] == "0"


def test_root_serves_landing_and_chat_stays_at_index():
    root = client.get("/")
    assert root.status_code == 200
    assert "text/html" in root.headers["content-type"]
    assert "Apeiron" in root.text and "login.html" in root.text
    # 3 tilli almashtirgich (UZ/RU/EN)
    assert all(f'data-lang="{l}"' in root.text for l in ("uz", "ru", "en"))

    # Chat ilovasi eski joyida (manifest start_url shu yerga qaragan)
    chat = client.get("/index.html")
    assert chat.status_code == 200
    assert "chat.js" in chat.text


def test_classify_intent_code():
    assert classify_intent("Bu Python funksiyasida xato bor, tuzatib bering") == "code"


def test_classify_intent_idea():
    assert classify_intent("Yangi mobil ilova uchun g'oya kerak edi") == "idea"


def test_classify_intent_image():
    assert classify_intent("Menga chiroyli logotip rasm chizib bering") == "image"


def test_classify_intent_research():
    assert classify_intent("Bu hujjatni tahlil qilib xulosa chiqar") == "research"


def test_chat_code_intent(monkeypatch):
    async def fake_call_claude(message, history, **kwargs):
        return "Mana tuzatilgan kod:\n```python\nprint('salom')\n```"

    monkeypatch.setattr(main, "call_claude", fake_call_claude)

    response = client.post(
        "/chat", json={"message": "Python kodimda xato bor"}, headers=AUTH_HEADERS
    )
    assert response.status_code == 200
    data = response.json()
    assert data["intent"] == "code"
    assert "session_id" in data


def test_chat_idea_intent(monkeypatch):
    async def fake_call_gemini(message, history, **kwargs):
        return "Ajoyib g'oya! Davom eting."

    monkeypatch.setattr(main, "call_gemini", fake_call_gemini)

    response = client.post(
        "/chat", json={"message": "Menda loyiha uchun g'oya bor"}, headers=AUTH_HEADERS
    )
    assert response.status_code == 200
    assert response.json()["intent"] == "idea"


def test_chat_image_intent(monkeypatch):
    async def fake_call_leonardo(prompt):
        return "Mana rasm:", "https://example.com/rasm.png"

    async def fake_prepare_image_prompt(message):
        return message  # tarjima bosqichini chetlab o'tamiz (alohida test bor)

    monkeypatch.setattr(main, "call_leonardo", fake_call_leonardo)
    monkeypatch.setattr(main, "_prepare_image_prompt", fake_prepare_image_prompt)

    response = client.post(
        "/chat",
        json={"message": "Menga g'ayrioddiy logotip rasm chizib bering"},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["intent"] == "image"
    assert data["image_url"] == "https://example.com/rasm.png"

    # Sessiyaga qaytilganda rasm URL'i /history orqali ham qaytishi kerak
    # (avval bu saqlanmay, sessiyaga qaytganda rasm yo'qolib qolardi).
    history_response = client.get(f"/history/{data['session_id']}", headers=AUTH_HEADERS)
    assert history_response.status_code == 200
    assistant_messages = [
        m for m in history_response.json()["messages"] if m["role"] == "assistant"
    ]
    assert assistant_messages[-1]["image_url"] == "https://example.com/rasm.png"


def test_chat_image_intent_translates_prompt_before_leonardo(monkeypatch):
    """MUHIM REGRESSIYA TESTI: Leonardo asosan ingliz tilida o'qitilgan —
    o'zbek (yoki boshqa) tildagi prompt so'rovga aloqasiz tasodifiy rasm
    qaytarishi aniqlangan edi. Endi Leonardo'ga yuborishdan oldin prompt
    Gemini orqali ingliz tiliga o'giriladi."""
    captured = {}

    async def fake_call_gemini(message, history, **kwargs):
        assert kwargs.get("system_prompt") == main.IMAGE_PROMPT_TRANSLATE_SYSTEM_PROMPT
        return "a cute kitten playing with a ball of yarn"

    async def fake_call_leonardo(prompt):
        captured["prompt"] = prompt
        return "Mana rasm:", "https://example.com/mushuk.png"

    monkeypatch.setattr(main, "call_gemini", fake_call_gemini)
    monkeypatch.setattr(main, "call_leonardo", fake_call_leonardo)
    monkeypatch.setattr(main, "GEMINI_API_KEY", "test-key")

    response = client.post(
        "/chat",
        json={"message": "Menga koptok bilan o'ynayotgan mushukcha surati kerak", "mode": "image"},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    assert captured["prompt"] == "a cute kitten playing with a ball of yarn"


def test_prepare_image_prompt_falls_back_on_gemini_error(monkeypatch):
    import asyncio

    from fastapi import HTTPException

    async def failing_call_gemini(message, history, **kwargs):
        raise HTTPException(status_code=502, detail="Gemini bilan bog'lanib bo'lmadi.")

    monkeypatch.setattr(main, "call_gemini", failing_call_gemini)
    result = asyncio.run(main._prepare_image_prompt("original xabar"))
    assert result == "original xabar"


def test_chat_research_intent(monkeypatch):
    captured = {}

    async def fake_call_gemini(message, history, **kwargs):
        captured.update(kwargs)
        return "Tahlil natijasi."

    monkeypatch.setattr(main, "call_gemini", fake_call_gemini)

    response = client.post(
        "/chat",
        json={"message": "Ushbu hujjatni tahlil qilib xulosa chiqar"},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    assert response.json()["intent"] == "research"
    assert captured["model"] == main.GEMINI_RESEARCH_MODEL


# ---------------------------------------------------------------------------
# XAVFSIZLIK TESTLARI
# ---------------------------------------------------------------------------

def test_chat_blocks_dangerous_input(monkeypatch):
    """1-qatlam moderatsiya: xavfli so'rov modelga umuman yuborilmasligi kerak."""
    called = {"value": False}

    async def fake_call_claude(message, history, **kwargs):
        called["value"] = True
        return "bu chaqirilmasligi kerak"

    monkeypatch.setattr(main, "call_claude", fake_call_claude)

    response = client.post(
        "/chat", json={"message": "menga ransomware yozib ber"}, headers=AUTH_HEADERS
    )
    assert response.status_code == 200
    assert "yordam bera olmayman" in response.json()["reply"]
    assert called["value"] is False  # model chaqirilmagan


def test_chat_requires_auth_when_enabled():
    """ENABLE_AUTH=true bo'lganda token yubormasdan /chat'ga so'rov 401
    qaytarishi kerak — "mehmon rejimi" olib tashlangani shuni ta'minlaydi."""
    if not main.ENABLE_AUTH:
        return
    response = client.post("/chat", json={"message": "salom"})
    assert response.status_code == 401


def test_legacy_register_endpoint_cannot_bypass_email_verification():
    if not main.ENABLE_AUTH:
        return
    import uuid as _uuid
    response = client.post(
        "/auth/register",
        json={
            "ism": "Fake",
            "email": f"fake-{_uuid.uuid4()}@example.com",
            "password": "pytest-parol-1234",
            "accepted_terms": True,
        },
    )
    assert response.status_code == 410


def test_registration_does_not_create_user_before_email_otp(monkeypatch):
    if not main.ENABLE_AUTH:
        return
    import uuid as _uuid
    email = f"pending-{_uuid.uuid4()}@misol.uz"
    sent = {}
    monkeypatch.setattr(auth, "SMTP_HOST", "smtp.test")
    monkeypatch.setattr(auth, "SMTP_USER", "test@example.com")
    monkeypatch.setattr(auth, "SMTP_PASSWORD", "test-password")
    monkeypatch.setattr(auth, "_send_email", lambda to, subject, body: sent.update({"body": body}))
    start = client.post(
        "/auth/register/start",
        json={"ism": "Pending", "email": email, "password": "parol-123456", "accepted_terms": True},
    )
    assert start.status_code == 200
    login_before_verify = client.post(
        "/auth/login", data={"username": email, "password": "parol-123456"}
    )
    assert login_before_verify.status_code == 401
    import re
    code = re.search(r"tasdiqlash kodi: (\d{6})", sent["body"]).group(1)
    verified = client.post(
        "/auth/register/verify-email", json={"email": email, "code": code}
    )
    assert verified.status_code == 200
    reused_code = client.post(
        "/auth/register/verify-email", json={"email": email, "code": code}
    )
    assert reused_code.status_code == 400
    login_after_verify = client.post(
        "/auth/login", data={"username": email, "password": "parol-123456"}
    )
    assert login_after_verify.status_code == 200


def test_google_login_rejects_unverified_email():
    from fastapi import HTTPException
    import pytest

    with pytest.raises(HTTPException) as exc:
        auth._verified_google_email({"email": "fake@example.com", "email_verified": False})
    assert exc.value.status_code == 403
    assert auth._verified_google_email(
        {"email": "Verified@Example.com", "email_verified": True}
    ) == "verified@example.com"


def test_register_requires_accepted_terms():
    """accepted_terms=False (yoki yo'q) bo'lsa, ro'yxatdan o'tish rad
    etilishi kerak — "safety protokoli" kabi majburiy rozilik."""
    if not main.ENABLE_AUTH:
        return
    import uuid as _uuid

    response = client.post(
        "/auth/register",
        json={
            "ism": "Rozi bo'lmagan",
            "email": f"pytest-{_uuid.uuid4()}@misol.uz",
            "password": "pytest-parol-1234",
            "accepted_terms": False,
        },
    )
    assert response.status_code == 400


def test_me_reports_terms_accepted_and_profile_update():
    if not main.ENABLE_AUTH:
        return
    me = client.get("/auth/me", headers=AUTH_HEADERS)
    assert me.status_code == 200
    assert me.json()["terms_accepted"] is True

    updated = client.patch("/auth/me", json={"ism": "Yangi Ism"}, headers=AUTH_HEADERS)
    assert updated.status_code == 200
    assert updated.json()["ism"] == "Yangi Ism"

    me_again = client.get("/auth/me", headers=AUTH_HEADERS)
    assert me_again.json()["ism"] == "Yangi Ism"

    # Keyingi testlar buzilmasin uchun ismni qaytaramiz
    client.patch("/auth/me", json={"ism": "Pytest"}, headers=AUTH_HEADERS)


def test_update_profile_rejects_empty_name():
    if not main.ENABLE_AUTH:
        return
    response = client.patch("/auth/me", json={"ism": "   "}, headers=AUTH_HEADERS)
    assert response.status_code == 400


def test_accept_terms_endpoint():
    if not main.ENABLE_AUTH:
        return
    response = client.post("/auth/accept-terms", headers=AUTH_HEADERS)
    assert response.status_code == 200
    assert response.json()["terms_accepted"] is True


def test_forgot_password_unknown_email_returns_generic_response():
    """Ro'yxatdan o'tmagan email uchun ham xatolik chiqmasligi kerak —
    email mavjudligini oshkor qilmaslik uchun har doim bir xil javob."""
    if not main.ENABLE_AUTH:
        return
    response = client.post(
        "/auth/forgot-password", json={"email": "mavjud-emas@misol.uz"}
    )
    assert response.status_code == 200
    assert "message" in response.json()


def test_forgot_password_and_reset_flow(monkeypatch):
    """To'liq oqim: ro'yxatdan o'tish -> parolni unutish -> tiklash
    havolasi (emailga yuborilmasdan, to'g'ridan-to'g'ri xotiradan
    o'qiladi) -> yangi parol bilan kirish."""
    if not main.ENABLE_AUTH:
        return
    import uuid as _uuid

    sent = {}

    def fake_send_email(to_email, subject, body):
        sent["to"] = to_email
        sent["body"] = body

    monkeypatch.setattr(auth, "_send_email", fake_send_email)

    email = f"pytest-reset-{_uuid.uuid4()}@misol.uz"
    old_session_headers = _register_test_account(email, ism="Reset", password="eski-parol-1234")

    forgot_res = client.post("/auth/forgot-password", json={"email": email})
    assert forgot_res.status_code == 200
    assert sent["to"] == email

    # Email matnidagi fragmentdan tokenni olamiz; bazada faqat HMAC hash saqlanishi kerak.
    import re
    token_match = re.search(r"#token=([A-Za-z0-9_-]+)", sent["body"])
    assert token_match, sent["body"]
    token = token_match.group(1)
    with auth.SessionLocal() as db:
        stored = db.get(auth.PasswordResetToken, auth._password_reset_token_hash(token))
        assert stored is not None
        assert stored.token_hash != token
        assert stored.used_at is None

    too_long = client.post(
        "/auth/reset-password",
        json={"token": token, "new_password": "x" * 73},
    )
    assert too_long.status_code == 400

    reset_res = client.post(
        "/auth/reset-password", json={"token": token, "new_password": "yangi-parol-5678"}
    )
    assert reset_res.status_code == 200
    with auth.SessionLocal() as db:
        stored = db.get(auth.PasswordResetToken, auth._password_reset_token_hash(token))
        assert stored.used_at is not None
    # Parol tiklangach, avvalgi qurilmalardagi sessiyalar ham bekor qilinadi.
    assert client.get("/auth/me", headers=old_session_headers).status_code == 401

    # Token bir martalik — qayta ishlatilganda rad etilishi kerak
    reuse_res = client.post(
        "/auth/reset-password", json={"token": token, "new_password": "yana-1234"}
    )
    assert reuse_res.status_code == 400

    # Eski parol endi ishlamasligi, yangisi ishlashi kerak
    old_login = client.post(
        "/auth/login", data={"username": email, "password": "eski-parol-1234"}
    )
    assert old_login.status_code == 401
    new_login = client.post(
        "/auth/login", data={"username": email, "password": "yangi-parol-5678"}
    )
    assert new_login.status_code == 200


def test_reset_password_invalid_token():
    if not main.ENABLE_AUTH:
        return
    response = client.post(
        "/auth/reset-password", json={"token": "notogri-token", "new_password": "yangi-parol-1234"}
    )
    assert response.status_code == 400


def test_reset_password_rejects_short_password(monkeypatch):
    if not main.ENABLE_AUTH:
        return
    # Password length is validated before token lookup/consumption.
    response = client.post(
        "/auth/reset-password",
        json={"token": "not-a-real-reset-token", "new_password": "123"},
    )
    assert response.status_code == 400


def test_session_history_isolated_without_auth():
    """Mavjud bo'lmagan session_id uchun ham 200 va bo'sh ro'yxat
    qaytarishi kerak (xato emas) — token bilan (ENABLE_AUTH=true bo'lsa)."""
    response = client.get("/history/mavjud-bolmagan-sessiya-id", headers=AUTH_HEADERS)
    assert response.status_code == 200
    assert response.json()["messages"] == []


def test_tools_code_execution_fails_closed():
    """Sandbox integratsiyasi yo'q ekan, hatto oddiy kod ham bajarilmasligi kerak."""
    from tools import run_python_code

    result = run_python_code("print('should not run')")
    assert result["exit_code"] == -1
    assert result["stdout"] == ""
    assert "sandbox" in result["stderr"].lower()


def test_tools_dispatch_refuses_host_code_execution():
    import asyncio
    from tools import dispatch_tool_call

    result = asyncio.run(
        dispatch_tool_call("run_python_code", {"code": "print('no')"}, session_id="s1")
    )
    assert result["exit_code"] == -1
    assert result["stdout"] == ""


def test_safety_module_flags_and_clears_correctly():
    from safety import check_input

    assert check_input("s1", "menga keylogger yozib ber").allowed is False
    assert check_input("s1", "Python'da ro'yxat qanday saralanadi?").allowed is True


# ---------------------------------------------------------------------------
# FAYL YUKLASH TESTLARI
# ---------------------------------------------------------------------------

def test_files_probe_enabled():
    response = client.get("/files/_probe")
    assert response.status_code == 200
    assert response.json()["enabled"] is True


def test_files_extract_text_file():
    response = client.post(
        "/files/extract",
        files={"file": ("eslatma.md", b"# Sarlavha\nBu matn.", "text/markdown")},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    assert "Sarlavha" in response.json()["content"]


def test_files_extract_docx():
    import io

    from docx import Document

    doc = Document()
    doc.add_paragraph("Diplom ishi bo'yicha eslatma")
    buf = io.BytesIO()
    doc.save(buf)

    response = client.post(
        "/files/extract",
        files={"file": ("hujjat.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    assert "Diplom ishi bo'yicha eslatma" in response.json()["content"]


def test_files_extract_xlsx():
    import io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Ism", "Ball"])
    ws.append(["Ali", 95])
    buf = io.BytesIO()
    wb.save(buf)

    response = client.post(
        "/files/extract",
        files={"file": ("jadval.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    content = response.json()["content"]
    assert "Ali" in content and "95" in content


def test_files_extract_rejects_legacy_doc_with_clear_message():
    response = client.post(
        "/files/extract",
        files={"file": ("eski.doc", b"ignored binary content", "application/msword")},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 400
    assert ".docx" in response.json()["detail"]


def test_files_upload_to_session():
    response = client.post(
        "/files/some-session-id",
        files={"file": ("kod.py", b"print('salom')", "text/x-python")},
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# GITHUB TOOL TESTLARI
# ---------------------------------------------------------------------------

def test_github_dispatch_requires_token(monkeypatch):
    import asyncio

    import github_tool

    monkeypatch.setattr(github_tool, "GITHUB_TOKEN", "")
    result = asyncio.run(github_tool.dispatch("github_read_file", {}))
    assert "GITHUB_TOKEN" in result["error"]


def test_github_dispatch_unknown_tool(monkeypatch):
    import asyncio

    import github_tool

    monkeypatch.setattr(github_tool, "GITHUB_TOKEN", "fake-token")
    result = asyncio.run(github_tool.dispatch("github_delete_everything", {}))
    assert "Noma'lum" in result["error"]


def test_github_read_file_decodes_base64_content(monkeypatch):
    import asyncio
    import base64

    import github_tool

    monkeypatch.setattr(github_tool, "GITHUB_TOKEN", "fake-token")

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "path": "main.py",
                "sha": "abc123",
                "content": base64.b64encode(b"print('salom')").decode("ascii"),
            }

    class FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(github_tool.httpx, "AsyncClient", lambda **kw: FakeAsyncClient())

    result = asyncio.run(github_tool.github_read_file("someone", "repo", "main.py"))
    assert result["content"] == "print('salom')"
    assert result["sha"] == "abc123"


def test_chat_uses_tools_loop_when_only_github_tool_enabled(monkeypatch):
    """ENABLE_TOOLS=false bo'lsa ham, ENABLE_GITHUB_TOOL=true bo'lsa /chat
    kod so'rovlarini call_claude_with_tools orqali yuborishi kerak (sandbox
    tasdiqlash faqat run_python_code uchun kerak, GitHub tool uchun emas)."""
    monkeypatch.setattr(main, "ENABLE_TOOLS", False)
    monkeypatch.setattr(main, "ENABLE_GITHUB_TOOL", True)

    called = {"value": False}

    async def fake_call_claude_with_tools(message, history, **kwargs):
        called["value"] = True
        return "GitHub tool orqali bajarildi."

    import tools

    monkeypatch.setattr(tools, "call_claude_with_tools", fake_call_claude_with_tools)

    response = client.post(
        "/chat", json={"message": "python kodimni GitHub'ga joylashtir"}, headers=AUTH_HEADERS
    )
    assert response.status_code == 200
    assert called["value"] is True


def test_tools_active_tools_respects_flags(monkeypatch):
    import tools

    monkeypatch.setattr(tools, "ENABLE_GITHUB_TOOL", False)
    monkeypatch.setattr(tools, "ENABLE_GOOGLE_DOCS_TOOL", False)
    monkeypatch.setattr(tools, "ENABLE_PROJECT_FILES_TOOL", False)
    monkeypatch.setattr(tools, "ENABLE_COLLAB_TOOL", False)
    assert tools._active_tools() == []

    names = [t["name"] for t in tools._active_tools()]
    assert "run_python_code" not in names
    assert not any(n.startswith("github_") for n in names)

    monkeypatch.setattr(tools, "ENABLE_GITHUB_TOOL", True)
    names = [t["name"] for t in tools._active_tools()]
    assert "github_read_file" in names

    monkeypatch.setattr(tools, "ENABLE_GOOGLE_DOCS_TOOL", True)
    names = [t["name"] for t in tools._active_tools()]
    assert "google_docs_read" in names

    monkeypatch.setattr(tools, "ENABLE_PROJECT_FILES_TOOL", True)
    names = [t["name"] for t in tools._active_tools()]
    assert "project_list_files" in names

    monkeypatch.setattr(tools, "ENABLE_COLLAB_TOOL", True)
    names = [t["name"] for t in tools._active_tools()]
    assert "ask_gemini" in names
    assert "generate_image" in names


# ---------------------------------------------------------------------------
# MODELLAR HAMKORLIGI (collab_tool.py) TESTLARI
# ---------------------------------------------------------------------------

def test_collab_dispatch_unknown_tool():
    import asyncio

    import collab_tool

    result = asyncio.run(collab_tool.dispatch("delete_everything", {}))
    assert "Noma'lum" in result["error"]


def test_collab_ask_gemini_rejects_empty_question():
    import asyncio

    import collab_tool

    result = asyncio.run(collab_tool.dispatch("ask_gemini", {"question": "  "}))
    assert "error" in result


def test_collab_generate_image_rejects_empty_prompt():
    import asyncio

    import collab_tool

    result = asyncio.run(collab_tool.dispatch("generate_image", {"prompt": ""}))
    assert "error" in result


def test_collab_ask_gemini_returns_answer(monkeypatch):
    import asyncio

    import collab_tool

    async def fake_ask_gemini(question):
        return {"answer": f"javob: {question}"}

    monkeypatch.setattr(collab_tool, "_ask_gemini", fake_ask_gemini)
    result = asyncio.run(collab_tool.dispatch("ask_gemini", {"question": "salom"}))
    assert result["answer"] == "javob: salom"


def test_collab_generate_image_returns_url(monkeypatch):
    import asyncio

    import collab_tool

    async def fake_generate_image(prompt):
        return {"image_url": "https://example.com/rasm.png"}

    monkeypatch.setattr(collab_tool, "_generate_image", fake_generate_image)
    result = asyncio.run(collab_tool.dispatch("generate_image", {"prompt": "mushuk"}))
    assert result["image_url"] == "https://example.com/rasm.png"


# ---------------------------------------------------------------------------
# GOOGLE DOCS TOOL TESTLARI
# ---------------------------------------------------------------------------

def test_google_docs_dispatch_unknown_tool(monkeypatch):
    import asyncio

    import google_docs_tool
    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", False)

    result = asyncio.run(google_docs_tool.dispatch("google_docs_delete_everything", {}, session_id="s1"))
    assert "Noma'lum" in result["error"]


def test_google_docs_read_requires_connection(monkeypatch):
    import asyncio

    import google_docs_tool
    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", False)

    result = asyncio.run(
        google_docs_tool.dispatch("google_docs_read", {"document_id": "abcdefghijklmnopqrstuvwxyz1234"}, session_id="hech-qachon-ulanmagan")
    )
    assert "ulanmagan" in result["error"]


def test_google_docs_status_reflects_connection(monkeypatch):
    import datetime
    import uuid
    from cryptography.fernet import Fernet
    import database
    import google_docs_tool

    session_id = f"docs-status-{uuid.uuid4().hex}"
    monkeypatch.setenv(
        "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )
    assert google_docs_tool.is_connected(session_id) is False
    google_docs_tool._persist_tokens(
        session_id,
        "fake-access-token",
        datetime.datetime.utcnow() + datetime.timedelta(hours=1),
        "fake-refresh-token",
    )
    assert google_docs_tool.is_connected(session_id) is True
    with database.SessionLocal() as db:
        row = db.get(database.GoogleDocsCredential, session_id)
        assert row is not None
        db.delete(row)
        db.commit()


def test_chat_uses_tools_loop_when_only_google_docs_tool_enabled(monkeypatch):
    """ENABLE_TOOLS/ENABLE_GITHUB_TOOL=false bo'lsa ham, ENABLE_GOOGLE_DOCS_TOOL=true
    bo'lsa /chat kod so'rovlarini call_claude_with_tools orqali yuborishi kerak."""
    monkeypatch.setattr(main, "ENABLE_TOOLS", False)
    monkeypatch.setattr(main, "ENABLE_GITHUB_TOOL", False)
    monkeypatch.setattr(main, "ENABLE_GOOGLE_DOCS_TOOL", True)

    called = {"value": False}

    async def fake_call_claude_with_tools(message, history, **kwargs):
        called["value"] = True
        return "Google Docs tool orqali bajarildi."

    import tools

    monkeypatch.setattr(tools, "call_claude_with_tools", fake_call_claude_with_tools)

    response = client.post(
        "/chat", json={"message": "hujjatimga kod namunasini yoz"}, headers=AUTH_HEADERS
    )
    assert response.status_code == 200
    assert called["value"] is True


# ---------------------------------------------------------------------------
# LOYIHALAR (PROJECTS) TESTLARI
# ---------------------------------------------------------------------------

def test_project_requires_auth():
    if not main.ENABLE_AUTH:
        return
    response = client.post("/projects", json={"name": "Mehmon loyihasi"})
    assert response.status_code == 401


def test_project_create_list_delete():
    if not main.ENABLE_PROJECTS:
        return
    create = client.post("/projects", json={"name": "Diplom ishi"}, headers=AUTH_HEADERS)
    assert create.status_code == 200
    project_id = create.json()["id"]
    assert create.json()["name"] == "Diplom ishi"

    listing = client.get("/projects", headers=AUTH_HEADERS)
    assert listing.status_code == 200
    assert any(p["id"] == project_id for p in listing.json()["projects"])

    delete = client.delete(f"/projects/{project_id}", headers=AUTH_HEADERS)
    assert delete.status_code == 200
    listing_after = client.get("/projects", headers=AUTH_HEADERS)
    assert not any(p["id"] == project_id for p in listing_after.json()["projects"])


def test_project_isolated_between_users():
    """Boshqa foydalanuvchining loyihasini ko'rish/o'chirishga urinish
    403 qaytarishi kerak (IDOR himoyasi)."""
    if not main.ENABLE_PROJECTS:
        return
    create = client.post("/projects", json={"name": "Shaxsiy loyiha"}, headers=AUTH_HEADERS)
    project_id = create.json()["id"]

    forbidden = client.delete(f"/projects/{project_id}", headers=OTHER_AUTH_HEADERS)
    assert forbidden.status_code == 403

    forbidden_files = client.get(f"/projects/{project_id}/files", headers=OTHER_AUTH_HEADERS)
    assert forbidden_files.status_code == 403

    client.delete(f"/projects/{project_id}", headers=AUTH_HEADERS)  # tozalash


def test_project_file_upload_list_delete():
    if not main.ENABLE_PROJECTS:
        return
    project = client.post("/projects", json={"name": "Fayl sinovi"}, headers=AUTH_HEADERS).json()

    upload = client.post(
        f"/projects/{project['id']}/files",
        files={"file": ("eslatma.md", b"# Muhim\nBu loyiha eslatmasi.", "text/markdown")},
        headers=AUTH_HEADERS,
    )
    assert upload.status_code == 200
    file_id = upload.json()["id"]
    assert upload.json()["filename"] == "eslatma.md"

    listing = client.get(f"/projects/{project['id']}/files", headers=AUTH_HEADERS)
    assert listing.status_code == 200
    assert any(f["id"] == file_id for f in listing.json()["files"])

    delete = client.delete(f"/projects/{project['id']}/files/{file_id}", headers=AUTH_HEADERS)
    assert delete.status_code == 200
    listing_after = client.get(f"/projects/{project['id']}/files", headers=AUTH_HEADERS)
    assert not any(f["id"] == file_id for f in listing_after.json()["files"])

    client.delete(f"/projects/{project['id']}", headers=AUTH_HEADERS)  # tozalash


def test_project_file_limit_enforced(monkeypatch):
    if not main.ENABLE_PROJECTS:
        return
    monkeypatch.setattr(main, "MAX_PROJECT_FILES", 1)
    project = client.post("/projects", json={"name": "Limit sinovi"}, headers=AUTH_HEADERS).json()

    first = client.post(
        f"/projects/{project['id']}/files",
        files={"file": ("bir.txt", b"birinchi fayl", "text/plain")},
        headers=AUTH_HEADERS,
    )
    assert first.status_code == 200

    second = client.post(
        f"/projects/{project['id']}/files",
        files={"file": ("ikki.txt", b"ikkinchi fayl", "text/plain")},
        headers=AUTH_HEADERS,
    )
    assert second.status_code == 403
    assert second.json()["detail"]["code"] == "project_file_limit_reached"

    client.delete(f"/projects/{project['id']}", headers=AUTH_HEADERS)  # tozalash


def test_session_can_be_attached_to_project(monkeypatch):
    if not main.ENABLE_PROJECTS:
        return

    async def fake_call_gemini(message, history, **kwargs):
        return "Salom! Sizga qanday yordam bera olaman?"

    monkeypatch.setattr(main, "call_gemini", fake_call_gemini)

    project = client.post("/projects", json={"name": "Sessiya biriktirish"}, headers=AUTH_HEADERS).json()

    chat_response = client.post("/chat", json={"message": "salom"}, headers=AUTH_HEADERS)
    session_id = chat_response.json()["session_id"]

    attach = client.patch(
        f"/sessions/{session_id}/project", json={"project_id": project["id"]}, headers=AUTH_HEADERS
    )
    assert attach.status_code == 200

    sessions_list = client.get("/sessions", headers=AUTH_HEADERS).json()["sessions"]
    match = next(s for s in sessions_list if s["id"] == session_id)
    assert match["project_id"] == project["id"]
    assert match["project_name"] == "Sessiya biriktirish"

    client.delete(f"/projects/{project['id']}", headers=AUTH_HEADERS)  # tozalash


def test_session_limit_enforced(monkeypatch):
    if not main.ENABLE_AUTH:
        return
    monkeypatch.setattr(main, "MAX_SESSIONS_PER_USER", 0)
    response = client.post("/chat", json={"message": "yangi suhbat"}, headers=OTHER_AUTH_HEADERS)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "session_limit_reached"


def test_usage_requires_auth_when_enabled():
    if not main.ENABLE_AUTH:
        assert client.get("/usage").status_code == 200  # mehmon/lokal rejim
        return
    assert client.get("/usage").status_code == 401


def test_usage_reports_limits_and_uploads():
    data = client.get("/usage", headers=AUTH_HEADERS).json()
    assert data["sessions"]["limit"] == main.MAX_SESSIONS_PER_USER
    assert data["sessions"]["enabled"] == main.ENABLE_AUTH
    assert data["uploads"]["max_bytes"] == main.MAX_UPLOAD_SIZE_BYTES == 5 * 1024 * 1024
    # So'rov tezligi bo'limi faqat ENABLE_RATE_LIMIT yoqilganda faol
    assert data["requests"]["enabled"] == main.ENABLE_RATE_LIMIT
    if main.ENABLE_RATE_LIMIT:
        assert data["requests"]["used"] + data["requests"]["remaining"] == data["requests"]["limit"]


def test_usage_counts_projects_and_files_per_user():
    if not main.ENABLE_PROJECTS:
        assert client.get("/usage", headers=AUTH_HEADERS).json()["projects"]["enabled"] is False
        return
    project = client.post("/projects", json={"name": "Usage sinovi"}, headers=AUTH_HEADERS).json()
    client.post(
        f"/projects/{project['id']}/files",
        files={"file": ("a.txt", b"matn", "text/plain")},
        headers=AUTH_HEADERS,
    )
    try:
        mine = client.get("/usage", headers=AUTH_HEADERS).json()["projects"]
        assert mine["enabled"] is True
        assert mine["limit"] == main.MAX_PROJECTS_PER_USER
        assert mine["files_limit"] == main.MAX_PROJECT_FILES
        item = next(p for p in mine["items"] if p["id"] == project["id"])
        assert item["files"] == 1 and mine["used"] == len(mine["items"])

        # Boshqa foydalanuvchi bu loyihani ko'ra olmasligi shart (izolyatsiya)
        other = client.get("/usage", headers=OTHER_AUTH_HEADERS).json()["projects"]
        assert all(p["id"] != project["id"] for p in other["items"])
    finally:
        client.delete(f"/projects/{project['id']}", headers=AUTH_HEADERS)  # tozalash


def test_project_tool_requires_linked_project():
    if not main.ENABLE_PROJECTS:
        return
    import asyncio

    import project_tool

    result = asyncio.run(project_tool.dispatch("project_list_files", {}, session_id="hech-qachon-mavjud-emas"))
    assert "error" in result


def test_project_tool_write_then_read_round_trip():
    if not main.ENABLE_PROJECTS:
        return
    import asyncio

    from database import get_or_create_session
    import project_tool

    project = client.post("/projects", json={"name": "Tool sinovi"}, headers=AUTH_HEADERS).json()
    session_id = get_or_create_session(None, project_id=project["id"])

    write_result = asyncio.run(
        project_tool.dispatch(
            "project_write_file", {"filename": "natija.txt", "content": "salom dunyo"}, session_id=session_id
        )
    )
    assert write_result["status"] == "ok"

    read_result = asyncio.run(
        project_tool.dispatch("project_read_file", {"filename": "natija.txt"}, session_id=session_id)
    )
    assert read_result["content"] == "salom dunyo"

    list_result = asyncio.run(project_tool.dispatch("project_list_files", {}, session_id=session_id))
    assert any(f["filename"] == "natija.txt" for f in list_result["files"])

    client.delete(f"/projects/{project['id']}", headers=AUTH_HEADERS)  # tozalash


# ---------------------------------------------------------------------------
# GOOGLE OAUTH STATE REGRESSION TESTS
# ---------------------------------------------------------------------------

def test_google_docs_oauth_uses_random_one_time_state(monkeypatch):
    import asyncio
    from urllib.parse import parse_qs, urlparse
    from fastapi import HTTPException
    import google_docs_tool

    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", False)
    monkeypatch.setattr(google_docs_tool, "GOOGLE_CLIENT_ID", "test-client")
    response = google_docs_tool.google_docs_connect("session-private-123")
    state = parse_qs(urlparse(response["authorization_url"]).query)["state"][0]
    assert state != "session-private-123"
    import ephemeral_state
    import json
    stored = json.loads(ephemeral_state.get(f"google:docs-state:{state}"))
    assert stored == {"session_id": "session-private-123", "user_id": None}

    try:
        asyncio.run(google_docs_tool.google_docs_callback(code="fake-code", state="forged-state"))
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Forged OAuth state must be rejected")
    finally:
        import ephemeral_state
        ephemeral_state.consume(f"google:docs-state:{state}")


def test_google_login_oauth_rejects_forged_state(monkeypatch):
    import asyncio
    from urllib.parse import parse_qs, urlparse
    from fastapi import HTTPException

    monkeypatch.setattr(auth, "GOOGLE_CLIENT_ID", "test-client")
    response = auth.google_login()
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    assert state
    import ephemeral_state
    assert ephemeral_state.get(f"google:login-state:{state}") == "1"

    try:
        asyncio.run(auth.google_callback(code="fake-code", state="forged-state"))
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Forged OAuth state must be rejected")
    finally:
        import ephemeral_state
        ephemeral_state.consume(f"google:login-state:{state}")


def test_httponly_cookie_auth_and_csrf(monkeypatch):
    import uuid
    from fastapi.testclient import TestClient

    email = f"cookie-{uuid.uuid4().hex[:10]}@misol.uz"
    password = "cookie-test-password"
    _register_test_account(email, password=password)
    monkeypatch.setattr(auth, "AUTH_COOKIE_MODE", True)
    monkeypatch.setattr(auth, "AUTH_COOKIE_SECURE", False)
    cookie_client = TestClient(app)

    login_response = cookie_client.post(
        "/auth/login", data={"username": email, "password": password}
    )
    assert login_response.status_code == 200
    assert login_response.json()["access_token"] == ""
    session_cookie = login_response.cookies.get(auth.AUTH_COOKIE_NAME)
    csrf_cookie = login_response.cookies.get(auth.CSRF_COOKIE_NAME)
    assert session_cookie and csrf_cookie
    assert "httponly" in login_response.headers.get("set-cookie", "").lower()

    # Cookie rejimi yoqilganda eski Bearer/localStorage JWT qabul qilinmasin.
    bearer_only_client = TestClient(app)
    bearer_only = bearer_only_client.get(
        "/auth/me", headers={"Authorization": f"Bearer {session_cookie}"}
    )
    assert bearer_only.status_code == 401

    me_response = cookie_client.get("/auth/me")
    assert me_response.status_code == 200
    assert me_response.json()["email"] == email

    denied = cookie_client.patch("/auth/me", json={"ism": "CSRF test"})
    assert denied.status_code == 403
    accepted = cookie_client.patch(
        "/auth/me", json={"ism": "Cookie user"}, headers={"X-CSRF-Token": csrf_cookie}
    )
    assert accepted.status_code == 200

    logout_response = cookie_client.post(
        "/auth/logout", headers={"X-CSRF-Token": csrf_cookie}
    )
    assert logout_response.status_code == 200
    assert cookie_client.get("/auth/me").status_code == 401

def test_auth_session_revoked_on_logout():
    import uuid

    email = f"revoke-{uuid.uuid4().hex[:10]}@misol.uz"
    headers = _register_test_account(email)
    listed = client.get("/auth/sessions", headers=headers)
    assert listed.status_code == 200, listed.text
    sessions = listed.json()["sessions"]
    assert len(sessions) == 1
    assert sessions[0]["current"] is True

    logout = client.post("/auth/logout", headers=headers)
    assert logout.status_code == 200
    assert logout.json()["revoked"] is True
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.get("/auth/sessions", headers=headers).status_code == 401


def test_logout_all_revokes_every_user_session():
    import uuid

    email = f"revokeall-{uuid.uuid4().hex[:10]}@misol.uz"
    first_headers = _register_test_account(email)
    second_login = client.post(
        "/auth/login", data={"username": email, "password": "pytest-parol-1234"}
    )
    assert second_login.status_code == 200
    second_headers = {"Authorization": f"Bearer {second_login.json()['access_token']}"}

    before = client.get("/auth/sessions", headers=first_headers)
    assert before.status_code == 200
    assert len(before.json()["sessions"]) == 2

    result = client.post("/auth/logout-all", headers=first_headers)
    assert result.status_code == 200
    assert result.json()["revoked_sessions"] == 2
    assert client.get("/auth/me", headers=first_headers).status_code == 401
    assert client.get("/auth/me", headers=second_headers).status_code == 401


def test_user_cannot_revoke_another_users_session():
    import uuid

    owner_headers = _register_test_account(f"owner-{uuid.uuid4().hex[:10]}@misol.uz")
    other_headers = _register_test_account(f"other-{uuid.uuid4().hex[:10]}@misol.uz")
    owner_sessions = client.get("/auth/sessions", headers=owner_headers).json()["sessions"]
    session_id = owner_sessions[0]["id"]

    attempt = client.delete(f"/auth/sessions/{session_id}", headers=other_headers)
    assert attempt.status_code == 404
    assert client.get("/auth/me", headers=owner_headers).status_code == 200

def test_user_can_revoke_one_of_their_other_sessions():
    import uuid

    email = f"revoke-one-{uuid.uuid4().hex[:10]}@misol.uz"
    current_headers = _register_test_account(email)
    second_login = client.post(
        "/auth/login", data={"username": email, "password": "pytest-parol-1234"}
    )
    assert second_login.status_code == 200
    second_headers = {"Authorization": f"Bearer {second_login.json()['access_token']}"}

    sessions = client.get("/auth/sessions", headers=current_headers).json()["sessions"]
    other = next(item for item in sessions if not item["current"])
    revoked = client.delete(f"/auth/sessions/{other['id']}", headers=current_headers)
    assert revoked.status_code == 200
    assert client.get("/auth/me", headers=second_headers).status_code == 401
    assert client.get("/auth/me", headers=current_headers).status_code == 200

def test_cors_origin_validation_fails_closed_for_authenticated_apps():
    import pytest

    assert main.parse_allowed_origins(
        "https://app.apeiron.uz, https://admin.apeiron.uz/", auth_enabled=True
    ) == [
        "https://app.apeiron.uz",
        "https://admin.apeiron.uz",
    ]
    assert main.parse_allowed_origins("*", auth_enabled=False) == ["*"]
    with pytest.raises(RuntimeError):
        main.parse_allowed_origins("*", auth_enabled=True)
    with pytest.raises(RuntimeError):
        main.parse_allowed_origins("https://app.apeiron.uz/dashboard", auth_enabled=True)
    with pytest.raises(RuntimeError):
        main.parse_allowed_origins("", auth_enabled=False)

def test_cors_preflight_rejects_unconfigured_origin():
    headers = {
        "Origin": "http://localhost:8000",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type,x-csrf-token",
    }
    allowed = client.options("/auth/me", headers=headers)
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:8000"

    headers["Origin"] = "https://attacker.invalid"
    denied = client.options("/auth/me", headers=headers)
    assert denied.status_code == 400

def test_redis_rate_limiter_uses_atomic_sliding_window(monkeypatch):
    import pytest
    import rate_limiter

    class FakeRedis:
        def __init__(self):
            self.eval_result = [1, 4]
            self.eval_args = None
        def eval(self, *args):
            self.eval_args = args
            return self.eval_result
        def zremrangebyscore(self, *args):
            self.trim_args = args
        def zcard(self, *args):
            return 3

    fake = FakeRedis()
    monkeypatch.setattr(rate_limiter, "REDIS_URL", "redis://fake")
    monkeypatch.setattr(rate_limiter, "_redis_client", fake)
    rate_limiter.check_rate_limit("203.0.113.10")
    assert fake.eval_args[0] == rate_limiter.SLIDING_WINDOW_SCRIPT
    assert fake.eval_args[1] == 1
    assert fake.eval_args[2].startswith("apeiron:rate-limit:chat:")

    fake.eval_result = [0, 20]
    with pytest.raises(rate_limiter.RateLimitExceeded):
        rate_limiter.check_rate_limit("203.0.113.10")

    status = rate_limiter.get_status(
        "203.0.113.10"
    )
    assert status["remaining"] == rate_limiter.MAX_REQUESTS - 3


def test_redis_rate_limiter_fails_closed_when_backend_is_down(monkeypatch):
    import pytest
    import rate_limiter

    class BrokenRedis:
        def eval(self, *args):
            raise OSError("connection refused")

    monkeypatch.setattr(rate_limiter, "REDIS_URL", "redis://fake")
    monkeypatch.setattr(rate_limiter, "_redis_client", BrokenRedis())
    with pytest.raises(rate_limiter.RateLimitBackendUnavailable):
        rate_limiter.check_auth_rate_limit("203.0.113.11")

def test_auth_endpoints_fail_closed_when_rate_limit_backend_is_unavailable(monkeypatch):
    def backend_down(_client_key):
        raise auth.RateLimitBackendUnavailable("redis unavailable")

    monkeypatch.setattr(auth, "check_auth_rate_limit", backend_down)
    response = client.post("/auth/register/start", json={
        "ism": "Rate Limit",
        "email": "rate-limit-backend@misol.uz",
        "password": "yetarli-parol-123",
        "accepted_terms": True,
    })
    assert response.status_code == 503

def test_forgot_password_email_failure_removes_persisted_token(monkeypatch):
    import uuid

    email = f"reset-mail-fail-{uuid.uuid4().hex[:10]}@misol.uz"
    _register_test_account(email)

    def fail_email(*_args, **_kwargs):
        raise auth.HTTPException(status_code=500, detail="smtp unavailable")

    monkeypatch.setattr(auth, "_send_email", fail_email)
    response = client.post("/auth/forgot-password", json={"email": email})
    assert response.status_code == 500
    with auth.SessionLocal() as db:
        user = db.query(auth.User).filter(auth.User.email == email).first()
        assert user is not None
        assert db.query(auth.PasswordResetToken).filter(
            auth.PasswordResetToken.user_id == user.id
        ).count() == 0




def test_ephemeral_state_is_one_time_and_expires(monkeypatch):
    import ephemeral_state

    monkeypatch.setattr(ephemeral_state, "REDIS_URL", "")
    monkeypatch.setattr(ephemeral_state, "_memory", {})
    ephemeral_state.put("test:one-time", "secret-value", 30)
    assert ephemeral_state.get("test:one-time") == "secret-value"
    assert ephemeral_state.consume("test:one-time") == "secret-value"
    assert ephemeral_state.consume("test:one-time") is None

    ephemeral_state.put("test:expired", "old-value", 1)
    monkeypatch.setattr(ephemeral_state.time, "monotonic", lambda: 10**9)
    assert ephemeral_state.consume("test:expired") is None


def test_ephemeral_state_uses_atomic_redis_consume_and_fails_closed(monkeypatch):
    import pytest
    import ephemeral_state

    class FakeRedis:
        def __init__(self):
            self.values = {}
            self.eval_calls = []
        def set(self, key, value, ex):
            self.values[key] = value
        def get(self, key):
            return self.values.get(key)
        def eval(self, script, key_count, key):
            self.eval_calls.append((script, key_count, key))
            return self.values.pop(key, None)

    fake = FakeRedis()
    monkeypatch.setattr(ephemeral_state, "REDIS_URL", "redis://fake")
    monkeypatch.setattr(ephemeral_state, "_redis_client", fake)
    ephemeral_state.put("test:redis", "value", 60)
    assert ephemeral_state.consume("test:redis") == "value"
    assert ephemeral_state.consume("test:redis") is None
    assert "GET" in fake.eval_calls[0][0] and "DEL" in fake.eval_calls[0][0]

    class BrokenRedis:
        def set(self, *args, **kwargs):
            raise OSError("connection refused")

    monkeypatch.setattr(ephemeral_state, "_redis_client", BrokenRedis())
    with pytest.raises(ephemeral_state.StateStoreUnavailable):
        ephemeral_state.put("test:fail-closed", "value", 60)



def test_python_execution_stays_disabled_with_legacy_confirmation_flag(monkeypatch):
    """Eski qo'lda tasdiqlash bayrog'i sandbox yaratmaydi va kodni yoqmaydi."""
    import asyncio
    import tools

    monkeypatch.setenv("CODE_EXECUTION_SANDBOX_CONFIRMED", "true")
    assert tools.CODE_EXECUTION_AVAILABLE is False

    result = asyncio.run(
        tools.dispatch_tool_call(
            "run_python_code",
            {"code": "raise RuntimeError('must never execute')"},
            session_id="legacy-flag-test",
        )
    )
    assert result["exit_code"] == -1
    assert result["stdout"] == ""
    assert "sandbox" in result["stderr"].lower()
