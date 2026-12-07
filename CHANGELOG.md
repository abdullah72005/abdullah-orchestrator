# Changelog

All notable changes to Abdullah Orchestrator are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
uses [Semantic Versioning](https://semver.org/).

## [1.4.0] — 2026-12-07

**Release tag `v1.4.0`.** The public product version is `1.4.0`. Internal
identifiers are unchanged: supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. Existing `1.3.5` runs
remain readable.

### Added

- Typed recovery classes for quota, network, lost workers, report ingestion and
  deterministic failures. Quota waits honour a parsed reset time (Claude
  `resets …`/epoch text, Codex "try again in …") and otherwise re-probe on a
  bounded interval, up to `limits.max_quota_wait_hours` (default 48). Fast
  connection/DNS failures use a longer network backoff. Neither consumes the
  transient attempt budget.
- A streak-scoped recovery budget that resets after a successful attempt instead
  of expiring six hours after the first hiccup, and durable waits that survive
  laptop suspend and reboot.
- `worker_lost`: an attempt proven stopped with no recorded error is classified
  transient. A crash during a review, a decision, a supervisor verification
  check, the pre-dispatch inspection, or an Implementer whose partial edits can
  be adopted continues without an operator step. Anything else stops visibly.
- Automatic report repair, then one same-session re-ask, before a malformed
  report becomes a deterministic stop.
- A correction budget of 7 with one automatic diagnose → replan before the
  second exhaustion; the same candidate is never re-reviewed with an already
  exhausted verdict.
- Referenced brief files are copied into the run directory so the Architect
  reads the real document instead of a paraphrase.
- Crash survival at every stage of an automatic run. A proven-stopped
  pre-dispatch inspection or supervisor verification check resumes without a
  human step; interrupted verification re-runs are bounded at three consecutive
  attempts per batch candidate and then stop `blocked` with the reason. An
  Implementer killed mid-edit continues on top of its partial edits only when
  the attempt is a proven-stopped `worker_lost` with no completion/failure
  artifact and the run still holds the checkout lease; any other source
  mismatch keeps the existing conflict and refusal. The journal records
  `interrupted_writer_adopted`, the attempt and observed identities, and the
  retried Implementer is told to inspect and continue the partial work.
- A continuation owner that dies on an unexpected error now leaves a visible
  `blocked` (or `uncertain`, when an active attempt must still be reconciled)
  stop with the bounded reason and an `owner_failed` journal row instead of a
  run that stays `running` forever.
- `scripts/run_ci_suite.py`, a documented local command that runs the same
  three required jobs as `.github/workflows/tests.yml` (deterministic
  discovery, the required archived `scripts/tests_archive` modules and
  fallback authority), including the hermetic re-checks and the workflow's
  `PYTHONPATH`.
- `orchestrator.py watchdog [--once] [--interval SECONDS]`, a long-running
  process that restarts dead continuation owners of automatic, non-final runs.
  It holds a single instance lock, journals each restart as
  `owner_restarted_by_watchdog`, and never touches paused, blocked, final,
  cancelled or manual runs. `scripts/windows/install-watchdog.ps1` and
  `uninstall-watchdog.ps1` register or remove the per-user
  `AbdullahOrchestratorWatchdog` task (logon plus every 10 minutes; no time
  limit; run on battery; single instance).
- OpenCode V2 prompts travel on **stdin**, so large briefs are no longer capped
  by the 128 KiB single-argv limit. The context budget and its compaction still
  apply; V1 keeps its verified positional transport.

### Changed

- The quick recap no longer truncates its final `Next: <action>` line (or the
  preceding `Recovery:` line) in normal or uncertain states. This restores the
  four `test_v125_fallback_authority` cases and the recap's single next step.
- Helper dispatch instructions state a 6,000-character JSON report limit. A
  helper report that still exceeds the bounded handoff is kept as a clearly
  marked truncated projection of untrusted evidence instead of being discarded,
  and is journaled `helper_evidence_truncated`.
- `doctor` adds a non-blocking advisory when the effective OpenCode config does
  not set `"autoupdate": false`; it never refuses a run.
- Claude user, project and local `model`, `advisorModel` and `modelSettings`
  preferences no longer refuse a `host: claude` Architect stage. Preflight
  reports them as warnings because the explicit `--model`/`--effort` arguments
  outrank those scopes; managed settings keep refusing them, and every other
  billing/routing hazard is unchanged.
- Architect diagnose/accept guidance tells the model not to re-verify checkout,
  candidate hashes and command-log digests the supervisor already verified, and
  planner guidance asks for one coherent observable behaviour per batch.

### Removed

- `verification.command_policy.reject_shell_wrappers`. It had no effect after
  v1.3.5 admitted `bash -lc` regardless. Older configs that still contain it
  load and ignore it.

### Verified / unverified

- Fixtures cover stdin byte-exact delivery above 200 KB, resume and report
  re-ask on stdin, watchdog selection/journaling/single-instance behaviour, the
  Windows task definition, truncated helper evidence, the removed option and
  the doctor advisory. Crash fixtures (five SIGKILL scenarios for the
  Implementer, verification, inspection window, Reviewer and Architect decision,
  plus the owner-exception boundaries) drive the real owner and recover through
  `watchdog_tick()` or leave a visible stop. The CI-equivalent gate
  (`python3 scripts/run_ci_suite.py`) passed at `3cbd040` in a fresh
  Linux-filesystem clone with an ambient `ANTHROPIC_BASE_URL` exported:
  621 discovered tests (including the four restored parallel-writer lifecycle
  tests) plus one representative hermetic re-check, 14 restored-job test
  executions and 5 fallback-authority test executions, with 0 failures and
  0 errors in 951 s.
- Only fixtures and the Architect's one 2026-12-06 OpenCode V2 stdin transport
  probe were used. Live gates still open: the soak run on `host: claude`, the
  watchdog after `wsl --shutdown`, and real provider limit strings.

## [1.3.5] — 2026-12-06

**Release tag `v1.3.5`.** The public product version is `1.3.5`. Internal
identifiers are unchanged: supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. Existing `1.3.4` runs
remain readable.

### Changed

- Ordinary development commands are admitted by default. Planned package
  manager, test runner, repository script, shell wrapper and local development
  tool argv no longer depend on a positive recipe list to run. Malformed argv is
  refused with an actionable reason, and the actual executable/argv plus its
  classification are still recorded. Unconditional push, deploy,
  publish/release, network-CLI, broad-destructive and production operations still
  fail closed.
- The Implementer may read and edit a scoped project `.env`, install project
  dependencies, and manage local Docker/Compose services, builds and pulls.
  Operating-system package managers and `sudo` remain denied: project work does
  not authorize OS or unrelated checkout changes. Helpers and the independent
  Reviewer remain read-only; `.env` and other secret contents stay out of copied
  review evidence and user-facing status.
- `docker compose run --rm` is adapted to a foreground launch that keeps the
  one-off container long enough to attest it. Compose options are parsed
  separately from the inner argv, so an inner `-d` is preserved while an actual
  Compose detach request is refused before probing. After attestation the exact
  supervisor-labelled one-off container is removed; interrupted checks clean up
  by the unique attempt label, unrelated containers survive, and cleanup errors
  are recorded precisely.
- A `verification_only` attestation is revalidated immediately before checks.
  A changed but still attestable candidate is reattested and recorded with its
  previous hash; a different plan boundary or incomplete runtime manifest stops
  with the actual drift. An ordinary correction clears the stale attestation.
- Dotenv-derived values are redacted from exported review/status logs, argv and
  projection JSON while raw logs and digests remain in restricted supervisor
  evidence. Redacted projection logs carry their own hash, an explicit
  limitation and preserved exit-code/execution binding. Collection walks
  dot-directories and reports completeness; when a file/value/byte limit is
  reached or a file cannot be read, logs, argv and the authoritative record are
  omitted from the readable projection instead of exporting partially redacted
  text.
- Automatic OpenCode rebinding now requires a bounded live effective-profile
  probe of the exact changed binary, bound to the role, dialect and project.
  Failed or unavailable probes leave the old pin intact; unchanged executables
  do not run an extra probe.
- Plan preflight is reused immediately before implementation and reports
  executable/PATH and Docker prerequisites together. Local prerequisites are
  checked again at the point of use.
- A `verification_only` batch can attest an existing candidate and reach
  supervisor verification without dispatching an Implementer whose only job is a
  zero-edit report. The normal repair path still runs if verification fails.
- A compatible in-place OpenCode upgrade is accepted automatically when the
  executable location is unchanged, the adapter/profile still validates, and the
  exact provider/model/effort/billing/account bindings still match. Old and new
  executable evidence is recorded on the route. Material route or account changes
  still refuse. A same-selection route refresh may proceed when the standalone
  model catalogue is empty; authoritative unsupported metadata still refuses.

### Verified / unverified

- Disposable fixtures cover ordinary JavaScript/Python/repository checks, local
  Docker admission and adaptation, scoped `.env` access and projection secrecy,
  grouped preflight prerequisites, verification-only batches, compatible
  OpenCode upgrades, material route drift, failed effective permissions, stale
  evidence and competing-owner boundaries.
- Known limitations (non-blocking): on the incomplete-dotenv-collection path,
  `requirements.json` and non-check `batch.json` prose are exported without
  redaction because only command surfaces fail closed; a single-dash Compose
  option cluster with an attached value (for example `-wdev`) is conservatively
  refused as detach, so use the separate form (`-w dev`); and the full default
  discovery suite was not run to completion on the `/mnt/c` checkout.
- Live gates not run: the Ikhtarli saved-run rebind
  (`20261205T203356-775e4a5a`), a real Docker daemon, and the installed copy and
  client settings. Only focused fixtures and fake Docker were used.

## [1.3.4] — 2026-12-05

**Release tag `v1.3.4`.** The public product version is `1.3.4`. Internal
identifiers are unchanged: supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. This release includes
the v1.3.3 worker-concurrency changes and the v1.3.4 Claude compatibility fixes.

### Fixed

- Claude setup reports endpoint configuration and connection health separately.
  Only an explicit trusted positive current status proves a connection; negative
  indicators (including status symbols), stale/uncertain text, and conflicting
  current statuses from text or structured fields are never reported as
  connected. `Not healthy`, `✘ Connected`,
  `Unknown (last known: connected)`, `No longer connected`, and a
  `Failed to connect` plus `Health: Connected` conflict are covered. Older CLI
  output that omits health is unknown, malformed or missing identity is an
  inspection error rather than proof of absence, and installer-facing output
  uses a fixed bounded summary instead of raw host diagnostics. Credential-like
  diagnostic content, malformed URLs and formatted authorization values are
  redacted or omitted. A failed connection with the same endpoint still counts
  as a correctly configured registration.
- Repair preserves user-owned MCP environment such as `ABDULLAH_STATE_DIR`,
  overlays only installer-owned values, and keeps the pre-repair environment
  when the registration CLI replaces the server entry. Re-registering without
  `ABDULLAH_CLAUDE_BIN` returns to PATH discovery and removes the stale managed
  override. Malformed existing host JSON fails before writes or backups.
- One explicit `ABDULLAH_CLAUDE_BIN` absolute executable is shared by the
  installer, the manual command it emits, doctor/preflight and Architect
  launch. Invalid overrides fail clearly; PATH discovery is unchanged when
  unset.
- Native Windows Claude registration is refused before links, settings,
  backups or MCP entries are created, with WSL guidance.
- Claude Architect/Implementer launches use `--strict-mcp-config` with a
  supervisor-generated minimal MCP configuration, excluding the controlling
  Orchestrator and unrelated inherited servers. The Architect's registered
  read-only LeanCTX evidence server is preserved with run-confined read roots;
  an absent, malformed or unusable optional evidence store yields a valid empty
  strict configuration and does not abort the launch. Launches without an
  evidence root skip the optional store lookup entirely. This is
  application-level isolation, not an OS sandbox.
- Preflight refuses a Claude route that requests `bypassPermissions` when a
  local setting explicitly sets
  `permissions.disableBypassPermissionsMode: "disable"`, with a typed reason
  before spending the stage. Unobservable managed/account policy is reported as
  unverified, and a runtime policy refusal is surfaced rather than retried in
  another mode.
- MCP refuses run-mutating and continuation-owner-acquiring calls from marked
  dispatched workers before admission or mutation, including regular,
  asynchronous and batched dispatch.

### Verified / unverified

- Disposable fixtures cover installer health states, repair environment
  preservation, native-Windows zero-write refusal, executable override and
  preflight, strict Claude command shape and marked-worker refusal. Interactive
  Claude/Code trials, Desktop WSL Code progress/observer behavior,
  cancellation and reattach remain unverified.

## [1.3.3] — candidate

- Substantial, explicitly separable Implementer and independent Reviewer stages
  can dispatch two to five supervisor-owned read-only analysis helpers. The lead retains the final
  candidate or verdict, and the supervisor verifies the candidate.
- Helper dispatch uses the role's route and a confined read-only projection;
  writer permissions and the existing authorized writer ceiling remain separate.
- Desktop announcement checking accepts a model-only actor when the same
  announcement supplies a sourced matching model and effort.
- Interactive host trials were skipped at the operator's request; this candidate
  is not a published release.

## [1.3.2] — 2026-12-04

**Release tag `v1.3.2`.** The public product version is `1.3.2`. Internal
identifiers are unchanged: supervisor protocol `3.1.0`, state/config schema
`3`, worker report contract `2` and verification evidence `2`.

### Fixed

- A proven-stopped transient Reviewer reset is described as an ordinary MCP
  resume and retries only the Reviewer with the passing verification preserved.
  Legacy generic reconcile copy is presented truthfully without rewriting
  historical state; genuine operator, source, deterministic and exhausted
  budget gates keep their behavior.
- Review admission applies the same freshness/integrity predicate acceptance
  uses before a Reviewer is reserved or launched. An authorized same-selection
  Reviewer refresh that advances the authority epoch now rewinds to fresh
  verification before review.
- Acceptance and integration validate the complete evidence predicate before
  the Architect is dispatched, while retaining the post-dispatch drift check.
  This prevents a long acceptance attempt from returning to verification after
  a paid model call.
- Stage status reports durable verification check progress (including the
  interval after the final check), and stage/status/wait expose an ordered,
  identity-bound `progress` projection with announcement, activity, milestone
  and outcome events for bounded replay and deduplication.
- An evidence rewind is reported as a skipped stage (`outcome: rewound`), not a
  completed review, with zero launches and the saved next step. Terminal check
  totals stay visible for the exact verification attempt, event identities
  match across journal/stage/status/wait/replay, and worker/provider prose is
  excluded from the canonical progress surface.
- Legacy reconcile copy with structured suffixes normalizes consistently, and a
  positively identified transient retry reports ordinary MCP resume across
  status, stage, recap and recovery classification. Genuine prose-only
  authorization stops remain.
- Review admission separates eligible authority-epoch/executable drift from
  missing, out-of-run, foreign and digest-invalid evidence. Classified custody
  failures block with repair guidance instead of triggering automatic checks.
- The v1.3.2 Desktop fixture is executable for A/B/C supervisor verification and
  records setup stages separately from Desktop-controlled calls. Its verifier
  derives completion, attempts, durations, C recovery and verification
  continuity from the durable state/journal rather than rewriting the setup
  summary, binds every Desktop call to its journal attempt and typed result, and
  rejects early exits, cross-attempt waits, empty/unrelated journals, missing
  announcements/outcomes and fabricated C recovery.
- Evidence eligibility now comes from structured assessment codes, not filename
  or diagnostic substrings. Out-of-run/log custody, foreign, missing and
  modified records block at review, acceptance and integration before any
  automatic check or model start; epoch/executable drift remains eligible.
- A status or exact wait during the disposition-before-journal commit window
  reports the typed rewind/refusal without error. Announcement/terminal IDs and
  safe outcome fields survive journal rotation and anchor/ownership fallback;
  acceptance and integration rewinds carry their own phase disposition, and a
  post-model invalidation is distinct from a zero-launch rewind.
- Integration validates each earlier accepted record against the position and
  candidate where it was accepted. A legitimate superseded batch is ineligible
  for reuse and runs one fresh integration pass, while missing, foreign,
  out-of-run or modified historical records and logs still block before checks
  or a model call.
- The Desktop verifier treats actor, route, normalized outcome and next action
  as independent operator-observed facts. It binds C's provider-classified
  Reviewer failure, exact-job reconciliation, ordinary resume, later retry and
  acceptance in durable order, and proves checks did not restart.
- Late invalidation reports recorded model participation truthfully instead of
  "zero launches"; early refusals/rewinds stay zero-launch and integration or
  check-only invalidation is labelled separately in stage, status and exact wait.
- Normal runs are automatic by default with one detached per-run continuation
  owner. It survives a Desktop turn ending, MCP disconnect and a fresh chat,
  supports `orchestrator_attach`, and applies a persisted five-attempt,
  cooldown-bounded, six-hour transient recovery policy without inferring a new
  route or paid escalation. Explicit foreground runs remain available.
- The shipped `limits.max_corrections_per_batch` default is now `10`. Correction
  waves one through ten can proceed; the eleventh persists the exhausted budget
  without starting another correction. Provider retries use their own ledger.

### Evidence

Supervisor and focused regressions are recorded for this release. The
Windows Codex Desktop gate is **NOT_ASSESSED**: the implementer environment
cannot drive the Desktop surface. The v1.3.2 fixture, verifier and operator
steps are in
[docs/release-evidence/coordinator-desktop-v1.3.2/README.md](docs/release-evidence/coordinator-desktop-v1.3.2/README.md).
Do not treat CLI or synthetic traces as Desktop acceptance.

## [1.3.1] — 2026-12-03

**Release tag `v1.3.1`.** The public product version is `1.3.1`. Internal
identifiers are unchanged: supervisor protocol `3.1.0`,
state/config schema `3`, worker report contract `2` and verification evidence
`2`. Sanitized Codex CLI coordinator evidence is recorded in
[docs/release-evidence/coordinator-pending-v1.3.1/README.md](docs/release-evidence/coordinator-pending-v1.3.1/README.md).
A disposable Windows Desktop fixture and its operator steps are in
[docs/release-evidence/coordinator-desktop-v1.3.1/README.md](docs/release-evidence/coordinator-desktop-v1.3.1/README.md).
Windows Desktop trials were skipped for this release. Same-turn continuation on
that host remains unverified.

### Migration safety

- Explicit migration now applies the same local-route endpoint prerequisite as
  dispatch. A recorded primary or fallback billed as `local` without an observed
  `endpoint_sha256` refuses the whole migration before state, journal or backup
  is written, naming the role and slot. A provable local route still requires its
  explicit grant at dispatch.
- Migration continues to prove each OpenCode worker slot from the same successful
  observation dispatch uses, save the redacted binding, and refuse unprovable or
  route-integrity-failing routes atomically.

### Controlling turn continuity

- Added a read-only, bounded `orchestrator_wait` (MCP and CLI) for a reattached
  turn: it is attempt-scoped, never dispatches or consumes a result, and returns
  `next_action: orchestrator_wait` while the exact attempt is live. The
  coordinator keeps waiting on the existing foreground invocation when the host
  supports it. A second stage call is never a wait primitive.
- The coordinator keeps waiting on the same foreground worker invocation when a
  host yields a pending wait, and follows read-only durable status in the same
  turn when that exact invocation can no longer be joined. It advances from the
  saved `next_action` through verification, review and acceptance instead of
  ending the turn while authorized work or a live owned attempt remains.
- A long attempt that finished after its `stage_start` rotated out of the bounded
  journal tail now pairs the durable anchor with its exact `stage_end` and returns
  the real outcome and next action. The committed terminal is also kept beside the
  anchor so later events cannot make the finished attempt look live again; a
  newer attempt and a foreign late end are unaffected.

### Long-running OpenCode evidence

- Status and progress expose supervisor lifecycle age separately from the latest
  valid worker-stream event, both advisory. A durable attempt anchor preserves the
  exact attempt and worker across heartbeat-driven journal-tail rotation for the
  whole configured budget. Each event's timestamp and session are bound together;
  foreign, missing or future times never claim freshness, and age-only changes
  coalesce while fresh events remain prompt.
- The 45-minute marker, missing todo, old supervisor timestamp, quiet output or
  absent inline progress cannot stop a healthy attempt; configured caps,
  cancellation, containment and terminal report validation are unchanged.
- Stop diagnostics distinguish explicit interrupt, host cancellation or
  disconnect, elapsed deadline and provider error only from the exact attempt and
  job that produced them. A prior job cannot label a current attempt, and a
  malformed optional receipt cannot suppress the matching `stage_end`. Unexplained
  exits stay unattributed.
- Terminal ownership is one durable transition. A durable admission marker is
  cleared by the same state save that precedes `stage_end`, so an old anchor and a
  live supervisor PID can never resurrect a finished attempt. Exceptional
  finalization publishes a minimal identity-bound terminal independently of the
  workflow-state save and the optional anchor projection, so an unexpected
  exception keeps its journaled error after rotation without persisting partial
  workflow state. If the optional projections cannot be recovered, status and
  `orchestrator_wait` derive from bounded state evidence; unrecoverable state
  surfaces `terminal_source: unavailable` with `recovery_required` and stays out
  of the live-wait path.
- The Desktop trace verifier rejects a single-yield Scenario A without blocking
  proof, cross-turn or wrong-attempt waits, early turn exits, extra user
  continuation, a missing exact-attempt terminal result in B, and any final
  answer before saved acceptance. Supervisor verification and Desktop acceptance
  remain separate verdicts.

## [1.3.0] — 2026-12-01

**Published as the `v1.3` tag and GitHub Release, and on `main`.** The changelog
section tracks `PRODUCT_VERSION` `1.3.0`; the public release label is `v1.3`.
Internal identifiers
are unchanged except source identity provenance, which advances to `4` because
file mode, index flags, submodules and checkout-local excludes now participate
in the signature: supervisor protocol `3.1.0`, state/config schema `3`, worker
report contract `2`, verification evidence `2`.

Release evidence is recorded in
[docs/release-evidence/v1.3.0/README.md](docs/release-evidence/v1.3.0/README.md).

### Consent and continuation

- Plan consent and imported handoffs now require the protected interactive
  operator confirmation bound to the displayed proposal
  (`approve-plan:<run>:<digest>`); `orchestrator_consult` records discussion only
  and cannot manufacture consent. Approvals bind the run, checkout, lease,
  approval kind, proposal digest, revision and amendment epoch, and are rechecked
  at every admission path; stale, replayed, bare run-id and legacy/unbound
  confirmations are refused. Existing unconfirmed handoffs stay gated.
- One typed admission decision (`decision_view`) drives stage, status, recap,
  preview and recovery with stable reason codes and prerequisites, recomputed
  under the run lock before dispatch.
- A versioned retry ledger reserves each attempt atomically, allows at most one
  automatic redispatch for a proven-stopped transient failure, gives
  deterministic failures none, and cannot be reset by polling, resume, a new job
  ID or changed wording. Exhaustion blocks before acceptance.

### Custody and durable state

- Process identity records the boot ID; signalling fails closed for legacy,
  reused, stale-session or marker-only identities, and containment-uncertain
  survivors are reported instead of killed.
- Checkout lease and run locks use bounded typed contention with same-thread
  nested acquisition detection; adoption and recovery reload under the run lock,
  and conflict lookup reuses persisted identity instead of unbounded Git scans.
- State saves keep a validated previous generation, expose corrupt runs in
  listings, serialize journal writes across processes, fail early on filesystems
  without the required semantics, and use owner-only modes from first write.
- Worktree cleanup is scoped to run-owned, stopped, accounted-for lanes and
  never prunes unrelated registrations.

### Verification and private data

- Verification uses positive, argument-aware local recipes; push, deploy,
  publish, installation, network writes and broad destructive actions are
  hard-denied independently of exceptions, and executable identity is checked at
  admission and spawn.
- Source identity covers file mode, index-flagged files, submodules and
  checkout-local excludes; explicit narrow disposable outputs stay stable, and a
  disabled heuristic reports incomplete declared-only provenance.
- Docker evidence binds the actual image identity and rejects
  attestation-breaking overrides; acceptance refuses unproven or fabricated
  mappings.
- Read-only OpenCode profiles deny secret reads, greps and globs in both
  dialects, and dispatch refuses a profile that cannot enforce the boundary.
- Credential-bearing URL query fields and proxy credentials are scrubbed from
  diagnostics, routing material and installer output.

### Transport, routes and reporting

- Transport failures distinguish the byte/argv ceiling from the character limit
  and never recommend raising a smaller ceiling.
- Report free text is bounded; unresolved findings reach the correction context
  with stable `finding-N` IDs and checkout-relative paths; all model/report/
  repository text is delimited as untrusted data; ambiguous duplicate report
  objects are refused.
- Structured adapter auth/permission errors are classified distinctly, stderr is
  diagnostic-only, the validated absolute executable is launched, auto-update
  and implicit fetching are disabled, and an unexpected session never replays
  uncertain work.
- Route binding ignores cosmetic config changes and unrelated providers while
  still blocking real drift, with a redacted diff and an explicit refresh
  prerequisite; stale fallback display is retired.
- Completed recaps drop resolved items, and MCP progress coalesces elapsed-only
  updates into a bounded heartbeat.

### MCP, installer and release evidence

- MCP stdio is UTF-8 independent of locale, negotiates only tested revisions,
  rejects malformed frames and batches with the correct JSON-RPC error, never
  replies to notifications, prevents request-ID collisions and cancels only the
  matching attempt; cleanup runs from a `finally` path and stops only admitted
  work.
- `serverInfo.version` reports the supervisor version and `productVersion`
  separately.
- The installer honors `ABDULLAH_CONFIG`, verifies the Codex entry twice, reports
  the supported seconds-based timeout remediation and keeps Antigravity's manual
  fallback when its target is ambiguous.

### Verification limits

- The end-to-end acceptance fixture is offline and uses synthetic providers; it
  does not certify live unattended production, paid routes, deployment, real
  Docker image pulls or host-mediated MCP elicitation (unsupported).
- Windows desktop, live Codex/Claude/Antigravity binaries and DrvFs journal
  semantics are documented release-evidence limits, not claims from this batch.
- The default deterministic suite is **600 tests (~18m serial)** after the
  mandatory-coverage corrections. Release-era, audit-probe and superseded TDD
  modules still live in `scripts/tests_archive/`, but the full pre-reduction
  `test_v121_parallel_writers.py` (25 tests), the parallel runner (34) and the
  structured-output schema suite (21) are back in default discovery. Required CI
  keeps the correction/reconnect lifecycle and quiet Implementer in a `restored`
  job and the v1.2.5 paid-route fallback contract in a `fallback-authority` job.
  See `scripts/tests/README.md` for the coverage map.
- A bounded-parallel request on the maintainer WSL host fell back to serial
  (`workers: 1`) because Windows host-memory headroom was unavailable. CI runs
  the required suites serially; a true two-worker run is still an open local
  limit, not a claimed result.

## [1.2.5] — 2026-12-01

**Published on `main`; not yet tagged or published as a GitHub Release.** The
repair was Architect-approved at
`20d60b6bb4cb59c4a2fd671f7ee1825bcd8a2e2f` (`20d60b6`). Public product version is
`1.2.5`. Internal identifiers are unchanged: supervisor protocol `3.1.0`,
state/config schema `3`, worker report contract `2`, verification evidence `2`.

- Bind a displayed preflight refusal to the attempt that produced it instead of
  a bounded-tail legacy fallback, keep older refusals as audit evidence, and
  align recap and launch continuity with the current attempt-aware action.
  Attribute a legacy refusal only while the paused state still names the same
  reason, and treat a preflight rejection missing from the bounded journal tail
  as absence of evidence rather than a current blocker.
- Keep the controlling chat in one turn through routine stages: after every
  stage or status result, send the milestone in commentary and take the saved
  `next_action` in the same turn. Reattach after a host-ended turn with
  `orchestrator_runs` then `orchestrator_status` and follow the returned action;
  routine corrections, verification, review and acceptance are not approval
  requests, and a genuine gate names the exact protected action and preserved
  boundary.
- Recover saved routes. Diagnose an unbound or stale OpenCode route as a
  `route_binding` recovery step, not an impossible `authorize-route` grant, and
  carry the exact binding preview to the bounded status line and structured
  payload. Recognize the durable v1.2.4 route-refusal shape with corroborating
  migration or refresh evidence and offer one guarded Resume instead of a stale
  blocker.
- Include the CLI's typed `--confirm` (and any required attestation input) in
  advertised route grants, and re-evaluate persisted evidence so a recorded
  grant advances to one guarded Resume instead of repeating the grant.
- Give a route-pin refusal a stable `route_pin_mismatch` identity bound to its
  attempt, role, rejected/observed pins and artifact; a later migration or
  refresh makes it historical across status, stage and recap.
- Permit read-only `switch-role` preview with the sensitive flag off and a
  command-scoped `--refresh-binding` opt-in for same provider/model/effort/
  billing rebinds under the existing interactive confirmation and backup. A
  `--fallback` refresh targets only the persisted fallback slot and preserves
  the primary route and its grants.
- Recover saved fallbacks. Bind fallback approval and fallback-only grants to a
  durable per-role generation bumped by every changed fallback binding, so a
  refresh back to byte-identical material cannot revive earlier authority while
  the primary route and unrelated role grants stay valid. Resolve host and
  worker fallback material from one authoritative saved slot across status,
  preflight, viability and dispatch; an absent saved slot or role pin becomes a
  configuration prerequisite before any primary preflight or launch, including
  when a caller supplies nested fallback material. Keep retired approval and
  grant records auditable and unconsumed, and advertise the exact role-scoped
  `approve-worker-fallback` command and matching fallback grant.

**Verification:** focused v1.2.5 checks cover attempt-bound Reviewer and
preflight refusals, continuation and reattachment, legacy route recovery,
saved-route and fallback selection, generation-bound fallback authority,
missing-slot admission, grant-slot separation and the combined recovery
lifecycle. A scripted fixture reached an **approved** Architect verdict with
**zero "continue" messages**. Ordinary Codex desktop acceptance with the normally
installed v1.2.5 skill remains open; CLI, direct MCP and scripted fixtures
establish supervisor behavior only. No tests were rerun for the release metadata
alone.

## [1.2.4] — 2026-11-29

**Published as the `v1.2.4` tag and GitHub Release, and on `main`.** The repair
was Architect-approved at `c8ecb1f3e640bc42028395504963bcf6f9816ce8` (`c8ecb1f`).
Public product version is `1.2.4`. Internal identifiers are unchanged: supervisor
protocol `3.1.0`, state/config schema `3`, worker report contract `2`,
verification evidence `2`.

- Keep one controlling chat in the same turn through routine stages, including
  a bounded Architect correction, and hand back only on a terminal run, an
  explicit stop or a concrete blocker requiring the user.
- Align `orchestrator_status`, stage and resume on one current continuation
  action: a proven live admission before job creation, a queued/dispatched job
  with a live attempt, a running model and a live supervisor check are observed
  rather than redispatched. Explicit uncertainty still requires reconciliation.
- Add a bounded `status_line` with the actor, provider and exact model, effort,
  batch, lifecycle and elapsed time, the current task (including the recorded
  Implementer correction), last observed activity and next step. It is additive
  and read-only; a semantic `revision` lets a quiet identical poll stay silent.
- Document stage outcome versus run status and the status-line contract in
  `references/contracts.md`.

**Verification:** focused v1.2.4 status tests plus a disposable single-batch MCP
run (Reviewer → Architect `changes_required` → held Implementer correction →
fresh verification → fresh Reviewer → Architect approval). Evidence and any
remaining rendered-chat limitation are recorded in the implementation handoff.

## [1.2.3] — 2026-11-28

**Published as the `v1.2.3` tag and GitHub Release, and on `main`.** The repair
was reviewed at `8ee50d33c943af58c4b361b1794c694284ed0d31` (`8ee50d3`). Internal
identifiers are unchanged: supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2`, verification evidence `2`.

- Keep detailed Reviewer verification evidence behind digest-bound references
  and retain inline check outcomes within the dispatch byte budget.
- Keep observing live Implementers through periods without new activity and
  show the last recorded activity while waiting for their report.
- Report the live server's public product version in deterministic status.

**Verification:** twelve independent focused checks passed at `8ee50d3`. The
exact wrapped Reviewer request dropped from **131,124 to 42,230 bytes** against a
**130,048-byte** limit, with zero model launches in replay. The quiet-worker
simulation completed with one dispatch and zero interrupts. No tests were rerun
for publication. A live coordinator trial remains open.

## [1.2.2] — 2026-11-28

**Published as the `v1.2.2` tag and GitHub Release, and on `main`.** Adds opt-in
Antigravity, automatic plan progression
with in-chat consultation, model controls, compact Reviewer packets,
attempt-aware progress, and opt-in parallel tests bounded to two workers and four
logical CPUs. The code was Architect-approved at
`b6b01eafa8f976b30ef16bb78ea7c1d564b68926` (`b6b01ea`). Internal identifiers are
unchanged: supervisor protocol `3.1.0`, state/config schema `3`, worker report
contract `2`, verification evidence `2`.

Antigravity CLI and Windows desktop support is **fixture-tested with
authenticated live acceptance pending**: `agy` was absent from the validation
shell, so both mandatory live surfaces remain open blockers. The native Reviewer
handoff also needs eligible, authority-bound verification evidence before a live
dispatch.

### Added

- Opt-in third controlling host `antigravity` through configuration, CLI/MCP
  schemas, doctor, route resolution, billing preflight, skill discovery,
  progress, cancellation and recovery. Existing Codex/Claude configs stay valid
  without an `architect.antigravity` entry; doctor/adapters never fall through to
  Claude behavior.
- Separately guarded `agy` Architect dispatch: installed-help capability gate,
  stdin-only UTF-8 transport for large Arabic prompts, terminal structured report
  with session identity, and rejection of incomplete streams, conflicting
  results, wrong sessions, permission-denied work and unsupported model/effort.
- Conflict-safe Antigravity setup: explicit-path settings merge that preserves
  unrelated servers, backs up first, is idempotent, and rejects missing, invalid
  or conflicting files. A validated finite server-timeout bound above the
  whole-stage budget (insufficient/non-finite bounds refused) and a
  `--setup-desktop` WSL identity/launch report with explicit blockers.
- Configure-models entry point (`orchestrator_models` / `orchestrator.py models`)
  for every role and host, separating the host-managed conversation model from
  the dispatched Architect. Validated future-run default changes use the
  human-only, atomic, backup-first `set-default` preview/apply with typed
  confirmation, High Architect enforcement and explicit billing acknowledgment;
  existing run pins and evidence are untouched.
- Automatic plan admission/progression supervisor policy across hosts. Explicit
  consultation answers are recorded from the controlling conversation via
  `orchestrator_consult`; material replies create versioned amendments, stale
  replies are rejected, and no terminal approval command is needed for an
  unchanged proposal.
- Run-scoped routine-check exceptions bound to run, checkout, plan revision and
  exact argv, with recorded provenance and executable revalidation. Shared config
  and other saved runs are unaffected; paid/destructive/credential/external
  actions are never authorized. A manual `authorize-check` is human-only and
  refuses a model-owned worker context.
- Dispatched workers carry `ABDULLAH_AGENT_CONTEXT` (Architect also
  `ABDULLAH_PARENT_JOB`); `create_run` refuses recursive supervisor dispatch
  before reading config or writing state.
- One startup/status/follow-viewer execution-environment line derived from the
  supervisor process (Ubuntu/WSL2 only when detected; real project path).

### Changed

- Foreground progress is bound to the admitted attempt and its real launch
  evidence rather than a run-wide rejection or a cleared `active_job`. A stale
  preflight rejection cannot mask a newer running worker or claim a newly
  admitted retry that has yet to create its job, a persisted process identity
  keeps a launched failure visible after cleanup, and a bare spawn
  `failure.json` is not launch proof. A persisted check is observed only when
  its recorded process identity is proven live or the stage owner is active; an
  expired or unproven check owner is blocked for reconciliation. MCP progress
  protects the compact launch/status statement, blocker code, actor, next action
  and elapsed time within its existing 240-character bound, and the plain
  viewer refreshes on check or launch changes.
- The opt-in bounded parallel test runner (`scripts/run_tests_parallel.py`) keeps
  serial execution as the default, partitions a large selection by module so
  fixtures stay intact (including the three suites from the earlier concurrency
  incident), accounts for every unique selected test exactly once, and limits two
  workers to four logical CPUs in aggregate at lower priority; command-line
  overrides can only tighten those bounds. The planned affinity/priority prefix
  for every worker and, under WSL, Windows-host memory headroom are proved before
  parallel work starts; the memory floor can only be raised. It falls back to
  serial when a proof fails, guest memory is unprovable or tight, or host
  headroom is unavailable. Each group's counts and per-test outcomes come from
  its own `TestResult` sidecar, so nested suites or printed summaries cannot
  change accounting; class/module skips cover only their own tests. It also
  deduplicates imported discovery aliases (refusing conflicting ids), classifies
  signal-terminated workers as interrupted rather than failed, stops and proves
  containment of each group's whole process tree (including descendants that
  outlive the leader), fingerprints tracked changes and untracked source bytes
  before and after the run, labels dirty or changing runs as local diagnostics,
  and reports exact commands, logs, digests, worker/CPU limits, cancelled and
  unproven groups and aggregate counts.
- The Reviewer packet proof now runs through the real renderer and OpenCode
  argv/transport preparation with spawn intercepted in a linked worktree. It
  re-reads every manifest file, delta/index, referenced hunk, raw verification
  record and complete log through the effective confined Reviewer path, and
  refuses a corrupted index, hunk, record or log at the dispatch boundary. The
  representative three-check packet is explicitly not authority-bound
  saved-run verification.
- The Reviewer handoff no longer inlines bulk delta-index file/hunk entries,
  which could exceed OpenCode's argv UTF-8 byte budget. It now carries a
  validated digest-bound reference (readable index path, projection/root and
  run/batch/plan/candidate/verification bindings, file count, canonical content
  hash) while the complete index and hunks stay in the read-only projection.
  Missing, altered, symlinked, escaping or mismatched references block before
  Reviewer launch; a large-index regression renders through the real OpenCode
  route.
- Reviewer check-log handoff is now a concise 300-character excerpt beside the
  recorded argv, exit code, `log_path`, `log_sha256` and `log_bytes`. Complete
  check logs are copied byte-for-byte into the manifest-bound read-only review
  projection, so the projection copy re-hashes to the recorded digest. A
  many-log regression renders through the real OpenCode UTF-8 route preparation
  and proves the prompt stays below the 129,501-byte argv limit while omitted
  log text remains readable and digest-bound.
- Plan approval is no longer required for risk, complexity or writer count;
  design consultation is opt-in only.
- `status`, `stage` and `resume` expose a bounded progression/recovery view and
  the same recorded next action.
- The free-route guard is owned by route policy: an authorized free route now
  clears any inherited `OPENCODE_DISABLE_FREE_MODELS` instead of depending on
  the caller's environment. Deterministic tests clear inherited agent markers so
  operator-only boundaries and free-route behavior are asserted against policy,
  not the shell that launched the suite.

### Verification

- Full discovery at `7ec3d4a`: **1,399 tests, 10 skipped, OK**, 2,474.80 s on
  Python 3.10.12, clean tree.
- Final focused checks at `b6b01ea`: **34 parallel-runner tests** and
  **4 CLI-relative selection tests**, both OK.
- The full suite was not rerun at `b6b01ea`; the earlier result is not claimed as
  a `b6b01ea` run. This publication commit changes only the public version
  constant, its assertions and documentation.

### Limitations

- No authenticated Antigravity CLI or desktop acceptance; desktop >180 s stage,
  rendering, interruption, reconnect and resume are unverified.
- The native Reviewer handoff has no eligible authority-bound verification
  record for the repaired candidate; a live Reviewer dispatch remains blocked.
- Deterministic three-host, transport, setup, consultation, authorization,
  progression, recovery and environment tests are fixture-based.
- The full discovery belongs to `7ec3d4a`; only focused checks were rerun at
  `b6b01ea`.

## [1.2.1] — 2026-11-25

**Local release candidate.** Batch 01 of the v1.2.1 phase adds supervisor-bound
verification reuse, bounded stage progress, opt-in parallel writers, explicit
skill routing and grouped permission preflight. Internal identifiers are
unchanged: supervisor protocol `3.1.0`, state/config schema `3`, worker report
contract `2`, verification evidence `2`. The accepted candidate gate and its
limits are recorded in
[docs/release-evidence/verified-parallel-orchestration/](docs/release-evidence/verified-parallel-orchestration/README.md).

### Added

- Final acceptance and feature integration reuse the formal `verify` stage's
  supervisor-owned evidence instead of re-running the same required ordered argv
  when plan/revision/amendment epochs, source, runtime inputs, environment,
  toolchain, configuration, command policy, containment and command-log digests
  still match. Explicit repeat/freshness requirements, changed source, tampering
  or uncovered final checks execute again; worker prose and local test claims
  are never authority.
- Bounded stage progress now covers Architect, Explorer, each writer, checks,
  integration and resumed stages. OpenCode 2.x nested
  `part.state.status: completed` tool completions are recognized as
  worker-reported milestones; tool starts are not. A bounded milestone replay is
  included in stage payloads for hosts without inline rendering. Quiet-stage
  heartbeats are coalesced; the 45-minute marker is informational only.
- Opt-in `max_parallel_writers: 1..3` start permission and optional per-batch
  `writers` assignments. Writers run in isolated worktrees on one pinned clean
  base with persisted lane artifacts, supervisor-validated ownership, binary
  patches, scratch dry integration, durable before/after identities, no double
  apply, preserved failed lanes, single-writer recovery and one fresh Reviewer
  on the combined canonical candidate. Dirty or unreproducible bases select one
  writer with a durable reason.
- Explicit role/writer skill routing with bounded roots, immutable content
  digests, deterministic bundle aliases, copied run artifacts, prompt injection
  with supervisor precedence and persistence across retry/recovery/review.
  Missing, ambiguous, changed or unsafe skills fail visibly.
- Grouped startup/plan permission preflight for routes and billing, skill tools,
  approved check argv policy and parallel prerequisites. Recognized unexpected
  structured permission/credential prompts persist a bounded sanitized blocked
  record (role, assignment, action, reason, resume step), contain active lanes
  and resume from the preserved boundary without repeating completed work.
- A completed CLI exit is no longer treated as completed work: only a `complete`
  writer report may authorize a patch. Valid `blocked` reports preserve the
  partial worktree/patch and exact report without entering the candidate;
  `needs_architect` carries its original question, evidence and unknowns into
  strong diagnosis. Completed siblings are reused, not redispatched.
- Parallel lane intent, attempt identity and run/plan/revision/epoch/batch/
  assignment/base provenance are durable before launch. Resume consults the
  integration record and admitted lanes before the ordinary clean-base decision,
  reuses results produced before parent reconciliation, retries only incomplete
  lanes, and treats unreadable/foreign records as a visible blocker.
- Integration is bound to the exact all-writer set and tree/index identity
  (including file mode and index state). A completed apply advances directly to
  verification without another writer; a mismatched index or partial apply
  blocks before any model dispatch.
- Grouped preflight now uses the actual route/role policy (default host
  subscription and OpenCode Go need no new grant), checks route/check executables
  under the scrubbed environment and role-specific skill tool availability, and
  gates plan approval/resume. Parallel fan-out refuses to launch when the run's
  grant ledger cannot cover the admitted set.
- Worker and supervisor-check loops observe recognized prompt signals while
  execution is active, stop the exact process ahead of the normal deadline,
  propagate a shared pause to sibling lanes and record an unknown cause honestly.
- Final acceptance revalidates the complete record, plan/epoch binding, every
  command log, command policy, containment and any derived reuse record's
  original records/logs after the Architect returns. The exact hashed bytes are
  parsed, removed/replaced logs are detected, and multi-batch repeat policy is
  honored at integration.
- Parallel transactions now admit one canonical source identity (HEAD plus exact
  tree/index provenance) that is reused across resume and checked before every
  lane launch, promotion and apply. An operator commit or unexpected
  index/worktree change preserves every lane and blocks for explicit
  reconciliation; completed lanes are reused after the admitted base is restored.
- Full integration records are bound to the exact approved writer set and
  transaction intent. A sibling-only failure apply is recorded as
  `sibling_recovery` and can never authorize verification; the single-writer
  fallback intent is saved before the apply so a crash window cannot expose a
  partial candidate.
- Lane cleanup, escalation, fallback and retry now inspect durable execution
  identity for every admitted lane, including lanes labelled failed. Uncertain
  old execution blocks resume and replacement launch until proven stopped.
- Permission records now persist only bounded prompt classes, safe action
  identifiers and fixed reasons; structured private text and adjacent plaintext
  excerpts never reach state, journal, status or recap. Plaintext detection
  requires prompt-shaped lines and normal test output is not authority.
- Reviewer admission validates the formal record and recorded command-log digests
  before assembling the packet, and post-decision acceptance revalidates every
  evidence record used by the Architect decision, including a formal record
  alongside an explicit-repeat final record.
- Parallel authority is reserved one unit per admitted lane before any model
  dispatch, with idempotent lane replay and release for launches never attempted.
  Resume preflight blocks only pending-stage requirements and self-reports the
  full-grant remedy.
- Skill required tools are bound to the effective per-role adapter profile,
  including OpenCode Implementer subagent/network deny rules, and missing pinned
  artifacts are surfaced before the affected pending dispatch.

### Changed

- `call_model` supports an isolated execution-slot control directory and
  per-lane state persistence while keeping the parent grant ledger authoritative.
- Plan structured-output schema adds required nullable `repeat_checks` and
  `writers` fields and validates writer ownership before dispatch.

### Documentation

- README, configuration reference and `scripts/config.example.json` document
  evidence reuse/invalidation, heartbeat/replay, parallel-writer limits and
  fallback behavior, explicit skill routing, permission preflight and blocked
  recovery, compatibility and the fixture/live-rendering distinction.

### Chat reporting (post-v1.2.0)

### Added

- One short before/after line in the controlling chat for every stage: role,
  effective model and effort, batch or scope, task and expected output before the
  call; outcome, measured elapsed time and next action after it.
- Bounded `plan_view` on the planning result and `orchestrator_status`: revision
  and approval state, summary rationale, main invariants, and up to eight batches
  with title, goal, up to four acceptance criteria, risk and verification
  purpose. Omitted counts and a developer-recap reference point to the full
  durable plan; raw check argv is excluded.
- The current blocked planning question and rationale, read only from the
  attempt that still matches the loaded run, plan revision, amendment epoch and
  job digest. An older proposal or superseded question is never presented as
  current, and an amendment reports replanning pending.
- Material-first Reviewer previews: critical, high, medium and low findings are
  shown first in recorded order within a severity, with
  `findings_omitted_count`; the authoritative report is never reordered or
  truncated.
- `orchestrator_recap detail=developer` is the no-model detail path for every
  current-plan batch, invariant and acceptance criterion and every recorded
  Reviewer finding with location, evidence, confidence and disposition. Those
  plan/finding lists have no pagination bound; other developer-recap lists keep
  their labelled bounds.
- The canonical Architect verdict and reason remain visible in status and the
  accept result, including a `changes_required` verdict that routes directly to
  a correction. The acceptance line presents that verdict as **PASS**,
  **CHANGES REQUIRED** or **BLOCKED**.
- Implementer milestones add a short developer summary — what changed, how it
  works, key paths or symbols, worker test notes and pending supervisor
  verification — without treating a completed Implementer as verified tests.
- Opt-in design consultation through `plan_approval: true`. With that explicit
  request the Architect gives concise rationale, flags consequential forks with
  trade-offs and a recommendation, and uses a blocker for a question that must
  be answered before a valid plan. A material reply is recorded with
  `orchestrator_amend` and replanned; accepting the unchanged plan shows the
  existing human `approve-plan` action without a needless replan. Ordinary plans
  stay automated.

### Fixed

- Plan and finding detail is reachable from the same run: developer-recap
  artifacts resolve inside the run directory, and blocked-plan evidence is bound
  to the loaded run, current plan job, revision, amendment epoch and digest.
  Foreign, stale, pre-correction or older-revision artifacts are not read or
  published.
- A superseded plan attempt is retired rather than silently reused, and the
  answered blocking question stops being reported after an amendment.

### Verification

- The accepted follow-up revision `720dd7c2e4c0b404cccc430e14f40c1f1385dd04`
  ran **1,183 tests, OK, 10 skipped** in 1,715.570 s on Python 3.10.12. The 10
  skips are the opt-in OpenCode V2 introspection module. The documentation
  commit after it does not change `scripts/`.
- The original v1.2.0 result remains **1,069 tests, 1,059 passed, 10 skipped**
  at the stabilized code/test revision `16a0816` (recorded at `9a150de`); it is
  not replaced by the follow-up count.

### Live worker progress (post-v1.2.0)

### Added

- Durable stage attempts. Each `orchestrator_stage` admission records an attempt
  ID, expected output, supervisor boot/PID/process identity and a monotonic
  start, and writes exactly one matching `stage_end` even when an early return
  follows admission. A superseding attempt never inherits the previous end
  record, and legacy journals without attempt identity stay readable.
- Read-only `stage_progress` in `orchestrator_status` and one shared snapshot for
  the observer: attempt identity, current stage, effective role/model/effort,
  batch, sanitized task and expected output, live or recorded elapsed time,
  latest observed activity, outcome and next action. Verification shows a safe
  task label instead of check argv.
- Advisory MCP `notifications/progress` on `orchestrator_stage` when the caller
  supplies a string or non-boolean integer `progressToken`: a start update, then
  a bounded cadence of about one update per second, scoped to the attempt that
  call admitted, with a strictly increasing `progress` value and no `total`.
  Tokenless, invalid-token and refused calls emit nothing; cancellation, the
  final response and connection teardown stop emission.
- Opt-in `python3 scripts/orchestrator.py status --run <RUN_ID> --follow`: a
  read-only terminal observer that shows the next stage before dispatch, ticks
  elapsed time and observed activity, then shows outcome, measured elapsed time
  and next action, and follows the run until a final state. Redirected output
  uses a plain-text mode; `Ctrl-C` leaves the run untouched.

### Changed

- `journal_tail` reads a bounded trailing window instead of the whole journal,
  so heartbeats never scan run history or worker logs.

### Live worker progress · correction 2

- Progress closure is now a nonblocking signal. The sink's guard protects only
  the closed flag; the shared output lock still orders started notifications
  with the final response, and a sender waiting on that lock or on a stalled
  write is dropped. Cancellation and host EOF signal closure and start
  containment/teardown outside the active-request lock, so a stalled transport
  cannot delay pause, terminate or reconcile.
- Attempt activity records are best effort. A failed `stage_activity` write
  during admission, worker launch, report handling or verification no longer
  aborts the stage; durable stage start/end, model and verification artifacts,
  containment and previously authoritative journal events keep their
  guarantees. Stage context is cleared on every path and missing activity falls
  back to the existing safe waiting/process labels.

### Live worker progress · correction 1

- Progress observers are bound to the exact attempt admitted under the existing
  run lock, not to request arrival time. A refused concurrent call receives no
  updates and cannot mirror another call's activity.
- The progress sink closes atomically before the final tool response: a sender
  that was waiting on a heartbeat read or the stream lock is dropped, so no
  notification can follow the response. Cancellation and connection teardown
  close the sink by the same path; malformed `_meta` and invalid tokens disable
  progress without affecting the stage.
- Verification progress always uses the safe label, including for recorded
  history and the upcoming-stage preview; check argv is never published.
  Progress rendering strips C1 controls as well as ANSI/control bytes.
- Lifecycle activity is attempt-scoped with explicit admission, launch, report,
  check and completion observations; a new attempt cannot inherit a previous
  attempt's activity. A recorded owner without a process start time is
  unproven, never active.
- Structured worker tails are read only from the producing OpenCode jsonl
  stream inside the run's job directory; malformed or untyped records are
  ignored. Heartbeat reads are length-bounded, and the shared full-journal tail
  used by recaps keeps its previous semantics.
- Unexpected stage exceptions keep the prior no-partial-save policy while
  recording a truthful `error` attempt end.
- The terminal observer shows expected output while waiting and the next
  role/task/expected after a completed stage, waits briefly for the matching end
  record when a final save precedes the journal append, refreshes plain-mode
  heartbeats only after a write, falls back to append rendering on narrow
  terminals and clears leftover rows when a block shrinks.

### v1.2.0 release closure

Same public `1.2.0` version and internal identifiers (supervisor `3.1.0`,
state/config schema `3`, report contract `2`, verification evidence `2`).
Additive state fields keep older runs readable.

### Added

- Versioned semantic config-policy provenance. A preference-only or
  formatting-only config edit no longer invalidates run admission or
  source-bound verification provenance; behaviour-bearing and unknown keys stay
  fail-closed. Pre-policy runs adopt metadata only from a matching old raw
  digest or an operator-supplied old config whose SHA-256 matches.
- Authoritative model metadata checks for Codex (`app-server` initialized
  `model/list`), OpenCode V1 (`models --verbose`), OpenCode V2
  (`api --standalone get /api/model`) and the Claude `--effort` contract.
  Confirmed, unsupported and unavailable stay distinct; missing metadata is
  never support.
- Run-scoped role-keyed route overrides at start (CLI `--routes`, MCP `routes`),
  with explicit billing on provider changes and metadata validation before any
  state, lease or billable work.
- Human-only `switch-role` with a read-only preview, exact-route confirmation,
  backup-first state copy, role-generation bump, journaling and invalidation of
  incompatible continuation, pending verdict/cache/recovery and fallback
  consent.
- `adopt-config-policy` backup-first operator adoption for pre-policy runs.
- Per-role generation binding for cached/recovered reports, route grants and
  fallback consent, including A→B→A switch protection.

### Fixed

- Preserve both the retained-index and rebuild rejection reasons in a writer
  limitation when both fail.
- Host fallback consent is bound to the exact pinned effective route and role
  generation instead of re-reading the current global fallback model.

### v1.2.0 release closure · correction 1

- The authenticated Reviewer smoke now asks for the real contract-v2 report and
  proves its claim from one predicate used by both launch and inspect: a
  completed, path-matched Read from the producing session carrying the hidden
  challenge line, supervisor OpenCode ingestion, unchanged candidate and intact
  prepared bindings. Missing, failed, unrelated or wrong-session Reads, blocked
  reports, drift and executed write/shell capabilities fail closed; harmless
  negative capability probes distinguish runtime refusal from normalized rules.
  The fixture is built through the attested writer-delta publication path.
- A nonempty effort/variant is matched against canonical and exact
  provider-defined catalogue names, so a typo is `unsupported` before run
  creation or switch, including with `--allow-unverified-metadata`. Model
  catalogue probes run in the target project, are cached per host/project, and
  an unfinished page budget yields `unavailable`, never authoritative rejection.
  New Architect selections lacking catalogue-confirmed High are refused at
  admission or switch.
- The ordinary planning trial validates Medium and High on the exact resolved
  run route and pins that route's provider/model/effort/billing. An explicit
  Architect switch marks a pending trial `ineligible_route_drift` in the preview
  and saved state immediately.
- Role switches inherit omitted fields from the pinned run route, refuse a
  currently incompatible preflight while distinguishing a separately required
  grant, and preserve mechanical-batch supervisor acceptance and phase when
  independent review is exempt. Ordinary/high batches still rerun the dependent
  review and decision on preserved deterministic verification.

### Changed

- The ordinary planning trial no longer uses a Sol-version literal; it requires
  catalogue-confirmed Medium and High support on the selected Codex model.
- Contributor validation guidance now uses focused checks during development
  and one complete local suite on the finalized candidate.

### v1.2.0 release closure · correction 2

- The Reviewer smoke now distinguishes an unobserved negative from a denied or
  absent capability. Only an exact shell/edit probe denied in the producing
  session, or an authoritative runtime inventory proving absence, counts; a
  generic error, another session or an unrelated command stays unverified.
  Static profile introspection is reported separately, and authenticated Read
  success remains separately attestable. Read paths resolve against the
  prepared repository to the exact hunk, not a foreign suffix.
- Launch is bound to the prepared prompt digest and the exact isolated OpenCode
  Go V2 subscription route: current pinned/effective route, policy identity,
  dialect, shipped profile, installed profile, route preflight and prepared
  evidence must all agree before inference. The completed job's dispatched
  route must match. Inspection re-derives Read and negative evidence from the
  digest-verified raw event stream, never from saved summaries alone.
- Role switching now requires compatible saved/current execution policy at
  preview and again under the apply lock, using one fresh config observation for
  the under-lock proposal and route preflight. A stale policy refusal leaves
  routes, generations, grants and evidence untouched. Preference-only changes
  still permit a switch.
- Every new persistent Architect route, including a configured default or an
  early-stage switch, must use High and a catalogue-confirmed High-capable
  model. Medium remains scoped to the explicit ordinary planning trial;
  historical under-effort pins keep the fail-closed protected dispatch guard and
  have a documented switch-to-High remediation.

### v1.2.0 release closure · same-session permission evidence

- The Reviewer smoke now classifies OpenCode's exact unavailable-tool response
  as per-session absence evidence only when the event tool, the tool named by
  the runtime, the exact prepared probe input and the producing session all
  match. The probe prompt requires emitting both calls even when the tools are
  absent from the model's list. Generic errors, mixed refusals and other
  sessions stay unverified, and inspection re-derives the classification from
  the digest-verified raw stream.
- Runtime inspection confirmed OpenCode v2.2.7 exposes no tool inventory through
  `debug agents`, the HTTP agent surface, trace logs or the JSONL event stream.
  A model that declines to call a tool it cannot see therefore leaves the
  negative unverified rather than inferred from silence.

### v1.2.0 release closure · installed-host evidence

- The authenticated OpenCode Go Reviewer dispatch at
  `fb88c50` completed and read the exact projected hunk. Shell and edit were not
  observed, so same-session capability stays unverified and the combined smoke
  result stays false.
- The Windows Codex desktop with its agent in WSL completed planning and
  implementation through the disposable supervisor. Backend and stdio
  cancellation/recovery passed separately; in-app Stop, live worker activity and
  fresh-thread recovery remain unverified.
- Installed Claude Code `2.1.247` registered the supervisor and completed a
  headless planning stage through a local scripted endpoint with fixture
  workers. Interactive control, authentication and provider-backed Claude
  workers remain unverified.
- README, installation, validation and release evidence now state these limits
  consistently. Live subagent progress for Codex and Claude Code on CLI and GUI
  is recorded as a post-v1.2.0 TODO.
- Final local regression at `9a150de` (code/tests identical to `16a0816`):
  1,069 tests, 1,059 passed, 10 opt-in OpenCode V2 skips, 1,779.655 s, exit 0.
  The installed OpenCode V2 module passed all 10 tests separately on `v2.2.7`.

## [1.2.0] — 2026-11-18

**Local release candidate.** Discrete workflow and evidence improvements over
`1.0.0`. Internal identifiers are unchanged: supervisor protocol `3.1.0`,
state/config schema `3`, worker report contract `2`, verification evidence `2`.

### Added

- Explicit Implementer `needs_architect` now routes directly to durable strong
  diagnosis carrying the question, evidence, unknowns, batch and plan identity.
  Routine attributable check failures retain one bounded cheap retry.
- User requirement amendments create a versioned strong replan. Prior plan
  authority, verification, review, verdicts, decision bindings, batch-delta
  chain and worker continuation are invalidated under the existing lock; plan,
  accepted-batch and delta artifacts remain archived and inspectable.
- Implementer and Reviewer receive one canonical `requirements` block with the
  user's exact goal and ordered amendments (IDs and kind), distinct from the
  Architect's interpretation. A plan that omits a requirement cannot replace it.
- Supervisor-owned batch boundaries capture retrievable before-images for dirty
  tracked and pre-existing untracked paths, use the recorded HEAD for pristine
  tracked paths, compare against commits/staged/worktree state, and record
  observed per-file hunks with explicit pre-existing/overlap/attribution limits.
- A digest-bound, checkout-local read-only review projection exposes acceptance
  criteria, requirements, the delta index, readable hunks and independent check
  results to the Reviewer without Implementer conclusions or raw reports.
- Codex `codex exec … -` and Claude print-mode prompts are delivered on stdin
  through the existing guard. OpenCode retains its supported positional prompt
  with byte-aware per-string and combined argv/environment checks and a
  pre-dispatch refusal path.
- Foreground stage previews and results carry local start time with offset,
  role, configured and effective model/effort, batch identity, task, expected
  output, monotonic elapsed time, outcome, blocker and next action. Recap and
  status expose the last stage.
- Run-creation `ordinary_planning_trial` opt-in (MCP and CLI) for a task declared
  ordinary before dispatch: the pinned Codex Sol 6.2 subscription route uses
  Medium for the initial plan only. High-risk trial plans are not admitted;
  replans, diagnosis, integration and acceptance stay High.
- The shipped Codex Architect default is `gpt-6.2-sol` at `high`, subscription.
- An `## Active orchestrator run` policy is delivered in each worker's effective
  input (OpenCode V1/V2 profile or Codex/Claude inline), scoping out
  `writing-plans`, `executing-plans` and `subagent-driven-development` while
  retaining systematic debugging and focused TDD.

### Changed

- A user requirement amendment no longer takes an intermediate diagnosis hop;
  a material correction that needs investigation keeps it.
- Minor-correction text references the amendment ID; the raw text stays in the
  single canonical requirements block.
- OpenCode probes validate help on the real option shape without treating the
  stdin `-` marker as an option.
- The entry skill's startup reads are optional for the ordinary loop; detailed
  operations, role and contract references are loaded on demand.

### Fixed

- Material corrections now pause at diagnosis and return to a new versioned plan
  when diagnosis finds changes required; a correction never reaches
  implementation with a null/unapproved plan, and a correction arriving while a
  clear requirement replan is pending preserves that route and both verbatim
  entries.
- Review verification recovery keeps the unchanged approved plan usable for
  fresh checks and review while still invalidating every pre-invalidation cached
  or recovered Reviewer/decision artifact.
- Review packets are bound to the exact candidate, plan revision and verification
  record, validate indexed paths/sizes/digests before reuse, are staged privately
  and published complete, and record the producing packet identity at dispatch.
- Batch-delta evidence now tracks presence/type/mode independently of bytes,
  records readable deletions, labels restored HEAD bytes as overlap, marks
  uncaptured dirty paths unavailable instead of clean, and survives an
  unreachable dispatch HEAD or comparison failure.
- Protected High acceptance/diagnosis rejects a Medium default, fallback or legacy
  decision route before dispatch without consuming one-shot consent.
- Compacted Reviewer prompts retain the verified packet root, manifest digest,
  delta-index path and check evidence; only bulky per-file lists are bounded.
- Foreground stages report the route attempted before the transition and use one
  outcome for the result, end journal and recap; the next stage comes from the
  existing preview.
- Nested Explorer uses the route-aware prompt path with canonical requirements;
  duplicate goal/amendment text is removed from Architect and Explorer contexts.

### Preserved

- Checkout ownership, guarded process containment, cancellation/reconciliation,
  route and billing preflight, one-shot fallback consent, mechanical review
  exemption, independent review for ordinary/high risk, the two-check high-risk
  minimum, source-bound acceptance and recovery of historical runs.
- Historical model pins and saved-route compatibility are not rewritten.

### Verification

- Focused v1.2.0 workflow cases plus the full deterministic suite and compile,
  version, config-policy, installation and MCP smoke checks. Exact commands,
  counts and skip reasons are recorded in
  [docs/release-evidence/v1.2.0/README.md](docs/release-evidence/v1.2.0/README.md).
  Live Medium/High quota comparisons and native terminal UX were not measured in
  this offline candidate; see that evidence file for the explicit limitations.

## [1.0.0] — 2026-11-18

**First official public release.** The internal supervisor remains `3.1.0`; state
and configuration schema remain `3`; the worker report contract remains `2`. The
public product version starts at `1.0.0` and does not renumber any internal
identifier. See [docs/versioning.md](docs/versioning.md).

### Added

- `PRODUCT_VERSION = "1.0.0"` and an `orchestrator.py version` command that
  reports the public version separately from the supervisor, state/config schema,
  report contract and evidence formats. `doctor` now reports the same identifiers.
- `docs/installation.md`: supported versus unverified environments, clean install,
  Codex/Claude MCP registration, per-server timeouts, upgrade, rollback and
  uninstall, including a repeatable clean-`HOME` installation check.
- `docs/troubleshooting.md`: symptom → classified cause → exact recovery command
  for preflight, containment, checkout, evidence and report failures.
- `docs/versioning.md`: public/product, protocol, schema, contract and saved-run
  compatibility policy, including the historical v3.x tags.

### Changed

- README restructured for first use: value proposition, architecture diagram,
  capability table, quickstart, configuration, usage, tested behavior, security
  boundaries, documentation index and explicit release status.
- Validation evidence now includes the real Codex + OpenCode Go end-to-end run
  `20261116T124500-973e8c02`: planning, implementation, 44-test verification,
  interrupted Reviewer, containment, stale-provenance rewind, fresh review and
  Architect acceptance.
- Historical `v3.0.0` and `v3.1.0-audit-candidate.1` tags are retained unchanged
  and relabelled as internal milestones in the changelog narrative.

### Fixed

- **Stale-review recovery** — Review admission classifies verification
  rejections at their origin and, for environment/toolchain/check-executable
  drift on current modern evidence, performs one atomic rewind to `verify`.
  Required record/log integrity is checked first, so missing/unreadable/
  malformed artifacts block instead of being laundered into recovery.
  Implementation, source, plan, batch position, accepted history, grants and
  usage are preserved; source/plan/config/runtime/integrity/missing-evidence
  failures stay blocked with actionable diagnostics. Pre-invalidation Reviewer
  and decision caches are disarmed by a durable authority epoch. Report recovery
  is bound to the original failed job/dispatch epoch and cannot promote an old
  Reviewer after invalidation on apply or consumption; valid same-epoch recovery
  remains available.
- **AOR31-02** — Read-only source mutation and process containment are
  independent: a live escaped child retains exact `uncertain` ownership instead
  of being cleared as a blocked job, while a clean stopped mutation still blocks
  without phantom reconciliation. Ignored executable/config inputs and nested
  symlink target content now enter the write projection.
- **AOR31-01** — `billing: "go"` is restricted to the unchanged `opencode-go`
  route; non-Go providers must state billing explicitly in config, preflight and
  migration. A legacy Go consent can no longer authorize an endpoint override.
- **AOR31-03** — Every route that preflight requires a grant for — including
  non-Go `subscription`/`free`/`local` — reserves one dispatch atomically.
- **AOR31-03** — Route-grant usage lives in a separately locked run ledger keyed
  by reservation ID, so a parent Architect save cannot erase nested Explorer
  consumption and concurrent ledgers wait within configured/cancel/deadline
  bounds.
- **AOR31-01** — OpenCode routing fingerprints observe the effective
  selected-dialect V1/V2 configuration (project/ancestor/global/system, JSONC,
  env/file expansion, endpoint/auth/model/variant mapping) and fail closed on
  unreadable input.
- **AOR31-01** — Claude subscription preflight resolves `CLAUDE_CONFIG_DIR`,
  project/local and managed settings, provider-managed host control,
  endpoint/token/helper and model/fallback overrides; explicit authorized
  alternate billing routes remain available.
- **AOR31-04** — The deadline regression asserts failed verification, unchanged
  phase, no acceptance and no later worker instead of incidental timeout
  wording; production wording is retained.
- `authorize-route --fallback` authorizes the exact configured alternate route,
  separate from one-dispatch fallback consent, with a documented command
  sequence.
- Claude foreground setup emits separate destinations for host settings and the
  user-scoped MCP store, including the manual path that installs the per-server
  timeout.
- `restore-run` fully validates a backup before atomic mutation and preserves
  pre-restore state and backup provenance.

### Security

- Release audit found no credentials, private keys, session transcripts, live run
  state or personal operational paths in tracked files. Sanitized fixtures and
  engineering evidence are intentionally included.

## [3.1.0] — internal candidate (2026-11-13)

Internal engineering milestone. Tagged only as `v3.1.0-audit-candidate.1`; never
published as a stable product release. Superseded by `1.0.0`.

Closes audit findings AOR-01 through AOR-07 and adds reviewed multi-provider
OpenCode worker routes. Supervisors report `SUPERVISOR_VERSION 3.1.0`, state and
config schema `3`, and verification evidence `2`. This was an implementation
candidate for independent audit, not a published release.

### Fixed

- **AOR-01**: acceptance/integration approvals are bound before dispatch to exact
  source, plan content/revision, and verification-record bytes, then revalidated
  after return and on cached/recovered consumption. Stale approvals are durably
  invalidated instead of reused.
- **AOR-02**: read-only stages (`plan`, `diagnose`, `decision`, `integration`,
  `explorer`, `reviewer`) cannot mutate source across dispatch/completion;
  mutations block with preserved artifacts and diagnostics, including failure
  and recovery paths.
- **AOR-03**: explicit user-scoped Claude MCP registration with conflict
  detection and rollback of only the created artifact.
- **AOR-04**: new runs require an explicit controlling host; status reports host
  and resolved route separately; resume rejects contradictory hosts.
- **AOR-05**: one redacted billing/route preflight shared by Doctor and dispatch
  fails closed on subscription overrides and unreadable settings.
- **AOR-06**: Claude foreground host snippets and a whole-stage deadline that
  clips sequential checks and the strong call to remaining time.
- **AOR-07**: preflight rejection is durable with no active job or counted model
  call.

### Added

- Per-role OpenCode provider routes, exact-route variants, pinned routing
  fingerprints, and one-dispatch fallback consent.
- Human-only per-run API route grants with atomic reservations.
- Generalized model-inventory parsing and Doctor billing/auth/availability
  reporting.
- Backup-first schema-3 migration with recorded-route reconstruction, explicit
  mapping fallback, approval/check invalidation, and `restore-run`.
- Offline adversarial suites for acceptance integrity, stage invariants,
  dispatch safety, Claude setup, stage deadlines, worker routes, migration and
  full fake Claude/Codex campaign paths.

### Compatibility

- Existing Go configuration is normalized in memory; no global rewrite.
- Schema-2 paused runs require explicit migration. Historical completed history
  is preserved but is not retroactively recertified.
- Report contract v2 is unchanged.

## [3.0.0] — 2026-11-13

Early preview tag from the development series, now superseded by the `1.0.0`
public release. First supervisor to pass a real end-to-end pilot (run
`20261113T104752-32561af8`). Supervisors report `SUPERVISOR_VERSION 3.0.0`,
state schema `2`, config schema `2`, verification evidence `2`.

### Added

- Durable run state with atomic writes, an append-only engineering journal, and
  per-job dispatch/report/log artifacts.
- Nine-tool stdio MCP server: `start`, `stage`, `status`, `recap`, `interrupt`,
  `amend`, `resume`, `reconcile`, `runs`.
- Guarded process sessions with a lease pipe, descendant termination, PID-reuse
  detection, and a unified fail-closed containment gate.
- Risk-based QA: mechanical, ordinary, and high-risk policies with independent
  review and multi-check requirements.
- Verification provenance bound to source, runtime inputs, environment, config,
  toolchain fingerprints, argv, and plan revision.
- Command policy rejecting shell wrappers, interpreter strings, indirect
  Docker, and arbitrary scripts, with scoped, audited exceptions.
- Checkout lease registry with explicit `checkout-status`, `retire`,
  `checkout-recover`, and `adopt` operator paths.
- OpenCode V2 support: native `agents`/`permissions`/`shell`/`subagent`
  generation, `provider/model#variant`, `--standalone`, and effective-permission
  validation against the installed CLI.
- `recover-report` for deterministic recovery of preserved worker reports
  without a model call.
- Installer with Codex MCP registration and non-destructive skill linking.

### Changed

- Plan approval and fallback authorization are operator CLI actions, not MCP
  tools.
- Sensitive CLI actions are disabled by default and refuse model-owned worker
  contexts.
- OpenCode versions outside the tested lines (`>=1.18 <2.0`, `>=2.2 <3.0`) are
  rejected instead of assumed compatible.
- Evidence reuse re-validates provenance at review and acceptance; stale accept
  evidence resets the run to verification instead of dead-ending.
- Large optional context is compacted, but mandatory findings, amendments,
  evidence, and source identity are never replaced by hashes.

### Fixed

- Strict structured-output schemas now declare every property they require,
  including `verification_purpose` (`4a23a00`).
- The Architect decision schema now declares and requires `contract_version`,
  so strict mode can satisfy the validator (`f35e14f`).
- OpenCode report ingestion failures are classified and recoverable instead of
  collapsing into a generic error (`d80bea0`).
- V2 permission validation rejects any later `allow`/`ask` that reopens a
  mandatory deny through glob overlap.
- Toolchain identity is keyed on executable fingerprints, so an in-place
  upgrade invalidates old evidence.
- Partial token totals are marked `partial` instead of being reported as
  complete.

### Security

- Worker environments scrub common credential variables.
- Subscription billing fails closed when a provider API key is present.
- Implementer profiles deny push, destructive Git, `docker compose down -v`,
  external directories, web access, subagents, and `.env` reads.
- Verification records escaped-process scans; a survivor fails the check.

### Documentation

- Rewritten README, architecture, security model, validation, maintenance, and
  audit index.
- Added a model and workflow configuration guide covering configurable
  architect/worker models, the paid-Go worker constraint, limits, fallback, and
  recipes.
- Added MIT license, contribution guide, security policy, changelog, CI, and
  issue/PR templates.

[Unreleased]: https://github.com/abdullah72005/abdullah-orchestrator/compare/v1.4.0...main
[1.4.0]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.4.0
[1.3.5]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.3.5
[1.3.4]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.3.4
[1.3.2]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.3.2
[1.3.1]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.3.1
[1.3.0]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.3
[1.2.5]: https://github.com/abdullah72005/abdullah-orchestrator/compare/v1.2.4...v1.3
[1.2.4]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.2.4
[1.2.3]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.2.3
[1.2.2]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.2.2
[1.2.1]: docs/release-evidence/verified-parallel-orchestration/README.md
[1.2.0]: docs/release-evidence/v1.2.0/README.md
[1.0.0]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.0.0
[3.1.0]: https://github.com/abdullah72005/abdullah-orchestrator/compare/v3.0.0...main
[3.0.0]: https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v3.0.0
