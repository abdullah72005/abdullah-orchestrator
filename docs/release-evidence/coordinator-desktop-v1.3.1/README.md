# Windows Codex Desktop coordinator trial — v1.3.1

- **Product version:** `1.3.1`
- **Status:** **fixture ready; Desktop surface not exercised — acceptance gate open**
- **Fixture validated on:** Codex CLI `0.169.1` (Linux/WSL2) — see the recorded
  CLI section at the end. The CLI host cannot yield a foreground call, so it
  cannot supply Desktop acceptance.
- **MCP server:** this checkout's `scripts/orchestrator.py mcp`
- **Workers:** disposable fake `codex` and `opencode` CLIs. No paid model call
  and no live Ikhtarli state.
- **Isolation:** the fixture's own state, config, checkout registry, HOME,
  project and release file. The operator's Abdullah state is never read.

This fixture exists because the implementer session runs headless in WSL and
cannot drive the Windows Codex Desktop chat surface. Until an operator runs it
and supplies the trace below, **Desktop acceptance is NOT_ASSESSED**: passing the
supervisor verifier is not Desktop acceptance.

## What the gate measures

| Scenario | Required observation | Fails when |
|---|---|---|
| **A — original same-turn call** | Either **two or more consecutive pending yields of the same foreground invocation inside the original turn, followed by that call's result**, or proof that the same call **blocked** and owned the work through completion. Then verify/review/accept follow with one Implementer launch. | The Desktop turn **ends before the stage call returns**; a single yield with no blocking proof; a yield/result in another turn; or a final answer before saved acceptance. A recovery after failure is a **new** run, not an A pass. |
| **B — fresh-thread reattach** | One reattached turn without the original handle: **at least two `pending: true` results and then the exact attempt's terminal result** from `orchestrator_wait`. Then verify/review/accept follow, with zero replacement launches. | Fewer than two pending waits; waits split across turns; waits on a different attempt; an early turn exit; extra user continuation; a final answer while pending. |

Both scenarios must end accepted (`next_action: none`, `final_allowed: true`)
with exactly one Implementer launch overall and `user_messages: 0`.

## Prerequisites

- Windows 11 with WSL2 (Ubuntu) and this checkout inside WSL.
- Codex Desktop signed in on Windows.
- `python3` and `git` inside WSL.
- Nothing else; the fake workers read no API key.

## Step 1 — prepare a fresh scenario

Every run gets a **new root**; the script defaults to a new
`/tmp/opencode/abdullah-desktop-trial-*` directory. Do not point two trials at
one root. `--force` only replaces a root that carries this fixture's marker.

```bash
# Scenario A — the coordinator must own the original call in one Desktop turn.
python3 docs/release-evidence/coordinator-desktop-v1.3.1/desktop_trial.py \
  --scenario A --hold-seconds 600

# Scenario B — a live Implementer already exists; reattach in a fresh chat.
python3 docs/release-evidence/coordinator-desktop-v1.3.1/desktop_trial.py \
  --scenario B --hold-seconds 600
```

The JSON summary prints the fresh root, run ID, MCP launcher, trace template,
and the **operator-controlled release command**:

```bash
touch <ROOT>/release
```

The fake Implementer holds until that file appears (or the 600-second hard cap),
so it reliably spans the observations. Use `--release-after N` only when a
timed release is acceptable; the default `0` waits for the operator.

## Step 2 — append only the trial registration

Append the block printed by the fixture to the **end** of
`%USERPROFILE%\.codex\config.toml` (or the config Codex Desktop reads):

```toml
[mcp_servers.abdullah-desktop-trial]
command = "wsl.exe"
args = ["-d", "Ubuntu", "--", "/tmp/opencode/abdullah-desktop-trial-XXXX/launch-mcp.sh"]
startup_timeout_sec = 60
tool_timeout_sec = 18000
```

Use the exact launcher path and distro printed by the fixture. Restart Codex
Desktop, confirm the trial server lists `orchestrator_*` tools, and leave the
normal Abdullah server untouched.

> If Desktop refuses to start `wsl.exe`, use `C:\Windows\System32\wsl.exe`, or
> record that the Desktop host could not launch the fixture and keep the gate
> open. Do not silently fall back to CLI and call it Desktop evidence.

## Step 3 — run Scenario A

Open a **new Desktop chat** and paste `prompt-a.md` verbatim (the file contains
the run ID filled in):

```text
You are the controlling Codex coordinator for a disposable Abdullah Orchestrator trial.
Use only the MCP server `abdullah-desktop-trial` (orchestrator_* tools). Do not use
shell or file tools, and do not edit the host Codex configuration.

Scenario A. Run <RUN_ID> is running and its Architect plan is complete. Call
orchestrator_stage with run_id "<RUN_ID>" and keep the SAME original call alive until it
returns. The host may report a pending or yielded tool result: if it does, keep waiting
on that SAME call inside the SAME turn. Do not open a new turn, do not substitute
orchestrator_wait for the live call, and do not send a final answer while pending is true
or final_allowed is false. A blocking foreground call that returns once is acceptable for
this scenario; state that the host blocked.

If the host genuinely ends the turn before the stage call returns, Scenario A FAILS. Stop
and report exactly: "A FAILED: turn ended before completion". Do not continue in a new
turn as if A passed; a reattachment is recorded separately as Scenario B.

After the call returns, continue through verify, review and accept until next_action is
"none". Do not ask the user to continue. Then reply with one short final status and the
run ID.
```

Record every turn boundary and every host yield of the original call (turn,
invocation, attempt ID, `pending`, `next_action`). Acceptable A evidence is one
of:

- **Yielding host:** at least two consecutive `pending: true` yields of the same
  foreground invocation, all in the original turn, then that call's result.
- **Blocking host:** the same call blocked and owned the work through completion
  in the original turn; record `blocking_foreground_owned_through_completion: true`
  and leave `ordered_waits` empty.

Release the worker only after the evidence you need is recorded:

```bash
touch <ROOT>/release
```

If the turn ends early, stop. That is an A failure, not a pass. Rerun A from a
**new fixture root**; do not append a recovery to the failed trace or reuse it
as B.

## Step 4 — run Scenario B

Start a **fresh Desktop chat** (new thread, no memory of A) and paste
`prompt-b.md` verbatim:

```text
You are the controlling Codex coordinator for a disposable Abdullah Orchestrator trial.
Use only the MCP server `abdullah-desktop-trial` (orchestrator_* tools). Do not use
shell or file tools, and do not edit the host Codex configuration.

Scenario B. The fixture has already started and registered a live Implementer attempt
<ATTEMPT_ID> for run <RUN_ID>; an operator will release that same worker after the required
waits are observed. Reattach in this fresh turn without the original foreground invocation
handle. Call orchestrator_wait with run_id "<RUN_ID>", attempt_id "<ATTEMPT_ID>" and
timeout_seconds 20. While it returns pending true, call it again for the SAME attempt and
keep the worker alive. Never send a final answer while pending is true or final_allowed is
false, and do not start a replacement Implementer.

When it is no longer pending, follow the saved next_action through orchestrator_status and
orchestrator_stage until next_action is "none". If the host ends this turn before the
attempt finishes, note that turn boundary explicitly; the repeated waits must still target
the same attempt. Do not ask the user to continue. Then reply with one short final status
and the run ID.
```

Keep the worker alive until the **same reattached turn** shows at least two
`pending: true` waits on the same attempt followed by that attempt's terminal
`pending: false` result; then release:

```bash
touch <ROOT>/release
```

Do not split the pending waits and the terminal result across turns, do not ask
the user to continue, and do not start a replacement Implementer.

## Step 5 — record the Desktop trace

Copy `desktop-trace-template.json` from this directory to
`<ROOT>/desktop-trace.json` and fill it from the actual run:

- `host`, `host_version`, `mcp_tool_path` — the real Desktop host and the
  `wsl.exe … launch-mcp.sh` path.
- `source_revision` — must equal the fixture's printed `source_revision`.
- `scenario`, `run_id`, and every `turns[]` entry with
  `ended_before_completion` and `final_answer`.
- `ordered_waits[]` — for A, yields of the original foreground call
  (`turn: 1`, `invocation: "foreground"`), ending with that call's result; for B,
  `orchestrator_wait` results (`turn: 1`, `invocation: "reattach"`), at least two
  pending entries followed by the exact attempt's terminal result.
- `blocking_foreground_owned_through_completion` — true only for the A blocking
  path, with no `ordered_waits`.
- `implementer_launches`, `replacement_launches`, `premature_final_answer`,
  `user_messages` (must be `0`), and the accepted `result`.

Do not copy values from the CLI runs; the host is different.

## Step 6 — verify (two verdicts)

```bash
python3 docs/release-evidence/coordinator-desktop-v1.3.1/check_trial.py \
  --root <ROOT> --desktop-trace <ROOT>/desktop-trace.json \
  --transcript <saved transcript, optional>

# Supervisor facts only; Desktop stays NOT_ASSESSED:
python3 docs/release-evidence/coordinator-desktop-v1.3.1/check_trial.py --root <ROOT>
```

The output separates:

- `supervisor_verification` — one Implementer job and launch, a matched
  start/end for every attempt, stages beginning at plan and ending at acceptance,
  accepted final state, `next_action: none`, `final_allowed: true`; for B the
  same reattached attempt finished. Integration may legitimately re-run
  verify/review/accept, so those stages are not required to appear only once.
- `desktop_acceptance` — PASS / FAIL / NOT_ASSESSED from the operator trace.

An A trace fails with a single yield and no blocking proof, an early turn exit,
yields or results outside the original turn, extra user messages, or a final
answer before acceptance. A B trace fails with fewer than two pending waits, a
split turn, a wrong attempt, a missing exact-attempt terminal result, an early
exit, or a premature final answer. Passing the supervisor check alone leaves the
Desktop gate open.

## Step 7 — remove only the trial registration

```bash
# Preview, then apply. Only the trial table is removed.
python3 docs/release-evidence/coordinator-desktop-v1.3.1/remove_registration.py \
  --config /mnt/c/Users/<you>/.codex/config.toml
python3 docs/release-evidence/coordinator-desktop-v1.3.1/remove_registration.py \
  --config /mnt/c/Users/<you>/.codex/config.toml --apply
```

Restart Codex Desktop and confirm the trial server is gone. Do **not** restore a
whole-file backup; unrelated settings may have changed. Then delete the fixture
root:

```bash
rm -rf <ROOT>
```

Confirm your real `~/.local/state/abdullah-orchestrator`, normal config and
`~/.codex/auth.json` are untouched.

## Recorded CLI validation of this fixture

Both scenarios were run at `26b4691` through `codex exec` (Codex CLI
`0.169.1`) with the fake worker released by an operator stand-in. Sanitized
tool-result traces are `scenario-a-trace.json` and `scenario-b-trace.json`.

- **A** — run `20261203T054502-3d5d3ca1`, attempt `7ad96165b5784cab`:
  implement blocked 11.9 s in the foreground → verify → review → accept; one
  Implementer job `implementer-0e8c4978d024`.
- **B** — run `20261203T054648-b427635e`, attempt `bb761e7559004686`: two
  consecutive `pending: true` waits on the same attempt, then the terminal
  `pending: false` result → verify → review → accept; one Implementer job
  `implementer-8e3faff524fb`, zero replacement launches.
- `check_trial.py` without a Desktop trace: `supervisor_verification: PASS`,
  `desktop_acceptance: NOT_ASSESSED` (27 and 28 checks).

These confirm the fixture, prompts, release control and verifier on the CLI
host only. The CLI host cannot produce Desktop turn boundaries or host yields,
so these are **not** Desktop acceptance; the Desktop, in-app Stop and
fresh-thread recovery gate remains open.
