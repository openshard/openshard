# Platform sync (hosted Receipt history)

`openshard sync` sends copies of this repository's Receipts to an Openshard
Platform organisation so they can be read from a web dashboard. This page
is the complete contract: what leaves the machine, when, how failures are
handled, and what is deliberately not done yet.

The short version:

- The canonical Receipt stays in `.openshard/runs.jsonl`. The Platform
  holds a **copy**; it never edits, enriches or re-derives a Receipt.
- What is sent is exactly the privacy-bounded machine receipt that
  `openshard history --json` prints (`history/views.py`). This includes task text. For hook captures,
  that can be a scrubbed excerpt of the first prompt. Review it locally before
  linking an organisation. The export excludes full transcripts, diffs,
  command output, agent notes, environment values and absolute paths. Hook-captured Receipts carry no folder name either; the
  repository is named by its canonical `repo_identity` (`host/owner/repo`).
- Nothing is sent until `openshard login`, `openshard connect` or
  `openshard sync connect` has stored a link, and
  `OPENSHARD_PLATFORM_SYNC=off` or `platform: {sync: false}` in a
  repository's `.openshard/config.yml` stops it at any time.
- Sending is idempotent and retry-safe. `openshard sync now` can be run
  as often as you like; the capture service runs it in the background.

## Commands

| Command | What it does |
| --- | --- |
| `openshard login [--endpoint URL] [--no-browser] [--json]` | The easiest path: approve this computer in the browser, no key to copy. Asks `<endpoint>/v1/auth/device/code` for a short code (sends the client name, Openshard version and this computer's name, and says so), prints it with the approval URL and opens the browser unless `--no-browser` or there is no display. Polls `<endpoint>/v1/auth/device/token` at the Platform's interval (5 s longer after each `slow_down`) until an owner or admin approves or denies it or the code expires (10 minutes). The Platform mints an organisation API key only when an approved code is collected, so a cancelled login leaves no key behind. The key is stored with the same write as `sync connect` and is never printed; then it does what `connect` does, and sends this repository's five newest Receipts so they show at once (the capture service sends the rest). Set `platform: {sync: false}` in its `.openshard/config.yml` first to keep a repository's Receipts on this computer. Default endpoint: the linked one, else `https://api.openshard.dev`. |
| `openshard connect --endpoint URL --org UUID [--api-key osk_...]` | The one-command path to a first Receipt: stores the link exactly as `sync connect` does, verifies it with one authenticated read of `<endpoint>/v1/orgs/<org>/capabilities` (reports `verified`, or the 401/403/404/unreachable reason), then configures agent capture exactly as `openshard setup` does and says what to do next. Run with no options to re-check the stored link; sends nothing. |
| `openshard sync connect --endpoint URL --org UUID [--api-key osk_...]` | Stores the link in `~/.openshard/platform.json` (mode 0600; `OPENSHARD_HOME` applies). Prompts for the key without echo when omitted. Never writes into a repository. |
| `openshard sync status [--json]` | Where Receipts go, and for this repository: synced, pending, still-in-progress, changed-locally, conflict and rejected counts. The key is shown as its public prefix only. |
| `openshard sync now [--limit N] [--json]` | Sends this repository's eligible unsynced Receipts. |
| `openshard sync disconnect` | Forgets the link. Hosted copies are not deleted. |

Environment overrides for CI and scripts: `OPENSHARD_PLATFORM_ENDPOINT`,
`OPENSHARD_PLATFORM_ORG_ID` and `OPENSHARD_PLATFORM_API_KEY`. All three
must be set for the override to apply; a partial set is ignored rather
than mixed with the stored file.

## What crosses the wire

One HTTPS `POST` per Receipt to `<endpoint>/v1/orgs/<org>/receipts` with
`Authorization: Bearer osk_...`, carrying the receipt sync envelope v1:

```json
{
  "contract": "openshard.receipt-sync",
  "contract_version": "1",
  "source": { "product": "openshard-core", "version": "0.4.5", "receipt_schema_version": "1.2" },
  "receipt": { "...": "openshard history --json projection of one record" }
}
```

This includes the structured `verification` block
(`history/verification.py`): `status`, `source`, `observation_mode`, check
counts and names, timestamps, `artifact_sha` and `complete` /
`incomplete_reasons`, exactly as `history --json` prints it. The flat
summary fields are sent alongside it:
`verification_status` (`passed`, `failed`, `partial`, `not_run`, `unknown`,
or the OSN tokens `skipped` / `manual_review`; `null` only when nothing
about verification was recorded) and `verification_reason`, which ends in
the evidence source, e.g. `[directly_observed]` (a hook saw the check
command invoked; outcome not observed), `[agent_reported]` or
`[independently_verified @ abc123f]`.

`task_title` (the concise display title from `history/task_title.py`) is
sent too, next to `task_full`, which still carries the original task text
unchanged.

`tool_calls` lists up to 200 of an agent's tool calls ([tool-calls.md](tool-calls.md)).
A check that a team guard called for carries `origin: "guard"`. A Platform
that predates either still takes the Receipt: sync leaves out the part it
refused and sends the rest again.

`source.receipt_schema_version` is the record's own stamped version
(`unknown` for records that predate stamping), never today's. The
Platform's contract is closed: it rejects any key it does not define, so a
new Core field becomes hosted data only after the contract is updated
there. Plain `http://` is refused except to loopback.

A sealed Receipt also carries `seal` beside `receipt` (seal v2,
[receipt-seal-v2.md](receipt-seal-v2.md)): the install's DSSE envelope over
a Statement naming the JCS digest of that exact `receipt`, and the public
key it names. Digests, ids, timestamps and a signature only; never the
salts behind the field commitments. Before the first sealed send of a
flush, sync registers the key with `POST <endpoint>/v1/orgs/<org>/signing-keys`
(`{"algorithm", "keyid", "public_key"}`); a Platform without that route
answers 404 and the seal is sent anyway (it reads "key not registered"
there). A record that was never sealed, or with signing off, is sent
without `seal`, exactly as before. If the Platform rejects an envelope
because of its seal (`invalid_payload` naming `seal`, as a Platform that
predates seal v2 answers), sync sends the same receipt once more without
it, so the Receipt still syncs, unsigned. Any other rejection stays final.

The Platform identifies a hosted Receipt by `(organisation, receipt_id)`.
Records written before v0.4.4 have no `receipt_id` and cannot sync;
`status` counts them under "cannot sync".

## When a Receipt is sent

A record written once (`import`, `wrap`, a native run) is eligible as soon
as it exists. A hook-captured session is upserted into `runs.jsonl` at
every `Stop`, so its record keeps changing while the agent session is
open. It is sent only when:

- the session ended (`capture.session_end_observed`), or
- it has been idle for an hour (the same threshold after which capture
  itself sweeps a stale session). Sync runs that sweep first, so the copy
  it sends already says `session_end_not_observed`, and it waits while the
  session's capture buffer is still open.

Until then `status` reports it as "still in progress".

With per-turn Receipts (on by default, `OPENSHARD_TURN_RECEIPTS=off` opts
out; [per-turn-receipts.md](per-turn-receipts.md)) each completed Claude
Code turn is its own Receipt, eligible as soon as its `Stop` seals it
(`turn_sealed`), and the capture service syncs it straight away instead of at
its next 5-minute tick. Its `task_id` is sent with `task_grouping` (`session`
when Openshard grouped the session's turns, `explicit` when declared).

One pass sends at most 50 Receipts, newest first, so new work does not wait
behind a backlog. A cloud session's own Receipts go in the order they were
made. While the Platform is taking them and more are waiting, the capture
service starts the next pass 10 seconds later instead of at its next tick.
Any backoff below still applies.

## How the Platform answers, and what happens next

| Answer | Meaning | Local state |
| --- | --- | --- |
| 201 created | stored | `synced` |
| 200 duplicate | already stored with the same content (a replay) | `synced` |
| 409 conflict | different content already stored under this `receipt_id` | `conflict`; never retried |
| 400 / 413 / 422 | payload refused (schema, size, privacy) | `rejected` with the error code and field paths; never retried |
| 401 / 403 / 404 | the key, organisation or endpoint is wrong | link paused for an hour; `connect` clears it |
| 402 | the organisation's plan does not include sending Receipts | asked again every five minutes, or at once with `openshard sync now` |
| 500 while other Receipts go through | try this one later | only that Receipt waits (5 min to 1 h); the rest are sent |
| 429 / other 5xx, three 500s in a row, or every send a 500 / unreachable | try later | flush stops; exponential backoff (1 min to 1 h). When no connection could be made at all, the wait ends as soon as one can |

Local state lives in `.openshard/sync-outbox.jsonl`, one line per
`receipt_id` that reached a decision. Pending work is not stored: it is
derived on every run by comparing `runs.jsonl` with that file, so a
crash mid-flush can neither lose nor duplicate anything. The file holds no
secret and no payload. A record synced to one organisation is sent again
when you connect to a different one.

## Changed locally after sync

`openshard note` and `openshard feedback` amend a stored record. The
stored `content_hash` moves when that happens, and `status` reports the
Receipt as "changed locally": the hosted copy is the earlier one.

A hook-captured Receipt is never rewritten after its session ended. When
the same agent session id sends hooks again later (`claude --resume`, or a
late background hook), capture opens a new Receipt for that segment: new
`run_id` / `receipt_id`, `session.start_source: resume`, a working-tree
baseline and HEAD taken at the resume, and `capture.resumed_from_receipt_id`
pointing at the ended one. Each segment syncs on its own. Nothing is
resent in this version, because the Platform keeps the first copy it
accepted and treats different content under the same `receipt_id` as a
conflict. Hosted receipt revisions are the next Platform step.

## Verification evidence that arrives after sync

A hosted Receipt is never resent, and verification can get stronger after
it synced: `openshard verify` re-runs the checks, `openshard verify --ci`
attaches the CI verdict for the exact commit (see
[agent-capture.md](agent-capture.md)). That evidence is sent on its own
route, beside the Receipt, not inside it:

```
POST <endpoint>/v1/orgs/<org>/receipts/<receipt_id>/verification-evidence
```

| Sent | From |
|---|---|
| `evidence[]` | each attestation in `.openshard/verifications.jsonl` that names the Receipt: id, time, kind, the verification block, and for CI the provider / binding / outcome tokens |
| `state` | `verification_truth` over the Receipt's own record plus that evidence: current outcome, who vouches for it, the commit, grouped counts, failed check names, and the history |

The Receipt payload does not change: its `verification` block stays what
the session recorded, and the Platform refuses a state that says
otherwise. No command output, log, URL or path is sent.

`openshard sync now` and the background sync pick this up on their own:
every flush compares the evidence this machine would send with what it last
decided with the Platform, so a new attestation is sent once and an
unchanged one costs nothing. The outcome is kept on the Receipt's outbox
line (`evidence_hash`, `evidence_state`).

| Answer | Meaning here |
|---|---|
| 201 / 200 | recorded / already held |
| 404 `receipt_not_found` | the Receipt is not hosted yet; tried again next flush |
| other 404 / 405 | this Platform predates the route; skipped quietly, Receipts keep syncing |
| 409 / 400 / 422 | recorded once for this evidence set, not retried until the evidence changes |
| 401 / 403 | the link is paused, as for Receipts |
| 429 / 5xx / network | as for Receipts |

Evidence is sent only for a Receipt whose hosted copy is still the local
one: a Receipt that is "changed locally" (below) gets none.

## Usage evidence that arrives after sync

A hosted Receipt is never resent, and usage can get stronger after it
synced: `openshard usage reconcile cursor-agent` attaches Cloud Agents
token counts, and `openshard usage reconcile cursor-events` attaches Admin
usage events (tokens, model, charged cost) for the exact Cursor id the
capture observed. That evidence is sent on its own route, beside the
Receipt, not inside it — the receipt-sync contract is closed and rejects
unknown keys:

```
POST <endpoint>/v1/orgs/<org>/receipts/<receipt_id>/usage-evidence
```

| Sent | From |
|---|---|
| `usage` | `history/usage_evidence.effective_usage` over the Receipt plus the attestations that name it: tokens, cost and model, each with status/source |
| `evidence[]` | each attestation in `.openshard/usage.jsonl` that names the Receipt: id, time, kind, the correlation keys, and the usage block it carried |

The Receipt payload does not change. A Cloud Agents all-zero `/usage`
response that omits `usageUuid` is pending and is recorded nowhere, so
nothing is sent for it. Status `observed` / `reconciled` / `estimated` /
`pending` / `unknown` is preserved; unknown is never sent as $0.

`openshard sync now` and the background sync pick this up on their own:
every flush compares the usage this machine would send with what it last
decided with the Platform. The outcome is kept on the Receipt's outbox
line (`usage_hash`, `usage_state`). HTTP answers match verification
evidence: 201/200 recorded; 404 `receipt_not_found` retried; other 404/405
skipped quietly; 409/400/422 recorded once for this usage set.

Usage is sent only for a Receipt whose hosted copy is still the local one.

## Capabilities (experimental features the Platform has switched on)

The Platform can enable private, experimental capabilities per organisation (all off by default).
Core reads the list with the same link and key that sync uses:

```
GET {endpoint}/v1/orgs/{organisation_id}/capabilities
Authorization: Bearer osk_...
```

The Platform answers only with the capabilities that are *on* for that organisation, and a key can
read no other organisation's list. Core keeps the key set in `<OPENSHARD_HOME>/capabilities.json`
(mode 0600 on POSIX) for ten minutes so a command makes at most one request. The cache answers only
for the link that wrote it: endpoint, organisation and key prefix must match and the entry is
signed (HMAC) with the API key itself, so an entry written under another key or edited by hand is
ignored; the key is never stored in it. A failed read is remembered for one minute so an offline
Platform does not cost every run a full timeout.

Anything else means every capability is off: no link, `401`/`403`/`404`/`5xx`, a timeout, a body
for another organisation, an expired, foreign or unsigned cache. A capability is never assumed on.
`OPENSHARD_PLATFORM_SYNC=off` switches this read off too (no request leaves the machine); the
repository-level `platform: {sync: false}` governs sending receipts only.

Today `openshard sync` reads one capability: `advanced_osn` decides whether the bounded detail of an
older Openshard Native Receipt is sent with it.

## Organisation policy

`openshard control` reads the organisation's policy with the same link and key:

```
GET {endpoint}/v1/orgs/{organisation_id}/policy
```

The answer is `{organisation_id, version, hash, policy, updated_at}`. `policy` is either `null` (no
policy) or a closed `schema_version: 1` document with `models`, `budgets` and optional
`permissions`. Any other shape, a missing `sha256:` hash, a version below 1 or another
organisation's answer is refused. What each rule does is in `docs/agent-control.md`.

The hosted Receipt of an older Openshard Native run carries five bounded OSN control blocks: `agent_budgets`, `adaptive_routing`,
`supervisor_routing`, `capability_snapshot` and `organisation_policy`. The last one holds the
policy's version and hashes, never its rules. They sit beside `policy_decisions`, `approval_detail`
and `permissions`. All of these are `null` for Receipts Openshard did not control: hook-observed
external-agent sessions and historical imports.

## Not done, on purpose

- **Task grouping.** `task_id` (`task_` + UUIDv7, minted only by
  `openshard task new` and attached at record creation with `--task-id`)
  travels in the receipt exactly as stored, and is `null` for every
  Receipt that never declared one. The Platform stores and filters on it
  and never mints, infers or reconstructs one. Task views are a later
  step.
- **Prompt-derived task text.** `task_short` / `task_full` are scrubbed,
  bounded excerpts of the first prompt for hook-captured sessions, and
  are sent as Core exports them. Stripping them on ingest is a planned
  organisation-level Platform option.
- **Signatures.** `integrity` is Core's tamper-evidence verdict for the
  local record. The Platform stores the string and shows it. It is not a
  signature and proves nothing about who ran the session.
