# Troubleshooting

Every symptom here maps to a real supervisor state or error string. Prefer these
documented commands over editing `state.json` — manual edits defeat the evidence
binding that makes recovery meaningful.

Start with the deterministic view:

```bash
python3 scripts/orchestrator.py runs
python3 scripts/orchestrator.py status <RUN>
python3 scripts/orchestrator.py compatibility <RUN>
python3 scripts/orchestrator.py recap <RUN> --detail developer
```

In a chat, the equivalents are `orchestrator_runs`, `orchestrator_status` and
`orchestrator_recap`. None of them make a model call.

## Installation and preflight

### `doctor` exits 2 / `"ready": false`

Read the failing key rather than retrying:

| Field | Meaning | Fix |
|---|---|---|
| `commands.<cli>` false | A required CLI is missing from `PATH` | Install it or fix `PATH`; re-run in the same shell. |
| `opencode_version_error` | Installed OpenCode is outside `>=1.18 <2.0` / `>=2.2 <3.0` | Install a tested line. Do not widen `runtime.opencode_supported` to silence it. |
| `cli_compatible.*` false | The installed CLI lacks a required flag (`--output-schema`, `--json-schema`, `--standalone`, …) | Upgrade the host/worker CLI. |
| `route_models_listed` false | A configured model is not in the installed catalog | Run `opencode models` and correct `workers.<role>.model`. |
| `api_billing_risk` nonempty | A credential would override subscription/Go billing | Unset `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / provider overrides for the session. |
| `route_authorization_required` nonempty | A non-Go route has no human grant | Grant it in your terminal (not via MCP) with `authorize-route`. |
| `worker_profiles_cli_verified` false | Effective V2 permissions could not be validated | Fix the OpenCode config; do not bypass the inspector. |

### `Configured supervisor version 'X' does not match '3.1.0'`

`runtime.supervisor_version` is an **internal protocol pin**, not the public
release. If you are on a release whose supervisor is still 3.1.0, restore that
value. Setting it to `1.0.0` is incorrect — see [Versioning](versioning.md).

### `Will not overwrite existing skill` / conflicting MCP server

The installer refuses to destroy unrelated state by design. Inspect first:

```bash
ls -l ~/.agents/skills/abdullah-orchestrator
codex mcp list
claude mcp get abdullah-orchestrator
```

A stale **user-scoped** orchestrator entry is repaired automatically after a
private backup, preserving unrelated servers and settings. A Claude entry in a
different scope is refused rather than duplicated; remove only the entry you
actually own, then re-run the installer. Never delete a skill or server you did
not create.

### Codex appears to hang or times out at ~5 minutes

The per-server `tool_timeout_sec` in `$CODEX_HOME/config.toml` (default
`~/.codex/config.toml`) is too low. Re-run
`python3 scripts/install_wsl.py --register-codex` or set it above your largest
configured stage cap (default `18000`) and restart Codex. A running session
keeps its old client configuration. `--timeout-ms` is rejected unless it is
finite and exceeds the configured `limits.max_stage_seconds` plus the 60 s
cleanup margin.

### Claude stage gets auto-backgrounded or shows a failed/unknown connection

Re-run `python3 scripts/install_wsl.py --register-claude`. It writes
`CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` to the user settings (or set that
variable in the environment of the controlling CLI) and adds the per-server
`"timeout"` plus `ABDULLAH_CONFIG` environment to the user MCP store (not
`settings.json`), with a private backup, then verifies by reloading twice. Open
a **fresh** Claude Code session and run `/mcp`; an already-running session keeps
its old configuration.

Installer verification and a live host connection are different facts. A
`claude mcp get` status of failed, pending, disabled or auth-required with the
same endpoint means the configuration is present but the host did not connect;
it is not proof that registration is missing. Inspect the reported issue and
authentication, and do not rewrite unrelated entries. The WSL user store is
separate from the Windows Claude Desktop config sources; a WSL Code session can
still launch a Desktop-sourced registration, so inspect `/mcp` in the exact
session. Desktop progress/observer behavior remains unverified.
[Claude environment variables](https://code.claude.com/docs/en/env-vars) ·
[Desktop MCP sources](https://code.claude.com/docs/en/desktop#mcp-servers-from-the-claude-desktop-chat-app)

Native Windows Claude registration is refused before creating links, settings,
backups or MCP entries. Run the installer and the Claude Code CLI inside WSL,
then register the WSL supervisor there. If a WSL login shell does not have the
Claude directory on `PATH`, set one absolute `ABDULLAH_CLAUDE_BIN` executable
and re-register so the stdio supervisor receives the same value. Re-running
with it unset returns to `PATH` discovery and removes the stale managed
override.

See [Installation](installation.md#claude-code-host).

### Antigravity: `agy` missing, unsupported help or wrong schema

`doctor --host antigravity` refusing to dispatch is expected when `agy` is not on
PATH, `agy --help` does not advertise `--print`/`--model`/`--output-format`
(plus `--effort`/`--session` when used), or the configured model/effort is
unsupported. Do not edit the adapter to guess flags. Install the CLI, verify the
installed version/docs/catalogue, then retry. `--register-antigravity` merges
into an explicit existing settings file; without one it requires exactly one
existing candidate and refuses zero or several with `--antigravity-settings`
guidance. A missing file, invalid JSON, a different schema or an unverifiable
reload is a non-success; a stale orchestrator entry is repaired with a private
backup and unrelated settings stay intact.

```bash
agy --version && agy --help
python3 scripts/orchestrator.py doctor --project /abs/repo --host antigravity
python3 scripts/install_wsl.py --setup-desktop   # distro/Python/paths/blockers
```

A desktop coordinator whose stage times out at a fixed ceiling has a server
timeout below the stage budget; keep the server-scoped bound above
`max_stage_seconds` + margin. The installer rejects an insufficient bound.

### Plan did not pause for approval

That is expected: automatic progression is the default. A gate exists only when
the user explicitly requested design consultation (`plan_approval: true`).
Answer in the controlling conversation; the coordinator records it with
`orchestrator_consult`, but acceptance requires the user to run the bound
`approve-plan <run> --confirm <challenge>` terminal command from status/consult.
Do not run `approve-plan` for an ordinary run, and do not treat consultation as
paid-route or destructive-action authorization.

## Run lifecycle

### CLI `start` dispatched models immediately

`python3 scripts/orchestrator.py start ...` is **not** state-only. Without
`--background` it creates the run and immediately serves it, dispatching real
workers stage after stage. The MCP tool `orchestrator_start` is the state-only
path used by the interactive workflow.

If this was unintentional:

1. Let the foreground command stop, or interrupt it from another terminal with
   `python3 scripts/orchestrator.py interrupt <RUN> --reason "unintended start"`.
2. Confirm `"stopped": true` and status `paused` (or `uncertain`).
3. `reconcile` if uncertain, then inspect with `status`/`recap`.
4. Preserve or retire the run deliberately; do not delete its artifacts.

This exact mistake happened once during release validation and was contained by
the guard with no surviving processes; the run later recovered normally.

### `Checkout is already used by another non-final run`

One lease per canonical Git checkout. Inspect, then resolve with the printed
owner:

```bash
python3 scripts/orchestrator.py checkout-status --project /absolute/path
```

Only in your own terminal, with `authorization.sensitive_cli_enabled: true`:

```bash
python3 scripts/orchestrator.py retire <OWNER_RUN> --reason "..." --acknowledge <...>
python3 scripts/orchestrator.py checkout-recover --project /absolute/path \
  --owner <OWNER_RUN> --reason "..." --acknowledge <...>
python3 scripts/orchestrator.py adopt <LEGACY_RUN>
```

If the conflicting run is actually still working, stop it — never retire live
work. `retire` is administrative abandonment; it refuses while `active_job` or
`active_check` is not proven stopped, and the refusal names that target. Resolve
in this order and keep the artifacts:

```bash
python3 scripts/orchestrator.py interrupt <OWNER_RUN> --reason "stop before retirement"
python3 scripts/orchestrator.py reconcile <OWNER_RUN>
python3 scripts/orchestrator.py retire <OWNER_RUN> \
  --reason "abandoned after reconciliation" --acknowledge "artifacts preserved"
```

If `reconcile` reports an uncertain or launch-missing boundary, use the audited
`--launch-missing --evidence '...'` form below rather than deleting state. A
successful retirement records `mode: administrative_abandonment`, the preserved
job/verification counts and any proven termination evidence.

### `Uncertain active dispatch: reconcile exact process/session/checkout first`

An interruption could not prove every marked process stopped. Do **not** retry or
launch a duplicate worker:

```bash
python3 scripts/orchestrator.py interrupt <RUN> --reason "inspect"
python3 scripts/orchestrator.py reconcile <RUN>
```

`reconcile` succeeds only when the containment gate proves the session, launch
record, run/job markers, check token, descendants and escaped processes are all
stopped. If no launch identity was ever persisted, you must inspect personally and
use the audited `reconcile <RUN> --launch-missing --evidence '...'` form.

### `config_changed`

The current execution policy differs from the run's recorded policy, or a
legacy run needs its original config to establish that identity. Restore the
matching policy or resolve the incompatibility using the documented adoption
or migration path. Once the run is compatible and no stage is active, an
operator can preview and apply a worker provider change with `switch-role`.
[Configuration changes and role switching](configuration.md#changing-configuration-during-a-run)

### Stage is blocked with `verification_rejection`

`status` exposes the classified cause. Stable codes include:
`provenance_drift`, `source_changed`, `plan_changed`, `config_changed`,
`runtime_inputs_changed`, `route_identity_drift`, `batch_invalid`,
`evidence_incomplete`, `record_missing`, `record_unreadable`, `reference_missing`,
`log_missing`, `log_unreadable`.

- **`provenance_drift`** (environment/toolchain/check-executable only) with
  intact evidence: `resume` then `stage`. The supervisor rewinds once to
  `verify`, keeps the old evidence for audit, and requires fresh checks plus a
  new Reviewer and acceptance.
- **Everything else**: repair the actual cause — restore the file, regenerate
  verification, restore the config, or re-plan. Recovery never manufactures
  missing evidence or reuses stale artifacts.
- If the cause is a genuinely missing artifact (for example a deleted log), treat
  it as nonrecoverable: re-run verification deliberately, do not edit the record.

Do not hand-edit `phase`, `verification`, `review` or `verification_rejection`.

### Report was rejected as unparseable

The raw worker stream is preserved. Inspect it, then let the operator run the
audited recovery only when the content is genuinely complete:

```bash
python3 scripts/orchestrator.py recover-report <RUN> <JOB>          # dry run
python3 scripts/orchestrator.py recover-report <RUN> <JOB> --apply \
  --acknowledge recover-report:<RUN>:<JOB>
```

Recovery is bound to the report's original job/dispatch authority epoch. After a
verification rewind, a late or re-applied old Reviewer report is refused even
with the exact acknowledgment — a fresh independent Reviewer is required. This is
intentional.

### `plan exceeds configured batch budget` / correction budget exhausted

The Architect produced more work than the configured limits allow, or corrections
kept failing. Raise `limits.max_batches` / `max_corrections_per_batch` deliberately,
or reduce scope. Do not loop unbounded. The shipped candidate default for
`max_corrections_per_batch` is `10` (waves one through ten proceed; the eleventh
is refused). An installed older config keeps its explicit value until the operator
merges or edits it; installing the candidate does not rewrite a live config.

### A run says `blocked` but I expected `paused`

`blocked` means the supervisor refused to proceed without new information
(evidence rejection, plan approval, diagnosis, exhausted budget). `paused` means
work stopped cleanly and is safe to resume. Read `pause_reason`; it usually names
the exact next command.

## Evidence and verification

### Verification fails although tests pass locally

Check the recorded command and its log:

```bash
python3 scripts/orchestrator.py recap <RUN> --detail developer
```

Common causes: a different interpreter (`python3` vs a venv), missing env value,
ignored runtime inputs that changed, a toolchain upgrade, or a plan argv that
differs from what you ran by hand. Evidence is bound to the *exact* recorded
snapshot; a green manual run elsewhere is not equivalent.

### `legacy_evidence`

The verification record predates evidence version 2. Re-verify, or use the
explicit audited operator command `acknowledge-legacy-evidence` with a reason. A
legacy record never reaches acceptance silently.

### Docker-based verification fails

`doctor` only reports whether `docker` exists. The supervisor additionally
requires Docker source proof: the service's immutable image identity, the
checkout bind mount, the effective Compose project, and the exact container that
executes the check. Observation uses the same resolved `docker` binary and
`DOCKER_CONTEXT`/`DOCKER_HOST`/Compose environment as execution. If the project
switches Compose files or uses an indirect Docker invocation, the command policy
or provenance binding will reject it. Keep verification argv direct, for
example:

```bash
docker compose run test <cmd>
```

The supervisor injects a unique `abdullah.attempt=<id>` label and binds the
one-off container carrying that exact label; containers created concurrently by
unrelated runs are ignored. The supervised launch uses the same resolved
`docker` executable and recorded `DOCKER_CONTEXT`/`DOCKER_HOST`/Compose
environment that produced the inspection evidence — never a bare `docker` from
the ambient PATH.

`docker compose run --rm` is refused *before* the check starts: the one-off
container is removed before the supervisor can observe its image, mount and
working directory. Use the supported recipes instead:

```bash
# one-off run, then explicit cleanup of the one-off container
docker compose run test <cmd>
docker compose rm -f test

# or a long-lived service instance
docker compose up -d test
docker compose exec test <cmd>
```

`docker compose exec` binds the exact service instance selected by `--index`
(default 1). The admitted recipe is translated before spawn to
`docker exec <container-id> ...`, so Compose cannot select a different
instance at execution time if the service changes between discovery and launch.
Only flags with an exact `docker exec` equivalent are translated (`--index`,
`-i`/`-t`, `-e`/`--env`, `-w`/`--workdir`, `-u`/`--user`); `--detach`,
run-only options and unknown options are refused before the check starts. If
the index cannot be resolved to one running container — for example a scaled
service without container-number labels — the check is refused rather than
inspecting whichever container `ps` listed first. A `-p/--project-name` or
`COMPOSE_PROJECT_NAME` that disagrees with the resolved Compose configuration is
also refused before spawn.

## Tests and development

```bash
# deterministic suite, no model calls
python3 -m unittest discover -s scripts/tests -v

# one module; archived lifecycle modules need the archive on PYTHONPATH
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=scripts:scripts/tests:scripts/tests_archive \
  python3 -m unittest test_v121_combined_lifecycle -v

# opt-in real OpenCode introspection (still no inference)
ABDULLAH_OPENCODE_V2_BIN="$(command -v opencode)" \
  python3 -m unittest discover -s scripts/tests -p "test_opencode_v2_integration.py"
```

The default suite reports expected platform/opt-in skips (the real-OpenCode
introspection module and platform-gated cases). A skip is never a pass. If the
suite tries to launch a real `codex`, `claude` or `opencode`, that is a test bug
— the guard should have replaced it.

The correction/reconnect lifecycle and quiet Implementer are required CI
coverage even though their modules live in `scripts/tests_archive/`. Run the
same gate locally with:

```bash
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive python3 -m unittest -v \
  test_v121_combined_lifecycle.CombinedLifecycleTests \
  test_v124_controlling_chat.ControllingChatLifecycleTests \
  test_interactive_recovery.InteractiveWorkflowTests.test_coordinator_skill_keeps_a_quiet_attempt_running \
  test_interactive_recovery.InteractiveWorkflowTests.test_live_quiet_implementer_finishes_the_same_attempt_once
```

## When to stop and report

Stop and open an issue (or a private security report) if:

- containment reports a survivor it cannot kill;
- evidence is accepted after a source or runtime-input change;
- a non-Go route is dispatched without a human grant;
- a run state is newer than the supervisor supports;
- the installer overwrites something it did not create.

Do not work around these locally. See [SECURITY.md](../SECURITY.md).
