"""Batch 01 correction 1/2: signal identity and corrupt lease custody."""
from __future__ import annotations

import json
import hashlib
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def _stat(pid, start, *, ppid=1, pgrp=None, session=None, state="S"):
    return {"pid": pid, "comm": f"p{pid}", "state": state, "ppid": ppid,
            "pgrp": pid if pgrp is None else pgrp,
            "session": pid if session is None else session,
            "starttime": start}


class SignalIdentityCustody(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown
    def test_pid_reassignment_between_enumeration_and_signal_rounds(self):
        # Enumeration sees the owned identities.  A reused PID must be skipped
        # both before SIGTERM and before the SIGKILL round, and the proof must
        # not claim a live owned execution was stopped.
        table = {
            5001: _stat(5001, 100, pgrp=5001, session=5001),
            5002: _stat(5002, 200, ppid=5001, pgrp=5001, session=5001),
            5003: _stat(5003, 300, ppid=5001, pgrp=5001, session=5001),
            5004: _stat(5004, 400, ppid=5001, pgrp=5001, session=5001),
        }
        state = {"b_reassigned": False}
        calls = []

        def fake_all():
            return [dict(stat) for stat in table.values()]

        def fake_stat(pid):
            pid = int(pid)
            if pid == 5002:
                # Reused between enumeration and the first signal round.
                return _stat(5002, 999, ppid=1, pgrp=999, session=999)
            if pid == 5003 and state["b_reassigned"]:
                # Reused after SIGTERM, before the SIGKILL round.
                return _stat(5003, 999, ppid=1, pgrp=999, session=999)
            stat = table.get(pid)
            return dict(stat) if stat else None

        def fake_kill(pid, sig):
            calls.append((int(pid), int(sig)))
            if pid == 5001:
                table.pop(5001, None)
            elif pid == 5003 and sig == signal.SIGTERM:
                state["b_reassigned"] = True
            elif pid == 5004 and sig == signal.SIGKILL:
                table.pop(5004, None)
            # 5002 is a replacement: it must never be signalled.

        def fake_signal(identity, sig, **_kwargs):
            fake_kill(identity["pid"], sig)
            return "signalled"

        job = {"pid": 5001, "pid_start": 100, "pgid": 5001, "sid": 5001,
               "boot_id": orc._boot_identity()}
        with patch.object(orc, "_all_process_stats", side_effect=fake_all), \
                patch.object(orc, "process_stat", side_effect=fake_stat), \
                patch.object(orc, "_deliver_verified_signal",
                             side_effect=fake_signal):
            result = orc.terminate_identity(job, grace=0.2)

        self.assertNotIn((5002, signal.SIGTERM), calls)
        self.assertNotIn((5002, signal.SIGKILL), calls)
        self.assertNotIn((5003, signal.SIGKILL), calls)
        self.assertIn((5001, signal.SIGTERM), calls)
        self.assertIn((5003, signal.SIGTERM), calls)
        self.assertIn((5004, signal.SIGKILL), calls)
        self.assertFalse(result["stopped"], result)
        self.assertEqual(result["method"], "identity_uncertain")
        self.assertEqual(result["reason"], "target_replaced")
        self.assertIn(5002, result["replaced"])
        self.assertIn(5003, result["replaced"])
        self.assertEqual(result["remaining"], [])
        self.assertNotIn(5002, result["signalled"])
        kill_rounds = [item for item in result["rounds"]
                       if item["signal"] == signal.SIGKILL]
        self.assertTrue(kill_rounds)
        self.assertNotIn(5002, kill_rounds[-1]["signalled"])
        self.assertNotIn(5003, kill_rounds[-1]["signalled"])
        # The replacement processes are still alive and untouched.
        self.assertEqual(fake_stat(5002)["starttime"], 999)
        self.assertEqual(fake_stat(5003)["starttime"], 999)

    def test_lost_leader_and_ambiguous_identity_are_never_signalled(self):
        calls = []
        # The recorded leader is gone; a same-session member is not proof that
        # the member belongs to this run.
        orphan_table = {6002: _stat(6002, 200, ppid=1, pgrp=6001, session=6001)}
        job = {"pid": 6001, "pid_start": 100, "pgid": 6001, "sid": 6001,
               "boot_id": orc._boot_identity()}
        with patch.object(orc, "_all_process_stats",
                          side_effect=lambda: [dict(s) for s in orphan_table.values()]), \
                patch.object(orc, "process_stat",
                             side_effect=lambda pid: dict(orphan_table[int(pid)])
                             if int(pid) in orphan_table else None), \
                patch.object(orc.os, "kill",
                             side_effect=lambda pid, sig: calls.append((pid, sig))):
            lost = orc.terminate_identity(job, grace=0.2)
        self.assertEqual(calls, [])
        self.assertFalse(lost["stopped"])
        self.assertEqual(lost["method"], "identity_unverified")
        self.assertIn(lost["reason"], {"owner_not_verified", "unverified_pid"})

        # Same PID, different start time: the replacement is ambiguous and is
        # left untouched.
        reused_table = {6001: _stat(6001, 999, pgrp=6001, session=6001)}
        with patch.object(orc, "_all_process_stats",
                          side_effect=lambda: [dict(s) for s in reused_table.values()]), \
                patch.object(orc, "process_stat",
                             side_effect=lambda pid: dict(reused_table[int(pid)])
                             if int(pid) in reused_table else None), \
                patch.object(orc.os, "kill",
                             side_effect=lambda pid, sig: calls.append((pid, sig))):
            ambiguous = orc.terminate_identity(job, grace=0.2)
        self.assertEqual(calls, [])
        self.assertFalse(ambiguous["stopped"])
        self.assertEqual(ambiguous["method"], "identity_unverified")
        self.assertEqual(ambiguous["reason"], "pid_reused")
        self.assertIn(6001, reused_table)

    def test_marker_only_survivor_reconciles_after_it_is_gone(self):
        run_id = "markeronly-run01"
        folder = orc.run_path(run_id)
        folder.mkdir(parents=True)
        state = dict(self.state)
        state.update(id=run_id, status="uncertain", active_job=None,
                      active_check=None,
                      pause_reason="marked run process survived interruption")
        orc.save(folder, state)
        with patch.object(orc, "_state_containment_survivors",
                          return_value=[{"pid": 424242, "starttime": 1}]):
            with self.assertRaisesRegex(RuntimeError, "marked run process"):
                orc.reconcile_run(run_id)
        self.assertEqual(orc.read_json(folder / "state.json")["status"],
                         "uncertain")

        # Positive proof: the marker-only survivor is gone.  Reconcile must
        # clear the uncertainty without inventing a job/check identity.
        result = orc.reconcile_run(run_id)
        self.assertTrue(result["ok"])
        saved = orc.read_json(folder / "state.json")
        self.assertEqual(saved["status"], "paused")
        self.assertEqual(saved["reconciliations"][-1]["mode"],
                         "marker_only_absent_identity")
        self.assertIn("no marked process remains",
                      saved["reconciliations"][-1]["result"])

    def test_guard_cleanup_stops_an_owned_disposable_child(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                start_new_session=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait(timeout=5)))
        result = orc._terminate_session_children(proc.pid, grace=2)
        proc.wait(timeout=5)
        self.assertIsNotNone(proc.poll())
        self.assertTrue(result["clean"], result)
        self.assertIn(proc.pid, result["tracked"])
        self.assertEqual(result["remaining"], [])
        self.assertEqual(result["replaced"], [])


class LeaseRegistryCustody(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown
    def _registry(self, payload: bytes):
        identity = orc.checkout_identity(self.project)
        path = orc._lease_path(identity["key"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return identity, path

    def _valid_record(self, identity, run_id="test-run00", lease_id="gen-1",
                      status="active"):
        return {"run_id": run_id, "lease_id": lease_id,
                "project": identity["path"], "checkout_key": identity["key"],
                "inode": identity["inode"], "status": status,
                "owner_pid": os.getpid(), "created_at": orc.now()}

    def test_corrupt_registry_refuses_acquisition_remount_and_admission(self):
        payload = b'{"run_id": "stale-owner", "lease_id": "gen-1",'
        identity, path = self._registry(payload)
        state = dict(self.state)
        state["project_lease"] = self._valid_record(identity)
        with patch.object(orc, "find_checkout_conflicts", return_value=[]):
            with self.assertRaises(orc.CheckoutOwnedError) as caught:
                orc.acquire_checkout_lease(self.project, "test-run00")
            self.assertEqual(caught.exception.state, "invalid")
            self.assertEqual(path.read_bytes(), payload,
                             "a corrupt record must never be overwritten")
            with self.assertRaises(orc.CheckoutOwnedError) as caught:
                orc.ensure_checkout_lease(state)
            self.assertEqual(caught.exception.state, "invalid")
            self.assertEqual(path.read_bytes(), payload)
            preview = orc.checkout_conflict(self.state)
        self.assertEqual(preview["kind"], "invalid")
        self.assertIn("checkout-recover", preview["resolution"])
        status = orc.checkout_status(self.project)
        self.assertEqual(status["lease_state"], "invalid")
        self.assertIsNone(status["lease"])

        # Remount/rebind must preserve the uncertain occupant rather than
        # silently writing over it.
        old_identity = {"key": "old-key-" + os.urandom(4).hex(),
                        "path": identity["path"], "inode": identity["inode"]}
        old_path = orc._lease_path(old_identity["key"])
        old_path.parent.mkdir(parents=True, exist_ok=True)
        old_path.write_bytes(json.dumps(
            self._valid_record(old_identity)).encode())
        lease = {"run_id": "test-run00", "lease_id": "gen-1",
                 "checkout_key": old_identity["key"],
                 "project": identity["path"], "inode": identity["inode"]}
        with self.assertRaises(orc.CheckoutOwnedError) as caught:
            orc._rebind_checkout_lease(state, identity, lease)
        self.assertEqual(caught.exception.state, "invalid")
        self.assertEqual(path.read_bytes(), payload)
        self.assertTrue(old_path.is_file())

        # A directory at the record path is unreadable, never "missing".
        path.unlink()
        path.mkdir()
        with patch.object(orc, "find_checkout_conflicts", return_value=[]):
            with self.assertRaises(orc.CheckoutOwnedError) as caught:
                orc.acquire_checkout_lease(self.project, "test-run00")
            self.assertEqual(caught.exception.state, "unreadable")
        self.assertTrue(path.is_dir())

    def test_backup_first_recovery_requires_proof_and_preserves_bytes(self):
        payload = b'{"run_id": "test-run00", "lease_id":'
        identity, path = self._registry(payload)
        owner_id = "recover-final"
        owner_dir = orc.run_path(owner_id)
        owner_dir.mkdir(parents=True)
        owner_state = dict(self.state)
        owner_state.update(id=owner_id, status="complete", active_job=None,
                           active_check=None, project=str(self.project))
        orc.atomic_json(owner_dir / "state.json", owner_state)

        # An unreadable owner state refuses even with corrupt registry bytes.
        owner_state_path = owner_dir / "state.json"
        owner_state_path.write_text("{truncated", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "unreadable or corrupt"):
            orc.checkout_recover(self.project, owner_id, "orphan", "checked")
        self.assertEqual(path.read_bytes(), payload)

        orc.atomic_json(owner_state_path, owner_state)
        result = orc.checkout_recover(self.project, owner_id, "orphan",
                                      "inspected final state and no process")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["lease_state"], "invalid")
        self.assertFalse(path.exists())
        backup = Path(result["backup"])
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), payload)
        self.assertEqual(os.stat(backup).st_mode & 0o777, 0o600)
        self.assertTrue(Path(result["audit"]).is_file())
        audit = [json.loads(line) for line in
                 Path(result["audit"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(audit[-1]["registry_sha256"],
                         hashlib.sha256(payload).hexdigest())

    def test_concurrent_owner_and_stale_generation_are_refused(self):
        identity, path = self._registry(b"")
        record = self._valid_record(identity, run_id="other-owner",
                                    lease_id="other-gen")
        orc.atomic_json(path, record)
        with self.assertRaisesRegex(RuntimeError, "Registry owner"):
            orc.checkout_recover(self.project, "test-run00", "reason", "ack")
        self.assertEqual(orc.read_json(path)["run_id"], "other-owner")

        state = dict(self.state)
        state["project_lease"] = self._valid_record(identity, lease_id="gen-1")
        orc.atomic_json(path, self._valid_record(identity, lease_id="gen-2"))
        with patch.object(orc, "find_checkout_conflicts", return_value=[]):
            with self.assertRaises(orc.CheckoutOwnedError) as caught:
                orc.acquire_checkout_lease(self.project, "test-run00",
                                           lease_id="gen-1")
        self.assertEqual(caught.exception.state, "generation_changed")
        self.assertEqual(orc.read_json(path)["lease_id"], "gen-2")

        stale_lease = dict(state["project_lease"])
        new_identity = {"key": "new-key-" + os.urandom(4).hex(),
                        "path": identity["path"], "inode": "42:999"}
        with self.assertRaises(orc.CheckoutOwnedError) as caught:
            orc._rebind_checkout_lease(state, new_identity, stale_lease)
        self.assertEqual(caught.exception.state, "generation_changed")
        self.assertEqual(orc.read_json(path)["lease_id"], "gen-2")
        self.assertFalse(orc._lease_path(new_identity["key"]).exists())


if __name__ == "__main__":
    unittest.main()
