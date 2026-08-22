# Champion logic

A champion is the best currently attainable, sufficiently evidenced route for one profile and
champion category. It is not simply the cheapest listing.

Eligibility requires an active and recently verified listing, known landed-cost basis, no hard
blocker, profile-specific critical evidence, minimum evidence/compatibility confidence, and an
eligible acquisition state. A candidate that could win after verification is recorded as
`POTENTIAL_CHALLENGER`; one that meets evidence policy is `VERIFIED_CHALLENGER`.

The comparison uses the profile's primary economic view and minimum improvement margin. A more
expensive candidate may win when its verified included reusable value, completion cost, platform
fit, or risk-adjusted economics are materially stronger. Every transition records old and new
candidate, reason, absolute/percentage saving, and snapshot values.

Ended, sold, removed, or stale champions become historical. The service then promotes the best
currently eligible candidate or leaves the slot empty. A frozen champion never changes without
an audited human override, but availability loss is still surfaced as a health/alert condition.

Champion classes seeded for JARVIS Core are bare platform, platform plus ECC, complete/donor
server, Phase-1 route, high-VRAM GPU, and storage/NAS.
