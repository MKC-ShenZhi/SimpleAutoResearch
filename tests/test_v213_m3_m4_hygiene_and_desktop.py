"""Unit tests for v2.13 M3 (schema/protocol hygiene) and M4 (desktop distribution & self-check)."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from simple_ar.core.schema_versions import (
    PROTOCOL_LABELS,
    PROTOCOL_WORK_LIFECYCLE,
    PROTOCOL_WORKING_CONTEXT,
    SCHEMA_REPORT_EXPORT_HTML,
    SCHEMA_SESSION_MANIFEST,
    describe_protocol,
)
from simple_ar.desktop import check_desktop_environment, main as desktop_main, resolve_desktop_roots


class M3SchemaHygieneTests(unittest.TestCase):
    def test_schema_versions_and_human_labels(self) -> None:
        self.assertEqual(SCHEMA_SESSION_MANIFEST, "session_manifest.v2")
        self.assertEqual(SCHEMA_REPORT_EXPORT_HTML, "report_export_html.v1")
        self.assertEqual(describe_protocol(PROTOCOL_WORKING_CONTEXT), "Working Context")
        self.assertEqual(describe_protocol(PROTOCOL_WORK_LIFECYCLE), "Integrated Research Lifecycle")
        self.assertEqual(describe_protocol("custom_feature.v3"), "Custom Feature")
        for key, label in PROTOCOL_LABELS.items():
            self.assertNotRegex(label, r"\.v\d+\b", f"Human label for {key} leaked version suffix")

    def test_desktop_ui_contains_no_internal_version_protocol_jargon(self) -> None:
        ui_src = Path(__file__).resolve().parent.parent / "desktop-ui" / "src"
        if not ui_src.is_dir():
            self.skipTest("desktop-ui source tree not present in this checkout")
        pattern = re.compile(r"\b(?:working|presented|integrated|operations|shared|economic|task)\.v\d+\b")
        leaks: list[str] = []
        for file in sorted(ui_src.rglob("*")):
            if not file.is_file():
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
            for hit in pattern.findall(text):
                leaks.append(f"{file.name}:{hit}")
        self.assertEqual(leaks, [], f"Internal protocol jargon leaked into desktop-ui: {leaks}")


class M4DesktopDistributionTests(unittest.TestCase):
    def test_resolve_desktop_roots_explicit_env_and_system_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proj = base / "my_project"
            # Explicit --project-root derives <project_root>/runs automatically
            p, t = resolve_desktop_roots(proj, None)
            self.assertEqual(p, proj.resolve())
            self.assertEqual(t, (proj / "runs").resolve())

            # Explicit --task-root is respected
            custom_runs = base / "custom_runs"
            p2, t2 = resolve_desktop_roots(proj, custom_runs)
            self.assertEqual(p2, proj.resolve())
            self.assertEqual(t2, custom_runs.resolve())

            # SIMPLE_AR_PROJECT_ROOT env fallback
            with patch.dict(os.environ, {"SIMPLE_AR_PROJECT_ROOT": str(proj)}):
                p3, t3 = resolve_desktop_roots(None, None)
                self.assertEqual(p3, proj.resolve())
                self.assertEqual(t3, (proj / "runs").resolve())

            # System directory cwd falls back safely to <home>/SimpleAutoResearch
            fake_home = base / "fake_home"
            sys_dir = Path(os.environ.get("SystemRoot", r"C:\Windows")) if os.name == "nt" else Path("/")
            with patch.dict(os.environ, {"SIMPLE_AR_PROJECT_ROOT": ""}):
                p4, t4 = resolve_desktop_roots(None, None, cwd=sys_dir, home=fake_home)
                self.assertEqual(p4, (fake_home / "SimpleAutoResearch").resolve())
                self.assertEqual(t4, (fake_home / "SimpleAutoResearch" / "runs").resolve())

    def test_desktop_check_end_to_end_serves_split_assets_and_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "workspace_proj"
            runs = proj / "runs"
            report = check_desktop_environment(proj, [], runs)
            self.assertEqual(report["status"], "ok")
            self.assertEqual(report["http_desktop_status"], 200)
            self.assertEqual(report["http_meta_status"], 200)
            self.assertTrue(report["icon_present"])
            chunks = report["js_chunks"]
            self.assertIsInstance(chunks, list)
            # Confirm Rollup code splitting emitted separate vendor/lazy chunks
            self.assertTrue(any(name.startswith("vendor-katex-") for name in chunks), chunks)
            self.assertTrue(any(name.startswith("SettingsView-") for name in chunks), chunks)
            self.assertTrue(any(name.startswith("ArtifactDrawer-") for name in chunks), chunks)

    def test_desktop_cli_check_flag_outputs_valid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                desktop_main(["--check", "--project-root", tmp])
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["status"], "ok")
            self.assertEqual(Path(parsed["task_root"]), (Path(tmp).resolve() / "runs"))


if __name__ == "__main__":
    unittest.main()
