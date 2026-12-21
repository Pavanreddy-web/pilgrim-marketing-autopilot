import json

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.providers.llm import DraftOutput, HTTPXLLMProvider, LLMError


def settings(retries: int = 0) -> Settings:
    return Settings(
        _env_file=None,
        llm_provider="openai",
        llm_model="test-model",
        llm_api_key=SecretStr("test-key"),
        llm_timeout_seconds=0.1,
        llm_max_retries=retries,
    )


def valid_response() -> dict[str, object]:
    return {
        "choices": [
            {
                "message": {
                    "content": '{"body":"Hello there","subject":null,"product_skus":[]}'
                }
            }
        ]
    }


def test_malformed_provider_content_is_an_explicit_error() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not-json"}}]},
        )
    )
    provider = HTTPXLLMProvider(settings(), transport=transport)

    with pytest.raises(LLMError, match="malformed or empty") as exc:
        provider.generate_draft("system", "user")

    assert exc.value.code == "malformed_provider_response"


def test_timeout_retries_then_surfaces_as_an_error() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    delays: list[float] = []
    provider = HTTPXLLMProvider(
        settings(retries=1),
        transport=httpx.MockTransport(handler),
        sleep=delays.append,
    )

    with pytest.raises(LLMError) as exc:
        provider.generate_draft("system", "user")

    assert exc.value.code == "provider_timeout"
    assert calls == 2
    assert delays == [1]


def test_rate_limit_retries_and_returns_structured_draft() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json=valid_response())

    provider = HTTPXLLMProvider(
        settings(retries=1),
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )

    draft = provider.generate_draft("system", "user")

    assert draft == DraftOutput(body="Hello there", subject=None, product_skus=[])
    assert calls == 2


def test_five_xx_response_retries_before_success() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=valid_response())

    provider = HTTPXLLMProvider(
        settings(retries=1),
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )

    assert provider.generate_draft("system", "user").body == "Hello there"
    assert calls == 2


@pytest.mark.parametrize("status_code", [400, 401, 403])
def test_permanent_http_errors_do_not_retry(status_code: int) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code)

    provider = HTTPXLLMProvider(
        settings(retries=2),
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )

    with pytest.raises(LLMError) as exc:
        provider.generate_draft("system", "user")

    assert exc.value.code == "provider_request_rejected"
    assert calls == 1


def test_draft_output_strips_text_and_rejects_blank_body_or_subject() -> None:
    draft = DraftOutput(body="  Hello there  ", subject="  A subject  ")

    assert draft.body == "Hello there"
    assert draft.subject == "A subject"
    with pytest.raises(ValidationError):
        DraftOutput(body="   ")
    with pytest.raises(ValidationError):
        DraftOutput(body="content", subject="  ")


def test_llm_timeout_and_retry_settings_are_bounded() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout_seconds=121)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_max_retries=-1)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_max_retries=6)


def test_gemini_uses_native_generate_content_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.8-flash:generateContent"
        )
        assert request.headers["x-goog-api-key"] == "test-key"
        payload = json.loads(request.content)
        assert payload["systemInstruction"] == {"parts": [{"text": "system"}]}
        assert payload["contents"] == [{"role": "user", "parts": [{"text": "user"}]}]
        assert payload["generationConfig"]["responseMimeType"] == "application/json"
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": (
                                        '{"body":"Hello there","subject":null,'
                                        '"product_skus":[]}'
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        )

    gemini_settings = settings().model_copy(
        update={"llm_provider": "gemini", "llm_model": "gemini-3.8-flash"}
    )
    provider = HTTPXLLMProvider(
        gemini_settings,
        transport=httpx.MockTransport(handler),
    )

    draft = provider.generate_draft("system", "user")

    assert draft == DraftOutput(body="Hello there", subject=None, product_skus=[])
