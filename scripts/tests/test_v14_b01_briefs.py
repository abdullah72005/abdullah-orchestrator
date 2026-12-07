"""v1.4 batch 01: referenced brief files are copied into the run directory."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class ReferencedInputTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def create(self, goal):
        base = self.root / f"brief-project-{self._testMethodName}"
        base.mkdir(parents=True, exist_ok=True)
        project = baseline.setup_repo(base)
        self.created_project = project
        with patch.object(orc, "DEFAULT_STATE", self.root / "runs"):
            return orc.create_run(
                project=str(project), goal=goal, host="codex",
                skip_doctor=True, interactive=False)

    def test_absolute_text_file_is_copied_and_named_for_the_architect(self):
        brief = self.root / "brief.md"
        brief.write_text("# Requirements\nUse the new API.\n", encoding="utf-8")
        goal = f"Implement the brief at {brief} without narrowing it."
        run_id, folder, state = self.create(goal)
        self.assertIn("Referenced inputs:", state["goal"])
        self.assertIn(str(brief), state["goal"])
        entry = state["referenced_inputs"][0]
        self.assertTrue(entry["relative"].startswith("inputs/"))
        copied = folder / entry["relative"]
        self.assertTrue(copied.is_file())
        self.assertEqual(copied.read_text(encoding="utf-8"),
                         brief.read_text(encoding="utf-8"))
        self.assertEqual(entry["sha256"],
                         orc.hashlib.sha256(brief.read_bytes()).hexdigest())
        requirements = orc.user_requirements(state)
        self.assertEqual(requirements["referenced_inputs"][0]["relative"],
                         entry["relative"])
        self.assertIn("authoritative brief",
                      requirements["referenced_input_note"])

if __name__ == "__main__":
    unittest.main()
