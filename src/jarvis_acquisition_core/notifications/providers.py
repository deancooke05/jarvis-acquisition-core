from __future__ import annotations

import httpx
import structlog

from ..config import Settings
from ..enums import CredentialStatus
from .base import NotificationError, NotificationMessage


class ConsoleNotificationProvider:
    name = "console"

    @property
    def credential_status(self) -> CredentialStatus:
        return CredentialStatus.CONFIGURED

    async def send(self, message: NotificationMessage) -> None:
        structlog.get_logger(__name__).info(
            "notification", subject=message.subject, body=message.body
        )

    async def close(self) -> None:
        return None


class TelegramNotificationProvider:
    name = "telegram"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._owns_client = client is None
        self._status = (
            CredentialStatus.CONFIGURED
            if settings.telegram_bot_token and settings.telegram_chat_id
            else CredentialStatus.NOT_CONFIGURED
        )

    @property
    def credential_status(self) -> CredentialStatus:
        return self._status

    async def send(self, message: NotificationMessage) -> None:
        if not self.settings.telegram_bot_token or not self.settings.telegram_chat_id:
            raise NotificationError("Telegram is not configured")
        token = self.settings.telegram_bot_token.get_secret_value()
        try:
            response = await self._client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": self.settings.telegram_chat_id,
                    "text": f"{message.subject}\n\n{message.body}"[:4096],
                    "disable_web_page_preview": True,
                },
            )
        except httpx.HTTPError as exc:
            self._status = CredentialStatus.DEGRADED
            raise NotificationError("Telegram service is unavailable") from exc
        if response.status_code in {401, 403}:
            self._status = CredentialStatus.INVALID
            raise NotificationError("Telegram rejected the configured bot or chat")
        if response.status_code == 429:
            self._status = CredentialStatus.RATE_LIMITED
            raise NotificationError("Telegram rate limit reached")
        if response.status_code >= 500:
            self._status = CredentialStatus.DEGRADED
            raise NotificationError("Telegram service is unavailable")
        if response.is_error:
            self._status = CredentialStatus.DEGRADED
            raise NotificationError(f"Telegram request failed with {response.status_code}")
        payload = response.json()
        if not payload.get("ok"):
            self._status = CredentialStatus.DEGRADED
            raise NotificationError("Telegram did not accept the message")
        self._status = CredentialStatus.CONFIGURED

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def notification_providers(
    settings: Settings,
) -> list[ConsoleNotificationProvider | TelegramNotificationProvider]:
    providers: list[ConsoleNotificationProvider | TelegramNotificationProvider] = [
        ConsoleNotificationProvider()
    ]
    if settings.telegram_bot_token and settings.telegram_chat_id:
        providers.append(TelegramNotificationProvider(settings))
    return providers
