"""Tenant-scoped registry of embedding vector-space metadata.

Only compatibility metadata is stored. User input and vector values are never
persisted by this registry.
"""
from __future__ import annotations

import datetime
from typing import Generator

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from auth import get_current_user
from database import SessionLocal, User, VectorSpace


router = APIRouter(prefix="/api/workspace/vector-spaces", tags=["workspace-vector-spaces"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _public_space(space: VectorSpace) -> dict:
    return {
        "id": space.id,
        "provider_connection_id": space.provider_connection_id,
        "provider_id": space.provider_id,
        "model_id": space.model_id,
        "dimensions": space.dimensions,
        "task_type": None if space.task_type == "DEFAULT" else space.task_type,
        "input_type": None if space.input_type == "DEFAULT" else space.input_type,
        "created_at": space.created_at.isoformat() if space.created_at else None,
        "updated_at": space.updated_at.isoformat() if space.updated_at else None,
    }


def register_vector_space(
    *,
    db: Session,
    user_id: str,
    connection_id: str,
    provider_id: str,
    model_id: str,
    dimensions: int,
    task_type: str | None,
    input_type: str | None,
) -> dict:
    """Idempotently register the actual vector shape returned by a provider."""
    normalized_task = task_type or "DEFAULT"
    normalized_input = input_type or "DEFAULT"
    space = (
        db.query(VectorSpace)
        .filter(
            VectorSpace.user_id == user_id,
            VectorSpace.provider_connection_id == connection_id,
            VectorSpace.model_id == model_id,
            VectorSpace.dimensions == dimensions,
            VectorSpace.task_type == normalized_task,
            VectorSpace.input_type == normalized_input,
        )
        .first()
    )
    now = datetime.datetime.utcnow()
    if space is None:
        space = VectorSpace(
            user_id=user_id,
            provider_connection_id=connection_id,
            provider_id=provider_id,
            model_id=model_id,
            dimensions=dimensions,
            task_type=normalized_task,
            input_type=normalized_input,
            created_at=now,
            updated_at=now,
        )
        db.add(space)
    else:
        space.provider_id = provider_id
        space.updated_at = now
    db.commit()
    db.refresh(space)
    return _public_space(space)


@router.get("")
def list_vector_spaces(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    rows = (
        db.query(VectorSpace)
        .filter(VectorSpace.user_id == current_user.id)
        .order_by(VectorSpace.updated_at.desc())
        .all()
    )
    return {"vector_spaces": [_public_space(row) for row in rows]}


@router.delete("/{space_id}")
def delete_vector_space(
    space_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    space = (
        db.query(VectorSpace)
        .filter(VectorSpace.id == space_id, VectorSpace.user_id == current_user.id)
        .first()
    )
    if space is None:
        raise HTTPException(status_code=404, detail="Vector space not found")
    db.delete(space)
    db.commit()
    return {"status": "deleted"}
