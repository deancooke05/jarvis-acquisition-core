from __future__ import annotations

import re
from decimal import Decimal

from .enums import ComponentDisposition, CostConfidence, ListingType
from .schemas import EconomicsResult, ListingInput, MoneyEstimate, ParsedListing, SearchProfile

ZERO = Decimal("0")


def _add_estimates(*estimates: MoneyEstimate) -> MoneyEstimate:
    if any(estimate.low is None for estimate in estimates):
        return MoneyEstimate(confidence=CostConfidence.UNKNOWN)
    low = sum((estimate.low or ZERO for estimate in estimates), ZERO)
    high = None
    if all(estimate.high is not None for estimate in estimates):
        high = sum((estimate.high or ZERO for estimate in estimates), ZERO)
    confidence = CostConfidence.KNOWN
    if any(estimate.confidence == CostConfidence.UNKNOWN for estimate in estimates):
        confidence = CostConfidence.UNKNOWN
    elif any(estimate.confidence == CostConfidence.RANGE for estimate in estimates):
        confidence = CostConfidence.RANGE
    elif any(estimate.confidence == CostConfidence.ESTIMATED for estimate in estimates):
        confidence = CostConfidence.ESTIMATED
    return MoneyEstimate(low=low, high=high, confidence=confidence)


def _subtract_floor(base: MoneyEstimate, deduction: MoneyEstimate) -> MoneyEstimate:
    if base.low is None:
        return MoneyEstimate(confidence=CostConfidence.UNKNOWN)
    deduction_low = deduction.low or ZERO
    deduction_high = deduction.high if deduction.high is not None else deduction_low
    base_high = base.high if base.high is not None else base.low
    return MoneyEstimate(
        low=max(ZERO, base.low - deduction_high),
        high=max(ZERO, base_high - deduction_low),
        confidence=(
            CostConfidence.RANGE
            if base.high is not None or deduction.high is not None
            else base.confidence
        ),
    )


def _component_categories(parsed: ParsedListing) -> set[str]:
    return {component.category for component in parsed.components}


def _guidance(profile: SearchProfile, *keys: str) -> MoneyEstimate:
    for key in keys:
        if key in profile.price_guidance:
            return profile.price_guidance[key]
    return MoneyEstimate(confidence=CostConfidence.UNKNOWN)


def _original_price(listing: ListingInput) -> MoneyEstimate:
    if listing.item_price is None:
        return MoneyEstimate(currency=listing.currency, confidence=CostConfidence.UNKNOWN)
    if listing.currency == "GBP":
        return MoneyEstimate(
            low=listing.item_price,
            high=listing.item_price,
            currency="GBP",
            confidence=CostConfidence.KNOWN,
            source="marketplace",
        )
    if listing.exchange_rate is None:
        return MoneyEstimate(currency="GBP", confidence=CostConfidence.UNKNOWN)
    converted = (listing.item_price * listing.exchange_rate).quantize(Decimal("0.01"))
    return MoneyEstimate(
        low=converted,
        high=converted,
        currency="GBP",
        confidence=CostConfidence.ESTIMATED,
        source=listing.exchange_rate_source,
        as_of=listing.exchange_rate_at,
    )


def calculate_economics(
    listing: ListingInput,
    parsed: ParsedListing,
    profile: SearchProfile,
    *,
    champion_cost: Decimal | None = None,
    desired_auction_saving: Decimal = Decimal("20"),
) -> EconomicsResult:
    assumptions: list[str] = []
    original = _original_price(listing)
    shipping = MoneyEstimate(confidence=CostConfidence.UNKNOWN)
    if listing.shipping_explicit_free:
        shipping = MoneyEstimate(
            low=ZERO, high=ZERO, confidence=CostConfidence.KNOWN, source="explicit free shipping"
        )
    elif listing.shipping_cost is not None:
        shipping = MoneyEstimate(
            low=listing.shipping_cost,
            high=listing.shipping_cost,
            confidence=CostConfidence.KNOWN,
            source="marketplace",
        )
    else:
        assumptions.append("Shipping is unknown and is not treated as zero.")

    domestic = bool(
        listing.item_location
        and re.search(r"(?i)(?:\bunited kingdom\b|\bGB\b|\bUK\b)", listing.item_location)
    )
    import_cost = MoneyEstimate(low=ZERO, high=ZERO, confidence=CostConfidence.KNOWN)
    tax_cost = MoneyEstimate(low=ZERO, high=ZERO, confidence=CostConfidence.KNOWN)
    if listing.import_estimate_low is not None:
        import_cost = MoneyEstimate(
            low=listing.import_estimate_low,
            high=listing.import_estimate_high or listing.import_estimate_low,
            confidence=CostConfidence.ESTIMATED,
        )
    elif not domestic and listing.item_location:
        import_cost = MoneyEstimate(confidence=CostConfidence.UNKNOWN)
        assumptions.append("Import cost is unknown and is not treated as zero.")
    if listing.tax_estimate_low is not None:
        tax_cost = MoneyEstimate(
            low=listing.tax_estimate_low,
            high=listing.tax_estimate_high or listing.tax_estimate_low,
            confidence=CostConfidence.ESTIMATED,
        )
    elif not domestic and listing.item_location:
        tax_cost = MoneyEstimate(confidence=CostConfidence.UNKNOWN)
        assumptions.append("Import tax/VAT is unknown and is not treated as zero.")
    landed = _add_estimates(original, shipping, import_cost, tax_cost)

    categories = _component_categories(parsed)
    included = sorted(categories)
    reusable_low = ZERO
    reusable_high = ZERO
    resale_low = ZERO
    resale_high = ZERO
    category_guidance = {
        "motherboard": ("motherboard",),
        "cpu": ("cpu",),
        "ram": ("ecc_ram_128gb", "ram"),
        "gpu": ("gpu", "phase1_gpu"),
        "hba": ("hba",),
        "complete_server": ("chassis",),
    }
    reusable_known = False
    resale_known = False
    for category in categories:
        category_components = [
            component for component in parsed.components if component.category == category
        ]
        explicit_values = [
            component
            for component in category_components
            if component.conservative_value_gbp is not None
        ]
        if explicit_values:
            for component in explicit_values:
                low = component.conservative_value_gbp or ZERO
                high = component.optimistic_value_gbp or low
                if component.disposition == ComponentDisposition.RESELL:
                    resale_known = True
                    resale_low += low
                    resale_high += high
                elif component.disposition != ComponentDisposition.DISCARD:
                    reusable_known = True
                    reusable_low += low
                    reusable_high += high
            continue
        if any(
            component.source == "HUMAN_DECLARED"
            and component.disposition in {ComponentDisposition.RESELL, ComponentDisposition.DISCARD}
            for component in category_components
        ):
            continue
        estimate = _guidance(profile, *category_guidance.get(category, (category,)))
        if estimate.low is not None:
            reusable_known = True
            reusable_low += estimate.low
            reusable_high += estimate.high or estimate.low
    reusable = MoneyEstimate(
        low=reusable_low if reusable_known else None,
        high=reusable_high if reusable_known else None,
        confidence=CostConfidence.ESTIMATED if reusable_known else CostConfidence.UNKNOWN,
        source="declared component values and profile guidance",
    )

    resale = MoneyEstimate(
        low=resale_low if resale_known else None,
        high=resale_high if resale_known else None,
        confidence=CostConfidence.RANGE if resale_known else CostConfidence.UNKNOWN,
        source="declared component liquidation range" if resale_known else None,
    )
    # Without declared values, donor liquidation stays deliberately conservative.
    if not resale_known and "complete_server" in categories:
        chassis = _guidance(profile, "chassis")
        if chassis.low is not None:
            resale = MoneyEstimate(
                low=(chassis.low * Decimal("0.35")).quantize(Decimal("0.01")),
                high=((chassis.high or chassis.low) * Decimal("0.55")).quantize(Decimal("0.01")),
                confidence=CostConfidence.ESTIMATED,
                source="conservative donor liquidation fraction",
            )

    requirement_mapping = {
        "motherboard": ("motherboard",),
        "cpu": ("cpu",),
        "ecc_ram": ("ram",),
        "cpu_cooler": ("cooler",),
        "4u_chassis": ("complete_server", "chassis"),
        "psu": ("psu",),
        "boot_ssd": ("storage",),
        "phase1_cuda_gpu": ("gpu",),
        "hba": ("hba",),
        "10gbe_nic": ("nic",),
    }
    guidance_mapping = {
        "motherboard": ("motherboard",),
        "cpu": ("cpu",),
        "ecc_ram": ("ecc_ram_128gb", "ram"),
        "cpu_cooler": ("cooler",),
        "4u_chassis": ("chassis",),
        "psu": ("psu",),
        "boot_ssd": ("boot_ssd",),
        "phase1_cuda_gpu": ("phase1_gpu", "gpu"),
        "hba": ("hba",),
        "10gbe_nic": ("10gbe_nic",),
    }
    missing: list[str] = []
    completion_parts: list[MoneyEstimate] = []
    final_parts: list[MoneyEstimate] = []
    for requirement in profile.build_requirements:
        present_categories = requirement_mapping.get(requirement.category, (requirement.category,))
        present = any(category in categories for category in present_categories)
        if not present:
            missing.append(requirement.category)
            estimate = requirement.estimated_cost
            if estimate.low is None:
                estimate = _guidance(profile, *guidance_mapping.get(requirement.category, ()))
            if requirement.status == "REQUIRED":
                completion_parts.append(estimate)
            if requirement.status in {"REQUIRED", "OPTIONAL", "DEFERRED"}:
                final_parts.append(estimate)
    completion = (
        _add_estimates(*completion_parts)
        if completion_parts
        else MoneyEstimate(low=ZERO, high=ZERO, confidence=CostConfidence.KNOWN)
    )
    final_completion = (
        _add_estimates(*final_parts)
        if final_parts
        else MoneyEstimate(low=ZERO, high=ZERO, confidence=CostConfidence.KNOWN)
    )
    equivalent = _subtract_floor(_add_estimates(landed, completion), resale)
    jarvis_ready = equivalent
    final_cost = _subtract_floor(_add_estimates(landed, final_completion), resale)

    bare_platform = MoneyEstimate(confidence=CostConfidence.UNKNOWN)
    if {"motherboard", "cpu"}.issubset(categories):
        bare_platform = landed
    elif "motherboard" in categories:
        bare_platform = _add_estimates(landed, _guidance(profile, "cpu"))
    elif "cpu" in categories:
        bare_platform = _add_estimates(landed, _guidance(profile, "motherboard"))

    as_listed_net = _subtract_floor(landed, resale)
    maximum_bid = None
    if listing.listing_type == ListingType.AUCTION and champion_cost is not None:
        non_bid_cost = ZERO
        for estimate in (shipping, import_cost, tax_cost):
            if estimate.high is None:
                non_bid_cost = Decimal("NaN")
                break
            non_bid_cost += estimate.high
        if not non_bid_cost.is_nan():
            maximum_bid = max(ZERO, champion_cost - non_bid_cost - desired_auction_saving)

    return EconomicsResult(
        original_price=original,
        landed_cost=landed,
        reusable_value=reusable,
        resale_value=resale,
        completion_cost=completion,
        bare_platform_cost=bare_platform,
        as_listed_net_cost=as_listed_net,
        equivalent_build_cost=equivalent,
        jarvis_ready_cost=jarvis_ready,
        final_jarvis_core_cost=final_cost,
        maximum_sensible_bid=maximum_bid,
        missing_items=missing,
        included_items=included,
        assumptions=assumptions,
    )
