from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from jarvis_acquisition_core.enums import (
    ChampionCategory,
    ChampionState,
    ComponentDisposition,
    CredentialStatus,
    ListingStatus,
    ListingType,
    Marketplace,
)
from jarvis_acquisition_core.marketplaces.base import (
    MarketplaceItemUnavailable,
    SearchResponse,
)
from jarvis_acquisition_core.models import (
    CandidateScoreRecord,
    ChampionHistoryRecord,
    ChampionRecord,
    ListingComponentRecord,
    ListingEventRecord,
    ListingProfileMatchRecord,
    ListingRecord,
    NotificationRecord,
)
from jarvis_acquisition_core.schemas import DeclaredComponentInput
from jarvis_acquisition_core.services.ingestion import ingest_listing


def _latest_score(session, listing_id: str) -> CandidateScoreRecord:
    score = session.scalar(
        select(CandidateScoreRecord)
        .where(CandidateScoreRecord.listing_id == listing_id)
        .order_by(CandidateScoreRecord.created_at.desc())
        .limit(1)
    )
    assert score is not None
    return score


def test_ingestion_dedupes_item_id_and_tracks_price_history(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    first = listing_factory(raw_description="<b>REV: 2.00</b> tested working")
    with container.database.session() as session:
        initial = ingest_listing(session, first, profile, container.knowledge)
        listing_id = initial.listing.id
        assert initial.created
        assert initial.listing.raw_description.startswith("<b>")
        assert "<b>" not in initial.listing.normalized_description
    second = listing_factory(item_price=Decimal("240"))
    with container.database.session() as session:
        updated = ingest_listing(session, second, profile, container.knowledge)
        assert not updated.created
        assert updated.listing.id == listing_id
        assert "item_price" in updated.changed_fields
    with container.database.session() as session:
        count = session.scalar(select(func.count()).select_from(ListingRecord))
        events = session.scalars(
            select(ListingEventRecord).where(ListingEventRecord.listing_id == listing_id)
        ).all()
        assert count == 1
        assert {event.event_type for event in events} >= {"DISCOVERED", "PRICE_CHANGED"}


def test_same_listing_through_repeat_query_does_not_duplicate(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        ingest_listing(session, listing_factory(), profile, container.knowledge)
        ingest_listing(session, listing_factory(), profile, container.knowledge)
    with container.database.session() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == 1


def test_cross_profile_match_and_possible_relist_are_preserved(container, listing_factory) -> None:
    h11 = container.profiles["h11ssl_rev2"]
    core = container.profiles["jarvis_core_platform"]
    original = listing_factory()
    with container.database.session() as session:
        first = ingest_listing(session, original, h11, container.knowledge)
        ingest_listing(
            session, original.model_copy(update={"profile_id": core.id}), core, container.knowledge
        )
        matches = session.scalars(
            select(ListingProfileMatchRecord.profile_id).where(
                ListingProfileMatchRecord.listing_id == first.listing.id
            )
        ).all()
        assert set(matches) == {h11.id, core.id}
    relist = type(original).model_validate(
        {
            **original.model_dump(mode="python"),
            "marketplace_listing_id": "same-stock-new-id",
            "canonical_url": "https://example.com/same-stock-new-id",
        }
    )
    with container.database.session() as session:
        result = ingest_listing(session, relist, h11, container.knowledge)
        assert "POSSIBLE_RELIST" in result.listing.risk_flags
        events = session.scalars(
            select(ListingEventRecord.event_type).where(
                ListingEventRecord.listing_id == result.listing.id
            )
        ).all()
        assert "POSSIBLE_RELIST" in events


def test_declared_components_persist_disposition_and_value(container, listing_factory) -> None:
    profile = container.profiles["jarvis_core_platform"]
    listing = listing_factory(
        profile_id=profile.id,
        marketplace_listing_id="declared-component",
        canonical_url="https://example.com/declared-component",
        included_components=[
            DeclaredComponentInput(
                category="hba",
                manufacturer="Broadcom",
                model="9300-8i",
                disposition=ComponentDisposition.RESELL,
                conservative_value_gbp=Decimal("25"),
                optimistic_value_gbp=Decimal("40"),
            )
        ],
    )
    with container.database.session() as session:
        result = ingest_listing(session, listing, profile, container.knowledge)
        link = session.scalar(
            select(ListingComponentRecord).where(
                ListingComponentRecord.listing_id == result.listing.id,
                ListingComponentRecord.disposition == ComponentDisposition.RESELL.value,
            )
        )
        assert link is not None
        assert link.disposition == ComponentDisposition.RESELL.value
        assert link.conservative_value == Decimal("25")
        assert link.optimistic_value == Decimal("40")


def test_verified_candidate_becomes_champion_and_worse_one_does_not(
    container, listing_factory
) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        result = ingest_listing(session, listing_factory(), profile, container.knowledge)
        decision = container.champions.consider(
            session,
            result.listing,
            _latest_score(session, result.listing.id),
            profile,
            ChampionCategory.BARE_PLATFORM,
        )
        assert decision.changed
        assert decision.state == ChampionState.ACTIVE_CHAMPION
        champion_id = decision.champion.id
        first_listing_id = result.listing.id
    worse = listing_factory(
        marketplace_listing_id="worse",
        canonical_url="https://example.com/worse",
        item_price=Decimal("340"),
    )
    with container.database.session() as session:
        result = ingest_listing(session, worse, profile, container.knowledge)
        decision = container.champions.consider(
            session,
            result.listing,
            _latest_score(session, result.listing.id),
            profile,
            ChampionCategory.BARE_PLATFORM,
        )
        assert not decision.changed
        assert "CHAMPION UNCHANGED" in decision.reason
        champion = session.get(type(decision.champion), champion_id)
        assert champion.listing_id == first_listing_id


def test_better_but_uncertain_listing_stays_potential_challenger(
    container, listing_factory
) -> None:
    profile = container.profiles["h11ssl_rev2"]
    uncertain = listing_factory(
        title="H11SSL-i board",
        raw_description="No revision photo. Untested.",
        item_price=Decimal("100"),
    )
    with container.database.session() as session:
        result = ingest_listing(session, uncertain, profile, container.knowledge)
        decision = container.champions.consider(
            session,
            result.listing,
            _latest_score(session, result.listing.id),
            profile,
            ChampionCategory.BARE_PLATFORM,
        )
        assert not decision.changed
        assert decision.state == ChampionState.POTENTIAL_CHALLENGER
        assert "evidence" in decision.reason or "compatibility" in decision.reason


def test_ended_champion_is_historical_and_falls_back(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        primary = ingest_listing(session, listing_factory(), profile, container.knowledge)
        decision = container.champions.consider(
            session,
            primary.listing,
            _latest_score(session, primary.listing.id),
            profile,
            ChampionCategory.BARE_PLATFORM,
        )
        assert decision.changed
        primary_id = primary.listing.id
    fallback_input = listing_factory(
        marketplace_listing_id="fallback",
        canonical_url="https://example.com/fallback",
        item_price=Decimal("280"),
    )
    with container.database.session() as session:
        fallback = ingest_listing(session, fallback_input, profile, container.knowledge)
        fallback_id = fallback.listing.id
    with container.database.session() as session:
        primary_record = session.get(ListingRecord, primary_id)
        primary_record.status = ListingStatus.ENDED.value
        decision = container.champions.reconcile(session, profile, ChampionCategory.BARE_PLATFORM)
        assert decision.changed
        assert decision.champion.listing_id == fallback_id
        assert session.scalar(select(func.count()).select_from(ChampionHistoryRecord)) == 1


def test_champion_fallback_uses_cross_profile_match(container, listing_factory) -> None:
    h11 = container.profiles["h11ssl_rev2"]
    core = container.profiles["jarvis_core_platform"]
    with container.database.session() as session:
        primary = ingest_listing(session, listing_factory(), h11, container.knowledge)
        assert container.champions.consider(
            session,
            primary.listing,
            _latest_score(session, primary.listing.id),
            h11,
            ChampionCategory.BARE_PLATFORM,
        ).changed
        primary_id = primary.listing.id
    fallback_input = listing_factory(
        profile_id=core.id,
        marketplace_listing_id="cross-profile-fallback",
        canonical_url="https://example.com/cross-profile-fallback",
        item_price=Decimal("280"),
    )
    with container.database.session() as session:
        fallback = ingest_listing(session, fallback_input, core, container.knowledge)
        fallback = ingest_listing(
            session,
            fallback_input.model_copy(update={"profile_id": h11.id}),
            h11,
            container.knowledge,
        )
        ingest_listing(session, fallback_input, core, container.knowledge)
        assert fallback.listing.profile_id == core.id
        fallback_id = fallback.listing.id
    with container.database.session() as session:
        primary_record = session.get(ListingRecord, primary_id)
        primary_record.status = ListingStatus.ENDED.value
        decision = container.champions.reconcile(session, h11, ChampionCategory.BARE_PLATFORM)
        assert decision.changed
        assert decision.champion is not None
        assert decision.champion.listing_id == fallback_id
        selected_score = session.get(CandidateScoreRecord, decision.champion.score_id)
        assert selected_score.profile_id == h11.id


def test_stale_candidate_is_not_champion(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    stale = listing_factory(last_verified=datetime.now(UTC) - timedelta(days=3))
    with container.database.session() as session:
        result = ingest_listing(session, stale, profile, container.knowledge)
        decision = container.champions.consider(
            session,
            result.listing,
            _latest_score(session, result.listing.id),
            profile,
            ChampionCategory.BARE_PLATFORM,
        )
        assert not decision.changed
        assert "stale" in decision.reason


def test_vendor_lock_unknown_donor_cannot_champion(container, listing_factory) -> None:
    profile = container.profiles["jarvis_core_platform"]
    donor = listing_factory(
        profile_id=profile.id,
        title="AS-1013S-MTR H11SSL-i REV: 2.00 EPYC 7402 128GB",
        raw_description="Tested working H11SSL-i REV: 2.00 EPYC 7402 4 x 32GB DDR4 ECC RDIMM",
        item_price=Decimal("450"),
        shipping_cost=Decimal("30"),
    )
    with container.database.session() as session:
        result = ingest_listing(session, donor, profile, container.knowledge)
        decision = container.champions.consider(
            session,
            result.listing,
            _latest_score(session, result.listing.id),
            profile,
            ChampionCategory.COMPLETE_DONOR_SERVER,
        )
        assert not decision.changed
        assert "vendor-lock" in decision.reason


@pytest.mark.asyncio
async def test_scan_reverifies_lost_ebay_champion_and_activates_fallback(
    container, listing_factory
) -> None:
    profile = container.profiles["h11ssl_rev2"]
    primary_input = listing_factory(
        marketplace=Marketplace.EBAY_UK,
        marketplace_listing_id="v1|lost|0",
        canonical_url="https://www.ebay.co.uk/itm/111",
        item_price=Decimal("250"),
    )
    with container.database.session() as session:
        primary = ingest_listing(session, primary_input, profile, container.knowledge)
        decision = container.champions.consider(
            session,
            primary.listing,
            _latest_score(session, primary.listing.id),
            profile,
            ChampionCategory.BARE_PLATFORM,
        )
        assert decision.changed
    fallback_input = listing_factory(
        marketplace_listing_id="live-fallback",
        canonical_url="https://example.com/live-fallback",
        item_price=Decimal("280"),
    )
    with container.database.session() as session:
        fallback = ingest_listing(session, fallback_input, profile, container.knowledge)
        fallback_id = fallback.listing.id

    class UnavailableAdapter:
        name = "EBAY_UK"
        credential_status = CredentialStatus.CONFIGURED

        async def get_item(self, item_id: str, *, profile_id: str | None = None):
            raise MarketplaceItemUnavailable("ended")

        async def search(self, request):
            return SearchResponse(listings=[], total=0)

    container.scanner.adapter = UnavailableAdapter()  # type: ignore[assignment]
    summary = await container.scanner.scan(profile.id)
    assert summary.champion_changes >= 1
    with container.database.session() as session:
        champion = session.scalar(
            select(ChampionRecord).where(
                ChampionRecord.profile_id == profile.id,
                ChampionRecord.category == ChampionCategory.BARE_PLATFORM.value,
            )
        )
        assert champion.listing_id == fallback_id


@pytest.mark.asyncio
async def test_ending_auction_alerts_below_max_bid_without_becoming_champion(
    container, listing_factory
) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        primary = ingest_listing(session, listing_factory(), profile, container.knowledge)
        assert container.champions.consider(
            session,
            primary.listing,
            _latest_score(session, primary.listing.id),
            profile,
            ChampionCategory.BARE_PLATFORM,
        ).changed
        primary_id = primary.listing.id
    auction = listing_factory(
        marketplace_listing_id="ending-auction",
        canonical_url="https://example.com/ending-auction",
        item_price=Decimal("200"),
        shipping_cost=Decimal("30"),
        listing_type=ListingType.AUCTION,
        end_time=datetime.now(UTC) + timedelta(minutes=60),
    )

    class AuctionAdapter:
        name = "fixture-marketplace"
        credential_status = CredentialStatus.CONFIGURED

        async def search(self, request):
            return SearchResponse(listings=[auction], total=1)

    container.scanner.adapter = AuctionAdapter()  # type: ignore[assignment]
    summary = await container.scanner.scan(profile.id)
    assert summary.alerts_sent >= 1
    with container.database.session() as session:
        champion = session.scalar(
            select(ChampionRecord).where(
                ChampionRecord.profile_id == profile.id,
                ChampionRecord.category == ChampionCategory.BARE_PLATFORM.value,
            )
        )
        assert champion.listing_id == primary_id
        alert = session.scalar(
            select(NotificationRecord).where(NotificationRecord.category == "AUCTION_ENDING")
        )
        assert alert is not None
        assert "Maximum sensible bid" in alert.body
