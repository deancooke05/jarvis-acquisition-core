from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from ..enums import CredentialStatus
from ..schemas import ListingInput


class MarketplaceError(RuntimeError):
    pass


class MarketplaceNotConfigured(MarketplaceError):
    pass


class MarketplaceRateLimited(MarketplaceError):
    pass


class MarketplaceItemUnavailable(MarketplaceError):
    pass


@dataclass(slots=True)
class SearchRequest:
    query: str
    profile_id: str
    limit: int = 100
    max_pages: int = 3
    sort: str = "newlyListed"


@dataclass(slots=True)
class SearchResponse:
    listings: list[ListingInput]
    total: int
    request_count: int = 1
    warnings: list[str] = field(default_factory=list)


class MarketplaceAdapter(Protocol):
    name: str

    @property
    def credential_status(self) -> CredentialStatus: ...

    async def search(self, request: SearchRequest) -> SearchResponse: ...

    async def get_item(self, item_id: str, *, profile_id: str | None = None) -> ListingInput: ...

    async def check_availability(self, item_id: str) -> bool: ...

    async def close(self) -> None: ...
