from __future__ import annotations

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .schemas import SearchProfile
from .services.notifications import retry_pending_notifications
from .services.scanning import ScanCoordinator


class SchedulerCoordinator:
    def __init__(
        self,
        scanner: ScanCoordinator,
        profiles: dict[str, SearchProfile],
        *,
        enabled: bool,
        notification_retry_minutes: int = 5,
    ) -> None:
        self.scanner = scanner
        self.profiles = profiles
        self.enabled = enabled
        self.notification_retry_minutes = notification_retry_minutes
        self.scheduler = AsyncIOScheduler(timezone="UTC")

    @property
    def running(self) -> bool:
        return bool(self.scheduler.running)

    async def _run_profile(self, profile_id: str) -> None:
        try:
            await self.scanner.scan(profile_id)
        except RuntimeError as exc:
            structlog.get_logger(__name__).warning(
                "scheduled_scan_skipped", profile_id=profile_id, reason=str(exc)
            )
        except Exception as exc:
            structlog.get_logger(__name__).exception(
                "scheduled_scan_failed", profile_id=profile_id, error=str(exc)
            )

    def start(self) -> None:
        if not self.enabled or self.scheduler.running:
            return
        for profile in self.profiles.values():
            if not profile.enabled:
                continue
            self.scheduler.add_job(
                self._run_profile,
                "interval",
                minutes=profile.scan_frequency_minutes,
                args=[profile.id],
                id=f"scan:{profile.id}",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
        self.scheduler.add_job(
            retry_pending_notifications,
            "interval",
            minutes=self.notification_retry_minutes,
            args=[self.scanner.database, self.scanner.providers],
            id="notifications:retry",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )
        self.scheduler.start()

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
