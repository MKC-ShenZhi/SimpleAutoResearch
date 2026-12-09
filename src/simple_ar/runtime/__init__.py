"""Runtime execution backend abstractions and self-contained application paths."""
from simple_ar.runtime.app_paths import AppPaths, resolve_app_paths
from simple_ar.runtime.backend import (
    BackendCapabilities,
    ExecutionBackend,
    GpuDeviceInfo,
    HostTelemetry,
    SyncSummary,
)
from simple_ar.runtime.local_backend import LocalExecutionBackend

__all__ = [
    "AppPaths",
    "BackendCapabilities",
    "ExecutionBackend",
    "GpuDeviceInfo",
    "HostTelemetry",
    "LocalExecutionBackend",
    "SyncSummary",
    "resolve_app_paths",
]
