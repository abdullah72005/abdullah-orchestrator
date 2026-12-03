#!/usr/bin/env python3
"""Check the v1.3.2 operator-recorded Windows Codex Desktop trace.

Run the unchanged v1.3.1 supervisor verifier for supervisor facts; this verifier
extends the desktop gate with visible per-stage announcements/outcomes,
verification check progress, bounded replay identity, Reviewer-reset recovery,
and negative launch/acceptance checks.  Without a trace it reports
NOT_ASSESSED rather than inferring Desktop acceptance.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[2]
BASE = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.1"
STAGES = ("plan", "implement", "verify", "review", "accept")


def _checks(trace, summary, run_ids):
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    if not isinstance(trace, dict):
        check("trace is a JSON object", False)
        return checks
    host = str(trace.get("host") or "")
    check("trace records an actual Desktop host",
          bool(host) and "cli" not in host.lower(), host)
    check("trace records the tool path", bool(trace.get("mcp_tool_path")),
          str(trace.get("mcp_tool_path"))[:120])
    check("trace scenario matches the fixture",
          trace.get("scenario") == summary.get("scenario"),
          "%r vs %r" % (trace.get("scenario"), summary.get("scenario")))
    check("trace run matches a supervisor run",
          trace.get("run_id") in run_ids, str(trace.get("run_id")))
    check("trace records the exact source revision",
          bool(trace.get("source_revision")), str(trace.get("source_revision")))
    result = trace.get("result") if isinstance(trace.get("result"), dict) else {}
    accepted = (result.get("accepted") is True
                and result.get("next_action") == "none"
                and result.get("final_allowed") is True)
    check("trace records the accepted final result", accepted,
          json.dumps(result))
    # A UI claim of acceptance cannot contradict the recorded supervisor state.
    check("trace acceptance matches the supervisor verdict",
          accepted and trace.get("supervisor_state") == "accepted",
          "%r vs %r" % (accepted, trace.get("supervisor_state")))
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

    recovery = trace.get("recovery") if isinstance(
        trace.get("recovery"), dict) else {}
    recovery_mode = recovery.get("mode") == "early_exit_reattach"
    turns = trace.get("turns") if isinstance(trace.get("turns"), list) else []
    check("trace records turn boundaries", bool(turns), str(len(turns)))
    if recovery_mode:
        check("recovery trace records the early exit",
              any(turn.get("ended_before_completion") is True
                  for turn in turns) or recovery.get("early_exit") is True,
              "early exit not recorded")
        check("recovery trace reattaches without a replacement",
              recovery.get("reattached") is True
              and trace.get("replacement_launches") == 0)
    else:
        check("trace never exited an original turn early",
              bool(turns) and not any(
                  turn.get("ended_before_completion") is True
                  for turn in turns))
    check("trace records one final answer in the last turn",
          bool(turns)
          and sum(1 for turn in turns if turn.get("final_answer") is True) == 1
          and turns[-1].get("final_answer") is True, str(len(turns)))

    scenario = summary.get("scenario")
    waits = trace.get("ordered_waits") if isinstance(
        trace.get("ordered_waits"), list) else []
    if scenario == "A":
        blocking = trace.get(
            "blocking_foreground_owned_through_completion") is True
        if blocking:
            check("A blocking proof has no substitute waits", not waits,
                  str(len(waits)))
        else:
            check("A records at least two consecutive pending yields",
                  len(waits) >= 3 and all(wait.get("pending") is True
                                          for wait in waits[:-1]),
                  str(len(waits)))
            check("A yields stay inside the original turn",
                  bool(waits) and all(wait.get("turn") == 1 for wait in waits))
            check("A yields belong to the foreground invocation",
                  bool(waits) and all(wait.get("invocation") == "foreground"
                                      for wait in waits))
            check("A never changes attempt",
                  len({wait.get("attempt_id") for wait in waits
                       if wait.get("attempt_id")}) <= 1)
            check("A records the original call result after the yields",
                  bool(waits) and waits[-1].get("pending") is False)
    elif scenario == "B":
        attempt = summary.get("attempt_id")
        pending = [wait for wait in waits if wait.get("pending") is True
                   and (attempt is None or wait.get("attempt_id") == attempt)]
        check("B records at least two pending waits on the exact attempt",
              len(pending) >= 2, str(len(pending)))
        check("B waits stay in one reattached turn",
              bool(waits) and all(wait.get("turn") == 1 for wait in waits))
        check("B waits belong to the reattached invocation",
              bool(waits) and all(wait.get("invocation") == "reattach"
                                  for wait in waits))
        check("B records the exact-attempt terminal result",
              bool(waits) and waits[-1].get("pending") is False
              and (attempt is None or waits[-1].get("attempt_id") == attempt))
    elif scenario == "C":
        check("C records a Reviewer connection reset",
              recovery.get("reviewer_reset") is True)
        check("C reconciles the proven-stopped attempt",
              recovery.get("reconciled") is True)
        check("C resumes through ordinary MCP (no fabricated approval)",
              recovery.get("ordinary_mcp_resume") is True
              and recovery.get("fabricated_approval") is False)
        check("C preserves the eligible verification",
              recovery.get("verification_preserved") is True)
        check("C retries only the Reviewer once",
              recovery.get("reviewer_retries") == 1)
        check("C records zero replacement launches",
              trace.get("replacement_launches") == 0)

    calls = trace.get("calls") if isinstance(trace.get("calls"), list) else []
    by_stage = {}
    for call in calls:
        if isinstance(call, dict) and call.get("stage"):
            by_stage.setdefault(call["stage"], []).append(call)
    required = tuple(summary.get("required_stages") or STAGES)
    for stage in required:
        items = by_stage.get(stage, [])
        check(f"{stage}: exactly one controlling call", len(items) == 1,
              str(len(items)))
        if not items:
            continue
        call = items[0]
        announcement = call.get("announcement")
        check(f"{stage}: visible dispatch announcement",
              isinstance(announcement, dict)
              and bool(str(announcement.get("actor") or "").strip())
              and bool(str(announcement.get("task") or "").strip()),
              json.dumps(announcement)[:160])
        outcome = call.get("outcome")
        check(f"{stage}: visible outcome with duration and next action",
              isinstance(outcome, dict)
              and outcome.get("elapsed_seconds") is not None
              and bool(str(outcome.get("result") or "").strip())
              and bool(str(outcome.get("next_action") or "").strip()),
              json.dumps(outcome)[:160])
        if stage == "verify":
            progress = call.get("check_progress") or {}
            check("verify: reports completed/total supervisor checks",
                  isinstance(progress, dict)
                  and (progress.get("total") or 0) >= 1
                  and progress.get("completed") is not None,
                  json.dumps(progress))
            check("verify: never claims a model is active for a check",
                  call.get("model_active") is False)

    replay = trace.get("progress_replay") if isinstance(
        trace.get("progress_replay"), dict) else {}
    if trace.get("live_progress_visible") is not True:
        check("bounded replay is identified when live progress is unavailable",
              replay.get("shown") is True and replay.get("identified") is True,
              json.dumps(replay))
    if replay:
        check("replay is bounded and identity-stable",
              replay.get("bounded") is True
              and replay.get("identity_stable") is True, json.dumps(replay))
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
    if not options.desktop_trace:
        print(json.dumps({
            "root": str(root), "scenario": summary.get("scenario"),
            "desktop_acceptance": "NOT_ASSESSED", "checks": [], "failed": 0,
            "note": "Supply --desktop-trace from the actual Desktop run.",
        }, indent=2))
        return 0
    run_ids = [path.name for path in (root / "state").glob("*") if path.is_dir()]
    trace = json.loads(Path(options.desktop_trace).expanduser().read_text())
    checks = _checks(trace, summary, run_ids)
    failed = [item for item in checks if not item["ok"]]
    print(json.dumps({
        "root": str(root), "scenario": summary.get("scenario"),
        "desktop_acceptance": "PASS" if not failed else "FAIL",
        "checks": checks, "failed": len(failed),
        "note": ("A synthetic trace proves only the verifier. Real Desktop "
                 "acceptance requires the operator trace and build evidence."),
    }, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
