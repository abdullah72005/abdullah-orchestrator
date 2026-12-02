# Archived tests

These modules are historical release-era, audit-probe and version-specific
tests. They are preserved for provenance and can be run explicitly, but they
are **not** part of the default deterministic suite because they duplicate
current contract coverage or predicate on superseded command surfaces.

The default suite is `scripts/tests/`. Run it with:

```bash
python3 -m unittest discover -s scripts/tests -v
```

Run the archive on demand:

```bash
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive \
  python3 -m unittest discover -s scripts/tests_archive -v
```

Archived modules may import helpers from `scripts/tests` or other archived
modules; the paths above keep both importable.

## Required exceptions

Three behaviors in this directory have no complete replacement in the default
suite and are therefore run by the required CI job `restored`:

- `test_v121_combined_lifecycle.CombinedLifecycleTests` — end-to-end lifecycle
  across the five v1.2.1 corrections.
- `test_v124_controlling_chat.ControllingChatLifecycleTests` — correction,
  fresh review, acceptance and scripted reattachment.
- `test_interactive_recovery.InteractiveWorkflowTests` quiet cases — the quiet
  Implementer completes one attempt and is not redispatched.

The full coverage map is in [`scripts/tests/README.md`](../tests/README.md).
Do not treat the manual archive job as a substitute for those required cases.

When a historical behavior is still load-bearing, keep one focused regression in
`scripts/tests/` rather than restoring the whole module. Current v1.3 contract
coverage lives in `test_v13_ws1_authority.py` through
`test_v13_ws5_mcp_release.py`.
