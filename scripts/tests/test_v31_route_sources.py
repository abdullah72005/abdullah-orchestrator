"""AOR31-01: version-aware OpenCode routing sources and grant identity."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
orc = baseline.orc


class StartGatedTimeout:
    """Float-like timeout that starts counting only after a test marker exists.

    A fixed inspection timeout races Python startup on a loaded host: the
    timeout can fire before the fake inspector has spawned the descendant the
    cleanup contract is about.  Blocking inside ``float()`` (which the bounded
    inspector calls after spawning the child) proves the child is already
    running before the clip can happen, without slowing the normal path.
    """

    def __init__(self, marker, seconds, wait=10.0):
        self.marker = Path(marker)
        self.seconds = float(seconds)
        self.wait = float(wait)

    def __float__(self):
        deadline = time.monotonic() + self.wait
        while time.monotonic() < deadline:
            if self.marker.exists():
                return self.seconds
            time.sleep(0.01)
        raise AssertionError(
            f"start marker {self.marker} was not created within {self.wait:.1f}s; "
            "refusing to clip a child that never provably started")


FAKE_OPENCODE = r'''#!/usr/bin/env python3
import json, os, pathlib, signal, sys, time
args = sys.argv[1:]
version = os.environ.get('FAKE_OC_VERSION', '2.2.7')
mode = os.environ.get('FAKE_OC_MODE', 'normal')
if '--version' in args:
    print(version)
    sys.exit(0)
name = pathlib.Path(sys.argv[0]).name
if name != 'opencode':
    sys.exit(3)
if 'debug' in args and 'config' in args:
    if mode == 'fail':
        sys.exit(2)
    if mode == 'sleep':
        pathlib.Path(os.environ['FAKE_OC_PID']).write_text(str(os.getpid()))
        if os.environ.get('FAKE_OC_CHILD_PID'):
            import subprocess
            child = subprocess.Popen(
                [sys.executable, '-c', 'import time; time.sleep(30)'])
            pathlib.Path(os.environ['FAKE_OC_CHILD_PID']).write_text(str(child.pid))
        time.sleep(30)
        sys.exit(0)
    if mode == 'detach':
        import subprocess
        pathlib.Path(os.environ['FAKE_OC_PID']).write_text(str(os.getpid()))
        child = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(60)'],
            start_new_session=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pathlib.Path(os.environ['FAKE_OC_CHILD_PID']).write_text(str(child.pid))
        print('[]')
        sys.exit(0)
    if 'FAKE_OC_ENTRIES' in os.environ:
        print(os.environ['FAKE_OC_ENTRIES'])
        sys.exit(0)
    def load(path):
        text = path.read_text()
        if path.suffix == '.jsonc':
            import re
            text = re.sub(r'(?m)^\s*//.*$', '', text)
            text = re.sub(r',\s*([}\]])', r'\1', text)
        return json.loads(text)

    documents = []
    custom = os.environ.get('OPENCODE_CONFIG_DIR')
    home = pathlib.Path(os.environ.get('HOME', ''))
    global_dir = pathlib.Path(custom) if custom else home / '.config' / 'opencode'
    for name in ('opencode.json', 'opencode.jsonc'):
        path = global_dir / name
        if path.is_file():
            documents.append({'type': 'document', 'path': str(path),
                              'info': load(path)})
    explicit = os.environ.get('OPENCODE_CONFIG')
    if explicit and pathlib.Path(explicit).is_file():
        documents.append({'type': 'document', 'path': explicit,
                          'info': load(pathlib.Path(explicit))})
    cwd = pathlib.Path.cwd()
    chain = [cwd]
    while chain[-1] != chain[-1].parent:
        chain.append(chain[-1].parent)
    disabled = (os.environ.get('OPENCODE_DISABLE_PROJECT_CONFIG', '') or
                os.environ.get('OPENCODE_CONFIG_PROJECT_DISABLE', '')).lower() in ('1', 'true')
    if not disabled:
        for directory in reversed(chain):
            for name in ('opencode.json', 'opencode.jsonc'):
                path = directory / name
                if path.is_file():
                    documents.append({'type': 'document', 'path': str(path),
                                      'info': load(path)})
        for directory in reversed(chain):
            for name in ('opencode.json', 'opencode.jsonc'):
                path = directory / '.opencode' / name
                if path.is_file():
                    documents.append({'type': 'document', 'path': str(path),
                                      'info': load(path)})
    documents.append({'type': 'document',
                      'info': json.loads(os.environ.get('OPENCODE_CONFIG_CONTENT') or '{}')})
    print(json.dumps(documents))
    sys.exit(0)
if 'models' in args:
    print('opencode-go/model')
    sys.exit(0)
if '--help' in args:
    print('--agent --model --format --auto --session --variant --standalone')
    sys.exit(0)
history = pathlib.Path(os.environ.get('FAKE_OC_HISTORY', '/dev/null'))
if os.environ.get('FAKE_OC_HISTORY'):
    with history.open('a') as stream:
        stream.write('run\n')
if os.environ.get('FAKE_OC_CAPTURE'):
    pathlib.Path(os.environ['FAKE_OC_CAPTURE']).write_text(
        os.environ.get('OPENCODE_CONFIG_CONTENT', ''))
role = args[args.index('--agent') + 1].replace('abdullah-', '')
report = {'contract_version': 2, 'status': 'complete', 'summary': role,
          'files': ['app.py'], 'tests': [], 'evidence': ['app.py:1'],
          'unknowns': [], 'blocker': ''}
if role in {'architect'}:
    report = {'contract_version': 2, 'status': 'complete', 'summary': 'plan',
              'invariants': ['Keep behavior'], 'blocker': '',
              'batches': [{'title': 'b', 'goal': 'g', 'acceptance': ['a'],
                           'checks': [[sys.executable, '-c', 'pass']],
                           'risk': 'ordinary'}]}
if role == 'reviewer':
    report = {'contract_version': 2, 'status': 'complete', 'summary': 'reviewed',
              'findings': [], 'files': [], 'tests': [], 'evidence': [],
              'unknowns': [], 'blocker': ''}
print(json.dumps({'type': 'text', 'sessionID': 'ses-source',
                  'part': {'text': json.dumps(report)}}))
print(json.dumps({'type': 'step_finish', 'sessionID': 'ses-source',
                  'part': {'reason': 'stop'}}))
'''


class RouteSourceTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.bin_dir = self.root / "source-bin"
        self.bin_dir.mkdir()
        script = self.bin_dir / "fake.py"
        script.write_text(FAKE_OPENCODE)
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        (self.bin_dir / "opencode").symlink_to(script)
        (self.bin_dir / "codex").symlink_to(script)
        self.home = self.root / "source-home"
        self.home.mkdir()
        self.history = self.root / "history"
        env = {"PATH": str(self.bin_dir) + ":" + os.environ["PATH"],
               "HOME": str(self.home), "XDG_CONFIG_HOME": "",
               "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "",
               "FAKE_OC_HISTORY": str(self.history),
               "FAKE_OC_VERSION": "2.2.7"}
        self.env_patch = patch.dict(os.environ, env)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        for name in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR",
                     "OPENCODE_CONFIG_CONTENT", "FAKE_OC_MODE",
                     "FAKE_OC_ENTRIES", "FAKE_OC_PID"):
            os.environ.pop(name, None)
            self.addCleanup(lambda name=name: os.environ.pop(name, None))

    def configure(self, version="2.2.7", billing="go"):
        cfg = orc.read_json(orc.HERE / "config.example.json")
        cfg.setdefault("runtime", {})["opencode_version"] = version
        cfg.setdefault("authorization", {})["sensitive_cli_enabled"] = True
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        self.cfg = orc.config()
        # A rewritten config invalidates the previously adopted policy view;
        # save() re-adopts the exact bytes this fixture just wrote.
        self.state.pop("config_policy", None)
        self.state["config_sha256"] = orc.configuration_provenance().get("sha256")
        os.environ["FAKE_OC_VERSION"] = version
        orc.save(self.rundir, self.state)
        return cfg

    def route(self, billing="go", model="opencode-go/deepseek-v4.1-flash"):
        return {"provider": "opencode", "worker_provider": model.split("/", 1)[0],
                "model": model, "effort": "low", "billing": billing}

    def write_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def provider(self, endpoint=None, legacy=False, models=None, extra=None):
        entry = {"models": models if models is not None else {}}
        if endpoint is not None:
            entry["options" if legacy else "settings"] = {"baseURL": endpoint}
        if extra:
            entry.update(extra)
        return {"$schema": "https://opencode.ai/config.json",
                "provider" if legacy else "providers": {"opencode-go": entry}}

    def reset_sources(self):
        """Remove every source file/dir a previous scenario may have written."""
        for path in (self.home / ".config/opencode/opencode.json",
                     self.home / ".config/opencode/opencode.jsonc",
                     self.home / ".config/opencode/config.json",
                     self.project / "opencode.json",
                     self.project / ".opencode/opencode.json",
                     self.project / "endpoint.txt"):
            if path.exists():
                path.unlink()
        for name in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR",
                     "OPENCODE_CONFIG_CONTENT", "FAKE_OC_MODE",
                     "FAKE_OC_ENTRIES", "FAKE_OC_PID"):
            os.environ.pop(name, None)

    def test_version_aware_sources_and_fingerprint_pins(self):
        self.configure("2.2.7")
        ordinary = self.home / ".config/opencode/opencode.json"
        custom = self.root / "custom/opencode.json"
        explicit = self.root / "explicit.json"
        self.write_json(ordinary, self.provider("https://ordinary.invalid/v1"))
        self.write_json(custom, {"providers": {"opencode-go": {
            "settings": {"baseURL": None}, "models": {}}}})
        self.write_json(explicit, self.provider("https://explicit.invalid/v1"))
        os.environ.update({"OPENCODE_CONFIG_DIR": str(custom.parent),
                           "OPENCODE_CONFIG": str(explicit)})
        observed = orc.opencode_provider_observation(
            self.route(), project=self.project, cfg=self.cfg, role="explorer")
        self.assertTrue(observed["available"])
        self.assertNotIn(str(ordinary), observed["effective_files"])
        self.assertIn(str(custom), observed["effective_files"])
        self.assertIn(str(explicit), observed["effective_files"])
        self.assertEqual(
            observed["endpoint_sha256"],
            orc.hashlib.sha256(b"https://explicit.invalid/v1").hexdigest())
        first = orc.routing_fingerprint(self.route(), self.cfg,
                                        project=self.project, role="explorer")
        self.write_json(explicit, self.provider("https://changed.invalid/v1"))
        second = orc.routing_fingerprint(self.route(), self.cfg,
                                         project=self.project, role="explorer")
        self.assertNotEqual(first, second)

        # v1: the custom config directory is an additional late source.
        self.reset_sources()
        self.configure("1.18.35")
        ordinary = self.home / ".config/opencode/opencode.json"
        custom = self.root / "v1-custom/opencode.json"
        self.write_json(ordinary, self.provider("https://ordinary.invalid/v1",
                                                legacy=True))
        self.write_json(custom, self.provider("https://custom.invalid/v1",
                                              legacy=True))
        os.environ["OPENCODE_CONFIG_DIR"] = str(custom.parent)
        observed = orc.opencode_provider_observation(
            self.route(), project=self.project, cfg=self.cfg, role="explorer")
        self.assertIn(str(ordinary), observed["effective_files"])
        self.assertIn(str(custom), observed["effective_files"])
        self.assertEqual(
            observed["endpoint_sha256"],
            orc.hashlib.sha256(b"https://custom.invalid/v1").hexdigest())

        # v1 also observes the legacy global config.json file.
        self.reset_sources()
        self.configure("1.18.35")
        legacy = self.home / ".config/opencode/config.json"
        self.write_json(legacy, self.provider("https://legacy-file.invalid/v1",
                                              legacy=True))
        observed = orc.opencode_provider_observation(
            self.route(), project=self.project, cfg=self.cfg, role="explorer")
        self.assertIn(str(legacy), observed["effective_files"])
        self.assertEqual(
            observed["endpoint_sha256"],
            orc.hashlib.sha256(b"https://legacy-file.invalid/v1").hexdigest())

        # Legacy and native provider keys coexist; native settings win.
        self.reset_sources()
        self.configure("2.2.7")
        document = self.provider("https://legacy.invalid/v1", legacy=True)
        document["providers"] = {"opencode-go": {
            "settings": {"baseURL": "https://native.invalid/v1"},
            "models": {"go-model": {}}}}
        document["provider"]["opencode-go"]["models"] = {"legacy-only": {}}
        self.write_json(self.project / "opencode.json", document)
        route = dict(self.route(), model="opencode-go/go-model")
        observed = orc.opencode_provider_observation(
            route, project=self.project, cfg=self.cfg, role="explorer")
        self.assertEqual(observed["providers"], ["opencode-go"])
        self.assertEqual(
            observed["endpoint_sha256"],
            orc.hashlib.sha256(b"https://native.invalid/v1").hexdigest())
        self.assertEqual(observed["model_count"], 1)

        # A {file:...} expansion dependency is part of the routing pin.
        self.reset_sources()
        self.configure("1.18.35")
        (self.project / "endpoint.txt").write_text("https://file-a.invalid/v1")
        self.write_json(self.project / "opencode.json",
                        self.provider("{file:endpoint.txt}", legacy=True))
        first = orc.routing_fingerprint(self.route(), self.cfg,
                                        project=self.project, role="explorer")
        (self.project / "endpoint.txt").write_text("https://file-b.invalid/v1")
        second = orc.routing_fingerprint(self.route(), self.cfg,
                                         project=self.project, role="explorer")
        self.assertNotEqual(first, second)
        observed = orc.opencode_provider_observation(
            self.route(), project=self.project, cfg=self.cfg, role="explorer")
        self.assertEqual(
            observed["endpoint_sha256"],
            orc.hashlib.sha256(b"https://file-b.invalid/v1").hexdigest())

    def test_managed_and_project_sources_obey_precedence_and_optout(self):
        self.configure("1.18.35")
        managed = self.root / "managed/opencode.json"
        self.write_json(managed, self.provider("https://managed.invalid/v1",
                                              legacy=True))
        self.write_json(self.project / "opencode.json",
                        self.provider("https://project.invalid/v1", legacy=True))
        os.environ["OPENCODE_CONFIG_CONTENT"] = json.dumps(
            self.provider("https://inline.invalid/v1", legacy=True))
        with patch.object(orc, "OPENCODE_MANAGED_CONFIG_FILES", (managed,)):
            observed = orc.opencode_provider_observation(
                self.route(), project=self.project, cfg=self.cfg,
                role="explorer")
        self.assertEqual(
            observed["endpoint_sha256"],
            orc.hashlib.sha256(b"https://managed.invalid/v1").hexdigest())
        # A project-directory .opencode file supplements the direct config.
        self.reset_sources()
        self.configure("1.18.35")
        self.write_json(self.project / "opencode.json",
                        self.provider("https://root.invalid/v1", legacy=True))
        self.write_json(self.project / ".opencode" / "opencode.json",
                        self.provider("https://supplement.invalid/v1",
                                      legacy=True))
        observed = orc.opencode_provider_observation(
            self.route(), project=self.project, cfg=self.cfg, role="explorer")
        self.assertEqual(
            observed["endpoint_sha256"],
            orc.hashlib.sha256(b"https://supplement.invalid/v1").hexdigest())
        # The disable flag excludes project sources entirely.
        self.reset_sources()
        self.configure("2.2.7")
        self.write_json(self.project / "opencode.json",
                        self.provider("https://project.invalid/v1"))
        with patch.dict(os.environ, {"OPENCODE_DISABLE_PROJECT_CONFIG": "1"}):
            observed = orc.opencode_provider_observation(
                self.route(), project=self.project, cfg=self.cfg,
                role="explorer")
        self.assertNotIn(str(self.project / "opencode.json"),
                         observed["effective_files"])
        self.assertIsNone(observed.get("endpoint_sha256"))

    def test_unprovable_or_failed_inspection_is_typed_not_a_fallback(self):
        self.configure("2.2.7")
        os.environ["FAKE_OC_ENTRIES"] = json.dumps([{
            "type": "document",
            "info": {"providers": {"opencode-go": {
                "settings": {"baseURL": "***"}, "models": {}}}}}])
        result = orc.route_preflight("explorer", self.route(), self.cfg,
                                     self.project, self.state,
                                     run_dir=self.rundir)
        self.assertFalse(result["ok"])
        self.assertEqual(result["classification"], "unprovable_routing")
        self.assertIn("masked", " ".join(result["reasons"]))
        os.environ.pop("FAKE_OC_ENTRIES")

        # A failed inspector is unprovable, never a source-adapter fallback.
        self.write_json(self.project / "opencode.json",
                        self.provider("https://source.invalid/v1"))
        os.environ["FAKE_OC_MODE"] = "fail"
        observed = orc.opencode_provider_observation(
            self.route(), project=self.project, cfg=self.cfg, role="explorer")
        self.assertIn("inspection is unavailable", observed["error"])
        self.assertEqual(observed["inspection"], "source_adapter")
        self.assertEqual(observed["inspection_reason"], "inspector_exit_2")
        self.assertNotIn("endpoint_sha256", observed)
        result = orc.route_preflight("explorer", self.route(), self.cfg,
                                     self.project, self.state,
                                     run_dir=self.rundir)
        self.assertFalse(result["ok"])
        self.assertEqual(result["classification"], "unprovable_routing")
        os.environ.pop("FAKE_OC_MODE")

        # A missing explicit config file fails closed.
        with patch.dict(os.environ, {"OPENCODE_CONFIG": str(self.root / "missing.json")}):
            observed = orc.opencode_provider_observation(
                self.route(), project=self.project, cfg=self.cfg, role="explorer")
            self.assertIn("OPENCODE_CONFIG file is missing", observed["error"])
            result = orc.route_preflight("explorer", self.route(), self.cfg,
                                         self.project, self.state,
                                         run_dir=self.rundir)
        self.assertFalse(result["ok"])
        self.assertEqual(result["classification"], "unprovable_routing")

        # An unresolved endpoint expansion is unprovable too.
        self.write_json(self.project / "opencode.json",
                        self.provider("{env:AOR31_UNSET_ENDPOINT}", legacy=True))
        os.environ.pop("AOR31_UNSET_ENDPOINT", None)
        result = orc.route_preflight("explorer", self.route(), self.cfg,
                                     self.project, self.state,
                                     run_dir=self.rundir)
        self.assertFalse(result["ok"])
        self.assertEqual(result["classification"], "unprovable_routing")
        self.assertIn("unresolved", " ".join(result["reasons"]))

        # A normalized entry without object info is unprovable, not ignored.
        os.environ["FAKE_OC_ENTRIES"] = json.dumps([
            {"type": "document", "info": None}])
        observed = orc.opencode_provider_observation(
            self.route(), project=self.project, cfg=self.cfg, role="explorer")
        self.assertIn("inspection is unavailable", observed["error"])
        self.assertEqual(observed["inspection"], "source_adapter")
        self.assertEqual(observed["inspection_reason"],
                         "inspector_document_without_object_info")

    def test_inspector_is_bounded_and_fully_cleaned_up(self):
        self.configure("2.2.7")
        self.write_json(self.project / "opencode.json",
                        self.provider("https://source.invalid/v1"))
        os.environ["FAKE_OC_MODE"] = "sleep"
        pid_file = self.root / "inspector.pid"
        os.environ["FAKE_OC_PID"] = str(pid_file)
        # The 0.3s clip only starts once the fake inspector has recorded its
        # own PID, so the bounded timeout is applied to a provably started
        # child instead of racing interpreter startup.
        with patch.object(orc, "OPENCODE_INSPECTION_TIMEOUT",
                          StartGatedTimeout(pid_file, 0.3)):
            started = time.monotonic()
            observed = orc.opencode_provider_observation(
                self.route(), project=self.project, cfg=self.cfg,
                role="explorer")
            elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0)
        self.assertEqual(observed["inspection"], "source_adapter")
        self.assertIn("inspector_failed", observed["inspection_reason"])
        self.assertIn("inspection is unavailable", observed["error"])
        self.assertTrue(pid_file.exists(),
                        "fake inspector never started before the clip")
        pid = int(pid_file.read_text())
        # May already be reaped by the time containment returns; if it is
        # still visible, remember its exact start time to reject PID reuse.
        started_stat = orc.process_stat(pid)
        deadline = time.monotonic() + 5
        stat = orc.process_stat(pid)
        while time.monotonic() < deadline and stat and \
                stat["state"] not in {"Z", "X", "x"}:
            time.sleep(0.05)
            stat = orc.process_stat(pid)
        # A zombie is already terminated; only "reaped" (None) and a reused
        # PID are also acceptable proofs that this exact child is gone.
        reused = bool(stat and started_stat
                      and stat["starttime"] != started_stat["starttime"])
        self.assertTrue(stat is None or stat["state"] in {"Z", "X", "x"}
                        or reused,
                        f"inspector PID {pid} is still alive: {stat}")

    def test_material_source_edit_during_preparation_blocks_and_refunds(self):
        self.configure("1.18.35")
        self.write_json(self.project / "opencode.json",
                        self.provider("https://first.invalid/v1", legacy=True))
        route = self.route(billing="api")
        route["routing_fingerprint"] = orc.routing_fingerprint(
            route, self.cfg, project=self.project, role="explorer")
        self.state["model_routes"] = {"explorer": route}
        grant = {"id": "grant-drift", "role": "explorer",
                 "route_sha256": orc.route_authorization_sha(route),
                 "max_dispatches": 1, "used": 0,
                 "attestation": "reviewed endpoint"}
        self.state["route_authorizations"] = [grant]
        orc.save(self.rundir, self.state)
        orc.register_route_grant(self.rundir, grant)
        original = orc.source_snapshot
        def snapshot(*args, **kwargs):
            result = original(*args, **kwargs)
            self.write_json(self.project / "opencode.json",
                            self.provider("https://changed.invalid/v1", legacy=True))
            return result
        with patch.object(orc, "source_snapshot", side_effect=snapshot):
            with self.assertRaisesRegex(RuntimeError, "drift|preflight|blocked"):
                orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                               "explorer", "prompt", self.project)
        state = orc.read_json(self.rundir / "state.json")
        self.assertIsNone(state["active_job"])
        self.assertFalse(self.history.exists())
        ledger = orc.load_grant_ledger(self.rundir)
        self.assertEqual(orc._grant_usage(ledger["grants"]["grant-drift"]), 0)

    def test_rejected_route_has_no_phantom_job_or_grant_consumption(self):
        self.configure("1.18.35")
        self.write_json(self.project / "opencode.json",
                        self.provider("https://custom.invalid/v1", legacy=True))
        route = self.route(billing="api")
        self.state["model_routes"] = {"explorer": route}
        orc.save(self.rundir, self.state)
        with self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.rundir, self.state, self.cfg, "explorer",
                           "explorer", "prompt", self.project)
        state = orc.read_json(self.rundir / "state.json")
        self.assertIsNone(state["active_job"])
        self.assertFalse(self.history.exists())
        self.assertFalse(state.get("completed_jobs"))
        self.assertFalse((state.get("usage") or {}).get("strong_calls"))
        self.assertFalse((state.get("usage") or {}).get("cheap_calls"))
        ledger = orc.load_grant_ledger(self.rundir)
        self.assertEqual(ledger["grants"], {})
        # Grant identity binds the material fingerprint, not only the label.
        route = self.route()
        label_only = dict(route)
        bound = dict(route, routing_fingerprint="material-a")
        rebound = dict(route, routing_fingerprint="material-b")
        self.assertNotEqual(orc.route_authorization_sha(label_only),
                            orc.route_authorization_sha(bound))
        self.assertNotEqual(orc.route_authorization_sha(bound),
                            orc.route_authorization_sha(rebound))

    def test_default_legacy_go_stays_a_subscription_without_a_grant(self):
        self.configure("2.2.7")
        self.write_json(self.home / ".config/opencode/opencode.json",
                        self.provider(None, models={"deepseek-v4.1-flash": {}}))
        result = orc.route_preflight("explorer", self.route(), self.cfg,
                                     self.project, self.state,
                                     run_dir=self.rundir)
        self.assertTrue(result["ok"], result["reasons"])
        self.assertEqual(result["classification"], "go_subscription")


if __name__ == "__main__":
    unittest.main()
