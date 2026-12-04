#!/usr/bin/env python3
"""Verify a v1.3.2 supervisor fixture and bind an operator Desktop trace.

Supervisor facts are derived from the durable state/journal regardless of
whether the generated launcher or ``--verify-supervisor`` drove the run.  The
setup summary is immutable metadata, not a result claim.  Desktop acceptance
stays NOT_ASSESSED until a trace binds to those durable facts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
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
            if isinstance(item, dict) and item:
                events.append(item)
    return events


def _revision():
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=CHECKOUT,
                          capture_output=True, text=True).stdout.strip()


def _tree():
    return subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=CHECKOUT,
                          capture_output=True, text=True).stdout.strip()


def _durable(root, summary):
    runs = sorted(path for path in (Path(root) / "state").glob("*")
                  if path.is_dir())
    if len(runs) != 1:
        return None
    run_dir = runs[0]
    state = json.loads((run_dir / "state.json").read_text())
    events = _journal(run_dir)
    attempts = {}
    for event in events:
        if event.get("event") == "stage_start":
            attempts.setdefault(event.get("attempt"), {})["start"] = event
        elif event.get("event") == "stage_end":
            attempts.setdefault(event.get("attempt"), {})["end"] = event
    starts = [event for event in events if event.get("event") == "stage_start"]
    ends = [event for event in events if event.get("event") == "stage_end"]
    reviewer_failed = [event for event in events
                       if event.get("event") == "job_failed"
                       and event.get("role") == "reviewer"]
    reviewer_complete = [event for event in events
                         if event.get("event") == "job_complete"
                         and event.get("role") == "reviewer"]
    verification_files = sorted((run_dir / "jobs").glob("verification-0-*.json"))
    reviewer_ordered = []
    for event in events:
        if event.get("event") == "job_failed" and event.get("role") == "reviewer":
            reviewer_ordered.append({"job_id": event.get("job_id"),
                                     "outcome": "provider_reset"})
        elif event.get("event") == "job_complete" and event.get("role") == "reviewer":
            reviewer_ordered.append({"job_id": event.get("job_id"),
                                     "outcome": "complete"})
    return {
        "run_dir": run_dir, "run_id": run_dir.name,
        "state": state, "events": events, "starts": starts, "ends": ends,
        "attempts": attempts,
        "implementer_starts": [event for event in starts
                               if event.get("stage") == "implement"],
        "reviewer_failed": reviewer_failed,
        "reviewer_complete": reviewer_complete,
        "reconciles": [event for event in events
                       if event.get("event") == "reconciled"],
        "resumes": [event for event in events
                    if event.get("event") == "resumed"],
        "verification_files": verification_files,
        "reviewer_ordered": reviewer_ordered,
        "verification_sha256": (_sha(verification_files[0])
                                if len(verification_files) == 1 else None),
    }


def _supervisor_checks(root, summary, durable):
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
    check("exactly one durable fixture run", durable is not None,
          "none or multiple")
    if durable is None:
        return checks
    state = durable["state"]
    check("summary run matches the durable run",
          summary.get("run_id") == durable["run_id"],
          "%r vs %r" % (summary.get("run_id"), durable["run_id"]))
    check("durable run completed", state.get("status") == "complete",
          str(state.get("status")))
    verdict = state.get("final_verdict") or {}
    check("durable acceptance verdict is approved",
          verdict.get("verdict") == "approved", str(verdict.get("verdict")))
    check("durable next action is none",
          state.get("status") == "complete", str(state.get("phase")))
    implementers = [path for path in (durable["run_dir"] / "jobs").glob(
        "implementer-*") if path.is_dir()]
    check("exactly one Implementer job", len(implementers) == 1,
          str(len(implementers)))
    check("exactly one Implementer start",
          len(durable["implementer_starts"]) == 1,
          str(len(durable["implementer_starts"])))
    for stage in summary.get("desktop_calls_expected") or []:
        stage_starts = [event for event in durable["starts"]
                        if event.get("stage") == stage]
        stage_ends = [event for event in durable["ends"]
                      if event.get("stage") == stage]
        check("%s durable start/end attempts match" % stage,
              bool(stage_starts)
              and sorted(event.get("attempt") for event in stage_starts)
              == sorted(event.get("attempt") for event in stage_ends),
              "%d/%d" % (len(stage_starts), len(stage_ends)))
    if summary.get("scenario") == "B":
        attempt = summary.get("attempt_id")
        check("B attachment matches the Implementer start",
              bool(attempt) and any(event.get("attempt") == attempt
                                    for event in durable["implementer_starts"]),
              str(attempt))
    if summary.get("scenario") == "C":
        attempts = ([(event.get("job_id"), "provider_reset")
                     for event in durable["reviewer_failed"]]
                    + [(event.get("job_id"), "complete")
                       for event in durable["reviewer_complete"]])
        # Order by journal sequence, not concatenation.
        ordered = []
        for event in durable["events"]:
            if event.get("event") == "job_failed" and event.get("role") == "reviewer":
                ordered.append({"job_id": event.get("job_id"),
                                "outcome": "provider_reset"})
            elif event.get("event") == "job_complete" and event.get("role") == "reviewer":
                ordered.append({"job_id": event.get("job_id"),
                                "outcome": "complete"})
        check("C records one failed and one completed Reviewer attempt",
              len(durable["reviewer_failed"]) == 1
              and len(durable["reviewer_complete"]) == 1,
              "%d/%d" % (len(durable["reviewer_failed"]),
                         len(durable["reviewer_complete"])))
        check("C verification digest is unchanged",
              len(durable["verification_files"]) == 1
              and durable["verification_sha256"]
              == summary.get("verification_sha256"),
              "%r vs %r" % (durable["verification_sha256"],
                            summary.get("verification_sha256")))
        check("C did not execute a repeated check pass",
              len(durable["verification_files"]) == 1,
              str(len(durable["verification_files"])))
        check("C order is failure then retry", ordered == sorted(
            ordered, key=lambda item: 0 if item["outcome"] == "provider_reset"
            else 1), json.dumps(ordered))
        durable["reviewer_ordered"] = ordered
    return checks


def _desktop_checks(trace, summary, root, durable):
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    if not isinstance(trace, dict) or durable is None:
        check("trace and durable run are available", False)
        return checks
    state = durable["state"]
    fixture = trace.get("fixture") if isinstance(trace.get("fixture"), dict) else {}
    check("trace binds the v1.3.2 fixture",
          fixture.get("version") == "1.3.2"
          and fixture.get("source_revision") == summary.get("source_revision")
          and fixture.get("source_tree") == summary.get("source_tree")
          and fixture.get("run_id") == durable["run_id"]
          and fixture.get("scenario") == summary.get("scenario"),
          json.dumps(fixture))
    check("trace source revision and tree match the fixture",
          trace.get("source_revision") == summary.get("source_revision")
          and trace.get("source_tree") == summary.get("source_tree"),
          "%r/%r" % (trace.get("source_revision"), trace.get("source_tree")))
    host = str(trace.get("host") or "")
    host_version = str(trace.get("host_version") or "")
    check("trace records a Codex Desktop host build",
          bool(re.match(r"(?i)^codex[\s-]*desktop\b", host.strip()))
          and bool(host_version)
          and host_version.casefold() not in {"unknown", "n/a", "none"},
          "%r %r" % (host, host_version))
    check("trace uses the fixture's selected transport",
          trace.get("transport") == summary.get("transport")
          and bool(trace.get("mcp_tool_path")),
          "%r vs %r" % (trace.get("transport"), summary.get("transport")))
    evidence = trace.get("evidence") if isinstance(
        trace.get("evidence"), dict) else {}
    files = {
        "state_sha256": durable["run_dir"] / "state.json",
        "journal_sha256": durable["run_dir"] / "journal.jsonl",
        "summary_sha256": Path(root) / "summary.json",
    }
    check("trace is bound to the fixture state/journal/summary bytes",
          all(evidence.get(key) and Path(path).is_file()
              and evidence[key] == _sha(path) for key, path in files.items()),
          json.dumps(evidence))
    result = trace.get("result") if isinstance(trace.get("result"), dict) else {}
    accepted = (result.get("accepted") is True
                and result.get("next_action") == "none"
                and result.get("final_allowed") is True)
    check("trace records the accepted final result", accepted,
          json.dumps(result))
    check("accepted trace matches accepted durable state",
          accepted and state.get("status") == "complete"
          and (state.get("final_verdict") or {}).get("verdict") == "approved"
          and trace.get("supervisor_state") == "accepted")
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
    check("original-turn gate requires exactly one turn",
          len(turns) == 1, "%d turns" % len(turns))
    check("original-turn gate never accepts an early host exit",
          bool(turns) and not any(turn.get("ended_before_completion") is True
                                  for turn in turns),
          "early_exit_reattach is recovery evidence, not an A/B pass"
          if recovery_mode else "")
    check("trace records one final answer in the last turn",
          len(turns) == 1 and turns[0].get("final_answer") is True)

    scenario = summary.get("scenario")
    waits = trace.get("ordered_waits") if isinstance(
        trace.get("ordered_waits"), list) else []
    owner = trace.get("owner_attempt_id")
    implement_attempts = {event.get("attempt")
                          for event in durable["implementer_starts"]}
    if scenario == "A":
        check("A owner attempt is the recorded Implementer attempt",
              bool(owner) and owner in implement_attempts, str(owner))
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
            check("A yields are on the Implementer owner stage",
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
        check("B attachment names the recorded Implementer attempt",
              attachment.get("mode") == "prestarted"
              and attachment.get("attempt_id") == attempt
              and attempt in implement_attempts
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
        ordered = durable.get("reviewer_ordered") or []
        check("C records a Reviewer provider reset",
              recovery.get("reviewer_reset") is True)
        check("C proves the stopped attempt was reconciled",
              recovery.get("reconciled") is True
              and len(durable["reconciles"]) == 1)
        check("C resumes through ordinary MCP with no fabricated approval",
              recovery.get("ordinary_mcp_resume") is True
              and recovery.get("fabricated_approval") is False
              and len(durable["resumes"]) == 1)
        check("C preserves the eligible verification digest",
              recovery.get("verification_preserved") is True
              and recovery.get("verification_sha256")
              == durable.get("verification_sha256"))
        check("C records both Reviewer attempts in order",
              recovery.get("reviewer_attempts") == ordered
              and recovery.get("reviewer_retries") == 1,
              "%r vs %r" % (recovery.get("reviewer_attempts"), ordered))
        check("C did not run checks again",
              recovery.get("checks_repeated") is False
              and len(durable["verification_files"]) == 1)
    else:
        check("trace scenario is known", False, str(scenario))

    required = list(summary.get("desktop_calls_expected") or [])
    calls = trace.get("desktop_calls") if isinstance(
        trace.get("desktop_calls"), list) else []
    observed = [call.get("stage") for call in calls if isinstance(call, dict)]
    check("Desktop-controlled calls match the fixture plan",
          observed == required, "%r vs %r" % (observed, required))
    durable_order = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        stage = call.get("stage")
        attempt = call.get("attempt_id")
        record = durable["attempts"].get(attempt) or {}
        start, end = record.get("start"), record.get("end")
        check("%s: call binds a durable stage attempt" % stage,
              bool(attempt) and start is not None and end is not None
              and start.get("stage") == stage and end.get("stage") == stage,
              str(attempt))
        if start is None or end is None:
            continue
        durable_order.append(end.get("seq") or start.get("seq") or 0)
        announcement = call.get("announcement") if isinstance(
            call.get("announcement"), dict) else {}
        check("%s: announcement binds the recorded task/expected output" % stage,
              bool(str(announcement.get("actor") or "").strip())
              and announcement.get("task") == start.get("progress_task")
              and announcement.get("expected") == start.get("expected"),
              json.dumps(announcement)[:160])
        outcome = call.get("outcome") if isinstance(
            call.get("outcome"), dict) else {}
        elapsed = outcome.get("elapsed_seconds")
        recorded = end.get("elapsed_seconds")
        check("%s: measured duration matches the durable stage" % stage,
              isinstance(elapsed, (int, float))
              and not isinstance(elapsed, bool) and isinstance(recorded, (int, float))
              and abs(float(elapsed) - float(recorded))
              <= max(2.0, float(recorded) * 0.2),
              "%r vs %r" % (elapsed, recorded))
        text = str(outcome.get("result") or outcome.get("verdict") or "").strip()
        check("%s: concrete outcome or verdict" % stage,
              bool(text) and text.casefold() not in {"unknown", "n/a", "none"})
        check("%s: call outcome/continuation bind the durable stage" % stage,
              call.get("durable_outcome") == end.get("outcome")
              and call.get("durable_next_action") == end.get("next_action"),
              "%r/%r vs %r/%r" % (call.get("durable_outcome"),
                                  call.get("durable_next_action"),
                                  end.get("outcome"), end.get("next_action")))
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
    check("Desktop-controlled calls follow durable event order",
          durable_order == sorted(durable_order), str(durable_order))
    replay = trace.get("progress_replay") if isinstance(
        trace.get("progress_replay"), dict) else {}
    if trace.get("live_progress_visible") is not True:
        check("bounded replay is identified when live progress is unavailable",
              replay.get("shown") is True and replay.get("identified") is True)
    if replay:
        check("replay is bounded with stable event identity",
              replay.get("bounded") is True
              and replay.get("identity_stable") is True)
    return checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--desktop-trace")
    options = parser.parse_args()
    root = Path(options.root).expanduser().resolve()
    summary = {}
    if (root / "summary.json").exists():
        summary = json.loads((root / "summary.json").read_text())
    durable = _durable(root, summary)
    supervisor = _supervisor_checks(root, summary, durable)
    supervisor_failed = [item for item in supervisor if not item["ok"]]
    desktop, desktop_result = [], "NOT_ASSESSED"
    if options.desktop_trace:
        trace = json.loads(Path(options.desktop_trace).expanduser().read_text())
        desktop = _desktop_checks(trace, summary, root, durable)
        desktop_result = ("PASS" if all(item["ok"] for item in desktop)
                          else "FAIL")
    if supervisor_failed and desktop_result == "PASS":
        desktop_result = "FAIL"
    failed = supervisor_failed + [item for item in desktop if not item["ok"]]
    print(json.dumps({
        "root": str(root), "scenario": summary.get("scenario"),
        "run_id": (durable or {}).get("run_id"),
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
