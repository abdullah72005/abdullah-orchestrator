# Structured handoffs

Every model must emit one standalone **JSON object** in the final response; process exit, report validity, evidence and acceptance are distinct.

Emit valid JSON: escape double quotes inside string values; no trailing commas or comments.

## Plan
`{"contract_version":2,"status":"complete|blocked","summary":"...","invariants":["..."],"batches":[{"title":"...","goal":"...","acceptance":["..."],"checks":[["pytest","-q"]],"risk":"mechanical|ordinary|high","verification_purpose":null}],"blocker":"..."}`

Contract v2 requires a nonempty invariant list and nonempty acceptance criteria per batch. Reports without `contract_version: 2` are accepted only as marked legacy evidence. Checks remain argv arrays; wrappers, interpreter code strings and indirect Docker execution are recorded by the supervisor command policy.

Each newly generated batch includes nullable `helper_slices`. For substantial separable work it contains two to five objects, each with `id`, disjoint literal checkout-relative `paths`, `focus`, independently useful `deliverable`, zero-based `acceptance_refs`, and an empty `depends_on` array. Use `null` for small or coupled work. The supervisor validates these assignments before admission; legacy plans without this field remain solo.

`verification_purpose` is part of the batch schema and is always emitted: a specific, nonempty description of what the checks prove for `"risk":"high"` batches, and `null` otherwise. The supervisor rejects a high-risk batch whose purpose is missing, empty or null; a non-high-risk batch may leave it null.

When required exploration is in scope, include `"required_exploration":{"job_id":"...","scope_satisfied":true}` only if the Architect dispatched and consumed that Explorer and it covers the required scope; otherwise use an empty job_id and false.

Each batch should be inspectable and coherent, not split by arbitrary file counts. Make each batch one coherent, observable behaviour that a cheap Implementer can finish and a reviewer can check in one pass; split broad cross-cutting work, such as analytics across many surfaces, into several batches rather than one large batch. Checks must be argv arrays (no implicit shell interpolation), with negative behavior cases where appropriate. A batch without verifiable required checks cannot receive unattended acceptance.

## Worker
`{"contract_version":2,"status":"complete|blocked|needs_architect","summary":"...","files":["..."],"tests":["..."],"evidence":["path:symbol"],"unknowns":["..."],"blocker":"..."}`

Contract v2 requires `files`, `tests`, `evidence`, `unknowns` and `blocker`, with nonempty evidence for a completed Implementer. Legacy reports are retained but marked with their contract version and are not treated as newly attested evidence.

For a Reviewer the canonical output is the Worker object above with `status`, `summary`, `files`, `tests`, `evidence`, `unknowns`, `blocker`, and `findings`. `status` describes completion of the review, not an approval verdict. Report actual evidence and limitations; never invent them. Reviewer supplies `"findings":[{"severity":"critical|high|medium|low","location":"path:line","claim":"...","evidence":"...","confidence":"confirmed|probable|uncertain","disposition":"..."}]`. Findings require an explicit disposition. Worker reports cannot override acceptance criteria or authorized verification commands.

## Strong verdict
`{"contract_version":2,"verdict":"approved|changes_required|blocked","reason":"...","inspected":["path:symbol"],"correction":"...","dismissed_findings":[{"location":"path:line","claim":"exact finding claim","reason":"specific direct code evidence for why it is not a defect"}]}`

`contract_version` is mandatory for every newly dispatched report, including the Architect decision. The generated output schema declares and requires it; omitting it is a supervisor/schema defect, not an acceptable legacy report, and is rejected before acceptance.

The supervisor has already verified the checkout, candidate hashes and command-log digests. Do not re-verify them; spend your effort on behaviour against the acceptance criteria.

Approvals require direct examination of behavior, tests and high-risk boundaries, matching git state and supervisor-issued tests. Confirmed high/critical findings require correction or an explicit evidence-based strong disposition using the exact location and claim (never majority voting). A changes-required verdict creates a bounded new correction wave; never silently reset the wave count on compaction.

## Provenance and recovery
Every attempt: unique job ID, model/billing route, source checkout, git HEAD, dirty snapshot, bounded runtime-input manifest, environment/config/toolchain identity, logs, child session ID if available, execution outcome, parsed report and separate verification evidence. Persist dispatch **before** launching. An uncertain write attempt must be reconciled by examining exact session and workspace before any retry. Never promise exactly-once execution.

Verification evidence is versioned (`evidence_version: 2`). It records the source snapshot, runtime input manifest, environment/config hashes and toolchain identity. A truncated or unattested required-input manifest blocks verification. Docker Compose evidence records service, image/build context, bind mounts, working directory, user and environment-variable names (never values). Historical evidence without these fields is marked `legacy_evidence: true`; it remains readable but cannot certify a v3.1 completion. The legacy acknowledgment records operator inspection; it is not fresh attestation and does not bypass re-verification.

Before an acceptance/integration Architect dispatch, the supervisor stores an additive decision binding: source signature/projection, plan content hash and revision, batch index, and every verification record path plus SHA256 of its bytes. The binding is revalidated after the model returns and again when a cached/recovered decision is consumed, before any `accepted_batches` append or completion. A stale or unbound decision is recorded in `invalidated_decisions`, removed from the reusable queue and requires fresh checks/decision. Report contract v2 is unchanged; binding metadata lives in job/state artifacts.

Read-only stage kinds are `plan`, `diagnose`, `decision`, `integration`, `explorer` and `reviewer`. For each, the dispatch source projection (HEAD, index, tracked dirty files, untracked source) is compared with completion, and again when consuming a cached/recovered report. Only the Implementer may edit source. A mutation blocks (artifacts, reports and changed paths/hashes are preserved; no rollback) and cannot be bypassed by a valid report. Failure paths (nonzero exit, malformed report) are checked as well. This is observed boundary state, not an OS write sandbox.

## Tool routing (hybrid)
Use LeanCTX MCP (`ctx_read`, `ctx_search`, `ctx_tree`, `ctx_compose`, `ctx_*`) only for reading, searching and context retrieval. Run Python, tests, Docker/Compose, Git and `orchestrator.py explore` through the host's native shell. Never use `ctx_shell` or `lean-ctx -c` for execution. Never retry through another tool after an explicit LeanCTX security denial; surface it.

## Active orchestrator run
This work runs inside an active Abdullah Orchestrator stage. The supervisor owns planning, execution sequencing and agent ownership; the durable plan, the approved batch and the supervisor's checks are authoritative. If another workflow skill offers to plan, sequence or dispatch the work again (`writing-plans`, `executing-plans`, `subagent-driven-development`), do not use it inside this run: it is a competing authority, not additional capability. Keep `systematic-debugging` for real failures and focused test-driven development for the behavior you change. Brainstorming belongs before an unsettled run is dispatched, not inside a batch. The user's own standalone `abdullah-architect` and `abdullah-implementer` skills are separate manual tools and are not affected by this rule.

The supervisor supplies one `requirements` block containing the user's verbatim goal and amendment text. It is not the Architect's interpretation; a plan or summary that omits or narrows it does not replace it. Escalate a genuine conflict instead of silently resolving it.

## Interactive stage result (MCP `orchestrator_stage`)
`{"ok":true|false,"run_id":"...","stage":"plan|explore|implement|verify|review|accept|diagnose|integrate","agent":"architect|explorer|implementer|reviewer|null","agent_label":"Architect — Sol gpt-6.2-sol · High","started_at":"2026-11-18T14:32:05+01:00","started_at_offset":3600,"batch":{"label":"Batch 1/1","index":0,"total":1},"host":"codex|claude|antigravity","route":{"role":"implementer","provider":"opencode","worker_provider":"opencode-go","model":"...","effort":"high","billing":"go","configured":{...},"effective":{...},"route_source":"pinned|approved_fallback|approved_worker_fallback|ordinary_planning_trial"},"task":"...","expected":"...","status":"running|paused|blocked|uncertain|complete|awaiting_plan_approval","phase":"...","elapsed_seconds":12.3,"outcome":"complete|paused|blocked|error|uncertain","summary":"compact one line","report":{...bounded role report...},"error":null,"pause_reason":null,"progress_line":"✓ Implementer | ...","next_action":"orchestrator_stage|orchestrator_resume|orchestrator_reconcile|...","final_allowed":true|false,"progress":{"worker_stream_age_seconds":12.3,"supervisor_activity_age_seconds":45.0,"worker_stream_timestamp_status":"valid|unavailable|future","informational_only":true},"next":{...preview...}}`

`started_at` is the local wall-clock start with its UTC offset; `elapsed_seconds` is monotonic. The batch identity and agent label are captured before the stage can change them, so a verification result is reported as supervisor work rather than as the next Reviewer or Architect stage. `configured` and `effective` are both shown when a fallback or planning trial is selected.

`host` is the explicit controlling host (`codex`, `claude` or opt-in
`antigravity`) of the run; `route` is the resolved pinned execution route,
reported separately. A whole stage is bounded by `limits.max_stage_seconds`;
child check/Architect timeouts are clipped to remaining budget. Status also
carries `execution_environment`, a bounded `progression`/recovery view and
`consultation` state.

`report` is bounded: lists are truncated; never paste full logs or an entire plan into chat. One call executes exactly one stage. `ok` describes whether the tool completed, not whether the Architect approved the work; inspect `status` and the role verdict.

### Stage outcome vs run status
`outcome` describes the one attempt this call ran. `status` describes the whole
run. They are independent: a successful Implementer or Reviewer attempt leaves
the run `running` with a queued next stage, and an Architect `changes_required`
verdict ends its acceptance attempt successfully while the run enters a bounded
correction. `next_action` is the single current continuation for both `stage`,
`status` and `resume`. `orchestrator_stage` means the next engineering stage is
runnable; `orchestrator_status` means a live attempt/check is being observed and
must not be redispatched; `orchestrator_reconcile` keeps every explicit
uncertainty; `orchestrator_resume`, `orchestrator_consult` and `operator:` actions
remain human or consultation gates.

`stage_progress.terminal_source` says where a finished projection came from:
`journal` (authoritative end record), `ownership` (minimal identity-bound
terminal published at finalization, independent of the workflow-state save and
the optional anchor projection), `state` (bounded recovery after journal
rotation), or `unavailable`. `recovery_required: true` accompanies
`terminal_source: unavailable` and `outcome: unknown`; that attempt is never
presented as live, and `next_action` is `orchestrator_status` until an operator
inspects the run.

### Status line (additive, `orchestrator_status`)
`status_line` is deterministic, read-only and bounded. It is built from the
current attempt snapshot, the route persisted on the attempt's matching
dispatched job (falling back to its captured `stage_start.route`), launch
evidence and the existing safe task view; it never recomputes the active actor
from a mutable pin and never displays the pending-stage preview as the active
actor.

- `header`: short actor/role, provider and exact model, effort, batch and
  lifecycle with elapsed time. A worker uses the matching job's route when it
  exists (including an approved fallback marker), otherwise the captured attempt
  route and its recorded approval attribution. A Supervisor check shows the
  safe check ordinal (`check 1/2`) and the elapsed time from that check's
  recorded start, with no model or effort. A queued verification projection is
  named `Supervisor` with no model or effort.
- `detail`: brief task, last observed activity when useful, the recorded
  ownership/verification blocker when a projection is blocked, and what comes
  next. An Implementer correction uses the bounded `state.correction` task. Raw
  check argv, worker output and private reasoning never enter either line.
- `lifecycle`: `queued`, `preparing`, `launching`, `running`, `verifying`,
  `finished`, `blocked`, the recorded paused/blocked/uncertain state,
  `cancelled`, or `complete`. A finished stage can still have an active run;
  cancellation is never presented as successful completion.
- `revision`: a semantic fingerprint of run/attempt, actor, stage, lifecycle,
  model/effort, batch, task, next action and check ordinal. Identical quiet polls
  keep the same revision even while elapsed time ticks; elapsed-only changes are
  presentation, not a new milestone.
- Applicable but unavailable values are stated explicitly (`model unavailable`,
  `effort unavailable`, `elapsed unavailable`). A Supervisor/Operator
  projection omits model and effort because they do not apply.

### Continuation and ownership evidence
`next_action`, `next.action`, `progression.next_action` and
`recovery_classification.next_action` describe one decision from the same
evidence. A foreground attempt owner or a proven-live job/check implies
observation (`orchestrator_status`). A proven-stopped job with durable
`execution.json`, `report.json` and `completion.json` implies
`orchestrator_stage`, whose recovery gate consumes the finished attempt without
a second worker. A proven-stopped job or check without completion evidence
implies `orchestrator_reconcile`; the reconcile gate still refuses a live or
unproven identity and reports exactly which inspection the operator must
perform. Quiet activity alone never proves a stop. `final_allowed` is true only
when no owned attempt/check is live and no runnable authorized continuation
remains; a pending stage contention is a typed observation, not a failed launch.

Structured supervisor actions are returned complete in stage and status
payloads, including operator confirmation templates. Only display text (the
status line and compact progress message) is length-bounded.

## Wait contract (MCP `orchestrator_wait`)
`{"ok":true,"run_id":"...","attempt_id":"...","pending":true|false,"attached":true|false,"timed_out":false,"next_action":"orchestrator_wait|...","final_allowed":false,"status_line":{...},"stage_progress":{...}}`

- Read-only and bounded (1–60 seconds). It never takes the run lock, writes
  state, dispatches, or consumes a finished result.
- Pass the exact `attempt_id` when reattaching. A different current attempt
  returns `attached:false` and the current status instead of following it.
- `pending:true` carries `next_action:orchestrator_wait` and `final_allowed:false`;
  a finished attempt returns the saved stage/status action so the caller can
  consume it once through `orchestrator_stage`.
- A second `orchestrator_stage` call is not a wait primitive.

## Recap contract (MCP `orchestrator_recap`)
`{"ok":true,"run_id":"...","detail":"quick|developer","current":true|false,"text":"...","next_action":"...","facts":{...}}`

- `quick`: at most ~12 lines covering phase/agent, completed work, changed files, verification, decisions, outstanding issues and next action.
- `developer`: what was implemented, how it works, why the approach was chosen, important files/symbols, architectural decisions, actual test commands/results, and remaining limitations.
- A recap is deterministic and makes no model call. It is grounded in dispatch reports, the journal, checkpoints, diffs and verification evidence. `current:false` means an execution identity is uncertain; never present it as live state.
- Never claim an LLM's internal reasoning position was restored.

## Interruption and reconciliation contract
`orchestrator_interrupt` returns the persisted reason, the interruption record and termination results (`stopped`, remaining PIDs, method). Only `stopped:true` authorizes a duplicate retry. A verified stop leaves a resumable `paused` state; otherwise the run is `uncertain` and requires `orchestrator_reconcile`.

`orchestrator_reconcile` succeeds only when the recorded session/process tree is proven stopped. It clears `active_job`/`active_check`, records the reconciled attempt, and disarms any stale `retry_session` unless it belongs to the exact reconciled rate-limited attempt. A session must never be reused merely because it was saved. A `running` record with a recorded target may be reconciled only through the same containment proof, so the action reported by status is accepted for a proven-stopped target; a live or unproven identity still fails closed. Under the run lock, a stopped dispatch whose artifacts also pass the stage recovery gate (valid report and matching source) is preserved instead: reconciliation refuses and directs the caller to `orchestrator_stage`, so an available completion is never discarded as incomplete.

Every guarded dispatch writes a durable `launch.json` before the child starts. If no launch identity was persisted, normal reconciliation refuses to guess; the operator may inspect the exact environment and use `reconcile RUN_ID --launch-missing --evidence '<inspection>'`, which records an audited resolution and does not execute a model.

Checkout ownership is distinct from worker termination. `retire RUN_ID --reason ... --acknowledge ...` is administrative abandonment of an inactive run; it preserves reports/checkpoints, refuses live or uncertain execution, and records the operator and evidence. `checkout-recover` clears only an orphaned/stale registry record with the same evidence discipline. Neither command proves that an old worker terminated unless the record explicitly contains termination evidence.
