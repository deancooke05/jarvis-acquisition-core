from __future__ import annotations

import asyncio
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from jarvis_acquisition_core.application import ApplicationContainer
from jarvis_acquisition_core.config import Settings, get_settings
from jarvis_acquisition_core.enums import Condition, Marketplace, SellerAccountType
from jarvis_acquisition_core.schemas import ListingInput, SellerInput

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    profile_dir = tmp_path / "profiles"
    knowledge_dir = tmp_path / "knowledge"
    shutil.copytree(REPOSITORY_ROOT / "profiles", profile_dir)
    shutil.copytree(REPOSITORY_ROOT / "knowledge", knowledge_dir)
    return Settings(
        environment="test",
        database_url=f"sqlite:///{tmp_path / 'acquisition.sqlite3'}",
        log_dir=tmp_path / "logs",
        profile_dir=profile_dir,
        knowledge_dir=knowledge_dir,
        backup_dir=tmp_path / "backups",
        download_dir=tmp_path / "downloads",
        scheduler_enabled=False,
        ai_mode="off",
        public_base_url="http://127.0.0.1:8788",
    )


@pytest.fixture()
def container(settings: Settings) -> Iterator[ApplicationContainer]:
    get_settings.cache_clear()
    instance = ApplicationContainer(settings)
    yield instance
    asyncio.run(instance.close())
    get_settings.cache_clear()


@pytest.fixture()
def strong_seller() -> SellerInput:
    return SellerInput(
        marketplace_seller_id="reliable-seller",
        name="Reliable seller",
        account_type=SellerAccountType.INDIVIDUAL,
        feedback_percentage=99.8,
        feedback_count=850,
        location="United Kingdom",
    )


@pytest.fixture()
def listing_factory(strong_seller: SellerInput):
    def factory(**overrides: object) -> ListingInput:
        values: dict[str, object] = {
            "marketplace": Marketplace.MANUAL,
            "marketplace_listing_id": "fixture-listing",
            "canonical_url": "https://example.com/fixture",
            "profile_id": "h11ssl_rev2",
            "title": "Supermicro H11SSL-i REV: 2.00 tested POST",
            "raw_description": "Exact H11SSL-i board. REV: 2.00. Tested and working.",
            "currency": "GBP",
            "item_price": Decimal("260"),
            "shipping_cost": Decimal("9.50"),
            "condition": Condition.USED,
            "seller": strong_seller,
            "item_location": "United Kingdom",
            "returns": "30 day returns",
            "last_verified": datetime.now(UTC),
        }
        values.update(overrides)
        return ListingInput.model_validate(values)

    return factory
