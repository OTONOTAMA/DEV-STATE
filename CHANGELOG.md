# Changelog

## v1.3.0

- Ship common core v0.3 and state schema 2.0, with read-only compatibility and explicit CAS migration of v0.2 states.
- Separate structural resume and ordinary writes from evidence reconciliation. Add current/all scopes, historical references, retirement/reactivation, authority review, and recovery-pair validation.
- Use confirmed response CAS, preserve immutable receipts and distinguish committed verification failures from uncertain attempts.
- Ship the matching optional project-local Codex adapter with pinned Python/core binding and direct resume on compaction.
- Include Bionic integration examples in the release ZIP, prefer direct Python, and update the bilingual operational guidance and migration steps.

## v1.2.0

- Ship common core v0.2 and the matching optional Codex adapter.
- Add read-only resume and pinned detail retrieval.
- Require generation and state SHA-256 for ordinary writes.
- Remove fixed CLI output and state caps. The Hook retains its own preview budget.
- Add a rollback compatibility check and core regression coverage.

## 1.1.1

- Clarify PROJECT-local code/Hook and CHAT / SESSION-owned progress in bilingual README and agent integration/setup guidance.
- Document nonstandard GLOBAL review, no automatic cross-PC sharing, Git/privacy exclusions and existing data/config/trust protection.
- Common core, schemas, launcher and adapter runtime remain unchanged.
- New package version and integrity metadata; existing 1.1.0 release is not replaced.
- Isolate test fixtures from an enclosing Git checkout; pin source line endings to LF.

## 1.1.0

Initial public MIT release, based on DEV_STATE Portable v1.1.

- Retain common core, launcher, schemas and Codex adapter without runtime changes.
- Add bilingual README, safety/removal guidance and self-contained deterministic release tooling.
- Exclude chat-owned state, receipts, private configurations and development logs.
- Carry no hook trust or target-environment acceptance claim.
