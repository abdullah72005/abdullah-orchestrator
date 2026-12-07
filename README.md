<p align="center">
  <img src="assets/icon.svg" width="72" height="72" alt="Abdullah Orchestrator icon">
</p>

<h1 align="center">Abdullah Orchestrator</h1>

<p align="center"><strong>Strong-model decisions. Cost-conscious execution. Independent verification. One controlling conversation.</strong></p>

<p align="center">
  <a href="https://github.com/abdullah72005/abdullah-orchestrator/releases/tag/v1.4.0"><img alt="Release v1.4.0" src="https://img.shields.io/badge/release-v1.4.0-2f6f4e"></a>
  <a href="https://github.com/abdullah72005/abdullah-orchestrator/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/abdullah72005/abdullah-orchestrator/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://www.python.org/"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776ab"></a>
  <a href="#requirements"><img alt="Runtime: standard library only" src="https://img.shields.io/badge/runtime-stdlib%20only-4b5563"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-2f6f4e"></a>
</p>

Abdullah Orchestrator turns one interactive Codex or Claude conversation into a
durable engineering workflow. A visible coordinator talks to you and calls a
bundled Python **supervisor**; a strong **Architect** plans, diagnoses and
accepts; OpenCode **Explorer**, **Implementer** and fresh **Reviewer** workers do
the bounded work.

The supervisor, not the language model, owns run state, process ownership,
verification and recovery. An interrupted chat, a changed worktree or an
unverified "it works" cannot silently become accepted work.

## Architecture

```text
        You
         |
         v
+--------------------------------------+
| Codex / Claude conversation          |
| visible coordinator  |  stdio MCP    |
+------------------+-------------------+
                   |
                   v
+--------------------------------------+
| Python supervisor                    |
| state | containment | evidence       |
+------------------+-------------------+
                   |
                   v
+--------------------------------------+
| 1  Strong Architect .... plan        |
| 2  Explorer (optional) . read-only   |
| 3  Implementer ......... one writer  |
| 4  Verification ........ argv checks |
| 5  Reviewer ............ fresh eyes  |
| 6  Architect ........... verdict     |
+------------------+-------------------+
                   |
      approved ----+---- changes required
         |                       |
         v                       +--> repeat 3-6, bounded
      complete
```

Each stage is one visible call. The coordinator announces the worker and
expected output first, then reports the structured result. Nothing is hidden
inside a single "do everything" call.

Normal runs are automatic by default: `orchestrator_start` starts one per-run
continuation owner in the same WSL runtime, so the saved run keeps progressing
after the initiating chat ends. A fresh chat uses `orchestrator_attach` and sees
the same attempt or durable completion; `status`/`wait` remain read-only. The
explicit foreground path is preserved with `automatic: false` at start; a
per-call `manual: true` cannot create a second dispatcher on an automatic run.
Transient recovery is a persisted, capped policy
(five proven-stopped attempts, 5–80 s cooldowns, six-hour window), never an
inferred new route or paid escalation.

| Concern | Owner |
|---|---|
| Design, invariants, acceptance criteria, final verdict | Strong Architect |
| State transitions, checkpoints, process ownership, command execution, evidence binding, recovery | Deterministic Python supervisor |
| Exploration, implementation, independent review | Worker models with bounded briefs |

**The split that matters:** the model decides, and the supervisor enforces.

## Why this exists

Most agent loops keep correctness in the model's context. When the chat is
compacted, the host sleeps, the worktree changes or a toolchain is upgraded, the
loop loses its footing and keeps going. This project separates durable engineering
state from conversational state:

- Dispatch intent is written to disk **before** a process starts.
- Verification evidence is bound to the exact source snapshot, runtime inputs,
  environment, config and toolchain that produced it.
- Ownership that cannot be proven is `uncertain`, never "probably stopped".
- Acceptance rechecks evidence instead of trusting an earlier message.

A run therefore survives a new chat, remains auditable after the fact, and can be
left running for hours without a model claiming work that was never verified.

## Use cases

- **Long-running implementation work.** Multi-batch refactors, migrations and
  feature builds that outlive a single context window or chat session.
- **Changes that need independent proof.** The supervisor verifies first, then a
  fresh Reviewer sees the evidence without the Implementer's conclusions.
- **Mixed-cost model routing.** Keep a strong Architect for planning, diagnosis
  and acceptance while bounded Explorer, Implementer and Reviewer work runs on
  cheaper OpenCode routes.
- **Correction-heavy work.** A failed review returns to a bounded correction and a
  fresh review instead of restarting the whole batch.
- **Interrupted sessions and toolchain drift.** Attach from a new chat, reconcile
  unproven ownership, and rewind stale evidence without losing implementation.
- **Auditable delivery.** Every dispatch, check, log, source snapshot and verdict
  is recorded and can be inspected after the run.

The workflow is deliberately asymmetric: spend strong-model calls on decisions
and review, spend cheaper calls on bounded execution, and let deterministic code
own the parts that must not be guessed.

**Not a fit for:** an always-on daemon or hosted queue, OS-level sandboxing, or
unbounded parallel edits to the same files. The same-user trust boundary and the
single-writer default are intentional.

## Key capabilities

| Capability | What it means in practice |
|---|---|
| **Strong Architect ownership** | Planning, consequential diagnosis, integration and final acceptance use a strong model; routine status and recaps make no model call. |
| **Configurable worker routes** | Each role has its own `provider/model`, `variant` and `billing`; OpenCode Go is the default. |
| **Deterministic verification** | The supervisor executes the approved argv without a shell and records exit codes, logs, hashes and containment. |
| **Source-bound acceptance** | Evidence is rejected if source, runtime inputs, environment, config, toolchain, plan revision or checked executable changed. |
| **Fresh independent review** | Ordinary work gets a separate Reviewer context; high-risk work needs two distinct checks. |
| **Bounded corrections** | A `changes_required` verdict returns to a bounded Implementer correction instead of restarting the batch. |
| **Durable recovery** | Verified interrupt → `paused`; unverified → `uncertain` → reconcile only after containment proves every process stopped. |
| **Opt-in parallel writers** | Up to three isolated worktrees on one pinned base, with exact integration and one fresh review of the combined candidate. |
| **Human-only authority** | Plan approval, route billing grants, fallback consent and scoped check exceptions are operator CLI actions, never MCP tools. |
| **Useful chat output** | One short before/after line per stage, a bounded plan view, material-first findings and the canonical verdict with its reason. |

## Requirements

| Requirement | Detail |
|---|---|
| OS | **Linux or WSL2 (Ubuntu)** — the verified platform. Native macOS/Windows is not certified. |
| Python | **3.10+**, standard library only (no `pip install`, no virtualenv). CI runs 3.10, 3.12 and 3.13. |
| Git | A current `git`; verification uses real checkouts and worktrees. |
| Host CLI | Codex CLI, Claude Code CLI, or the opt-in Antigravity `agy` CLI, authenticated for your own account. |
| Worker CLI | OpenCode on a tested line: `>=1.18 <2.0` or `>=2.2 <3.0`. Other versions are refused. |
| Worker account | **OpenCode Go** by default, or another provider with an explicit, human-authorized billing route. |
| Docker | Only for projects whose verification needs containers. |

`doctor` checks the installed CLIs, supported OpenCode line, generated argv,
configured model IDs, route/billing classification and (on OpenCode V2) effective
permissions. It never launches inference.

## Quick start

```bash
git clone https://github.com/abdullah72005/abdullah-orchestrator.git
cd abdullah-orchestrator
git checkout v1.4.0   # latest tagged release
python3 scripts/install_wsl.py --register-codex
```

The installer links the skill into `~/.agents/skills/abdullah-orchestrator` and
`~/.claude/skills/abdullah-orchestrator`, creates the config from the example
without overwriting an existing one, and with `--register-codex` writes or repairs
the Codex MCP entry after a private backup. Unrelated skills and servers are
preserved.

Create or edit `~/.config/abdullah-orchestrator/config.json` (or set
`ABDULLAH_CONFIG`), then preflight a real project:

```bash
python3 scripts/orchestrator.py doctor --project /absolute/path/to/dev/repo
python3 scripts/orchestrator.py version
```

Add the **per-server** timeout to `~/.codex/config.toml`, then restart Codex:

```toml
[mcp_servers.abdullah-orchestrator]
command = "python3"
args = ["/absolute/path/to/abdullah-orchestrator/scripts/orchestrator.py", "mcp"]
tool_timeout_sec = 18000
```

Keep this strictly above the largest configured `limits` value; do not apply it
globally. Open **one** Codex chat, invoke the skill, and give it an absolute
project path and a precise goal:

```text
$abdullah-orchestrator
```

The full installation walkthrough — clean-environment test, Claude Code setup,
Antigravity, upgrades, rollback and uninstall — is in
[docs/installation.md](docs/installation.md).

## How a run works

```text
plan → implement → verify → review → accept → complete
                        └── changes_required ──► implement (correction)
```

- **Plan.** The Architect returns a versioned plan with batches, acceptance
  criteria and verification purposes. A valid plan proceeds automatically;
  risk or writer count never creates an approval gate.
- **Implement.** One writer by default. With explicit permission, up to three
  isolated worktrees run in parallel and are integrated against a pinned base.
- **Verify.** The supervisor runs the approved command arrays, records the exact
  environment and evidence, and invalidates it if the source or toolchain drifts.
- **Review and accept.** A fresh Reviewer examines the verified candidate; the
  Architect then returns `approved` or `changes_required`.
- **Recover.** Everything is journaled. A new chat can attach with
  `orchestrator_runs` → `orchestrator_status` → `orchestrator_resume`.

```text
running ──verified interrupt──► paused ──resume──► running
   │
   └──unverified interrupt──► uncertain ──reconcile (all stopped)──► paused
```

Never retry an `uncertain` run before `orchestrator_reconcile` proves containment.
Design consultation is opt-in (`plan_approval: true`); accepting an unchanged
proposal requires the bound `approve-plan <run> --confirm <challenge>` command.

For live progress, use the read-only status stream:

```bash
python3 scripts/orchestrator.py status --run <RUN_ID> --follow
```

## Configuration

One file: `~/.config/abdullah-orchestrator/config.json` (or `ABDULLAH_CONFIG`).
A complete example that passes the shipped validator:

```json
{
  "schema_version": 3,
  "architect": {
    "codex":  {"model": "gpt-6.2-sol", "effort": "high", "auth": "subscription"},
    "claude": {"model": "claude-opus-5-5", "effort": "high", "auth": "subscription"}
  },
  "workers": {
    "explorer":    {"provider": "opencode-go", "model": "opencode-go/deepseek-v4.1-flash", "variant": "low",  "billing": "go"},
    "implementer": {"provider": "opencode-go", "model": "opencode-go/deepseek-v4.1-flash", "variant": "high", "billing": "go"},
    "reviewer":    {"provider": "opencode-go", "model": "opencode-go/deepseek-v4.1-flash", "variant": "high", "billing": "go"}
  },
  "fallback": {"enabled": false},
  "limits": {"max_stage_seconds": 17000, "max_worker_seconds": 14400},
  "permissions": {"allow_push": false, "allow_deploy": false, "allow_production": false},
  "verification": {"require_checks": true, "require_docker_source_proof": true},
  "runtime": {"supervisor_version": "3.1.0", "opencode_supported": [">=1.18 <2.0", ">=2.2 <3.0"]}
}
```

| Role | Field | Notes |
|---|---|---|
| Architect (Codex) | `architect.codex.model` / `.effort` | Confirm the model exists in your Codex catalog. |
| Architect (Claude) | `architect.claude.model` / `.effort` | Same, for the Claude host. |
| Architect (Antigravity) | `architect.antigravity.model` / `.effort` / `.auth` | Opt-in; must stay at `high` for final acceptance. |
| Explorer | `workers.explorer` | Optional read-only investigation. |
| Implementer | `workers.implementer` | The only writer. |
| Reviewer | `workers.reviewer` | Fresh independent context. |

The persistent Architect pin must stay `high` so acceptance, diagnosis and
integration remain dispatchable. A run may opt into `ordinary_planning_trial` to
use Medium for the **initial plan only** on an ordinary task; replans, diagnosis,
integration and acceptance stay High.

Discover valid worker IDs before editing:

```bash
opencode models opencode-go --verbose   # V1: includes variants
opencode models                         # V2: IDs only
python3 scripts/orchestrator.py doctor --project /absolute/path/to/repo
```

Rules the supervisor enforces:

- `billing: "go"` is valid only for the unchanged `opencode-go` route.
- Any other provider/billing needs an explicit human grant:
  `orchestrator.py authorize-route <RUN> --role <role> ...`.
- A run pins its resolved routes. Changing defaults mid-run does not reroute it;
  use a per-run `routes` override or a human `switch-role` preview/apply.
- New runs must state their host (`codex`, `claude` or opt-in `antigravity`).

The full model, fallback, permission and limit reference is in
[docs/configuration.md](docs/configuration.md).

## Usage

Inside the chat, the skill drives thirteen MCP tools:

| Tool | Purpose |
|---|---|
| `orchestrator_start` | Create durable run state; does not dispatch a worker. |
| `orchestrator_stage` | Attach to an automatic run, or run exactly one stage on an explicit foreground run. |
| `orchestrator_attach` | Reattach a chat to the same saved run and ensure its durable continuation owner. |
| `orchestrator_status` | Deterministic status, plan view, execution environment and verdict; no model call. |
| `orchestrator_wait` | Read-only, bounded, attempt-scoped wait for a reattached turn; never dispatches. |
| `orchestrator_recap` | Quick or developer recap from recorded evidence. |
| `orchestrator_interrupt` | Persist, terminate and verify an interruption. |
| `orchestrator_amend` | Record a requirement/correction amendment and pause safely. |
| `orchestrator_resume` | Mark a paused run runnable; does not execute a stage. |
| `orchestrator_reconcile` | Clear a job/check or lane attempt only after containment proves it stopped. |
| `orchestrator_runs` | List recent runs for recovery from a new chat. |
| `orchestrator_consult` | Record the user's exact answer to an explicit plan consultation. |
| `orchestrator_models` | Show and validate every role, host and pin. |
| `orchestrator_check_exceptions` | Read this run's scoped routine-check authorizations. |

Protected actions remain in your own terminal:

```bash
python3 scripts/orchestrator.py authorize-route <RUN> --role implementer ...
python3 scripts/orchestrator.py approve-fallback <RUN> --role implementer --confirm approve-fallback:<RUN>
python3 scripts/orchestrator.py authorize-check <RUN> --argv '["python3","-m","unittest"]' \
  --reason "planned check" --authorized-by "operator" --confirm check-exception:<RUN>:<SHA12>
```

> [!WARNING]
> The CLI `start` command is **not** the state-only `orchestrator_start` tool.
> Without `--background`, `orchestrator.py start` runs the supervised loop in the
> foreground and dispatches real models immediately. Use the MCP tool for the
> interactive workflow.

Antigravity is optional. Its guarded `agy` adapter requires an explicit settings
path or one deterministic candidate, sends prompts on stdin, validates a terminal
structured report and refuses guessed arguments:

```bash
python3 scripts/install_wsl.py --register-antigravity \
  --antigravity-settings ~/.gemini/settings.json
```

Detailed stage semantics are in [references/operation.md](references/operation.md),
[references/contracts.md](references/contracts.md) and
[references/roles.md](references/roles.md).

## Testing and evidence

```bash
python3 -m compileall -q scripts
python3 scripts/run_ci_suite.py                  # the same three required jobs as CI
python3 -m unittest discover -s scripts/tests -v # deterministic discovery only
```

The suite is offline and makes no model calls: real host CLIs are replaced with
fakes. `scripts/run_ci_suite.py` runs CI's three required jobs locally, which take
about 15 minutes serially:
- `deterministic`: about **620 tests**, on Python 3.10, 3.12 and 3.13 in CI
- `restored`: the required archived integration cases
- `fallback-authority`

Crash fixtures kill the real continuation owner and its workers with `SIGKILL` at
each stage, then recover through the watchdog. Focused suites cover consent and
retry budgets, process and checkout custody, positive verification recipes, source identity, bounded
transport, route semantics and MCP framing. A synthetic-provider fixture drives
plan → implement → verify → review → correction → fresh review → acceptance.

The v1.3 evidence and explicit non-claims are in
[docs/release-evidence/v1.3.0/](docs/release-evidence/v1.3.0/README.md),
[docs/validation.md](docs/validation.md) and [CHANGELOG.md](CHANGELOG.md).
Live paid routes, deployment, real Docker pulls, Windows desktop acceptance and
host-mediated MCP elicitation were not run; they remain release-evidence limits,
not implied claims.

## Security and limitations

The Implementer is a broad-trust local development agent: it may edit the
authorized checkout and run local shell/Docker commands. Explorer and Reviewer are
read-only. Generated OpenCode V2 profiles deny pushes, destructive Git,
`docker compose down -v`, external directories, web access, subagents and `.env`
reads. Verification executes argv arrays, never a shell string.

**These are application-level permissions, not an OS sandbox.** A process that
shares your OS account, clears its environment or changes user can escape these
controls. Use a dedicated user, VM or container for valuable repositories, and
keep production credentials away from the workflow.

- No daemon, database, queue or notifications; one writer by default.
- Human-only CLI gates are real but not cryptographic against the same user.
- Billing classifications are policy and attestation; there is no hard dollar cap
  and no inference of provider-side settlement.
- `doctor` does not authenticate, prove entitlement or execute a model.
- OpenCode V1 has no live runtime verification. Claude Code has installed-CLI
  registration and a headless fixture-backed stage; interactive controls and
  provider-backed Claude workers are not live-certified.
- macOS and native Windows managed configuration are not certified.

Full threat model: [docs/security-model.md](docs/security-model.md). Reporting:
[SECURITY.md](SECURITY.md).

## Documentation

| Document | Contents |
|---|---|
| [docs/installation.md](docs/installation.md) | Clean install, MCP registration, upgrades, rollback, uninstall |
| [docs/configuration.md](docs/configuration.md) | Models, providers, variants, billing grants, fallback, limits, permissions |
| [docs/architecture.md](docs/architecture.md) | Components, state layout, stage lifecycle, containment, provenance |
| [docs/controlling-chat.md](docs/controlling-chat.md) | One-turn continuation, consent gates and the operator trust boundary |
| [references/operation.md](references/operation.md) | Operator workflow and recovery semantics |
| [references/contracts.md](references/contracts.md) | JSON contracts for plan, worker, reviewer and verdict reports |
| [references/roles.md](references/roles.md) | Role responsibilities and escalation rules |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Symptom → cause → exact recovery command |
| [docs/versioning.md](docs/versioning.md) | Public release vs supervisor, schema and contract versions |
| [docs/validation.md](docs/validation.md) | Test evidence, end-to-end milestone, explicit non-claims |
| [docs/security-model.md](docs/security-model.md) | Trust boundaries, permissions, limitations |
| [docs/maintenance.md](docs/maintenance.md) | Distribution, backup, rollback, OpenCode V1→V2 handoff |
| [CHANGELOG.md](CHANGELOG.md) | Release changes and historical notes |
| [SKILL.md](SKILL.md) | The agent-facing skill definition |

## Project status

The `1.4.0` release makes unattended runs practical. Recoverable provider,
quota, network and lost-worker failures use typed recovery classes; quota waits
honour parsed reset times up to a configurable bound, network drops back off,
and a streak-scoped budget resets on success instead of expiring six hours after
the first hiccup. A malformed worker report is repaired and re-asked once before
it becomes deterministic, the correction budget is 7 with one automatic replan,
and referenced brief files are copied into the run so the Architect reads the
real document. Large OpenCode V2 prompts now travel on stdin instead of a
single argv string, paid helper reports are truncated into labelled untrusted
evidence instead of discarded, and a Windows Task Scheduler watchdog restarts
dead continuation owners after sleep, reboot or `wsl --shutdown`.

A crash at any stage (review, decision, supervisor verification, the
pre-dispatch inspection, or an Implementer mid-edit) is reconciled and
continued without a human step. An Implementer's partial edits are adopted only
while the run still holds the checkout lease. An owner that cannot continue
always leaves a visible `blocked` or `uncertain` stop with its reason. The dead
`reject_shell_wrappers` option is removed, and `doctor` advises when OpenCode
autoupdate is still enabled.

> [!IMPORTANT]
> **Public release v1.4.0.**
> Codex + OpenCode V2 is the primary route; end-to-end
> execution and interrupted-run recovery are demonstrated. OpenCode V1 remains
> experimental. Claude Code CLI in WSL has repository fixture coverage for
> installed-CLI registration, setup health, isolation and a headless stage;
> interactive Claude CLI and Desktop Code trials were skipped. Antigravity is
> fixture-tested only.
>
> Internal versions remain supervisor `3.1.0`, state/config schema `3`, worker
> report contract `2` and verification evidence `2`. The public product version is
> `1.4.0`. The coordinator is tested in Codex CLI with
> disposable workers. Windows Codex Desktop acceptance remains **NOT_ASSESSED**
> for this release; live multi-hour workers, Docker and authenticated
> Antigravity also remain unverified. The live AFK gates are the soak run on
> `host: claude`, the watchdog after `wsl --shutdown`, and real provider limit
> strings; this release's tests used fixtures and one Architect transport probe.

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first; security
reports follow [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © Abdullah
