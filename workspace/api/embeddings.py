"""Authenticated, tenant-scoped embeddings API for provider connections."""
from __future__ import annotations

import math
from typing import Generator, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from auth import get_current_user
from database import ProviderConnection, SessionLocal, User
from workspace.api.vector_spaces import register_vector_space
from workspace.adapters.base import EmbeddingRequest, ProviderAdapterError
from workspace.adapters.factory import get_provider_adapter
from workspace.credentials.encryption import CredentialEncryptionError, decrypt_api_key
from workspace.credentials.endpoint import ProviderEndpointError, validate_public_https_base_url
from workspace.providers import get_provider
from workspace.routing.fallback import FallbackCandidate
from workspace.routing.usage import get_usage_store


router = APIRouter(prefix="/api/workspace/connections", tags=["workspace-embeddings"])


class EmbeddingsCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=160)
    input: str | list[str]
    dimensions: int | None = Field(default=None, ge=1, le=8192)
    input_type: Literal["query", "passage"] | None = None
    task_type: Literal[
        "RETRIEVAL_QUERY", "RETRIEVAL_DOCUMENT", "SEMANTIC_SIMILARITY",
        "CLASSIFICATION", "CLUSTERING", "QUESTION_ANSWERING",
        "FACT_VERIFICATION", "CODE_RETRIEVAL_QUERY",
    ] | None = None

    @model_validator(mode="after")
    def validate_embedding_hints(self) -> "EmbeddingsCreate":
        if self.input_type is not None and self.task_type is not None:
            raise ValueError("input_type and task_type cannot be used together")
        return self

    @field_validator("input")
    @classmethod
    def validate_input(cls, value: str | list[str]) -> str | list[str]:
        items = [value] if isinstance(value, str) else value
        if not items or len(items) > 64:
            raise ValueError("input must contain between 1 and 64 text items")
        if any(not isinstance(item, str) or not item.strip() or len(item) > 100_000 for item in items):
            raise ValueError("each input must be non-empty text of at most 100000 characters")
        return value


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/{connection_id}/embeddings")
async def create_embeddings(
    connection_id: str,
    payload: EmbeddingsCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    connection = (
        db.query(ProviderConnection)
        .filter(
            ProviderConnection.id == connection_id,
            ProviderConnection.user_id == current_user.id,
        )
        .first()
    )
    if connection is None:
        raise HTTPException(status_code=404, detail="Provider connection not found")

    try:
        api_key = decrypt_api_key(connection.encrypted_api_key)
    except CredentialEncryptionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None

    provider = get_provider(connection.provider_id)
    base_url = connection.base_url
    if provider.accepts_custom_base_url:
        try:
            base_url = validate_public_https_base_url(base_url or "")
        except ProviderEndpointError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    if payload.input_type is not None and provider.api_style != "openai":
        raise HTTPException(
            status_code=422,
            detail="input_type is supported only by OpenAI-compatible embeddings providers",
        )

    if payload.task_type is not None and connection.provider_id != "google":
        raise HTTPException(
            status_code=422,
            detail="task_type is currently supported only by Google Gemini embeddings",
        )

    adapter = get_provider_adapter(connection.provider_id)
    embed = getattr(adapter, "embed", None)
    if embed is None:
        raise HTTPException(status_code=422, detail="Embeddings are not supported by this provider adapter")

    inputs = [payload.input] if isinstance(payload.input, str) else payload.input
    model = payload.model.strip()
    try:
        result = await embed(
            EmbeddingRequest(
                model=model, inputs=inputs, dimensions=payload.dimensions,
                task_type=payload.task_type,
                input_type=payload.input_type,
            ),
            api_key=api_key,
            base_url=base_url,
        )
    except ProviderAdapterError as exc:
        headers = None
        if exc.retry_after_seconds is not None:
            headers = {"Retry-After": str(max(1, math.ceil(exc.retry_after_seconds)))}
        raise HTTPException(
            status_code=502,
            detail={
                "message": str(exc),
                "provider": exc.provider,
                "status_code": exc.status_code,
                "retryable": exc.retryable,
            },
            headers=headers,
        ) from None

    # Record vector-space metadata only; input text and vector values are never persisted.
    vector_space = None
    vector_space_warning = None
    try:
        vector_space = register_vector_space(
            db=db,
            user_id=current_user.id,
            connection_id=connection.id,
            provider_id=connection.provider_id,
            model_id=result.model,
            dimensions=len(result.embeddings[0]),
            task_type=payload.task_type,
            input_type=payload.input_type,
        )
    except Exception:
        # Do not turn a successful, billable provider response into an API failure.
        vector_space_warning = "Embedding succeeded, but vector-space metadata could not be saved."

    # Best-effort daily accounting; prompt text and vectors are never persisted.
    try:
        await get_usage_store().record(
            current_user.id, FallbackCandidate(connection.id, model), result.usage
        )
    except Exception:
        pass

    return {
        "object": "list",
        "data": [
            {"object": "embedding", "index": index, "embedding": vector}
            for index, vector in enumerate(result.embeddings)
        ],
        "model": result.model,
        "vector_space": vector_space,
        "vector_space_warning": vector_space_warning,
        "usage": {
            "prompt_tokens": result.usage.input_tokens if result.usage else None,
            "total_tokens": result.usage.total_tokens if result.usage else None,
        },
    }
