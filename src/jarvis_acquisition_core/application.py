from __future__ import annotations

from typing import cast

from .ai.base import AIProvider
from .ai.providers import provider_for
from .config import Settings
from .db import Database, run_migrations
from .knowledge import KnowledgeBase, load_knowledge
from .logging import configure_logging
from .marketplaces.base import MarketplaceAdapter
from .marketplaces.ebay import EbayBrowseAdapter
from .notifications.base import NotificationProvider
from .notifications.providers import notification_providers
from .profiles import load_profiles, sync_profiles
from .scheduler import SchedulerCoordinator
from .schemas import SearchProfile
from .services.champions import ChampionService
from .services.scanning import ScanCoordinator


class ApplicationContainer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        settings.ensure_directories()
        configure_logging(settings.log_dir, settings.log_level)
        if settings.auto_migrate:
            run_migrations(settings.database_url)
        self.database = Database(settings.database_url)
        self.profiles: dict[str, SearchProfile] = load_profiles(settings.profile_dir)
        self.knowledge: KnowledgeBase = load_knowledge(settings.knowledge_dir)
        with self.database.session() as session:
            sync_profiles(session, self.profiles)
        self.marketplace: MarketplaceAdapter = EbayBrowseAdapter(settings)
        self.ai_provider: AIProvider = provider_for(settings)
        self.notification_providers = cast(
            list[NotificationProvider], notification_providers(settings)
        )
        self.champions = ChampionService(settings.listing_freshness_hours)
        self.scanner = ScanCoordinator(
            self.database,
            self.marketplace,
            self.profiles,
            self.knowledge,
            self.champions,
            self.ai_provider,
            self.notification_providers,
            public_base_url=settings.public_base_url,
            quiet_minutes=settings.alert_quiet_minutes,
            search_page_size=settings.ebay_search_page_size,
            search_max_pages=settings.ebay_search_max_pages,
            detail_enrichment_limit=settings.ebay_detail_enrichment_limit,
        )
        self.scheduler = SchedulerCoordinator(
            self.scanner,
            self.profiles,
            enabled=settings.scheduler_enabled,
            notification_retry_minutes=settings.notification_retry_minutes,
        )

    async def close(self) -> None:
        self.scheduler.shutdown()
        await self.marketplace.close()
        await self.ai_provider.close()
        for provider in self.notification_providers:
            await provider.close()
        self.database.dispose()
