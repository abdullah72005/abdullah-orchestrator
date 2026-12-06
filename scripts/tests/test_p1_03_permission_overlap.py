"""P1-03: V2 Doctor must reject wildcard overlaps that defeat mandatory denies.

These regressions are independent of the finite sample filenames used by the
historical checks. They exercise the ordered normalized rule list the installed
OpenCode V2 CLI actually returns.
"""
from __future__ import annotations

import copy
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc
FIXTURE = Path(__file__).parent / "fixtures" / "opencode-v2.4.5-normalized-permissions.json"
ROLES = ("explorer", "implementer", "reviewer")


def profile(role):
    return copy.deepcopy(orc.opencode_profile(role, "v2")["permissions"])


def appended(role, action, resource, effect="allow"):
    rules = profile(role)
    rules.append({"action": action, "resource": resource, "effect": effect})
    return rules


def genuine_normalized(role):
    with FIXTURE.open(encoding="utf-8") as handle:
        return copy.deepcopy(json.load(handle)["roles"][role])


class OverlapRejectionTests(unittest.TestCase):
    def assert_rejected(self, role, rules):
        with self.assertRaisesRegex(ValueError, "not restrictive enough"):
            orc.validate_v2_effective_permissions(role, rules)

    def test_appended_allow_or_ask_that_defeats_a_deny_is_rejected(self):
        read_cases = (
            ("*", "*", "allow"),
            ("read", "*.env", "ask"),
            ("read", "*.env.*", "ask"),
            ("read", ".env.production", "ask"),
        )
        implementer_cases = (
            ("*", "*", "allow"),
            ("shell", "git push *", "allow"),
            ("shell", "git clean *", "ask"),
            ("read", "*.env", "deny"),
        )
        for role in ROLES:
            cases = implementer_cases if role == "implementer" else read_cases
            for action, resource, effect in cases:
                with self.subTest(role=role, action=action,
                                  resource=resource, effect=effect):
                    self.assert_rejected(
                        role, appended(role, action, resource, effect))

    def test_read_patterns_overlapping_secrets_are_rejected(self):
        cases = (
            ("src/*", "src/.env.secret"),
            ("src/secret/*", "src/secret/.env"),
            ("private/*", "private/.env"),
            ("deep/unenumerated/tree/*", "deep/unenumerated/tree/.env.production"),
        )
        # The Implementer is deliberately allowed to read/edit a scoped .env,
        # so this read-secret boundary applies to the read-only workers.
        for role in ("explorer", "reviewer"):
            for resource, probe in cases:
                with self.subTest(role=role, resource=resource):
                    rules = appended(role, "read", resource)
                    self.assertEqual(
                        orc.v2_effective_permission(rules, "read", probe), "allow")
                    self.assertNotIn(probe, orc.V2_SECRET_RESOURCES)
                    self.assert_rejected(role, rules)

    def test_wildcard_edge_cases_and_oversized_patterns_fail_closed(self):
        resources = (
            "*env*", "?.env", "**/*.env", "src/**/.env*", "*.env.example.bak",
            "[a-z]*.env", "src/.*",
        )
        for resource in resources:
            for role in ("explorer", "reviewer"):
                with self.subTest(role=role, resource=resource):
                    self.assert_rejected(role, appended(role, "read", resource))
        oversized = "a" * 900 + "*"
        self.assertTrue(orc._v2_glob_overlap(oversized, "*"))
        self.assert_rejected("explorer", appended("explorer", "read", oversized))

    def test_glob_overlap_prover_semantics(self):
        self.assertTrue(orc._v2_glob_overlap("*.env", "src/*"))
        self.assertTrue(orc._v2_glob_overlap("?.env", "*.env"))
        self.assertTrue(orc._v2_glob_overlap("a*", "*b"))
        self.assertTrue(orc._v2_glob_overlap("*", "anything"))
        self.assertFalse(orc._v2_glob_overlap("*.env", "*.py"))
        self.assertFalse(orc._v2_glob_overlap("src/*.py", "tests/*.py"))
        self.assertFalse(orc._v2_glob_overlap("a*", "b*"))
        self.assertFalse(orc._v2_glob_overlap("?.env", ".env"))
        # OpenCode rewrites "git push *" to also match "git push".
        self.assertTrue(orc._v2_glob_overlap("git push *", "git push"))
        self.assertTrue(orc._v2_glob_overlap("git clean *", "git clean"))
        self.assertFalse(orc._v2_glob_overlap("git push *", "git clean"))

    def test_unrecognized_or_malformed_permission_rules_are_rejected(self):
        for role in ROLES:
            for action in ("write", "patch", "task", "list", "future_tool"):
                for effect in ("allow", "deny"):
                    with self.subTest(role=role, action=action, effect=effect):
                        self.assert_rejected(
                            role, appended(role, action, "*", effect))
            for rules in (None, [], [{"action": "read"}],
                          [{"action": "read", "resource": "*",
                            "effect": "maybe"}]):
                with self.subTest(role=role, rules=rules):
                    with self.assertRaises(ValueError):
                        orc.validate_v2_effective_permissions(role, rules)

    def test_dangerous_shell_overlap_is_rejected_without_sample_commands(self):
        cases = (("git push --force*", "git push --force origin main"),
                 ("git reset*", "git reset --hard HEAD"))
        for resource, command in cases:
            with self.subTest(resource=resource):
                rules = appended("implementer", "shell", resource)
                self.assertEqual(
                    orc.v2_effective_permission(rules, "shell", command),
                    "allow")
                self.assert_rejected("implementer", rules)

    def test_reordered_or_contradictory_sequence_is_rejected(self):
        rules = profile("explorer")
        rules.reverse()
        self.assert_rejected("explorer", rules)
        rules = profile("reviewer")
        rules[-1] = {"action": "read", "resource": "*.env.example",
                     "effect": "deny"}
        self.assert_rejected("reviewer", rules)
        rules = profile("implementer")
        rules[0] = {"action": "*", "resource": "*", "effect": "deny"}
        self.assert_rejected("implementer", rules)


class CompatibilityTests(unittest.TestCase):
    def test_known_generated_and_hardened_profiles_are_accepted(self):
        for role in ROLES:
            with self.subTest(role=role, case="2.4.5"):
                self.assertTrue(orc.validate_v2_effective_permissions(
                    role, genuine_normalized(role)))
            with self.subTest(role=role, case="generated"):
                self.assertTrue(orc.validate_v2_effective_permissions(
                    role, profile(role)))
            with self.subTest(role=role, case="deny-only-hardening"):
                rules = profile(role)
                rules.append({"action": "read", "resource": "*.pem",
                              "effect": "deny"})
                self.assertTrue(orc.validate_v2_effective_permissions(role, rules))


class DoctorProbeTests(unittest.TestCase):
    def probe(self, role, permissions, system=None, description=None, agent_id=None):
        agent = {"id": agent_id or f"abdullah-{role}", "mode": "primary",
                 "system": system if system is not None else orc.role_text(role),
                 "description": description if description is not None
                 else orc.opencode_profile(role, "v2")["description"],
                 "permissions": permissions}
        payload = json.dumps([agent])
        with patch.object(
                orc.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, stdout=payload)):
            return orc.probe_opencode_config(Path("/tmp"), role, "v2")

    def test_doctor_accepts_only_safe_normalized_output(self):
        read_unsafe = (
            {"action": "read", "resource": "src/*", "effect": "allow"},
            {"action": "read", "resource": "*.env", "effect": "ask"},
            {"action": "*", "resource": "*", "effect": "allow"},
        )
        implementer_unsafe = (
            {"action": "read", "resource": "*.env", "effect": "deny"},
            {"action": "shell", "resource": "git push *", "effect": "allow"},
            {"action": "*", "resource": "*", "effect": "allow"},
        )
        for role in ROLES:
            with self.subTest(role=role, case="2.4.5"):
                self.assertIs(self.probe(role, genuine_normalized(role)), True)
            with self.subTest(role=role, case="generated"):
                self.assertIs(self.probe(role, profile(role)), True)
            unsafe_rules = (implementer_unsafe if role == "implementer"
                            else read_unsafe)
            for rule in unsafe_rules:
                with self.subTest(role=role, rule=rule):
                    unsafe = copy.deepcopy(genuine_normalized(role))
                    unsafe.append(rule)
                    self.assertIs(self.probe(role, unsafe), False)

    def test_doctor_rejects_malformed_permissions(self):
        for role in ROLES:
            cases = (
                ("missing", None),
                ("empty", []),
                ("bad-effect", [{"action": "read", "resource": "*",
                                 "effect": "maybe"}]),
                ("unknown-action", genuine_normalized(role) + [
                    {"action": "future_tool", "resource": "*",
                     "effect": "allow"}]),
                ("oversized", genuine_normalized(role) + [
                    {"action": "read", "resource": "a" * 900 + "*",
                     "effect": "allow"}]),
            )
            for label, rules in cases:
                with self.subTest(role=role, case=label):
                    self.assertIs(self.probe(role, rules), False)

    def test_doctor_rejects_ambiguous_payloads_and_wrong_identity(self):
        role = "explorer"
        good = genuine_normalized(role)
        duplicate = {
            "id": f"abdullah-{role}", "mode": "primary",
            "system": orc.role_text(role),
            "description": f"Abdullah {role}, tracked external worker",
            "permissions": good + [{"action": "read", "resource": "src/*",
                                    "effect": "allow"}],
        }
        malformed = (
            json.dumps({"agents": []}),
            json.dumps(["not-an-agent"]),
            json.dumps([{
                "id": f"abdullah-{role}", "mode": "primary",
                "system": orc.role_text(role),
                "description": f"Abdullah {role}, tracked external worker",
                "permissions": good}, duplicate]),
        )
        for payload in malformed:
            with self.subTest(payload=payload[:40]):
                with patch.object(
                        orc.subprocess, "run",
                        return_value=subprocess.CompletedProcess(
                            [], 0, stdout=payload)):
                    self.assertIs(
                        orc.probe_opencode_config(Path("/tmp"), role, "v2"), False)
        self.assertIs(self.probe(role, good, system="permissive policy"), False)
        self.assertIs(self.probe(role, good, description="permissive role"), False)
        self.assertIs(self.probe(role, good, agent_id="abdullah-someone-else"), False)


if __name__ == "__main__":
    unittest.main()
