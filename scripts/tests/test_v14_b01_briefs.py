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

    def test_missing_large_binary_secret_and_extra_files_are_journaled(self):
        missing = self.root / "missing.md"
        large = self.root / "large.txt"
        large.write_bytes(b"x" * (orc.MAX_REFERENCED_INPUT_BYTES + 1))
        binary = self.root / "binary.bin"
        binary.write_bytes(b"\x00\x01\x02")
        secret = self.root / ".env"
        secret.write_text("TOKEN=secret\n")
        valid = []
        for index in range(orc.MAX_REFERENCED_INPUTS + 1):
            path = self.root / f"brief-{index}.md"
            path.write_text(f"brief {index}\n", encoding="utf-8")
            valid.append(path)
        goal = "Read " + " ".join(
            [str(missing), str(large), str(binary), str(secret)]
            + [str(path) for path in valid])
        run_id, folder, state = self.create(goal)
        self.assertEqual(len(state["referenced_inputs"]),
                         orc.MAX_REFERENCED_INPUTS)
        journal = [json.loads(line) for line in
                   (folder / orc.JOURNAL_FILE).read_text(
                       encoding="utf-8").splitlines() if line.strip()]
        skipped_event = next(
            item for item in journal
            if item["event"] == "referenced_inputs_skipped")
        reasons = {entry["reason"] for entry in skipped_event["skipped"]}
        self.assertIn("missing", reasons)
        self.assertIn("too_large", reasons)
        self.assertIn("binary", reasons)
        self.assertIn("protected_secret", reasons)
        self.assertIn("count_limit", reasons)
        self.assertFalse((folder / "inputs" / ".env").exists())

    def test_missing_reference_does_not_break_run_creation(self):
        run_id, folder, state = self.create(
            "Implement /definitely/not/a/real/brief.md")
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["referenced_inputs"], [])


if __name__ == "__main__":
    unittest.main()
