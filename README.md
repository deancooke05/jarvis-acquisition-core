# JARVIS Acquisition Core

JARVIS Acquisition Core is the human-controlled procurement intelligence layer for JARVIS. It
searches acquisition objectives rather than one exact product, retains marketplace history,
parses hardware, calculates comparable UK landed and equivalent-build costs, rejects false
bargains, maintains evidence-gated champions, and alerts only on material candidates.

The initial objective is a Rome-capable JARVIS Core Server route, but profiles cover CPUs, ECC
RAM, chassis, cooling, GPUs, PSUs, HBAs, 10GbE, and storage. New objectives are YAML data rather
than hardcoded search scripts.

> The application cannot purchase, pay, checkout, or bid. Those capabilities are unconditionally
> denied by policy and no purchasing adapter exists. Seller messages and offers are drafts only.

Cooke Automation Systems — **Practical software. Properly engineered.**

## What works

- Official, read-only eBay Browse API search with OAuth client credentials, bounded pagination,
  summary prefilter/deduplication, item-detail enrichment, bounded retry, backoff, rate-limit
  status, caching, and no credential requirement at startup.
- First-class manual imports for Gumtree, Facebook Marketplace, Alibaba/AliExpress, collection
  finds, screenshots/notes, and unsupported sources—through the same evaluation engine.
- Persistent SQLAlchemy/Alembic schema for profiles, queries, runs, sellers, listings, images,
  events, components, evidence, scores, AI audit, seller threads, champions, build progression,
  alerts, reviews, and system events.
- Deterministic parsing for boards, CPUs, RAM, GPUs, PSUs, chassis, cooling, storage, HBAs, NICs,
  backplanes, caddies, complete servers, and workstations, with evidence provenance and no
  fabricated specifications.
- Landed-cost uncertainty, bare/as-listed/complete/equivalent-build/JARVIS-ready/final views,
  conservative salvage, completion cost, and maximum sensible auction bid.
- Separate deal, JARVIS-fit, seller-confidence, compatibility, evidence, risk, opportunity-cost,
  and overall scores with hard blockers and explainable verdicts.
- Champion Ledger with potential/verified challengers, evidence/freshness eligibility, true live
  motherboard + CPU and motherboard + CPU + ECC composite routes, direct bundle/donor
  competition, relational route membership, transition history, cumulative savings, freeze
  support, stale/unavailable fallback, and immediate consideration of marketplace and manual
  candidates through the same policy.
- Optional schema-constrained OpenAI Responses API analysis and vision, plus JSON/Markdown manual
  reasoning packets and validated imports when API usage is off.
- Console and Telegram notification providers with a durable outbox, deduplication, quiet periods,
  retries, and ending-auction alerts that report a maximum sensible bid without bidding.
- Local Jinja dashboard, stable `/api/v1` REST resources, Typer CLI, APScheduler lifecycle, JSON
  logging, degraded health, backup/restore, Docker, systemd, tests, and CI.

See [Architecture](docs/ARCHITECTURE.md), [Champion logic](docs/CHAMPION_LOGIC.md),
[AI reasoning](docs/AI_REASONING.md), [security](docs/SECURITY.md), and the
[requirements traceability matrix](docs/REQUIREMENTS_TRACEABILITY.md).

## Quick start (native Python)

Python 3.12 or newer is required. `uv` is recommended:

```bash
git clone https://github.com/deancooke05/jarvis-acquisition-core.git
cd jarvis-acquisition-core
cp .env.example .env
uv venv --python 3.12
uv sync --frozen --extra dev
.venv/bin/jarvis-acq init
.venv/bin/jarvis-acq health
.venv/bin/jarvis-acq serve
```

Open <http://127.0.0.1:8788>. With no credentials, the dashboard, REST API, manual import,
deterministic analysis, reasoning-packet export, and demo path work. Health truthfully reports
eBay, OpenAI, and Telegram as `NOT_CONFIGURED`.

Use `chmod 600 .env`. Never commit it.

## Configuration

All settings are portable environment variables. The complete annotated set is in
[`.env.example`](.env.example).

| Variable | Required | Purpose |
|---|---:|---|
| `JARVIS_ACQ_DATABASE_URL` | no | SQLite by default; PostgreSQL URLs are supported by the ORM |
| `JARVIS_ACQ_HOST`, `JARVIS_ACQ_PORT` | no | defaults to loopback `127.0.0.1:8788` |
| `JARVIS_ACQ_API_ADMIN_TOKEN` | for non-loopback writes | bearer or `X-Admin-Token` protection |
| `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET` | only for live scans | eBay production application credentials |
| `EBAY_MARKETPLACE_ID` | no | defaults to `EBAY_GB` |
| `JARVIS_ACQ_EBAY_SEARCH_PAGE_SIZE`, `JARVIS_ACQ_EBAY_SEARCH_MAX_PAGES` | no | bounded eBay summary discovery |
| `JARVIS_ACQ_EBAY_DETAIL_ENRICHMENT_LIMIT` | no | maximum plausible item-detail calls per query |
| `AI_MODE` | no | `off`, `manual`, or `openai` (`local` reserved) |
| `OPENAI_API_KEY` | only for `AI_MODE=openai` | optional Responses API credential |
| `OPENAI_MODEL`, `OPENAI_LIGHT_MODEL` | only for OpenAI | configured model IDs; not embedded in domain policy |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | only for Telegram | optional alert transport |

Secrets are represented as secret types, redacted from logs, absent from public config responses,
excluded from Git, and omitted from backups.

## eBay setup and first scan

1. Create an application/keyset in the [eBay Developers Program](https://developer.ebay.com/).
2. Use production Client ID and Client Secret values for the Browse API. The adapter uses the
   application client-credentials scope only; it requests no user write or buying authority.
3. Set `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, and `EBAY_MARKETPLACE_ID=EBAY_GB` in `.env`.
4. Restart the service, verify `.venv/bin/jarvis-acq health`, then run:

```bash
.venv/bin/jarvis-acq scan --profile jarvis_core_platform
.venv/bin/jarvis-acq scan --profile h11ssl_rev2
.venv/bin/jarvis-acq scan --profile epyc_rome_cpu
```

Search ordering rotates across exact, family, bundle, donor, badly described, and validated
AI-suggested layers. Search summaries are never final evidence: bounded plausible results are
retrieved through the official item-detail endpoint before assessment. The service never scrapes
eBay pages or bypasses authentication.

## Telegram setup

1. Create a bot with BotFather and obtain its token.
2. Start a chat with the bot (or add it to the intended private group) and obtain the chat ID.
3. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`; restart and check health.

The console provider remains active. Telegram failure stores a retryable outbox record and never
loses the candidate. Acquisition logic has no Telegram-specific dependency.

## OpenAI and manual reasoning

OpenAI is optional. For API analysis, set `AI_MODE=openai`, `OPENAI_API_KEY`, and configured model
IDs. The implementation uses the Responses API with strict JSON Schema, `store=false`, isolated
untrusted listing content, and staged cost gates. Model configuration defaults are current at the
repository date and should be evaluated against representative candidates before changing them.
See the official [Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)
and [model catalogue](https://developers.openai.com/api/docs/models).

Without OpenAI:

```bash
# AI_MODE=manual or off
.venv/bin/jarvis-acq export-reasoning LISTING_ID --format markdown --output packet.md
# Paste the packet into a trusted reasoning UI, save schema-valid JSON, then:
.venv/bin/jarvis-acq import-reasoning LISTING_ID assessment.json
```

AI never becomes authoritative for marketplace facts, arithmetic, database state, availability,
revision, or vendor lock. Human-verified evidence has stronger provenance.

## Manual import and demo

Use the dashboard at `/manual-import`, a complete `ListingInput` JSON document, or:

```bash
.venv/bin/jarvis-acq import-url 'https://example.com/listing' \
  --profile h11ssl_rev2 --title 'Supermicro server motherboard' --price 180
```

Full JSON imports may include an `included_components` array with category, model, quantity,
specifications, confidence, `RETAIN`/`RESELL`/`DISCARD` disposition, and conservative/optimistic
GBP values. Those components receive explicit human-declared provenance, persist through the
normal component-link model, and feed the same donor/equivalent-build economics.

Demo records are always isolated and refuse the configured database:

```bash
.venv/bin/jarvis-acq seed-demo --database ./data/demo.sqlite3
JARVIS_ACQ_DATABASE_URL=sqlite:///./data/demo.sqlite3 .venv/bin/jarvis-acq serve --port 8789
```

## CLI and API

```text
jarvis-acq scan [--profile ID]       jarvis-acq profiles
jarvis-acq champion [--profile ID]   jarvis-acq candidates
jarvis-acq health                    jarvis-acq listing ID
jarvis-acq analyse ID                jarvis-acq import-url URL ...
jarvis-acq import-json FILE          jarvis-acq export-reasoning ID
jarvis-acq import-reasoning ID FILE  jarvis-acq seller-reply ID TEXT
jarvis-acq mark-purchased ID ...     jarvis-acq backup / restore
```

REST endpoints cover health, configuration, profiles, listings, candidates, champions/history,
search status/scans, manual imports, AI analysis, reasoning export/import, seller replies,
question/offer drafts, human evidence, audited overrides, notifications, backups, and acquisition
history. Interactive OpenAPI documentation is at `/docs`. Write operations are loopback-only
unless an admin token is configured; they still cannot send seller messages or execute purchases.

## Tests and verification

```bash
.venv/bin/ruff format --check .
.venv/bin/ruff check .
.venv/bin/mypy src
.venv/bin/pytest --cov=jarvis_acquisition_core --cov-fail-under=75
.venv/bin/python scripts/secret_scan.py
JARVIS_ACQ_DATABASE_URL=sqlite:///./data/migration-check.sqlite3 .venv/bin/jarvis-acq init
```

Tests require no secrets and make no real marketplace writes. Mandatory fixtures cover Rev1,
verified/unknown Rev2, board-only/CPU-only core rejection, live composite routes, bundle/donor
competition, paginated/detail-enriched eBay discovery, donor economics, legacy false bargains,
vendor lock, opportunity cost, high-VRAM GPU, misleading variants, auction limits, stale
champions, weak AI image confidence, prompt injection, provider fallbacks, REST, CLI, migration,
and backup behavior.

## Deployment, backup, restore, and upgrade

Detailed native, Docker, systemd, backup/restore, and upgrade instructions are in
[DEPLOYMENT.md](docs/DEPLOYMENT.md). The short forms are:

```bash
docker compose up -d --build
sudo cp deploy/systemd/jarvis-acquisition-core.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now jarvis-acquisition-core
.venv/bin/jarvis-acq backup
sudo systemctl stop jarvis-acquisition-core
.venv/bin/jarvis-acq restore backups/jarvis-acquisition-backup-TIMESTAMP.zip --confirm
```

SQLite databases, logs, downloads, and backups are persistent and excluded from Git. systemd and
Docker restart after reboot, expose health checks, stop gracefully, and use portable paths.

## Known limitations and deliberately disabled surfaces

- Live eBay verification depends on the user's eBay Browse API access and fields exposed by eBay.
- Gumtree, Facebook Marketplace, Alibaba/AliExpress, and other sources are manual imports until a
  compliant official/public adapter is reviewed. There is no browser-scraping fallback.
- Currency conversion is accepted only with rate source and timestamp; no unaudited rate is
  silently fetched. Unknown shipping/import/tax remains unknown and blocks high-confidence status.
- Image OCR/vision is probabilistic and stays evidence-linked with confidence.
- `AI_MODE=local` is reserved for a future JARVIS local provider and reports unavailable today.
- Telegram is an optional transport, not the future mobile architecture.
- PostgreSQL is schema-ready, but the built-in archive command is SQLite-only; use `pg_dump` and
  `pg_restore` in a PostgreSQL deployment.
- External seller/account writes, add-to-cart, offer transmission, bidding, checkout, purchase,
  payment, and financial commitments are intentionally unimplemented or always denied.

## Suggested first real acquisition pass

Run the three primary scans above, inspect `/candidates`, and manually import any private-seller or
collection listings. A cheap H11SSL-i with uncertain revision should appear as a potential
challenger in `WAITING_FOR_EVIDENCE`, not champion. Generate the seller-question draft, verify a
close PCB revision photo and POST/IPMI evidence, record those as human evidence, recheck the live
listing, and only then review the resulting purchase recommendation outside the system.
