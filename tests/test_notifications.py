from __future__ import annotations

import httpx
import pytest
from pydantic import SecretStr

from jarvis_acquisition_core.enums import CredentialStatus, NotificationCategory
from jarvis_acquisition_core.notifications.providers import TelegramNotificationProvider
from jarvis_acquisition_core.services.notifications import (
    deliver_notification,
    queue_notification,
    retry_pending_notifications,
)


@pytest.mark.asyncio
async def test_telegram_delivery_and_notification_dedupe(container, settings) -> None:
    requests = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        assert request.url.host == "api.telegram.org"
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    configured = settings.model_copy(
        update={
            "telegram_bot_token": SecretStr("test-bot-token-not-real"),
            "telegram_chat_id": "42",
        }
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = TelegramNotificationProvider(configured, client=client)
    with container.database.session() as session:
        first = queue_notification(
            session,
            category=NotificationCategory.SYSTEM_HEALTH,
            severity="INFO",
            listing_id=None,
            champion_id=None,
            provider="telegram",
            subject="Test",
            body="Body",
            payload={"source_hash": "abc", "state": "new"},
            quiet_minutes=60,
        )
        assert first is not None
        assert await deliver_notification(session, first, provider)
        duplicate = queue_notification(
            session,
            category=NotificationCategory.SYSTEM_HEALTH,
            severity="INFO",
            listing_id=None,
            champion_id=None,
            provider="telegram",
            subject="Test",
            body="Body",
            payload={"source_hash": "abc", "state": "new"},
            quiet_minutes=60,
        )
        assert duplicate is None
    assert requests == 1
    assert provider.credential_status == CredentialStatus.CONFIGURED
    await client.aclose()


def test_telegram_absent_is_not_configured(settings) -> None:
    assert (
        TelegramNotificationProvider(settings).credential_status == CredentialStatus.NOT_CONFIGURED
    )


@pytest.mark.asyncio
async def test_retry_worker_delivers_persisted_failure(container) -> None:
    class FailingProvider:
        name = "retry-test"

        async def send(self, message) -> None:
            raise RuntimeError("temporary failure")

        async def close(self) -> None:
            return None

    class WorkingProvider:
        name = "retry-test"

        async def send(self, message) -> None:
            return None

        async def close(self) -> None:
            return None

    with container.database.session() as session:
        record = queue_notification(
            session,
            category=NotificationCategory.SYSTEM_HEALTH,
            severity="INFO",
            listing_id=None,
            champion_id=None,
            provider="retry-test",
            subject="Retry",
            body="Persist me",
            payload={"source_hash": "retry", "state": "new"},
            quiet_minutes=0,
        )
        assert record is not None
        assert not await deliver_notification(session, record, FailingProvider())
        record_id = record.id
    outcome = await retry_pending_notifications(container.database, [WorkingProvider()])
    assert outcome == {"sent": 1, "failed": 0, "skipped": 0}
    with container.database.session() as session:
        from jarvis_acquisition_core.models import NotificationRecord

        assert session.get(NotificationRecord, record_id).status == "SENT"
