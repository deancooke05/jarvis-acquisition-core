# Requirements traceability

This matrix was written before implementation and is the acceptance map for the build.

| Requirement group | Design owner | Evidence |
|---|---|---|
| Marketplace abstraction and eBay UK | `marketplaces/` | adapter contract, official Browse API client, bounded multi-page and retry-count mock tests |
| Detail-before-assessment discovery | scan coordinator | summary prefilter/dedupe followed by `get_item`; new-plausible-first bounded enrichment, cross-query reconsideration of budget-deferred summaries, known-listing refresh, and detail-only evidence regression tests |
| No-credential startup | configuration and provider factories | health/API/dashboard/CLI smoke tests |
| Profiles and build progression | YAML profile loader, build requirements | schema validation and seed-profile tests |
| Ingest, history, dedupe, relists | ingestion service and listing events | database integration tests |
| Hardware parsing and knowledge | parser plus YAML knowledge base | all required component classes, declared-component values, fixture cases, and provenance records |
| Economics and landed uncertainty | economics engine | range/equivalent-build/auction tests |
| Separate scores, blockers, verdicts | scoring engine | twelve mandatory fixture cases |
| Champion eligibility/history/fallback | champion service | uncertain challenger, member loss, stale and cross-profile fallback tests |
| Composite core-route optimisation | champion service and route-member table | live board + CPU and board + CPU + ECC cost/evidence tests; bundle/donor competition test |
| Bare-platform completeness | category policy | board-only and CPU-only core rejection regression tests |
| Optional AI/manual/vision | AI port, Responses provider, reasoning packets | schema, injection, provider fallback tests |
| AI audit and cost gating | reasoning service and AI assessment table | persisted prompt/model/input hash/usage |
| Seller questions/replies/negotiation | review service | drafts only; audited manual reply import |
| Notifications and spam control | notification port and outbox | console/Telegram mocks and dedupe tests |
| Dashboard/API/CLI | FastAPI, Jinja, Typer | route and CLI smoke tests |
| Scheduler and health | APScheduler coordinator, health service | lifecycle and degraded-state tests |
| Backups and restore | backup service | round-trip test; secrets explicitly excluded |
| Deployment | systemd, Docker, native instructions | no-secret startup smoke and health check |
| Security | capability policy, URL guard, sanitisation, redaction | policy, SSRF, injection, secret-scan tests |
| Procurement reporting | run/event/champion/audit tables | scan summary and history API |

## Conservative resolutions

- `VERIFY` appears in an example alert but is not in the required `BUY_VERDICT` enum. Missing
  critical evidence therefore maps to `WATCH` plus `WAITING_FOR_EVIDENCE` and explicit missing
  evidence, rather than inventing another buy verdict.
- Unknown tax or shipping is a range/unknown confidence, never numeric zero. Free shipping must
  be explicit.
- Exchange rates are accepted only with source and timestamp. The foundation does not invent or
  silently fetch a rate from an unaudited source.
- Seller account write actions have a policy model but no sending implementation. Purchase,
  payment, checkout, auto-bid, and financial-commitment code paths do not exist.
- Browser scraping is not a fallback. Unsupported sites enter through first-class manual import
  or a future reviewed adapter.
- Demo data always uses a separate database and refuses the production database path.

## Intentionally external

Live eBay results require eBay production Browse API credentials and marketplace permissions.
OpenAI analysis requires an API key and a configured model. Telegram delivery requires a bot and
chat ID. All three are optional and have deterministic/manual fallbacks.
