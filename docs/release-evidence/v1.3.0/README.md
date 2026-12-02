# v1.3.0 QA-remediation candidate evidence

- **Product version:** `1.3.0`
- **Supervisor protocol:** `3.1.0` (unchanged)
- **State/config schema:** `3` (unchanged)
- **Worker report contract:** `2` (unchanged)
- **Verification evidence:** `2` (unchanged)
- **Source provenance:** `4` (file mode, index flags, submodules and checkout-local excludes now participate in the signature)
- **Recorded baseline:** `564ce71ac12c06b92cd2fd8f2b1d6ba1afb72cf7` on `main`
- **Work branch:** `v1.3-qa-remediation`
- **Publication status:** local candidate only. No tag, GitHub Release, push or deployment was created by this batch.

This directory records the sanitized, durable evidence produced by the batch. It
does not claim live production acceptance.

## The working gate

Tested source/test revision: `f26ce2c` (tree `991590311199020bbd361186a33915f7b1927a61`),
Python 3.10.12 on WSL2 with a scrubbed PATH that has no host `pytest`. The
589-test deterministic suite ran in 903.6 s, the 24-test restored job in
425.5 s (433.4 s under exported overrides) and the required 15-test
fallback-authority module is reused from the unchanged correction-03 scope
(446.7 s), all exit 0. This evidence commit adds only release-evidence files,
their logs and documentation notes; the production code is unchanged from that
revision.

CI has three required jobs:

1. `deterministic` — `python3 -m unittest discover -s scripts/tests` on Python
   3.10, 3.12 and 3.13, followed by repeated hermetic checks with exported
   `ABDULLAH_STATE_DIR`, `ABDULLAH_CHECKOUT_REGISTRY` and `ABDULLAH_CONFIG`
   overrides.
2. `restored` — the archived correction/reconnect lifecycle, supervisor
   evidence reuse (including derived-record revalidation against the original
   source digest), and quiet/interrupted Implementer cases that the v1.3
   reduction removed from discovery. This job also repeats the run under the
   same exported overrides.
3. `fallback-authority` — the v1.2.5 paid-route fallback contract, run normally
   and again under the same exported overrides.

The `archive` job remains manual. It covers historical release-era, audit-probe
and superseded version-specific modules; see the coverage map in
[`scripts/tests/README.md`](../../../scripts/tests/README.md).

The reduction restored the full pre-reduction test set for
`test_v121_parallel_writers.py` (25 tests) and the complete
`test_parallel_test_runner.py` (34 tests) and
`test_structured_output_schemas.py` (21 tests) modules. The load-bearing
archived exceptions run in the required `restored` job rather than only on
manual dispatch: `EvidenceReuseTests` (14 tests) names every evidence-reuse
assertion, including the archive-line-313 original-record revalidation, and
four `InteractiveWorkflowTests` methods cover interruption, recap, repeated
resume and new-session recovery.

## Required commands

```bash
python3 -m compileall -q scripts
python3 -m unittest discover -s scripts/tests -v
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive python3 -m unittest -v \
  test_v121_combined_lifecycle.CombinedLifecycleTests \
  test_v121_evidence_reuse.EvidenceReuseTests \
  test_v124_controlling_chat.ControllingChatLifecycleTests \
  test_interactive_recovery.InteractiveWorkflowTests.test_coordinator_skill_keeps_a_quiet_attempt_running \
  test_interactive_recovery.InteractiveWorkflowTests.test_live_quiet_implementer_finishes_the_same_attempt_once \
  test_interactive_recovery.InteractiveWorkflowTests.test_interrupt_during_implementation_preserves_changes_and_blocks_duplicate \
  test_interactive_recovery.InteractiveWorkflowTests.test_recap_after_interruption_reports_partial_work_and_next_action \
  test_interactive_recovery.InteractiveWorkflowTests.test_repeated_interrupt_and_resume_never_duplicates_a_dispatch \
  test_interactive_recovery.InteractiveWorkflowTests.test_new_session_recovers_run_state_and_next_action
```

The required `fallback-authority` job runs the archived v1.2.5 fallback module;
`test_b02_r01_fallback_authority` keeps the seven correction-02 fallback cases
in deterministic discovery.

Focused modules for the changed boundaries:

```bash
PYTHONPATH=scripts:scripts/tests python3 -m unittest \
  test_v13_ws1_authority test_v13_ws2_custody \
  test_v13_ws3_verification test_v13_ws4_transport \
  test_v13_ws5_mcp_release
```

The opt-in bounded parallel runner is a developer diagnostic, not the gate:

```bash
python3 scripts/run_tests_parallel.py --parallel --timeout 3600
```

On the maintainer WSL host the runner admits only a serial run because Windows
host-memory headroom is unprovable. That serial result is reported as serial;
no two-worker result is claimed.

Results, exact tested revisions, commands, counts, exits, durations and skips
are in [`results.txt`](results.txt). Sanitized raw logs are retained under
[`logs/`](logs/). [`SHA256SUMS.txt`](SHA256SUMS.txt) covers the retained
summary documents and logs.

## Reproducible evidence bundle

`.gitignore` ignores ordinary `*.log` files but re-includes
`docs/release-evidence/**/*.log`, so the sanitized fallback-authority log is
part of the committed tree instead of a local-only omission. The bundle is
verified from an archive, never from the working directory:

```bash
tmp=$(mktemp -d)
git archive --format=tar HEAD:docs/release-evidence/v1.3.0 | tar -x -C "$tmp"
(cd "$tmp" && sha256sum -c SHA256SUMS.txt)
```

All 14 listed files must report `OK`. The recorded run and its exact output are
in [`results.txt`](results.txt).

## Change scope

The pre-existing v1.2.2, v1.2.4 and v1.2.5 handoff archives that were
accidentally staged by `6dd7dac` are **not** part of this release change. The
21 files remain local user work outside this branch; they are absent from this
isolated worktree and from the final tree. This batch's own brief under
`docs/agent-handoffs/v1.3-qa-remediation/` is retained. The Architect review
artifact supplied separately is also not committed here.

## Evidence limits

The following were **not** run and are not implied by any result here:

- a GitHub-hosted CI run of the workflow (the same commands were executed on
  the maintainer WSL host);
- a true two-worker bounded-parallel run (the runner fell back to serial);
- paid provider routes, deployment or external mutation;
- real Docker image pulls or a live Compose image identity check;
- live Codex, Claude Code or Antigravity binary registration/smoke on this host;
- Windows desktop acceptance;
- DrvFs/9p journal-semantics testing;
- host-mediated MCP elicitation (unsupported; the interactive terminal is the
  only supported consent path).

## Historical manifest check

Every retained handoff manifest under `docs/agent-handoffs/orchestrator-v3-1/evidence/`
was re-hashed against the files actually present in this checkout. No present
file mismatched. Twelve entries name logs that are not retained:

- `aor31/deadline-python310.log`
- `aor31-final-architect/review04-contracts.log`, `review04-focused.log`, `review04-v2.log`
- `aor31-review-r01/review01-focused.log`
- `aor31-review-r02/review02-focused.log`, `review02-v2.log`
- `aor31-review-r03/review03-focused.log`, `review03-v2.log`
- `e2e-review-recovery/baseline-focused.log`
- `e2e-review-recovery-final-architect/focused.log`
- `e2e-review-recovery-review-r01/focused.log`

A reproducibility claim therefore covers only the files present. The missing
logs are annotated here and were not recreated or backfilled.
