"""Tests for v2.12 M6: Reproducible FigureBundle discovery, versioning, and revision feedback."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from simple_ar.core.artifacts import write_json
from simple_ar.report.figure_bundle import (
    build_figure_revision_feedback,
    discover_figure_bundles,
    read_figure_revision_bytes,
    snapshot_figure_revision,
)


class TestM6FigureBundle(unittest.TestCase):
    def test_discover_infers_generator_script_from_receipt_and_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()
            (ws / "plot_bench.py").write_text("plt.savefig('gpu_bench.png')\n", encoding="utf-8")
            (ws / "gpu_bench.png").write_bytes(b"\x89PNG\r\n\x1a\nv1-bytes")
            write_json(
                root / "tools" / "processes" / "p1" / "invocation.json",
                {
                    "argv": ["python", str(ws / "plot_bench.py")],
                    "output_binding": {"outputs": {"workspace/gpu_bench.png": "deadbeef"}},
                },
            )
            bundles = discover_figure_bundles(root)
            self.assertEqual(len(bundles), 1)
            self.assertEqual(bundles[0]["path"], "gpu_bench.png")
            self.assertEqual(bundles[0]["generator_script"], "plot_bench.py")
            self.assertEqual(bundles[0]["revisions"], [])

    def test_snapshot_revision_deduplicates_and_archives_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()
            fig = ws / "fig1.png"
            fig.write_bytes(b"png-v1")

            r1 = snapshot_figure_revision(root, "fig1.png", note="Initial overlap")
            self.assertEqual(r1["version"], 1)
            # Identical bytes do not create duplicate version
            r1_dup = snapshot_figure_revision(root, "fig1.png", note="Repeat")
            self.assertEqual(r1_dup["version"], 1)

            # Mutated bytes create v2
            fig.write_bytes(b"png-v2-fixed")
            r2 = snapshot_figure_revision(root, "fig1.png", note="Enlarged font")
            self.assertEqual(r2["version"], 2)

            path_v1, raw_v1 = read_figure_revision_bytes(root, "fig1.png", 1)
            self.assertEqual(path_v1.name, "v1.png")
            self.assertEqual(raw_v1, b"png-v1")

    def test_build_figure_revision_feedback_formats_regions_cleanly(self) -> None:
        text = build_figure_revision_feedback(
            "figures/fig1.png",
            generator_script="plot_fig1.py",
            items=[
                {"note": "Move legend top-right", "x": 0.12, "y": 0.08, "w": 0.25, "h": 0.15},
                {"note": "Increase axis font size"},
            ],
        )
        self.assertIn("workspace/figures/fig1.png", text)
        self.assertIn("workspace/plot_fig1.py", text)
        self.assertIn("Move legend top-right", text)
        self.assertIn("左上(12%, 8%)", text)
        self.assertIn("Increase axis font size", text)


if __name__ == "__main__":
    unittest.main()
