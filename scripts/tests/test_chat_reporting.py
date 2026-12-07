"""Focused regressions for informative chat reporting.

Covers the bounded plan view, material-first finding previews, the distinction
between a completed Implementer and supervisor-verified checks, canonical
verdicts, and the opt-in Architect consultation path. No model calls.
"""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def plan_report(marker="Plan", *, batches=1, invariants=("Keep behavior",)):
    return {
        "contract_version": 2,
        "status": "complete",
        "summary": f"{marker} summary",
        "invariants": list(invariants),
        "batches": [{
            "title": f"Batch {index + 1}",
            "goal": f"Goal {index + 1}",
            "acceptance": [f"Acceptance {index + 1}.{item}" for item in range(6)],
            "checks": [["python3", "-m", "unittest", f"SECRET-ARGV-{index}"]],
            "risk": "ordinary",
            "verification_purpose": f"Purpose {index + 1}",
        } for index in range(batches)],
        "blocker": "",
        "required_exploration": {"job_id": "", "scope_satisfied": False},
    }


def approved_authority(version="plan-version-1", revision=1):
    return {
        "plan_version": version,
        "plan_revision": revision,
        "amendment_epoch": 0,
        "authority_epoch": 0,
        "approved": True,
        "approval": {"plan_version": version, "plan_revision": revision,
                     "amendment_epoch": 0, "approved_at": "now"},
        "source": "architect_plan",
        "recorded_at": "now",
    }


class ChatReportingTests(unittest.TestCase):
    # Reuse the shared isolated fixture without importing (and therefore
    # re-collecting) that module's test methods.
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _save(self):
        orc.save(self.rundir, self.state)

    def test_status_and_plan_stage_expose_a_bounded_actual_plan(self):
        self.state.update({
            "plan": plan_report("Bounded", batches=10,
                                invariants=[f"Invariant {index}" for index in range(11)]),
            "plan_version": "bounded-version",
            "plan_revision": 3,
            "plan_authority": approved_authority("bounded-version", 3),
            "plan_approval": True,
            "status": "running",
            "phase": "implement",
        })
        self._save()

        status = orc.status_run("test-run00")
        view = status["plan_view"]
        self.assertTrue(view["available"])
        self.assertEqual(view["status"], "complete")
        self.assertEqual(view["revision"], 3)
        self.assertEqual(view["version"], "bounded-version")
        self.assertEqual(view["summary"], "Bounded summary")
        self.assertEqual(view["approval"]["status"], "approved")
        self.assertTrue(view["approval"]["required"])
        self.assertEqual(len(view["batches"]), orc.PLAN_VIEW_BATCH_LIMIT)
        self.assertEqual(view["batches_omitted_count"], 10 - orc.PLAN_VIEW_BATCH_LIMIT)
        self.assertEqual(len(view["invariants"]), orc.PLAN_VIEW_INVARIANT_LIMIT)
        self.assertEqual(view["invariants_omitted_count"],
                         11 - orc.PLAN_VIEW_INVARIANT_LIMIT)
        first = view["batches"][0]
        self.assertEqual(first["title"], "Batch 1")
        self.assertEqual(first["goal"], "Goal 1")
        self.assertEqual(first["risk"], "ordinary")
        self.assertEqual(first["verification_purpose"], "Purpose 1")
        self.assertEqual(len(first["acceptance"]), orc.PLAN_VIEW_ACCEPTANCE_LIMIT)
        self.assertEqual(first["acceptance_omitted_count"],
                         6 - orc.PLAN_VIEW_ACCEPTANCE_LIMIT)
        rendered = json.dumps(view)
        self.assertNotIn("SECRET-ARGV", rendered)
        self.assertNotIn("checks", first)
        self.assertEqual(view["detail"]["recap"],
                         "orchestrator_recap detail=developer")

        payload = orc.stage_payload(self.rundir, self.state, "plan", "architect",
                                    "Create plan", "Plan JSON", 1.25)
        self.assertEqual(payload["plan_view"]["revision"], 3)
        self.assertEqual(payload["report"]["summary"], "Bounded summary")
        self.assertNotIn("SECRET-ARGV", json.dumps(payload["plan_view"]))
        # The authoritative plan is untouched.
        self.assertEqual(len(self.state["plan"]["batches"]), 10)
        self.assertTrue(self.state["plan"]["batches"][0]["checks"])


    def test_completed_implementer_is_not_reported_as_verified_tests(self):
        self.state.update({
            "status": "running", "phase": "implement",
            "implementation": {
                "status": "complete", "summary": "Implemented the feature",
                "files": ["app.py"],
                "tests": ["python3 -m unittest (worker report)"],
                "evidence": ["app.py:1"], "unknowns": [], "blocker": ""},
            "verification": None,
        })
        orc.save(self.rundir, self.state)

        status = orc.status_run("test-run00")
        self.assertEqual(status["last_implementation"]["status"], "complete")
        self.assertIsNone(status["verification"])
        summary = orc.stage_summary(self.state, "implement")
        self.assertIn("test note(s)", summary)
        self.assertNotIn("checks passed", summary)

        quick = orc.recap_run("test-run00", "quick")
        self.assertIn("Verification: pending supervisor verification", quick["text"])
        developer = orc.recap_run("test-run00", "developer")
        self.assertIn("No supervisor verification commands are recorded.",
                      developer["text"])


    def test_developer_recap_retrieves_omitted_plan_and_all_findings(self):
        findings = [
            {"severity": "low" if index % 2 else "high",
             "confidence": "confirmed" if index % 3 else "probable",
             "location": f"finding-{index}", "claim": f"Claim {index}",
             "evidence": f"evidence for {index}",
             "disposition": f"disposition {index}"}
            for index in range(12)
        ]
        review = {"status": "complete", "summary": "Review complete",
                  "findings": findings, "files": [], "tests": [],
                  "evidence": ["app.py:1"], "unknowns": [], "blocker": ""}
        review_dir = self.rundir / "jobs" / "review-1"
        review_dir.mkdir(parents=True)
        orc.atomic_json(review_dir / "report.json", review)
        # The bounded preview leads with material findings without mutating
        # the authoritative review evidence.
        preview = orc.compact_report(review)
        self.assertEqual([item["severity"] for item in preview["findings"]],
                         ["high"] * 6 + ["low"] * 2)
        self.assertEqual(preview["findings_omitted_count"], 4)
        self.assertEqual(review["findings"], findings)
        plan = plan_report("Complete detail", batches=10,
                           invariants=[f"Invariant {index}" for index in range(11)])
        plan_dir = self.rundir / "jobs" / "plan-1"
        plan_dir.mkdir(parents=True)
        orc.atomic_json(plan_dir / "report.json", plan)
        plan_version = orc.content_hash(plan)
        self.state.update({
            "plan": plan,
            "plan_version": plan_version,
            "plan_revision": 4,
            "plan_authority": approved_authority(plan_version, 4),
            "review": review,
            "completed_jobs": [
                {"id": "plan-1", "kind": "plan", "path": str(plan_dir),
                 "amendment_epoch": 0},
                {"id": "review-1", "kind": "reviewer",
                 "path": str(review_dir), "amendment_epoch": 0}],
            "status": "running",
            "phase": "review",
        })
        orc.save(self.rundir, self.state)

        recap = orc.recap_run("test-run00", "developer")
        text = recap["text"]
        for value in ("Batch 10/10", "Acceptance 10.5", "Invariant 10",
                      "finding-11", "evidence for 11", "[low/probable]",
                      "disposition 11"):
            self.assertIn(value, text)
        self.assertNotIn("SECRET-ARGV", text)
        self.assertEqual(recap["artifacts"]["state"]["valid"], True)
        self.assertEqual(recap["artifacts"]["plan_report"]["valid"], True)
        self.assertEqual(recap["artifacts"]["reviewer_report"]["valid"], True)
        for reference in recap["artifacts"].values():
            path = Path(reference["path"])
            self.assertTrue(path.is_relative_to(self.rundir), path)
            self.assertTrue(path.is_file(), path)

        mcp_recap = orc._mcp_tool_call(
            "orchestrator_recap", {"run_id": "test-run00", "detail": "developer"})
        self.assertIn("Batch 10/10", mcp_recap["text"])
        self.assertEqual(mcp_recap["artifacts"]["reviewer_report"]["valid"], True)

        status = orc._mcp_tool_call("orchestrator_status",
                                    {"run_id": "test-run00"})
        self.assertEqual(status["last_review"]["findings"][0]["severity"], "high")
        self.assertEqual(status["last_review"]["findings_omitted_count"], 4)
        detail = status["plan_view"]["detail"]
        self.assertEqual(status["plan_view"]["batches_omitted_count"], 2)
        self.assertIn("all current plan batches", detail["includes"])
        self.assertIn("no pagination", detail["bounds"])
        self.assertEqual(detail["artifacts"]["state"]["valid"], True)
        self.assertTrue(Path(detail["artifacts"]["state"]["path"]).is_relative_to(self.rundir))

        # The stage entry point carries the same bounded plan view.
        self.state["phase"] = "plan"
        orc.save(self.rundir, self.state)
        with patch.object(orc, "advance"):
            staged = orc._mcp_tool_call("orchestrator_stage",
                                        {"run_id": "test-run00"})
        self.assertEqual(staged["stage"], "plan")
        self.assertEqual(staged["plan_view"]["batches_omitted_count"], 2)

    def test_unattested_or_out_of_run_artifacts_are_never_read(self):
        base_state = copy.deepcopy(self.state)
        real_safe_read = orc._safe_read

        def observe_forbidden(path):
            reads = []

            def spy(candidate):
                resolved = Path(candidate).resolve()
                reads.append(resolved)
                if resolved == Path(path).resolve():
                    raise AssertionError("unauthorized plan artifact was read")
                return real_safe_read(candidate)

            with patch.object(orc, "_safe_read", side_effect=spy):
                status = orc._mcp_tool_call("orchestrator_status",
                                            {"run_id": "test-run00"})
                recap = orc.recap_run("test-run00", "developer")
            return status, recap, reads

        # A pre-correction attempt with no run/revision attestation is not an
        # artifact authority even when the report file exists in-run.
        legacy_dir = self.rundir / "jobs" / "legacy-plan"
        legacy_dir.mkdir(parents=True)
        legacy_path = legacy_dir / "report.json"
        legacy = {"status": "blocked", "summary": "Legacy rationale",
                  "blocker": "Legacy question"}
        orc.atomic_json(legacy_path, legacy)
        state = copy.deepcopy(base_state)
        state.update({
            "plan": None, "phase": "plan", "status": "blocked",
            "plan_revision": 0, "amendment_epoch": 0,
            "plan_attempt": {
                "status": "blocked", "summary": legacy["summary"],
                "blocker": legacy["blocker"], "job_id": "legacy-plan",
                "amendment_epoch": 0,
                "report": {"job_id": "legacy-plan", "path": str(legacy_path),
                           "sha256": orc.content_hash(legacy)}},
        })
        orc.save(self.rundir, state)
        status, _recap, reads = observe_forbidden(legacy_path)
        view = status["plan_view"]
        self.assertEqual(view["status"], "blocked")
        self.assertEqual(view["blocker"], "Legacy question")
        self.assertFalse(view["detail"]["report"]["available"])
        self.assertEqual(view["detail"]["report"]["reason"], "missing_attestation")
        self.assertNotIn(legacy_path.resolve(), reads)

        # A blocked report owned by another run is never read or published.
        foreign_dir = self.root / "other-run" / "jobs" / "other-plan"
        foreign_dir.mkdir(parents=True)
        foreign_report = foreign_dir / "report.json"
        foreign = {"status": "blocked", "summary": "FOREIGN SENTINEL rationale",
                   "blocker": "FOREIGN SENTINEL question"}
        orc.atomic_json(foreign_report, foreign)
        state = copy.deepcopy(base_state)
        state.update({
            "plan": None, "phase": "plan", "status": "blocked",
            "plan_revision": 1, "amendment_epoch": 0,
            "plan_attempt": {
                "status": "blocked", "summary": "Saved rationale",
                "blocker": "Saved question", "job_id": "other-plan",
                "run_id": "test-run00", "amendment_epoch": 0,
                "plan_revision": 1,
                "report": {"job_id": "other-plan", "path": str(foreign_report),
                           "sha256": orc.content_hash(foreign),
                           "run_id": "test-run00", "amendment_epoch": 0}},
            "completed_jobs": [{"id": "other-plan", "kind": "plan",
                                "path": str(foreign_dir), "amendment_epoch": 0}],
        })
        orc.save(self.rundir, state)
        status, recap, reads = observe_forbidden(foreign_report)
        view = status["plan_view"]
        self.assertEqual(view["status"], "blocked")
        self.assertEqual(view["summary"], "Saved rationale")
        self.assertEqual(view["blocker"], "Saved question")
        self.assertFalse(view["detail"]["report"]["available"])
        self.assertEqual(view["detail"]["report"]["reason"], "outside_run")
        self.assertNotIn("FOREIGN SENTINEL", json.dumps(status) + recap["text"])
        self.assertNotIn(foreign_report.resolve(), reads)
        self.assertNotIn("plan_report", recap["artifacts"])

        # A successful plan artifact outside the run is not advertised either.
        foreign_success_dir = self.root / "other-run" / "jobs" / "successful-plan"
        foreign_success_dir.mkdir(parents=True)
        foreign_success = foreign_success_dir / "report.json"
        foreign_plan = plan_report("FOREIGN SUCCESS")
        orc.atomic_json(foreign_success, foreign_plan)
        state = copy.deepcopy(base_state)
        state.update({
            "plan": plan_report("Local success"),
            "plan_version": orc.content_hash(foreign_plan),
            "plan_revision": 1,
            "status": "running", "phase": "implement",
            "completed_jobs": [{"id": "successful-plan", "kind": "plan",
                                "path": str(foreign_success_dir),
                                "amendment_epoch": 0}],
        })
        orc.save(self.rundir, state)
        status, recap, reads = observe_forbidden(foreign_success)
        self.assertNotIn("plan_report",
                         status["plan_view"]["detail"]["artifacts"])
        self.assertNotIn("plan_report", recap["artifacts"])
        self.assertNotIn(foreign_success.resolve(), reads)
        self.assertNotIn("FOREIGN SUCCESS", json.dumps(status) + recap["text"])
