"""Tests for v2.12 M7 Waves 7B & 7C: save_routes, rename_task, and per-task multi-session concurrency."""
from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

from simple_ar.app.worker_pool import SessionWorkerPool
from simple_ar.core.artifacts import read_json, write_json
from simple_ar.integrations.model_settings import read_settings, save_routes
from simple_ar.ui import Workspace


class TestM7BC(unittest.TestCase):
    def test_save_routes_updates_and_clears_optional_roles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "models.toml"
            cfg.write_text(
                'version = 1\n'
                '[routes]\n'
                'text = "main"\n'
                '[profiles.main]\n'
                'api = "openai_chat"\nmodel = "m1"\nbase_url = "https://a.invalid/v1"\n'
                'api_key_env = "K1"\ncapabilities = ["text", "code"]\n'
                '[profiles.vis]\n'
                'api = "openai_chat"\nmodel = "m2"\nbase_url = "https://b.invalid/v1"\n'
                'api_key_env = "K2"\ncapabilities = ["text", "vision"]\n',
                encoding="utf-8",
            )
            raw, _ = read_settings(cfg)
            save_routes(cfg, raw, routes={"text": "main", "vision": "vis", "review": "main"})
            raw2, cat2 = read_settings(cfg)
            assert cat2 is not None
            self.assertEqual(cat2.routes["vision"], "vis")
            self.assertEqual(cat2.routes["review"], "main")

            # Clearing optional review route succeeds; clearing text is rejected
            save_routes(cfg, raw2, routes={"review": ""})
            raw3, cat3 = read_settings(cfg)
            assert cat3 is not None
            self.assertNotIn("review", cat3.routes)
            with self.assertRaises(ValueError):
                save_routes(cfg, raw3, routes={"text": ""})

    def test_rename_task_preserves_original_topic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks = root / "runs"
            tdir = tasks / "task-abc"
            tdir.mkdir(parents=True)
            write_json(tdir / "session_manifest.json", {"session_id": "task-abc", "topic": "Long original prompt", "status": "paused"})
            ws = Workspace(root, [], tasks)
            res = ws.mutate({"op": "rename_task", "task": "task-abc", "title": "RTX 5090 优化器对比"})
            self.assertEqual(res["display_title"], "RTX 5090 优化器对比")
            saved = read_json(tdir / "session_manifest.json")
            self.assertEqual(saved["topic"], "Long original prompt")
            self.assertEqual(saved["display_title"], "RTX 5090 优化器对比")

    def test_worker_pool_allows_distinct_sessions_and_blocks_reentrancy(self) -> None:
        lock = threading.Lock()
        workers: dict = {}
        pool = SessionWorkerPool(lock, workers, max_concurrent=2)

        t1 = Mock()
        t1.is_alive.return_value = True
        workers["task-a"] = (t1, threading.Event())
        pool.register_host("task-a", "paratera-5090")

        # Same task cannot be mutated or re-dispatched
        with self.assertRaises(ValueError):
            pool.ensure_can_mutate("task-a")
        with self.assertRaises(ValueError):
            pool.ensure_can_dispatch("task-a")

        # Distinct task CAN be mutated and dispatched concurrently!
        pool.ensure_can_mutate("task-b")
        pool.ensure_can_dispatch("task-b")
        self.assertIsNotNone(pool.host_contention_warning("paratera-5090", exclude_task="task-b"))
        self.assertIsNone(pool.host_contention_warning("local", exclude_task="task-b"))

        # Second live worker hits max_concurrent=2 -> third task blocked
        t2 = Mock()
        t2.is_alive.return_value = True
        workers["task-b"] = (t2, threading.Event())
        with self.assertRaises(ValueError):
            pool.ensure_can_dispatch("task-c")


if __name__ == "__main__":
    unittest.main()
