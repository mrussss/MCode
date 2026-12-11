import httpx
import pytest

from mcode.core.retry import AutoRetryPolicy
from my_agent_llm import ProviderError


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_retries_transient_status_codes(status):
    assert AutoRetryPolicy().is_retryable(ProviderError("generic error", status_code=status))


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_permanent_status_codes_override_transient_text(status):
    assert not AutoRetryPolicy().is_retryable(ProviderError("timeout", status_code=status, transient=True))


def test_structured_transport_and_quota_errors():
    policy = AutoRetryPolicy()
    assert policy.is_retryable(ProviderError.from_exception(httpx.ReadTimeout("read")))
    assert not policy.is_retryable(ProviderError("insufficient_quota", status_code=429))
    assert not policy.is_retryable(ProviderError("insufficient_quota", status_code=408))
    assert not policy.is_retryable(ProviderError("bad SDK config", permanent=True))
    wrapper = RuntimeError()
    inner = RuntimeError()
    wrapper.__cause__ = inner
    inner.__cause__ = httpx.ReadError("")
    assert policy.is_retryable(ProviderError.from_exception(wrapper))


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
        ({"Retry-After": "Thu, 01 Jan 1970 00:00:00 GMT"}, 0),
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


def test_from_exception_preserves_sdk_type_and_cause():
    import openai

    request = httpx.Request("POST", "https://example.test")
    sdk_error = openai.APITimeoutError(request=request)
    sdk_error.__cause__ = httpx.ReadTimeout("read timed out")

    error = ProviderError.from_exception(sdk_error)
    failure = error.diagnostic(retryable=True)
    assert failure.error_type == "APITimeoutError"
    assert failure.cause_type == "ReadTimeout"
    assert failure.status_code is None
    assert failure.provider_code is None
    assert failure.retryable is True


def test_from_exception_preserves_http_status_and_provider_code():
    import openai

    request = httpx.Request("POST", "https://example.test")
    body = {"error": {"code": "rate_limit_exceeded", "message": "slow down"}}
    response = httpx.Response(429, request=request, json=body)
    error = ProviderError.from_exception(openai.RateLimitError("slow down", response=response, body=body))
    failure = error.diagnostic()
    assert failure.error_type == "RateLimitError"
    assert failure.status_code == 429
    assert failure.provider_code == "rate_limit_exceeded"


def test_http_503_status_is_preserved():
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(503, request=request)
    with pytest.raises(httpx.HTTPStatusError) as failure:
        response.raise_for_status()
    error = ProviderError.from_exception(failure.value)
    assert error.diagnostic().status_code == 503


def test_error_summary_is_redacted_and_bounded():
    message = (
        "Authorization: Bearer sk-supersecret "
        "Authorization: Basic dXNlcjpwYXNz "
        "api_key=abc123 password=hunter2\n"
        "token=plain-secret " + "x" * 2000
    )
    failure = ProviderError.from_exception(ValueError(message)).diagnostic(retryable=False)
    assert "supersecret" not in failure.message
    assert "dXNlcjpwYXNz" not in failure.message
    assert "abc123" not in failure.message
    assert "hunter2" not in failure.message
    assert "plain-secret" not in failure.message
    assert "\n" not in failure.message
    assert len(failure.message) <= 512


def test_error_summary_redacts_json_credentials():
    message = (
        '{"api_key": "FAKE_KEY_123", "Authorization": "Basic dXNlcjpwYXNz", '
        '"client_secret": "s3cr3t", "refresh_token": "r3fr3sh"}'
    )
    summary = ProviderError.from_exception(ValueError(message)).diagnostic().message
    for secret in ("FAKE_KEY_123", "dXNlcjpwYXNz", "s3cr3t", "r3fr3sh"):
        assert secret not in summary


def test_provider_code_is_bounded_and_restricted():
    assert ProviderError("x", provider_code="rate_limit_exceeded").provider_code == "rate_limit_exceeded"
    assert ProviderError("x", provider_code="rate limit\n<bad>" + "x" * 200).provider_code == (
        "ratelimitbad" + "x" * 116
    )
    assert ProviderError("x", provider_code=None).provider_code is None


def test_wrapped_provider_error_recovers_cause_diagnostics():
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(503, request=request)
    with pytest.raises(httpx.HTTPStatusError) as raised:
        response.raise_for_status()
    wrapped = ProviderError("wrapped", status_code=None)
    wrapped.__cause__ = raised.value

    error = ProviderError.from_exception(wrapped)
    assert wrapped.status_code is None
    failure = error.diagnostic()
    assert failure.error_type == "HTTPStatusError"
    assert failure.cause_type == "HTTPStatusError"
    assert failure.status_code == 503
    assert AutoRetryPolicy().is_retryable(error) is True


@pytest.mark.parametrize(("code", "retryable"), [("insufficient_quota", False), ("insufficient_ quota", True)])
def test_structured_permanent_code_is_compared_before_diagnostic_filtering(code, retryable):
    error = RuntimeError("slow down")
    error.code = code
    error.status_code = 408
    failure = ProviderError.from_exception(error)
    assert failure.diagnostic().provider_code == "insufficient_quota"
    assert AutoRetryPolicy().is_retryable(failure) is retryable
