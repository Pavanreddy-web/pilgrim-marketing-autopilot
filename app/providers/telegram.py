from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.providers.publishing import (
    PublishError,
    PublishReceipt,
    classify_http_status,
    classify_transport_error,
    retry_after_seconds,
)


class TelegramPublisher:
    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.transport = transport

    def publish(self, body: str, subject: str | None = None) -> PublishReceipt:
        token = self.settings.telegram_bot_token.get_secret_value()
        chat_id = self.settings.telegram_chat_id.strip()
        if not token or not chat_id:
            raise PublishError(
                "permanent",
                "provider_not_configured",
                "Telegram publishing credentials are not configured.",
            )

        try:
            with httpx.Client(
                timeout=httpx.Timeout(self.settings.publish_timeout_seconds),
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={"chat_id": chat_id, "text": body},
                )
        except httpx.TransportError as exc:
            raise classify_transport_error(exc) from exc

        try:
            payload: Any = response.json()
        except ValueError:
            payload = None

        api_status = (
            payload.get("error_code")
            if isinstance(payload, dict) and isinstance(payload.get("error_code"), int)
            else response.status_code
        )
        if api_status != response.status_code:
            if api_status == 429 or api_status >= 500:
                raise PublishError(
                    "retryable",
                    "rate_limited" if api_status == 429 else "provider_unavailable",
                    f"Telegram returned API error {api_status}.",
                    response.status_code,
                    retry_after_seconds(response, payload),
                )
            if api_status >= 400:
                raise PublishError(
                    "permanent",
                    "provider_rejected",
                    f"Telegram rejected the request with API error {api_status}.",
                    response.status_code,
                )
        classify_http_status(response, payload)

        if (
            not isinstance(payload, dict)
            or payload.get("ok") is not True
            or not isinstance(payload.get("result"), dict)
            or payload["result"].get("message_id") is None
        ):
            raise PublishError(
                "ambiguous",
                "invalid_provider_response",
                "Telegram did not return a message ID; reconcile before retrying.",
                response.status_code,
            )
        return PublishReceipt(str(payload["result"]["message_id"]), response.status_code)
