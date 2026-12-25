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

    def test_delete_profile_local_env_host_crud_and_public_data(self) -> None:
        import os
        from simple_ar.integrations.model_settings import delete_profile, save_profile
        from simple_ar.runtime.hosts import HostCatalog, delete_host, save_host
        from simple_ar.ui import public_data

        # public_data exposes *_env names while still redacting actual secrets
        redacted = public_data({"api_key_env": "MY_KEY_VAR", "password_env": "SSH_PW", "api_key": "sk-123456", "password": "secret"})
        self.assertEqual(redacted["api_key_env"], "MY_KEY_VAR")
        self.assertEqual(redacted["password_env"], "SSH_PW")
        self.assertEqual(redacted["api_key"], "[redacted]")
        self.assertEqual(redacted["password"], "[redacted]")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / ".env"
            models_path = root / "models.toml"
            raw = b""
            save_profile(
                models_path, raw,
                name="p1", endpoint="https://example.com/v1", model="m1",
                reference="TEST_SAR_KEY_1", key="sk-test-one", default=True, env_file=env_file,
            )
            self.assertEqual(os.environ.get("TEST_SAR_KEY_1"), "sk-test-one")
            self.assertIn("TEST_SAR_KEY_1=sk-test-one", env_file.read_text(encoding="utf-8"))

            raw, _ = read_settings(models_path)
            save_profile(
                models_path, raw,
                name="p2", endpoint="https://example.com/v1", model="m2",
                reference="TEST_SAR_KEY_2", key="sk-test-two", default=False, env_file=env_file,
            )
            raw, _ = read_settings(models_path)
            delete_profile(models_path, raw, name="p2")
            _, cat = read_settings(models_path)
            self.assertIsNotNone(cat)
            self.assertEqual(list(cat.profiles.keys()), ["p1"])

            hosts_path = root / "hosts.toml"
            save_host(
                hosts_path, host_id="gpu-box", host="10.0.0.1", port=2222, user="root",
                password_env="TEST_SAR_SSH_PW", password="pw-value-123", env_file=env_file,
            )
            self.assertNotIn("pw-value-123", hosts_path.read_text(encoding="utf-8"))
            self.assertEqual(os.environ.get("TEST_SAR_SSH_PW"), "pw-value-123")
            hc = HostCatalog.from_file(hosts_path)
            self.assertEqual(hc.get("gpu-box").port, 2222)
            delete_host(hosts_path, host_id="gpu-box")
            self.assertEqual(HostCatalog.from_file(hosts_path).host_ids(), [])
            os.environ.pop("TEST_SAR_KEY_1", None)
            os.environ.pop("TEST_SAR_KEY_2", None)
            os.environ.pop("TEST_SAR_SSH_PW", None)

    def test_html_export_supports_latex_tex_and_bibtex(self) -> None:
        from simple_ar.report.html_export import export_html_report

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "references.bib").write_text(
                '@article{smith2025, author={Alice Smith}, title={Agent Survey}, year={2025}, journal={ACM CSUR}}\n',
                encoding="utf-8",
            )
            (src / "survey.tex").write_text(
                "\\documentclass[sigconf]{acmart}\n\\title{LLM Research Agents}\n\\begin{document}\n"
                "\\begin{abstract}Short abstract.\\end{abstract}\n"
                "\\section{Intro}See \\cite{smith2025}.\n"
                "\\begin{tabular}{ll}\\toprule Method & Score \\\\ \\midrule A & 0.9 \\\\ \\bottomrule\\end{tabular}\n"
                "\\end{document}\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "out"
            export_html_report(src, out, body_name="survey.tex", include_katex_cdn=False)
            html_text = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("LLM Research Agents", html_text)
            self.assertIn("Alice Smith", html_text)
            self.assertIn("<table>", html_text)

    def test_normalize_tool_call_arguments_and_latex_image_targets(self) -> None:
        from simple_ar.core.payload_sanitize import normalize_tool_call_arguments
        from simple_ar.report.html_export import latex_image_targets

        self.assertEqual(normalize_tool_call_arguments('{"a": 1}}'), '{"a": 1}')
        self.assertEqual(normalize_tool_call_arguments('{"a": 1}'), '{"a": 1}')
        self.assertEqual(normalize_tool_call_arguments('{"broken'), '{"broken')

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (src / "sec.tex").write_text("\\includegraphics[width=0.9\\linewidth]{fig.pdf}\n", encoding="utf-8")
            targets = latex_image_targets("\\input{sec}\n", src)
            self.assertEqual(targets, ["fig.png"])


if __name__ == "__main__":
    unittest.main()
