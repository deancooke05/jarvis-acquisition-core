from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from jarvis_acquisition_core.enums import ListingStatus, ManualOverrideAction, ReviewStatus
from jarvis_acquisition_core.models import (
    BuildRequirementRecord,
    CandidateScoreRecord,
    EvidenceRecord,
    ManualReviewRecord,
    SearchProfileRecord,
    SellerRecord,
    SystemEventRecord,
)
from jarvis_acquisition_core.services.builds import build_progress
from jarvis_acquisition_core.services.ingestion import (
    ingest_listing,
    reevaluate_existing_listing,
)
from jarvis_acquisition_core.services.review import (
    add_human_evidence,
    apply_manual_override,
    create_offer_draft,
    create_question_draft,
    generate_offer_draft,
    import_seller_response,
    mark_purchased_manually,
    review_purchase_recommendation,
    review_seller_draft,
)


def test_seller_question_draft_is_specific_and_never_sent(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    listing = listing_factory(
        title="H11SSL-i motherboard",
        raw_description="Untested; revision not shown",
    )
    with container.database.session() as session:
        result = ingest_listing(session, listing, profile, container.knowledge)
        message = create_question_draft(session, result.listing, ["revision", "working_condition"])
        assert "PCB revision" in message.body
        assert "POST" in message.body
        assert message.status == "PENDING"
        assert message.sent_externally_at is None


def test_seller_response_and_human_evidence_preserve_provenance(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        result = ingest_listing(
            session,
            listing_factory(
                title="H11SSL-i motherboard",
                raw_description="Untested; no revision shown",
            ),
            profile,
            container.knowledge,
        )
        listing_id = result.listing.id
    with container.database.session() as session:
        response = import_seller_response(
            session,
            listing_id,
            "Yes friend supports 7002",
            response_time_minutes=45,
            questions_answered=1,
            clarity_score=0.4,
            contradictions=0,
            evidence_supplied=False,
        )
        assert response.analysis is None
        seller = session.get(SellerRecord, result.listing.seller_id)
        assert seller is not None
        assert seller.communication_metrics["questions_answered"] == 1
        assert seller.communication_metrics["average_clarity_score"] == 0.4
        evidence = add_human_evidence(
            session,
            listing_id,
            field_name="revision",
            value={"value": "2.00"},
            notes="Read from exact PCB close-up",
            verified_by="Dean",
        )
        assert evidence.source == "HUMAN_VERIFIED"
        assert evidence.confidence == 1.0
        add_human_evidence(
            session,
            listing_id,
            field_name="working_condition",
            value={"value": True},
            notes="Observed successful POST",
            verified_by="Dean",
        )
        reevaluated = reevaluate_existing_listing(session, listing_id, profile, container.knowledge)
        assert "revision" not in reevaluated.score.missing_evidence
        assert "working_condition" not in reevaluated.score.missing_evidence
        assert reevaluated.score.compatibility_confidence_score >= 90
    with container.database.session() as session:
        sources = session.scalars(
            select(EvidenceRecord.source).where(EvidenceRecord.listing_id == listing_id)
        ).all()
        assert "HUMAN_VERIFIED" in sources


def test_offer_is_only_a_protected_platform_draft() -> None:
    draft = generate_offer_draft(
        type("Listing", (), {})(),  # runtime uses only arguments below
        champion_cost=Decimal("300"),
        risk_note="the exact board revision",
    )
    assert "protected-platform" in draft
    assert "£300.00" in draft
    assert "agree" not in draft.casefold()


def test_offer_draft_is_persisted_reviewable_and_never_sent(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        result = ingest_listing(session, listing_factory(), profile, container.knowledge)
        message = create_offer_draft(
            session,
            result.listing,
            champion_cost=Decimal("300"),
            risk_note="the exact revision",
        )
        assert message.message_type == "SELLER_OFFER"
        assert message.sent_externally_at is None
        reviewed = review_seller_draft(
            session,
            message.id,
            decision=ReviewStatus.EDITED,
            actor="Dean",
            edited_body="Would you consider £250 through the protected platform?",
        )
        assert reviewed.status == ReviewStatus.EDITED.value
        assert reviewed.sent_externally_at is None
        review = session.scalar(
            select(ManualReviewRecord).where(
                ManualReviewRecord.listing_id == result.listing.id,
                ManualReviewRecord.review_type == "SELLER_OFFER_DRAFT",
            )
        )
        assert review is not None
        assert review.status == ReviewStatus.EDITED.value


def test_manual_purchase_advances_build_requirement_without_external_action(
    container, listing_factory
) -> None:
    profile = container.profiles["h11ssl_rev2"]
    listing = listing_factory(
        profile_id=profile.id,
        marketplace_listing_id="core-board-purchase",
        canonical_url="https://example.com/core-board-purchase",
    )
    with container.database.session() as session:
        result = ingest_listing(session, listing, profile, container.knowledge)
        owned = mark_purchased_manually(
            session,
            result.listing.id,
            requirement_category="motherboard",
            cost=Decimal("269.50"),
            notes="Purchased by Dean outside the application",
            actor="Dean",
        )
        assert owned.purchase_cost == Decimal("269.50")
        assert result.listing.status == ListingStatus.PURCHASED_MANUALLY.value
        requirement = session.scalar(
            select(BuildRequirementRecord).where(
                BuildRequirementRecord.profile_id == "jarvis_core_platform",
                BuildRequirementRecord.category == "motherboard",
            )
        )
        assert requirement.status == "OWNED"
        search_profile = session.get(SearchProfileRecord, "h11ssl_rev2")
        assert search_profile.enabled is False
        assert search_profile.completion_status == "FULFILLED"
        remaining = session.scalars(
            select(BuildRequirementRecord).where(
                BuildRequirementRecord.profile_id == "jarvis_core_platform",
                BuildRequirementRecord.status == "REQUIRED",
            )
        ).all()
        assert any(item.category == "cpu" for item in remaining)
        progress = build_progress(session, "jarvis_core_platform")
        assert progress["owned_count"] == 1
        assert progress["required_remaining_count"] >= 1
        assert progress["estimated_phase1_total_high"] >= Decimal("269.50")


def test_manual_score_override_is_versioned_and_audited(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        result = ingest_listing(session, listing_factory(), profile, container.knowledge)
        outcome = apply_manual_override(
            session,
            result.listing.id,
            action=ManualOverrideAction.CHANGE_SCORE,
            actor="Dean",
            notes="Reviewed source evidence",
            value={"overall_candidate_score": 88},
        )
        assert outcome["score_id"]
        latest = session.scalar(
            select(CandidateScoreRecord)
            .where(CandidateScoreRecord.listing_id == result.listing.id)
            .order_by(CandidateScoreRecord.created_at.desc())
            .limit(1)
        )
        assert latest.overall_candidate_score == 88
        assert latest.human_override["actor"] == "Dean"
        assert session.scalar(
            select(SystemEventRecord).where(
                SystemEventRecord.event_type == "MANUAL_OVERRIDE",
                SystemEventRecord.entity_id == result.listing.id,
            )
        )


def test_add_notes_override_appends_and_is_audited(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        result = ingest_listing(session, listing_factory(), profile, container.knowledge)
        outcome = apply_manual_override(
            session,
            result.listing.id,
            action=ManualOverrideAction.ADD_NOTES,
            actor="Dean",
            notes="Recorded after inspecting the listing",
            value={"note": "Seller can provide a POST video tomorrow."},
        )
        assert outcome["notes_updated"] is True
        assert "POST video" in result.listing.manual_notes
        assert session.scalar(
            select(SystemEventRecord).where(
                SystemEventRecord.event_type == "MANUAL_OVERRIDE",
                SystemEventRecord.entity_id == result.listing.id,
            )
        )


def test_purchase_recommendation_approval_never_executes_purchase(
    container, listing_factory
) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        result = ingest_listing(session, listing_factory(), profile, container.knowledge)
        recommendation = review_purchase_recommendation(
            session,
            result.listing.id,
            decision=ReviewStatus.APPROVED,
            actor="Dean",
            notes="Approved as a recommendation only",
        )
        assert recommendation.state == "APPROVED_BY_HUMAN"
        assert result.listing.status == ListingStatus.ACTIVE.value
        assert recommendation.recommendation["external_purchase_available"] is False
