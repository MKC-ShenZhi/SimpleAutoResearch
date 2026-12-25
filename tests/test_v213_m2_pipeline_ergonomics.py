"""Unit tests for v2.13 M2: Native .tex PDF compilation, arXiv throttling, Pandoc hints, and process liveness."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from simple_ar.core.artifacts import write_json
from simple_ar.core.budget import BudgetLedger
from simple_ar.core.process import probe_process_liveness, reconcile_interrupted_process
from simple_ar.literature.arxiv_client import (
    ArxivRateLimitError,
    ArxivSearchClient,
    reset_rate_limit_circuit_for_tests,
)
from simple_ar.report.export import ReportExportError, _select_tex_engine, export_acm_report, export_tex_report
from simple_ar.tools.publication import PublicationToolGateway
from simple_ar.tools.workspace import WorkspaceToolGateway


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.slept.append(sec)
        self.now += sec


class TestV213M2PipelineErgonomics(unittest.TestCase):
    def tearDown(self) -> None:
        reset_rate_limit_circuit_for_tests()

    def test_2_1_native_tex_export_and_dual_format_delivery(self) -> None:
        self.assertEqual(_select_tex_engine(r"\documentclass{acmart}\begin{document}Hello\end{document}"), "pdflatex")
        self.assertEqual(_select_tex_engine(r"\usepackage{ctex}\begin{document}你好\end{document}"), "xelatex")
        self.assertEqual(_select_tex_engine(r"\documentclass{article}\begin{document}中文测试\end{document}"), "xelatex")

        with tempfile.TemporaryDirectory() as tmp:
            task_root = Path(tmp) / "task"
            ws_dir = task_root / "workspace"
            (ws_dir / "sections").mkdir(parents=True)
            (ws_dir / "figures").mkdir(parents=True)

            (ws_dir / "sections" / "intro.tex").write_text(
                "Calibration matters~\\cite{guo2017}.\n",
                encoding="utf-8",
            )
            (ws_dir / "references.bib").write_text(
                "@inproceedings{guo2017,author={Chuan Guo},title={On Calibration},year={2017}}\n",
                encoding="utf-8",
            )
            (ws_dir / "figures" / "fig1.pdf").write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\n")
            (ws_dir / "figures" / "fig1.png").write_bytes(
                b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            )
            (ws_dir / "survey.tex").write_text(
                r"""\documentclass[sigconf,nonacm]{acmart}
\begin{document}
\title{Mini Survey}
\maketitle
\section{Intro}
\input{sections/intro}
\includegraphics{figures/fig1.pdf}
\bibliographystyle{ACM-Reference-Format}
\bibliography{references}
\end{document}
""",
                encoding="utf-8",
            )

            seen_cmds: list[list[str]] = []

            def fake_runner(argv, *, cwd, text=None, timeout=60, env=None):
                seen_cmds.append(list(argv))
                if Path(argv[0]).name.startswith("pdflatex"):
                    (Path(cwd) / "main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
                    (Path(cwd) / "main.log").write_text("Output written on main.pdf (2 pages).\n", encoding="utf-8")
                return "ok"

            # Direct export_tex_report test (works with zero Pandoc!)
            out_direct = Path(tmp) / "out_direct"
            with patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name in {"pdflatex", "bibtex"} else None):
                mf = export_tex_report(ws_dir, out_direct, body_name="survey.tex", compile_pdf=True, runner=fake_runner)
            self.assertTrue(mf["compiled"])
            self.assertEqual(mf["format"], "latex-source")
            self.assertEqual(mf["engine"], "pdflatex")
            self.assertTrue((out_direct / "main.pdf").is_file())
            self.assertTrue((out_direct / "sections" / "intro.tex").is_file())
            self.assertTrue((out_direct / "figures" / "fig1.pdf").is_file())
            self.assertIn("bibtex", [Path(c[0]).name for c in seen_cmds])

            # Through PublicationToolGateway: reject layout on .tex, then export BOTH PDF + HTML and verify dual delivery
            ws = WorkspaceToolGateway(task_root, {}, None)
            pub = PublicationToolGateway(
                task_root,
                ws,
                None,
                asset_protocol="consumed.v3",
                work_lifecycle="integrated.v3",
            )
            bad_res = pub.call(
                "export_report",
                {"markdown": "survey.tex", "layout": "acm", "compile_pdf": True},
                identity="exp-tex-bad",
            )
            self.assertEqual(bad_res.status, "error")
            self.assertIn("omit layout and template", bad_res.error)

            with patch("shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name in {"pdflatex", "bibtex"} else None):
                with patch("simple_ar.tools.publication.run_process") as mock_rp:
                    def _fake_proc(spec, **kwargs):
                        if Path(spec.argv[0]).name.startswith("pdflatex"):
                            (spec.cwd / "main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
                            (spec.cwd / "main.log").write_text("Output written on main.pdf (2 pages).\n", encoding="utf-8")
                        if spec.output_dir:
                            spec.output_dir.mkdir(parents=True, exist_ok=True)
                            (spec.output_dir / "stdout.log").write_text("ok", encoding="utf-8")
                        class _R:
                            returncode = 0
                            stop_reason = None
                            record = {"streams": {"stdout": {"log_bytes_discarded": 0}, "stderr": {"log_bytes_discarded": 0}}}
                        return _R()
                    mock_rp.side_effect = _fake_proc
                    pdf_res = pub.call(
                        "export_report",
                        {"markdown": "survey.tex", "compile_pdf": True},
                        identity="exp-tex-pdf",
                    )
            self.assertEqual(pdf_res.status, "ok", pdf_res.error)
            self.assertTrue(pdf_res.data["manifest"]["compiled"])

            html_res = pub.call(
                "export_report",
                {"markdown": "survey.tex", "format": "html", "theme": "academic_paper"},
                identity="exp-tex-html",
            )
            self.assertEqual(html_res.status, "ok", html_res.error)

            obs = [pdf_res.model_dump(), html_res.model_dump()]
            pdf_public = [
                f"publications/exp-tex-pdf/{p}" for p in pdf_res.data["manifest"]["public_artifacts"]
            ]
            delivered = [
                "survey.tex",
                "references.bib",
                "sections/intro.tex",
                "figures/fig1.pdf",
                *pdf_public,
                "publications/exp-tex-html/index.html",
                "publications/exp-tex-html/export.json",
            ]
            verified = pub.check_requested_delivery(
                obs,
                delivered,
                formats=["pdf", "tex", "html"],
                manuscript="survey.tex",
            )
            self.assertIn((ws_dir / "publications/exp-tex-pdf/main.pdf").resolve(), verified)
            self.assertIn((ws_dir / "publications/exp-tex-html/index.html").resolve(), verified)

            # Mutating an \input{} companion file MUST invalidate the bound export!
            (ws_dir / "sections" / "intro.tex").write_text("Tampered section!\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                pub.check_requested_delivery(
                    obs,
                    delivered,
                    formats=["pdf", "tex", "html"],
                    manuscript="survey.tex",
                )

    def test_2_2_arxiv_process_wide_throttle_and_fallback_hint(self) -> None:
        reset_rate_limit_circuit_for_tests()
        clock = _FakeClock(start=50.0)
        c1 = ArxivSearchClient(min_interval_sec=3.0, clock=clock, sleeper=clock.sleep)
        c2 = ArxivSearchClient(min_interval_sec=3.0, clock=clock, sleeper=clock.sleep)

        with patch.object(c1._client, "results", return_value=[]):
            c1.search("probability calibration")
        self.assertEqual(clock.slept, [])

        # Second call on a DIFFERENT client instance 0.5s later must wait 2.5s!
        clock.now += 0.5
        with patch.object(c2._client, "results", return_value=[]):
            c2.search("uncertainty quantification")
        self.assertEqual(len(clock.slept), 1)
        self.assertAlmostEqual(clock.slept[0], 2.5, places=3)

        # Simulated HTTP 429 must include clear cross-provider fallback hint
        clock.now += 5.0
        with patch.object(c2._client, "results", side_effect=RuntimeError("HTTP 429 Too Many Requests")):
            with self.assertRaises(ArxivRateLimitError) as ctx:
                c2.search("deep ensembles")
        self.assertIn("openalex", str(ctx.exception).lower())
        self.assertIn("crossref", str(ctx.exception).lower())

        # Circuit breaker open message must also advise fallback
        with self.assertRaises(ArxivRateLimitError) as ctx2:
            c1.search("deep ensembles")
        self.assertIn("openalex", str(ctx2.exception).lower())

    def test_2_3_missing_pandoc_hint_and_process_liveness_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "report.md").write_text("# Title\nBody\n", encoding="utf-8")
            with patch("shutil.which", return_value=None):
                with self.assertRaises(ReportExportError) as ctx:
                    export_acm_report(src, Path(tmp) / "out", body_name="report.md")
            msg = str(ctx.exception)
            self.assertIn("format='html'", msg)
            self.assertIn(".tex", msg)

        # Local PID liveness probe: current process PID is alive; bogus high PID is dead
        live_probe = probe_process_liveness({"pid": os.getpid()})
        self.assertTrue(live_probe["alive"])
        self.assertEqual(live_probe["kind"], "local_pid")

        dead_probe = probe_process_liveness({"pid": 999_999_991})
        self.assertFalse(dead_probe["alive"])

        # reconcile_interrupted_process refuses live PID unless force=True
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = BudgetLedger({"process_invocations": 5, "process_wall_seconds": 100.0}, storage_path=root / "budget_ledger.json")
            ledger.reserve("process-inv-live", {"process_invocations": 1, "process_wall_seconds": 30.0}, purpose="local_process", attempt_id="a1")
            receipt = root / "invocation.json"
            write_json(receipt, {
                "schema_version": "process_invocation.v1",
                "invocation_id": "inv-live",
                "status": "running",
                "pid": os.getpid(),
                "timeout_sec": 30.0,
                "started_at": "2026-12-25T09:00:00+00:00",
            })
            with self.assertRaises(RuntimeError) as ctx:
                reconcile_interrupted_process(receipt, ledger, force=False)
            self.assertIn("still be running", str(ctx.exception))

            # Explicit force=True reconciles cleanly and settles ledger
            rec = reconcile_interrupted_process(receipt, ledger, force=True)
            self.assertEqual(rec["status"], "stopped")
            self.assertEqual(ledger.remaining("process_invocations"), 4)

        # Remote SSH liveness probe uses session_channel and handles raw bytes stdout
        from contextlib import contextmanager

        class _FakeChan:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload
                self.cmds: list[str] = []

            def settimeout(self, t: float) -> None:
                pass

            def exec_command(self, cmd: str) -> None:
                self.cmds.append(cmd)

            def makefile(self, mode: str):
                import io
                return io.BytesIO(self._payload)

        class _FakePool:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload

            @contextmanager
            def session_channel(self, host):
                yield _FakeChan(self._payload)

        class _FakeCatalog:
            def get(self, name: str):
                return object()

        with patch("simple_ar.runtime.hosts.HostCatalog.discover", return_value=_FakeCatalog()):
            with patch("simple_ar.runtime.ssh_pool.default_ssh_pool", return_value=_FakePool(b"ALIVE\n")):
                r_alive = probe_process_liveness(
                    {"remote_host": "paratera-5090", "remote_pid": 4242},
                    project_root=Path("."),
                )
            with patch("simple_ar.runtime.ssh_pool.default_ssh_pool", return_value=_FakePool(b"DEAD\n")):
                r_dead = probe_process_liveness(
                    {"remote_host": "paratera-5090", "remote_pid": 4242},
                    project_root=Path("."),
                )
        self.assertTrue(r_alive["alive"])
        self.assertEqual(r_alive["kind"], "remote_ssh")
        self.assertFalse(r_dead["alive"])

    def test_2_4_high_dpi_figure_auto_downsampled_in_transit_preserving_original_sha(self) -> None:
        from PIL import Image
        from simple_ar.integrations.llm import MAX_VISION_PIXELS
        from simple_ar.reviewing.visual import run_visual_review

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hi_dpi = root / "fig_300dpi.png"
            # 3000 x 2000 = 6,000,000 pixels > MAX_VISION_PIXELS (4,194,304)
            Image.new("RGB", (3000, 2000), color=(40, 90, 160)).save(hi_dpi, format="PNG")
            orig_bytes = hi_dpi.read_bytes()

            sent_dims: list[tuple[int, int]] = []

            class _FakeVisionClient:
                def connection_binding(self):
                    return {"profile": "fake-vision"}

                def effective_output_limit(self):
                    return 1024

                def ask_json(self, system, user, *, label, max_output_tokens, image_paths=()):
                    for p in image_paths:
                        with Image.open(p) as im:
                            sent_dims.append((im.width, im.height))
                            assert im.width * im.height <= MAX_VISION_PIXELS
                    return {"findings": []}

            out_dir = root / "review_out"
            report = run_visual_review(
                client=_FakeVisionClient(),
                image_paths=(hi_dpi,),
                goal="Check 300 DPI plot legibility",
                output_dir=out_dir,
            )
            # Sent image was cleanly downsampled under MAX_VISION_PIXELS
            self.assertEqual(len(sent_dims), 1)
            self.assertLessEqual(sent_dims[0][0] * sent_dims[0][1], MAX_VISION_PIXELS)
            # Original disk figure and saved provenance snapshot remain untouched and byte-identical
            self.assertEqual(hi_dpi.read_bytes(), orig_bytes)
            self.assertEqual((out_dir / "source-0.png").read_bytes(), orig_bytes)
            # Metadata honestly discloses transport resizing
            resized_meta = report["metadata"].get("vlm_transport_resized")
            self.assertIsNotNone(resized_meta)
            self.assertEqual(resized_meta[0]["original_size"], [3000, 2000])


if __name__ == "__main__":
    unittest.main()
