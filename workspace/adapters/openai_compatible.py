"""OpenAI Chat Completions adapter shared by compatible providers.

Credentials are supplied per request and are never retained on this adapter.
Custom endpoint network policy (including SSRF protection) must be enforced by
the API Manager before a base URL reaches this module.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import httpx

from workspace.adapters.base import (
    EmbeddingRequest,
    EmbeddingResult,
    GenerationRequest,
    GenerationResult,
    ProviderAdapterError,
    RateLimitInfo,
    StreamEvent,
    Usage,
)
from workspace.providers import get_provider
from workspace.routing.retry import is_fallback_eligible_status, retry_delay_from_response


def _safe_error_body(response: httpx.Response) -> Any:
    """Read only structured error metadata; never expose or retain the body."""
    try:
        return response.json()
    except (ValueError, UnicodeDecodeError):
        return None


class OpenAICompatibleAdapter:
    """Adapter for OpenAI Chat Completions-compatible HTTP APIs."""

    def __init__(
        self,
        provider_id: str = "openai",
        *,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        provider = get_provider(provider_id)
        if provider.api_style != "openai":
            raise ValueError(
                f"Provider {provider_id!r} does not use the OpenAI API style"
            )
        self.provider_id = provider.id
        self.default_base_url = provider.default_base_url
        self.timeout = timeout
        # Transport injection supports deterministic tests; it carries no user
        # credential and can be omitted in production.
        self._transport = transport

    def _endpoint(self, base_url: str | None) -> str:
        root = (base_url or self.default_base_url or "").strip()
        if not root:
            raise ProviderAdapterError(
                "A base URL is required for this provider",
                provider=self.provider_id,
            )

        parsed = urlsplit(root)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ProviderAdapterError(
                "The provider base URL is invalid",
                provider=self.provider_id,
            )
        return root.rstrip("/") + "/chat/completions"

    def _headers(self, api_key: str) -> dict[str, str]:
        if not api_key or not api_key.strip():
            raise ProviderAdapterError(
                "An API key is required",
                provider=self.provider_id,
            )
        return {
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _payload(self, request: GenerationRequest, *, stream: bool) -> dict[str, Any]:
        messages: list[dict[str, str]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.extend(
            {"role": message.role, "content": message.content}
            for message in request.messages
        )

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "stream": stream,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stop:
            payload["stop"] = request.stop
        return payload

    def _raise_for_status(self, response: httpx.Response) -> None:
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise ProviderAdapterError(
                f"Provider request failed (HTTP {status})",
                provider=self.provider_id,
                status_code=status,
                retryable=status in {408, 409, 425} or status == 429 or status >= 500,
                retry_after_seconds=retry_delay_from_response(
                    exc.response.headers.get("retry-after"),
                    _safe_error_body(exc.response),
                ),
            ) from None

    @staticmethod
    def _reset_seconds(value: str | None) -> float | None:
        """Parse common provider duration headers without guessing missing values."""
        if value is None:
            return None
        raw = value.strip().lower()
        try:
            numeric = float(raw)
            return numeric if numeric >= 0 else None
        except ValueError:
            pass
        matches = list(re.finditer(r"(\d+(?:\.\d+)?)(ms|s|m|h)", raw))
        if not matches or "".join(match.group(0) for match in matches) != raw:
            return None
        factors = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
        return sum(float(match.group(1)) * factors[match.group(2)] for match in matches)

    @classmethod
    def _rate_limit(cls, headers: httpx.Headers) -> RateLimitInfo | None:
        def integer(name: str) -> int | None:
            value = headers.get(name)
            try:
                parsed = int(value) if value is not None else None
                return parsed if parsed is not None and parsed >= 0 else None
            except (TypeError, ValueError):
                return None

        info = RateLimitInfo(
            requests_remaining=integer("x-ratelimit-remaining-requests"),
            tokens_remaining=integer("x-ratelimit-remaining-tokens"),
            requests_reset_seconds=cls._reset_seconds(headers.get("x-ratelimit-reset-requests")),
            tokens_reset_seconds=cls._reset_seconds(headers.get("x-ratelimit-reset-tokens")),
        )
        return info if any(value is not None for value in (
            info.requests_remaining, info.tokens_remaining,
            info.requests_reset_seconds, info.tokens_reset_seconds,
        )) else None

    @staticmethod
    def _usage(data: Any) -> Usage | None:
        if not isinstance(data, dict):
            return None
        prompt = data.get("prompt_tokens")
        completion = data.get("completion_tokens")
        total = data.get("total_tokens")
        if prompt is None and completion is None and total is None:
            return None
        return Usage(
            input_tokens=prompt if isinstance(prompt, int) else None,
            output_tokens=completion if isinstance(completion, int) else None,
            total_tokens=total if isinstance(total, int) else None,
        )

    @staticmethod
    def _text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                item.get("text", "")
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            ]
            return "".join(parts)
        return ""

    def _normalize_result(self, data: dict[str, Any], requested_model: str) -> GenerationResult:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderAdapterError(
                "Provider returned an empty completion",
                provider=self.provider_id,
            )
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        return GenerationResult(
            text=self._text(content),
            model=data.get("model") or requested_model,
            provider=self.provider_id,
            finish_reason=choice.get("finish_reason"),
            usage=self._usage(data.get("usage")),
        )

    async def generate(
        self,
        request: GenerationRequest,
        *,
        api_key: str,
        base_url: str | None = None,
    ) -> GenerationResult:
        """Send a non-streaming chat completion request."""
        url = self._endpoint(base_url)
        headers = self._headers(api_key)
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    url,
                    headers=headers,
                    json=self._payload(request, stream=False),
                )
            self._raise_for_status(response)
            try:
                data = response.json()
            except ValueError:
                raise ProviderAdapterError(
                    "Provider returned an invalid JSON response",
                    provider=self.provider_id,
                ) from None
            if not isinstance(data, dict):
                raise ProviderAdapterError(
                    "Provider returned an invalid completion",
                    provider=self.provider_id,
                )
            result = self._normalize_result(data, request.model)
            return GenerationResult(
                text=result.text, model=result.model, provider=result.provider,
                finish_reason=result.finish_reason, usage=result.usage,
                rate_limit=self._rate_limit(response.headers),
            )
        except ProviderAdapterError:
            raise
        except httpx.TimeoutException:
            raise ProviderAdapterError(
                "Provider request timed out",
                provider=self.provider_id,
                retryable=True,
            ) from None
        except httpx.RequestError:
            raise ProviderAdapterError(
                "Could not connect to the provider",
                provider=self.provider_id,
                retryable=True,
            ) from None


    def _embeddings_endpoint(self, base_url: str | None) -> str:
        root = (base_url or self.default_base_url or "").strip()
        parsed = urlsplit(root)
        if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
            raise ProviderAdapterError("The provider base URL is invalid", provider=self.provider_id)
        return root.rstrip("/") + "/embeddings"

    async def embed(self, request: EmbeddingRequest, *, api_key: str,
                    base_url: str | None = None) -> EmbeddingResult:
        """Create vectors through an OpenAI-compatible /embeddings endpoint."""
        if request.input_type is not None and request.input_type not in {"query", "passage"}:
            raise ProviderAdapterError(
                "Embedding input_type must be 'query' or 'passage'",
                provider=self.provider_id,
            )
        if request.task_type is not None:
            raise ProviderAdapterError(
                "Task types are not supported by this OpenAI-compatible embeddings adapter",
                provider=self.provider_id,
            )
        if not request.inputs or any(not isinstance(x, str) or not x.strip() for x in request.inputs):
            raise ProviderAdapterError("Embedding input must contain non-empty text", provider=self.provider_id)
        url = self._embeddings_endpoint(base_url)
        payload: dict[str, Any] = {
            "model": request.model, "input": request.inputs, "encoding_format": "float"
        }
        if request.dimensions is not None:
            payload["dimensions"] = request.dimensions
        if request.input_type is not None:
            payload["input_type"] = request.input_type
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                response = await client.post(url, headers=self._headers(api_key), json=payload)
            self._raise_for_status(response)
            try:
                data = response.json()
            except ValueError:
                raise ProviderAdapterError("Provider returned an invalid embeddings response", provider=self.provider_id) from None
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                raise ProviderAdapterError("Provider returned an invalid embeddings response", provider=self.provider_id)
            rows = data["data"]
            if len(rows) != len(request.inputs):
                raise ProviderAdapterError("Provider returned a different number of embeddings than requested", provider=self.provider_id)
            indexed: list[tuple[int, list[float]]] = []
            for fallback_index, row in enumerate(rows):
                if not isinstance(row, dict):
                    raise ProviderAdapterError("Provider returned a malformed embedding", provider=self.provider_id)
                index, vector = row.get("index", fallback_index), row.get("embedding")
                if (isinstance(index, bool) or not isinstance(index, int) or not isinstance(vector, list) or not vector
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector)):
                    raise ProviderAdapterError("Provider returned a malformed embedding", provider=self.provider_id)
                indexed.append((index, [float(v) for v in vector]))
            indexed.sort(key=lambda pair: pair[0])
            if [i for i, _ in indexed] != list(range(len(request.inputs))):
                raise ProviderAdapterError("Provider returned invalid embedding indexes", provider=self.provider_id)
            vectors = [v for _, v in indexed]
            width = len(vectors[0])
            if any(len(v) != width for v in vectors) or (request.dimensions is not None and width != request.dimensions):
                raise ProviderAdapterError("Provider returned inconsistent embedding dimensions", provider=self.provider_id)
            raw_usage = data.get("usage")
            usage = None
            if isinstance(raw_usage, dict):
                prompt = raw_usage.get("prompt_tokens")
                total = raw_usage.get("total_tokens")
                prompt = prompt if isinstance(prompt, int) and not isinstance(prompt, bool) else None
                total = total if isinstance(total, int) and not isinstance(total, bool) else None
                if prompt is not None or total is not None:
                    usage = Usage(input_tokens=prompt, total_tokens=total)
            model = data.get("model")
            return EmbeddingResult(
                model=model if isinstance(model, str) else request.model,
                provider=self.provider_id, embeddings=vectors, usage=usage,
            )
        except ProviderAdapterError:
            raise
        except httpx.TimeoutException:
            raise ProviderAdapterError("Provider embeddings request timed out", provider=self.provider_id, retryable=True) from None
        except httpx.RequestError:
            raise ProviderAdapterError("Could not connect to the provider embeddings endpoint", provider=self.provider_id, retryable=True) from None

    async def stream(
        self,
        request: GenerationRequest,
        *,
        api_key: str,
        base_url: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Stream Server-Sent Events and normalize text/finish/usage events."""
        url = self._endpoint(base_url)
        headers = self._headers(api_key)
        headers["Accept"] = "text/event-stream"
        final_sent = False

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, transport=self._transport
            ) as client:
                async with client.stream(
                    "POST",
                    url,
                    headers=headers,
                    json=self._payload(request, stream=True),
                ) as response:
                    self._raise_for_status(response)
                    async for line in response.aiter_lines():
                        if not line or line.startswith(":") or not line.startswith("data:"):
                            continue
                        raw_data = line[5:].strip()
                        if raw_data == "[DONE]":
                            yield StreamEvent(is_final=True)
                            final_sent = True
                            break
                        try:
                            data = json.loads(raw_data)
                        except json.JSONDecodeError:
                            raise ProviderAdapterError(
                                "Provider returned an invalid streaming event",
                                provider=self.provider_id,
                            ) from None
                        if not isinstance(data, dict):
                            continue

                        choices = data.get("choices") or []
                        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
                        delta = choice.get("delta") or {}
                        content = self._text(delta.get("content")) if isinstance(delta, dict) else ""
                        finish_reason = choice.get("finish_reason")
                        usage = self._usage(data.get("usage"))
                        if content or finish_reason is not None or usage is not None:
                            is_final = finish_reason is not None
                            yield StreamEvent(
                                text_delta=content,
                                finish_reason=finish_reason,
                                usage=usage,
                                is_final=is_final,
                            )
                            final_sent = final_sent or is_final

            if not final_sent:
                yield StreamEvent(is_final=True)
        except ProviderAdapterError:
            raise
        except httpx.TimeoutException:
            raise ProviderAdapterError(
                "Provider stream timed out",
                provider=self.provider_id,
                retryable=True,
            ) from None
        except httpx.RequestError:
            raise ProviderAdapterError(
                "Provider stream connection failed",
                provider=self.provider_id,
                retryable=True,
            ) from None
