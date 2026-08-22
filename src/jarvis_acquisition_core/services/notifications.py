from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import Database
from ..enums import NotificationCategory
from ..models import NotificationRecord
from ..notifications.base import NotificationMessage, NotificationProvider


def notification_key(
    category: NotificationCategory,
    provider: str,
    listing_id: str | None,
    payload: dict[str, Any],
) -> str:
    stable = f"{category.value}|{provider}|{listing_id}|{payload.get('source_hash')}|{payload.get('state')}"
    return hashlib.sha256(stable.encode()).hexdigest()


def queue_notification(
    session: Session,
    *,
    category: NotificationCategory,
    severity: str,
    listing_id: str | None,
    champion_id: str | None,
    provider: str,
    subject: str,
    body: str,
    payload: dict[str, Any],
    quiet_minutes: int,
) -> NotificationRecord | None:
    cutoff = datetime.now(UTC) - timedelta(minutes=quiet_minutes)
    duplicate = session.scalar(
        select(NotificationRecord).where(
            NotificationRecord.category == category.value,
            NotificationRecord.provider == provider,
            NotificationRecord.listing_id == listing_id,
            NotificationRecord.created_at >= cutoff,
        )
    )
    if duplicate:
        return None
    record = NotificationRecord(
        category=category.value,
        severity=severity,
        listing_id=listing_id,
        champion_id=champion_id,
        provider=provider,
        subject=subject,
        body=body,
        payload=payload,
        dedupe_key=notification_key(category, provider, listing_id, payload),
    )
    try:
        with session.begin_nested():
            session.add(record)
            session.flush()
    except IntegrityError:
        return None
    return record


async def deliver_notification(
    session: Session,
    record: NotificationRecord,
    provider: NotificationProvider,
) -> bool:
    if record.provider != provider.name:
        raise ValueError("Notification provider does not match outbox record")
    record.attempts += 1
    try:
        await provider.send(NotificationMessage(subject=record.subject, body=record.body))
    except Exception as exc:
        record.status = "RETRY"
        record.last_error = str(exc)[:1000]
        session.flush()
        return False
    record.status = "SENT"
    record.sent_at = datetime.now(UTC)
    record.last_error = None
    session.flush()
    return True


async def retry_pending_notifications(
    database: Database,
    providers: list[NotificationProvider],
    *,
    limit: int = 100,
) -> dict[str, int]:
    provider_map = {provider.name: provider for provider in providers}
    with database.session() as session:
        ids = session.scalars(
            select(NotificationRecord.id)
            .where(NotificationRecord.status.in_(["PENDING", "RETRY"]))
            .order_by(NotificationRecord.created_at)
            .limit(limit)
        ).all()
    sent = 0
    failed = 0
    skipped = 0
    for record_id in ids:
        with database.session() as session:
            record = session.get(NotificationRecord, record_id)
            if record is None or record.status not in {"PENDING", "RETRY"}:
                continue
            provider = provider_map.get(record.provider)
            if provider is None:
                skipped += 1
                continue
            if record.attempts >= 10:
                record.status = "FAILED"
                record.last_error = "Retry limit reached; manual review required"
                failed += 1
                continue
            if await deliver_notification(session, record, provider):
                sent += 1
            else:
                failed += 1
    return {"sent": sent, "failed": failed, "skipped": skipped}


def format_candidate_alert(
    *,
    title: str,
    landed_low: str | None,
    landed_high: str | None,
    seller_summary: str,
    champion_cost: str | None,
    saving: str | None,
    revision_confidence: float | None,
    buy_verdict: str,
    missing: list[str],
    dashboard_url: str,
) -> str:
    landed = (
        f"£{landed_low}–£{landed_high} estimated"
        if landed_high and landed_high != landed_low
        else f"£{landed_low}"
        if landed_low
        else "UK landed cost unknown"
    )
    lines = [title, landed, f"Seller: {seller_summary}"]
    if champion_cost:
        lines.append(f"Current champion: £{champion_cost}")
    if saving:
        lines.append(f"Potential saving: £{saving}")
    if revision_confidence is not None:
        lines.append(f"Revision confidence: {revision_confidence:.0%}")
    lines.extend(["", f"BUY VERDICT: {buy_verdict}"])
    if missing:
        lines.extend(["", "Missing: " + ", ".join(missing)])
    lines.extend(["", dashboard_url])
    return "\n".join(lines)
