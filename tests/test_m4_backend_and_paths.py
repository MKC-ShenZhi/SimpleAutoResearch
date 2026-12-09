"""Tests for v2.12 M4: ExecutionBackend protocol, LocalExecutionBackend, AppPaths, and module splits."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from simple_ar.core.budget import BudgetLedger
from simple_ar.core.process import ProcessResult, ProcessSpec
from simple_ar.runtime import (
    BackendCapabilities,
    ExecutionBackend,
    HostTelemetry,
    LocalExecutionBackend,
    SyncSummary,
    resolve_app_paths,
)
from simple_ar.runtime.local_backend import parse_nvidia_smi_csv
from simple_ar.tools.workspace import WorkspaceToolGateway


class _FakeBackend:
    """Minimal ExecutionBackend double to verify WorkspaceToolGateway DIP wiring."""

    def __init__(self) -> None:
        self.kind = "fake"
        self.host_id = "fake-host"
        self.calls: list[ProcessSpec] = []

    def probe(self) -> BackendCapabilities:
        return BackendCapabilities(backend_kind="fake", host_id="fake-host", platform="linux")

    def run(self, spec: ProcessSpec, *, budget_ledger=None, progress_callback=None) -> ProcessResult:
        self.calls.append(spec)
        from simple_ar.core.process import run_process

        return run_process(spec, budget_ledger=budget_ledger, progress_callback=progress_callback)

    def telemetry(self) -> HostTelemetry | None:
        return HostTelemetry(host_id="fake-host", status="online", platform="linux")

    def prepare_workspace(self, local_workspace: Path, *, exclude: tuple[str, ...] = ()) -> SyncSummary:
        return SyncSummary(direction="noop")

    def collect_artifacts(self, local_workspace: Path, *, paths: tuple[str, ...] = ()) -> SyncSummary:
        return SyncSummary(direction="noop")


class TestM4RuntimeAndSplits(unittest.TestCase):
    def test_local_backend_conforms_to_protocol(self) -> None:
        backend = LocalExecutionBackend()
        self.assertIsInstance(backend, ExecutionBackend)
        caps = backend.probe()
        self.assertEqual(caps.host_id, "local")
        self.assertEqual(caps.platform, sys.platform)
        self.assertEqual(backend.prepare_workspace(Path.cwd()).direction, "noop")
        self.assertEqual(backend.collect_artifacts(Path.cwd()).direction, "noop")
        tel = backend.telemetry()
        self.assertEqual(tel.status, "online")

    def test_parse_nvidia_smi_csv(self) -> None:
        sample = (
            "NVIDIA A100-SXM4-80GB, 83, 38100, 81920\n"
            "NVIDIA A100-SXM4-80GB, 12, 1024, 81920\n"
        )
        gpus = parse_nvidia_smi_csv(sample)
        self.assertEqual(len(gpus), 2)
        self.assertEqual(gpus[0].name, "NVIDIA A100-SXM4-80GB")
        self.assertEqual(gpus[0].utilization_pct, 83.0)
        self.assertEqual(gpus[0].memory_used_mb, 38100.0)
        self.assertEqual(gpus[0].memory_total_mb, 81920.0)

    def test_workspace_gateway_delegates_to_injected_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = BudgetLedger({"process_invocations": 5}, storage_path=root / "budget.json")
            fake = _FakeBackend()
            self.assertIsInstance(fake, ExecutionBackend)
            gw = WorkspaceToolGateway(root, {}, ledger, execution_backend=fake)
            res = gw.call(
                "run_process",
                {"argv": ["python", "-c", "print('m4-ok')"], "cwd": "workspace", "timeout_sec": 10},
                identity="m4-test-1",
            )
            self.assertEqual(res.status, "ok")
            self.assertEqual(len(fake.calls), 1)
            self.assertIn("m4-ok", res.data["stdout"])

    def test_app_paths_stay_inside_install_dir_never_appdata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / "MyInstall"
            paths = resolve_app_paths(install).ensure_dirs()
            self.assertEqual(paths.install_root, install.resolve())
            self.assertEqual(paths.data_dir, (install / "data").resolve())
            self.assertEqual(paths.config_dir, (install / "data" / "config").resolve())
            self.assertEqual(paths.webview_cache_dir, (install / "data" / "webview_cache").resolve())
            self.assertTrue(paths.config_dir.is_dir())
            self.assertTrue(paths.webview_cache_dir.is_dir())
            appdata = os.environ.get("APPDATA", "")
            if appdata:
                self.assertFalse(str(paths.data_dir).lower().startswith(appdata.lower()))

    def test_app_paths_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "custom_data"
            with patch.dict(os.environ, {"SIMPLE_AR_DATA_DIR": str(custom)}):
                paths = resolve_app_paths()
                self.assertEqual(paths.data_dir, custom.resolve())
                self.assertEqual(paths.config_dir, (custom / "config").resolve())


if __name__ == "__main__":
    unittest.main()
