#!/usr/bin/env python3
"""Install the single Orchestrator skill without changing old Abdullah skills."""
from __future__ import annotations
import argparse
import copy
import datetime
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SECRET_QUERY_FIELDS = frozenset({
    "token", "sig", "signature", "key", "api_key", "apikey", "access_token",
    "refresh_token", "id_token", "password", "passwd", "secret",
    "client_secret", "auth", "authorization", "credential", "credentials"})


def redact_diagnostic(value):
    """Redact URL userinfo and credential query fields in installer output."""
    if isinstance(value, dict):
        return {str(key): redact_diagnostic(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_diagnostic(item) for item in value]
    if not isinstance(value, str) or not value:
        return value
    try:
        parts = urlsplit(value)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return value
    filtered = [(name, item) for name, item in pairs
                if name.casefold().replace("-", "_") not in SECRET_QUERY_FIELDS]
    query = urlencode(filtered, doseq=True) if pairs else parts.query
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    netloc = host if (parts.username or parts.password) else parts.netloc
    if netloc == parts.netloc and query == parts.query:
        return value
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))

SKILL = Path(__file__).resolve().parent.parent
MCP_SERVER_NAME = "abdullah-orchestrator"
CLAUDE_BIN_ENV = "ABDULLAH_CLAUDE_BIN"
CLAUDE_MANAGED_ENV_KEYS = ("ABDULLAH_CONFIG", CLAUDE_BIN_ENV)
FOREGROUND_ENV = {"CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0"}
RECOMMENDED_SERVER_TIMEOUT_MS = 18_000_000  # 5 hours; >=1000 also raises the idle floor
# A host communication bound must finish strictly after the supervisor's whole
# stage budget.  The margin covers transport startup and the final report write;
# it is not a stuck-worker detector.
SERVER_TIMEOUT_MARGIN_MS = 60_000
MAX_SERVER_TIMEOUT_MS = 86_400_000  # finite: never ask a host to wait a day+
ANTIGRAVITY_SETTINGS_ENV = "ANTIGRAVITY_SETTINGS"
# Candidates are detection hints only.  The installer writes an Antigravity
# settings file only when the path is explicit or an existing candidate is
# found, because the installed `agy` schema has not been verified here.
ANTIGRAVITY_CANDIDATE_SETTINGS = (
    Path.home() / ".gemini/settings.json",
    Path.home() / ".antigravity/settings.json",
)


def native_windows():
    """True only for a native Windows interpreter, never for WSL/Linux."""
    return os.name == "nt" or sys.platform.startswith("win")


def claude_executable(env=None):
    """Resolve the one Claude executable the installer, manual command and
    supervisor share.

    ``ABDULLAH_CLAUDE_BIN`` is the explicit override.  It must be an absolute,
    executable file; an invalid value is an actionable failure instead of a
    silent fallback to a different binary.  When unset, ordinary PATH lookup is
    preserved.
    """
    env = os.environ if env is None else env
    override = (env.get(CLAUDE_BIN_ENV) or "").strip()
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise RuntimeError(
                f"{CLAUDE_BIN_ENV}={override!r} must be an absolute path to the "
                "Claude Code executable; relative paths are refused because a "
                "WSL login shell can resolve them differently.")
        if not path.is_file() or not os.access(path, os.X_OK):
            raise RuntimeError(
                f"{CLAUDE_BIN_ENV}={override!r} is not an executable file. "
                "Point it at the absolute Claude Code binary (for example "
                "/home/you/.local/bin/claude) or unset it to use PATH.")
        return str(path)
    return shutil.which("claude", path=env.get("PATH"))


def manual_claude_command(python=None, skill=None, claude=None, env=None):
    python = str(Path(python or sys.executable).resolve())
    skill = Path(skill or SKILL)
    executable = claude or claude_executable(env) or "claude"
    return [executable, "mcp", "add", "--scope", "user", "--transport", "stdio",
            MCP_SERVER_NAME, "--", python,
            str((skill / "scripts/orchestrator.py").resolve()), "mcp"]


def claude_registration_env(config_path=None, env=None):
    """Installer-owned environment overlaid on the managed Claude entry."""
    env = os.environ if env is None else env
    required = {"ABDULLAH_CONFIG": str(effective_config_path(config_path))}
    if (env.get(CLAUDE_BIN_ENV) or "").strip():
        required[CLAUDE_BIN_ENV] = claude_executable(env)
    return required


def claude_config_paths():
    """Effective user settings and user-scoped MCP store for the Claude CLI."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    if configured and configured.strip():
        root = Path(configured).expanduser()
        return {"settings": root / "settings.json",
                "mcp_store": root / ".claude.json",
                "root": root}
    home = Path.home()
    return {"settings": home / ".claude" / "settings.json",
            "mcp_store": home / ".claude.json",
            "root": home / ".claude"}


def manual_claude_snippets(python=None, skill=None, timeout_ms=None,
                           config_path=None, env=None, claude=None):
    """Separate host-settings and user MCP-store snippets; never write them."""
    command = manual_claude_command(python, skill, claude=claude, env=env)
    entry = supervisor_mcp_entry(python, skill, timeout_ms, config_path)
    required_env = claude_registration_env(config_path, env)
    server = {
        "type": "stdio",
        "command": entry["command"],
        "args": entry["args"],
        "timeout": entry["timeout"],
        "env": dict(required_env),
    }
    add_json = [command[0], "mcp", "add-json", "--scope", "user",
                MCP_SERVER_NAME, json.dumps(server, separators=(",", ":"))]
    paths = claude_config_paths()
    return {
        "shell": "export CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0",
        "settings": {
            "destination": str(paths["settings"]),
            "content": {"env": dict(FOREGROUND_ENV)},
        },
        "mcp_server": {
            "destination": str(paths["mcp_store"]),
            "content": {MCP_SERVER_NAME: server},
        },
        "manual_command": " ".join(shlex.quote(item) for item in command),
        "timeout_command": " ".join(shlex.quote(item) for item in add_json),
        "merge_steps": [
            f"Merge the foreground env keys into {paths['settings']} (user scope) "
            "or export them in the interactive host environment before launch.",
            f"Merge the server entry into the user-scoped MCP store {paths['mcp_store']}; "
            "do not put mcpServers in settings.json.",
            "`claude mcp add` does not install the per-server timeout. Either register "
            "with the printed `claude mcp add-json` command or add "
            f"\"timeout\": {entry['timeout']} and the ABDULLAH_CONFIG env to the "
            f"existing entry in {paths['mcp_store']}.",
            "Preserve unrelated settings and MCP servers; re-running the installer "
            "must be a no-op for an identical registration.",
        ],
        "verify": ["Run /mcp inside a fresh Claude Code session and confirm the "
                   "server is connected; do not infer a connection from the "
                   "configuration alone.",
                   "Run `claude mcp get abdullah-orchestrator` to inspect "
                   "scope/command and the separately reported connection status; "
                   "a failed/pending/auth-required status with the same endpoint "
                   "means the configuration is present but the host did not "
                   "connect.",
                   f"Confirm the user MCP entry in {paths['mcp_store']} has "
                   f"timeout {entry['timeout']}.",
                   "If ABDULLAH_CLAUDE_BIN is used, set it in the MCP server "
                   "entry environment (or the controlling CLI environment) so "
                   "the stdio supervisor receives the same absolute executable. "
                   "Re-run with it unset to return to PATH discovery; the "
                   "installer removes the stale managed override while keeping "
                   "user-owned keys.",
                   "A foreground tool call should not auto-background; Ctrl-C/Esc should "
                   "cancel it and the supervisor should preserve recoverable state."],
        "timeout_bound": entry["timeout_bound"],
        "manual_limit": ("Fake CLI tests and documented snippets do not prove the real "
                         "Claude interactive UX, authenticated long stages or reconnect "
                         "semantics. Those require a separately authorized live check."),
    }


def _normalise_command(text):
    try:
        return shlex.split(text.strip())
    except ValueError:
        return text.strip().split()


_DIAGNOSTIC_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_AUTHORIZATION_RE = re.compile(
    r"(?i)\b((?:proxy-)?authorization)\b\s*[:=]\s*"
    r"(?:(?:bearer|basic|digest|token)\s+)?"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)")
_CREDENTIAL_KEY_RE = re.compile(
    r"(?i)\b(token|api[_-]?key|secret|password|passwd)"
    r"(\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_AUTH_SCHEME_RE = re.compile(
    r"(?i)\b(?:Basic|Digest|Token)\s+[A-Za-z0-9+/=._~-]{8,}")


def _redact_embedded_diagnostics(text):
    """Redact credentials inside free-form diagnostics, not only whole URLs."""
    text = _DIAGNOSTIC_URL_RE.sub("<url-redacted>", text)
    text = _AUTHORIZATION_RE.sub(r"\1: <redacted>", text)
    text = _BEARER_RE.sub("Bearer <redacted>", text)
    text = _AUTH_SCHEME_RE.sub("<redacted>", text)
    text = _CREDENTIAL_KEY_RE.sub(r"\1\2<redacted>", text)
    return text


def _safe_diagnostic(value, limit=300):
    """Bound, de-control and credential-redact a text diagnostic."""
    try:
        text = str(value)
    except (TypeError, ValueError, RecursionError):
        return ""
    text = "".join(char if char.isprintable() else " " for char in text)
    text = re.sub(r"\s+", " ", text).strip()
    try:
        text = _redact_embedded_diagnostics(text)
    except (TypeError, ValueError):
        return "<diagnostic omitted>"
    return text[:limit]


_POSITIVE_CLAUDE_STATUS = frozenset({
    "connected", "healthy", "ready", "operational", "reachable", "ok",
})
_NEGATIVE_STATUS_SYMBOL_RE = re.compile(r"[\u2716\u2717\u2718\u274c\u26d4\U0001F6AB]")
_CLAUDE_HEALTH_KEYS = ("status", "health", "connection", "connected")


def _claude_health_text(value):
    """Confirm only an explicit positive current status.

    Negative, uncertain, stale or contradictory diagnostics never prove a
    connection.  The status is matched as a whole phrase rather than by broad
    substring, so ``Unknown (last known: connected)`` is not connected and a
    negative status symbol wins over the word "Connected".
    """
    if isinstance(value, bool):
        return "connected" if value else "failed"
    if not isinstance(value, (str, int, float)):
        return "unknown"
    text = _safe_diagnostic(value, limit=200).casefold()
    if not text:
        return "unknown"
    if _NEGATIVE_STATUS_SYMBOL_RE.search(text):
        return "failed"
    if re.search(
            r"\b(?:not|no longer|n't)\s+(?:currently\s+)?"
            r"(?:connected|healthy|ready|running|available|operational|ok)\b",
            text):
        return "failed"
    if any(marker in text for marker in (
            "failed", "failure", "error", "unreachable", "disconnected",
            "refused", "denied", "cannot connect", "unable to connect",
            "timed out", "timeout")):
        return "failed"
    if any(marker in text for marker in (
            "unknown", "last known", "stale", "uncertain", "not reported",
            "unavailable", "no status")):
        return "unknown"
    if any(marker in text for marker in (
            "auth", "login", "credential", "unauthorized", "unauthorised",
            "forbidden", "token expired", "needs sign")):
        return "auth_required"
    if any(marker in text for marker in ("disabled", "inactive", "turned off")):
        return "disabled"
    if any(marker in text for marker in (
            "pending", "connecting", "starting", "initializing", "initialising")):
        return "pending"
    normalized = re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", text).strip()
    if normalized in _POSITIVE_CLAUDE_STATUS:
        return "connected"
    if re.fullmatch(
            r"(?:connected|healthy|ready|operational|reachable)\s*\([^)]*\)",
            normalized):
        return "connected"
    return "unknown"


def _claude_status_values(value, server):
    """All current-status indicators, including conflicting structured fields."""
    values = []
    for container in (server, value):
        if not isinstance(container, dict):
            continue
        for key in _CLAUDE_HEALTH_KEYS:
            if key not in container:
                continue
            item = container[key]
            if isinstance(item, list):
                values.extend(entry for entry in item
                              if isinstance(entry, (str, int, float, bool)))
            elif isinstance(item, (str, int, float, bool)):
                values.append(item)
    return values


def _combine_claude_status(values, issues):
    """Combine every reported current status conservatively."""
    states = [_claude_health_text(value) for value in values]
    if not states:
        state = "unknown"
        detail = None
    elif "failed" in states:
        state = "failed"
        detail = ("conflicting connection status reports"
                  if len(set(states)) > 1 else
                  (_safe_diagnostic(values[0])
                   if isinstance(values[0], str) else None))
    elif len(set(states)) == 1:
        state = states[0]
        detail = (_safe_diagnostic(values[0])
                  if state != "unknown" and isinstance(values[0], str)
                  else None)
    elif set(states) == {"connected"}:
        state = "connected"
        detail = None
    else:
        state = "unknown"
        detail = "conflicting connection status reports"
    return {"state": state, "detail": detail, "issues": issues[:4],
            "reported": bool(values)}


def _claude_issue_list(text, limit=4):
    issues = []
    for line in str(text or "").splitlines():
        match = re.match(
            r"\s*(Issue|Issues|Error|Errors|Problem|Warning|Info)\s*:\s*(.+?)\s*$",
            line, re.IGNORECASE)
        if match:
            issues.append(_safe_diagnostic(match.group(2)))
    return issues[:limit]


def _claude_issues(value, text):
    issues = _claude_issue_list(text)
    if isinstance(value, dict):
        raw_issues = value.get("issues") or value.get("problems")
        if isinstance(raw_issues, str):
            issues.append(_safe_diagnostic(raw_issues))
        elif isinstance(raw_issues, list):
            issues.extend(_safe_diagnostic(item) for item in raw_issues[:4])
        for key in ("issue", "error", "problem"):
            if isinstance(value.get(key), str):
                issues.append(_safe_diagnostic(value[key]))
    return issues[:4]


def _claude_health(value, server, text):
    """Connection health is separate from the configured endpoint identity."""
    return _combine_claude_status(
        _claude_status_values(value, server), _claude_issues(value, text))


def parse_claude_mcp_get(output):
    """Parse JSON or the human `claude mcp get` text into a normalized record.

    Endpoint identity (scope/transport/command/args) and connection health are
    returned separately: a failed connection can still be a correctly
    configured endpoint, and an omitted health field is unknown, not success.
    """
    text = (output or "").strip()
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if isinstance(value, dict):
        if "mcpServers" in value:
            servers = value.get("mcpServers")
            if not isinstance(servers, dict):
                return None
            server = servers.get(MCP_SERVER_NAME)
        else:
            server = value.get(MCP_SERVER_NAME)
            if server is None:
                server = value.get("server")
            if server is None and ("command" in value or "cmd" in value):
                server = value
        if not isinstance(server, dict):
            return None
        command = server.get("command") or server.get("cmd")
        if not isinstance(command, str) or not command.strip():
            return None
        args = server.get("args") or []
        try:
            health = _claude_health(value, server, text)
        except (AttributeError, TypeError, ValueError, RecursionError):
            health = {"state": "unknown", "detail": None, "issues": [],
                      "reported": False}
        scope = server.get("scope") or value.get("scope") or ""
        transport = server.get("type") or server.get("transport") or "stdio"
        return {"scope": str(scope).lower(),
                "transport": str(transport).lower(),
                "command": command,
                "args": [str(item) for item in args]
                if isinstance(args, list) else [],
                "health": health}
    record = {"scope": "", "transport": "", "command": None, "args": [],
              "health": {"state": "unknown", "detail": None, "issues": [],
                         "reported": False}}
    status_values = []
    for line in text.splitlines():
        match = re.match(
            r"\s*(Scope|Type|Transport|Command|Args|Status|Health|Connection|Connected)"
            r"\s*:\s*(.+?)\s*$", line)
        if not match:
            continue
        key, value = match.group(1), match.group(2)
        if key == "Scope":
            record["scope"] = value.lower()
        elif key in {"Type", "Transport"}:
            record["transport"] = value.lower()
        elif key == "Command":
            record["command"] = value.strip('"')
        elif key == "Args":
            record["args"] = _normalise_command(value)
        else:
            status_values.append(value)
    if not record["command"]:
        return None
    record["health"] = _combine_claude_status(
        status_values, _claude_issue_list(text))
    return record


def inspect_claude_registration(cli, env=None):
    """Distinguish exact/missing/conflicting/inspection-error without guessing."""
    try:
        proc = subprocess.run([cli, "mcp", "get", MCP_SERVER_NAME],
                              capture_output=True, text=True, timeout=30,
                              check=False, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"state": "error", "reason": f"CLI invocation failed: {exc.__class__.__name__}"}
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    safe_output = _safe_diagnostic(output, limit=400)
    if proc.returncode != 0:
        lowered = output.lower()
        if any(marker in lowered for marker in (
                "no mcp server", "not found", "no server", "does not exist",
                "unknown server")):
            return {"state": "missing", "output": safe_output}
        return {"state": "error",
                "reason": "claude mcp get failed; this is not proof the server is absent",
                "returncode": proc.returncode, "output": safe_output}
    record = None
    try:
        record = parse_claude_mcp_get(output)
    except (AttributeError, TypeError, ValueError, RecursionError):
        record = None
    if record is None:
        return {"state": "error",
                "reason": "claude mcp get returned an unparsable configuration",
                "output": safe_output}
    return {"state": "present", "record": record,
            "health": record.get("health"), "output": safe_output}


def _registration_matches(record, python, skill, env=None):
    expected = manual_claude_command(python, skill, env=env)
    if not isinstance(record, dict) or not isinstance(record.get("command"), str) \
            or not record.get("command"):
        return False
    scope = record.get("scope", "")
    if scope and "user" not in scope:
        return False
    transport = record.get("transport", "")
    if transport and "stdio" not in transport:
        return False
    command = _normalise_command(record["command"])
    args = [str(item) for item in record.get("args") or []]
    actual = command + args
    return actual == expected[9:]


def claude_health_summary(health):
    """Fixed installer-facing text; never echo raw host diagnostics."""
    state = str((health or {}).get("state") or "unknown")
    base = {
        "connected": "connected",
        "failed": "failed",
        "pending": "pending",
        "disabled": "disabled",
        "auth_required": "authentication required",
        "unknown": "unknown",
    }.get(state, "unknown")
    if state != "connected":
        base += ("; connection details were omitted. Inspect "
                 "`claude mcp get abdullah-orchestrator` and `/mcp` in a fresh "
                 "Claude session.")
    return base


def _read_json_object(path, label):
    """Read a host JSON object without guessing on unparsable input."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"Cannot read {label} at {path} ({exc.__class__.__name__}); "
            "fix it or register manually.") from exc
    if not isinstance(value, dict):
        raise RuntimeError(
            f"Cannot read {label} at {path}: the JSON root is not an object.")
    return value


def _claude_store_problems(value, entry, required_env):
    """Validate the effective user-scoped Claude record, not just a substring."""
    if not isinstance(value, dict):
        return ["no Claude user MCP store"]
    servers = value.get("mcpServers")
    if not isinstance(servers, dict):
        return ["the Claude user MCP store has no mcpServers object"]
    record = servers.get(MCP_SERVER_NAME)
    if not isinstance(record, dict):
        return [f"{MCP_SERVER_NAME} is not registered in the user MCP store"]
    problems = []
    if str(record.get("type") or "stdio").lower() != "stdio":
        problems.append("transport is not stdio")
    command = record.get("command")
    try:
        same = Path(str(command)).expanduser().resolve() == Path(entry["command"])
    except (OSError, ValueError):
        same = str(command) == entry["command"]
    if not same:
        problems.append(f"command {command!r} does not match {entry['command']!r}")
    args = record.get("args") if isinstance(record.get("args"), list) else []
    if [str(item) for item in args] != entry["args"]:
        problems.append("args do not match the installed supervisor")
    if record.get("timeout") != entry["timeout"]:
        problems.append(
            f"timeout {record.get('timeout')!r} does not match {entry['timeout']}")
    env = record.get("env") if isinstance(record.get("env"), dict) else {}
    for key, value in required_env.items():
        if env.get(key) != value:
            problems.append(f"env {key} does not match {value!r}")
    return problems


def _claude_settings_problems(value):
    env = (value or {}).get("env") if isinstance(value, dict) else None
    if not isinstance(env, dict):
        return ["Claude settings have no env object"]
    return [f"{key} is not {expected!r}"
            for key, expected in FOREGROUND_ENV.items()
            if env.get(key) != expected]


def _claude_store_with_entry(value, entry, required_env, preserved_env=None):
    value = copy.deepcopy(value) if value else {}
    servers = value.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise RuntimeError("The Claude user MCP store has a non-object mcpServers")
    existing = servers.get(MCP_SERVER_NAME)
    existing_env = (existing.get("env")
                    if isinstance(existing, dict)
                    and isinstance(existing.get("env"), dict) else {})
    # Preserve user-owned environment (for example ABDULLAH_STATE_DIR), then
    # overlay the values this installer owns.  The pre-repair copy survives a
    # registration CLI that replaces the whole server entry.
    merged_env = {str(key): value for key, value in existing_env.items()}
    merged_env.update({str(key): value
                       for key, value in (preserved_env or {}).items()})
    merged_env.update({str(key): value for key, value in required_env.items()})
    # Managed keys are reset when the current registration does not own them.
    # In particular, switching back to PATH discovery removes a stale
    # ABDULLAH_CLAUDE_BIN; user-owned keys and unrelated servers are untouched.
    for key in CLAUDE_MANAGED_ENV_KEYS:
        if key not in required_env:
            merged_env.pop(key, None)
    servers[MCP_SERVER_NAME] = {
        "type": "stdio",
        "command": entry["command"],
        "args": list(entry["args"]),
        "timeout": entry["timeout"],
        "env": merged_env,
    }
    return value


def _claude_settings_with_foreground(value):
    value = copy.deepcopy(value) if value else {}
    env = value.setdefault("env", {})
    if not isinstance(env, dict):
        raise RuntimeError("The Claude user settings env is not an object")
    env.update(FOREGROUND_ENV)
    return value


def _restore_bytes(path, text, existed):
    path = Path(path)
    if existed and text is not None:
        path.write_text(text, encoding="utf-8")
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def register_claude(cli=None, python=None, skill=None, env=None, timeout_ms=None,
                    config_path=None, settings_path=None, store_path=None,
                    backup_dir=None):
    """Register and verify the effective Claude user-scoped MCP record.

    The CLI owns the endpoint; the installer then applies the documented
    millisecond timeout and foreground environment to the user MCP store and
    user settings, backing both up privately.  A stale entry for this server
    name is repaired, unrelated entries and settings are preserved, and a
    server registered in another scope is refused.  The effective record is
    reloaded twice before success is reported; an unverifiable registration is
    rolled back with the exact manual setup.
    """
    python = str(Path(python or sys.executable).resolve())
    skill = Path(skill or SKILL)
    env = os.environ if env is None else env
    if native_windows():
        raise RuntimeError(
            "Native Windows Claude registration is unsupported. Run this "
            "installer inside WSL/Ubuntu and register the WSL supervisor from a "
            "Claude Code session that runs in the same WSL distribution. Do not "
            "create Claude links, settings or MCP entries from a native Windows "
            "interpreter; no files were changed.")
    if cli is None:
        cli = claude_executable(env)
    entry = supervisor_mcp_entry(python, skill, timeout_ms, config_path)
    manual = manual_claude_command(python, skill, claude=cli, env=env)
    snippets = manual_claude_snippets(python, skill, timeout_ms, config_path,
                                      env=env, claude=cli)
    required_env = claude_registration_env(config_path, env)
    paths = claude_config_paths()
    settings_file = Path(settings_path or paths["settings"])
    store_file = Path(store_path or paths["mcp_store"])
    base = {"snippets": snippets, "manual": manual,
            "required_env": required_env,
            "store_path": str(store_file),
            "settings_path": str(settings_file),
            "backup_store": None, "backup_settings": None}
    if not cli:
        raise RuntimeError(
            "Claude CLI not found; install it or register manually with: "
            + " ".join(shlex.quote(item) for item in manual)
            + " and merge: "
            + json.dumps(snippets["mcp_server"]["content"], sort_keys=True)
            + ". Or register with: " + snippets["timeout_command"])
    # Validate existing host data before the first CLI write, backup or edit.
    store_existed = store_file.exists()
    store_before = store_file.read_text(encoding="utf-8") if store_existed else None
    settings_existed = settings_file.exists()
    settings_before = (settings_file.read_text(encoding="utf-8")
                       if settings_existed else None)
    store_value_before = _read_json_object(store_file, "Claude user MCP store")
    settings_value_before = _read_json_object(
        settings_file, "Claude user settings")
    preserved_env = {}
    if isinstance(store_value_before, dict):
        servers_before = store_value_before.get("mcpServers")
        prior = (servers_before.get(MCP_SERVER_NAME)
                 if isinstance(servers_before, dict) else None)
        if isinstance(prior, dict) and isinstance(prior.get("env"), dict):
            preserved_env = {str(key): value
                             for key, value in prior["env"].items()}
    before = inspect_claude_registration(cli, env=env)
    if before["state"] == "error":
        raise RuntimeError(
            "Cannot inspect existing Claude MCP registration without guessing: "
            + before.get("reason", "unknown error") + ". Manual command: "
            + " ".join(shlex.quote(item) for item in manual))
    before_record = before.get("record") if before["state"] == "present" else None
    scope = str((before_record or {}).get("scope") or "")
    if scope and "user" not in scope:
        raise RuntimeError(
            "A conflicting Claude MCP server is already registered in scope "
            f"{scope!r}; refusing to overwrite another scope. Inspect with "
            "`claude mcp get abdullah-orchestrator` and remove only the entry "
            "you own.")
    created = False
    rolled_back = False
    changed = False

    def rollback(reason):
        nonlocal rolled_back
        returncode = None
        if created:
            try:
                returncode = subprocess.run(
                    [cli, "mcp", "remove", "--scope", "user", MCP_SERVER_NAME],
                    capture_output=True, text=True, timeout=30,
                    check=False, env=env).returncode
            except (OSError, subprocess.SubprocessError):
                returncode = None
        _restore_bytes(store_file, store_before, store_existed)
        _restore_bytes(settings_file, settings_before, settings_existed)
        rolled_back = True
        return returncode, reason

    try:
        state = "already_registered"
        if before["state"] == "missing":
            added = subprocess.run([cli] + list(manual[1:]), capture_output=True,
                                   text=True, timeout=60, check=False, env=env)
            if added.returncode != 0:
                raise RuntimeError(
                    "Claude MCP registration failed: "
                    + (redact_diagnostic(
                        (added.stderr or added.stdout or "").strip()[:600])
                       or "no output")
                    + ". Manual command: "
                    + " ".join(shlex.quote(item) for item in manual))
            created = True
            changed = True
            state = "registered"
        elif before_record and not _registration_matches(
                before_record, python, skill, env=env):
            state = "repaired"

        store_value = _read_json_object(store_file, "Claude user MCP store") or {}
        settings_value = _read_json_object(settings_file, "Claude user settings") or {}
        desired_store = _claude_store_with_entry(
            store_value, entry, required_env, preserved_env=preserved_env)
        desired_settings = _claude_settings_with_foreground(settings_value)
        if desired_store != store_value:
            base["backup_store"] = _atomic_write_json(
                store_file, desired_store, backup_dir)
            changed = True
        if desired_settings != settings_value:
            base["backup_settings"] = _atomic_write_json(
                settings_file, desired_settings, backup_dir)
            changed = True
        if changed and state == "already_registered":
            state = "repaired"

        problems = []
        health = {"state": "unknown", "detail": None, "issues": [],
                  "reported": False}
        for _attempt in range(2):
            problems = _claude_store_problems(
                _read_json_object(store_file, "Claude user MCP store") or {},
                entry, required_env)
            problems += _claude_settings_problems(
                _read_json_object(settings_file, "Claude user settings") or {})
            inspected = inspect_claude_registration(cli, env=env)
            if (inspected["state"] != "present"
                    or not _registration_matches(
                        inspected["record"], python, skill, env=env)):
                problems.append(
                    "claude mcp get does not report the expected user-scoped "
                    "endpoint")
            else:
                health = inspected.get("health") or {
                    "state": "unknown", "detail": None, "issues": [],
                    "reported": False}
            if problems:
                break
        if problems:
            returncode, _reason = rollback("; ".join(problems))
            raise RuntimeError(
                "Claude MCP registration could not be verified; rollback of the "
                "artifact created by this invocation was attempted "
                f"(returncode={returncode}). Problems: " + "; ".join(problems)
                + ". Inspect with `/mcp`. Manual command: "
                + " ".join(shlex.quote(item) for item in manual)
                + ". Or register with: " + snippets["timeout_command"])
    except (OSError, subprocess.SubprocessError) as exc:
        if created and not rolled_back:
            rollback(str(exc))
        raise RuntimeError(
            "Claude MCP registration failed before completion: "
            f"{exc.__class__.__name__}. Manual command: "
            + " ".join(shlex.quote(item) for item in manual)) from exc
    except RuntimeError:
        if created and not rolled_back:
            rollback("unexpected failure")
        raise

    record = _read_json_object(store_file, "Claude user MCP store")[
        "mcpServers"][MCP_SERVER_NAME]
    return {**base, "ok": True, "changed": changed, "state": state,
            "record": record, "health": health,
            "backup_store": (str(base["backup_store"])
                             if base["backup_store"] else None),
            "backup_settings": (str(base["backup_settings"])
                                if base["backup_settings"] else None)}


def effective_config_path(config_path=None):
    return Path(config_path or os.environ.get("ABDULLAH_CONFIG")
                or Path.home() / ".config/abdullah-orchestrator/config.json")


WATCHDOG_LAUNCHER_NAME = "watchdog-launch.sh"
WATCHDOG_PATH_EXECUTABLES = ("opencode", "claude", "codex", "agy", "docker",
                             "git", "node")
WATCHDOG_BASE_PATH = ("/usr/local/bin", "/usr/bin", "/bin")


def watchdog_launcher_path(config_path=None):
    """The generated launcher beside the effective user configuration."""
    return (effective_config_path(config_path).expanduser().resolve().parent
            / WATCHDOG_LAUNCHER_NAME)


def _watchdog_executable(name, env):
    """The exact PATH hit, without following a symlink to its target."""
    return shutil.which(name, path=env.get("PATH"))


def _watchdog_launcher_parts(python=None, skill=None, config_path=None,
                             state_dir=None, env=None):
    """Build launcher text plus the discovery/self-check plan."""
    env = os.environ if env is None else env
    python = str(Path(python or sys.executable).resolve())
    skill = Path(skill or SKILL).resolve()
    supervisor = str((skill / "scripts/orchestrator.py").resolve())
    config_file = str(effective_config_path(config_path).expanduser().resolve())
    state_root = str(Path(state_dir or os.environ.get(
        "ABDULLAH_STATE_DIR",
        Path.home() / ".local/state/abdullah-orchestrator/runs")).expanduser().resolve())
    found = {}
    tool_directories = []
    for name in WATCHDOG_PATH_EXECUTABLES:
        resolved = _watchdog_executable(name, env)
        if not resolved:
            continue
        found[name] = resolved
        directory = str(Path(resolved).parent)
        # A base directory must stay last so a system node/claude/codex cannot
        # shadow a user-installed one.
        if directory in WATCHDOG_BASE_PATH or directory in tool_directories:
            continue
        tool_directories.append(directory)
    directories = tool_directories + [
        item for item in WATCHDOG_BASE_PATH if item not in tool_directories]
    path_value = ":".join(dict.fromkeys(directories))
    expected = [name for name in ("opencode", "claude", "codex")
                if name in found]
    log_file = str(Path(state_root).parent / "watchdog.log")
    content = "\n".join([
        "#!/bin/sh",
        f"export PATH={shlex.quote(path_value)}",
        f"export ABDULLAH_CONFIG={shlex.quote(config_file)}",
        f"export ABDULLAH_STATE_DIR={shlex.quote(state_root)}",
        "export ABDULLAH_WATCHDOG_EXPECTED_CLIS="
        + shlex.quote(" ".join(expected)),
        f"exec {shlex.quote(python)} {shlex.quote(supervisor)} "
        f"watchdog --interval 600 >> {shlex.quote(log_file)} 2>&1",
        "",
    ])
    return {"content": content, "path": path_value, "found": found,
            "expected": expected}


def watchdog_launcher_content(python=None, skill=None, config_path=None,
                              state_dir=None, env=None):
    """Build the minimal-environment launcher used by the Windows task.

    Only the PATH directories in which the installer actually found each CLI
    are pinned; symlinks are not followed to a target directory. Copying the
    full login PATH would reintroduce /mnt/c Windows directories into a
    non-interactive WSL shell, which is exactly what this bridge avoids.
    """
    return _watchdog_launcher_parts(
        python=python, skill=skill, config_path=config_path,
        state_dir=state_dir, env=env)["content"]


def write_watchdog_launcher(python=None, skill=None, config_path=None,
                            state_dir=None, env=None):
    """Regenerate the launcher with private permissions and return its path."""
    env = os.environ if env is None else env
    parts = _watchdog_launcher_parts(
        python=python, skill=skill, config_path=config_path,
        state_dir=state_dir, env=env)
    for name, found in parts["found"].items():
        current = shutil.which(name, path=parts["path"])
        if not current or (os.path.realpath(current)
                           != os.path.realpath(found)):
            print(f"watchdog launcher warning: {name} resolves to "
                  f"{current or 'nothing'} under the generated PATH instead of "
                  f"{found}; the launcher was still written.")
    launcher = watchdog_launcher_path(config_path)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(parts["content"], encoding="utf-8")
    os.chmod(launcher, 0o700)
    return launcher


def configured_max_stage_seconds(config_path=None):
    """Largest whole-stage budget, from the user's config when it is readable.

    A missing or malformed config falls back to the shipped example so the
    timeout check still happens; the source is returned so the operator can see
    which value was used instead of guessing silently.
    """
    for candidate in (effective_config_path(config_path),
                      SKILL / "scripts/config.example.json"):
        try:
            value = json.loads(Path(candidate).read_text(encoding="utf-8"))
            seconds = value["limits"]["max_stage_seconds"]
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
                continue
            if 0 < float(seconds) < MAX_SERVER_TIMEOUT_MS / 1000.0:
                return {"seconds": float(seconds), "source": str(candidate)}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {"seconds": 17_000.0, "source": "built-in fallback"}


def server_timeout_bound(*, max_stage_seconds=None, requested_ms=None,
                         config_path=None):
    """Validate a finite host timeout against the whole-stage budget.

    Insufficient, non-numeric, non-finite or absurdly large bounds are refused
    with an actionable minimum; nothing is silently clamped.
    """
    if max_stage_seconds is None:
        observed = configured_max_stage_seconds(config_path)
        max_stage_seconds, source = observed["seconds"], observed["source"]
    else:
        source = "caller"
    required_ms = int(float(max_stage_seconds) * 1000) + SERVER_TIMEOUT_MARGIN_MS
    value = RECOMMENDED_SERVER_TIMEOUT_MS if requested_ms is None else requested_ms
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(float(value)):
        raise ValueError(
            "server timeout must be a finite number of milliseconds, got "
            f"{value!r}")
    if value != int(value) or value <= 0 or value > MAX_SERVER_TIMEOUT_MS:
        raise ValueError(
            "server timeout must be a positive whole number of milliseconds "
            f"no larger than {MAX_SERVER_TIMEOUT_MS}, got {value!r}")
    value = int(value)
    if value < required_ms:
        raise ValueError(
            f"server timeout {value} ms is insufficient: max_stage_seconds="
            f"{max_stage_seconds:g} ({source}) requires at least {required_ms} "
            f"ms so the host cannot time out before the supervisor's last "
            f"stage child. Use a larger finite bound (--timeout-ms).")
    return {"requested_ms": value, "required_ms": required_ms,
            "max_stage_seconds": float(max_stage_seconds),
            "margin_ms": SERVER_TIMEOUT_MARGIN_MS, "source": source,
            "accepted": True}


def supervisor_mcp_entry(python=None, skill=None, timeout_ms=None,
                         config_path=None):
    """The stdio MCP server entry the hosts register, with a validated bound."""
    python = str(Path(python or sys.executable).resolve())
    supervisor = str((Path(skill or SKILL) / "scripts/orchestrator.py").resolve())
    bound = server_timeout_bound(requested_ms=timeout_ms, config_path=config_path)
    return {"command": python, "args": [supervisor, "mcp"],
            "timeout": bound["requested_ms"], "timeout_bound": bound}


def antigravity_settings_candidates():
    configured = os.environ.get(ANTIGRAVITY_SETTINGS_ENV)
    if configured and configured.strip():
        return [Path(configured).expanduser()]
    return [Path(item) for item in ANTIGRAVITY_CANDIDATE_SETTINGS]


def antigravity_manual_snippets(python=None, skill=None, timeout_ms=None,
                                config_path=None):
    entry = supervisor_mcp_entry(python, skill, timeout_ms, config_path)
    candidates = [str(item) for item in antigravity_settings_candidates()]
    return {
        "server_name": MCP_SERVER_NAME,
        "server_entry": {"command": entry["command"], "args": entry["args"],
                         "timeout": entry["timeout"],
                         "env": {"ABDULLAH_CONFIG": str(
                             effective_config_path(config_path))}},
        "timeout_bound": entry["timeout_bound"],
        "settings_candidates": candidates,
        "manual_steps": [
            f"Confirm `agy --help` advertises a stdio MCP registration command; "
            f"this installer does not invent one. Register {MCP_SERVER_NAME} "
            f"with command {entry['command']}, args {entry['args']} and "
            f"environment ABDULLAH_CONFIG={effective_config_path(config_path)}.",
            f"Ensure the server-scoped timeout is {entry['timeout']} ms "
            f"(>= {entry['timeout_bound']['required_ms']} ms); do not apply it "
            "globally and do not lower it below the whole-stage budget.",
            "Keep unrelated MCP servers and settings untouched.",
        ],
        "manual_limit": (
            "The installed Antigravity CLI/desktop schema and version were not "
            "available in this environment, so only conflict-safe merging into "
            "an existing mcpServers file is implemented. A missing file or a "
            "different schema is reported, never guessed."),
    }


def inspect_antigravity_settings(path):
    """Classify one candidate settings file without creating or guessing it."""
    path = Path(path)
    if not path.exists():
        return {"state": "missing_file", "path": str(path)}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"state": "invalid", "path": str(path),
                "reason": exc.__class__.__name__}
    if not isinstance(value, dict):
        return {"state": "invalid", "path": str(path),
                "reason": "settings root is not a JSON object"}
    servers = value.get("mcpServers", {})
    if not isinstance(servers, dict):
        return {"state": "unsupported", "path": str(path),
                "reason": "mcpServers is not an object"}
    return {"state": "usable", "path": str(path), "value": value,
            "record": servers.get(MCP_SERVER_NAME)}


def _entry_matches(record, entry):
    if not isinstance(record, dict):
        return False
    command = record.get("command")
    args = record.get("args") or []
    try:
        same_command = Path(str(command)).resolve() == Path(entry["command"])
    except (OSError, ValueError):
        same_command = str(command) == entry["command"]
    return (same_command and isinstance(args, list)
            and [str(item) for item in args] == entry["args"])


def _antigravity_entry_problems(record, entry):
    """Validate command, args, timeout and required env of an effective entry."""
    if not isinstance(record, dict):
        return [f"{MCP_SERVER_NAME} is not registered in mcpServers"]
    problems = []
    if not _entry_matches(record, entry):
        problems.append("command or args do not match the installed supervisor")
    if record.get("timeout") != entry["timeout"]:
        problems.append(
            f"timeout {record.get('timeout')!r} does not match {entry['timeout']}")
    env = record.get("env") if isinstance(record.get("env"), dict) else {}
    for key, value in entry.get("env", {}).items():
        if env.get(key) != value:
            problems.append(f"env {key} does not match {value!r}")
    return problems


def antigravity_settings_selection(explicit=None):
    """Pick an Antigravity settings target without guessing between matches.

    An explicit path always wins.  Otherwise exactly one existing candidate is
    required; zero or several candidates are a non-success with selection
    guidance.  The first candidate is never auto-selected.
    """
    if explicit and str(explicit).strip():
        return {"ok": True, "state": "explicit", "path": str(Path(explicit).expanduser())}
    candidates = [Path(item).expanduser() for item in antigravity_settings_candidates()]
    existing = [item for item in candidates if item.exists()]
    guidance = (
        "Pass --antigravity-settings PATH (or set ANTIGRAVITY_SETTINGS) with the "
        "settings file used by the installed `agy` version, then re-run.")
    if not existing:
        return {"ok": False, "state": "missing",
                "reason": "No Antigravity settings file was found; not guessing one.",
                "candidates": [str(item) for item in candidates],
                "guidance": guidance}
    if len(existing) > 1:
        return {"ok": False, "state": "ambiguous",
                "reason": ("More than one Antigravity settings candidate exists; "
                           "refusing to auto-select the first."),
                "candidates": [str(item) for item in existing],
                "guidance": guidance}
    return {"ok": True, "state": "single", "path": str(existing[0]),
            "candidates": [str(item) for item in existing]}


def _private_backup(path, backup_dir=None):
    """Copy an existing host file to a 0600 backup before an actual rewrite."""
    path = Path(path)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ")
    directory = Path(backup_dir) if backup_dir else path.parent
    directory.mkdir(parents=True, exist_ok=True)
    backup = directory / f"{path.name}.{stamp}.bak"
    backup.write_bytes(path.read_bytes())
    os.chmod(backup, 0o600)
    return backup


def _atomic_write_text(path, text, backup_dir=None):
    """Atomically replace a host file, backing up the old bytes at 0600."""
    path = Path(path)
    existed = path.exists()
    mode = (os.stat(path).st_mode & 0o777) if existed else 0o600
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _private_backup(path, backup_dir) if existed else None
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                     dir=path.parent, prefix=f".{path.name}.",
                                     delete=False) as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
        temporary = Path(stream.name)
    os.chmod(temporary, mode)
    os.replace(temporary, path)
    try:
        descriptor = os.open(path.parent, os.O_RDONLY)
    except OSError:
        descriptor = None
    if descriptor is not None:
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return backup


def _atomic_write_json(path, value, backup_dir=None):
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return _atomic_write_text(path, text, backup_dir)


def register_antigravity(settings_path, python=None, skill=None,
                         timeout_ms=None, config_path=None, write=None,
                         backup_dir=None):
    """Idempotently merge the supervisor into an Antigravity settings file.

    The path is mandatory: an absent file, invalid JSON or a different schema is
    reported instead of creating a guessed location.  Unrelated servers and
    keys are preserved, a stale orchestrator entry is repaired with a private
    backup, and the effective record is reloaded twice before success.  The
    entry carries the executable, args, milliseconds timeout and required
    ABDULLAH_CONFIG environment.
    """
    entry = supervisor_mcp_entry(python, skill, timeout_ms, config_path)
    entry["env"] = {"ABDULLAH_CONFIG": str(effective_config_path(config_path))}
    manual_entry = json.dumps(
        {key: entry[key] for key in ("command", "args", "timeout", "env")},
        sort_keys=True)
    state = inspect_antigravity_settings(settings_path)
    if state["state"] == "missing_file":
        raise RuntimeError(
            f"No Antigravity settings file at {state['path']}. Create or select "
            "it with --antigravity-settings, or register manually: "
            + " / ".join(antigravity_manual_snippets(
                python, skill, timeout_ms, config_path)["manual_steps"][:1]))
    if state["state"] == "invalid":
        raise RuntimeError(
            f"Refusing to rewrite unparsable Antigravity settings at "
            f"{state['path']} ({state['reason']}); fix it or choose another "
            "path.")
    if state["state"] == "unsupported":
        raise RuntimeError(
            f"Refusing to guess the Antigravity schema at {state['path']}: "
            f"{state['reason']}. Register manually with this entry: {manual_entry}")
    existing = state["record"]
    value = copy.deepcopy(state["value"])
    servers = value.setdefault("mcpServers", {})
    problems = _antigravity_entry_problems(existing, entry)
    if not problems:
        return {"ok": True, "changed": False, "state": "already_registered",
                "path": state["path"], "entry": existing, "backup": None,
                "timeout_bound": entry["timeout_bound"]}
    repaired = isinstance(existing, dict)
    servers[MCP_SERVER_NAME] = {key: copy.deepcopy(entry[key])
                                for key in ("command", "args", "timeout", "env")}
    if write is False:
        return {"ok": True, "changed": True, "state": "preview",
                "path": state["path"], "entry": value["mcpServers"][MCP_SERVER_NAME],
                "backup": None, "timeout_bound": entry["timeout_bound"]}
    backup = _atomic_write_json(settings_path, value, backup_dir)
    for _attempt in range(2):
        reloaded = inspect_antigravity_settings(settings_path)
        if reloaded["state"] != "usable":
            raise RuntimeError(
                "Antigravity registration could not be verified; the reloaded "
                f"settings are {reloaded['state']}: "
                f"{reloaded.get('reason', 'unknown')}. Backup: {backup}. "
                f"Register manually with this entry: {manual_entry}")
        problems = _antigravity_entry_problems(reloaded.get("record"), entry)
        if problems:
            raise RuntimeError(
                "Antigravity registration could not be verified twice: "
                + "; ".join(problems) + f". Backup: {backup}. Register manually "
                f"with this entry: {manual_entry}")
    return {"ok": True, "changed": True,
            "state": "repaired" if repaired else "registered",
            "path": state["path"],
            "entry": value["mcpServers"][MCP_SERVER_NAME],
            "backup": str(backup) if backup else None,
            "timeout_bound": entry["timeout_bound"]}


def desktop_setup(python=None, skill=None, config_path=None, distro=None,
                  state_dir=None):
    """WSL identity and the Windows-side launch bridge for the desktop app.

    Everything here is observed on this Linux side.  A Windows desktop chat is
    only a coordinator; running the CLI in its integrated terminal is not GUI
    integration.
    """
    python = str(Path(python or sys.executable).resolve())
    skill = Path(skill or SKILL).resolve()
    supervisor = str((skill / "scripts/orchestrator.py").resolve())
    distro = distro or os.environ.get("WSL_DISTRO_NAME") or None
    opencode = shutil.which("opencode")
    agy = shutil.which("agy")
    config_file = str(Path(effective_config_path(config_path)).expanduser().resolve())
    state_root = str(Path(state_dir or os.environ.get(
        "ABDULLAH_STATE_DIR",
        Path.home() / ".local/state/abdullah-orchestrator/runs")).expanduser().resolve())
    entry = supervisor_mcp_entry(python, skill, config_path=config_path)
    linux_entry = {"command": python, "args": [supervisor, "mcp"],
                   "timeout": entry["timeout"]}
    path_entries = []
    for executable in (opencode, agy):
        if executable:
            path_entries.append(str(Path(executable).resolve().parent))
    path_entries += ["/usr/local/bin", "/usr/bin", "/bin"]
    launch_env = {"PATH": ":".join(dict.fromkeys(path_entries)),
                  "ABDULLAH_CONFIG": config_file,
                  "ABDULLAH_STATE_DIR": state_root}
    windows_args = []
    if distro:
        windows_args += ["-d", distro]
    windows_args += ["--cd", str(skill), "--exec", "/usr/bin/env"]
    windows_args += [f"{key}={value}" for key, value in launch_env.items()]
    windows_args += [python, supervisor, "mcp"]
    blockers = []
    if not distro:
        blockers.append(
            "WSL_DISTRO_NAME is unset; select the Ubuntu distro explicitly and "
            "do not assume the default distribution.")
    if not agy:
        blockers.append(
            "agy is not on PATH in this shell; Antigravity Architect dispatch "
            "and CLI live validation stay blocked until the installed CLI is "
            "verified.")
    if not opencode:
        blockers.append(
            "opencode is not on PATH; worker routes cannot dispatch until the "
            "installed CLI is available.")
    return {
        "ok": not blockers,
        "distro": distro,
        "python": python,
        "checkout": str(skill),
        "supervisor": supervisor,
        "config": str(effective_config_path(config_path)),
        "state": str(Path(state_dir or os.environ.get(
            "ABDULLAH_STATE_DIR",
            Path.home() / ".local/state/abdullah-orchestrator/runs"))),
        "opencode": opencode,
        "agy": agy,
        "linux_entry": linux_entry,
        "windows_launch": {"command": "C:/Windows/System32/wsl.exe",
                           "args": windows_args,
                           "env": launch_env,
                           "timeout": entry["timeout"]},
        "timeout_bound": entry["timeout_bound"],
        "blockers": blockers,
        "notes": [
            "Register the server in the desktop application's own MCP settings, "
            "not only in a terminal.",
            "The desktop conversation model is managed by the desktop app; the "
            "dispatched Architect route comes from the supervisor config.",
            "Integrated-terminal CLI execution does not satisfy desktop "
            "integration.",
        ],
    }


CODEX_HOME_ENV = "CODEX_HOME"
CODEX_CONFIG_NAME = "config.toml"
_CODEX_HEADER_RE = re.compile(
    r'(?m)^[ \t]*\[[ \t]*mcp_servers[ \t]*\.[ \t]*"?abdullah-orchestrator"?'
    r'[ \t]*\][ \t]*(?:#.*)?$')
_CODEX_ENV_HEADER_RE = re.compile(
    r'(?m)^[ \t]*\[[ \t]*mcp_servers[ \t]*\.[ \t]*"?abdullah-orchestrator"?'
    r'[ \t]*\.[ \t]*env[ \t]*\][ \t]*(?:#.*)?$')
_TOML_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'')
_TOML_VALUE_RE = re.compile(
    r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|[^,\n}]+')


def codex_config_path(path=None):
    """The Codex CLI configuration file; CODEX_HOME is honoured when set."""
    if path and str(path).strip():
        return Path(path).expanduser()
    configured = os.environ.get(CODEX_HOME_ENV)
    root = (Path(configured).expanduser() if configured and configured.strip()
            else Path.home() / ".codex")
    return root / CODEX_CONFIG_NAME


def _toml_string(value):
    return json.dumps(str(value), ensure_ascii=False)


def _toml_unquote(token):
    token = token.strip()
    if token.startswith('"'):
        try:
            return json.loads(token)
        except ValueError:
            return token.strip('"')
    if token.startswith("'"):
        return token[1:-1]
    return token


def _toml_pairs(chunk):
    pairs = {}
    for match in re.finditer(
            r'("(?:[^"\\]|\\.)*"|\'[^\']*\'|[A-Za-z0-9_-]+)[ \t]*=[ \t]*'
            r'("(?:[^"\\]|\\.)*"|\'[^\']*\'|[^,\n}]+)', chunk):
        pairs[_toml_unquote(match.group(1))] = _toml_unquote(match.group(2))
    return pairs


def _codex_section_body(text, header):
    body_start = header.end()
    rest = text[body_start:]
    end = body_start + len(rest)
    for candidate in re.finditer(r'(?m)^[ \t]*\[', rest):
        start = body_start + candidate.start()
        line_end = text.find("\n", start)
        line = text[start:line_end if line_end != -1 else len(text)]
        if _CODEX_ENV_HEADER_RE.match(line):
            continue
        end = start
        break
    return text[body_start:end]


def parse_codex_server_text(text):
    """Parse only the orchestrator's Codex server table from config.toml."""
    header = _CODEX_HEADER_RE.search(text or "")
    if not header:
        return None
    body = _codex_section_body(text, header)
    record = {"command": None, "args": [], "tool_timeout_sec": None, "env": {}}
    command = re.search(
        r'(?m)^[ \t]*command[ \t]*=[ \t]*("(?:[^"\\]|\\.)*"|\'[^\']*\')', body)
    if command:
        record["command"] = _toml_unquote(command.group(1))
    args = re.search(r'(?ms)^[ \t]*args[ \t]*=[ \t]*\[(.*?)\]', body)
    if args:
        record["args"] = [_toml_unquote(item)
                          for item in _TOML_STRING_RE.findall(args.group(1))]
    timeout = re.search(
        r'(?m)^[ \t]*tool_timeout_sec[ \t]*=[ \t]*([0-9]+(?:\.[0-9]+)?)', body)
    if timeout:
        value = float(timeout.group(1))
        record["tool_timeout_sec"] = int(value) if value == int(value) else value
    env = re.search(r'(?ms)^[ \t]*env[ \t]*=[ \t]*\{(.*?)\}', body)
    if env:
        record["env"].update(_toml_pairs(env.group(1)))
    env_header = _CODEX_ENV_HEADER_RE.search(text)
    if env_header:
        env_body = _codex_section_body(text, env_header)
        record["env"].update(_toml_pairs(env_body))
    return record


def inspect_codex_config(path):
    """Classify the Codex host file without writing or guessing it."""
    path = Path(path)
    if not path.exists():
        return {"state": "missing_file", "path": str(path), "record": None}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"state": "unreadable", "path": str(path),
                "reason": exc.__class__.__name__, "record": None}
    record = parse_codex_server_text(text)
    if record is None:
        return {"state": "missing_entry", "path": str(path), "record": None}
    return {"state": "present", "path": str(path), "record": record}


def codex_entry_problems(record, entry, required_env):
    """Validate the effective Codex record: command, args, seconds timeout, env."""
    if not isinstance(record, dict):
        return [f"no [mcp_servers.{MCP_SERVER_NAME}] table"]
    problems = []
    command = record.get("command")
    try:
        same = Path(str(command)).expanduser().resolve() == Path(entry["command"])
    except (OSError, ValueError):
        same = str(command) == entry["command"]
    if not same:
        problems.append(f"command {command!r} does not match {entry['command']!r}")
    if [str(item) for item in record.get("args") or []] != entry["args"]:
        problems.append("args do not match the installed supervisor")
    expected_seconds = int(math.ceil(entry["timeout"] / 1000.0))
    if record.get("tool_timeout_sec") != expected_seconds:
        problems.append(
            f"tool_timeout_sec {record.get('tool_timeout_sec')!r} does not "
            f"match {expected_seconds}")
    env = record.get("env") if isinstance(record.get("env"), dict) else {}
    for key, value in required_env.items():
        if env.get(key) != value:
            problems.append(f"env {key} does not match {value!r}")
    return problems


def _codex_section_text(entry, required_env):
    seconds = int(math.ceil(entry["timeout"] / 1000.0))
    lines = [
        f"[mcp_servers.{MCP_SERVER_NAME}]",
        f"command = {_toml_string(entry['command'])}",
        "args = [" + ", ".join(_toml_string(item) for item in entry["args"]) + "]",
        f"tool_timeout_sec = {seconds}",
    ]
    if required_env:
        lines.append("env = { " + ", ".join(
            f"{_toml_string(key)} = {_toml_string(value)}"
            for key, value in required_env.items()) + " }")
    return "\n".join(lines) + "\n"


class CodexConfigError(RuntimeError):
    """The existing Codex configuration cannot be merged without guessing."""


_CODEX_OWNED_KEYS = ("command", "args", "tool_timeout_sec")
_CODEX_DOTTED_RE = re.compile(
    r'(?m)^[ \t]*(?:"mcp_servers"|mcp_servers)[ \t]*\.[ \t]*'
    r'(?:"abdullah-orchestrator"|abdullah-orchestrator)[ \t]*\.')
_CODEX_SERVERS_TABLE_RE = re.compile(
    r'(?m)^[ \t]*\[[ \t]*mcp_servers[ \t]*\][ \t]*(?:#.*)?$')
_CODEX_INLINE_ENV_RE = re.compile(r'^[ \t]*env[ \t]*=[ \t]*\{')
_CODEX_KEY_RE = re.compile(r"^[ \t]*([A-Za-z0-9_-]+)[ \t]*=")


def codex_representation_problem(text):
    """Report an existing representation this installer cannot merge safely.

    A dotted-key or inline-table definition, or a duplicated table, would make
    a surgical merge ambiguous; the caller must fall back to the documented
    manual setup instead of claiming a verified registration.
    """
    text = text or ""
    if len(_CODEX_HEADER_RE.findall(text)) > 1:
        return "the orchestrator table is defined more than once"
    if len(_CODEX_ENV_HEADER_RE.findall(text)) > 1:
        return "the orchestrator env table is defined more than once"
    if _CODEX_DOTTED_RE.search(text):
        return ("the orchestrator server uses dotted keys, which this installer "
                "cannot verify")
    inline = _CODEX_SERVERS_TABLE_RE.search(text)
    if inline:
        body = _codex_section_body(text, inline)
        if re.search(r'(?m)^[ \t]*"?abdullah-orchestrator"?[ \t]*=', body):
            return ("the orchestrator server is defined inside an inline "
                    "[mcp_servers] table, which this installer cannot verify")
    span = _codex_section_span(text)
    if span is not None:
        header, env, _end = span
        if env is not None:
            main = text[header.end():env.start()]
            if re.search(r'(?m)^[ \t]*env[ \t]*=', main):
                return ("the orchestrator table defines env both inline and as "
                        "a subtable")
    return None


def _line_ending(line):
    stripped = line.rstrip("\r\n")
    return line[len(stripped):] or "\n"


def _bracket_delta(line):
    """Net brackets in TOML syntax, ignoring quoted strings and comments."""
    code = re.sub(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'', "", line)
    code = code.split("#", 1)[0]
    return (code.count("[") - code.count("]")
            + code.count("{") - code.count("}"))


def _assignment_end(lines, start):
    """Index just past a possibly multi-line TOML assignment."""
    depth = 0
    index = start
    while index < len(lines):
        depth += _bracket_delta(lines[index])
        index += 1
        if depth <= 0:
            return index
    raise CodexConfigError("an existing TOML value is not terminated")


def _replace_assignment(lines, key, replacement):
    pattern = re.compile(r"^[ \t]*" + re.escape(key) + r"[ \t]*=")
    result, replaced, index = [], False, 0
    while index < len(lines):
        if pattern.match(lines[index]):
            if replaced:
                raise CodexConfigError(
                    f"the existing table defines {key!r} more than once")
            result.append(replacement + _line_ending(lines[index]))
            index = _assignment_end(lines, index)
            replaced = True
            continue
        result.append(lines[index])
        index += 1
    return result, replaced


def _merge_inline_env(lines, required_env):
    """Merge the required env keys into an existing inline env mapping."""
    result, merged, index = [], False, 0
    while index < len(lines):
        line = lines[index]
        if _CODEX_INLINE_ENV_RE.match(line):
            if merged:
                raise CodexConfigError(
                    "the existing table defines env more than once")
            end = _assignment_end(lines, index)
            chunk = "".join(lines[index:end])
            opening, closing = chunk.find("{"), chunk.rfind("}")
            if closing <= opening:
                raise CodexConfigError(
                    "the existing inline env table is not terminated")
            pairs = dict(_toml_pairs(chunk[opening + 1:closing]))
            pairs.update(required_env)
            rendered = "env = { " + ", ".join(
                f"{_toml_string(key)} = {_toml_string(value)}"
                for key, value in pairs.items()) + " }"
            result.append(rendered + _line_ending(line))
            index = end
            merged = True
            continue
        result.append(line)
        index += 1
    return result, merged


def _merge_codex_region(region, header, env_header, entry, required_env):
    """Rewrite only installer-owned keys inside one orchestrator table region."""
    split = env_header.start() - header.start() if env_header else len(region)
    main_lines = region[:split].splitlines(keepends=True)
    if not main_lines:
        raise CodexConfigError("the existing orchestrator table is empty")
    header_line, body = main_lines[0], main_lines[1:]
    seconds = int(math.ceil(entry["timeout"] / 1000.0))
    updates = (
        ("command", f"command = {_toml_string(entry['command'])}"),
        ("args", "args = [" + ", ".join(
            _toml_string(item) for item in entry["args"]) + "]"),
        ("tool_timeout_sec", f"tool_timeout_sec = {seconds}"),
    )
    for key, replacement in updates:
        body, replaced = _replace_assignment(body, key, replacement)
        if not replaced:
            body.append(replacement + "\n")
    if required_env:
        body, inline = _merge_inline_env(body, required_env)
        if not inline and not env_header:
            body.append("env = { " + ", ".join(
                f"{_toml_string(key)} = {_toml_string(value)}"
                for key, value in required_env.items()) + " }\n")
    env_text = ""
    if env_header:
        env_lines = region[split:].splitlines(keepends=True)
        env_header_line, env_body = env_lines[0], env_lines[1:]
        for key, value in required_env.items():
            env_body, replaced = _replace_assignment(
                env_body, key, f"{key} = {_toml_string(value)}")
            if not replaced:
                env_body.append(f"{key} = {_toml_string(value)}\n")
        env_text = "".join([env_header_line] + env_body)
    merged = "".join([header_line] + body) + env_text
    if not merged.endswith("\n"):
        merged += "\n"
    return merged


def _codex_section_span(text):
    """Locate the orchestrator table and its optional env subtable."""
    header = _CODEX_HEADER_RE.search(text or "")
    if not header:
        return None
    end = len(text)
    for candidate in re.finditer(r'(?m)^[ \t]*\[', text[header.end():]):
        start = header.end() + candidate.start()
        line_end = text.find("\n", start)
        line = text[start:line_end if line_end != -1 else len(text)]
        if _CODEX_ENV_HEADER_RE.match(line):
            continue
        end = start
        break
    env = _CODEX_ENV_HEADER_RE.search(text, header.end())
    if env is not None and env.start() >= end:
        env = None
    return header, env, end


def _preserved_codex_fragments(text, required_env):
    """Compare-able form of exactly the user-owned settings in the table."""
    fragments = {"main": [], "env": [], "outside": text or ""}
    span = _codex_section_span(text or "")
    if span is None:
        return fragments
    header, env, end = span
    region = text[header.start():end]
    fragments["outside"] = text[:header.start()] + text[end:]
    split = env.start() - header.start() if env is not None else len(region)
    main_lines = region[:split].splitlines(keepends=True)[1:]
    index = 0
    while index < len(main_lines):
        match = _CODEX_KEY_RE.match(main_lines[index])
        if match:
            stop = _assignment_end(main_lines, index)
            key = match.group(1)
            if key not in _CODEX_OWNED_KEYS and key != "env":
                fragments["main"].append(
                    "".join(main_lines[index:stop]).strip())
            index = stop
            continue
        index += 1
    if env is not None:
        env_lines = region[split:].splitlines(keepends=True)[1:]
        index = 0
        while index < len(env_lines):
            match = _CODEX_KEY_RE.match(env_lines[index])
            if match:
                stop = _assignment_end(env_lines, index)
                key = match.group(1)
                if key not in required_env:
                    fragments["env"].append(
                        "".join(env_lines[index:stop]).strip())
                index = stop
                continue
            index += 1
    return fragments


def codex_preservation_problems(before_text, after_text, required_env):
    """Assert user-owned keys, extra env and other tables survived the merge."""
    before_text = before_text or ""
    if codex_representation_problem(before_text):
        return []
    before = _preserved_codex_fragments(before_text, required_env)
    after = _preserved_codex_fragments(after_text or "", required_env)
    problems = []
    if _codex_section_span(before_text) is None:
        if before_text.strip() and not (after_text or "").startswith(
                before_text.rstrip("\n")):
            problems.append("unrelated Codex configuration changed")
    elif before["outside"] != after["outside"]:
        problems.append("unrelated Codex configuration changed")
    if before["main"] != after["main"]:
        problems.append(
            "existing orchestrator tool settings were not preserved")
    if before["env"] != after["env"]:
        problems.append(
            "existing orchestrator environment entries were not preserved")
    return problems


def write_codex_server(path, entry, required_env, backup_dir=None):
    """Merge only installer-owned keys into the orchestrator Codex table.

    Every other key in the table (tool policy, enabled flags, custom values),
    every extra environment entry and every other [mcp_servers.*] table is
    preserved byte-for-byte.  An ambiguous existing representation is refused
    with CodexConfigError rather than rewritten.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    representation = codex_representation_problem(text)
    if representation:
        raise CodexConfigError(representation)
    span = _codex_section_span(text)
    if span is None:
        updated = text
        if updated and not updated.endswith("\n"):
            updated += "\n"
        if updated.strip():
            updated += "\n"
        updated += _codex_section_text(entry, required_env)
    else:
        header, env, end = span
        merged = _merge_codex_region(
            text[header.start():end], header, env, entry, required_env)
        updated = text[:header.start()] + merged + text[end:]
    problems = codex_entry_problems(
        parse_codex_server_text(updated), entry, required_env)
    problems += codex_preservation_problems(text, updated, required_env)
    if problems:
        raise CodexConfigError(
            "the merged Codex table cannot be verified: " + "; ".join(problems))
    if updated == text:
        return None
    return _atomic_write_text(path, updated, backup_dir)


def _atomic_write_bytes(path, payload):
    """Atomically replace a file without creating another backup."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = (os.stat(path).st_mode & 0o777) if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent,
                                     prefix=f".{path.name}.",
                                     delete=False) as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
        temporary = Path(stream.name)
    os.chmod(temporary, mode)
    os.replace(temporary, path)


def _restore_prior_codex_config(path, prior_bytes, written_bytes):
    """Restore pre-invocation bytes unless a concurrent write intervened."""
    path = Path(path)
    try:
        current = path.read_bytes() if path.exists() else None
    except OSError as exc:
        return {"restored": False, "concurrent": True,
                "reason": (f"cannot re-read {path.name}: "
                           f"{exc.__class__.__name__}")}
    if current != written_bytes:
        return {"restored": False, "concurrent": True,
                "reason": ("the file changed after this installer wrote it; "
                           "leaving it untouched to preserve those changes")}
    try:
        if prior_bytes is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        else:
            _atomic_write_bytes(path, prior_bytes)
    except OSError as exc:
        return {"restored": False, "concurrent": False,
                "reason": f"restore failed: {exc.__class__.__name__}"}
    return {"restored": True, "concurrent": False}


def codex_manual_setup(config_path, entry, required_env):
    block = _codex_section_text(entry, required_env).rstrip()
    return {
        "path": str(config_path),
        "section": block,
        "steps": [
            f"Ensure these installer-owned settings are present in {config_path}:",
            block,
            "Keep every other key in that table (including tool policy, enabled "
            "flags and extra environment entries) and every other "
            "[mcp_servers.*] table intact.",
            "Restart Codex; a running session keeps its old client configuration.",
        ],
    }


def inspect_codex_cli(cli, env=None):
    try:
        proc = subprocess.run([cli, "mcp", "get", MCP_SERVER_NAME],
                              capture_output=True, text=True, timeout=30,
                              check=False, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"state": "error",
                "reason": f"CLI invocation failed: {exc.__class__.__name__}"}
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        lowered = output.lower()
        if any(marker in lowered for marker in (
                "no mcp server", "not found", "no server", "does not exist",
                "unknown server")):
            return {"state": "missing", "output": output[:400]}
        return {"state": "error",
                "reason": "codex mcp get failed; this is not proof it is absent",
                "returncode": proc.returncode, "output": output[:400]}
    return {"state": "present", "output": output[:400]}


def register_codex(cli=None, python=None, skill=None, timeout_ms=None,
                   config_path=None, env=None, codex_config=None,
                   backup_dir=None):
    """Register and verify the effective Codex stdio record twice.

    Codex's supported per-server settings live in `config.toml`, so this
    installer merges its owned keys (executable, args, seconds timeout and the
    required ABDULLAH_CONFIG entry) into the orchestrator table instead of
    replacing it.  Existing tool policy, extra environment entries and every
    other [mcp_servers.*] table are preserved.  A stale orchestrator table is
    repaired with a private backup; an ambiguous representation, missing CLI,
    failed add or unverifiable reload is a non-success that carries the exact
    manual table.  After a failed reload the pre-invocation bytes are restored
    unless the file changed concurrently, in which case it is left untouched.
    """
    python = str(Path(python or sys.executable).resolve())
    skill = Path(skill or SKILL).resolve()
    supervisor = str((skill / "scripts/orchestrator.py").resolve())
    entry = supervisor_mcp_entry(python, skill, timeout_ms, config_path)
    codex_file = codex_config_path(codex_config)
    required_env = {"ABDULLAH_CONFIG": str(effective_config_path(config_path))}
    manual = ["codex", "mcp", "add", MCP_SERVER_NAME, "--", python,
              supervisor, "mcp"]
    expected = [python, supervisor, "mcp"]
    result = {"ok": False, "changed": False, "entry": None,
              "timeout_bound": entry["timeout_bound"],
              "required_env": required_env, "config_path": str(codex_file),
              "backup": None,
              "manual_command": " ".join(shlex.quote(item) for item in manual),
              "manual_setup": codex_manual_setup(codex_file, entry, required_env),
              "timeout_remediation": (
                  f"tool_timeout_sec in {codex_file} must be at least "
                  f"{int(math.ceil(entry['timeout'] / 1000.0))} seconds; the "
                  "installer does not rewrite unrelated Codex settings.")}
    if cli is None:
        cli = shutil.which("codex", path=(env or os.environ).get("PATH"))
    if not cli:
        return {**result, "state": "missing_cli",
                "reason": ("codex CLI not found; use the manual command and "
                           "host table printed below")}

    inspection = inspect_codex_cli(cli, env=env)
    if inspection["state"] == "error":
        return {**result, "state": "inspect_failed",
                "reason": inspection["reason"], "observed": inspection["output"]}
    state = inspect_codex_config(codex_file)
    if state["state"] == "unreadable":
        return {**result, "state": "config_unreadable",
                "reason": (f"cannot read {codex_file}: {state['reason']}; refusing "
                           "to rewrite or guess it")}
    try:
        prior_bytes = codex_file.read_bytes() if codex_file.exists() else None
    except OSError as exc:
        return {**result, "state": "config_unreadable",
                "reason": (f"cannot read {codex_file}: {exc.__class__.__name__}; "
                           "refusing to rewrite or guess it")}
    prior_text = prior_bytes.decode("utf-8") if prior_bytes is not None else ""
    representation = codex_representation_problem(prior_text)
    if representation:
        return {**result, "state": "unsupported_representation",
                "reason": (f"refusing to rewrite {codex_file}: {representation}. "
                           "Merge the installer-owned keys from the manual host "
                           "table into the existing table and keep its other "
                           "settings.")}
    problems = codex_entry_problems(state.get("record"), entry, required_env)
    changed = False
    add_wrote = False
    mutation_baseline = prior_bytes
    if problems:
        if inspection["state"] == "present" and state["state"] != "present":
            return {**result, "state": "unverified",
                    "reason": ("codex mcp get reports an entry but the effective "
                               f"table in {codex_file} is missing or different; "
                               "inspect both before editing"),
                    "observed": inspection["output"], "problems": problems}
        if state["state"] == "present":
            new_state = "repaired"
        else:
            added = subprocess.run(
                [cli, "mcp", "add", MCP_SERVER_NAME, "--", *expected],
                capture_output=True, text=True, check=False, env=env)
            if added.returncode != 0:
                return {**result, "state": "add_failed",
                        "reason": (added.stderr or added.stdout
                                   or "codex mcp add failed").strip()[:600]}
            add_wrote = True
            new_state = "registered"
            try:
                mutation_baseline = (
                    codex_file.read_bytes() if codex_file.exists() else None)
            except OSError:
                mutation_baseline = None
        try:
            result["backup"] = write_codex_server(
                codex_file, entry, required_env, backup_dir)
        except CodexConfigError as exc:
            rollback = None
            if add_wrote:
                rollback = _restore_prior_codex_config(
                    codex_file, prior_bytes, mutation_baseline)
            still_changed = bool(
                add_wrote and not (rollback or {}).get("restored"))
            return {**result, "changed": still_changed,
                    "state": "unsupported_representation",
                    "reason": (f"refusing to rewrite {codex_file}: {exc}. Merge "
                               "the installer-owned keys from the manual host "
                               "table into the existing table and keep its other "
                               "settings."),
                    "rollback": rollback}
        except OSError as exc:
            rollback = None
            if add_wrote:
                rollback = _restore_prior_codex_config(
                    codex_file, prior_bytes, mutation_baseline)
            still_changed = bool(
                add_wrote and not (rollback or {}).get("restored"))
            return {**result, "changed": still_changed,
                    "state": "write_failed",
                    "reason": exc.__class__.__name__,
                    "rollback": rollback}
        changed = True
    else:
        new_state = "already_registered"

    try:
        written_bytes = codex_file.read_bytes() if codex_file.exists() else None
    except OSError:
        written_bytes = None
    observed = None
    for _attempt in range(2):
        loaded = inspect_codex_config(codex_file)
        try:
            loaded_text = (codex_file.read_text(encoding="utf-8")
                           if codex_file.exists() else "")
        except OSError:
            loaded_text = prior_text
        problems = codex_entry_problems(loaded.get("record"), entry, required_env)
        problems += codex_preservation_problems(
            prior_text, loaded_text, required_env)
        verified = inspect_codex_cli(cli, env=env)
        if verified["state"] != "present" or not all(
                token in (verified.get("output") or "") for token in expected):
            problems.append("codex mcp get does not report the expected endpoint")
        observed = verified.get("output") or observed
        if problems:
            if changed:
                rollback = _restore_prior_codex_config(
                    codex_file, prior_bytes, written_bytes)
            else:
                rollback = {"restored": False, "concurrent": False,
                            "reason": "no Codex file was written"}
            if rollback.get("restored"):
                changed = False
                recovery = "the previous Codex configuration was restored"
            elif rollback.get("concurrent"):
                recovery = ("the previous Codex configuration was NOT restored "
                            "because the file changed concurrently")
            else:
                recovery = ("the previous Codex configuration was NOT restored: "
                            + str(rollback.get("reason")))
            return {**result, "changed": changed, "state": "unverified",
                    "reason": ("registration could not be verified twice; "
                               + recovery + "; inspect `codex mcp get` and "
                               "apply the manual host table"),
                    "problems": problems, "observed": observed,
                    "rollback": rollback,
                    "backup": str(result["backup"]) if result["backup"] else None}
    record = inspect_codex_config(codex_file).get("record")
    return {**result, "ok": True, "changed": changed, "state": new_state,
            "entry": record, "observed": observed,
            "backup": str(result["backup"]) if result["backup"] else None}


def install(argv=None):
    parser = argparse.ArgumentParser(description="Install Abdullah Orchestrator on WSL")
    parser.add_argument("--no-claude", action="store_true", help="Skip the Claude Code discovery link")
    parser.add_argument("--register-codex", action="store_true",
                        help="Register the stdio MCP supervisor in the local Codex config")
    parser.add_argument("--register-claude", action="store_true",
                        help="Register user-scoped stdio MCP in Claude Code via the official CLI")
    parser.add_argument("--register-antigravity", action="store_true",
                        help="Merge the stdio MCP server into an existing Antigravity settings file")
    parser.add_argument("--antigravity-settings", metavar="PATH",
                        help="Antigravity CLI settings JSON to inspect/merge; never guessed")
    parser.add_argument("--setup-desktop", action="store_true",
                        help="Print the verified WSL identity and Windows desktop launch bridge")
    parser.add_argument("--timeout-ms", type=int, default=None,
                        help="Server-scoped timeout in milliseconds (must exceed the whole-stage budget)")
    opts = parser.parse_args(argv)
    if opts.register_claude and native_windows():
        raise RuntimeError(
            "Native Windows Claude registration is unsupported. Run this "
            "installer inside WSL/Ubuntu and register the WSL supervisor from a "
            "Claude Code session in the same WSL distribution. No links, "
            "settings, backups or MCP entries were created.")
    # Reject a host bound that cannot outlast the configured stage budget before
    # any registration snippet is printed.
    server_timeout_bound(requested_ms=opts.timeout_ms)
    if sys.platform != "linux":
        print("Warning: designed for WSL/Linux, current platform is", sys.platform, file=sys.stderr)
    targets = [Path.home() / ".agents/skills/abdullah-orchestrator"]
    if not opts.no_claude:
        targets.append(Path.home() / ".claude/skills/abdullah-orchestrator")
    for link in targets:
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            if link.resolve() != SKILL:
                raise RuntimeError(f"Will not replace existing skill symlink: {link}")
            print("Already linked:", link)
            continue
        if link.exists():
            if link.resolve() != SKILL:
                raise RuntimeError(f"Will not overwrite existing skill: {link}")
            print("Already installed:", link)
            continue
        link.symlink_to(SKILL, target_is_directory=True)
        print("Installed:", link, "->", SKILL)
    cfg = Path(effective_config_path()).expanduser()
    if not cfg.exists():
        cfg.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SKILL / "scripts/config.example.json", cfg)
        os.chmod(cfg, 0o600)
        print("Created editable model config:", redact_diagnostic(cfg))
    else:
        print("Preserved existing model config:",
              redact_diagnostic(cfg))
    if opts.register_codex:
        result = register_codex(timeout_ms=opts.timeout_ms)
        if result["ok"]:
            print(("Registered" if result["changed"] else "Already registered")
                  + " Codex MCP server:", MCP_SERVER_NAME)
            print("Codex host settings:", result["config_path"])
            if result.get("backup"):
                print("Codex settings backup:", result["backup"])
        else:
            print("Codex registration was not completed:",
                  redact_diagnostic(result.get("reason")), file=sys.stderr)
            print("Manual command:", result["manual_command"], file=sys.stderr)
            print("Manual host table (", result["manual_setup"]["path"], "):",
                  file=sys.stderr)
            print(result["manual_setup"]["section"], file=sys.stderr)
            if result.get("observed"):
                print("Observed entry:", redact_diagnostic(result["observed"]),
                      file=sys.stderr)
            print("Codex timeout:", result["timeout_remediation"], file=sys.stderr)
            print("Codex environment:", result["required_env"], file=sys.stderr)
            raise RuntimeError(
                "Codex MCP registration did not complete: "
                + str(result.get("reason") or result.get("state")))
        print("Codex timeout:", result["timeout_remediation"])
        print("Codex environment:", result["required_env"])
    if opts.register_claude:
        result = register_claude(timeout_ms=opts.timeout_ms)
        print(("Registered" if result["changed"] else "Already registered") +
              " Claude MCP server:", MCP_SERVER_NAME)
        print("Claude user MCP store:", result["store_path"])
        print("Claude host settings:", result["settings_path"])
        if result.get("backup_store"):
            print("Claude MCP store backup:", result["backup_store"])
        if result.get("backup_settings"):
            print("Claude settings backup:", result["backup_settings"])
        health = result.get("health") or {}
        state = health.get("state") or "unknown"
        print("Claude connection health:", claude_health_summary(health))
        if state != "connected":
            print("Claude configuration was written and verified, but this is "
                  "not a confirmed host connection. A failed or unknown status "
                  "with the same endpoint is a connection problem, not a missing "
                  "registration.")
        print("Manual command (fallback only):", result["snippets"]["manual_command"])
        print("Interactive host environment:", result["snippets"]["shell"])
        print("Foreground host settings snippet (destination "
              + result["snippets"]["settings"]["destination"] + "):")
        print(json.dumps(result["snippets"]["settings"]["content"], indent=2))
        print("User MCP server snippet (destination "
              + result["snippets"]["mcp_server"]["destination"] + "):")
        print(json.dumps(result["snippets"]["mcp_server"]["content"], indent=2))
        print("Manual step that installs the timeout and environment:")
        print("  " + result["snippets"]["timeout_command"])
        for item in result["snippets"]["merge_steps"]:
            print("Merge:", item)
        for item in result["snippets"]["verify"]:
            print("Verify:", item)
    if opts.setup_desktop:
        print("Windows Antigravity desktop -> WSL supervisor setup:")
        print(json.dumps(desktop_setup(), indent=2, ensure_ascii=False))
    if opts.register_antigravity:
        selection = antigravity_settings_selection(opts.antigravity_settings)
        if not selection["ok"]:
            snippets = antigravity_manual_snippets(timeout_ms=opts.timeout_ms)
            print("Antigravity registration was not completed:",
                  selection["reason"], file=sys.stderr)
            print("Selection guidance:", selection["guidance"], file=sys.stderr)
            print("Candidates:", json.dumps(selection.get("candidates", [])),
                  file=sys.stderr)
            print(json.dumps(snippets, indent=2, ensure_ascii=False),
                  file=sys.stderr)
            raise RuntimeError(selection["reason"] + " " + selection["guidance"])
        merged = register_antigravity(selection["path"], timeout_ms=opts.timeout_ms)
        print(("Registered" if merged["changed"] else "Already registered") +
              " Antigravity MCP server:", MCP_SERVER_NAME)
        print("Settings:", merged["path"])
        print("Server entry:", json.dumps(merged["entry"], sort_keys=True))
        if merged.get("backup"):
            print("Backup:", merged["backup"])
        print("Verify that the installed `agy` version reads this file and "
              "advertises the expected stdio MCP schema; that live check is "
              "not performed by this installer.")
    print("MCP registration command:")
    print("  codex mcp add", MCP_SERVER_NAME, "--", sys.executable,
          SKILL / "scripts/orchestrator.py", "mcp")
    print("Claude manual registration command:")
    print("  " + " ".join(shlex.quote(item) for item in manual_claude_command()))
    print("Next: check Go model and CLI with python3", SKILL / "scripts/orchestrator.py",
          "doctor --project /absolute/path/to/development/repo")
    launcher = write_watchdog_launcher(config_path=cfg)
    print("Watchdog launcher (regenerated on every install):", launcher)
    distro = os.environ.get("WSL_DISTRO_NAME")
    if distro:
        windows_script = ("\\\\wsl.localhost\\" + distro
                          + str(SKILL).replace("/", "\\")
                          + "\\scripts\\windows\\install-watchdog.ps1")
    else:
        windows_script = str(SKILL / "scripts/windows/install-watchdog.ps1")
    command = ('powershell.exe -ExecutionPolicy Bypass -File "'
               + windows_script + '"')
    if distro:
        command += ' -Distro "' + distro + '"'
    command += ' -LauncherPath "' + str(launcher) + '"'
    print("Watchdog install command (run in Windows PowerShell; not run by this installer):")
    print("  " + command)
    print("Re-run this installer after a CLI moves (for example an nvm or Node "
          "change) or after switching the checkout, so the launcher PATH is regenerated.")
    print("Open Codex with Luna medium, invoke $abdullah-orchestrator, and give it a goal.")


if __name__ == "__main__":
    try:
        install()
    except (RuntimeError, OSError, ValueError) as error:
        sys.exit(str(error))
