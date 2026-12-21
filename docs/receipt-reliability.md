# Receipt delivery and recovery

Use the same receipt ID through retries. Keep the commit, session and receipt separate. A single task can produce a branch commit and a merge commit. Counting both as separate paid tasks would overstate usage.

## What a passing check proves

| Boundary | Evidence to check | Failure to exercise |
| --- | --- | --- |
| Local queue | An acknowledged write survives replay. Compare event IDs as well as total counts. | Stop the drain after part of a rotated file, restart, and check for missing and repeated IDs. |
| Cloud delivery | A success response identifies the intended receipt or the exact commit whose existing evidence was updated. | Lose the first response after storing a write. Repeat the identical request. |
| Database | One stored receipt per organisation and receipt ID. The original content survives a conflicting write. | Send simultaneous identical requests and then change the payload for the same ID. |
| Dashboard and MCP | Retrieve the same receipt ID, commit and verification result through both readers. | Measure read delay and compare missing fields, including usage. A zero requires an actual measurement. |

A workflow that reports an existing receipt on conflict has **not** appended a new verification result. Check the stored result before treating a recheck as current. A skipped merge or a successful workflow without evidence is a delivery gap.

## Before release

Run `python -m pytest -q tests/test_cloud_delivery_retry.py tests/test_cloud_receipt_failure_capture.py tests/test_claude_capture_service.py` from Core. The HTTP test uses the workflow function against a loopback receiver. It can prove the caller retries the same payload. The Platform test in `services/api/test/github-captures.test.ts` checks concurrent deliveries against the test database.

In staging, record the exact Core and Platform revisions, runner size, queue depth, database size and worker count. Keep test traffic in a separate organisation. Measure each stage separately.

1. Replay the observed peak rate, then twice that rate. Include a busy repository alongside small ones. Compare p50, p95 and p99 write latency and time to first successful read by receipt ID. Track queue age and per-organisation errors.
2. Interrupt the worker during replay. Simulate an unavailable API and a lost acknowledgement. Restore service, measure how long the backlog takes to drain, and reconcile every accepted ID. Check for duplicate usage and conflicting evidence.
3. Restore a backup to an isolated database. Compare receipt IDs and seals, check organisation isolation and replay later evidence. Record actual recovery time and the latest recoverable write. Never run a restore drill against production.
4. Test the previous CLI with the new API and the new CLI with the previous API. Confirm optional fields degrade safely. Report missing coverage separately from zero interactions.

Stop rollout on lost acknowledged evidence, cross-organisation access, inflated totals or replacement of original evidence. Set latency and recovery objectives from measured customer workloads. A local benchmark alone cannot establish availability.

## Delivery limits

A single cloud delivery call allows two retries within a 40-second retry window. The final attempt may finish after the window, subject to its 30-second timeout. The separate session-corroboration loop can make additional calls. Authentication errors need a working identity. Do not retry them as transient server failures.

The design follows Martin Kleppmann's *Designing Data-Intensive Applications* (2017), especially chapters 1, 4, 7, 8, 11 and 12 on workload, compatibility, concurrent writes, partial failures, replay and end-to-end correctness.
