"""v1.4 B02: the watchdog restarts only dead owners of eligible runs.

No model launch and no real Task Scheduler: owner spawning is intercepted or
represented by a durable owner record.
"""
from __future__ import annotations

import fcntl
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "runs"
        self.root.mkdir()
        self._state_patch = patch.object(orc, "DEFAULT_STATE", self.root)
        self._state_patch.start()
        self.addCleanup(self._state_patch.stop)

    def _run(self, run_id, *, status="running", automatic=True,
             control=None, owner_live=False):
        folder = self.root / run_id
        folder.mkdir()
        state = {
            "id": run_id, "project": str(folder), "status": status,
            "phase": "implement", "batch_index": 0,
            "automatic_continuation": {"enabled": bool(automatic)},
        }
        if owner_live:
            state["status"] = status
            orc._write_continuation_owner(folder, state, status="live")
        if control is not None:
            orc.atomic_json(folder / "control.json", {"action": control})
        orc.atomic_json(folder / "state.json", state)
        return folder

    def _journal(self, folder):
        path = folder / orc.JOURNAL_FILE
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line]

    def test_restarts_dead_owner_and_journals_it(self):
        folder = self._run("deadowner")
        spawn = mock.Mock(return_value={
            "live": True, "state": "live", "pid": 4242,
            "identity": {"reason": "identity_match"}})
        with patch.object(orc, "_ensure_continuation_owner", spawn):
            summary = orc.watchdog_tick()
        spawn.assert_called_once_with("deadowner", reason="watchdog")
        self.assertEqual(summary["restarted"], 1)
        events = [row for row in self._journal(folder)
                  if row.get("event") == "owner_restarted_by_watchdog"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["pid"], 4242)

    def test_leaves_human_gated_final_manual_and_cancelled_runs_untouched(self):
        cases = {
            "pausedrun": dict(status="paused"),
            "blockedrun": dict(status="blocked"),
            "planapprovalrun": dict(status="awaiting_plan_approval"),
            "fallbackapprovalrun": dict(status="needs_fallback_approval"),
            "completerun": dict(status="complete"),
            "cancelledrun": dict(status="cancelled"),
            "manualrun": dict(status="running", automatic=False),
            "cancelreqrun": dict(status="running", control="cancel"),
        }
        for run_id, options in cases.items():
            self._run(run_id, **options)
        spawn = mock.Mock(return_value={"live": True, "state": "live"})
        with patch.object(orc, "_ensure_continuation_owner", spawn):
            summary = orc.watchdog_tick()
        spawn.assert_not_called()
        self.assertEqual(summary["restarted"], 0)
        self.assertEqual(summary["failed"], 0)

    def test_declared_live_owner_with_a_dead_process_is_restarted(self):
        dead = subprocess.Popen(["true"])
        dead.wait(timeout=5)
        folder = self._run("deadliveowner")
        orc.atomic_json(orc._continuation_owner_path(folder), {
            "version": orc.CONTINUATION_VERSION,
            "mode": "per_run_local_supervisor", "run_id": "deadliveowner",
            "status": "live", "pid": dead.pid})
        spawn = mock.Mock(return_value={
            "live": True, "state": "live", "pid": 99,
            "identity": {"reason": "identity_match"}})
        with patch.object(orc, "_ensure_continuation_owner", spawn):
            summary = orc.watchdog_tick()
        spawn.assert_called_once_with("deadliveowner", reason="watchdog")
        self.assertEqual(summary["restarted"], 1)
        self.assertTrue(any(row.get("event") == "owner_restarted_by_watchdog"
                            for row in self._journal(folder)))

    def test_declared_stopped_failed_or_complete_owner_is_never_restarted(self):
        spawn = mock.Mock(return_value={"live": True, "state": "live"})
        for status in ("stopped", "failed", "complete"):
            run_id = "declared" + status
            folder = self._run(run_id)
            state = orc.read_json(folder / "state.json")
            orc._write_continuation_owner(folder, state, status=status)
        with patch.object(orc, "_ensure_continuation_owner", spawn):
            summary = orc.watchdog_tick()
        spawn.assert_not_called()
        self.assertEqual(summary["restarted"], 0)
        reasons = {item.get("reason") for item in summary["details"]}
        self.assertTrue({"owner_stopped", "owner_failed", "owner_complete"}
                        <= reasons, reasons)

    def test_live_owner_is_not_double_spawned(self):
        folder = self._run("liveowner", owner_live=True)
        self.assertTrue(orc.continuation_owner_status("liveowner")["live"])
        spawn = mock.Mock(return_value={"live": True, "state": "live"})
        with patch.object(orc, "_ensure_continuation_owner", spawn):
            summary = orc.watchdog_tick()
        spawn.assert_not_called()
        self.assertEqual(summary["restarted"], 0)
        self.assertFalse(any(row.get("event") == "owner_restarted_by_watchdog"
                             for row in self._journal(folder)))

    def test_one_run_failure_does_not_stop_other_runs(self):
        self._run("aaa-failing")
        self._run("bbb-working")

        def ensure(run_id, *, reason):
            if run_id == "aaa-failing":
                raise RuntimeError("simulated custody failure")
            return {"live": True, "state": "live", "pid": 7}

        with patch.object(orc, "_ensure_continuation_owner", side_effect=ensure):
            summary = orc.watchdog_tick()
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["restarted"], 1)
        self.assertIn("simulated custody failure",
                      json.dumps(summary["details"]))

    def test_second_instance_exits_immediately_with_its_own_lock(self):
        lock_path = self.root / orc.WATCHDOG_LOCK_FILE
        stream = lock_path.open("a+")
        self.addCleanup(stream.close)
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        output = io.StringIO()
        with patch.object(orc.sys, "stdout", output):
            result = orc.watchdog(once=True)
        self.assertEqual(result, 0)
        self.assertIn("another instance", output.getvalue())

    def test_warns_when_clis_are_absent_from_path(self):
        output = io.StringIO()
        with patch.object(orc.shutil, "which", return_value=None), \
                patch.object(orc.sys, "stdout", output):
            result = orc.watchdog(once=True)
        self.assertEqual(result, 0)
        self.assertIn("restarted owners will not be able to dispatch; "
                      "re-run install_wsl.py", output.getvalue())

    def test_expected_cli_list_warns_for_each_missing_name(self):
        def which(name, path=None):
            return "/x/opencode" if name == "opencode" else None

        output = io.StringIO()
        with patch.dict(orc.os.environ,
                        {"ABDULLAH_WATCHDOG_EXPECTED_CLIS":
                         "opencode claude"}), \
                patch.object(orc.shutil, "which", side_effect=which), \
                patch.object(orc.sys, "stdout", output):
            result = orc.watchdog(once=True)
        self.assertEqual(result, 0)
        lines = output.getvalue().splitlines()
        warnings = [line for line in lines if line.startswith("watchdog: warning:")]
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("claude", warnings[0])
        self.assertNotIn("opencode", warnings[0])


if __name__ == "__main__":
    unittest.main()
