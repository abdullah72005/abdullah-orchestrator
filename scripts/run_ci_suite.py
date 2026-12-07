#!/usr/bin/env python3
"""Run the exact required jobs from ``.github/workflows/tests.yml`` locally.

CI has three required jobs and one manual archive job:

* ``deterministic`` — discovery of ``scripts/tests`` plus one representative
  hermetic re-check under exported ``ABDULLAH_*`` overrides.
* ``restored`` — the archived correction/reconnect/evidence-reuse/quiet-worker
  ids that the v1.3 test reduction removed from discovery, plus one
  representative hermetic re-check.
* ``fallback-authority`` — the core ``test_v125_fallback_authority`` cases, plus
  one representative hermetic re-check under the exported overrides.

This companion command is the local equivalent of that gate.  It deliberately
runs the same modules, class/method ids and ``PYTHONPATH`` as the workflow
instead of relying on default discovery alone.  The manual ``archive`` job is
not required and is not run here; use
``python3 -m unittest discover -s scripts/tests_archive`` for provenance.

Usage::

    python3 scripts/run_ci_suite.py
    python3 scripts/run_ci_suite.py --parallel-jobs 3
    python3 scripts/run_ci_suite.py --job restored --verbose
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RESTORED_TESTS = (
    "test_v121_combined_lifecycle.CombinedLifecycleTests",
    "test_v121_evidence_reuse.EvidenceReuseTests.test_single_batch_accept_reuses_verified_source_once",
    "test_v121_evidence_reuse.EvidenceReuseTests.test_source_change_after_verify_is_never_silently_accepted",
    "test_v121_evidence_reuse.EvidenceReuseTests.test_tampered_record_bytes_blocks_acceptance",
    "test_v121_evidence_reuse.EvidenceReuseTests.test_removed_log_blocks_before_a_fresh_execution",
    "test_v121_evidence_reuse.EvidenceReuseTests.test_repeat_log_change_during_final_decision_cannot_complete",
    "test_v124_controlling_chat.ControllingChatLifecycleTests.test_scripted_client_follows_the_continuation_through_a_held_correction",
    "test_interactive_recovery.InteractiveWorkflowTests.test_coordinator_skill_keeps_a_quiet_attempt_running",
    "test_interactive_recovery.InteractiveWorkflowTests.test_live_quiet_implementer_finishes_the_same_attempt_once",
    "test_interactive_recovery.InteractiveWorkflowTests.test_interrupt_during_implementation_preserves_changes_and_blocks_duplicate",
    "test_interactive_recovery.InteractiveWorkflowTests.test_recap_after_interruption_reports_partial_work_and_next_action",
    "test_interactive_recovery.InteractiveWorkflowTests.test_repeated_interrupt_and_resume_never_duplicates_a_dispatch",
    "test_interactive_recovery.InteractiveWorkflowTests.test_new_session_recovers_run_state_and_next_action",
)
RESTORED_HERMETIC_TESTS = (
    "test_v121_combined_lifecycle.CombinedLifecycleTests",
)
FALLBACK_TESTS = (
    "test_v125_fallback_authority.FallbackAuthorityTests.test_return_to_the_same_fallback_bytes_keeps_old_authority_retired",
    "test_v125_fallback_authority.FallbackAuthorityTests.test_approval_recorder_advances_the_continuation_to_the_fallback_grant",
    "test_v125_fallback_authority.FallbackAuthorityTests.test_same_material_primary_grant_cannot_satisfy_the_fallback_slot",
    "test_v125_fallback_authority.FallbackAuthorityTests.test_saved_worker_fallback_beats_stale_caller_material",
)
FALLBACK_HERMETIC_TESTS = (
    "test_v125_fallback_authority.FallbackAuthorityTests.test_saved_worker_fallback_beats_stale_caller_material",
)
ARCHIVE_PYTHONPATH = os.pathsep.join(
    ("scripts", "scripts/tests", "scripts/tests_archive"))
HERMETIC_MODULES = (
    "test_orchestrator",
    "test_batch1_corrections",
)
HERMETIC_OVERRIDES = (
    "ABDULLAH_STATE_DIR",
    "ABDULLAH_CHECKOUT_REGISTRY",
    "ABDULLAH_CONFIG",
)
_RUN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
_FAILED_RE = re.compile(r"^FAILED \(([^)]*)\)", re.MULTILINE)


def _hermetic_env(root):
    return {
        "ABDULLAH_STATE_DIR": str(root / "live-runs"),
        "ABDULLAH_CHECKOUT_REGISTRY": str(root / "live-checkouts"),
        "ABDULLAH_CONFIG": str(root / "live-config.json"),
    }


def _steps(job, temp_root):
    """The exact ordered commands for one required CI job."""
    python = sys.executable
    compile_step = ("compile supervisor", [python, "-m", "compileall", "-q",
                                            "scripts"], {})
    hermetic = _hermetic_env(temp_root / job)
    if job == "deterministic":
        return [
            compile_step,
            ("deterministic discovery",
             [python, "-m", "unittest", "discover", "-s", "scripts/tests", "-v"],
             {}),
            ("deterministic hermetic overrides",
             [python, "-m", "unittest", "-v",
              "test_batch1_corrections.Batch1Corrections."
              "test_read_only_paths_do_not_create_registry"],
             {**hermetic, "PYTHONPATH": os.pathsep.join(
                 ("scripts", "scripts/tests"))}),
        ]
    if job == "restored":
        env = {"PYTHONPATH": ARCHIVE_PYTHONPATH}
        return [
            compile_step,
            ("restored required suites",
             [python, "-m", "unittest", "-v", *RESTORED_TESTS], env),
            ("restored hermetic overrides",
             [python, "-m", "unittest", "-v", *RESTORED_HERMETIC_TESTS],
             {**env, **hermetic}),
        ]
    if job == "fallback-authority":
        env = {"PYTHONPATH": ARCHIVE_PYTHONPATH}
        return [
            compile_step,
            ("fallback authority suite",
             [python, "-m", "unittest", "-v", *FALLBACK_TESTS], env),
            ("fallback authority hermetic overrides",
             [python, "-m", "unittest", "-v", *FALLBACK_HERMETIC_TESTS],
             {**env, **hermetic}),
        ]
    raise ValueError(f"unknown CI job: {job}")


def _parse_counts(output):
    tests = sum(int(value) for value in _RUN_RE.findall(output))
    failures = errors = skips = None
    match = _FAILED_RE.search(output)
    if match:
        detail = match.group(1)
        failures = int(re.search(r"failures=(\d+)", detail).group(1)) \
            if re.search(r"failures=(\d+)", detail) else 0
        errors = int(re.search(r"errors=(\d+)", detail).group(1)) \
            if re.search(r"errors=(\d+)", detail) else 0
        skips = 0
    elif re.search(r"^OK(?: \(.*\))?$", output, re.MULTILINE):
        failures = errors = 0
    match = re.search(r"skipped=(\d+)", output)
    if match:
        skips = int(match.group(1))
    return tests, failures, errors, skips


def _run_job(job, temp_root, output_dir, verbose):
    log_path = output_dir / (job + ".log")
    steps = []
    ok = True
    with log_path.open("w", encoding="utf-8") as log:
        for label, command, extra in _steps(job, temp_root):
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            env.update(extra)
            started = time.monotonic()
            log.write("\n$ " + " ".join(command) + "\n")
            log.flush()
            proc = subprocess.run(command, cwd=str(ROOT), env=env,
                                  stdout=log, stderr=subprocess.STDOUT,
                                  check=False)
            elapsed = round(time.monotonic() - started, 2)
            steps.append({"label": label, "returncode": proc.returncode,
                          "elapsed_seconds": elapsed})
            if verbose:
                print(f"[{job}] {label}: exit {proc.returncode} in {elapsed}s",
                      flush=True)
            if proc.returncode != 0:
                ok = False
                break
    output = log_path.read_text(encoding="utf-8", errors="replace")
    tests, failures, errors, skips = _parse_counts(output)
    return {"job": job, "ok": ok, "log": str(log_path), "steps": steps,
            "tests": tests, "failures": failures, "errors": errors,
            "skips": skips}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--job", action="append", default=[],
                        choices=["deterministic", "restored",
                                 "fallback-authority"],
                        help="run only this required job (repeatable)")
    parser.add_argument("--parallel-jobs", type=int, default=1,
                        help="run this many required jobs concurrently "
                             "(1 is the serial local gate)")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--json", default=None)
    args = parser.parse_args(argv)
    jobs = args.job or ["deterministic", "restored", "fallback-authority"]
    output_dir = (Path(args.output_dir) if args.output_dir else Path(
        tempfile.mkdtemp(prefix="abdullah-ci-suite-"))).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    temp_root = output_dir / "state"
    temp_root.mkdir(parents=True, exist_ok=True)
    print("Abdullah Orchestrator CI-equivalent gate")
    print(f"root: {ROOT}")
    print(f"python: {sys.executable}")
    print(f"jobs: {', '.join(jobs)}")
    print(f"logs: {output_dir}")
    started = time.monotonic()
    workers = max(1, min(int(args.parallel_jobs), len(jobs)))
    if workers == 1:
        results = [_run_job(job, temp_root, output_dir, args.verbose)
                   for job in jobs]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_run_job, job, temp_root, output_dir,
                                   args.verbose) for job in jobs]
            results = [future.result() for future in futures]
    elapsed = round(time.monotonic() - started, 2)
    print(f"\n{'job':<20} {'tests':>6} {'fail':>6} {'errors':>8} {'skips':>7}  result")
    total_tests = total_failures = total_errors = 0
    for result in results:
        total_tests += result["tests"] or 0
        total_failures += result["failures"] or 0
        total_errors += result["errors"] or 0
        print(f"{result['job']:<20} {result['tests']!s:>6} "
              f"{result['failures']!s:>6} {result['errors']!s:>8} "
              f"{result['skips']!s:>7}  "
              f"{'ok' if result['ok'] else 'FAILED'}")
        if result["failures"] is None or result["errors"] is None:
            print(f"  counts unavailable; see {result['log']}")
    report = {"ok": all(result["ok"] for result in results),
              "elapsed_seconds": elapsed, "jobs": results,
              "totals": {"tests": total_tests, "failures": total_failures,
                         "errors": total_errors}}
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, indent=2) + "\n")
    print(f"\nrequired jobs: {'PASS' if report['ok'] else 'FAIL'} in {elapsed}s")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
