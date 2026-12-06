# Default test suite

`scripts/tests/` is the deterministic default suite. CI runs it on every push
and pull request with:

```bash
python3 -m unittest discover -s scripts/tests -v
```

The suite is hermetic: no live model, authentication or user state is touched.
Fixtures build temporary repositories and fake CLIs, so it can run on any
Linux/WSL host. One optional v1.3.5 regression additionally runs the installed
OpenCode binary's no-model `debug agents --standalone` probe in an isolated
temporary HOME; it skips when the binary or the 2.4.5 version is absent. For the focused files here, run them directly with:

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
but five behaviors have no complete replacement in `scripts/tests/`: the
correction/reconnect lifecycle, the quiet Implementer, interrupted and
recovered dispatch, supervisor evidence reuse (including derived-record
revalidation), and the paid-route fallback authority contract. The required CI
job `restored` runs the first four on every pull request and push:

```bash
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

The required `fallback-authority` job runs the archived v1.2.5 fallback module
on every pull request and push, including a second hermetic pass under exported
`ABDULLAH_*` overrides:

```bash
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive \
  python3 -m unittest -v test_v125_fallback_authority
```

`scripts/tests/test_b02_r01_fallback_authority.py` keeps the same contract in
default discovery with status-independent, unit-level assertions.

The parallel-writer module also carries its full pre-reduction test set again
(25 tests, including cancellation/resume, blocked-sibling reuse, integration
identity recovery and the combined-candidate lifecycle).

## Coverage map

| Module | Behavior asserted | Gate |
|---|---|---|
| `scripts/tests/test_v135_development_workflow.py` | ordinary command admission and malformed/hard-deny boundaries, Implementer `.env`/Docker capability, Docker `--rm` evidence adaptation, grouped executable/Docker preflight, verification-only batches, compatible OpenCode upgrades and empty-catalogue refresh, scoped `.env` staleness and serial fallback, and a local 2.4.5 no-model profile probe | deterministic |
| `scripts/tests/test_v121_parallel_writers.py` (25 tests) | parallel writer preparation, exact integration, cancellation/resume, blocked or escalated lanes, integration identity, combined-candidate review/acceptance | deterministic |
| `scripts/tests/test_parallel_test_runner.py` (34 tests) | discovery/selection, module boundaries, exact-once coverage, two-worker bounds, CPU/nice clamping, affinity probes, memory fallback, skip scoping, descendant containment, interrupt classification, fingerprinting and aggregation | deterministic |
| `scripts/tests/test_structured_output_schemas.py` (21 tests) | every report/decision schema field, generated-schema agreement, fail-closed validation and legacy-shape refusal | deterministic |
| `test_v121_combined_lifecycle.CombinedLifecycleTests` | one disposable lifecycle across all five v1.2.1 corrections: worktrees, patches, supervisor checks, canonical checkout, fresh review, evidence reuse | required `restored` job |
| `test_v121_evidence_reuse.EvidenceReuseTests` (14 tests) | `test_single_batch_accept_reuses_verified_source_once`, `test_source_change_after_verify_is_never_silently_accepted`, `test_tampered_command_log_forces_a_fresh_execution`, `test_repeat_requirement_forces_another_execution`, `test_tampered_record_bytes_rewinds_to_verification`, `test_correction_cycle_reuses_the_latest_verified_record`, `test_integration_reuses_per_batch_records`, `test_integration_extra_check_not_covered_executes_all_checks`, `test_log_change_during_strong_decision_cannot_complete`, `test_removed_log_is_detected_and_forces_one_fresh_execution`, `test_changed_formal_log_is_refused_before_reviewer_admission`, `test_repeat_log_change_during_final_decision_cannot_complete`, `test_derived_reuse_record_revalidates_its_original_records` (the original-record revalidation previously reachable only at archive line 313: a derived reuse record must reject a replacement source record by digest, not path), `test_multi_batch_repeat_requirement_executes_at_integration` | required `restored` job |
| `test_v124_controlling_chat.ControllingChatLifecycleTests` | plan → implement → local check → review → one correction → fresh review → acceptance; scripted reattachment needs no user continuation message | required `restored` job |
| `test_interactive_recovery.InteractiveWorkflowTests` quiet cases | `test_coordinator_skill_keeps_a_quiet_attempt_running`; `test_live_quiet_implementer_finishes_the_same_attempt_once` — a quiet Implementer finishes the same attempt once and is not redispatched | required `restored` job |
| `test_interactive_recovery.InteractiveWorkflowTests` interrupted/recovered dispatch | `test_interrupt_during_implementation_preserves_changes_and_blocks_duplicate` (partial work preserved, a second stage is blocked), `test_recap_after_interruption_reports_partial_work_and_next_action`, `test_repeated_interrupt_and_resume_never_duplicates_a_dispatch` (two interrupt/resume cycles keep exactly two implementer job identities), `test_new_session_recovers_run_state_and_next_action` | required `restored` job |
| `scripts/tests/test_b02_r01_fallback_authority.py` (7 tests) | `test_a_paused_run_still_selects_its_exact_saved_fallback`, `test_a_recorded_host_approval_is_selected_at_the_same_paused_boundary`, `test_an_earlier_fallback_binding_is_rejected_by_generation`, `test_a_recorded_approval_satisfies_the_old_prerequisite`, `test_the_next_prerequisite_is_the_exact_fallback_grant`, `test_an_unused_explorer_approval_adds_no_blocking_role`, `test_a_reviewer_approval_without_a_saved_slot_still_blocks` | deterministic |
| `test_v125_fallback_authority.FallbackAuthorityTests` (15 tests) | `test_return_to_the_same_fallback_bytes_keeps_old_authority_retired` (byte-identical A→B→A never revives old consent), `test_approval_recorder_advances_the_continuation_to_the_fallback_grant` (approval advances to the fallback grant, then one guarded Resume), `test_retired_fallback_grant_is_not_offered_again_after_a_refresh`, `test_go_fallback_advances_to_resume_without_a_paid_grant`, `test_stale_or_mismatched_approval_blocks_without_offering_the_grant`, `test_stale_host_consent_wins_resume_and_dispatch`, `test_saved_worker_fallback_beats_stale_caller_material` (approved fallback resumes the same slot), `test_same_material_primary_grant_cannot_satisfy_the_fallback_slot` (exact grant slot custody) | required `fallback-authority` job |
| `scripts/tests/test_b03_r01_cancel_lock.py` (8 tests) | attempt-scoped stop is published without the run lock while a real stage owner holds it, observed through stdio; EOF, admission-in-progress, later-attempt non-inheritance, contender and batch framing | deterministic |
| `scripts/tests/test_b04_r01_control_custody.py` (9 tests) | `control.json` stays the run-wide record; attempt receipts are attempt-keyed; contended run-wide writes survive attempt publish and cleanup; duplicate cancellation cannot claim a verified stop while the stage owns the lock | deterministic |
| `scripts/tests/test_b05_r01_attempt_stop_custody.py` (6 tests) | a delayed publish/finalizer/cleanup for attempt A leaves B's accepted stop intact; B never inherits A's receipt; legacy cleanup cannot remove a concurrent run-wide write | deterministic |
| `scripts/tests/test_b06_r01_attempt_stop_finalization.py` (5 tests) | a matching-owner `interrupt_run` finalizes after acquiring the lock, including through the background finalizer; an aged live receipt is never reclaimed by a late publisher; stale-owner and pending-custody branches unchanged | deterministic |
| `scripts/tests/test_b03_r01_docker_exec.py` (14 tests) | `compose exec` runs the admitted container id with the resolved Docker binary/context; the container command is recorded separately and never host-resolved; host-Docker or inner-argv/digest tampering refuses pre-spawn; labelled run, unsafe-recipe refusal and evidence reuse | deterministic |
| `scripts/tests/test_b03_r01_projection_content.py` (13 tests) | dereferenced content must belong to the Git selection; directory-anchored no-follow copy; one digest-verified current evidence packet; stale/cross-attempt/ambiguous packets excluded | deterministic |
| `scripts/tests/test_b04_r01_projection_ancestry.py` (5 tests) | an existing symlinked parent cannot canonicalize ignored content into the view; escaping parent excluded; source and eligible internal leaf links preserved; post-scan swap refused; read-only worker smoke | deterministic |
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
