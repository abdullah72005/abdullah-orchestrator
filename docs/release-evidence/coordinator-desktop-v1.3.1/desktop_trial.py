#!/usr/bin/env python3
"""Prepare a disposable Windows Codex Desktop coordinator trial.

The fixture creates its own state directory, config, project, fake workers and
MCP launcher. It never reads or writes the operator's Abdullah state, never
launches a paid model and never touches live Ikhtarli state.

Scenarios
  A  The coordinator owns the original foreground ``orchestrator_stage`` call.
  B  A live Implementer already exists; the coordinator reattaches in a fresh
     Desktop turn with ``orchestrator_wait`` on that exact attempt.

Both scenarios stop before verification so the Desktop coordinator must carry
the run through verify, review and acceptance itself.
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
MARKER = ".abdullah-desktop-trial"
TRACE_TEMPLATE = HERE / "desktop-trace-template.json"


def _distro():
    return os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"


def _owned(root):
    try:
        marker = json.loads((root / MARKER).read_text())
    except (OSError, ValueError):
        return False
    return isinstance(marker, dict) and marker.get("fixture") == "desktop-trial"


def _mark_owned(root):
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=CHECKOUT, capture_output=True,
        text=True).stdout.strip() or "unavailable"
    (root / MARKER).write_text(json.dumps({
        "fixture": "desktop-trial",
        "checkout": str(CHECKOUT),
        "source_revision": revision,
    }, indent=2))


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
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": "",
        "XDG_DATA_HOME": "",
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
                   "FAKE_HISTORY", "FAKE_RELEASE"})
    exports += "export FAKE_HOLD_SECONDS=%s\n" % json.dumps(str(hold_seconds))
    (root / "env.sh").write_text(exports)

    launcher = root / "launch-mcp.sh"
    launcher.write_text(
        "#!/bin/sh\n"
        "%s"
        "exec %s %s mcp\n" % (
            exports, json.dumps(sys.executable),
            json.dumps(str(CHECKOUT / "scripts/orchestrator.py"))))
    launcher.chmod(0o755)
    return project, env, launcher


def _start(project, env, hold_seconds):
    os.environ.update(env)
    os.environ["FAKE_HOLD_SECONDS"] = str(hold_seconds)
    sys.path.insert(0, str(CHECKOUT / "scripts"))
    import orchestrator as orc  # noqa: E402  (env must be set first)

    started = orc.start_run(
        project=str(project),
        goal="Add a focused toy line to the disposable project",
        host="codex", skip_doctor=True, interactive=True)
    run_id = started["run_id"]
    plan = orc.stage_run(run_id)
    if plan.get("stage") != "plan":
        raise SystemExit("plan stage did not run: %r" % (plan.get("stage"),))
    return orc, run_id


def _schedule_release(root, seconds):
    """Touch the fixture release file after ``seconds``; 0 means operator."""
    if not seconds:
        return None
    return subprocess.Popen(
        [sys.executable, "-c",
         "import pathlib,sys,time;time.sleep(float(sys.argv[1]));"
         "pathlib.Path(sys.argv[2]).touch()",
         str(seconds), str(root / "release")],
        start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _start_live_implementer(root, run_id, release_after):
    log = (root / "implementer-stage.log").open("w")
    child = subprocess.Popen(
        [sys.executable, __file__, "--root", str(root),
         "--internal-stage", run_id],
        env=_fixture_env(root), start_new_session=True,
        stdout=log, stderr=subprocess.STDOUT)
    _schedule_release(root, release_after)
    attempt = None
    deadline = time.monotonic() + 60
    sys.path.insert(0, str(CHECKOUT / "scripts"))
    import orchestrator as orc  # noqa: E402
    while time.monotonic() < deadline:
        snapshot = orc.status_run(run_id)
        progress = snapshot.get("stage_progress") or {}
        if progress.get("attempt_id") and progress.get("active"):
            attempt = progress["attempt_id"]
            break
        if child.poll() is not None:
            raise SystemExit("Implementer stage exited before admitting: %r"
                             % (child.returncode,))
        time.sleep(0.5)
    if not attempt:
        raise SystemExit("no live Implementer attempt appeared within 60s")
    return attempt, child.pid


def _toml(launcher, distro):
    return (
        "[mcp_servers.abdullah-desktop-trial]\n"
        'command = "wsl.exe"\n'
        "args = [\"-d\", %s, \"--\", %s]\n"
        "startup_timeout_sec = 60\n"
        "tool_timeout_sec = 18000\n" % (
            json.dumps(distro), json.dumps(str(launcher))))


def _prompt_a(run_id):
    return (
        "You are the controlling Codex coordinator for a disposable Abdullah "
        "Orchestrator trial. Use only the MCP server "
        "`abdullah-desktop-trial` (orchestrator_* tools). Do not use shell or "
        "file tools, and do not edit the host Codex configuration.\n\n"
        "Scenario A. Run %s is running and its Architect plan is complete. Call "
        "orchestrator_stage with run_id \"%s\" and keep the SAME original call "
        "alive until it returns. The host may report a pending or yielded tool "
        "result: if it does, keep waiting on that SAME call inside the SAME "
        "turn. Do not open a new turn, do not substitute orchestrator_wait for "
        "the live call, and do not send a final answer while pending is true or "
        "final_allowed is false. A blocking foreground call that returns once is "
        "acceptable for this scenario; state that the host blocked.\n\n"
        "If the host genuinely ends the turn before the stage call returns, "
        "Scenario A FAILS. Stop and report exactly: \"A FAILED: turn ended "
        "before completion\". Do not continue in a new turn as if A passed; a "
        "reattachment is recorded separately as Scenario B.\n\n"
        "After the call returns, continue through verify, review and accept "
        "until next_action is \"none\". Do not ask the user to continue. Then "
        "reply with one short final status and the run ID.\n" % (run_id, run_id))


def _prompt_b(run_id, attempt):
    return (
        "You are the controlling Codex coordinator for a disposable Abdullah "
        "Orchestrator trial. Use only the MCP server "
        "`abdullah-desktop-trial` (orchestrator_* tools). Do not use shell or "
        "file tools, and do not edit the host Codex configuration.\n\n"
        "Scenario B. The fixture has already started and registered a live "
        "Implementer attempt %s for run %s; an operator will release that same "
        "worker after the required waits are observed. Reattach in this fresh "
        "turn without the original foreground invocation handle. Call "
        "orchestrator_wait with run_id \"%s\", attempt_id \"%s\" and "
        "timeout_seconds 20. While it returns pending true, call it again for "
        "the SAME attempt and keep the worker alive. Never send a final answer "
        "while pending is true or final_allowed is false, and do not start a "
        "replacement Implementer.\n\n"
        "When it is no longer pending, follow the saved next_action through "
        "orchestrator_status and orchestrator_stage until next_action is "
        "\"none\". If the host ends this turn before the attempt finishes, note "
        "that turn boundary explicitly; the repeated waits must still target the "
        "same attempt. Do not ask the user to continue. Then reply with one "
        "short final status and the run ID.\n"
        % (attempt, run_id, run_id, attempt))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root",
                        help="Fresh disposable root; defaults to a new temp dir")
    parser.add_argument("--scenario", choices=("A", "B"), default="A")
    parser.add_argument("--hold-seconds", type=int, default=600,
                        help="hard cap for the fake Implementer; default 600")
    parser.add_argument("--release-after", type=int, default=0,
                        help="auto-release after N seconds; 0 = operator-controlled")
    parser.add_argument("--internal-stage")
    parser.add_argument("--force", action="store_true",
                        help="Replace only a root carrying this fixture's marker")
    options = parser.parse_args()

    if options.internal_stage:
        root = Path(options.root or tempfile.mkdtemp(
            prefix="abdullah-desktop-trial-", dir="/tmp/opencode")
        ).expanduser().resolve()
        os.environ.update(_fixture_env(root))
        sys.path.insert(0, str(CHECKOUT / "scripts"))
        import orchestrator as orc  # noqa: E402
        result = orc.stage_run(options.internal_stage)
        print(json.dumps({"ok": result.get("ok"),
                          "stage": result.get("stage"),
                          "outcome": result.get("outcome")}))
        return 0

    if options.root:
        root = Path(options.root).expanduser().resolve()
        if root.exists() and any(root.iterdir()):
            if not (_owned(root) and options.force):
                raise SystemExit(
                    "refusing to replace %s: not a verified fixture-owned root "
                    "(marker %s). Choose a new --root or remove it yourself."
                    % (root, MARKER))
            shutil.rmtree(root)
    else:
        root = Path(tempfile.mkdtemp(
            prefix="abdullah-desktop-trial-", dir="/tmp/opencode"))

    project, env, launcher = _build(root, options.hold_seconds)
    orc, run_id = _start(project, env, options.hold_seconds)

    summary = {
        "root": str(root),
        "project": str(project),
        "run_id": run_id,
        "checkout": str(CHECKOUT),
        "source_revision": subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=CHECKOUT, capture_output=True,
            text=True).stdout.strip() or "unavailable",
        "env_file": str(root / "env.sh"),
        "launch_mcp": str(launcher),
        "mcp_registration": _toml(launcher, _distro()),
        "release_file": str(root / "release"),
        "release_command": "touch %s" % (root / "release"),
        "release_after_seconds": options.release_after,
        "desktop_trace_template": str(TRACE_TEMPLATE),
        "operator_cleanup": [
            "Remove only the [mcp_servers.abdullah-desktop-trial] block: "
            "python3 %s --config <host config.toml> --apply"
            % (HERE / "remove_registration.py"),
            "Delete the fixture root %s." % root,
            "Confirm no real Abdullah state or ~/.codex/auth.json changed.",
        ],
    }

    if options.scenario == "A":
        _schedule_release(root, options.release_after)
        (root / "prompt-a.md").write_text(_prompt_a(run_id))
        summary["scenario"] = "A"
        summary["prompt_file"] = str(root / "prompt-a.md")
        summary["prompt"] = _prompt_a(run_id)
        summary["next_operator_step"] = (
            "Run prompt-a.md in a new Desktop chat. The Implementer holds until "
            "you run the release command; release only after the same-turn "
            "behavior you need to record has been observed.")
    else:
        attempt, pid = _start_live_implementer(
            root, run_id, options.release_after)
        (root / "prompt-b.md").write_text(_prompt_b(run_id, attempt))
        summary.update({
            "scenario": "B",
            "attempt_id": attempt,
            "implementer_stage_pid": pid,
            "prompt_file": str(root / "prompt-b.md"),
            "prompt": _prompt_b(run_id, attempt),
            "next_operator_step": (
                "Run prompt-b.md in a fresh Desktop chat. Keep the worker alive "
                "until at least two pending waits on the same attempt are "
                "recorded, then run the release command."),
        })
    (root / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
