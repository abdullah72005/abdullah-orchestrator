"""Batch 02 correction 1: corrupt-checkout recovery needs independent proof."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class CorruptLeaseRecoveryProof(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _registry(self, payload: bytes):
        identity = orc.checkout_identity(self.project)
        path = orc._lease_path(identity["key"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return identity, path

    def _bound_lease(self, identity, run_id, lease_id="gen-1"):
        return {"run_id": run_id, "lease_id": lease_id,
                "project": identity["path"], "checkout_key": identity["key"],
                "inode": identity["inode"]}

    def _write_run(self, run_id, identity, *, status="complete", lease=True):
        folder = orc.run_path(run_id)
        folder.mkdir(parents=True, exist_ok=True)
        state = {"id": run_id, "status": status, "phase": "verify",
                 "project": identity["path"], "active_job": None,
                 "active_check": None}
        if lease:
            state["project_lease"] = self._bound_lease(identity, run_id)
        orc.atomic_json(folder / "state.json", state)
        return folder, state

    def _assert_no_backup(self):
        recovered = orc.leases_root() / "recovered"
        self.assertFalse(recovered.is_dir() and any(recovered.iterdir()),
                         "a refused recovery must not create a backup")

    def test_corrupt_registry_without_independent_owner_proof_refuses(self):
        payload = b'{"run_id": "unknown-owner", "lease_id":'
        identity, path = self._registry(payload)

        # The acknowledgement is mandatory but is never ownership proof.  The
        # named owner has no directory, no state and no durable identity.
        with self.assertRaises(orc.CheckoutRecoveryBlocked) as caught:
            orc.checkout_recover(self.project, "ghost-owner-01",
                                 "orphan", "reviewed and acknowledged")
        self.assertEqual(caught.exception.reason, "owners_not_proven_stopped")
        self.assertIn("ghost-owner-01", caught.exception.owners)
        self.assertIn("no readable state", str(caught.exception))
        self.assertEqual(path.read_bytes(), payload,
                         "refused recovery must leave exact registry bytes")
        self._assert_no_backup()

    def test_known_inactive_owner_on_the_checkout_can_recover(self):
        payload = b'{"run_id": "known-owner", "lease_id":'
        identity, path = self._registry(payload)
        owner_id = "known-dead-01"
        folder, _state = self._write_run(owner_id, identity, status="complete")

        result = orc.checkout_recover(self.project, owner_id, "orphan",
                                      "final state and no process survive")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["lease_state"], "invalid")
        self.assertIn(owner_id, result["owners"])
        self.assertEqual(result["owner_lock"], "held")
        self.assertFalse(path.exists())
        backup = Path(result["backup"])
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), payload)
        self.assertEqual(os.stat(backup).st_mode & 0o777, 0o600)
        audit = [json.loads(line) for line in
                 Path(result["audit"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(audit[-1]["registry_sha256"],
                         hashlib.sha256(payload).hexdigest())
        self.assertEqual(audit[-1]["owner_lock"], "held")
        self.assertIn(owner_id, audit[-1]["owners"])
        self.assertTrue(folder.is_dir())

    def test_competing_live_owner_refuses_and_preserves_bytes(self):
        payload = b'{"run_id": "known-owner", "lease_id":'
        identity, path = self._registry(payload)
        self._write_run("known-dead-01", identity, status="complete")
        self._write_run("competing-live-01", identity, status="running")

        with self.assertRaises(orc.CheckoutRecoveryBlocked) as caught:
            orc.checkout_recover(self.project, "known-dead-01", "orphan",
                                 "only checked the named owner")
        self.assertEqual(caught.exception.reason, "owners_not_proven_stopped")
        self.assertIn("competing-live-01", caught.exception.owners)
        self.assertIn("not final", str(caught.exception))
        self.assertEqual(path.read_bytes(), payload)
        self._assert_no_backup()

    def test_unreadable_sibling_owner_state_is_not_treated_as_absent(self):
        payload = b'{"run_id": "known-owner", "lease_id":'
        identity, path = self._registry(payload)
        self._write_run("known-dead-01", identity, status="complete")
        # Durable lease history names this owner; its state then becomes
        # unreadable.  That is uncertain-as-live, not absent evidence.
        orc._append_lease_audit(identity, {
            "action": "lease_acquired", "at": orc.now(),
            "run_id": "unreadable-owner-01", "project": identity["path"],
            "inode": identity["inode"], "lease_id": "gen-1"})
        broken = orc.run_path("unreadable-owner-01")
        broken.mkdir(parents=True, exist_ok=True)
        (broken / "state.json").write_text("{truncated", encoding="utf-8")

        with self.assertRaises(orc.CheckoutRecoveryBlocked) as caught:
            orc.checkout_recover(self.project, "known-dead-01", "orphan",
                                 "acknowledged")
        self.assertEqual(caught.exception.reason, "owners_not_proven_stopped")
        self.assertIn("unreadable-owner-01", caught.exception.owners)
        self.assertIn("unreadable or corrupt", str(caught.exception))
        self.assertEqual(path.read_bytes(), payload)
        self._assert_no_backup()

    def test_changed_registry_generation_refuses_and_keeps_bytes(self):
        payload = b'{"run_id": "known-owner", "lease_id":'
        identity, path = self._registry(payload)
        self._write_run("known-dead-01", identity, status="complete")
        replacement = json.dumps({
            "run_id": "new-owner-01", "lease_id": "gen-2",
            "project": identity["path"], "checkout_key": identity["key"],
            "inode": identity["inode"], "status": "active"}).encode()
        real_evidence = orc._checkout_recovery_evidence

        def changed_generation(scan_identity, owner_id):
            evidence = real_evidence(scan_identity, owner_id)
            # Another writer advances the registry after the first observation
            # and before the removal step.
            path.write_bytes(replacement)
            return evidence

        with patch.object(orc, "_checkout_recovery_evidence",
                          side_effect=changed_generation):
            with self.assertRaises(orc.CheckoutRecoveryBlocked) as caught:
                orc.checkout_recover(self.project, "known-dead-01", "orphan",
                                     "acknowledged")
        self.assertEqual(caught.exception.reason, "registry_changed")
        self.assertEqual(path.read_bytes(), replacement,
                         "the newer registry bytes must stay intact")
        self._assert_no_backup()

    def test_dead_identity_from_durable_history_proves_absent_state(self):
        payload = b'{"run_id": "known-owner", "lease_id":'
        identity, path = self._registry(payload)
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(0.2)"])
        stat = orc.process_stat(proc.pid)
        proc.wait(timeout=5)
        self.assertIsNotNone(stat)
        dead = {"pid": proc.pid, "pid_start": stat["starttime"],
                "boot_id": orc._boot_identity()}
        self.assertFalse(orc._identity_alive(dead))
        orc._append_lease_audit(identity, {
            "action": "lease_acquired", "at": orc.now(),
            "run_id": "audit-only-01", "project": identity["path"],
            "inode": identity["inode"], "lease_id": "gen-1",
            "owner_identity": dead})
        self.assertFalse(orc.run_path("audit-only-01").exists())

        result = orc.checkout_recover(self.project, "audit-only-01",
                                      "orphan", "dead recorded identity")
        self.assertTrue(result["ok"], result)
        self.assertIn("audit-only-01", result["owners"])
        self.assertEqual(result["owner_lock"], "absent")
        self.assertFalse(path.exists())
        self.assertEqual(Path(result["backup"]).read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
