# Security model

The controlling-chat surface and its consent boundary are described in
[controlling-chat.md](controlling-chat.md).

This document states what the workflow enforces, what it only *discourages*,
and where the trust boundary actually sits. It is deliberately conservative:
if a control is not enforced by the supervisor or the underlying CLI, it is
described as a limitation.

## Trust boundaries

| Boundary | Controlled by | Strength |
|---|---|---|
| User ↔ coordinator | Chat | User intent; coordinator cannot approve its own plan or fallback |
| Coordinator ↔ supervisor | stdio MCP | Small typed surface; thirteen tools |
| Supervisor ↔ workers | Guarded process session + environment markers | Strong for same-user process trees; not an OS sandbox |
| Workers ↔ project files | Generated OpenCode/Claude permissions | Application-level allow/deny; CLI-enforced |
| Worker ↔ credentials | Scrubbed environment + `.env` denies | Defense in depth; not complete isolation |
| Operator actions | CLI + typed confirmation + config gate | Same-user honor system, explicitly not cryptographic |
| Verification ↔ evidence | Provenance binding | Strong against stale or unrelated checkouts |

## What the supervisor enforces

- **No self-approval.** Plan approval and fallback authorization are not MCP
  tools. The MCP server rejects `orchestrator_approve_plan` and
  `orchestrator_approve_fallback`. Approval requires an interactive operator
  terminal and the exact typed confirmation. This is a process boundary, not
  cryptographic proof: a same-user process that allocates a TTY and types the
  token can pass it.
- **Consultation cannot manufacture consent.** `orchestrator_consult` presents
  the proposal and records the user's reply as discussion, but a
  coordinator/model-supplied response, decision or actor carries zero authority.
  Accepting an unchanged plan requires the protected `approve-plan` operator
  path (TTY plus the exact `approve-plan:<run>:<digest>` challenge bound to the
  displayed proposal, checkout/lease identity, approval kind, plan revision and
  amendment epoch). A server-originated one-time request binds the reply to the
  proposal digest, plan revision and amendment epoch; a stale or replayed reply
  is refused. Host-mediated elicitation is not implemented for any supported
  client, so the terminal path is the supported consent route.
- **Imported handoffs request confirmation.** `authorize_handoff` persists the
  imported proposal and a versioned `handoff_authorization` record with
  `confirmed: false`. It does not set plan approval or advance the phase; the
  run stays at `awaiting_plan_approval` until the protected terminal approval
  runs. Amendments invalidate the old confirmation.
- **Retry budgets are durable by logical boundary.** Runs created by this
  version persist a versioned ledger. Each phase/batch/plan
  revision/amendment epoch (plus lane) records typed attempts before launch.
  Only a transient failure whose prior execution is proven stopped and whose
  source is intact may earn one automatic redispatch. Deterministic failures get
  none. Polling, resume, a new job ID or changed wording cannot reset the
  allowance; a material replan or an explicit operator-scoped reset starts a
  fresh boundary. An exhausted boundary blocks before dispatch and before an
  Architect acceptance call.
- **One writer per checkout.** A lease registry names one owning run per
  canonical checkout. Conflicting stages return the owner and resolution
  commands rather than racing.
- **No recursive supervisor dispatch.** Every dispatched worker is marked with
  `ABDULLAH_AGENT_CONTEXT` (and the Architect also with
  `ABDULLAH_PARENT_JOB`); `create_run` refuses a new run from such a context
  before reading config or writing state. Only the controlling host
  conversation creates runs.
- **No unguarded execution.** Model calls and verification run under a guard
  that is a session/process-group leader. If the lease pipe closes, the guard
  kills the tree.
- **No stale acceptance.** Verification evidence is bound to source, runtime
  inputs, environment, config, toolchain, argv, and plan revision. Drift
  invalidates it.
- **Decisions are bound to exact bytes.** Before an acceptance/integration
  Architect dispatch, the supervisor records source identity, plan hash/
  revision, and the SHA256 of each supervisor verification record. The binding
  is revalidated before any accepted batch, completion, cached decision or
  recovered decision. A new verification record cannot reuse an older approval;
  a stale approval is durably recorded and discarded, and fresh checks/decision
  are required.
- **Read-only stages cannot write source.** Planner, diagnosis, decision,
  integration, Explorer and Reviewer dispatches compare HEAD, index, tracked
  dirty files and untracked source between dispatch and completion (and again
  when consuming cached/recovered reports). A mutation blocks progression,
  preserves every artifact and reports changed paths/hashes without content or
  automatic rollback. A pre-existing dirty tree is allowed if unchanged. This
  is boundary observation, not OS write prevention: a same-user write restored
  to identical bytes before observation is not detected.
- **Dispatched workers cannot drive the supervisor over MCP.** The supervisor
  marks every worker environment; run-mutating and continuation-owner-acquiring
  MCP calls (`start`, `stage`, `attach`, `interrupt`, `amend`, `resume`,
  `reconcile`, consultation answers) are refused before admission through
  synchronous, asynchronous and batched dispatch. Read-only status/wait/recap
  calls remain available. Claude strong launches additionally use
  `--strict-mcp-config` so an inherited controlling Orchestrator registration
  is not loaded at all. This is an application boundary, not an OS sandbox.
- **Explicit host and shared billing preflight.** New runs require an explicit
  `codex`, `claude` or opt-in `antigravity` host; resume refuses a contradictory
  host. Antigravity is capability-gated against installed `agy --help`, never
  falls through to Claude, and a missing CLI/model/effort is a blocker. One
  deterministic preflight is shared by dispatch and `doctor`. It resolves the
  effective Claude config directory/settings sources and rejects observable
  subscription overrides (API keys, tokens, endpoints, fallback/model-picker
  routing, helpers, Bedrock/Vertex/Foundry/Mantle/AWS provider flags,
  `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST`, unreadable settings). A user, project
  or local `model`, `advisorModel` or `modelSettings` preference is reported as
  a warning because the explicit `--model`/`--effort` arguments outrank those
  scopes; the same keys still refuse in managed settings, which outrank the
  arguments. Unapproved non-Go worker routes are refused before an active job or
  model call is recorded. Rejections
  are durable `preflight_rejected` diagnostics with no phantom job. Server/MDM
  managed sources that cannot be observed remain explicitly unverified rather
  than certified.
- **Worker routes and grants are durable.** Per-role OpenCode providers are
  allowed only with explicit billing classification; legacy `go` consent applies
  only to the unchanged `opencode-go` route. Every route that preflight says
  needs a grant — including non-Go subscription/free/local — must carry a
  resolved material pin; an unpinned or stale schema-3 route is refused with
  new-run/explicit-migration guidance and is never auto-repinned. Consumption
  reserves exactly one attempt in an independently locked run ledger, so nested
  Explorer usage survives parent snapshots and concurrent reservations cannot
  exceed the bound. Ledger waiting is bounded by configuration and the stage
  deadline. Effective provider configuration is observed through the pinned V1
  source boundary or authoritative V2 normalized inspection; a V2 inspector
  failure, malformed output, plugin skip, unresolved endpoint expansion,
  account/remote/unknown material or unreadable influential input is
  `unprovable_routing`, never an implicit Go/default approval. Account-store
  selection follows the supported V1 database-path contract (relative names
  under the data root, channel-derived defaults, `:memory:`, read-only routing
  metadata projection); an unresolved, malformed or uninspectable store refuses
  rather than treating a missing file as proof. The prepared
  launch is generated only from the resolved executable's validated version;
  an actual-version mismatch, unsupported or failed version query, uninspected
  account store, or automatic plugin code refuses before any inference child,
  accounting or grant consumption. There is no dollar/token cap claim and no
  automatic fallback.
- **Source mutation and containment are separate gates.** A read-only stage's
  observed source edit blocks only when the whole execution is proven stopped;
  a live escaped child keeps exact `uncertain` ownership. A leader exit, error
  class or valid report is not containment proof. Write detection includes
  ignored executable/config content and nested symlink target content (chains,
  cycles and directory links); outside, dangling, unreadable or budget-exhausted
  projections are unprovable and block rather than certifying a clean tree.
  Boundary snapshots still cannot detect a write restored to identical bytes.
- **Restore validates before mutation.** `restore-run` parses and checks the
  whole backup (run/project identity, schema, inactive state), writes atomically
  under the lock, and preserves the pre-restore state and backup hash for audit.
- **No silent downgrade.** A missing model, variant, subscription, or supported
  CLI version fails visibly; the supervisor does not fall back to a free model
  or an API-billed route.
- **No model-owned sensitive actions.** `adopt`, `retire`,
  `checkout-recover`, `acknowledge-legacy-evidence`, `migrate-run`, `restore-run`,
  `cancel`, `approve-plan`, `approve-fallback`, `authorize-route`,
  `approve-worker-fallback`, and `--launch-missing` refuse to run when
  `ABDULLAH_JOB_ID`, `ABDULLAH_RUN_ID`, `ABDULLAH_CHECK_TOKEN`, or parent-job
  markers show a worker context. Sensitive CLI commands are also disabled by
  default via `authorization.sensitive_cli_enabled: false`; human-only approvals
  additionally require an interactive TTY and exact typed confirmation.

## Worker permissions

Generated profiles are role-specific.

**Read-only roles (Explorer, Reviewer)**

- allow: read, glob, grep
- deny: edit, shell/bash, subagent/task, external directories, web fetch/search,
  questions (V2)
- deny reads of `.env` and `.env.*`; `.env.example` remains readable

**Implementer**

- broad local trust: file edits, shell, Docker, and test commands
- denies: `git push`, `git clean`, `git reset --hard`, `git filter-branch`,
  `git gc --prune`, `docker compose down -v`, `docker ... push`, external
  directories, web access, subagents, `.env` reads
- V2 uses ordered rules and the supervisor validates the CLI's *effective*
  permission set. Any later `allow`/`ask` that reopens a mandatory deny —
  including through glob overlap — makes `doctor` fail.

Both dialects generate explicit wildcard denies for `read`, `glob` and `grep`
on `*.env`/`*.env.*`, with `*.env.example` kept readable. V1 uses the same
pattern-map permission contract; the supervisor validates the generated
contract and refuses to dispatch a role whose dialect cannot enforce the
read/search boundary. It refuses to generate a profile for an unrecognized
version rather than guessing.

**Claude host.** Architect and Implementer runs use
`--permission-mode bypassPermissions`; read-only roles use `plan`. Dispatched
Claude launches also pass `--strict-mcp-config` with a supervisor-generated
minimal MCP configuration, so inherited user, project and plugin servers
(including the controlling Orchestrator) are not loaded. The Architect keeps
only the registered LeanCTX evidence server, with read-only roots confined to
the run directory. Preflight refuses a bypass route when an inspectable local
settings file explicitly disables bypass mode; managed/account policy that
cannot be read statically is reported as unverified, and a runtime refusal is
surfaced instead of retried in another mode. This is a Claude CLI capability and
application boundary, not an OS sandbox; use a dedicated account for valuable
repositories. [Claude permissions](https://code.claude.com/docs/en/permissions)

## Environment scrubbing

Worker and verification environments remove variables whose names end in
`API_KEY`, `_TOKEN`, `_SECRET`, `_PASSWORD`, `_PASSWD`, `PRIVATE_KEY`,
`CLIENT_SECRET`, `SECRET_ACCESS_KEY`, `SESSION_TOKEN`, `_ACCESS_KEY_ID`,
`_DATABASE_URL`, or `_REDIS_URL`, plus known exact names (`DATABASE_URL`,
`REDIS_URL`, `MONGO_URL`, `MONGODB_URI`, `DOCKER_AUTH_CONFIG`, `SSH_AUTH_SOCK`,
`PYPI_TOKEN`). Credential-bearing URL components are removed from diagnostic,
audit, routing and context projections: URL userinfo and query fields such as
`token`, `sig`, `signature`, `key`, `api_key`, `access_token`, `password` and
`secret` are stripped. Proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`,
`ALL_PROXY`, `NO_PROXY` and lowercase variants) are scrubbed the same way while
their non-secret route identity is preserved.

If `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` is set while subscription billing is
configured, the supervisor fails closed rather than risk silent API billing.
`doctor` reports the same risk.

## Command policy

Verification runs argv arrays with no shell. Ordinary development commands are
admitted by default: package managers, test runners, repository scripts, shell
wrappers and local development tools. The argument-aware recipe classifier is
still recorded as a diagnostic, but it is no longer the permission gate.
Malformed argv is refused with an actionable reason.

The following unconditional hard-deny categories have **no** acknowledgement or
exception override:

- supervisor push, deployment and publication/release;
- network/external-write CLIs;
- broad destructive filesystem/device actions;
- production/operations tools;
- operating-system package managers and `sudo`;
- Compose `run`/`exec` overrides that change the mount, user, entrypoint,
  environment, network or name, because the existing container evidence cannot
  bind them.

Project package managers remain ordinary development; OS package management does
not. `docker compose run --rm` is adapted to a foreground launch so its exact
one-off container can be attested and then removed by its supervisor attempt
label. A detach request in Compose's own options is refused before probing; an
inner command's `-d` is preserved. Automatic OpenCode rebinding requires a live
effective-profile probe of the exact changed binary, not generated rules alone.

Admission and spawn both resolve the executable through the scrubbed check
`PATH` and verify its SHA-256 identity; a replacement between preflight and
execution fails closed. Preflight, evidence and reuse all call the same policy.
Dotenv-derived values are redacted on a best-effort basis from exported
review/status logs and argv while raw logs and digests stay in the restricted
supervisor evidence. Collection covers dotenv-named files (including
dot-directories) up to explicit file/value/byte limits. If any limit is reached
or a file cannot be read, the export fails closed: check logs, argv and the
authoritative verification record are omitted from the readable projection and
an explicit limitation is recorded. Known non-goals: values shorter than
`DOTENV_VALUE_MIN_CHARS`, values not stored in a dotenv-named file, and values
removed from dotenv files before the projection is built. Arbitrary code inside
an allowed test runner is outside the isolation boundary: the policy prevents
accidental deployment/installation commands, not malicious test code.

**This is not filesystem, network or credential isolation.** It does not prevent
an allowed command from touching files, the network, or credentials.

## Secret handling in the repository

- `.env`, `.env.*`, runtime configs, run state, logs, and bytecode are
  gitignored.
- `scripts/config.example.json` contains model identifiers and limits, no
  credentials.
- Test fixtures come from a real isolated pilot run. They contain paths under
  the original operator's home directory but no secrets; they are immutable
  evidence with recorded SHA-256 values.
- The test suite never launches a real `codex`, `claude`, or `opencode`
  process; a guard raises if a test tries.

## Known limitations

1. **Same-user trust.** A shell-capable process with the same OS account can
   edit the config, import the module, or invoke the CLI. Stronger isolation
   requires a dedicated user or container.
2. **Application permissions.** OpenCode/Claude permission rules are enforced
   by those CLIs, not the kernel. A malicious project can still abuse an
   allowed command.
3. **Containment detection is same-user and `/proc`-based.** A process that
   clears its environment, changes user, or hides in another namespace may
   escape the survivor scan. Container-internal survivors are not visible on
   the host unless the token is passed and the namespace is shared.
4. **`runtime_inputs.complete` is bounded.** It means discovered/declared inputs
   were hashed without truncation and required inputs were found. It is not a
   proof of the complete runtime dependency graph.
5. **No exactly-once side effects.** Recovery restores state and preserves work;
   it cannot undo an external action already taken.
6. **Daemonized descendants.** A child that calls `setsid` after its parent exits
   may be undetectable without cgroups; treat it as a limitation and reconcile
   by hand.
7. **`doctor` is preflight.** It does not authenticate, prove entitlement, or
   execute a model. Provider availability/auth observability are redacted and
   may be unavailable; `execution_verified` remains false.
8. **Billing enforcement is application-level.** Route grants bound supervisor
   dispatch attempts. They do not bound token cost, provider-internal retries,
   auxiliary provider calls, custom plugins/gateways, or tariff changes. A
   provider named `ollama` may serve a remote/cloud model; local classification
   requires an explicitly reviewed endpoint attestation. Do not claim a hard
   dollar cap or universal provider-side fallback prevention.
9. **Boundary snapshots are not continuous immutability.** A same-user process
   can write and restore identical bytes between observations. Read-only source
   checks certify observed dispatch/completion state, not an OS sandbox.

## Recommended deployment

For anything valuable:

- run under a dedicated WSL/Linux user without production credentials;
- keep the repository and run state inside that user's home;
- use a container or VM for untrusted projects;
- leave `allow_push`, `allow_deploy`, and `allow_production` false;
- review the plan's checks before approval;
- keep the MCP timeout above the largest configured stage cap.

## Reporting a vulnerability

Do **not** open a public issue for a suspected vulnerability. Follow
[`SECURITY.md`](../SECURITY.md).
