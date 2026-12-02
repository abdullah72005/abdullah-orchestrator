"""B02-R01: the read-only projection excludes ignored content and proves scope.

The projection is built from the tracked/untracked-unignored source selection
plus supervisor review evidence, is private (0700) from the first filesystem
operation, and a compaction round must keep the launched adapter's cwd/PWD on
that same projection. A read-only adapter that cannot demonstrate canonical
path confinement is refused before dispatch. All fixtures are harmless.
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


def write_review_packet(project, name="packet-1", *, run_id=None, batch_index=0):
    """Write one supervisor-owned, digest-verified review evidence packet."""
    packet_root = project / ".git" / orc.REVIEW_PROJECTION_DIR / name
    packet_root.mkdir(parents=True, exist_ok=True)
    contents = {"README.md": "# Review evidence\n",
                "requirements.json": "{}\n"}
    files = {}
    for relative, text in contents.items():
        target = packet_root / relative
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
    _git(project, "add", ".gitignore", "src/app.py", "tracked.py")
    _git(project, "commit", "-qm", "baseline")
    write_review_packet(project)
    return project


class GitSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = make_git_project(self.root)

    def test_ignored_content_is_excluded_and_allowed_source_survives(self):
        result = orc.read_only_worker_projection(
            "explorer", self.project, self.root / "projection")
        self.assertTrue(result["ok"], result)
        root = Path(result["root"])
        self.assertEqual(
            (root / "src" / "app.py").read_text(encoding="utf-8"),
            "def handler():\n    return 'SAFE-CODE'\n")
        self.assertTrue((root / "tracked.py").is_file())
        self.assertTrue((root / ".gitignore").is_file())
        # Tracked + untracked-unignored is the selection; ignored content is not.
        self.assertFalse((root / "ordinary-ignored.txt").exists())
        self.assertFalse((root / "debug.log").exists())
        self.assertFalse((root / "ignored-dir").exists())
        manifest = json.loads(
            (root / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        self.assertEqual(manifest["source_selection"], "git")
        self.assertNotIn("ordinary-ignored.txt", manifest["files"])
        self.assertNotIn("debug.log", manifest["files"])
        self.assertNotIn("ignored-dir/note.txt", manifest["files"])
        self.assertEqual(manifest["role"], "explorer")

    def test_projection_root_and_contents_are_private(self):
        result = orc.read_only_worker_projection(
            "reviewer", self.project, self.root / "projection")
        self.assertTrue(result["ok"], result)
        root = Path(result["root"])
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        for path in root.rglob("*"):
            mode = path.stat().st_mode & 0o777
            if path.is_dir():
                self.assertEqual(mode, 0o700, path)
            elif path.name == orc.READ_ONLY_PROJECTION_MANIFEST:
                self.assertEqual(mode, 0o600, path)
            else:
                self.assertEqual(mode, 0o400, path)

    def test_review_evidence_is_present_and_digest_bound(self):
        result = orc.read_only_worker_projection(
            "reviewer", self.project, self.root / "projection")
        self.assertTrue(result["ok"], result)
        root = Path(result["root"])
        manifest = json.loads(
            (root / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        for name in ("manifest.json", "README.md", "requirements.json"):
            relative = f".git/{orc.REVIEW_PROJECTION_DIR}/packet-1/{name}"
            evidence = root / relative
            self.assertTrue(evidence.is_file(), relative)
            expected = hashlib.sha256(evidence.read_bytes()).hexdigest()
            self.assertEqual(manifest["evidence"][relative], expected)
        self.assertEqual(manifest["evidence_count"], 3)
        self.assertEqual(manifest["evidence_packet"]["projection_sha256"],
                         json.loads(
                             (root / ".git" / orc.REVIEW_PROJECTION_DIR
                              / "packet-1" / "manifest.json").read_text(
                                  encoding="utf-8"))["projection_sha256"])


class GitUnavailableFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "plain-project"
        self.project.mkdir()
        (self.project / ".gitignore").write_text(
            "*.log\nordinary-ignored.txt\n", encoding="utf-8")
        (self.project / "allowed.py").write_text("ALLOWED = 1\n",
                                                 encoding="utf-8")
        (self.project / "ordinary-ignored.txt").write_text(
            "HARMLESS-IGNORED=1\n", encoding="utf-8")
        (self.project / "debug.log").write_text("HARMLESS-LOG=1\n",
                                                encoding="utf-8")

    def _without_git(self):
        patcher = patch.object(orc.shutil, "which",
                               side_effect=lambda name, *a, **k: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_safe_walk_applies_ignore_rules_and_keeps_allowed_source(self):
        self._without_git()
        result = orc.read_only_worker_projection(
            "explorer", self.project, self.root / "projection")
        self.assertTrue(result["ok"], result)
        root = Path(result["root"])
        self.assertTrue((root / "allowed.py").is_file())
        self.assertFalse((root / "ordinary-ignored.txt").exists())
        self.assertFalse((root / "debug.log").exists())
        manifest = json.loads(
            (root / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        self.assertEqual(manifest["source_selection"], "walk")

    def test_unreadable_ignore_rules_fail_closed(self):
        self._without_git()
        with patch.object(orc, "_parse_ignore_file",
                          return_value=(None, "cannot read ignore rules: fixture")):
            result = orc.read_only_worker_projection(
                "explorer", self.project, self.root / "projection")
        self.assertFalse(result["ok"])
        self.assertIn("cannot read ignore rules", result["blocker"])
        self.assertFalse((self.root / "projection").exists())


class AdapterConfinementTests(unittest.TestCase):
    def test_only_a_confined_adapter_is_allowed_for_read_only_roles(self):
        self.assertIsNone(orc.read_only_adapter_boundary_blocker(
            "opencode", "reviewer"))
        self.assertIsNone(orc.read_only_adapter_boundary_blocker(
            "opencode", "explorer"))
        for adapter in ("codex", "claude", "antigravity"):
            with self.subTest(adapter=adapter):
                problem = orc.read_only_adapter_boundary_blocker(
                    adapter, "reviewer")
                self.assertIn("confinement", problem)
        # A write role is not covered by the read-only adapter gate.
        self.assertIsNone(orc.read_only_adapter_boundary_blocker(
            "codex", "implementer"))


class FallbackRefusalTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)

    tearDown = baseline.ControlTests.tearDown

    def test_preflight_blocks_an_unconfined_read_only_fallback(self):
        self.state["model_routes"] = {
            "reviewer": {"provider": "codex", "model": "host/model",
                         "effort": "high", "billing": "subscription"}}
        preflight = orc.permission_preflight(
            self.state, self.cfg, self.project, plan={}, scope="all")
        self.assertFalse(preflight["ok"])
        blocking = [item for item in preflight["missing"]
                    if item.get("kind") == "read_projection"
                    and item.get("role") == "reviewer"]
        self.assertTrue(blocking, preflight)
        self.assertIn("confinement", blocking[0]["reason"])

    def test_dispatch_refuses_before_launch_or_projection(self):
        route = {"provider": "codex", "model": "host/model", "effort": "high",
                 "billing": "subscription"}
        with self.assertRaisesRegex(RuntimeError, "read adapter boundary"):
            orc.call_model(self.rundir, self.state, self.cfg, "reviewer",
                           "reviewer", "prompt", self.project, route=route)
        self.assertIsNone(self.state["active_job"])
        self.assertEqual(self.state["completed_jobs"], [])
        self.assertEqual(self.state["failed_jobs"], [])

    def test_dispatch_context_helpers_read_back_the_projection(self):
        projection = self.root / "projection-root"
        projection.mkdir(mode=0o700)
        env = orc.dispatch_worker_env(
            {"BASE": "1"}, projection, strong=False,
            read_projection={"root": str(projection)})
        self.assertEqual(env["PWD"], str(projection.resolve()))
        self.assertEqual(orc.assert_dispatch_worker_context(
            env, projection, {"root": str(projection)}), projection.resolve())
        drifted = dict(env, PWD=str(self.project.resolve()))
        with self.assertRaisesRegex(RuntimeError, "drifted"):
            orc.assert_dispatch_worker_context(
                drifted, projection, {"root": str(projection)})


FAKE_ADAPTER = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
probe_path = pathlib.Path(os.environ["FAKE_ADAPTER_PROBE"])
args = sys.argv[1:]
if "--version" in args:
    print("1.18.35")
    sys.exit(0)
cwd = pathlib.Path.cwd()
root = pathlib.Path(os.environ["FAKE_LIVE_PROJECT"])
def contents(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
probe = {
    "cwd": str(cwd.resolve()),
    "pwd": str(pathlib.Path(os.environ.get("PWD") or cwd).resolve()),
    "cwd_inside_live_project": cwd.resolve().is_relative_to(root.resolve()),
    "app": contents(pathlib.Path("src/app.py")),
    "ignored_visible": (pathlib.Path("ordinary-ignored.txt").exists()
                        or pathlib.Path("debug.log").exists()),
    "prompt_mentions_live_project": str(root.resolve()) in (args[-1] if args else ""),
}
probe_path.write_text(json.dumps(probe), encoding="utf-8")
role = args[args.index("--agent") + 1].replace("abdullah-", "")
if role == "reviewer":
    report = {"contract_version": 2, "status": "complete", "summary": "reviewed",
              "findings": [], "evidence": ["src/app.py:1"],
              "files": ["src/app.py"], "tests": [], "unknowns": [], "blocker": ""}
else:
    report = {"contract_version": 2, "status": "complete", "summary": "explored",
              "files": ["src/app.py"], "tests": [], "evidence": ["src/app.py:1"],
              "unknowns": [], "blocker": ""}
print(json.dumps({"type": "text", "sessionID": "ses_projection",
                  "part": {"text": json.dumps(report)}}))
print(json.dumps({"type": "step_finish", "sessionID": "ses_projection",
                  "part": {"reason": "stop"}}))
'''


class CompactedDispatchBoundaryTests(unittest.TestCase):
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
            "FAKE_ADAPTER_PROBE": str(self.probe),
            "FAKE_LIVE_PROJECT": str(self.project),
        })
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    tearDown = baseline.ControlTests.tearDown

    def _prompt(self):
        return {orc.PROMPT_REQUEST_KEY: {
            "kind": "explorer",
            "context": {"goal": "Inspect the projected source",
                        "project": str(self.project)}}}

    def _assert_projection_context(self, job):
        probe = json.loads(self.probe.read_text(encoding="utf-8"))
        projection_root = Path(job["read_projection"]["root"]).resolve()
        self.assertEqual(Path(probe["cwd"]), projection_root)
        self.assertEqual(Path(probe["pwd"]), projection_root)
        self.assertFalse(probe["cwd_inside_live_project"])
        self.assertIn("SAFE-CODE", probe["app"])
        self.assertFalse(probe["ignored_visible"])
        self.assertFalse(probe["prompt_mentions_live_project"])

    def test_ordinary_launch_uses_the_projection_context(self):
        _report, job = orc.call_model(
            self.rundir, self.state, self.cfg, "explorer", "explorer",
            self._prompt(), self.project)
        self._assert_projection_context(job)

    def test_compacted_launch_keeps_the_projection_context(self):
        with patch.object(orc, "transport_space_error",
                          side_effect=["transport probe: compaction", None]):
            _report, job = orc.call_model(
                self.rundir, self.state, self.cfg, "explorer", "explorer",
                self._prompt(), self.project)
        self._assert_projection_context(job)


if __name__ == "__main__":
    unittest.main()
