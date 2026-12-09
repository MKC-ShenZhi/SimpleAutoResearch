"""Local and Linux-sandboxed implementation of ExecutionBackend."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable

from simple_ar.core.process import ProcessResult, ProcessSpec, run_process
from simple_ar.runtime.backend import (
    BackendCapabilities,
    GpuDeviceInfo,
    HostTelemetry,
    SyncSummary,
)


def parse_nvidia_smi_csv(stdout: str) -> tuple[GpuDeviceInfo, ...]:
    """Parse `nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits`."""
    devices: list[GpuDeviceInfo] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 4:
            continue

        def _num(token: str) -> float | None:
            try:
                return float(token)
            except ValueError:
                return None

        devices.append(
            GpuDeviceInfo(
                name=parts[0],
                utilization_pct=_num(parts[1]),
                memory_used_mb=_num(parts[2]),
                memory_total_mb=_num(parts[3]),
            )
        )
    return tuple(devices)


def _probe_local_gpus(timeout_sec: float = 2.0) -> tuple[GpuDeviceInfo, ...]:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return ()
    try:
        completed = subprocess.run(
            [
                nvidia_smi,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if completed.returncode != 0:
        return ()
    return parse_nvidia_smi_csv(completed.stdout)


class LocalExecutionBackend:
    """Default local host execution backend (delegates directly to core.process.run_process)."""

    def __init__(self, *, python: Path | None = None, sandbox: bool = False) -> None:
        self.kind = "linux_sandbox" if sandbox else "local"
        self.host_id = "local"
        self._python = python
        self._sandbox = sandbox

    def probe(self) -> BackendCapabilities:
        gpus = _probe_local_gpus()
        gpu_summary = ""
        if gpus:
            first = gpus[0]
            mem = f" {int(first.memory_total_mb // 1024)}GB" if first.memory_total_mb else ""
            gpu_summary = f"{first.name}{mem}" + (f" x{len(gpus)}" if len(gpus) > 1 else "")
        return BackendCapabilities(
            backend_kind=self.kind,
            host_id=self.host_id,
            platform=sys.platform,
            python_path=str(self._python or Path(sys.executable)),
            uv_available=shutil.which("uv") is not None,
            gpu_summary=gpu_summary,
            sandbox_available=sys.platform.startswith("linux"),
        )

    def run(
        self,
        spec: ProcessSpec,
        *,
        budget_ledger: Any = None,
        progress_callback: Callable[[float, str, str], None] | None = None,
    ) -> ProcessResult:
        return run_process(
            spec,
            budget_ledger=budget_ledger,
            progress_callback=progress_callback,
        )

    def telemetry(self) -> HostTelemetry:
        gpus = _probe_local_gpus()
        return HostTelemetry(
            host_id=self.host_id,
            status="online",
            platform=sys.platform,
            gpus=gpus,
        )

    def prepare_workspace(
        self,
        local_workspace: Path,
        *,
        exclude: tuple[str, ...] = (),
    ) -> SyncSummary:
        del local_workspace, exclude
        return SyncSummary(direction="noop")

    def collect_artifacts(
        self,
        local_workspace: Path,
        *,
        paths: tuple[str, ...] = (),
    ) -> SyncSummary:
        del local_workspace, paths
        return SyncSummary(direction="noop")
