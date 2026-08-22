from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from ..ai.base import AIProvider
from ..config import Settings
from ..db import Database
from ..enums import HealthStatus
from ..marketplaces.base import MarketplaceAdapter
from ..models import ManualReviewRecord, NotificationRecord, SearchRunRecord, SystemEventRecord
from ..notifications.base import NotificationProvider
from ..scheduler import SchedulerCoordinator


def health_report(
    database: Database,
    settings: Settings,
    marketplace: MarketplaceAdapter,
    ai_provider: AIProvider,
    notification_providers: list[NotificationProvider],
    scheduler: SchedulerCoordinator | None,
) -> dict[str, Any]:
    overall = HealthStatus.OK
    checks: dict[str, Any] = {}
    try:
        database.healthcheck()
        checks["database"] = {"status": HealthStatus.OK.value}
    except Exception as exc:
        checks["database"] = {"status": HealthStatus.DOWN.value, "detail": str(exc)}
        overall = HealthStatus.DOWN
    marketplace_status = marketplace.credential_status.value
    checks["ebay"] = {"status": marketplace_status}
    if marketplace_status not in {"CONFIGURED", "NOT_CONFIGURED"} and overall != HealthStatus.DOWN:
        overall = HealthStatus.DEGRADED
    ai_status = ai_provider.credential_status.value
    openai_status = ai_status if settings.ai_mode == "openai" else "NOT_CONFIGURED"
    checks["openai"] = {"status": openai_status}
    checks["ai_provider"] = {
        "status": ai_status,
        "mode": settings.ai_mode,
        "provider": ai_provider.name,
    }
    if ai_status not in {"CONFIGURED", "NOT_CONFIGURED"} and overall != HealthStatus.DOWN:
        overall = HealthStatus.DEGRADED
    telegram = next((p for p in notification_providers if p.name == "telegram"), None)
    telegram_status = telegram.credential_status.value if telegram else "NOT_CONFIGURED"
    checks["telegram"] = {"status": telegram_status}
    if telegram_status not in {"CONFIGURED", "NOT_CONFIGURED"} and overall != HealthStatus.DOWN:
        overall = HealthStatus.DEGRADED
    scheduler_status = (
        HealthStatus.OK.value
        if scheduler and scheduler.running
        else HealthStatus.NOT_CONFIGURED.value
        if not settings.scheduler_enabled
        else HealthStatus.DEGRADED.value
    )
    checks["scheduler"] = {"status": scheduler_status}
    if scheduler_status == HealthStatus.DEGRADED.value and overall != HealthStatus.DOWN:
        overall = HealthStatus.DEGRADED
    try:
        disk_path = settings.backup_dir.expanduser().resolve()
        disk_path.mkdir(parents=True, exist_ok=True)
        disk = shutil.disk_usage(disk_path)
        disk_free_percent = disk.free / disk.total * 100 if disk.total else 0
        checks["disk"] = {
            "status": HealthStatus.OK.value
            if disk_free_percent >= 10
            else HealthStatus.DEGRADED.value,
            "free_bytes": disk.free,
            "free_percent": round(disk_free_percent, 1),
        }
        if disk_free_percent < 10 and overall != HealthStatus.DOWN:
            overall = HealthStatus.DEGRADED
    except OSError as exc:
        checks["disk"] = {"status": HealthStatus.DEGRADED.value, "detail": str(exc)[:500]}
        if overall != HealthStatus.DOWN:
            overall = HealthStatus.DEGRADED
    operational: dict[str, Any] = {}
    try:
        with database.session() as session:
            last_scan = session.scalar(
                select(SearchRunRecord)
                .where(SearchRunRecord.status == "COMPLETED")
                .order_by(SearchRunRecord.finished_at.desc())
                .limit(1)
            )
            last_backup = session.scalar(
                select(SystemEventRecord)
                .where(SystemEventRecord.event_type == "BACKUP_COMPLETED")
                .order_by(SystemEventRecord.created_at.desc())
                .limit(1)
            )
            pending_notifications = session.scalar(
                select(func.count())
                .select_from(NotificationRecord)
                .where(NotificationRecord.status.in_(["PENDING", "RETRY"]))
            )
            pending_reviews = session.scalar(
                select(func.count())
                .select_from(ManualReviewRecord)
                .where(ManualReviewRecord.status == "PENDING")
            )
            operational = {
                "last_successful_scan": last_scan.finished_at.isoformat()
                if last_scan and last_scan.finished_at
                else None,
                "last_backup": last_backup.created_at.isoformat() if last_backup else None,
                "pending_notifications": pending_notifications or 0,
                "manual_review_queue": pending_reviews or 0,
            }
    except Exception as exc:
        operational = {"status_error": str(exc)[:500]}
    return {
        "status": overall.value,
        "application": "JARVIS Acquisition Core",
        "version": "0.1.0",
        "timestamp": datetime.now(UTC).isoformat(),
        "checks": checks,
        "operations": operational,
    }


def sqlite_path(database_url: str) -> Path | None:
    if not database_url.startswith("sqlite:///"):
        return None
    return Path(database_url.removeprefix("sqlite:///"))
