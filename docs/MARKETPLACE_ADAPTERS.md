# Marketplace adapters

`MarketplaceAdapter` exposes read-only search, item retrieval, availability checking, and status.
Normalisation produces one `ListingInput`; all adapters then share ingestion, history, parsing,
economics, scoring, AI gating, champion logic, and notifications.

The initial eBay UK implementation uses the official production Browse API and application OAuth
client credentials. It asks for no user buying/write scope, uses `EBAY_GB`, handles 429 and service
failure independently, and never scrapes HTML.

Discovery is deliberately two-stage. Search uses offset pagination bounded by configurable page
size and page count, retains actual request/retry accounting, then deduplicates summaries across
pages and queries. A lightweight title prefilter chooses bounded plausible or already-known
candidates. Each selected item is fetched through the official item-detail endpoint before any
ingestion, parsing, scoring, AI gate, alert, or Champion Ledger decision. A summary is never used
as final evidence. Detail failures affect only that candidate and retain the adapter's existing
rate-limit/backoff state.

The bounds are `JARVIS_ACQ_EBAY_SEARCH_PAGE_SIZE` (1–200),
`JARVIS_ACQ_EBAY_SEARCH_MAX_PAGES` (1–10), and
`JARVIS_ACQ_EBAY_DETAIL_ENRICHMENT_LIMIT` (per query). Search caching includes pagination settings
in its key; cached searches report zero new API requests, while detail calls remain live evidence
checks.

Missing credentials produce `NOT_CONFIGURED`; the adapter is not called by manual workflows.
Invalid, rate-limited, and degraded states are visible in health without crashing the dashboard.

Gumtree, publicly discoverable Facebook Marketplace, Alibaba, AliExpress, auction sites,
refurbishers, liquidation sites, retailers, and a future browser agent enter through a reviewed
adapter or manual import. Unsupported automation is explicit. There is no login bypass, private
account access, or scraping around marketplace protections.
