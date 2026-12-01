import httpx
import pytest

from mcode.core.retry import AutoRetryPolicy
from my_agent_llm import ProviderError


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retries_transient_status_codes(status):
    assert AutoRetryPolicy().is_retryable(ProviderError("generic error", status_code=status))


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_permanent_status_codes_override_transient_text(status):
    assert not AutoRetryPolicy().is_retryable(ProviderError("timeout", status_code=status, transient=True))


def test_structured_transport_and_quota_errors():
    policy = AutoRetryPolicy()
    assert policy.is_retryable(ProviderError.from_exception(httpx.ReadTimeout("read")))
    assert not policy.is_retryable(ProviderError("insufficient_quota", status_code=429))
    assert not policy.is_retryable(ProviderError("bad SDK config", permanent=True))


def test_backoff_jitter_and_retry_count(monkeypatch):
    monkeypatch.setattr("mcode.core.retry.random.uniform", lambda lower, upper: upper)
    policy = AutoRetryPolicy()
    error = ProviderError("connection interrupted", transient=True)
    assert [policy.delay_ms(attempt, error) for attempt in range(1, 5)] == [2400, 4800, 9600, None]
    assert AutoRetryPolicy(base_delay_ms=28000).delay_ms(1, error) == 30000


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Retry-After-Ms": "250", "Retry-After": "1"}, 250),
        ({"Retry-After-Ms": "-50", "Retry-After": "1"}, 1000),
        ({"Retry-After": "0"}, 0),
        ({"Retry-After": "NaN"}, 2000),
        ({"Retry-After": "31"}, None),
    ],
)
def test_retry_after_is_a_minimum_without_early_clamping(headers, expected):
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(429, request=request, headers=headers)
    with pytest.raises(httpx.HTTPStatusError) as failure:
        response.raise_for_status()
    error = ProviderError.from_exception(failure.value)
    assert AutoRetryPolicy(jitter=0).delay_ms(1, error) == expected
