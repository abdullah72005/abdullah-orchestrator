"""B04-R01: a selected name's ancestry is validated before it is admitted.

Git keeps a tracked path in its selection even after the worktree path was
replaced by a symlinked parent directory. If only the leaf is inspected, an
allowed-looking selected name (``linked-parent/file``) canonicalizes onto
ignored content (``ignored-dir/file``) and is later opened by its canonical
path, so the anchored no-follow checks apply to the new ancestry instead of the
selected one. These regressions create the parent link *before* the scan and
prove that such names are excluded, that an escaping parent cannot project
out-of-root content, and that ordinary source, eligible internal leaf links and
the read-only worker view are preserved.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
import test_b03_r01_projection_content as content_tests

orc = baseline.orc


def _git(project, *args):
    subprocess.run(["git", "-C", str(project), *args], check=True,
                   capture_output=True)


def make_ancestry_project(root, *, ignored_parent=True, escape_parent=True):
    """A checkout whose selected ancestry is replaced by links after commit.

    ``linked-parent`` and ``escape-parent`` are committed as real directories,
    then replaced with symlinks before any scan. Git still selects the tracked
    paths inside them, which is exactly the pre-existing-link hazard. Each
    hazard is optional so a test proves one path without the other aborting the
    build first.
    """
    project = root / "ancestry-project"
    project.mkdir()
    _git(project, "init", "-q")
    _git(project, "config", "user.email", "test@example.com")
    _git(project, "config", "user.name", "Test")
    (project / ".gitignore").write_text("ignored-dir/\n*.log\n",
                                        encoding="utf-8")
    (project / "ignored-dir").mkdir()
    (project / "ignored-dir" / "HARMLESS-IGNORED.txt").write_text(
        "HARMLESS-IGNORED-CONTENT\n", encoding="utf-8")
    (project / "src").mkdir()
    (project / "src" / "app.py").write_text(
        "def handler():\n    return 'SAFE-CODE'\n", encoding="utf-8")
    tracked = [".gitignore", "src"]
    if ignored_parent:
        (project / "linked-parent").mkdir()
        (project / "linked-parent" / "HARMLESS-IGNORED.txt").write_text(
            "TRACKED-PLACEHOLDER\n", encoding="utf-8")
        tracked.append("linked-parent")
    if escape_parent:
        (project / "escape-parent").mkdir()
        (project / "escape-parent" / "tracked.py").write_text(
            "ESCAPE-PLACEHOLDER\n", encoding="utf-8")
        tracked.append("escape-parent")
    _git(project, "add", *tracked)
    _git(project, "commit", "-qm", "baseline")
    # Recreate the selected ancestry as links *before* the scan: the tracked
    # names remain in Git's selection, but the worktree path now resolves off
    # the reviewed ancestry.
    if ignored_parent:
        shutil.rmtree(project / "linked-parent")
        (project / "linked-parent").symlink_to(
            project / "ignored-dir", target_is_directory=True)
    if escape_parent:
        outside = root / "outside"
        outside.mkdir()
        (outside / "tracked.py").write_text(
            "OUTSIDE-SECRET-DO-NOT-COPY\n", encoding="utf-8")
        shutil.rmtree(project / "escape-parent")
        (project / "escape-parent").symlink_to(
            outside, target_is_directory=True)
    # An untracked-unignored eligible leaf link to selected source.
    (project / "internal-link.py").symlink_to(project / "src" / "app.py")
    return project


def _view_contents(view):
    for path in Path(view).rglob("*"):
        if path.is_file() and not path.is_symlink():
            yield path, path.read_text(encoding="utf-8", errors="replace")


class SelectedAncestryBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _build(self, name="projection", **kwargs):
        self.project = make_ancestry_project(self.root, **kwargs)
        return orc.build_source_bound_projection(
            self.project, self.root / name, evidence_packet=False)

    def test_parent_link_to_ignored_directory_is_not_laundered(self):
        result = self._build(escape_parent=False)
        self.assertTrue(result["ok"], result)
        view = Path(result["root"])
        manifest = json.loads(
            (view / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        relative = "linked-parent/HARMLESS-IGNORED.txt"
        self.assertNotIn(relative, manifest["files"])
        self.assertFalse((view / "linked-parent").exists())
        self.assertFalse((view / "ignored-dir").exists())
        self.assertGreaterEqual(manifest["excluded"]["unsafe_link_count"], 1)
        # The ignored bytes are nowhere in the built view, under any name.
        leaked = [str(path.relative_to(view))
                  for path, text in _view_contents(view)
                  if "HARMLESS-IGNORED-CONTENT" in text]
        self.assertEqual(leaked, [])

    def test_parent_link_escaping_the_root_is_not_projected(self):
        result = self._build("escaping", ignored_parent=False)
        self.assertTrue(result["ok"], result)
        view = Path(result["root"])
        manifest = json.loads(
            (view / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                encoding="utf-8"))
        self.assertNotIn("escape-parent/tracked.py", manifest["files"])
        self.assertFalse((view / "escape-parent").exists())
        leaked = [name for path, text in _view_contents(view)
                  if "OUTSIDE-SECRET-DO-NOT-COPY" in text]
        self.assertEqual(leaked, [])

    def test_ordinary_source_and_eligible_leaf_link_are_preserved(self):
        result = self._build("preserved", ignored_parent=False,
                             escape_parent=False)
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
        self.assertIn("src/app.py", manifest["files"])
        self.assertIn("internal-link.py", manifest["files"])

    def test_a_parent_swapped_after_the_scan_is_still_refused(self):
        outside = self.root / "swap-target"
        outside.mkdir()
        (outside / "app.py").write_text(
            "OUTSIDE-SWAP=do-not-copy\n", encoding="utf-8")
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
            result = self._build("swapped", ignored_parent=False,
                                 escape_parent=False)
        self.assertFalse(result["ok"])
        self.assertIn("cannot build read projection", result["blocker"])
        self.assertIn("changed after the read scan", result["blocker"])
        self.assertFalse((self.root / "swapped").exists())


class ReadOnlyWorkerAncestrySmokeTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.project = content_tests.make_git_project(self.root)
        self.state["project"] = str(self.project)
        orc.save(self.rundir, self.state)
        self.probe = self.root / "adapter-probe.json"
        binary = self.root / "adapter-bin" / "opencode"
        binary.parent.mkdir()
        binary.write_text(content_tests.FAKE_ADAPTER, encoding="utf-8")
        binary.chmod(0o755)
        self.env_patch = patch.dict(os.environ, {
            "PATH": str(binary.parent) + ":" + os.environ["PATH"],
            "B03_PROBE": str(self.probe)})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    tearDown = baseline.ControlTests.tearDown

    def test_ordinary_read_only_worker_still_sees_the_allowed_view(self):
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
