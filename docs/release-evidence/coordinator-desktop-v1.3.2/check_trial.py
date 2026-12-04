#!/usr/bin/env python3
"""Verify a v1.3.2 supervisor fixture and its operator-recorded Desktop trace.

Supervisor facts come from the durable fixture; Desktop acceptance stays
NOT_ASSESSED until a trace binds to those facts.  Self-reported booleans or
template defaults alone never satisfy the gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[2]


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _journal(folder):
    events = []
    path = Path(folder) / "journal.jsonl"
    if path.exists():
        for line in path.read_text(errors="replace").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                events.append(item)
    return events


def _revision():
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=CHECKOUT,
                          capture_output=True, text=True).stdout.strip()


def _tree():
    return subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=CHECKOUT,
                          capture_output=True, text=True).stdout.strip()


def _supervisor_checks(root, summary):
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    check("summary records fixture version 1.3.2",
          summary.get("fixture_version") == "1.3.2",
          str(summary.get("fixture_version")))
    check("fixture source revision matches this checkout",
          summary.get("source_revision") == _revision(),
          "%r vs %r" % (summary.get("source_revision"), _revision()))
    check("fixture source tree matches this checkout",
          summary.get("source_tree") == _tree(),
          "%r vs %r" % (summary.get("source_tree"), _tree()))
    runs = sorted(path for path in (root / "state").glob("*") if path.is_dir())
    check("exactly one fixture run", len(runs) == 1, str(len(runs)))
    if not runs:
        return checks
    run_id = runs[0].name
    check("summary run matches the durable run",
          summary.get("run_id") == run_id, str(summary.get("run_id")))
    state = json.loads((runs[0] / "state.json").read_text())
    events = _journal(runs[0])
    check("durable run completed", state.get("status") == "complete",
          str(state.get("status")))
    verdict = state.get("final_verdict") or {}
    check("durable acceptance verdict is approved",
          verdict.get("verdict") == "approved", str(verdict.get("verdict")))
    check("summary supervisor state matches durable acceptance",
          summary.get("supervisor_state") == "accepted",
          str(summary.get("supervisor_state")))
    implementers = [path for path in (runs[0] / "jobs").glob("implementer-*")
                    if path.is_dir()]
    check("exactly one Implementer job", len(implementers) == 1,
          str(len(implementers)))
    implement_starts = [event for event in events
                        if event.get("event") == "stage_start"
                        and event.get("stage") == "implement"]
    check("exactly one Implementer start", len(implement_starts) == 1,
          str(len(implement_starts)))
    starts = [event for event in events if event.get("event") == "stage_start"]
    ends = [event for event in events if event.get("event") == "stage_end"]
    for stage in summary.get("desktop_calls_expected") or []:
        stage_starts = [event for event in starts if event.get("stage") == stage]
        stage_ends = [event for event in ends if event.get("stage") == stage]
        check("%s start/end attempts match" % stage,
              bool(stage_starts)
              and sorted(event.get("attempt") for event in stage_starts)
              == sorted(event.get("attempt") for event in stage_ends),
              "%d/%d" % (len(stage_starts), len(stage_ends)))
    if summary.get("scenario") == "B":
        attempt = summary.get("attempt_id")
        check("B attachment matches the Implementer attempt",
              bool(attempt) and any(event.get("attempt") == attempt
                                    for event in implement_starts),
              str(attempt))
    if summary.get("scenario") == "C":
        reviewer_failures = [event for event in events
                             if event.get("event") == "job_failed"
                             and event.get("role") == "reviewer"]
        reviewer_completes = [event for event in events
                              if event.get("event") == "job_complete"
                              and event.get("role") == "reviewer"]
        check("C records the failing Reviewer attempt",
              len(reviewer_failures) == 1, str(len(reviewer_failures)))
        check("C records exactly one Reviewer retry",
              len(reviewer_completes) == 1, str(len(reviewer_completes)))
        attempts = summary.get("reviewer_attempts") or []
        check("C summary names both Reviewer attempts",
              len(attempts) == 2 and attempts[0].get("outcome")
              == "provider_reset" and attempts[1].get("outcome") == "complete",
              json.dumps(attempts))
        records = list((runs[0] / "jobs").glob("verification-0-*.json"))
        digest = _sha(records[0]) if len(records) == 1 else None
        check("C verification digest is unchanged",
              len(records) == 1 and digest == summary.get("verification_sha256"),
              "%r vs %r" % (digest, summary.get("verification_sha256")))
        check("C did not execute a repeated check pass",
              len(records) == 1, str(len(records)))
    return checks


def _desktop_checks(trace, summary, root):
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    if not isinstance(trace, dict):
        check("trace is a JSON object", False)
        return checks
    fixture = trace.get("fixture") if isinstance(trace.get("fixture"), dict) else {}
    check("trace binds the v1.3.2 fixture",
          fixture.get("version") == "1.3.2"
          and fixture.get("source_revision") == summary.get("source_revision")
          and fixture.get("source_tree") == summary.get("source_tree")
          and fixture.get("run_id") == summary.get("run_id")
          and fixture.get("scenario") == summary.get("scenario"),
          json.dumps(fixture))
    check("trace source revision and tree match the fixture",
          trace.get("source_revision") == summary.get("source_revision")
          and trace.get("source_tree") == summary.get("source_tree"),
          "%r/%r" % (trace.get("source_revision"), trace.get("source_tree")))
    host = str(trace.get("host") or "")
    host_version = str(trace.get("host_version") or "")
    check("trace records a Codex Desktop host build",
          "desktop" in host.casefold() and bool(host_version)
          and host_version.casefold() not in {"unknown", "n/a", "none"},
          "%r %r" % (host, host_version))
    check("trace records the MCP transport and tool path",
          "mcp" in str(trace.get("transport") or "").casefold()
          and bool(trace.get("mcp_tool_path")),
          "%r %r" % (trace.get("transport"), trace.get("mcp_tool_path")))
    run_dir = Path(root) / "state" / str(summary.get("run_id"))
    evidence = trace.get("evidence") if isinstance(
        trace.get("evidence"), dict) else {}
    files = {
        "state_sha256": run_dir / "state.json",
        "journal_sha256": run_dir / "journal.jsonl",
        "summary_sha256": Path(root) / "summary.json",
    }
    evidence_ok = all(evidence.get(key) and Path(path).is_file()
                      and evidence[key] == _sha(path)
                      for key, path in files.items())
    check("trace is bound to the fixture state/journal/summary bytes",
          evidence_ok, json.dumps(evidence))
    result = trace.get("result") if isinstance(trace.get("result"), dict) else {}
    accepted = (result.get("accepted") is True
                and result.get("next_action") == "none"
                and result.get("final_allowed") is True)
    check("trace records the accepted final result", accepted,
          json.dumps(result))
    state = (json.loads((run_dir / "state.json").read_text())
             if (run_dir / "state.json").exists() else {})
    check("accepted trace matches accepted durable state",
          accepted and state.get("status") == "complete"
          and (state.get("final_verdict") or {}).get("verdict") == "approved"
          and trace.get("supervisor_state") == "accepted",
          "%r %r" % (state.get("status"), trace.get("supervisor_state")))
    check("trace records no premature final answer",
          trace.get("premature_final_answer") is False)
    check("trace records exactly one Implementer launch",
          trace.get("implementer_launches") == 1)
    check("trace records zero replacement launches",
          trace.get("replacement_launches") == 0)
    check("trace records no extra user continuation",
          trace.get("user_messages") == 0)

    turns = trace.get("turns") if isinstance(trace.get("turns"), list) else []
    recovery_mode = (trace.get("recovery") or {}).get("mode") == "early_exit_reattach"
    check("original-turn gate never accepts an early host exit",
          bool(turns) and not any(turn.get("ended_before_completion") is True
                                  for turn in turns),
          "early_exit_reattach is recovery evidence, not an A/B pass"
          if recovery_mode else "")
    check("trace records one final answer in the last turn",
          bool(turns) and sum(1 for turn in turns
                              if turn.get("final_answer") is True) == 1
          and turns[-1].get("final_answer") is True)

    scenario = summary.get("scenario")
    waits = trace.get("ordered_waits") if isinstance(
        trace.get("ordered_waits"), list) else []
    if scenario == "A":
        owner = trace.get("owner_attempt_id")
        check("A records the Implementer owner attempt id", bool(owner),
              str(owner))
        blocking = trace.get("blocking_foreground_owned_through_completion") is True
        if blocking:
            check("A blocking proof has no substitute waits", not waits,
                  str(len(waits)))
        else:
            check("A records at least two pending yields",
                  len(waits) >= 3 and all(w.get("pending") is True
                                          for w in waits[:-1]),
                  str(len(waits)))
            check("A yields stay in the original turn",
                  bool(waits) and all(w.get("turn") == 1 for w in waits))
            check("A yields are foreground calls",
                  bool(waits) and all(w.get("invocation") == "foreground"
                                      for w in waits))
            check("A yields are on the same owner stage",
                  bool(waits) and all(w.get("stage") == "implement"
                                      for w in waits))
            check("A yields never change attempt",
                  bool(owner) and all(w.get("attempt_id") == owner
                                      for w in waits),
                  str(sorted({w.get("attempt_id") for w in waits})))
            check("A records the original call result after yields",
                  bool(waits) and waits[-1].get("pending") is False)
    elif scenario == "B":
        attempt = summary.get("attempt_id")
        attachment = trace.get("attachment") if isinstance(
            trace.get("attachment"), dict) else {}
        check("B records an honest prestarted-attachment notice",
              attachment.get("mode") == "prestarted"
              and attachment.get("attempt_id") == attempt
              and len(str(attachment.get("notice") or "").strip()) >= 20,
              json.dumps(attachment))
        pending = [w for w in waits if w.get("pending") is True]
        check("B records at least two pending waits on the exact attempt",
              len(pending) >= 2 and all(w.get("attempt_id") == attempt
                                        for w in pending),
              str(len(pending)))
        check("B never waits on another attempt",
              bool(waits) and all(w.get("attempt_id") == attempt
                                  for w in waits))
        check("B waits stay in one reattached turn",
              bool(waits) and all(w.get("turn") == 1 for w in waits))
        check("B waits use the reattached invocation",
              bool(waits) and all(w.get("invocation") == "reattach"
                                  for w in waits))
        check("B records the exact-attempt terminal result",
              bool(waits) and waits[-1].get("pending") is False
              and waits[-1].get("attempt_id") == attempt)
    elif scenario == "C":
        recovery = trace.get("recovery") if isinstance(
            trace.get("recovery"), dict) else {}
        check("C records a Reviewer provider reset",
              recovery.get("reviewer_reset") is True)
        check("C proves the stopped attempt was reconciled",
              recovery.get("reconciled") is True)
        check("C resumes through ordinary MCP with no fabricated approval",
              recovery.get("ordinary_mcp_resume") is True
              and recovery.get("fabricated_approval") is False)
        check("C preserves the eligible verification digest",
              recovery.get("verification_preserved") is True
              and recovery.get("verification_sha256")
              == summary.get("verification_sha256"))
        check("C records both Reviewer attempts and one retry",
              recovery.get("reviewer_attempts") == summary.get("reviewer_attempts")
              and recovery.get("reviewer_retries") == 1,
              json.dumps(recovery.get("reviewer_attempts")))
        check("C did not run checks again",
              recovery.get("checks_repeated") is False)
        check("C records reconcile and resume calls",
              recovery.get("reconcile_calls") == 1
              and recovery.get("resume_calls") == 1)
    else:
        check("trace scenario is known", False, str(scenario))

    required = list(summary.get("desktop_calls_expected") or [])
    calls = trace.get("desktop_calls") if isinstance(
        trace.get("desktop_calls"), list) else []
    observed = [call.get("stage") for call in calls if isinstance(call, dict)]
    check("Desktop-controlled calls match the fixture plan",
          observed == required, "%r vs %r" % (observed, required))
    for call in calls:
        if not isinstance(call, dict):
            continue
        stage = call.get("stage")
        announcement = call.get("announcement") if isinstance(
            call.get("announcement"), dict) else {}
        check("%s: visible announcement names actor, task and output" % stage,
              bool(str(announcement.get("actor") or "").strip())
              and bool(str(announcement.get("task") or "").strip())
              and bool(str(announcement.get("expected") or "").strip()),
              json.dumps(announcement)[:160])
        outcome = call.get("outcome") if isinstance(
            call.get("outcome"), dict) else {}
        elapsed = outcome.get("elapsed_seconds")
        check("%s: measured numeric outcome duration" % stage,
              isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool)
              and elapsed >= 0, str(elapsed))
        text = str(outcome.get("result") or outcome.get("verdict") or "").strip()
        check("%s: concrete outcome or verdict" % stage,
              bool(text) and text.casefold() not in {"unknown", "n/a", "none"},
              text)
        check("%s: concrete saved next action" % stage,
              outcome.get("next_action") not in (None, "", "unknown"),
              str(outcome.get("next_action")))
        if stage == "verify":
            progress = call.get("check_progress") if isinstance(
                call.get("check_progress"), dict) else {}
            completed, total = progress.get("completed"), progress.get("total")
            check("verify: completed/total supervisor checks",
                  isinstance(completed, int) and isinstance(total, int)
                  and total >= 1 and 0 <= completed <= total,
                  json.dumps(progress))
            check("verify: no model is active for a check",
                  call.get("model_active") is False)

    replay = trace.get("progress_replay") if isinstance(
        trace.get("progress_replay"), dict) else {}
    if trace.get("live_progress_visible") is not True:
        check("bounded replay is identified when live progress is unavailable",
              replay.get("shown") is True and replay.get("identified") is True,
              json.dumps(replay))
    if replay:
        check("replay is bounded with stable event identity",
              replay.get("bounded") is True
              and replay.get("identity_stable") is True)
    return checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--desktop-trace")
    parser.add_argument("--transcript")
    options = parser.parse_args()
    root = Path(options.root).expanduser().resolve()
    summary = {}
    if (root / "summary.json").exists():
        summary = json.loads((root / "summary.json").read_text())
    supervisor = _supervisor_checks(root, summary)
    supervisor_failed = [item for item in supervisor if not item["ok"]]
    desktop, desktop_result = [], "NOT_ASSESSED"
    if options.desktop_trace:
        trace = json.loads(Path(options.desktop_trace).expanduser().read_text())
        desktop = _desktop_checks(trace, summary, root)
        desktop_result = ("PASS" if all(item["ok"] for item in desktop)
                          else "FAIL")
    failed = supervisor_failed + [item for item in desktop if not item["ok"]]
    print(json.dumps({
        "root": str(root), "scenario": summary.get("scenario"),
        "run_id": summary.get("run_id"),
        "source_revision": summary.get("source_revision"),
        "supervisor_verification": ("PASS" if not supervisor_failed else "FAIL"),
        "desktop_acceptance": desktop_result,
        "checks": supervisor, "desktop_checks": desktop,
        "failed": len(failed),
        "note": ("Desktop acceptance requires a real operator trace; supervisor "
                 "or synthetic evidence cannot substitute."),
    }, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
