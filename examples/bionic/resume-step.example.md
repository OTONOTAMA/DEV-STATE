# Named resume step — adaptable fragment

Place this in the existing procedure that actually executes on handoff/compaction. Preserve the existing ownership and authorization checks.

1. Obtain the current chat scratchpad and exact task ID/context key from the host's approved route. Validate the optional DEV_STATE pointer with the existing guard. If missing, follow the existing resume procedure without initializing state.
2. Invoke the configured Python and verified core with an argument array:

```text
<python> -B -X utf8 <core> resume --root <validated-pointer> --task-id <task-id> --environment BIONIC --context-key <context-key>
```

3. Use generation, state SHA-256, phase, active item and next action from a successful result. The result has UNVERIFIED external evidence. Use `detail` with the same generation/hash when more information is needed. When relying on recorded validated results, use `status --compact --scope current`.
4. On ABSENT, leave the state uninitialized. On a failure, show the diagnostic and the same-chat manual entry. Do not fall back to another root or automatically replay older work. On a commit-uncertain condition inspect recovery status before retrying.

The resume step is read-only. Configure and verify the actual interpreter/core once; do not search for Python or rerun version probes at every resume. A real compaction/handoff must demonstrate that the existing host procedure reaches this step.
