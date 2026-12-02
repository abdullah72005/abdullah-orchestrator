# Default test suite

`scripts/tests/` is the deterministic default suite. CI runs it on every push
and pull request with:

```bash
python3 -m unittest discover -s scripts/tests -v
```

The suite is hermetic: no live model, provider CLI or user state is touched.
Fixtures build temporary repositories and fake CLIs, so it can run on any
Linux/WSL host. For the focused files here, run them directly with:

```bash
PYTHONPATH=scripts:scripts/tests python3 -m unittest \
  test_v31_claude_setup test_v31_antigravity_setup \
  test_v31_antigravity_hosts test_parallel_test_runner \
  test_release_version test_v13_ws1_authority \
  test_v13_ws2_custody test_v13_ws5_mcp_release
```

The opt-in parallel runner understands the same default:

```bash
python3 scripts/run_tests_parallel.py --workers 2
```

## Required restored coverage

The v1.3 test reduction moved historical modules to `scripts/tests_archive/`,
but two behaviors have no complete replacement in `scripts/tests/`: the
correction/reconnect lifecycle and the quiet Implementer. The required CI job
`restored` runs them on every pull request and push:

```bash
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive python3 -m unittest -v \
  test_v121_combined_lifecycle.CombinedLifecycleTests \
  test_v124_controlling_chat.ControllingChatLifecycleTests \
  test_interactive_recovery.InteractiveWorkflowTests.test_coordinator_skill_keeps_a_quiet_attempt_running \
  test_interactive_recovery.InteractiveWorkflowTests.test_live_quiet_implementer_finishes_the_same_attempt_once
```

The parallel-writer module also carries its full pre-reduction test set again
(25 tests, including cancellation/resume, blocked-sibling reuse, integration
identity recovery and the combined-candidate lifecycle).

## Coverage map

| Module | Behavior asserted | Gate |
|---|---|---|
| `scripts/tests/test_v121_parallel_writers.py` (25 tests) | parallel writer preparation, exact integration, cancellation/resume, blocked or escalated lanes, integration identity, combined-candidate review/acceptance | deterministic |
| `scripts/tests/test_parallel_test_runner.py` (34 tests) | discovery/selection, module boundaries, exact-once coverage, two-worker bounds, CPU/nice clamping, affinity probes, memory fallback, skip scoping, descendant containment, interrupt classification, fingerprinting and aggregation | deterministic |
| `scripts/tests/test_structured_output_schemas.py` (21 tests) | every report/decision schema field, generated-schema agreement, fail-closed validation and legacy-shape refusal | deterministic |
| `test_v121_combined_lifecycle.CombinedLifecycleTests` | one disposable lifecycle across all five v1.2.1 corrections: worktrees, patches, supervisor checks, canonical checkout, fresh review, evidence reuse | required `restored` job |
| `test_v124_controlling_chat.ControllingChatLifecycleTests` | plan → implement → local check → review → one correction → fresh review → acceptance; scripted reattachment needs no user continuation message | required `restored` job |
| `test_interactive_recovery.InteractiveWorkflowTests` quiet cases | a quiet Implementer finishes the same attempt once; the coordinator leaves a quiet attempt running instead of redispatching | required `restored` job |
| other `scripts/tests_archive/` modules | historical release-era, audit-probe and superseded version-specific records | manual `archive` job |

Several other reduced files were consolidated rather than deleted: assertions were
merged into fewer methods with the v1.3 contract. `test_release_version.py`,
`test_decision_contract_regressions.py`, `test_chat_reporting.py`,
`test_batch1_corrections.py` and the `test_v31_*` modules keep their behavioral
checks under merged names; the archive is never the only copy of a load-bearing
behavior named above. The v1.3 authority/custody/verification/transport
additions live in `test_v13_ws1_authority.py` through
`test_v13_ws5_mcp_release.py`. Modules whose original tests encode a superseded
command surface stay manual and are listed by the archive run.

The rest of the archive is not silently dropped: every module is runnable with
the command below and remains available for provenance. They stay out of the
required gate because they duplicate current contract coverage or use
superseded command surfaces; the map above names the load-bearing exceptions
that are required.

## Archived suites

`scripts/tests_archive/` holds historical release-era, audit-probe and
version-specific tests kept for provenance. Run them explicitly when
investigating history:

```bash
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive \
  python3 -m unittest discover -s scripts/tests_archive -v
```

When an archived behavior is still load-bearing, keep one focused regression in
`scripts/tests/` rather than restoring the whole module. Current v1.3 contract
coverage lives in `test_v13_ws1_authority.py` through
`test_v13_ws5_mcp_release.py`.
