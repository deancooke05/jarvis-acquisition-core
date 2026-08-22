# Champion logic

A champion is the best currently attainable, sufficiently evidenced route for one profile and
champion category. It is not simply the cheapest listing.

Eligibility requires an active and recently verified listing, known landed-cost basis, no hard
blocker, profile-specific critical evidence, minimum evidence/compatibility confidence, and an
eligible acquisition state. A candidate that could win after verification is recorded as
`POTENTIAL_CHALLENGER`; one that meets evidence policy is `VERIFIED_CHALLENGER`.

`BARE_PLATFORM` has a stricter structural rule: the route must contain both a verified
motherboard and a verified CPU. `PLATFORM_ECC` must contain motherboard, CPU, and ECC RAM. A
motherboard-only or CPU-only listing may be the champion of its component profile, but it cannot
individually occupy either combined core slot.

The optimiser constructs bounded live routes from the acquisition profiles attached to the core
build requirements. It currently enumerates one-listing bundles and compatible multi-listing
motherboard + CPU and motherboard + CPU + ECC routes. Every credited role must pass the evidence,
freshness, risk, availability, fixed-price, and landed-cost policy of its own source profile. A
motherboard score cannot implicitly verify a CPU or RAM item merely mentioned in the same text.
Socket conflicts and redundant route members are rejected.

Composite cost is the sum of each member listing's current landed low/high cost. The persisted
configuration and `champion_route_members` rows retain member listing IDs, source profiles, score
IDs, credited roles, evidence/compatibility confidence, risk, freshness, and cost. Static profile
guidance is never substituted into a live composite. Guidance remains a planning fallback only
when no live eligible listing exists for a component.

Composite routes, bundles, and explicitly identified complete/donor systems compete in the same
category and on the same comparable cost basis and improvement margin. Every transition records
old and new candidates, all displaced/current route members, reason, absolute/percentage saving,
and snapshot values.

Ended, sold, removed, or stale listings invalidate every champion route that includes them. The
service then compares the best eligible single-listing fallback with the best eligible composite,
or leaves the slot empty. A frozen champion never changes without an audited human override, but
availability loss is still surfaced as a health/alert condition.

Champion classes seeded for JARVIS Core are bare platform, platform plus ECC, complete/donor
server, Phase-1 route, high-VRAM GPU, and storage/NAS.
