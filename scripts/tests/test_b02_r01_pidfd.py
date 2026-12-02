"""Batch 02 correction 1: signal delivery must be anchored to process identity."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def _stat(pid, start, *, ppid=1, pgrp=None, session=None, state="S"):
    return {"pid": pid, "comm": f"p{pid}", "state": state, "ppid": ppid,
            "pgrp": pid if pgrp is None else pgrp,
            "session": pid if session is None else session,
            "starttime": start}


class PidfdSignalCustody(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _sleep(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait(timeout=5)))
        return proc

    def test_owned_child_is_signalled_through_a_pidfd_handle(self):
        proc = self._sleep()
        identity = orc.process_identity(proc.pid)
        self.assertTrue(identity)
        status = orc._deliver_verified_signal(identity, signal.SIGTERM)
        self.assertEqual(status, "signalled")
        self.assertIsNotNone(proc.wait(timeout=5))

    def test_descendant_identity_is_captured_with_its_start_time(self):
        table = {
            7001: _stat(7001, 100, pgrp=7001, session=7001),
            7002: _stat(7002, 200, ppid=7001, pgrp=7001, session=7001),
            7003: _stat(7003, 300, ppid=7002, pgrp=7001, session=7001),
        }
        scans = []

        def fake_all():
            scans.append(True)
            return [dict(stat) for stat in table.values()]

        with patch.object(orc, "_all_process_stats", side_effect=fake_all):
            identities = orc._descendant_identities(7001)
        self.assertEqual(scans, [True], "descendants must come from one scan")
        self.assertEqual(
            sorted((item["pid"], item["pid_start"]) for item in identities),
            [(7002, 200), (7003, 300)])

    def test_reassignment_during_descendant_capture_is_never_signalled(self):
        table = {
            7001: _stat(7001, 100, pgrp=7001, session=7001),
            7002: _stat(7002, 200, ppid=7001, pgrp=7001, session=7001),
        }
        delivered = []

        def fake_all():
            # The capture still sees the original descendant identity.
            return [dict(stat) for stat in table.values()]

        def fake_stat(pid):
            pid = int(pid)
            if pid == 7002:
                # By the time the first signal is attempted this PID belongs
                # to an unrelated process.
                return _stat(7002, 999, ppid=1, pgrp=999, session=999)
            stat = table.get(pid)
            return dict(stat) if stat else None

        def fake_deliver(identity, sig, **_kwargs):
            delivered.append((int(identity["pid"]), int(sig)))
            if int(identity["pid"]) == 7001:
                table.pop(7001, None)
            return "signalled"

        job = {"pid": 7001, "pid_start": 100, "pgid": 7001, "sid": 7001,
               "boot_id": orc._boot_identity()}
        with patch.object(orc, "_all_process_stats", side_effect=fake_all), \
                patch.object(orc, "process_stat", side_effect=fake_stat), \
                patch.object(orc, "_deliver_verified_signal",
                             side_effect=fake_deliver):
            result = orc.terminate_identity(job, grace=0.2)
        self.assertNotIn(7002, [pid for pid, _sig in delivered])
        self.assertNotIn(7002, result["signalled"])
        self.assertIn(7002, result["replaced"])
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["method"], "identity_uncertain")
        self.assertEqual(result["reason"], "target_replaced")

    def test_reassignment_between_handle_open_and_send_is_refused(self):
        identity = {"pid": 7101, "pid_start": 100}
        observed = {"opens": 0, "sends": 0, "closes": 0}

        def fake_stat(pid):
            observed["opens"] += 1
            # The handle was opened for the original process, but /proc now
            # reports a different start time (PID reused in the narrow window).
            return _stat(int(pid), 999, pgrp=999, session=999)

        def fake_send(_pid, _sig, _fd):
            observed["sends"] += 1

        def fake_close(_fd):
            observed["closes"] += 1

        with patch.object(orc, "_open_process_handle",
                          return_value=(4242, None)), \
                patch.object(orc, "process_stat", side_effect=fake_stat), \
                patch.object(orc, "_send_signal_handle", side_effect=fake_send), \
                patch.object(orc, "_close_process_handle", side_effect=fake_close):
            status = orc._deliver_verified_signal(identity, signal.SIGTERM)
        self.assertEqual(status, "replaced")
        self.assertEqual(observed["sends"], 0,
                         "a reassigned target must never be signalled")
        self.assertEqual(observed["closes"], 1,
                         "the handle must be closed on every path")

    def test_signal_is_delivered_through_the_handle_not_the_numeric_pid(self):
        identity = {"pid": 7201, "pid_start": 100}
        sends = []

        def fake_send(pid, sig, fd):
            sends.append((pid, int(sig), fd))

        with patch.object(orc, "_open_process_handle",
                          return_value=(777, None)), \
                patch.object(orc, "process_stat",
                             side_effect=lambda pid: _stat(int(pid), 100)), \
                patch.object(orc, "_send_signal_handle", side_effect=fake_send), \
                patch.object(orc, "_close_process_handle"), \
                patch.object(orc.os, "kill",
                             side_effect=AssertionError("raw kill used")):
            status = orc._deliver_verified_signal(identity, signal.SIGTERM)
        self.assertEqual(status, "signalled")
        self.assertEqual(sends, [(7201, signal.SIGTERM, 777)])

    def test_missing_pidfd_and_unproven_custody_refuses_to_signal(self):
        identity = {"pid": 7301, "pid_start": 100}
        with patch.object(orc, "_open_process_handle",
                          return_value=(None, "unavailable")), \
                patch.object(orc, "process_stat",
                             side_effect=lambda pid: _stat(int(pid), 100)), \
                patch.object(orc.os, "kill",
                             side_effect=AssertionError("raw kill used")):
            status = orc._deliver_verified_signal(identity, signal.SIGTERM)
        self.assertEqual(status, "identity_uncertain")

    def test_missing_pidfd_allows_only_retained_child_custody(self):
        identity = {"pid": 7401, "pid_start": 100}
        kills = []
        with patch.object(orc, "_open_process_handle",
                          return_value=(None, "unavailable")), \
                patch.object(orc, "process_stat",
                             side_effect=lambda pid: _stat(int(pid), 100)), \
                patch.object(orc.os, "kill",
                             side_effect=lambda pid, sig: kills.append(
                                 (int(pid), int(sig)))):
            status = orc._deliver_verified_signal(
                identity, signal.SIGTERM, custody="retained_child")
        self.assertEqual(status, "signalled")
        self.assertEqual(kills, [(7401, signal.SIGTERM)])

    def test_permission_error_is_not_proof_the_target_vanished(self):
        identity = {"pid": 7501, "pid_start": 100}
        with patch.object(orc, "_open_process_handle",
                          return_value=(888, None)), \
                patch.object(orc, "process_stat",
                             side_effect=lambda pid: _stat(int(pid), 100)), \
                patch.object(orc, "_send_signal_handle",
                             side_effect=PermissionError("not permitted")), \
                patch.object(orc, "_close_process_handle"):
            status = orc._deliver_verified_signal(identity, signal.SIGTERM)
        self.assertEqual(status, "denied")

    def test_denied_signal_keeps_run_uncertain_and_process_reachable(self):
        proc = self._sleep()
        identity = orc.process_identity(proc.pid)
        job = {"id": "denied-check", **identity}
        with patch.object(orc, "_deliver_verified_signal",
                          return_value="denied"):
            result = orc.terminate_identity(job, grace=0.2)
        self.assertFalse(result["stopped"], result)
        self.assertIn(proc.pid, result["denied"])
        self.assertEqual(result["reason"], "signal_denied")
        self.assertIsNone(proc.poll(),
                          "a denied signal must leave the target untouched")
        inspection = orc.inspect_execution(job, run_id="denied-run",
                                           include_run=False)
        self.assertFalse(inspection["stopped"],
                         "a denied target must not unlock a runnable stage")

    def test_reassignment_between_signal_rounds_is_never_signalled(self):
        table = {
            7601: _stat(7601, 100, pgrp=7601, session=7601),
            7602: _stat(7602, 200, ppid=7601, pgrp=7601, session=7601),
        }
        state = {"reassigned": False}
        delivered = []

        def fake_stat(pid):
            pid = int(pid)
            if pid == 7602 and state["reassigned"]:
                return _stat(7602, 999, ppid=1, pgrp=999, session=999)
            stat = table.get(pid)
            return dict(stat) if stat else None

        def fake_deliver(identity, sig, **_kwargs):
            pid = int(identity["pid"])
            delivered.append((pid, int(sig)))
            if pid == 7601 and sig == signal.SIGTERM:
                table.pop(7601, None)
            elif pid == 7602 and sig == signal.SIGTERM:
                # Reused after SIGTERM, before the SIGKILL round.
                state["reassigned"] = True
            return "signalled"

        job = {"pid": 7601, "pid_start": 100, "pgid": 7601, "sid": 7601,
               "boot_id": orc._boot_identity()}
        with patch.object(orc, "_all_process_stats",
                          side_effect=lambda: [dict(s)
                                               for s in table.values()]), \
                patch.object(orc, "process_stat", side_effect=fake_stat), \
                patch.object(orc, "_deliver_verified_signal",
                             side_effect=fake_deliver):
            result = orc.terminate_identity(job, grace=0.2)
        self.assertNotIn((7602, signal.SIGKILL), delivered)
        self.assertIn(7602, result["replaced"])
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["method"], "identity_uncertain")
        self.assertEqual(result["reason"], "target_replaced")

    def test_terminate_pids_routes_through_the_custody_boundary(self):
        stats = [_stat(7701, 100), _stat(7702, 200)]
        with patch.object(orc, "_deliver_verified_signal",
                          return_value="denied") as deliver, \
                patch.object(orc, "_identity_alive", return_value=True):
            result = orc._terminate_pids(stats, grace=0.1)
        self.assertEqual(deliver.call_count, len(stats) * 2)
        self.assertFalse(result["clean"])
        self.assertEqual(sorted(item["pid"] for item in result["denied"]),
                         [7701, 7702])
        self.assertEqual(sorted(item["pid"] for item in result["remaining"]),
                         [7701, 7702])


if __name__ == "__main__":
    unittest.main()
