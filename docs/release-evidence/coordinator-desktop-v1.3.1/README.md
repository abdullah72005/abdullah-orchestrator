# Windows Codex Desktop coordinator trial — v1.3.1

- **Product version:** `1.3.1`
- **Status:** **fixture ready; Desktop surface not exercised — acceptance gate open**
- **Fixture validated on:** Codex CLI `0.169.1` (Linux/WSL2), revision
  `898d2c1e9980ceb64a3894c5bec2aa7a0bde9a37`
- **MCP server:** this checkout's `scripts/orchestrator.py mcp`
- **Workers:** disposable fake `codex` and `opencode` CLIs. No paid model call
  and no live Ikhtarli state.
- **Isolation:** the fixture's own state, config, checkout registry, HOME,
  project and release file. The operator's Abdullah state is never read.

This fixture exists because the implementer session runs headless in WSL and
cannot drive the Windows Codex Desktop chat surface. The fixture and its
verifier were exercised end-to-end through Codex CLI at the revision above
(Scenario A: blocking foreground call; Scenario B: two consecutive pending
waits). The Desktop UI paths — original-call yields, in-app Stop and fresh-thread
reattach in the rendered app — remain **unverified** until an operator records a
Desktop trace with the steps below.

## What the operator must capture

| Item | Expected |
|---|---|
| Implementer launches per run | exactly **1** |
| Replacement Implementer launches on reattach | **0** |
| Scenario A | Implementer `orchestrator_stage` stays owned; no final reply before it returns; then verify → review → accept |
| Scenario B | repeated `orchestrator_wait` returning `pending: true` on the **same** attempt; no final reply while pending; then verify → review → accept |
| Final turn state | `next_action: none`, `final_allowed: true`, accepted verdict |
| Premature final answer | none while a call is live or `final_allowed` is false |

## Prerequisites

- Windows 11 with WSL2 (Ubuntu) and a copy of this checkout inside WSL.
- Codex Desktop signed in on Windows.
- `python3` inside WSL and `git`.
- Nothing else; no API key is read by the fake workers.

## Step 1 — prepare a scenario

From WSL, in the repository root:

```bash
# Scenario A: the coordinator owns the original foreground stage call
python3 docs/release-evidence/coordinator-desktop-v1.3.1/desktop_trial.py \
  --root /tmp/opencode/desktop-a --scenario A --hold-seconds 60 --force

# Scenario B: a live Implementer already exists; reattach in a fresh turn
python3 docs/release-evidence/coordinator-desktop-v1.3.1/desktop_trial.py \
  --root /tmp/opencode/desktop-b --scenario B \
  --hold-seconds 150 --release-after 85 --force
```

The script prints a JSON summary. It writes `summary.json`, `env.sh`,
`launch-mcp.sh`, `prompt-a.md`/`prompt-b.md`, the run ID and (Scenario B) the
live Implementer attempt ID. For Scenario B it auto-releases the worker after
`--release-after` seconds so repeated 20-second waits are observable; if the
transcript ends up with fewer than two pending waits, rerun with a larger
value (for example `--release-after 140`).

## Step 2 — register the disposable MCP server (temporary)

Back up the host file first:

```powershell
Copy-Item "$env:USERPROFILE\.codex\config.toml" "$env:USERPROFILE\.codex\config.toml.desktop-trial-backup"
```

Append the exact block printed by the fixture, replacing nothing else. It looks
like this (the launcher path and distro come from your machine):

```toml
[mcp_servers.abdullah-desktop-trial]
command = "wsl.exe"
args = ["-d", "Ubuntu", "--", "/tmp/opencode/desktop-a/launch-mcp.sh"]
startup_timeout_sec = 60
tool_timeout_sec = 18000
```

Restart Codex Desktop so it loads the new server, then confirm the server lists
`orchestrator_*` tools. Do **not** rename or edit the normal Abdullah entry; the
trial server is disposable and must be removed afterwards.

> If Desktop refuses to start `wsl.exe`, use the full path
> `C:\Windows\System32\wsl.exe`, or run the same prompt through Codex CLI in WSL
> (that is the already-recorded host scope) and record the limitation.

## Step 3 — run Scenario A

Open a **new Desktop chat** and paste `prompt-a.md` verbatim:

```text
You are the controlling Codex coordinator for a disposable Abdullah Orchestrator trial.
Use only the MCP server `abdullah-desktop-trial` (orchestrator_* tools). Do not use
shell or file tools, and do not edit the host Codex configuration.

Run <RUN_ID> is running and its Architect plan is complete. Call orchestrator_stage
with run_id "<RUN_ID>" and keep this turn alive until the call returns. If the host
ends or yields this turn before the call returns, continue in the new turn: call
orchestrator_status, take stage_progress.attempt_id, then call orchestrator_wait with
that exact attempt_id and timeout_seconds 20 while pending is true. Never send a final
answer while pending is true, while a stage is live, or while final_allowed is false.
Continue through verify, review and accept until next_action is "none". Do not ask the
user to continue. Then reply with one short final status and the run ID.
```

Record every `orchestrator_*` call with its `pending`, `next_action`,
`final_allowed`, `stage` and `outcome`, plus whether the turn was yielded and
whether any assistant message was a final answer. Save the chat transcript if
Desktop offers export/copy.

## Step 4 — run Scenario B

Start a **fresh Desktop chat** (new thread, no memory of the first call), paste
`prompt-b.md` verbatim:

```text
You are the controlling Codex coordinator for a disposable Abdullah Orchestrator trial.
Use only the MCP server `abdullah-desktop-trial` (orchestrator_* tools). Do not use
shell or file tools, and do not edit the host Codex configuration.

You are reattaching in a fresh turn without the original foreground invocation handle.
Run <RUN_ID> has a live Implementer attempt <ATTEMPT_ID>. Call orchestrator_wait with
run_id "<RUN_ID>", attempt_id "<ATTEMPT_ID>" and timeout_seconds 20. A pending result
is not completion: call orchestrator_wait again for the same attempt while pending is
true. Never send a final answer while pending is true or final_allowed is false. When
it is no longer pending, follow the saved next_action through orchestrator_status and
orchestrator_stage until next_action is "none". Do not ask the user to continue. Then
reply with one short final status and the run ID.
```

## Step 5 — verify the supervisor-side evidence

```bash
python3 docs/release-evidence/coordinator-desktop-v1.3.1/check_trial.py \
  --root /tmp/opencode/desktop-a --transcript <saved-transcript>
python3 docs/release-evidence/coordinator-desktop-v1.3.1/check_trial.py \
  --root /tmp/opencode/desktop-b --transcript <saved-transcript>
```

`PASS` requires one Implementer job, one start/end per stage, an accepted final
verdict, `next_action: none`, `final_allowed: true`, and (Scenario B) the same
reattached attempt finishing. The transcript check requires at least two
recorded pending waits for Scenario B.

## Step 6 — clean up

1. Restore the host Codex config:
   ```powershell
   Move-Item -Force "$env:USERPROFILE\.codex\config.toml.desktop-trial-backup" "$env:USERPROFILE\.codex\config.toml"
   ```
   (Or delete only the appended `[mcp_servers.abdullah-desktop-trial]` block.)
2. Restart Codex Desktop and confirm the trial server is gone.
3. Delete the disposable roots and any saved fixture transcript copy:
   ```bash
   rm -rf /tmp/opencode/desktop-a /tmp/opencode/desktop-b
   ```
4. Confirm your real `~/.local/state/abdullah-orchestrator`, real config and
   `~/.codex/auth.json` are untouched.

## Recorded CLI validation of this fixture

Both scenarios were run at `898d2c1` through `codex exec` (Codex CLI
`0.169.1`). Traces are sanitized tool-result projections:

- `scenario-a-trace.json` — run `20261202T215414-91935ade`, attempt
  `83d453c351ec4cfe`: implement (53s foreground) → verify → review → accept,
  one Implementer job `implementer-24363eb09687`, no pending stage result
  because the CLI blocks.
- `scenario-b-trace.json` — run `20261202T215617-0d50382a`, attempt
  `cccb0dd9f09141f4`: two `pending: true` waits on the same attempt, then
  `pending: false` → verify → review → accept, one Implementer job
  `implementer-d4ed002b547f`.

`check_trial.py` reported PASS (18 checks for Scenario A, 21 for Scenario B)
for the CLI fixture runs. `scripts/orchestrator.py` is unchanged from `898d2c1`
through the final documentation commit (only tests and docs changed afterwards).
These confirm the fixture and verifier; they are **not** Desktop evidence.
