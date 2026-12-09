"""Self-contained application path resolution (zero %APPDATA% / C-drive scatter).

All mutable client state (model/host configs, WebView2 browser cache, default
workspace) lives under `<install_root>/data/` (or an explicit `SIMPLE_AR_DATA_DIR`
override), never silently polluting OS user profile directories.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys


@dataclass(frozen=True)
class AppPaths:
    """Resolved self-contained directory layout for desktop/CLI client state."""

    install_root: Path
    data_dir: Path
    config_dir: Path
    webview_cache_dir: Path
    default_workspace_dir: Path
    portable: bool

    def ensure_dirs(self) -> "AppPaths":
        """Create self-contained config and cache directories on demand."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.webview_cache_dir.mkdir(parents=True, exist_ok=True)
        return self


def resolve_app_paths(base_dir: Path | None = None) -> AppPaths:
    """Resolve self-contained application paths under the install/project root.

    Resolution priority:
    1. Explicit `base_dir` argument -> `<base_dir>/data/`
    2. `SIMPLE_AR_DATA_DIR` environment variable -> that exact directory
    3. Frozen executable (`sys.frozen`) -> `<exe_dir>/data/`
    4. Source checkout / CLI invocation -> `<cwd_or_project>/data/` (portable)
    """
    env_override = os.environ.get("SIMPLE_AR_DATA_DIR", "").strip()
    if base_dir is not None:
        install_root = base_dir.expanduser().resolve()
        data_dir = install_root / "data"
        portable = True
    elif env_override:
        data_dir = Path(env_override).expanduser().resolve()
        install_root = data_dir.parent
        portable = True
    elif getattr(sys, "frozen", False):
        install_root = Path(sys.executable).resolve().parent
        data_dir = install_root / "data"
        portable = True
    else:
        install_root = Path.cwd().resolve()
        data_dir = install_root / ".local" / "client_data"
        portable = True

    return AppPaths(
        install_root=install_root,
        data_dir=data_dir,
        config_dir=data_dir / "config",
        webview_cache_dir=data_dir / "webview_cache",
        default_workspace_dir=install_root / "workspace",
        portable=portable,
    )
