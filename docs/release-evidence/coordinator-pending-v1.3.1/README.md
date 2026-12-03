# v1.3.1 Codex CLI coordinator trial — pending waits and reattachment

- **Product version:** `1.3.1`
- **Tested revisions:** `175726a0b5bc999dea8398e06eae598707de5806`,
  `898d2c1e9980ceb64a3894c5bec2aa7a0bde9a37`,
  `2fb43ca2dd849a31a784a3f4a8f0726c57b6736b` and
  `26b46918f4d63db32ce5a4d82c9cc0b1612d4587` (see “Revision binding”)
- **Host:** **Codex CLI `0.169.1`** on Linux/WSL2, non-interactive `codex exec`.
  This is not the Windows Codex Desktop surface.
- **MCP server:** this checkout's `scripts/orchestrator.py mcp`
- **Workers:** disposable fake `codex` and `opencode` CLIs; no paid worker or
  live Ikhtarli dispatch
- **State/config:** isolated `/tmp/opencode/...` state directory and config
- **Sanitized:** no credentials, raw prompts beyond the trial instruction, or
  model output beyond short status lines

## Revision binding

The original trials ran on the working tree that was committed as `175726a`.
The supervisor file used by those trials is byte-identical to the one in that
commit; only documentation and release evidence changed afterwards. Both
scenarios were then re-run with the committed fixture at `898d2c1`, again at
`2fb43ca`, and again at `26b4691` (correction 05), so the current results below
are bound to that exact revision. The trace files record the host, source
revision and ordered tool results.

The correction-04 fixture prompts now require Scenario A to keep waiting on the
original foreground call inside the same Desktop turn; a genuinely ended turn is
an A failure, not a reattachment. Codex CLI cannot exercise that distinction
because it blocks the call, so the CLI results below prove the supported blocking
path only. Desktop same-turn acceptance remains open.

## Scenario A — the host owns the foreground stage call

Run `20261203T054502-3d5d3ca1` (revision `26b4691`) through the fixture in
[../coordinator-desktop-v1.3.1/](../coordinator-desktop-v1.3.1/):

1. `orchestrator_stage` (implement) — **the foreground call remained live for
   11.9 s** and returned `outcome: complete`, `next_action: orchestrator_stage`
2. `orchestrator_stage` (verify) → complete
3. `orchestrator_stage` (review) → complete
4. `orchestrator_stage` (accept) → complete, `next_action: none`,
   `final_allowed: true`

The coordinator posted commentary while waiting and did not send a final answer
or start a replacement stage. The run ended `complete`, accepted, with exactly
one Implementer job (`implementer-0e8c4978d024`, attempt
`7ad96165b5784cab`).

Host observation: Codex CLI `0.169.1` **does not expose a yielded/pending stage
result**; its foreground tool call blocks and returns once. Scenario A therefore
proves the supported foreground wait, not repeated host-side yields or same-turn
Desktop ownership.

Earlier runs at `2fb43ca` (`20261203T044955-dedb3073`, job
`implementer-4434567033bf`), `898d2c1` (`20261202T215414-91935ade`, job
`implementer-24363eb09687`) and `175726a` (`20261202T204618-250b2e28`, job
`implementer-32342d59022d`) showed the same blocking behavior.

## Scenario B — reattached turn with the same live attempt

Run `20261203T054648-b427635e` (revision `26b4691`), attempt
`bb761e7559004686`. A fresh turn without the original invocation handle called:

1. `orchestrator_wait` attempt `bb761e7559004686` → `pending: true` (20 s)
2. `orchestrator_wait` same attempt → `pending: true`
3. `orchestrator_wait` same attempt → `pending: false`,
   `next_action: orchestrator_stage`
4. `orchestrator_status` → `next_action: orchestrator_stage`
5. `orchestrator_stage` (verify) → complete
6. `orchestrator_stage` (review) → complete
7. `orchestrator_stage` (accept) → complete, `next_action: none`,
   `final_allowed: true`

There was no final reply while pending. The saved terminal result was followed
through verification, review and acceptance automatically. The run ended
`complete`, accepted, with exactly one Implementer job
(`implementer-8e3faff524fb`) and zero replacement launches on reattach.

Earlier `2fb43ca` (`20261203T050545-7d947b75`, attempt `f7b2bdf47b494d7c`,
job `implementer-d556cf144c62`), `898d2c1` (`20261202T215617-0d50382a`, attempt
`cccb0dd9f09141f4`, job `implementer-d4ed002b547f`) and `175726a`
(`20261202T204113-de9fef75`, attempt `23dd2433524d4d49`, job
`implementer-bbf99d4301d5`) runs recorded the same repeated-pending path.

## Limits

- **Windows Codex Desktop, in-app Stop and desktop fresh-thread recovery were
  not exercised.** The desktop fixture and operator steps are in
  [../coordinator-desktop-v1.3.1/README.md](../coordinator-desktop-v1.3.1/README.md);
  that acceptance gate remains open.
- The reattachment fixture used a temporary CODEX_HOME, fake workers and a
  disposable state directory. It is not a live paid-worker or Ikhtarli trial.
- Scenario A could not capture repeated host-side yields because this CLI blocks
  on the foreground call; the supported wait was exercised in Scenario B.
