from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, cast
from uuid import uuid4

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .ai.base import AIProviderError
from .application import ApplicationContainer
from .config import Settings, get_settings
from .enums import (
    CandidateState,
    ListingStatus,
    ManualOverrideAction,
    Marketplace,
    ReviewStatus,
)
from .models import (
    AIAssessmentRecord,
    CandidateScoreRecord,
    ChampionHistoryRecord,
    ChampionRecord,
    EvidenceRecord,
    ListingEventRecord,
    ListingImageRecord,
    ListingProfileMatchRecord,
    ListingRecord,
    ManualReviewRecord,
    NotificationRecord,
    PurchaseRecommendationRecord,
    SearchProfileRecord,
    SearchQueryRecord,
    SearchRunRecord,
    SellerMessageRecord,
    SellerRecord,
    SystemEventRecord,
)
from .schemas import ListingInput, SearchProfile, SellerInput
from .services.backup import create_backup
from .services.builds import build_progress
from .services.health import health_report
from .services.images import ImageDownloadError, store_manual_image
from .services.ingestion import ingest_listing, reevaluate_existing_listing
from .services.reasoning import (
    analyse_candidate,
    build_reasoning_packet,
    import_manual_assessment,
    packet_markdown,
)
from .services.review import (
    add_human_evidence,
    apply_manual_override,
    create_offer_draft,
    create_question_draft,
    import_seller_response,
    mark_purchased_manually,
    review_purchase_recommendation,
    review_seller_draft,
)

PACKAGE_ROOT = Path(__file__).resolve().parent


class SellerResponseRequest(BaseModel):
    body: str = Field(min_length=1, max_length=20_000)
    response_time_minutes: int | None = Field(default=None, ge=0)
    questions_answered: int | None = Field(default=None, ge=0, le=100)
    clarity_score: float | None = Field(default=None, ge=0, le=1)
    contradictions: int | None = Field(default=None, ge=0, le=100)
    evidence_supplied: bool | None = None


class HumanEvidenceRequest(BaseModel):
    field_name: str = Field(min_length=1, max_length=255)
    value: dict[str, object]
    notes: str = Field(min_length=1, max_length=5000)
    verified_by: str = Field(min_length=1, max_length=255)


class PurchaseRequest(BaseModel):
    requirement_category: str
    cost: Decimal | None = Field(default=None, ge=0)
    notes: str = ""
    actor: str = Field(min_length=1)


class ManualOverrideRequest(BaseModel):
    action: ManualOverrideAction
    actor: str = Field(min_length=1, max_length=255)
    notes: str = Field(min_length=1, max_length=5000)
    value: dict[str, object] = Field(default_factory=dict)


class DraftReviewRequest(BaseModel):
    decision: ReviewStatus
    actor: str = Field(min_length=1, max_length=255)
    edited_body: str | None = Field(default=None, max_length=20_000)


class RecommendationReviewRequest(BaseModel):
    decision: ReviewStatus
    actor: str = Field(min_length=1, max_length=255)
    notes: str = Field(min_length=1, max_length=5000)


class QueryReviewRequest(BaseModel):
    decision: ReviewStatus
    actor: str = Field(min_length=1, max_length=255)
    notes: str = Field(min_length=1, max_length=5000)


def _container(request: Request) -> ApplicationContainer:
    return cast(ApplicationContainer, request.app.state.container)


def _require_admin(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_admin_token: Annotated[str | None, Header()] = None,
) -> None:
    container = _container(request)
    configured = container.settings.api_admin_token
    if configured:
        supplied = x_admin_token
        if authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:]
        if not supplied or not secrets.compare_digest(supplied, configured.get_secret_value()):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin token required"
            )
        return
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Write operations are loopback-only until an admin token is configured",
        )


Admin = Annotated[None, Depends(_require_admin)]


def _profile_for(container: ApplicationContainer, profile_id: str | None) -> SearchProfile:
    if not profile_id or profile_id not in container.profiles:
        raise HTTPException(status_code=404, detail="Profile not found")
    return container.profiles[profile_id]


def _listing_dict(listing: ListingRecord) -> dict[str, Any]:
    return {
        "id": listing.id,
        "profile_id": listing.profile_id,
        "marketplace": listing.marketplace,
        "marketplace_listing_id": listing.marketplace_listing_id,
        "canonical_url": listing.canonical_url,
        "title": listing.title,
        "currency": listing.currency,
        "item_price": listing.item_price,
        "shipping_cost": listing.shipping_cost,
        "landed_cost_low": listing.landed_cost_low,
        "landed_cost_high": listing.landed_cost_high,
        "landed_cost_confidence": listing.landed_cost_confidence,
        "condition": listing.condition,
        "availability": listing.availability,
        "listing_type": listing.listing_type,
        "end_time": listing.end_time,
        "seller_id": listing.seller_id,
        "item_location": listing.item_location,
        "returns": listing.returns,
        "warranty": listing.warranty,
        "buyer_protection": listing.buyer_protection,
        "status": listing.status,
        "candidate_state": listing.candidate_state,
        "risk_flags": listing.risk_flags,
        "manual_notes": listing.manual_notes,
        "first_seen": listing.first_seen,
        "last_seen": listing.last_seen,
        "last_verified": listing.last_verified,
    }


def _positive_decimal(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite():
            return Decimal("0")
        return amount if amount > 0 else Decimal("0")
    except (ArithmeticError, TypeError, ValueError):
        return Decimal("0")


def _champion_cumulative_saving(session: Session, champion: ChampionRecord) -> Decimal:
    total = _positive_decimal(champion.saving_amount)
    snapshots = session.scalars(
        select(ChampionHistoryRecord.snapshot).where(
            ChampionHistoryRecord.profile_id == champion.profile_id,
            ChampionHistoryRecord.category == champion.category,
        )
    ).all()
    total += sum(
        (_positive_decimal(snapshot.get("saving_amount")) for snapshot in snapshots),
        start=Decimal("0"),
    )
    return total.quantize(Decimal("0.01"))


def _score_economic_high(score: CandidateScoreRecord | None) -> Decimal | None:
    if score is None:
        return None
    economics = score.economics or {}
    for view in ("equivalent_build_cost", "jarvis_ready_cost", "landed_cost"):
        estimate = economics.get(view, {})
        raw = estimate.get("high") or estimate.get("low")
        if raw is not None:
            return Decimal(str(raw))
    return None


def _listing_detail(container: ApplicationContainer, listing_id: str) -> dict[str, Any]:
    with container.database.session() as session:
        listing = session.get(ListingRecord, listing_id)
        if listing is None:
            raise HTTPException(status_code=404, detail="Listing not found")
        seller = session.get(SellerRecord, listing.seller_id) if listing.seller_id else None
        scores = session.scalars(
            select(CandidateScoreRecord)
            .where(CandidateScoreRecord.listing_id == listing_id)
            .order_by(CandidateScoreRecord.created_at.desc())
        ).all()
        evidence = session.scalars(
            select(EvidenceRecord)
            .where(EvidenceRecord.listing_id == listing_id)
            .order_by(EvidenceRecord.created_at.desc())
        ).all()
        images = session.scalars(
            select(ListingImageRecord)
            .where(ListingImageRecord.listing_id == listing_id)
            .order_by(ListingImageRecord.position)
        ).all()
        events = session.scalars(
            select(ListingEventRecord)
            .where(ListingEventRecord.listing_id == listing_id)
            .order_by(ListingEventRecord.created_at.desc())
        ).all()
        ai = session.scalars(
            select(AIAssessmentRecord)
            .where(AIAssessmentRecord.listing_id == listing_id)
            .order_by(AIAssessmentRecord.created_at.desc())
        ).all()
        messages = session.scalars(
            select(SellerMessageRecord)
            .where(SellerMessageRecord.listing_id == listing_id)
            .order_by(SellerMessageRecord.created_at.desc())
        ).all()
        profile_matches = list(
            session.scalars(
                select(ListingProfileMatchRecord.profile_id).where(
                    ListingProfileMatchRecord.listing_id == listing_id
                )
            ).all()
        )
        comparison_profile_ids = set(profile_matches)
        if listing.profile_id:
            comparison_profile_ids.add(listing.profile_id)
        champions = (
            session.scalars(
                select(ChampionRecord)
                .where(
                    ChampionRecord.profile_id.in_(comparison_profile_ids),
                    ChampionRecord.listing_id.is_not(None),
                )
                .order_by(ChampionRecord.profile_id, ChampionRecord.category)
            ).all()
            if comparison_profile_ids
            else []
        )
        champion_comparisons: list[dict[str, Any]] = []
        for champion in champions:
            candidate_score = session.scalar(
                select(CandidateScoreRecord)
                .where(
                    CandidateScoreRecord.listing_id == listing_id,
                    CandidateScoreRecord.profile_id == champion.profile_id,
                )
                .order_by(CandidateScoreRecord.created_at.desc())
                .limit(1)
            )
            candidate_cost = _score_economic_high(candidate_score)
            difference = (
                champion.landed_cost_high - candidate_cost
                if champion.landed_cost_high is not None and candidate_cost is not None
                else None
            )
            champion_comparisons.append(
                {
                    "profile_id": champion.profile_id,
                    "category": champion.category,
                    "champion_listing_id": champion.listing_id,
                    "is_this_listing": champion.listing_id == listing_id,
                    "champion_cost_high": champion.landed_cost_high,
                    "candidate_cost_high": candidate_cost,
                    "difference": difference,
                    "confidence": champion.confidence,
                    "reason": champion.reason,
                }
            )
        return {
            "listing": _listing_dict(listing),
            "raw_description": listing.raw_description,
            "seller": {
                "name": seller.name,
                "account_type": seller.account_type,
                "feedback_percentage": seller.feedback_percentage,
                "feedback_count": seller.feedback_count,
                "location": seller.location,
            }
            if seller
            else None,
            "scores": [
                {
                    "id": score.id,
                    "overall": score.overall_candidate_score,
                    "deal": score.deal_score,
                    "jarvis_fit": score.jarvis_fit_score,
                    "seller_confidence": score.seller_confidence_score,
                    "compatibility": score.compatibility_confidence_score,
                    "evidence": score.evidence_score,
                    "risk": score.risk_score,
                    "opportunity_cost": score.opportunity_cost_score,
                    "deal_verdict": score.deal_verdict,
                    "jarvis_verdict": score.jarvis_verdict,
                    "buy_verdict": score.buy_verdict,
                    "blockers": score.hard_blockers,
                    "missing_evidence": score.missing_evidence,
                    "explanation": score.explanation,
                    "economics": score.economics,
                    "components": score.component_breakdown.get("components", []),
                    "created_at": score.created_at,
                }
                for score in scores
            ],
            "evidence": [
                {
                    "field": item.field_name,
                    "value": item.value,
                    "source": item.source,
                    "confidence": item.confidence,
                    "notes": item.notes,
                    "created_at": item.created_at,
                }
                for item in evidence
            ],
            "images": [
                {
                    "id": image.id,
                    "source_url": image.source_url,
                    "position": image.position,
                    "status": image.download_status,
                    "sha256": image.sha256,
                    "ai_assessment": image.ai_assessment,
                    "human_assessment": image.human_assessment,
                }
                for image in images
            ],
            "events": [
                {
                    "type": event.event_type,
                    "reason": event.reason,
                    "actor": event.actor,
                    "created_at": event.created_at,
                }
                for event in events
            ],
            "ai_assessments": [assessment.structured_output for assessment in ai],
            "seller_messages": [
                {
                    "id": message.id,
                    "direction": message.direction,
                    "type": message.message_type,
                    "body": message.body,
                    "status": message.status,
                    "created_at": message.created_at,
                }
                for message in messages
            ],
            "matched_profiles": profile_matches,
            "champion_comparisons": champion_comparisons,
        }


def _reconsider_candidate(
    container: ApplicationContainer,
    session: Session,
    listing: ListingRecord,
    profile: SearchProfile,
) -> list[dict[str, Any]]:
    score = session.scalar(
        select(CandidateScoreRecord)
        .where(
            CandidateScoreRecord.listing_id == listing.id,
            CandidateScoreRecord.profile_id == profile.id,
        )
        .order_by(CandidateScoreRecord.created_at.desc())
        .limit(1)
    )
    if score is None:
        return []
    decisions = [
        {
            "category": category.value,
            "state": decision.state.value,
            "changed": decision.changed,
            "reason": decision.reason,
        }
        for category in profile.champion_categories
        for decision in [container.champions.consider(session, listing, score, profile, category)]
    ]
    core_profile = container.profiles.get("jarvis_core_platform")
    if core_profile is not None:
        decisions.extend(
            {
                "category": decision.champion.category if decision.champion else "UNKNOWN",
                "state": decision.state.value,
                "changed": decision.changed,
                "reason": decision.reason,
            }
            for decision in container.champions.optimise_composite_routes(
                session, core_profile, container.profiles
            )
        )
    return decisions


def _offer_draft(
    session: Session,
    listing: ListingRecord,
) -> SellerMessageRecord:
    champion = session.scalar(
        select(ChampionRecord)
        .where(
            ChampionRecord.profile_id == listing.profile_id,
            ChampionRecord.listing_id.is_not(None),
        )
        .order_by(ChampionRecord.landed_cost_high.asc().nullslast())
        .limit(1)
    )
    risk_note = ", ".join(listing.risk_flags[:3]) if listing.risk_flags else None
    return create_offer_draft(
        session,
        listing,
        champion_cost=champion.landed_cost_high if champion else None,
        risk_note=risk_note,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    selected_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = ApplicationContainer(selected_settings)
        app.state.container = container
        container.scheduler.start()
        try:
            yield
        finally:
            await container.close()

    app = FastAPI(
        title="JARVIS Acquisition Core",
        version="0.1.0",
        description="Human-controlled acquisition and procurement intelligence.",
        lifespan=lifespan,
    )
    app.mount("/static", StaticFiles(directory=PACKAGE_ROOT / "static"), name="static")
    templates = Jinja2Templates(directory=PACKAGE_ROOT / "templates")

    def _render(name: str, context: dict[str, Any]) -> HTMLResponse:
        return templates.TemplateResponse(
            request=cast(Request, context["request"]), name=name, context=context
        )

    @app.get("/api/v1/health")
    def api_health(request: Request) -> dict[str, Any]:
        container = _container(request)
        return health_report(
            container.database,
            container.settings,
            container.marketplace,
            container.ai_provider,
            container.notification_providers,
            container.scheduler,
        )

    @app.get("/api/v1/configuration")
    def api_configuration(request: Request) -> dict[str, object]:
        return _container(request).settings.public_status()

    @app.get("/api/v1/profiles")
    def api_profiles(request: Request) -> list[dict[str, Any]]:
        container = _container(request)
        with container.database.session() as session:
            states = {
                state.id: state for state in session.scalars(select(SearchProfileRecord)).all()
            }
        payloads: list[dict[str, Any]] = []
        for profile in container.profiles.values():
            payload = profile.model_dump(mode="json")
            state = states.get(profile.id)
            if state:
                payload.update(
                    enabled=state.enabled,
                    priority=state.priority,
                    completion_status=state.completion_status,
                )
            payloads.append(payload)
        return payloads

    @app.get("/api/v1/profiles/{profile_id}")
    def api_profile(request: Request, profile_id: str) -> dict[str, Any]:
        _profile_for(_container(request), profile_id)
        return next(profile for profile in api_profiles(request) if profile["id"] == profile_id)

    @app.get("/api/v1/listings")
    def api_listings(
        request: Request,
        profile_id: str | None = None,
        listing_status: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> list[dict[str, Any]]:
        container = _container(request)
        with container.database.session() as session:
            query = (
                select(ListingRecord)
                .order_by(ListingRecord.last_seen.desc())
                .limit(limit)
                .offset(offset)
            )
            if profile_id:
                query = query.where(
                    ListingRecord.id.in_(
                        select(ListingProfileMatchRecord.listing_id).where(
                            ListingProfileMatchRecord.profile_id == profile_id
                        )
                    )
                )
            if listing_status:
                query = query.where(ListingRecord.status == listing_status)
            return [_listing_dict(listing) for listing in session.scalars(query).all()]

    @app.get("/api/v1/listings/{listing_id}")
    def api_listing(request: Request, listing_id: str) -> dict[str, Any]:
        return _listing_detail(_container(request), listing_id)

    @app.get("/api/v1/images/{image_id}/content")
    def api_image_content(request: Request, image_id: str) -> FileResponse:
        container = _container(request)
        with container.database.session() as session:
            image = session.get(ListingImageRecord, image_id)
            if image is None or not image.local_path:
                raise HTTPException(status_code=404, detail="Local image not found")
            path = Path(image.local_path).expanduser().resolve()
            allowed_root = container.settings.download_dir.expanduser().resolve()
            if not path.is_file() or not path.is_relative_to(allowed_root):
                raise HTTPException(status_code=404, detail="Local image not found")
            return FileResponse(path, media_type=image.content_type)

    @app.get("/api/v1/candidates")
    def api_candidates(
        request: Request, limit: int = Query(default=100, ge=1, le=500)
    ) -> list[dict[str, Any]]:
        container = _container(request)
        with container.database.session() as session:
            listings = session.scalars(
                select(ListingRecord)
                .where(
                    ListingRecord.candidate_state.not_in(
                        [CandidateState.FILTERED.value, CandidateState.EXPIRED.value]
                    )
                )
                .order_by(ListingRecord.updated_at.desc())
                .limit(limit)
            ).all()
            return [_listing_dict(listing) for listing in listings]

    @app.get("/api/v1/champions")
    def api_champions(request: Request) -> list[dict[str, Any]]:
        container = _container(request)
        with container.database.session() as session:
            champions = session.scalars(
                select(ChampionRecord).order_by(ChampionRecord.profile_id, ChampionRecord.category)
            ).all()
            return [
                {
                    "id": champion.id,
                    "profile_id": champion.profile_id,
                    "category": champion.category,
                    "listing_id": champion.listing_id,
                    "state": champion.state,
                    "landed_cost_low": champion.landed_cost_low,
                    "landed_cost_high": champion.landed_cost_high,
                    "configuration": champion.configuration,
                    "included": champion.included,
                    "missing": champion.missing,
                    "confidence": champion.confidence,
                    "risk_score": champion.risk_score,
                    "reason": champion.reason,
                    "previous_listing_id": champion.previous_listing_id,
                    "saving_amount": champion.saving_amount,
                    "saving_percentage": champion.saving_percentage,
                    "cumulative_saving": _champion_cumulative_saving(session, champion),
                    "frozen": champion.frozen,
                    "established_at": champion.established_at,
                }
                for champion in champions
            ]

    @app.get("/api/v1/champions/history")
    def api_champion_history(request: Request) -> list[dict[str, Any]]:
        container = _container(request)
        with container.database.session() as session:
            history = session.scalars(
                select(ChampionHistoryRecord)
                .order_by(ChampionHistoryRecord.ended_at.desc())
                .limit(500)
            ).all()
            return [
                {
                    "profile_id": item.profile_id,
                    "category": item.category,
                    "listing_id": item.listing_id,
                    "snapshot": item.snapshot,
                    "reason": item.reason,
                    "started_at": item.started_at,
                    "ended_at": item.ended_at,
                }
                for item in history
            ]

    @app.get("/api/v1/search/status")
    def api_search_status(request: Request) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            runs = session.scalars(
                select(SearchRunRecord).order_by(SearchRunRecord.started_at.desc()).limit(20)
            ).all()
            return {
                "running": container.scanner.running,
                "runs": [
                    {
                        "id": run.id,
                        "profile_id": run.profile_id,
                        "status": run.status,
                        "started_at": run.started_at,
                        "finished_at": run.finished_at,
                        "summary": run.summary,
                        "api_usage": run.api_usage,
                        "errors": run.errors,
                    }
                    for run in runs
                ],
            }

    @app.post("/api/v1/queries/{query_id}/review")
    def api_review_ai_query(
        request: Request,
        query_id: str,
        payload: QueryReviewRequest,
        _admin: Admin,
    ) -> dict[str, Any]:
        if payload.decision not in {ReviewStatus.APPROVED, ReviewStatus.REJECTED}:
            raise HTTPException(
                status_code=422, detail="Query decision must be APPROVED or REJECTED"
            )
        container = _container(request)
        with container.database.session() as session:
            query = session.get(SearchQueryRecord, query_id)
            if query is None or query.layer != "AI_SUGGESTED":
                raise HTTPException(status_code=404, detail="AI-suggested query not found")
            query.enabled = payload.decision == ReviewStatus.APPROVED
            reviews = session.scalars(
                select(ManualReviewRecord).where(
                    ManualReviewRecord.review_type == "AI_SEARCH_QUERY",
                    ManualReviewRecord.status == ReviewStatus.PENDING.value,
                )
            ).all()
            review = next(
                (
                    item
                    for item in reviews
                    if (item.proposed_value or {}).get("query_id") == query_id
                ),
                None,
            )
            if review:
                review.status = payload.decision.value
                review.resolved_at = datetime.now(UTC)
                review.resolution = {"actor": payload.actor, "notes": payload.notes}
            session.add(
                SystemEventRecord(
                    event_type="AI_SEARCH_QUERY_REVIEWED",
                    actor=payload.actor,
                    entity_type="search_query",
                    entity_id=query_id,
                    details={
                        "decision": payload.decision.value,
                        "notes": payload.notes,
                    },
                )
            )
            return {"query_id": query_id, "enabled": query.enabled}

    @app.post("/api/v1/scans")
    async def api_scan(
        request: Request, _admin: Admin, profile_id: str | None = None
    ) -> dict[str, Any]:
        container = _container(request)
        if profile_id and profile_id not in container.profiles:
            raise HTTPException(status_code=404, detail="Profile not found")
        try:
            summary = await container.scanner.scan(profile_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            **asdict(summary),
            "scan_timestamp": summary.scan_timestamp.isoformat(),
            "champion_ledger": summary.champion_ledger_status,
        }

    @app.post("/api/v1/imports/manual", status_code=201)
    def api_manual_import(request: Request, payload: ListingInput, _admin: Admin) -> dict[str, Any]:
        container = _container(request)
        profile = _profile_for(container, payload.profile_id)
        with container.database.session() as session:
            result = ingest_listing(session, payload, profile, container.knowledge, actor="HUMAN")
            champion_decisions = _reconsider_candidate(container, session, result.listing, profile)
            return {
                "listing_id": result.listing.id,
                "created": result.created,
                "changed_fields": result.changed_fields,
                "score": result.score.model_dump(mode="json"),
                "champion_decisions": champion_decisions,
            }

    @app.post("/api/v1/candidates/{listing_id}/analyse")
    async def api_analyse(request: Request, listing_id: str, _admin: Admin) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            profile = _profile_for(container, listing.profile_id)
            try:
                record = await analyse_candidate(
                    session, container.ai_provider, listing_id, profile
                )
            except AIProviderError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            return {"assessment_id": record.id, "assessment": record.structured_output}

    @app.get("/api/v1/candidates/{listing_id}/reasoning-packet")
    def api_reasoning_packet(request: Request, listing_id: str, format: str = "json") -> Any:
        container = _container(request)
        with container.database.session() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            profile = _profile_for(container, listing.profile_id)
            packet = build_reasoning_packet(session, listing_id, profile)
            if format == "markdown":
                return PlainTextResponse(packet_markdown(packet), media_type="text/markdown")
            if format == "text":
                return PlainTextResponse(packet.model_dump_json(indent=2))
            return packet.model_dump(mode="json")

    @app.post("/api/v1/candidates/{listing_id}/reasoning-import", status_code=201)
    def api_reasoning_import(
        request: Request, listing_id: str, payload: dict[str, Any], _admin: Admin
    ) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            profile = _profile_for(container, listing.profile_id)
            record = import_manual_assessment(session, listing_id, profile, payload)
            return {"assessment_id": record.id, "status": record.status}

    @app.post("/api/v1/candidates/{listing_id}/seller-response", status_code=201)
    def api_seller_response(
        request: Request, listing_id: str, payload: SellerResponseRequest, _admin: Admin
    ) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            message = import_seller_response(
                session,
                listing_id,
                payload.body,
                response_time_minutes=payload.response_time_minutes,
                questions_answered=payload.questions_answered,
                clarity_score=payload.clarity_score,
                contradictions=payload.contradictions,
                evidence_supplied=payload.evidence_supplied,
            )
            listing = session.get(ListingRecord, listing_id)
            score = None
            if listing and listing.profile_id:
                score = reevaluate_existing_listing(
                    session,
                    listing_id,
                    _profile_for(container, listing.profile_id),
                    container.knowledge,
                ).score.model_dump(mode="json")
            return {
                "message_id": message.id,
                "status": message.status,
                "reevaluated_score": score,
            }

    @app.post("/api/v1/candidates/{listing_id}/seller-question-draft", status_code=201)
    def api_question_draft(request: Request, listing_id: str, _admin: Admin) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            score = session.scalar(
                select(CandidateScoreRecord)
                .where(CandidateScoreRecord.listing_id == listing_id)
                .order_by(CandidateScoreRecord.created_at.desc())
                .limit(1)
            )
            message = create_question_draft(
                session, listing, score.missing_evidence if score else []
            )
            return {"message_id": message.id, "body": message.body, "sent": False}

    @app.post("/api/v1/candidates/{listing_id}/seller-offer-draft", status_code=201)
    def api_offer_draft(request: Request, listing_id: str, _admin: Admin) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            message = _offer_draft(session, listing)
            return {"message_id": message.id, "body": message.body, "sent": False}

    @app.post("/api/v1/seller-drafts/{message_id}/review")
    def api_review_seller_draft(
        request: Request,
        message_id: str,
        payload: DraftReviewRequest,
        _admin: Admin,
    ) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            try:
                message = review_seller_draft(
                    session,
                    message_id,
                    decision=payload.decision,
                    actor=payload.actor,
                    edited_body=payload.edited_body,
                )
            except (LookupError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return {
                "message_id": message.id,
                "status": message.status,
                "external_message_sent": False,
            }

    @app.post("/seller-drafts/{message_id}/review")
    def dashboard_review_seller_draft(
        request: Request,
        message_id: str,
        _admin: Admin,
        decision: Annotated[ReviewStatus, Form()],
        actor: Annotated[str, Form()],
        edited_body: Annotated[str | None, Form()] = None,
    ) -> RedirectResponse:
        container = _container(request)
        with container.database.session() as session:
            try:
                message = review_seller_draft(
                    session,
                    message_id,
                    decision=decision,
                    actor=actor,
                    edited_body=edited_body,
                )
            except (LookupError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return RedirectResponse(url=f"/listings/{message.listing_id}", status_code=303)

    @app.post("/listings/{listing_id}/seller-question-draft")
    def dashboard_question_draft(
        request: Request,
        listing_id: str,
        _admin: Admin,
    ) -> RedirectResponse:
        container = _container(request)
        with container.database.session() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            score = session.scalar(
                select(CandidateScoreRecord)
                .where(CandidateScoreRecord.listing_id == listing_id)
                .order_by(CandidateScoreRecord.created_at.desc())
                .limit(1)
            )
            create_question_draft(session, listing, score.missing_evidence if score else [])
        return RedirectResponse(url=f"/listings/{listing_id}", status_code=303)

    @app.post("/listings/{listing_id}/seller-offer-draft")
    def dashboard_offer_draft(
        request: Request,
        listing_id: str,
        _admin: Admin,
    ) -> RedirectResponse:
        container = _container(request)
        with container.database.session() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            _offer_draft(session, listing)
        return RedirectResponse(url=f"/listings/{listing_id}", status_code=303)

    @app.post("/api/v1/candidates/{listing_id}/human-evidence", status_code=201)
    def api_human_evidence(
        request: Request, listing_id: str, payload: HumanEvidenceRequest, _admin: Admin
    ) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            evidence = add_human_evidence(
                session,
                listing_id,
                field_name=payload.field_name,
                value=payload.value,
                notes=payload.notes,
                verified_by=payload.verified_by,
            )
            listing = session.get(ListingRecord, listing_id)
            if listing and listing.profile_id:
                profile = _profile_for(container, listing.profile_id)
                reevaluation = reevaluate_existing_listing(
                    session, listing_id, profile, container.knowledge
                )
                score = reevaluation.score.model_dump(mode="json")
                champion_decisions = _reconsider_candidate(container, session, listing, profile)
            else:
                score = None
                champion_decisions = []
            return {
                "evidence_id": evidence.id,
                "confidence": evidence.confidence,
                "reevaluated_score": score,
                "champion_decisions": champion_decisions,
            }

    @app.post("/api/v1/listings/{listing_id}/images", status_code=201)
    def api_upload_image(
        request: Request,
        listing_id: str,
        image: Annotated[UploadFile, File()],
        _admin: Admin,
    ) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            if session.get(ListingRecord, listing_id) is None:
                raise HTTPException(status_code=404, detail="Listing not found")
            try:
                record = store_manual_image(
                    session,
                    listing_id,
                    image.file,
                    filename=image.filename or "screenshot",
                    content_type=image.content_type or "application/octet-stream",
                    destination=container.settings.download_dir / "manual-images",
                    max_bytes=container.settings.max_image_bytes,
                )
            except ImageDownloadError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return {
                "image_id": record.id,
                "sha256": record.sha256,
                "status": record.download_status,
            }

    @app.post("/api/v1/candidates/{listing_id}/mark-purchased", status_code=201)
    def api_mark_purchased(
        request: Request, listing_id: str, payload: PurchaseRequest, _admin: Admin
    ) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            owned = mark_purchased_manually(
                session,
                listing_id,
                requirement_category=payload.requirement_category,
                cost=payload.cost,
                notes=payload.notes,
                actor=payload.actor,
            )
            return {"owned_component_id": owned.id, "external_purchase_executed": False}

    @app.get("/api/v1/candidates/{listing_id}/purchase-recommendation")
    def api_purchase_recommendation(request: Request, listing_id: str) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            recommendation = session.scalar(
                select(PurchaseRecommendationRecord)
                .where(PurchaseRecommendationRecord.listing_id == listing_id)
                .order_by(PurchaseRecommendationRecord.created_at.desc())
                .limit(1)
            )
            if recommendation is None:
                raise HTTPException(status_code=404, detail="Purchase recommendation not found")
            return {
                "id": recommendation.id,
                "listing_id": recommendation.listing_id,
                "state": recommendation.state,
                "rationale": recommendation.rationale,
                "blockers": recommendation.blockers,
                "recommendation": recommendation.recommendation,
                "human_decision": recommendation.human_decision,
                "external_purchase_available": False,
            }

    @app.post("/api/v1/candidates/{listing_id}/purchase-recommendation/review")
    def api_review_purchase_recommendation(
        request: Request,
        listing_id: str,
        payload: RecommendationReviewRequest,
        _admin: Admin,
    ) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            try:
                recommendation = review_purchase_recommendation(
                    session,
                    listing_id,
                    decision=payload.decision,
                    actor=payload.actor,
                    notes=payload.notes,
                )
            except (LookupError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return {
                "recommendation_id": recommendation.id,
                "state": recommendation.state,
                "external_purchase_executed": False,
            }

    @app.post("/api/v1/candidates/{listing_id}/overrides")
    def api_manual_override(
        request: Request,
        listing_id: str,
        payload: ManualOverrideRequest,
        _admin: Admin,
    ) -> dict[str, object]:
        container = _container(request)
        with container.database.session() as session:
            try:
                result = apply_manual_override(
                    session,
                    listing_id,
                    action=payload.action,
                    actor=payload.actor,
                    notes=payload.notes,
                    value=payload.value,
                )
                if payload.action in {
                    ManualOverrideAction.CONFIRM_MODEL,
                    ManualOverrideAction.CONFIRM_REVISION,
                    ManualOverrideAction.TRUST_SELLER,
                    ManualOverrideAction.MARK_SELLER_SUSPICIOUS,
                }:
                    listing = session.get(ListingRecord, listing_id)
                    if listing and listing.profile_id:
                        reevaluation = reevaluate_existing_listing(
                            session,
                            listing_id,
                            _profile_for(container, listing.profile_id),
                            container.knowledge,
                        )
                        result["reevaluated_score"] = reevaluation.score.model_dump(mode="json")
                        result["champion_decisions"] = _reconsider_candidate(
                            container,
                            session,
                            listing,
                            _profile_for(container, listing.profile_id),
                        )
                return result
            except (LookupError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/v1/notifications")
    def api_notifications(
        request: Request, limit: int = Query(default=100, ge=1, le=500)
    ) -> list[dict[str, Any]]:
        container = _container(request)
        with container.database.session() as session:
            records = session.scalars(
                select(NotificationRecord)
                .order_by(NotificationRecord.created_at.desc())
                .limit(limit)
            ).all()
            return [
                {
                    "id": record.id,
                    "category": record.category,
                    "severity": record.severity,
                    "listing_id": record.listing_id,
                    "provider": record.provider,
                    "subject": record.subject,
                    "body": record.body,
                    "status": record.status,
                    "attempts": record.attempts,
                    "created_at": record.created_at,
                    "sent_at": record.sent_at,
                }
                for record in records
            ]

    @app.post("/api/v1/backups", status_code=201)
    def api_backup(request: Request, _admin: Admin) -> dict[str, str]:
        container = _container(request)
        with container.database.session() as session:
            path = create_backup(container.settings, session)
            return {"path": str(path)}

    @app.get("/api/v1/acquisition-history")
    def api_acquisition_history(request: Request) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            first_seen = session.scalar(select(func.min(ListingRecord.first_seen)))
            listings = session.scalar(select(func.count()).select_from(ListingRecord)) or 0
            serious = (
                session.scalar(
                    select(func.count())
                    .select_from(CandidateScoreRecord)
                    .where(CandidateScoreRecord.overall_candidate_score >= 65)
                )
                or 0
            )
            changes = session.scalar(select(func.count()).select_from(ChampionHistoryRecord)) or 0
            purchased = (
                session.scalar(
                    select(func.count())
                    .select_from(ListingRecord)
                    .where(ListingRecord.status == ListingStatus.PURCHASED_MANUALLY.value)
                )
                or 0
            )
            champions = session.scalars(select(ChampionRecord)).all()
            observed_savings = sum(
                (_champion_cumulative_saving(session, champion) for champion in champions),
                start=Decimal("0"),
            ).quantize(Decimal("0.01"))
            return {
                "search_start_date": first_seen,
                "listings_analysed": listings,
                "serious_candidate_assessments": serious,
                "champion_changes": changes,
                "manually_purchased": purchased,
                "observed_champion_savings": observed_savings,
                "note": "Savings are the sum of positive, stored champion improvements; unavailable historical values are not fabricated.",
            }

    @app.get("/api/v1/builds/{profile_id}")
    def api_build_progress(request: Request, profile_id: str) -> dict[str, Any]:
        container = _container(request)
        with container.database.session() as session:
            try:
                return build_progress(session, profile_id)
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc

    def dashboard_context(request: Request, title: str, **values: Any) -> dict[str, Any]:
        return {"request": request, "title": title, "now": datetime.now(UTC), **values}

    @app.get("/", response_class=HTMLResponse)
    def dashboard_overview(request: Request) -> HTMLResponse:
        container = _container(request)
        health = api_health(request)
        with container.database.session() as session:
            counts = {
                "listings": session.scalar(select(func.count()).select_from(ListingRecord)) or 0,
                "candidates": session.scalar(
                    select(func.count())
                    .select_from(ListingRecord)
                    .where(
                        ListingRecord.candidate_state.not_in(
                            [CandidateState.FILTERED.value, CandidateState.EXPIRED.value]
                        )
                    )
                )
                or 0,
                "champions": session.scalar(
                    select(func.count())
                    .select_from(ChampionRecord)
                    .where(ChampionRecord.listing_id.is_not(None))
                )
                or 0,
                "reviews": session.scalar(
                    select(func.count())
                    .select_from(ManualReviewRecord)
                    .where(ManualReviewRecord.status == "PENDING")
                )
                or 0,
                "profiles": session.scalar(
                    select(func.count())
                    .select_from(SearchProfileRecord)
                    .where(SearchProfileRecord.enabled.is_(True))
                )
                or 0,
                "alerts": session.scalar(select(func.count()).select_from(NotificationRecord)) or 0,
            }
            last_run = session.scalar(
                select(SearchRunRecord).order_by(SearchRunRecord.started_at.desc()).limit(1)
            )
            champions = session.scalars(
                select(ChampionRecord).where(ChampionRecord.listing_id.is_not(None))
            ).all()
            champion_rows = [
                {
                    "profile_id": champion.profile_id,
                    "category": champion.category,
                    "listing_id": champion.listing_id,
                    "landed_cost_high": champion.landed_cost_high,
                    "cumulative_saving": _champion_cumulative_saving(session, champion),
                }
                for champion in champions[:8]
            ]
            potential_savings = sum(
                (_champion_cumulative_saving(session, champion) for champion in champions),
                start=Decimal("0"),
            ).quantize(Decimal("0.01"))
        return _render(
            "overview.html",
            dashboard_context(
                request,
                "Overview",
                health=health,
                counts=counts,
                last_run=last_run,
                champions=champion_rows,
                scan_running=container.scanner.running,
                potential_savings=potential_savings,
                configuration=container.settings.public_status(),
            ),
        )

    @app.get("/listings", response_class=HTMLResponse)
    def dashboard_listings(request: Request) -> HTMLResponse:
        rows = api_listings(request, limit=250, offset=0)
        return _render(
            "table.html",
            dashboard_context(
                request,
                "All Listings",
                columns=[
                    "title",
                    "marketplace",
                    "item_price",
                    "landed_cost_high",
                    "status",
                    "candidate_state",
                ],
                rows=rows,
                link_field="id",
                link_prefix="/listings/",
            ),
        )

    @app.get("/listings/{listing_id}", response_class=HTMLResponse)
    def dashboard_listing(request: Request, listing_id: str) -> HTMLResponse:
        detail = _listing_detail(_container(request), listing_id)
        return _render(
            "listing_detail.html",
            dashboard_context(request, detail["listing"]["title"], detail=detail),
        )

    @app.get("/candidates", response_class=HTMLResponse)
    def dashboard_candidates(request: Request) -> HTMLResponse:
        rows = api_candidates(request, limit=100)
        return _render(
            "table.html",
            dashboard_context(
                request,
                "Serious Candidates",
                columns=[
                    "title",
                    "landed_cost_high",
                    "candidate_state",
                    "risk_flags",
                    "last_verified",
                ],
                rows=rows,
                link_field="id",
                link_prefix="/listings/",
            ),
        )

    @app.get("/champions", response_class=HTMLResponse)
    def dashboard_champions(request: Request) -> HTMLResponse:
        rows = api_champions(request)
        history = api_champion_history(request)
        return _render(
            "champions.html",
            dashboard_context(
                request,
                "Current Champions",
                rows=rows,
                history=history,
            ),
        )

    @app.get("/profiles", response_class=HTMLResponse)
    def dashboard_profiles(request: Request) -> HTMLResponse:
        rows = [
            {
                "id": p["id"],
                "name": p["name"],
                "priority": p["priority"],
                "enabled": p["enabled"],
                "completion_status": p["completion_status"],
                "objective": p["objective"],
            }
            for p in api_profiles(request)
        ]
        return _render(
            "table.html",
            dashboard_context(
                request,
                "Profiles",
                columns=["id", "name", "priority", "enabled", "completion_status", "objective"],
                rows=rows,
            ),
        )

    @app.get("/builds/{profile_id}", response_class=HTMLResponse)
    def dashboard_build(request: Request, profile_id: str) -> HTMLResponse:
        progress = api_build_progress(request, profile_id)
        return _render(
            "build.html",
            dashboard_context(request, "Build Progress", progress=progress),
        )

    @app.get("/queries", response_class=HTMLResponse)
    def dashboard_queries(request: Request) -> HTMLResponse:
        container = _container(request)
        with container.database.session() as session:
            records = session.scalars(
                select(SearchQueryRecord).order_by(
                    (SearchQueryRecord.base_weight * SearchQueryRecord.learned_weight).desc()
                )
            ).all()
            rows = [
                {
                    "profile_id": q.profile_id,
                    "query": q.query_text,
                    "layer": q.layer,
                    "weight": round(q.learned_weight, 2),
                    "executed": q.times_executed,
                    "unique": q.unique_listings,
                    "serious": q.serious_candidates,
                    "champions": q.champions_produced,
                    "false_positives": q.false_positives,
                }
                for q in records
            ]
        return _render(
            "table.html",
            dashboard_context(
                request,
                "Search Query Performance",
                columns=[
                    "profile_id",
                    "query",
                    "layer",
                    "weight",
                    "executed",
                    "unique",
                    "serious",
                    "champions",
                    "false_positives",
                ],
                rows=rows,
            ),
        )

    @app.get("/risk", response_class=HTMLResponse)
    def dashboard_risk(request: Request) -> HTMLResponse:
        rows = [row for row in api_listings(request, limit=250, offset=0) if row["risk_flags"]]
        return _render(
            "table.html",
            dashboard_context(
                request,
                "Seller / Market Risk",
                columns=[
                    "title",
                    "marketplace",
                    "risk_flags",
                    "landed_cost_high",
                    "candidate_state",
                ],
                rows=rows,
                link_field="id",
                link_prefix="/listings/",
            ),
        )

    @app.get("/ai-queue", response_class=HTMLResponse)
    def dashboard_ai_queue(request: Request) -> HTMLResponse:
        container = _container(request)
        with container.database.session() as session:
            records = session.scalars(
                select(AIAssessmentRecord).order_by(AIAssessmentRecord.created_at.desc()).limit(250)
            ).all()
            rows = [
                {
                    "listing_id": r.listing_id,
                    "provider": r.provider,
                    "model": r.model,
                    "stage": r.stage,
                    "confidence": r.confidence,
                    "status": r.status,
                    "created_at": r.created_at,
                }
                for r in records
            ]
        return _render(
            "table.html",
            dashboard_context(
                request,
                "AI Queue & Audit",
                columns=[
                    "listing_id",
                    "provider",
                    "model",
                    "stage",
                    "confidence",
                    "status",
                    "created_at",
                ],
                rows=rows,
                link_field="listing_id",
                link_prefix="/listings/",
            ),
        )

    @app.get("/review-queue", response_class=HTMLResponse)
    def dashboard_reviews(request: Request) -> HTMLResponse:
        container = _container(request)
        with container.database.session() as session:
            reviews = session.scalars(
                select(ManualReviewRecord).order_by(ManualReviewRecord.created_at.desc()).limit(250)
            ).all()
            rows = [
                {
                    "listing_id": r.listing_id,
                    "type": r.review_type,
                    "status": r.status,
                    "prompt": r.prompt,
                    "created_at": r.created_at,
                }
                for r in reviews
            ]
        return _render(
            "table.html",
            dashboard_context(
                request,
                "Manual Review Queue",
                columns=["listing_id", "type", "status", "prompt", "created_at"],
                rows=rows,
                link_field="listing_id",
                link_prefix="/listings/",
            ),
        )

    @app.get("/notifications", response_class=HTMLResponse)
    def dashboard_notifications(request: Request) -> HTMLResponse:
        rows = api_notifications(request, limit=100)
        return _render(
            "table.html",
            dashboard_context(
                request,
                "Notification History",
                columns=[
                    "category",
                    "severity",
                    "provider",
                    "subject",
                    "status",
                    "attempts",
                    "created_at",
                ],
                rows=rows,
                link_field="listing_id",
                link_prefix="/listings/",
            ),
        )

    @app.get("/champion-history", response_class=HTMLResponse)
    def dashboard_champion_history(request: Request) -> HTMLResponse:
        rows = api_champion_history(request)
        return _render(
            "table.html",
            dashboard_context(
                request,
                "Champion History",
                columns=[
                    "profile_id",
                    "category",
                    "listing_id",
                    "reason",
                    "started_at",
                    "ended_at",
                ],
                rows=rows,
                link_field="listing_id",
                link_prefix="/listings/",
            ),
        )

    @app.get("/acquisition-history", response_class=HTMLResponse)
    def dashboard_acquisition_history(request: Request) -> HTMLResponse:
        metrics = api_acquisition_history(request)
        return _render(
            "metrics.html", dashboard_context(request, "Acquisition History", metrics=metrics)
        )

    @app.get("/health", response_class=HTMLResponse)
    def dashboard_health(request: Request) -> HTMLResponse:
        return _render(
            "metrics.html", dashboard_context(request, "System Health", metrics=api_health(request))
        )

    @app.get("/configuration", response_class=HTMLResponse)
    def dashboard_configuration(request: Request) -> HTMLResponse:
        return _render(
            "metrics.html",
            dashboard_context(
                request,
                "Configuration Status",
                metrics=_container(request).settings.public_status(),
            ),
        )

    @app.get("/manual-import", response_class=HTMLResponse)
    def dashboard_manual_import(request: Request) -> HTMLResponse:
        return _render(
            "manual_import.html",
            dashboard_context(
                request, "Manual Import", profiles=_container(request).profiles.values()
            ),
        )

    @app.post("/manual-import")
    def dashboard_manual_import_post(
        request: Request,
        _admin: Admin,
        profile_id: Annotated[str, Form()],
        marketplace: Annotated[str, Form()],
        url: Annotated[str, Form()],
        title: Annotated[str, Form()],
        price: Annotated[Decimal | None, Form()] = None,
        shipping: Annotated[Decimal | None, Form()] = None,
        description: Annotated[str, Form()] = "",
        seller_name: Annotated[str, Form()] = "Unknown seller",
        item_location: Annotated[str, Form()] = "",
        notes: Annotated[str, Form()] = "",
        image: Annotated[UploadFile | None, File()] = None,
    ) -> RedirectResponse:
        container = _container(request)
        profile = _profile_for(container, profile_id)
        try:
            market = Marketplace(marketplace)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Unsupported marketplace") from exc
        payload = ListingInput(
            marketplace=market,
            marketplace_listing_id=f"manual-{uuid4()}",
            canonical_url=url,
            profile_id=profile_id,
            title=title,
            raw_description=description,
            item_price=price,
            shipping_cost=shipping,
            seller=SellerInput(marketplace_seller_id=seller_name, name=seller_name),
            item_location=item_location or None,
            notes=notes,
            last_verified=datetime.now(UTC),
        )
        with container.database.session() as session:
            result = ingest_listing(session, payload, profile, container.knowledge, actor="HUMAN")
            _reconsider_candidate(container, session, result.listing, profile)
            if image and image.filename:
                try:
                    store_manual_image(
                        session,
                        result.listing.id,
                        image.file,
                        filename=image.filename,
                        content_type=image.content_type or "application/octet-stream",
                        destination=container.settings.download_dir / "manual-images",
                        max_bytes=container.settings.max_image_bytes,
                    )
                except ImageDownloadError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
            listing_id = result.listing.id
        return RedirectResponse(f"/listings/{listing_id}", status_code=303)

    return app


app = create_app()
