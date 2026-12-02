"""B03 R01: execute the admitted Docker target, not a re-selected one.

Finding 2: ``prepare_docker_check`` resolved the indexed service container but
returned the original ``docker compose exec --index N ...`` argv.  The guarded
spawn ran that argv, so Compose selected the container again; inspecting the
earlier container proved only that it remained observable, not that the command
ran there.  The launch also used the bare ``docker`` token while inspection used
the resolved binary.

These regressions drive a real fake ``docker`` executable (no daemon, no
network).  They require that one admitted execution record (binary, context,
mount, target) is used for both observation and execution, that an admitted
``compose exec`` becomes exact-ID ``docker exec``, and that untranslatable
options are refused before spawn.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_orchestrator as baseline  # noqa: E402
import test_b02_r01_docker_binding as b02  # noqa: E402

orc = baseline.orc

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
    if sub == "run":
        emit("ran\\n")
        sys.exit(0)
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

if argv[:1] == ["exec"]:
    emit("checked\\n")
    sys.exit(0)

fail("unsupported docker " + json.dumps(argv))
'''


class ExecTranslationTests(b02.FakeDockerCase):
    def setUp(self):
        super().setUp()
        self._script(self.valid_bin / "docker", FAKE_DOCKER)

    def two_running_instances(self):
        self.write_state([
            self.instance("1" * 64, number="1", name="demo_web_1"),
            self.instance("2" * 64, number="2", name="demo_web_2"),
        ])

    def resolved_docker(self):
        return os.path.realpath(self.valid_bin / "docker")

    def test_indexed_exec_becomes_exact_container_id_exec(self):
        self.two_running_instances()
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "exec", "--index", "2", "web", "pytest"],
            env=env)
        docker = self.resolved_docker()
        self.assertEqual(executed, [docker, "exec", "2" * 64, "pytest"])
        self.assertEqual(proof["execution"]["argv"], executed)
        self.assertEqual(proof["execution"]["plan_argv"],
                         ["docker", "compose", "exec", "--index", "2", "web",
                          "pytest"])
        self.assertEqual(proof["execution"]["binary"], docker)
        self.assertEqual(proof["execution"]["target"],
                         {"kind": "container", "id": "2" * 64})
        self.assertEqual(proof["execution"]["env"], proof["docker_env"])
        self.assertEqual(proof["execution"]["mount"]["source"],
                         str(self.project.resolve()))
        self.assertEqual(proof["docker_bin"], docker)

        # Launching the admitted argv really enters the held container; every
        # logged call, observation or execution, used the resolved binary.
        subprocess.run(executed, cwd=self.project, env=env, check=True)
        self.assertEqual(self.probes()[-1], [docker, "exec", "2" * 64,
                                             "pytest"])
        self.assertTrue(all(item[0] == docker for item in self.probes()),
                        self.probes())

    def test_selection_change_after_discovery_still_runs_the_admitted_container(self):
        self.two_running_instances()
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "exec", "--index", "2", "web", "pytest"],
            env=env)
        # The instance the next Compose selection would pick disappears or
        # changes; a re-resolving compose exec would now target "1".
        self.write_state([self.instance("1" * 64, number="1",
                                        name="demo_web_1")])
        self.assertEqual(executed, [self.resolved_docker(), "exec", "2" * 64,
                                    "pytest"])
        subprocess.run(executed, cwd=self.project, env=env, check=True)
        self.assertEqual(self.probes()[-1],
                         [self.resolved_docker(), "exec", "2" * 64, "pytest"])
        # Attribution is not silently transferred to the surviving instance.
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertFalse(finished["attested"], finished)
        self.assertIn("no longer observable", finished["binding_error"])

    def test_observation_and_execution_share_binary_and_context(self):
        self.two_running_instances()
        env = self.check_env()
        env.update({
            "DOCKER_HOST": "unix:///run/user/1000/admitted.sock",
            "DOCKER_CONTEXT": "admitted-context",
        })
        with patch.dict(os.environ, {"PATH": str(self.bad_bin) + os.pathsep
                                     + os.environ.get("PATH", "")}):
            proof, executed = self.prepare(
                ["docker", "compose", "exec", "web", "pytest"], env=env)
        docker = self.resolved_docker()
        self.assertEqual(proof["docker_bin"], docker)
        self.assertEqual(proof["execution"]["binary"], docker)
        self.assertEqual(proof["execution"]["env"], {
            "DOCKER_HOST": "unix:///run/user/1000/admitted.sock",
            "DOCKER_CONTEXT": "admitted-context",
        })
        self.assertTrue(self.probes())
        self.assertTrue(all(item[0] == docker for item in self.probes()),
                        self.probes())
        self.assertEqual(executed[0], docker)

    def test_untranslatable_exec_options_are_refused_before_spawn(self):
        self.two_running_instances()
        for option, pattern in (("--detach", "detach"), ("-d", "detach"),
                                ("--build", "docker exec"),
                                ("--rm", "docker exec")):
            with self.subTest(option=option):
                with self.assertRaisesRegex(RuntimeError, pattern):
                    self.prepare(
                        ["docker", "compose", "exec", option, "web", "pytest"])

    def test_admitted_exec_flags_are_mapped_exactly(self):
        self.two_running_instances()
        proof, executed = self.prepare(
            ["docker", "compose", "exec", "-T", "--workdir=/workspace",
             "web", "pytest"])
        self.assertEqual(executed,
                         [self.resolved_docker(), "exec", "-w", "/workspace",
                          "1" * 64, "pytest"])
        self.assertEqual(proof["container_id"], "1" * 64)


class RunAndReuseTests(b02.FakeDockerCase):
    def setUp(self):
        super().setUp()
        self._script(self.valid_bin / "docker", FAKE_DOCKER)

    def test_ordinary_labelled_run_uses_the_resolved_binary(self):
        self.write_state([])
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "run", "web", "pytest"], env=env)
        docker = os.path.realpath(self.valid_bin / "docker")
        attempt = proof["attempt_id"]
        self.assertEqual(executed,
                         [docker, "compose", "run", "--label",
                          f"abdullah.attempt={attempt}", "web", "pytest"])
        self.assertEqual(proof["execution"]["target"],
                         {"kind": "run", "label": f"abdullah.attempt={attempt}"})
        self.assertEqual(proof["execution"]["binary"], docker)
        subprocess.run(executed, cwd=self.project, env=env, check=True)
        self.assertEqual(self.probes()[-1], executed)

        self.write_state([
            self.instance("c" * 64, attempt=attempt, oneoff=True)])
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertTrue(finished["attested"], finished)
        self.assertEqual(finished["execution"]["argv"], executed)
        self.assertIsNone(orc._docker_evidence_problem(
            {"argv": ["docker", "compose", "run", "web", "pytest"],
             "executed_argv": executed, "source_proof": finished},
            self.project))

    def test_reuse_requires_the_admitted_execution_record(self):
        self.write_state([])
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "run", "web", "pytest"], env=env)
        self.write_state([
            self.instance("c" * 64, attempt=proof["attempt_id"], oneoff=True)])
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertTrue(finished["attested"], finished)
        command = {"argv": ["docker", "compose", "run", "web", "pytest"],
                   "executed_argv": executed, "source_proof": finished}
        self.assertIsNone(orc._docker_evidence_problem(command, self.project))

        other_binary = copy.deepcopy(finished)
        other_binary["execution"]["binary"] = str(self.bad_bin / "docker")
        self.assertIn("execution binary", orc._docker_evidence_problem(
            dict(command, source_proof=other_binary), self.project))

        other_context = copy.deepcopy(finished)
        other_context["execution"]["env"] = {"DOCKER_CONTEXT": "elsewhere"}
        self.assertIn("context differs", orc._docker_evidence_problem(
            dict(command, source_proof=other_context), self.project))

        unlabelled = copy.deepcopy(finished)
        unlabelled["execution"]["argv"] = [
            item for item in executed if not item.startswith("abdullah.attempt=")]
        self.assertIn("attempt label", orc._docker_evidence_problem(
            dict(command, source_proof=unlabelled), self.project))

    def test_exec_reuse_requires_the_admitted_container_id(self):
        self.write_state([
            self.instance("1" * 64, number="1", name="demo_web_1"),
            self.instance("2" * 64, number="2", name="demo_web_2"),
        ])
        env = self.check_env()
        proof, executed = self.prepare(
            ["docker", "compose", "exec", "--index", "2", "web", "pytest"],
            env=env)
        finished = orc.finalize_docker_source(proof, self.project, env=env)
        self.assertTrue(finished["attested"], finished)
        command = {"argv": ["docker", "compose", "exec", "--index", "2",
                            "web", "pytest"],
                   "executed_argv": executed, "source_proof": finished}
        self.assertIsNone(orc._docker_evidence_problem(command, self.project))

        redirected = copy.deepcopy(finished)
        redirected["execution"]["target"] = {"kind": "container", "id": "1" * 64}
        self.assertIn("admitted container id", orc._docker_evidence_problem(
            dict(command, source_proof=redirected), self.project))

        bare_compose = copy.deepcopy(finished)
        bare_compose["execution"]["argv"] = command["argv"]
        self.assertIn("container id", orc._docker_evidence_problem(
            dict(command, source_proof=bare_compose), self.project))

        unbound_execution = dict(command, executed_argv=command["argv"])
        self.assertIn("differs", orc._docker_evidence_problem(
            dict(unbound_execution, source_proof=finished), self.project))

    def test_compose_run_rm_is_still_refused_before_spawn(self):
        self.write_state([])
        with self.assertRaisesRegex(RuntimeError, "rm"):
            self.prepare(["docker", "compose", "run", "--rm", "web", "pytest"])


class GuardedSpawnBoundaryTests(unittest.TestCase):
    """The live call site passes the admitted binary and context to the guard."""

    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.fake_home = self.root / "fake-docker"
        self.fake_home.mkdir()
        self.valid_bin = self.fake_home / "bin"
        self.valid_bin.mkdir()
        script = self.valid_bin / "docker"
        script.write_text(FAKE_DOCKER)
        script.chmod(0o755)
        self.state_path = self.fake_home / "state.json"
        self.log_path = self.fake_home / "docker.log"
        self.state_path.write_text(json.dumps({
            "image_id": b02.IMAGE_ID, "image_ref": b02.IMAGE_REF,
            "config": {
                "name": "demo",
                "services": {"web": {
                    "image": b02.IMAGE_REF,
                    "working_dir": "/workspace",
                    "volumes": [{"type": "bind",
                                 "source": str(self.project),
                                 "target": "/workspace"}]}},
            },
            "containers": [
                b02.container("1" * 64, number="1", name="demo_web_1",
                              source=str(self.project)),
                b02.container("2" * 64, number="2", name="demo_web_2",
                              source=str(self.project)),
            ],
        }))
        self.docker_env = {
            "FAKE_DOCKER_STATE": str(self.state_path),
            "FAKE_DOCKER_LOG": str(self.log_path),
            "DOCKER_HOST": "unix:///run/user/1000/admitted.sock",
            "DOCKER_CONTEXT": "admitted-context",
            "PATH": str(self.valid_bin) + os.pathsep + os.environ.get("PATH", ""),
        }

    def test_run_checks_spawns_the_admitted_exec_argv_and_context(self):
        argv = ["docker", "compose", "exec", "--index", "2", "web", "pytest"]
        self.state.update({
            "plan": {"contract_version": 2, "status": "complete",
                     "summary": "plan", "invariants": ["no edits"],
                     "batches": [{"title": "docker", "goal": "verify",
                                  "acceptance": ["works"], "checks": [argv],
                                  "risk": "ordinary"}],
                     "blocker": "",
                     "required_exploration": {"job_id": "",
                                              "scope_satisfied": True}},
            "plan_version": "plan-b03", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0})
        orc.save(self.rundir, self.state)
        captured = {}

        class SpawnBoundary(Exception):
            pass

        def fake_spawn(command, cwd, env, log_stream, **kwargs):
            captured["command"] = list(command)
            captured["env"] = dict(env)
            captured["cwd"] = str(cwd)
            raise SpawnBoundary

        with patch.dict(os.environ, self.docker_env):
            with patch.object(orc, "_spawn_guarded", side_effect=fake_spawn):
                with self.assertRaises(SpawnBoundary):
                    orc.run_checks(self.rundir, self.state, b02.shipped_config(),
                                   self.project,
                                   {"title": "docker", "checks": [argv]})

        docker = os.path.realpath(self.valid_bin / "docker")
        self.assertEqual(captured["command"],
                         [docker, "exec", "2" * 64, "pytest"])
        self.assertEqual(captured["env"]["DOCKER_HOST"],
                         "unix:///run/user/1000/admitted.sock")
        self.assertEqual(captured["env"]["DOCKER_CONTEXT"], "admitted-context")
        self.assertTrue(all(item[0] == docker for item in self.probes()),
                        self.probes())
        # The approved plan argv stays recorded separately from the effective
        # executable argv.
        self.assertEqual(self.state["active_check"]["argv"], argv)

    def probes(self):
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in
                self.log_path.read_text().splitlines() if line.strip()]


if __name__ == "__main__":
    unittest.main()
