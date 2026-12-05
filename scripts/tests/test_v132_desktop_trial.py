"""Synthetic binding/negative cases for the v1.3.2 Desktop verifier."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
FIXTURE = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py"
SPEC = importlib.util.spec_from_file_location("desktop_check_trial_v132", FIXTURE)
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)

REV = "rev-1"
TREE = "tree-1"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class DesktopV132Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_id = "run-1"
        self.run = self.root / "state" / self.run_id
        (self.run / "jobs").mkdir(parents=True)
        self.events = []
        self.seq = 0

    def event(self, **fields):
        self.seq += 1
        self.events.append({"event_id": "ev-%d" % self.seq, "seq": self.seq,
                            **fields})

    def stage(self, stage, attempt, *, elapsed=1.5, next_action=None,
              expected=None, task=None):
        model = None if stage == "verify" else "m"
        effort = None if stage == "verify" else "high"
        self.event(event="stage_start", stage=stage, attempt=attempt,
                   progress_task=task or f"do {stage}",
                   expected=expected or "Expected output", role="worker",
                   agent_label="Worker", model=model, effort=effort)
        end_next = next_action or ("none" if stage == "accept"
                                   else "orchestrator_stage")
        self.event(event="stage_end", stage=stage, attempt=attempt,
                   outcome="complete", elapsed_seconds=elapsed,
                   next_action=end_next, verdict="approved",
                   reason_code="complete", seq=self.seq + 0.5)
        return {"attempt": attempt, "stage": stage, "elapsed": elapsed,
                "outcome": "complete", "next_action": end_next,
                "task": task or f"do {stage}",
                "expected": expected or "Expected output",
                "model": model, "effort": effort}

    def summary(self, scenario):
        expected = {
            "A": ["plan", "implement", "verify", "review", "accept"],
            "B": ["verify", "review", "accept"],
            "C": ["review", "review", "accept"],
            "D": []}[scenario]
        data = {
            "fixture_version": "1.3.2", "scenario": scenario,
            "root": str(self.root), "run_id": self.run_id,
            "source_revision": REV, "source_tree": TREE,
            "supervisor_state": "pending", "transport": "wsl2-mcp",
            "desktop_calls_expected": expected,
            "verification_sha256": None, "reviewer_attempts": [],
            "attempt_id": "att-implement" if scenario == "B" else None,
            "attachment": ({"mode": "prestarted",
                            "attempt_id": "att-implement",
                            "notice": "fixture started this attempt before the turn"}
                           if scenario == "B" else None),
        }
        (self.root / "summary.json").write_text(json.dumps(data))
        return data

    def build(self, scenario):
        # Each build is a fresh fixture; never carry journal events from a
        # previous scenario into this one's ordering checks.
        self.events = []
        self.seq = 0
        for stale in (self.run / "jobs").glob("verification-0-*.json"):
            stale.unlink()
        summary = self.summary(scenario)
        stages = []
        if scenario in {"A", "D"}:
            stages = [self.stage(name, "att-" + name) for name in
                      ("plan", "implement", "verify", "review", "accept")]
            owner = "att-implement"
        elif scenario == "B":
            self.stage("plan", "att-plan")
            self.stage("implement", "att-implement")
            stages = [self.stage(name, "att-" + name) for name in
                      ("verify", "review", "accept")]
            owner = "att-implement"
        else:
            self.stage("plan", "att-plan")
            self.stage("implement", "att-implement")
            self.stage("verify", "att-setup-verify")
            self.event(event="job_failed", role="reviewer", job_id="r1",
                       failure_class="transient", reason_code="provider_reset")
            first = self.stage("review", "att-review-1")
            self.event(event="reconciled", job="r1")
            self.event(event="resumed", job="r1")
            self.event(event="job_complete", role="reviewer", job_id="r2")
            second = self.stage("review", "att-review-2")
            accept = self.stage("accept", "att-accept")
            stages = [first, second, accept]
            verification = self.run / "jobs" / "verification-0-one.json"
            verification.write_text('{"commands": [{"returncode": 0}]}\n')
            summary["verification_sha256"] = _sha(verification)
            (self.root / "summary.json").write_text(json.dumps(summary))
            owner = None
        (self.run / "journal.jsonl").write_text("\n".join(
            json.dumps(item) for item in self.events) + "\n")
        state = {"id": self.run_id, "status": "complete",
                 "final_verdict": {"verdict": "approved"}}
        (self.run / "state.json").write_text(json.dumps(state))
        durable = CHECK._durable(self.root, summary)
        calls = []
        for item in stages:
            calls.append({
                "stage": item["stage"], "attempt_id": item["attempt"],
                "announcement": {"actor": "Worker", "task": item["task"],
                                 "expected": item["expected"],
                                 "model": item["model"],
                                 "effort": item["effort"],
                                 "observed_route": ("m · high" if item["model"] else None),
                                 "observed_route_source": "fixture observation"},
                "outcome": {"elapsed_seconds": item["elapsed"],
                            "result": item["stage"] + " complete",
                            "normalized_outcome": item["outcome"],
                            "next_action": item["next_action"]},
                "model_active": False if item["stage"] == "verify" else True,
                "check_progress": ({"completed": 1, "total": 1,
                                    "finished": True}
                                   if item["stage"] == "verify" else None),
            })
        if scenario == "D":
            calls = []
            summary.update({
                "automatic": True,
                "continuation": {"mode": "per_run_local_supervisor",
                                 "run_id": self.run_id, "state": "complete"}})
            (self.root / "summary.json").write_text(json.dumps(summary))
            (self.run / "continuation-owner.json").write_text(json.dumps({
                "mode": "per_run_local_supervisor", "run_id": self.run_id,
                "status": "complete"}))
        trace = {
            "fixture": {"version": "1.3.2", "source_revision": REV,
                        "source_tree": TREE, "run_id": self.run_id,
                        "scenario": scenario},
            "source_revision": REV, "source_tree": TREE,
            "host": "codex-desktop 1.2", "host_version": "1.2.3",
            "transport": "wsl2-mcp",
            "mcp_tool_path": "wsl.exe -d Ubuntu -- /tmp/root/launch-mcp.sh",
            "supervisor_state": "accepted",
            "evidence": {
                "state_sha256": _sha(self.run / "state.json"),
                "journal_sha256": _sha(self.run / "journal.jsonl"),
                "summary_sha256": _sha(self.root / "summary.json")},
            "turns": [{"index": 1, "ended_before_completion": False,
                       "final_answer": True, "notes": ""}],
            "ordered_waits": [],
            "blocking_foreground_owned_through_completion": None,
            "owner_attempt_id": owner,
            "attachment": summary.get("attachment"),
            "implementer_launches": 1, "replacement_launches": 0,
            "premature_final_answer": False, "user_messages": 0,
            "live_progress_visible": True,
            "desktop_calls": calls,
            "progress_replay": {"shown": False, "identified": False,
                                "bounded": True, "identity_stable": True},
            "recovery": {},
            "result": {"accepted": True, "next_action": "none",
                       "final_allowed": True},
        }
        if scenario == "A":
            trace["blocking_foreground_owned_through_completion"] = True
        if scenario == "D":
            trace["automatic"] = True
            trace["turns"] = [
                {"index": 1, "ended_before_completion": True,
                 "final_answer": False, "notes": "original chat ended"},
                {"index": 2, "ended_before_completion": False,
                 "final_answer": True, "notes": "fresh attach"}]
            trace["attachment"] = {"mode": "fresh_attach",
                                   "run_id": self.run_id, "turn": 2}
            trace["continuation"] = {"mode": "per_run_local_supervisor",
                                     "state": "complete"}
            trace["owner_attempt_id"] = None
        if scenario == "B":
            trace["ordered_waits"] = [
                {"turn": 1, "invocation": "reattach",
                 "attempt_id": "att-implement", "pending": True,
                 "stage": "implement"},
                {"turn": 1, "invocation": "reattach",
                 "attempt_id": "att-implement", "pending": True,
                 "stage": "implement"},
                {"turn": 1, "invocation": "reattach",
                 "attempt_id": "att-implement", "pending": False,
                 "stage": "implement"}]
        if scenario == "C":
            trace["recovery"] = {
                "reviewer_reset": True, "reconciled": True,
                "ordinary_mcp_resume": True, "fabricated_approval": False,
                "verification_preserved": True,
                "verification_sha256": summary["verification_sha256"],
                "reviewer_attempts": [
                    {"job_id": "r1", "outcome": "provider_reset"},
                    {"job_id": "r2", "outcome": "complete"}],
                "reviewer_retries": 1, "checks_repeated": False,
                "reconcile_calls": 1, "resume_calls": 1}
        return trace, summary, durable

    def assert_pass(self, trace, summary, durable):
        failed = [item for item in CHECK._desktop_checks(
            trace, summary, str(self.root), durable) if not item["ok"]]
        self.assertEqual(failed, [], failed)

    def assert_fail(self, trace, summary, durable):
        self.assertTrue(any(not item["ok"] for item in CHECK._desktop_checks(
            trace, summary, str(self.root), durable)))

    def test_a_b_c_d_positive_traces(self):
        for scenario in ("A", "B", "C", "D"):
            with self.subTest(scenario=scenario):
                trace, summary, durable = self.build(scenario)
                self.assert_pass(trace, summary, durable)

    def test_display_actor_binds_role_not_exact_label(self):
        trace, summary, durable = self.build("A")
        call = trace["desktop_calls"][0]
        start = durable["attempts"][call["attempt_id"]]["start"]
        start.update(role="architect", agent_label="Architect — Sol m · High")
        call["announcement"]["actor"] = "Architect — Codex / m · High"
        self.assert_pass(trace, summary, durable)
        call["announcement"]["actor"] = "Architect"
        self.assert_pass(trace, summary, durable)
        for actor in ("", "Reviewer", "Architect / Reviewer", "Codex / m · High"):
            call["announcement"]["actor"] = actor
            self.assert_fail(trace, summary, durable)

    def test_actor_and_visible_route_cannot_contradict_dispatch(self):
        trace, summary, durable = self.build("A")
        call = trace["desktop_calls"][0]
        start = durable["attempts"][call["attempt_id"]]["start"]
        start.update(role="architect", agent_label="Architect — Sol m · High")
        for actor in ("Codex / m — waiting for Architect",
                      "Architect — Codex / wrong-model · Low",
                      "Architect — Codex / wrong-model · High",
                      "Architect — Codex / m · Low"):
            with self.subTest(actor=actor):
                call["announcement"]["actor"] = actor
                self.assert_fail(trace, summary, durable)

    def test_observed_route_is_required_and_display_aliases_match(self):
        trace, summary, durable = self.build("A")
        call = trace["desktop_calls"][0]
        start = durable["attempts"][call["attempt_id"]]["start"]
        start.update(role="architect", model="gpt-6.2-sol", effort="high")
        announcement = call["announcement"]
        announcement.update(actor="Architect", model="gpt-6.2-sol", effort="high",
                            observed_route="Codex / GPT 6.2 Sol · High",
                            observed_route_source="announcement body")
        self.assert_pass(trace, summary, durable)
        announcement.update(actor="Architect — Codex / GPT 6.2 Sol · High",
                            observed_route=None)
        self.assert_pass(trace, summary, durable)
        announcement.update(actor="Architect — Sol gpt-6.2-sol",
                            observed_route="Sol gpt-6.2-sol · High",
                            observed_route_source="announcement body")
        self.assert_pass(trace, summary, durable)
        announcement['actor'] = 'Architect — Sol wrong-model'
        self.assert_fail(trace, summary, durable)
        announcement.update(actor='Architect — Sol gpt-6.2-sol',
                            observed_route='Sol gpt-6.2-sol · Low')
        self.assert_fail(trace, summary, durable)
        announcement.update(actor="Architect", observed_route=None)
        self.assert_fail(trace, summary, durable)
        announcement.update(observed_route="Codex / GPT 6.2 Sol · High",
                            observed_route_source="")
        self.assert_fail(trace, summary, durable)
        announcement.update(observed_route_source="announcement body",
                            actor="Architect — Codex / GPT 6.2 Sol · Low")
        self.assert_fail(trace, summary, durable)

    def test_architect_probe_a_is_rejected(self):
        trace, summary, durable = self.build("A")
        trace["turns"][0]["ended_before_completion"] = True
        trace["recovery"] = {"mode": "early_exit_reattach", "early_exit": True,
                             "reattached": True}
        trace["turns"].append({"index": 2, "ended_before_completion": False,
                               "final_answer": False})
        trace["source_revision"] = "different"
        trace["owner_attempt_id"] = "arbitrary"
        trace["host"] = "not-codex-desktop"
        trace["transport"] = "other"
        trace["desktop_calls"][2]["outcome"]["elapsed_seconds"] = "unknown"
        trace["desktop_calls"][3]["outcome"]["next_action"] = "garbage"
        trace["desktop_calls"][3]["durable_next_action"] = "garbage"
        self.assert_fail(trace, summary, durable)

    def test_architect_probe_b_cross_attempt_wait_is_rejected(self):
        trace, summary, durable = self.build("B")
        trace["ordered_waits"][1]["attempt_id"] = "att-other"
        self.assert_fail(trace, summary, durable)

    def test_single_observed_field_mutations_fail(self):
        for mutate in (
                lambda call: call["announcement"].__setitem__("actor", "Wrong"),
                lambda call: call["outcome"].__setitem__(
                    "normalized_outcome", "garbage"),
                lambda call: call["outcome"].__setitem__("next_action", "garbage")):
            with self.subTest(mutation=mutate):
                trace, summary, durable = self.build("A")
                mutate(trace["desktop_calls"][2])
                self.assert_fail(trace, summary, durable)

    def test_c_recovery_order_and_job_binding_fail(self):
        trace, summary, durable = self.build("C")
        reconciled = next(index for index, event in enumerate(self.events)
                          if event.get("event") == "reconciled")
        resumed = next(index for index, event in enumerate(self.events)
                       if event.get("event") == "resumed")
        self.events[reconciled], self.events[resumed] = (
            self.events[resumed], self.events[reconciled])
        (self.run / "journal.jsonl").write_text("\n".join(
            json.dumps(item) for item in self.events) + "\n")
        trace["evidence"]["journal_sha256"] = _sha(self.run / "journal.jsonl")
        self.assert_fail(trace, summary, CHECK._durable(self.root, summary))

        trace, summary, durable = self.build("C")
        for event in self.events:
            if event.get("event") == "reconciled":
                event["job"] = "unrelated-job"
        (self.run / "journal.jsonl").write_text("\n".join(
            json.dumps(item) for item in self.events) + "\n")
        trace["evidence"]["journal_sha256"] = _sha(self.run / "journal.jsonl")
        self.assert_fail(trace, summary, CHECK._durable(self.root, summary))

    def test_d_requires_chat_independence_and_one_owner(self):
        trace, summary, durable = self.build("D")
        trace["turns"] = [{"index": 1, "ended_before_completion": False,
                           "final_answer": True}]
        self.assert_fail(trace, summary, durable)
        trace, summary, durable = self.build("D")
        trace["replacement_launches"] = 1
        self.assert_fail(trace, summary, durable)
        trace, summary, durable = self.build("D")
        trace["attachment"] = {"mode": "fresh_attach", "run_id": "other"}
        self.assert_fail(trace, summary, durable)

    def test_empty_or_unrelated_journal_is_rejected(self):
        trace, summary, durable = self.build("A")
        (self.run / "journal.jsonl").write_text("{}\n")
        trace["evidence"]["journal_sha256"] = _sha(self.run / "journal.jsonl")
        durable = CHECK._durable(self.root, summary)
        self.assert_fail(trace, summary, durable)

    def test_missing_fixture_identity_and_build_fails(self):
        trace, summary, durable = self.build("A")
        trace["fixture"] = {}
        trace["host_version"] = "unknown"
        self.assert_fail(trace, summary, durable)

    def test_acceptance_against_nonaccepted_durable_state_fails(self):
        trace, summary, durable = self.build("A")
        (self.run / "state.json").write_text(json.dumps({
            "id": self.run_id, "status": "paused",
            "final_verdict": {"verdict": "changes_required"}}))
        trace["evidence"]["state_sha256"] = _sha(self.run / "state.json")
        durable["state"] = json.loads((self.run / "state.json").read_text())
        self.assert_fail(trace, summary, durable)

    def test_missing_expected_output_or_duration_fails(self):
        trace, summary, durable = self.build("A")
        trace["desktop_calls"][1]["announcement"]["expected"] = ""
        trace["desktop_calls"][3]["outcome"]["elapsed_seconds"] = None
        self.assert_fail(trace, summary, durable)

    def test_missing_or_misordered_c_recovery_fails(self):
        trace, summary, durable = self.build("C")
        trace["recovery"]["reviewer_attempts"] = list(
            reversed(trace["recovery"]["reviewer_attempts"]))
        self.assert_fail(trace, summary, durable)
        trace, summary, durable = self.build("C")
        trace["recovery"]["ordinary_mcp_resume"] = False
        trace["recovery"]["fabricated_approval"] = True
        self.assert_fail(trace, summary, durable)

    def test_missing_trace_binding_hashes_fails(self):
        trace, summary, durable = self.build("A")
        trace["evidence"]["journal_sha256"] = "0" * 64
        self.assert_fail(trace, summary, durable)


class LauncherPathTests(unittest.TestCase):
    """Drive the generated stdio MCP launcher, then bind a trace to durability."""

    def _mcp(self, proc, request_id, name, arguments):
        import json as _json
        request = {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                   "params": {"name": name, "arguments": arguments}}
        proc.stdin.write(_json.dumps(request) + "\n")
        proc.stdin.flush()
        response = _json.loads(proc.stdout.readline())
        return _json.loads(response["result"]["content"][0]["text"])

    def _start(self, root):
        import os
        import subprocess
        launcher = root / "launch-mcp.sh"
        proc = subprocess.Popen(
            [str(launcher)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
            env={**dict(os.environ), "OPENAI_API_KEY": ""})

        def cleanup():
            proc.kill()
            proc.wait(timeout=10)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
        self.addCleanup(cleanup)
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"}}) + "\n")
        proc.stdin.flush()
        proc.stdout.readline()
        return proc

    def _trace_from_durable(self, root, summary, scenario):
        durable = CHECK._durable(root, summary)
        used = set()
        calls = []
        for stage in summary["desktop_calls_expected"]:
            start = next(event for event in durable["starts"]
                         if event.get("stage") == stage
                         and event.get("attempt") not in used)
            used.add(start.get("attempt"))
            end = durable["attempts"][start.get("attempt")]["end"]
            calls.append({
                "stage": stage, "attempt_id": start.get("attempt"),
                "announcement": {
                    "actor": start.get("agent_label") or start.get("role")
                             or "Supervisor",
                    "task": start.get("progress_task"),
                    "expected": start.get("expected"),
                    "model": start.get("model"),
                    "effort": start.get("effort"),
                    "observed_route": (f"{start['model']} · {start['effort']}"
                                       if start.get("model") else None),
                    "observed_route_source": "fixture observation"},
                "outcome": {"elapsed_seconds": end.get("elapsed_seconds"),
                            "result": end.get("outcome"),
                            "normalized_outcome": end.get("outcome"),
                            "next_action": end.get("next_action")},
                "model_active": False if stage == "verify" else True,
                "check_progress": ({"completed": 1, "total": 1}
                                   if stage == "verify" else None)})
        trace = {
            "fixture": {"version": "1.3.2", "source_revision": summary["source_revision"],
                        "source_tree": summary["source_tree"],
                        "run_id": summary["run_id"], "scenario": scenario},
            "source_revision": summary["source_revision"],
            "source_tree": summary["source_tree"],
            "host": "codex-desktop 1.2", "host_version": "1.2.3",
            "transport": summary["transport"],
            "mcp_tool_path": str(root / "launch-mcp.sh"),
            "supervisor_state": "accepted",
            "evidence": {
                "state_sha256": _sha(durable["run_dir"] / "state.json"),
                "journal_sha256": _sha(durable["run_dir"] / "journal.jsonl"),
                "summary_sha256": _sha(root / "summary.json")},
            "turns": [{"index": 1, "ended_before_completion": False,
                       "final_answer": True}],
            "ordered_waits": [],
            "blocking_foreground_owned_through_completion": True,
            "owner_attempt_id": next(
                (event.get("attempt") for event in durable["implementer_starts"]),
                None),
            "attachment": summary.get("attachment"),
            "implementer_launches": 1, "replacement_launches": 0,
            "premature_final_answer": False, "user_messages": 0,
            "live_progress_visible": True, "desktop_calls": calls,
            "progress_replay": {"shown": False, "identified": False,
                                "bounded": True, "identity_stable": True},
            "recovery": {},
            "result": {"accepted": True, "next_action": "none",
                       "final_allowed": True},
        }
        if scenario == "C":
            trace["recovery"] = {
                "reviewer_reset": True, "reconciled": True,
                "ordinary_mcp_resume": True, "fabricated_approval": False,
                "verification_preserved": True,
                "verification_sha256": durable["verification_sha256"],
                "reviewer_attempts": durable["reviewer_ordered"],
                "reviewer_retries": 1, "checks_repeated": False,
                "reconcile_calls": 1, "resume_calls": 1}
        return trace

    def _run_check(self, root, trace):
        import subprocess
        import sys
        trace_path = root / "desktop-trace.json"
        trace_path.write_text(json.dumps(trace))
        result = subprocess.run(
            [sys.executable, str(CHECKOUT / "docs/release-evidence/"
             "coordinator-desktop-v1.3.2/check_trial.py"),
             "--root", str(root), "--desktop-trace", str(trace_path)],
            capture_output=True, text=True, timeout=120)
        return result, json.loads(result.stdout)

    def test_scenario_a_through_normal_launcher_and_positive_trace(self):
        import subprocess
        import sys
        script = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "a"
            prep = subprocess.run([sys.executable, str(script), "--root", str(root),
                                   "--scenario", "A"],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(prep.returncode, 0, prep.stderr[-1000:])
            summary = json.loads((root / "summary.json").read_text())
            self.assertEqual(summary["supervisor_state"], "pending")
            proc = self._start(root)
            request = 1
            self._mcp(proc, request, "orchestrator_stage",
                      {"run_id": summary["run_id"]})
            (root / "release").touch()
            request += 1
            for _ in range(8):
                status = self._mcp(proc, request, "orchestrator_status",
                                   {"run_id": summary["run_id"]})
                request += 1
                if status.get("next_action") == "none":
                    break
                self.assertEqual(status.get("next_action"),
                                 "orchestrator_stage", status)
                self._mcp(proc, request, "orchestrator_stage",
                          {"run_id": summary["run_id"]})
                request += 1
            durable = CHECK._durable(root, summary)
            self.assertEqual(durable["state"]["status"], "complete")
            self.assertEqual(json.loads((root / "summary.json").read_text()),
                             summary)
            trace = self._trace_from_durable(root, summary, "A")
            result, payload = self._run_check(root, trace)
            self.assertEqual(result.returncode, 0, payload)
            self.assertEqual(payload["supervisor_verification"], "PASS")
            self.assertEqual(payload["desktop_acceptance"], "PASS")

    def test_scenario_b_through_normal_launcher_and_positive_trace(self):
        import subprocess
        import sys
        import time
        script = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "b"
            prep = subprocess.run([sys.executable, str(script), "--root", str(root),
                                   "--scenario", "B"],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(prep.returncode, 0, prep.stderr[-1000:])
            summary = json.loads((root / "summary.json").read_text())
            attempt = summary["attempt_id"]
            proc = self._start(root)
            waits = []
            for request in (1, 2):
                waited = self._mcp(proc, request, "orchestrator_wait",
                                   {"run_id": summary["run_id"],
                                    "attempt_id": attempt,
                                    "timeout_seconds": 0.2})
                self.assertTrue(waited["pending"], waited)
                waits.append({"turn": 1, "invocation": "reattach",
                              "attempt_id": attempt, "pending": True,
                              "stage": "implement"})
            (root / "release").touch()
            deadline = time.monotonic() + 60
            while True:
                waited = self._mcp(proc, 3, "orchestrator_wait",
                                   {"run_id": summary["run_id"],
                                    "attempt_id": attempt,
                                    "timeout_seconds": 1})
                if not waited["pending"]:
                    break
                self.assertLess(time.monotonic(), deadline, "B worker stayed live")
            waits.append({"turn": 1, "invocation": "reattach",
                          "attempt_id": attempt, "pending": False,
                          "stage": "implement"})
            request = 4
            for _ in range(6):
                status = self._mcp(proc, request, "orchestrator_status",
                                   {"run_id": summary["run_id"]})
                request += 1
                if status.get("next_action") == "none":
                    break
                self.assertEqual(status.get("next_action"),
                                 "orchestrator_stage", status)
                self._mcp(proc, request, "orchestrator_stage",
                          {"run_id": summary["run_id"]})
                request += 1
            durable = CHECK._durable(root, summary)
            self.assertEqual(durable["state"]["status"], "complete")
            trace = self._trace_from_durable(root, summary, "B")
            trace["blocking_foreground_owned_through_completion"] = None
            trace["ordered_waits"] = waits
            result, payload = self._run_check(root, trace)
            self.assertEqual(result.returncode, 0, payload)
            self.assertEqual(payload["desktop_acceptance"], "PASS")

    def test_scenario_c_through_normal_launcher_and_positive_trace(self):
        import subprocess
        import sys
        script = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "c"
            prep = subprocess.run([sys.executable, str(script), "--root", str(root),
                                   "--scenario", "C"],
                                  capture_output=True, text=True, timeout=180)
            self.assertEqual(prep.returncode, 0, prep.stderr[-1000:])
            summary = json.loads((root / "summary.json").read_text())
            self.assertEqual(summary["reviewer_attempts"], [])
            proc = self._start(root)
            first = self._mcp(proc, 1, "orchestrator_stage",
                              {"run_id": summary["run_id"]})
            self.assertFalse(first.get("ok", False), first)
            self._mcp(proc, 2, "orchestrator_reconcile",
                      {"run_id": summary["run_id"]})
            self._mcp(proc, 3, "orchestrator_resume",
                      {"run_id": summary["run_id"]})
            self._mcp(proc, 4, "orchestrator_stage",
                      {"run_id": summary["run_id"]})
            request = 5
            for _ in range(5):
                status = self._mcp(proc, request, "orchestrator_status",
                                   {"run_id": summary["run_id"]})
                request += 1
                if status.get("next_action") == "none":
                    break
                self.assertEqual(status.get("next_action"),
                                 "orchestrator_stage", status)
                self._mcp(proc, request, "orchestrator_stage",
                          {"run_id": summary["run_id"]})
                request += 1
            durable = CHECK._durable(root, summary)
            self.assertEqual(durable["state"]["status"], "complete")
            trace = self._trace_from_durable(root, summary, "C")
            result, payload = self._run_check(root, trace)
            self.assertEqual(result.returncode, 0, payload)
            self.assertEqual(payload["desktop_acceptance"], "PASS")


class FixtureExecutionTests(unittest.TestCase):
    """The full fixture is executable without credentials or a Desktop host."""

    def test_supervisor_only_a_b_c_fixtures_and_verifier(self):
        import os
        import subprocess
        import sys
        script = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py"
        check = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py"
        with tempfile.TemporaryDirectory() as folder:
            for scenario in ("A", "B", "C", "D"):
                root = Path(folder) / f"fixture-{scenario}"
                run = subprocess.run(
                    [sys.executable, str(script), "--root", str(root),
                     "--scenario", scenario, "--verify-supervisor"],
                    capture_output=True, text=True, timeout=180,
                    env={**dict(os.environ), "OPENAI_API_KEY": "",
                         "ANTHROPIC_API_KEY": ""})
                self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                summary = json.loads((root / "summary.json").read_text())
                self.assertEqual(summary["scenario"], scenario)
                verdict = subprocess.run(
                    [sys.executable, str(check), "--root", str(root)],
                    capture_output=True, text=True, timeout=120)
                self.assertEqual(verdict.returncode, 0, verdict.stdout[-2000:])
                payload = json.loads(verdict.stdout)
                self.assertEqual(payload["supervisor_verification"], "PASS")
                self.assertEqual(payload["desktop_acceptance"], "NOT_ASSESSED")


if __name__ == "__main__":
    unittest.main()
