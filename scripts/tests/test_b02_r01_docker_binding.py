"""B02 R01: bind Docker proof to a unique supervised attempt and its container.

Finding 4: the previous proof inferred ownership from a before/after container
list (and accepted "the only inspected container" even without a one-off
label), inspected the first service container instead of the indexed one, and
observed containers through a different Docker binary/environment than the one
that executed the check.

These regressions drive real fake ``docker`` executables (no daemon, no
network).  They fail before the correction: the plan argv is executed without
an attempt label, ``--rm`` is only discovered after execution, exec ignores
``--index`` and probes use a bare ``docker`` from the ambient PATH.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_orchestrator as baseline  # noqa: E402

orc = baseline.orc

IMAGE_ID = "sha256:" + "a" * 64
IMAGE_REF = "demo:test"
OTHER_IMAGE_ID = "sha256:" + "b" * 64


def shipped_config():
    return orc.read_json(orc.HERE / "config.example.json")


FAKE_DOCKER = '''\
#!/usr/bin/env python3
import json, os, sys

state_path = os.environ.get("FAKE_DOCKER_STATE")
log_path = os.environ.get("FAKE_DOCKER_LOG")
argv = sys.argv[1:]
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps([os.path.realpath(sys.argv[0]), *argv]) + "\\n")
if not state_path:
    sys.stderr.write("fake docker: no state\\n")
    sys.exit(9)
with open(state_path, encoding="utf-8") as handle:
    state = json.load(handle)


def emit(text):
    sys.stdout.write(text)


def fail(message):
    sys.stderr.write(message + "\\n")
    sys.exit(3)


if argv[:1] == ["compose"]:
    rest = argv[1:]
    index = 0
    while index < len(rest):
        token = rest[index]
        if token in {"-f", "--file", "-p", "--project-name", "--profile",
                     "--ansi", "--progress", "--parallel"}:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        break
    rest = rest[index:]
    sub = rest[0] if rest else ""
    if sub == "config":
        emit(json.dumps(state["config"]))
        sys.exit(0)
    if sub == "ps":
        flags = rest[1:]
        if flags[:1] == ["-aq"]:
            emit("".join(item["Id"] + "\\n" for item in state["containers"]))
            sys.exit(0)
        if flags[:1] == ["-q"]:
            service = flags[-1]
            emit("".join(
                item["Id"] + "\\n" for item in state["containers"]
                if (item.get("State") or {}).get("Status") == "running"
                and ((item.get("Config") or {}).get("Labels") or {}).get(
                    "com.docker.compose.service") == service))
            sys.exit(0)
        fail("unsupported ps " + json.dumps(flags))
    fail("unsupported compose " + json.dumps(rest))

if argv[:2] == ["image", "inspect"]:
    if argv[-1] == state.get("image_ref") and state.get("image_id"):
        emit(state["image_id"] + "\\n")
        sys.exit(0)
    fail("no such image")

if argv[:1] == ["inspect"]:
    for item in state["containers"]:
        if item["Id"] == argv[-1]:
            emit(json.dumps(item))
            sys.exit(0)
    fail("no such container")

fail("unsupported docker " + json.dumps(argv))
'''

BAD_DOCKER = '''\
#!/usr/bin/env python3
import os, sys
log_path = os.environ.get("FAKE_DOCKER_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write("BAD " + os.path.realpath(sys.argv[0]) + "\\n")
sys.stderr.write("wrong docker daemon\\n")
sys.exit(3)
'''


def container(container_id, *, number="1", attempt=None, service="web",
              project="demo", oneoff=False, image_id=IMAGE_ID, name=None,
              status="running", source=None):
    labels = {
        "com.docker.compose.service": service,
        "com.docker.compose.project": project,
        "com.docker.compose.oneoff": "True" if oneoff else "False",
    }
    if number:
        labels["com.docker.compose.container-number"] = number
    if attempt:
        labels["abdullah.attempt"] = attempt
    return {
        "Id": container_id,
        "Name": "/" + (name or f"{project}_{service}_{number or 'x'}"),
        "Image": image_id,
        "Config": {
            "Image": IMAGE_REF,
            "WorkingDir": "/workspace",
            "User": "",
            "Env": ["MODE=test"],
            "Labels": labels,
        },
        "Mounts": ([{"Type": "bind", "Source": source,
                     "Destination": "/workspace", "ReadOnly": False}]
                   if source else []),
        "State": {"Status": status},
    }


class FakeDockerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "app.py").write_text("value = 1\n")
        self.state_path = self.root / "docker-state.json"
        self.log_path = self.root / "docker.log"
        self.valid_bin = self.root / "valid-bin"
        self.valid_bin.mkdir()
        self.bad_bin = self.root / "bad-bin"
        self.bad_bin.mkdir()
        self._script(self.valid_bin / "docker", FAKE_DOCKER)
        self._script(self.bad_bin / "docker", BAD_DOCKER)
        self.cfg = shipped_config()

    def _script(self, path, body):
        path.write_text(body)
        path.chmod(0o755)
        return path

    def write_state(self, containers, *, config=None, image_id=IMAGE_ID):
        config = config or {
            "name": "demo",
            "services": {"web": {
                "image": IMAGE_REF,
                "working_dir": "/workspace",
                "volumes": [{"type": "bind", "source": str(self.project),
                             "target": "/workspace"}],
            }},
        }
        self.state_path.write_text(json.dumps({
            "image_id": image_id, "image_ref": IMAGE_REF,
            "config": config, "containers": containers}))

    def instance(self, container_id, **kwargs):
        kwargs.setdefault("source", str(self.project))
        return container(container_id, **kwargs)

    def check_env(self, *, ambient_bad=False):
        env = orc.scrubbed_env()
        dirs = [str(self.valid_bin)]
        if ambient_bad:
            dirs.append(str(self.bad_bin))
        env["PATH"] = os.pathsep.join(dirs) + os.pathsep + env.get("PATH", "")
        env["FAKE_DOCKER_STATE"] = str(self.state_path)
        env["FAKE_DOCKER_LOG"] = str(self.log_path)
        return env

    def prepare(self, argv, *, env=None, policy=None, cfg=None):
        return orc.prepare_docker_check(
            self.project, argv, cfg=cfg or self.cfg,
            policy=policy if policy is not None else {}, env=env or self.check_env())

    def probes(self):
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in
                self.log_path.read_text().splitlines() if line.strip()]


class ComposeRunBindingTests(FakeDockerCase):
    def test_valid_run_is_bound_to_attempt_label_image_and_mounts(self):
        self.write_state([self.instance("u" * 64, service="worker",
                                        project="demo", oneoff=False)])
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "run", "web", "pytest"], env=env)
        self.assertEqual(proof["kind"], "compose-run")
        self.assertEqual(proof["binding_version"], 2)
        self.assertFalse(proof["attested"])
        self.assertFalse(proof["execution_bound"])
        attempt = proof["attempt_id"]
        self.assertTrue(attempt)
        resolved_docker = os.path.realpath(self.valid_bin / "docker")
        self.assertEqual(executed,
                         [resolved_docker, "compose", "run", "--label",
                          f"abdullah.attempt={attempt}", "web", "pytest"])
        self.assertEqual(proof["execution"]["argv"], executed)
        self.assertEqual(proof["execution"]["plan_argv"],
                         ["docker", "compose", "run", "web", "pytest"])
        self.assertEqual(proof["execution"]["target"],
                         {"kind": "run", "label": f"abdullah.attempt={attempt}"})
        self.assertEqual(proof["execution"]["binary"], resolved_docker)
        self.assertEqual(proof["docker_bin"], resolved_docker)

        # The one-off container, a concurrent unrelated container from another
        # attempt, and the pre-existing container are all present afterwards.
        self.write_state([
            self.instance("u" * 64, service="worker", project="demo"),
            self.instance("c" * 64, number="1", attempt=attempt, oneoff=True,
                          name="demo_web_run_bound"),
            self.instance("x" * 64, number="1", attempt="deadbeef", oneoff=True,
                          name="demo_web_run_other"),
        ])
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertTrue(finished["attested"], finished)
        self.assertEqual(finished["container_id"], "c" * 64)
        self.assertEqual(finished["image_id"], IMAGE_ID)
        self.assertEqual(finished["service_image_id"], IMAGE_ID)
        self.assertTrue(finished["execution_bound"])
        self.assertEqual(finished["binding_method"], "attempt-label")
        self.assertEqual(finished["source_mount"]["source"],
                         str(self.project.resolve()))
        self.assertEqual(finished["matching_mounts"][0]["container"],
                         "/workspace")
        self.assertEqual(finished["execution_context"]["container_id"],
                         "c" * 64)
        self.assertEqual(finished["execution_context"]["attempt_id"], attempt)

        # Every observation used the resolved validated binary, never the
        # ambient/bare docker.
        self.assertTrue(self.probes())
        self.assertTrue(all(item[0] == str(self.valid_bin / "docker")
                            for item in self.probes()), self.probes())

    def test_single_new_unrelated_container_is_refused_without_attempt_label(self):
        self.write_state([])
        env = self.check_env()
        proof, _ = self.prepare(
            ["docker", "compose", "run", "web", "pytest"], env=env)
        # Only one container appeared, but it belongs to a different attempt.
        self.write_state([self.instance("x" * 64, attempt="someone-else",
                                        oneoff=True)])
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertFalse(finished["attested"], finished)
        self.assertIn("not uniquely observable", finished["binding_error"])
        self.assertIsNone(finished.get("container_id"))

    def test_unattestable_run_options_are_refused_before_any_docker_probe(self):
        self.write_state([])
        for option, pattern in (("--detach", "--detach"), ("-d", "--detach")):
            with self.subTest(option=option):
                self.log_path.unlink(missing_ok=True)
                with self.assertRaisesRegex(RuntimeError, pattern):
                    self.prepare(["docker", "compose", "run", option, "web",
                                  "pytest"])
                self.assertEqual(
                    self.probes(), [],
                    "the unverifiable recipe must stop before probing")

    def test_rm_is_adapted_to_a_foreground_attestable_launch(self):
        self.write_state([])
        proof, executed = self.prepare(
            ["docker", "compose", "run", "--rm", "web", "pytest"])
        self.assertNotIn("--rm", executed)
        self.assertEqual(proof["launch_adaptation"]["removed"], ["--rm"])
        self.assertEqual(proof["execution"]["plan_argv"],
                         ["docker", "compose", "run", "--rm", "web", "pytest"])
        self.assertTrue(self.probes())

    def test_observation_uses_execution_binary_not_ambient_docker(self):
        self.write_state([])
        env = self.check_env(ambient_bad=True)
        with patch.dict(os.environ, {"PATH": str(self.bad_bin) + os.pathsep
                                     + os.environ.get("PATH", "")}):
            proof, _ = self.prepare(
                ["docker", "compose", "run", "web", "pytest"], env=env)
            attempt = proof["attempt_id"]
            self.write_state([
                self.instance("c" * 64, attempt=attempt, oneoff=True)])
            finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertTrue(finished["attested"], finished)
        self.assertEqual(finished["docker_bin"],
                         os.path.realpath(self.valid_bin / "docker"))
        self.assertTrue(self.probes())
        self.assertTrue(all(item[0] == str(self.valid_bin / "docker")
                            for item in self.probes()), self.probes())

    def test_mismatched_project_context_is_refused_before_spawn(self):
        self.write_state([])
        for argv in (
                ["docker", "compose", "-p", "ghost", "run", "web", "pytest"],
                ["docker", "compose", "run", "web", "pytest"]):
            with self.subTest(argv=argv):
                env = self.check_env()
                if "-p" not in argv:
                    env["COMPOSE_PROJECT_NAME"] = "ghost"
                with self.assertRaisesRegex(RuntimeError, "mismatch"):
                    self.prepare(argv, env=env)

    def test_source_mount_of_another_checkout_is_refused(self):
        other = self.root / "elsewhere"
        other.mkdir()
        self.write_state([], config={
            "name": "demo",
            "services": {"web": {
                "image": IMAGE_REF, "working_dir": "/workspace",
                "volumes": [{"type": "bind", "source": str(other),
                             "target": "/workspace"}]}}})
        with self.assertRaisesRegex(RuntimeError, "does not bind"):
            self.prepare(["docker", "compose", "run", "web", "pytest"])


class ComposeExecBindingTests(FakeDockerCase):
    def two_running_instances(self):
        self.write_state([
            self.instance("1" * 64, number="1", name="demo_web_1"),
            self.instance("2" * 64, number="2", name="demo_web_2"),
        ])

    def test_exec_binds_the_indexed_container_and_its_mount(self):
        self.two_running_instances()
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "exec", "--index", "2", "web", "pytest"],
            env=env)
        resolved_docker = os.path.realpath(self.valid_bin / "docker")
        self.assertEqual(executed,
                         [resolved_docker, "exec", "2" * 64, "pytest"])
        self.assertEqual(proof["execution"]["argv"], executed)
        self.assertEqual(proof["execution"]["plan_argv"],
                         ["docker", "compose", "exec", "--index", "2", "web",
                          "pytest"])
        self.assertEqual(proof["execution"]["target"],
                         {"kind": "container", "id": "2" * 64})
        self.assertTrue(proof["attested"], proof)
        self.assertEqual(proof["container_id"], "2" * 64)
        self.assertEqual(proof["execution_context"]["container_id"], "2" * 64)
        self.assertEqual(proof["option_roles"]["--index"],
                         "container_index=2")
        self.assertTrue(proof["execution_bound"])
        self.assertEqual(proof["source_mount"]["source"],
                         str(self.project.resolve()))
        self.assertEqual(proof["image_id"], IMAGE_ID)
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertTrue(finished["attested"], finished)
        self.assertEqual(finished["container_binding"]["container_id"], "2" * 64)
        self.assertEqual(
            orc._docker_evidence_problem(
                {"argv": ["docker", "compose", "exec", "--index", "2", "web",
                          "pytest"],
                 "executed_argv": executed, "source_proof": finished},
                self.project),
            None)

    def test_exec_index_equals_form_and_default(self):
        self.two_running_instances()
        proof, _ = self.prepare(
            ["docker", "compose", "exec", "--index=2", "web", "pytest"])
        self.assertEqual(proof["container_id"], "2" * 64)
        # Compose's effective default index is 1; it is honoured explicitly
        # rather than taking whatever container `ps` listed first.
        default_proof, _ = self.prepare(
            ["docker", "compose", "exec", "web", "pytest"])
        self.assertEqual(default_proof["container_id"], "1" * 64)

    def test_exec_without_container_number_labels_is_refused_when_ambiguous(self):
        self.write_state([
            self.instance("1" * 64, number=None, name="demo_web_a"),
            self.instance("2" * 64, number=None, name="demo_web_b"),
        ])
        with self.assertRaisesRegex(RuntimeError, "Cannot resolve"):
            self.prepare(["docker", "compose", "exec", "web", "pytest"])

    def test_exec_refuses_when_the_index_cannot_be_resolved(self):
        self.write_state([
            self.instance("1" * 64, number="1", name="demo_web_1"),
            self.instance("2" * 64, number="2", name="demo_web_2"),
        ])
        with self.assertRaisesRegex(RuntimeError, "Cannot resolve"):
            self.prepare(
                ["docker", "compose", "exec", "--index", "7", "web", "pytest"])

    def test_exec_container_is_reverified_after_the_check(self):
        self.two_running_instances()
        env = self.check_env()
        proof, _ = self.prepare(
            ["docker", "compose", "exec", "--index", "2", "web", "pytest"],
            env=env)
        self.write_state([self.instance("1" * 64, number="1")])
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertFalse(finished["attested"], finished)
        self.assertIn("no longer observable", finished["binding_error"])

    def test_exec_ignores_leftover_one_off_containers(self):
        self.write_state([
            self.instance("r" * 64, number="1", oneoff=True,
                          name="demo_web_run_old"),
            self.instance("2" * 64, number="1", oneoff=False,
                          name="demo_web_1"),
        ])
        proof, _ = self.prepare(
            ["docker", "compose", "exec", "--index", "1", "web", "pytest"])
        self.assertEqual(proof["container_id"], "2" * 64)


class DockerAcceptanceBindingTests(FakeDockerCase):
    def _finalized(self):
        self.write_state([])
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "run", "web", "pytest"], env=env)
        self.write_state([
            self.instance("c" * 64, attempt=proof["attempt_id"], oneoff=True)])
        proof = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertTrue(proof["attested"], proof)
        command = {"argv": ["docker", "compose", "run", "web", "pytest"],
                   "executed_argv": executed, "source_proof": proof}
        return proof, command

    def test_execution_bound_proof_is_accepted(self):
        _, command = self._finalized()
        self.assertIsNone(
            orc._docker_evidence_problem(command, self.project), command)

    def test_accepted_proof_requires_the_executed_argv_and_attempt_binding(self):
        proof, command = self._finalized()
        tampered = dict(command, executed_argv=command["argv"])
        self.assertIn("differs", orc._docker_evidence_problem(
            tampered, self.project))

        unbound = dict(proof)
        unbound["execution_bound"] = False
        self.assertIn("not bound", orc._docker_evidence_problem(
            {"argv": command["argv"], "source_proof": unbound}, self.project))

        no_attempt = dict(proof)
        no_attempt["attempt_label"] = None
        self.assertIsNotNone(orc._docker_evidence_problem(
            {"argv": command["argv"], "source_proof": no_attempt}, self.project))


class RunChecksBeforeSpawnTests(unittest.TestCase):
    """The live path passes the adapted, attestable argv to the guarded spawn."""

    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def test_compose_run_rm_is_adapted_before_the_check_is_started(self):
        argv = ["docker", "compose", "run", "--rm", "web", "pytest"]
        adapted = ["docker", "compose", "run", "--label",
                   "abdullah.attempt=test", "web", "pytest"]
        self.state.update({
            "plan": {"contract_version": 2, "status": "complete",
                     "summary": "plan", "invariants": ["no edits"],
                     "batches": [{"title": "docker", "goal": "verify",
                                  "acceptance": ["works"], "checks": [argv],
                                  "risk": "ordinary"}],
                     "blocker": "",
                     "required_exploration": {"job_id": "",
                                              "scope_satisfied": True}},
            "plan_version": "plan-b02", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0})
        orc.save(self.rundir, self.state)

        class FakeProc:
            pid = os.getpid()
            returncode = 0

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        inspection = {"stopped": True, "survivors": [], "reasons": [],
                      "liveness": {"alive": False}}
        proof = {"kind": "compose-run", "attested": True,
                 "launch_adaptation": {"removed": ["--rm"]}}
        with patch.object(orc, "prepare_docker_check",
                          return_value=(proof, adapted)) as prepare, \
                patch.object(orc, "_spawn_guarded",
                             return_value=(FakeProc(), None)) as spawn, \
                patch.object(orc, "_wait_launch", return_value=None), \
                patch.object(orc, "process_identity",
                             return_value={"pid": os.getpid(),
                                           "pid_start": 1}), \
                patch.object(orc, "finalize_docker_source",
                             side_effect=lambda proof, project, **kwargs: {
                                 **proof, "attested": True}), \
                patch.object(orc, "cleanup_docker_check",
                             return_value={"removed": True,
                                           "error": None}) as cleanup, \
                patch.object(orc, "inspect_execution", return_value=inspection):
            evidence = orc.run_checks(self.rundir, self.state,
                                      shipped_config(), self.project,
                                      {"title": "docker", "checks": [argv]})
        prepare.assert_called_once()
        self.assertIn("--rm", prepare.call_args.args[1])
        spawn.assert_called_once()
        self.assertNotIn("--rm", spawn.call_args.args[0])
        cleanup.assert_called_once()
        self.assertTrue(evidence["cleanup"][0]["removed"])
        self.assertTrue(evidence["passed"], evidence)
        self.assertIsNone(self.state.get("active_check"))

    def test_unsuccessful_check_still_cleans_up_the_attempt_container(self):
        argv = ["docker", "compose", "run", "--rm", "web", "pytest"]
        adapted = ["docker", "compose", "run", "--label",
                   "abdullah.attempt=test", "web", "pytest"]
        proof = {"kind": "compose-run", "attested": True,
                 "launch_adaptation": {"removed": ["--rm"]}}
        self.state.update({
            "plan": {"contract_version": 2, "status": "complete",
                     "summary": "plan", "invariants": ["no edits"],
                     "batches": [{"title": "docker", "goal": "verify",
                                  "acceptance": ["works"], "checks": [argv],
                                  "risk": "ordinary"}],
                     "blocker": "",
                     "required_exploration": {"job_id": "",
                                              "scope_satisfied": True}},
            "plan_version": "plan-b02-failed", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0})
        orc.save(self.rundir, self.state)

        class FakeProc:
            pid = os.getpid()
            returncode = 1

            def poll(self):
                return 1

            def wait(self, timeout=None):
                return 1

        inspection = {"stopped": True, "survivors": [], "reasons": [],
                      "liveness": {"alive": False}}
        with patch.object(orc, "prepare_docker_check",
                          return_value=(proof, adapted)), \
                patch.object(orc, "_spawn_guarded",
                             return_value=(FakeProc(), None)), \
                patch.object(orc, "_wait_launch", return_value=None), \
                patch.object(orc, "process_identity",
                             return_value={"pid": os.getpid(),
                                           "pid_start": 1}), \
                patch.object(orc, "finalize_docker_source",
                             side_effect=lambda proof, project, **kwargs: {
                                 **proof, "attested": True}), \
                patch.object(orc, "cleanup_docker_check",
                             return_value={"removed": True,
                                           "error": None}) as cleanup, \
                patch.object(orc, "inspect_execution", return_value=inspection):
            evidence = orc.run_checks(self.rundir, self.state,
                                      shipped_config(), self.project,
                                      {"title": "docker", "checks": [argv]})
        cleanup.assert_called_once()
        self.assertFalse(evidence["passed"])
        self.assertEqual(evidence["commands"][0]["returncode"], 1)
        self.assertTrue(evidence["cleanup"][0]["removed"])

    def test_interrupted_check_cleans_up_its_attempt_container(self):
        argv = ["docker", "compose", "run", "--rm", "web", "pytest"]
        proof = {"kind": "compose-run", "attested": False,
                 "attempt_id": "attempt-interrupted",
                 "attempt_label": "abdullah.attempt=attempt-interrupted",
                 "service": "web", "docker_bin": "docker", "docker_env": {},
                 "probe_prefix": [],
                 "launch_adaptation": {"removed": ["--rm"]},
                 "execution_context": {
                     "operation": "run", "attempt_id": "attempt-interrupted",
                     "attempt_label": "abdullah.attempt=attempt-interrupted"}}
        self.state.update({
            "plan": {"contract_version": 2, "status": "complete",
                     "summary": "plan", "invariants": ["no edits"],
                     "batches": [{"title": "docker", "goal": "verify",
                                  "acceptance": ["works"], "checks": [argv],
                                  "risk": "ordinary"}],
                     "blocker": "",
                     "required_exploration": {"job_id": "",
                                              "scope_satisfied": True}},
            "plan_version": "plan-b02-interrupted", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0})
        orc.save(self.rundir, self.state)
        with patch.object(orc, "prepare_docker_check",
                          return_value=(proof, argv)), \
                patch.object(orc, "_spawn_guarded",
                             side_effect=RuntimeError("spawn interrupted")), \
                patch.object(orc, "cleanup_docker_attempt",
                             return_value={"attempted": True, "removed": True,
                                           "error": None}) as cleanup:
            with self.assertRaisesRegex(RuntimeError, "spawn interrupted"):
                orc.run_checks(self.rundir, self.state, shipped_config(),
                               self.project, {"title": "docker",
                                              "checks": [argv]})
        cleanup.assert_called_once()
        saved = orc.read_json(self.rundir / "state.json")
        self.assertTrue(saved["active_check"]["cleanup"]["removed"])


if __name__ == "__main__":
    unittest.main()
