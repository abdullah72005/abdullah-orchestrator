# v1.3.0 QA closure

Status values: **Fixed** (code plus a regression or mock fixture),
**Already satisfied** (verified against current code and tests), **Partial**
(delivered boundary plus a stated evidence or implementation limit).

| Item | Status | Evidence / remaining limit |
|---|---|---|
| QA #1–3, P2-a/b typed continuation | Fixed | `decision_view`, `reason_code`, `prerequisites`, under-lock admission recheck; `test_v13_ws1_authority` |
| QA #1–3 retry budget | Fixed | Versioned boundary ledger, atomic reservation, one transient redispatch, deterministic zero, exhaustion blocks; legacy runs initialize one fresh boundary |
| QA #4 explicit/imported approval | Fixed | Approval binds run/checkout/lease/kind/proposal/revision/epoch; handoff stays `awaiting_plan_approval` with `confirmed: false`; rechecked at admission |
| QA #4/#5 consent trust boundary | Fixed | `orchestrator_consult` records discussion only; terminal `approve-plan` required; `docs/controlling-chat.md` and `security-model.md` state the terminal/OS-account boundary |
| QA #6–8 process identity | Fixed | `boot_id`, `pid_start`, verified ownership before any signal; legacy/reused/marker-only identities fail closed |
| QA #6–8 launch identity/legacy route | Partial | Existing typed reconcile/launch-missing route retained; containment-uncertain survivors are reported, not signalled; no new teardown CLI |
| QA #3/#19, P2-c/f locks and leases | Fixed | Bounded typed run/lease contention, nested same-thread detection, adopt under run lock, recovery recheck, durable transition audit, proof-gated remount rebind |
| QA #3/#19, P2-c/f conflict lookup and retire | Fixed | Conflict scan capped and reuses persisted identity; contended retire returns the typed retryable reason, names the current attempt (`active_job`/`active_check` id) and prints the exact `interrupt` → `reconcile` → `retire` commands; `docs/troubleshooting.md` documents the order. `test_b01_r01_identity_lease` covers the refusal. |
| P2-e/f state, journal, worktrees | Fixed | Previous-generation recovery, corrupt-run listing, cross-process journal lock, filesystem refusal, owner-only modes, temp cleanup, scoped worktree removal |
| QA #5 verification recipes | Fixed | Positive argument-aware recipes, unconditional push/deploy/publish/install/network/destructive denies, executable SHA-256 at admission and spawn, same policy in preflight/evidence/reuse |
| QA #15, P2-d, P3 source identity | Fixed | File mode, index flags, submodule content, checkout-local excludes, path-like input, narrow disposable outputs, incomplete declared-only provenance |
| Docker evidence binding | Fixed | Actual image ID for `run`, attestation-breaking overrides rejected, acceptance requires attested mapping |
| QA #13 read-only access | Fixed | Supervised source-bound projection outside the live checkout: permitted source, safe templates and verified review evidence are copied with secret names and escaping links excluded; Explorer/Reviewer and fallback read-only roles run there, a dialect that cannot enforce the boundary fails preflight, and `test_b01_r01_readonly_projection` asserts useful read/glob/grep without protected contents |
| P2-j private data | Fixed | `0700/0600` modes, credential query/proxy scrubbing in diagnostics, routing material and installer output |
| QA #9/#10 transport | Fixed | Byte-vs-character remedy split, bounded prompt/argv/env, compact alias for the Reviewer packet, typed irreducible blocker |
| QA #9/#10 report bounds and findings | Fixed | Bounded fields/lists, stable `finding-N` IDs, relative locations, correction handoff, untrusted delimiters, `report_ambiguous` refusal |
| QA #14, P2-g adapter errors | Fixed | Structured auth/permission/rate-limit classes, stderr separation, positive session evidence, exact validated executable, auto-update/fetch disabled |
| QA #16 stale host fallback | Fixed | Semantic route fingerprint excludes raw digests/unrelated providers; redacted diff and refresh prerequisite; stale fallback display retired |
| QA #20, P2-a/b shared projection | Fixed | Status/recap/stage/preview share the attempt projection; completed recap drops resolved items; elapsed-only progress coalesces |
| QA #11/#12 MCP framing | Fixed | UTF-8 stdio, tested revision negotiation, malformed/batch/notification handling, request-ID collision refusal, `finally` cleanup, supervisor/product versions separated |
| QA #17, P2-i installer | Partial | Fixture-level Codex/Claude registration records, `ABDULLAH_CONFIG`, seconds-based timeout and Antigravity manual fallback pass. Live Codex/Claude/Antigravity binaries were not run, so this is not a live-host acceptance claim |
| QA #18 quiet Implementer | Fixed | Event-based readiness plus bounded cleanup; deliberate containment survivors are now killed in `tearDown` so they cannot leak into later modules; the two quiet-Implementer cases run in the required `restored` CI job with the correction/reconnect lifecycle. A bounded-parallel request on the WSL host fell back to serial (`workers: 1`) and is recorded as such |
| P2-l/m help and release docs | Partial | Product version, consent, retry, migration/rollback and release notes updated; historical manifest entries without retained logs are annotated; no tag or publication |
| P3 paused-run refusal | Fixed | Typed continuation and machine-readable refusal payload |
| P3 source path/coverage | Fixed | Path-like `source_snapshot`; disabled heuristic reports incomplete coverage |
| P3 decision identity | Fixed | Run/batch identity retained in decision bindings |
| P3 adapter version parsing | Fixed | Anchored ASCII version parsing with nonzero-exit handling |
| P3 final progress ordering | Fixed | `test_v13_ws5_mcp_release.ProgressOrderingTests` drives `_emit_stage_progress` with injected snapshots: elapsed-only ticks are coalesced, lifecycle changes emit, and the final snapshot is emitted last before the emitter returns |
| P3 legacy evidence acknowledgement | Fixed | Historical audit meaning with `certifies_current_evidence=false` |
| P3 single-batch short circuit | Already satisfied | Fast path still requires passed verification, completed review, per-batch reference and final evidence; recovered decisions without preceding final checks pause |
| Stale host-fallback regression | Fixed | Cosmetic route equivalence and stale display regressions in `test_v13_ws4_transport`/existing route suites |

## Correction 02

| Finding | Disposition | Evidence / remaining limit |
|---|---|---|
| 1. Identity stable through the signal | Fixed | `pidfd_open` + `pidfd_send_signal`; PID+start-time revalidated through the handle before delivery; descendant identities captured in one scan; `PermissionError` ≠ vanished; guard/escaped cleanup and `_terminate_pids` use the same boundary; `test_b02_r01_pidfd` (11 tests) |
| 2. Corrupt lease recovery proof | Fixed | Checkout-scoped custody scan across registry/audit/run history; every plausible owner must be provably inactive; unknown ownership blocks; 0600 backup fsynced and digest-verified before unlink; `test_b02_r01_lease_recovery` (6 tests) |
| 3. Projection ignore rules and containment | Fixed | Selection from `git ls-files --cached --others --exclude-standard` with ignore-aware fail-closed fallback; 0700 root/0400 files created privately; digest-bound evidence by role; compacted launch keeps projection PWD; non-confined read-only adapters refuse preflight; `test_b02_r01_projection_boundary` (11 tests) |
| 4. Docker attempt/container binding | Fixed | Pre-spawn refusal of `--rm`/`--detach`; injected unique attempt label; exact labelled container for `run`; `exec` honours `--index` and holds the target; observation uses the admitted binary/context/env; docs updated; `test_b02_r01_docker_binding` (15 tests) |
| 5. MCP cancellation | Fixed | Control records carry the admitted attempt id; stale records cannot pause a new attempt; explicit run-wide interrupt preserved; nonempty JSON-RPC batches handled for every advertised revision; `test_b02_r01_cancel_control` (7 tests) |
| 6. Codex registration merge | Fixed (fixture-level) | Only installer-owned keys/env entries change; other table keys and other servers preserved; failed write/reload restores prior bytes unless concurrently changed; unverifiable representation returns manual fallback; `test_b02_r01_codex_merge` (6 tests). Live Codex CLI acceptance remains unverified |
| 7. Fallback authority in required CI | Fixed | Lifecycle-status gate removed from `_pending_fallback_route` and equivalent decisions; archived 15-test module green and required in `fallback-authority` CI; 7 status-independent cases in default discovery; coverage map names assertions; `test_v125_fallback_authority` (15) + `test_b02_r01_fallback_authority` (7) |
| 8. Resume on exhausted boundary | Fixed | `retry_boundary_blocker` reused under the resume lock; refusal returns `ok: false` with reason/next action and leaves state/reason intact; CLI exits 2; approved resolution or material boundary change continues with remaining budget; `test_b01_r01_retry` (10 tests) |

## Evidence packaging

| Finding | Disposition | Evidence / remaining limit |
|---|---|---|
| 4. Test evidence reproducible from the committed tree | Fixed | `.gitignore` re-includes only `docs/release-evidence/**/*.log`, so the sanitized `logs/fallback.log` is committed; `SHA256SUMS.txt` covers 14 files and verifies from a `git archive` of the evidence commit. The required `restored` job now also runs `test_v121_evidence_reuse.EvidenceReuseTests` (14 tests, including the original-record revalidation at archive line 313) and four interrupted/recovered-dispatch methods; the seven correction-02 fallback cases remain named in the deterministic coverage map. Fixture-level serial results only; no GitHub-hosted run or true two-worker run is claimed |

## Correction 03

| Finding | Disposition | Evidence / remaining limit |
|---|---|---|
| 1. MCP cancellation under the stage lock | Fixed | `publish_attempt_cancel` writes atomically under a short control-only lock (never `supervisor.lock`); attempt-scoped requests are consumed only by their attempt, run-wide operator controls stay authoritative, EOF publishes without blocking the reader, and batch stage calls use the same admitted lifecycle; `test_b03_r01_cancel_lock` (8 tests) holds the real run lock and drives stdio cancel/EOF/admission races |
| 2. Docker execution binding | Fixed | One execution record carries resolved binary, Docker/Compose env and context, mount and exact target; `compose exec` is translated to `docker exec <container-id>` (only admitted flags), `compose run` keeps the attempt label; untranslatable options refuse pre-spawn; observation and launch share the resolved binary/context; plan argv vs effective argv recorded separately; `test_b03_r01_docker_exec` (10 tests at correction 03, 14 after correction 04) |
| 3. Projection content authorization | Fixed | Approved Git selection is a content boundary: dereferenced targets must resolve into the same selection, copy opens every parent with `O_NOFOLLOW` by `dir_fd` and re-proves scan membership; only the current `(run, attempt, role)` digest-verified evidence packet is copied, stale/ambiguous packets are not; `test_b03_r01_projection_content` (13 tests) |
| 4. Reproducible evidence and remaining coverage | Fixed | `.gitignore` scopes `!docs/release-evidence/**/*.log`; `logs/fallback.log` is tracked and all 14 checksums verify from `git archive` of the commit; required `restored` gate now runs 24 cases including `test_v121_evidence_reuse.EvidenceReuseTests` and four interrupted/recovered-dispatch cases, normal and hermetic; coverage map names every remaining assertion |

## Correction 04

| Finding | Disposition | Evidence / remaining limit |
|---|---|---|
| 1. Container command vs host executable revalidation | Fixed | Docker `compose run\|exec` admission now records only the Docker CLI as a host executable; the inner container command is classified argument-aware and stored as `container_command` (operation, service, argv, stable digest) in the policy and execution record. Admission/revalidation still fingerprint and reverify the resolved host Docker binary and execution context, but never require a host copy of the inner command. `test_b03_r01_docker_exec` (14 tests) proves the guarded-spawn path on a private PATH with no host `pytest`, host-Docker replacement refusal, inner-argv/digest tampering refusal, plus retained labelled run, exact-ID exec and unsafe-recipe coverage |
| 2. Independent run-wide and attempt stop custody | Fixed | `control.json` remains the durable operator/run-wide record; attempt stops live in `attempt-stop.json` behind `attempt-stop.lock`, so attempt publish/cleanup never creates, overwrites or removes a run-wide stop. `_run_cancel_action` gives the run-wide stop precedence and otherwise matches the exact attempt (including legacy attempt-bound records from saved runs). `interrupt_run` reports accepted/pending with `stopped: false` until termination evidence exists; the finalizer republish uses the attempt store. `test_b04_r01_control_custody` (9 tests) interleaves contended run-wide writes with publish/cleanup and asserts duplicate cancellations cannot claim a verified stop while the stage owns the lock; held-lock, later-attempt and batch regressions remain green |
| 3. Validate selected Git ancestry before canonicalization | Fixed | `_projection_scan` now walks every parent of a selected path with `lstat`/no-follow semantics before canonicalization and excludes any path under a symlinked or non-directory parent, so a link that predates the scan cannot launder ignored content through an allowed-looking name. Membership is the admitted checkout-relative path; eligible internal leaf links still dereference only to a member of that selection. Anchored copy, post-scan swap refusal and the digest-verified current evidence packet are unchanged. `test_b04_r01_projection_ancestry` (5 tests) covers an existing parent link to ignored content, an escaping parent link, preserved source/leaf links, a post-scan swap and the read-only worker smoke |

## Correction 05

Focused verification only on code revision `4589b08` (tree `6a897ec`); the
589-test full-suite record in `results.txt` remains historical for `f26ce2c`.

| Finding | Disposition | Evidence / remaining limit |
|---|---|---|
| 1. Keep an accepted stop bound to its attempt | Fixed | Attempt receipts are attempt-keyed under `attempt-stops/<attempt>.json`; a late publish, finalizer, stale-ownership cleanup or exact consume for A cannot replace, hide or remove B's accepted receipt. Reads consult the run-wide `control.json` first, then the exact attempt's receipt (legacy attempt-bound `control.json` receipts remain owner-scoped). Unsafe attempt ids are refused; aged other receipts are reclaimed without touching a live attempt. `test_b05_r01_attempt_stop_custody` (7 tests) pauses A after its ownership check, admits B, confirms B's stop, resumes A's publication/cleanup and proves B still reads `pause`; it also covers late publish-after-cleanup, finalizer isolation, no inheritance, legacy/run-wide race and safe reclamation. `test_b03_r01_cancel_lock` (8), `test_b04_r01_control_custody` (9), `test_b02_r01_cancel_control` (7), `test_b01_r01_mcp_attempt` (4) and `test_v13_ws5_mcp_release` (8) stay green; tracked finalizers are joined so the held-lock fixture no longer leaves an `ENOTEMPTY` teardown race (20 isolated repeats and 10 B05 repeats clean) |

## Correction 06

Focused verification only on code revision `9200a25` (tree `b2e2a53`); the
589-test full-suite record in `results.txt` remains historical for `f26ce2c`.

| Finding | Disposition | Evidence / remaining limit |
|---|---|---|
| 1. Finalize a matching attempt when the run lock is available | Fixed | The matching-owner recheck now passes the exact attempt id to `_attempt_stop_record`; the lock-available `interrupt_run` path reaches durable interruption/custody instead of raising (and the background finalizer no longer silently suppresses it). `test_b06_r01_attempt_stop_finalization` reaches matching-owner finalization through `interrupt_run` after the real run lock is acquired and observes `status: paused`, a stopped interruption record, cleared receipt and untouched run-wide `control.json`; a second case runs the tracked background finalizer and observes the same durable result. Stale-owner and pending `stopped: false` branches remain covered |
| 2. Reclaim receipts only when the owner is provably obsolete | Fixed | Cross-attempt age reclamation is removed from publication: a late A publish can no longer delete B's accepted receipt regardless of its age. Only B's exact cleanup clears B. The regression keeps B live, ages B's receipt past the former cutoff, delivers a late A publication, and proves B still reads `pause` until its own consume; the existing no-inheritance proof remains |
