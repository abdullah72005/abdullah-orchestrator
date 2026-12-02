# Archived tests

These modules are historical release-era, audit-probe and version-specific
tests. They are preserved for provenance and can be run explicitly, but they
are **not** part of the default deterministic suite because they duplicate
current contract coverage and dominate runtime through repeated guarded
subprocesses and fixed waits.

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

When a historical behavior is still load-bearing, keep one focused regression in
`scripts/tests/` rather than restoring the whole module. Current v1.3 contract
coverage lives in `test_v13_ws1_authority.py` through
`test_v13_ws5_mcp_release.py`.
