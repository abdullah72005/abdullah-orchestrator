---
name: abdullah-orchestrator
description: Run or resume Abdullah's durable, quota-aware software engineering workflow from one interactive Codex, Claude Code or Antigravity conversation (CLI or Windows desktop). Dispatches a strong Architect plus OpenCode Go Explorer, Implementer and independent Reviewer as visible foreground MCP calls, with automatic plan progression, safe interruption, evidence-backed recaps, deterministic recovery and recoverable checkpoints.
---

# Abdullah Orchestrator

One interactive conversation is the coordinator. The visible model (Luna Medium in Codex) talks to the user and invokes a bundled Python MCP supervisor. The supervisor owns execution state, process lifecycle, checkpoints, verification and recovery; a separate strong Architect (Sol High in Codex) makes consequential decisions. The **original** `abdullah-architect` and `abdullah-implementer` remain untouched.

Public product version **1.4.0**. The internal supervisor protocol remains
`3.1.0`, state/config schema `3`, and report contract `2`; a public tag never
renumbers them. `python3 scripts/orchestrator.py version` prints all identifiers.
See `docs/versioning.md` for upgrade and compatibility policy.

## Default mode: one interactive foreground conversation

Interactive foreground mode keeps the user in one Codex, Claude Code or
Antigravity chat, in the CLI or the Windows desktop app. For Codex, Luna Medium
is the usual coordinator. Invoke `$abdullah-orchestrator` and stay in the same
conversation.

- The strong Architect remains a separate worker; the Python supervisor remains deterministic.
- Every engineering stage is one visible foreground MCP invocation.
- Before dispatch, the coordinator sends one short chat line with the worker, model and effort, task and expected output.
- During the call, native progress appears on clients that render the supervisor's updates. This varies by client and version. Take announcements, activity and outcomes from the ordered `progress` object carried by stage, status and wait; never compose them from raw logs. `progress.announcement` names the role/supervisor, model and effort when relevant, task and expected output. `progress.events` carries stable `event_id` values ordered for bounded replay; deduplicate repeated reads, waits, reconnects and replay by `event_id` (run/attempt bound), not by text.
- Verification progress is supervisor work, not a model call. Use `check_progress` (`completed`/`total`/`finished`) and the launch statement ("no model is active") so a check ordinal or completed pass is reported while it happens, including the interval after the final check. An evidence rewind returns `outcome: rewound` with zero launches and the saved next step; never describe it as a completed review. A classified missing/out-of-run/foreign/invalid evidence block is not an automatic check rerun.
- When the call returns, the coordinator sends one short chat line with the outcome or verdict, its material reason, measured stage time from `elapsed_seconds`, and the saved next action. Failed and refused attempts get the same treatment; a preflight refusal says zero launches and names the reason and next actor.
- Every transition names the acting worker or says nobody is active, the current task or outcome, measured elapsed time and the concrete next step. A pending or preflight state says the model has not launched. Verification says no model is active and gives the current safe check ordinal, never check argv. A blocked result states whether the worker launched, the durable reason code, and who acts next; a prelaunch refusal reads as zero launches with an actionable next step.
- The coordinator proceeds to the next stage within the same conversation without asking the user to continue. Valid plans progress automatically unless the user explicitly requested a consultation.

### Automatic continuation and explicit foreground mode

`orchestrator_start` defaults to `automatic: true`. The supervisor starts one
per-run continuation owner (`continuation-owner.json`) in the same WSL runtime;
it is the existing `serve` stage engine, not a system service, scheduled task or
second workflow. The owner keeps the same saved run progressing after the
originating Desktop turn ends, after the MCP stdio connection closes, and after a
new chat opens. It does not survive stopping WSL or the OS; `orchestrator_attach`
then starts a new owner from durable state without duplicating an admitted
worker. `status` and `wait` stay read-only and never launch a replacement while
an owner is live.

`orchestrator_stage` on an automatic run attaches and relays canonical progress;
it does not dispatch, and a per-call `manual: true` cannot turn it into a second
dispatcher. Use `automatic: false` at start to choose the explicit foreground
path. One dispatcher owns a run for its lifetime: a second `serve` or foreground
stage observes instead of launching. Transient recovery is persisted: up to
five proven-stopped transient/rate-limit attempts per logical boundary with
5/10/20/40/80-second cooldowns (capped at 300) inside a six-hour window. Timing
and exhaustion are stored with that exact boundary and survive phase changes,
restarts and later return to the same boundary. Recovery
never infers a new route, paid escalation or fallback permission. A user stop,
source or authority gate, deterministic failure, unproven stop, expired window
or exhausted attempt cap ends the owner with the exact durable blocked state.
`retry-boundary` is a budget reset, not a one-attempt authorization.

### The controlling turn

`orchestrator_stage` runs exactly one attempt. Its `outcome` describes that
attempt; the run's overall `status` is a different value. A complete attempt can
leave the run `running` with a queued next stage, and an Architect
`changes_required` ends the acceptance attempt successfully while the run moves
to a bounded correction. After every stage or status result, send the milestone
in commentary and then take the supervisor's saved action in the same turn,
honoring the existing stop and authorization gates before choosing the next tool
call. Do not end a routine turn to ask for continuation.

For an Architect `changes_required` verdict with a runnable bounded correction:

1. Report the verdict and its exact reason in commentary.
2. Call `orchestrator_stage` once for the correction.
3. Continue in the same turn through supervisor verification, a fresh
   independent review of the corrected candidate, and Architect acceptance.

Do not ask the user to continue between routine stages. Stop only for an
explicit pause or cancel, an unresolved human authorization or consultation,
credentials or external access, or an irreducible technical blocker, and report
the exact recorded next action. A recoverable action that is still subject to a
human gate cannot be taken on the chat's own authority.

When attaching to a live attempt, use `orchestrator_status` to follow it at a
paced interval (for example after the host's native progress update, or roughly
every 30–60 seconds) and advance only when the supervisor reports that its next
engineering stage is runnable. While the chat still owns the foreground
`orchestrator_stage` call, await that call's result instead of starting a second
stage. `next_action: orchestrator_status` means observe; explicit uncertainty,
refusal, stale ownership and reconciliation keep their existing handling.

A pending or yielded foreground result is not completion. If the host returns a
pending wait while the same invocation can still be joined, wait on it again in
the same turn. If that invocation can no longer be joined but the durable attempt
is live, call `orchestrator_wait` with the exact `attempt_id` and a bounded
timeout and follow its saved action in the same turn. A second stage call while
the run lock is held returns `pending: true` with `next_action:
orchestrator_status` rather than a bare error; a second stage is never a wait
primitive. Never send a final answer while `final_allowed` is false, while an
owned attempt or check is live, or while `next_action` is
`orchestrator_stage`, `orchestrator_status`, `orchestrator_wait`,
`orchestrator_resume` or `orchestrator_reconcile`. Progress updates belong in
commentary; a final answer is appropriate only for a completed run, a genuine
user stop, or a gate that needs the user's action.

A host can end a turn on its own limits. An automatic run continues under its
durable owner; a new chat reattaches with `orchestrator_runs` then
`orchestrator_attach` (or read-only `orchestrator_status`), reads the saved
`next_action` and takes exactly that action: observe the same live attempt,
resume only when the run is paused, reconcile uncertain ownership, or run one
queued stage. A manual run follows the same rule but needs the explicit
foreground call. Refresh status after contention or a lost tool result. A genuine
permission gate names the exact protected action and preserved boundary; routine
corrections, verification, review and acceptance need no new approval.

The stage announcement and result belong in the current chat on Codex, Claude
Code and Antigravity, in CLI and desktop. The stage result supplies measured
duration even on clients without live rendering. Claude Code CLI `2.1.247`
showed native updates during testing. Codex CLI `0.169.1` showed tool start and
completion in the tested `exec` session. Antigravity progress rendering is
client-dependent; a bounded `progress.replay` is always returned for replay, and
it never costs an inference call. The read-only terminal observer is optional
and is not desktop GUI integration.

Startup, `status` and the read-only `status --follow` viewer include one
execution-environment line derived from the supervisor process itself, for
example `Running in Ubuntu (WSL2) · Project: /home/abdullah/my-project`. A
Windows desktop chat never makes a WSL supervisor report native Windows.

Legacy detached `start --background` mode is optional, is **not** the default, and must not be selected without the user's explicit authorization. It survives closing a chat only while WSL stays awake; a sleeping host cannot execute jobs.

## Setup

1. You do not need to read the references first; the ordinary loop is below.
   Load them only when needed: [operations and recovery](references/operation.md),
   [role policies](references/roles.md), [report contracts](references/contracts.md).
2. Copy the whole skill directory onto the WSL filesystem and run `python3 scripts/install_wsl.py` from its root. The installer links the skill into `~/.agents/skills/abdullah-orchestrator` (Codex discovery) and `~/.claude/skills/abdullah-orchestrator` (Claude discovery), refuses to overwrite unrelated files, and creates the editable config.
3. Edit `~/.config/abdullah-orchestrator/config.json`; verify the paid Go account and exact model/variant identifiers. Run:
   `python3 scripts/orchestrator.py doctor --project /absolute/dev/project`
4. Register the interactive MCP server once (or use `install_wsl.py --register-codex`, which also installs the per-server seconds timeout and `ABDULLAH_CONFIG` environment in `$CODEX_HOME/config.toml` and verifies the effective record twice):
   `codex mcp add abdullah-orchestrator -- python3 <SKILL_DIR>/scripts/orchestrator.py mcp`
   Then set the per-server timeout in `~/.codex/config.toml` and restart Codex:

   ```toml
   [mcp_servers.abdullah-orchestrator]
   command = "python3"
   args = ["<SKILL_DIR>/scripts/orchestrator.py", "mcp"]
   tool_timeout_sec = 18000
   ```

   Do not apply this timeout globally. Codex's 300-second default is too short for a legitimate Architect, Implementer or Reviewer stage. Five hours deliberately exceeds the default whole-stage (`max_stage_seconds`, 17,000 s) and per-child caps so the host cannot race the supervisor at the boundary; it is a communication upper bound, not a stuck-worker detector.

   For Claude Code **in WSL/Linux**, register the same server in the
   user-scoped MCP configuration with a server-scoped timeout in milliseconds,
   and set the foreground variable in the user settings or the controlling CLI
   environment, for example:

   ```json
   {"env": {"CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0"},
    "mcpServers": {"abdullah-orchestrator": {
     "command": "python3",
     "args": ["<SKILL_DIR>/scripts/orchestrator.py", "mcp"],
     "timeout": 18000000}}}
   ```

   Keep `mcpServers` in the user MCP store, not `settings.json`. `18000000` ms
   is five hours and must stay above the configured whole-stage bound with
   margin. Registration only configures the host's communication bound; it does
   not apply a timeout by itself. Start a **fresh** Claude session after changes
   and use `/mcp` to check the loaded entry; installer verification of the files
   is not proof that a running host loaded or connected the server.

   The WSL user store/settings are separate from the Windows Claude Desktop
   config sources. A Claude Desktop **WSL Code session** can still launch a
   registration sourced from the Desktop chat config; Desktop in-chat
   progress/observer behavior is unverified. Native Windows Claude Code
   sessions are unsupported by this repository's setup and registration is
   refused before any write. [Claude env vars](https://code.claude.com/docs/en/env-vars) ·
   [Desktop MCP sources](https://code.claude.com/docs/en/desktop#mcp-servers-from-the-claude-desktop-chat-app)

   If a WSL login shell does not resolve `claude`, set one absolute
   `ABDULLAH_CLAUDE_BIN` executable for the installer, doctor/preflight, manual
   command and Architect launch; it must also be present in the managed MCP
   entry environment (or the controlling CLI environment) so the stdio
   supervisor receives it. An invalid override fails clearly; `PATH` discovery
   is preserved when it is unset. Re-running the installer with it unset
   selects `PATH` discovery again and removes the stale managed override from
   the effective entry while preserving user-owned keys.
5. Restart Codex, open **one** chat with Luna Medium, and invoke `$abdullah-orchestrator`.

### Antigravity CLI in WSL2

The Antigravity CLI host is opt-in and **not yet live-certified**. The supervisor
refuses dispatch unless the installed `agy --help` advertises the exact headless
tokens its adapter requires (`--print`, `--model`, `--output-format`, plus
`--effort`/`--session` when those features are used). `agy` is not on PATH in the
candidate's validation shell, so treat a missing CLI as an actionable blocker,
not as success.

1. Verify the installed CLI yourself: `agy --version` and `agy --help`; keep the
   output for the run record.
2. Add `architect.antigravity` to your own config with a verified model id and
   `effort: "high"`, plus `auth` (`subscription`, `api`, `go`, `free` or
   `local`). Final acceptance still requires High; the shipped example
   deliberately has no Antigravity entry so existing Codex/Claude configs keep
   working.
3. Register the stdio MCP server in the installed CLI's settings, or merge it
   safely with an explicit path:
   `python3 scripts/install_wsl.py --register-antigravity --antigravity-settings <PATH>`.
   The writer refuses a missing/invalid file or a different schema, preserves
   unrelated servers, backs up privately before rewriting, repairs a stale
   orchestrator entry, records the environment and verifies twice. Without an
   explicit path it requires exactly one existing candidate and never
   auto-selects the first.
4. Keep a **server-scoped** communication timeout above `max_stage_seconds`
   with margin. The shipped bound is 18,000,000 ms (5 h) against a 17,000 s
   budget; `install_wsl.py` rejects an insufficient bound. Do not apply it
   globally. Per-tool foreground configuration on the installed `agy` is
   unverified in this environment.
5. Prompts, including large Arabic UTF-8 text, travel on **stdin**, never as
   argv. A structured terminal report is required; a clean process exit alone is
   not acceptance.

### Antigravity Windows desktop connected to WSL2

Run everything on the Linux side. The desktop conversation is only the
coordinator; running `agy` in its integrated terminal is not GUI integration.

```bash
python3 scripts/install_wsl.py --setup-desktop
```

The output records the actual `WSL_DISTRO_NAME`, absolute Python, checkout,
config, run-state, `opencode` and `agy` paths plus the Windows `wsl.exe` launch
bridge. Register that entry in the **desktop application's own MCP settings**,
not only in a terminal. If `agy`/`opencode` or the distro is unknown, the output
lists blockers; do not relabel a WSL supervisor as native Windows.

The runtime selects OpenCode V1 or V2 configuration based on the installed CLI version, supports the tested ranges `>=1.18 <2.0` and `>=2.2 <3.0`, and rejects untested versions. It never silently switches from paid Go to free models or from subscription auth to billed API credentials.

## Operations

Use the MCP tools below. Every tool except `orchestrator_start` and `orchestrator_runs` takes `run_id`. Do not invent tool names or bypass these operations with ad-hoc supervisor commands.

1. **Start a run** — `orchestrator_start` with the absolute `project`, a precise `goal`, and the required controlling `host` (`codex`, `claude` or `antigravity`). Other optional arguments: `plan_approval`, `require_explorer`, `allow_explorer`, `explorer_policy` (`none`|`on_demand`|`required`), `approved_handoff` plus `authorize_handoff`, `skip_doctor`, and `ordinary_planning_trial` (with `planning_trial_risk: "ordinary"`). New and legacy runs default to `explorer_policy=none` unless permission is explicit. It creates durable state and does **not** dispatch a worker.

   When the user attaches a brief, pass its absolute path in the `goal`; the supervisor copies referenced files into the run. For the CLI form, prefer `--goal-file` when a brief *is* the whole goal.

   `orchestrator_start` also accepts `max_parallel_writers: 1..3` (default 1)
   and an explicit `skills` object keyed by role and stable writer ID. Pass
   `skills` only with names the user actually requested. Show the resolved skill
   mapping and the permission-preflight `missing`/`advisories` from the start
   response. Parallel writers are an operator permission; the Architect chooses
   the actual count on the plan and the supervisor falls back to one with a
   durable reason when the base is not reproducible. An explicit one-writer
   assignment uses the ordinary single-writer path. Skill text never grants
   tools, permissions or scope; required tools are checked against the exact
   role's effective adapter profile, so an OpenCode Implementer skill cannot
   require a denied subagent/network action.

   The ordinary planning trial is an explicit, run-scoped opt-in for a task the
   operator declares ordinary before dispatch. It uses the pinned Codex Sol 6.2
   route at Medium effort for the **initial plan only**. If that plan contains
   high-risk work it is not admitted; resume for a fresh High plan. Replans,
   consequential diagnosis, integration and final acceptance always use the
   pinned High route. Do not opt in when the risk is unknown.
2. **Execute one stage** — `orchestrator_stage` with `run_id`. It runs exactly one of plan, explore, implement, verify, review, accept, diagnose or integrate. Announce the agent, task and expected output first. Never hide several stages in one call. A parallel `implement` stage still shows one role line; its result includes the per-writer assignment statuses and a fast lane can appear complete before a quiet sibling. If the host displayed no inline milestones, replay the bounded `progress.replay` list after the call. Only a `complete` writer report can enter the candidate; a `blocked` report preserves its partial work and stops for correction, and `needs_architect` routes to strong diagnosis. A blocked stage includes `permission_blocked` (authority) or `parallel_blocked` (writer report) with the exact action and resume step; correct that scoped authority/blocker, then resume. A prompt detected while a worker or check is still running stops it ahead of the normal deadline. Do not relaunch a completed sibling. If an operator commit or checkout change invalidates the admitted parallel source, stop for explicit reconciliation; do not reset or start a new writer against the new base. Plan approval reports an approved single-writer fallback (dirty base, proposal above permission, or pending route fallback) instead of demanding parallel-only prerequisites; when that fallback is reported, proceed with the ordinary single-writer path.
3. **Inspect status** — `orchestrator_status` with `run_id`. Deterministic compact status, bounded `plan_view`, active job/check, canonical verdict and reason, one current `next_action`/`next` continuation, a bounded `status_line`, and the run directory; makes no model call. Follow the same action from `status`, `stage` and `resume` instead of reconstructing policy in chat.
4. **Interrupt or pause** — `orchestrator_interrupt` with `run_id` and a short `reason`. Persists the interruption, terminates the process session and descendants, verifies termination and preserves changes. A verified stop leaves `paused`; an unverified stop leaves `uncertain`.
5. **Quick recap** — `orchestrator_recap` with `detail: "quick"` (the default). About 5–12 lines covering phase/agent, completed work, changed files, verification, decisions, outstanding issues and next action.
6. **Detailed developer explanation** — `orchestrator_recap` with `detail: "developer"`. What was implemented, how it works, why that approach was chosen, important files/symbols, actual test commands and results, and remaining limitations. It also returns every current-plan batch, invariant and acceptance criterion plus every recorded Reviewer finding with evidence, confidence and disposition, and resolvable run-scoped artifact references. Makes no model call.
7. **Amend requirements** — `orchestrator_amend` with `amendment` (exact text), `kind` and `architect_review`. `kind` defaults to `requirement`, which replans and invalidates affected evidence; use `kind: "correction"` only for a bounded implementation detail. It interrupts active work first when needed and leaves the run paused.
8. **Resume the same conversation** — `orchestrator_resume` with `run_id`, then continue with `orchestrator_stage`. Resume only marks the paused run runnable; it does not execute a stage. Pending-stage preflight can still block resume and lists the exact actions; a completed paid role's exhausted grant is shown as deferred rather than blocking unrelated work. Finished lanes whose durable results await collection and exact integration checkpoints need no new grant; a pending approved fallback is preflighted against the route it will actually use, so an unused primary does not block it. Do not bypass the gate or start a parallel lane before its authority reservation succeeds.
9. **Attach from a new conversation** — `orchestrator_runs` to list recent runs, then `orchestrator_status` for the chosen `run_id`. Read `status_line` and follow its saved `next_action`: observe a live attempt at a paced interval, resume only when instructed, reconcile uncertain ownership, or run one stage when indicated. Refresh status after contention or a lost result; never dispatch a second stage while an attempt is live.
10. **Reconcile an uncertain run** — `orchestrator_reconcile` with `run_id`. It succeeds only when the unified containment gate proves the recorded session, launch record, job/run markers, check token, descendants and escaped processes are all stopped. It also discovers parallel lanes whose execution is uncertain even when the parent has no `active_job`/`active_check`; completed siblings and any pending scoped authorization are preserved. It clears the stale active job/check and disarms unrelated retry sessions; it fails closed when any marked survivor remains. Never retry before reconciliation. If no launch identity was ever persisted, the **user** must inspect the exact situation and run the CLI `reconcile RUN_ID --launch-missing --evidence '<inspection>'`; this writes an audited resolution and does not execute a model.
11. **Plan approval / consultation** — automatic progression is the default: a valid plan goes to implementation without an approval gate regardless of risk, complexity or writer count. Only an explicit user request for design consultation (`plan_approval: true` at start, or an explicit ask later) creates a gate; the user answers **in the controlling conversation**, and the coordinator records that exact reply with `orchestrator_consult` (`run_id`, `response`, optional `decision: "accept" | "amend"`). `orchestrator_consult` never grants consent: accepting an unchanged proposal requires the bound human-interactive terminal command it returns (`approve-plan <run> --confirm <challenge>`), which the user runs themselves. Show that exact command from `status`/`consult` and wait; never claim to have approved it. A material reply creates a versioned amended plan and a fresh proposal-bound challenge. `approve-plan` is never an MCP tool; `approve-fallback` and `authorize-route` are likewise human-only. A model cannot approve its own plan or authorize its own paid route.
12. **Configure models** — `orchestrator_models` (optional `run_id`) is the discoverable configure-models entry point; CLI: `orchestrator.py models [ID]`. It shows provider, model, effort/variant, billing, metadata availability and effective pins for Architect, Explorer, Implementer and Reviewer, distinguishes the host-managed conversation model from the dispatched Architect, and lists which architect hosts are configured. Changes reuse config validation, the run `routes` override, `switch-role` preview/apply and `authorize-route`; unsupported or paid routes are refused before dispatch.
13. **Inspect run-scoped check exceptions** — `orchestrator_check_exceptions` with `run_id` lists automatic/scoped exceptions bound to this run, checkout, plan revision and exact argv. They never change shared configuration or another saved run, and never authorize paid routes, destructive actions, credentials or external access.
14. **Resolve checkout ownership** — a `checkout_conflict` result or `orchestrator_status` conflict is not retried. Inspect `orchestrator_runs` and the CLI `checkout-status --project PATH`. An inactive conflicting run may be retired with `retire RUN_ID --reason ... --acknowledge ...`; an orphaned registry record may be cleared with `checkout-recover --project PATH --owner RUN_ID --reason ... --acknowledge ...`; a legacy run may be adopted with `adopt RUN_ID`. These are **user-executed CLI actions**, not MCP tools and not routine stage calls. The coordinator must show the exact command and wait; it must not claim to have performed a protected action. Sensitive CLI actions are disabled by default (`authorization.sensitive_cli_enabled: false`); the user must enable them in the local config. An initializing owner only gets retry/status guidance, never retirement or adoption advice.
15. **Cancel a run** — the MCP server exposes no cancel tool. Interrupt first with `orchestrator_interrupt` (or the host's Esc cancel) and verify `stopped: true`. Then, only with explicit user authorization and after enabling `authorization.sensitive_cli_enabled`, run `python3 <SKILL_DIR>/scripts/orchestrator.py cancel <ID>` in the native shell; it writes a cancellation control request that a running supervisor consumes. A paused run is preserved for audit, not deleted.

## The workflow

For every engineering task use this loop:

1. Call `orchestrator_start` with the absolute project path, precise goal, and explicit `host`.
2. Before each `orchestrator_stage` call, post one short line using the
   returned `next` preview. Use `orchestrator_status` to get it when attaching
   to an existing run.

   **14:32 · Architect / gpt-6.2-sol High · Review webhook retries · Expected verdict**

   Use the local time, role, effective model and effort, short task, and
   expected output. Include the batch when it distinguishes work. For a
   supervisor check, use its role and task without a model label. When
   `config_route_differs` is true, include the configured and effective routes.

3. Call `orchestrator_stage` once in the foreground. Then post one short line
   with the outcome, measured `elapsed_seconds`, and the next action (`next`
   or `next_action`). Include a reason if the run is blocked or paused.

   **Review complete · 32.9s · Next acceptance**

   **Paused · 32.9s · Check timed out · Next reconcile**

   Use a concise clause for each detail. Expand only when the user needs to
   decide or act. Keep one stage per call.

   At milestones, include the useful engineering fact, not just status. A
   Reviewer result includes finding counts and material findings with severity,
   location, impact and requested correction; if the preview is capped, say how
   many were omitted and use `orchestrator_recap detail=developer` for all
   findings. An Architect acceptance line starts with its actual **PASS**,
   **CHANGES REQUIRED** or **BLOCKED** verdict, gives the reason, and states what
   happens next. A completed Implementer is not verified tests: say verification
   is pending until the supervisor has run the checks.

   After each successful Implementer milestone, add the short developer summary
   the user requested, in addition to the ordinary before/after stage lines:
   what changed, how it works, one or two key paths or symbols, the Implementer's
   observed test notes attributed to the worker, and whether supervisor
   verification is still pending. Keep it concise; expand only on request.
4. Repeat `orchestrator_stage` while the recorded next action is runnable, without
   asking the user to continue. Handle normal corrections, replanning,
   verification and supported recoverable failures yourself; do not replay
   completed work. Keep a safely observable running stage monitored rather than
   ending the turn. Stop only for explicit pause/cancel, unresolved sensitive
   authorization, credentials/external access or an irreducible technical
   blocker, and report the exact recorded next action.

The status/recap payload includes a bounded `progression` view with
`automatic`, `consultation_required` and a recovery classification plus the
recorded next action. Follow it consistently from `stage`, `status` and `resume`
instead of reconstructing policy in chat.

Run-scoped routine-check exceptions are created by the supervisor for ordinary
non-destructive checks in the approved plan (for example
`python3 -m unittest ...`). They are bound to this run, checkout, plan revision
and exact argv, revalidate executable identities before use, and are visible via
`orchestrator_check_exceptions`. They never edit shared configuration, affect
another saved run, or authorize paid routes, destructive actions, deployment,
credentials or external access. Shell wrappers and arbitrary downloads are
never auto-excepted; use the human-only `authorize-check` in your own
interactive terminal when a narrow check genuinely needs it. The supervisor
refuses it from a model-owned worker context or without the exact typed
confirmation.

On completion, give the short final handback: delivered behavior, verification
evidence, Architect verdict, material limitations and the final run state.

The planning result and `orchestrator_status` carry a bounded `plan_view`:
revision and approval state, summary rationale, main invariants, and each shown
batch's title, goal, acceptance, risk and verification purpose. Omitted counts
and the recap/report reference point to the full durable plan. Raw check argv is
not part of the chat view.

Do not poll with a model; status and recap are deterministic. Do not select the legacy background mode in an interactive chat.

### Attaching and the compact status line

`orchestrator_status` includes a bounded `status_line` built from the current
attempt, its captured route and existing launch evidence. It gives the actor,
provider and exact model, effort, batch and lifecycle with elapsed time, plus a
brief task, the last observed activity when useful and what comes next. Post its
`header` in bold followed by its `detail`:

> **Implementer · OpenCode Go / DeepSeek V4.1 Flash · High · Batch 1/1 · Running for 12m**\
> Correcting consent handling and calculator event accuracy. Last observed activity: shell command. Next: supervisor verification after the correction report.

Post the compact status on the first status read after attach or resume, and
again only when `status_line.revision` changes: run or attempt, actor, stage,
lifecycle, or the verification check. Identical polls where only elapsed time
ticked keep the previous commentary visible. Verification names the Supervisor
and the current safe check ordinal, never check argv; a worker summary never
includes raw output or private reasoning. The status endpoint stays deterministic
and read-only, and the foreground chat needs no auxiliary viewer or background
runner.

## Automatic progression and design consultation (opt-in)

Automatic progression is supervisor policy, not coordinator self-approval. A
valid plan proceeds to exploration/implementation without asking the user, and
risk, complexity and writer count never create an approval requirement. Do not
manufacture a consultation pause for an ordinary request to see the plan,
rationale or progress.

Use `plan_approval: true` only when the user explicitly asks for design
consultation before the plan is finalized, for example: “Ask me about
architecture and design choices before you finalize the plan.” The Architect may
then ask only about genuinely consequential ambiguity, and must not seek routine
confirmation.

With that opt-in, the strong Architect puts the proposed direction and concise
rationale in the plan `summary`, flags each consequential fork with its
trade-off and recommendation, and uses `blocker` only for a question that must
be answered before a valid plan can exist. Present the proposed plan and the
actual questions in chat. Then handle the user's reply **in the controlling
conversation**:

- A material answer or requirement change: record the exact reply with
  `orchestrator_consult` (`response`, `decision: "amend"`), which creates a
  versioned amended plan; then `orchestrator_resume` and `orchestrator_stage` to
  obtain it. The amendment carries the user's verbatim text.
- Acceptance of the unchanged proposal: `orchestrator_consult` records the
  discussion but cannot approve. Show the bound command from
  `consultation.accept_action` (also in status/consult `refusal.confirmation`)
  and wait for the user to run
  `operator: approve-plan <run> --confirm <bound-challenge>` in their own
  interactive terminal. A bare `approve-plan:<run>` token is refused.
- A stale reply or command (older proposal digest, checkout/lease, plan revision
  or amendment epoch) is rejected; show the current challenge and ask again.
- Host-mediated elicitation is not advertised by any supported client (Codex,
  Claude, Antigravity), so the terminal path is the only consent route.

Consultation is separate from sensitive authorization. Chat discussion and
answers inform the plan but cannot grant paid-route, destructive-operation,
deployment, credential or external-access authority. Approval of an earlier plan
never authorizes a revision. An unapproved consultation-gated plan cannot start
a writer through `orchestrator_stage` or `orchestrator_resume`.

## Interruption, questions and amendment

Silence alone never authorizes an interrupt or retry. The 45-minute
informational marker, a quiet heartbeat, elapsed time, a missing milestone or
todo update, an old supervisor timestamp and absent inline progress never
authorize completion or redispatch either. When the supervisor reports an
active Implementer, continue observing the same attempt within its configured
deadline. `stage_progress` now exposes supervisor lifecycle age
(`supervisor_activity_age_seconds`) separately from the latest valid
worker-stream event (`worker_stream_age_seconds`); either may be unknown. Report
the Implementer as active and waiting for its report, with the ages when
available, and call it an edit only when there is a timestamped edit observation.
Honor explicit user stops, confirmed host cancellation or disconnect, the
supervisor's configured deadline and a provider error where the evidence
distinguishes them; a bare exit stays unexplained until reconciled.

If a foreground tool call is still running, the user must use the host's cancel/interrupt action (for example Esc in Codex). A queued chat message cannot preempt an already-running tool. The MCP server receives the host cancellation notification and performs the same verified stop; it then returns the safe state.

At any point the user may interrupt and ask:

- What happened?
- What did you implement?
- How does it work?
- Why was it implemented this way?
- Which files changed?
- What tests passed?
- What remains?

Answer from `orchestrator_status` and `orchestrator_recap`. Keep routine summaries short. Give a developer-level explanation with source references, test commands and technical reasoning only when the user asks how or why, or when the change is consequential. If something is not recorded, say so; never invent live worker state.

If work was active when the interruption happened:

1. Call `orchestrator_interrupt` with a short reason (unless the host already cancelled the tool call).
2. Report the returned termination status. Never claim a worker stopped unless the result says `stopped: true`.
3. Call `orchestrator_recap` with `detail: "quick"`. If no final report arrived, say so.
   Preserve partial edits and report zero changed files only when checkout evidence supports it.

A verified stop leaves the run `paused`. If termination is uncertain, call
`orchestrator_reconcile` and wait for it to verify termination before starting
another writer. Before retrying, inspect the existing checkout diff and account
for prior work, including partial edits. Use `orchestrator_resume` before the
next stage and carry forward previously completed work.

If the user changes requirements:

1. Call `orchestrator_amend` with the exact amendment.
2. Use `kind: "requirement"` (the default) when the change affects requirements, acceptance, architecture or risk; use `kind: "correction"` only for a bounded implementation detail.
3. Call `orchestrator_resume`, then continue with `orchestrator_stage`.
4. Never replay completed valid work. The supervisor preserves accepted batches, changed files, reports and checkpoints and invalidates only affected downstream evidence.

Recovery from a new chat: `orchestrator_runs` → `orchestrator_status`, then take
the returned `next_action` — observe a live attempt, resume a paused run,
reconcile uncertain ownership, or run the queued stage. A host-ended turn is
reattached the same way without replaying a live dispatch.

## Recaps

- Default answer: `orchestrator_recap` with `detail: "quick"` (about 5–10 lines).
- For “how did you implement this?”, “why this design?”, “what tests?”, “what files?”: use `detail: "developer"`.
- Answer from the returned evidence. Cite files, test commands and log paths. If something is not recorded, say so. Do not generate generic explanations or spend a strong-model call on routine recaps.
- A difficult technical question that genuinely requires new reasoning may be escalated explicitly; routine status never is.

## Engineering principles

- Strong Architect owns difficult invariants, critical code inspection, conflict resolution and final acceptance. Cheap workers handle exploration, implementation and independent review. A serious Reviewer finding cannot be voted away by multiple cheap agents.
- The user's verbatim goal and amendments are handed once to Implementer and Reviewer as a `requirements` block, separate from the Architect's interpretation. A plan that omits a user requirement does not replace it.
- The fresh Reviewer receives the acceptance criteria, the observed batch delta index and the supervisor's independent check results through a digest-bound read-only projection inside the checkout. It does not receive the Implementer's conclusions.
- An explicit Implementer `needs_architect` goes straight to strong diagnosis with its question and evidence. A routine, attributable check failure gets at most one cheap retry before diagnosis. A clear new user requirement triggers a versioned strong replan and leaves nothing stale authorized.
- **Superpowers scoping:** inside an active orchestrator stage, do not use the `writing-plans`, `executing-plans` or `subagent-driven-development` skills: the supervisor already owns plans, sequencing and dispatch. Keep `systematic-debugging` for real failures and focused test-driven development for the behavior being changed. Brainstorming may precede an unsettled run. The standalone manual `abdullah-architect` and `abdullah-implementer` skills are unaffected and remain separate tools.
- Architect can synchronously dispatch and consume cheap Explorer findings during planning or diagnosis through `orchestrator.py explore`, only when the run's explicit `explorer_policy` permits it. Missing/legacy policy means no nested dispatch.
- No recursive supervisor dispatch: every dispatched worker is marked (`ABDULLAH_AGENT_CONTEXT`, and the Architect also `ABDULLAH_PARENT_JOB`), and `create_run` refuses to start another run from that context before reading config or writing state. Only the controlling host conversation creates runs; a worker that needs more work returns its report instead.
- Risk-based QA: one fresh Reviewer for ordinary behavior, targeted finding verification when useful, no fixed jury, no endless debate.
- Supervisor runs the approved checks and records the actual worktree fingerprint and Docker source identity. Never accept a green run against a stale or unrelated checkout.
- Size handoffs comfortably for worker contexts. New workers for batches and substantial corrections; coherent briefs, bounded retries, no context-rot loops.
- Optimize quota: strong calls only for planning, consequential diagnosis and acceptance/amendment reassessment—not heartbeats, log transport, routine recaps or repeated completed phases.
- **Fallbacks require explicit approval**: after a genuine rate limit or model blocker, ask the user before one Codex Luna / Claude Haiku dispatch. There is no automatic fallback; approval covers one attempt only. Fallback consent belongs to the parent run: a parallel lane never copies or spends it, an admitted transaction resolves containment and the pinned primary first, and any lane-to-single switch is an explicit parent-owned recovery transition.
- Trusted *development* mode allows local Docker/test commands and local `.env` edits unattended; never implicitly push/deploy, operate on production, or perform broad destructive actions.
- **Tool routing (hybrid)**: use LeanCTX MCP (`ctx_read`, `ctx_search`, `ctx_tree`, `ctx_compose`) for reading/search/context; run Python, tests, Docker, Git, `orchestrator.py`, and Explorer dispatch through the native shell. Never route execution through `ctx_shell`.
- The optional read-only observer `python3 <SKILL_DIR>/scripts/orchestrator.py status --run <ID> --follow` shows the next stage before dispatch, ticks elapsed time and observed activity, then shows the outcome, measured time and next action. The normal chat workflow uses the stage announcement and result above.

## CLI fallback

The MCP tools are the primary interface. The same durable operations remain available if MCP is unavailable:

```bash
python3 <SKILL_DIR>/scripts/orchestrator.py stage <ID>
python3 <SKILL_DIR>/scripts/orchestrator.py status <ID>
python3 <SKILL_DIR>/scripts/orchestrator.py wait <ID> --attempt-id <ATTEMPT> --timeout-seconds 20
python3 <SKILL_DIR>/scripts/orchestrator.py status --run <ID> --follow   # read-only live observer
python3 <SKILL_DIR>/scripts/orchestrator.py models [ID]                  # configure-models view
python3 <SKILL_DIR>/scripts/orchestrator.py consult <ID> --response "..." [--decision amend|accept]
python3 <SKILL_DIR>/scripts/orchestrator.py check-exceptions <ID>
python3 <SKILL_DIR>/scripts/orchestrator.py authorize-check <ID> --argv '["python3","-m","unittest"]' --reason "..." --authorized-by "operator" --confirm check-exception:<ID>:<sha12>
python3 <SKILL_DIR>/scripts/orchestrator.py recap <ID> --detail developer
python3 <SKILL_DIR>/scripts/orchestrator.py interrupt <ID> --reason "user stop"
python3 <SKILL_DIR>/scripts/orchestrator.py amend <ID> --text "requirement change" --architect-review
python3 <SKILL_DIR>/scripts/orchestrator.py resume <ID>
python3 <SKILL_DIR>/scripts/orchestrator.py reconcile <ID>
python3 <SKILL_DIR>/scripts/orchestrator.py runs
python3 <SKILL_DIR>/scripts/orchestrator.py pause <ID>
python3 <SKILL_DIR>/scripts/orchestrator.py cancel <ID>
```

**Danger: the CLI `start` command is not state-only.** Unlike the MCP
`orchestrator_start` tool, `orchestrator.py start` creates the run and then runs
the supervisor loop in the foreground when `--background` is absent, dispatching
real workers immediately:

```bash
# This dispatches real models as soon as it starts:
python3 <SKILL_DIR>/scripts/orchestrator.py start \
  --project <ABSOLUTE_PROJECT> --goal-file <GOAL_FILE> --host codex
```

Use the MCP `orchestrator_start` tool (state only) for the interactive workflow.
Only an operator who explicitly wants the legacy supervised loop should run the
CLI form, and `--background` detaches it instead. This distinction caused a real
incident during the 2026-11-16 E2E run: a timeout-bounded foreground `start`
dispatched plan and implement before being interrupted. The supervisor contained
it correctly, but quota was spent without intent.

`pause` and `cancel` write control requests consumed by a running supervisor;
they are not substitutes for a verified `interrupt`.

All run commands accept either a positional `<ID>` or `--run <ID>`, never both. For example `resume <ID>` and `resume --run <ID>` are equivalent.

## Model configuration

One discoverable entry point shows every role: MCP `orchestrator_models`
(optional `run_id`) or CLI `python3 <SKILL_DIR>/scripts/orchestrator.py models
[ID]`. It distinguishes the **host-managed conversation model** from the
**dispatched Architect**, and reports provider, model, supported effort/variant,
billing route, metadata availability and effective pins for Architect, Explorer,
Implementer and Reviewer. `architect_hosts` shows which of `codex`, `claude` and
`antigravity` are configured; an unconfigured Antigravity entry is a normal
state for existing installations.

All model routes are read from `~/.config/abdullah-orchestrator/config.json` (or `ABDULLAH_CONFIG`) on every operation:

- **Architect** — `architect.codex`, `architect.claude` and (opt-in) `architect.antigravity` select the model and effort for each host. The shipped default is `gpt-6.2-sol` at `high` for Codex and `claude-opus-5-5` at `high` for Claude. The value is passed through unchanged, so confirm it against the installed host catalogue; keep `auth: "subscription"` unless the user authorized another explicit billing route. Final Architect acceptance always uses the High route, including after an ordinary Medium planning trial; an Antigravity default below High is refused.
- **Workers** — `workers.explorer`, `workers.implementer` and `workers.reviewer` select a fully qualified `provider/model` ID, an optional `provider` (must match the prefix), `variant`, and `billing`. The default remains `opencode-go/...` with `billing: "go"`. Non-Go routes (`subscription`, `api`, `free`, `local`) require an explicit human `authorize-route` grant bound to the role, run and exact route; a route-scoped fallback needs separate one-dispatch consent.
- **Discovery** — `opencode models --verbose` (V1, includes variants) or `opencode models` (V2, IDs only), then `python3 scripts/orchestrator.py doctor --project <abs>` to confirm `route_models_listed`, `variant_verified`, `billing_preflight`, `provider_availability` and resolved routes.

Three safe operations: change **defaults** for future runs with the validated,
backup-first CLI `set-default --role ROLE --route JSON` (preview; add `--apply`
and its `--confirm`, plus `--accept-billing-change` for a billing change) —
existing run pins are untouched and existing evidence stays valid; override
routes for **one new run** via `orchestrator_start` `routes` or `start
--routes`; change a role at an **existing safe boundary** with the existing
`switch-role` preview/apply plus `--confirm`. Preview is read-only and may run
with the sensitive flag off; a same provider/model/effort/billing rebind may
apply with `--refresh-binding` under the same interactive confirmation. A stale
preview, an active-stage switch, an unsupported selection or an unauthorized
provider/billing change is rejected. `set-default` is human-only and refuses a
model-owned worker context.

Worker routes are pinned at creation with a redacted provider/config fingerprint. The supervisor never silently switches provider, model, variant or billing, and never claims a dollar cap. Do not edit the config on the user's behalf or bypass validation. Configuration is user-owned: show exact values and ask before changing it. Set routes before `orchestrator_start`; editing the config mid-run marks the run `config_changed` and blocks further stages. A new run requires an explicit `host: "codex"` or `"claude"`. Full reference: `docs/configuration.md`.
