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

## Evidence limits

The following were **not** run and are not implied by any result here:

- paid provider routes, deployment or external mutation;
- real Docker image pulls or a live Compose image identity check;
- live Codex, Claude Code or Antigravity binary registration/smoke on this host;
- Windows desktop acceptance;
- DrvFs/9p journal-semantics testing;
- host-mediated MCP elicitation (unsupported; the interactive terminal is the
  only supported consent path).

## Required commands

```bash
python3 -m compileall -q scripts
python3 -m unittest discover -s scripts/tests -v
python3 scripts/run_tests_parallel.py --parallel --timeout 3600
```

The default suite is 366 tests (~13 minutes serial). Historical modules live in
`scripts/tests_archive/` and run only on demand:

```bash
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive \
  python3 -m unittest discover -s scripts/tests_archive -v
```

Focused modules for the changed boundaries:

```bash
PYTHONPATH=scripts:scripts/tests python3 -m unittest \
  test_v13_ws1_authority test_v13_ws2_custody \
  test_v13_ws3_verification test_v13_ws4_transport \
  test_v13_ws5_mcp_release
```

Results and raw log digests are recorded in `results.txt` and `SHA256SUMS.txt`
when the final candidate is verified.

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
