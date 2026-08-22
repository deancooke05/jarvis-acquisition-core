from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


def uuid4_str() -> str:
    return str(uuid.uuid4())


class SearchProfileRecord(Base):
    __tablename__ = "search_profiles"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    priority: Mapped[int] = mapped_column(Integer, default=50, index=True)
    category: Mapped[str] = mapped_column(String(100), index=True)
    objective: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    config_hash: Mapped[str] = mapped_column(String(64))
    completion_status: Mapped[str] = mapped_column(String(50), default="SEARCHING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SearchQueryRecord(Base):
    __tablename__ = "search_queries"
    __table_args__ = (UniqueConstraint("profile_id", "query_text", name="uq_profile_query"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"), index=True)
    query_text: Mapped[str] = mapped_column(String(500))
    layer: Mapped[str] = mapped_column(String(50), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    base_weight: Mapped[float] = mapped_column(Float, default=1.0)
    learned_weight: Mapped[float] = mapped_column(Float, default=1.0)
    times_executed: Mapped[int] = mapped_column(Integer, default=0)
    results_found: Mapped[int] = mapped_column(Integer, default=0)
    unique_listings: Mapped[int] = mapped_column(Integer, default=0)
    relevant_candidates: Mapped[int] = mapped_column(Integer, default=0)
    serious_candidates: Mapped[int] = mapped_column(Integer, default=0)
    champion_challengers: Mapped[int] = mapped_column(Integer, default=0)
    champions_produced: Mapped[int] = mapped_column(Integer, default=0)
    false_positives: Mapped[int] = mapped_column(Integer, default=0)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SearchRunRecord(Base):
    __tablename__ = "search_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("search_profiles.id"), nullable=True, index=True
    )
    marketplace: Mapped[str] = mapped_column(String(50), index=True)
    status: Mapped[str] = mapped_column(String(50), default="RUNNING", index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    queries_executed: Mapped[int] = mapped_column(Integer, default=0)
    results_found: Mapped[int] = mapped_column(Integer, default=0)
    unique_listings: Mapped[int] = mapped_column(Integer, default=0)
    new_listings: Mapped[int] = mapped_column(Integer, default=0)
    serious_candidates: Mapped[int] = mapped_column(Integer, default=0)
    challengers: Mapped[int] = mapped_column(Integer, default=0)
    champion_changes: Mapped[int] = mapped_column(Integer, default=0)
    alerts_sent: Mapped[int] = mapped_column(Integer, default=0)
    api_usage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class SellerRecord(Base):
    __tablename__ = "sellers"
    __table_args__ = (UniqueConstraint("marketplace", "marketplace_seller_id", name="uq_seller"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    marketplace: Mapped[str] = mapped_column(String(50), index=True)
    marketplace_seller_id: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255))
    account_type: Mapped[str] = mapped_column(String(50), default="UNKNOWN")
    feedback_percentage: Mapped[float | None] = mapped_column(Float)
    feedback_count: Mapped[int | None] = mapped_column(Integer)
    sales_count: Mapped[int | None] = mapped_column(Integer)
    location: Mapped[str | None] = mapped_column(String(255))
    trusted_override: Mapped[bool | None] = mapped_column(Boolean)
    suspicious_override: Mapped[bool | None] = mapped_column(Boolean)
    communication_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ListingRecord(Base):
    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("marketplace", "marketplace_listing_id", name="uq_listing_marketplace_id"),
        Index("ix_listings_status_verified", "status", "last_verified"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("search_profiles.id"), nullable=True, index=True
    )
    marketplace: Mapped[str] = mapped_column(String(50), index=True)
    marketplace_listing_id: Mapped[str] = mapped_column(String(255))
    canonical_url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(String(1000))
    raw_description: Mapped[str] = mapped_column(Text, default="")
    normalized_description: Mapped[str] = mapped_column(Text, default="")
    currency: Mapped[str] = mapped_column(String(3), default="GBP")
    item_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    shipping_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    shipping_explicit_free: Mapped[bool] = mapped_column(Boolean, default=False)
    import_estimate_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    import_estimate_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    tax_estimate_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    tax_estimate_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    landed_cost_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    landed_cost_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    landed_cost_confidence: Mapped[str] = mapped_column(String(50), default="UNKNOWN")
    exchange_rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    exchange_rate_source: Mapped[str | None] = mapped_column(String(255))
    exchange_rate_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    condition: Mapped[str] = mapped_column(String(50), default="UNKNOWN")
    quantity: Mapped[int | None] = mapped_column(Integer)
    availability: Mapped[str] = mapped_column(String(100), default="UNKNOWN")
    listing_type: Mapped[str] = mapped_column(String(50), default="UNKNOWN")
    bid_count: Mapped[int | None] = mapped_column(Integer)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    best_offer: Mapped[bool | None] = mapped_column(Boolean)
    seller_id: Mapped[str | None] = mapped_column(ForeignKey("sellers.id"), index=True)
    item_location: Mapped[str | None] = mapped_column(String(255))
    collection_only: Mapped[bool] = mapped_column(Boolean, default=False)
    returns: Mapped[str | None] = mapped_column(Text)
    warranty: Mapped[str | None] = mapped_column(Text)
    buyer_protection: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(50), default="ACTIVE", index=True)
    candidate_state: Mapped[str] = mapped_column(String(50), default="DISCOVERED", index=True)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    risk_flags: Mapped[list[str]] = mapped_column(JSON, default=list)
    manual_notes: Mapped[str] = mapped_column(Text, default="")
    manual_verification_state: Mapped[str] = mapped_column(String(50), default="UNVERIFIED")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_verified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_hash: Mapped[str] = mapped_column(String(64))
    similarity_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ListingEventRecord(Base):
    __tablename__ = "listing_events"
    __table_args__ = (Index("ix_listing_events_listing_time", "listing_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(100), default="SYSTEM")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ListingProfileMatchRecord(Base):
    __tablename__ = "listing_profile_matches"
    __table_args__ = (
        UniqueConstraint("listing_id", "profile_id", name="uq_listing_profile_match"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"), index=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ListingImageRecord(Base):
    __tablename__ = "listing_images"
    __table_args__ = (UniqueConstraint("listing_id", "source_url", name="uq_listing_image_url"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    source_url: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0)
    download_status: Mapped[str] = mapped_column(String(50), default="NOT_DOWNLOADED")
    local_path: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    content_type: Mapped[str | None] = mapped_column(String(100))
    byte_size: Mapped[int | None] = mapped_column(Integer)
    ai_assessment: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    human_assessment: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ComponentRecord(Base):
    __tablename__ = "components"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    category: Mapped[str] = mapped_column(String(100), index=True)
    manufacturer: Mapped[str | None] = mapped_column(String(255))
    model: Mapped[str | None] = mapped_column(String(255), index=True)
    revision: Mapped[str | None] = mapped_column(String(100))
    part_number: Mapped[str | None] = mapped_column(String(255), index=True)
    specifications: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ListingComponentRecord(Base):
    __tablename__ = "listing_components"
    __table_args__ = (UniqueConstraint("listing_id", "component_id", name="uq_listing_component"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    component_id: Mapped[str] = mapped_column(ForeignKey("components.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    disposition: Mapped[str] = mapped_column(String(50), default="UNKNOWN")
    conservative_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    optimistic_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    value_confidence: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(50), default="DESCRIPTION")


class EvidenceRecord(Base):
    __tablename__ = "evidence"
    __table_args__ = (Index("ix_evidence_listing_field", "listing_id", "field_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    field_name: Mapped[str] = mapped_column(String(255), index=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(50))
    confidence: Mapped[float] = mapped_column(Float)
    image_id: Mapped[str | None] = mapped_column(ForeignKey("listing_images.id"))
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("evidence.id"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CandidateScoreRecord(Base):
    __tablename__ = "candidate_scores"
    __table_args__ = (Index("ix_candidate_score_listing_time", "listing_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"), index=True)
    scoring_version: Mapped[str] = mapped_column(String(50))
    deal_score: Mapped[float] = mapped_column(Float)
    jarvis_fit_score: Mapped[float] = mapped_column(Float)
    seller_confidence_score: Mapped[float] = mapped_column(Float)
    compatibility_confidence_score: Mapped[float] = mapped_column(Float)
    evidence_score: Mapped[float] = mapped_column(Float)
    risk_score: Mapped[float] = mapped_column(Float)
    opportunity_cost_score: Mapped[float] = mapped_column(Float)
    overall_candidate_score: Mapped[float] = mapped_column(Float, index=True)
    deal_verdict: Mapped[str] = mapped_column(String(50))
    jarvis_verdict: Mapped[str] = mapped_column(String(50))
    buy_verdict: Mapped[str] = mapped_column(String(50), index=True)
    hard_blockers: Mapped[list[str]] = mapped_column(JSON, default=list)
    missing_evidence: Mapped[list[str]] = mapped_column(JSON, default=list)
    explanation: Mapped[list[str]] = mapped_column(JSON, default=list)
    economics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    component_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    human_override: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AIAssessmentRecord(Base):
    __tablename__ = "ai_assessments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    provider: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(255))
    stage: Mapped[str] = mapped_column(String(50))
    prompt_version: Mapped[str] = mapped_column(String(50))
    schema_version: Mapped[str] = mapped_column(String(50))
    image_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    input_hash: Mapped[str] = mapped_column(String(64), index=True)
    structured_output: Mapped[dict[str, Any]] = mapped_column(JSON)
    raw_response: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    confidence: Mapped[float] = mapped_column(Float)
    usage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cost_estimate: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    deterministic_decision: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    human_override: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(50), default="COMPLETED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SellerMessageRecord(Base):
    __tablename__ = "seller_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    direction: Mapped[str] = mapped_column(String(20))
    message_type: Mapped[str] = mapped_column(String(50), default="MESSAGE")
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(50), default="PENDING")
    generated_by: Mapped[str] = mapped_column(String(100), default="HUMAN")
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    sent_externally_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChampionRecord(Base):
    __tablename__ = "champions"
    __table_args__ = (UniqueConstraint("profile_id", "category", name="uq_profile_champion"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"), index=True)
    category: Mapped[str] = mapped_column(String(100), index=True)
    listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"), index=True)
    score_id: Mapped[str | None] = mapped_column(ForeignKey("candidate_scores.id"))
    state: Mapped[str] = mapped_column(String(50), default="ACTIVE_CHAMPION")
    configuration: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    included: Mapped[list[str]] = mapped_column(JSON, default=list)
    missing: Mapped[list[str]] = mapped_column(JSON, default=list)
    landed_cost_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    landed_cost_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    risk_score: Mapped[float] = mapped_column(Float, default=100.0)
    reason: Mapped[str] = mapped_column(Text)
    previous_listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"))
    saving_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    saving_percentage: Mapped[float | None] = mapped_column(Float)
    frozen: Mapped[bool] = mapped_column(Boolean, default=False)
    established_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ChampionRouteMemberRecord(Base):
    __tablename__ = "champion_route_members"
    __table_args__ = (
        UniqueConstraint("champion_id", "listing_id", name="uq_champion_route_listing"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    champion_id: Mapped[str] = mapped_column(ForeignKey("champions.id"), index=True)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    score_id: Mapped[str] = mapped_column(ForeignKey("candidate_scores.id"))
    source_profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"), index=True)
    roles: Mapped[list[str]] = mapped_column(JSON, default=list)
    landed_cost_low: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    landed_cost_high: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    confidence: Mapped[float] = mapped_column(Float)
    risk_score: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChampionHistoryRecord(Base):
    __tablename__ = "champion_history"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    champion_id: Mapped[str] = mapped_column(ForeignKey("champions.id"), index=True)
    profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"), index=True)
    category: Mapped[str] = mapped_column(String(100), index=True)
    listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"))
    state: Mapped[str] = mapped_column(String(50), default="HISTORICAL_CHAMPION")
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BuildRequirementRecord(Base):
    __tablename__ = "build_requirements"
    __table_args__ = (UniqueConstraint("profile_id", "category", name="uq_build_requirement"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    profile_id: Mapped[str] = mapped_column(ForeignKey("search_profiles.id"), index=True)
    category: Mapped[str] = mapped_column(String(100), index=True)
    acquisition_profile_id: Mapped[str | None] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(50), default="REQUIRED")
    priority: Mapped[int] = mapped_column(Integer, default=50)
    minimum_specification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    estimated_cost_low: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    estimated_cost_high: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    best_listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"))
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OwnedComponentRecord(Base):
    __tablename__ = "owned_components"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    build_requirement_id: Mapped[str] = mapped_column(
        ForeignKey("build_requirements.id"), index=True
    )
    listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"))
    component_id: Mapped[str | None] = mapped_column(ForeignKey("components.id"))
    description: Mapped[str] = mapped_column(Text)
    purchase_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    purchased_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    notes: Mapped[str] = mapped_column(Text, default="")


class NotificationRecord(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_notification_dedupe"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    category: Mapped[str] = mapped_column(String(100), index=True)
    severity: Mapped[str] = mapped_column(String(50), default="INFO")
    listing_id: Mapped[str | None] = mapped_column(ForeignKey("listings.id"), index=True)
    champion_id: Mapped[str | None] = mapped_column(ForeignKey("champions.id"))
    provider: Mapped[str] = mapped_column(String(100))
    subject: Mapped[str] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(50), default="PENDING", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ManualReviewRecord(Base):
    __tablename__ = "manual_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    review_type: Mapped[str] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(50), default="PENDING", index=True)
    prompt: Mapped[str] = mapped_column(Text)
    proposed_value: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    resolution: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PurchaseRecommendationRecord(Base):
    __tablename__ = "purchase_recommendations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    listing_id: Mapped[str] = mapped_column(ForeignKey("listings.id"), index=True)
    state: Mapped[str] = mapped_column(String(50), default="DISCOVERED", index=True)
    rationale: Mapped[list[str]] = mapped_column(JSON, default=list)
    blockers: Mapped[list[str]] = mapped_column(JSON, default=list)
    recommendation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    human_decision: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SystemEventRecord(Base):
    __tablename__ = "system_events"
    __table_args__ = (Index("ix_system_events_type_time", "event_type", "created_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid4_str)
    event_type: Mapped[str] = mapped_column(String(100), index=True)
    severity: Mapped[str] = mapped_column(String(50), default="INFO")
    actor: Mapped[str] = mapped_column(String(100), default="SYSTEM")
    entity_type: Mapped[str | None] = mapped_column(String(100))
    entity_id: Mapped[str | None] = mapped_column(String(255), index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
