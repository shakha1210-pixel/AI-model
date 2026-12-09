"""
database.py — Suhbat tarixini doimiy saqlash (SQLite yoki PostgreSQL)

Standart holatda main.py xotirada (RAM) ishlaydi. Bu modulni yoqish uchun
main.py yoki .env faylida ENABLE_DATABASE=true qiling.

Jadvallar: users, sessions, messages (loyiha hujjatida ko'rsatilganidek).
"""

import datetime
import os
import uuid

from sqlalchemy import JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, relationship, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./app.db")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    ism = Column(String, nullable=True)
    email = Column(String, unique=True, nullable=False)
    # Google orqali ro'yxatdan o'tgan foydalanuvchida parol bo'lmaydi, shuning
    # uchun bu maydon endi ixtiyoriy (nullable=True).
    parol_hash = Column(String, nullable=True)
    google_id = Column(String, unique=True, nullable=True)
    yaratilgan_vaqt = Column(DateTime, default=datetime.datetime.utcnow)
    # Foydalanish shartlariga qachon rozilik berilgani (safety/consent
    # protokoli) — NULL bo'lsa, hali rozilik berilmagan (frontend consent
    # oynasini ko'rsatadi).
    terms_accepted_at = Column(DateTime, nullable=True)
    # Eski akkauntlar migratsiyada grandfather qilinadi; yangi akkaunt faqat OTP dan so'ng yaratiladi.
    email_verified = Column(Boolean, nullable=False, default=True, server_default=text("true"))

    sessions = relationship("ChatSession", back_populates="user")
    provider_connections = relationship(
        "ProviderConnection", back_populates="user", cascade="all, delete-orphan"
    )
    agents = relationship("Agent", back_populates="user", cascade="all, delete-orphan")


class AuthSession(Base):
    """Bitta qurilma/brauzer uchun bekor qilinishi mumkin bo'lgan autentifikatsiya sessiyasi."""

    __tablename__ = "auth_sessions"

    id = Column(String, primary_key=True)  # JWT jti
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime, nullable=True, index=True)


class PasswordResetToken(Base):
    """Bir martalik parol tiklash tokeni; xom token hech qachon bazaga yozilmaydi."""

    __tablename__ = "password_reset_tokens"

    token_hash = Column(String(64), primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    used_at = Column(DateTime, nullable=True)


class PendingEmailVerification(Base):
    """Email OTP bilan tasdiqlanishi kutilayotgan ro'yxatdan o'tish."""

    __tablename__ = "pending_email_verifications"

    email = Column(String, primary_key=True)
    ism = Column(String, nullable=False)
    parol_hash = Column(String, nullable=False)
    otp_hash = Column(String, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    terms_accepted_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)


class ChatSession(Base):
    __tablename__ = "sessions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=True)
    boshlangan_vaqt = Column(DateTime, default=datetime.datetime.utcnow)

    user = relationship("User", back_populates="sessions")
    project = relationship("Project", back_populates="sessions")
    messages = relationship(
        "ChatMessage", back_populates="session", order_by="ChatMessage.vaqt"
    )


class PromptTemplate(Base):
    """A user's reusable prompt, stored independently from chat messages."""

    __tablename__ = "prompt_templates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(120), nullable=False)
    content = Column(Text, nullable=False)
    category = Column(String(60), nullable=False, default="Umumiy", server_default="Umumiy")
    is_favorite = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False)


class SessionPreference(Base):
    """Per-session title and organization metadata; separate table keeps old sessions intact."""

    __tablename__ = "session_preferences"

    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    title = Column(String(120), nullable=True)
    is_pinned = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    is_archived = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False)


class Project(Base):
    """Loyiha (project) — suhbatlarni va fayllarni guruhlaydigan papka.
    Har bir loyiha bitta foydalanuvchiga tegishli (ENABLE_AUTH+ENABLE_DATABASE
    talab qilinadi — main.py'dagi ENABLE_PROJECTS bayrog'iga qarang)."""

    __tablename__ = "projects"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id"), nullable=False)
    nomi = Column(String, nullable=False)
    yaratilgan_vaqt = Column(DateTime, default=datetime.datetime.utcnow)

    sessions = relationship("ChatSession", back_populates="project")
    files = relationship(
        "ProjectFile", back_populates="project", order_by="ProjectFile.yuklangan_vaqt",
        cascade="all, delete-orphan",
    )


class ProjectFile(Base):
    """Loyiha papkasiga yuklangan (yoki agent tomonidan yozilgan) fayl —
    xotira tejash uchun asl bayt emas, o'qiladigan MATN saqlanadi (xuddi
    /files/extract kabi)."""

    __tablename__ = "project_files"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    nomi = Column(String, nullable=False)
    matn = Column(Text, nullable=False)
    hajm_bayt = Column(Integer, nullable=False)
    yuklangan_vaqt = Column(DateTime, default=datetime.datetime.utcnow)

    project = relationship("Project", back_populates="files")


class ChatMessage(Base):
    __tablename__ = "messages"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    role = Column(String, nullable=False)  # "user" yoki "assistant"
    content = Column(Text, nullable=False)
    image_url = Column(String, nullable=True)  # Leonardo AI rasm javoblari uchun
    vaqt = Column(DateTime, default=datetime.datetime.utcnow)

    session = relationship("ChatSession", back_populates="messages")


class ProviderConnection(Base):
    """Per-user provider connection; API key ciphertext is never serialized."""

    __tablename__ = "provider_connections"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider_id = Column(String, nullable=False, index=True)
    display_name = Column(String, nullable=False)
    encrypted_api_key = Column(Text, nullable=False)
    base_url = Column(String, nullable=True)
    encryption_key_version = Column(String, nullable=False, default="v1")
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
        nullable=False,
    )
    user = relationship("User", back_populates="provider_connections")
    agents = relationship("Agent", back_populates="provider_connection")


class VectorSpace(Base):
    """Metadata identifying a compatible embedding vector space; vectors are not stored here."""

    __tablename__ = "vector_spaces"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "provider_connection_id", "model_id", "dimensions", "task_type", "input_type",
            name="uq_vector_space_identity",
        ),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider_connection_id = Column(
        String, ForeignKey("provider_connections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider_id = Column(String, nullable=False, index=True)
    model_id = Column(String(160), nullable=False)
    dimensions = Column(Integer, nullable=False)
    task_type = Column(String(40), nullable=False, default="DEFAULT", server_default="DEFAULT")
    input_type = Column(String(16), nullable=False, default="DEFAULT", server_default="DEFAULT")
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False
    )


class GoogleDocsCredential(Base):
    """Encrypted Google OAuth tokens bound to one Apeiron chat session."""

    __tablename__ = "google_docs_credentials"

    session_id = Column(String, primary_key=True)
    encrypted_access_token = Column(Text, nullable=False)
    encrypted_refresh_token = Column(Text, nullable=True)
    access_token_expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow, nullable=False
    )


class Agent(Base):
    """User-owned agent configuration bound to one of the user's connections."""

    __tablename__ = "workspace_agents"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider_connection_id = Column(
        String, ForeignKey("provider_connections.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    name = Column(String(80), nullable=False)
    description = Column(String(500), nullable=False, default="")
    system_prompt = Column(Text, nullable=False)
    model_id = Column(String(160), nullable=False)
    fallback_routes = Column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    temperature = Column(Float, nullable=False, default=0.7)
    max_tokens = Column(Integer, nullable=False, default=2048)
    permissions = Column(JSON, nullable=False, default=list)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow, nullable=False
    )
    user = relationship("User", back_populates="agents")
    provider_connection = relationship("ProviderConnection", back_populates="agents")


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _migrate_add_missing_columns()


def _migrate_add_missing_columns() -> None:
    """Yengil "migratsiya": create_all() faqat YO'Q jadvallarni yaratadi,
    ESKI (loyihalar funksiyasidan oldin yaratilgan) jadvallarga yangi
    ustun qo'shmaydi. Shu sabab sessions.project_id ustunini qo'lda
    qo'shamiz (agar hali yo'q bo'lsa) — aks holda avvalgi versiyada
    yaratilgan ma'lumotlar bazasi bilan server ishga tushganda BARCHA
    sessiyaga oid so'rovlar "no such column" xatosi bilan yiqilardi."""
    inspector = inspect(engine)
    table_names = inspector.get_table_names()

    if "sessions" in table_names:
        columns = {col["name"] for col in inspector.get_columns("sessions")}
        if "project_id" not in columns:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE sessions ADD COLUMN project_id VARCHAR"))

    if "users" in table_names:
        columns = {col["name"] for col in inspector.get_columns("users")}
        if "terms_accepted_at" not in columns:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN terms_accepted_at DATETIME"))
        if "email_verified" not in columns:
            with engine.begin() as conn:
                # Mavjud foydalanuvchilarni login'dan kutilmaganda chiqarib yubormaslik uchun grandfather qilamiz.
                conn.execute(text("ALTER TABLE users ADD COLUMN email_verified BOOLEAN NOT NULL DEFAULT TRUE"))


def get_or_create_session(
    session_id: str | None, user_id: str | None = None, project_id: str | None = None
) -> str:
    with SessionLocal() as db:
        if session_id:
            existing = db.get(ChatSession, session_id)
            if existing:
                return existing.id
        new_session = ChatSession(
            id=session_id or str(uuid.uuid4()), user_id=user_id, project_id=project_id
        )
        db.add(new_session)
        db.commit()
        return new_session.id


def count_sessions(user_id: str) -> int:
    """Foydalanuvchining jami sessiyalar soni — per-user xotira chegarasini
    (MAX_SESSIONS_PER_USER, main.py) tekshirish uchun ishlatiladi."""
    with SessionLocal() as db:
        return db.query(ChatSession).filter(ChatSession.user_id == user_id).count()


def get_session_project_id(session_id: str) -> str | None:
    with SessionLocal() as db:
        session = db.get(ChatSession, session_id)
        return session.project_id if session else None


def set_session_project(session_id: str, project_id: str | None) -> None:
    """Mavjud sessiyani loyiha papkasiga biriktiradi (yoki project_id=None
    bilan ajratadi)."""
    with SessionLocal() as db:
        session = db.get(ChatSession, session_id)
        if session:
            session.project_id = project_id
            db.commit()


def get_session_owner(session_id: str) -> str | None:
    """Sessiya kimga tegishli ekanini qaytaradi (egasi yo'q bo'lsa None —
    anonim/mehmon sessiyasi). main.py bu yordamida IDOR (boshqa
    foydalanuvchi sessiyasini o'qish/o'chirish) hujumlarining oldini oladi.
    """
    with SessionLocal() as db:
        session = db.get(ChatSession, session_id)
        return session.user_id if session else None


def save_message(session_id: str, role: str, content: str, image_url: str | None = None) -> None:
    with SessionLocal() as db:
        db.add(ChatMessage(session_id=session_id, role=role, content=content, image_url=image_url))
        db.commit()


def list_messages(session_id: str) -> list[dict]:
    with SessionLocal() as db:
        rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.vaqt)
            .all()
        )
        return [{"role": r.role, "content": r.content, "image_url": r.image_url} for r in rows]


def list_sessions(user_id: str | None = None, include_archived: bool = False) -> list[dict]:
    """Return sessions for one owner, enriched with saved title/pin/archive metadata."""
    with SessionLocal() as db:
        query = db.query(ChatSession)
        if user_id is not None:
            query = query.filter(ChatSession.user_id == user_id)
        sessions = query.order_by(ChatSession.boshlangan_vaqt.desc()).all()
        session_ids = [session.id for session in sessions]
        preferences = {
            pref.session_id: pref
            for pref in db.query(SessionPreference).filter(
                SessionPreference.session_id.in_(session_ids)
            ).all()
        } if session_ids else {}
        project_names = {p.id: p.nomi for p in db.query(Project).all()}
        result = []
        for session in sessions:
            pref = preferences.get(session.id)
            archived = bool(pref.is_archived) if pref else False
            if archived and not include_archived:
                continue
            first_user_msg = (
                db.query(ChatMessage)
                .filter(ChatMessage.session_id == session.id, ChatMessage.role == "user")
                .order_by(ChatMessage.vaqt)
                .first()
            )
            preview = first_user_msg.content[:60] if first_user_msg else "Bo'sh suhbat"
            result.append({
                "id": session.id,
                "preview": preview,
                "title": pref.title if pref else None,
                "is_pinned": bool(pref.is_pinned) if pref else False,
                "is_archived": archived,
                "project_id": session.project_id,
                "project_name": project_names.get(session.project_id) if session.project_id else None,
            })
        result.sort(key=lambda item: item["is_pinned"], reverse=True)
        return result


def create_prompt(user_id: str, title: str, content: str, category: str = "Umumiy") -> dict:
    with SessionLocal() as db:
        if db.query(PromptTemplate).filter(PromptTemplate.user_id == user_id).count() >= 100:
            raise ValueError("prompt_limit_reached")
        prompt = PromptTemplate(
            user_id=user_id, title=title, content=content, category=category or "Umumiy"
        )
        db.add(prompt)
        db.commit()
        db.refresh(prompt)
        return _prompt_dict(prompt)


def _prompt_dict(prompt: PromptTemplate) -> dict:
    return {
        "id": prompt.id,
        "title": prompt.title,
        "content": prompt.content,
        "category": prompt.category,
        "is_favorite": bool(prompt.is_favorite),
        "created_at": prompt.created_at.isoformat(),
        "updated_at": prompt.updated_at.isoformat(),
    }


def list_prompts(user_id: str) -> list[dict]:
    with SessionLocal() as db:
        prompts = (
            db.query(PromptTemplate)
            .filter(PromptTemplate.user_id == user_id)
            .order_by(PromptTemplate.is_favorite.desc(), PromptTemplate.updated_at.desc())
            .all()
        )
        return [_prompt_dict(prompt) for prompt in prompts]


def update_prompt(user_id: str, prompt_id: str, changes: dict) -> dict:
    allowed = {"title", "content", "category", "is_favorite"}
    if not changes or set(changes) - allowed:
        raise ValueError("invalid_prompt_update")
    with SessionLocal() as db:
        prompt = db.query(PromptTemplate).filter(
            PromptTemplate.id == prompt_id, PromptTemplate.user_id == user_id
        ).first()
        if prompt is None:
            raise LookupError("prompt_not_found")
        for key, value in changes.items():
            setattr(prompt, key, value)
        prompt.updated_at = datetime.datetime.utcnow()
        db.commit()
        db.refresh(prompt)
        return _prompt_dict(prompt)


def delete_prompt(user_id: str, prompt_id: str) -> bool:
    with SessionLocal() as db:
        deleted = db.query(PromptTemplate).filter(
            PromptTemplate.id == prompt_id, PromptTemplate.user_id == user_id
        ).delete()
        db.commit()
        return bool(deleted)


def update_session_preferences(session_id: str, user_id: str | None, changes: dict) -> dict:
    """Update only explicitly supplied session metadata after checking ownership."""
    allowed = {"title", "is_pinned", "is_archived"}
    if not changes or set(changes) - allowed:
        raise ValueError("invalid_session_update")
    with SessionLocal() as db:
        session = db.get(ChatSession, session_id)
        if session is None:
            raise LookupError("session_not_found")
        if session.user_id != user_id:
            raise PermissionError("session_access_denied")
        pref = db.get(SessionPreference, session_id)
        if pref is None:
            pref = SessionPreference(session_id=session_id, user_id=user_id)
            db.add(pref)
        for key, value in changes.items():
            setattr(pref, key, value)
        pref.updated_at = datetime.datetime.utcnow()
        db.commit()
        db.refresh(pref)
        return {
            "session_id": session_id,
            "title": pref.title,
            "is_pinned": bool(pref.is_pinned),
            "is_archived": bool(pref.is_archived),
        }


def delete_session(session_id: str) -> None:
    with SessionLocal() as db:
        db.query(SessionPreference).filter(SessionPreference.session_id == session_id).delete()
        db.query(ChatMessage).filter(ChatMessage.session_id == session_id).delete()
        db.query(ChatSession).filter(ChatSession.id == session_id).delete()
        db.commit()


# ---------------------------------------------------------------------------
# LOYIHALAR (PROJECTS)
# ---------------------------------------------------------------------------

def create_project(user_id: str, name: str) -> dict:
    with SessionLocal() as db:
        project = Project(user_id=user_id, nomi=name)
        db.add(project)
        db.commit()
        db.refresh(project)
        return {"id": project.id, "name": project.nomi}


def list_projects(user_id: str) -> list[dict]:
    with SessionLocal() as db:
        projects = (
            db.query(Project)
            .filter(Project.user_id == user_id)
            .order_by(Project.yaratilgan_vaqt.desc())
            .all()
        )
        return [{"id": p.id, "name": p.nomi} for p in projects]


def get_project_owner(project_id: str) -> str | None:
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        return project.user_id if project else None


def count_projects(user_id: str) -> int:
    with SessionLocal() as db:
        return db.query(Project).filter(Project.user_id == user_id).count()


def delete_project(project_id: str) -> None:
    """Loyihani va uning fayllarini o'chiradi. Loyihaga biriktirilgan
    sessiyalar O'CHIRILMAYDI — faqat loyihadan ajratiladi (suhbat tarixi
    saqlanib qoladi, shunchaki endi hech qanday papkaga tegishli emas)."""
    with SessionLocal() as db:
        db.query(ChatSession).filter(ChatSession.project_id == project_id).update(
            {"project_id": None}
        )
        db.query(ProjectFile).filter(ProjectFile.project_id == project_id).delete()
        db.query(Project).filter(Project.id == project_id).delete()
        db.commit()


def add_project_file(project_id: str, filename: str, content: str, size_bytes: int) -> dict:
    with SessionLocal() as db:
        file = ProjectFile(
            project_id=project_id, nomi=filename, matn=content, hajm_bayt=size_bytes
        )
        db.add(file)
        db.commit()
        db.refresh(file)
        return {"id": file.id, "filename": file.nomi, "size_bytes": file.hajm_bayt}


def upsert_project_file(project_id: str, filename: str, content: str) -> dict:
    """Agent tool'i (project_write_file) uchun: xuddi shu nomdagi fayl
    mavjud bo'lsa ustiga yozadi, aks holda yangi fayl yaratadi."""
    with SessionLocal() as db:
        existing = (
            db.query(ProjectFile)
            .filter(ProjectFile.project_id == project_id, ProjectFile.nomi == filename)
            .first()
        )
        size_bytes = len(content.encode("utf-8"))
        if existing:
            existing.matn = content
            existing.hajm_bayt = size_bytes
            db.commit()
            return {"id": existing.id, "filename": existing.nomi, "size_bytes": existing.hajm_bayt}
        file = ProjectFile(project_id=project_id, nomi=filename, matn=content, hajm_bayt=size_bytes)
        db.add(file)
        db.commit()
        db.refresh(file)
        return {"id": file.id, "filename": file.nomi, "size_bytes": file.hajm_bayt}


def list_project_files(project_id: str) -> list[dict]:
    with SessionLocal() as db:
        files = (
            db.query(ProjectFile)
            .filter(ProjectFile.project_id == project_id)
            .order_by(ProjectFile.yuklangan_vaqt)
            .all()
        )
        return [
            {"id": f.id, "filename": f.nomi, "content": f.matn, "size_bytes": f.hajm_bayt}
            for f in files
        ]


def count_project_files(project_id: str) -> int:
    with SessionLocal() as db:
        return db.query(ProjectFile).filter(ProjectFile.project_id == project_id).count()


def get_project_file_owner_project(file_id: str) -> str | None:
    """Fayl qaysi loyihaga tegishli ekanini qaytaradi (o'chirishda huquq
    tekshiruvi uchun)."""
    with SessionLocal() as db:
        file = db.get(ProjectFile, file_id)
        return file.project_id if file else None


def delete_project_file(file_id: str) -> None:
    with SessionLocal() as db:
        db.query(ProjectFile).filter(ProjectFile.id == file_id).delete()
        db.commit()


if __name__ == "__main__":
    # Qo'lda ishga tushirish: python database.py — jadvallarni yaratadi.
    init_db()
    print(f"Ma'lumotlar bazasi tayyor: {DATABASE_URL}")
