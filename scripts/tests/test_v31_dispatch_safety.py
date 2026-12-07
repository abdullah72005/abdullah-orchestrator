"""v3.1 dispatch safety: explicit host, shared route/billing preflight."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
orc = baseline.orc


SECRET = "sk-v31-super-secret-value"


class DispatchSafetyTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.addCleanup(lambda: os.environ.pop("OPENAI_API_KEY", None))
        self.addCleanup(lambda: os.environ.pop("ANTHROPIC_API_KEY", None))
        bin_dir = self.root / "safety-bin"
        bin_dir.mkdir()
        fake = bin_dir / "fake-cli.py"
        fake.write_text("#!/usr/bin/env python3\n"
                        "import sys\n"
                        "print('1.18.35' if '--version' in sys.argv else "
                        "'--agent --model --format --auto --session --variant "
                        "--output-schema --output-last-message --json-schema')\n")
        fake.chmod(0o755)
        for name in ("opencode", "codex", "claude"):
            (bin_dir / name).symlink_to(fake)
        env_patch = patch.dict(os.environ, {
            "PATH": str(bin_dir) + ":" + os.environ["PATH"]})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def outlook(self):
        return [path for path in self.root.rglob("*")
                if path.is_file() and path.suffix in {".json", ".jsonl", ".log"}]

    def reset_running_state(self):
        self.state["status"] = "running"
        self.state["active_job"] = None
        self.state.pop("preflight_rejection", None)
        orc.save(self.rundir, self.state)

    def test_host_must_be_explicit_at_creation_and_resume(self):
        before = set((self.root / "runs").rglob("*")) if (self.root / "runs").exists() else set()
        for host in (None, "", "gpt", "Codex"):
            with self.subTest(host=host):
                with self.assertRaisesRegex(ValueError, "explicit controlling host"):
                    orc.create_run(project=str(self.project), goal="host safety",
                                   host=host, skip_doctor=True)
        after = set((self.root / "runs").rglob("*")) if (self.root / "runs").exists() else set()
        self.assertEqual(before, after)
        response = orc.mcp_handle({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "orchestrator_start",
                       "arguments": {"project": str(self.project), "goal": "g"}}})
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertFalse(payload["ok"])
        self.assertIn("host", payload["error"])
        self.state["host"] = "codex"
        self.state["status"] = "paused"
        orc.save(self.rundir, self.state)
        with self.assertRaisesRegex(RuntimeError, "contradicts"):
            orc.resume_run("test-run00", host="claude")

    def test_subscription_api_key_rejection_is_durable_and_secret_free(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": SECRET}):
            with self.assertRaisesRegex(RuntimeError, "preflight"):
                orc.call_model(self.rundir, self.state, self.cfg, "architect", "plan",
                               "prompt", self.project, host="claude")
        self.assertIsNone(self.state["active_job"])
        self.assertEqual(orc._usage_state(self.state)["strong_calls"], 0)
        self.assertEqual(self.state["status"], "blocked")
        rejection = self.state["preflight_rejection"]
        self.assertTrue(rejection["path"])
        self.assertFalse(any(path.name.startswith("plan-")
                             for path in (self.rundir / "jobs").glob("*")))
        for path in self.outlook():
            try:
                text = path.read_text(errors="replace")
            except OSError:
                continue
            self.assertNotIn(SECRET, text, str(path))
        # Repeated rejection creates no job or reconciliation work.
        self.reset_running_state()
        with patch.dict(os.environ, {"OPENAI_API_KEY": SECRET}):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    orc.call_model(self.rundir, self.state, self.cfg, "architect",
                                   "plan", "prompt", self.project)
        self.assertIsNone(self.state["active_job"])
        self.assertEqual(self.state["failed_jobs"], [])
        self.assertEqual(orc._usage_state(self.state)["strong_calls"], 0)
        rejections = list((self.rundir / "jobs").glob("preflight-*.json"))
        self.assertGreaterEqual(len(rejections), 2)
        # A Claude settings endpoint hazard is equally durable and spawn-free.
        self.reset_running_state()
        home = self.root / "claude-block-home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude/settings.json").write_text(json.dumps({
            "env": {"ANTHROPIC_BASE_URL": "https://" + SECRET + ".invalid"}}))
        env = {name: "" for name in orc.CLAUDE_BILLING_ENV}
        env.update({"HOME": str(home)})
        with patch.dict(os.environ, env):
            with self.assertRaisesRegex(RuntimeError, "preflight"):
                orc.call_model(self.rundir, self.state, self.cfg, "architect",
                               "plan", "prompt", self.project, host="claude")
        self.assertIsNone(self.state["active_job"])
        self.assertEqual(orc._usage_state(self.state)["strong_calls"], 0)
        self.assertFalse((self.rundir / "jobs").exists() and any(
            (self.rundir / "jobs").glob("plan-*")))
        for path in self.rundir.rglob("*"):
            if path.is_file():
                self.assertNotIn(SECRET, path.read_text(errors="replace"), str(path))

    def test_billing_env_hazards_and_runtime_rechecks_fail_closed(self):
        cases = ["CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_MANTLE",
                 "CLAUDE_CODE_USE_ANTHROPIC_AWS", "ANTHROPIC_BASE_URL",
                 "ANTHROPIC_AUTH_TOKEN"]
        for name in cases:
            with self.subTest(name=name), patch.dict(os.environ, {name: "configured"}):
                result = orc.route_preflight("architect", {
                    "provider": "claude", "model": "claude-opus-5-5",
                    "effort": "high", "billing": "subscription"}, self.cfg,
                    self.project, self.state)
                self.assertFalse(result["ok"])
                self.assertTrue(any(name in reason for reason in result["reasons"]))
        # Ambient cloud credentials without a provider selection are inert.
        home = self.root / "aws-inert-home"
        home.mkdir()
        env = {name: "" for name in orc.CLAUDE_BILLING_ENV}
        env.update({"HOME": str(home), "AWS_ACCESS_KEY_ID": "ambient",
                    "AWS_SECRET_ACCESS_KEY": "ambient", "ANTHROPIC_API_KEY": ""})
        with patch.dict(os.environ, env):
            result = orc.route_preflight("architect", {
                "provider": "claude", "model": "claude-opus-5-5",
                "effort": "high", "billing": "subscription"}, self.cfg,
                self.project, self.state)
        self.assertTrue(result["ok"], result["reasons"])
        self.assertIn("AWS_ACCESS_KEY_ID", result["observed"]["inert_cloud"])
        # A runtime environment change after doctor is rechecked at dispatch.
        route = {"provider": "codex", "model": "gpt-6.1-sol", "effort": "high",
                 "billing": "subscription"}
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            clean = orc.route_preflight("architect", route, self.cfg,
                                        self.project, self.state)
        self.assertTrue(clean["ok"])
        with patch.dict(os.environ, {"OPENAI_API_KEY": SECRET}):
            changed = orc.route_preflight("architect", route, self.cfg,
                                          self.project, self.state)
        self.assertFalse(changed["ok"])
        self.assertTrue(any("OPENAI_API_KEY" in reason
                            for reason in changed["reasons"]))

    def test_route_grants_are_required_bounded_and_releasable(self):
        route = {"provider": "opencode", "worker_provider": "opencode-zen",
                 "model": "opencode-zen/some-model", "effort": "high",
                 "billing": "api"}
        route["routing_fingerprint"] = orc.routing_fingerprint(
            route, self.cfg, project=self.project, role="implementer")
        self.state["model_routes"] = {"implementer": route}
        orc.save(self.rundir, self.state)
        self.cfg["workers"]["implementer"] = {
            "provider": "opencode-zen", "model": "opencode-zen/some-model",
            "variant": "high", "billing": "api"}
        result = orc.route_preflight("implementer", route, self.cfg,
                                     self.project, self.state)
        self.assertFalse(result["ok"])
        self.assertIn("authorize-route", " ".join(result["reasons"]))
        with self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.rundir, self.state, self.cfg, "implementer",
                           "implementer", "prompt", self.project)
        self.assertIsNone(self.state["active_job"])
        grant = {
            "id": "grant1", "role": "implementer",
            "route_sha256": orc.route_authorization_sha(route),
            "max_dispatches": 2, "used": 0, "attestation": "reviewed api endpoint",
            "actor": {"user": "tester"}, "at": orc.now()}
        self.state["route_authorizations"] = [grant]
        result = orc.route_preflight("implementer", route, self.cfg,
                                     self.project, self.state)
        self.assertTrue(result["ok"], result["reasons"])
        self.assertTrue(result["authorization"]["authorized"])
        reserved = orc.reserve_route_grant(self.state, self.rundir, "implementer", route)
        self.assertEqual(reserved["used"], 1)
        orc.release_route_grant(self.state, self.rundir, "implementer", route,
                                "launch never attempted")
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(state["route_authorizations"][0]["used"], 0)
        # Free/local routes also require an attested grant.
        home = self.root / "empty-home"
        home.mkdir()
        for billing in ("free", "local"):
            with self.subTest(billing=billing), patch.dict(os.environ, {"HOME": str(home)}):
                route = {"provider": "opencode", "worker_provider": "local",
                         "model": "local/model", "effort": "",
                         "billing": billing}
                route["routing_fingerprint"] = orc.routing_fingerprint(
                    route, self.cfg, project=self.project, role="explorer")
                result = orc.route_preflight("explorer", route, self.cfg,
                                             self.project, self.state)
                self.assertFalse(result["ok"])
                self.assertTrue(any("authorize-route" in reason
                                    for reason in result["reasons"]))

    def claude_preflight(self, extra=None, project=None):
        env = {name: "" for name in orc.CLAUDE_BILLING_ENV}
        env.update({name: "" for name in orc.INERT_CLOUD_ENV})
        env.update(extra or {})
        with patch.dict(os.environ, env):
            return orc.route_preflight(
                "architect", {"provider": "claude", "model": "claude-opus-5-5",
                              "effort": "high", "billing": "subscription"},
                self.cfg, project or self.project, self.state)

    def test_provider_managed_and_managed_settings_hazards_block_subscription(self):
        home = self.root / "claude-managed-home"
        (home / ".claude").mkdir(parents=True)
        settings = home / ".claude/settings.json"
        settings.write_text(json.dumps({"fallbackModel": ["claude-haiku-4-5"]}))
        result = self.claude_preflight(
            {"HOME": str(home),
             "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST": "1"})
        self.assertFalse(result["ok"])
        self.assertTrue(any("PROVIDER_MANAGED_BY_HOST" in reason
                            for reason in result["reasons"]))
        self.assertTrue(any("fallbackModel" in reason for reason in result["reasons"]))
        # A managed settings file with a helper is equally hazardous.
        home = self.root / "claude-clean-home"
        home.mkdir()
        managed = self.root / "managed-settings.json"
        managed.write_text(json.dumps({"apiKeyHelper": "/bin/print-secret"}))
        with patch.object(orc, "CLAUDE_MANAGED_SETTINGS_FILES", (managed,)):
            result = self.claude_preflight({"HOME": str(home)})
        self.assertFalse(result["ok"])
        self.assertTrue(any("apiKeyHelper" in reason for reason in result["reasons"]))
        self.assertNotIn("/bin/print-secret", json.dumps(result))
        # A managed drop-in is inspected even when the base file is absent.
        managed, dropins = self.managed_layout(base_present=False)
        (dropins / "10-route.json").write_text(json.dumps({
            "env": {"ANTHROPIC_BASE_URL": "https://" + SECRET + ".invalid"}}))
        result = self.managed_preflight(managed)
        self.assertFalse(result["ok"])
        reasons = " ".join(result["reasons"])
        self.assertIn("10-route.json", reasons)
        self.assertIn("ANTHROPIC_BASE_URL", reasons)
        self.assertNotIn(SECRET, json.dumps(result))
        env = {name: "" for name in orc.CLAUDE_BILLING_ENV}
        env["HOME"] = str(self.root / "dropin-home")
        (self.root / "dropin-home").mkdir()
        with patch.dict(os.environ, env), \
                patch.object(orc, "CLAUDE_MANAGED_SETTINGS_FILES", (managed,)):
            with self.assertRaisesRegex(RuntimeError, "preflight"):
                orc.call_model(self.rundir, self.state, self.cfg, "architect",
                               "plan", "prompt", self.project, host="claude")
        self.assertIsNone(self.state["active_job"])
        for path in self.rundir.rglob("*"):
            if path.is_file():
                self.assertNotIn(SECRET, path.read_text(errors="replace"), str(path))

    def managed_preflight(self, managed, extra=None):
        home = self.root / "managed-home"
        home.mkdir(exist_ok=True)
        env = {"HOME": str(home)}
        env.update(extra or {})
        with patch.object(orc, "CLAUDE_MANAGED_SETTINGS_FILES", (managed,)):
            return self.claude_preflight(env)

    def managed_layout(self, base_present=False):
        index = getattr(self, "_managed_index", 0)
        self._managed_index = index + 1
        managed = self.root / f"managed-policy-{index}" / "managed-settings.json"
        managed.parent.mkdir(parents=True)
        dropins = managed.parent / "managed-settings.d"
        dropins.mkdir()
        if base_present:
            managed.write_text(json.dumps({"apiKeyHelper": "/bin/print-secret"}))
        return managed, dropins

if __name__ == "__main__":
    unittest.main()
