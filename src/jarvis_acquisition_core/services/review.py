from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..enums import (
    CandidateState,
    ChampionCategory,
    ChampionState,
    EvidenceSource,
    ListingStatus,
    ManualOverrideAction,
    ReviewStatus,
)
from ..models import (
    BuildRequirementRecord,
    CandidateScoreRecord,
    ChampionHistoryRecord,
    ChampionRecord,
    EvidenceRecord,
    ListingEventRecord,
    ListingRecord,
    ManualReviewRecord,
    OwnedComponentRecord,
    PurchaseRecommendationRecord,
    SearchProfileRecord,
    SellerMessageRecord,
    SystemEventRecord,
)


def _score_override_value(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("Score overrides must be numeric")
    score = float(value)
    if score != score or score in {float("inf"), float("-inf")}:
        raise ValueError("Score overrides must be finite")
    return max(0.0, min(100.0, score))


def generate_seller_questions(listing: ListingRecord, missing_evidence: list[str]) -> list[str]:
    missing = set(missing_evidence)
    questions: list[str] = []
    if "revision" in missing:
        questions.append("Could you send a clear close-up showing the PCB revision marking?")
    if "working_condition" in missing:
        questions.append("Does it POST successfully, and has it been tested recently?")
    if "ipmi" in missing or "ipmi_working" in missing:
        questions.append("Is IPMI/BMC working correctly?")
    if "vendor_lock_status" in missing:
        questions.append(
            "Is the CPU AMD PSB/vendor unlocked, and was it previously used in Dell, HPE, or Lenovo hardware?"
        )
        questions.append("Could you send a clear photo of the exact CPU markings?")
    if "testing" in missing and "GPU" in listing.title.upper():
        questions.append("Can you provide a recent stress or VRAM test result for this exact card?")
    if not questions:
        questions.append(
            "Could you confirm the exact model, included parts, and current tested condition?"
        )
    # Stable de-duplication, with a short seller-friendly upper bound.
    return list(dict.fromkeys(questions))[:5]


def create_question_draft(
    session: Session, listing: ListingRecord, missing_evidence: list[str]
) -> SellerMessageRecord:
    body = "\n".join(generate_seller_questions(listing, missing_evidence))
    message = SellerMessageRecord(
        listing_id=listing.id,
        direction="OUTBOUND_DRAFT",
        message_type="SELLER_QUESTIONS",
        body=body,
        status=ReviewStatus.PENDING.value,
        generated_by="DETERMINISTIC_RULES",
    )
    session.add(message)
    session.flush()
    session.add(
        ManualReviewRecord(
            listing_id=listing.id,
            review_type="SELLER_QUESTION_DRAFT",
            status=ReviewStatus.PENDING.value,
            prompt="Review, edit, copy, or reject this seller question draft. It will not be sent.",
            proposed_value={"message_id": message.id, "message": body},
        )
    )
    session.flush()
    return message


def generate_offer_draft(
    listing: ListingRecord,
    *,
    champion_cost: Decimal | None,
    risk_note: str | None = None,
) -> str:
    reference = (
        f" Comparable verified routes are around £{champion_cost:.2f}." if champion_cost else ""
    )
    caution = f" I still need to verify {risk_note}." if risk_note else ""
    return (
        "Thanks for the details. The total price is above the route I am comparing against."
        f"{reference}{caution} What is your best protected-platform price for one unit?"
    )


def create_offer_draft(
    session: Session,
    listing: ListingRecord,
    *,
    champion_cost: Decimal | None,
    risk_note: str | None = None,
) -> SellerMessageRecord:
    body = generate_offer_draft(
        listing,
        champion_cost=champion_cost,
        risk_note=risk_note,
    )
    message = SellerMessageRecord(
        listing_id=listing.id,
        direction="OUTBOUND_DRAFT",
        message_type="SELLER_OFFER",
        body=body,
        status=ReviewStatus.PENDING.value,
        generated_by="DETERMINISTIC_RULES",
    )
    session.add(message)
    session.flush()
    session.add(
        ManualReviewRecord(
            listing_id=listing.id,
            review_type="SELLER_OFFER_DRAFT",
            status=ReviewStatus.PENDING.value,
            prompt="Review, edit, copy, or reject this offer draft. It cannot be sent by JARVIS.",
            proposed_value={
                "message_id": message.id,
                "message": body,
                "champion_cost": str(champion_cost) if champion_cost is not None else None,
            },
        )
    )
    session.flush()
    return message


def import_seller_response(
    session: Session,
    listing_id: str,
    body: str,
    *,
    response_time_minutes: int | None = None,
    questions_answered: int | None = None,
    clarity_score: float | None = None,
    contradictions: int | None = None,
    evidence_supplied: bool | None = None,
) -> SellerMessageRecord:
    listing = session.get(ListingRecord, listing_id)
    if listing is None:
        raise LookupError("Listing not found")
    message = SellerMessageRecord(
        listing_id=listing_id,
        direction="INBOUND",
        message_type="SELLER_RESPONSE",
        body=body,
        status="RECEIVED",
        generated_by="HUMAN_IMPORT",
    )
    session.add(message)
    if listing.seller_id:
        from ..models import SellerRecord

        seller = session.get(SellerRecord, listing.seller_id)
        if seller:
            metrics = dict(seller.communication_metrics)
            metrics["responses_imported"] = int(metrics.get("responses_imported", 0)) + 1
            if response_time_minutes is not None:
                count = int(metrics.get("timed_response_count", 0))
                previous_average = float(metrics.get("average_response_minutes", 0))
                metrics["timed_response_count"] = count + 1
                metrics["average_response_minutes"] = round(
                    (previous_average * count + response_time_minutes) / (count + 1), 1
                )
                metrics["last_response_minutes"] = response_time_minutes
            if questions_answered is not None:
                metrics["questions_answered"] = (
                    int(metrics.get("questions_answered", 0)) + questions_answered
                )
            if clarity_score is not None:
                count = int(metrics.get("clarity_observation_count", 0))
                previous_average = float(metrics.get("average_clarity_score", 0))
                metrics["clarity_observation_count"] = count + 1
                metrics["average_clarity_score"] = round(
                    (previous_average * count + clarity_score) / (count + 1), 3
                )
            if contradictions is not None:
                metrics["contradictions"] = int(metrics.get("contradictions", 0)) + contradictions
            if evidence_supplied:
                metrics["evidence_supplied_count"] = (
                    int(metrics.get("evidence_supplied_count", 0)) + 1
                )
            seller.communication_metrics = metrics
    session.add(
        SystemEventRecord(
            event_type="SELLER_RESPONSE_IMPORTED",
            actor="HUMAN",
            entity_type="listing",
            entity_id=listing_id,
            details={
                "response_time_minutes": response_time_minutes,
                "questions_answered": questions_answered,
                "clarity_score": clarity_score,
                "contradictions": contradictions,
                "evidence_supplied": evidence_supplied,
            },
        )
    )
    listing.candidate_state = CandidateState.INVESTIGATING.value
    session.flush()
    return message


def review_seller_draft(
    session: Session,
    message_id: str,
    *,
    decision: ReviewStatus,
    actor: str,
    edited_body: str | None = None,
) -> SellerMessageRecord:
    if decision not in {ReviewStatus.APPROVED, ReviewStatus.REJECTED, ReviewStatus.EDITED}:
        raise ValueError("Draft decision must be APPROVED, REJECTED, or EDITED")
    message = session.get(SellerMessageRecord, message_id)
    if message is None or message.direction != "OUTBOUND_DRAFT":
        raise LookupError("Seller draft not found")
    if decision == ReviewStatus.EDITED:
        if not edited_body or not edited_body.strip():
            raise ValueError("An edited draft requires non-empty text")
        message.body = edited_body.strip()
    message.status = decision.value
    reviews = session.scalars(
        select(ManualReviewRecord)
        .where(
            ManualReviewRecord.listing_id == message.listing_id,
            ManualReviewRecord.review_type.in_(["SELLER_QUESTION_DRAFT", "SELLER_OFFER_DRAFT"]),
            ManualReviewRecord.status == ReviewStatus.PENDING.value,
        )
        .order_by(ManualReviewRecord.created_at.desc())
    ).all()
    review = next(
        (item for item in reviews if (item.proposed_value or {}).get("message_id") == message.id),
        None,
    )
    if review:
        review.status = decision.value
        review.resolution = {
            "actor": actor,
            "message_id": message.id,
            "external_message_sent": False,
        }
        review.resolved_at = datetime.now(UTC)
    session.add(
        SystemEventRecord(
            event_type="SELLER_DRAFT_REVIEWED",
            actor=actor,
            entity_type="seller_message",
            entity_id=message.id,
            details={"decision": decision.value, "external_message_sent": False},
        )
    )
    session.flush()
    return message


def apply_manual_override(
    session: Session,
    listing_id: str,
    *,
    action: ManualOverrideAction,
    actor: str,
    notes: str,
    value: dict[str, object] | None = None,
) -> dict[str, object]:
    listing = session.get(ListingRecord, listing_id)
    if listing is None:
        raise LookupError("Listing not found")
    payload = value or {}
    result: dict[str, object] = {"action": action.value, "listing_id": listing_id}
    if action in {ManualOverrideAction.CONFIRM_MODEL, ManualOverrideAction.CONFIRM_REVISION}:
        field_name = "model" if action == ManualOverrideAction.CONFIRM_MODEL else "revision"
        if "value" not in payload:
            raise ValueError("Confirmation requires a value")
        evidence = add_human_evidence(
            session,
            listing_id,
            field_name=field_name,
            value={"value": payload["value"]},
            notes=notes,
            verified_by=actor,
        )
        result["evidence_id"] = evidence.id
    elif action == ManualOverrideAction.CHANGE_SCORE:
        latest = session.scalar(
            select(CandidateScoreRecord)
            .where(CandidateScoreRecord.listing_id == listing_id)
            .order_by(CandidateScoreRecord.created_at.desc())
            .limit(1)
        )
        if latest is None:
            raise LookupError("Candidate has no score to override")
        allowed = {
            "deal_score",
            "jarvis_fit_score",
            "seller_confidence_score",
            "compatibility_confidence_score",
            "evidence_score",
            "risk_score",
            "opportunity_cost_score",
            "overall_candidate_score",
        }
        changes = {
            key: _score_override_value(item) for key, item in payload.items() if key in allowed
        }
        if not changes:
            raise ValueError("No supported score fields were supplied")
        values = {key: getattr(latest, key) for key in allowed}
        values.update(changes)
        overridden = CandidateScoreRecord(
            listing_id=listing_id,
            profile_id=latest.profile_id,
            scoring_version=latest.scoring_version,
            **values,
            deal_verdict=latest.deal_verdict,
            jarvis_verdict=latest.jarvis_verdict,
            buy_verdict=latest.buy_verdict,
            hard_blockers=latest.hard_blockers,
            missing_evidence=latest.missing_evidence,
            explanation=[*latest.explanation, f"Human score override by {actor}: {notes}"],
            economics=latest.economics,
            component_breakdown=latest.component_breakdown,
            human_override={"actor": actor, "notes": notes, "changes": changes},
        )
        session.add(overridden)
        session.flush()
        result["score_id"] = overridden.id
    elif action == ManualOverrideAction.MARK_FALSE_POSITIVE:
        listing.candidate_state = CandidateState.FILTERED.value
        result["candidate_state"] = listing.candidate_state
    elif action == ManualOverrideAction.REJECT_CANDIDATE:
        listing.candidate_state = CandidateState.REJECTED_BY_HUMAN.value
        listing.status = ListingStatus.REJECTED.value
        result["candidate_state"] = listing.candidate_state
    elif action == ManualOverrideAction.PROMOTE_INVESTIGATION:
        listing.candidate_state = CandidateState.INVESTIGATING.value
        result["candidate_state"] = listing.candidate_state
    elif action in {
        ManualOverrideAction.TRUST_SELLER,
        ManualOverrideAction.MARK_SELLER_SUSPICIOUS,
    }:
        if not listing.seller_id:
            raise LookupError("Listing has no seller record")
        from ..models import SellerRecord

        seller = session.get(SellerRecord, listing.seller_id)
        if seller is None:
            raise LookupError("Seller not found")
        if action == ManualOverrideAction.TRUST_SELLER:
            seller.trusted_override = True
            seller.suspicious_override = False
        else:
            seller.suspicious_override = True
            seller.trusted_override = False
        result["seller_id"] = seller.id
    elif action == ManualOverrideAction.FREEZE_CHAMPION:
        champion = session.scalar(
            select(ChampionRecord).where(ChampionRecord.listing_id == listing_id)
        )
        if champion is None:
            raise LookupError("Listing is not an active champion")
        champion.frozen = True
        result["champion_id"] = champion.id
    elif action == ManualOverrideAction.MANUAL_CHAMPION:
        if listing.profile_id is None or not payload.get("category"):
            raise ValueError("Manual champion requires listing profile and category")
        try:
            category = ChampionCategory(str(payload["category"])).value
        except ValueError as exc:
            raise ValueError("Manual champion category is unsupported") from exc
        champion = session.scalar(
            select(ChampionRecord).where(
                ChampionRecord.profile_id == listing.profile_id,
                ChampionRecord.category == category,
            )
        )
        now = datetime.now(UTC)
        score = session.scalar(
            select(CandidateScoreRecord)
            .where(CandidateScoreRecord.listing_id == listing_id)
            .order_by(CandidateScoreRecord.created_at.desc())
            .limit(1)
        )
        if champion and champion.listing_id:
            session.add(
                ChampionHistoryRecord(
                    champion_id=champion.id,
                    profile_id=champion.profile_id,
                    category=champion.category,
                    listing_id=champion.listing_id,
                    state=ChampionState.HISTORICAL_CHAMPION.value,
                    snapshot={
                        "listing_id": champion.listing_id,
                        "landed_cost_high": str(champion.landed_cost_high),
                        "reason": champion.reason,
                    },
                    reason=f"Manual champion override by {actor}: {notes}",
                    started_at=champion.established_at,
                    ended_at=now,
                )
            )
        if champion is None:
            champion = ChampionRecord(
                profile_id=listing.profile_id,
                category=category,
                reason=f"Manual champion override by {actor}: {notes}",
            )
            session.add(champion)
        champion.listing_id = listing_id
        champion.score_id = score.id if score else None
        champion.state = ChampionState.ACTIVE_CHAMPION.value
        champion.landed_cost_low = listing.landed_cost_low
        champion.landed_cost_high = listing.landed_cost_high
        champion.confidence = (score.evidence_score / 100) if score else 0
        champion.risk_score = score.risk_score if score else 100
        champion.reason = f"Manual champion override by {actor}: {notes}"
        champion.frozen = bool(payload.get("frozen", True))
        champion.established_at = now
        session.flush()
        result["champion_id"] = champion.id
    elif action == ManualOverrideAction.ADD_NOTES:
        note = str(payload.get("note", "")).strip()
        if not note:
            raise ValueError("Adding notes requires a non-empty note value")
        entry = f"[{datetime.now(UTC).isoformat()}] {actor}: {note}"
        listing.manual_notes = (
            f"{listing.manual_notes.rstrip()}\n{entry}" if listing.manual_notes else entry
        )
        result["notes_updated"] = True
    else:
        raise ValueError(f"Unsupported override action: {action}")
    session.add(
        ListingEventRecord(
            listing_id=listing_id,
            event_type=f"MANUAL_OVERRIDE_{action.value}",
            after={"value": payload},
            reason=notes,
            actor=actor,
        )
    )
    session.add(
        SystemEventRecord(
            event_type="MANUAL_OVERRIDE",
            actor=actor,
            entity_type="listing",
            entity_id=listing_id,
            details={"action": action.value, "notes": notes, "value": payload},
        )
    )
    session.flush()
    return result


def add_human_evidence(
    session: Session,
    listing_id: str,
    *,
    field_name: str,
    value: dict[str, object],
    notes: str,
    verified_by: str,
) -> EvidenceRecord:
    listing = session.get(ListingRecord, listing_id)
    if listing is None:
        raise LookupError("Listing not found")
    latest = session.scalar(
        select(EvidenceRecord)
        .where(EvidenceRecord.listing_id == listing_id, EvidenceRecord.field_name == field_name)
        .order_by(EvidenceRecord.created_at.desc())
        .limit(1)
    )
    evidence = EvidenceRecord(
        listing_id=listing_id,
        field_name=field_name,
        value=value,
        source=EvidenceSource.HUMAN_VERIFIED.value,
        confidence=1.0,
        supersedes_id=latest.id if latest else None,
        notes=f"Verified by {verified_by}: {notes}",
    )
    session.add(evidence)
    session.add(
        ListingEventRecord(
            listing_id=listing_id,
            event_type="HUMAN_EVIDENCE_ADDED",
            after={"field_name": field_name, "value": value},
            actor=verified_by,
        )
    )
    session.flush()
    return evidence


def review_purchase_recommendation(
    session: Session,
    listing_id: str,
    *,
    decision: ReviewStatus,
    actor: str,
    notes: str,
) -> PurchaseRecommendationRecord:
    if decision not in {ReviewStatus.APPROVED, ReviewStatus.REJECTED}:
        raise ValueError("Purchase recommendation decision must be APPROVED or REJECTED")
    listing = session.get(ListingRecord, listing_id)
    if listing is None:
        raise LookupError("Listing not found")
    recommendation = session.scalar(
        select(PurchaseRecommendationRecord)
        .where(PurchaseRecommendationRecord.listing_id == listing_id)
        .order_by(PurchaseRecommendationRecord.created_at.desc())
        .limit(1)
    )
    if recommendation is None:
        raise LookupError("Purchase recommendation not found")
    candidate_state = (
        CandidateState.APPROVED_BY_HUMAN
        if decision == ReviewStatus.APPROVED
        else CandidateState.REJECTED_BY_HUMAN
    )
    recommendation.state = candidate_state.value
    recommendation.human_decision = f"{decision.value} by {actor}: {notes}"
    listing.candidate_state = candidate_state.value
    if decision == ReviewStatus.REJECTED:
        listing.status = ListingStatus.REJECTED.value
    session.add(
        SystemEventRecord(
            event_type="PURCHASE_RECOMMENDATION_REVIEWED",
            actor=actor,
            entity_type="purchase_recommendation",
            entity_id=recommendation.id,
            details={
                "listing_id": listing_id,
                "decision": decision.value,
                "notes": notes,
                "external_purchase_executed": False,
            },
        )
    )
    session.flush()
    return recommendation


def mark_purchased_manually(
    session: Session,
    listing_id: str,
    *,
    requirement_category: str,
    cost: Decimal | None,
    notes: str,
    actor: str,
) -> OwnedComponentRecord:
    listing = session.get(ListingRecord, listing_id)
    if listing is None:
        raise LookupError("Listing not found")
    requirement = session.scalar(
        select(BuildRequirementRecord).where(
            BuildRequirementRecord.acquisition_profile_id == listing.profile_id,
            BuildRequirementRecord.category == requirement_category,
        )
    )
    if requirement is None:
        requirement = session.scalar(
            select(BuildRequirementRecord).where(
                BuildRequirementRecord.profile_id == listing.profile_id,
                BuildRequirementRecord.category == requirement_category,
            )
        )
    if requirement is None:
        raise LookupError("Build requirement not found for this listing profile")
    if requirement.status == "OWNED":
        raise ValueError("Build requirement is already fulfilled")
    now = datetime.now(UTC)
    requirement.status = "OWNED"
    requirement.fulfilled_at = now
    listing.status = ListingStatus.PURCHASED_MANUALLY.value
    listing.candidate_state = CandidateState.PURCHASED_MANUALLY.value
    owned = OwnedComponentRecord(
        build_requirement_id=requirement.id,
        listing_id=listing.id,
        description=listing.title,
        purchase_cost=cost,
        purchased_at=now,
        notes=notes,
    )
    session.add(owned)
    if requirement.acquisition_profile_id:
        completed_profile = session.get(SearchProfileRecord, requirement.acquisition_profile_id)
        if completed_profile:
            completed_profile.enabled = False
            completed_profile.priority = 0
            completed_profile.completion_status = "FULFILLED"
    remaining_requirements = session.scalars(
        select(BuildRequirementRecord).where(
            BuildRequirementRecord.profile_id == requirement.profile_id,
            BuildRequirementRecord.status.in_(["REQUIRED", "OPTIONAL", "DEFERRED"]),
            BuildRequirementRecord.id != requirement.id,
            BuildRequirementRecord.acquisition_profile_id.is_not(None),
        )
    ).all()
    for remaining in remaining_requirements:
        remaining_profile = session.get(SearchProfileRecord, remaining.acquisition_profile_id)
        if remaining_profile and remaining_profile.completion_status != "FULFILLED":
            remaining_profile.enabled = True
            remaining_profile.priority = min(
                100, max(remaining_profile.priority, remaining.priority) + 5
            )
    recommendation = session.scalar(
        select(PurchaseRecommendationRecord)
        .where(PurchaseRecommendationRecord.listing_id == listing_id)
        .order_by(PurchaseRecommendationRecord.created_at.desc())
        .limit(1)
    )
    if recommendation:
        recommendation.state = CandidateState.PURCHASED_MANUALLY.value
        recommendation.human_decision = f"Marked manually purchased by {actor}"
    session.add(
        ListingEventRecord(
            listing_id=listing.id,
            event_type="PURCHASED_MANUALLY",
            after={"requirement_category": requirement_category, "cost": str(cost)},
            actor=actor,
        )
    )
    session.add(
        SystemEventRecord(
            event_type="BUILD_REQUIREMENT_FULFILLED",
            actor=actor,
            entity_type="build_requirement",
            entity_id=requirement.id,
            details={"listing_id": listing.id, "category": requirement_category},
        )
    )
    session.flush()
    return owned
