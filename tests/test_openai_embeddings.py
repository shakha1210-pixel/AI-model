import json

import httpx
import pytest

from workspace.adapters.base import EmbeddingRequest, ProviderAdapterError
from workspace.adapters.openai_compatible import OpenAICompatibleAdapter


def _request():
    return EmbeddingRequest(model="text-embedding-test", inputs=["alpha", "beta"])


@pytest.mark.asyncio
async def test_embeddings_normalize_vectors_in_input_order_and_usage():
    captured = {}
    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = request.headers
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={
            "model": "text-embedding-test",
            "data": [
                {"index": 1, "embedding": [0.3, 0.4]},
                {"index": 0, "embedding": [0.1, 0.2]},
            ],
            "usage": {"prompt_tokens": 7, "total_tokens": 7},
        })
    adapter = OpenAICompatibleAdapter(transport=httpx.MockTransport(handler))
    result = await adapter.embed(_request(), api_key="embedding-test-key")
    assert captured["url"] == "https://api.openai.com/v1/embeddings"
    assert captured["headers"]["authorization"] == "Bearer embedding-test-key"
    assert captured["payload"] == {
        "model": "text-embedding-test", "input": ["alpha", "beta"], "encoding_format": "float"
    }
    assert result.embeddings == [[0.1, 0.2], [0.3, 0.4]]
    assert result.usage.input_tokens == 7
    assert result.usage.total_tokens == 7


@pytest.mark.asyncio
async def test_embeddings_forwards_requested_dimensions():
    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["dimensions"] == 3
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]})
    adapter = OpenAICompatibleAdapter(transport=httpx.MockTransport(handler))
    result = await adapter.embed(
        EmbeddingRequest(model="embed-small", inputs=["hello"], dimensions=3), api_key="test-key"
    )
    assert len(result.embeddings[0]) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [
    {"data": [{"index": 0, "embedding": [0.1]}, {"index": 0, "embedding": [0.2]}]},
    {"data": [{"index": 0, "embedding": [0.1]}, {"index": 1, "embedding": [0.2, 0.3]}]},
    {"data": [{"index": 0, "embedding": [float("nan")]}, {"index": 1, "embedding": [0.2]}]},
    {"data": [{"index": 0, "embedding": []}, {"index": 1, "embedding": [0.2]}]},
])
async def test_embeddings_reject_malformed_or_misaligned_vectors(data):
    adapter = OpenAICompatibleAdapter(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=json.dumps(data, allow_nan=True), headers={"content-type": "application/json"}))
    )
    with pytest.raises(ProviderAdapterError):
        await adapter.embed(_request(), api_key="test-key")


@pytest.mark.asyncio
async def test_embeddings_http_error_does_not_leak_api_key():
    secret = "do-not-leak-this-key"
    adapter = OpenAICompatibleAdapter(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(429, json={"error": {"message": secret}})
        )
    )
    with pytest.raises(ProviderAdapterError) as raised:
        await adapter.embed(_request(), api_key=secret)
    assert raised.value.status_code == 429
    assert secret not in str(raised.value)


@pytest.mark.asyncio
async def test_embeddings_rejects_empty_input_before_network_access():
    adapter = OpenAICompatibleAdapter(
        transport=httpx.MockTransport(lambda request: pytest.fail("network must not be called"))
    )
    with pytest.raises(ProviderAdapterError, match="non-empty text"):
        await adapter.embed(EmbeddingRequest(model="embed-test", inputs=[" "]), api_key="test-key")

@pytest.mark.asyncio
async def test_openai_compatible_embeddings_reject_gemini_task_type():
    adapter = OpenAICompatibleAdapter(
        transport=httpx.MockTransport(lambda request: pytest.fail("network must not be called"))
    )
    with pytest.raises(ProviderAdapterError, match="Task types are not supported"):
        await adapter.embed(
            EmbeddingRequest(
                model="embed-test", inputs=["hello"], task_type="RETRIEVAL_QUERY"
            ),
            api_key="test-key",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("input_type", ["query", "passage"])
async def test_openai_compatible_embeddings_forwards_asymmetric_input_type(input_type):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["input_type"] == input_type
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    adapter = OpenAICompatibleAdapter(transport=httpx.MockTransport(handler))
    result = await adapter.embed(
        EmbeddingRequest(model="asymmetric-embed", inputs=["text"], input_type=input_type),
        api_key="test-key",
    )
    assert result.embeddings == [[0.1, 0.2]]


@pytest.mark.asyncio
async def test_openai_compatible_embeddings_rejects_unknown_input_type():
    adapter = OpenAICompatibleAdapter(
        transport=httpx.MockTransport(lambda request: pytest.fail("network must not be called"))
    )
    with pytest.raises(ProviderAdapterError, match="input_type must be"):
        await adapter.embed(
            EmbeddingRequest(model="asymmetric-embed", inputs=["text"], input_type="classification"),
            api_key="test-key",
        )
