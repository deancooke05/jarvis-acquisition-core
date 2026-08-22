from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from .enums import (
    BuyVerdict,
    CandidateState,
    ChampionCategory,
    ComponentDisposition,
    Condition,
    CostConfidence,
    DealVerdict,
    JarvisVerdict,
    ListingStatus,
    ListingType,
    Marketplace,
    QueryLayer,
    SellerAccountType,
    VendorLockStatus,
)


class MoneyEstimate(BaseModel):
    low: Decimal | None = Field(default=None, ge=0)
    high: Decimal | None = Field(default=None, ge=0)
    currency: str = Field(default="GBP", min_length=3, max_length=3)
    confidence: CostConfidence = CostConfidence.UNKNOWN
    source: str | None = None
    as_of: datetime | None = None

    @model_validator(mode="after")
    def validate_range(self) -> MoneyEstimate:
        if self.low is not None and self.high is not None and self.high < self.low:
            raise ValueError("high must be greater than or equal to low")
        if self.confidence != CostConfidence.UNKNOWN and self.low is None:
            raise ValueError("a non-unknown estimate needs a low value")
        return self


class EvidencePolicy(BaseModel):
    minimum_score: float = Field(default=60, ge=0, le=100)
    minimum_compatibility_confidence: float = Field(default=0.8, ge=0, le=1)
    required_fields: list[str] = Field(default_factory=list)
    purchase_candidate_fields: list[str] = Field(default_factory=list)


class AIThresholds(BaseModel):
    classifier_score: float = Field(default=45, ge=0, le=100)
    deep_score: float = Field(default=70, ge=0, le=100)
    vision_score: float = Field(default=75, ge=0, le=100)
    forensic_value_gbp: Decimal = Field(default=Decimal("400"), ge=0)
    champion_saving_gbp: Decimal = Field(default=Decimal("20"), ge=0)


class AlertThresholds(BaseModel):
    serious_candidate_score: float = Field(default=65, ge=0, le=100)
    minimum_champion_improvement_gbp: Decimal = Field(default=Decimal("10"), ge=0)
    auction_warning_minutes: int = Field(default=120, ge=5)


class BuildRequirementSpec(BaseModel):
    category: str
    acquisition_profile_id: str | None = None
    status: Literal["REQUIRED", "OPTIONAL", "DEFERRED", "OWNED"] = "REQUIRED"
    priority: int = Field(default=50, ge=0, le=100)
    minimum_specification: dict[str, Any] = Field(default_factory=dict)
    estimated_cost: MoneyEstimate = Field(default_factory=MoneyEstimate)


class SearchProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str
    enabled: bool = True
    priority: int = Field(default=50, ge=0, le=100)
    category: str
    objective: str
    description: str = ""
    required_capabilities: list[str] = Field(default_factory=list)
    preferred_capabilities: list[str] = Field(default_factory=list)
    search_terms: dict[QueryLayer, list[str]]
    synonyms: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    common_misspellings: list[str] = Field(default_factory=list)
    bonus_terms: list[str] = Field(default_factory=list)
    negative_terms: list[str] = Field(default_factory=list)
    reject_terms: list[str] = Field(default_factory=list)
    known_compatible: list[str] = Field(default_factory=list)
    known_incompatible: list[str] = Field(default_factory=list)
    price_guidance: dict[str, MoneyEstimate] = Field(default_factory=dict)
    evidence_policy: EvidencePolicy = Field(default_factory=EvidencePolicy)
    risk_tolerances: dict[str, Any] = Field(default_factory=dict)
    ai_thresholds: AIThresholds = Field(default_factory=AIThresholds)
    alert_thresholds: AlertThresholds = Field(default_factory=AlertThresholds)
    champion_categories: list[ChampionCategory] = Field(
        default_factory=lambda: [ChampionCategory.PROFILE_DEFAULT]
    )
    completion_status: str = "SEARCHING"
    listing_freshness_hours: int = Field(default=24, ge=1, le=720)
    scan_frequency_minutes: int = Field(default=60, ge=5, le=10080)
    watch_mode: bool = False
    build_requirements: list[BuildRequirementSpec] = Field(default_factory=list)
    scoring_weights: dict[str, float] = Field(default_factory=dict)
    profile_version: str = "1.0.0"

    def iter_queries(self) -> list[tuple[QueryLayer, str]]:
        seen: set[str] = set()
        result: list[tuple[QueryLayer, str]] = []
        for layer in QueryLayer:
            for query in self.search_terms.get(layer, []):
                normalized = " ".join(query.casefold().split())
                if normalized and normalized not in seen:
                    seen.add(normalized)
                    result.append((layer, query.strip()))
        return result


class SellerInput(BaseModel):
    marketplace_seller_id: str = "unknown"
    name: str = "Unknown seller"
    account_type: SellerAccountType = SellerAccountType.UNKNOWN
    feedback_percentage: float | None = Field(default=None, ge=0, le=100)
    feedback_count: int | None = Field(default=None, ge=0)
    sales_count: int | None = Field(default=None, ge=0)
    location: str | None = None
    trusted_override: bool | None = None
    suspicious_override: bool | None = None
    communication_metrics: dict[str, Any] = Field(default_factory=dict)
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class ImageInput(BaseModel):
    source_url: HttpUrl
    position: int = Field(default=0, ge=0)


class DeclaredComponentInput(BaseModel):
    """A component explicitly supplied during manual or adapter ingestion."""

    category: str = Field(min_length=1, max_length=100)
    manufacturer: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    revision: str | None = Field(default=None, max_length=100)
    part_number: str | None = Field(default=None, max_length=255)
    quantity: int = Field(default=1, ge=1, le=1000)
    confidence: float = Field(default=0.8, ge=0, le=1)
    disposition: ComponentDisposition = ComponentDisposition.UNKNOWN
    conservative_value_gbp: Decimal | None = Field(default=None, ge=0)
    optimistic_value_gbp: Decimal | None = Field(default=None, ge=0)
    specifications: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_value_range(self) -> DeclaredComponentInput:
        if self.optimistic_value_gbp is not None and self.conservative_value_gbp is None:
            raise ValueError("optimistic component value requires a conservative value")
        if (
            self.conservative_value_gbp is not None
            and self.optimistic_value_gbp is not None
            and self.optimistic_value_gbp < self.conservative_value_gbp
        ):
            raise ValueError("optimistic component value cannot be below conservative value")
        return self


class ListingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marketplace: Marketplace
    marketplace_listing_id: str = Field(min_length=1, max_length=255)
    canonical_url: HttpUrl
    profile_id: str | None = None
    title: str = Field(min_length=1, max_length=1000)
    raw_description: str = ""
    currency: str = Field(default="GBP", min_length=3, max_length=3)
    item_price: Decimal | None = Field(default=None, ge=0)
    shipping_cost: Decimal | None = Field(default=None, ge=0)
    shipping_explicit_free: bool = False
    import_estimate_low: Decimal | None = Field(default=None, ge=0)
    import_estimate_high: Decimal | None = Field(default=None, ge=0)
    tax_estimate_low: Decimal | None = Field(default=None, ge=0)
    tax_estimate_high: Decimal | None = Field(default=None, ge=0)
    exchange_rate: Decimal | None = Field(default=None, gt=0)
    exchange_rate_source: str | None = None
    exchange_rate_at: datetime | None = None
    condition: Condition = Condition.UNKNOWN
    quantity: int | None = Field(default=None, ge=0)
    availability: str = "UNKNOWN"
    listing_type: ListingType = ListingType.UNKNOWN
    bid_count: int | None = Field(default=None, ge=0)
    end_time: datetime | None = None
    best_offer: bool | None = None
    seller: SellerInput = Field(default_factory=SellerInput)
    item_location: str | None = None
    collection_only: bool = False
    returns: str | None = None
    warranty: str | None = None
    buyer_protection: str | None = None
    status: ListingStatus = ListingStatus.ACTIVE
    images: list[ImageInput] = Field(default_factory=list)
    included_components: list[DeclaredComponentInput] = Field(default_factory=list)
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""
    last_verified: datetime | None = None

    @field_validator("currency")
    @classmethod
    def uppercase_currency(cls, value: str) -> str:
        return value.upper()

    @model_validator(mode="after")
    def explicit_shipping(self) -> ListingInput:
        if self.shipping_explicit_free and self.shipping_cost not in {None, Decimal("0")}:
            raise ValueError("free shipping conflicts with non-zero shipping cost")
        if self.exchange_rate is not None and (
            self.exchange_rate_source is None or self.exchange_rate_at is None
        ):
            raise ValueError("exchange rate requires source and timestamp")
        return self


class ParsedComponent(BaseModel):
    category: str
    manufacturer: str | None = None
    model: str | None = None
    revision: str | None = None
    part_number: str | None = None
    quantity: int = 1
    confidence: float = Field(ge=0, le=1)
    source: str
    specifications: dict[str, Any] = Field(default_factory=dict)
    disposition: ComponentDisposition = ComponentDisposition.UNKNOWN
    conservative_value_gbp: Decimal | None = Field(default=None, ge=0)
    optimistic_value_gbp: Decimal | None = Field(default=None, ge=0)


class ParsedEvidence(BaseModel):
    field_name: str
    value: dict[str, Any]
    source: str
    confidence: float = Field(ge=0, le=1)
    notes: str | None = None


class ParsedListing(BaseModel):
    components: list[ParsedComponent] = Field(default_factory=list)
    evidence: list[ParsedEvidence] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    detected_terms: list[str] = Field(default_factory=list)
    vendor_lock_status: VendorLockStatus = VendorLockStatus.UNKNOWN
    hard_facts: dict[str, Any] = Field(default_factory=dict)


class EconomicsResult(BaseModel):
    original_price: MoneyEstimate
    landed_cost: MoneyEstimate
    reusable_value: MoneyEstimate
    resale_value: MoneyEstimate
    completion_cost: MoneyEstimate
    bare_platform_cost: MoneyEstimate
    as_listed_net_cost: MoneyEstimate
    equivalent_build_cost: MoneyEstimate
    jarvis_ready_cost: MoneyEstimate
    final_jarvis_core_cost: MoneyEstimate
    maximum_sensible_bid: Decimal | None = None
    missing_items: list[str] = Field(default_factory=list)
    included_items: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class ScoreResult(BaseModel):
    scoring_version: str = "1.0.0"
    deal_score: float = Field(ge=0, le=100)
    jarvis_fit_score: float = Field(ge=0, le=100)
    seller_confidence_score: float = Field(ge=0, le=100)
    compatibility_confidence_score: float = Field(ge=0, le=100)
    evidence_score: float = Field(ge=0, le=100)
    risk_score: float = Field(ge=0, le=100)
    opportunity_cost_score: float = Field(ge=0, le=100)
    overall_candidate_score: float = Field(ge=0, le=100)
    deal_verdict: DealVerdict
    jarvis_verdict: JarvisVerdict
    buy_verdict: BuyVerdict
    candidate_state: CandidateState
    hard_blockers: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    explanations: list[str] = Field(default_factory=list)
    economics: EconomicsResult


class AIComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    manufacturer: str | None
    model: str | None
    revision: str | None
    confidence: float = Field(ge=0, le=1)
    evidence: str


class AIRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str | None
    confidence: float = Field(ge=0, le=1)
    evidence_source: str | None
    image_position: int | None


class AIAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    candidate_type: str
    identified_components: list[AIComponent]
    model_confidence: float = Field(ge=0, le=1)
    revision: AIRevision
    image_evidence: list[str]
    compatibility_assessment: str
    missing_evidence: list[str]
    risk_flags: list[str]
    suspicion_flags: list[str]
    seller_questions: list[str]
    suggested_search_queries: list[str]
    qualitative_deal_assessment: str
    qualitative_jarvis_assessment: str
    reasoning_summary: str
    confidence: float = Field(ge=0, le=1)


class ReasoningPacket(BaseModel):
    packet_version: Literal["1.0.0"] = "1.0.0"
    candidate_id: str
    target_profile: dict[str, Any]
    candidate_facts: dict[str, Any]
    current_champion: dict[str, Any] | None
    untrusted_listing_description: str
    images: list[dict[str, Any]]
    missing_evidence: list[str]
    questions: list[str]
    expected_schema: dict[str, Any]
