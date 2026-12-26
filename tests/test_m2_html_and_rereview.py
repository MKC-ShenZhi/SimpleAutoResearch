"""Unit tests for v2.12 Milestone 2: pure-Python academic HTML export and incremental re-review dedup."""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from simple_ar.report.export import ReportExportError
from simple_ar.report.html_export import export_html_report
from simple_ar.tools.publication import ExportRequest, PublicationToolGateway
from simple_ar.tools.workspace import WorkspaceToolGateway


_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class M2HtmlExportTests(unittest.TestCase):
    def test_export_html_report_embeds_images_tables_and_math_without_pandoc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            out = Path(tmp) / "out"
            (src / "figures").mkdir(parents=True)
            (src / "figures" / "curve.png").write_bytes(_TINY_PNG)
            (src / "report.md").write_text(
                "# Empirical Study\n\n"
                "Inline math $x^2 + y^2 = z^2$ and **bold** text.\n\n"
                "$$\n\\mathcal{L} = \\sum_i \\ell_i\n$$\n\n"
                "| Method | Score |\n|---|---:|\n| Full | 0.91 |\n\n"
                "![Training curve](figures/curve.png)\n",
                encoding="utf-8",
            )
            manifest = export_html_report(src, out, include_katex_cdn=False)
            self.assertEqual(manifest["status"], "exported")
            self.assertEqual(manifest["format"], "html")
            self.assertFalse(manifest["compiled"])
            self.assertEqual(manifest["embedded_images"], ["figures/curve.png"])

            html_text = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn("<title>Empirical Study</title>", html_text)
            self.assertIn("data:image/png;base64,", html_text)
            self.assertIn("<figcaption>Training curve</figcaption>", html_text)
            self.assertIn("<table><thead><tr><th>Method</th><th>Score</th></tr></thead>", html_text)
            self.assertIn("$x^2 + y^2 = z^2$", html_text)
            self.assertIn("\\mathcal{L} = \\sum_i \\ell_i", html_text)
            self.assertIn("@media print", html_text)

    def test_export_html_rejects_out_of_scope_image_and_pdf_only_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (Path(tmp) / "outside.png").write_bytes(_TINY_PNG)
            (src / "report.md").write_text("![](../outside.png)\n", encoding="utf-8")
            with self.assertRaises(ReportExportError):
                export_html_report(src, Path(tmp) / "out")

        with self.assertRaises(ValueError):
            ExportRequest.model_validate({"markdown": "report.md", "format": "html", "render_preview": True})
        with self.assertRaises(ValueError):
            ExportRequest.model_validate({"markdown": "report.md", "format": "html", "layout": "article"})

    def test_publication_gateway_html_export_and_never_satisfies_pdf_obligation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "task"
            root.mkdir()
            workspace = WorkspaceToolGateway(root, {}, None)
            (workspace.workspace / "figs").mkdir()
            (workspace.workspace / "figs" / "plot.png").write_bytes(_TINY_PNG)
            (workspace.workspace / "report.md").write_text(
                "# Report\n\n![Plot](figs/plot.png)\n", encoding="utf-8"
            )
            gateway = PublicationToolGateway(root, workspace, None, owned_execution=True)
            args = {"markdown": "report.md", "format": "html", "compile_pdf": False}
            result = gateway.call("export_report", args, identity="html-exp-1")
            self.assertEqual(result.status, "ok", result.error)
            self.assertEqual(result.data["manifest"]["format"], "html")
            self.assertFalse(result.data["manifest"]["compiled"])
            self.assertTrue((workspace.workspace / "publications/html-exp-1/index.html").is_file())

            # An explicit PDF obligation MUST reject format="html".
            with self.assertRaisesRegex(ValueError, "PDF obligation"):
                gateway.check_report_delivery(
                    [],
                    None,
                    [],
                    formats=["pdf"],
                    manuscript="report.md",
                    proposed=args,
                )


class M2IncrementalReviewDedupTests(unittest.TestCase):
    def test_incremental_rereview_marks_unchanged_artifacts_and_guides_prompt(self) -> None:
        from simple_ar.tools.inspection import InspectionToolGateway
        from simple_ar.tools.inspection_contracts import InspectionRequest, _WORK_MATERIAL_POLICIES
        from simple_ar.tools.specs import GOAL_WORK_METHOD

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "task"
            root.mkdir()
            workspace = WorkspaceToolGateway(root, {}, None)
            p_changed = str((workspace.workspace / "report.md").resolve())
            p_unchanged = str((workspace.workspace / "metrics.json").resolve())
            p_added = str((workspace.workspace / "fig2.png").resolve())
            mat_policy = sorted(_WORK_MATERIAL_POLICIES)[0]

            gw = InspectionToolGateway(
                root,
                workspace,
                lambda _purpose: None,
                protocol="subjects.v3",
                coverage_policy="offered.v2",
                work_method=GOAL_WORK_METHOD,
                work_lifecycle="integrated.v3",
                material_policy=mat_policy,
                execution_protocol="shared.v2",
            )
            saved = {
                "identity": "rev-2",
                "prior_required": [{"concern": "Fix table 1"}],
                "execution_protocol": "shared.v2",
                "inspection_material_policy": mat_policy,
                "coverage_policy": "offered.v2",
                "delivery_context": {
                    "schema_version": "delivery_review.v3",
                    "scope_policy": "applicable.v1",
                    "purpose": "delivery",
                    "claim": {"summary": "Updated report"},
                    "artifacts": {
                        p_changed: "a" * 64,
                        p_unchanged: "b" * 64,
                        p_added: "c" * 64,
                    },
                },
                "revision_sources": [p_changed],
                "introduced_artifacts": [p_added],
                "removed_artifacts": [],
                "targets": [],
                "evidence": [],
            }
            req = InspectionRequest(goal="Re-review delivery", targets=["report.md"])
            view = gw._view(saved, req)
            rev = view["proposed_delivery"]["revision"]
            self.assertEqual(
                rev["unchanged_since_prior_review"],
                [{"artifact": "workspace/metrics.json", "sha256_prefix": "b" * 12}],
            )
            self.assertIn("unchanged_since_prior_review", rev["scope"])
            self.assertIn("avoid repeating environment/version probes", rev["scope"])

            sys_prompt = gw._system(saved)
            self.assertIn("incremental re-review", sys_prompt)
            self.assertIn("unchanged_since_prior_review", sys_prompt)
            self.assertIn("ONE consolidated script", sys_prompt)
            self.assertIn("at most 4 tool rounds", sys_prompt)

            # First-round review (no revision_sources) must NOT inject re-review guidance.
            saved_first = {k: v for k, v in saved.items() if k != "revision_sources"}
            first_prompt = gw._system(saved_first)
            self.assertNotIn("incremental re-review", first_prompt)
            self.assertIn("at most 8 tool rounds", first_prompt)
            self.assertEqual(gw._review_round_limit(saved_first), 8)
            self.assertEqual(gw._review_round_limit(saved), 4)

    def test_bounded_review_rounds_enforce_force_close(self) -> None:
        from unittest.mock import patch
        from simple_ar.tools.inspection import InspectionToolGateway
        from simple_ar.tools.inspection_contracts import InspectionRequest, _WORK_MATERIAL_POLICIES
        from simple_ar.tools.specs import GOAL_WORK_METHOD

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "task"
            root.mkdir()
            workspace = WorkspaceToolGateway(root, {}, None)
            mat_policy = sorted(_WORK_MATERIAL_POLICIES)[0]
            gw = InspectionToolGateway(
                root,
                workspace,
                lambda _purpose: None,
                protocol="subjects.v3",
                coverage_policy="offered.v2",
                work_method=GOAL_WORK_METHOD,
                work_lifecycle="integrated.v3",
                material_policy=mat_policy,
                execution_protocol="shared.v2",
            )
            req = InspectionRequest(goal="Review delivery", targets=["report.md"])
            base_saved = {
                "identity": "rev-cap",
                "prior_required": [],
                "execution_protocol": "shared.v2",
                "inspection_material_policy": mat_policy,
                "coverage_policy": "offered.v2",
                "targets": [],
                "evidence": [],
                "source_rounds": {},
            }
            captured: list[bool] = []

            class _FakeConversation:
                def __init__(self, _client):
                    pass

                def prepare(self, _project, **kwargs):
                    captured.append(bool(kwargs.get("force_close")))
                    return SimpleNamespace(force_close=kwargs.get("force_close"))

            client = SimpleNamespace(_settings=SimpleNamespace(context_input_tokens=128000))
            with patch("simple_ar.app.professional_conversation.ProfessionalConversation", _FakeConversation):
                # Initial review: round 7 (<8) keeps tools open; round 8 forces close
                gw._prepare_conversation_round(
                    base_saved, req, [], [], {"type": "function"}, {"role": "user", "content": "close"},
                    client, 7, [65536],
                )
                gw._prepare_conversation_round(
                    base_saved, req, [], [], {"type": "function"}, {"role": "user", "content": "close"},
                    client, 8, [65536],
                )
                # Incremental re-review: round 3 (<4) keeps tools open; round 4 forces close
                re_saved = {**base_saved, "revision_sources": ["report.md"]}
                gw._prepare_conversation_round(
                    re_saved, req, [], [], {"type": "function"}, {"role": "user", "content": "close"},
                    client, 3, [65536],
                )
                gw._prepare_conversation_round(
                    re_saved, req, [], [], {"type": "function"}, {"role": "user", "content": "close"},
                    client, 4, [65536],
                )
            self.assertEqual(captured, [False, True, False, True])

    def test_latex_cross_references_and_modern_html_typography(self) -> None:
        from simple_ar.report.html_export import export_html_report

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            out = Path(tmp) / "out"
            src.mkdir()
            (src / "paper.tex").write_text(
                r"""\documentclass{article}
\title{Cross-Ref Test\\Second Line}
\begin{document}
\section{Introduction}\label{sec:intro}
See Section~\ref{sec:method}, \autoref{tab:results}, and Eq.~\eqref{eq:loss}.
As Guo et al.\ note, ``modern nets''---unlike 1990--2000 baselines---gain $5\%$ accuracy (5\% overall).
\section{Method}\label{sec:method}
\begin{equation}\label{eq:loss}
L = x^2
\end{equation}
\begin{table}
\label{tab:results}
\begin{tabular}{ll}
Metric & Value \\
Acc & 0.8972 \\
\end{tabular}
\end{table}
\end{document}
""",
                encoding="utf-8",
            )
            manifest = export_html_report(src, out, body_name="paper.tex")
            md = (out / "source.md").read_text(encoding="utf-8")
            html_out = (out / "index.html").read_text(encoding="utf-8")
            self.assertEqual(manifest["title"], "Cross-Ref Test Second Line")
            self.assertNotIn(r"\ref{", md)
            self.assertNotIn(r"\eqref{", md)
            self.assertNotIn(r"\autoref{", md)
            self.assertIn("Section 2", md)
            self.assertIn("Table 1", md)
            self.assertIn("(1)", md)
            self.assertIn('class="table-wrap"', html_out)
            self.assertIn("lining-nums tabular-nums", html_out)
            self.assertNotIn('"Georgia"', html_out)
            self.assertNotIn(r"\begin{equation}", html_out)
            self.assertNotIn(r"\end{equation}", html_out)
            self.assertIn('class="math-block"', html_out)
            self.assertIn("L = x^2", html_out)
            self.assertNotIn("et al.\\ ", html_out)
            self.assertNotIn("<code>modern nets</code>", html_out)
            self.assertIn("\u201cmodern nets\u201d\u2014unlike 1990\u20132000", html_out)
            self.assertIn(r"$5\%$", html_out)
            self.assertIn("(5% overall)", html_out)

    def test_acmart_description_and_acks_macros_strip_cleanly_in_html(self) -> None:
        from simple_ar.report.html_export import export_html_report

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            out = Path(tmp) / "out"
            (src / "figures").mkdir(parents=True)
            (src / "figures" / "fig1.png").write_bytes(_TINY_PNG)
            (src / "paper.tex").write_text(
                r"""\documentclass[sigconf,nonacm]{acmart}
\title{ACM Accessibility Cleanup}
\acmSubmissionID{1234}
\acmPrice{15.00}
\begin{document}
\shortauthors{Smith et al.}
\maketitle
\begin{abstract}
Compact abstract.
\end{abstract}
\section{Results}
\begin{figure}[t]
\centering
\includegraphics[width=\linewidth]{figures/fig1.png}
\caption{Performance comparison across regularization penalties.}
\Description{Two-panel figure comparing L1, L2, and ElasticNet RMSE and sparsity.}
\label{fig:perf}
\end{figure}
\begin{acks}
We thank the reviewers for helpful comments.
\end{acks}
\end{document}
""",
                encoding="utf-8",
            )
            export_html_report(src, out, body_name="paper.tex", include_katex_cdn=False)
            html_out = (out / "index.html").read_text(encoding="utf-8")
            self.assertNotIn(r"\Description", html_out)
            self.assertNotIn("Two-panel figure comparing L1, L2", html_out)
            self.assertNotIn(r"\shortauthors", html_out)
            self.assertNotIn(r"\acmSubmissionID", html_out)
            self.assertNotIn(r"\begin{acks}", html_out)
            self.assertIn("Performance comparison across regularization penalties.", html_out)
            self.assertIn("Acknowledgments", html_out)
            self.assertIn("We thank the reviewers for helpful comments.", html_out)

    def test_latex_image_targets_prefer_raster_toggle(self) -> None:
        from simple_ar.report.html_export import latex_image_targets

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "figs").mkdir()
            (src / "figs" / "plot.pdf").write_bytes(b"%PDF-1.4\n")
            (src / "figs" / "plot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            tex = r"\includegraphics{figs/plot.pdf}"
            self.assertEqual(latex_image_targets(tex, src, prefer_raster=True), ["figs/plot.png"])
            self.assertEqual(latex_image_targets(tex, src, prefer_raster=False), ["figs/plot.pdf"])

    def test_publication_request_html_theme_and_dual_format_delivery(self) -> None:
        from pydantic import ValidationError
        from simple_ar.core.capabilities import ArtifactStore
        from simple_ar.tools.publication import PublicationRequest, PublicationToolGateway
        from simple_ar.tools.workspace import WorkspaceToolGateway

        # 1. theme schema validation
        req_html = PublicationRequest(markdown="report.md", format="html", theme="technical_report")
        self.assertEqual(req_html.theme, "technical_report")
        with self.assertRaises(ValidationError):
            PublicationRequest(markdown="report.md", theme="technical_report")

        # 2. Dual-format delivery (PDF + HTML of the same current manuscript) + default compile_pdf=True on HTML
        with tempfile.TemporaryDirectory() as tmp:
            task_root = Path(tmp) / "task"
            ws_dir = task_root / "workspace"
            ws_dir.mkdir(parents=True)
            (ws_dir / "report.md").write_text("# Dual Report\n\nMeasured value: 0.912.\n", encoding="utf-8")

            ws = WorkspaceToolGateway(task_root, {}, None)
            pub = PublicationToolGateway(task_root, ws, None, work_lifecycle="integrated.v3")

            # Export HTML omitting compile_pdf (defaults to True) + explicit theme='engineering_rfc'
            html_res = pub.call(
                "export_report",
                {"markdown": "report.md", "format": "html", "theme": "engineering_rfc"},
                identity="exp-html-1",
            )
            self.assertEqual(html_res.status, "ok", html_res.error)
            html_index = ws_dir / "publications" / "exp-html-1" / "index.html"
            self.assertTrue(html_index.is_file())
            self.assertEqual(html_res.data["manifest"]["theme"], "engineering_rfc")

            # Single-format HTML delivery passes _bound_publication even though compile_pdf defaulted to True
            obs = [html_res.model_dump()]
            verified_html = pub.check_requested_delivery(
                obs,
                ["report.md", "publications/exp-html-1/index.html", "publications/exp-html-1/export.json"],
                formats=["html"],
                manuscript="report.md",
            )
            self.assertIn(html_index.resolve(), verified_html)

            # Byte-identical HTML copy in workspace root also satisfies HTML delivery
            (ws_dir / "report.html").write_bytes(html_index.read_bytes())
            verified_copy = pub.check_requested_delivery(
                obs,
                ["report.md", "report.html"],
                formats=["html"],
                manuscript="report.md",
            )
            self.assertIn((ws_dir / "report.html").resolve(), verified_copy)

            # HTML alone must NEVER satisfy a PDF requirement
            with self.assertRaises(ValueError):
                pub.check_requested_delivery(
                    obs,
                    ["report.md", "publications/exp-html-1/index.html"],
                    formats=["pdf", "html"],
                    manuscript="report.md",
                )

            # Synthesize a valid byte-bound compiled PDF publication for the same report.md
            pdf_proj = ws_dir / "publications" / "exp-pdf-1"
            pdf_proj.mkdir(parents=True)
            (pdf_proj / "main.pdf").write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\n")
            (pdf_proj / "main.tex").write_text("\\documentclass{article}\\begin{document}Hi\\end{document}\n", encoding="utf-8")
            (pdf_proj / "source.md").write_text("# Dual Report\n\nMeasured value: 0.912.\n", encoding="utf-8")
            import hashlib
            md_sha = hashlib.sha256((ws_dir / "report.md").read_bytes()).hexdigest()
            pdf_manifest = {
                "status": "compiled",
                "compiled": True,
                "format": "latex",
                "consumed_inputs": {
                    "report.md": md_sha,
                    "references.bib": None,
                    "figures/figures_manifest.json": None,
                },
            }
            ArtifactStore(pdf_proj).write_json("export.json", pdf_manifest)
            pdf_hashes = ws.artifact_hashes([
                "publications/exp-pdf-1/main.pdf",
                "publications/exp-pdf-1/main.tex",
                "publications/exp-pdf-1/source.md",
                "publications/exp-pdf-1/export.json",
            ])
            pdf_owner = ArtifactStore(task_root / "tools" / "publications" / "exp-pdf-1")
            pdf_saved = {
                "markdown": "report.md",
                "title": "",
                "compile_pdf": True,
                "inputs": {
                    "report.md": md_sha,
                    "references.bib": None,
                    "figures/figures_manifest.json": None,
                },
                "image_binding_version": 2,
                "output_binding_version": 1,
                "technical_rendering": "natural",
                "consumer_contract": "publication_bytes.v1",
            }
            pdf_result = {
                "project": "workspace/publications/exp-pdf-1",
                "manifest": pdf_manifest,
                "artifact_sha256": pdf_hashes,
                "consumer_contract": "publication_bytes.v1",
            }
            pdf_owner.write_json("request.json", pdf_saved)
            pdf_owner.write_json("result.json", pdf_result)
            obs.append({
                "tool_name": "export_report",
                "status": "ok",
                "data": pdf_result,
            })

            verified_dual = pub.check_requested_delivery(
                obs,
                [
                    "report.md",
                    "publications/exp-pdf-1/main.pdf",
                    "publications/exp-pdf-1/main.tex",
                    "publications/exp-pdf-1/source.md",
                    "publications/exp-pdf-1/export.json",
                    "publications/exp-html-1/index.html",
                    "publications/exp-html-1/export.json",
                ],
                formats=["pdf", "html"],
                manuscript="report.md",
            )
            self.assertIn((pdf_proj / "main.pdf").resolve(), verified_dual)
            self.assertIn(html_index.resolve(), verified_dual)

            # Mutating report.md after export must invalidate dual-format delivery
            (ws_dir / "report.md").write_text("# Dual Report\n\nTampered value: 0.999.\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                pub.check_requested_delivery(
                    obs,
                    [
                        "report.md",
                        "publications/exp-pdf-1/main.pdf",
                        "publications/exp-html-1/index.html",
                    ],
                    formats=["pdf", "html"],
                    manuscript="report.md",
                )


if __name__ == "__main__":
    unittest.main()
