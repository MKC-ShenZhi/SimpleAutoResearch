"""Tests for v2.12 M7 Wave 7A: declarative HTML themes and factual verification badges."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from simple_ar.core.artifacts import write_json
from simple_ar.report.html_export import HTML_THEMES, ReportExportError, export_html_report
from simple_ar.report.verification_badge import collect_verification_badges, render_badges_html


class TestM7AThemesAndBadges(unittest.TestCase):
    def test_all_four_html_themes_export_with_badges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "report.md").write_text("# Test Report\n\nResult is $x^2 + 1$.\n", encoding="utf-8")
            badges = [{"kind": "provenance", "tone": "emerald", "label": "3 项产物已哈希溯源"}]
            for theme in HTML_THEMES:
                out = Path(tmp) / f"out_{theme}"
                manifest = export_html_report(src, out, theme=theme, badges=badges, include_katex_cdn=False)
                self.assertEqual(manifest["theme"], theme)
                html_text = (out / "index.html").read_text(encoding="utf-8")
                self.assertIn("3 项产物已哈希溯源", html_text)
                self.assertIn("sar-verification-badges", html_text)

            with self.assertRaises(ReportExportError):
                export_html_report(src, Path(tmp) / "bad", theme="nonexistent")

    def test_verification_badges_are_strictly_factual_and_never_fabricated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Empty task -> zero badges (never claims review passed!)
            self.assertEqual(collect_verification_badges(root), [])
            self.assertEqual(render_badges_html([]), "")

            write_json(
                root / "tools" / "processes" / "p1" / "invocation.json",
                {"output_binding": {"outputs": {"workspace/metrics.json": "abc", "workspace/fig.png": "def"}}},
            )
            write_json(
                root / "attempts" / "v1" / "native_result.json",
                {"tool_name": "inspect_images", "status": "ok"},
            )
            write_json(
                root / "actions.json",
                {"config": {"execution_host": "paratera-5090"}},
            )
            badges = collect_verification_badges(root)
            kinds = {b["kind"] for b in badges}
            self.assertEqual(kinds, {"provenance", "vision", "compute"})
            self.assertNotIn("review", kinds)


if __name__ == "__main__":
    unittest.main()
