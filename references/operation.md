# Interactive operation and trust boundaries

Copy the **entire** skill directory onto the WSL filesystem. Run `python3 scripts/install_wsl.py`, edit `~/.config/abdullah-orchestrator/config.json`, then `python3 scripts/orchestrator.py doctor --project /abs/dev/repo`. Requires Python 3.10+, git, Codex CLI, OpenCode CLI, and Docker/Compose for Docker projects; Claude Code CLI only for Claude mode. No extra Python dependencies.

Model routes are configured, not hard-coded: `architect.<host>` selects the strong model/effort, and `workers.<role>.provider`/`.model`/`.variant`/`.billing` selects the worker route. The unchanged `opencode-go/...` route with `billing: "go"` retains the legacy Go consent; any other provider, or any inspectable Go endpoint/package/model remap, needs explicit `api`/`subscription`/`free`/`local` billing and, where preflight requires it, an exact human `authorize-route` grant. Preflight, the pinned fingerprint, Doctor and the spawned child share one effective routing configuration, including supported ambient inline routing fields and generated worker controls; see [`../docs/configuration.md`](../docs/configuration.md#effective-child-routing). Set routes before starting a run, because changing the config mid-run marks the run `config_changed` and blocks stages. Full reference: [`../docs/configuration.md`](../docs/configuration.md).

The installer links this one skill into `~/.agents/skills/abdullah-orchestrator` (Codex) and `~/.claude/skills/abdullah-orchestrator` (Claude), refuses to overwrite unrelated files, and never modifies the user's original two skills or global OpenCode settings.

## One conversation, visible stages

Interactive foreground mode is the default. The user opens **one Codex chat** with Luna medium as the visible coordinator and invokes `$abdullah-orchestrator`. The strong Architect remains a separate Sol High worker, and each engineering stage runs as its own visible foreground MCP call. Register the bundled stdio MCP server once:

```bash
codex mcp add abdullah-orchestrator -- python3 /abs/path/to/abdullah-orchestrator/scripts/orchestrator.py mcp
```

`install_wsl.py --register-codex` can perform that registration. New runs must
name their controlling host explicitly (`orchestrator_start` requires `host:
codex|claude|antigravity`; the CLI requires `start --host`). There is no silent
Codex default, and resume refuses a host that contradicts the persisted run.
Antigravity is opt-in: it needs `architect.antigravity` and a verified `agy`
whose `--help` advertises the headless tokens; missing capabilities block
dispatch instead of falling through to Claude. See the installation guide for
the CLI/desktop setup and the validated timeout bound.

For Claude Code, register the same stdio server as a user-scoped server only
when explicitly requested:

```bash
python3 scripts/install_wsl.py --register-claude
```

The installer uses `claude mcp add --scope user --transport stdio
abdullah-orchestrator -- <python> <SKILL>/scripts/orchestrator.py mcp`, then
writes the documented millisecond `"timeout"` and `ABDULLAH_CONFIG` environment
into the user MCP store and `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` into the user
settings, each with a private `0600` backup. It treats an identical registration
as a no-op, repairs a stale user-scoped orchestrator entry, refuses a server in
another scope, distinguishes inspection/CLI failure from "server absent", and
rolls back only an artifact created by that invocation. The effective record is
reloaded twice; a missing CLI or unverifiable write exits non-zero and prints
the exact manual setup. The equivalent manual split (only for fallback) is:

1. Foreground environment in the interactive Claude host settings
   (`~/.claude/settings.json`, or `$CLAUDE_CONFIG_DIR/settings.json` when that
   variable is set): `{"env": {"CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0"}}`.
2. User-scoped MCP server entry in `~/.claude.json` (or the custom config
   directory's `.claude.json`), **not** in `settings.json`:

```json
{
  "mcpServers": {
    "abdullah-orchestrator": {
      "type": "stdio",
      "command": "<PYTHON>",
      "args": ["<SKILL>/scripts/orchestrator.py", "mcp"],
      "timeout": 18000000,
      "env": {"ABDULLAH_CONFIG": "<CONFIG_JSON>"}
    }
  }
}
```

`claude mcp add` does not install the per-server timeout. Either register with
the printed `claude mcp add-json --scope user ...` command (its JSON includes
`timeout` and `env`) or add `"timeout": 18000000` and the environment to the
existing entry and confirm it in `~/.claude.json`.
`CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` belongs in the controlling interactive
host (environment or host settings), not merely the MCP child environment.
Preserve unrelated settings/servers; a repeated identical registration/merge is
a no-op.

A whole foreground stage is bounded by `limits.max_stage_seconds`; individual
checks and the strong call are clipped to the remaining budget, so a sequence of
individually legal children cannot outlive the interactive host timeout.

The MCP server exposes small foreground tools:

| Tool | Purpose |
|---|---|
| `orchestrator_start` | Create durable run state; no worker dispatch |
| `orchestrator_stage` | Run exactly one stage in the foreground |
| `orchestrator_status` | Deterministic compact status, bounded plan view and canonical verdict; no model call |
| `orchestrator_recap` | Quick or developer recap from persisted evidence; no model call |
| `orchestrator_interrupt` | Persist, terminate and verify an interruption |
| `orchestrator_amend` | Persist an amendment; interrupt first if needed |
| `orchestrator_resume` | Mark a paused run runnable; does not execute a stage |
| `orchestrator_reconcile` | Clear a proven-stopped uncertain attempt; fails closed |
| `orchestrator_runs` | List recent runs for new-chat recovery |

Plan approval, fallback authorization, route grants and worker-fallback consent are deliberately **not** MCP tools. A model cannot approve its own plan, authorize its own fallback, or grant its own billed route. Automatic progression is the default: a valid plan proceeds without approval, and risk/complexity/writer count never create a gate. Only an explicit design-consultation request (`plan_approval: true`) pauses; the user answers in the controlling conversation and the coordinator records that exact reply with `orchestrator_consult` (a material reply versions the plan; acceptance requires the bound terminal `approve-plan <run> --confirm <challenge>` command from status/consult). Legacy/manual `orchestrator.py approve-plan`, `approve-fallback`, `authorize-route` and `approve-worker-fallback` remain human-only CLI actions with exact typed confirmation, and the MCP server rejects those names.

Each `orchestrator_stage` call runs one stage in the foreground. Send one short
line in the current chat with the worker, model and effort, task and expected
output before calling. After the call, send one short line with the outcome,
measured `elapsed_seconds` and next action. Include the reason for a blocker or
pause. Native live rendering varies by client. The read-only observer is
optional.

The planning result carries `plan_view`: revision and approval state, summary
rationale, main invariants, and each displayed batch's title, goal, acceptance,
risk and verification purpose, plus omitted counts and a recap/artifact
reference. `orchestrator_status` returns the same view for reconnect. Raw check
argv is not included. `orchestrator_recap detail=developer` is the read-only
detail path for omitted items: it lists every current-plan batch, invariant and
acceptance criterion and every recorded Reviewer finding with location,
evidence, confidence and disposition. That plan/finding detail has no pagination
bound; other developer-recap lists keep their labeled bounds, and the compact
preview and quick recap remain bounded. Its returned `artifacts`
reference resolvable files inside the run directory, including `state.json` and
the current Reviewer report when present. A blocked plan exposes its decision
question and rationale through the current attempt; its report reference is used
only with the recorded digest, loaded run, current plan job, plan revision and
amendment scope, and otherwise the saved bounded fields are shown with the
artifact marked unavailable. Review previews place critical, high, medium and low
findings first in recorded order within a severity, report
`findings_omitted_count`, and leave the stored report's evidence and ordering
unchanged. Status and the accept result carry the canonical Architect verdict
and reason even when the run routes immediately to a correction; the acceptance
line presents that verdict as **PASS**, **CHANGES REQUIRED** or **BLOCKED**.
A completed Implementer report is not proof that tests passed; identify
verification as pending until the supervisor runs it.
After a successful Implementer milestone, add the requested short developer
summary: what changed, how it works, key paths or symbols, the worker's test
notes and pending supervisor verification. Give the short final handback when
the run completes.

Plan approval is opt-in. The default plan continues automatically, and an
ordinary request to see the plan or its rationale is not an approval pause. Only
an explicit request such as “Ask me about architecture and design choices before
you finalize the plan” should start the run with `plan_approval: true`. That
Architect puts the rationale in `summary`, flags consequential forks with
trade-offs and a recommendation, and uses `blocker` for a question that must be
answered before a valid plan exists. Present the proposal and actual questions
in chat. Handle the reply in the controlling conversation: a material answer or
requirement change is recorded with `orchestrator_consult` (`response`,
`decision: "amend"`), which creates a versioned amended plan; acceptance of the
unchanged proposal must be run by the user in an interactive terminal as
`approve-plan <run> --confirm <bound-challenge>` shown by status/consult, because
`orchestrator_consult` cannot grant consent. A reply or command bound to a
superseded proposal digest, checkout/lease, plan revision or amendment epoch is
rejected. Discussion cannot grant paid-route or destructive authorization, and
approval of an earlier plan never authorizes its revision. Legacy/manual
`approve-plan` stays available to a human but is not part of this flow.

Compliance is supervisor-enforced, not just prompt text: `progression` in
status/stage/resume reports `automatic`, any consultation requirement and a
bounded recovery class. Routine corrections, verification and supported
recoverable failures continue without asking the user; explicit pause/cancel,
sensitive authorization, credentials/external access and irreducible blockers
stop the run. Run-scoped routine-check exceptions may admit an exact
non-destructive plan argv (never a shell wrapper or paid/destructive action) and
are visible with `check-exceptions`; they never alter shared config or another
saved run.

```bash
python3 scripts/orchestrator.py status --run <RUN_ID> --follow
```

The observer shows the next stage's role, route, task and expected output while waiting, then ticks elapsed time with the latest observed activity, and finally the outcome, measured elapsed time and next action. It follows the run across stages until a final state; `Ctrl-C` only closes the viewer. Redirected output switches to a plain-text mode. `orchestrator_status` also exposes the same snapshot as an additive `stage_progress` field. When reattached without the original foreground invocation handle, `orchestrator_wait` provides a bounded (maximum 60 second), read-only, attempt-scoped wait; it never dispatches or consumes the result. Supervisor lifecycle age and the latest valid OpenCode worker-stream event age are separate advisory fields; a fresh structured event updates the worker age even when the activity label is unchanged, and missing/invalid timestamps are reported as unknown. The 45-minute marker, a missing milestone or todo, an old supervisor timestamp and absent inline progress never authorize interrupt, retry, completion or redispatch.

The plan view, finding preview and verdict are read-only projections of durable
state. Presenting or discussing them in chat never grants approval, changes a
plan or authorizes execution.

When the client supplies a valid `progressToken`, the stage call emits advisory `notifications/progress` updates at roughly one update per second, scoped to the attempt that call admitted. They carry a bounded message, a strictly increasing `progress` value and no `total`; tokenless calls and refused calls emit nothing, and cancellation or teardown stops them. Claude Code `2.1.247` renders these natively in its TUI. A stage tool call may run for several minutes; it must never contain several stages or an entire hours-long run.

Codex waits at most `mcp_servers.abdullah-orchestrator.tool_timeout_sec` for one `tools/call`. Configure it per server in `~/.codex/config.toml` and restart Codex:

```toml
[mcp_servers.abdullah-orchestrator]
command = "python3"
args = ["<SKILL_DIR>/scripts/orchestrator.py", "mcp"]
tool_timeout_sec = 18000
```

The previously observed 300-second default is too short for a legitimate foreground stage. Five hours deliberately exceeds the default `limits.max_stage_seconds` (17,000 s) and the per-child caps (14,400 s), leaving bounded cleanup before the host timeout. Keep the MCP bound strictly above the largest configured stage cap. This is a **communication** upper bound, not a stuck-worker detector. `limits.max_stage_seconds` bounds the whole stage; the guard, process-session liveness checks, user interruption and reconciliation handle exits, hangs and uncertain ownership. A running Codex session keeps its old client configuration, so restart after editing the file.

Cancellation is not an MCP tool. Interrupt first with `orchestrator_interrupt` (or the host's Esc cancel) and confirm `stopped: true`; then, only with explicit user authorization, the CLI `cancel <ID>` writes a cancellation control request that a running supervisor consumes. A paused run is preserved for audit.

The legacy CLI `start` is **not** equivalent to the `orchestrator_start` MCP tool: without `--background` it creates the run and immediately serves it, dispatching real workers stage after stage. Use the MCP tool for state-only creation in the interactive workflow. `start --background` is an optional detached mode for unattended operation. It is **not** the default and must not be selected without the user's explicit authorization. Its supervisor survives closing a chat only while WSL stays awake; a sleeping laptop cannot execute jobs.

## Supervisor ownership and interruption

The Python supervisor remains authoritative. It persists dispatch intent before launch, records the model/billing route, source snapshot, git HEAD, changed-file hashes, logs, worker session ID, parsed report and separate verification evidence.

Every worker is launched under a **guard** process that is a session and process-group leader and holds a lease pipe from the supervisor:

- liveness scans `/proc` for the whole session/process group and checks start time, not only `os.kill(pid, 0)`;
- zombies are not treated as live;
- a reused PID is rejected as a different execution;
- termination records descendants before killing the parent, sends SIGTERM then SIGKILL, and verifies the session is stopped;
- if the host connection or supervisor dies, the lease pipe closes and the guard kills the worker tree;
- an operation whose ownership cannot be proven is marked `uncertain`; no duplicate worker may be launched.

Source integrity and process containment are independent gates. A read-only
stage that edits source blocks and preserves the edit, report and diagnostics
only when the whole execution is proven stopped. A leader exit, error class or
valid report is not proof; if a marked child survives (for example after
`setsid`), the exact job identity remains `uncertain` and must be reconciled
before replay. A clean stopped mutation is `blocked` without requiring phantom
reconciliation. No rollback/reset/clean is performed.

Route-grant consumption is stored in `route-grants/ledger.json` with its own
lock and reservation IDs, so a parent Architect save cannot erase a nested
Explorer's usage. `restore-run` validates the complete backup (identity,
project, schema, inactive status) before atomically writing, and preserves the
previous state under `restores/`.

A queued chat message cannot preempt an already-running foreground tool. The user must use the host's cancel/interrupt action (for example Esc in Codex); the MCP server receives the cancellation notification, stops the process session and finalizes the safe state before returning.

`orchestrator_interrupt` writes the interruption request, signals the active execution, verifies termination, preserves partial work and returns a developer recap. A verified stop leaves the run `paused`; an unverified stop leaves it `uncertain`. Resume and reconcile are separate steps. An uncertain session is never reused until reconciliation proves the previous attempt stopped.

At any time the user may interrupt and ask what happened, what was implemented, how it works, why it was done that way, which files changed, which tests passed and what remains. The coordinator answers from `orchestrator_status` and `orchestrator_recap` (`quick` for short summaries, `developer` when the user asks how or why), citing recorded files, commands and results and admitting missing evidence. Routine summaries stay short. After an interruption the coordinator never blindly repeats completed work; it resumes the same run or reconciles an uncertain termination first.

Amendments are persisted in run state and the journal. `architect_review: true` (or an amendment before any plan exists) is a **material** amendment: it archives the prior versioned plan, moves accepted batches to `accepted_history` with the invalidating amendment ID, clears current acceptance/verification/review evidence, and routes through Architect diagnosis to a new versioned plan with fresh invariants, acceptance criteria and checks. A minor implementation correction stays on the current plan and becomes a bounded correction. Previously accepted work is preserved as history but is not treated as valid under the amended plan until it is replanned and reverified.

Risk depth is deterministic and configurable through `risk_policy`: mechanical batches may skip the separate reviewer but still require supervisor checks and Architect acceptance; ordinary batches require independent review; high-risk batches require independent review and at least two verification commands. Unknown risk classes fail closed.

`status`/`recap` expose recorded usage: strong and cheap calls, reported tokens/cache, elapsed time, failed/interrupted attempts, corrections, human interventions and reported provider cost where available. Subscription quota and monetary billing are never inferred; unavailable fields remain null. `usage.note` states this explicitly.

Worker prompts are bounded by `limits.max_context_chars`; truncation is explicit and tells the worker to inspect referenced files directly. This is the supervisor's handoff budget, not a guarantee about the external CLI's own context management; no automatic 70% compaction is claimed.

Automatic application-repository Git commits are disabled by default. Supervisor state, journal, dispatch artifacts, reports and verification evidence are the checkpoint mechanism. `git commit --only` is not used as an isolation guarantee; an opt-in Git checkpoint strategy is not enabled.

## Recovery guarantees and limits

State is stored on WSL Linux disk in `~/.local/state/abdullah-orchestrator/runs/<ID>`. State writes use fsynced temporary files plus atomic replacement and directory fsync; each run has immutable dispatch artifacts, a durable `journal.jsonl`, checkpoints, reports and verification logs. Recovery from a new chat uses `orchestrator_runs`, then `orchestrator_status`, and follows its saved `next_action`: observe an active attempt, resume only if indicated, reconcile uncertain ownership, or run the queued stage. A host can end a turn independently; reattach without duplicating a live dispatch.

A completed artifact is only recovered as complete when its recorded process session is proven stopped and its completion snapshot matches the current checkout. Artifacts alone are not proof. Reports written before process exit with live descendants, missing reports, contradictory snapshots, reused PIDs, and legacy jobs without process identity fail closed.

The guarantee is recovery from persisted, verified checkpoints without blindly repeating completed work. It is **not** restoration of an LLM's exact internal reasoning, and it is **not** exactly-once external side effects. A daemonized descendant that escapes its session (for example by calling `setsid` after its parent exits) may be undetectable without OS cgroups; such a case must be treated as a limitation and reconciled by an operator.

## Verification and security

The worker Implementer is a broad-trust local dev agent: local `.env`, Docker and shell edits do not trigger routine approval. Explorer/Reviewer have OpenCode read-only tool permissions, but shell/Docker permissions are **not** a complete OS sandbox. Keep this away from production credentials, deploy privileges and sensitive host files. Push/deploy, broad deletion, production access and billing changes are not authorized merely by starting a run.

Supervisor verification uses exactly the plan's argv arrays, never `shell=True`. It records a bounded manifest of ignored/runtime inputs (`.env*`, Compose/Docker files, lockfiles, version files) without walking dependency caches or build outputs, plus hashed environment/config provenance and toolchain identity. A truncated manifest blocks verification rather than producing green evidence. Compose evidence records service, image/build context, bind mounts, working directory, user and environment-variable names (never values); a build context outside the candidate checkout or a service working directory outside the project mount is rejected. Verification evidence is versioned; historical evidence lacking the new provenance is marked legacy and cannot reach acceptance without re-verification or the user-executed, audited CLI `acknowledge-legacy-evidence RUN_ID --reason ... --acknowledge ...` (not an MCP tool). Symlinked runtime inputs are content-hashed through their resolved in-tree target; an out-of-tree or unreadable required input makes the manifest incomplete and blocks verification. Wrapper commands, interpreter code strings, arbitrary scripts and indirect Docker execution are recorded as explicit command-policy decisions and can be rejected by configuration. Verification commands and model calls are interruptible in every mode through the same guard/process-session mechanism.

**Stale-review recovery.** Review admission validates the recorded verification provenance itself, before any cached or new Reviewer runs. Environment, toolchain or verification-executable drift on otherwise current, modern, passed evidence triggers one atomic supervisor transition back to `verify`: the old record and logs stay intact, the implementation, plan, batch position, accepted history, route grants and usage are preserved, and review/Architect authority plus source-based reviewer/decision caches are disarmed. Fresh checks then require a new independent Reviewer and a new strong acceptance. Required record and command-log integrity is established before drift can be declared the only issue; missing, unreadable or malformed required artifacts block even alongside compatible drift. The transition is recorded in state (`review_recoveries`/`review_recovery`) and the journal with a stable ID. Source, plan, configuration, runtime-input, integrity, missing/corrupt/failed-evidence and unknown drift is never converted into fresh authority: those cases remain blocked with a classified code, safe field identities and a concrete repair/authorization path. Report recovery is bound to the original failed job/dispatch epoch, not application time: a late old Reviewer report is refused on apply and consumption after invalidation, while valid same-epoch recovery still works. A newly unavailable or disallowed check executable also blocks without executing checks. Active or uncertain jobs/checks always take precedence; recover them first. Existing paused runs need no marker or manual state edit — resume and stage reevaluate the old reference once. Recovering the preserved E2E run still requires separate authorization, backup and disposable validation.

**Checkout ownership.** Every execution entry point — foreground MCP stage, `stage`, `serve`, background `serve`, resume, plan/fallback approval, and nested Explorer — verifies one checkout lease. The registry lives beside the configured state root (`<state-root>-checkouts`, or `ABDULLAH_CHECKOUT_REGISTRY`) and distinguishes `initializing`, `active`, `final`, orphaned and conflicting owners. A conflict returns the owner ID and explicit commands rather than repeatedly retrying the failed stage. Operators can inspect with `checkout-status --project PATH`, retire an inactive run with `retire RUN_ID --reason ... --acknowledge ...`, or clear a genuinely orphaned registry record with `checkout-recover --project PATH --owner RUN_ID --reason ... --acknowledge ...`. `adopt RUN_ID` is the explicit path that records a legacy lease in run state; execution may reserve the external registry for a legacy run without rewriting its state. Retirement never kills a live process, preserves reports/checkpoints/evidence, and records the operator, acknowledged scope and termination evidence. The registry JSON is removed on release; adjacent empty `.lock` files are inert and may be removed when no supervisor is running.

**Unified containment gate.** Reconciliation, interruption, launch-missing recovery, worker completion, verification cleanup, Explorer recovery, retirement and checkout recovery all use one inspection gate. A dead guard or parent PID is never sufficient. The gate checks the recorded session/process group, the durable launch record (including the guard's recorded child identity), the exact `ABDULLAH_JOB_ID`/`ABDULLAH_RUN_ID` markers, `ABDULLAH_CHECK_TOKEN` survivors, recorded descendants and escaped processes, launch-record references, and completion artifacts. A marked survivor fails closed; the active identity is retained as `uncertain` until an operator reconciles or terminates it. Verification always fails if an escape is detected, even when containment killed it.

Bounded OpenCode version and configuration inspections use the same guarded launch, inherited identity markers and durable launch record, and persist their exact PID/start/session/group, launch reference, token and recorded descendants in `active_check` before the child can spawn. A successful inspection requires the same gate to prove every session and marker survivor stopped, including a leader that exits before a detached child. Unproven cleanup keeps `active_check` `uncertain` and blocks dispatch, resume and checkout recovery until reconciliation; it is not downgraded to an ordinary route rejection, and it creates no model job and consumes no grant.

**Authorization and version pinning.** The MCP surface has no retirement, adoption, migration, or launch-missing tool. Sensitive CLI actions (`adopt`, `retire`, `checkout-recover`, `acknowledge-legacy-evidence`, `migrate-run`, `cancel`, and `--launch-missing`) are **disabled by default** through `authorization.sensitive_cli_enabled: false` in `~/.config/abdullah-orchestrator/config.json`; to enable them the user must edit that file to `{"authorization":{"sensitive_cli_enabled":true}}` (the coordinator cannot do this silently); they also refuse a model-owned worker context (`ABDULLAH_JOB_ID`, `ABDULLAH_RUN_ID`, `ABDULLAH_CHECK_TOKEN`, parent-job markers). The supported Codex/OpenCode host offers no independently enforceable user-confirmation primitive for this Python process, so this is an explicit same-user trust boundary, not cryptographic proof of a human. A shell-capable agent with the same OS account may still invoke the CLI or edit config; stronger isolation requires a dedicated user/container. This limitation is not hidden behind a TTY prompt or an AI-generated approval message.

The supervisor records `SUPERVISOR_VERSION`, state/config schema versions, and the configured OpenCode major/minor pin. `compatibility RUN_ID` is read-only and reports `current`, `legacy`, `migration_required`, `supervisor_changed`, `config_changed`, or `unsupported_newer`; `stage`/`serve`/`resume` refuse a newer state schema. `migrate-run RUN_ID --backup-dir ...` is explicit, backup-first, and never runs automatically for an existing live run. OpenCode versions outside the configured pin are rejected rather than generating a different permission contract.

Worker environments scrub common credential variables, and OpenCode Implementer profiles deny external-directory access, web fetch/search, task delegation, push, destructive clean/reset and `docker compose down -v`. These are defense-in-depth controls, not an OS sandbox. Only the host profile is currently implemented. A container/dedicated-user profile is recommended for valuable repositories but is deliberately rejected rather than silently forced; normal model authentication remains on the host. Configure it outside this supervisor after validating it.

**Protected operator recovery.** The MCP surface intentionally exposes no `retire`, `adopt`, `checkout-recover`, or `--launch-missing` operation. Ordinary recovery may use `orchestrator_reconcile` only after the gate proves the session stopped. Sensitive retirement/takeover/launch-missing operations are user-executed CLI commands in the native shell: the coordinator must present the exact command and wait for the user, not claim it performed the action. This is a same-user trust boundary, not cryptographic authorization: a shell-capable agent could still edit config or import the Python module, although the sensitive functions now enforce the same guard. Stronger isolation requires a dedicated user/container.

**Crash windows and launch records.** Every guarded dispatch writes a durable `launch.json` from the guard before the child starts, then records child and exit phases. A crash between dispatch intent and state identity persistence can therefore recover the guard/session identity. If no launch record exists, normal reconciliation still refuses to guess. After inspecting the exact situation, an operator may use `reconcile RUN_ID --launch-missing --evidence '<inspection>'` (or the equivalent `reconcile-explorer`) to record an audited resolution. This never executes a model.

**Escaped processes.** The guard owns the session and kills its members. Verification also injects a per-check environment token and scans `/proc` for same-user survivors, including double-fork/`setsid` escapes. If a survivor is found, verification fails, records the PIDs and termination attempt, and cannot be accepted. This is detection and containment evidence, not an OS sandbox: a process that clears its environment or changes user can escape it, and container-internal survivors are not visible to the host scan unless the token is passed and the namespace is shared. For strong containment on valuable repositories, use a dedicated WSL user or container with no production credentials.

**WSL identity.** Checkout identity uses the canonical Git top level plus `st_dev`/`st_ino`, falling back to the resolved path when inode is zero. A remount or changed identity fails closed and requires explicit adoption/inspection rather than silently sharing a lease.

Doctor checks generated CLI options using the installed help, runs the generated options with `--help`, and checks configured models/variants against the verbose local catalog. V1 variants are keyed by id; supported V2 variants are an array of id-bearing entries, and preflight applies the selected entry last. A malformed V2 variant array fails closed as unprovable routing rather than inheriting Go consent, while V2 `variant_verified` remains `unavailable` because its model catalog omits variants. Doctor does not launch a model session, verify authentication or entitlement, or prove runtime execution; its `ready` result is a preflight result. Claude subscription preflight inspects local user/project/local settings and `managed-settings.d` policy fragments, but server/MDM-delivered policy remains unobservable. DeepSeek on Go may require enabling **Global** under OpenCode Console → Settings → Privacy → Regions. API keys in the environment can silently change billing behavior: fail closed unless deliberately authorized.

For a required Explorer, the planning Architect can certify a completed, source-matched synchronous investigation by recording its job ID and scope satisfaction in the plan; otherwise the supervisor schedules its own investigation. Reviewer verification is provided as bounded source-checked command evidence in the prompt without widening filesystem permissions. Raw model reports and normalization records are retained with the job.

Synchronous Explorer attempts use `python3 scripts/orchestrator.py explore RUN_ID --task 'targeted investigation'` and keep a separate tracker under `explorations/tracker` so the Architect can wait while the supervisor holds the run lock. The command is refused unless the run is `running` in plan/diagnosis, the active Architect job matches, and the run has an explicit `explorer_policy` of `on_demand` or `required`; legacy or missing policy is `none`. A per-run call budget is enforced. Before `reconcile-explorer ID`, inspect its tracker, dispatch archive, process session and descendants, logs, session and checkout. Reconciliation may recover a completed report or mark the attempt incomplete; it never automatically starts a replacement.

Current scope: single sequential writer, independent Reviewer, strong acceptance, bounded corrections, final integration checks; no nested Implementer agents, no daemon service installation, no database or notifications. Check the user's actual CLI version with `doctor` before any long unattended run.
