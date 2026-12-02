"""v3.1 durable route grants across process boundaries and fallback consent."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
from test_v31_worker_routes import FAKE_OPENCODE
orc = baseline.orc

ORCHESTRATOR = Path(__file__).resolve().parents[1] / "orchestrator.py"


class FakeTTY:
    def isatty(self):
        return True


class GrantLedgerTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.bin_dir = self.root / "ledger-bin"
        self.bin_dir.mkdir()
        fake = self.bin_dir / "opencode"
        fake.write_text(FAKE_OPENCODE)
        fake.chmod(0o755)
        self.home = self.root / "ledger-home"
        self.home.mkdir()
        self.history = self.root / "history"
        self.env_patch = patch.dict(os.environ, {
            "PATH": str(self.bin_dir) + ":" + os.environ["PATH"],
            "HOME": str(self.home), "OPENAI_API_KEY": "",
            "ANTHROPIC_API_KEY": "", "FAKE_HISTORY": str(self.history),
            "ABDULLAH_STATE_DIR": str(self.root / "runs"),
            "ABDULLAH_CONFIG": str(self.root / "config.json")})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.addCleanup(lambda: os.environ.pop("FAKE_EXIT", None))

    def write_config(self, explorer):
        cfg = orc.read_json(orc.HERE / "config.example.json")
        cfg["workers"]["explorer"] = explorer
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        self.cfg = orc.config()
        # A rewritten config invalidates the previously adopted policy view;
        # save() re-adopts the exact bytes this fixture just wrote.
        self.state.pop("config_policy", None)
        self.state["config_sha256"] = orc.configuration_provenance().get("sha256")
        orc.save(self.rundir, self.state)
        return cfg

    def api_explorer(self, fallback=None):
        spec = {"provider": "opencode-zen",
                "model": "opencode-zen/explorer-model",
                "variant": "low", "billing": "api"}
        if fallback:
            spec["fallback"] = fallback
        return spec

    def grant(self, route, count=1, attestation="reviewed api endpoint",
              selected_route=None):
        entry = {"id": "grant-explorer", "role": "explorer",
                 "route_sha256": orc.route_authorization_sha(route),
                 "max_dispatches": count, "used": 0,
                 "attestation": attestation, "actor": {"user": "tester"},
                 "at": orc.now(), "run_id": "test-run00"}
        if selected_route:
            entry["selected_route"] = selected_route
        response = orc.register_route_grant(self.rundir, entry)
        self.state.setdefault("route_authorizations", []).append(entry)
        orc.save(self.rundir, self.state)
        return response

    def explore_env(self):
        return {**os.environ,
                "PATH": str(self.bin_dir) + ":" + os.environ["PATH"],
                "HOME": str(self.home), "FAKE_HISTORY": str(self.history),
                "ABDULLAH_STATE_DIR": str(self.root / "runs"),
                "ABDULLAH_CONFIG": str(self.root / "config.json"),
                "ABDULLAH_RUN_ID": "test-run00",
                "ABDULLAH_PARENT_JOB": "parent-job"}

    def child_explore(self):
        return subprocess.run(
            [sys.executable, str(ORCHESTRATOR), "explore", "test-run00",
             "--task", "inspect app", "--parent-job", "parent-job"],
            capture_output=True, text=True, timeout=120, check=False,
            env=self.explore_env())

    def prepare_nested_parent(self):
        self.write_config(self.api_explorer())
        route = orc.model_route(self.cfg, "codex", "explorer",
                                project=self.project)
        self.state.update(explorer_policy="on_demand", status="running",
                          phase="plan", model_routes={"explorer": route},
                          active_job={"id": "parent-job", "role": "architect",
                                      "status": "running"})
        orc.save(self.rundir, self.state)
        self.grant(route)
        stale_parent = orc.read_json(self.rundir / "state.json")
        return route, stale_parent

    def test_separate_process_nested_explorer_consumption_survives_parent_save(self):
        route, stale_parent = self.prepare_nested_parent()
        result = self.child_explore()
        self.assertEqual(result.returncode, 0, result.stderr)
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(state["route_authorizations"][0]["used"], 1)
        ledger = orc.load_grant_ledger(self.rundir, run_id="test-run00")
        self.assertEqual(len(ledger["grants"]["grant-explorer"]["reservations"]), 1)
        # A parent completion/failure saves its older in-memory snapshot.
        orc.save(self.rundir, stale_parent)
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(state["route_authorizations"][0]["used"], 1)
        self.assertEqual(state["active_job"]["id"], "parent-job")
        # The next nested request is refused before spawning.
        again = self.child_explore()
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("preflight", again.stderr)
        self.assertEqual(self.history.read_text().splitlines(), ["explorer"])

    def test_legacy_grants_need_material_binding_and_keep_consumption(self):
        route = {"provider": "opencode", "worker_provider": "opencode-zen",
                 "model": "opencode-zen/explorer-model", "effort": "low",
                 "billing": "api"}
        self.state["route_authorizations"] = [{
            "id": "legacy-grant", "role": "explorer",
            "route_sha256": orc.route_authorization_sha(route),
            "max_dispatches": 2, "used": 0, "attestation": "reviewed"}]
        orc.save(self.rundir, self.state)
        status = orc.route_authorization_status(
            self.state, "explorer", route, run_dir=self.rundir)
        self.assertFalse(status["authorized"])
        self.assertIn("material binding", status["reason"])
        with self.assertRaisesRegex(RuntimeError, "material binding"):
            orc.reserve_route_grant(
                self.state, self.rundir, "explorer", route,
                reservation_id="unbound-intent")
        # A material-bound legacy grant keeps its recorded `used` count when
        # the first durable ledger write runs.
        route = dict(route)
        route["routing_fingerprint"] = orc.routing_fingerprint(
            route, self.cfg, project=self.project, role="explorer")
        entry = {"id": "legacy-grant", "role": "explorer",
                 "route_sha256": orc.route_authorization_sha(route),
                 "max_dispatches": 2, "used": 1, "attestation": "reviewed",
                 "run_id": "test-run00"}
        self.state["route_authorizations"] = [entry]
        orc.save(self.rundir, self.state)
        status = orc.route_authorization_status(
            self.state, "explorer", route, run_dir=self.rundir)
        self.assertTrue(status["authorized"])
        reserved = orc.reserve_route_grant(
            self.state, self.rundir, "explorer", route,
            reservation_id="new-intent")
        self.assertEqual(reserved["used"], 2)
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(state["route_authorizations"][0]["used"], 2)
        with self.assertRaisesRegex(RuntimeError, "exhausted"):
            orc.reserve_route_grant(self.state, self.rundir, "explorer", route,
                                    reservation_id="third-intent")

    def test_public_authorize_route_fallback_then_dispatch_once(self):
        fallback = {"provider": "opencode-zen",
                    "model": "opencode-zen/explorer-fallback",
                    "variant": "low", "billing": "api"}
        self.write_config(self.api_explorer(fallback))
        route = orc.model_route(self.cfg, "codex", "explorer",
                                project=self.project)
        self.state.update(model_routes={"explorer": route})
        orc.save(self.rundir, self.state)
        tty = FakeTTY()
        with patch.object(orc.sys, "stdin", tty):
            granted = orc.authorize_route_run(
                "test-run00", "explorer", max_dispatches=1,
                confirmation="authorize-route:test-run00", fallback=True)
            consent = orc.approve_worker_fallback_run(
                "test-run00", "explorer",
                confirmation="approve-worker-fallback:test-run00")
        self.assertEqual(granted["selected_route"], "fallback")
        self.assertEqual(granted["grant"]["route_sha256"],
                         orc.route_authorization_sha(route["fallback_route"]))
        self.assertEqual(consent["worker_fallback_authorization"]["role"], "explorer")
        self.state = orc.read_json(self.rundir / "state.json")
        report, job = orc.call_model(
            self.rundir, self.state, self.cfg, "explorer", "explorer",
            "prompt", self.project)
        self.assertEqual(job["route"]["model"], "opencode-zen/explorer-fallback")
        self.assertEqual(self.history.read_text().splitlines(), ["explorer"])
        state = orc.read_json(self.rundir / "state.json")
        self.assertIsNone(state["worker_fallback_authorization"])
        self.assertEqual(state["route_authorizations"][-1]["used"], 1)

    def test_failed_fallback_consumes_consent_and_grant(self):
        fallback = {"provider": "opencode-zen",
                    "model": "opencode-zen/explorer-fallback",
                    "variant": "low", "billing": "api"}
        self.write_config({"provider": "opencode-go",
                           "model": "opencode-go/deepseek-v4.1-flash",
                           "variant": "low", "billing": "go",
                           "fallback": fallback})
        route = orc.model_route(self.cfg, "codex", "explorer",
                                project=self.project)
        self.state.update(model_routes={"explorer": route})
        self.grant(route["fallback_route"], selected_route="fallback")
        orc.save(self.rundir, self.state)
        with patch.object(orc.sys, "stdin", FakeTTY()):
            orc.approve_worker_fallback_run(
                "test-run00", "explorer",
                confirmation="approve-worker-fallback:test-run00")
        self.state = orc.read_json(self.rundir / "state.json")
        os.environ["FAKE_EXIT"] = "1"
        with self.assertRaises(RuntimeError):
            orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                           "explorer", "prompt", self.project)
        state = orc.read_json(self.rundir / "state.json")
        self.assertIsNone(state["worker_fallback_authorization"])
        self.assertEqual(state["route_authorizations"][-1]["used"], 1)
        os.environ.pop("FAKE_EXIT")
        report, job = orc.call_model(self.rundir, state, self.cfg, "explorer",
                                     "explorer", "prompt", self.project)
        self.assertEqual(job["route"]["billing"], "go")

    def test_fallback_without_a_usable_grant_never_falls_back(self):
        fallback = {"provider": "opencode-zen",
                    "model": "opencode-zen/explorer-fallback",
                    "variant": "low", "billing": "api"}
        self.write_config(self.api_explorer(fallback))
        route = orc.model_route(self.cfg, "codex", "explorer",
                                project=self.project)
        self.state.update(model_routes={"explorer": route})
        orc.save(self.rundir, self.state)
        # Consent without an alternate grant is refused before spawn, and the
        # one-dispatch consent is retained for a later authorized attempt.
        with patch.object(orc.sys, "stdin", FakeTTY()):
            orc.approve_worker_fallback_run(
                "test-run00", "explorer",
                confirmation="approve-worker-fallback:test-run00")
        self.state = orc.read_json(self.rundir / "state.json")
        with self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                           "explorer", "prompt", self.project)
        state = orc.read_json(self.rundir / "state.json")
        self.assertIsNotNone(state["worker_fallback_authorization"])
        self.assertFalse(self.history.exists())
        # Now grant the exact alternate; a changed consent is refused, exact
        # consent consumes the only grant, and a second consent is refused.
        self.grant(route["fallback_route"], selected_route="fallback")
        with patch.object(orc.sys, "stdin", FakeTTY()):
            orc.approve_worker_fallback_run(
                "test-run00", "explorer",
                confirmation="approve-worker-fallback:test-run00")
        self.state = orc.read_json(self.rundir / "state.json")
        self.state["worker_fallback_authorization"]["route_sha256"] = "changed"
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                           "explorer", "prompt", self.project)
        self.state["worker_fallback_authorization"] = {
            "role": "explorer",
            "route_sha256": orc.route_authorization_sha(route["fallback_route"]),
            "limit": "one dispatch"}
        orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                       "explorer", "prompt", self.project)
        self.state["worker_fallback_authorization"] = {
            "role": "explorer",
            "route_sha256": orc.route_authorization_sha(route["fallback_route"]),
            "limit": "one dispatch"}
        with self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                           "explorer", "prompt", self.project)
        self.assertEqual(self.history.read_text().splitlines(), ["explorer"])


if __name__ == "__main__":
    unittest.main()
