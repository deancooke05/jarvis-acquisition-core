from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..economics import calculate_economics
from ..enums import (
    Condition,
    EvidenceSource,
    ListingStatus,
    ListingType,
    Marketplace,
    SellerAccountType,
    VendorLockStatus,
)
from ..knowledge import KnowledgeBase
from ..models import (
    CandidateScoreRecord,
    ComponentRecord,
    EvidenceRecord,
    ListingComponentRecord,
    ListingEventRecord,
    ListingImageRecord,
    ListingProfileMatchRecord,
    ListingRecord,
    PurchaseRecommendationRecord,
    SellerRecord,
    SystemEventRecord,
)
from ..parser import parse_listing
from ..schemas import (
    ImageInput,
    ListingInput,
    ParsedComponent,
    ParsedEvidence,
    ParsedListing,
    ScoreResult,
    SearchProfile,
    SellerInput,
)
from ..scoring import score_candidate
from ..security import html_to_text, validate_public_url


@dataclass(slots=True)
class IngestionResult:
    listing: ListingRecord
    score: ScoreResult
    created: bool
    changed_fields: list[str]


def _json_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _similarity_hash(listing: ListingInput) -> str:
    def normalise(value: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", html_to_text(value).casefold()))

    value = {
        "seller": listing.seller.marketplace_seller_id.casefold(),
        "title": normalise(listing.title),
        "description": normalise(listing.raw_description)[:4000],
        "price": str(listing.item_price),
        "images": sorted(str(image.source_url) for image in listing.images),
    }
    return _json_hash(value)


def _upsert_seller(session: Session, listing: ListingInput) -> SellerRecord:
    source = listing.seller
    seller = session.scalar(
        select(SellerRecord).where(
            SellerRecord.marketplace == listing.marketplace.value,
            SellerRecord.marketplace_seller_id == source.marketplace_seller_id,
        )
    )
    if seller is None:
        seller = SellerRecord(
            marketplace=listing.marketplace.value,
            marketplace_seller_id=source.marketplace_seller_id,
            name=source.name,
            account_type=source.account_type.value,
            feedback_percentage=source.feedback_percentage,
            feedback_count=source.feedback_count,
            sales_count=source.sales_count,
            location=source.location,
            trusted_override=source.trusted_override,
            suspicious_override=source.suspicious_override,
            communication_metrics=source.communication_metrics,
            raw_payload=source.raw_payload,
        )
        session.add(seller)
        session.flush()
    else:
        seller.name = source.name
        seller.account_type = source.account_type.value
        seller.feedback_percentage = source.feedback_percentage
        seller.feedback_count = source.feedback_count
        seller.sales_count = source.sales_count
        seller.location = source.location
        seller.raw_payload = source.raw_payload
        if source.trusted_override is not None:
            seller.trusted_override = source.trusted_override
        if source.suspicious_override is not None:
            seller.suspicious_override = source.suspicious_override
        if source.communication_metrics:
            seller.communication_metrics = source.communication_metrics
    return seller


_CHANGE_FIELDS = {
    "title": "TITLE_CHANGED",
    "item_price": "PRICE_CHANGED",
    "shipping_cost": "SHIPPING_CHANGED",
    "raw_description": "DESCRIPTION_CHANGED",
    "quantity": "QUANTITY_CHANGED",
    "availability": "AVAILABILITY_CHANGED",
    "bid_count": "AUCTION_BID_CHANGED",
    "status": "STATUS_CHANGED",
    "seller_id": "SELLER_CHANGED",
}


def _record_changes(
    session: Session,
    record: ListingRecord,
    values: dict[str, Any],
) -> list[str]:
    changed: list[str] = []
    for field, event_type in _CHANGE_FIELDS.items():
        before = getattr(record, field)
        after = values[field]
        if before != after:
            resolved_event = event_type
            if field == "status":
                if after in {"ENDED", "SOLD", "REMOVED"}:
                    resolved_event = after
                elif before in {"ENDED", "SOLD", "REMOVED"} and after == "ACTIVE":
                    resolved_event = "REAPPEARED"
            session.add(
                ListingEventRecord(
                    listing_id=record.id,
                    event_type=resolved_event,
                    before={field: str(before) if before is not None else None},
                    after={field: str(after) if after is not None else None},
                )
            )
            changed.append(field)
    return changed


def _component_for(session: Session, component: Any) -> ComponentRecord:
    query = select(ComponentRecord).where(ComponentRecord.category == component.category)
    if component.model is not None:
        query = query.where(ComponentRecord.model == component.model)
    else:
        query = query.where(ComponentRecord.model.is_(None))
    if component.revision is not None:
        query = query.where(ComponentRecord.revision == component.revision)
    record = session.scalar(query.limit(1))
    if record is None:
        record = ComponentRecord(
            category=component.category,
            manufacturer=component.manufacturer,
            model=component.model,
            revision=component.revision,
            part_number=component.part_number,
            specifications=component.specifications,
        )
        session.add(record)
        session.flush()
    else:
        merged = dict(record.specifications)
        merged.update(
            {key: value for key, value in component.specifications.items() if value is not None}
        )
        record.specifications = merged
    return record


def _merge_authoritative_evidence(
    session: Session,
    listing_id: str,
    parsed: ParsedListing,
    profile: SearchProfile,
) -> None:
    records = session.scalars(
        select(EvidenceRecord)
        .where(
            EvidenceRecord.listing_id == listing_id,
            EvidenceRecord.source.in_(
                [
                    EvidenceSource.HUMAN_VERIFIED.value,
                    EvidenceSource.MANUFACTURER_DOCUMENTATION.value,
                ]
            ),
        )
        .order_by(EvidenceRecord.created_at.desc())
    ).all()
    latest: dict[str, EvidenceRecord] = {}
    for record in records:
        latest.setdefault(record.field_name, record)
    for field_name, record in latest.items():
        resolved = record.value.get("value", record.value)
        parsed.hard_facts[field_name] = resolved
        parsed.evidence.append(
            ParsedEvidence(
                field_name=field_name,
                value=record.value,
                source=record.source,
                confidence=record.confidence,
                notes=record.notes,
            )
        )
        if field_name == "revision":
            for component in parsed.components:
                if component.category == "motherboard":
                    component.revision = str(resolved)
            parsed.risk_flags = [flag for flag in parsed.risk_flags if flag != "REVISION_UNKNOWN"]
        elif field_name == "working_condition" and resolved is True:
            parsed.risk_flags = [
                flag
                for flag in parsed.risk_flags
                if flag not in {"NO_TESTING_EVIDENCE", "BROKEN_OR_PARTS"}
            ]
        elif field_name == "vendor_lock_status":
            try:
                parsed.vendor_lock_status = VendorLockStatus(str(resolved))
            except ValueError:
                pass
            else:
                if parsed.vendor_lock_status in {
                    VendorLockStatus.CONFIRMED_UNLOCKED,
                    VendorLockStatus.LIKELY_UNLOCKED,
                }:
                    parsed.risk_flags = [
                        flag
                        for flag in parsed.risk_flags
                        if flag not in {"VENDOR_LOCK_UNKNOWN", "VENDOR_LOCK_RISK"}
                    ]
        elif field_name == "model":
            category = profile.category if profile.category != "platform" else "motherboard"
            existing_component = next(
                (item for item in parsed.components if item.category == category), None
            )
            if existing_component:
                existing_component.model = str(resolved)
                existing_component.confidence = 1.0
                existing_component.source = record.source
            else:
                parsed.components.append(
                    ParsedComponent(
                        category=category,
                        model=str(resolved),
                        confidence=1.0,
                        source=record.source,
                    )
                )


def listing_input_from_record(session: Session, record: ListingRecord) -> ListingInput:
    seller_record = session.get(SellerRecord, record.seller_id) if record.seller_id else None
    images = session.scalars(
        select(ListingImageRecord)
        .where(ListingImageRecord.listing_id == record.id)
        .order_by(ListingImageRecord.position)
    ).all()
    return ListingInput(
        marketplace=Marketplace(record.marketplace),
        marketplace_listing_id=record.marketplace_listing_id,
        canonical_url=record.canonical_url,
        profile_id=record.profile_id,
        title=record.title,
        raw_description=record.raw_description,
        currency=record.currency,
        item_price=record.item_price,
        shipping_cost=record.shipping_cost,
        shipping_explicit_free=record.shipping_explicit_free,
        import_estimate_low=record.import_estimate_low,
        import_estimate_high=record.import_estimate_high,
        tax_estimate_low=record.tax_estimate_low,
        tax_estimate_high=record.tax_estimate_high,
        exchange_rate=record.exchange_rate,
        exchange_rate_source=record.exchange_rate_source,
        exchange_rate_at=record.exchange_rate_at,
        condition=Condition(record.condition),
        quantity=record.quantity,
        availability=record.availability,
        listing_type=ListingType(record.listing_type),
        bid_count=record.bid_count,
        end_time=record.end_time,
        best_offer=record.best_offer,
        seller=SellerInput(
            marketplace_seller_id=seller_record.marketplace_seller_id
            if seller_record
            else "unknown",
            name=seller_record.name if seller_record else "Unknown seller",
            account_type=SellerAccountType(seller_record.account_type)
            if seller_record
            else SellerAccountType.UNKNOWN,
            feedback_percentage=seller_record.feedback_percentage if seller_record else None,
            feedback_count=seller_record.feedback_count if seller_record else None,
            sales_count=seller_record.sales_count if seller_record else None,
            location=seller_record.location if seller_record else None,
            trusted_override=seller_record.trusted_override if seller_record else None,
            suspicious_override=seller_record.suspicious_override if seller_record else None,
            communication_metrics=seller_record.communication_metrics if seller_record else {},
            raw_payload=seller_record.raw_payload if seller_record else {},
        ),
        item_location=record.item_location,
        collection_only=record.collection_only,
        returns=record.returns,
        warranty=record.warranty,
        buyer_protection=record.buyer_protection,
        status=ListingStatus(record.status),
        images=[
            ImageInput(source_url=image.source_url, position=image.position)
            for image in images
            if image.source_url.startswith(("http://", "https://"))
        ],
        raw_payload=record.raw_payload,
        notes=record.manual_notes,
        last_verified=record.last_verified,
    )


def reevaluate_existing_listing(
    session: Session,
    listing_id: str,
    profile: SearchProfile,
    knowledge: KnowledgeBase,
) -> IngestionResult:
    record = session.get(ListingRecord, listing_id)
    if record is None:
        raise LookupError("Listing not found")
    return ingest_listing(
        session,
        listing_input_from_record(session, record),
        profile,
        knowledge,
        actor="SYSTEM_REEVALUATION",
    )


def ingest_listing(
    session: Session,
    listing: ListingInput,
    profile: SearchProfile,
    knowledge: KnowledgeBase,
    *,
    actor: str = "SYSTEM",
    champion_cost: Decimal | None = None,
) -> IngestionResult:
    validate_public_url(str(listing.canonical_url))
    seller = _upsert_seller(session, listing)
    now = datetime.now(UTC)
    payload = listing.model_dump(mode="json")
    source_hash = _json_hash(payload)
    record = session.scalar(
        select(ListingRecord).where(
            ListingRecord.marketplace == listing.marketplace.value,
            ListingRecord.marketplace_listing_id == listing.marketplace_listing_id,
        )
    )
    values = {
        "title": listing.title,
        "item_price": listing.item_price,
        "shipping_cost": listing.shipping_cost,
        "raw_description": listing.raw_description,
        "quantity": listing.quantity,
        "availability": listing.availability,
        "bid_count": listing.bid_count,
        "status": listing.status.value,
        "seller_id": seller.id,
    }
    created = record is None
    changed_fields: list[str] = []
    possible_relist: ListingRecord | None = None
    if record is None:
        similarity_hash = _similarity_hash(listing)
        possible_relist = session.scalar(
            select(ListingRecord)
            .where(
                ListingRecord.marketplace == listing.marketplace.value,
                ListingRecord.marketplace_listing_id != listing.marketplace_listing_id,
                ListingRecord.similarity_hash == similarity_hash,
            )
            .order_by(ListingRecord.last_seen.desc())
            .limit(1)
        )
        record = ListingRecord(
            profile_id=profile.id,
            marketplace=listing.marketplace.value,
            marketplace_listing_id=listing.marketplace_listing_id,
            canonical_url=str(listing.canonical_url),
            title=listing.title,
            raw_description=listing.raw_description,
            normalized_description=html_to_text(listing.raw_description),
            currency=listing.currency,
            item_price=listing.item_price,
            shipping_cost=listing.shipping_cost,
            shipping_explicit_free=listing.shipping_explicit_free,
            import_estimate_low=listing.import_estimate_low,
            import_estimate_high=listing.import_estimate_high,
            tax_estimate_low=listing.tax_estimate_low,
            tax_estimate_high=listing.tax_estimate_high,
            exchange_rate=listing.exchange_rate,
            exchange_rate_source=listing.exchange_rate_source,
            exchange_rate_at=listing.exchange_rate_at,
            condition=listing.condition.value,
            quantity=listing.quantity,
            availability=listing.availability,
            listing_type=listing.listing_type.value,
            bid_count=listing.bid_count,
            end_time=listing.end_time,
            best_offer=listing.best_offer,
            seller_id=seller.id,
            item_location=listing.item_location,
            collection_only=listing.collection_only,
            returns=listing.returns,
            warranty=listing.warranty,
            buyer_protection=listing.buyer_protection,
            status=listing.status.value,
            raw_payload=listing.raw_payload,
            manual_notes=listing.notes,
            first_seen=now,
            last_seen=now,
            last_verified=listing.last_verified or now,
            source_hash=source_hash,
            similarity_hash=similarity_hash,
        )
        session.add(record)
        session.flush()
        session.add(ListingEventRecord(listing_id=record.id, event_type="DISCOVERED", actor=actor))
        if possible_relist is not None:
            session.add(
                ListingEventRecord(
                    listing_id=record.id,
                    event_type="POSSIBLE_RELIST",
                    before={"possible_original_listing_id": possible_relist.id},
                    reason="Seller/title/description/price/image fingerprint matches another item ID.",
                    actor=actor,
                )
            )
        changed_fields = ["created"]
    else:
        changed_fields = _record_changes(session, record, values)
        record.profile_id = record.profile_id or profile.id
        record.canonical_url = str(listing.canonical_url)
        record.title = listing.title
        record.normalized_description = html_to_text(listing.raw_description)
        record.currency = listing.currency
        record.shipping_explicit_free = listing.shipping_explicit_free
        record.import_estimate_low = listing.import_estimate_low
        record.import_estimate_high = listing.import_estimate_high
        record.tax_estimate_low = listing.tax_estimate_low
        record.tax_estimate_high = listing.tax_estimate_high
        record.exchange_rate = listing.exchange_rate
        record.exchange_rate_source = listing.exchange_rate_source
        record.exchange_rate_at = listing.exchange_rate_at
        record.condition = listing.condition.value
        record.listing_type = listing.listing_type.value
        record.end_time = listing.end_time
        record.best_offer = listing.best_offer
        record.item_location = listing.item_location
        record.collection_only = listing.collection_only
        record.returns = listing.returns
        record.warranty = listing.warranty
        record.buyer_protection = listing.buyer_protection
        record.raw_payload = listing.raw_payload
        record.last_seen = now
        record.last_verified = listing.last_verified or now
        record.source_hash = source_hash
        record.similarity_hash = _similarity_hash(listing)
        for field, value in values.items():
            setattr(record, field, value)

    profile_match = session.scalar(
        select(ListingProfileMatchRecord).where(
            ListingProfileMatchRecord.listing_id == record.id,
            ListingProfileMatchRecord.profile_id == profile.id,
        )
    )
    if profile_match is None:
        session.add(ListingProfileMatchRecord(listing_id=record.id, profile_id=profile.id))
    else:
        profile_match.last_seen = now

    existing_image_urls = set(
        session.scalars(
            select(ListingImageRecord.source_url).where(ListingImageRecord.listing_id == record.id)
        )
    )
    incoming_image_urls = {str(image.source_url) for image in listing.images}
    if existing_image_urls and existing_image_urls != incoming_image_urls:
        session.add(
            ListingEventRecord(
                listing_id=record.id,
                event_type="IMAGES_CHANGED",
                before={"urls": sorted(existing_image_urls)},
                after={"urls": sorted(incoming_image_urls)},
                actor=actor,
            )
        )
        changed_fields.append("images")
    for image in listing.images:
        image_url = str(image.source_url)
        if image_url not in existing_image_urls:
            validate_public_url(image_url)
            session.add(
                ListingImageRecord(
                    listing_id=record.id,
                    source_url=image_url,
                    position=image.position,
                )
            )

    parsed = parse_listing(listing, profile, knowledge)
    _merge_authoritative_evidence(session, record.id, parsed, profile)
    economics = calculate_economics(
        listing,
        parsed,
        profile,
        champion_cost=champion_cost,
        desired_auction_saving=profile.alert_thresholds.minimum_champion_improvement_gbp,
    )
    score = score_candidate(listing, parsed, economics, profile)
    record.risk_flags = list(
        dict.fromkeys(
            [
                *parsed.risk_flags,
                *(["POSSIBLE_RELIST"] if possible_relist is not None else []),
            ]
        )
    )
    record.candidate_state = score.candidate_state.value
    record.landed_cost_low = economics.landed_cost.low
    record.landed_cost_high = economics.landed_cost.high
    record.landed_cost_confidence = economics.landed_cost.confidence.value

    for parsed_component in parsed.components:
        component = _component_for(session, parsed_component)
        link = session.scalar(
            select(ListingComponentRecord).where(
                ListingComponentRecord.listing_id == record.id,
                ListingComponentRecord.component_id == component.id,
            )
        )
        if link is None:
            session.add(
                ListingComponentRecord(
                    listing_id=record.id,
                    component_id=component.id,
                    quantity=parsed_component.quantity,
                    confidence=parsed_component.confidence,
                    disposition=parsed_component.disposition.value,
                    conservative_value=parsed_component.conservative_value_gbp,
                    optimistic_value=parsed_component.optimistic_value_gbp,
                    value_confidence=parsed_component.confidence
                    if parsed_component.conservative_value_gbp is not None
                    else None,
                    source=parsed_component.source,
                )
            )
        else:
            link.confidence = max(link.confidence, parsed_component.confidence)
            if parsed_component.disposition.value != "UNKNOWN":
                link.disposition = parsed_component.disposition.value
            if parsed_component.conservative_value_gbp is not None:
                link.conservative_value = parsed_component.conservative_value_gbp
                link.optimistic_value = (
                    parsed_component.optimistic_value_gbp or parsed_component.conservative_value_gbp
                )
                link.value_confidence = parsed_component.confidence

    for item in parsed.evidence:
        latest = session.scalar(
            select(EvidenceRecord)
            .where(
                EvidenceRecord.listing_id == record.id,
                EvidenceRecord.field_name == item.field_name,
                EvidenceRecord.source == item.source,
            )
            .order_by(EvidenceRecord.created_at.desc())
            .limit(1)
        )
        if latest is None or latest.value != item.value or latest.confidence != item.confidence:
            session.add(
                EvidenceRecord(
                    listing_id=record.id,
                    field_name=item.field_name,
                    value=item.value,
                    source=item.source,
                    confidence=item.confidence,
                    notes=item.notes,
                    supersedes_id=latest.id if latest else None,
                )
            )

    score_record = CandidateScoreRecord(
        listing_id=record.id,
        profile_id=profile.id,
        scoring_version=score.scoring_version,
        deal_score=score.deal_score,
        jarvis_fit_score=score.jarvis_fit_score,
        seller_confidence_score=score.seller_confidence_score,
        compatibility_confidence_score=score.compatibility_confidence_score,
        evidence_score=score.evidence_score,
        risk_score=score.risk_score,
        opportunity_cost_score=score.opportunity_cost_score,
        overall_candidate_score=score.overall_candidate_score,
        deal_verdict=score.deal_verdict.value,
        jarvis_verdict=score.jarvis_verdict.value,
        buy_verdict=score.buy_verdict.value,
        hard_blockers=score.hard_blockers,
        missing_evidence=score.missing_evidence,
        explanation=score.explanations,
        economics=score.economics.model_dump(mode="json"),
        component_breakdown={
            "components": [component.model_dump(mode="json") for component in parsed.components]
        },
    )
    session.add(score_record)
    recommendation = session.scalar(
        select(PurchaseRecommendationRecord)
        .where(PurchaseRecommendationRecord.listing_id == record.id)
        .order_by(PurchaseRecommendationRecord.created_at.desc())
        .limit(1)
    )
    recommendation_payload = {
        "buy_verdict": score.buy_verdict.value,
        "landed_cost": score.economics.landed_cost.model_dump(mode="json"),
        "external_purchase_available": False,
    }
    if recommendation is None:
        session.add(
            PurchaseRecommendationRecord(
                listing_id=record.id,
                state=score.candidate_state.value,
                rationale=score.explanations,
                blockers=score.hard_blockers + score.missing_evidence,
                recommendation=recommendation_payload,
            )
        )
    else:
        recommendation.state = score.candidate_state.value
        recommendation.rationale = score.explanations
        recommendation.blockers = score.hard_blockers + score.missing_evidence
        recommendation.recommendation = recommendation_payload
    session.add(
        SystemEventRecord(
            event_type="CANDIDATE_EVALUATED",
            actor=actor,
            entity_type="listing",
            entity_id=record.id,
            details={
                "score": score.overall_candidate_score,
                "buy_verdict": score.buy_verdict.value,
                "hard_blockers": score.hard_blockers,
            },
        )
    )
    session.flush()
    return IngestionResult(
        listing=record,
        score=score,
        created=created,
        changed_fields=changed_fields,
    )
