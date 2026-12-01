"""Workstream 2: process identity, checkout ownership and durable storage."""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def _mode(path):
    return os.stat(path).st_mode & 0o7777


class ProcessIdentityCustody(unittest.TestCase):
    setUp = baseline.ControlTests.setUp

    def _sleep(self, code="import time; time.sleep(30)", env=None):
        return subprocess.Popen([sys.executable, "-c", code],
                                start_new_session=True, env=env)

    def _stop(self, proc):
        try:
            proc.kill()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def test_legacy_pid_without_start_time_is_never_signalled(self):
        proc = self._sleep()
        self.addCleanup(self._stop, proc)
        job = {"pid": proc.pid, "pgid": proc.pid, "sid": proc.pid}
        with patch.object(orc, "_signal_members") as signal_members:
            result = orc.terminate_identity(job, grace=0.2)
        signal_members.assert_not_called()
        self.assertFalse(result["stopped"])
        self.assertEqual(result["method"], "identity_unverified")
        self.assertIn(result["reason"], {"unverified_pid", "owner_not_verified"})
        self.assertIsNone(proc.poll(), "an unverified legacy PID must be untouched")

    def test_boot_change_is_not_alive_and_matching_boot_is_verified(self):
        proc = self._sleep()
        self.addCleanup(self._stop, proc)
        identity = orc.process_identity(proc.pid)
        self.assertTrue(identity.get("boot_id"))
        other_boot = dict(identity, boot_id="00000000-0000-0000-0000-000000000000")
        liveness = orc.job_liveness(other_boot)
        self.assertIs(liveness["alive"], False)
        self.assertEqual(liveness["reason"], "boot_changed")
        self.assertIs(orc.job_liveness(identity)["alive"], True)
        verification = orc._ownership_verification(identity)
        self.assertTrue(verification["verified"])
        result = orc.terminate_identity(identity, grace=2)
        self.assertTrue(result["stopped"])
        self.assertEqual(result["method"], "sigterm_sigkill")
        self.assertIn(proc.pid, result["signalled"])

    def test_marker_only_survivor_is_not_signalled_without_corroboration(self):
        marker = "ws2-marker-" + os.urandom(4).hex()
        env = {**os.environ, "ABDULLAH_JOB_ID": marker,
               "ABDULLAH_RUN_ID": "ws2-run-" + os.urandom(4).hex()}
        proc = self._sleep(env=env)
        self.addCleanup(self._stop, proc)
        stat = orc.process_stat(proc.pid)
        self.assertIsNotNone(stat)
        owner = {"id": "unrelated", "status": "running"}
        with patch.object(orc, "_signal_members") as signal_members:
            result = orc._contain_processes([stat], owner=owner, evidence=[])
        signal_members.assert_not_called()
        self.assertFalse(result["clean"])
        self.assertEqual(result["uncorroborated"], [proc.pid])
        self.assertIsNone(proc.poll(), "a marker-only survivor must be untouched")
        # Exact recorded identity (PID + start time) corroborates the same PID.
        result = orc._contain_processes(
            [stat], owner=owner,
            evidence=[{"pid": proc.pid, "pid_start": stat["starttime"]}])
        self.assertTrue(result["clean"], result)
        proc.wait(timeout=5)

    def test_nested_same_thread_run_lock_fails_fast(self):
        with orc.exclusive(self.rundir):
            with self.assertRaisesRegex(RuntimeError, "nested lock acquisition"):
                with orc.exclusive(self.rundir):
                    pass
        # A clean exit releases the key so the lock is reusable.
        with orc.exclusive(self.rundir):
            pass

    def test_lease_lock_contention_is_typed_and_bounded(self):
        errors = []

        def contender():
            try:
                with orc._lease_lock("ws2-contended", wait=0.2):
                    errors.append("acquired")
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        with orc._lease_lock("ws2-contended"):
            started = time.monotonic()
            thread = threading.Thread(target=contender)
            thread.start()
            thread.join(timeout=10)
            elapsed = time.monotonic() - started
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], orc.LeaseLockTimeout)
        self.assertEqual(errors[0].reason, "lease_lock_timeout")
        self.assertTrue(errors[0].retryable)
        self.assertLess(elapsed, 3.0)


class CheckoutOwnershipCustody(unittest.TestCase):
    setUp = baseline.ControlTests.setUp

    def test_adopt_run_reloads_and_keeps_a_concurrent_amendment(self):
        folder, state = orc.load("test-run00")
        stale = copy.deepcopy(state)
        orc.amend_run("test-run00", "concurrent requirement survives adoption",
                      kind="requirement")
        real_load = orc.load
        calls = {"count": 0}

        def stale_first(run_id):
            if calls["count"] == 0:
                calls["count"] += 1
                return folder, copy.deepcopy(stale)
            return real_load(run_id)

        with patch.object(orc, "load", side_effect=stale_first):
            result = orc.adopt_run("test-run00")
        self.assertTrue(result["ok"])
        saved = orc.read_json(folder / "state.json")
        self.assertIn("concurrent requirement survives adoption",
                      json.dumps(saved.get("amendments")))
        lease = saved["project_lease"]
        identity = orc.checkout_identity(self.project)
        self.assertEqual(lease["checkout_key"], identity["key"])
        self.assertEqual(lease["run_id"], "test-run00")
        record = orc._lease_record(identity["key"])
        self.assertEqual(record["run_id"], "test-run00")
        self.assertEqual(record["status"], "active")
        self.assertGreaterEqual(saved["generation"], 2)

    def test_remount_rebind_requires_stable_inode_and_exclusive_owner(self):
        identity = orc.checkout_identity(self.project)
        lease = {"run_id": "test-run00", "lease_id": "lease-1",
                 "checkout_key": "old-key", "project": identity["path"],
                 "inode": "41:999"}
        orc.atomic_json(orc._lease_path("old-key"),
                        {"run_id": "test-run00", "lease_id": "lease-1",
                         "checkout_key": "old-key", "inode": "41:999",
                         "project": identity["path"], "status": "active"})
        state = {"id": "test-run00", "project": identity["path"],
                 "status": "running", "project_lease": copy.deepcopy(lease)}
        new_identity = {"key": identity["key"], "path": identity["path"],
                        "inode": "42:999"}
        with patch.object(orc, "_state_containment_survivors", return_value=[]), \
                patch.object(orc, "find_checkout_conflicts", return_value=[]):
            allowed, reason = orc._device_only_rebind_allowed(
                state, new_identity, lease)
            self.assertTrue(allowed, reason)
            changed_inode = dict(new_identity, inode="42:1000")
            allowed, _reason = orc._device_only_rebind_allowed(
                state, changed_inode, lease)
            self.assertFalse(allowed)
            allowed, _reason = orc._device_only_rebind_allowed(
                state, dict(new_identity, path=str(self.root / "elsewhere")), lease)
            self.assertFalse(allowed)
            record = orc._rebind_checkout_lease(state, new_identity, lease)
        self.assertEqual(record["checkout_key"], identity["key"])
        self.assertEqual(record["rebound_from_key"], "old-key")
        self.assertFalse(orc._lease_path("old-key").exists())
        self.assertEqual(orc._lease_record(identity["key"])["run_id"], "test-run00")


class DurableStateCustody(unittest.TestCase):
    setUp = baseline.ControlTests.setUp

    def test_corrupt_state_is_visible_in_list_runs(self):
        (self.rundir / "state.json").write_text('{"id": "test-run00",',
                                                encoding="utf-8")
        listing = orc.list_runs()
        entry = next(item for item in listing["runs"]
                     if item["run_id"] == "test-run00")
        self.assertTrue(entry["corrupt"])
        self.assertIn("error", entry)
        self.assertTrue(entry["error"])

    def test_non_object_state_is_visible_in_list_runs(self):
        (self.rundir / "state.json").write_text("[]", encoding="utf-8")
        listing = orc.list_runs()
        entry = next(item for item in listing["runs"]
                     if item["run_id"] == "test-run00")
        self.assertTrue(entry["corrupt"])
        self.assertIn("not a JSON object", entry["error"])

    def test_previous_generation_recovery_blocks_dispatch_until_adopted(self):
        second = dict(self.state)
        second["status"] = "running"
        orc.save(self.rundir, second)
        current = orc.read_json(self.rundir / "state.json")
        previous = orc.read_json(self.rundir / orc.STATE_GENERATION_FILE)
        self.assertEqual(previous["generation"], current["generation"] - 1)
        (self.rundir / "state.json").write_text("{truncated", encoding="utf-8")
        with patch.object(orc, "call_model",
                          side_effect=AssertionError("no dispatch during recovery")):
            folder, recovered = orc.load("test-run00")
            self.assertTrue(recovered["recovery_required"])
            self.assertEqual(recovered["generation"], previous["generation"])
            with self.assertRaisesRegex(RuntimeError, "recovered"):
                orc.advance(folder, recovered, self.cfg)
            blocked = orc.stage_run("test-run00")
        self.assertFalse(blocked["ok"])
        self.assertIn("adopt", blocked["error"])
        self.assertTrue(list(self.rundir.glob("state.corrupt-*.json")))
        orc.adopt_run("test-run00")
        saved = orc.read_json(self.rundir / "state.json")
        self.assertFalse(saved.get("recovery_required"))
        self.assertTrue(saved["generation_recovery"]["ownership_reestablished_at"])
        self.assertEqual(saved["project_lease"]["run_id"], "test-run00")

    def test_concurrent_journal_writers_produce_exact_lines(self):
        writers, per_writer = 6, 10

        def write(index):
            for item in range(per_writer):
                orc.journal_event(self.rundir, self.state, "ws2_concurrent",
                                  writer=index, item=item)

        threads = [threading.Thread(target=write, args=(index,))
                   for index in range(writers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        lines = (self.rundir / orc.JOURNAL_FILE).read_text(
            encoding="utf-8").splitlines()
        matching = [json.loads(line) for line in lines
                    if json.loads(line).get("event") == "ws2_concurrent"]
        self.assertEqual(len(matching), writers * per_writer)
        for record in matching:
            self.assertIn(record["writer"], range(writers))
            self.assertIn(record["item"], range(per_writer))

    def test_failed_atomic_write_leaves_no_temporary_file(self):
        target_dir = self.root / "atomic-leak"
        target = target_dir / "state.json"
        with patch.object(orc.json, "dump", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                orc.atomic_json(target, {"value": 1})
        self.assertFalse(target.exists())
        self.assertEqual(list(target_dir.glob(".state-*")), [])

    def test_state_journal_and_previous_generation_modes_are_restrictive(self):
        orc.save(self.rundir, self.state)
        orc.journal_event(self.rundir, self.state, "ws2_mode_probe")
        self.assertEqual(_mode(self.rundir), 0o700)
        for name in ("state.json", orc.STATE_GENERATION_FILE, orc.JOURNAL_FILE):
            self.assertEqual(_mode(self.rundir / name), 0o600, name)

    def test_lease_audit_file_mode_is_restrictive(self):
        identity = orc.checkout_identity(self.project)
        path = Path(orc._append_lease_audit(identity, {"action": "probe"}))
        self.assertEqual(_mode(path), 0o600)

    def test_migration_backup_file_mode_is_restrictive(self):
        cfg = orc.read_json(orc.HERE / "config.example.json")
        architect = cfg["architect"]["codex"]
        routes = {"architect": {"provider": "codex",
                                "model": architect["model"],
                                "effort": architect["effort"],
                                "billing": architect["auth"]}}
        for role in ("explorer", "implementer", "reviewer"):
            routes[role] = cfg["workers"][role]
        self.state["status"] = "blocked"
        self.state["schema_version"] = 1
        orc.save(self.rundir, self.state)
        result = orc.migrate_run("test-run00", str(self.root / "backups"), routes)
        backup = Path(result["backup"])
        self.assertTrue(backup.is_file())
        self.assertEqual(_mode(backup), 0o600)


class WorktreeCustody(unittest.TestCase):
    setUp = baseline.ControlTests.setUp

    def _base_head(self):
        return orc.git(self.project, ["rev-parse", "HEAD"]).decode().strip()

    def test_worktree_removal_never_prunes_an_unrelated_registration(self):
        base = self._base_head()
        other = self.root / "unrelated-worktree"
        orc.create_writer_worktree(self.project, other, base)
        self.addCleanup(orc._git_worktree_remove, self.project, other)
        missing = self.root / "never-created-worktree"
        orc._git_worktree_remove(self.project, missing)
        registered = [path.resolve() for path in
                      orc._git_worktree_registrations(self.project)]
        self.assertIn(other.resolve(), registered)

    def test_missing_but_registered_worktree_is_removed_by_its_own_record(self):
        base = self._base_head()
        lane = self.root / "owned-lane-worktree"
        orc.create_writer_worktree(self.project, lane, base)
        shutil.rmtree(lane)
        self.assertIn(lane.resolve(),
                      [path.resolve() for path in
                       orc._git_worktree_registrations(self.project)])
        orc._git_worktree_remove(self.project, lane)
        self.assertNotIn(lane.resolve(),
                         [path.resolve() for path in
                          orc._git_worktree_registrations(self.project)])

    def test_dirty_lane_worktree_is_preserved(self):
        base = self._base_head()
        lane_root = orc._parallel_batch_dir(self.rundir, 0)
        dirty = orc.create_writer_worktree(self.project, lane_root / "a" / "worktree", base)
        clean = orc.create_writer_worktree(self.project, lane_root / "b" / "worktree", base)
        self.addCleanup(orc._git_worktree_remove, self.project, dirty)
        self.addCleanup(orc._git_worktree_remove, self.project, clean)
        dirty_sha = orc._checkout_content_sha(dirty)
        clean_sha = orc._checkout_content_sha(clean)
        (dirty / "unaccounted.py").write_text("value = 1\n", encoding="utf-8")
        state = copy.deepcopy(self.state)
        state["plan_version"] = "plan-ws2"
        state["parallel_writers"] = {"lanes": {}}
        lanes = {
            "a": {"status": "complete", "worktree": str(dirty),
                  "lane_dir": str(dirty.parent), "final_sha": dirty_sha,
                  "changed_paths": ["app.py"]},
            "b": {"status": "complete", "worktree": str(clean),
                  "lane_dir": str(clean.parent), "final_sha": clean_sha,
                  "changed_paths": ["app.py"]},
        }
        integration = {"after_sha": "integrated-sha", "writers": ["a", "b"]}
        orc._finalize_parallel_integration(
            self.rundir, state, self.cfg, self.project, 0,
            {"writers": [{"id": "a"}, {"id": "b"}]}, lanes, integration, base,
            time.monotonic(), time.monotonic(), None, "integration-job")
        self.assertTrue(lanes["a"].get("worktree_preserved"))
        self.assertIn("changed", lanes["a"]["worktree_blocker"])
        self.assertTrue(dirty.exists())
        self.assertTrue((dirty / "unaccounted.py").exists())
        self.assertTrue(lanes["b"].get("worktree_removed"))
        self.assertFalse(clean.exists())
        journal = [item for item in orc.journal_tail(self.rundir, limit=50)
                   if item.get("event") == "worktree_preserved"]
        self.assertTrue(journal)
        self.assertEqual(journal[-1]["writer"], "a")

    def test_missing_but_registered_lane_slot_is_recoverable(self):
        lane_dir = orc._parallel_batch_dir(self.rundir, 0) / "lane"
        lane_dir.mkdir(parents=True)
        state = {"parallel_writers": {"lanes": {
            "a": {"status": "running", "batch_index": 0,
                  "lane_dir": str(lane_dir)}}}}
        problems = orc._reconcile_parallel_lane_processes(self.rundir, state)
        self.assertEqual(problems, [])
        lane = state["parallel_writers"]["lanes"]["a"]
        self.assertEqual(lane["status"], "interrupted")
        self.assertTrue(lane.get("recovery_note"))


if __name__ == "__main__":
    unittest.main()
