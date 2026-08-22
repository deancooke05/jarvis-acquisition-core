from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from jarvis_acquisition_core.economics import calculate_economics
from jarvis_acquisition_core.enums import (
    BuyVerdict,
    ComponentDisposition,
    Condition,
    CostConfidence,
    DealVerdict,
    JarvisVerdict,
    ListingType,
    Marketplace,
)
from jarvis_acquisition_core.parser import parse_listing
from jarvis_acquisition_core.schemas import DeclaredComponentInput, SellerInput
from jarvis_acquisition_core.scoring import score_candidate


def evaluate(container, listing):
    profile = container.profiles[listing.profile_id]
    parsed = parse_listing(listing, profile, container.knowledge)
    economics = calculate_economics(listing, parsed, profile)
    return parsed, economics, score_candidate(listing, parsed, economics, profile)


def test_cheap_h11_rev1_is_blocked_for_rome(container, listing_factory) -> None:
    listing = listing_factory(
        title="H11SSL-i Rev 1.01 cheap",
        raw_description="REV: 1.01 tested working",
        item_price=Decimal("80"),
    )
    _, _, score = evaluate(container, listing)
    assert "WRONG_BOARD_REVISION" in score.hard_blockers
    assert score.buy_verdict == BuyVerdict.PASS
    assert score.jarvis_verdict == JarvisVerdict.INCOMPATIBLE


def test_verified_h11_rev2_is_strong_candidate(container, listing_factory) -> None:
    parsed, economics, score = evaluate(container, listing_factory())
    assert parsed.hard_facts["revision"] == "2.00"
    assert economics.landed_cost.low == Decimal("269.50")
    assert economics.landed_cost.confidence == CostConfidence.KNOWN
    assert not score.hard_blockers
    assert score.buy_verdict in {BuyVerdict.BUY, BuyVerdict.STRONG_BUY, BuyVerdict.NEGOTIATE}
    assert score.jarvis_fit_score >= 70


def test_unknown_revision_low_feedback_waits_for_evidence(container, listing_factory) -> None:
    listing = listing_factory(
        title="H11SSL-i motherboard",
        raw_description="Untested board, no close PCB photo",
        item_price=Decimal("180"),
        seller=SellerInput(
            marketplace_seller_id="new",
            name="New seller",
            feedback_percentage=100,
            feedback_count=2,
        ),
        condition=Condition.UNKNOWN,
        returns="No returns",
    )
    parsed, _, score = evaluate(container, listing)
    assert "REVISION_UNKNOWN" in parsed.risk_flags
    assert score.buy_verdict == BuyVerdict.WATCH
    assert "revision" in score.missing_evidence


def test_complete_donor_server_uses_equivalent_build(container, listing_factory) -> None:
    listing = listing_factory(
        profile_id="jarvis_core_platform",
        title="AS-1013S-MTR H11SSL-i Rev2 EPYC 7402 128GB ECC",
        raw_description=(
            "Complete tested working AS-1013S-MTR with H11SSL-i REV: 2.00, "
            "EPYC 7402, 4 x 32GB DDR4 ECC RDIMM, HBA and redundant PSU."
        ),
        item_price=Decimal("450"),
        shipping_cost=Decimal("30"),
    )
    parsed, economics, _ = evaluate(container, listing)
    categories = {component.category for component in parsed.components}
    assert {"complete_server", "motherboard", "cpu", "ram"} <= categories
    assert economics.reusable_value.low is not None
    assert economics.equivalent_build_cost.low is not None
    assert "motherboard" not in economics.missing_items


def test_parser_covers_extended_server_component_classes(container, listing_factory) -> None:
    listing = listing_factory(
        profile_id="jarvis_core_platform",
        title="Dell Precision 7920 workstation with 4U rackmount server chassis",
        raw_description=(
            "Tested 12-bay hot-swap CSE-846 with full-height PCIe, 1200W server PSU, "
            "SP3 CPU cooler, Intel X520-DA2 SFP+ 10GbE NIC, LSI 9300-8i IT mode HBA, "
            "BPN-SAS2-846EL1 backplane, 12 drive caddies and 1TB NVMe SSD."
        ),
    )
    parsed, _, _ = evaluate(container, listing)
    by_category = {component.category: component for component in parsed.components}
    assert {
        "workstation",
        "chassis",
        "psu",
        "cooler",
        "nic",
        "hba",
        "backplane",
        "drive_caddy",
        "storage",
    } <= set(by_category)
    assert by_category["chassis"].specifications["drive_bays"] == 12
    assert by_category["psu"].specifications["wattage"] == 1200
    assert by_category["nic"].specifications["link_type"] == "SFP+"
    assert by_category["hba"].specifications["firmware_mode"] == "IT"
    assert by_category["drive_caddy"].quantity == 12


def test_declared_component_disposition_drives_donor_values(container, listing_factory) -> None:
    listing = listing_factory(
        profile_id="jarvis_core_platform",
        title="Manually inventoried hardware lot",
        raw_description="Tested working collection lot.",
        included_components=[
            DeclaredComponentInput(
                category="gpu",
                manufacturer="NVIDIA",
                model="Phase-1 GPU",
                disposition=ComponentDisposition.RETAIN,
                conservative_value_gbp=Decimal("180"),
                optimistic_value_gbp=Decimal("220"),
            ),
            DeclaredComponentInput(
                category="chassis",
                model="Unwanted donor chassis",
                disposition=ComponentDisposition.RESELL,
                conservative_value_gbp=Decimal("50"),
                optimistic_value_gbp=Decimal("90"),
            ),
            DeclaredComponentInput(
                category="cable",
                model="Damaged cable",
                disposition=ComponentDisposition.DISCARD,
                conservative_value_gbp=Decimal("0"),
                optimistic_value_gbp=Decimal("0"),
            ),
        ],
    )
    parsed, economics, _ = evaluate(container, listing)
    assert all(component.source == "HUMAN_DECLARED" for component in parsed.components)
    assert economics.reusable_value.low == Decimal("180")
    assert economics.reusable_value.high == Decimal("220")
    assert economics.resale_value.low == Decimal("50")
    assert economics.resale_value.high == Decimal("90")


def test_legacy_bargain_has_good_deal_but_fails_jarvis(container, listing_factory) -> None:
    listing = listing_factory(
        profile_id="jarvis_core_platform",
        title="Z87 board old CPU and DDR3 bundle",
        raw_description="Tested working legacy bundle",
        item_price=Decimal("20"),
        shipping_cost=Decimal("5"),
    )
    _, _, score = evaluate(container, listing)
    assert score.deal_verdict in {DealVerdict.EXCEPTIONAL, DealVerdict.GOOD}
    assert score.jarvis_verdict == JarvisVerdict.INCOMPATIBLE
    assert score.buy_verdict == BuyVerdict.PASS


def test_dell_epyc_vendor_lock_unknown_cannot_be_high_confidence(
    container, listing_factory
) -> None:
    listing = listing_factory(
        profile_id="epyc_rome_cpu",
        title="Dell EPYC 7402 CPU cheap",
        raw_description="Working pull from a Dell server. Vendor lock unknown.",
        item_price=Decimal("20"),
    )
    parsed, _, score = evaluate(container, listing)
    assert "VENDOR_LOCK_UNKNOWN" in parsed.risk_flags
    assert "vendor_lock_status" in score.missing_evidence
    assert score.buy_verdict == BuyVerdict.WATCH


def test_commodity_hba_is_watch_due_to_opportunity_cost(container, listing_factory) -> None:
    listing = listing_factory(
        profile_id="hba",
        title="LSI 9300-8i HBA tested",
        raw_description="LSI 9300-8i tested and working",
        item_price=Decimal("35"),
        shipping_cost=Decimal("3"),
    )
    _, _, score = evaluate(container, listing)
    assert score.opportunity_cost_score < 40
    assert score.buy_verdict in {BuyVerdict.WATCH, BuyVerdict.NEGOTIATE}


def test_high_vram_gpu_is_identified_but_still_needs_evidence(container, listing_factory) -> None:
    listing = listing_factory(
        profile_id="high_vram_nvidia_gpu",
        title="RTX 3090 Ti 24GB tested",
        raw_description="Working card; testing offered.",
        item_price=Decimal("430"),
        shipping_cost=Decimal("15"),
    )
    parsed, _, score = evaluate(container, listing)
    gpu = next(component for component in parsed.components if component.category == "gpu")
    assert gpu.specifications["vram_gb"] == 24
    assert "vram" not in score.missing_evidence
    assert score.jarvis_fit_score >= 70
    assert score.buy_verdict in {BuyVerdict.WATCH, BuyVerdict.BUY, BuyVerdict.STRONG_BUY}


def test_chassis_profile_accepts_parsed_form_factor_and_pcie_height(
    container, listing_factory
) -> None:
    listing = listing_factory(
        profile_id="4u_server_chassis",
        title="4U rackmount server chassis",
        raw_description="Tested 12-bay hot-swap chassis with full-height PCIe slots.",
    )
    _, _, score = evaluate(container, listing)
    assert "form_factor" not in score.missing_evidence
    assert "pcie_height" not in score.missing_evidence


def test_alibaba_cooler_variant_is_not_motherboard_price(container, listing_factory) -> None:
    listing = listing_factory(
        marketplace=Marketplace.ALIBABA,
        title="H11SSL bundle £70",
        raw_description="Selected variant is cooler only. MOQ 5. Motherboard sample price differs.",
        item_price=Decimal("70"),
        shipping_cost=None,
        item_location="China",
    )
    parsed, economics, score = evaluate(container, listing)
    assert "VARIANT_PRICE_CONFUSION" in parsed.risk_flags
    assert "PRICE_DOES_NOT_IDENTIFY_SELECTED_HARDWARE" in score.hard_blockers
    assert economics.landed_cost.confidence == CostConfidence.UNKNOWN
    assert score.buy_verdict == BuyVerdict.PASS


def test_auction_maximum_sensible_bid(container, listing_factory) -> None:
    listing = listing_factory(
        item_price=Decimal("200"),
        shipping_cost=Decimal("30"),
        listing_type=ListingType.AUCTION,
        end_time=datetime.now(UTC) + timedelta(days=1),
    )
    profile = container.profiles["h11ssl_rev2"]
    parsed = parse_listing(listing, profile, container.knowledge)
    economics = calculate_economics(
        listing,
        parsed,
        profile,
        champion_cost=Decimal("300"),
        desired_auction_saving=Decimal("20"),
    )
    assert economics.maximum_sensible_bid == Decimal("250")


def test_unknown_shipping_is_never_zero(container, listing_factory) -> None:
    listing = listing_factory(shipping_cost=None, shipping_explicit_free=False)
    _, economics, _ = evaluate(container, listing)
    assert economics.landed_cost.confidence == CostConfidence.UNKNOWN
    assert economics.landed_cost.low is None
    assert any("Shipping is unknown" in assumption for assumption in economics.assumptions)


def test_power_efficiency_and_noise_do_not_change_score(container, listing_factory) -> None:
    base = listing_factory()
    noisy = listing_factory(
        marketplace_listing_id="noisy",
        raw_description=base.raw_description + " Very noisy and power inefficient.",
    )
    assert (
        evaluate(container, base)[2].overall_candidate_score
        == evaluate(container, noisy)[2].overall_candidate_score
    )


def test_stale_listing_cannot_receive_buy_recommendation(container, listing_factory) -> None:
    listing = listing_factory(last_verified=datetime.now(UTC) - timedelta(days=2))
    score = evaluate(container, listing)[2]
    assert score.buy_verdict == BuyVerdict.WATCH
    assert "availability_freshness" in score.missing_evidence
