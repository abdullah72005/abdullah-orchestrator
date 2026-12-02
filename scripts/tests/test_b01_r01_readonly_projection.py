"""B01-R01: read-only roles see a source-bound projection, not the checkout.

The native OpenCode permission contract defines read/glob/grep resources as
search expressions/patterns, not canonical filesystem paths. These regressions
therefore assert the actual files a read-only worker can reach through the
spawned cwd and the real dispatch boundary, using a fake adapter and harmless
fixtures.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def write_review_packet(project, name="packet-1", *, run_id=None, batch_index=0):
    """Write one supervisor-owned, digest-verified review evidence packet."""
    packet_root = project / ".git" / orc.REVIEW_PROJECTION_DIR / name
    packet_root.mkdir(parents=True, exist_ok=True)
    contents = {"README.md": "# Review evidence\n"}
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


class ProjectionFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        (self.project / "src").mkdir(parents=True)
        (self.project / "docs").mkdir()
        (self.project / "templates").mkdir()
        (self.project / "src" / "app.py").write_text(
            "def handler():\n    return 'SAFE-CODE'\n", encoding="utf-8")
        (self.project / "docs" / "guide.md").write_text(
            "Permanent documentation\n", encoding="utf-8")
        (self.project / "templates" / "prompt.txt").write_text(
            "safe template\n", encoding="utf-8")
        (self.project / ".env.example").write_text(
            "TOKEN=replace-me\n", encoding="utf-8")
        (self.project / ".env").write_text(
            "SECRET_TOKEN=live-secret-value\n", encoding="utf-8")
        (self.project / "config.env.production").write_text(
            "SECRET_TOKEN=production-secret\n", encoding="utf-8")
        (self.project / "src" / "nested.env").write_text(
            "SECRET_TOKEN=nested-secret\n", encoding="utf-8")
        self.outside = self.root / "outside-secret.txt"
        self.outside.write_text("OUTSIDE-TOKEN=do-not-leak\n", encoding="utf-8")
        (self.project / "safe-link.txt").symlink_to(self.outside)
        (self.project / "internal-link.py").symlink_to(
            self.project / "src" / "app.py")
        write_review_packet(self.project)
        self.destination = self.root / "projection"


class SourceBoundProjectionTests(ProjectionFixture):
    def test_projection_keeps_safe_source_and_evidence_only(self):
        for role in ("explorer", "reviewer"):
            with self.subTest(role=role):
                destination = self.root / f"projection-{role}"
                result = orc.read_only_worker_projection(
                    role, self.project, destination)
                self.assertTrue(result["ok"], result)
                root = Path(result["root"])
                self.assertFalse(root.resolve().is_relative_to(
                    self.project.resolve()))
                self.assertEqual(
                    (root / "src" / "app.py").read_text(encoding="utf-8"),
                    "def handler():\n    return 'SAFE-CODE'\n")
                self.assertTrue((root / "docs" / "guide.md").is_file())
                self.assertTrue((root / "templates" / "prompt.txt").is_file())
                # Safe templates stay readable; secrets and escaping links do
                # not exist anywhere in the projection.
                self.assertTrue((root / ".env.example").is_file())
                self.assertFalse((root / ".env").exists())
                self.assertFalse((root / "config.env.production").exists())
                self.assertFalse((root / "src" / "nested.env").exists())
                self.assertFalse((root / "safe-link.txt").exists())
                self.assertFalse((root / "safe-link.txt").is_symlink())
                self.assertTrue((root / "internal-link.py").is_file())
                self.assertTrue((root / ".git" / "abdullah-review" / "packet-1"
                                 / "manifest.json").is_file())
                for path in root.rglob("*"):
                    if path.is_file():
                        text = path.read_text(encoding="utf-8", errors="replace")
                        self.assertNotIn("SECRET_TOKEN", text, path)
                        self.assertNotIn("OUTSIDE-TOKEN", text, path)
                manifest = (root / orc.READ_ONLY_PROJECTION_MANIFEST).read_text(
                    encoding="utf-8")
                self.assertNotIn("live-secret-value", manifest)
                self.assertNotIn("production-secret", manifest)
                self.assertNotIn("nested-secret", manifest)
                self.assertNotIn('"src/nested.env"', manifest)

    def test_projection_refuses_in_checkout_or_unowned_destinations(self):
        inside = orc.build_source_bound_projection(
            self.project, self.project / ".projection")
        self.assertFalse(inside["ok"])
        self.assertIn("outside the live checkout", inside["blocker"])

        unowned = self.root / "not-owned"
        unowned.mkdir()
        (unowned / "keep.txt").write_text("keep", encoding="utf-8")
        refused = orc.build_source_bound_projection(self.project, unowned)
        self.assertFalse(refused["ok"])
        self.assertIn("not supervisor-owned", refused["blocker"])
        self.assertEqual((unowned / "keep.txt").read_text(), "keep")

    def test_projection_preflight_blocks_a_missing_checkout(self):
        self.assertIsNotNone(orc.source_bound_projection_blocker(None))
        self.assertIsNone(orc.source_bound_projection_blocker(self.project))
        self.assertFalse(orc.read_only_worker_projection(
            "implementer", self.project, self.root / "nope")["ok"])


class FallbackProjectionPreflightTests(unittest.TestCase):
    def test_non_opencode_route_still_requires_the_projection(self):
        case = baseline.ControlTests("runTest")
        case.setUp()
        try:
            case.state["model_routes"] = {
                "reviewer": {"provider": "codex", "model": "host/model",
                             "effort": "high", "billing": "subscription"}}
            preflight = orc.permission_preflight(
                case.state, case.cfg, None, plan={}, scope="all")
        finally:
            case.tearDown()
            case.doCleanups()
        self.assertFalse(preflight["ok"])
        self.assertTrue(any(item.get("kind") == "read_projection"
                            and item.get("role") == "reviewer"
                            for item in preflight["missing"]), preflight)


class FakeNativeAdapter:
    """Minimal stand-in for OpenCode read/glob/grep under its actual scope.

    Tools resolve relative to the child cwd, refuse anything that canonicalizes
    outside it (``external_directory: deny``), and never expose a secret-named
    path even if a caller guesses one.
    """

    def __init__(self, cwd):
        self.cwd = Path(cwd).resolve()

    def _path(self, relative):
        candidate = (self.cwd / relative).resolve(strict=False)
        if candidate != self.cwd and not candidate.is_relative_to(self.cwd):
            raise PermissionError(f"outside the worker root: {relative}")
        parts = Path(relative).parts
        if any(orc._secret_read_name(part) for part in parts):
            raise PermissionError(f"secret path denied: {relative}")
        return candidate

    def read(self, relative):
        return self._path(relative).read_text(encoding="utf-8")

    def glob(self, pattern):
        return sorted(path.relative_to(self.cwd).as_posix()
                      for path in self.cwd.glob(pattern) if path.is_file())

    def grep(self, marker):
        hits = []
        for path in sorted(self.cwd.rglob("*")):
            if not path.is_file():
                continue
            if marker in path.read_text(encoding="utf-8", errors="replace"):
                hits.append(path.relative_to(self.cwd).as_posix())
        return hits


class ProjectionAdapterSemanticsTests(ProjectionFixture):
    def test_both_read_only_roles_keep_useful_tools_and_no_secrets(self):
        for role in ("explorer", "reviewer"):
            with self.subTest(role=role):
                result = orc.read_only_worker_projection(
                    role, self.project, self.root / f"adapter-{role}")
                self.assertTrue(result["ok"], result)
                adapter = FakeNativeAdapter(result["root"])
                self.assertIn("SAFE-CODE", adapter.read("src/app.py"))
                self.assertIn("src/app.py", adapter.glob("**/*.py"))
                self.assertIn("src/app.py", adapter.grep("SAFE-CODE"))
                self.assertIn("templates/prompt.txt", adapter.glob("**/*.txt"))
                self.assertEqual(adapter.grep("SECRET_TOKEN"), [])
                self.assertEqual(adapter.grep("OUTSIDE-TOKEN"), [])
                with self.assertRaises(PermissionError):
                    adapter.read(".env")
                with self.assertRaises(PermissionError):
                    adapter.read("../outside-secret.txt")
                self.assertNotIn("safe-link.txt", adapter.glob("**/*"))


FAKE_ADAPTER = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
probe_path = pathlib.Path(os.environ["FAKE_ADAPTER_PROBE"])
args = sys.argv[1:]
if "--version" in args:
    print("1.18.35")
    sys.exit(0)
cwd = pathlib.Path.cwd()
def is_secret(name):
    return ((name.endswith(".env") or ".env." in name)
            and not name.endswith(".env.example"))
def contents(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
probe = {
    "cwd": str(cwd),
    "app": contents(pathlib.Path("src/app.py")),
    "glob": sorted(p.relative_to(cwd).as_posix() for p in cwd.glob("**/*.py")
                   if p.is_file()),
    "grep": [p.relative_to(cwd).as_posix() for p in cwd.rglob("*")
             if p.is_file() and "SAFE-CODE" in contents(p)],
    "secret_hits": [p.relative_to(cwd).as_posix() for p in cwd.rglob("*")
                    if p.is_file() and ("SECRET_TOKEN" in contents(p)
                                        or "OUTSIDE-TOKEN" in contents(p))],
    "secret_paths": sorted(p.relative_to(cwd).as_posix() for p in cwd.rglob("*")
                           if is_secret(p.name)),
    "template": pathlib.Path(".env.example").is_file(),
    "review": pathlib.Path(".git/abdullah-review/packet-1/manifest.json").is_file(),
    "prompt_uses_cwd": str(cwd) in (args[-1] if args else ""),
    "prompt_uses_live_project": os.environ.get("FAKE_LIVE_PROJECT", "") in (
        args[-1] if args else ""),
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


class ProjectionDispatchBoundaryTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        src = self.project / "src"
        src.mkdir()
        (src / "app.py").write_text(
            "def handler():\n    return 'SAFE-CODE'\n", encoding="utf-8")
        (self.project / ".env.example").write_text(
            "TOKEN=replace-me\n", encoding="utf-8")
        (self.project / ".env").write_text(
            "SECRET_TOKEN=live-secret-value\n", encoding="utf-8")
        (self.project / "config.env.production").write_text(
            "SECRET_TOKEN=production-secret\n", encoding="utf-8")
        (src / "nested.env").write_text(
            "SECRET_TOKEN=nested-secret\n", encoding="utf-8")
        self.outside = self.root / "outside-secret.txt"
        self.outside.write_text("OUTSIDE-TOKEN=do-not-leak\n", encoding="utf-8")
        self.state["review_projection"] = write_review_packet(
            self.project, run_id=self.state["id"],
            batch_index=self.state["batch_index"])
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

    def test_dispatch_cwd_is_the_projection_for_both_read_only_roles(self):
        for role in ("explorer", "reviewer"):
            with self.subTest(role=role):
                report, job = orc.call_model(
                    self.rundir, self.state, self.cfg, role, role,
                    f"Inspect {self.project}", self.project)
                self.assertEqual(report["status"], "complete")
                probe = json.loads(self.probe.read_text(encoding="utf-8"))
                cwd = Path(probe["cwd"])
                self.assertFalse(cwd.resolve().is_relative_to(
                    self.project.resolve()))
                self.assertIn("SAFE-CODE", probe["app"])
                self.assertIn("src/app.py", probe["glob"])
                self.assertIn("src/app.py", probe["grep"])
                self.assertTrue(probe["template"])
                # Only a Reviewer receives the current review evidence packet.
                self.assertEqual(probe["review"], role == "reviewer")
                self.assertEqual(probe["secret_hits"], [])
                self.assertEqual(probe["secret_paths"], [])
                self.assertFalse(probe["prompt_uses_live_project"])
                self.assertTrue(probe["prompt_uses_cwd"])
                self.assertEqual(Path(job["read_projection"]["root"]), cwd)


if __name__ == "__main__":
    unittest.main()
