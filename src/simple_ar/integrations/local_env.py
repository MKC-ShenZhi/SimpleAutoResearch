"""Project-local `.env` secret store with immediate process-memory hot-reload.

Keeps user API keys and SSH passwords strictly inside the project/install
directory's `.env` file (never touching Windows system environment variables,
registry, or `%APPDATA%`). Changes take effect immediately in the running
process without requiring a restart.
"""
from __future__ import annotations

import os
from pathlib import Path
import re

from simple_ar.core.artifacts import write_atomically
from simple_ar.core.locking import SessionFileLock

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _format_env_value(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError("凭据值不能包含换行符。")
    if not value:
        return '""'
    if any(ch in value for ch in (" ", "\t", "#", '"', "'", "$")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def upsert_local_env(env_path: Path, key: str, value: str) -> None:
    """Atomically insert or update `KEY=VALUE` in project-local `.env` and hot-reload `os.environ`."""
    key = key.strip()
    if not _ENV_KEY_RE.fullmatch(key):
        raise ValueError(f"凭据键名不合法：{key!r}（仅支持字母、数字与下划线，且不能以数字开头）。")
    formatted = _format_env_value(value)
    env_path = env_path.expanduser().resolve()
    env_path.parent.mkdir(parents=True, exist_ok=True)
    with SessionFileLock(env_path.with_name(env_path.name + ".lock")):
        lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
        replaced = False
        new_lines: list[str] = []
        for line in lines:
            match = _ENV_LINE_RE.match(line)
            if match and match.group(1) == key:
                if not replaced:
                    new_lines.append(f"{key}={formatted}")
                    replaced = True
                continue
            new_lines.append(line)
        if not replaced:
            new_lines.append(f"{key}={formatted}")
        write_atomically(env_path, "\n".join(new_lines) + "\n")
    os.environ[key] = value
