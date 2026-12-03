#!/usr/bin/env python3
"""Disposable fake worker CLI for the desktop coordinator trial.

Never calls a model. The Implementer edits a toy file, emits structured
progress, then holds until the trial's release file appears. Codex (Architect)
returns a valid plan with an ordinary, allow-listed check.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time

args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
if "--version" in args:
    print("1.18.35")
    sys.exit(0)

history = pathlib.Path(os.environ["FAKE_HISTORY"])
if name == "codex":
    output = pathlib.Path(args[args.index("--output-last-message") + 1])
    kind = output.parent.name.split("-")[0]
    with history.open("a") as stream:
        stream.write("architect-" + kind + "\n")
    if kind == "plan":
        report = {
            "contract_version": 2,
            "status": "complete",
            "summary": "Add one focused line to the toy app",
            "invariants": ["Keep existing behavior"],
            "blocker": "",
            "batches": [{
                "title": "Toy change",
                "goal": "Append one comment line to app.py",
                "acceptance": ["app.py contains the new line"],
                "checks": [["true"]],
                "risk": "ordinary",
            }],
        }
    elif kind == "diagnose":
        report = {
            "contract_version": 2,
            "verdict": "changes_required",
            "reason": "reassessed amendment",
            "inspected": ["app.py"],
            "correction": "Apply the requested amendment",
            "dismissed_findings": [],
        }
    else:
        report = {
            "contract_version": 2,
            "verdict": "approved",
            "reason": "inspected the toy change",
            "inspected": ["app.py"],
            "correction": "",
            "dismissed_findings": [],
        }
    output.write_text(json.dumps(report))
    sys.exit(0)

role = args[args.index("--agent") + 1].replace("abdullah-", "")
with history.open("a") as stream:
    stream.write(role + "\n")

if role == "implementer":
    path = pathlib.Path("app.py")
    path.write_text(path.read_text() + "# implemented by the trial worker\n")
    print(json.dumps({
        "type": "reasoning",
        "sessionID": "ses-desktop-trial",
        "timestamp": int(time.time() * 1000),
        "part": {"type": "reasoning"},
    }), flush=True)
    release = pathlib.Path(os.environ["FAKE_RELEASE"])
    until = time.monotonic() + float(os.environ.get("FAKE_HOLD_SECONDS", "600"))
    while not release.exists():
        if time.monotonic() >= until:
            break
        time.sleep(0.05)

report = {
    "contract_version": 2,
    "status": "complete",
    "summary": role,
    "findings": [],
    "evidence": ["app.py:1"],
    "files": ["app.py"],
    "tests": ["focused"],
    "unknowns": [],
    "blocker": "",
}
print(json.dumps({
    "type": "text",
    "sessionID": "ses-desktop-trial",
    "part": {"text": json.dumps(report)},
}), flush=True)
print(json.dumps({
    "type": "step_finish",
    "sessionID": "ses-desktop-trial",
    "part": {"reason": "stop"},
}), flush=True)
