from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from .enums import (
    BuyVerdict,
    CandidateState,
    DealVerdict,
    JarvisVerdict,
    VendorLockStatus,
)
from .schemas import EconomicsResult, ListingInput, ParsedListing, ScoreResult, SearchProfile

SCORING_VERSION = "1.0.0"

_RISK_WEIGHTS = {
    "EXTERNAL_PAYMENT_REQUEST": 100,
    "VARIANT_PRICE_CONFUSION": 70,
    "BROKEN_OR_PARTS": 65,
    "VENDOR_LOCK_RISK": 60,
    "REVISION_UNKNOWN": 20,
    "VENDOR_LOCK_UNKNOWN": 22,
    "OEM_CPU_VENDOR_LOCK_CAUTION": 15,
    "VERY_NEW_SELLER": 25,
    "LOW_FEEDBACK": 12,
    "NO_RETURNS": 10,
    "STOCK_PHOTOS_ONLY": 18,
    "MOQ": 35,
    "SHIPPING_UNKNOWN": 15,
    "IMPORT_UNKNOWN": 15,
    "CONDITION_UNKNOWN": 12,
    "NO_TESTING_EVIDENCE": 15,
    "ES_QS_SILICON": 55,
    "SUSPICIOUSLY_LOW_PRICE": 8,
    "STALE_AVAILABILITY": 20,
    "HUMAN_SUSPICIOUS_SELLER": 45,
}


def _clamp(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 2)


def _price_deal_score(
    listing: ListingInput, profile: SearchProfile, economics: EconomicsResult
) -> float:
    if economics.landed_cost.low is None:
        return 35.0
    keys = (profile.category, "motherboard", "cpu", "gpu", "hba")
    guidance = next(
        (profile.price_guidance[key] for key in keys if key in profile.price_guidance), None
    )
    if guidance is None or guidance.high is None or guidance.low is None:
        return 55.0
    price = economics.landed_cost.low
    midpoint = (guidance.low + guidance.high) / Decimal("2")
    if midpoint == 0:
        return 50.0
    ratio = float(price / midpoint)
    if ratio <= 0.6:
        return 95.0
    if ratio <= 0.8:
        return 82.0
    if ratio <= 1.0:
        return 68.0
    if ratio <= 1.2:
        return 50.0
    return 25.0


def score_candidate(
    listing: ListingInput,
    parsed: ParsedListing,
    economics: EconomicsResult,
    profile: SearchProfile,
) -> ScoreResult:
    components = {component.category for component in parsed.components}
    models = {component.model for component in parsed.components if component.model}
    hard_blockers: list[str] = []
    missing: list[str] = []
    explanations: list[str] = []

    verified = listing.last_verified
    if verified is not None and verified.tzinfo is None:
        verified = verified.replace(tzinfo=UTC)
    availability_stale = verified is None or verified < datetime.now(UTC) - timedelta(
        hours=profile.listing_freshness_hours
    )
    if availability_stale:
        missing.append("availability_freshness")
        explanations.append("Availability has not been verified within the configured window.")

    revision = str(parsed.hard_facts.get("revision", ""))
    if (
        "H11SSL-i" in models
        and revision.startswith("1")
        and (
            profile.id in {"jarvis_core_platform", "h11ssl_rev2"}
            or "epyc_7002_support" in profile.required_capabilities
        )
    ):
        hard_blockers.append("WRONG_BOARD_REVISION")
        explanations.append("H11SSL-i Rev1 is incompatible with the Rome target.")
    if (
        "H11SSL-i" in models
        and not revision
        and profile.id
        in {
            "jarvis_core_platform",
            "h11ssl_rev2",
        }
    ):
        missing.append("revision")
        explanations.append("H11SSL-i revision is not adequately evidenced.")
    if parsed.vendor_lock_status == VendorLockStatus.CONFIRMED_VENDOR_LOCKED:
        hard_blockers.append("CONFIRMED_VENDOR_LOCK")
    elif (
        parsed.vendor_lock_status
        in {
            VendorLockStatus.UNKNOWN,
            VendorLockStatus.LIKELY_LOCKED,
        }
        and "cpu" in components
    ):
        missing.append("vendor_lock_status")
    if parsed.hard_facts.get("working_condition") is False:
        hard_blockers.append("BROKEN_WHEN_WORKING_REQUIRED")
    elif parsed.hard_facts.get("working_condition") is not True:
        missing.append("working_condition")
    if "EXTERNAL_PAYMENT_REQUEST" in parsed.risk_flags:
        hard_blockers.append("UNPROTECTED_EXTERNAL_PAYMENT")
    if "VARIANT_PRICE_CONFUSION" in parsed.risk_flags:
        hard_blockers.append("PRICE_DOES_NOT_IDENTIFY_SELECTED_HARDWARE")
    if "ES_QS_SILICON" in parsed.risk_flags and profile.category == "cpu":
        hard_blockers.append("NON_PRODUCTION_SILICON")

    combined = f"{listing.title} {listing.raw_description}".casefold()
    if any(term.casefold() in combined for term in profile.reject_terms):
        hard_blockers.append("PROFILE_REJECT_TERM")
    legacy = bool(re.search(r"\b(z87|ddr3|lga\s*1150)\b", combined))
    if legacy and profile.id == "jarvis_core_platform":
        hard_blockers.append("INCOMPATIBLE_LEGACY_ARCHITECTURE")
        explanations.append("The listing can be a good generic deal but does not fit JARVIS Core.")

    expected_categories = {
        "platform": {"motherboard", "cpu", "complete_server"},
        "motherboard": {"motherboard", "complete_server"},
        "cpu": {"cpu", "complete_server"},
        "ram": {"ram", "complete_server"},
        "gpu": {"gpu"},
        "hba": {"hba", "complete_server"},
        "nic": {"nic", "complete_server"},
        "chassis": {"complete_server", "chassis"},
        "storage": {"storage", "backplane", "chassis", "complete_server"},
    }.get(profile.category, {profile.category})
    relevant = bool(components & expected_categories)
    jarvis_fit = 78.0 if relevant else 25.0
    if profile.id == "jarvis_core_platform":
        if {"motherboard", "cpu"}.issubset(components):
            jarvis_fit = 88.0
        if "complete_server" in components:
            jarvis_fit = 84.0
        if "ram" in components:
            jarvis_fit += 5
    if legacy:
        jarvis_fit = 8.0
    if hard_blockers:
        jarvis_fit = min(jarvis_fit, 30.0)

    evidence_fields = {evidence.field_name.split(".")[-1] for evidence in parsed.evidence}
    evidence_fields.update(field for field, value in parsed.hard_facts.items() if value is not None)
    evidence_fields.update(
        field
        for component in parsed.components
        for field, value in component.specifications.items()
        if value is not None and value is not False and value != [] and value != {}
    )
    required = set(profile.evidence_policy.required_fields)

    def field_known(field: str) -> bool:
        aliases = {
            "testing": "working_condition",
            "tested": "working_condition",
            "vram": "vram_gb",
            "capacity": "total_capacity_gb",
            "pcie_height": "full_height_pcie_mentioned",
            "bay_count": "drive_bays",
        }
        resolved = aliases.get(field, field)
        if resolved == "model":
            return bool(models)
        if resolved == "vendor_lock_status":
            return parsed.vendor_lock_status != VendorLockStatus.UNKNOWN
        if resolved == "connectors":
            return bool({"eps_connectors_mentioned", "pcie_connectors_mentioned"} & evidence_fields)
        if resolved == "backplane":
            return "backplane" in components
        return resolved in evidence_fields

    missing_required = {field for field in required if not field_known(field)}
    missing.extend(sorted(missing_required))

    def purchase_field_known(field: str) -> bool:
        if field == "seller":
            return listing.seller.marketplace_seller_id != "unknown"
        if field == "landed_cost":
            return (
                economics.landed_cost.high is not None
                and economics.landed_cost.confidence.value != "UNKNOWN"
            )
        if field == "returns":
            return bool(listing.returns)
        if field == "condition":
            return listing.condition.value != "UNKNOWN"
        return field_known(field)

    missing.extend(
        field
        for field in profile.evidence_policy.purchase_candidate_fields
        if not purchase_field_known(field)
    )
    if required:
        completeness = (len(required) - len(missing_required)) / len(required)
    else:
        completeness = 1.0
    confidence_average = (
        sum(evidence.confidence for evidence in parsed.evidence) / len(parsed.evidence)
        if parsed.evidence
        else 0.0
    )
    evidence_score = _clamp(20 + 55 * completeness + 25 * confidence_average)

    seller = listing.seller
    seller_score = 50.0
    if seller.feedback_percentage is not None:
        seller_score += (seller.feedback_percentage - 95) * 4
    if seller.feedback_count is not None:
        if seller.feedback_count >= 500:
            seller_score += 18
        elif seller.feedback_count >= 50:
            seller_score += 10
        elif seller.feedback_count < 5:
            seller_score -= 25
    if listing.returns and "no return" not in listing.returns.casefold():
        seller_score += 8
    if seller.trusted_override:
        seller_score += 15
    if seller.suspicious_override:
        seller_score -= 40
    response_minutes = seller.communication_metrics.get("average_response_minutes")
    if isinstance(response_minutes, (int, float)):
        if response_minutes <= 60:
            seller_score += 8
        elif response_minutes <= 1440:
            seller_score += 3
        elif response_minutes > 4320:
            seller_score -= 5
    clarity_score = seller.communication_metrics.get("average_clarity_score")
    if isinstance(clarity_score, (int, float)):
        seller_score += max(-4, min(4, (clarity_score - 0.5) * 8))
    contradictions = seller.communication_metrics.get("contradictions")
    if isinstance(contradictions, int):
        seller_score -= min(8, contradictions * 2)
    evidence_supplied_count = seller.communication_metrics.get("evidence_supplied_count")
    if isinstance(evidence_supplied_count, int):
        seller_score += min(6, evidence_supplied_count * 2)
    seller_score = _clamp(seller_score)

    compatibility = 35.0
    if relevant:
        compatibility = 72.0
    if "H11SSL-i" in models and revision.startswith("2"):
        compatibility = 92.0
    if profile.category == "cpu" and any(
        component.category == "cpu"
        and str(component.specifications.get("generation", "")).casefold()
        in {"rome", "7002", "rome/7002"}
        for component in parsed.components
    ):
        compatibility = 88.0
    if parsed.vendor_lock_status in {
        VendorLockStatus.CONFIRMED_UNLOCKED,
        VendorLockStatus.LIKELY_UNLOCKED,
    }:
        compatibility += 5
    if hard_blockers:
        compatibility = min(compatibility, 15.0)
    compatibility = _clamp(compatibility)

    scoring_risks = [
        *parsed.risk_flags,
        *(["STALE_AVAILABILITY"] if availability_stale else []),
        *(["HUMAN_SUSPICIOUS_SELLER"] if seller.suspicious_override else []),
    ]
    risk_score = _clamp(sum(_RISK_WEIGHTS.get(flag, 8) for flag in scoring_risks))
    deal_score = _price_deal_score(listing, profile, economics)
    if "SUSPICIOUSLY_LOW_PRICE" in parsed.risk_flags:
        explanations.append("A low price increases interest but does not reduce evidence risk.")

    opportunity = 72.0
    if profile.watch_mode:
        opportunity -= 15
    if profile.category in {"hba", "nic"}:
        opportunity = 28.0
        explanations.append(
            "This is a plentiful non-critical component; preserving the core platform budget is preferable."
        )
    if profile.priority >= 90:
        opportunity += 12
    opportunity = _clamp(opportunity)

    weights = {
        "deal": 0.20,
        "jarvis_fit": 0.25,
        "seller": 0.10,
        "compatibility": 0.15,
        "evidence": 0.15,
        "risk": 0.10,
        "opportunity": 0.05,
        **profile.scoring_weights,
    }
    overall = (
        deal_score * weights["deal"]
        + jarvis_fit * weights["jarvis_fit"]
        + seller_score * weights["seller"]
        + compatibility * weights["compatibility"]
        + evidence_score * weights["evidence"]
        + (100 - risk_score) * weights["risk"]
        + opportunity * weights["opportunity"]
    ) / sum(weights.values())
    if hard_blockers:
        overall = min(overall, 35.0)
    overall = _clamp(overall)

    deal_verdict = (
        DealVerdict.EXCEPTIONAL
        if deal_score >= 88
        else DealVerdict.GOOD
        if deal_score >= 70
        else DealVerdict.FAIR
        if deal_score >= 45
        else DealVerdict.POOR
    )
    jarvis_verdict = (
        JarvisVerdict.INCOMPATIBLE
        if hard_blockers or jarvis_fit < 25
        else JarvisVerdict.EXCELLENT_FIT
        if jarvis_fit >= 85
        else JarvisVerdict.GOOD_FIT
        if jarvis_fit >= 65
        else JarvisVerdict.LIMITED_FIT
    )
    missing = sorted(set(missing))
    if hard_blockers:
        buy = BuyVerdict.PASS
        state = CandidateState.FILTERED
    elif missing:
        buy = BuyVerdict.WATCH
        state = CandidateState.WAITING_FOR_EVIDENCE
    elif overall >= 85 and risk_score <= 25:
        buy = BuyVerdict.STRONG_BUY
        state = CandidateState.PURCHASE_CANDIDATE
    elif overall >= 75 and risk_score <= 40:
        buy = BuyVerdict.BUY
        state = CandidateState.PURCHASE_CANDIDATE
    elif listing.best_offer and overall >= 60:
        buy = BuyVerdict.NEGOTIATE
        state = CandidateState.NEGOTIATING
    elif overall >= 50:
        buy = BuyVerdict.WATCH
        state = CandidateState.INVESTIGATING
    else:
        buy = BuyVerdict.PASS
        state = CandidateState.FILTERED

    if profile.category in {"hba", "nic"} and buy in {
        BuyVerdict.BUY,
        BuyVerdict.STRONG_BUY,
    }:
        buy = BuyVerdict.WATCH
        state = CandidateState.INVESTIGATING

    if not explanations:
        explanations.append(
            f"Deterministic assessment: {deal_verdict.value} deal and {jarvis_verdict.value} for this profile."
        )
    if missing:
        explanations.append(f"Missing evidence: {', '.join(missing)}.")

    return ScoreResult(
        scoring_version=SCORING_VERSION,
        deal_score=_clamp(deal_score),
        jarvis_fit_score=_clamp(jarvis_fit),
        seller_confidence_score=seller_score,
        compatibility_confidence_score=compatibility,
        evidence_score=evidence_score,
        risk_score=risk_score,
        opportunity_cost_score=opportunity,
        overall_candidate_score=overall,
        deal_verdict=deal_verdict,
        jarvis_verdict=jarvis_verdict,
        buy_verdict=buy,
        candidate_state=state,
        hard_blockers=sorted(set(hard_blockers)),
        missing_evidence=missing,
        explanations=explanations,
        economics=economics,
    )
