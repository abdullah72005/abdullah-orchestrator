"""v1.4 B02: OpenCode V2 requests travel on stdin, byte-exact.

The Architect's 2026-12-06 probe established that an V2 `opencode run
--standalone` invocation reads the complete request from stdin. These tests use
only a fake CLI and a guarded spawn; they never call a model.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import test_orchestrator as baseline

orc = baseline.orc


class OpenCodeStdinTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rundir = self.root / "run"
        self.rundir.mkdir()
        self.route = {"provider": "opencode",
                      "model": "opencode-go/deepseek-v4.1-flash",
                      "effort": "high", "billing": "go"}

    def _command(self, prompt, *, dialect="v2", resume=None):
        return orc.cli_command(
            "codex", "reviewer", self.route, prompt, self.rundir, resume,
            prepared={"context": {"dialect": dialect}, "env": {}})

    def test_v2_prompt_is_not_in_argv_and_v1_keeps_its_positional_contract(self):
        prompt = "review this candidate"
        command, _env, output_format = self._command(prompt, dialect="v2")
        self.assertEqual(output_format, "jsonl")
        self.assertIn("--standalone", command)
        self.assertNotIn(prompt, command)
        self.assertTrue(orc.prompt_uses_stdin(output_format, command))

        legacy_command, _env, legacy_format = self._command(
            prompt, dialect="v1")
        self.assertNotIn("--standalone", legacy_command)
        self.assertEqual(legacy_command[-1], prompt)
        self.assertFalse(orc.prompt_uses_stdin(legacy_format, legacy_command))

    def test_v2_session_resume_and_report_reask_stay_on_stdin(self):
        prompt = "Your final message was not a valid report object; resend it."
        command, _env, output_format = self._command(
            prompt, dialect="v2", resume="ses_resume")
        self.assertIn("--session", command)
        self.assertEqual(command[command.index("--session") + 1], "ses_resume")
        self.assertNotIn(prompt, command)
        self.assertTrue(orc.prompt_uses_stdin(output_format, command))

    def test_large_prompt_reaches_fake_cli_on_stdin_byte_exact(self):
        prompt = "Ω" * 120_000
        encoded = prompt.encode("utf-8")
        self.assertGreater(len(encoded), 200_000)
        command, env, output_format = self._command(prompt, dialect="v2")
        self.assertNotIn(prompt, command)
        # The argv ceiling still exists for positional prompts; stdin is not
        # subject to it and no refusal occurs below the context budget.
        self.assertIsNotNone(orc.transport_space_error(
            command, env, prompt=prompt, lease_fds=2))
        self.assertIsNone(orc.transport_space_error(
            command, env, prompt=None, lease_fds=2))

        received = self.root / "received.bin"
        fake = self.root / "fake-opencode"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            f"pathlib.Path({str(received)!r}).write_bytes(sys.stdin.buffer.read())\n"
            "print('{\"type\":\"message\",\"role\":\"assistant\"}')\n",
            encoding="utf-8")
        fake.chmod(0o755)
        log = (self.root / "events.log").open("w", encoding="utf-8")
        proc, lease_fd = orc._spawn_guarded(
            [str(fake)], self.root, dict(os.environ), log, stdin_data=prompt)
        try:
            proc.wait(timeout=60)
        finally:
            os.close(lease_fd)
            log.close()
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(received.read_bytes(), encoded)


if __name__ == "__main__":
    unittest.main()
