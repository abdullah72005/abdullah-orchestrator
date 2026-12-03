#!/usr/bin/env python3
"""Check a desktop coordinator trial.

Two independent verdicts are printed:

* ``supervisor_verification`` — facts the supervisor owns (one Implementer
  launch, one start/end per stage, accepted final state).
* ``desktop_acceptance`` — the operator-recorded Desktop trace. It stays
  ``NOT_ASSESSED`` until ``--desktop-trace`` is supplied; supervisor success is
  not Desktop acceptance.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[2]

STAGES = ("plan", "implement", "verify", "review", "accept")


def _journal(folder):
    events = []
    path = folder / "journal.jsonl"
    if not path.exists():
        return events
    for line in path.read_text(errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            events.append(record)
    return events


def _desktop_checks(trace, summary, run_ids):
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    if not isinstance(trace, dict):
        check("trace is a JSON object", False)
        return checks
    host = str(trace.get("host") or "")
    check("trace records an actual Desktop host",
          bool(host) and "cli" not in host.lower(), host)
    check("trace records the tool path",
          bool(trace.get("mcp_tool_path")), str(trace.get("mcp_tool_path"))[:120])
    check("trace scenario matches the fixture",
          trace.get("scenario") == summary.get("scenario"),
          "%r vs %r" % (trace.get("scenario"), summary.get("scenario")))
    check("trace run matches a supervisor run",
          trace.get("run_id") in run_ids, str(trace.get("run_id")))
    expected_source = summary.get("source_revision")
    check("trace records the exact source revision",
          bool(trace.get("source_revision"))
          and (not expected_source
               or trace["source_revision"] == expected_source),
          "%r vs %r" % (trace.get("source_revision"), expected_source))
    result = trace.get("result") if isinstance(trace.get("result"), dict) else {}
    check("trace records the accepted result",
          result.get("accepted") is True
          and result.get("next_action") == "none"
          and result.get("final_allowed") is True, json.dumps(result))
    check("trace records no premature final answer",
          trace.get("premature_final_answer") is False,
          str(trace.get("premature_final_answer")))
    check("trace records exactly one Implementer launch",
          trace.get("implementer_launches") == 1,
          str(trace.get("implementer_launches")))
    check("trace records zero replacement launches",
          trace.get("replacement_launches") == 0,
          str(trace.get("replacement_launches")))
    check("trace records no extra user continuation",
          trace.get("user_messages") == 0, str(trace.get("user_messages")))
    turns = trace.get("turns") if isinstance(trace.get("turns"), list) else []
    check("trace records turn boundaries", bool(turns), str(len(turns)))
    check("trace never exited an original turn early",
          bool(turns)
          and not any(turn.get("ended_before_completion") is True
                      for turn in turns))
    check("trace records one final answer in the last turn",
          bool(turns)
          and sum(1 for turn in turns if turn.get("final_answer") is True) == 1
          and turns[-1].get("final_answer") is True, str(len(turns)))

    waits = trace.get("ordered_waits") if isinstance(
        trace.get("ordered_waits"), list) else []
    blocking = trace.get("blocking_foreground_owned_through_completion") is True
    scenario = summary.get("scenario")
    if scenario == "A":
        if blocking:
            check("A blocking proof has no substitute waits", not waits,
                  str(len(waits)))
        else:
            check("A records at least two consecutive pending yields",
                  len(waits) >= 3 and all(
                      wait.get("pending") is True for wait in waits[:-1]),
                  str(len(waits)))
            check("A yields stay inside the original turn",
                  bool(waits) and all(wait.get("turn") == 1 for wait in waits),
                  ", ".join(str(wait.get("turn")) for wait in waits))
            check("A yields belong to the original foreground invocation",
                  bool(waits) and all(
                      wait.get("invocation") == "foreground" for wait in waits),
                  ", ".join(str(wait.get("invocation")) for wait in waits))
            attempts = {wait.get("attempt_id") for wait in waits
                        if wait.get("attempt_id")}
            check("A yields never change attempt",
                  len(attempts) <= 1, str(sorted(attempts)))
            check("A records the original call result after the yields",
                  bool(waits) and waits[-1].get("pending") is False
                  and waits[-1].get("next_action")
                  not in (None, "orchestrator_wait"),
                  json.dumps(waits[-1]) if waits else "none")
    else:
        attempt = summary.get("attempt_id")
        pending = [wait for wait in waits
                   if wait.get("pending") is True
                   and (attempt is None or wait.get("attempt_id") == attempt)]
        check("B records at least two pending waits on the exact attempt",
              len(pending) >= 2, str(len(pending)))
        check("B waits stay in the same reattached turn",
              bool(waits) and all(wait.get("turn") == 1 for wait in waits),
              ", ".join(str(wait.get("turn")) for wait in waits))
        check("B waits belong to the reattached invocation",
              bool(waits) and all(
                  wait.get("invocation") == "reattach" for wait in waits),
              ", ".join(str(wait.get("invocation")) for wait in waits))
        check("B waits never target another attempt",
              bool(waits) and all(attempt is None
                                  or wait.get("attempt_id") == attempt
                                  for wait in waits),
              str(len(waits)))
        check("B records the exact-attempt terminal result after pending",
              bool(waits) and waits[-1].get("pending") is False
              and (attempt is None
                   or waits[-1].get("attempt_id") == attempt)
              and waits[-1].get("next_action")
              not in (None, "orchestrator_wait"),
              json.dumps(waits[-1]) if waits else "none")
        check("B records no final answer while pending",
              trace.get("premature_final_answer") is False)
    return checks


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--desktop-trace",
                        help="Operator-recorded Desktop turn/result trace")
    parser.add_argument("--transcript",
                        help="Optional raw chat transcript (supplementary)")
    options = parser.parse_args()
    root = Path(options.root).expanduser().resolve()
    summary = {}
    if (root / "summary.json").exists():
        summary = json.loads((root / "summary.json").read_text())

    os.environ.update({
        "ABDULLAH_STATE_DIR": str(root / "state"),
        "ABDULLAH_CONFIG": str(root / "config.json"),
        "ABDULLAH_CHECKOUT_REGISTRY": str(root / "checkouts.json"),
    })
    sys.path.insert(0, str(CHECKOUT / "scripts"))
    import orchestrator as orc  # noqa: E402

    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    run_dirs = sorted(path for path in (root / "state").glob("*") if path.is_dir())
    run_ids = [path.name for path in run_dirs]
    check("one or more completed runs exist", bool(run_dirs), ", ".join(run_ids))
    for folder in run_dirs:
        run_id = folder.name
        snapshot = orc.status_run(run_id)
        state = json.loads((folder / "state.json").read_text())
        events = _journal(folder)
        starts = [event for event in events if event.get("event") == "stage_start"]
        ends = [event for event in events if event.get("event") == "stage_end"]
        launches = [event for event in events
                    if event.get("event") == "stage_activity"
                    and event.get("activity") == "worker_launched"]
        jobs = [path for path in (folder / "jobs").glob("implementer-*")
                if path.is_dir()]
        implement_starts = [event for event in starts
                            if event.get("stage") == "implement"]
        implement_ends = [event for event in ends
                          if event.get("stage") == "implement"]
        implementer_launches = [event for event in launches
                                if event.get("role") == "implementer"]

        check("%s: status complete" % run_id,
              snapshot.get("status") == "complete", snapshot.get("status"))
        check("%s: next_action none" % run_id,
              snapshot.get("next_action") == "none",
              snapshot.get("next_action"))
        check("%s: final answer allowed" % run_id,
              snapshot.get("final_allowed") is True,
              str(snapshot.get("final_allowed")))
        verdict = state.get("final_verdict") or {}
        check("%s: accepted verdict" % run_id,
              verdict.get("verdict") == "approved", verdict.get("verdict"))
        check("%s: exactly one Implementer job" % run_id,
              len(jobs) == 1, ", ".join(path.name for path in jobs))
        check("%s: exactly one Implementer start" % run_id,
              len(implement_starts) == 1, str(len(implement_starts)))
        check("%s: exactly one Implementer end" % run_id,
              len(implement_ends) == 1, str(len(implement_ends)))
        check("%s: exactly one Implementer launch" % run_id,
              len(implementer_launches) == 1,
              str(len(implementer_launches)))
        if starts:
            check("%s: starts at the plan stage" % run_id,
                  starts[0].get("stage") == "plan", str(starts[0].get("stage")))
            check("%s: ends at acceptance" % run_id,
                  ends and ends[-1].get("stage") == "accept",
                  str(ends[-1].get("stage")) if ends else "none")
        for stage in STAGES:
            stage_starts = [event for event in starts
                            if event.get("stage") == stage]
            stage_ends = [event for event in ends
                          if event.get("stage") == stage]
            check("%s: %s ran" % (run_id, stage), bool(stage_starts),
                  str(len(stage_starts)))
            # Integration re-runs verify/review/accept, so only require a
            # matched start/end pair per attempt, not one per stage overall.
            check("%s: every %s start has an end" % (run_id, stage),
                  len(stage_starts) == len(stage_ends),
                  "%d starts / %d ends" % (len(stage_starts), len(stage_ends)))
            check("%s: matched %s attempt identities" % (run_id, stage),
                  sorted(event.get("attempt") for event in stage_starts)
                  == sorted(event.get("attempt") for event in stage_ends))
        if summary.get("scenario") == "B" and summary.get("attempt_id"):
            attempt = summary["attempt_id"]
            check("%s: reattached attempt finished" % run_id,
                  any(event.get("attempt") == attempt for event in implement_ends),
                  attempt)
        if implement_starts and implement_ends:
            check("%s: Implementer start/end attempt match" % run_id,
                  implement_starts[0].get("attempt")
                  == implement_ends[0].get("attempt"))

    if options.transcript:
        text = Path(options.transcript).expanduser().read_text(errors="replace")
        waits = re.findall(r"orchestrator_wait", text)
        pending = re.findall(r'pending\\?"\s*:\s*true', text)
        if summary.get("scenario") == "B":
            check("transcript mentions orchestrator_wait", len(waits) >= 1,
                  str(len(waits)))
            check("transcript mentions a pending wait", len(pending) >= 1,
                  str(len(pending)))

    supervisor_failed = [item for item in checks if not item["ok"]]
    desktop_checks = []
    desktop_result = "NOT_ASSESSED"
    if options.desktop_trace:
        trace = json.loads(Path(options.desktop_trace).expanduser().read_text())
        desktop_checks = _desktop_checks(trace, summary, run_ids)
        desktop_result = ("PASS" if all(item["ok"] for item in desktop_checks)
                          else "FAIL")
    desktop_failed = [item for item in desktop_checks if not item["ok"]]

    print(json.dumps({
        "root": str(root),
        "scenario": summary.get("scenario"),
        "run_ids": run_ids,
        "source_revision": summary.get("source_revision"),
        "supervisor_verification": ("PASS" if not supervisor_failed else "FAIL"),
        "desktop_acceptance": desktop_result,
        "checks": checks,
        "desktop_checks": desktop_checks,
        "failed": {"supervisor": len(supervisor_failed),
                   "desktop": len(desktop_failed)},
        "note": ("Supervisor success is not Desktop acceptance. Supply "
                 "--desktop-trace from the operator run to assess the UI gate."
                 if desktop_result == "NOT_ASSESSED" else ""),
    }, indent=2))
    return 0 if not supervisor_failed and not desktop_failed else 1


if __name__ == "__main__":
    sys.exit(main())
