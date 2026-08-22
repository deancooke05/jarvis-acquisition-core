from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

import structlog
from sqlalchemy import select

from ..ai.base import AIProvider, AIProviderError
from ..db import Database
from ..enums import CredentialStatus, ListingType, NotificationCategory
from ..knowledge import KnowledgeBase
from ..marketplaces.base import (
    MarketplaceAdapter,
    MarketplaceError,
    MarketplaceItemUnavailable,
    MarketplaceRateLimited,
    SearchRequest,
)
from ..models import (
    CandidateScoreRecord,
    ChampionRecord,
    ChampionRouteMemberRecord,
    ListingEventRecord,
    ListingRecord,
    SearchProfileRecord,
    SearchQueryRecord,
    SearchRunRecord,
)
from ..notifications.base import NotificationProvider
from ..schemas import ListingInput, SearchProfile
from .champions import ChampionService
from .ingestion import ingest_listing
from .notifications import deliver_notification, format_candidate_alert, queue_notification
from .reasoning import analyse_candidate


@dataclass(slots=True)
class ScanSummary:
    scan_timestamp: datetime
    profiles_searched: list[str] = field(default_factory=list)
    queries_executed: int = 0
    unique_listings: int = 0
    new_listings: int = 0
    serious_candidates: int = 0
    new_challengers: int = 0
    champion_changes: int = 0
    alerts_sent: int = 0
    errors: list[str] = field(default_factory=list)
    api_usage: dict[str, int] = field(default_factory=dict)

    @property
    def champion_ledger_status(self) -> str:
        return "CHAMPION UPDATED" if self.champion_changes else "CHAMPION UNCHANGED"


class ScanCoordinator:
    def __init__(
        self,
        database: Database,
        adapter: MarketplaceAdapter,
        profiles: dict[str, SearchProfile],
        knowledge: KnowledgeBase,
        champion_service: ChampionService,
        ai_provider: AIProvider,
        notification_providers: list[NotificationProvider],
        *,
        public_base_url: str,
        quiet_minutes: int,
        max_queries_per_profile: int = 10,
        search_page_size: int = 100,
        search_max_pages: int = 3,
        detail_enrichment_limit: int = 75,
    ) -> None:
        self.database = database
        self.adapter = adapter
        self.profiles = profiles
        self.knowledge = knowledge
        self.champions = champion_service
        self.ai_provider = ai_provider
        self.providers = notification_providers
        self.public_base_url = public_base_url.rstrip("/")
        self.quiet_minutes = quiet_minutes
        self.max_queries_per_profile = max_queries_per_profile
        self.search_page_size = search_page_size
        self.search_max_pages = search_max_pages
        self.detail_enrichment_limit = detail_enrichment_limit
        self._lock = asyncio.Lock()

    @staticmethod
    def _plausible_summary(title: str, profile: SearchProfile) -> bool:
        text = title.casefold()
        if any(term.casefold() in text for term in profile.reject_terms):
            return False
        anchors = " ".join(
            [
                profile.category,
                *profile.required_capabilities,
                *profile.synonyms,
                *profile.aliases,
                *profile.known_compatible,
                *(query for _, query in profile.iter_queries()),
            ]
        )
        anchor_tokens = set(re.findall(r"[a-z0-9]{4,}", anchors.casefold()))
        title_tokens = set(re.findall(r"[a-z0-9]{4,}", text))
        return bool(anchor_tokens & title_tokens)

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def scan(self, profile_id: str | None = None) -> ScanSummary:
        if self._lock.locked():
            raise RuntimeError("A scan is already running; overlapping scans are refused")
        async with self._lock:
            summary = ScanSummary(scan_timestamp=datetime.now(UTC))
            if profile_id and profile_id not in self.profiles:
                raise KeyError(f"Unknown profile: {profile_id}")
            with self.database.session() as session:
                states = {
                    state.id: state for state in session.scalars(select(SearchProfileRecord)).all()
                }
            candidates = [self.profiles[profile_id]] if profile_id else list(self.profiles.values())
            selected = sorted(
                (
                    profile
                    for profile in candidates
                    if states.get(profile.id) is None or states[profile.id].enabled
                ),
                key=lambda profile: (
                    states[profile.id].priority if profile.id in states else profile.priority
                ),
                reverse=True,
            )
            for profile in selected:
                await self._scan_profile(profile, summary)
            return summary

    async def _scan_profile(self, profile: SearchProfile, summary: ScanSummary) -> None:
        log = structlog.get_logger(__name__).bind(profile_id=profile.id)
        summary.profiles_searched.append(profile.id)
        usage_before = dict(summary.api_usage)
        with self.database.session() as session:
            run = SearchRunRecord(
                profile_id=profile.id,
                marketplace=self.adapter.name,
                status="RUNNING",
            )
            session.add(run)
            session.flush()
            run_id = run.id
        log.info("scan_started", run_id=run_id)
        enrichment_attempted: set[tuple[str, str]] = set()
        errors: list[dict[str, str]] = []
        profile_counts = {
            "queries": 0,
            "results": 0,
            "unique": 0,
            "new": 0,
            "serious": 0,
            "challengers": 0,
            "champions": 0,
            "alerts": 0,
        }
        with self.database.session() as session:
            champion_listings = session.scalars(
                select(ListingRecord)
                .join(ChampionRecord, ChampionRecord.listing_id == ListingRecord.id)
                .where(
                    ChampionRecord.profile_id == profile.id,
                    ListingRecord.marketplace == self.adapter.name,
                )
            ).all()
            route_sources = session.execute(
                select(
                    ListingRecord.id,
                    ListingRecord.marketplace_listing_id,
                    ChampionRouteMemberRecord.source_profile_id,
                )
                .join(
                    ChampionRouteMemberRecord,
                    ChampionRouteMemberRecord.listing_id == ListingRecord.id,
                )
                .join(
                    ChampionRecord,
                    ChampionRecord.id == ChampionRouteMemberRecord.champion_id,
                )
                .where(
                    ChampionRecord.profile_id == profile.id,
                    ListingRecord.marketplace == self.adapter.name,
                )
            ).all()
            champion_sources = list(
                {
                    **{
                        listing.id: (
                            listing.id,
                            listing.marketplace_listing_id,
                            profile.id,
                        )
                        for listing in champion_listings
                    },
                    **{
                        listing_id: (
                            listing_id,
                            marketplace_listing_id,
                            source_profile_id,
                        )
                        for listing_id, marketplace_listing_id, source_profile_id in route_sources
                    },
                }.values()
            )
        for listing_id, marketplace_listing_id, source_profile_id in champion_sources:
            try:
                refreshed = await self.adapter.get_item(
                    marketplace_listing_id, profile_id=source_profile_id
                )
            except MarketplaceItemUnavailable:
                with self.database.session() as session:
                    listing = session.get(ListingRecord, listing_id)
                    if listing and listing.status == "ACTIVE":
                        listing.status = "ENDED"
                        listing.last_verified = datetime.now(UTC)
                        session.add(
                            ListingEventRecord(
                                listing_id=listing.id,
                                event_type="ENDED",
                                before={"status": "ACTIVE"},
                                after={"status": "ENDED"},
                                reason="Marketplace availability recheck returned unavailable.",
                            )
                        )
                summary.api_usage[self.adapter.name] = (
                    summary.api_usage.get(self.adapter.name, 0) + 1
                )
            except MarketplaceError as exc:
                errors.append(
                    {
                        "query": "CHAMPION_REVERIFY",
                        "error": f"Champion availability could not be verified: {str(exc)[:430]}",
                    }
                )
            else:
                with self.database.session() as session:
                    source_profile = self.profiles.get(source_profile_id, profile)
                    ingest_listing(
                        session,
                        refreshed,
                        source_profile,
                        self.knowledge,
                        actor="CHAMPION_REVERIFY",
                    )
                summary.api_usage[self.adapter.name] = (
                    summary.api_usage.get(self.adapter.name, 0) + 1
                )
        with self.database.session() as session:
            for category in profile.champion_categories:
                before = session.scalar(
                    select(ChampionRecord).where(
                        ChampionRecord.profile_id == profile.id,
                        ChampionRecord.category == category.value,
                    )
                )
                lost_listing_id = before.listing_id if before else None
                decision = self.champions.reconcile(session, profile, category, self.profiles)
                if not decision.changed or lost_listing_id is None:
                    continue
                profile_counts["champions"] += 1
                for provider in self.providers:
                    record = queue_notification(
                        session,
                        category=NotificationCategory.CHAMPION_LOST,
                        severity="HIGH",
                        listing_id=lost_listing_id,
                        champion_id=decision.champion.id if decision.champion else None,
                        provider=provider.name,
                        subject="JARVIS ACQUISITION: CHAMPION LOST",
                        body=(
                            f"{profile.name} / {category.value}: the previous champion is no "
                            f"longer eligible. {decision.reason} Current fallback listing: "
                            f"{decision.champion.listing_id if decision.champion else 'NONE'}."
                        ),
                        payload={
                            "source_hash": lost_listing_id,
                            "state": decision.champion.listing_id if decision.champion else "NONE",
                        },
                        quiet_minutes=self.quiet_minutes,
                    )
                    if record and await deliver_notification(session, record, provider):
                        profile_counts["alerts"] += 1
        with self.database.session() as session:
            queries = session.scalars(
                select(SearchQueryRecord)
                .where(
                    SearchQueryRecord.profile_id == profile.id,
                    SearchQueryRecord.enabled.is_(True),
                )
                .order_by(
                    SearchQueryRecord.last_run_at.asc().nullsfirst(),
                    (SearchQueryRecord.base_weight * SearchQueryRecord.learned_weight).desc(),
                )
                .limit(self.max_queries_per_profile)
            ).all()
        for query in queries:
            try:
                response = await self.adapter.search(
                    SearchRequest(
                        query=query.query_text,
                        profile_id=profile.id,
                        limit=self.search_page_size,
                        max_pages=self.search_max_pages,
                    )
                )
            except Exception as exc:
                errors.append({"query": query.query_text, "error": str(exc)[:500]})
                log.warning("query_failed", query=query.query_text, error=str(exc))
                continue
            profile_counts["queries"] += 1
            profile_counts["results"] += response.total
            summary.api_usage[self.adapter.name] = (
                summary.api_usage.get(self.adapter.name, 0) + response.request_count
            )
            query_new = 0
            query_relevant = 0
            query_serious = 0
            query_challengers = 0
            query_champions = 0
            query_false = 0
            summaries = []
            query_summaries_seen: set[tuple[str, str]] = set()
            for listing_summary in response.listings:
                dedupe_identity = (
                    listing_summary.marketplace.value,
                    listing_summary.marketplace_listing_id,
                )
                if (
                    dedupe_identity in enrichment_attempted
                    or dedupe_identity in query_summaries_seen
                ):
                    continue
                query_summaries_seen.add(dedupe_identity)
                summaries.append(listing_summary)
            with self.database.session() as session:
                known_marketplace_ids = (
                    set(
                        session.scalars(
                            select(ListingRecord.marketplace_listing_id).where(
                                ListingRecord.marketplace == self.adapter.name,
                                ListingRecord.marketplace_listing_id.in_(
                                    [item.marketplace_listing_id for item in summaries]
                                ),
                            )
                        ).all()
                    )
                    if summaries
                    else set()
                )
            new_plausible_summaries = [
                item
                for item in summaries
                if item.marketplace_listing_id not in known_marketplace_ids
                and self._plausible_summary(item.title, profile)
            ]
            known_summaries = [
                item for item in summaries if item.marketplace_listing_id in known_marketplace_ids
            ]
            prioritised_summaries = [*new_plausible_summaries, *known_summaries]
            detailed_listings: list[ListingInput] = []
            detail_attempts = 0
            for listing_summary in prioritised_summaries:
                if detail_attempts >= self.detail_enrichment_limit:
                    break
                dedupe_identity = (
                    listing_summary.marketplace.value,
                    listing_summary.marketplace_listing_id,
                )
                enrichment_attempted.add(dedupe_identity)
                detail_attempts += 1
                try:
                    summary.api_usage[self.adapter.name] = (
                        summary.api_usage.get(self.adapter.name, 0) + 1
                    )
                    detailed = await self.adapter.get_item(
                        listing_summary.marketplace_listing_id,
                        profile_id=profile.id,
                    )
                except MarketplaceItemUnavailable:
                    continue
                except MarketplaceRateLimited as exc:
                    errors.append(
                        {
                            "query": query.query_text,
                            "error": f"Candidate detail enrichment rate-limited: {str(exc)[:400]}",
                        }
                    )
                    break
                except MarketplaceError as exc:
                    errors.append(
                        {
                            "query": query.query_text,
                            "error": (
                                "Candidate detail enrichment failed for "
                                f"{listing_summary.marketplace_listing_id}: {str(exc)[:350]}"
                            ),
                        }
                    )
                    continue
                except Exception as exc:
                    errors.append(
                        {
                            "query": query.query_text,
                            "error": (
                                "Candidate detail payload was invalid for "
                                f"{listing_summary.marketplace_listing_id}: {str(exc)[:350]}"
                            ),
                        }
                    )
                    continue
                detailed_listings.append(detailed)
            for listing_input in detailed_listings:
                profile_counts["unique"] += 1
                analyse_with_ai = False
                candidate_listing_id: str | None = None
                with self.database.session() as session:
                    current = session.scalar(
                        select(ChampionRecord)
                        .where(
                            ChampionRecord.profile_id == profile.id,
                            ChampionRecord.listing_id.is_not(None),
                        )
                        .order_by(ChampionRecord.updated_at.desc())
                        .limit(1)
                    )
                    current_cost = current.landed_cost_high if current else None
                    result = ingest_listing(
                        session,
                        listing_input,
                        profile,
                        self.knowledge,
                        champion_cost=current_cost,
                    )
                    candidate_listing_id = result.listing.id
                    analyse_with_ai = (
                        bool(result.created or result.changed_fields)
                        and not result.score.hard_blockers
                        and result.score.overall_candidate_score
                        >= profile.ai_thresholds.classifier_score
                        and self.ai_provider.name not in {"manual", "null"}
                        and self.ai_provider.credential_status == CredentialStatus.CONFIGURED
                    )
                    if result.created:
                        profile_counts["new"] += 1
                        query_new += 1
                    if result.score.jarvis_fit_score >= 50:
                        query_relevant += 1
                    else:
                        query_false += 1
                    is_serious = (
                        result.score.overall_candidate_score
                        >= profile.alert_thresholds.serious_candidate_score
                        and not result.score.hard_blockers
                    )
                    if is_serious:
                        profile_counts["serious"] += 1
                        query_serious += 1
                    score_record = session.scalar(
                        select(CandidateScoreRecord)
                        .where(
                            CandidateScoreRecord.listing_id == result.listing.id,
                            CandidateScoreRecord.profile_id == profile.id,
                        )
                        .order_by(CandidateScoreRecord.created_at.desc())
                        .limit(1)
                    )
                    champion_changed = False
                    challenger = False
                    champion_id: str | None = None
                    if score_record:
                        for champion_category in profile.champion_categories:
                            decision = self.champions.consider(
                                session,
                                result.listing,
                                score_record,
                                profile,
                                champion_category,
                            )
                            challenger = challenger or decision.state.value.endswith("CHALLENGER")
                            champion_changed = champion_changed or decision.changed
                            if decision.champion:
                                champion_id = decision.champion.id
                    if challenger:
                        profile_counts["challengers"] += 1
                        query_challengers += 1
                    if champion_changed:
                        profile_counts["champions"] += 1
                        query_champions += 1
                    if (result.created or result.changed_fields) and (
                        is_serious or champion_changed
                    ):
                        alert_category = (
                            NotificationCategory.NEW_CHAMPION
                            if champion_changed
                            else NotificationCategory.NEW_SERIOUS_CANDIDATE
                        )
                        subject = (
                            "🚨 JARVIS ACQUISITION: NEW CHAMPION"
                            if champion_changed
                            else "JARVIS ACQUISITION CHALLENGER"
                        )
                        saving = None
                        champion_cost_text = str(current_cost) if current_cost is not None else None
                        if current_cost is not None and result.listing.landed_cost_high is not None:
                            saving_value = current_cost - result.listing.landed_cost_high
                            saving = str(max(Decimal("0"), saving_value))
                        body = format_candidate_alert(
                            title=result.listing.title,
                            landed_low=str(result.listing.landed_cost_low)
                            if result.listing.landed_cost_low is not None
                            else None,
                            landed_high=str(result.listing.landed_cost_high)
                            if result.listing.landed_cost_high is not None
                            else None,
                            seller_summary=listing_input.seller.name,
                            champion_cost=champion_cost_text,
                            saving=saving,
                            revision_confidence=None,
                            buy_verdict=result.score.buy_verdict.value,
                            missing=result.score.missing_evidence,
                            dashboard_url=f"{self.public_base_url}/listings/{result.listing.id}",
                        )
                        for provider in self.providers:
                            record = queue_notification(
                                session,
                                category=alert_category,
                                severity="HIGH" if champion_changed else "INFO",
                                listing_id=result.listing.id,
                                champion_id=champion_id,
                                provider=provider.name,
                                subject=subject,
                                body=body,
                                payload={
                                    "source_hash": result.listing.source_hash,
                                    "state": result.listing.candidate_state,
                                },
                                quiet_minutes=self.quiet_minutes,
                            )
                            if record and await deliver_notification(session, record, provider):
                                profile_counts["alerts"] += 1
                    auction_end = listing_input.end_time
                    if auction_end is not None and auction_end.tzinfo is None:
                        auction_end = auction_end.replace(tzinfo=UTC)
                    maximum_bid = result.score.economics.maximum_sensible_bid
                    minutes_remaining = (
                        (auction_end - datetime.now(UTC)).total_seconds() / 60
                        if auction_end is not None
                        else None
                    )
                    auction_interesting = (
                        listing_input.listing_type == ListingType.AUCTION
                        and minutes_remaining is not None
                        and 0
                        <= minutes_remaining
                        <= profile.alert_thresholds.auction_warning_minutes
                        and maximum_bid is not None
                        and listing_input.item_price is not None
                        and listing_input.item_price <= maximum_bid
                        and not result.score.hard_blockers
                    )
                    if auction_interesting:
                        assert auction_end is not None
                        assert maximum_bid is not None
                        assert listing_input.item_price is not None
                        auction_body = (
                            f"{result.listing.title}\nCurrent bid: £{listing_input.item_price}\n"
                            f"Maximum sensible bid: £{maximum_bid}\n"
                            f"Ends: {auction_end.isoformat()}\n"
                            "No bid will be placed by JARVIS.\n\n"
                            f"{self.public_base_url}/listings/{result.listing.id}"
                        )
                        for provider in self.providers:
                            record = queue_notification(
                                session,
                                category=NotificationCategory.AUCTION_ENDING,
                                severity="HIGH",
                                listing_id=result.listing.id,
                                champion_id=champion_id,
                                provider=provider.name,
                                subject="JARVIS ACQUISITION: AUCTION ENDING",
                                body=auction_body,
                                payload={
                                    "source_hash": result.listing.source_hash,
                                    "state": f"{auction_end.isoformat()}:{maximum_bid}",
                                },
                                quiet_minutes=self.quiet_minutes,
                            )
                            if record and await deliver_notification(session, record, provider):
                                profile_counts["alerts"] += 1
                if analyse_with_ai and candidate_listing_id:
                    try:
                        with self.database.session() as session:
                            await analyse_candidate(
                                session, self.ai_provider, candidate_listing_id, profile
                            )
                        summary.api_usage["AI"] = summary.api_usage.get("AI", 0) + 1
                    except AIProviderError as exc:
                        errors.append(
                            {
                                "query": query.query_text,
                                "error": f"AI analysis degraded: {str(exc)[:450]}",
                            }
                        )
                        log.warning(
                            "ai_analysis_failed",
                            listing_id=candidate_listing_id,
                            error=str(exc),
                        )
            with self.database.session() as session:
                stored_query = session.get(SearchQueryRecord, query.id)
                if stored_query:
                    stored_query.times_executed += 1
                    stored_query.results_found += response.total
                    stored_query.unique_listings += query_new
                    stored_query.relevant_candidates += query_relevant
                    stored_query.serious_candidates += query_serious
                    stored_query.champion_challengers += query_challengers
                    stored_query.champions_produced += query_champions
                    stored_query.false_positives += query_false
                    utility = (query_serious * 3 + query_champions * 8 + query_new) / max(
                        response.total, 1
                    )
                    stored_query.learned_weight = max(
                        0.2, min(3.0, stored_query.learned_weight * 0.9 + (0.5 + utility * 5) * 0.1)
                    )
                    stored_query.last_run_at = datetime.now(UTC)
        core_profile = self.profiles.get("jarvis_core_platform")
        if core_profile is not None:
            with self.database.session() as session:
                route_decisions = self.champions.optimise_composite_routes(
                    session,
                    core_profile,
                    self.profiles,
                )
                for decision in route_decisions:
                    if not decision.changed or decision.champion is None:
                        continue
                    profile_counts["champions"] += 1
                    configuration = decision.champion.configuration or {}
                    member_ids = configuration.get(
                        "member_listing_ids", [decision.champion.listing_id]
                    )
                    body = (
                        f"{core_profile.name} / {decision.champion.category}: "
                        f"{configuration.get('route_type', 'LIVE')} route using "
                        f"{len(member_ids)} verified live listing(s). Landed cost: "
                        f"£{decision.champion.landed_cost_low}–"
                        f"£{decision.champion.landed_cost_high}. {decision.reason}\n"
                        "JARVIS has not bid, purchased, or contacted any seller.\n\n"
                        f"{self.public_base_url}/champions"
                    )
                    for provider in self.providers:
                        record = queue_notification(
                            session,
                            category=NotificationCategory.NEW_CHAMPION,
                            severity="HIGH",
                            listing_id=decision.champion.listing_id,
                            champion_id=decision.champion.id,
                            provider=provider.name,
                            subject="🚨 JARVIS ACQUISITION: NEW COMPOSITE CHAMPION",
                            body=body,
                            payload={
                                "source_hash": ":".join(str(value) for value in member_ids),
                                "state": str(decision.champion.landed_cost_high),
                            },
                            quiet_minutes=self.quiet_minutes,
                        )
                        if record and await deliver_notification(session, record, provider):
                            profile_counts["alerts"] += 1
        finished = datetime.now(UTC)
        profile_api_usage = {
            name: count - usage_before.get(name, 0)
            for name, count in summary.api_usage.items()
            if count > usage_before.get(name, 0)
        }
        with self.database.session() as session:
            stored_run = session.get(SearchRunRecord, run_id)
            if stored_run:
                stored_run.status = "DEGRADED" if errors else "COMPLETED"
                stored_run.finished_at = finished
                stored_run.queries_executed = profile_counts["queries"]
                stored_run.results_found = profile_counts["results"]
                stored_run.unique_listings = profile_counts["unique"]
                stored_run.new_listings = profile_counts["new"]
                stored_run.serious_candidates = profile_counts["serious"]
                stored_run.challengers = profile_counts["challengers"]
                stored_run.champion_changes = profile_counts["champions"]
                stored_run.alerts_sent = profile_counts["alerts"]
                stored_run.errors = errors
                stored_run.api_usage = profile_api_usage
                stored_run.summary = {
                    **profile_counts,
                    "champion_ledger": "CHAMPION UPDATED"
                    if profile_counts["champions"]
                    else "CHAMPION UNCHANGED",
                }
        summary.queries_executed += profile_counts["queries"]
        summary.unique_listings += profile_counts["unique"]
        summary.new_listings += profile_counts["new"]
        summary.serious_candidates += profile_counts["serious"]
        summary.new_challengers += profile_counts["challengers"]
        summary.champion_changes += profile_counts["champions"]
        summary.alerts_sent += profile_counts["alerts"]
        summary.errors.extend(error["error"] for error in errors)
        log.info("scan_finished", run_id=run_id, **profile_counts)
