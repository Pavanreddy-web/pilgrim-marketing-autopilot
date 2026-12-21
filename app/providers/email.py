from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.providers.publishing import (
    PublishError,
    PublishReceipt,
    classify_http_status,
    classify_transport_error,
)


class ResendPublisher:
    _URL = "https://api.resend.com/emails"

    def __init__(
        self,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.transport = transport

    def publish(self, body: str, subject: str | None = None) -> PublishReceipt:
        api_key = self.settings.resend_api_key.get_secret_value()
        recipient = self.settings.email_test_recipient.strip()
        sender = self.settings.email_from.strip()
        if self.settings.email_provider != "resend":
            raise PublishError(
                "permanent",
                "unsupported_email_provider",
                "Only the Resend email adapter is configured.",
            )
        if not api_key or not recipient or not sender:
            raise PublishError(
                "permanent",
                "provider_not_configured",
                "Resend publishing credentials and test recipient are required.",
            )
        if not subject:
            raise PublishError(
                "permanent",
                "email_subject_missing",
                "Email drafts require a subject before they can be sent.",
            )

        try:
            with httpx.Client(
                timeout=httpx.Timeout(self.settings.publish_timeout_seconds),
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.post(
                    self._URL,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "from": sender,
                        "to": [recipient],
                        "subject": subject,
                        "text": body,
                    },
                )
        except httpx.TransportError as exc:
            raise classify_transport_error(exc) from exc

        classify_http_status(response)
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
            raise PublishError(
                "ambiguous",
                "invalid_provider_response",
                "Resend did not return a message ID; reconcile before retrying.",
                response.status_code,
            )
        return PublishReceipt(payload["id"], response.status_code)
