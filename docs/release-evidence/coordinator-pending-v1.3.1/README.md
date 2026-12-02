# v1.3.1 Codex coordinator trial — pending waits and reattachment

- **Product version:** `1.3.1`
- **Tested source:** `b5a1f14` plus the local v1.3.1 correction-02 working tree
- **Host:** Codex CLI `0.169.1` on Linux/WSL2, non-interactive `codex exec`
- **MCP server:** this checkout's `scripts/orchestrator.py mcp`
- **Workers:** disposable fake `codex` and `opencode` CLIs; no paid worker or live Ikhtarli dispatch
- **State/config:** isolated `/tmp/codex-trial` state directory and config
- **Sanitized:** no credentials, raw prompts beyond the trial instruction, or model output beyond short status lines

## Scenario A — the host owns the foreground stage call

One user request asked the Codex coordinator to start and complete a disposable
run. The host called the real MCP path in this order:

1. `orchestrator_start` → run `20261202T204618-250b2e28`
2. `orchestrator_stage` (plan) → complete
3. `orchestrator_stage` (implement) → **the foreground call remained live for about a minute**
4. `orchestrator_stage` (verify) → complete
5. `orchestrator_stage` (review) → complete
6. `orchestrator_stage` (accept) → complete, `next_action: none`, `final_allowed: true`

During step 3 the coordinator posted commentary that the foreground call was
still running and that it would wait for the report. It did not send a final
answer or start a replacement stage. The run ended `complete`, accepted, with
exactly **one** Implementer job (`implementer-32342d59022d`).

Host observation: Codex CLI `0.169.1` **does not expose a yielded/pending stage
result**; its foreground tool call blocks and returns once. Scenario A therefore
proves the existing foreground wait, not repeated host-side yields.

## Scenario B — reattached turn with the same live attempt

A disposable Implementer was started outside Codex. One user request then asked
Codex to reattach by run ID and attempt ID. The host called:

1. `orchestrator_wait` attempt `23dd2433524d4d49` → `pending: true` (20s)
2. `orchestrator_wait` same attempt → `pending: true`
3. `orchestrator_wait` same attempt → `pending: true`
4. `orchestrator_wait` same attempt → `pending: true`
5. `orchestrator_wait` same attempt → `pending: true`
6. `orchestrator_wait` same attempt → `pending: true`
7. `orchestrator_wait` same attempt → `pending: false`, `next_action: orchestrator_stage`
8. `orchestrator_status` → `next_action: orchestrator_stage`
9. `orchestrator_stage` (verify) → complete
10. `orchestrator_stage` (review) → complete
11. `orchestrator_stage` (accept) → complete, `next_action: none`, `final_allowed: true`

There was no final reply while pending. The saved terminal result was followed
through verification, review and acceptance automatically. Run
`20261202T204113-de9fef75` ended `complete`, accepted, with exactly **one**
Implementer job (`implementer-bbf99d4301d5`) and **zero** replacement launches on
reattach.

## Limits

- Windows Codex desktop, in-app Stop, and desktop fresh-thread recovery were
  **not** exercised. No claim is made about those UI paths.
- The reattachment fixture used a temporary CODEX_HOME, fake workers and a
  disposable state directory. It is not a live paid-worker or Ikhtarli trial.
- Scenario A could not capture repeated host-side yields because this CLI blocks
  on the foreground call; the supported wait was exercised in Scenario B.
