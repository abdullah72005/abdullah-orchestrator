# Windows Codex Desktop coordinator trial — v1.3.2

- **Product version:** `1.3.2` (unreleased candidate)
- **Status:** fixture and verifier executable; **Desktop acceptance
  NOT_ASSESSED** — no real Desktop trace exists for this candidate.
- **Workers:** disposable fake `codex`/`opencode` CLIs. No credentials, paid
  model call or live Ikhtarli state.
- **Historical evidence:** v1.3.1 files are unchanged.

## What the fixture distinguishes

| Scenario | Setup before Desktop | Desktop-controlled calls | Gate |
|---|---|---|---|
| **A** | Only `start_run`; no stage dispatched by the fixture. | All stages, including Plan and Implement. | Same-turn yields of the owner Implementer call (at least two pending, same attempt, stage `implement`) **or** blocking proof; accepted without a final answer or user continuation. |
| **B** | Fixture runs Plan and starts Implementer attempt `X`; records an attachment notice. | Verify, Review, Accept (Plan/Implement are setup, not Desktop dispatches). | At least two `orchestrator_wait` pending results and the terminal result on exactly `X`; zero replacements. |
| **C** | Fixture runs Plan, Implement, Verify; records the verification digest and enables a one-shot fake Reviewer reset. | Review (fails once), Review (retry), Accept. | Both Reviewer attempts, ordinary MCP `reconcile` then `resume`, unchanged verification digest, no repeated checks, no fabricated approval. |
| **D** | Fixture starts a normal automatic run; its per-run owner plans and starts Implementer. | Attach only; no stage dispatch. | Original turn ends while the worker is live, the owner continues, a fresh chat attaches to the same run, completion precedes the fresh attach or continues on it, and no replacement worker is launched. |

The fake Reviewer reset is deterministic and one-shot. It goes through the real
supervisor dispatch failure, retry ledger, reconcile and resume paths; it is not
a synthetic approval and not a generic process kill.

`summary.json` is immutable setup metadata: it records the fixture revision/tree,
run, scenario, transport and expected Desktop calls. Completion, acceptance,
attempts, durations, C failure/reconcile/retry and verification continuity are
derived read-only from the run's `state.json` and `journal.jsonl` by
`check_trial.py`, whether the run was driven by the generated launcher or by
`--verify-supervisor`. No post-run rewrite of the summary is required.

## Supervisor-only verification (no Desktop, no credentials)

```bash
# One isolated root per scenario; --force only replaces a fixture-owned root.
python3 docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py \
  --root /tmp/opencode/v132-a --scenario A --verify-supervisor --force
python3 docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py \
  --root /tmp/opencode/v132-b --scenario B --verify-supervisor --force
python3 docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py \
  --root /tmp/opencode/v132-c --scenario C --verify-supervisor --force
python3 docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py \
  --root /tmp/opencode/v132-d --scenario D --verify-supervisor --force

for s in a b c d; do
  python3 docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py \
    --root /tmp/opencode/v132-$s
done
```

Each run must print `supervisor_verification: PASS` and
`desktop_acceptance: NOT_ASSESSED`.

## Actual Desktop trial

1. Prepare a fresh root and prompt (A example; use B/C with their own roots):

   ```bash
   python3 docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py \
     --root /tmp/opencode/v132-desktop-a --scenario A --hold-seconds 600
   ```

2. Append only the printed `[mcp_servers.abdullah-desktop-trial]` block to the
   Codex config Desktop reads, restart Desktop, confirm the server lists
   `orchestrator_*`, and leave the normal Abdullah server untouched.

3. Paste the printed prompt verbatim into a new Desktop chat. For A, release the
   fake Implementer only after the same-turn behavior is observed:

   ```bash
   touch /tmp/opencode/v132-desktop-a/release
   ```

   B's prompt attaches to the fixture-started attempt and must state that the
   launch was not a Desktop dispatch. C's prompt calls Review, observes the
   one-shot reset, then calls ordinary `orchestrator_reconcile` and
   `orchestrator_resume` before the Review retry. D's prompt attaches, reports
   the durable owner/progress, ends the original turn while the worker is live,
   and attaches again from a fresh chat. Touch `release` for D at any time; the
   owner does not need the chat to continue.

4. Copy `desktop-trace-template.json` to `<ROOT>/desktop-trace.json` and fill it
   from observed turns. Compute the three evidence hashes from the fixture:

   ```bash
   sha256sum <ROOT>/state/<RUN>/state.json <ROOT>/state/<RUN>/journal.jsonl \
     <ROOT>/summary.json
   ```

   The trace must use a host starting `codex-desktop`, the summary's transport,
   and the fixture/run IDs. `desktop_calls` must match
   `<ROOT>/summary.json`'s `desktop_calls_expected` in durable event order. Each
   call carries its `attempt_id`, the actor/model/effort actually visible, the
   journal task/expected output, a duration matching the recorded stage, concrete
   visible result text, and the observed `normalized_outcome` and `next_action`.
   Do not copy durable outcome fields into the observed values. Verify calls need
   `check_progress` and `model_active: false`; if live progress was unavailable,
   identify the bounded replay. C recovery must name the exact failed Reviewer
   job in both reconcile and resume, then one different later Reviewer
   completion, before acceptance, with no verification restart. D records at
   least two turns, the original ending before completion, a fresh attach to the
   same run, and the durable owner's `mode/state`.

5. Run both verifiers:

   ```bash
   python3 docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py \
     --root <ROOT>
   python3 docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py \
     --root <ROOT> --desktop-trace <ROOT>/desktop-trace.json
   ```

6. Remove only the trial registration and delete the fixture root. Confirm the
   real Abdullah server, live state and `~/.codex/auth.json` were not changed.

An early host exit plus a successful exact-attempt reattach may be recorded as
recovery evidence (`recovery.mode: "early_exit_reattach"`), but it **fails** the
original-turn A/B gate. Missing fixture identity, host build, evidence hashes,
attempts, expected output, numeric duration, C recovery order or durable
acceptance also fails.

## Verdict

`desktop_acceptance: NOT_ASSESSED` until an operator supplies a real Desktop
trace for a named build and the tested candidate revision/tree. Supervisor and
synthetic tests do not substitute. Verified host events: ending the Desktop turn,
closing the MCP stdio connection and starting a fresh chat do not stop the WSL
per-run owner. Stopping WSL or rebooting does; the next attach restarts the owner
from durable state. If the real Desktop host cannot be exercised, record that
capability gap and keep release approval pending.
