"""SSH host catalog (`hosts.toml`) for remote lab/cloud GPU execution.

Mirrors the security discipline of `models.toml`: passwords are NEVER stored in
plaintext config files, manifests, or logs — only `password_env` (an env var
name) or `identity_file` / `~/.ssh/config` aliases are permitted.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tomllib
from typing import Any

from simple_ar.runtime.app_paths import resolve_app_paths

_HOST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_SYNC_EXCLUDES: tuple[str, ...] = (
    ".git",
    "__pycache__",
    "*.pyc",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    "node_modules",
    ".sar_sync_manifest.json",
)


@dataclass(frozen=True)
class HostProfile:
    """Validated remote SSH host definition."""

    host_id: str
    host: str
    user: str = ""
    port: int = 22
    identity_file: str | None = None
    password_env: str | None = None
    remote_root: str = "~/simple_ar_remote"
    python: str = "python3"
    sync_excludes: tuple[str, ...] = DEFAULT_SYNC_EXCLUDES
    read_only_mounts: dict[str, str] = field(default_factory=dict)
    connect_timeout_sec: float = 15.0
    max_pull_file_mb: float = 50.0

    def __post_init__(self) -> None:
        if not _HOST_ID_RE.fullmatch(self.host_id):
            raise ValueError(f"Invalid host_id {self.host_id!r}: use alphanumerics, '.', '-', '_'")
        if not self.host.strip():
            raise ValueError(f"Host {self.host_id!r} requires a non-empty hostname")
        if not (1 <= int(self.port) <= 65535):
            raise ValueError(f"Host {self.host_id!r} port must be between 1 and 65535")
        if not self.remote_root.strip():
            raise ValueError(f"Host {self.host_id!r} requires a non-empty remote_root")

    @property
    def auth_mode(self) -> str:
        if self.password_env:
            return "password_env"
        if self.identity_file:
            return "identity_file"
        return "ssh_config"

    def resolve_password(self) -> str | None:
        if not self.password_env:
            return None
        value = os.environ.get(self.password_env, "")
        return value if value else None

    def credential_ready(self) -> bool:
        if self.password_env:
            return bool(os.environ.get(self.password_env, "").strip())
        if self.identity_file:
            return Path(self.identity_file).expanduser().is_file()
        return True

    def public_summary(self) -> dict[str, Any]:
        """Secret-free projection safe for UI responses, manifests, and logs."""
        return {
            "host_id": self.host_id,
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "auth_mode": self.auth_mode,
            "password_env": self.password_env,
            "credential_ready": self.credential_ready(),
            "remote_root": self.remote_root,
            "python": self.python,
            "read_only_mounts": dict(self.read_only_mounts),
            "max_pull_file_mb": self.max_pull_file_mb,
        }


class HostCatalog:
    """Read-only registry of SSH hosts loaded from `hosts.toml`."""

    def __init__(self, hosts: dict[str, HostProfile], source_path: Path | None = None) -> None:
        self._hosts = dict(hosts)
        self.source_path = source_path

    @classmethod
    def discover(cls, project_root: Path | None = None) -> "HostCatalog":
        """Locate and load `hosts.toml` without touching OS AppData directories."""
        env_path = os.environ.get("SIMPLE_AR_HOSTS_CONFIG", "").strip()
        candidates: list[Path] = []
        if env_path:
            candidates.append(Path(env_path).expanduser())
        if project_root is not None:
            app_paths = resolve_app_paths(project_root)
            candidates.extend([
                app_paths.config_dir / "hosts.toml",
                project_root / ".local" / "hosts.toml",
                project_root / "hosts.toml",
            ])
        else:
            cwd = Path.cwd()
            app_paths = resolve_app_paths(cwd)
            candidates.extend([
                app_paths.config_dir / "hosts.toml",
                cwd / ".local" / "hosts.toml",
                cwd / "hosts.toml",
            ])

        for candidate in candidates:
            if candidate.is_file():
                return cls.from_file(candidate)
        return cls({}, source_path=None)

    @classmethod
    def from_file(cls, path: Path) -> "HostCatalog":
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        return cls.from_mapping(raw, source_path=path.resolve())

    @classmethod
    def from_mapping(cls, raw: dict[str, Any], *, source_path: Path | None = None) -> "HostCatalog":
        version = raw.get("version", 1)
        if version != 1:
            raise ValueError(f"Unsupported hosts.toml version: {version!r}")
        table = raw.get("hosts", {})
        if not isinstance(table, dict):
            raise ValueError("hosts.toml [hosts] must be a table")
        parsed: dict[str, HostProfile] = {}
        for host_id, item in table.items():
            if not isinstance(item, dict):
                raise ValueError(f"Host entry {host_id!r} must be a table")
            if "password" in item:
                raise ValueError(
                    f"Host {host_id!r} must not store plaintext 'password'; use 'password_env' instead"
                )
            excludes = tuple(
                dict.fromkeys([*DEFAULT_SYNC_EXCLUDES, *(item.get("sync_excludes") or ())])
            )
            mounts_raw = item.get("read_only_mounts") or {}
            if not isinstance(mounts_raw, dict):
                raise ValueError(f"Host {host_id!r} read_only_mounts must be a table")
            parsed[host_id] = HostProfile(
                host_id=host_id,
                host=str(item.get("host", "")).strip(),
                user=str(item.get("user", "")).strip(),
                port=int(item.get("port", 22)),
                identity_file=str(item["identity_file"]).strip() if item.get("identity_file") else None,
                password_env=str(item["password_env"]).strip() if item.get("password_env") else None,
                remote_root=str(item.get("remote_root", "~/simple_ar_remote")).strip(),
                python=str(item.get("python", "python3")).strip(),
                sync_excludes=excludes,
                read_only_mounts={str(k): str(v) for k, v in mounts_raw.items()},
                connect_timeout_sec=float(item.get("connect_timeout_sec", 15.0)),
                max_pull_file_mb=float(item.get("max_pull_file_mb", 50.0)),
            )
        return cls(parsed, source_path=source_path)

    def get(self, host_id: str) -> HostProfile:
        if host_id not in self._hosts:
            raise KeyError(f"Unknown execution host: {host_id!r}")
        return self._hosts[host_id]

    def host_ids(self) -> list[str]:
        return sorted(self._hosts)

    def list_public(self) -> list[dict[str, Any]]:
        return [self._hosts[hid].public_summary() for hid in self.host_ids()]
