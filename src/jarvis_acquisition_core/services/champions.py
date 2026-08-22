from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import combinations
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..enums import ChampionCategory, ChampionState, ListingStatus, ListingType
from ..models import (
    BuildRequirementRecord,
    CandidateScoreRecord,
    ChampionHistoryRecord,
    ChampionRecord,
    ChampionRouteMemberRecord,
    ListingEventRecord,
    ListingProfileMatchRecord,
    ListingRecord,
    SearchProfileRecord,
    SystemEventRecord,
)
from ..schemas import SearchProfile


@dataclass(slots=True)
class ChampionDecision:
    state: ChampionState
    changed: bool
    champion: ChampionRecord | None
    reason: str


@dataclass(frozen=True, slots=True)
class RouteMemberCandidate:
    listing: ListingRecord
    score: CandidateScoreRecord
    source_profile_id: str
    roles: frozenset[str]
    landed_cost_low: Decimal
    landed_cost_high: Decimal
    confidence: float
    risk_score: float


@dataclass(frozen=True, slots=True)
class CompositeRouteCandidate:
    category: ChampionCategory
    members: tuple[RouteMemberCandidate, ...]
    required_roles: frozenset[str]

    @property
    def landed_cost_low(self) -> Decimal:
        return sum((member.landed_cost_low for member in self.members), start=Decimal("0"))

    @property
    def landed_cost_high(self) -> Decimal:
        return sum((member.landed_cost_high for member in self.members), start=Decimal("0"))

    @property
    def confidence(self) -> float:
        return min(member.confidence for member in self.members)

    @property
    def risk_score(self) -> float:
        return max(member.risk_score for member in self.members)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _economic_high(score: CandidateScoreRecord, category: ChampionCategory) -> Decimal | None:
    economics = score.economics or {}
    views: tuple[str, ...]
    if category == ChampionCategory.BARE_PLATFORM:
        views = ("bare_platform_cost",)
    elif category == ChampionCategory.PLATFORM_ECC:
        views = ("landed_cost",)
    else:
        views = ("equivalent_build_cost", "jarvis_ready_cost", "landed_cost")
    for view in views:
        raw = economics.get(view, {}).get("high") or economics.get(view, {}).get("low")
        if raw is not None:
            return Decimal(str(raw))
    return None


def _economic_low(score: CandidateScoreRecord, category: ChampionCategory) -> Decimal | None:
    economics = score.economics or {}
    views: tuple[str, ...]
    if category == ChampionCategory.BARE_PLATFORM:
        views = ("bare_platform_cost",)
    elif category == ChampionCategory.PLATFORM_ECC:
        views = ("landed_cost",)
    else:
        views = ("equivalent_build_cost", "jarvis_ready_cost", "landed_cost")
    for view in views:
        raw = economics.get(view, {}).get("low") or economics.get(view, {}).get("high")
        if raw is not None:
            return Decimal(str(raw))
    return None


def _category_matches(score: CandidateScoreRecord, category: ChampionCategory) -> bool:
    components = score.component_breakdown.get("components", [])
    categories = {component.get("category") for component in components}
    if category == ChampionCategory.COMPLETE_DONOR_SERVER:
        return "complete_server" in categories
    if category == ChampionCategory.PLATFORM_ECC:
        return {"motherboard", "cpu", "ram"}.issubset(categories)
    if category == ChampionCategory.HIGH_VRAM_GPU:
        return any(
            component.get("category") == "gpu"
            and int(component.get("specifications", {}).get("vram_gb", 0) or 0) >= 24
            for component in components
        )
    if category == ChampionCategory.STORAGE_NAS:
        return bool(categories & {"complete_server", "chassis", "storage"})
    if category == ChampionCategory.BARE_PLATFORM:
        return {"motherboard", "cpu"}.issubset(categories)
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

    @staticmethod
    def _profiles_from_database(session: Session) -> dict[str, SearchProfile]:
        return {
            record.id: SearchProfile.model_validate(record.config)
            for record in session.scalars(select(SearchProfileRecord)).all()
        }

    def _route_members(
        self,
        session: Session,
        profile: SearchProfile,
        profiles: dict[str, SearchProfile],
        *,
        maximum_per_source: int = 20,
    ) -> list[RouteMemberCandidate]:
        role_for_requirement = {
            "motherboard": "motherboard",
            "cpu": "cpu",
            "ecc_ram": "ram",
        }
        source_roles: dict[str, set[str]] = {}
        for requirement in profile.build_requirements:
            role = role_for_requirement.get(requirement.category)
            if role and requirement.acquisition_profile_id:
                source_roles.setdefault(requirement.acquisition_profile_id, set()).add(role)

        candidates_by_listing: dict[str, RouteMemberCandidate] = {}
        for source_profile_id, expected_roles in source_roles.items():
            source_profile = profiles.get(source_profile_id)
            if source_profile is None:
                continue
            listings = session.scalars(
                select(ListingRecord)
                .where(
                    ListingRecord.id.in_(
                        select(ListingProfileMatchRecord.listing_id).where(
                            ListingProfileMatchRecord.profile_id == source_profile_id
                        )
                    ),
                    ListingRecord.status == ListingStatus.ACTIVE.value,
                    ListingRecord.landed_cost_low.is_not(None),
                    ListingRecord.landed_cost_high.is_not(None),
                )
                .order_by(ListingRecord.landed_cost_high.asc())
                .limit(maximum_per_source)
            ).all()
            for listing in listings:
                score = session.scalar(
                    select(CandidateScoreRecord)
                    .where(
                        CandidateScoreRecord.listing_id == listing.id,
                        CandidateScoreRecord.profile_id == source_profile_id,
                    )
                    .order_by(CandidateScoreRecord.created_at.desc())
                    .limit(1)
                )
                if score is None:
                    continue
                eligible, _ = self.eligibility(
                    listing,
                    score,
                    source_profile,
                    ChampionCategory.PROFILE_DEFAULT,
                )
                if not eligible:
                    continue
                categories = {
                    str(component.get("category"))
                    for component in score.component_breakdown.get("components", [])
                }
                # A role is credited only under the source profile whose evidence
                # policy was actually satisfied. A motherboard-profile score must
                # not silently verify a CPU or RAM item mentioned in the same text.
                roles = frozenset(categories & expected_roles)
                if not roles:
                    continue
                assert listing.landed_cost_low is not None
                assert listing.landed_cost_high is not None
                candidate = RouteMemberCandidate(
                    listing=listing,
                    score=score,
                    source_profile_id=source_profile_id,
                    roles=roles,
                    landed_cost_low=listing.landed_cost_low,
                    landed_cost_high=listing.landed_cost_high,
                    confidence=min(score.evidence_score, score.compatibility_confidence_score)
                    / 100,
                    risk_score=score.risk_score,
                )
                existing = candidates_by_listing.get(listing.id)
                if existing is None or (
                    len(candidate.roles),
                    candidate.confidence,
                    -candidate.risk_score,
                ) > (len(existing.roles), existing.confidence, -existing.risk_score):
                    candidates_by_listing[listing.id] = candidate
        return list(candidates_by_listing.values())

    @staticmethod
    def _route_compatible(members: tuple[RouteMemberCandidate, ...]) -> bool:
        sockets: set[str] = set()
        for member in members:
            for component in member.score.component_breakdown.get("components", []):
                socket = component.get("specifications", {}).get("socket")
                if socket:
                    sockets.add(str(socket).casefold())
        return len(sockets) <= 1

    def _best_route(
        self,
        session: Session,
        profile: SearchProfile,
        profiles: dict[str, SearchProfile],
        category: ChampionCategory,
    ) -> CompositeRouteCandidate | None:
        required_roles = {
            ChampionCategory.BARE_PLATFORM: frozenset({"motherboard", "cpu"}),
            ChampionCategory.PLATFORM_ECC: frozenset({"motherboard", "cpu", "ram"}),
        }.get(category)
        if required_roles is None:
            return None
        members = self._route_members(session, profile, profiles)
        routes: list[CompositeRouteCandidate] = []
        for member_count in range(1, min(len(required_roles), len(members)) + 1):
            for selected in combinations(members, member_count):
                covered = frozenset().union(*(member.roles for member in selected))
                if not required_roles.issubset(covered):
                    continue
                if any(
                    not (member.roles & required_roles).difference(
                        frozenset().union(
                            *(
                                other.roles
                                for other in selected
                                if other.listing.id != member.listing.id
                            )
                        )
                    )
                    for member in selected
                    if len(selected) > 1
                ):
                    continue
                if not self._route_compatible(selected):
                    continue
                routes.append(
                    CompositeRouteCandidate(
                        category=category,
                        members=selected,
                        required_roles=required_roles,
                    )
                )
        if not routes:
            return None
        return min(
            routes,
            key=lambda route: (
                route.landed_cost_high,
                route.risk_score,
                -route.confidence,
                tuple(sorted(member.listing.id for member in route.members)),
            ),
        )

    def optimise_composite_routes(
        self,
        session: Session,
        profile: SearchProfile,
        profiles: dict[str, SearchProfile] | None = None,
    ) -> list[ChampionDecision]:
        """Optimise live component routes into the profile's core ledger categories."""
        available_profiles = profiles or self._profiles_from_database(session)
        decisions: list[ChampionDecision] = []
        for category in (
            ChampionCategory.BARE_PLATFORM,
            ChampionCategory.PLATFORM_ECC,
        ):
            if category not in profile.champion_categories:
                continue
            route = self._best_route(session, profile, available_profiles, category)
            if route is not None:
                decisions.append(self.consider_route(session, profile, route))
        return decisions

    def consider_route(
        self,
        session: Session,
        profile: SearchProfile,
        route: CompositeRouteCandidate,
    ) -> ChampionDecision:
        current = session.scalar(
            select(ChampionRecord).where(
                ChampionRecord.profile_id == profile.id,
                ChampionRecord.category == route.category.value,
            )
        )
        route_label = "Composite" if len(route.members) > 1 else "Single-listing"
        if current and current.frozen:
            return ChampionDecision(
                ChampionState.VERIFIED_CHALLENGER,
                False,
                current,
                "Champion is frozen by an audited human override.",
            )
        current_ids = (
            set((current.configuration or {}).get("member_listing_ids", [])) if current else set()
        )
        candidate_ids = {member.listing.id for member in route.members}
        if (
            current_ids == candidate_ids
            and current
            and current.landed_cost_high == route.landed_cost_high
        ):
            return ChampionDecision(
                ChampionState.ACTIVE_CHAMPION,
                False,
                current,
                "CHAMPION UNCHANGED",
            )

        saving: Decimal | None = None
        saving_percentage: float | None = None
        should_replace = current is None or current.listing_id is None
        reason = f"First eligible {route_label.casefold()} live-listing route for this category."
        if current and current.listing_id and current.landed_cost_high is not None:
            saving = current.landed_cost_high - route.landed_cost_high
            saving_percentage = (
                float(saving / current.landed_cost_high * 100)
                if current.landed_cost_high != 0
                else None
            )
            should_replace = saving >= profile.alert_thresholds.minimum_champion_improvement_gbp
            if should_replace:
                reason = (
                    f"{route_label} live-listing route improves comparable cost by "
                    f"£{saving:.2f}"
                    + (f" ({saving_percentage:.1f}%)." if saving_percentage is not None else ".")
                )
        elif current and current.listing_id:
            should_replace = True
            reason = "Existing champion lacks a current comparable cost estimate."
        if not should_replace:
            return ChampionDecision(
                ChampionState.VERIFIED_CHALLENGER,
                False,
                current,
                "CHAMPION UNCHANGED: route does not clear the improvement policy.",
            )

        now = datetime.now(UTC)
        previous_listing_id = (
            current.listing_id
            if current and current.listing_id
            else current.previous_listing_id
            if current
            else None
        )
        old_member_ids = current_ids or (
            {current.listing_id} if current and current.listing_id else set()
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
            for listing_id in old_member_ids:
                session.add(
                    ListingEventRecord(
                        listing_id=listing_id,
                        event_type="LOST_CHAMPION_STATUS",
                        reason=reason,
                    )
                )

        ordered_members = sorted(
            route.members,
            key=lambda member: (
                "motherboard" not in member.roles,
                "cpu" not in member.roles,
                "ram" not in member.roles,
                member.listing.id,
            ),
        )
        primary = ordered_members[0]
        member_configuration = [
            {
                "listing_id": member.listing.id,
                "marketplace_listing_id": member.listing.marketplace_listing_id,
                "source_profile_id": member.source_profile_id,
                "score_id": member.score.id,
                "roles": sorted(member.roles & route.required_roles),
                "landed_cost_low": str(member.landed_cost_low),
                "landed_cost_high": str(member.landed_cost_high),
                "evidence_score": member.score.evidence_score,
                "compatibility_confidence_score": member.score.compatibility_confidence_score,
                "confidence": member.confidence,
                "risk_score": member.risk_score,
                "last_verified": member.listing.last_verified.isoformat()
                if member.listing.last_verified
                else None,
            }
            for member in ordered_members
        ]
        configuration = {
            "route_type": "COMPOSITE" if len(ordered_members) > 1 else "SINGLE_LISTING",
            "listing_id": primary.listing.id,
            "member_listing_ids": [member.listing.id for member in ordered_members],
            "members": member_configuration,
            "required_roles": sorted(route.required_roles),
            "cost_basis": "SUM_OF_LIVE_LANDED_COSTS",
            "static_guidance_used": False,
        }
        if current is None:
            current = ChampionRecord(
                profile_id=profile.id,
                category=route.category.value,
                listing_id=primary.listing.id,
                score_id=primary.score.id,
                configuration=configuration,
                included=sorted(route.required_roles),
                missing=[],
                landed_cost_low=route.landed_cost_low,
                landed_cost_high=route.landed_cost_high,
                confidence=route.confidence,
                risk_score=route.risk_score,
                reason=reason,
                previous_listing_id=previous_listing_id,
                saving_amount=saving,
                saving_percentage=saving_percentage,
                established_at=now,
            )
            session.add(current)
        else:
            current.listing_id = primary.listing.id
            current.score_id = primary.score.id
            current.state = ChampionState.ACTIVE_CHAMPION.value
            current.configuration = configuration
            current.included = sorted(route.required_roles)
            current.missing = []
            current.landed_cost_low = route.landed_cost_low
            current.landed_cost_high = route.landed_cost_high
            current.confidence = route.confidence
            current.risk_score = route.risk_score
            current.reason = reason
            current.previous_listing_id = previous_listing_id
            current.saving_amount = saving
            current.saving_percentage = saving_percentage
            current.established_at = now
        session.flush()
        session.execute(
            delete(ChampionRouteMemberRecord).where(
                ChampionRouteMemberRecord.champion_id == current.id
            )
        )
        for member in ordered_members:
            session.add(
                ChampionRouteMemberRecord(
                    champion_id=current.id,
                    listing_id=member.listing.id,
                    score_id=member.score.id,
                    source_profile_id=member.source_profile_id,
                    roles=sorted(member.roles & route.required_roles),
                    landed_cost_low=member.landed_cost_low,
                    landed_cost_high=member.landed_cost_high,
                    confidence=member.confidence,
                    risk_score=member.risk_score,
                )
            )
            session.add(
                ListingEventRecord(
                    listing_id=member.listing.id,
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
                    "category": route.category.value,
                    "listing_id": primary.listing.id,
                    "member_listing_ids": configuration["member_listing_ids"],
                    "previous_listing_id": previous_listing_id,
                    "reason": reason,
                },
            )
        )
        requirement_roles = {"motherboard": "motherboard", "cpu": "cpu", "ecc_ram": "ram"}
        requirements = session.scalars(
            select(BuildRequirementRecord).where(BuildRequirementRecord.profile_id == profile.id)
        ).all()
        for requirement in requirements:
            role = requirement_roles.get(requirement.category)
            if role not in route.required_roles:
                continue
            matching_member = next(
                (member for member in ordered_members if role in member.roles), None
            )
            if matching_member:
                requirement.best_listing_id = matching_member.listing.id
        session.flush()
        return ChampionDecision(
            ChampionState.ACTIVE_CHAMPION,
            True,
            current,
            reason,
        )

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
        candidate_cost = _economic_high(score, category)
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
            displaced_listing_ids = set(
                (current.configuration or {}).get("member_listing_ids", [current.listing_id])
            )
            for displaced_listing_id in displaced_listing_ids:
                session.add(
                    ListingEventRecord(
                        listing_id=displaced_listing_id,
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
                configuration={
                    "route_type": "SINGLE_LISTING",
                    "listing_id": listing.id,
                    "member_listing_ids": [listing.id],
                    "cost_basis": "LIVE_LISTING_ECONOMICS",
                    "static_guidance_used": False,
                },
                included=score.economics.get("included_items", []),
                missing=score.economics.get("missing_items", []),
                landed_cost_low=_economic_low(score, category) or candidate_cost,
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
            current.configuration = {
                "route_type": "SINGLE_LISTING",
                "listing_id": listing.id,
                "member_listing_ids": [listing.id],
                "cost_basis": "LIVE_LISTING_ECONOMICS",
                "static_guidance_used": False,
            }
            current.included = score.economics.get("included_items", [])
            current.missing = score.economics.get("missing_items", [])
            current.landed_cost_low = _economic_low(score, category) or candidate_cost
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
        session.flush()
        session.execute(
            delete(ChampionRouteMemberRecord).where(
                ChampionRouteMemberRecord.champion_id == current.id
            )
        )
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
        profiles: dict[str, SearchProfile] | None = None,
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
        available_profiles = profiles or self._profiles_from_database(session)
        route_members = session.scalars(
            select(ChampionRouteMemberRecord).where(
                ChampionRouteMemberRecord.champion_id == current.id
            )
        ).all()
        if route_members:
            required_roles = {
                ChampionCategory.BARE_PLATFORM: {"motherboard", "cpu"},
                ChampionCategory.PLATFORM_ECC: {"motherboard", "cpu", "ram"},
            }.get(category, set())
            covered_roles: set[str] = set()
            route_is_eligible = True
            for member in route_members:
                listing = session.get(ListingRecord, member.listing_id)
                source_profile = available_profiles.get(member.source_profile_id)
                score = session.scalar(
                    select(CandidateScoreRecord)
                    .where(
                        CandidateScoreRecord.listing_id == member.listing_id,
                        CandidateScoreRecord.profile_id == member.source_profile_id,
                    )
                    .order_by(CandidateScoreRecord.created_at.desc())
                    .limit(1)
                )
                if listing is None or score is None or source_profile is None:
                    route_is_eligible = False
                    break
                eligible, _ = self.eligibility(
                    listing,
                    score,
                    source_profile,
                    ChampionCategory.PROFILE_DEFAULT,
                )
                if not eligible:
                    route_is_eligible = False
                    break
                current_categories = {
                    str(component.get("category"))
                    for component in score.component_breakdown.get("components", [])
                }
                if not set(member.roles).issubset(current_categories):
                    route_is_eligible = False
                    break
                member.score_id = score.id
                member.landed_cost_low = listing.landed_cost_low or member.landed_cost_low
                member.landed_cost_high = listing.landed_cost_high or member.landed_cost_high
                member.confidence = (
                    min(score.evidence_score, score.compatibility_confidence_score) / 100
                )
                member.risk_score = score.risk_score
                covered_roles.update(member.roles)
            if route_is_eligible and required_roles.issubset(covered_roles):
                return ChampionDecision(
                    ChampionState.ACTIVE_CHAMPION, False, current, "CHAMPION UNCHANGED"
                )
        else:
            listing = session.get(ListingRecord, current.listing_id)
            score = (
                session.get(CandidateScoreRecord, current.score_id) if current.score_id else None
            )
            if listing and score:
                eligible, _ = self.eligibility(listing, score, profile, category)
                if eligible:
                    return ChampionDecision(
                        ChampionState.ACTIVE_CHAMPION,
                        False,
                        current,
                        "CHAMPION UNCHANGED",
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
        lost_member_ids = {member.listing_id for member in route_members} or {lost_listing_id}
        current.listing_id = None
        current.score_id = None
        current.state = ChampionState.HISTORICAL_CHAMPION.value
        current.reason = "No currently attainable eligible candidate."
        current.previous_listing_id = lost_listing_id
        current.frozen = False
        for listing_id in lost_member_ids:
            session.add(
                ListingEventRecord(
                    listing_id=listing_id,
                    event_type="LOST_CHAMPION_STATUS",
                    reason="Champion route became unavailable, ended, or stale.",
                )
            )
        session.execute(
            delete(ChampionRouteMemberRecord).where(
                ChampionRouteMemberRecord.champion_id == current.id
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
        single_fallbacks: list[tuple[Decimal, ListingRecord, CandidateScoreRecord]] = []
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
                    candidate_cost = _economic_high(candidate_score, category)
                    if candidate_cost is not None:
                        single_fallbacks.append((candidate_cost, candidate, candidate_score))
        best_single = min(single_fallbacks, default=None, key=lambda item: item[0])
        if category in {
            ChampionCategory.BARE_PLATFORM,
            ChampionCategory.PLATFORM_ECC,
        }:
            route = self._best_route(session, profile, available_profiles, category)
            if route is not None and (
                best_single is None or route.landed_cost_high < best_single[0]
            ):
                return self.consider_route(session, profile, route)
        if best_single is not None:
            _, candidate, candidate_score = best_single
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
