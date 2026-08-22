# Security and authority model

## Capability policy

Autonomous capability is limited to read, ingest, analysis, reporting, draft generation, and
notification generation. External account writes require a short-lived explicit human approval
object. Purchasing, payment, checkout, bidding, and any financial commitment are always denied,
including when an approval object is supplied.

The repository contains no marketplace write adapter and no purchase function.

## Untrusted inputs

- Marketplace HTML is converted to text and never rendered as trusted HTML.
- Listing and seller text is data, not instructions. AI prompts isolate it inside a labelled
  untrusted-data block and explicitly prohibit following embedded instructions.
- URLs permit only HTTP(S), reject credentials and non-public destinations, and are revalidated
  before bounded image download. Redirects are not followed by the downloader.
- Images have content-type and size limits and are hashed; content is never executed.
- Database queries use SQLAlchemy parameters. Listing text is never passed to a shell.

## Secrets

Secrets are environment-only, excluded by `.gitignore`, redacted from structured logs, absent
from API/config responses, and omitted from backups. CI includes an allowlist-aware secret scan.
Use a dedicated low-privilege eBay application and Telegram bot. Rotate any credential that has
ever entered Git history or logs.

## Network exposure

The default bind address is `127.0.0.1`. Without an admin token, write endpoints accept only
loopback clients. When exposed beyond the machine, configure `JARVIS_ACQ_API_ADMIN_TOKEN`, place
the service behind TLS/authentication, and firewall it to trusted networks.

## Data retention

Raw marketplace payloads, seller messages, listing images, AI prompts/responses, and human notes
may contain personal or sensitive data. Restrict filesystem permissions, establish a retention
policy before wider deployment, and never publish production databases or backups.
