# Versioning and compatibility

Abdullah Orchestrator has **five independent version identifiers**. Confusing
them is the most likely way to break an installation, so this page states exactly
what each one controls.

| Identifier | Current value | Where it lives | What breaks if you change it |
|---|---|---|---|
| **Public product version** | `1.4.0` | `PRODUCT_VERSION`, `orchestrator.py version`, and `orchestrator_status` | Nothing at runtime. It identifies the product revision. |
| **Supervisor protocol version** | `3.1.0` | `SUPERVISOR_VERSION`; pinned in `runtime.supervisor_version` | A pin mismatch refuses to run; saved runs record it and report `supervisor_changed`. |
| **State schema version** | `3` | `state.json` → `schema_version` | Older state needs an explicit, backup-first `migrate-run`; newer state is refused. |
| **Config schema version** | `3` | `config.json` → `schema_version` | A newer config schema is refused rather than silently reinterpreted. |
| **Worker report contract** | `2` | report JSON `contract_version` | Legacy or wrong-contract reports cannot masquerade as fresh evidence. |

Two additional internal formats are versioned for evidence only:
`SOURCE_PROVENANCE_VERSION = 4` and `VERIFICATION_EVIDENCE_VERSION = 2`.

Check them on any installation:

```bash
python3 scripts/orchestrator.py version
```

```json
{
  "product": "abdullah-orchestrator",
  "product_version": "1.4.0",
  "supervisor_version": "3.1.0",
  "state_schema_version": 3,
  "config_schema_version": 3,
  "report_contract_version": 2
}
```

For a connected MCP server, read `product_version` from that server's
`orchestrator_status` response.

## Why the public version starts at 1.0.0

Earlier tags (`v3.0.0`, `v3.1.0-audit-candidate.1`) were **internal engineering
milestones** used while the protocol and the safety model were still being
audited. The first release intended for public use is therefore `v1.0.0`.

That reset applies to the *product*, not to the machinery:

- The internal supervisor remains `3.1.0`, because existing configuration pins
  that value and saved runs record it.
- State/config schema stay `3`, so no migration is triggered by the release.
- The worker report contract stays `2`, so live workers and fixtures remain
  compatible.
- Verification evidence format stays `2`, so prior evidence keeps its meaning.

No production code compares Git tags. There is no update check, no "latest
release" lookup and no version ordering between the public and internal numbers.
A `v1.0.0` checkout therefore cannot be treated as "older than v3.0.0" by the
supervisor. The only version comparison that exists is the strict equality pin
between `runtime.supervisor_version` and `SUPERVISOR_VERSION`, plus state/config
schema ordering.

## Historical tags are immutable

| Tag | Meaning | Status |
|---|---|---|
| `v3.0.0` | First complete internal workflow, validated by a real pilot | Preserved; never moved |
| `v3.1.0-audit-candidate.1` | Internal v3.1 audit candidate | Preserved; never moved |
| `final-audit-baseline`, `final-hardening-checkpoint` | Internal checkpoints | Preserved; never moved |
| **`v1.0.0`** | **First public release** | Immutable release tag |
| **`v1.3`** | **QA remediation: consent, retry budgets, custody, verification proof, transport and reporting** | Release tag and GitHub Release published |
| `v1.3.1` | Migration route proof, controlling-turn continuity and long-running activity evidence | Public patch release |
| `v1.3.2` | Reviewer-reset recovery, pre-dispatch evidence admission and identity-bound progress | Public patch release; Desktop acceptance pending |
| `v1.3.4` | v1.3.3 worker concurrency plus Claude setup health, isolation and recovery fixes | Public release; Claude CLI fixtures cover setup/isolation, interactive Claude and Desktop Code trials skipped |
| `v1.4.0` | AFK readiness: typed recovery classes, quota/network waits, durable waits, report re-ask, correction budget 7 with one replan, brief copying, OpenCode V2 stdin, owner watchdog and bounded helper evidence | Public release; fixtures plus one Architect transport probe only, live soak/watchdog/limit gates separate |
| `v1.3.5` | Ordinary-development command admission, Implementer `.env`/Docker workflows, grouped preflight, verification-only batches and compatible OpenCode upgrades | Public release; focused fixtures and fake Docker only, live host gates separate |
| `v1.2.4` | Controlling-chat turn continuity and one current status projection | Previous release tag and GitHub Release published |
| `v1.2.5` | Attempt-bound refusal recovery, continuation and saved route/fallback recovery | Published on `main`; not tagged |
| `v1.2.3` | Bounded Reviewer handoffs and quiet-Implementer observation | Previous release tag and GitHub Release published |
| **`v1.2.2`** | **Antigravity, autonomous progression and bounded test fan-out** | Previous release tag and GitHub Release |
| `v1.2.1` | Verified parallel orchestration | Historical; published on `main` without a tag |
| `v1.2.0` | Workflow and review-evidence release candidate | Historical local candidate; never moved |

The `v1.3` tag and GitHub Release identify that release; at that tag
`PRODUCT_VERSION` was `1.3.0`. Tags are never force-moved or deleted. If a release
must be corrected, publish a new patch tag rather than rewriting an existing one.

## Migrating to 1.4.0

Version `1.4.0` keeps supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. Existing `1.3.5`
runs stay readable. Recovery now distinguishes quota, network, `worker_lost`,
report-ingestion and deterministic failures; quota waits honour parsed reset
times up to `limits.max_quota_wait_hours`, network failures back off, and the
streak-scoped budget resets on success. Durable waits survive suspend and
reboot. The correction budget is 7 with one automatic diagnose → replan before
a second exhaustion. Referenced brief files are copied into the run. OpenCode
V2 prompts travel on stdin, so only `max_context_chars` bounds them. Helper
reports over the handoff bound are kept as labelled truncated evidence, and
`reject_shell_wrappers` is removed from the shipped config; a config that still
contains it loads and ignores it. A Windows watchdog task can restart dead
owners after sleep, reboot or `wsl --shutdown`.

Only fixtures and the Architect's one 2026-12-06 OpenCode V2 stdin transport
probe were used for this release. The live gates still open are the soak run on
`host: claude`, the watchdog after `wsl --shutdown`, and real provider limit
strings (quota reset text and exit codes). No live multi-hour run, real Docker
daemon or installed-copy Task Scheduler registration was exercised.

## Migrating to 1.3.5

Version `1.3.5` keeps supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. Existing `1.3.4`
runs stay readable. Planned project commands are admitted by default; malformed
argv and unconditional push/deploy/publish/network/destructive/production
categories still refuse. The Implementer may read and edit a scoped project
`.env` and manage local Docker/Compose services; helpers and the independent
Reviewer remain read-only, and OS package managers/`sudo` stay denied. A
compatible in-place OpenCode upgrade at the same
executable location is accepted when the validated profile and exact
provider/model/effort/billing/account bindings still match. Material route or
account changes still require a reviewed refresh or migration. Batch reports now
carry `verification_only`; when true, the supervisor attests the existing
candidate and proceeds to verification without a zero-edit Implementer call.
Only focused fixtures and fake Docker were used for this release. The live gates
were not run: the Ikhtarli saved-run rebind (`20261205T203356-775e4a5a`), a real
Docker daemon, and the installed copy and client settings.

## Migrating to 1.3.4

Version `1.3.4` keeps supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. Existing `1.3.2`
runs stay readable without a configuration rewrite or state migration. The
release includes the v1.3.3 worker-concurrency changes and the Claude setup,
health, executable-discovery, strict-MCP and worker-boundary fixes. Claude Code
CLI in WSL has repository fixture coverage; interactive Claude CLI and Desktop
Code trials were skipped, so those remain unverified.

## Migrating to 1.3.2

Version `1.3.2` keeps supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. Existing `1.3.1` runs
stay readable without a configuration rewrite or state migration. The release
tightens recovery wording and pre-dispatch evidence admission, and adds an
ordered `progress` projection. A saved verification produced before a Reviewer
refresh is treated as ineligible and rewinds to fresh checks; no historical
artifact is deleted. Windows Codex Desktop acceptance remains pending.

## Migrating to 1.3.1

Version `1.3.1` keeps supervisor protocol `3.1.0`, state/config schema `3`,
worker report contract `2` and verification evidence `2`. Existing `1.3.0` runs
stay readable without a configuration rewrite or state migration. The patch adds
stricter migration proof for local routes, controlling-turn continuity guidance and advisory
worker-stream activity evidence; it does not change route selection, billing
authority or configured caps. Roll back by checking out the prior release plus
the prior config; do not delete a run's journal or previous generation.

## Migrating to 1.3.0

1. Keep the existing `config.json` and state directory. Config schema stays `3`;
   no config rewrite is required for existing keys.
2. Existing saved runs stay readable at schema `3`. A run created before the
   retry ledger gets one fresh durable boundary the first time this version
   dispatches; its historical attempts remain in `completed_jobs` and the
   journal.
3. Verification evidence created before source provenance `4` is **historical**.
   An ongoing acceptance that relies on it needs fresh verification under the
   new mode/index/submodule/exclude-aware signature. Historical records remain
   inspectable but are not silently promoted.
4. A route pin recorded under the previous material scheme may require the
   existing `switch-role --refresh-binding` review path or `migrate-run`; the
   supervisor refuses rather than silently repinning.
5. Rollback is a checkout of the prior release plus the prior config. State
   written by 1.3.0 keeps schema `3`; a rollback that refuses newer evidence
   should use the documented backup-first `migrate-run` path. Do not delete a
   run's journal or previous generation to force a rollback.

## What a public release does *not* change

Upgrading from an internal v3.x checkout to `v1.0.0`:

- keeps `~/.config/abdullah-orchestrator/config.json` valid as-is;
- keeps existing `state.json` runs at schema 3;
- keeps the same CLI and MCP tool names;
- keeps the same tested OpenCode ranges (`>=1.18 <2.0`, `>=2.2 <3.0`);
- does not rename, delete or rewrite run directories.

What you should update is your **checkout**: prune and check out the release tag,
then rerun `doctor`. See [Installation](installation.md#7-upgrade).

## Compatibility status values

`python3 scripts/orchestrator.py compatibility <RUN>` is read-only and returns:

| Status | Meaning | Safe action |
|---|---|---|
| `current` | Supervisor, config and state versions all match | Continue. |
| `legacy` | Older schema or supervisor, migration possible | Plan a backup-first `migrate-run`. |
| `migration_required` | Schema must be migrated before staging | `migrate-run`, then inspect the backup path. |
| `supervisor_changed` | State was written by a different supervisor version | Finish the run with its original checkout, or accept the documented risk; do not mix versions silently. |
| `config_changed` | Config was edited after the run started | Restore the pinned config or start a new run. |
| `unsupported_newer` | State is newer than this supervisor | Upgrade the code; do not downgrade the state. |

## Version policy going forward

- **Patch (`1.0.x`)** — documentation, tests and non-behavioral fixes. No schema
  or contract change.
- **Minor (`1.x.0`)** — additive features; may add optional config fields. Any
  state/config migration ships with `migrate-run` and a rollback path.
- **Major (`2.0.0`)** — breaking changes to CLI/MCP surface, schemas or contracts.

The supervisor protocol version may advance independently of the public version.
When it does, the release notes state the new pin and any migration step; the
public tag alone is never the source of truth for compatibility.
