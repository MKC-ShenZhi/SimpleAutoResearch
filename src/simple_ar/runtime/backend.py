"""ExecutionBackend protocol for decoupled local, sandboxed, and remote SSH execution."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from simple_ar.core.process import ProcessResult, ProcessSpec


@dataclass(frozen=True)
class GpuDeviceInfo:
    """Read-only snapshot of a single GPU device."""

    name: str
    memory_used_mb: float | None = None
    memory_total_mb: float | None = None
    utilization_pct: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HostTelemetry:
    """Read-only resource telemetry reported by an execution host."""

    host_id: str
    status: str  # "online" | "offline" | "degraded"
    platform: str
    gpus: tuple[GpuDeviceInfo, ...] = ()
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "host_id": self.host_id,
            "status": self.status,
            "platform": self.platform,
            "gpus": [gpu.to_dict() for gpu in self.gpus],
            "note": self.note,
        }


@dataclass(frozen=True)
class BackendCapabilities:
    """Probe result describing what an execution backend supports."""

    backend_kind: str  # "local" | "linux_sandbox" | "ssh"
    host_id: str
    platform: str
    python_path: str | None = None
    uv_available: bool = False
    gpu_summary: str = ""
    sandbox_available: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SyncSummary:
    """Result of workspace/artifact synchronization (no-op for local backends)."""

    direction: str  # "push" | "pull" | "noop"
    files_transferred: int = 0
    bytes_transferred: int = 0
    elapsed_sec: float = 0.0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class ExecutionBackend(Protocol):
    """Minimal, host-agnostic execution contract (DIP/OCP boundary)."""

    kind: str
    host_id: str

    def probe(self) -> BackendCapabilities:
        """Inspect host OS, interpreter, uv, and GPU availability."""
        ...

    def run(
        self,
        spec: ProcessSpec,
        *,
        budget_ledger: Any = None,
        progress_callback: Callable[[float, str, str], None] | None = None,
    ) -> ProcessResult:
        """Execute a bounded process specification and return its durable ProcessResult."""
        ...

    def telemetry(self) -> HostTelemetry | None:
        """Return a read-only resource snapshot, or None if unavailable."""
        ...

    def prepare_workspace(
        self,
        local_workspace: Path,
        *,
        exclude: tuple[str, ...] = (),
    ) -> SyncSummary:
        """Ensure the target execution environment has current inputs before running."""
        ...

    def collect_artifacts(
        self,
        local_workspace: Path,
        *,
        paths: tuple[str, ...] = (),
    ) -> SyncSummary:
        """Sync outputs/checkpoints back to the local workspace after running."""
        ...
