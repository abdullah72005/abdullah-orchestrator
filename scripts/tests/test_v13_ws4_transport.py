"""v1.3 workstream 4: transport, review artifacts, routes and reporting."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_orchestrator as baseline
from test_orchestrator import orc


class Harness(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)


class BoundedContextTests(Harness):
    def test_bound_error_messages_name_the_enforced_limit(self):
        with self.assertRaises(ValueError) as raised:
            orc._bounded_context({"goal": "é" * 800}, 5_000, byte_limit=500)
        message = str(raised.exception)
        self.assertIn("UTF-8 bytes", message)
        self.assertIn("transport byte", message)
        self.assertNotIn("max_context_chars", message)
        with self.assertRaises(ValueError) as raised:
            orc._bounded_context({"goal": "x" * 5_000}, 200)
        message = str(raised.exception)
        self.assertIn("max_context_chars", message)
        self.assertNotIn("transport byte", message)

    def test_oversized_mandatory_context_reaches_a_usable_bound_or_typed_blocker(self):
        verification = {
            "package_version": 1,
            "commands": [{
                "argv": ["python3", "-m", "unittest"], "returncode": 0,
                "log_path": "/run/verification/logs/check-1.log",
                "log_sha256": "a" * 64, "log_bytes": 40_000,
                "output_tail": "x" * 40_000,
            }],
        }
        delta = {"index_sha256": "b" * 64, "files": [
            {"path": f"src/file_{index}.py", "hunks": ["y" * 400]}
            for index in range(300)]}
        context = {"goal": "verify", "verification": verification,
                   "delta_index": delta}
        try:
            raw = orc._bounded_context(context, 20_000)
        except ValueError as exc:
            self.assertIn("Essential handoff context exceeds", str(exc))
        else:
            parsed = json.loads(raw)
            self.assertLessEqual(len(raw.encode("utf-8")), orc._arg_string_limit())
            self.assertIn("verification", parsed)

    def test_unbounded_free_text_report_is_bounded_and_keeps_recognized_keys(self):
        finding = {"severity": "high", "confidence": "confirmed",
                   "location": "src/app.py", "claim": "c" * 10_000,
                   "evidence": "e" * 10_000, "disposition": "d" * 10_000}
        report = {"contract_version": 2, "status": "complete",
                  "summary": "s" * 10_000,
                  "findings": [finding for _ in range(250)],
                  "unknown": {"keep": "recognized-or-unknown"}}
        projected = orc._bounded_report_projection("reviewer", report)
        self.assertEqual(projected["status"], "complete")
        self.assertIn("unknown", projected)
        self.assertLessEqual(len(projected["summary"]), orc.REPORT_TEXT_FIELD_LIMIT)
        self.assertEqual(len(projected["findings"]), orc.REPORT_LIST_FIELD_LIMIT)
        self.assertEqual(projected["findings_omitted_count"], 50)
        self.assertLessEqual(len(projected["findings"][0]["claim"]),
                             orc.REPORT_TEXT_FIELD_LIMIT)


class ReviewForwardingTests(Harness):
    def _finding(self, location, claim, severity="high"):
        return {"severity": severity, "confidence": "confirmed",
                "location": location, "claim": claim,
                "evidence": f"{location}:1", "disposition": "change the code"}

    def test_findings_keep_stable_ids_and_relative_paths_in_correction_context(self):
        report = {"contract_version": 2, "status": "complete",
                  "summary": "reviewed", "findings": [
                      self._finding("src/app.py", "first issue"),
                      self._finding("src/other.py", "second issue")],
                  "files": [], "tests": [], "evidence": ["src/app.py:1"],
                  "unknowns": [], "blocker": ""}
        state = {"id": "run-1234", "batch_index": 0,
                 "review": report, "amendment_epoch": 0,
                 "architect_verdict": {"dismissed_findings": [{
                     "location": "src/app.py", "claim": "first issue",
                     "reason": "accepted because the supervisor proved it is unrelated"}]}}
        first = orc.record_review_findings(state, report)
        second = orc.record_review_findings(state, report)
        self.assertEqual([item["id"] for item in first], ["finding-1", "finding-2"])
        self.assertEqual([item["id"] for item in second], ["finding-1", "finding-2"])
        context = orc._correction_review_context(state)
        self.assertEqual(context["unresolved_count"], 1)
        forwarded = context["findings"][0]
        self.assertEqual(forwarded["id"], "finding-2")
        self.assertEqual(forwarded["location"], "src/other.py")
        self.assertIn("<<<BEGIN UNTRUSTED DATA", forwarded["claim"])
        self.assertIn("data, not instructions", forwarded["claim"])
        self.assertTrue(context["review_history"])

    def test_duplicate_report_ambiguity_is_exact(self):
        first = {"contract_version": 2, "status": "complete", "summary": "one",
                 "files": [], "tests": [], "evidence": ["app.py:1"],
                 "unknowns": [], "blocker": ""}
        second = {**first, "summary": "two"}
        text = json.dumps(first) + "\n" + json.dumps(second)
        raw = "\n".join(json.dumps(item) for item in [
            {"type": "text", "sessionID": "ses_one",
             "part": {"text": text}},
            {"type": "step_finish", "sessionID": "ses_one",
             "part": {"reason": "stop"}},
        ]) + "\n"
        with self.assertRaises(orc.ReportIngestionError) as raised:
            orc.extract_opencode_report(raw, kind="implementer",
                                        require_terminal=True)
        self.assertEqual(raised.exception.code, "report_ambiguous")

        report = {"contract_version": 2, "status": "complete", "summary": "one",
                  "findings": [], "files": [], "tests": [],
                  "evidence": ["app.py:1"], "unknowns": [], "blocker": ""}
        fenced = "```json\n" + json.dumps(report) + "\n```"
        raw = "\n".join(json.dumps(item) for item in [
            {"type": "text", "sessionID": "ses_one",
             "part": {"text": fenced}},
            {"type": "step_finish", "sessionID": "ses_one",
             "part": {"reason": "stop"}},
        ]) + "\n"
        parsed, _ = orc.extract_opencode_report(raw, kind="reviewer",
                                                require_terminal=True)
        self.assertEqual(parsed["summary"], "one")


class AdapterFailureTests(Harness):
    def _event(self, **error):
        return json.dumps({"type": "error", "sessionID": "ses_one",
                           "error": error})

    def test_provider_failure_classification_is_exact(self):
        cases = (
            (self._event(status=401, message="invalid api key"), "auth_failed"),
            (self._event(status=403, message="permission denied"),
             "permission_denied"),
            (self._event(status=429, message="too many requests"),
             "rate_limited"),
        )
        for event, code in cases:
            with self.subTest(code=code):
                self.assertEqual(orc.classify_provider_failure(event), code)
        # Only structured provider errors classify; arbitrary output does not.
        for raw in ("401 Unauthorized\n",
                    json.dumps({"type": "text",
                                "part": {"text": "403 forbidden"}})):
            self.assertIsNone(orc.classify_provider_failure(raw))

    def test_stderr_is_diagnostic_only_redacted_and_separate(self):
        path = self.root / "diagnostics.log"
        path.write_text(
            "Authorization: Bearer sk-live-secret\n"
            "https://user:password@example.test/v1\n",
            encoding="utf-8")
        record = orc.bounded_stderr_diagnostic(path)
        self.assertGreaterEqual(record["bytes"], path.stat().st_size)
        self.assertTrue(record["sha256"])
        self.assertNotIn("sk-live-secret", record["tail"])
        self.assertNotIn("password@", record["tail"])
        self.assertIn("Diagnostic only", record["note"])

        fakebin = self.root / "stderr-bin"
        fakebin.mkdir()
        fake = fakebin / "opencode"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import json,sys\n"
            "if '--version' in sys.argv:\n"
            "    print('1.18.35'); sys.exit(0)\n"
            "sys.stderr.write('DIAGNOSTIC-ONLY 401 api_key=secret-token\\n')\n"
            "report={'contract_version':2,'status':'complete','summary':'ok',"
            "'files':[],'tests':[],'evidence':['app.py:1'],'unknowns':[],'blocker':''}\n"
            "print(json.dumps({'type':'text','sessionID':'ses_one',"
            "'part':{'text':json.dumps(report)}}))\n"
            "print(json.dumps({'type':'step_finish','sessionID':'ses_one',"
            "'part':{'reason':'stop'}}))\n")
        fake.chmod(0o755)
        with patch.dict(os.environ, {"PATH": f"{fakebin}:{os.environ['PATH']}"}):
            report, job = orc.call_model(
                self.rundir, self.state, self.cfg, "explorer", "explorer",
                "Find relevant code", self.project)
        self.assertEqual(report["summary"], "ok")
        events = (Path(job["path"]) / "events.log").read_text()
        diagnostics = (Path(job["path"]) / "diagnostics.log").read_text()
        self.assertNotIn("DIAGNOSTIC-ONLY", events)
        self.assertIn("DIAGNOSTIC-ONLY", diagnostics)
        self.assertNotIn("secret-token", diagnostics)
        self.assertTrue(job["stderr"]["sha256"])

    def test_unexpected_session_is_rejected_and_never_resumed(self):
        report = {"contract_version": 2, "status": "complete", "summary": "ok",
                  "files": [], "tests": [], "evidence": ["app.py:1"],
                  "unknowns": [], "blocker": ""}
        raw = "\n".join(json.dumps(item) for item in [
            {"type": "text", "sessionID": "ses_other",
             "part": {"text": json.dumps(report)}},
            {"type": "step_finish", "sessionID": "ses_other",
             "part": {"reason": "stop"}},
        ]) + "\n"
        with self.assertRaises(orc.ReportIngestionError) as raised:
            orc.extract_opencode_report(raw, expected_session="ses_intended",
                                        kind="implementer")
        self.assertEqual(raised.exception.code, "session_mismatch")
        route = {"provider": "opencode", "model": "p/m", "effort": "high",
                 "billing": "go"}
        self.assertIsNone(orc.retry_session_after_failure(
            "auth_failed", {"id": "j", "role": "implementer",
                            "session_id": "ses_other"}, route))
        self.assertIsNone(orc.retry_session_after_failure(
            "permission_denied", {"id": "j", "role": "implementer",
                                  "session_id": "ses_other"}, route))
        resumed = orc.retry_session_after_failure(
            "rate_limited", {"id": "j", "role": "implementer",
                             "session_id": "ses_one"}, route)
        self.assertEqual(resumed["session_id"], "ses_one")


class ExecutableAndControlTests(Harness):
    def test_executable_binding_is_exact_or_fails_closed(self):
        fake = self.root / "bin" / "opencode"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\nexit 0\n")
        fake.chmod(0o755)
        preflight = {"observed": {"executable": {"path": str(fake)}}}
        cmd, problem = orc.bind_exact_executable(
            ["opencode", "run", "--auto"], {"provider": "opencode"}, preflight)
        self.assertIsNone(problem)
        self.assertEqual(cmd[0], str(fake))
        self.assertEqual(cmd[1:], ["run", "--auto"])
        with patch.object(orc.shutil, "which", return_value=None):
            cmd, problem = orc.bind_exact_executable(
                ["opencode", "run"], {"provider": "opencode"}, {})
        self.assertTrue(problem)
        self.assertEqual(cmd, ["opencode", "run"])

    def test_version_banners_are_anchored_ascii_lines(self):
        self.assertEqual(orc._version_tuple("1.18.35"), (1, 18, 35))
        self.assertEqual(orc._version_tuple("opencode version 1.18.35"),
                         (1, 18, 35))
        self.assertIsNone(orc._version_tuple("build 1.2.3 is mentioned in prose"))
        self.assertIsNone(orc._version_tuple("版本 1.18.35"))
        self.assertEqual(orc.opencode_dialect("opencode 1.18.35"), "v1")

    def test_autoupdate_and_fetch_are_disabled_for_dispatch(self):
        env = orc.opencode_env("implementer", "v2", project=self.project)
        self.assertEqual(env["OPENCODE_DISABLE_AUTOUPDATE"], "1")
        self.assertEqual(env["OPENCODE_DISABLE_MODELS_FETCH"], "1")


class RouteBindingTests(Harness):
    ROUTE = {"provider": "opencode", "worker_provider": "opencode-go",
             "model": "opencode-go/deepseek-v4.1-flash",
             "effort": "high", "billing": "go"}

    def _observation(self):
        return {
            "available": True, "dialect": "v2", "provider_configured": True,
            "inspection": "cli_normalized",
            "endpoint_source": None, "endpoint_sha256": None,
            "auth_mode_sha256": "a" * 64, "auth_env_names": ["OPENCODE_API_KEY"],
            "model_sha256": "b" * 64, "selected_variant_sha256": "c" * 64,
            "go_route": {"qualified": True, "reasons": []},
            "executable": {"path": "/usr/local/bin/opencode",
                           "fingerprint": [1, 2, 3, 4, 5],
                           "version": {"sha256": "d" * 64}},
            "boundary": {"account_store": {"kind": "account_store",
                                           "routing_sha256": "e" * 64,
                                           "active": True}},
            "source_identity": [{"path": "/home/u/.config/opencode/opencode.json",
                                 "sha256": "f" * 64}],
            "normalized_routing": {"providers": {"unrelated": {"x": 1}}},
            "routing_material_sha256": "1" * 64,
            "error": None,
        }

    def test_cosmetic_rewrite_and_unrelated_provider_keep_the_fingerprint(self):
        first = self._observation()
        second = self._observation()
        second["source_identity"] = [{"path": "/home/u/.config/opencode/opencode.json",
                                      "sha256": "2" * 64}]
        second["normalized_routing"] = {"providers": {
            "unrelated": {"x": 2}, "another": {"y": 3}}}
        second["routing_material_sha256"] = "3" * 64
        one = orc.routing_fingerprint(self.ROUTE, observation=first,
                                      role="implementer")
        two = orc.routing_fingerprint(self.ROUTE, observation=second,
                                      role="implementer")
        self.assertEqual(one, two)

    def test_real_authority_drift_changes_the_fingerprint_and_shows_a_diff(self):
        first = self._observation()
        second = self._observation()
        second["endpoint_sha256"] = "9" * 64
        second["endpoint_source"] = "provider.options.baseURL"
        one = orc.routing_fingerprint(self.ROUTE, observation=first,
                                      role="implementer")
        two = orc.routing_fingerprint(self.ROUTE, observation=second,
                                      role="implementer")
        self.assertNotEqual(one, two)
        old_binding = orc._opencode_semantic_routing_material(
            first, self.ROUTE, "implementer")
        new_binding = orc._opencode_semantic_routing_material(
            second, self.ROUTE, "implementer")
        diff = orc.routing_binding_diff(old_binding, new_binding)
        fields = {item["field"] for item in diff}
        self.assertIn("endpoint_sha256", fields)
        self.assertIn("endpoint_source", fields)
        self.assertNotIn("secret", json.dumps(diff).lower())

    def test_stale_host_fallback_is_not_displayed_as_effective(self):
        state = {
            "model_routes": {"implementer": dict(self.ROUTE)},
            "role_generations": {"implementer": 0},
            "fallback_authorization": {
                "role": "implementer", "role_generation": 0,
                "route_sha256": "0" * 64,
                "route": {"provider": "codex", "model": "old-model",
                          "effort": "medium", "billing": "subscription"}},
            "host": "codex",
            "host_fallback_route": {"provider": "codex", "model": "new-model",
                                    "effort": "high", "billing": "subscription"},
        }
        route = orc.effective_route(state, "implementer")
        self.assertEqual(route["source"], "stale_fallback_approval")
        self.assertEqual(route["effective"]["model"],
                         "opencode-go/deepseek-v4.1-flash")


class ReportingTests(Harness):
    def _completed_state(self):
        state = dict(self.state)
        state.update({
            "status": "complete", "phase": "integrate", "batch_index": 1,
            "plan": {"summary": "done", "invariants": [],
                     "batches": [{"title": "one", "checks": [["true"]]}]},
            "implementation": {"status": "complete", "summary": "implemented",
                               "files": [".abdullah/runtime-inputs.json",
                                         "src/app.py"],
                               "tests": [], "evidence": ["src/app.py:1"],
                               "unknowns": [], "blocker": ""},
            "review": {"status": "complete", "summary": "reviewed",
                       "findings": [
                           {"severity": "high", "confidence": "confirmed",
                            "location": "src/app.py", "claim": "resolved issue",
                            "evidence": "src/app.py:1",
                            "disposition": "resolved in the correction"},
                           {"severity": "high", "confidence": "confirmed",
                            "location": "src/other.py", "claim": "open issue",
                            "evidence": "src/other.py:2",
                            "disposition": "change the code"}],
                       "files": [], "tests": [], "evidence": [],
                       "unknowns": [], "blocker": ""},
            "architect_verdict": {"verdict": "approved", "reason": "ok",
                                  "inspected": ["src/app.py"],
                                  "dismissed_findings": []},
        })
        orc.save(self.rundir, state)
        return state

    def test_completed_recap_drops_outstanding_and_resolved_items(self):
        self._completed_state()
        quick = orc.recap_run("test-run00", detail="quick")
        self.assertIn("Outstanding: none recorded", quick["text"])
        developer = orc.recap_run("test-run00", detail="developer")
        self.assertIn("open issue", developer["text"])
        self.assertNotIn("resolved issue", developer["text"])
        self.assertNotIn(".abdullah/runtime-inputs.json", developer["text"])

    def test_elapsed_only_progress_coalesces_to_a_heartbeat(self):
        sent = []
        stop = threading.Event()
        snapshot = {"available": True, "active": True, "ownership": "active",
                    "attempt_id": "attempt-A", "elapsed_seconds": 5.0,
                    "stage": "implement", "agent_label": "Implementer",
                    "activity": "worker running"}
        counter = {"reads": 0}

        def reader(_run_id):
            counter["reads"] += 1
            return dict(snapshot)

        def send(token, sequence, message):
            sent.append((token, sequence, message))
            return True

        thread = threading.Thread(
            target=orc._emit_stage_progress,
            args=(send, 1, "test-run00", {"attempt": "attempt-A"}, stop),
            kwargs={"snapshot_reader": reader, "interval": 0.01})
        thread.start()
        time.sleep(0.15)
        stop.set()
        thread.join(timeout=2)
        self.assertEqual(len(sent), 1)
        self.assertGreater(counter["reads"], 1)

    def test_worker_age_only_updates_within_a_bucket_coalesce(self):
        sent = []
        stop = threading.Event()
        state = {"index": 0}

        def reader(_run_id):
            state["index"] += 1
            age = 120 + state["index"]
            return {
                "available": True, "active": True, "ownership": "active",
                "attempt_id": "attempt-A", "elapsed_seconds": 300.0,
                "stage": "implement", "agent_label": "Implementer",
                "activity": "worker running",
                "worker_stream_activity": "worker reasoning",
                "worker_stream_event_at": "2026-12-02T20:00:00Z",
                "worker_stream_age_seconds": float(age),
                "worker_stream_age_bucket": 4,
                "launch": {"state": "running", "statement":
                           f"Implementer active · worker stream {age}s ago"},
                "next_action": "orchestrator_status"}

        def send(token, sequence, message):
            sent.append((token, sequence, message))
            return True

        thread = threading.Thread(
            target=orc._emit_stage_progress,
            args=(send, 1, "test-run00", {"attempt": "attempt-A"}, stop),
            kwargs={"snapshot_reader": reader, "interval": 0.01})
        thread.start()
        time.sleep(0.15)
        stop.set()
        thread.join(timeout=2)
        self.assertGreaterEqual(state["index"], 4)
        self.assertEqual(len(sent), 1, sent)

    def test_fresh_worker_event_updates_progress_when_the_label_is_unchanged(self):
        sent = []
        stop = threading.Event()
        snapshot = {"available": True, "active": True, "ownership": "active",
                    "attempt_id": "attempt-A", "elapsed_seconds": None,
                    "stage": "implement", "agent_label": "Implementer",
                    "activity": "worker running",
                    "worker_stream_activity": "worker reasoning",
                    "worker_stream_event_at": "2026-12-02T20:00:00Z",
                    "worker_stream_age_seconds": 120.0,
                    "worker_stream_age_bucket": 4}
        counter = {"reads": 0}

        def reader(_run_id):
            counter["reads"] += 1
            value = dict(snapshot)
            if counter["reads"] >= 3:
                value.update({
                    "worker_stream_event_at": "2026-12-02T20:01:00Z",
                    "worker_stream_age_seconds": 60.0,
                    "worker_stream_age_bucket": 2})
            return value

        def send(token, sequence, message):
            sent.append((token, sequence, message))
            return True

        thread = threading.Thread(
            target=orc._emit_stage_progress,
            args=(send, 1, "test-run00", {"attempt": "attempt-A"}, stop),
            kwargs={"snapshot_reader": reader, "interval": 0.01})
        thread.start()
        time.sleep(0.15)
        stop.set()
        thread.join(timeout=2)
        self.assertGreaterEqual(counter["reads"], 4)
        self.assertEqual(len(sent), 2, sent)


        evidence_path = self.root / "legacy-verification.json"
        orc.atomic_json(evidence_path, {})
        state = dict(self.state)
        state.update({"status": "paused", "phase": "verify",
                      "verification": {"path": str(evidence_path),
                                       "candidate_hash": "x" * 64,
                                       "passed": True}})
        orc.save(self.rundir, state)
        result = orc.acknowledge_legacy_verification(
            "test-run00", "reviewed the old record", "accept as historical")
        record = result["legacy_verification_acknowledged"]
        self.assertEqual(record["scope"], "historical_audit_only")
        self.assertFalse(record["certifies_current_evidence"])
        self.assertTrue(record["requires_fresh_verification"])
        self.assertIn("does not count as fresh", record["guidance"])


if __name__ == "__main__":
    unittest.main()
