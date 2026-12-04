# Controlling chat and consent

The controlling chat is the single conversation that starts a run and follows its
saved continuation. It is a presentation and relay surface, not an authority
surface. This page states how a chat drives a run, which actions require a human,
and where the trust boundary sits.

## One turn, one current action

- `orchestrator_stage` runs exactly one foreground stage attempt. The host shows
  its own running indicator; the chat announces the agent, task and expected
  output before the call.
- Every stage, status, recap and recovery result carries one `next_action` and a
  typed `decision` with a stable reason code and prerequisites. Callers take that
  action instead of inventing one.
- Stage, status and wait also carry one ordered `progress` object:
  `announcement` (role or supervisor, model/effort when relevant, task and
  expected output), `events` (identity-bound activity, milestones and the
  outcome), and bounded `replay`. Deduplicate by `event_id` across repeated
  reads, waits, reconnects and replay; do not derive progress from raw logs.
  `check_progress` reports verification `completed`/`total`/`finished`, and a
  verification launch statement always says no model is active. A rewind to
  verification is a skipped stage (`outcome: rewound`) with zero launches, not
  a completed review. Missing, out-of-run, foreign or invalid evidence is a
  classified block with repair guidance, not permission for an automatic check
  rerun.
- `outcome` describes the attempt; `status` describes the run. A completed
  attempt may leave the run running with a queued next stage.
- `next_action=orchestrator_status` means observe the live attempt, never dispatch
  a second stage. `orchestrator_stage` is also refused while a live attempt owns
  the run; a host-yielded retry returns `pending: true` with the same saved
  `next_action` instead of a bare error.
- Reattached without the original foreground handle? `orchestrator_wait` takes
  the exact `attempt_id` and a bounded timeout (maximum 60 seconds), is read-only,
  never dispatches or consumes the result, and returns `next_action:
  orchestrator_wait` while the attempt is live.
- A pending wait, a live owned attempt, `next_action=orchestrator_stage/status/
  wait/resume/reconcile`, or `final_allowed: false` forbids a final answer. Keep
  waiting on the owned foreground invocation, or use `orchestrator_wait` in the
  same turn when it can no longer be joined, then advance through the saved
  action.
- Routine corrections, verification, review and acceptance need no approval. Do
  not wrap several stages in one call.

## Automatic runs and durable continuation

- `orchestrator_start` defaults to `automatic: true`. It starts one detached,
  per-run continuation owner (the existing `serve` stage engine, not a system
  service, scheduled task or second workflow) inside the same WSL runtime. The
  owner writes `continuation-owner.json`, advertises its own pid identity and
  follows the same stage, attempt, lease, evidence and consent gates.
- The owner survives the Desktop turn ending, the MCP stdio connection closing
  and a new chat opening. It does **not** survive stopping the whole WSL
  environment or the OS: an `orchestrator_attach` after such a restart starts a
  new owner from the durable state, never a duplicate admitted worker.
- `orchestrator_attach` is the supported attach/adopt call. It returns the same
  canonical status and progress as `status`, starts or restarts a missing owner,
  and records the one-time adoption of a proven-stopped v1.3.1 transient
  boundary. `status` and `wait` remain read-only: they never launch a
  replacement while an owner is live and never reset retry timing.
- `orchestrator_stage` on an automatic run attaches and relays instead of
  dispatching. Use `automatic: false` at start for the explicit foreground
  path; a per-call `manual: true` cannot turn an automatic run into a second
  dispatcher. A live worker, cooldown or queued next stage
  is reported as `pending`/`orchestrator_status`, not as a new dispatch.
- Automatic transient recovery is persisted with the run: at most five
  proven-stopped transient/rate-limit attempts per logical boundary, cooldowns of
  5, 10, 20, 40 and 80 seconds (capped at 300), and a six-hour recovery window.
  Timing and exhaustion stay attached to that exact boundary across phase changes
  and restarts. Within that window the owner retries only the affected stage without asking
  for an override, preserves eligible verification, and prefers the pinned
  route. It never infers a new route, paid escalation or fallback permission.
- Past the window, attempt cap, an unproven stop, a source/authorization gate or
  a deterministic failure, the run persists its exact blocked state and the
  owner stops. There is no spin, no fabricated progress and no terminal verdict.
- `orchestrator_interrupt` stops the exact owned attempt and is observed by the
  owner during a live worker and during cooldown. A later explicit
  `orchestrator_resume` restores authorized progression. `retry-boundary` resets
  a budget; it is not a one-attempt authorization.
- C: the owner may reconcile a proven-stopped attempt and resume directly. The
  same durable reconcile/resume events remain available to the Desktop trace.

## Consent gates and who can pass them

| Gate | Created by | Accepted only by |
|---|---|---|
| Explicit plan consultation | `plan_approval=true` at start | Interactive operator: `approve-plan <run> --confirm <challenge>` |
| Imported handoff | `approved_handoff` + `authorize_handoff` | The same protected operator confirmation |
| Worker/host fallback | A real failed dispatch | Interactive operator: `approve-fallback` / `approve-worker-fallback` |
| Sensitive route change | Route authorization request | Interactive operator: `authorize-route` / `switch-role` |

The `<challenge>` is `approve-plan:<run>:<digest>` and is derived from the
displayed proposal digest, checkout/lease identity, approval kind, plan revision
and amendment epoch. Take the exact value from `status`/`consult`; a command
copied while viewing an earlier revision, a bare `approve-plan:<run>` token or a
replayed confirmation is refused. An explicit or imported gate with missing or
legacy confirmation data is not admitted; it requires a fresh bound confirmation.

`orchestrator_consult` presents the proposal and records the user's verbatim
reply as discussion. A coordinator-supplied `response`, `decision`, `actor` or
tool argument carries **zero** human authority. The tool cannot advance a gate,
and its MCP schema has no `decision` field.

The trust boundary is the operator's control of the interactive terminal and the
OS account. A confirmation token typed by the operator in that terminal is
accepted; a token pasted from a model, a same-user process that allocates its own
TTY, or a fabricated transcript is a residual same-user risk, not a supported
consent route. No supported client advertises host-mediated elicitation
(Codex, Claude and Antigravity are all terminal-fallback), so the terminal path
is the only supported consent path. The server does not advertise an elicitation
capability; re-verify the host matrix before enabling one.

Approvals are persisted with the run, checkout identity, lease ID, approval kind,
proposal digest, plan revision and amendment epoch. A material amendment
invalidates older approvals and returns the run to consultation with a fresh
challenge for the new proposal. An imported handoff stays at
`awaiting_plan_approval` with `confirmed: false` until the protected terminal
approval runs.

## Retry and recovery

- A versioned retry ledger records attempts by phase, batch, plan revision,
  amendment epoch and lane.
- An attempt is reserved under the run lock before launch. A reserved attempt
  that never launched is recovered, not duplicated.
- A manual/foreground boundary allows at most one automatic redispatch after a
  proven-stopped transient failure with intact source. A normal automatic run
  uses the persisted five-attempt policy above. Deterministic failures get none.
  Polling, resume, a new job ID or changed wording cannot reset either budget.
- A proven-stopped transient Reviewer reset is an ordinary MCP resume, not an
  operator approval gate. Resume retries only the Reviewer and preserves a still
  eligible verification record; the same source, authorization, ownership and
  budget gates apply. Legacy generic reconcile copy is displayed truthfully from
  the typed decision without rewriting history.
- An authorized same-selection Reviewer refresh advances the authority epoch.
  Existing verification is then ineligible: the next stage rewinds to fresh
  verification before any Reviewer or Architect launch.
- An exhausted boundary blocks before dispatch and before an Architect
  acceptance call, and names the material replan or operator-scoped reset that
  would open a fresh boundary.

## Pause, restart and reconnect

- Interrupt, attach and resume preserve an unanswered gate.
- After a host-ended turn, reattach with `orchestrator_runs` then
  `orchestrator_attach` (or `status` for a read-only check) and take the returned
  action. An automatic run continues without that call.
- Silence is not evidence of failure. Observe the same attempt within its
  configured deadline; use `interrupt`/`reconcile` only through their typed
  results. The 45-minute marker, missing milestone/todo, old supervisor
  timestamp and absent inline progress never authorize interrupt, retry,
  completion or redispatch. Status exposes supervisor and worker-stream ages
  separately, both advisory.
- A host-ended turn is safely reattachable by run ID; a new session observes the
  same recorded attempt or consumes its durable result without relaunching it.
- A completed run is historical. Its recap names the durable last stage and
  drops resolved outstanding items.

## CLI and MCP parity

`orchestrator_status` and the CLI `status` expose the same next-action fields.
Protected approval commands are human-only and deliberately absent from the MCP
tool list. `orchestrator_stage`, `attach`, `status`, `recap`, `runs`, `interrupt`,
`reconcile` and `resume` are ordinary model-callable workflow tools; they cannot
grant consent.
