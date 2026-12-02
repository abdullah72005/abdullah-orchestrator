#!/usr/bin/env python3
"""Check supervisor-side evidence for a completed desktop coordinator trial.

This cannot see the Desktop chat transcript, so it verifies everything the
supervisor owns: one Implementer launch, one start/end per stage, the saved
final state and (for Scenario B) that the reattached attempt is the one that
finished. Pass ``--transcript`` to also count recorded orchestrator_wait
results.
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--transcript")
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
    check("one or more completed runs exist", bool(run_dirs),
          ", ".join(path.name for path in run_dirs))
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
        for stage in STAGES:
            count = len([event for event in starts
                         if event.get("stage") == stage])
            check("%s: one %s start" % (run_id, stage), count == 1, str(count))
            end_count = len([event for event in ends
                             if event.get("stage") == stage])
            check("%s: one %s end" % (run_id, stage), end_count == 1,
                  str(end_count))
        implementer_launches = [event for event in launches
                                if event.get("role") == "implementer"]
        check("%s: one Implementer launch" % run_id,
              len(implementer_launches) == 1,
              str(len(implementer_launches)))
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
            check("transcript records orchestrator_wait", len(waits) >= 1,
                  str(len(waits)))
            check("transcript records repeated pending waits", len(pending) >= 2,
                  str(len(pending)))

    failed = [item for item in checks if not item["ok"]]
    print(json.dumps({
        "root": str(root),
        "scenario": summary.get("scenario"),
        "run_ids": [path.name for path in run_dirs],
        "checks": checks,
        "result": "PASS" if not failed else "FAIL",
        "failed": len(failed),
    }, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
