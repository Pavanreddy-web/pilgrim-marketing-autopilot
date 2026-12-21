from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx


PublishFailureKind = Literal["retryable", "permanent", "ambiguous"]


class PublishError(Exception):
    def __init__(
        self,
        kind: PublishFailureKind,
        code: str,
        message: str,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True)
class PublishReceipt:
    provider_message_id: str
    status_code: int


def retry_after_seconds(response: httpx.Response, payload: object = None) -> float | None:
    header = response.headers.get("Retry-After")
    if header:
        try:
            return max(0.0, float(header))
        except ValueError:
            try:
                date = parsedate_to_datetime(header)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass

    if isinstance(payload, dict):
        parameters = payload.get("parameters")
        if isinstance(parameters, dict):
            seconds = parameters.get("retry_after")
            if isinstance(seconds, (int, float)):
                return max(0.0, float(seconds))
    return None


def classify_http_status(
    response: httpx.Response,
    payload: object = None,
) -> None:
    status_code = response.status_code
    if status_code == 408:
        raise PublishError(
            "ambiguous",
            "delivery_uncertain",
            "Provider timed out after receiving the request; reconcile before retrying.",
            status_code,
        )
    if status_code == 429 or status_code >= 500:
        raise PublishError(
            "retryable",
            "rate_limited" if status_code == 429 else "provider_unavailable",
            f"Provider returned HTTP {status_code}.",
            status_code,
            retry_after_seconds(response, payload),
        )
    if status_code >= 400:
        raise PublishError(
            "permanent",
            "provider_rejected",
            f"Provider rejected the publish request with HTTP {status_code}.",
            status_code,
        )


def classify_transport_error(exc: httpx.TransportError) -> PublishError:
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return PublishError(
            "retryable", "connection_failed", "Could not connect to the channel provider."
        )
    return PublishError(
        "ambiguous",
        "delivery_uncertain",
        "The provider response was not received; reconcile before retrying.",
    )
