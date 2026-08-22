from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import typer
import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import Session

from .application import ApplicationContainer
from .config import get_settings
from .db import run_migrations
from .enums import Marketplace
from .models import CandidateScoreRecord, ChampionRecord, ListingRecord
from .profiles import load_profiles, sync_profiles
from .schemas import ListingInput, SearchProfile, SellerInput
from .services.backup import create_backup, restore_backup
from .services.demo import seed_demo_database
from .services.health import health_report
from .services.ingestion import ingest_listing
from .services.reasoning import (
    analyse_candidate,
    build_reasoning_packet,
    import_manual_assessment,
    packet_markdown,
)
from .services.review import import_seller_response, mark_purchased_manually

app = typer.Typer(
    name="jarvis-acq",
    no_args_is_help=True,
    help="JARVIS Acquisition Core command-line interface.",
)


def _echo(value: Any) -> None:
    typer.echo(json.dumps(value, indent=2, default=str))


def _container() -> ApplicationContainer:
    return ApplicationContainer(get_settings())


def _consider_for_champions(
    container: ApplicationContainer,
    session: Session,
    listing: ListingRecord,
    profile: SearchProfile,
) -> list[dict[str, object]]:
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
    decisions: list[dict[str, object]] = [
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


@app.command("init")
def initialise() -> None:
    """Run migrations and synchronise YAML profiles."""
    settings = get_settings()
    settings.ensure_directories()
    run_migrations(settings.database_url)
    from .db import Database

    database = Database(settings.database_url)
    with database.session() as session:
        profiles = load_profiles(settings.profile_dir)
        sync_profiles(session, profiles)
    database.dispose()
    typer.echo(f"Initialised {settings.database_url}")


@app.command()
def serve(
    host: str | None = typer.Option(None, help="Override configured bind address."),
    port: int | None = typer.Option(None, help="Override configured port."),
) -> None:
    """Launch the dashboard and REST API."""
    settings = get_settings()
    uvicorn.run(
        "jarvis_acquisition_core.api:app",
        host=host or settings.host,
        port=port or settings.port,
        log_level=settings.log_level.casefold(),
    )


@app.command()
def scan(profile: str | None = typer.Option(None, "--profile")) -> None:
    """Run an eBay scan for one profile or all enabled profiles."""

    async def run() -> None:
        container = _container()
        try:
            if profile and profile not in container.profiles:
                raise typer.BadParameter("Unknown profile")
            summary = await container.scanner.scan(profile)
            _echo(
                {
                    "scan_timestamp": summary.scan_timestamp,
                    "profiles_searched": summary.profiles_searched,
                    "queries_executed": summary.queries_executed,
                    "unique_listings": summary.unique_listings,
                    "new_listings": summary.new_listings,
                    "serious_candidates": summary.serious_candidates,
                    "new_challengers": summary.new_challengers,
                    "champion_changes": summary.champion_changes,
                    "alerts_sent": summary.alerts_sent,
                    "errors": summary.errors,
                    "api_usage": summary.api_usage,
                    "champion_ledger": summary.champion_ledger_status,
                }
            )
        finally:
            await container.close()

    asyncio.run(run())


@app.command("profiles")
def list_profiles() -> None:
    container = _container()
    try:
        _echo(
            [
                {
                    "id": profile.id,
                    "name": profile.name,
                    "enabled": profile.enabled,
                    "priority": profile.priority,
                    "watch_mode": profile.watch_mode,
                }
                for profile in container.profiles.values()
            ]
        )
    finally:
        asyncio.run(container.close())


@app.command()
def champion(profile: str | None = typer.Option(None, "--profile")) -> None:
    container = _container()
    try:
        with container.database.session() as session:
            query = select(ChampionRecord).order_by(
                ChampionRecord.profile_id, ChampionRecord.category
            )
            if profile:
                query = query.where(ChampionRecord.profile_id == profile)
            _echo(
                [
                    {
                        "profile_id": row.profile_id,
                        "category": row.category,
                        "listing_id": row.listing_id,
                        "state": row.state,
                        "landed_cost_high": row.landed_cost_high,
                        "confidence": row.confidence,
                        "reason": row.reason,
                    }
                    for row in session.scalars(query).all()
                ]
            )
    finally:
        asyncio.run(container.close())


@app.command()
def candidates(limit: int = typer.Option(50, min=1, max=500)) -> None:
    container = _container()
    try:
        with container.database.session() as session:
            rows = session.scalars(
                select(ListingRecord)
                .where(ListingRecord.candidate_state != "FILTERED")
                .order_by(ListingRecord.updated_at.desc())
                .limit(limit)
            ).all()
            _echo(
                [
                    {
                        "id": row.id,
                        "title": row.title,
                        "profile_id": row.profile_id,
                        "landed_cost_high": row.landed_cost_high,
                        "state": row.candidate_state,
                        "risk_flags": row.risk_flags,
                    }
                    for row in rows
                ]
            )
    finally:
        asyncio.run(container.close())


@app.command()
def health() -> None:
    container = _container()
    try:
        _echo(
            health_report(
                container.database,
                container.settings,
                container.marketplace,
                container.ai_provider,
                container.notification_providers,
                None,
            )
        )
    finally:
        asyncio.run(container.close())


@app.command()
def listing(listing_id: str) -> None:
    container = _container()
    try:
        with container.database.session() as session:
            row = session.get(ListingRecord, listing_id)
            if row is None:
                raise typer.BadParameter("Listing not found")
            score = session.scalar(
                select(CandidateScoreRecord)
                .where(CandidateScoreRecord.listing_id == listing_id)
                .order_by(CandidateScoreRecord.created_at.desc())
                .limit(1)
            )
            _echo(
                {
                    "id": row.id,
                    "title": row.title,
                    "url": row.canonical_url,
                    "status": row.status,
                    "candidate_state": row.candidate_state,
                    "landed_cost": [row.landed_cost_low, row.landed_cost_high],
                    "risk_flags": row.risk_flags,
                    "score": {
                        "overall": score.overall_candidate_score,
                        "deal_verdict": score.deal_verdict,
                        "jarvis_verdict": score.jarvis_verdict,
                        "buy_verdict": score.buy_verdict,
                        "blockers": score.hard_blockers,
                        "missing": score.missing_evidence,
                        "explanation": score.explanation,
                        "economics": score.economics,
                    }
                    if score
                    else None,
                }
            )
    finally:
        asyncio.run(container.close())


@app.command("analyse")
def analyse(listing_id: str) -> None:
    async def run() -> None:
        container = _container()
        try:
            with container.database.session() as session:
                row = session.get(ListingRecord, listing_id)
                if row is None or row.profile_id not in container.profiles:
                    raise typer.BadParameter("Listing/profile not found")
                assessment = await analyse_candidate(
                    session, container.ai_provider, listing_id, container.profiles[row.profile_id]
                )
                _echo(assessment.structured_output)
        finally:
            await container.close()

    asyncio.run(run())


@app.command("import-json")
def import_json(path: Path) -> None:
    container = _container()
    try:
        payload = ListingInput.model_validate_json(path.read_text(encoding="utf-8"))
        if payload.profile_id not in container.profiles:
            raise typer.BadParameter("Input profile_id is unknown")
        with container.database.session() as session:
            result = ingest_listing(
                session,
                payload,
                container.profiles[payload.profile_id],
                container.knowledge,
                actor="HUMAN",
            )
            champion_decisions = _consider_for_champions(
                container,
                session,
                result.listing,
                container.profiles[payload.profile_id],
            )
            _echo(
                {
                    "listing_id": result.listing.id,
                    "score": result.score.model_dump(mode="json"),
                    "champion_decisions": champion_decisions,
                }
            )
    finally:
        asyncio.run(container.close())


@app.command("import-url")
def import_url(
    url: str,
    profile: str = typer.Option(..., "--profile"),
    title: str | None = typer.Option(None, "--title"),
    price: float | None = typer.Option(None, "--price", min=0),
    shipping: float | None = typer.Option(None, "--shipping", min=0),
    marketplace: Marketplace = typer.Option(Marketplace.MANUAL, "--marketplace"),
    description: str = typer.Option("", "--description"),
) -> None:
    async def run() -> None:
        container = _container()
        try:
            if profile not in container.profiles:
                raise typer.BadParameter("Unknown profile")
            ebay_match = re.search(r"ebay\.co\.uk/itm/(?:[^/]+/)?(\d+)", url)
            if ebay_match and container.marketplace.credential_status.value == "CONFIGURED":
                payload = await container.marketplace.get_item(
                    ebay_match.group(1), profile_id=profile
                )
            else:
                if not title:
                    raise typer.BadParameter(
                        "--title is required for manual URLs when eBay lookup is unavailable"
                    )
                payload = ListingInput(
                    marketplace=marketplace,
                    marketplace_listing_id=f"manual-{uuid4()}",
                    canonical_url=url,
                    profile_id=profile,
                    title=title,
                    raw_description=description,
                    item_price=Decimal(str(price)) if price is not None else None,
                    shipping_cost=Decimal(str(shipping)) if shipping is not None else None,
                    seller=SellerInput(),
                    last_verified=datetime.now(UTC),
                )
            with container.database.session() as session:
                result = ingest_listing(
                    session,
                    payload,
                    container.profiles[profile],
                    container.knowledge,
                    actor="HUMAN",
                )
                champion_decisions = _consider_for_champions(
                    container, session, result.listing, container.profiles[profile]
                )
                _echo(
                    {
                        "listing_id": result.listing.id,
                        "score": result.score.model_dump(mode="json"),
                        "champion_decisions": champion_decisions,
                    }
                )
        finally:
            await container.close()

    asyncio.run(run())


@app.command("export-reasoning")
def export_reasoning(
    listing_id: str,
    format: str = typer.Option("markdown", "--format", help="markdown or json"),
    output: Path | None = typer.Option(None, "--output"),
) -> None:
    container = _container()
    try:
        with container.database.session() as session:
            row = session.get(ListingRecord, listing_id)
            if row is None or row.profile_id not in container.profiles:
                raise typer.BadParameter("Listing/profile not found")
            packet = build_reasoning_packet(session, listing_id, container.profiles[row.profile_id])
            text = packet.model_dump_json(indent=2) if format == "json" else packet_markdown(packet)
            if output:
                output.write_text(text, encoding="utf-8")
                typer.echo(str(output.resolve()))
            else:
                typer.echo(text)
    finally:
        asyncio.run(container.close())


@app.command("import-reasoning")
def import_reasoning(listing_id: str, path: Path) -> None:
    container = _container()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        with container.database.session() as session:
            row = session.get(ListingRecord, listing_id)
            if row is None or row.profile_id not in container.profiles:
                raise typer.BadParameter("Listing/profile not found")
            record = import_manual_assessment(
                session, listing_id, container.profiles[row.profile_id], payload
            )
            _echo({"assessment_id": record.id, "status": record.status})
    finally:
        asyncio.run(container.close())


@app.command("seller-reply")
def seller_reply(listing_id: str, response: str) -> None:
    container = _container()
    try:
        with container.database.session() as session:
            message = import_seller_response(session, listing_id, response)
            _echo({"message_id": message.id, "status": message.status})
    finally:
        asyncio.run(container.close())


@app.command("backup")
def backup_command() -> None:
    container = _container()
    try:
        with container.database.session() as session:
            typer.echo(str(create_backup(container.settings, session)))
    finally:
        asyncio.run(container.close())


@app.command("restore")
def restore_command(
    archive: Path,
    confirm: bool = typer.Option(False, "--confirm", help="Acknowledge replacement of local data."),
) -> None:
    settings = get_settings()
    restore_backup(settings, archive, confirm=confirm)
    typer.echo("Restore completed. Restart the service before use.")


@app.command("mark-purchased")
def mark_purchased(
    listing_id: str,
    requirement: str = typer.Option(..., "--requirement"),
    cost: float | None = typer.Option(None, "--cost", min=0),
    notes: str = typer.Option("", "--notes"),
) -> None:
    container = _container()
    try:
        with container.database.session() as session:
            owned = mark_purchased_manually(
                session,
                listing_id,
                requirement_category=requirement,
                cost=Decimal(str(cost)) if cost is not None else None,
                notes=notes,
                actor="CLI_HUMAN",
            )
            _echo({"owned_component_id": owned.id, "purchase_executed_by_system": False})
    finally:
        asyncio.run(container.close())


@app.command("seed-demo")
def seed_demo(database: Path = typer.Option(Path("./data/demo.sqlite3"), "--database")) -> None:
    count = asyncio.run(seed_demo_database(get_settings(), database))
    typer.echo(f"Seeded {count} isolated demo cases in {database.resolve()}")


if __name__ == "__main__":
    app()
