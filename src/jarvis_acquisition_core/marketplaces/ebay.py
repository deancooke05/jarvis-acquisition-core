from __future__ import annotations

import asyncio
import base64
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from ..config import Settings
from ..enums import (
    Condition,
    CredentialStatus,
    ListingStatus,
    ListingType,
    Marketplace,
    SellerAccountType,
)
from ..schemas import ImageInput, ListingInput, SellerInput
from .base import (
    MarketplaceError,
    MarketplaceItemUnavailable,
    MarketplaceNotConfigured,
    MarketplaceRateLimited,
    SearchRequest,
    SearchResponse,
)


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value)) if value is not None else None
    except (InvalidOperation, ValueError):
        return None


def _datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


class EbayBrowseAdapter:
    """Read-only official eBay Browse API adapter for EBAY_GB."""

    name = "EBAY_UK"
    _api_url = "https://api.ebay.com/buy/browse/v1"
    _token_url = "https://api.ebay.com/identity/v1/oauth2/token"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(20.0))
        self._owns_client = client is None
        self._token: str | None = None
        self._token_expires = 0.0
        self._search_cache: dict[tuple[str, str, int, int, str], tuple[float, SearchResponse]] = {}
        self._status = (
            CredentialStatus.CONFIGURED
            if settings.ebay_client_id and settings.ebay_client_secret
            else CredentialStatus.NOT_CONFIGURED
        )

    @property
    def credential_status(self) -> CredentialStatus:
        return self._status

    async def _access_token(self) -> str:
        if not self.settings.ebay_client_id or not self.settings.ebay_client_secret:
            raise MarketplaceNotConfigured("eBay client credentials are not configured")
        if self._token and self._token_expires > time.monotonic() + 60:
            return self._token
        credentials = (
            f"{self.settings.ebay_client_id.get_secret_value()}:"
            f"{self.settings.ebay_client_secret.get_secret_value()}"
        )
        authorization = base64.b64encode(credentials.encode()).decode()
        try:
            response = await self._client.post(
                self._token_url,
                headers={
                    "Authorization": f"Basic {authorization}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={
                    "grant_type": "client_credentials",
                    "scope": "https://api.ebay.com/oauth/api_scope",
                },
            )
        except httpx.HTTPError as exc:
            self._status = CredentialStatus.DEGRADED
            raise MarketplaceError("eBay authentication service is unavailable") from exc
        if response.status_code in {400, 401, 403}:
            self._status = CredentialStatus.INVALID
            raise MarketplaceError("eBay rejected the configured credentials")
        if response.status_code == 429:
            self._status = CredentialStatus.RATE_LIMITED
            raise MarketplaceRateLimited("eBay authentication rate limit reached")
        if response.status_code >= 500:
            self._status = CredentialStatus.DEGRADED
            raise MarketplaceError("eBay authentication service is unavailable")
        if response.is_error:
            self._status = CredentialStatus.DEGRADED
            raise MarketplaceError(f"eBay authentication failed with {response.status_code}")
        try:
            payload = response.json()
            self._token = str(payload["access_token"])
        except (KeyError, TypeError, ValueError) as exc:
            self._status = CredentialStatus.DEGRADED
            raise MarketplaceError("eBay authentication returned an invalid response") from exc
        self._token_expires = time.monotonic() + int(payload.get("expires_in", 7200))
        self._status = CredentialStatus.CONFIGURED
        return self._token

    async def _request(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], int]:
        token = await self._access_token()
        for attempt in range(3):
            try:
                response = await self._client.get(
                    f"{self._api_url}{path}",
                    params=params,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-EBAY-C-MARKETPLACE-ID": self.settings.ebay_marketplace_id,
                        "Accept": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                self._status = CredentialStatus.DEGRADED
                if attempt == 2:
                    raise MarketplaceError("eBay Browse API is unavailable") from exc
                await asyncio.sleep(2**attempt)
                continue
            if response.status_code == 429:
                self._status = CredentialStatus.RATE_LIMITED
                if attempt == 2:
                    raise MarketplaceRateLimited("eBay Browse API rate limit reached")
                retry_after = min(float(response.headers.get("Retry-After", "1")), 30.0)
                await asyncio.sleep(retry_after * (attempt + 1))
                continue
            if response.status_code >= 500:
                self._status = CredentialStatus.DEGRADED
                if attempt == 2:
                    raise MarketplaceError(f"eBay Browse API failed with {response.status_code}")
                await asyncio.sleep(2**attempt)
                continue
            if response.status_code in {401, 403}:
                self._status = CredentialStatus.INVALID
                self._token = None
                raise MarketplaceError("eBay authentication or marketplace permission failed")
            if response.status_code == 404:
                raise MarketplaceItemUnavailable("eBay item is no longer available")
            if response.is_error:
                raise MarketplaceError(
                    f"eBay Browse API rejected the request with {response.status_code}"
                )
            try:
                payload = dict(response.json())
            except (TypeError, ValueError) as exc:
                self._status = CredentialStatus.DEGRADED
                raise MarketplaceError("eBay Browse API returned an invalid response") from exc
            self._status = CredentialStatus.CONFIGURED
            return payload, attempt + 1
        raise MarketplaceError("eBay request exhausted retries")

    async def search(self, request: SearchRequest) -> SearchResponse:
        cache_key = (
            request.profile_id,
            request.query,
            request.limit,
            request.max_pages,
            request.sort,
        )
        cached = self._search_cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return SearchResponse(
                listings=cached[1].listings,
                total=cached[1].total,
                request_count=0,
                warnings=["served from bounded in-memory cache"],
            )
        page_size = max(1, min(request.limit, 200))
        max_pages = max(1, min(request.max_pages, 10))
        listings: list[ListingInput] = []
        seen_item_ids: set[str] = set()
        request_count = 0
        reported_total = 0
        for page in range(max_pages):
            payload, page_requests = await self._request(
                "/item_summary/search",
                params={
                    "q": request.query,
                    "limit": page_size,
                    "offset": page * page_size,
                    "sort": request.sort,
                    "filter": "deliveryCountry:GB",
                },
            )
            request_count += page_requests
            items = payload.get("itemSummaries", [])
            reported_total = max(reported_total, int(payload.get("total", len(items))))
            for item in items:
                listing = self._normalise(item, profile_id=request.profile_id)
                if listing.marketplace_listing_id in seen_item_ids:
                    continue
                seen_item_ids.add(listing.marketplace_listing_id)
                listings.append(listing)
            if not items or len(items) < page_size or (page + 1) * page_size >= reported_total:
                break
        response = SearchResponse(
            listings=listings,
            total=reported_total,
            request_count=request_count,
        )
        if self.settings.ebay_cache_ttl_seconds:
            now = time.monotonic()
            self._search_cache = {
                key: value for key, value in self._search_cache.items() if value[0] > now
            }
            if len(self._search_cache) >= 512:
                oldest = min(self._search_cache, key=lambda key: self._search_cache[key][0])
                self._search_cache.pop(oldest)
            self._search_cache[cache_key] = (
                now + self.settings.ebay_cache_ttl_seconds,
                response,
            )
        return response

    async def get_item(self, item_id: str, *, profile_id: str | None = None) -> ListingInput:
        if item_id.isdecimal():
            payload, _request_count = await self._request(
                "/item/get_item_by_legacy_id", params={"legacy_item_id": item_id}
            )
        else:
            payload, _request_count = await self._request(f"/item/{item_id}")
        return self._normalise(payload, profile_id=profile_id)

    async def check_availability(self, item_id: str) -> bool:
        try:
            listing = await self.get_item(item_id)
        except MarketplaceItemUnavailable:
            return False
        return listing.status == ListingStatus.ACTIVE and listing.quantity != 0

    def _normalise(self, item: dict[str, Any], *, profile_id: str | None) -> ListingInput:
        price = item.get("price", {})
        shipping_options = item.get("shippingOptions", [])
        shipping_value: Decimal | None = None
        explicit_free = False
        if shipping_options:
            shipping_cost = shipping_options[0].get("shippingCost", {})
            shipping_value = _decimal(shipping_cost.get("value"))
            explicit_free = shipping_value == 0 and "value" in shipping_cost
        seller_raw = item.get("seller", {})
        account_type_value = str(seller_raw.get("sellerAccountType", "UNKNOWN")).upper()
        account_type = SellerAccountType._value2member_map_.get(
            account_type_value, SellerAccountType.UNKNOWN
        )
        buying_options = {str(option).upper() for option in item.get("buyingOptions", [])}
        listing_type = (
            ListingType.AUCTION
            if "AUCTION" in buying_options
            else ListingType.FIXED_PRICE
            if buying_options & {"FIXED_PRICE", "BEST_OFFER"}
            else ListingType.UNKNOWN
        )
        condition_text = str(item.get("condition", "")).casefold()
        condition = Condition.UNKNOWN
        for key, enum_value in (
            ("new", Condition.NEW),
            ("used", Condition.USED),
            ("refurb", Condition.REFURBISHED),
            ("parts", Condition.PARTS),
        ):
            if key in condition_text:
                condition = enum_value
                break
        location_raw = item.get("itemLocation", {})
        location = ", ".join(
            str(value)
            for value in (
                location_raw.get("city"),
                location_raw.get("postalCode"),
                location_raw.get("country"),
            )
            if value
        )
        images: list[ImageInput] = []
        image_values = [item.get("image"), *item.get("additionalImages", [])]
        for position, image in enumerate(image_values):
            if isinstance(image, dict) and image.get("imageUrl"):
                images.append(ImageInput(source_url=image["imageUrl"], position=position))
        item_id = str(item.get("itemId", item.get("legacyItemId", "")))
        url = item.get("itemWebUrl") or f"https://www.ebay.co.uk/itm/{item_id}"
        quantity = item.get("estimatedAvailabilities", [{}])[0].get("estimatedAvailableQuantity")
        description = str(item.get("description", item.get("shortDescription", "")))
        return ListingInput(
            marketplace=Marketplace.EBAY_UK,
            marketplace_listing_id=item_id,
            canonical_url=url,
            profile_id=profile_id,
            title=str(item.get("title", "Untitled eBay listing")),
            raw_description=description,
            currency=str(price.get("currency", "GBP")),
            item_price=_decimal(price.get("value")),
            shipping_cost=shipping_value,
            shipping_explicit_free=explicit_free,
            condition=condition,
            quantity=int(quantity) if quantity is not None else None,
            availability="AVAILABLE" if quantity != 0 else "UNAVAILABLE",
            listing_type=listing_type,
            bid_count=item.get("bidCount"),
            end_time=_datetime(item.get("itemEndDate")),
            best_offer="BEST_OFFER" in buying_options,
            seller=SellerInput(
                marketplace_seller_id=str(seller_raw.get("username", "unknown")),
                name=str(seller_raw.get("username", "Unknown seller")),
                account_type=account_type,
                feedback_percentage=float(seller_raw["feedbackPercentage"])
                if seller_raw.get("feedbackPercentage") is not None
                else None,
                feedback_count=int(seller_raw["feedbackScore"])
                if seller_raw.get("feedbackScore") is not None
                else None,
                raw_payload=seller_raw,
            ),
            item_location=location or None,
            returns=str(item.get("returnTerms", "")) or None,
            buyer_protection="eBay Money Back Guarantee"
            if item.get("eligibleForInlineCheckout") is not False
            else None,
            status=ListingStatus.ACTIVE if quantity != 0 else ListingStatus.ENDED,
            images=images,
            raw_payload=item,
            last_verified=datetime.now(UTC),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
