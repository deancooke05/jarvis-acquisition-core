from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..enums import ChampionCategory, ChampionState, ListingStatus, ListingType
from ..models import (
    BuildRequirementRecord,
    CandidateScoreRecord,
    ChampionHistoryRecord,
    ChampionRecord,
    ListingEventRecord,
    ListingProfileMatchRecord,
    ListingRecord,
    SystemEventRecord,
)
from ..schemas import SearchProfile


@dataclass(slots=True)
class ChampionDecision:
    state: ChampionState
    changed: bool
    champion: ChampionRecord | None
    reason: str


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _economic_high(score: CandidateScoreRecord) -> Decimal | None:
    economics = score.economics or {}
    for view in ("equivalent_build_cost", "jarvis_ready_cost", "landed_cost"):
        raw = economics.get(view, {}).get("high") or economics.get(view, {}).get("low")
        if raw is not None:
            return Decimal(str(raw))
    return None


def _category_matches(score: CandidateScoreRecord, category: ChampionCategory) -> bool:
    components = score.component_breakdown.get("components", [])
    categories = {component.get("category") for component in components}
    if category == ChampionCategory.COMPLETE_DONOR_SERVER:
        return "complete_server" in categories
    if category == ChampionCategory.PLATFORM_ECC:
        return "ram" in categories and bool(categories & {"motherboard", "complete_server"})
    if category == ChampionCategory.HIGH_VRAM_GPU:
        return any(
            component.get("category") == "gpu"
            and int(component.get("specifications", {}).get("vram_gb", 0) or 0) >= 24
            for component in components
        )
    if category == ChampionCategory.STORAGE_NAS:
        return bool(categories & {"complete_server", "chassis", "storage"})
    if category == ChampionCategory.BARE_PLATFORM:
        return bool(categories & {"motherboard", "cpu"}) and "complete_server" not in categories
    return True


class ChampionService:
    def __init__(self, freshness_hours: int = 24) -> None:
        self.freshness = timedelta(hours=freshness_hours)

    def eligibility(
        self,
        listing: ListingRecord,
        score: CandidateScoreRecord,
        profile: SearchProfile,
        category: ChampionCategory,
        *,
        now: datetime | None = None,
    ) -> tuple[bool, list[str]]:
        now = now or datetime.now(UTC)
        reasons: list[str] = []
        if listing.status != ListingStatus.ACTIVE.value:
            reasons.append("listing is not active")
        if listing.listing_type == ListingType.AUCTION.value:
            reasons.append("auction price is not final")
        verified = _aware(listing.last_verified)
        if verified is None or verified < now - self.freshness:
            reasons.append("listing availability is stale")
        if listing.landed_cost_confidence == "UNKNOWN" or listing.landed_cost_high is None:
            reasons.append("landed UK cost is not sufficiently known")
        if score.hard_blockers:
            reasons.append("critical blocker: " + ", ".join(score.hard_blockers))
        if score.evidence_score < profile.evidence_policy.minimum_score:
            reasons.append("evidence score is below policy")
        if (
            score.compatibility_confidence_score
            < profile.evidence_policy.minimum_compatibility_confidence * 100
        ):
            reasons.append("compatibility confidence is below policy")
        if score.missing_evidence:
            reasons.append("critical evidence remains missing")
        if not _category_matches(score, category):
            reasons.append("candidate does not match this champion category")
        max_risk = float(profile.risk_tolerances.get("maximum_risk_score", 50))
        if score.risk_score > max_risk:
            reasons.append("risk score exceeds profile tolerance")
        if "VENDOR_LOCK_UNKNOWN" in listing.risk_flags and not profile.risk_tolerances.get(
            "vendor_lock_unknown_allowed_for_champion", False
        ):
            reasons.append("vendor-lock status is unknown")
        return not reasons, reasons

    def consider(
        self,
        session: Session,
        listing: ListingRecord,
        score: CandidateScoreRecord,
        profile: SearchProfile,
        category: ChampionCategory,
    ) -> ChampionDecision:
        eligible, reasons = self.eligibility(listing, score, profile, category)
        current = session.scalar(
            select(ChampionRecord).where(
                ChampionRecord.profile_id == profile.id,
                ChampionRecord.category == category.value,
            )
        )
        if not eligible:
            meaningful = [reason for reason in reasons if "category" not in reason]
            if (
                meaningful
                and score.overall_candidate_score
                >= profile.alert_thresholds.serious_candidate_score
            ):
                reason = "; ".join(meaningful)
                session.add(
                    ListingEventRecord(
                        listing_id=listing.id,
                        event_type=ChampionState.POTENTIAL_CHALLENGER.value,
                        reason=reason,
                    )
                )
                return ChampionDecision(
                    state=ChampionState.POTENTIAL_CHALLENGER,
                    changed=False,
                    champion=current,
                    reason=reason,
                )
            return ChampionDecision(
                state=ChampionState.POTENTIAL_CHALLENGER,
                changed=False,
                champion=current,
                reason="; ".join(reasons),
            )

        session.add(
            ListingEventRecord(
                listing_id=listing.id,
                event_type=ChampionState.VERIFIED_CHALLENGER.value,
                reason="Candidate satisfies champion eligibility policy.",
            )
        )
        candidate_cost = _economic_high(score)
        if candidate_cost is None:
            return ChampionDecision(
                state=ChampionState.VERIFIED_CHALLENGER,
                changed=False,
                champion=current,
                reason="No comparable economic high estimate is available.",
            )
        if current and current.frozen:
            return ChampionDecision(
                state=ChampionState.VERIFIED_CHALLENGER,
                changed=False,
                champion=current,
                reason="Champion is frozen by an audited human override.",
            )

        should_replace = current is None or current.listing_id is None
        reason = "First eligible champion for this category."
        saving: Decimal | None = None
        saving_percentage: float | None = None
        if current and current.listing_id:
            current_cost = current.landed_cost_high
            if current_cost is not None:
                saving = current_cost - candidate_cost
                saving_percentage = (
                    float(saving / current_cost * 100) if current_cost != 0 else None
                )
                margin = profile.alert_thresholds.minimum_champion_improvement_gbp
                should_replace = saving >= margin
                if not should_replace and score.overall_candidate_score >= 85:
                    current_score = (
                        session.get(CandidateScoreRecord, current.score_id)
                        if current.score_id
                        else None
                    )
                    if (
                        current_score
                        and score.overall_candidate_score
                        >= current_score.overall_candidate_score + 10
                        and candidate_cost <= current_cost * Decimal("1.08")
                    ):
                        should_replace = True
                        reason = "Material evidence/fit improvement outweighs a cost premium of no more than 8%."
                if should_replace and reason.startswith("First"):
                    reason = f"Equivalent-build estimate improves by £{saving:.2f}" + (
                        f" ({saving_percentage:.1f}%)." if saving_percentage is not None else "."
                    )
            else:
                should_replace = True
                reason = "Existing champion lacks a current comparable cost estimate."

        if not should_replace:
            return ChampionDecision(
                state=ChampionState.VERIFIED_CHALLENGER,
                changed=False,
                champion=current,
                reason="CHAMPION UNCHANGED: challenger does not clear the improvement policy.",
            )

        now = datetime.now(UTC)
        previous_listing_id = (
            current.listing_id
            if current and current.listing_id
            else current.previous_listing_id
            if current
            else None
        )
        if current and current.listing_id:
            session.add(
                ChampionHistoryRecord(
                    champion_id=current.id,
                    profile_id=current.profile_id,
                    category=current.category,
                    listing_id=current.listing_id,
                    state=ChampionState.HISTORICAL_CHAMPION.value,
                    snapshot=self._snapshot(current),
                    reason=reason,
                    started_at=current.established_at,
                    ended_at=now,
                )
            )
            session.add(
                ListingEventRecord(
                    listing_id=current.listing_id,
                    event_type="LOST_CHAMPION_STATUS",
                    reason=reason,
                )
            )
        if current is None:
            current = ChampionRecord(
                profile_id=profile.id,
                category=category.value,
                listing_id=listing.id,
                score_id=score.id,
                configuration={"listing_id": listing.id},
                included=score.economics.get("included_items", []),
                missing=score.economics.get("missing_items", []),
                landed_cost_low=candidate_cost,
                landed_cost_high=candidate_cost,
                confidence=min(score.evidence_score, score.compatibility_confidence_score) / 100,
                risk_score=score.risk_score,
                reason=reason,
                previous_listing_id=previous_listing_id,
                saving_amount=saving,
                saving_percentage=saving_percentage,
                established_at=now,
            )
            session.add(current)
        else:
            current.listing_id = listing.id
            current.score_id = score.id
            current.state = ChampionState.ACTIVE_CHAMPION.value
            current.configuration = {"listing_id": listing.id}
            current.included = score.economics.get("included_items", [])
            current.missing = score.economics.get("missing_items", [])
            current.landed_cost_low = candidate_cost
            current.landed_cost_high = candidate_cost
            current.confidence = (
                min(score.evidence_score, score.compatibility_confidence_score) / 100
            )
            current.risk_score = score.risk_score
            current.reason = reason
            current.previous_listing_id = previous_listing_id
            current.saving_amount = saving
            current.saving_percentage = saving_percentage
            current.established_at = now
        session.add(
            ListingEventRecord(
                listing_id=listing.id,
                event_type="BECAME_CHAMPION",
                reason=reason,
            )
        )
        session.add(
            SystemEventRecord(
                event_type="CHAMPION_CHANGED",
                entity_type="champion",
                entity_id=current.id,
                details={
                    "profile_id": profile.id,
                    "category": category.value,
                    "listing_id": listing.id,
                    "previous_listing_id": previous_listing_id,
                    "reason": reason,
                },
            )
        )
        requirements = session.scalars(
            select(BuildRequirementRecord).where(
                BuildRequirementRecord.acquisition_profile_id == profile.id
            )
        ).all()
        for requirement in requirements:
            requirement.best_listing_id = listing.id
        session.flush()
        return ChampionDecision(
            state=ChampionState.ACTIVE_CHAMPION,
            changed=True,
            champion=current,
            reason=reason,
        )

    def reconcile(
        self,
        session: Session,
        profile: SearchProfile,
        category: ChampionCategory,
    ) -> ChampionDecision:
        current = session.scalar(
            select(ChampionRecord).where(
                ChampionRecord.profile_id == profile.id,
                ChampionRecord.category == category.value,
            )
        )
        if current is None or current.listing_id is None:
            return ChampionDecision(
                ChampionState.HISTORICAL_CHAMPION, False, current, "No current champion."
            )
        listing = session.get(ListingRecord, current.listing_id)
        score = session.get(CandidateScoreRecord, current.score_id) if current.score_id else None
        if listing and score:
            eligible, _ = self.eligibility(listing, score, profile, category)
            if eligible:
                return ChampionDecision(
                    ChampionState.ACTIVE_CHAMPION, False, current, "CHAMPION UNCHANGED"
                )

        now = datetime.now(UTC)
        session.add(
            ChampionHistoryRecord(
                champion_id=current.id,
                profile_id=current.profile_id,
                category=current.category,
                listing_id=current.listing_id,
                state=ChampionState.HISTORICAL_CHAMPION.value,
                snapshot=self._snapshot(current),
                reason="Champion became unavailable, ended, or stale.",
                started_at=current.established_at,
                ended_at=now,
            )
        )
        lost_listing_id = current.listing_id
        current.listing_id = None
        current.score_id = None
        current.state = ChampionState.HISTORICAL_CHAMPION.value
        current.reason = "No currently attainable eligible candidate."
        current.previous_listing_id = lost_listing_id
        current.frozen = False
        session.add(
            ListingEventRecord(
                listing_id=lost_listing_id,
                event_type="LOST_CHAMPION_STATUS",
                reason="Champion became unavailable, ended, or stale.",
            )
        )
        session.add(
            SystemEventRecord(
                event_type="CHAMPION_LOST",
                entity_type="champion",
                entity_id=current.id,
                details={"listing_id": lost_listing_id, "category": category.value},
            )
        )
        candidates = session.scalars(
            select(ListingRecord)
            .where(
                ListingRecord.id.in_(
                    select(ListingProfileMatchRecord.listing_id).where(
                        ListingProfileMatchRecord.profile_id == profile.id
                    )
                ),
                ListingRecord.status == ListingStatus.ACTIVE.value,
                ListingRecord.id != lost_listing_id,
            )
            .order_by(ListingRecord.landed_cost_high.asc().nullslast())
        ).all()
        for candidate in candidates:
            candidate_score = session.scalar(
                select(CandidateScoreRecord)
                .where(
                    CandidateScoreRecord.listing_id == candidate.id,
                    CandidateScoreRecord.profile_id == profile.id,
                )
                .order_by(CandidateScoreRecord.created_at.desc())
                .limit(1)
            )
            if candidate_score:
                eligible, _ = self.eligibility(candidate, candidate_score, profile, category)
                if eligible:
                    return self.consider(session, candidate, candidate_score, profile, category)
        return ChampionDecision(
            ChampionState.HISTORICAL_CHAMPION,
            True,
            current,
            "Champion lost; no eligible fallback is currently attainable.",
        )

    @staticmethod
    def _snapshot(champion: ChampionRecord) -> dict[str, Any]:
        return {
            "listing_id": champion.listing_id,
            "score_id": champion.score_id,
            "configuration": champion.configuration,
            "included": champion.included,
            "missing": champion.missing,
            "landed_cost_low": (
                str(champion.landed_cost_low) if champion.landed_cost_low is not None else None
            ),
            "landed_cost_high": (
                str(champion.landed_cost_high) if champion.landed_cost_high is not None else None
            ),
            "confidence": champion.confidence,
            "risk_score": champion.risk_score,
            "reason": champion.reason,
            "saving_amount": (
                str(champion.saving_amount) if champion.saving_amount is not None else None
            ),
            "saving_percentage": champion.saving_percentage,
        }
