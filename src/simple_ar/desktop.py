"""Native desktop workbench for SimpleAutoResearch.

Runs the shared local HTTP Workspace server in a daemon thread and renders the
modern desktop UI inside a native WebView2 window (via pywebview), with a
browser fallback, safe default workspace resolution for packaged/shortcut
launches, a headless ``--check`` self-test, and guaranteed clean shutdown on
window close.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import sys
import threading
import urllib.request
import webbrowser

from simple_ar.runtime.app_paths import resolve_app_paths
from simple_ar.ui import Workspace, server


def _is_system_directory(path: Path) -> bool:
    """Return True when ``path`` is a read-only OS/system root unsuitable for runs."""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return True
    if os.name == "nt":
        norm = str(resolved).casefold().rstrip("\\")
        sys_root = os.environ.get("SystemRoot", r"C:\Windows").casefold().rstrip("\\")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files").casefold().rstrip("\\")
        prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)").casefold().rstrip("\\")
        for prefix in (sys_root, prog_files, prog_x86):
            if prefix and (norm == prefix or norm.startswith(prefix + "\\")):
                return True
        if len(norm) == 2 and norm.endswith(":"):
            return True
        return False
    norm = str(resolved)
    return norm in {"/", "/usr", "/bin", "/sbin", "/etc", "/opt", "/Applications"}


def resolve_desktop_roots(
    project_root: Path | None,
    task_root: Path | None,
    *,
    cwd: Path | None = None,
    home: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve safe writable ``(project_root, task_root)`` for CLI or shortcut launch.

    Priority for ``project_root``:
    1. Explicit ``--project-root`` argument.
    2. ``SIMPLE_AR_PROJECT_ROOT`` environment variable.
    3. Current working directory when it is not a protected OS/system directory.
    4. ``~/SimpleAutoResearch`` fallback (created on demand).

    When ``--task-root`` is omitted, it automatically defaults to
    ``<resolved_project_root>/runs`` rather than ``Path.cwd() / "runs"``.
    """
    if project_root is not None:
        resolved_project = project_root.expanduser().resolve()
    else:
        env_project = os.environ.get("SIMPLE_AR_PROJECT_ROOT", "").strip()
        if env_project:
            resolved_project = Path(env_project).expanduser().resolve()
        else:
            candidate = (cwd or Path.cwd()).expanduser().resolve()
            if _is_system_directory(candidate):
                resolved_project = ((home or Path.home()).expanduser().resolve() / "SimpleAutoResearch")
            else:
                resolved_project = candidate
    resolved_task = (
        task_root.expanduser().resolve()
        if task_root is not None
        else (resolved_project / "runs").resolve()
    )
    return resolved_project, resolved_task


def _show_startup_error(title: str, message: str) -> None:
    """Display a startup error via stderr and, when windowless on Windows, a native dialog."""
    if sys.stderr is not None:
        try:
            print(f"{title}: {message}", file=sys.stderr, flush=True)
        except Exception:
            pass
    if os.name == "nt" and (sys.stderr is None or not getattr(sys.stderr, "isatty", lambda: False)()):
        try:
            import ctypes

            MB_ICONERROR = 0x10
            ctypes.windll.user32.MessageBoxW(None, message, title, MB_ICONERROR)
        except Exception:
            pass


class _DesktopBridge:
    """Narrow JS bridge for native OS dialogs (never bypasses Workspace grants)."""

    def __init__(self, project_root: Path) -> None:
        self._project_root = str(project_root)
        self._window = None

    def bind(self, window) -> None:
        self._window = window

    def pick_files(self) -> list[str]:
        if self._window is None:
            return []
        import webview

        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=self._project_root,
            allow_multiple=True,
        )
        return [str(p) for p in result] if result else []

    def pick_folder(self) -> list[str]:
        if self._window is None:
            return []
        import webview

        result = self._window.create_file_dialog(
            webview.FileDialog.FOLDER,
            directory=self._project_root,
        )
        return [str(p) for p in result] if result else []


def _shutdown_workspace(httpd, workspace: Workspace) -> None:
    """Stop local HTTP server and signal active task workers to pause cleanly."""
    try:
        httpd.shutdown()
    except Exception:
        pass
    try:
        httpd.server_close()
    except Exception:
        pass
    with workspace.lock:
        workers = list(workspace.workers.values())
        for _, stop in workers:
            stop.set()
    # Close pooled SSH channels first so any blocked remote run_process unblocks
    # promptly and can finalize its receipt before worker threads are joined.
    try:
        from simple_ar.runtime.ssh_pool import default_ssh_pool

        default_ssh_pool().close_all()
    except Exception:
        pass
    for thread, _ in workers:
        thread.join(timeout=8.0)


def _load_project_env(project_root: Path) -> None:
    """Load project .env (without overriding shell env) and default to project models.toml if present."""
    from dotenv import load_dotenv

    env_file = project_root / ".env"
    if env_file.is_file():
        load_dotenv(env_file, override=False)
    app_paths = resolve_app_paths(project_root)
    if not os.environ.get("SIMPLE_AR_MODELS_CONFIG", "").strip():
        for candidate in (
            app_paths.config_dir / "models.toml",
            project_root / ".local" / "models.toml",
            project_root / "models.toml",
        ):
            if candidate.is_file():
                os.environ["SIMPLE_AR_MODELS_CONFIG"] = str(candidate.resolve())
                break
    if not os.environ.get("SIMPLE_AR_HOSTS_CONFIG", "").strip():
        for candidate in (
            app_paths.config_dir / "hosts.toml",
            project_root / ".local" / "hosts.toml",
            project_root / "hosts.toml",
        ):
            if candidate.is_file():
                os.environ["SIMPLE_AR_HOSTS_CONFIG"] = str(candidate.resolve())
                break


def check_desktop_environment(
    project_root: Path,
    read_roots: list[Path],
    task_root: Path,
) -> dict[str, object]:
    """Run a headless end-to-end desktop packaging & HTTP serving self-check.

    Verifies bundled ``desktop_assets``, ``desktop_icon.ico``, loopback HTTP
    serving of ``/desktop/`` and ``/api/meta``, and optional ``pywebview``
    availability without opening a GUI window.
    """
    pkg_dir = Path(__file__).parent
    assets_dir = pkg_dir / "desktop_assets"
    assets_index = assets_dir / "index.html"
    icon_path = pkg_dir / "desktop_icon.ico"

    if not assets_index.is_file():
        raise RuntimeError(
            "Desktop UI assets not found. Build desktop-ui first: cd desktop-ui && npm run build"
        )

    resolved_project = project_root.expanduser().resolve()
    resolved_project.mkdir(parents=True, exist_ok=True)
    resolved_task = task_root.expanduser().resolve()
    resolved_task.mkdir(parents=True, exist_ok=True)
    _load_project_env(resolved_project)

    workspace = Workspace(
        resolved_project,
        [p.expanduser().resolve() for p in read_roots],
        resolved_task,
    )
    httpd = server(workspace, port=0)
    serve_thread = threading.Thread(target=httpd.serve_forever, name="sar-desktop-check", daemon=True)
    serve_thread.start()
    try:
        with urllib.request.urlopen(f"{httpd.origin}/desktop/", timeout=5) as resp:
            desktop_status = resp.status
            desktop_html = resp.read().decode("utf-8", errors="replace")
        req = urllib.request.Request(
            f"{httpd.origin}/api/meta",
            headers={"Authorization": f"Bearer {httpd.session_token}"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            meta_status = resp.status
            meta_payload = json.loads(resp.read().decode("utf-8"))
    finally:
        _shutdown_workspace(httpd, workspace)
        serve_thread.join(timeout=2.0)

    try:
        import webview  # noqa: F401

        pywebview_available = True
    except ImportError:
        pywebview_available = False

    js_chunks = sorted(p.name for p in (assets_dir / "assets").glob("*.js")) if (assets_dir / "assets").is_dir() else []
    if desktop_status != 200 or "<div id=\"root\">" not in desktop_html:
        raise RuntimeError(f"Desktop HTML serving check failed (HTTP {desktop_status})")
    if meta_status != 200 or not isinstance(meta_payload, dict):
        raise RuntimeError(f"Desktop /api/meta check failed (HTTP {meta_status})")

    return {
        "status": "ok",
        "project_root": str(resolved_project),
        "task_root": str(resolved_task),
        "assets_index": str(assets_index),
        "js_chunks": js_chunks,
        "icon_present": icon_path.is_file(),
        "pywebview_available": pywebview_available,
        "http_desktop_status": desktop_status,
        "http_meta_status": meta_status,
    }


def run(project_root: Path, read_roots: list[Path], task_root: Path, *, browser: bool = False) -> None:
    assets_index = Path(__file__).parent / "desktop_assets" / "index.html"
    if not assets_index.is_file():
        msg = "Desktop UI assets not found. Build desktop-ui first: cd desktop-ui && npm run build"
        _show_startup_error("SimpleAutoResearch Desktop", msg)
        raise RuntimeError(msg)

    resolved_project = project_root.expanduser().resolve()
    resolved_project.mkdir(parents=True, exist_ok=True)
    resolved_task = task_root.expanduser().resolve()
    resolved_task.mkdir(parents=True, exist_ok=True)
    _load_project_env(resolved_project)

    workspace = Workspace(
        resolved_project,
        [p.expanduser().resolve() for p in read_roots],
        resolved_task,
    )
    httpd = server(workspace, port=0)
    url = f"{httpd.origin}/desktop/#{httpd.session_token}"

    serve_thread = threading.Thread(target=httpd.serve_forever, name="sar-desktop-http", daemon=True)
    serve_thread.start()

    if browser:
        print(f"SimpleAutoResearch Desktop (browser mode): {url}", flush=True)
        webbrowser.open(url)
        try:
            serve_thread.join()
        except KeyboardInterrupt:
            pass
        finally:
            _shutdown_workspace(httpd, workspace)
        return

    try:
        import webview
    except ImportError as exc:
        _shutdown_workspace(httpd, workspace)
        msg = (
            "pywebview is not installed. Install desktop dependencies with "
            "`uv sync --extra desktop` (or `pip install simple-autoresearch[desktop]`), "
            "or launch in browser mode with `--browser`."
        )
        _show_startup_error("SimpleAutoResearch Desktop", msg)
        raise SystemExit(msg) from exc

    icon_path = Path(__file__).parent / "desktop_icon.ico"
    icon_arg = str(icon_path) if icon_path.is_file() else None

    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SimpleAutoResearch.Desktop")
        except Exception:
            pass

    bridge = _DesktopBridge(workspace.project)
    window = webview.create_window(
        title="SimpleAutoResearch",
        url=url,
        width=1360,
        height=860,
        min_size=(960, 640),
        background_color="#111113",
        js_api=bridge,
        text_select=True,
    )
    bridge.bind(window)

    def _apply_windows_icon() -> None:
        if os.name != "nt" or not icon_arg:
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, "SimpleAutoResearch")
            if not hwnd:
                return
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            LR_DEFAULTSIZE = 0x0040
            WM_SETICON = 0x0080
            hicon_small = user32.LoadImageW(None, icon_arg, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            hicon_big = user32.LoadImageW(None, icon_arg, IMAGE_ICON, 32, 32, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, hicon_big)
        except Exception:
            pass

    def on_shown() -> None:
        _apply_windows_icon()

    def on_closing() -> bool:
        with workspace.lock:
            running = any(thread.is_alive() for thread, _ in workspace.workers.values())
        if running:
            # Signal cooperative boundary pause so shutdown is clean.
            with workspace.lock:
                for _, stop in workspace.workers.values():
                    stop.set()
        return True

    window.events.shown += on_shown
    window.events.closing += on_closing

    app_paths = resolve_app_paths(resolved_project).ensure_dirs()
    os.environ.setdefault("WEBVIEW2_USER_DATA_FOLDER", str(app_paths.webview_cache_dir))

    try:
        webview.start(debug=False, icon=icon_arg, storage_path=str(app_paths.webview_cache_dir))
    finally:
        _shutdown_workspace(httpd, workspace)
        # Ensure no lingering non-daemon threads keep pythonw.exe alive on Windows.
        os._exit(0)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="SimpleAutoResearch desktop workbench")
    parser.add_argument("--project-root", type=Path, default=None,
        help="Workspace project root (defaults to SIMPLE_AR_PROJECT_ROOT, current directory, or ~/SimpleAutoResearch)")
    parser.add_argument("--read-root", type=Path, action="append", default=[])
    parser.add_argument("--task-root", type=Path, default=None,
        help="Directory for task sessions (defaults to <project-root>/runs)")
    parser.add_argument("--browser", action="store_true",
        help="Open the desktop UI in the system browser instead of a native window")
    parser.add_argument("--check", action="store_true",
        help="Run a headless startup and asset-serving self-check, print JSON, and exit")
    args = parser.parse_args(argv)
    if sys.stdin is None or not getattr(sys.stdin, "isatty", lambda: False)():
        sys.stdin = io.StringIO()
    project_root, task_root = resolve_desktop_roots(args.project_root, args.task_root)
    if args.check:
        report = check_desktop_environment(project_root, args.read_root, task_root)
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        return
    run(project_root, args.read_root, task_root, browser=args.browser)


if __name__ == "__main__":
    main()
