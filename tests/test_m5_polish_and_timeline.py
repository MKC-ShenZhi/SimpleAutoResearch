"""Tests for v2.12 M5 polish: search_files Python fallback, critical pacing, and timeline projection."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from simple_ar.app.timeline import project_timeline
from simple_ar.core.artifacts import write_json
from simple_ar.core.budget import BudgetLedger, budget_pacing_notice
from simple_ar.tools.workspace import WorkspaceToolGateway


class TestM5PolishAndTimeline(unittest.TestCase):
    def test_search_files_falls_back_to_python_when_ripgrep_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = BudgetLedger({"process_invocations": 5}, storage_path=root / "budget.json")
            gw = WorkspaceToolGateway(root, {}, ledger)
            (gw.workspace / "bench.py").write_text("alpha = 1\ntarget_metric = 42.5\n", encoding="utf-8")
            with patch("simple_ar.tools.workspace.shutil.which", return_value=None):
                res = gw.call(
                    "search_files",
                    {"path": "workspace", "query": "target_metric"},
                    identity="search-py-1",
                )
            self.assertEqual(res.status, "ok", res.error)
            self.assertEqual(res.data["search_backend"], "python_fallback")
            self.assertIn("bench.py:2:target_metric = 42.5", res.data["text"])

    def test_budget_pacing_notice_escalates_to_critical_when_two_requests_left(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BudgetLedger({"llm_requests": 10}, storage_path=Path(tmp) / "b.json")
            for i in range(8):
                ledger.reserve(f"r{i}", {"llm_requests": 1})
                ledger.settle(f"r{i}", {"llm_requests": 1})
            notice = budget_pacing_notice(ledger)
            self.assertIsNotNone(notice)
            assert notice is not None
            self.assertIn("CRITICAL", notice)
            self.assertIn("deliver_result NOW", notice)

    def test_project_timeline_preserves_silent_tool_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json(root / "attempts" / "r0.json", {"content": "Checking GPU environment."})
            write_json(
                root / "attempts" / "t0.json",
                {"tool_name": "write_file", "status": "ok", "data": {"path": "workspace/gpu_bench.py"}},
            )
            write_json(
                root / "attempts" / "t1.json",
                {"tool_name": "run_process", "status": "ok", "data": {"duration_sec": 4.2}},
            )
            state = {
                "turns": [
                    {"request_count": 1, "reply": "attempts/r0.json", "tools": [{"result": "attempts/t0.json"}]},
                    {"request_count": 1, "reply": None, "tools": [{"result": "attempts/t1.json"}]},
                ]
            }
            timeline = project_timeline(root, state, sanitize=lambda s: s, execution_host="paratera-5090")
            self.assertEqual(len(timeline), 2)
            self.assertEqual(timeline[0]["reply"], "Checking GPU environment.")
            self.assertIn("gpu_bench.py", timeline[0]["tools"][0]["label"])
            self.assertEqual(timeline[1]["reply"], "")
            self.assertIn("paratera-5090", timeline[1]["tools"][0]["label"])
            self.assertEqual(timeline[1]["tools"][0]["duration_sec"], 4.2)


if __name__ == "__main__":
    unittest.main()
