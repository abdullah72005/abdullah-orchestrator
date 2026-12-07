"""v3.1 generalized OpenCode worker routes, billing grants and pinned routes."""
from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
orc = baseline.orc


FAKE_OPENCODE = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
if '--version' in args:
    print('1.18.35')
    sys.exit(0)
name = pathlib.Path(sys.argv[0]).name
if name != 'opencode':
    sys.exit(3)
role = args[args.index('--agent') + 1].replace('abdullah-', '')
session = args[args.index('--session') + 1] if '--session' in args else 'ses-' + role
history = pathlib.Path(os.environ.get('FAKE_HISTORY', '/dev/null'))
if os.environ.get('FAKE_HISTORY'):
    with history.open('a') as stream:
        stream.write(role + '\n')
if os.environ.get('FAKE_EXIT'):
    sys.exit(3)
if role == 'reviewer':
    report = {'contract_version': 2, 'status': 'complete', 'summary': 'reviewed',
              'findings': [], 'files': [], 'tests': [], 'evidence': ['app.py:1'],
              'unknowns': [], 'blocker': ''}
else:
    report = {'contract_version': 2, 'status': 'complete', 'summary': role,
              'files': ['app.py'], 'tests': [], 'evidence': ['app.py:1'],
              'unknowns': [], 'blocker': ''}
print(json.dumps({'type': 'text', 'sessionID': session,
                  'part': {'text': json.dumps(report)}}))
print(json.dumps({'type': 'step_finish', 'sessionID': session,
                  'part': {'reason': 'stop'}}))
'''


class WorkerRouteTests(unittest.TestCase):
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.bin_dir = self.root / "route-bin"
        self.bin_dir.mkdir()
        fake = self.bin_dir / "opencode"
        fake.write_text(FAKE_OPENCODE)
        fake.chmod(0o755)
        self.home = self.root / "route-home"
        self.home.mkdir()
        self.env_patch = patch.dict(os.environ, {
            "PATH": str(self.bin_dir) + ":" + os.environ["PATH"],
            "HOME": str(self.home), "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.addCleanup(lambda: os.environ.pop("FAKE_HISTORY", None))
        self.addCleanup(lambda: os.environ.pop("FAKE_EXIT", None))

    def write_config(self, workers, architect=None):
        cfg = orc.read_json(orc.HERE / "config.example.json")
        cfg["workers"] = workers
        if architect:
            cfg["architect"] = architect
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        self.cfg = orc.config()
        # A rewritten config invalidates the previously adopted policy view;
        # save() re-adopts the exact bytes this fixture just wrote.
        self.state.pop("config_policy", None)
        self.state["config_sha256"] = orc.configuration_provenance().get("sha256")
        orc.save(self.rundir, self.state)
        return cfg

    def api_workers(self):
        return {
            "explorer": {"provider": "opencode-go",
                         "model": "opencode-go/deepseek-v4.1-flash",
                         "variant": "low", "billing": "go"},
            "implementer": {"provider": "opencode-zen",
                            "model": "opencode-zen/some-model",
                            "variant": "high", "billing": "api"},
            "reviewer": {"provider": "opencode-go",
                         "model": "opencode-go/deepseek-v4.1-flash",
                         "variant": "high", "billing": "go"},
        }

    def grant(self, role, route, count=1, attestation="reviewed api endpoint"):
        entry = {"id": "grant-" + role, "role": role,
                 "route_sha256": orc.route_authorization_sha(route),
                 "max_dispatches": count, "used": 0,
                 "attestation": attestation, "actor": {"user": "tester"},
                 "at": orc.now()}
        self.state.setdefault("route_authorizations", []).append(entry)
        orc.save(self.rundir, self.state)
        return entry

    def test_route_config_validation_and_legacy_normalization(self):
        base = self.api_workers()["implementer"]
        invalid = [
            ({**base, "provider": "opencode-zen", "model": "opencode-zen/model",
              "billing": "go"}, "only valid"),
            ({**base, "provider": "opencode-zen", "model": "opencode-zen/model",
              "billing": None}, "billing is required"),
            ({**base, "provider": "other"}, "does not match"),
            ({**base, "model": "opencode-zen/model#high"}, "#variant"),
            ({**base, "model": "no-slash"}, "provider/model"),
            ({**base, "billing": "mystery"}, "billing"),
            ({**base, "variant": 3}, "variant"),
            ({**base, "model": "opencode-zen/model",
              "fallback": {"provider": "mismatch", "model": "other/model",
                           "billing": "api"}}, "does not match"),
            ({**base, "fallback": {"provider": "opencode-zen",
                                   "model": "opencode-zen/other",
                                   "billing": "go"}}, "only valid"),
        ]
        for spec, pattern in invalid:
            with self.subTest(pattern=pattern):
                workers = self.api_workers()
                workers["implementer"] = spec
                cfg = orc.read_json(orc.HERE / "config.example.json")
                cfg["workers"] = workers
                orc.atomic_json(orc.CONFIG_PATH, cfg)
                with self.assertRaisesRegex(ValueError, pattern):
                    orc.config()
        # A legacy schema-2 config without provider/billing normalizes in
        # memory and yields the unchanged all-Go route.
        cfg = orc.read_json(orc.HERE / "config.example.json")
        cfg["schema_version"] = 2
        for spec in cfg["workers"].values():
            spec.pop("billing", None)
            spec.pop("provider", None)
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        route = orc.model_route(orc.config(), "codex", "implementer",
                                project=self.project)
        self.assertEqual(route["provider"], "opencode")
        self.assertEqual(route["worker_provider"], "opencode-go")
        self.assertEqual(route["model"], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(route["billing"], "go")
        self.assertEqual(route["effort"], "high")
        self.assertTrue(route["routing_fingerprint"])
        # Mixed Go/API/local/free workers are all valid.
        workers = self.api_workers()
        workers["explorer"] = {"provider": "local", "model": "local/small",
                               "variant": "", "billing": "local"}
        workers["reviewer"] = {"provider": "free-provider",
                               "model": "free-provider/model", "variant": "",
                               "billing": "free"}
        self.write_config(workers)
        for role in ("explorer", "implementer", "reviewer"):
            route = orc.model_route(self.cfg, "codex", role, project=self.project)
            self.assertEqual(route["provider"], "opencode")
            self.assertTrue(route["worker_provider"])

    def test_subscription_grant_is_one_shot_even_when_the_attempt_fails(self):
        workers = self.api_workers()
        workers["implementer"] = {"provider": "opencode-zen",
                                  "model": "opencode-zen/some-model",
                                  "variant": "high", "billing": "subscription"}
        self.write_config(workers)
        orc.atomic_json(self.home / ".config/opencode/opencode.json",
                        {"provider": {"opencode-zen": {
                            "options": {}, "models": {"some-model": {}}}}})
        route = orc.model_route(self.cfg, "codex", "implementer",
                                project=self.project)
        self.assertEqual(route["billing"], "subscription")
        self.state["model_routes"] = {"implementer": route}
        grant = self.grant("implementer", route, count=1,
                           attestation="reviewed subscription endpoint/auth mode")
        os.environ["FAKE_HISTORY"] = str(self.root / "history")
        os.environ["FAKE_EXIT"] = "1"
        with self.assertRaises(RuntimeError):
            orc.call_model(self.rundir, self.state, self.cfg, "implementer",
                           "implementer", "prompt", self.project)
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(state["route_authorizations"][0]["used"], 1)
        self.assertEqual(state["route_authorizations"][0]["id"], grant["id"])
        ledger = orc.load_grant_ledger(self.rundir, run_id="test-run00")
        self.assertEqual(len(ledger["grants"][grant["id"]]["reservations"]), 1)
        os.environ.pop("FAKE_EXIT")
        with self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.rundir, state, self.cfg, "implementer",
                           "implementer", "prompt", self.project)
        self.assertEqual((self.root / "history").read_text().splitlines(),
                         ["implementer"])
        # Reload/resume cannot regain the consumed subscription attempt.
        self.assertFalse(orc.route_authorization_status(
            state, "implementer", route, run_dir=self.rundir)["authorized"])

    def test_route_observation_and_config_drift_are_detected(self):
        self.write_config(self.api_workers())
        route = orc.model_route(self.cfg, "codex", "implementer",
                                project=self.project)
        self.state["model_routes"] = {"implementer": route}
        self.grant("implementer", route)
        with patch.object(orc, "opencode_provider_observation", return_value={
                "available": True, "provider_configured": True,
                "endpoint_sha256": "changed", "auth_env_names": [], "model_count": 1,
                "error": None}):
            result = orc.route_preflight("implementer", route, self.cfg,
                                         self.project, self.state)
        self.assertFalse(result["ok"])
        self.assertTrue(any("routing material changed" in reason
                            for reason in result["reasons"]))
        # A role preference is pinned per run; a real limit change is not.
        self.assertEqual(orc.state_compatibility(self.state)["status"], "current")
        cfg = orc.read_json(orc.CONFIG_PATH)
        cfg["workers"]["implementer"]["variant"] = "low"
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        self.assertEqual(orc.state_compatibility(self.state)["status"], "current")
        cfg["limits"]["max_stage_seconds"] = 77
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        after = orc.state_compatibility(self.state)
        self.assertEqual(after["status"], "config_changed")
        self.assertTrue(after["migration_required"])

    def test_fallback_consent_is_one_dispatch_and_reviewer_is_always_fresh(self):
        workers = self.api_workers()
        workers["explorer"]["fallback"] = {
            "provider": "opencode-go",
            "model": "opencode-go/other-model", "variant": "low", "billing": "go"}
        self.write_config(workers)
        primary = orc.model_route(self.cfg, "codex", "explorer", project=self.project)
        fallback = primary["fallback_route"]
        self.state["model_routes"] = {"explorer": primary}
        retry_session = {
            "role": "explorer", "session_id": "ses-primary", "reconciled": True,
            "termination_verified": True,
            "route_sha256": orc.route_authorization_sha(primary)}
        self.state["retry_session"] = dict(retry_session)
        os.environ["FAKE_HISTORY"] = str(self.root / "history")
        # No consent: primary route is used and the session continues.
        report, job = orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                                     "explorer", "prompt", self.project)
        self.assertEqual(job["route"]["model"], primary["model"])
        self.assertEqual(job["continued_session"], "ses-primary")
        # One-dispatch consent selects the exact alternate and drops the session.
        self.state["retry_session"] = dict(retry_session)
        self.state["worker_fallback_authorization"] = {
            "role": "explorer",
            "route_sha256": orc.route_authorization_sha(fallback),
            "limit": "one dispatch"}
        report, job = orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                                     "explorer", "prompt", self.project)
        self.assertEqual(job["route"]["model"], fallback["model"])
        self.assertIsNone(job["continued_session"])
        state = orc.read_json(self.rundir / "state.json")
        self.assertIsNone(state["worker_fallback_authorization"])
        # A second dispatch does not silently use the fallback again.
        report, job = orc.call_model(self.rundir, state, self.cfg, "explorer",
                                     "explorer", "prompt", self.project)
        self.assertEqual(job["route"]["model"], primary["model"])
        # Reviewer sessions never continue, even with a reconciled retry record.
        reviewer = orc.model_route(self.cfg, "codex", "reviewer", project=self.project)
        state["model_routes"]["reviewer"] = reviewer
        state["retry_session"] = {
            "role": "reviewer", "session_id": "ses-old", "reconciled": True,
            "termination_verified": True,
            "route_sha256": orc.route_authorization_sha(reviewer)}
        orc.save(self.rundir, state)
        report, job = orc.call_model(self.rundir, state, self.cfg, "reviewer",
                                     "reviewer", "prompt", self.project)
        self.assertIsNone(job["continued_session"])

if __name__ == "__main__":
    unittest.main()
