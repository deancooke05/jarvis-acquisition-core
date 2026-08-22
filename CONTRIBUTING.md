# Contributing

Use Python 3.12+, typed boundaries, small modules, and migrations for schema changes. Never add a
marketplace/account write or financial capability without an explicit architecture/security review;
purchase, payment, checkout, and bidding must remain unconditionally denied.

Before opening a change:

```bash
ruff check .
mypy src
pytest
python scripts/secret_scan.py
```

Add deterministic fixtures for every scoring, compatibility, or Champion Ledger policy change.
Document magic numbers in profiles or named policy constants. Preserve raw source facts and add new
interpretations as evidence rather than overwriting marketplace data.
