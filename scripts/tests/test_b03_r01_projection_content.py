"""B03-R01: the read-only projection authorizes contents, not just names.

A name selected by Git is not a content authorization. These regressions use
harmless Git-ignored and allowed fixtures to prove that a dereferenced link is
copied only when its real target is itself in the same selection, that the
copy is re-opened with each directory component anchored and the leaf
no-follow, and that only the one digest-verified review evidence packet chosen
for the attempt and role is projected. A stale or out-of-scope packet and a
post-scan symlink/parent swap are never projected.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def _git(project, *args):
    subprocess.run(["git", "-C", str(project), *args], check=True,
                   capture_output=True)


def write_review_packet(project, name="packet-1", *, run_id="run-fixture",
                        batch_index=0, contents=None):
    """Write one supervisor-owned, digest-verified review evidence packet."""
    packet_root = project / ".git" / orc.REVIEW_PROJECTION_DIR / name
    packet_root.mkdir(parents=True, exist_ok=True)
    contents = contents or {"README.md": "# Review evidence\n"}
    files = {}
    for relative, text in contents.items():
        target = packet_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        files[relative] = {
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "bytes": target.stat().st_size}
    manifest = {
        "version": 1, "generated_by": "abdullah-orchestrator",
        "run_id": run_id, "batch_index": batch_index,
        "candidate_hash": "fixture", "mode": "git_metadata",
        "root": str(packet_root), "files": files, "limitations": []}
    manifest["projection_sha256"] = orc.content_hash(manifest)
    manifest_path = packet_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True),
                             encoding="utf-8")
    return {
        "root": str(packet_root), "manifest": str(manifest_path),
        "manifest_sha256": hashlib.sha256(
            manifest_path.read_bytes()).hexdigest(),
        "projection_sha256": manifest["projection_sha256"],
        "run_id": run_id, "batch_index": batch_index,
        "candidate_hash": "fixture", "files": files}


def make_git_project(root):
    project = root / "git-project"
    project.mkdir()
    _git(project, "init", "-q")
    _git(project, "config", "user.email", "test@example.com")
    _git(project, "config", "user.name", "Test")
    (project / ".gitignore").write_text(
        "*.log\nignored-dir/\nordinary-ignored.txt\n", encoding="utf-8")
    (project / "src").mkdir()
    (project / "src" / "app.py").write_text(
        "def handler():\n    return 'SAFE-CODE'\n", encoding="utf-8")
    (project / "tracked.py").write_text("TRACKED = 1\n", encoding="utf-8")
    (project / "ordinary-ignored.txt").write_text(
        "HARMLESS-IGNORED=1\n", encoding="utf-8")
    (project / "debug.log").write_text("HARMLESS-LOG=1\n", encoding="utf-8")
    (project / "ignored-dir").mkdir()
    (project / "ignored-dir" / "note.txt").write_text(
        "HARMLESS-DIRECTORY=1\n", encoding="utf-8")
    # An allowed-looking untracked name that dereferences to ignored content,
    # and an eligible internal link to selected source.
    (project / "alias.txt").symlink_to(project / "ordinary-ignored.txt")
    (project / "internal-link.py").symlink_to(project / "src" / "app.py")
    _git(project, "add", ".gitignore", "src/app.py", "tracked.py")
    _git(project, "commit", "-qm", "baseline")
    return project


class LinkSelectionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = make_git_project(self.root)

    def _build(self, name="projection", **kwargs):
        return orc.build_source_bound_projection(
            self.project, self.root / name, **kwargs)

    def test_ignored_content_is_not_reachable_through_an_allowed_link(self):
        result = self._build(evidence_packet=False)
        self.assertTrue(result["ok"], result)
        view = Path(result["root"])
        self.assertFalse((view / "alias.txt").exists())
        self.assertFalse((view / "alias.txt").is_symlink())
        self.assertFalse((view / "ordinary-ignored.txt").exists())
        self.assertFalse((view / "debug.log").exists())
        manifest = json.loads(
            (view / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        self.assertNotIn("alias.txt", manifest["files"])
        self.assertNotIn("ordinary-ignored.txt", manifest["files"])
        self.assertGreaterEqual(
            manifest["excluded"]["unsafe_link_count"], 1)

    def test_eligible_internal_source_is_projected_exactly(self):
        result = self._build(evidence_packet=False)
        self.assertTrue(result["ok"], result)
        view = Path(result["root"])
        self.assertEqual(
            (view / "src" / "app.py").read_text(encoding="utf-8"),
            "def handler():\n    return 'SAFE-CODE'\n")
        self.assertEqual(
            (view / "internal-link.py").read_text(encoding="utf-8"),
            "def handler():\n    return 'SAFE-CODE'\n")
        self.assertFalse((view / "internal-link.py").is_symlink())
        manifest = json.loads(
            (view / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        self.assertEqual(
            set(manifest["files"]),
            {".gitignore", "src/app.py", "tracked.py", "internal-link.py"})
        self.assertEqual(manifest["evidence"], {})
        self.assertEqual(manifest["source_selection"], "git")
        self.assertIsNone(manifest["evidence_packet"])

    def test_a_link_retargeted_after_the_scan_is_refused(self):
        source = Path(os.path.realpath(self.project / "internal-link.py"))
        (self.project / "internal-link.py").unlink()
        (self.project / "internal-link.py").symlink_to(
            self.project / "tracked.py")
        with self.assertRaisesRegex(OSError, "changed after the read scan"):
            orc._open_projection_source(
                self.project, source, Path("internal-link.py"))

    def test_a_leaf_swapped_to_a_link_is_not_followed(self):
        source = Path(os.path.realpath(self.project / "src" / "app.py"))
        fd = orc._open_anchored_source(self.project, source)
        os.close(fd)
        (self.project / "src" / "app.py").unlink()
        (self.project / "src" / "app.py").symlink_to(
            self.project / "ordinary-ignored.txt")
        with self.assertRaises(OSError):
            orc._open_anchored_source(self.project, source)

    def test_a_parent_swapped_to_a_link_after_the_scan_refuses_the_copy(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "app.py").write_text(
            "OUTSIDE-CODE=do-not-copy\n", encoding="utf-8")
        real_ensure = orc._ensure_private_projection_directory
        swapped = []

        def swap_parent_once(path, root):
            if not swapped:
                swapped.append(True)
                (self.project / "src").rename(self.project / "src-real")
                (self.project / "src").symlink_to(
                    outside, target_is_directory=True)
            return real_ensure(path, root)

        with patch.object(orc, "_ensure_private_projection_directory",
                          side_effect=swap_parent_once):
            result = self._build("swapped", evidence_packet=False)
        self.assertFalse(result["ok"])
        self.assertIn("cannot build read projection", result["blocker"])
        self.assertIn("changed after the read scan", result["blocker"])
        self.assertFalse((self.root / "swapped").exists())


class EvidencePacketBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = make_git_project(self.root)
        self.stale = write_review_packet(
            self.project, "packet-old", run_id="other-run", batch_index=4,
            contents={"old.md": "STALE-EVIDENCE\n"})
        self.current = write_review_packet(
            self.project, "packet-current", run_id="run-x", batch_index=0,
            contents={"current.md": "CURRENT-EVIDENCE\n"})

    def test_only_the_named_packet_is_projected(self):
        result = orc.build_source_bound_projection(
            self.project, self.root / "projection", role="reviewer",
            evidence_packet=self.current)
        self.assertTrue(result["ok"], result)
        view = Path(result["root"])
        current_base = f".git/{orc.REVIEW_PROJECTION_DIR}/packet-current"
        stale_base = f".git/{orc.REVIEW_PROJECTION_DIR}/packet-old"
        self.assertEqual(
            (view / current_base / "current.md").read_text(encoding="utf-8"),
            "CURRENT-EVIDENCE\n")
        self.assertTrue((view / current_base / "manifest.json").is_file())
        self.assertFalse((view / stale_base).exists())
        manifest = json.loads(
            (view / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        self.assertEqual(
            set(manifest["evidence"]),
            {f"{current_base}/manifest.json", f"{current_base}/current.md"})
        self.assertEqual(manifest["evidence_packet"]["projection_sha256"],
                         self.current["projection_sha256"])
        self.assertEqual(manifest["evidence_packet"]["manifest_sha256"],
                         self.current["manifest_sha256"])

    def test_state_supplies_the_current_packet_for_the_reviewer_only(self):
        state = {"id": "run-x", "batch_index": 0,
                 "review_projection": self.current}
        reviewer = orc.read_only_worker_projection(
            "reviewer", self.project, self.root / "reviewer", state=state)
        self.assertTrue(reviewer["ok"], reviewer)
        self.assertTrue(
            (Path(reviewer["root"]) / ".git" / orc.REVIEW_PROJECTION_DIR
             / "packet-current" / "current.md").is_file())
        explorer = orc.read_only_worker_projection(
            "explorer", self.project, self.root / "explorer", state=state)
        self.assertTrue(explorer["ok"], explorer)
        manifest = json.loads(
            (Path(explorer["root"]) / orc.READ_ONLY_PROJECTION_MANIFEST)
            .read_text(encoding="utf-8"))
        self.assertEqual(manifest["evidence"], {})
        self.assertEqual(manifest["evidence_count"], 0)

    def test_a_packet_from_another_attempt_is_refused(self):
        state = {"id": "run-x", "batch_index": 3,
                 "review_projection": self.current}
        result = orc.read_only_worker_projection(
            "reviewer", self.project, self.root / "projection", state=state)
        self.assertFalse(result["ok"])
        self.assertIn("not the current attempt", result["blocker"])
        self.assertFalse((self.root / "projection").exists())

    def test_a_corrupt_state_packet_is_never_copied(self):
        (Path(self.current["root"]) / "current.md").write_text(
            "TAMPERED-EVIDENCE\n", encoding="utf-8")
        state = {"id": "run-x", "batch_index": 0,
                 "review_projection": self.current}
        result = orc.read_only_worker_projection(
            "reviewer", self.project, self.root / "projection", state=state)
        self.assertTrue(result["ok"], result)
        manifest = json.loads(
            (Path(result["root"]) / orc.READ_ONLY_PROJECTION_MANIFEST)
            .read_text(encoding="utf-8"))
        self.assertEqual(manifest["evidence"], {})
        self.assertEqual(manifest["evidence_count"], 0)
        self.assertFalse(
            (Path(result["root"]) / ".git" / orc.REVIEW_PROJECTION_DIR
             / "packet-current").exists())

    def test_ambiguous_packets_are_not_auto_projected(self):
        result = orc.build_source_bound_projection(
            self.project, self.root / "projection", evidence_packet=None)
        self.assertTrue(result["ok"], result)
        manifest = json.loads(
            (Path(result["root"]) / orc.READ_ONLY_PROJECTION_MANIFEST)
            .read_text(encoding="utf-8"))
        self.assertEqual(manifest["evidence"], {})
        self.assertEqual(manifest["evidence_count"], 0)
        self.assertGreaterEqual(
            manifest["excluded"]["stale_evidence_count"], 2)

    def test_tampered_evidence_is_refused_not_manifested(self):
        real_ensure = orc._ensure_private_projection_directory
        tampered = []

        def tamper_once(path, root):
            if not tampered:
                tampered.append(True)
                target = Path(self.current["root"]) / "current.md"
                target.write_text("TAMPERED-EVIDENCE\n", encoding="utf-8")
            return real_ensure(path, root)

        with patch.object(orc, "_ensure_private_projection_directory",
                          side_effect=tamper_once):
            result = orc.build_source_bound_projection(
                self.project, self.root / "projection", role="reviewer",
                evidence_packet=self.current)
        self.assertFalse(result["ok"])
        self.assertIn("review evidence changed after verification",
                      result["blocker"])
        self.assertFalse((self.root / "projection").exists())

    def test_evidence_is_refused_for_a_non_reviewer_role(self):
        result = orc.read_only_worker_projection(
            "explorer", self.project, self.root / "projection",
            evidence_packet=self.current)
        self.assertFalse(result["ok"])
        self.assertIn("does not apply", result["blocker"])


FAKE_ADAPTER = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
probe_path = pathlib.Path(os.environ["B03_PROBE"])
args = sys.argv[1:]
if "--version" in args:
    print("1.18.35")
    sys.exit(0)
cwd = pathlib.Path.cwd()
def contents(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
probe = {
    "cwd": str(cwd.resolve()),
    "app": contents(cwd / "src/app.py"),
    "ignored_visible": ((cwd / "ordinary-ignored.txt").exists()
                        or (cwd / "debug.log").exists()),
    "alias_visible": (cwd / "alias.txt").exists(),
    "internal": (cwd / "internal-link.py").is_file(),
}
probe_path.write_text(json.dumps(probe), encoding="utf-8")
report = {"contract_version": 2, "status": "complete", "summary": "explored",
          "files": ["src/app.py"], "tests": [], "evidence": ["src/app.py:1"],
          "unknowns": [], "blocker": ""}
print(json.dumps({"type": "text", "sessionID": "ses_b03",
                  "part": {"text": json.dumps(report)}}))
print(json.dumps({"type": "step_finish", "sessionID": "ses_b03",
                  "part": {"reason": "stop"}}))
'''


class ReadOnlyWorkerSmokeTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.project = make_git_project(self.root)
        self.state["project"] = str(self.project)
        orc.save(self.rundir, self.state)
        self.probe = self.root / "adapter-probe.json"
        binary = self.root / "adapter-bin" / "opencode"
        binary.parent.mkdir()
        binary.write_text(FAKE_ADAPTER, encoding="utf-8")
        binary.chmod(0o755)
        self.env_patch = patch.dict(os.environ, {
            "PATH": str(binary.parent) + ":" + os.environ["PATH"],
            "B03_PROBE": str(self.probe)})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    tearDown = baseline.ControlTests.tearDown

    def test_ordinary_read_only_worker_sees_only_the_authorized_view(self):
        _report, job = orc.call_model(
            self.rundir, self.state, self.cfg, "explorer", "explorer",
            "Inspect the projected source", self.project)
        probe = json.loads(self.probe.read_text(encoding="utf-8"))
        self.assertEqual(Path(probe["cwd"]),
                         Path(job["read_projection"]["root"]).resolve())
        self.assertIn("SAFE-CODE", probe["app"])
        self.assertFalse(probe["ignored_visible"])
        self.assertFalse(probe["alias_visible"])
        self.assertTrue(probe["internal"])


if __name__ == "__main__":
    unittest.main()
