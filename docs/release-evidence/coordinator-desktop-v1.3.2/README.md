# Windows Codex Desktop coordinator trial — v1.3.2

- **Product version:** `1.3.2` (unreleased candidate)
- **Status:** **fixture and verifier ready; Desktop surface not exercised —
  acceptance gate NOT_ASSESSED**
- **Host:** Windows 11 + WSL2 + Codex Desktop. A CLI or synthetic trace is
  supporting evidence only and never passes this gate.
- **Workers:** disposable fake `codex`/`opencode` CLIs. No paid model call and no
  live Ikhtarli state.
- **Base fixture:** the v1.3.1 fixture and its isolation/lifecycle remain
  unchanged. This directory adds the v1.3.2 verifier, trace schema and the
  Reviewer-reset scenario.

## Why this gate is open

The implementer session runs headless in WSL. It cannot observe Desktop turn
boundaries, foreground yields, in-app progress rendering or a fresh-chat
reattachment. Everything below must be run and recorded by the operator on the
actual Desktop build. Supervisor tests and synthetic traces prove the verifier,
not Desktop acceptance.

## What the gate measures

| Scenario | Required observation | Fails when |
|---|---|---|
| **A — original same-turn call** | Two or more consecutive pending yields of the same foreground invocation inside the original turn, then that call's result, **or** proof the same call blocked through completion. Then plan/implement/verify/review/accept reach accepted. | The turn ends before the call returns; a single yield with no blocking proof; a yield/result in another turn; a final answer before saved acceptance. |
| **B — fresh-chat reattach** | One reattached turn without the original handle: at least two `orchestrator_wait` pending results and then the exact attempt's terminal result. No replacement launch. | Fewer than two pending waits; waits split across turns; a different attempt; an early exit; extra user continuation. |
| **C — reconciled Reviewer reset** | A transient Reviewer connection reset is proven stopped, reconciled normally, and resumed through ordinary MCP with no fabricated operator approval. The passing verification is preserved and exactly one Reviewer is retried. | Any approval prompt is fabricated; verification or checks rerun unnecessarily; the Reviewer is replaced or duplicated; the run does not reach accepted. |

Every tested controlling turn must reach `accepted` (`next_action: none`,
`final_allowed: true`) without an intermediate final answer or a user
"continue" message. Each stage must show a visible dispatch announcement and a
visible outcome with measured duration and saved next action. Verification must
show `completed/total` check progress while it runs and state that no model is
active. Any replay must be visibly identified and bounded.

An early exit followed by a successful exact-attempt reattach is **recovery
evidence**, not an A pass. Record it under `recovery.mode:
"early_exit_reattach"`; do not reuse an A trace for it.

## Operator steps

1. Prepare an isolated root and fake workers with the v1.3.1 fixture (it already
   builds A and B):

   ```bash
   python3 docs/release-evidence/coordinator-desktop-v1.3.1/desktop_trial.py \
     --scenario A --hold-seconds 600
   # then a separate root:
   python3 docs/release-evidence/coordinator-desktop-v1.3.1/desktop_trial.py \
     --scenario B --hold-seconds 600
   ```

   Copy the printed `prompt-a.md`/`prompt-b.md`, MCP launcher and release
   command. Append only the printed `[mcp_servers.abdullah-desktop-trial]`
   registration to the Codex config Desktop reads, restart Desktop, and leave
   the normal Abdullah server untouched.

2. In a **new Desktop chat**, paste the scenario prompt verbatim. Keep the MCP
   server scoped to `abdullah-desktop-trial`; do not use shell/file tools.

3. Scenario C uses the same disposable run machinery with a deliberately
   stopped Reviewer. Reproduce it by starting a Reviewer stage, terminating the
   fake worker process for that exact attempt, then calling
   `orchestrator_reconcile` (ordinary model-callable MCP, no operator token)
   followed by `orchestrator_resume`. The verification record from immediately
   before the Reviewer must remain the same file and digest. If the fixture
   cannot express this without weakening custody, record the blocker instead of
   simulating an approval.

4. Copy `desktop-trace-template.json` to `<ROOT>/desktop-trace.json` and fill it
   from observed Desktop turns only. Do not copy CLI values. For each stage add
   one `calls[]` entry with the visible announcement and outcome, and for
   verification include `check_progress` and `model_active: false`.

5. Run the unchanged supervisor verifier, then the v1.3.2 Desktop verifier:

   ```bash
   python3 docs/release-evidence/coordinator-desktop-v1.3.1/check_trial.py \
     --root <ROOT>
   python3 docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py \
     --root <ROOT> --desktop-trace <ROOT>/desktop-trace.json
   ```

   The first command supplies the supervisor verdict; the second supplies
   `desktop_acceptance`. Both must pass. Save the JSON output, the Desktop build/version,
   the tested commit and tree, and the trace beside this README.

6. Remove the trial registration block and restart Desktop. Never point the
   live Abdullah server at the fixture root.

## Negative evidence to record separately

The synthetic suite `scripts/tests/test_v132_desktop_trial.py` covers missing
announcements, missing outcomes, duplicate stage launches, false acceptance,
missing verification check progress, unidentified replay, fabricated approval
and early-exit recovery classification. Do not present those synthetic cases as
Desktop runs.

## Verdict

`desktop_acceptance: NOT_ASSESSED` until an operator supplies a real Desktop
trace for the tested build. Release approval stays pending on that gate.
