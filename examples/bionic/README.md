# Bionic integration reference

Included with DEV-STATE v1.3.0. Use the common core and the actual Bionic task-routing/checkpoint and resume mechanism. These are adaptation fragments for a target environment.

1. Read [INTEGRATION.md](../../INTEGRATION.md). Confirm actual Python 3.11+, the local core installation, current scratchpad, task ID and owner context. Register the verified core version and SHA-256 once.
2. Deploy `dev-state-core/` locally. Prefer direct Python with an argument array; the Windows launcher is optional. Keep state and specs in the current chat scratchpad, separate from shared code and auxiliary memory.
3. Preserve the existing task-routing/checkpoint guard, canonical pointer, and ownership. See [checkpoint-pointer.md](checkpoint-pointer.md). Use the existing context key; a new chat establishes its own state. A minimal init spec is `{"spec_version":"1.0"}` when initialization is authorized.
4. Integrate [resume-step.example.md](resume-step.example.md) and [update-rules.example.md](update-rules.example.md) into the existing paths that are actually used. Keep unrelated instructions and authorization checks. A missing or uninitialized pointer stays absent. Do not adopt state from another chat.
5. Run [reference tests](VALIDATION.md) and actual host-specific guard and handoff checks. Verify that after compaction or handoff the existing procedure invokes a same-chat `resume`. If unavailable, use the validated manual CLI route and report the actual automated delivery as unverified.
6. Upgrade existing state on the same owner/root according to [migration](../../INTEGRATION.md#6-upgrade--migration--rollback). Back up state and receipts before changing the common core or moving a scratchpad. Test recovery and migration on dedicated fixtures before production.

Existing Bionic deployments may share the core across projects while retaining chat-owned state. The package supplies the source and guidance; it does not distribute a particular installation's checkpoint files, skills, Python path or live state.
