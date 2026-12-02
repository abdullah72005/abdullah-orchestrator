"""v1.2.5 fallback binding generation and exact continuation authority.

A worker fallback refresh must retire fallback-only authority durably, even
when a later refresh restores byte-identical route material.  The public
continuation must name the exact approval command and advance once it is
recorded instead of repeating a stale action.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import patch

import test_live_stage_progress as progress

orc = progress.orc
_records = progress._records


class FallbackAuthorityTests(progress.ProgressFixture):
    """Disposable Review boundary with an approved worker fallback slot."""

    def _rewrite(self, **updates):
        path = self.folder / "state.json"
        state = json.loads(path.read_text())
        state.update(updates)
        path.write_text(json.dumps(state))
        return state

    def _bound_reviewer_route(self, *, billing="api", effort="high"):
        route = {"provider": "opencode", "worker_provider": "opencode-go",
                 "model": "opencode-go/deepseek-v4.1-flash",
                 "effort": effort, "billing": billing}
        route["routing_fingerprint"] = orc.routing_fingerprint(
            route, self.cfg, project=self.project, role="reviewer")
        return route

    def _refresh_catalogue(self):
        return {"state": "confirmed", "source": "test", "models": {
            "opencode-go/deepseek-v4.1-flash": {
                "id": "opencode-go/deepseek-v4.1-flash",
                "provider": "opencode-go",
                "variants": ["low", "high", "max"]}}}

    def _apply_fallback(self, route, *, apply=True):
        spec = orc._route_preview_spec("reviewer", route)
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()):
            preview = orc.preview_role_switch(
                self.run_id, "reviewer", spec, fallback=True)
        self.assertEqual(preview["selected_route"], "fallback")
        if not apply:
            return preview, None
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True):
            applied = orc.switch_role_run(
                self.run_id, "reviewer", spec,
                preview["expected_confirmation"], fallback=True)
        return preview, applied

    def _grant_entry(self, role, route, *, selected="primary", count=1,
                     fallback_generation=None):
        return {"id": f"grant-{role}-{selected}",
                "role": role,
                "route_sha256": orc.route_authorization_sha(route),
                "max_dispatches": count, "used": 0,
                "attestation": "reviewed api endpoint",
                "actor": {"user": "tester"}, "at": orc.now(),
                "role_generation": 0,
                "selected_route": selected,
                "fallback_generation": (fallback_generation
                                        if selected == "fallback" else None)}

    def _approval(self, route, *, fallback_generation=0, sha=None):
        return {"role": "reviewer",
                "route_sha256": sha or orc.route_authorization_sha(route),
                "role_generation": 0,
                "fallback_generation": fallback_generation,
                "approved_at": orc.now(), "limit": "one dispatch"}

    def _fallback_boundary(self, *, primary, fallback, approval=None,
                           grants=None):
        explorer_route = orc.model_route(
            self.cfg, "codex", "explorer", project=self.project)
        self.state = self._rewrite(
            status="paused", phase="review",
            pause_reason="Route selection refreshed; resume the run to "
                         "revalidate the pending stage.",
            active_job=None, active_check=None,
            model_routes={"reviewer": {**primary, "fallback_route": fallback},
                          "explorer": explorer_route},
            route_authorizations=grants or [],
            worker_fallback_authorization=approval,
            permission_preflight=None)
        return explorer_route

    def _fallback_approval_action(self, role="reviewer"):
        return (f"operator: orchestrator.py approve-worker-fallback {self.run_id} "
                f"--role {role} "
                f"--confirm approve-worker-fallback:{self.run_id}")

    def _fallback_grant_action(self):
        return (f"operator: orchestrator.py authorize-route {self.run_id} "
                f"--role reviewer --fallback --confirm "
                f"authorize-route:{self.run_id}")

    def _host_approval(self, *, sha=None):
        return {"role": "reviewer", "route_sha256": sha or "2" * 64,
                "role_generation": 0, "approved_at": orc.now(),
                "limit": "one dispatch"}

    def _host_approval_for(self, route):
        return self._host_approval(sha=orc.route_authorization_sha(route))

    def _host_material(self, model, *, effort="high"):
        return {"provider": "codex", "model": model, "effort": effort,
                "billing": "subscription"}

    def _host_fallback_route(self):
        return {"model": "gpt-5.1-codex-fallback", "effort": "high"}

    def _host_approval_action(self, role="reviewer"):
        return (f"operator: orchestrator.py approve-fallback {self.run_id} "
                f"--role {role} "
                f"--confirm approve-fallback:{self.run_id}")

    def _record_host_approval(self):
        with patch.object(orc, "require_human_operator",
                          return_value={"actor": "tester", "method": "test"}):
            return orc.approve_fallback_run(
                self.run_id, "reviewer",
                confirmation=f"approve-fallback:{self.run_id}")

    def _assert_public_action(self, action):
        token = ("approve-worker-fallback" if "approve-worker-fallback" in action
                 else "approve-fallback" if "approve-fallback" in action
                 else "authorize-route" if "authorize-route" in action else None)
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], action)
        self.assertEqual(status["next"]["action"], action)
        self.assertEqual(status["stage_progress"]["next_action"], action)
        self.assertEqual(status["progression"]["next_action"], action)
        if token:
            self.assertIn("operator", status["status_line"]["detail"].lower())
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertEqual(recap["next_action"], action)
            if token:
                self.assertIn(token, recap["text"])
        self.assertEqual(orc.stage_run(self.run_id)["next_action"], action)
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def _record_approval(self):
        with patch.object(orc.sys.stdin, "isatty", return_value=True):
            return orc.approve_worker_fallback_run(
                self.run_id, "reviewer",
                confirmation=f"approve-worker-fallback:{self.run_id}")

    def _record_grant(self):
        with patch.object(orc.sys.stdin, "isatty", return_value=True):
            return orc.authorize_route_run(
                self.run_id, "reviewer",
                confirmation=f"authorize-route:{self.run_id}", fallback=True)

    def _assert_refresh_never_launched(self):
        records = _records(self.folder)
        self.assertFalse(any(
            row.get("activity") == "worker_launched" for row in records))
        self.assertEqual(
            len([row for row in records if row.get("event") == "role_switched"]),
            2)
        history = Path(self.env["FAKE_HISTORY"])
        self.assertFalse(history.exists(), history)

    def test_return_to_the_same_fallback_bytes_keeps_old_authority_retired(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback_a = self._bound_reviewer_route(effort="high")
        fallback_b = self._bound_reviewer_route(effort="max")
        old_approval = self._approval(fallback_a, fallback_generation=None)
        old_fallback_grant = self._grant_entry(
            "reviewer", fallback_a, selected="fallback")
        primary_grant = self._grant_entry("reviewer", primary)
        explorer = self._fallback_boundary(
            primary=primary, fallback=fallback_a, approval=old_approval,
            grants=[primary_grant, old_fallback_grant])
        explorer_grant = self._grant_entry("explorer", explorer)
        state = orc.load(self.run_id)[1]
        state["route_authorizations"].append(explorer_grant)
        orc.save(self.folder, state)
        primary_sha = orc.route_authorization_sha(primary)
        old_sha = orc.route_authorization_sha(fallback_a)

        # Material A -> B: the persisted fallback slot changes and fallback-only
        # authority gets a new durable generation.
        _, applied = self._apply_fallback(fallback_b)
        self.assertTrue(applied["applied"])
        self.assertEqual(
            applied["invalidated"].get("fallback_consent"), "reapproval_required")
        self.assertEqual(applied["invalidated"].get("fallback_grants"), 1)
        folder, state = orc.load(self.run_id)
        route = state["model_routes"]["reviewer"]
        self.assertEqual(route["fallback_route"]["effort"], "max")
        self.assertEqual(route["routing_fingerprint"],
                         primary["routing_fingerprint"])
        self.assertEqual(route["effort"], "low")
        self.assertEqual(orc._role_generation(state, "reviewer"), 0)
        self.assertEqual(orc._fallback_generation(state, "reviewer"), 1)
        # Historical records stay auditable and the unused grant is not consumed.
        self.assertEqual(state["worker_fallback_authorization"]["route_sha256"],
                         old_sha)
        self.assertEqual(state["route_authorizations"][1]["used"], 0)
        self.assertIsNone(state.get("worker_fallback_authorization", {}).get(
            "consumed_at"))
        self._assert_public_action(self._fallback_approval_action())

        # Material B -> A restores the original bytes but not the authority.
        preview, applied = self._apply_fallback(fallback_a)
        self.assertEqual(preview["proposed_routing_fingerprint"],
                         fallback_a["routing_fingerprint"])
        self.assertTrue(applied["applied"])
        folder, state = orc.load(self.run_id)
        current_fallback = state["model_routes"]["reviewer"]["fallback_route"]
        self.assertEqual(orc.route_authorization_sha(current_fallback), old_sha)
        self.assertEqual(orc._fallback_generation(state, "reviewer"), 2)
        configured, problem = orc._pending_fallback_route(
            state, "reviewer", self.cfg, self.project)
        self.assertIsNone(configured)
        self.assertIn("earlier fallback binding", problem)
        fallback_status = orc.route_authorization_status(
            state, "reviewer", current_fallback, run_dir=folder)
        self.assertFalse(fallback_status["authorized"])
        self.assertTrue(orc.route_authorization_status(
            state, "reviewer", primary, run_dir=folder)["authorized"])
        self.assertTrue(orc.route_authorization_status(
            state, "explorer", explorer, run_dir=folder)["authorized"])
        self.assertEqual(
            [entry["used"] for entry in state["route_authorizations"]],
            [0, 0, 0])
        # The pending fallback boundary is advertised instead of Resume/stage.
        self._assert_public_action(self._fallback_approval_action())
        self._assert_refresh_never_launched()

        # A stale approval can never fall through to primary dispatch.
        self.synthetic_start(attempt="fallback-attempt", stage="review",
                             role="reviewer")
        state = orc.load(self.run_id)[1]
        with patch.object(orc._STAGE_CONTEXT, "attempt", "fallback-attempt",
                          create=True), \
                self.assertRaisesRegex(RuntimeError, "earlier fallback binding"):
            orc.call_model(self.folder, state, self.cfg, "reviewer", "reviewer",
                           "Review the refreshed fallback", self.project,
                           host="codex", route=primary)
        self.assertFalse(Path(self.env["FAKE_HISTORY"]).exists())

    def test_approval_recorder_advances_the_continuation_to_the_fallback_grant(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback = self._bound_reviewer_route(effort="high")
        self._fallback_boundary(
            primary=primary, fallback=fallback,
            approval=self._approval(fallback, sha="0" * 64))
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        self._assert_public_action(self._fallback_approval_action())

        recorded = self._record_approval()
        authorization = recorded["worker_fallback_authorization"]
        self.assertEqual(authorization["fallback_generation"], 0)
        self.assertEqual(authorization["route_sha256"],
                         orc.route_authorization_sha(fallback))
        self.assertTrue(any(
            row.get("event") == "worker_fallback_approved"
            for row in _records(self.folder)))
        # The satisfied approval is replaced by the next recorded prerequisite.
        self._assert_public_action(self._fallback_grant_action())

        grant = self._record_grant()
        self.assertEqual(grant["grant"]["selected_route"], "fallback")
        self.assertEqual(grant["grant"]["fallback_generation"], 0)
        self.assertEqual(grant["grant"]["used"], 0)
        self._assert_public_action("orchestrator_resume")

        # One guarded Resume revalidates the Review boundary without launching.
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(orc.status_run(self.run_id)["next_action"],
                         "orchestrator_stage")
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def test_retired_fallback_grant_is_not_offered_again_after_a_refresh(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback_a = self._bound_reviewer_route(effort="high")
        fallback_b = self._bound_reviewer_route(effort="max")
        old_grant = self._grant_entry("reviewer", fallback_a, selected="fallback")
        self._fallback_boundary(
            primary=primary, fallback=fallback_a,
            approval=self._approval(fallback_a), grants=[old_grant])
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        # The approval is current, so the exact fallback grant is advertised.
        self._assert_public_action(self._fallback_grant_action())

        self._apply_fallback(fallback_b)
        folder, state = orc.load(self.run_id)
        self.assertEqual(orc._fallback_generation(state, "reviewer"), 1)
        self.assertEqual(state["route_authorizations"][0]["used"], 0)
        action = orc.status_run(self.run_id)["next_action"]
        self.assertIn("approve-worker-fallback", action)
        self.assertNotIn("authorize-route", action)
        self.assertEqual(
            orc.route_authorization_status(
                state, "reviewer",
                state["model_routes"]["reviewer"]["fallback_route"],
                run_dir=folder)["authorized"], False)

        # A fresh approval for the new binding is the only way forward; the
        # retired grant is not silently revived by that approval.
        self._record_approval()
        self._assert_public_action(self._fallback_grant_action())

    def test_go_fallback_advances_to_resume_without_a_paid_grant(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback = self._bound_reviewer_route(billing="go", effort="high")
        explorer = self._fallback_boundary(
            primary=primary, fallback=fallback,
            approval=self._approval(fallback))
        self.state = self._rewrite(
            permission_preflight={
                "version": 1, "ok": False, "missing": [{
                    "kind": "fallback_authorization", "role": "reviewer",
                    "action": "re-approve the exact configured fallback route",
                    "reason": "recorded before the approval"}]},
            pause_reason=("Resume not started: known authority/configuration is "
                          "still missing: fallback_authorization (reviewer)"))
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_resume")
        self.assertNotIn("approve-worker-fallback", status["next_action"])
        self.assertNotIn("authorize-route", status["next_action"])
        self.assertEqual(status["status_line"]["lifecycle"], "paused")
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertEqual(recap["next_action"], "orchestrator_resume")
            self.assertNotIn("approve-worker-fallback", recap["text"])
        self.assertEqual(orc.stage_run(self.run_id)["next_action"],
                         "orchestrator_resume")
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(orc.status_run(self.run_id)["next_action"],
                         "orchestrator_stage")
        self.assertTrue(explorer["routing_fingerprint"])
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def test_stale_or_mismatched_approval_blocks_without_offering_the_grant(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback = self._bound_reviewer_route(effort="high")
        valid_grant = self._grant_entry("reviewer", fallback, selected="fallback")
        self._fallback_boundary(
            primary=primary, fallback=fallback,
            approval=self._approval(fallback, sha="1" * 64),
            grants=[valid_grant])
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        action = orc.status_run(self.run_id)["next_action"]
        self.assertIn("approve-worker-fallback", action)
        self.assertNotIn("authorize-route", action)
        payload = orc.stage_payload(self.folder, orc.load(self.run_id)[1],
                                    "review", "reviewer", "Review the candidate",
                                    "A verdict", 1.0)
        self.assertEqual(payload["next_action"], action)
        self.assertIn("approve-worker-fallback", json.dumps(payload["launch"]))
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def test_stale_host_consent_wins_resume_and_dispatch(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback = self._bound_reviewer_route(effort="high")
        self._fallback_boundary(
            primary=primary, fallback=fallback,
            approval=self._approval(fallback))
        self._rewrite(host="codex",
                      host_fallback_route=self._host_fallback_route(),
                      fallback_authorization=self._host_approval())

        # Resume validates the host slot first and names its exact entry point.
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], self._host_approval_action())
        self.assertNotIn("approve-worker-fallback", status["next_action"])
        missing = orc.load(self.run_id)[1]["permission_preflight"]["missing"]
        self.assertTrue(any(item.get("kind") == "fallback_authorization"
                            and item.get("selected_route") == "host"
                            for item in missing), missing)

        # The existing host approval entry point records fresh consent and
        # advances without touching the still-selected worker approval.
        recorded = self._record_host_approval()
        self.assertEqual(recorded["status"], "running")
        folder, state = orc.load(self.run_id)
        selected, problem = orc._pending_fallback_route(
            state, "reviewer", self.cfg, self.project)
        self.assertIsNone(problem)
        self.assertEqual(selected["model"], "gpt-5.1-codex-fallback")
        self.assertIsInstance(state.get("worker_fallback_authorization"), dict)
        # Status and the stage preview resolve the same selected host route.
        status = orc.status_run(self.run_id)
        self.assertEqual(status["route"]["provider"], "codex")
        self.assertEqual(status["route"]["model"], "gpt-5.1-codex-fallback")
        self.assertEqual(status["route"]["route_source"], "approved_fallback")
        self.assertEqual(status["next"]["provider"], "codex")
        self.assertEqual(status["next"]["model"], "gpt-5.1-codex-fallback")
        self.assertEqual(status["next"]["route_source"], "approved_fallback")

        # Dispatch keeps the same host slot and spends only its one-shot consent.
        captured = []

        def fake_preflight(role, route, cfg=None, project=None, state=None,
                           **kwargs):
            captured.append(copy.deepcopy(route))
            return {"ok": True, "authorization": {}, "reasons": [],
                    "role": role, "provider": route.get("provider"),
                    "classification": "subscription",
                    "route_sha256": orc.route_authorization_sha(route)}

        # This fixture tests grant/route selection.  Read-only path confinement
        # is a separate required boundary (test_b02_r01_projection_boundary and
        # the default-suite projection tests); a Codex reviewer is deliberately
        # admitted here so the grant assertion can reach the mocked spawn.
        with patch.object(orc, "read_only_adapter_boundary_blocker",
                          return_value=None), \
                patch.object(orc, "route_preflight", side_effect=fake_preflight), \
                patch.object(orc, "_spawn_guarded",
                             side_effect=RuntimeError("stop before launch")):
            with self.assertRaisesRegex(RuntimeError, "stop before launch"):
                orc.call_model(self.folder, state, self.cfg, "reviewer",
                               "reviewer", "Review the candidate", self.project,
                               host="codex", route=primary)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["provider"], "codex")
        self.assertEqual(captured[0]["model"], "gpt-5.1-codex-fallback")
        final = orc.load(self.run_id)[1]
        self.assertIsNone(final.get("fallback_authorization"))
        self.assertIsInstance(final.get("worker_fallback_authorization"), dict)
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def test_host_consent_prerequisite_is_shown_instead_of_the_command(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback = self._bound_reviewer_route(effort="high")
        self._fallback_boundary(
            primary=primary, fallback=fallback,
            approval=self._approval(fallback))
        state = self._rewrite(
            status="paused", active_job={"id": "still-running"},
            host="codex", host_fallback_route=self._host_fallback_route(),
            fallback_authorization=self._host_approval())
        item = orc._current_preflight_requirement(
            state, {"kind": "fallback_authorization", "role": "reviewer"},
            self.folder)
        self.assertEqual(item["selected_route"], "host")
        self.assertNotIn("approve-fallback", item["action"])
        self.assertIn("reconcile", item["action"])

    def test_host_consent_without_a_configured_model_shows_the_prerequisite(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback = self._bound_reviewer_route(effort="high")
        self._fallback_boundary(
            primary=primary, fallback=fallback,
            approval=self._approval(fallback))
        self._rewrite(
            status="blocked", phase="review", active_job=None, active_check=None,
            host="codex", host_fallback_route={"model": ""},
            fallback_authorization=self._host_approval())

        no_fallback = copy.deepcopy(self.cfg)
        fallback_settings = no_fallback.get("fallback")
        if isinstance(fallback_settings, dict):
            for host in ("codex", "claude", "antigravity"):
                if isinstance(fallback_settings.get(host), dict):
                    fallback_settings[host]["model"] = None
        with patch.object(orc, "config", return_value=no_fallback):
            resumed = orc.resume_run(self.run_id)
            self.assertEqual(resumed["status"], "blocked")
            action = orc.status_run(self.run_id)["next_action"]
        self.assertTrue(action.startswith("prerequisite:"), action)
        self.assertNotIn("approve-fallback", action)
        self.assertIn("Fallback model must be explicitly configured", action)

        # Once the pinned host model exists, the exact approval is viable and
        # the real recorder advances the run.
        self._rewrite(host_fallback_route=self._host_fallback_route())
        with patch.object(orc, "config", return_value=no_fallback):
            action = orc.status_run(self.run_id)["next_action"]
        self.assertEqual(action, self._host_approval_action())
        recorded = self._record_host_approval()
        self.assertEqual(recorded["status"], "running")
        self.assertEqual(orc.status_run(self.run_id)["route"]["model"],
                         "gpt-5.1-codex-fallback")

    def test_worker_consent_without_a_configured_slot_blocks_before_primary(self):
        primary = self._bound_reviewer_route(effort="high")
        explorer = orc.model_route(self.cfg, "codex", "explorer",
                                   project=self.project)
        self._rewrite(
            status="blocked", phase="review", active_job=None, active_check=None,
            permission_preflight=None,
            model_routes={"reviewer": primary, "explorer": explorer},
            route_authorizations=[],
            worker_fallback_authorization=self._approval(primary, sha="3" * 64))

        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        status = orc.status_run(self.run_id)
        action = status["next_action"]
        self.assertTrue(action.startswith("prerequisite:"), action)
        self.assertIn("No complete fallback route is configured", action)
        self.assertNotIn("approve-worker-fallback", action)
        stage = orc.stage_run(self.run_id)
        self.assertEqual(stage["next_action"], action)
        self.assertEqual(stage["next"]["model"],
                         status["next"]["model"])

        calls = []
        stale_caller = copy.deepcopy(primary)
        stale_caller["fallback_route"] = self._bound_reviewer_route(effort="max")
        with patch.object(orc, "route_preflight",
                          side_effect=lambda *a, **k: calls.append("preflight")), \
                patch.object(orc, "reserve_route_grant",
                             side_effect=lambda *a, **k: calls.append("reserve")), \
                patch.object(orc, "_spawn_guarded",
                             side_effect=lambda *a, **k: calls.append("spawn")):
            with self.assertRaisesRegex(
                    RuntimeError, "No complete fallback route is configured"):
                orc.call_model(self.folder, orc.load(self.run_id)[1], self.cfg,
                               "reviewer", "reviewer",
                               "Review the candidate", self.project,
                               host="codex", route=stale_caller)
        self.assertEqual(calls, [])
        final = orc.load(self.run_id)[1]
        self.assertIsInstance(final.get("worker_fallback_authorization"), dict)
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def test_host_fallback_resolution_is_identical_across_status_and_resume(self):
        primary = self._bound_reviewer_route(effort="low")
        fallback = self._bound_reviewer_route(effort="high")
        self._fallback_boundary(
            primary=primary, fallback=fallback,
            approval=self._approval(fallback))
        global_cfg = copy.deepcopy(self.cfg)
        if not isinstance(global_cfg.get("fallback"), dict):
            global_cfg["fallback"] = {}
        global_cfg["fallback"].setdefault("codex", {}).update(
            {"model": "gpt-global-fallback", "effort": "high"})

        # Shape 1: absent pin uses the global host default everywhere.
        self._rewrite(status="blocked", phase="review", host="codex",
                      host_fallback_route=None,
                      fallback_authorization=self._host_approval_for(
                          self._host_material("gpt-global-fallback")))
        with patch.object(orc, "config", return_value=global_cfg):
            status = orc.status_run(self.run_id)
            self.assertEqual(status["route"]["model"], "gpt-global-fallback")
            self.assertEqual(status["route"]["route_source"], "approved_fallback")
            resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")

        # Shape 2: a present pin with a valid model beats the global default.
        self._rewrite(
            status="blocked", phase="review", host="codex",
            host_fallback_route={"model": "gpt-pinned-fallback", "effort": "high"},
            fallback_authorization=self._host_approval_for(
                self._host_material("gpt-pinned-fallback")))
        with patch.object(orc, "config", return_value=global_cfg):
            status = orc.status_run(self.run_id)
            self.assertEqual(status["route"]["model"], "gpt-pinned-fallback")
            self.assertEqual(status["route"]["route_source"], "approved_fallback")
            resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")

        # Shape 3: a present pin with an empty model owns the slot; the ambient
        # global model must not appear as an approved fallback.
        self._rewrite(
            status="blocked", phase="review", host="codex",
            host_fallback_route={"model": "", "effort": "high"},
            fallback_authorization=self._host_approval(sha="4" * 64))
        with patch.object(orc, "config", return_value=global_cfg):
            status = orc.status_run(self.run_id)
            self.assertNotEqual(status["route"]["model"], "gpt-global-fallback")
            self.assertNotEqual(status["route"]["route_source"],
                                "approved_fallback")
            resumed = orc.resume_run(self.run_id)
            self.assertEqual(resumed["status"], "blocked")
            action = orc.status_run(self.run_id)["next_action"]
        self.assertTrue(action.startswith("prerequisite:"), action)
        self.assertIn("Fallback model must be explicitly configured", action)
        self.assertNotIn("approve-fallback", action)

        # The real recorder advances once the saved pin names a model.
        self._rewrite(host_fallback_route={"model": "gpt-pinned-fallback",
                                           "effort": "high"})
        with patch.object(orc, "config", return_value=global_cfg):
            action = orc.status_run(self.run_id)["next_action"]
        self.assertEqual(action, self._host_approval_action())
        recorded = self._record_host_approval()
        self.assertEqual(recorded["status"], "running")
        with patch.object(orc, "config", return_value=global_cfg):
            self.assertEqual(orc.status_run(self.run_id)["route"]["model"],
                             "gpt-pinned-fallback")

    def test_saved_worker_fallback_beats_stale_caller_material(self):
        primary = {"provider": "codex", "model": "fixture-review-primary",
                   "effort": "low", "billing": "subscription"}
        saved = {"provider": "codex", "model": "fixture-review-fallback",
                 "effort": "high", "billing": "subscription"}
        stale = {"provider": "codex", "model": "fixture-review-stale",
                 "effort": "max", "billing": "subscription"}
        self._fallback_boundary(primary=primary, fallback=saved,
                                approval=self._approval(saved))
        caller_with_stale = copy.deepcopy(primary)
        caller_with_stale["fallback_route"] = stale
        for caller in (primary, caller_with_stale):
            self._rewrite(status="running", phase="review", active_job=None,
                          active_check=None,
                          worker_fallback_authorization=self._approval(saved))
            state = orc.load(self.run_id)[1]
            captured = []

            def fake_preflight(role, route, cfg=None, project=None, state=None,
                               **kwargs):
                captured.append(copy.deepcopy(route))
                return {"ok": True, "authorization": {}, "reasons": [],
                        "role": role, "provider": route.get("provider"),
                        "classification": "api",
                        "route_sha256": orc.route_authorization_sha(route)}

            # Grant/route fixture only; confinement is covered by the required
            # projection boundary suite.
            with patch.object(orc, "read_only_adapter_boundary_blocker",
                              return_value=None), \
                    patch.object(orc, "_opencode_validated_dialect",
                              return_value={"dialect": None}), \
                    patch.object(orc, "_route_identity_recheck",
                                 return_value=None), \
                    patch.object(orc, "route_preflight",
                                 side_effect=fake_preflight), \
                    patch.object(orc, "_spawn_guarded",
                                 side_effect=RuntimeError("stop before launch")):
                with self.assertRaisesRegex(RuntimeError, "stop before launch"):
                    orc.call_model(self.folder, state, self.cfg, "reviewer",
                                   "reviewer", "Review the candidate",
                                   self.project, host="codex", route=caller)
            self.assertEqual(len(captured), 1,
                             (caller is primary, captured))
            self.assertEqual(captured[0]["model"], saved["model"])
            self.assertEqual(captured[0]["effort"], "high")
            final = orc.load(self.run_id)[1]
            self.assertIsNone(final.get("worker_fallback_authorization"),
                              (caller is primary, captured))

    def test_saved_worker_approval_requires_an_authoritative_slot(self):
        # The subject is the worker fallback slot, not read-only confinement.
        # Codex is admitted so resume/stage reach the grant decision; the
        # confinement refusal has its own required regressions.
        boundary = patch.object(orc, "read_only_adapter_boundary_blocker",
                                return_value=None)
        boundary.start()
        self.addCleanup(boundary.stop)
        primary = {"provider": "codex", "model": "fixture-review-primary",
                   "effort": "low", "billing": "subscription"}
        saved = {"provider": "codex", "model": "fixture-review-fallback",
                 "effort": "high", "billing": "subscription"}
        stale = {"provider": "codex", "model": "fixture-review-stale",
                 "effort": "max", "billing": "subscription"}
        explorer = orc.model_route(self.cfg, "codex", "explorer",
                                   project=self.project)
        caller = copy.deepcopy(primary)
        caller["fallback_route"] = stale
        shapes = (
            ("valid", {"reviewer": {**primary, "fallback_route": saved},
                       "explorer": explorer}, True),
            ("role_without_slot", {"reviewer": copy.deepcopy(primary),
                                   "explorer": explorer}, False),
            ("no_role_record", {"explorer": explorer}, False),
        )
        for name, routes, runnable in shapes:
            self._rewrite(
                status="blocked", phase="review", active_job=None,
                active_check=None, permission_preflight=None, host="codex",
                model_routes=routes, route_authorizations=[],
                worker_fallback_authorization=self._approval(saved))
            resumed = orc.resume_run(self.run_id)
            status = orc.status_run(self.run_id)
            if runnable:
                self.assertEqual(resumed["status"], "running", name)
            else:
                self.assertEqual(resumed["status"], "blocked", name)
                action = status["next_action"]
                self.assertTrue(action.startswith("prerequisite:"),
                                (name, action))
                self.assertIn("No complete fallback route is configured",
                              action, name)
                stage = orc.stage_run(self.run_id)
                self.assertEqual(stage["next_action"], action, name)

            captured = []
            calls = []

            def fake_preflight(role, route, cfg=None, project=None, state=None,
                               **kwargs):
                captured.append(copy.deepcopy(route))
                return {"ok": True, "authorization": {}, "reasons": [],
                        "role": role, "provider": route.get("provider"),
                        "classification": "subscription",
                        "route_sha256": orc.route_authorization_sha(route)}

            with patch.object(orc, "_opencode_validated_dialect",
                              return_value={"dialect": None}), \
                    patch.object(orc, "_route_identity_recheck",
                                 return_value=None), \
                    patch.object(orc, "route_preflight",
                                 side_effect=fake_preflight), \
                    patch.object(orc, "reserve_route_grant",
                                 side_effect=lambda *a, **k: calls.append(
                                     "reserve")), \
                    patch.object(orc, "_spawn_guarded",
                                 side_effect=RuntimeError("stop before launch")):
                if runnable:
                    with self.assertRaisesRegex(RuntimeError,
                                                "stop before launch"):
                        orc.call_model(self.folder, orc.load(self.run_id)[1],
                                       self.cfg, "reviewer", "reviewer",
                                       "Review the candidate", self.project,
                                       host="codex", route=caller)
                    self.assertEqual(len(captured), 1, name)
                    self.assertEqual(captured[0]["model"], saved["model"], name)
                    self.assertEqual(captured[0]["effort"], "high", name)
                    self.assertIsNone(orc.load(self.run_id)[1].get(
                        "worker_fallback_authorization"), name)
                else:
                    with self.assertRaisesRegex(
                            RuntimeError,
                            "No complete fallback route is configured"):
                        orc.call_model(self.folder, orc.load(self.run_id)[1],
                                       self.cfg, "reviewer", "reviewer",
                                       "Review the candidate", self.project,
                                       host="codex", route=caller)
                    self.assertEqual(captured, [], name)
                    self.assertEqual(calls, [], name)
                    self.assertIsInstance(orc.load(self.run_id)[1].get(
                        "worker_fallback_authorization"), dict, name)
            self.assertFalse(any(
                row.get("activity") == "worker_launched"
                for row in _records(self.folder)), name)

    def test_same_material_primary_grant_cannot_satisfy_the_fallback_slot(self):
        route = self._bound_reviewer_route(effort="high")
        primary_grant = self._grant_entry("reviewer", route)
        self._fallback_boundary(
            primary=route, fallback=copy.deepcopy(route),
            approval=self._approval(route), grants=[primary_grant])
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        self._assert_public_action(self._fallback_grant_action())

        # The explicit fallback recorder creates a separately owned slot.
        granted = self._record_grant()
        self.assertEqual(granted["grant"]["selected_route"], "fallback")
        self._assert_public_action("orchestrator_resume")
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")

        folder, state = orc.load(self.run_id)
        fallback_grant_id = granted["grant"]["id"]
        fallback_status = orc.route_authorization_status(
            state, "reviewer", route, run_dir=folder,
            selected_route="fallback")
        primary_status = orc.route_authorization_status(
            state, "reviewer", route, run_dir=folder,
            selected_route="primary")
        self.assertEqual(fallback_status["grant_id"], fallback_grant_id)
        self.assertEqual(primary_status["grant_id"], "grant-reviewer-primary")
        entry = orc.reserve_route_grant(
            state, folder, "reviewer", route, reservation_id="slot-intent",
            selected_route="fallback")
        self.assertEqual(entry["id"], fallback_grant_id)
        marked = orc.mark_route_grant_launched(
            state, folder, "reviewer", route, reservation_id="slot-intent",
            selected_route="fallback")
        self.assertEqual(marked["id"], fallback_grant_id)
        ledger = orc.load_grant_ledger(folder)
        self.assertEqual(len(ledger["grants"][fallback_grant_id]
                             ["reservations"]), 1)
        self.assertEqual(len(ledger["grants"].get("grant-reviewer-primary", {})
                             .get("reservations", [])), 0)

    def test_fallback_only_grant_does_not_authorize_the_primary_slot(self):
        route = self._bound_reviewer_route(effort="high")
        fallback_grant = self._grant_entry(
            "reviewer", route, selected="fallback", fallback_generation=0)
        self._fallback_boundary(
            primary=route, fallback=copy.deepcopy(route),
            approval=None, grants=[fallback_grant])
        folder, state = orc.load(self.run_id)
        self.assertTrue(orc.route_authorization_status(
            state, "reviewer", route, run_dir=folder,
            selected_route="fallback")["authorized"])
        self.assertFalse(orc.route_authorization_status(
            state, "reviewer", route, run_dir=folder,
            selected_route="primary")["authorized"])
        # A pre-slot legacy lookup is a primary lookup and must not consume it.
        self.assertFalse(orc.route_authorization_status(
            state, "reviewer", route, run_dir=folder)["authorized"])
        with self.assertRaisesRegex(RuntimeError, "missing or exhausted"):
            orc.reserve_route_grant(
                state, folder, "reviewer", route,
                reservation_id="primary-intent", selected_route="primary")

    def test_legacy_primary_grant_without_a_slot_stays_primary(self):
        route = self._bound_reviewer_route(effort="high")
        legacy = self._grant_entry("reviewer", route)
        legacy.pop("selected_route")
        self._fallback_boundary(
            primary=route, fallback=copy.deepcopy(route),
            approval=None, grants=[legacy])
        folder, state = orc.load(self.run_id)
        self.assertTrue(orc.route_authorization_status(
            state, "reviewer", route, run_dir=folder,
            selected_route="primary")["authorized"])
        self.assertFalse(orc.route_authorization_status(
            state, "reviewer", route, run_dir=folder,
            selected_route="fallback")["authorized"])
