import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.config import Settings, get_settings


class DraftOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1)
    subject: str | None = None
    product_skus: list[str] = Field(default_factory=list)

    @field_validator("body")
    @classmethod
    def strip_nonempty_body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("draft body must not be blank")
        return value

    @field_validator("subject")
    @classmethod
    def strip_nonempty_subject(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("subject must not be blank")
        return value


class LLMError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class LLMProvider(Protocol):
    def generate_draft(self, system_prompt: str, user_prompt: str) -> DraftOutput: ...


class HTTPXLLMProvider:
    _OPENAI_URL = "https://api.openai.com/v1/chat/completions"
    _GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
    _GEMINI_URL = (
        "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    )

    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings or get_settings()
        self.transport = transport
        self.sleep = sleep

    def generate_draft(self, system_prompt: str, user_prompt: str) -> DraftOutput:
        api_key = self.settings.llm_api_key.get_secret_value()
        if not api_key:
            raise LLMError("provider_not_configured", "The configured LLM API key is missing.")

        headers, url, payload = self._request(system_prompt, user_prompt, api_key)
        timeout = httpx.Timeout(self.settings.llm_timeout_seconds)
        for attempt in range(self.settings.llm_max_retries + 1):
            try:
                with httpx.Client(
                    timeout=timeout, transport=self.transport, follow_redirects=False
                ) as client:
                    response = client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException as exc:
                if attempt < self.settings.llm_max_retries:
                    self.sleep(min(2**attempt, 8))
                    continue
                raise LLMError("provider_timeout", "The LLM provider request timed out.") from exc
            except httpx.TransportError as exc:
                if attempt < self.settings.llm_max_retries:
                    self.sleep(min(2**attempt, 8))
                    continue
                raise LLMError("provider_unavailable", "The LLM provider could not be reached.") from exc

            if response.status_code == 429 or 500 <= response.status_code < 600:
                if attempt < self.settings.llm_max_retries:
                    self.sleep(self._retry_delay(response, attempt))
                    continue
                code = "provider_rate_limited" if response.status_code == 429 else "provider_unavailable"
                raise LLMError(code, f"The LLM provider returned HTTP {response.status_code}.")
            if response.is_error:
                raise LLMError(
                    "provider_request_rejected",
                    f"The LLM provider rejected the request with HTTP {response.status_code}.",
                )
            break
        else:
            raise LLMError("provider_unavailable", "The LLM provider could not complete the request.")

        try:
            envelope = response.json()
            content = self._content(envelope)
            return DraftOutput.model_validate_json(content)
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
            raise LLMError(
                "malformed_provider_response",
                "The LLM provider returned malformed or empty structured content.",
            ) from exc

    def _request(
        self, system_prompt: str, user_prompt: str, api_key: str
    ) -> tuple[dict[str, str], str, dict[str, Any]]:
        provider = self.settings.llm_provider
        if provider == "gemini":
            url = self._GEMINI_URL.format(model=self.settings.llm_model)
            return (
                {"x-goog-api-key": api_key},
                url,
                {
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": {
                        "responseMimeType": "application/json",
                        "responseSchema": {
                            "type": "OBJECT",
                            "properties": {
                                "body": {"type": "STRING"},
                                "subject": {"type": "STRING", "nullable": True},
                                "product_skus": {
                                    "type": "ARRAY",
                                    "items": {"type": "STRING"},
                                },
                            },
                            "required": ["body", "subject", "product_skus"],
                        },
                    },
                },
            )

        url = self._GROQ_URL if provider == "groq" else self._OPENAI_URL
        return (
            {"Authorization": f"Bearer {api_key}"},
            url,
            {
                "model": self.settings.llm_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "response_format": {"type": "json_object"},
            },
        )

    def _content(self, envelope: Any) -> str:
        if self.settings.llm_provider == "gemini":
            return envelope["candidates"][0]["content"]["parts"][0]["text"]
        return envelope["choices"][0]["message"]["content"]

    @staticmethod
    def _retry_delay(response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return min(max(float(retry_after), 0), 30)
            except ValueError:
                pass
        return min(2**attempt, 8)
