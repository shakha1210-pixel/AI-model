from datetime import datetime, timezone
import json

import httpx
import pytest

from workspace.adapters.base import GenerationRequest, ModelMessage, ProviderAdapterError
from workspace.adapters.openai_compatible import OpenAICompatibleAdapter
from workspace.routing.retry import (
    MAX_RETRY_AFTER_SECONDS,
    parse_retry_after_header,
    parse_stated_retry_after,
    retry_delay_from_response,
)


def test_retry_after_delta_seconds_and_fractional_values():
    assert parse_retry_after_header("2") == 2
    assert parse_retry_after_header("1.5") == 1.5


def test_retry_after_http_date():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert parse_retry_after_header("Thu, 01 Jan 2026 00:00:10 GMT", now=now) == 10


def test_retry_after_is_clamped_and_invalid_values_are_ignored():
    assert parse_retry_after_header("999999999") == MAX_RETRY_AFTER_SECONDS
    assert parse_retry_after_header("-4") is None
    assert parse_retry_after_header("not-a-date") is None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"error": {"details": [{"retryDelay": "17s"}]}}, 17),
        ({"retry_after_seconds": 2.5}, 2.5),
        ("Please try again in 1m26s", 86),
        ("retry after 0.25 seconds", 0.25),
    ],
)
def test_stated_retry_hints(body, expected):
    assert parse_stated_retry_after(body) == expected


def test_header_takes_precedence_over_body_hint():
    assert retry_delay_from_response("3", {"retry_after": 20}) == 3


def test_unrelated_numbers_are_not_mistaken_for_retry_hints():
    assert parse_stated_retry_after("Your account has 20 credits") is None


@pytest.mark.asyncio
async def test_openai_adapter_exposes_bounded_retry_hint_without_error_body_or_secret():
    secret = "do-not-leak-this-api-key"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "4"},
            json={"error": {"message": secret, "retry_after": 30}},
        )

    adapter = OpenAICompatibleAdapter(transport=httpx.MockTransport(handler))
    request = GenerationRequest(
        model="gpt-test",
        messages=[ModelMessage(role="user", content="Hello")],
    )
    with pytest.raises(ProviderAdapterError) as raised:
        await adapter.generate(request, api_key=secret)

    assert raised.value.retryable is True
    assert raised.value.status_code == 429
    assert raised.value.retry_after_seconds == 4
    assert secret not in str(raised.value)
    assert secret not in repr(raised.value)



@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (400, False),
        (401, False),
        (402, True),
        (403, False),
        (404, True),
        (405, True),
        (408, True),
        (409, True),
        (410, True),
        (413, True),
        (422, True),
        (425, True),
        (429, True),
        (500, True),
        (503, True),
        (None, False),
    ],
)
def test_fallback_error_classification_matches_safe_provider_route_policy(status_code, expected):
    from workspace.routing.retry import is_fallback_eligible_status

    assert is_fallback_eligible_status(status_code) is expected
