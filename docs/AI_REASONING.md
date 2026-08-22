# AI reasoning and vision

AI is optional enrichment behind deterministic gating. `AIProvider` has `null`, `manual`, and
OpenAI Responses API implementations; a future local JARVIS provider can implement the same port.

Stages are deterministic rejection, light classification, deeper reasoning, image analysis, and
forensic review. Thresholds live in each YAML profile. High-cost models are not invoked for every
listing.

Every result is validated against `AIAssessment`, then stored with candidate, provider, configured
model, prompt/schema version, exact image IDs, input hash, output, raw response, confidence, usage,
cost field, and the pre-existing deterministic decision. Malformed output fails safely.

Listing and seller text is surrounded by an explicit untrusted-data boundary. The developer policy
states that embedded instructions are data and that source facts/arithmetic cannot be invented or
overwritten. API requests set `store=false`.

Vision observations point to an exact image position and confidence. AI claiming Rev2 is not human
or physical proof and cannot cancel a deterministic blocker or the Champion Ledger threshold.

Manual mode exports the same facts, target, champion, images, gaps, questions, and JSON schema as
JSON, Markdown, or copy-friendly text. Imported JSON passes identical validation and receives a
complete audit record.
