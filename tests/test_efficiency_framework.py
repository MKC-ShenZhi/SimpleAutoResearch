"""Tests for system-level efficiency: payload_sanitize, model-aware hot windows, and warm folding."""
from __future__ import annotations

import unittest

from simple_ar.core.payload_sanitize import (
    fold_warm_observation,
    hot_observation_turns,
    sanitize_observation_payload,
    strip_inline_base64,
    warm_text_char_limit,
)
from simple_ar.tools.workspace_models import workspace_observation_view


class TestEfficiencyFramework(unittest.TestCase):
    def test_strip_inline_base64_replaces_large_data_uri_only(self) -> None:
        huge_b64 = "A" * 50000
        html = f'<html><body><img src="data:image/png;base64,{huge_b64}" /><p>Table 1: 95.2%</p></body></html>'
        cleaned = strip_inline_base64(html)
        self.assertIn("[base64 image/png omitted: 50000 chars]", cleaned)
        self.assertIn("<p>Table 1: 95.2%</p>", cleaned)
        self.assertLess(len(cleaned), 200)

        tiny = '<img src="data:image/png;base64,iVBORw0KGgo=" />'
        self.assertEqual(strip_inline_base64(tiny), tiny)

    def test_sanitize_observation_payload_is_non_mutating(self) -> None:
        orig_html = f'<img src="data:image/jpeg;base64,{"B" * 4000}">'
        payload = {"status": "ok", "data": {"text": orig_html, "sha256": "abc123"}}
        cleaned = sanitize_observation_payload(payload)
        self.assertEqual(payload["data"]["text"], orig_html)
        self.assertIn("[base64 image/jpeg omitted: 4000 chars]", cleaned["data"]["text"])
        self.assertEqual(cleaned["data"]["sha256"], "abc123")

    def test_workspace_observation_view_sanitizes_base64(self) -> None:
        result = {
            "tool_name": "read_file",
            "status": "ok",
            "data": {"text": f'before data:image/png;base64,{"C" * 3000} after'},
        }
        view = workspace_observation_view(result, record="records/r1.json")
        self.assertIn("[base64 image/png omitted: 3000 chars]", view["data"]["text"])
        self.assertIn("before ", view["data"]["text"])
        self.assertIn(" after", view["data"]["text"])

    def test_hot_observation_turns_scales_with_model_window(self) -> None:
        self.assertEqual(hot_observation_turns(32_000), 3)
        self.assertEqual(hot_observation_turns(64_000), 5)
        self.assertEqual(hot_observation_turns(128_000), 8)
        self.assertEqual(hot_observation_turns(256_000), 12)
        self.assertEqual(hot_observation_turns(1_000_000), 16)
        self.assertGreater(warm_text_char_limit(256_000), warm_text_char_limit(64_000))

    def test_fold_warm_observation_preserves_metadata_and_folds_verbose_stdout(self) -> None:
        long_stdout = "HEADER\n" + ("x" * 5000) + "\nFINAL_METRIC=0.987"
        view = {
            "tool_name": "run_process",
            "status": "ok",
            "data": {"returncode": 0, "stdout": long_stdout, "receipt": "tools/processes/p1/invocation.json"},
        }
        folded = fold_warm_observation(view, record="records/p1.json", max_text_chars=1000)
        self.assertEqual(folded["data"]["returncode"], 0)
        self.assertEqual(folded["data"]["receipt"], "tools/processes/p1/invocation.json")
        self.assertIn("HEADER", folded["data"]["stdout"])
        self.assertIn("FINAL_METRIC=0.987", folded["data"]["stdout"])
        self.assertIn("folded from older turn", folded["data"]["stdout"])
        self.assertLess(len(folded["data"]["stdout"]), 1300)

    def test_known_401_rejection_releases_budget_even_when_http_started(self) -> None:
        from pathlib import Path
        import tempfile
        from simple_ar.core.budget import BudgetLedger
        from simple_ar.integrations.llm import LLMClient

        class _Fake401(Exception):
            status_code = 401

        with tempfile.TemporaryDirectory() as tmp:
            ledger = BudgetLedger({"llm_requests": 5, "total_tokens": 10000}, storage_path=Path(tmp) / "b.json")
            ledger.reserve("res-401", {"llm_requests": 1, "total_tokens": 500})
            client = object.__new__(LLMClient)
            client._budget_ledger = ledger
            err = _Fake401("Invalid API key")
            setattr(err, "_simple_ar_request_started", True)
            client._reconcile_failed_budget_attempt(
                "res-401", err, reserved_total_tokens=500, visual=True, has_output_cap=False
            )
            self.assertEqual(ledger.snapshot()["remaining"]["llm_requests"], 5)
            self.assertEqual(ledger.snapshot()["unknown_dimensions"], [])


if __name__ == "__main__":
    unittest.main()
