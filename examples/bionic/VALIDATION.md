# Bionic reference validation

The package includes the common core suites and `test_reference.py`.

```text
python -B -X utf8 -m unittest discover -s DEV_STATE/dev-state-core/tests -v
python -B -X utf8 examples/bionic/test_reference.py
```

The release tool runs these isolated tests, checking absent state, ownership mismatch, v0.3 resume and current evidence checks, explicit CAS writes, and Windows launcher behavior. These tests use temporary fixtures and do not edit a user's Bionic Skill or checkpoint.

The common core v0.3 is used in an operational Bionic installation. A new installation must confirm the actual task/scratchpad guard, configured Python, normal update and handoff/compaction delivery, keeping shared memory and other chats intact. See the [checkpoint contract](checkpoint-pointer.md) and [integration guide](../../INTEGRATION.md) for those checks. Confirm migration and recovery on the target. Report untested or skipped conditions explicitly.
