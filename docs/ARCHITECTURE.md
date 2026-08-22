# Architecture

JARVIS Acquisition Core is a layered service with explicit authority boundaries.

```text
CLI / REST / Jinja dashboard / scheduler
                    |
application services: scan, ingest, evaluate, reason, notify, review, backup
                    |
pure domain policies: parsing, evidence, economics, scoring, eligibility, capabilities
                    |
ports: MarketplaceAdapter, AIProvider, NotificationProvider
                    |
adapters: eBay Browse API, manual import, OpenAI Responses, Telegram, console
                    |
SQLAlchemy repositories and Alembic-managed SQLite/PostgreSQL persistence
```

## Boundaries

- Marketplace source facts and raw payloads are preserved separately and change-versioned; AI
  output never overwrites them. Derived and AI facts are stored in their own records.
- Scoring is deterministic and explainable. Critical incompatibilities are hard blockers and
  cannot be cancelled by a low price.
- The Champion Ledger accepts only available, fresh, policy-eligible listings and routes.
  Composite membership is relationally persisted, reverified member-by-member, and never uses
  static guidance when live component evidence is available. Uncertain bargains remain
  challengers. Historical champions are never discarded.
- External providers fail independently. eBay, OpenAI, or Telegram failure degrades health but
  does not prevent manual import, deterministic analysis, or dashboard access.
- `CapabilityPolicy` is the single authority boundary. Search and analysis are autonomous;
  marketplace/account writes require explicit human approval; purchase, payment, bidding, and
  financial commitment are unconditionally denied. No purchasing adapter exists.

## Data flow

1. A profile expands enabled, weighted queries across exact, family, bundle, donor, badly
   described, and validated AI-suggested layers.
2. The eBay adapter reads bounded pages of summaries. The coordinator prefilters and deduplicates
   them, then retrieves plausible/known item details before ingestion. Ingestion normalises and
   deduplicates detailed source records by marketplace item ID while preserving raw data and
   emitting change events.
3. Deterministic parsing creates components and evidence without inventing missing values;
   structured manual components carry declared provenance, disposition, and value ranges.
4. Economics calculates landed-cost ranges, reusable value, completion cost, equivalent build,
   JARVIS-ready cost, and auction maximum sensible bid.
5. Scoring emits separate deal, fit, seller, compatibility, evidence, risk, opportunity-cost,
   and overall scores plus three verdicts and explanations.
6. Progressive AI gating may enrich ambiguous serious candidates. AI output is schema-validated
   and cannot overwrite marketplace facts or deterministic blockers.
7. Champion comparison evaluates single bundles/donors and compatible live motherboard + CPU
   (+ ECC) combinations on one ledger, records a versioned transition, and emits a
   transport-neutral notification event.

## Failure model

- Scans use a process-local lock and a database run record to prevent accidental overlap.
- Adapter retries are bounded and honour 429/Retry-After responses.
- Listing updates and event creation share one database transaction.
- Notification delivery is persisted before transport and can be retried.
- SQLite uses foreign keys, busy timeout, and WAL. PostgreSQL uses the same ORM schema.
- Startup and shutdown own the scheduler lifecycle; in-flight HTTP work is bounded by timeouts.

## Extension points

New marketplaces, AI services, and alert transports implement ports without changing acquisition
policy. YAML profiles and knowledge facts change targets and build progression without code edits.
REST resources, not dashboard HTML, are the integration contract for future JARVIS clients.
