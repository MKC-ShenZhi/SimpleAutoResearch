"""Unit tests for v2.13 M1: Long-Horizon Context Engineering Safeguards."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from simple_ar.core.context_guards import (
    build_runtime_state_card,
    detect_stuck_loop,
    mask_stale_tool_block,
)
from simple_ar.core.working_context import select_working_context


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _turn_block(turn: int, tool_name: str, payload: str, *, status: str = "ok", reasoning: str = "step thought") -> list[dict]:
    cid = f"call_{turn}"
    result_obj = {
        "tool_name": tool_name,
        "status": status,
        "data": {"path": f"workspace/file_{turn}.txt", "text": payload},
    }
    return [
        {
            "role": "assistant",
            "content": f"Turn {turn} action",
            "reasoning_content": reasoning,
            "tool_calls": [
                {
                    "id": cid,
                    "type": "function",
                    "function": {"name": tool_name, "arguments": json.dumps({"path": f"file_{turn}.txt"})},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": cid,
            "content": json.dumps(result_obj, ensure_ascii=False),
        },
    ]


class TestV213M1ContextGuards(unittest.TestCase):
    def test_1_1_recent_turn_floor_beats_large_preferred_historical_material(self) -> None:
        # 5 small turns, plus one huge historical operation_result preferred observation
        blocks = [_turn_block(i, "read_file", f"short body {i}") for i in range(5)]
        huge_old_obs = {
            "turn": 0,
            "kind": "operation_result",
            "tool": "run_process",
            "record": "records/native-tool-0001/native_result.json",
            "path": "workspace/old_invocation.json",
            "text": "X" * 16000,  # ~4000 tokens
        }
        # Context target allows the 3 floor turns + base, but steady working ceiling
        # would be filled completely by huge_old_obs if preferred admitted first.
        _, meta_floor = select_working_context(
            user_requests=["Finish the analysis"],
            system_text="System",
            base_context={"resources": {}},
            turn_blocks=blocks,
            observations=[huge_old_obs],
            schema_tokens=100,
            context_token_target=5500,
            steady_working_target=2500,
            estimate_tokens=_approx_tokens,
            material_policy="working",
            require_work_notes=True,
            fit_work_notes=True,
            sparse_handoffs=True,
            processed_turns=[],
            work_notes=[{"text": "Summary of early steps", "records": []}],
            recent_turn_floor=3,
        )
        # Turns 4, 3, 2 MUST all stay intact as the short-horizon floor!
        self.assertIn(4, meta_floor["selected_turns"])
        self.assertIn(3, meta_floor["selected_turns"])
        self.assertIn(2, meta_floor["selected_turns"])

    def test_1_2_runtime_state_card_projects_recent_actions_deterministically(self) -> None:
        store: dict[str, dict] = {}
        turns: list[dict] = []
        for idx in range(15):
            reply_ref = f"attempts/t{idx}/reply.json"
            res_ref = f"attempts/t{idx}/res.json"
            store[reply_ref] = {
                "tool_calls": [
                    {
                        "id": f"c{idx}",
                        "function": {
                            "name": "edit_file" if idx % 2 else "run_process",
                            "arguments": json.dumps(
                                {"path": f"src/f{idx}.py"} if idx % 2 else {"argv": ["python", "run.py"]}
                            ),
                        },
                    }
                ]
            }
            store[res_ref] = {
                "tool_name": "edit_file" if idx % 2 else "run_process",
                "status": "ok",
                "data": {"sha256": f"{idx:064x}", "returncode": 0} if idx % 2 == 0 else {"sha256": f"{idx:064x}"},
            }
            turns.append({"reply": reply_ref, "tools": [{"id": f"c{idx}", "result": res_ref}]})

        card = build_runtime_state_card(turns, store.__getitem__, max_entries=12)
        self.assertIsNotNone(card)
        assert card is not None
        self.assertEqual(card["total_turns"], 15)
        self.assertEqual(len(card["entries"]), 12)
        # Chronological order: turns 3..14
        self.assertEqual([e["turn"] for e in card["entries"]], list(range(3, 15)))
        self.assertEqual(card["entries"][-1]["tool"], "run_process")
        self.assertEqual(card["entries"][-1]["status"], "ok(rc=0)")
        self.assertEqual(card["entries"][-1]["target"], "python run.py")
        self.assertEqual(len(card["entries"][-1]["sha"]), 12)

    def test_1_3_observation_masking_folds_old_large_ok_outputs_only(self) -> None:
        big_block = _turn_block(0, "read_file", "A" * 5000, status="ok", reasoning="keep this thought")
        err_block = _turn_block(1, "run_process", "E" * 5000, status="error")
        review_block = _turn_block(2, "review_result", "R" * 5000, status="ok")

        masked_ok = mask_stale_tool_block(big_block, min_bytes=2048)
        # Assistant message + reasoning_content stay 100% intact
        self.assertEqual(masked_ok[0]["reasoning_content"], "keep this thought")
        stub = json.loads(masked_ok[1]["content"])
        self.assertTrue(stub["masked_observation"])
        self.assertEqual(stub["tool_name"], "read_file")
        self.assertGreater(stub["original_bytes"], 5000)
        self.assertEqual(stub["pointer"]["path"], "workspace/file_0.txt")
        # Original block must NOT be mutated
        self.assertIn("A" * 100, big_block[1]["content"])

        # Errors and review_result are NEVER masked
        masked_err = mask_stale_tool_block(err_block, min_bytes=2048)
        self.assertIn("E" * 100, masked_err[1]["content"])
        masked_rev = mask_stale_tool_block(review_block, min_bytes=2048)
        self.assertIn("R" * 100, masked_rev[1]["content"])

        # End-to-end inside select_working_context: turns 0 & 1 masked, turns 2, 3, 4 verbatim
        blocks = [_turn_block(i, "read_file", f"P{i}" * 2000) for i in range(5)]
        messages, meta = select_working_context(
            user_requests=["Continue"],
            system_text="System",
            base_context={"resources": {}},
            turn_blocks=blocks,
            observations=[],
            schema_tokens=50,
            context_token_target=12000,
            estimate_tokens=_approx_tokens,
            observation_mask_after_turns=3,
            observation_mask_min_bytes=2048,
        )
        self.assertEqual(meta["selected_turns"], [0, 1, 2, 3, 4])
        self.assertEqual(meta["masked_turns"], [0, 1])
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 5)
        self.assertTrue(json.loads(tool_msgs[0]["content"]).get("masked_observation"))
        self.assertTrue(json.loads(tool_msgs[1]["content"]).get("masked_observation"))
        self.assertNotIn("masked_observation", tool_msgs[2]["content"])
        self.assertNotIn("masked_observation", tool_msgs[4]["content"])

        # Pressure-gated masking: below 70% of a 128k window, masking stays OFF (preserves KV cache & avoids re-reads)
        _, meta_quiet = select_working_context(
            user_requests=["Continue"],
            system_text="System",
            base_context={"resources": {}},
            turn_blocks=blocks,
            observations=[],
            schema_tokens=50,
            context_token_target=128000,
            estimate_tokens=_approx_tokens,
            observation_mask_after_turns=3,
            observation_mask_min_bytes=2048,
            observation_mask_pressure_ratio=0.70,
        )
        self.assertFalse(meta_quiet["masking_active"])
        self.assertEqual(meta_quiet["masked_turns"], [])

        # Above 70% of a tight 6500-token window, masking activates automatically and retains masked older turns
        _, meta_pressured = select_working_context(
            user_requests=["Continue"],
            system_text="System",
            base_context={"resources": {}},
            turn_blocks=blocks,
            observations=[],
            schema_tokens=50,
            context_token_target=6500,
            estimate_tokens=_approx_tokens,
            material_policy="working",
            require_work_notes=True,
            fit_work_notes=True,
            sparse_handoffs=True,
            processed_turns=[],
            observation_mask_after_turns=3,
            observation_mask_min_bytes=2048,
            observation_mask_pressure_ratio=0.70,
        )
        self.assertTrue(meta_pressured["masking_active"])
        self.assertIn(1, meta_pressured["masked_turns"])

    def test_1_4_hysteresis_compaction_holds_below_high_water_and_triggers_above(self) -> None:
        # Low utilization: 5 small turns well under 75% of 10000 tokens -> NO compaction triggered
        small_blocks = [_turn_block(i, "write_file", "x" * 200) for i in range(5)]
        ops = [
            {
                "turn": i,
                "reply": f"records/t{i}/reply.json",
                "request_count": 1,
                "observation": {"tool": "write_file", "status": "ok", "record": f"r{i}"},
            }
            for i in range(5)
        ]
        _, meta_low = select_working_context(
            user_requests=["Do work"],
            system_text="System",
            base_context={"resources": {}},
            turn_blocks=small_blocks,
            observations=[],
            operation_history=ops,
            schema_tokens=100,
            context_token_target=10000,
            estimate_tokens=_approx_tokens,
            material_policy="working",
            require_work_notes=True,
            fit_work_notes=True,
            economical_checkpoint=True,
            sparse_handoffs=True,
            processed_turns=[],
            recent_turn_floor=2,
            hysteresis_high_ratio=0.75,
            hysteresis_low_ratio=0.45,
        )
        self.assertFalse(meta_low["hysteresis"]["triggered"])
        self.assertEqual(meta_low["compaction_turns"], [])

        # High utilization: 6 larger turns exceeding 75% of 4000 tokens -> compaction triggers
        big_blocks = [_turn_block(i, "write_file", "y" * 2200) for i in range(6)]
        ops_big = [
            {
                "turn": i,
                "reply": f"records/t{i}/reply.json",
                "request_count": 1,
                "observation": {"tool": "write_file", "status": "ok", "record": f"r{i}"},
            }
            for i in range(6)
        ]
        _, meta_high = select_working_context(
            user_requests=["Do work"],
            system_text="System",
            base_context={"resources": {}},
            turn_blocks=big_blocks,
            observations=[],
            operation_history=ops_big,
            schema_tokens=100,
            context_token_target=4000,
            estimate_tokens=_approx_tokens,
            material_policy="working",
            require_work_notes=True,
            fit_work_notes=True,
            economical_checkpoint=True,
            sparse_handoffs=True,
            processed_turns=[],
            recent_turn_floor=2,
            hysteresis_high_ratio=0.75,
            hysteresis_low_ratio=0.45,
        )
        self.assertTrue(meta_high["hysteresis"]["triggered"] or bool(meta_high["compaction_turns"]))
        self.assertTrue(len(meta_high["compaction_turns"]) >= 1)
        # Latest turn is never compacted
        self.assertNotIn(5, meta_high["compaction_turns"])

    def test_1_5_stuck_loop_guard_detects_repeated_unchanged_calls_and_clears_on_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            target = ws / "report.md"
            target.write_text("# v1\n", encoding="utf-8")

            store: dict[str, dict] = {}
            turns: list[dict] = []

            def add_turn(idx: int, tool: str, args: dict, status: str = "ok") -> None:
                rref = f"attempts/t{idx}/reply.json"
                resref = f"attempts/t{idx}/res.json"
                store[rref] = {
                    "tool_calls": [{"id": f"c{idx}", "function": {"name": tool, "arguments": json.dumps(args)}}]
                }
                store[resref] = {"tool_name": tool, "status": status, "data": {}}
                turns.append({"reply": rref, "tools": [{"id": f"c{idx}", "result": resref}]})

            add_turn(0, "export_report", {"markdown": "report.md", "format": "html"}, status="ok")
            self.assertIsNone(detect_stuck_loop(turns, store.__getitem__, resolve_path=lambda p: ws / p))

            # Repeat exact same call on unchanged report.md in turn 1 -> guard fires!
            add_turn(1, "export_report", {"markdown": "report.md", "format": "html"}, status="ok")
            notice = detect_stuck_loop(turns, store.__getitem__, resolve_path=lambda p: ws / p)
            self.assertIsNotNone(notice)
            assert notice is not None
            self.assertIn("export_report", notice)
            self.assertIn("2 times", notice)

            # Intervening successful edit_file breaks the streak!
            target.write_text("# v2\n", encoding="utf-8")
            add_turn(2, "edit_file", {"path": "report.md"}, status="ok")
            add_turn(3, "export_report", {"markdown": "report.md", "format": "html"}, status="ok")
            self.assertIsNone(detect_stuck_loop(turns, store.__getitem__, resolve_path=lambda p: ws / p))


if __name__ == "__main__":
    unittest.main()
