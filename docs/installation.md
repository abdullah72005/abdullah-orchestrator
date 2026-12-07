# Installation

This guide installs the public `v1.4.0` release from a fresh clone. It verifies
the installation without spending a model call, and shows how to upgrade, roll
back and uninstall.

If anything here fails on your platform, treat it as a release blocker rather
than improvising around it — see [Troubleshooting](troubleshooting.md) for the
exact recovery commands.

## 1. Supported environments

| Environment | Status | Notes |
|---|---|---|
| **WSL2 Ubuntu + Codex CLI + OpenCode V2 + OpenCode Go** | **Verified** | The configuration used for the real end-to-end run. |
| Windows Codex desktop with its agent in WSL | Stage execution smoke-tested | Planning and implementation completed on a disposable WSL supervisor. Desktop Stop and fresh-thread recovery remain unverified. |
| Native Windows Codex desktop + WSL2 supervisor | GUI smoke pending | The native Codex backend discovered the skill and connected to WSL MCP. Desktop stage controls still require live validation. |
| Linux (x86_64) + Codex CLI | Supported | Same code paths; specific distributions are not individually certified. |
| Linux/WSL + Claude Code CLI | **Experimental** | Installed CLI registration and a headless stage passed with local fixtures. Authenticated interactive stages, Esc/cancel and reconnect remain unverified. Native Windows Claude sessions are unsupported; Claude Desktop WSL Code progress/observer behavior is unverified. |
| Linux/WSL + Antigravity CLI (`agy`) | **Not live-certified** | Opt-in guarded dispatch, capability-gated argv, stdin UTF-8 transport, terminal-report validation and conflict-safe registration are fixture-tested. `agy` was absent from the validation shell; no authenticated stage has run. |
| Windows Antigravity desktop + WSL2 supervisor | **Not live-certified** | Setup emits the verified distro/Python/checkout/state paths and a `wsl.exe` bridge; desktop registration, >180 s stage, rendering, interruption, reconnect and resume remain unverified. |
| OpenCode V1 (`>=1.18 <2.0`) | **Experimental** | Source-backed and fixture-tested; no live V1 binary was available for this release. |
| Alternative OpenCode providers (non-Go) | **Experimental** | Policy, grants and fail-closed routing are tested with fake CLIs; live provider settlement is not. |
| Supervisor running directly on Windows | Unsupported | Run the supervisor in WSL2. |
| Native macOS | Untested | The supervisor is stdlib Python and may work, but no release validation exists. |
| Managed configuration delivery (system policy files) | Linux only | Not certified on macOS/Windows. |

**Python:** 3.10 or newer. CI runs the deterministic suite on 3.10, 3.12 and
3.13. The primary local validation used 3.10.12.

**No package installation.** The runtime is the Python standard library plus the
external `git`, `codex`/`claude` and `opencode` CLIs you already use. There is no
`pip install`, wheel, npm package or background service.

## 2. Prerequisites

```bash
python3 --version        # 3.10+
git --version
codex --version          # or: claude --version
opencode --version       # must be >=1.18 <2.0 or >=2.2 <3.0
```

Authentication is yours to arrange before preflight:

- **Codex host:** sign in with your ChatGPT/Codex subscription. Keep
  `OPENAI_API_KEY` out of the environment for the orchestrator session if you
  intend to use subscription billing — `doctor` reports this as a billing risk.
- **Claude host:** sign in with the Claude CLI.
- **Antigravity host (opt-in, fixture-tested; live acceptance pending):** install
  and authenticate the
  Antigravity CLI. Verify `agy --version` and `agy --help`, the model catalogue,
  supported effort levels and billing classification yourself; the supervisor
  refuses dispatch unless the installed help advertises the required headless
  tokens. `agy` was not available in this release's validation shell.
- **Workers:** an OpenCode Go subscription (default), or an alternative provider
  you explicitly authorize per run.

The supervisor never reads or stores model credentials. It scrubs API-key
environment variables from worker environments and fails closed when a route
would move work to unexpected API billing.

## 3. Install

```bash
git clone https://github.com/abdullah72005/abdullah-orchestrator.git
cd abdullah-orchestrator
git checkout v1.4.0          # the latest tagged release
python3 scripts/install_wsl.py --register-codex
```

> **`v1.4.0` is the latest tagged release.**
> Check out `v1.4.0` for a reproducible tagged install, or `main` for the latest
> state. Windows Codex Desktop acceptance is pending. Install the older
> `v1.3.4`, `v1.3.2`, `v1.3`, `v1.2.4`, `v1.2.3`, `v1.2.2` or `v1.0.0` tag only
> when you specifically need that tagged release.

What the installer does, and does not do:

| Action | Detail |
|---|---|
| Skill links | `~/.agents/skills/abdullah-orchestrator` and `~/.claude/skills/abdullah-orchestrator` symlink to this checkout. |
| Config | Copies `scripts/config.example.json` to `$ABDULLAH_CONFIG` when set, otherwise `~/.config/abdullah-orchestrator/config.json`, **only if absent**, mode `0600`. |
| Codex registration | With `--register-codex`, writes or repairs the `[mcp_servers.abdullah-orchestrator]` table in `$CODEX_HOME/config.toml` (default `~/.codex/config.toml`) with the executable, args, `tool_timeout_sec` and `ABDULLAH_CONFIG`, then verifies it twice. Restart Codex afterwards. |
| Claude registration | `--register-claude` uses the official CLI, then writes the documented millisecond `timeout` and foreground env into the user-scoped store/settings with a private backup. It preserves user-owned environment such as `ABDULLAH_STATE_DIR`, distinguishes endpoint configuration from reported connection health, is idempotent, repairs a stale user-scoped entry, refuses another scope or a malformed store, and rolls back only its own partial artifact. Native Windows registration is refused before any write. |
| Antigravity registration | `--register-antigravity` requires an explicit settings path or exactly one existing candidate; several candidates are refused with selection guidance. |
| Overwrites | Never overwrites an existing skill or unrelated symlink/settings. It repairs only the orchestrator's own stale registration, after a private backup, and never removes unrelated servers. |
| Network / models | Makes no model call and performs no inference. |

Common variants:

```bash
python3 scripts/install_wsl.py --no-claude            # Codex discovery only
python3 scripts/install_wsl.py --register-claude      # Claude MCP registration
python3 scripts/install_wsl.py --no-claude --register-codex
```

Where the skill lives is exactly the directory you cloned. Moving or deleting
that checkout breaks the symlinks; re-run the installer from the new location.

### Per-server MCP timeout (installed by the registration flags)

`--register-codex`, `--register-claude` and `--register-antigravity` write the
server-scoped timeout automatically; `--timeout-ms` overrides the shipped
18,000,000 ms (18,000 s) bound and is rejected unless it is finite and at least
the configured `limits.max_stage_seconds` plus a 60 s cleanup margin. Codex
receives `tool_timeout_sec` in seconds; Claude receives `"timeout"` in
milliseconds plus `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` in user settings. All
registration is verified by reloading the effective host record twice.

If automated registration is unavailable (missing CLI, ambiguous target or an
unparsable host file), the installer exits non-zero and prints the exact manual
table/command. For Codex, add and restart manually:

```toml
# ~/.codex/config.toml
[mcp_servers.abdullah-orchestrator]
command = "/usr/bin/python3"
args = ["/absolute/path/to/abdullah-orchestrator/scripts/orchestrator.py", "mcp"]
tool_timeout_sec = 18000
env = { "ABDULLAH_CONFIG" = "/home/you/.config/abdullah-orchestrator/config.json" }
```

`18000` seconds (five hours) deliberately exceeds the default whole-stage cap
(`limits.max_stage_seconds = 17000`) and per-child caps (`14400`). If you raise
the stage caps, raise this value above them too. Do not set it globally for every
MCP server.

### Windows Codex desktop with its agent in WSL

When the desktop app's **Agent environment** is WSL, use the Linux skill
location and the WSL CLI's MCP registration shown above. Open the project from
its WSL distribution, confirm skill discovery and check `/mcp` in a fresh
desktop thread. Use the Linux absolute path for `orchestrator_start`. The
Windows-native setup below includes a `wsl.exe` registration example.

The desktop smoke used a separate MCP registration that launched the disposable
WSL supervisor through `wsl.exe`. The GUI completed planning and implementation
and displayed the stage tool card. See the
[desktop smoke evidence](release-evidence/v1.2.0/README.md#native-windows-codex-desktop-compatibility).

For live worker detail, keep a WSL integrated terminal beside the desktop chat
and run the read-only observer against the same run:

```bash
python3 <SKILL_DIR>/scripts/orchestrator.py status --run <RUN_ID> --follow
```

The post-v1.2.0 Windows Codex desktop smoke verified live progress in the
integrated WSL terminal. When the terminal cannot resolve the supervisor's
fixture path directly, use `wsl.exe` with the supervisor's distribution and
run-state environment to launch the observer. Native desktop tool-card
progress remains unverified. The adjacent terminal for Claude desktop awaits a
desktop smoke. [Windows desktop result](release-evidence/live-progress/README.md#windows-codex-desktop-result)

Prepare a disposable check with
`docs/release-evidence/live-progress/desktop_fixture.py`; its README records the
exact desktop operator steps and pass criteria.

Live progress and chat reporting need no extra installation. Every stage keeps
its short before/after line in the same controlling chat, and the bounded plan
view, Reviewer findings and Architect verdict arrive as ordinary tool results.
Native in-flight rendering depends on the host: Claude Code CLI renders MCP
progress natively, while Codex CLI and Claude desktop need the adjacent
observer; Codex desktop tool-card progress is unverified. Opt-in design
consultation is a start-time choice (`plan_approval: true`), described in the
[README](../README.md#usage). See
[validation](validation.md#post-v120-follow-up-2026-11-22--2026-11-23) for the
exact observed client behavior.

### Native Windows Codex desktop

The Windows-native agent reads Windows-side Codex configuration. Keep the
supervisor and its run state in WSL. Set up the WSL CLI as above, then register
the same supervisor using Windows `wsl.exe` in a trusted desktop project's
`.codex/config.toml` or the Windows user's `%USERPROFILE%\.codex\config.toml`.
Use the actual Windows executable path, WSL distribution and Linux checkout
path. A project-local copy of the complete skill under
`.agents/skills/abdullah-orchestrator/` makes it visible to the Windows-native
agent. [Windows desktop and WSL](https://learn.chatgpt.com/docs/windows/windows-app)

```toml
[mcp_servers.abdullah-orchestrator]
command = "C:/Windows/System32/wsl.exe"
args = [
  "-d", "Ubuntu", "--cd", "/home/your-user",
  "--exec", "/usr/bin/env",
  "PATH=/home/your-user/path-to-codex-bin:/home/your-user/.opencode/bin:/usr/local/bin:/usr/bin:/bin",
  "/usr/bin/python3", "/home/your-user/abdullah-orchestrator/scripts/orchestrator.py", "mcp",
]
startup_timeout_sec = 30
tool_timeout_sec = 18000
```

In WSL, use `command -v codex` and `command -v opencode` to identify the
directories for `PATH`. The non-interactive launch can miss directories
installed by a shell startup script, such as an NVM bin directory. Restart
the desktop app after saving a user-level registration, or open the trusted
project in a fresh thread for a project-level registration. Confirm discovery
with `$abdullah-orchestrator` and `/mcp`. Pass the **Linux absolute path** of
the target project to `orchestrator_start` because it runs in WSL. The desktop
model is the coordinator. Architect and worker model choices come from the
WSL supervisor's configuration. [Codex MCP registration](https://learn.chatgpt.com/docs/extend/mcp)

Skill discovery, MCP registration, stage execution and backend interruption and
fresh-thread recovery passed through the native Windows backend. A separate
Windows-to-WSL stdio run passed host cancellation, reconnect and resume with
local fixture workers. In the desktop GUI, the stage tool card and whole-turn
duration appeared, but in-app Stop, live worker activity and fresh-thread
recovery were not exercised; the operator deferred the desktop Stop retest.
Backend/stdio cancellation evidence does not attest those UI controls.

### Claude Code host

Target environment: Claude Code CLI running **inside WSL/Linux**. Native
Windows Claude registration is refused by the installer and the supervisor
expects a Linux/WSL absolute executable. A Claude Desktop *WSL Code session* is
an unverified path; native Windows Claude Code sessions are unsupported by this
repository's setup.

```bash
python3 scripts/install_wsl.py --register-claude
```

The installer writes configuration; a running Claude host may still need a
fresh session before it loads that configuration. In a fresh Claude Code session
run `/mcp` and confirm the entry, and use `claude mcp get
abdullah-orchestrator` for a second view of scope, endpoint and connection
status. Installation-time verification by the installer is not proof that a
live host loaded or connected the server.

The installer applies the two documented host settings itself:

- `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` in user settings
  (`~/.claude/settings.json` or `$CLAUDE_CONFIG_DIR/settings.json`) or, for a
  manually managed setup, in the environment of the controlling CLI before it
  starts, so a foreground stage cannot be auto-backgrounded.
  [Claude environment variables](https://code.claude.com/docs/en/env-vars)
- A `"timeout": 18000000` entry (milliseconds) and the required
  `ABDULLAH_CONFIG` environment for `abdullah-orchestrator` in the user MCP
  store (`~/.claude.json` or `$CLAUDE_CONFIG_DIR/.claude.json`).
  `claude mcp add` alone does not install a per-server timeout. The value must
  remain above the configured whole-stage bound with margin; `--timeout-ms`
  validates it.

Both files are backed up privately (mode `0600`) before a change, unrelated
settings and user-owned environment such as `ABDULLAH_STATE_DIR` are preserved,
and the effective record is reloaded twice. A stale user-scoped orchestrator
entry is repaired; a server registered in another scope is refused. Claude
settings precedence still applies: managed settings delivered by the OS or an
account policy can override the user values this installer writes, and the
installer does not claim to control those sources. If the CLI
is missing or the record cannot be verified, the installer rolls back its own
artifact, exits non-zero and prints the exact manual `claude mcp add-json`
command.

**Where the configuration is read.** The WSL user store and settings
(`~/.claude.json`, `~/.claude/settings.json`, or their `CLAUDE_CONFIG_DIR`
equivalents) belong to the Linux Claude CLI. The Windows Claude Desktop app has
its own configuration sources. A WSL Code session can still launch a
registration sourced from the Desktop chat config, so the file that was edited
is not always the file the running session used. When in doubt, inspect `/mcp`
in the exact session, not just the store on disk. Desktop in-chat
progress/observer behavior remains unverified. See [Claude Desktop MCP
sources](https://code.claude.com/docs/en/desktop#mcp-servers-from-the-claude-desktop-chat-app).

**Explicit Claude executable.** By default the installer, doctor/preflight and
Architect launch discover `claude` on `PATH`. If a WSL login shell omits the
directory, set one absolute executable and keep it consistent:

```bash
export ABDULLAH_CLAUDE_BIN="/absolute/path/with spaces/bin/claude"
python3 scripts/install_wsl.py --register-claude
```

The installer validates that the override is an absolute executable, uses it
for the manual registration command and records it in the managed MCP entry's
`env` so the stdio supervisor receives the same value. If the server is already
registered, set `ABDULLAH_CLAUDE_BIN` in that entry environment (or the
controlling CLI environment) and restart the session. An invalid override is a
clear failure; it is never silently replaced by a different `PATH` binary.
Re-running the installer with `ABDULLAH_CLAUDE_BIN` unset selects ordinary
`PATH` discovery again and removes the stale managed override from the
effective entry while preserving user-owned keys such as
`ABDULLAH_STATE_DIR` and unrelated servers.

[Claude Code CLI validation evidence](release-evidence/v1.2.0/README.md#claude-code-cli-compatibility)

### Antigravity CLI in WSL2 (opt-in)

Antigravity is a third controlling host. It is **fixture-tested in this release;
authenticated live acceptance is pending**. The supervisor keeps a separate
adapter: `agy` is checked against its
installed `--help` for `--print`, `--model` and `--output-format` (and
`--effort`/`--session` when used), prompts travel on stdin, and acceptance
requires a structured terminal report with a matching session, not just exit 0.

1. Confirm the installed CLI: `agy --version`, `agy --help`, a real model id,
   supported effort, authentication and billing. Keep the output for the run
   record. If `agy` is missing, Antigravity dispatch remains blocked.
2. Add an opt-in `architect.antigravity` entry yourself (the shipped example
   omits it so existing configs stay valid):

   ```json
   "antigravity": {"model": "<verified-id>", "effort": "high", "auth": "subscription"}
   ```

   Final acceptance requires `high`. Do not guess a model id or a billing class.
3. Register the stdio server in the CLI's settings file, or merge it with an
   explicit path:

   ```bash
   python3 scripts/install_wsl.py --register-antigravity \
     --antigravity-settings ~/.gemini/settings.json
   ```

   The writer only edits an existing parseable `mcpServers` object, preserves
   unrelated servers, backs up privately before rewriting, is idempotent and
   repairs a stale orchestrator entry. Without an explicit path it requires
   exactly one existing candidate; zero or several candidates exit non-zero with
   explicit `--antigravity-settings` guidance instead of auto-selecting the
   first. It does not create a guessed location or schema. The merged entry
   carries the executable, args, millisecond timeout and `ABDULLAH_CONFIG`
   environment, and is reloaded twice before success.
4. Keep a server-scoped timeout above `max_stage_seconds` + margin (shipped
   18,000,000 ms vs 17,000 s). `install_wsl.py` rejects an insufficient or
   non-finite bound. Do not apply it globally. The installed `agy` version's
   per-tool foreground setting could not be verified here; until it is, a
   foreground stage depends on the server bound and a real desktop stage above
   180 s remains undemonstrated.
5. Run `doctor --host antigravity` and confirm `cli_compatible.antigravity`,
   `billing_preflight` and the resolved routes before any paid dispatch.

### Antigravity Windows desktop connected to WSL2

The desktop application's own conversation must reach the supervisor inside the
Ubuntu distro. Running `agy` in the integrated terminal is **not** GUI
integration.

```bash
python3 scripts/install_wsl.py --setup-desktop
```

The output records the actual `WSL_DISTRO_NAME`, absolute WSL Python, checkout,
`~/.config` and run-state paths, and the `opencode`/`agy` executables. Register
the printed `wsl.exe -d <distro> --exec /usr/bin/env PATH=... ABDULLAH_CONFIG=...
ABDULLAH_STATE_DIR=... <python> <supervisor> mcp` entry in the desktop
application's **own MCP settings**, so a non-login shell still uses the same
isolated configuration, state and worker executables. Missing distro or CLIs are
listed as blockers; never relabel a WSL supervisor as native Windows.

Keep the desktop chat in the same conversation and let the coordinator follow
`next_action` automatically. Long-stage, progress-rendering, interruption,
reconnect and resume behavior for the desktop host are unverified until an
authenticated run passes; keep the run state for that validation.

## 4. Configure

The installer already copied `scripts/config.example.json` to
`~/.config/abdullah-orchestrator/config.json`. Edit the model IDs there; this
complete example is the minimum that passes the shipped validator:

```json
{
  "schema_version": 3,
  "architect": {
    "codex":  {"model": "gpt-6.2-sol", "effort": "high", "auth": "subscription"},
    "claude": {"model": "claude-opus-5-5", "effort": "high", "auth": "subscription"}
  },
  "workers": {
    "explorer":    {"provider": "opencode-go", "model": "opencode-go/deepseek-v4.1-flash", "variant": "low",  "billing": "go"},
    "implementer": {"provider": "opencode-go", "model": "opencode-go/deepseek-v4.1-flash", "variant": "high", "billing": "go"},
    "reviewer":    {"provider": "opencode-go", "model": "opencode-go/deepseek-v4.1-flash", "variant": "high", "billing": "go"}
  },
  "fallback": {"enabled": false},
  "limits": {"max_stage_seconds": 17000, "max_worker_seconds": 14400},
  "permissions": {"allow_push": false, "allow_deploy": false, "allow_production": false},
  "verification": {"require_checks": true, "require_docker_source_proof": true},
  "runtime": {"supervisor_version": "3.1.0", "opencode_supported": [">=1.18 <2.0", ">=2.2 <3.0"]}
}
```

Do not change `runtime.supervisor_version` to the public release number: it pins
the internal protocol version (`3.1.0`). See [Versioning](versioning.md).

Resolve real model IDs, then preflight:

```bash
opencode models opencode-go --verbose   # V1
opencode models                         # V2
python3 scripts/orchestrator.py doctor --project /absolute/path/to/dev/repo
python3 scripts/orchestrator.py version
```

Expected `doctor` fields on a ready host: `"ready": true`, `"api_billing_risk":
[]`, `"route_authorization_required": []`, `"opencode_dialect": "v2"` and one
resolved route per role. Full reference: [configuration.md](configuration.md).

Inspect every role in one place without changing anything:

```bash
python3 scripts/orchestrator.py models            # defaults and architect hosts
python3 scripts/orchestrator.py models <RUN_ID>   # effective pins for one run
```

The same view is the MCP `orchestrator_models` tool. It separates the
host-managed conversation model from the dispatched Architect. Change defaults
only for future runs, pass per-run `routes` for one new run, or use the existing
`switch-role` preview/apply at a safe boundary; none of these silently reroutes
an existing pinned run.

## 5. First run

Open one Codex chat (the verified configuration uses Luna Medium as the visible
coordinator and `gpt-6.2-sol` high as the Architect) and invoke:

```text
$abdullah-orchestrator
```

Provide an absolute project path and a precise goal. The skill will call
`orchestrator_start` once, then exactly one stage per foreground call. You do not
need to paste supervisor commands yourself. A valid plan progresses
automatically; the coordinator does not ask you to approve it unless you
explicitly requested design consultation. Startup and `status` show one real
execution-environment line such as
`Running in Ubuntu (WSL2) · Project: /home/abdullah/my-project`.

> [!WARNING]
> Do not use `orchestrator.py start` from a shell for this step. Unlike the MCP
> tool, the CLI form runs the supervisor loop and dispatches real models
> immediately unless `--background` is given. See
> [troubleshooting](troubleshooting.md#cli-start-dispatched-models-immediately).

### Keep unattended runs alive (watchdog)

A per-run continuation owner is not a system service. Windows sleep, a reboot,
Windows Update, `wsl --shutdown` or WSL idle termination can kill it. The
watchdog is a separate long-running WSL process that restarts a **dead** owner of
an automatic, non-final run. It never resumes a paused, blocked or
approval-gated run, never restarts an owner that stopped, failed or completed on
purpose, never resets a retry boundary, never approves anything and never
changes a run beyond what `attach` already does. A run whose owner stopped on a
checkout conflict, or failed on a deterministic error, needs the operator:
inspect it, then use `orchestrator_resume` or `orchestrator_attach`.

`install_wsl.py` writes and prints a private launcher,
`<config dir>/watchdog-launch.sh`, and prints the exact install command at the
end of installation but does not run it. The launcher pins only the resolved
directories of `opencode`, `claude`, `codex`, `agy`, `docker`, `git` and `node`,
plus `/usr/local/bin:/usr/bin:/bin`; it does not copy the interactive shell PATH
with its `/mnt/c` Windows directories. It also pins `ABDULLAH_CONFIG`,
`ABDULLAH_STATE_DIR` and the watchdog log. Re-run `install_wsl.py` after a CLI
moves (for example after an nvm or Node change) or after switching the checkout,
so the launcher PATH is regenerated.

Run the printed command yourself in Windows PowerShell; it includes the exact
distribution and launcher, for example:

```powershell
powershell.exe -ExecutionPolicy Bypass -File "\\wsl.localhost\<DISTRO>\<SKILL_DIR>\scripts\windows\install-watchdog.ps1" -Distro "<DISTRO>" -LauncherPath "/home/<user>/.config/abdullah-orchestrator/watchdog-launch.sh"
```

The script registers the per-user task `AbdullahOrchestratorWatchdog` with:

- triggers at logon and every 10 minutes indefinitely (no repetition duration);
- action `conhost.exe --headless wsl.exe -d <distro> --exec /bin/sh <launcher>`,
  so no console window stays open;
- settings that ignore a new instance while one runs, impose no execution time
  limit, run on battery, and keep only one instance. The `Hidden` flag only hides
  the task from the Task Scheduler list.

It accepts `-Distro` (default: the default WSL distribution reported by
`wsl.exe --exec printenv WSL_DISTRO_NAME`) and `-LauncherPath` (default:
`$HOME/.config/abdullah-orchestrator/watchdog-launch.sh` in that distribution).
Use `-WhatIf` to print the definition without registering it. If the headless
console cannot start on an older Windows build, use the `-NoHeadless` fallback;
it runs `wsl.exe` directly and accepts a visible console window. Remove the task
with `uninstall-watchdog.ps1`.

The long-running launcher is deliberate: it keeps the WSL VM alive so detached
owners are not killed by WSL idle shutdown. The 10-minute repeat restarts the
watchdog if it exits, and the watchdog's state-directory lock makes duplicate
starts harmless. A second watchdog instance prints a short message and exits 0.
If `opencode` or `claude`/`codex` is absent from the launcher PATH, the watchdog
logs a warning that restarted owners cannot dispatch; fix the launcher by
re-running the installer.

Operator live checks:

1. Registration succeeds and Task Scheduler shows "repeat every 10 minutes,
   indefinitely".
2. No visible window appears after logon.
3. `watchdog.log` shows a tick line with no PATH warning.
4. After `wsl --shutdown`, an active run's owner restarts within 10 minutes and
   its next dispatch succeeds.
5. During unattended runs, disable Windows sleep on AC, for example
   `powercfg /change standby-timeout-ac 0`, or use PowerToys Awake. A sleeping
   host cannot execute jobs even with a watchdog.

The repository's fixtures validate the watchdog's selection, journaling and
single-instance lock, the generated launcher and the task definition. They do
not run PowerShell or touch the real Task Scheduler; the live checks above
remain open.

## 6. Verify the installation without spending a model call

```bash
cd /path/to/abdullah-orchestrator
python3 -m compileall -q scripts
python3 -m unittest discover -s scripts/tests -v      # offline, fake CLIs
python3 scripts/orchestrator.py version
python3 scripts/orchestrator.py doctor --project /absolute/path/to/dev/repo
```

Optional, still no inference — real OpenCode binary introspection:

```bash
ABDULLAH_OPENCODE_V2_BIN="$(command -v opencode)" \
  python3 -m unittest discover -s scripts/tests -p "test_opencode_v2_integration.py"
```

### Clean-environment check

The following was executed for this release and is safe to repeat; it proves the
installer does not touch your real home or global Codex/Claude configuration:

```bash
tmp=$(mktemp -d)
HOME="$tmp/home" XDG_CONFIG_HOME="$tmp/home/.config" \
  python3 scripts/install_wsl.py --no-claude
HOME="$tmp/home" python3 scripts/orchestrator.py version
HOME="$tmp/home" python3 -m unittest discover -s scripts/tests -p "test_release_version.py"
rm -rf "$tmp"
```

## 7. Upgrade

The installation is a symlink to your checkout, so upgrading is a Git operation
followed by a preflight. Your config and run state are separate and untouched.

```bash
cd /path/to/abdullah-orchestrator
git fetch --tags origin
git status --short                 # stop if you have local changes you care about
git checkout v1.4.0                # latest tagged release
python3 -m unittest discover -s scripts/tests
python3 scripts/orchestrator.py doctor --project /absolute/path/to/dev/repo
```

Release tags are `v1.0.0`, `v1.2.2`, `v1.2.3`, `v1.2.4`, `v1.3`, `v1.3.1`,
`v1.3.2`, `v1.3.4`, `v1.3.5` and `v1.4.0`. The [changelog](../CHANGELOG.md#140--2026-12-07) records
the current release, its verification limits and earlier releases. `main` may be
ahead of the latest tag as later documentation or fixes land.

Finish or migrate active runs before changing versions. `python3
scripts/orchestrator.py compatibility <RUN>` reports `current`, `legacy`,
`migration_required`, `supervisor_changed`, `config_changed` or
`unsupported_newer`. Schema migrations are explicit, backup-first, and refused
for active or uncertain runs.

## 8. Roll back

```bash
cd /path/to/abdullah-orchestrator
git checkout <previous-tag-or-commit>
python3 -m unittest discover -s scripts/tests
python3 scripts/orchestrator.py doctor --project /absolute/path/to/dev/repo
```

If the rollback changes the state schema expectations, restore a migrated run
only from its exact backup:

```bash
python3 scripts/orchestrator.py restore-run <RUN_ID> \
  --backup <BACKUP_JSON> --acknowledge restore
```

Keep `~/.config/abdullah-orchestrator/config.json` and the state directory intact
during code rollback. See [maintenance.md](maintenance.md) for archives.

## 9. Uninstall

```bash
codex mcp remove abdullah-orchestrator          # if registered
claude mcp remove abdullah-orchestrator --scope user   # if registered
rm ~/.agents/skills/abdullah-orchestrator
rm ~/.claude/skills/abdullah-orchestrator
rm -r ~/.config/abdullah-orchestrator
rm -r ~/.local/state/abdullah-orchestrator
rm -r ~/.local/state/abdullah-orchestrator-checkouts
```

Then delete the checkout. Back up anything under the state directory that you
need to audit first; it contains run journals, reports and verification logs.
Nothing else on the system was modified by the installer.
