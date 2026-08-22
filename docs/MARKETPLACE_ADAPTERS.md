# Marketplace adapters

`MarketplaceAdapter` exposes read-only search, item retrieval, availability checking, and status.
Normalisation produces one `ListingInput`; all adapters then share ingestion, history, parsing,
economics, scoring, AI gating, champion logic, and notifications.

The initial eBay UK implementation uses the official production Browse API and application OAuth
client credentials. It asks for no user buying/write scope, uses `EBAY_GB`, handles 429 and service
failure independently, and never scrapes HTML.

Missing credentials produce `NOT_CONFIGURED`; the adapter is not called by manual workflows.
Invalid, rate-limited, and degraded states are visible in health without crashing the dashboard.

Gumtree, publicly discoverable Facebook Marketplace, Alibaba, AliExpress, auction sites,
refurbishers, liquidation sites, retailers, and a future browser agent enter through a reviewed
adapter or manual import. Unsupported automation is explicit. There is no login bypass, private
account access, or scraping around marketplace protections.
