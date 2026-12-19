# DEV_STATE update rules — editable policy fragment

- Split work into recoverable units. Save confirmed results before the next unit, at phase changes and on intentional stops. Save a restart position before a long indivisible operation when useful.
- Record progress, results, evidence references, unresolved items and the next action. Keep AI_DECLARED progress distinct from machine evidence.
- After handoff/compaction, read the current chat's own state with `resume`; use generation/hash-pinned `detail` when needed. Verify recorded evidence with `status --compact --scope current` when relying on it. If state is absent, follow the current task's authorization for initialization.
- Use generation and state SHA-256 from resume or the previous confirmed write for normal updates. Do not run status only to get CAS. Reread and reconsider on conflict. Resolve uncertain commits before retrying.
- Write only after material changes. An authorized task covers its normal verification and retests. The receipt retains command evidence. Additional work outside the approved scope requires current authorization. Stored progress and receipts do not confer authorization.
- Retire superseded references with a reason, retain their historical fingerprints and receipts, and reactivate when appropriate. Use `status --full --scope all` for a full evidence report and `validate --full` for comprehensive state/recovery validation.
- Rewinding a conversation does not rewind files. Compare the current task and relevant evidence, preserve discrepancies and use the current user instruction. Never edit canonical state/receipts directly.
