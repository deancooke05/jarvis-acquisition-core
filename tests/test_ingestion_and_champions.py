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
    ChampionRouteMemberRecord,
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


def _cpu_listing(listing_factory, **overrides):
    values = {
        "profile_id": "epyc_rome_cpu",
        "marketplace_listing_id": "verified-epyc-7402",
        "canonical_url": "https://example.com/verified-epyc-7402",
        "title": "AMD EPYC 7402 24-core Rome SP3 production CPU tested",
        "raw_description": (
            "AMD EPYC 7402 production processor. Tested and working. "
            "Seller confirms this is a PSB unlocked CPU."
        ),
        "item_price": Decimal("80"),
        "shipping_cost": Decimal("5"),
    }
    values.update(overrides)
    return listing_factory(**values)


def _ram_listing(listing_factory, **overrides):
    values = {
        "profile_id": "ecc_ddr4_ram",
        "marketplace_listing_id": "verified-ecc-128",
        "canonical_url": "https://example.com/verified-ecc-128",
        "title": "128GB ECC DDR4 RDIMM server memory 4 x 32GB tested",
        "raw_description": "4 x 32GB ECC DDR4 RDIMM modules, tested and working.",
        "item_price": Decimal("110"),
        "shipping_cost": Decimal("5"),
    }
    values.update(overrides)
    return listing_factory(**values)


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
            ChampionCategory.PROFILE_DEFAULT,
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
            ChampionCategory.PROFILE_DEFAULT,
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
            ChampionCategory.PROFILE_DEFAULT,
        )
        assert not decision.changed
        assert decision.state == ChampionState.POTENTIAL_CHALLENGER
        assert "evidence" in decision.reason or "compatibility" in decision.reason


def test_board_only_and_cpu_only_cannot_be_core_bare_platform_champion(
    container, listing_factory
) -> None:
    core = container.profiles["jarvis_core_platform"]
    h11 = container.profiles["h11ssl_rev2"]
    cpu_profile = container.profiles["epyc_rome_cpu"]
    with container.database.session() as session:
        board = ingest_listing(session, listing_factory(), h11, container.knowledge)
        board_decision = container.champions.consider(
            session,
            board.listing,
            _latest_score(session, board.listing.id),
            core,
            ChampionCategory.BARE_PLATFORM,
        )
        assert not board_decision.changed
        assert "does not match" in board_decision.reason

        cpu = ingest_listing(
            session, _cpu_listing(listing_factory), cpu_profile, container.knowledge
        )
        assert not cpu.score.missing_evidence, cpu.score.model_dump(mode="json")
        assert cpu.score.compatibility_confidence_score >= 85, cpu.score.model_dump(mode="json")
        assert cpu.score.risk_score <= 40, cpu.score.model_dump(mode="json")
        cpu_decision = container.champions.consider(
            session,
            cpu.listing,
            _latest_score(session, cpu.listing.id),
            core,
            ChampionCategory.BARE_PLATFORM,
        )
        assert not cpu_decision.changed
        eligible, reasons = container.champions.eligibility(
            cpu.listing,
            _latest_score(session, cpu.listing.id),
            core,
            ChampionCategory.BARE_PLATFORM,
        )
        assert not eligible
        assert "candidate does not match this champion category" in reasons
        assert (
            session.scalar(
                select(ChampionRecord).where(
                    ChampionRecord.profile_id == core.id,
                    ChampionRecord.category == ChampionCategory.BARE_PLATFORM.value,
                )
            )
            is None
        )


def test_live_components_form_bare_and_ecc_composites_that_compete_with_bundle(
    container, listing_factory
) -> None:
    core = container.profiles["jarvis_core_platform"]
    h11 = container.profiles["h11ssl_rev2"]
    cpu_profile = container.profiles["epyc_rome_cpu"]
    ram_profile = container.profiles["ecc_ddr4_ram"]
    with container.database.session() as session:
        board = ingest_listing(session, listing_factory(), h11, container.knowledge)
        cpu = ingest_listing(
            session, _cpu_listing(listing_factory), cpu_profile, container.knowledge
        )
        cpu_eligible, cpu_reasons = container.champions.eligibility(
            cpu.listing,
            _latest_score(session, cpu.listing.id),
            cpu_profile,
            ChampionCategory.PROFILE_DEFAULT,
        )
        assert cpu_eligible, cpu_reasons
        decisions = container.champions.optimise_composite_routes(session, core, container.profiles)
        bare_decision = next(
            decision
            for decision in decisions
            if decision.champion
            and decision.champion.category == ChampionCategory.BARE_PLATFORM.value
        )
        assert bare_decision.changed
        assert bare_decision.champion is not None
        assert bare_decision.champion.configuration["route_type"] == "COMPOSITE"
        assert bare_decision.champion.configuration["static_guidance_used"] is False
        assert bare_decision.champion.landed_cost_low == Decimal("354.50")
        assert bare_decision.champion.landed_cost_high == Decimal("354.50")
        assert set(bare_decision.champion.configuration["member_listing_ids"]) == {
            board.listing.id,
            cpu.listing.id,
        }
        assert (
            session.scalar(
                select(func.count())
                .select_from(ChampionRouteMemberRecord)
                .where(ChampionRouteMemberRecord.champion_id == bare_decision.champion.id)
            )
            == 2
        )

        ram = ingest_listing(
            session, _ram_listing(listing_factory), ram_profile, container.knowledge
        )
        decisions = container.champions.optimise_composite_routes(session, core, container.profiles)
        ecc_decision = next(
            decision
            for decision in decisions
            if decision.champion
            and decision.champion.category == ChampionCategory.PLATFORM_ECC.value
        )
        assert ecc_decision.changed
        assert ecc_decision.champion is not None
        assert ecc_decision.champion.landed_cost_high == Decimal("469.50")
        assert set(ecc_decision.champion.configuration["member_listing_ids"]) == {
            board.listing.id,
            cpu.listing.id,
            ram.listing.id,
        }
        assert (
            session.scalar(
                select(func.count())
                .select_from(ChampionRouteMemberRecord)
                .where(ChampionRouteMemberRecord.champion_id == ecc_decision.champion.id)
            )
            == 3
        )

        expensive_bundle = ingest_listing(
            session,
            listing_factory(
                profile_id=core.id,
                marketplace_listing_id="expensive-live-bundle",
                canonical_url="https://example.com/expensive-live-bundle",
                title="H11SSL-i REV: 2.00 with AMD EPYC 7402 tested bundle",
                raw_description=(
                    "H11SSL-i REV: 2.00 and EPYC 7402 production CPU. Tested working. "
                    "Seller confirms PSB unlocked CPU."
                ),
                item_price=Decimal("430"),
                shipping_cost=Decimal("10"),
            ),
            core,
            container.knowledge,
        )
        expensive_decision = container.champions.consider(
            session,
            expensive_bundle.listing,
            _latest_score(session, expensive_bundle.listing.id),
            core,
            ChampionCategory.BARE_PLATFORM,
        )
        assert not expensive_decision.changed
        assert expensive_decision.champion is not None
        assert expensive_decision.champion.configuration["route_type"] == "COMPOSITE"

        cheap_donor = ingest_listing(
            session,
            listing_factory(
                profile_id=core.id,
                marketplace_listing_id="cheap-live-donor",
                canonical_url="https://example.com/cheap-live-donor",
                title=(
                    "Supermicro AS-1013S-MTR complete server H11SSL-i REV: 2.00 with AMD EPYC 7402"
                ),
                raw_description=(
                    "H11SSL-i REV: 2.00 and EPYC 7402 production CPU. Tested working. "
                    "Seller confirms PSB unlocked CPU."
                ),
                item_price=Decimal("300"),
                shipping_cost=Decimal("10"),
            ),
            core,
            container.knowledge,
        )
        cheap_decision = container.champions.consider(
            session,
            cheap_donor.listing,
            _latest_score(session, cheap_donor.listing.id),
            core,
            ChampionCategory.BARE_PLATFORM,
        )
        assert cheap_decision.changed
        assert cheap_decision.champion is not None
        assert cheap_decision.champion.listing_id == cheap_donor.listing.id
        assert cheap_decision.champion.configuration["route_type"] == "SINGLE_LISTING"
        donor_score = _latest_score(session, cheap_donor.listing.id)
        assert "complete_server" in {
            component["category"] for component in donor_score.component_breakdown["components"]
        }


def test_composite_champion_is_lost_when_one_route_member_ends(container, listing_factory) -> None:
    core = container.profiles["jarvis_core_platform"]
    with container.database.session() as session:
        ingest_listing(
            session,
            listing_factory(),
            container.profiles["h11ssl_rev2"],
            container.knowledge,
        )
        cpu = ingest_listing(
            session,
            _cpu_listing(listing_factory),
            container.profiles["epyc_rome_cpu"],
            container.knowledge,
        )
        decisions = container.champions.optimise_composite_routes(session, core, container.profiles)
        champion = next(
            decision.champion
            for decision in decisions
            if decision.champion
            and decision.champion.category == ChampionCategory.BARE_PLATFORM.value
        )
        assert champion is not None
        cpu.listing.status = ListingStatus.ENDED.value
        decision = container.champions.reconcile(
            session,
            core,
            ChampionCategory.BARE_PLATFORM,
            container.profiles,
        )
        assert decision.changed
        assert decision.champion is not None
        assert decision.champion.listing_id is None
        assert decision.champion.state == ChampionState.HISTORICAL_CHAMPION.value
        assert (
            session.scalar(
                select(func.count())
                .select_from(ChampionRouteMemberRecord)
                .where(ChampionRouteMemberRecord.champion_id == champion.id)
            )
            == 0
        )


def test_ended_champion_is_historical_and_falls_back(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        primary = ingest_listing(session, listing_factory(), profile, container.knowledge)
        decision = container.champions.consider(
            session,
            primary.listing,
            _latest_score(session, primary.listing.id),
            profile,
            ChampionCategory.PROFILE_DEFAULT,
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
        decision = container.champions.reconcile(session, profile, ChampionCategory.PROFILE_DEFAULT)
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
            ChampionCategory.PROFILE_DEFAULT,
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
        decision = container.champions.reconcile(session, h11, ChampionCategory.PROFILE_DEFAULT)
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
            ChampionCategory.PROFILE_DEFAULT,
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
            ChampionCategory.PROFILE_DEFAULT,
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
                ChampionRecord.category == ChampionCategory.PROFILE_DEFAULT.value,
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
            ChampionCategory.PROFILE_DEFAULT,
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

        async def get_item(self, item_id: str, *, profile_id: str | None = None):
            return auction.model_copy(update={"profile_id": profile_id})

    container.scanner.adapter = AuctionAdapter()  # type: ignore[assignment]
    summary = await container.scanner.scan(profile.id)
    assert summary.alerts_sent >= 1
    with container.database.session() as session:
        champion = session.scalar(
            select(ChampionRecord).where(
                ChampionRecord.profile_id == profile.id,
                ChampionRecord.category == ChampionCategory.PROFILE_DEFAULT.value,
            )
        )
        assert champion.listing_id == primary_id
        alert = session.scalar(
            select(NotificationRecord).where(NotificationRecord.category == "AUCTION_ENDING")
        )
        assert alert is not None
        assert "Maximum sensible bid" in alert.body
