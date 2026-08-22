from __future__ import annotations

from ..enums import CredentialStatus
from ..schemas import ListingInput
from .base import MarketplaceError, SearchRequest, SearchResponse


class ManualImportAdapter:
    """Marker adapter for first-class manual records; it intentionally performs no scraping."""

    name = "MANUAL"

    @property
    def credential_status(self) -> CredentialStatus:
        return CredentialStatus.CONFIGURED

    async def search(self, request: SearchRequest) -> SearchResponse:
        raise MarketplaceError("Manual import does not support search")

    async def get_item(self, item_id: str, *, profile_id: str | None = None) -> ListingInput:
        raise MarketplaceError("Manual items are read from local persistence")

    async def check_availability(self, item_id: str) -> bool:
        raise MarketplaceError("Manual availability requires human verification")

    async def close(self) -> None:
        return None
