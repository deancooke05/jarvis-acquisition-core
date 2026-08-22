from __future__ import annotations

import asyncio
import json
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from typer.testing import CliRunner

from jarvis_acquisition_core.api import create_app
from jarvis_acquisition_core.cli import app as cli_app
from jarvis_acquisition_core.config import get_settings
from jarvis_acquisition_core.db import Database
from jarvis_acquisition_core.enums import Marketplace
from jarvis_acquisition_core.models import ChampionRecord, ListingRecord
from jarvis_acquisition_core.schemas import ListingInput, SellerInput
from jarvis_acquisition_core.services.backup import create_backup, restore_backup
from jarvis_acquisition_core.services.demo import seed_demo_database
from jarvis_acquisition_core.services.ingestion import ingest_listing


def manual_payload() -> dict:
    return ListingInput(
        marketplace=Marketplace.MANUAL,
        marketplace_listing_id="api-manual",
        canonical_url="https://example.com/api-manual",
        profile_id="h11ssl_rev2",
        title="H11SSL-i REV: 2.00 tested POST",
        raw_description="H11SSL-i REV: 2.00 tested and working",
        item_price=Decimal("260"),
        shipping_cost=Decimal("10"),
        seller=SellerInput(
            marketplace_seller_id="api-seller",
            name="API seller",
            feedback_percentage=99.8,
            feedback_count=900,
        ),
        item_location="United Kingdom",
        returns="30 day returns",
        last_verified=datetime.now(UTC),
    ).model_dump(mode="json")


def test_no_credential_api_dashboard_and_manual_import(settings) -> None:
    with TestClient(create_app(settings)) as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["checks"]["ebay"]["status"] == "NOT_CONFIGURED"
        assert health.json()["checks"]["openai"]["status"] == "NOT_CONFIGURED"
        assert health.json()["checks"]["telegram"]["status"] == "NOT_CONFIGURED"
        dashboard = client.get("/")
        assert dashboard.status_code == 200
        assert "JARVIS" in dashboard.text
        imported = client.post("/api/v1/imports/manual", json=manual_payload())
        assert imported.status_code == 201
        listing_id = imported.json()["listing_id"]
        upload = client.post(
            f"/api/v1/listings/{listing_id}/images",
            files={"image": ("evidence.png", b"\x89PNG\r\n\x1a\nfixture", "image/png")},
        )
        assert upload.status_code == 201
        assert client.get(f"/api/v1/images/{upload.json()['image_id']}/content").status_code == 200
        detail = client.get(f"/api/v1/listings/{listing_id}")
        assert detail.status_code == 200
        assert "champion_comparisons" in detail.json()
        question = client.post(f"/api/v1/candidates/{listing_id}/seller-question-draft")
        assert question.status_code == 201
        offer = client.post(f"/api/v1/candidates/{listing_id}/seller-offer-draft")
        assert offer.status_code == 201
        reviewed = client.post(
            f"/api/v1/seller-drafts/{offer.json()['message_id']}/review",
            json={"decision": "APPROVED", "actor": "api-user"},
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["external_message_sent"] is False
        note = client.post(
            f"/api/v1/candidates/{listing_id}/overrides",
            json={
                "action": "ADD_NOTES",
                "actor": "api-user",
                "notes": "REST workflow test",
                "value": {"note": "Follow up on the POST evidence."},
            },
        )
        assert note.status_code == 200
        assert (
            "POST evidence"
            in client.get(f"/api/v1/listings/{listing_id}").json()["listing"]["manual_notes"]
        )
        listing_page = client.get(f"/listings/{listing_id}")
        assert listing_page.status_code == 200
        assert "CREATE OFFER DRAFT" in listing_page.text
        assert "Champion comparison" in listing_page.text
        champions = client.get("/api/v1/champions")
        assert champions.status_code == 200
        assert champions.json()
        assert all("cumulative_saving" in item for item in champions.json())
        cheaper = manual_payload()
        cheaper["marketplace_listing_id"] = "api-manual-cheaper"
        cheaper["canonical_url"] = "https://example.com/api-manual-cheaper"
        cheaper["item_price"] = "200"
        assert client.post("/api/v1/imports/manual", json=cheaper).status_code == 201
        improved_champions = client.get("/api/v1/champions").json()
        assert any(Decimal(item["cumulative_saving"]) > 0 for item in improved_champions)
        champion_page = client.get("/champions")
        assert champion_page.status_code == 200
        assert "Cumulative" in champion_page.text
        history = client.get("/api/v1/acquisition-history")
        assert history.status_code == 200
        assert "observed_champion_savings" in history.json()
        assert client.get(f"/api/v1/candidates/{listing_id}/reasoning-packet").status_code == 200
        assert client.get("/api/v1/builds/jarvis_core_platform").status_code == 200
        assert client.get("/builds/jarvis_core_platform").status_code == 200
        unavailable = client.post(f"/api/v1/candidates/{listing_id}/analyse")
        assert unavailable.status_code == 503
        scan = client.post("/api/v1/scans?profile_id=h11ssl_rev2")
        assert scan.status_code == 200
        search_status = client.get("/api/v1/search/status").json()
        assert search_status["runs"]
        assert "api_usage" in search_status["runs"][0]
        refreshed_dashboard = client.get("/")
        assert "Listings scanned" in refreshed_dashboard.text
        assert "API usage" in refreshed_dashboard.text
        assert client.get("/docs").status_code == 200


def test_non_loopback_admin_token_is_enforced_even_for_test_client(settings) -> None:
    secured = settings.model_copy(update={"api_admin_token": SecretStr("unit-test-admin-token")})
    with TestClient(create_app(secured)) as client:
        assert client.post("/api/v1/imports/manual", json=manual_payload()).status_code == 401
        response = client.post(
            "/api/v1/imports/manual",
            json=manual_payload(),
            headers={"X-Admin-Token": "unit-test-admin-token"},
        )
        assert response.status_code == 201
        assert "unit-test-admin-token" not in json.dumps(client.get("/api/v1/configuration").json())


def test_manual_ai_mode_does_not_claim_openai_is_configured(settings) -> None:
    manual = settings.model_copy(update={"ai_mode": "manual"})
    with TestClient(create_app(manual)) as client:
        health = client.get("/api/v1/health").json()
        assert health["checks"]["openai"]["status"] == "NOT_CONFIGURED"
        assert health["checks"]["ai_provider"] == {
            "status": "CONFIGURED",
            "mode": "manual",
            "provider": "manual",
        }


def test_scan_without_ebay_credentials_degrades_without_crashing(container) -> None:
    summary = asyncio.run(container.scanner.scan("h11ssl_rev2"))
    assert summary.profiles_searched == ["h11ssl_rev2"]
    assert summary.errors
    assert summary.champion_ledger_status == "CHAMPION UNCHANGED"


def test_backup_restore_round_trip(container, listing_factory) -> None:
    profile = container.profiles["h11ssl_rev2"]
    with container.database.session() as session:
        result = ingest_listing(session, listing_factory(), profile, container.knowledge)
        listing_id = result.listing.id
    with container.database.session() as session:
        archive = create_backup(container.settings, session)
    with zipfile.ZipFile(archive) as bundle:
        assert "configuration/public-settings.json" in bundle.namelist()
        public_configuration = json.loads(bundle.read("configuration/public-settings.json"))
        assert public_configuration["secrets_included"] is False
        assert "ebay_client_secret" not in public_configuration
        assert "openai_api_key" not in public_configuration
    with container.database.session() as session:
        listing = session.get(ListingRecord, listing_id)
        listing.title = "MUTATED AFTER BACKUP"
    container.database.dispose()
    restore_backup(container.settings, archive, confirm=True)
    restored = Database(container.settings.database_url)
    try:
        with restored.session() as session:
            listing = session.get(ListingRecord, listing_id)
            assert listing.title != "MUTATED AFTER BACKUP"
            assert listing.title.startswith("Supermicro")
    finally:
        restored.dispose()


def test_restore_requires_confirmation(container) -> None:
    from jarvis_acquisition_core.services.backup import BackupError

    with container.database.session() as session:
        archive = create_backup(container.settings, session)
    try:
        restore_backup(container.settings, archive, confirm=False)
    except BackupError as exc:
        assert "confirmation" in str(exc)
    else:
        raise AssertionError("restore unexpectedly proceeded without confirmation")


def test_cli_help_init_and_health(settings) -> None:
    runner = CliRunner()
    env = {
        "JARVIS_ACQ_DATABASE_URL": settings.database_url,
        "JARVIS_ACQ_LOG_DIR": str(settings.log_dir),
        "JARVIS_ACQ_PROFILE_DIR": str(settings.profile_dir),
        "JARVIS_ACQ_KNOWLEDGE_DIR": str(settings.knowledge_dir),
        "JARVIS_ACQ_BACKUP_DIR": str(settings.backup_dir),
        "JARVIS_ACQ_DOWNLOAD_DIR": str(settings.download_dir),
        "JARVIS_ACQ_SCHEDULER_ENABLED": "false",
        "AI_MODE": "off",
    }
    get_settings.cache_clear()
    assert runner.invoke(cli_app, ["--help"], env=env).exit_code == 0
    get_settings.cache_clear()
    initialised = runner.invoke(cli_app, ["init"], env=env)
    assert initialised.exit_code == 0, initialised.output
    get_settings.cache_clear()
    result = runner.invoke(cli_app, ["health"], env=env)
    assert result.exit_code == 0, result.output
    assert '"status": "OK"' in result.output
    get_settings.cache_clear()


def test_demo_seed_is_isolated(settings, tmp_path: Path) -> None:
    demo = tmp_path / "isolated-demo.sqlite3"
    assert asyncio.run(seed_demo_database(settings, demo)) == 14
    assert demo.exists()
    database = Database(f"sqlite:///{demo}")
    try:
        with database.session() as session:
            rows = session.scalars(select(ListingRecord)).all()
            assert len(rows) == 14
            assert session.scalars(
                select(ChampionRecord).where(ChampionRecord.listing_id.is_not(None))
            ).first()
            assert (
                session.scalar(
                    select(ChampionRecord).where(
                        ChampionRecord.profile_id == "jarvis_core_platform",
                        ChampionRecord.category == "PLATFORM_ECC",
                    )
                ).configuration["route_type"]
                == "COMPOSITE"
            )
    finally:
        database.dispose()
