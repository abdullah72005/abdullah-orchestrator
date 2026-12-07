"""Regressions for OpenCode V1/V2 nested usage and bounded 429 detection.

Fixtures are sanitized captures from prior real CLI validation (secret and
live identifiers replaced, event structure preserved):

- V1: ``step_finish.part.tokens`` with total/input/output/reasoning/cache.
- V2.2.7: ``step_finish.part.tokens`` without total (real streaming shape).

No model calls occur: these tests are offline and deterministic.
"""
from __future__ import annotations

import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc
FIXTURES = Path(__file__).resolve().parent / "fixtures"
V1_EVENTS = (FIXTURES / "opencode-v1-step-finish.jsonl").read_text(encoding="utf-8")
V2_EVENTS = (FIXTURES / "opencode-v2-step-finish.jsonl").read_text(encoding="utf-8")


def step_event(part_id, input_tokens=10, output_tokens=5, reasoning=0,
               cache_read=0, cache_write=0, total=None, reason="stop",
               cost=None):
    tokens = {"input": input_tokens, "output": output_tokens,
              "reasoning": reasoning,
              "cache": {"read": cache_read, "write": cache_write}}
    if total is not None:
        tokens["total"] = total
    part = {"id": part_id, "sessionID": "ses_capture", "messageID": "msg_capture",
            "type": "step-finish", "reason": reason, "tokens": tokens}
    if cost is not None:
        part["cost"] = cost
    return json.dumps({"type": "step_finish", "timestamp": 1794000000000,
                       "sessionID": "ses_capture", "part": part})


class OpenCodeUsageParsingTests(unittest.TestCase):
    def test_nested_step_tokens_are_reported_for_v1_and_v2(self):
        cases = (
            (V1_EVENTS, {"tokens": 17971, "input_tokens": 366,
                         "output_tokens": 762, "reasoning_tokens": 203,
                         "cache_tokens": 16640, "cache_read_tokens": 16640,
                         "cache_write_tokens": 0, "events": 1}),
            (V2_EVENTS, {"tokens": 15, "input_tokens": 10, "output_tokens": 5,
                         "reasoning_tokens": 0, "cache_tokens": 0}),
        )
        for raw, expected in cases:
            with self.subTest(tokens=expected["tokens"]):
                usage = orc.extract_reported_usage(raw, "jsonl")
                for key, value in expected.items():
                    self.assertEqual(usage[key], value, key)
                self.assertEqual(usage["source"], "opencode.step_finish")
        self.assertAlmostEqual(
            orc.extract_reported_usage(V1_EVENTS, "jsonl")["cost"],
            0.00068382, places=8)
        self.assertEqual(
            orc.extract_reported_usage(V2_EVENTS, "jsonl")["cost"], 0.0)

    def test_flat_host_usage_and_genuine_zero_values(self):
        # Genuine zeros from a nested step must not collapse into None.
        v2 = orc.extract_reported_usage(V2_EVENTS, "jsonl")
        self.assertEqual(v2["reasoning_tokens"], 0)
        self.assertEqual(v2["cache_tokens"], 0)
        # Flat hosts stay compatible, with absent detail remaining unavailable.
        flat = orc.extract_reported_usage(
            json.dumps({"usage": {"input_tokens": 10, "output_tokens": 5}}),
            "claude")
        self.assertEqual(flat["tokens"], 15)
        self.assertIsNone(flat["reasoning_tokens"])
        self.assertIsNone(flat["cache_tokens"])
        claude = orc.extract_reported_usage(json.dumps({
            "usage": {"input_tokens": 10, "output_tokens": 5,
                      "cache_read_input_tokens": 2,
                      "cache_creation_input_tokens": 3},
            "total_cost_usd": 0.25}), "claude")
        self.assertEqual(claude["tokens"], 15)
        self.assertEqual(claude["cache_tokens"], 5)
        self.assertEqual(claude["cache_read_tokens"], 2)
        self.assertEqual(claude["cache_write_tokens"], 3)
        self.assertEqual(claude["cost"], 0.25)
        self.assertEqual(claude["source"], "claude.result")

class RateLimitDetectionTests(unittest.TestCase):
    def test_structured_rate_limit_shapes_are_detected(self):
        v2_error = {"type": "error", "sessionID": "ses_429_real",
                    "error": {"name": "APIError",
                              "data": {"message": "Too Many Requests",
                                       "statusCode": 429, "isRetryable": True}}}
        camel = {"type": "error", "sessionID": "ses_real",
                 "error": {"name": "RateLimitError",
                           "data": {"message": "slow down"}}}
        body = {"type": "error", "sessionID": "ses_v2rate",
                "error": {"response": {"body":
                                       "{\"error\": {\"code\": \"rate_limit_exceeded\"}}"}}}
        provider_error = {
            "type": "provider.rate-limit", "message": "Too Many Requests",
            "status": 429,
            "response": {"body": "{\"error\": {\"message\": \"Too Many Requests\", "
                                  "\"type\": \"rate_limit_error\", "
                                  "\"code\": \"rate_limit_exceeded\"}}"},
            "retryAfterMs": 1000}
        retry = {"type": "retry", "timestamp": 1794514106387,
                 "sessionID": "ses_v2rate", "messageID": "msg_v2rate",
                 "attempt": 2, "nextRetryAt": 1794514108068,
                 "error": provider_error}
        final = {"type": "error", "timestamp": 1794514189594,
                 "sessionID": "ses_v2rate", "error": provider_error}
        partial = [
            {"type": "text", "sessionID": "ses_real",
             "part": {"type": "text", "text": "{\"status\":\"blocked\"}"}},
            v2_error]
        cases = {
            "v2_error": v2_error,
            "camel_case": camel,
            "response_body": body,
            "retry": retry,
            "final_error": final,
            "earlier_partial": None,
        }
        for label, event in cases.items():
            with self.subTest(case=label):
                raw = ("\n".join(json.dumps(item) for item in partial)
                       if event is None else json.dumps(event))
                self.assertTrue(orc.is_rate_limited(raw))

    def test_successful_v2_session_with_429_in_metadata_is_not_rate_limited(self):
        raw = (V2_EVENTS
               .replace("9427d79c42c43bba712429af41d2913a9b64d424",
                        "9427d79c42c43bba712429af41d2913a9b64d429")
               .replace("ses_v2capture", "ses_429_capture")
               .replace('"input":10', '"input":429'))
        self.assertIn("429", raw)
        self.assertFalse(orc.is_rate_limited(raw))

class RateLimitRecoveryIntegrationTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _fake_cli(self, body):
        fake = self.root / "bin" / "opencode"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text("#!/usr/bin/env python3\n"
                        "import json,sys\n"
                        "if '--version' in sys.argv:\n"
                        "    print('1.18.35')\n"
                        "    sys.exit(0)\n" + body)
        fake.chmod(0o755)
        return fake

    def test_genuine_v2_rate_limit_still_sets_retry_session(self):
        partial = {"type": "text", "sessionID": "ses_429_real",
                   "part": {"type": "text", "text": "partial"}}
        error = {"type": "error", "sessionID": "ses_429_real",
                 "error": {"name": "APIError",
                           "data": {"message": "Too Many Requests",
                                    "statusCode": 429}}}
        self._fake_cli(f"print(json.dumps({partial!r}))\n"
                       f"print(json.dumps({error!r}))\n"
                       "sys.exit(2)\n")
        with patch.dict(orc.os.environ,
                        {"PATH": f"{self.root / 'bin'}:{orc.os.environ['PATH']}"}):
            with self.assertRaisesRegex(RuntimeError, "rate_limited"):
                orc.call_model(self.rundir, self.state, self.cfg, "implementer",
                               "implementer", "Finish task", self.project)
        self.assertEqual(self.state["retry_session"]["session_id"], "ses_429_real")
        self.assertEqual(self.state["failed_jobs"][-1]["error"].split(":")[0],
                         "rate_limited")

if __name__ == "__main__":
    unittest.main()
