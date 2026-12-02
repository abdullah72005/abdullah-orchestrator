"""Regressions for saved fallback authority independent of lifecycle status.

Finding 7 (B02-R01): ``_pending_fallback_route`` and its preflight callers
gated fallback selection on the transient lifecycle status
(``needs_fallback_approval`` / ``rate_limited``).  The approved contract is
durable instead: a recorded one-shot approval selects its exact saved fallback
slot by route material and role/fallback generation, at any paused boundary.
A leftover approval for a role the run does not use and has no saved route for
stays historical evidence and never creates a new blocking role.

No model call occurs here; every assertion is about the read-only projection.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def _route(*, billing="go", effort="high", model="fallback/model"):
    return {"provider": "opencode", "worker_provider": "opencode-go",
            "model": model, "effort": effort, "billing": billing,
            "routing_fingerprint": "f" * 64}


def _approval(route, *, role="reviewer", fallback_generation=0):
    return {"role": role,
            "route_sha256": orc.route_authorization_sha(route),
            "role_generation": 0,
            "fallback_generation": fallback_generation,
            "approved_at": orc.now(), "limit": "one dispatch"}


def _state(*, status="paused", role="reviewer", fallback=None, approval=None,
           routes=None):
    route = _route()
    return {"status": status, "phase": "review",
            "model_routes": routes or {role: {**route,
                                              "fallback_route": fallback}},
            "worker_fallback_authorization": approval}


class SavedWorkerFallbackSelection(unittest.TestCase):
    """The saved approval, not a status string, owns the pending dispatch."""

    def test_a_paused_run_still_selects_its_exact_saved_fallback(self):
        fallback = _route()
        for status in ("paused", "blocked", "rate_limited"):
            with self.subTest(status=status):
                state = _state(status=status, fallback=fallback,
                               approval=_approval(fallback))
                selected, problem = orc._pending_fallback_route(
                    state, "reviewer", {}, Path("."))
                self.assertIsNone(problem)
                self.assertEqual(selected["model"], fallback["model"])
                self.assertEqual(selected["effort"], fallback["effort"])

    def test_an_earlier_fallback_binding_is_rejected_by_generation(self):
        fallback = _route()
        state = _state(fallback=fallback, approval=_approval(fallback))
        state["fallback_generations"] = {"reviewer": 1}
        selected, problem = orc._pending_fallback_route(
            state, "reviewer", {}, Path("."))
        self.assertIsNone(selected)
        self.assertIn("earlier fallback binding", problem)

    def test_a_recorded_host_approval_is_selected_at_the_same_paused_boundary(self):
        route = {"provider": "codex", "model": "gpt-5.1-codex-fallback",
                 "effort": "high", "billing": "subscription"}
        state = {"status": "paused", "phase": "review",
                 "host": "codex",
                 "host_fallback_route": {"model": route["model"],
                                         "effort": route["effort"]},
                 "fallback_authorization": {
                     "role": "reviewer",
                     "route_sha256": orc.route_authorization_sha(
                         {**route, "fallback": True}),
                     "role_generation": 0}}
        selected, problem = orc._pending_fallback_route(
            state, "reviewer", {}, Path("."))
        self.assertIsNone(problem)
        self.assertEqual(selected["provider"], "codex")
        self.assertEqual(selected["model"], route["model"])


class RecordedRequirementIsReevaluatedFromAuthority(unittest.TestCase):
    """A persisted fallback prerequisite advances once authority is recorded."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="b02-r01-"))

    def test_a_recorded_approval_satisfies_the_old_prerequisite(self):
        fallback = _route(billing="go")
        state = _state(fallback=fallback, approval=_approval(fallback))
        item = {"kind": "fallback_authorization", "role": "reviewer"}
        with patch.object(orc, "config", return_value={}):
            requirement = orc._current_preflight_requirement(
                state, item, self.folder)
        self.assertIsNone(requirement)

    def test_the_next_prerequisite_is_the_exact_fallback_grant(self):
        fallback = _route(billing="api")
        state = _state(fallback=fallback, approval=_approval(fallback))
        item = {"kind": "fallback_authorization", "role": "reviewer"}
        with patch.object(orc, "config", return_value={}):
            requirement = orc._current_preflight_requirement(
                state, item, self.folder)
        self.assertEqual(requirement["kind"], "route_grant")
        self.assertEqual(requirement["selected_route"], "fallback")
        self.assertIn("authorize-route", requirement["action"])
        self.assertIn("--fallback", requirement["action"])


class LeftoverApprovalDoesNotCreateANewRole(unittest.TestCase):
    """A historical approval for an unused role is not a fallback selection."""

    def test_an_unused_explorer_approval_adds_no_blocking_role(self):
        explorer_approval = _approval(_route(), role="explorer")
        state = {"status": "paused", "phase": "review",
                 "model_routes": {}, "route_authorizations": [],
                 "worker_fallback_authorization": explorer_approval}
        preflight = orc.permission_preflight(state, {}, Path("."),
                                             scope="all")
        fallback_items = [item for item in preflight["missing"]
                          if item.get("kind") == "fallback_authorization"]
        self.assertFalse(any(item.get("role") == "explorer"
                             for item in fallback_items), fallback_items)

    def test_a_reviewer_approval_without_a_saved_slot_still_blocks(self):
        # The archived contract keeps the unresolved-slot blocker: an approval
        # that names a run role must surface its missing authoritative slot.
        reviewer_approval = _approval(_route())
        state = {"status": "paused", "phase": "review",
                 "model_routes": {}, "route_authorizations": [],
                 "worker_fallback_authorization": reviewer_approval}
        preflight = orc.permission_preflight(state, {}, Path("."),
                                             scope="all")
        fallback_items = [item for item in preflight["missing"]
                          if item.get("kind") == "fallback_authorization"]
        self.assertTrue(any(item.get("role") == "reviewer"
                            for item in fallback_items), fallback_items)
        reviewer = next(item for item in fallback_items
                        if item.get("role") == "reviewer")
        self.assertIn("No complete fallback route is configured",
                      reviewer["reason"])


if __name__ == "__main__":
    unittest.main()
