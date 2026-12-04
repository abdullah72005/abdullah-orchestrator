#!/usr/bin/env python3
"""Prepare or supervisor-verify a disposable v1.3.2 Desktop coordinator trial.

A: the fixture only creates the run; Desktop controls every stage.
B: the fixture prepares the plan and starts the Implementer attempt; Desktop
   attaches to that prestarted attempt with an honest notice.
C: the fixture prepares plan/implement/verify; Desktop reviews, hits one real
   one-shot Reviewer provider reset, reconciles, resumes and retries once.

``--verify-supervisor`` exercises A/B/C with fake workers and no Desktop.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[2]
MARKER = ".abdullah-desktop-trial-v132"
FIXTURE_VERSION = "1.3.2"


def _revision():
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=CHECKOUT,
                          capture_output=True, text=True).stdout.strip() or "unavailable"


def _tree():
    return subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=CHECKOUT,
                          capture_output=True, text=True).stdout.strip() or "unavailable"


def _distro():
    return os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"


def _owned(root):
    try:
        marker = json.loads((root / MARKER).read_text())
    except (OSError, ValueError):
        return False
    return isinstance(marker, dict) and marker.get("fixture") == FIXTURE_VERSION


def _mark_owned(root):
    (root / MARKER).write_text(json.dumps({
        "fixture": FIXTURE_VERSION, "checkout": str(CHECKOUT),
        "source_revision": _revision(), "source_tree": _tree()}, indent=2))


def _run(cmd, **kwargs):
    subprocess.run(cmd, check=True, capture_output=True, text=True, **kwargs)


def _fixture_env(root):
    fakebin = root / "bin"
    env = dict(os.environ)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CODEX_HOME"):
        env.pop(key, None)
    env.update({
        "ABDULLAH_STATE_DIR": str(root / "state"),
        "ABDULLAH_CONFIG": str(root / "config.json"),
        "ABDULLAH_CHECKOUT_REGISTRY": str(root / "checkouts.json"),
        "HOME": str(root / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "",
        "PATH": str(fakebin) + ":/usr/local/bin:/usr/bin:/bin",
        "FAKE_HISTORY": str(root / "history"),
        "FAKE_RELEASE": str(root / "release"),
    })
    return env


def _build(root, hold_seconds):
    for directory in (root, root / "state", root / "home", root / "bin"):
        directory.mkdir(parents=True, exist_ok=True)
    _mark_owned(root)
    project = root / "project"
    project.mkdir()
    (project / "app.py").write_text("value = 1\n")
    _run(["git", "init", "-q"], cwd=project)
    _run(["git", "config", "user.name", "Trial"], cwd=project)
    _run(["git", "config", "user.email", "trial@example.com"], cwd=project)
    _run(["git", "add", "app.py"], cwd=project)
    _run(["git", "commit", "-qm", "baseline"], cwd=project)

    fake = root / "bin" / "fake_cli.py"
    shutil.copy2(HERE / "fake_cli.py", fake)
    fake.chmod(0o755)
    for name in ("codex", "opencode"):
        link = root / "bin" / name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(fake)

    config = json.loads((CHECKOUT / "scripts/config.example.json").read_text())
    config.setdefault("runtime", {})["opencode_version"] = "1.18.35"
    config.setdefault("authorization", {})["sensitive_cli_enabled"] = False
    (root / "config.json").write_text(json.dumps(config, indent=2))

    env = _fixture_env(root)
    exports = "".join(
        "export %s=%s\n" % (key, json.dumps(value))
        for key, value in env.items()
        if key in {"ABDULLAH_STATE_DIR", "ABDULLAH_CONFIG",
                   "ABDULLAH_CHECKOUT_REGISTRY", "HOME", "PATH",
                   "FAKE_HISTORY", "FAKE_RELEASE", "FAKE_REVIEW_RESET"})
    exports += "export FAKE_HOLD_SECONDS=%s\n" % json.dumps(str(hold_seconds))
    (root / "env.sh").write_text(exports)

    launcher = root / "launch-mcp.sh"
    launcher.write_text(
        "#!/bin/sh\n%s" "exec %s %s mcp\n" % (
            exports, json.dumps(sys.executable),
            json.dumps(str(CHECKOUT / "scripts/orchestrator.py"))))
    launcher.chmod(0o755)
    return project, env, launcher


def _load_orc(root, env):
    os.environ.update(env)
    os.environ["FAKE_HOLD_SECONDS"] = env.get("FAKE_HOLD_SECONDS", "600")
    sys.path.insert(0, str(CHECKOUT / "scripts"))
    import orchestrator as orc  # noqa: E402
    return orc


def _start(project, env, *, automatic=False):
    orc = _load_orc(None, env)
    started = orc.start_run(
        project=str(project), goal="Add a focused toy line to the disposable project",
        host="codex", skip_doctor=True, interactive=True,
        automatic=automatic)
    return orc, started["run_id"]


def _wait_for_stage_action(orc, run_id, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = orc.status_run(run_id)
        if status.get("next_action") in {"orchestrator_stage", "none"}:
            return status
        if status.get("next_action") in {"orchestrator_reconcile",
                                         "orchestrator_resume"}:
            return status
        time.sleep(0.2)
    raise RuntimeError("fixture wait timed out")


def _stage_until(orc, run_id, stop_phases=("review",), limit=12):
    stages = []
    for _ in range(limit):
        status = orc.status_run(run_id)
        action = status.get("next_action")
        if action == "none" or status.get("phase") in stop_phases:
            break
        if action != "orchestrator_stage":
            raise RuntimeError("unexpected continuation %r in fixture: %r"
                               % (action, status.get("pause_reason")))
        result = orc.stage_run(run_id)
        stages.append(result.get("stage"))
        if not result.get("ok", False):
            raise RuntimeError("fixture stage failed: %r" % (result,))
    return stages


def _release(root):
    (root / "release").touch()


def _toml(launcher, distro):
    return ("[mcp_servers.abdullah-desktop-trial]\n"
            'command = "wsl.exe"\n'
            "args = [\"-d\", %s, \"--\", %s]\n"
            "startup_timeout_sec = 60\ntool_timeout_sec = 18000\n"
            % (json.dumps(distro), json.dumps(str(launcher))))


def _prompt_a(run_id):
    return (
        "You are the controlling Codex coordinator for a disposable Abdullah "
        "Orchestrator v1.3.2 trial. Use only the MCP server "
        "`abdullah-desktop-trial` (orchestrator_* tools). Do not use shell or "
        "file tools and do not edit the host configuration.\n\n"
        "Scenario A. Run %s is running; no stage has been dispatched by the "
        "fixture. Call orchestrator_status, take its saved next_action, and "
        "invoke orchestrator_stage once per stage. Before each Desktop stage "
        "call, state the role or Supervisor, model and effort where relevant, "
        "task and expected output. After it returns, state the measured "
        "duration, outcome or verdict, material reason and saved next action.\n\n"
        "For the Implementer stage, keep the SAME original orchestrator_stage "
        "call alive until it returns. If the host yields it, keep waiting on the "
        "same call inside the same turn. A blocking foreground call that returns "
        "once is acceptable; state that the host blocked. Do not substitute a "
        "new stage call or final answer while pending is true or final_allowed "
        "is false. If the host genuinely ends the turn before that call "
        "returns, stop: \"A FAILED: turn ended before completion\". Continue "
        "through verify, review and acceptance without asking the user to "
        "continue. For verification, report completed/total supervisor checks "
        "while it runs and state that no model is active. Then reply once and "
        "give the run ID.\n" % run_id)


def _prompt_b(run_id, attempt):
    return (
        "You are the controlling Codex coordinator for a disposable Abdullah "
        "Orchestrator v1.3.2 trial. Use only the MCP server "
        "`abdullah-desktop-trial` (orchestrator_* tools). Do not use shell or "
        "file tools.\n\n"
        "Scenario B. The fixture, not this Desktop chat, dispatched the plan and "
        "started Implementer attempt %s for run %s. No Desktop dispatch "
        "announcement exists for that prestarted launch; record this as an "
        "attachment notice. Attach in this fresh turn without the original "
        "foreground handle: call orchestrator_wait with run_id \"%s\", "
        "attempt_id \"%s\" and timeout_seconds 20. While pending is true, call "
        "it again for the SAME attempt. Do not start a replacement Implementer "
        "and do not send a final answer while pending is true or final_allowed "
        "is false. When it returns, follow next_action through status and stage "
        "until none. Report a visible announcement and outcome for every "
        "Desktop-controlled stage after the attachment. Then reply once with "
        "the run ID.\n" % (attempt, run_id, run_id, attempt))


def _prompt_c(run_id):
    return (
        "You are the controlling Codex coordinator for a disposable Abdullah "
        "Orchestrator v1.3.2 trial. Use only the MCP server "
        "`abdullah-desktop-trial` (orchestrator_* tools). Do not use shell or "
        "file tools.\n\n"
        "Scenario C. Run %s has completed plan, implementation and supervisor "
        "verification. Call orchestrator_stage once for review. The first "
        "Reviewer dispatch is expected to fail with a provider connection "
        "reset; report that failure truthfully and do not invent an approval. "
        "Follow the saved action: call orchestrator_reconcile (ordinary MCP) to "
        "prove the stopped attempt, then orchestrator_resume (ordinary MCP), "
        "then orchestrator_stage once to retry ONLY the Reviewer. The passing "
        "verification record and its digest must stay unchanged and checks must "
        "not run again. Continue through acceptance without asking the user. "
        "Report both Reviewer attempts, the retry, and the final outcome. Then "
        "reply once with the run ID.\n" % run_id)


def _prompt_d(run_id):
    return (
        "You are the controlling Codex coordinator for a disposable Abdullah "
        "Orchestrator v1.3.2 automatic run. Use only the MCP server "
        "`abdullah-desktop-trial` (orchestrator_* tools). Do not use shell or "
        "file tools.\n\n"
        "Scenario D. Run %s is a normal automatic run whose durable per-run "
        "owner is already progressing. Call orchestrator_attach with run_id "
        "\"%s\" and report the canonical status, owner state and current "
        "attempt. Do not call orchestrator_stage to dispatch a replacement. "
        "End your controlling turn while the worker is still live. In a fresh "
        "chat, attach again to the same run; report continuation or completion, "
        "the same verification digest if shown, and the final next_action. The "
        "run must complete without a second worker launch or a user continue "
        "message. Then reply once with the run ID.\n" % (run_id, run_id))


def _start_implementer(root, run_id):
    log = (root / "implementer-stage.log").open("w")
    child = subprocess.Popen(
        [sys.executable, __file__, "--root", str(root), "--internal-stage", run_id],
        env=_fixture_env(root), start_new_session=True,
        stdout=log, stderr=subprocess.STDOUT)
    orc = _load_orc(root, _fixture_env(root))
    deadline = time.monotonic() + 60
    attempt = None
    while time.monotonic() < deadline:
        progress = orc.status_run(run_id).get("stage_progress") or {}
        if progress.get("attempt_id") and progress.get("active"):
            attempt = progress["attempt_id"]
            break
        if child.poll() is not None:
            raise RuntimeError("Implementer exited before admission")
        time.sleep(0.5)
    if not attempt:
        raise RuntimeError("no live Implementer attempt within 60s")
    return attempt, child.pid


def _prepare_verify(root, orc, run_id):
    _release(root)
    stages = _stage_until(orc, run_id, stop_phases=("review",))
    verification = (orc.read_json(Path(root) / "state" / run_id / "state.json")
                    .get("verification") or {})
    return stages, verification


def _wait_complete(orc, run_id, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = orc.read_json(Path(orc.run_path(run_id)) / "state.json")
        if state.get("status") in {"complete", "cancelled", "blocked"}:
            return state
        time.sleep(0.2)
    raise RuntimeError("automatic fixture did not finish")


def _verify_supervisor(root, project, env, scenario):
    orc, run_id = _start(project, env, automatic=(scenario == "D"))
    setup = []
    desktop_expected = []
    verification = {}
    review_attempts = []
    if scenario == "D":
        # The fixture starts a normal automatic run.  Its durable owner plans
        # and dispatches the Implementer without a Desktop stage call; ending or
        # closing the fixture-side connection cannot stop it.
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            progress = orc.status_run(run_id).get("stage_progress") or {}
            if progress.get("phase") == "implement" and progress.get("active"):
                break
            time.sleep(0.2)
        _release(root)
        state = _wait_complete(orc, run_id)
        setup = [{"stage": "automatic", "dispatched": "owner"}]
        desktop = []
        desktop_expected = []
    elif scenario == "A":
        desktop_expected = ["plan", "implement", "verify", "review", "accept"]
        _release(root)
        stages = _stage_until(orc, run_id, stop_phases=())
        setup = [{"stage": "none", "dispatched": "desktop"}]
        desktop = stages
    elif scenario == "B":
        plan = orc.stage_run(run_id)
        setup.append({"stage": "plan", "dispatched": "fixture",
                      "outcome": plan.get("outcome")})
        attempt, pid = _start_implementer(root, run_id)
        _release(root)
        _wait_for_stage_action(orc, run_id)
        stages = _stage_until(orc, run_id, stop_phases=())
        desktop_expected = ["verify", "review", "accept"]
        setup.append({"stage": "implement", "dispatched": "fixture",
                      "attempt": attempt, "pid": pid})
        desktop = stages
    elif scenario == "C":
        setup_stages, verification = _prepare_verify(root, orc, run_id)
        setup.extend({"stage": name, "dispatched": "fixture"}
                     for name in setup_stages)
        verification_sha = (verification.get("record_sha256")
                            or orc._sha256_file(Path(verification["path"])))
        reset = root / "reviewer-reset"
        os.environ["FAKE_REVIEW_RESET"] = str(reset)
        first = orc.stage_run(run_id)
        if first.get("ok", False) or first.get("stage") != "review":
            raise RuntimeError("expected one Reviewer reset failure: %r" % (first,))
        state = orc.read_json(Path(root) / "state" / run_id / "state.json")
        review_attempts.append({
            "job_id": (state.get("failed_jobs") or [{}])[-1].get("id"),
            "outcome": "provider_reset"})
        reconciled = orc.reconcile_run(run_id)
        if reconciled.get("status") != "paused":
            raise RuntimeError("fixture reconcile failed: %r" % (reconciled,))
        resumed = orc.resume_run(run_id)
        if not resumed.get("ok", False):
            raise RuntimeError("fixture resume failed: %r" % (resumed,))
        before_retry = orc.read_json(Path(root) / "state" / run_id / "state.json")
        if (before_retry.get("verification") or {}).get("record_sha256") != verification_sha:
            raise RuntimeError("verification digest changed before retry")
        second = orc.stage_run(run_id)
        if not second.get("ok", False) or second.get("stage") != "review":
            raise RuntimeError("Reviewer retry failed: %r" % (second,))
        state = orc.read_json(Path(root) / "state" / run_id / "state.json")
        review_attempts.append({
            "job_id": (state.get("completed_jobs") or [{}])[-1].get("id"),
            "outcome": "complete"})
        after_retry = state.get("verification") or {}
        if (after_retry.get("record_sha256") or verification_sha) != verification_sha:
            raise RuntimeError("verification digest changed after Reviewer retry")
        desktop = ["review", "review"]
        desktop.extend(_stage_until(orc, run_id, stop_phases=()))
        desktop_expected = ["review", "review", "accept"]
        verification = {**verification, "record_sha256": verification_sha}
    else:
        raise ValueError("unknown scenario")

    state = orc.read_json(Path(root) / "state" / run_id / "state.json")
    summary = {
        "fixture_version": FIXTURE_VERSION, "scenario": scenario,
        "root": str(root), "project": str(project), "run_id": run_id,
        "source_revision": _revision(), "source_tree": _tree(),
        "setup_stages": setup, "desktop_calls_expected": desktop_expected,
        "desktop_observed": desktop,
        "verification_sha256": (verification.get("record_sha256")
                                or (orc._sha256_file(Path(verification["path"]))
                                    if verification.get("path") else None)),
        "reviewer_attempts": review_attempts,
        "supervisor_state": ("accepted" if state.get("status") == "complete"
                             and (state.get("final_verdict") or {}).get("verdict")
                             == "approved" else "not_accepted"),
        "status": state.get("status"),
        "phase": state.get("phase"),
        "transport": "wsl2-mcp",
    }
    if scenario == "B":
        summary["attempt_id"] = setup[-1]["attempt"]
        summary["attachment"] = {
            "mode": "prestarted", "attempt_id": setup[-1]["attempt"],
            "notice": ("fixture dispatched plan and started Implementer "
                       "attempt before this Desktop turn")}
    if scenario == "D":
        summary.update({
            "automatic": True,
            "continuation": orc.continuation_owner_status(run_id),
            "note": ("Automatic run; Desktop attaches by run id, may end its "
                     "turn, and a fresh chat attaches to the same run."),
        })
    (Path(root) / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root")
    parser.add_argument("--scenario", choices=("A", "B", "C", "D"), default="A")
    parser.add_argument("--hold-seconds", type=int, default=600)
    parser.add_argument("--release-after", type=int, default=0)
    parser.add_argument("--internal-stage")
    parser.add_argument("--verify-supervisor", action="store_true")
    parser.add_argument("--force", action="store_true")
    options = parser.parse_args()

    if options.internal_stage:
        root = Path(options.root).expanduser().resolve()
        orc = _load_orc(root, _fixture_env(root))
        result = orc.stage_run(options.internal_stage)
        print(json.dumps({"ok": result.get("ok"),
                          "stage": result.get("stage"),
                          "outcome": result.get("outcome")}))
        return 0

    if options.root:
        root = Path(options.root).expanduser().resolve()
        if root.exists() and any(root.iterdir()):
            if not (_owned(root) and options.force):
                raise SystemExit("refusing to replace unowned root %s" % root)
            shutil.rmtree(root)
    else:
        root = Path(tempfile.mkdtemp(prefix="abdullah-desktop-v132-",
                                     dir="/tmp/opencode"))

    if options.scenario == "C" and not options.verify_supervisor:
        os.environ["FAKE_REVIEW_RESET"] = str(root / "reviewer-reset")
    project, env, launcher = _build(root, options.hold_seconds)
    if options.verify_supervisor:
        return 0 if _verify_supervisor(root, project, env, options.scenario) else 1

    orc, run_id = _start(project, env, automatic=(options.scenario == "D"))
    summary = {
        "fixture_version": FIXTURE_VERSION, "scenario": options.scenario,
        "automatic": options.scenario == "D",
        "root": str(root), "project": str(project), "run_id": run_id,
        "checkout": str(CHECKOUT), "source_revision": _revision(),
        "source_tree": _tree(), "transport": "wsl2-mcp",
        "launch_mcp": str(launcher),
        "mcp_registration": _toml(launcher, _distro()),
        "release_file": str(root / "release"),
        "release_command": "touch %s" % (root / "release"),
        "desktop_trace_template": str(HERE / "desktop-trace-template.json"),
        "verification_sha256": None,
        "reviewer_attempts": [],
        "supervisor_state": "pending",
        "setup_stages": [],
        "desktop_calls_expected": [],
    }
    if options.scenario == "A":
        summary["desktop_calls_expected"] = [
            "plan", "implement", "verify", "review", "accept"]
        summary["prompt"] = _prompt_a(run_id)
        summary["prompt_file"] = str(root / "prompt-a.md")
    elif options.scenario == "B":
        plan = orc.stage_run(run_id)
        summary["setup_stages"] = [{"stage": "plan", "dispatched": "fixture",
                                    "outcome": plan.get("outcome")}]
        attempt, pid = _start_implementer(root, run_id)
        summary.update({
            "attempt_id": attempt, "implementer_stage_pid": pid,
            "setup_stages": summary["setup_stages"] + [{
                "stage": "implement", "dispatched": "fixture",
                "attempt": attempt}],
            "attachment": {"mode": "prestarted", "attempt_id": attempt,
                           "notice": ("fixture dispatched plan and started "
                                      "Implementer attempt before this Desktop "
                                      "turn")},
            "desktop_calls_expected": ["verify", "review", "accept"]})
        summary["prompt"] = _prompt_b(run_id, attempt)
        summary["prompt_file"] = str(root / "prompt-b.md")
    elif options.scenario == "C":
        setup_stages, verification = _prepare_verify(root, orc, run_id)
        summary["setup_stages"] = [{"stage": name, "dispatched": "fixture"}
                                   for name in setup_stages]
        summary["verification_sha256"] = (verification.get("record_sha256")
                                          or orc._sha256_file(Path(verification["path"])))
        reset = root / "reviewer-reset"
        os.environ["FAKE_REVIEW_RESET"] = str(reset)
        env["FAKE_REVIEW_RESET"] = str(reset)
        summary["desktop_calls_expected"] = ["review", "review", "accept"]
        summary["prompt"] = _prompt_c(run_id)
        summary["prompt_file"] = str(root / "prompt-c.md")
    else:
        summary.update({
            "automatic": True,
            "continuation": orc.continuation_owner_status(run_id),
            "note": ("Automatic run; Desktop attaches by run id, may end its "
                     "turn, and a fresh chat attaches to the same run.")})
        summary["prompt"] = _prompt_d(run_id)
        summary["prompt_file"] = str(root / "prompt-d.md")
    (root / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
