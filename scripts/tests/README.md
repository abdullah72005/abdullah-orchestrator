# Default test suite

`scripts/tests/` is the deterministic default suite. CI runs it on every push
and pull request with:

```bash
python3 -m unittest discover -s scripts/tests -v
```

The suite is hermetic: no live model, provider CLI or user state is touched.
Fixtures build temporary repositories and fake CLIs, so it can run on any
Linux/WSL host. For the focused files here, run them directly with:

```bash
PYTHONPATH=scripts:scripts/tests python3 -m unittest \
  test_v31_claude_setup test_v31_antigravity_setup \
  test_v31_antigravity_hosts test_parallel_test_runner \
  test_release_version test_v13_ws1_authority \
  test_v13_ws2_custody test_v13_ws5_mcp_release
```

The opt-in parallel runner understands the same default:

```bash
python3 scripts/run_tests_parallel.py --workers 2
```

## Archived suites

`scripts/tests_archive/` holds historical release-era, audit-probe and
version-specific tests kept for provenance. They are **not** discovered by the
default suite because they duplicate current contract coverage and dominate
runtime through repeated guarded subprocesses and fixed waits. Run them
explicitly when investigating history:

```bash
PYTHONPATH=scripts:scripts/tests:scripts/tests_archive \
  python3 -m unittest discover -s scripts/tests_archive -v
```

When an archived behavior is still load-bearing, keep one focused regression in
`scripts/tests/` rather than restoring the whole module. Current v1.3 contract
coverage lives in `test_v13_ws1_authority.py` through
`test_v13_ws5_mcp_release.py`.
