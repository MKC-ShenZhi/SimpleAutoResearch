"""Thread-safe multiplexed SSH connection pool for persistent Paramiko channels.

Encapsulates connection reuse, keepalive, credential-rotation invalidation,
idle eviction, per-host `MaxSessions` concurrency bounding, and clean shutdown.
Never retries a command after it has been dispatched on a channel — only
re-establishes a stale transport if `open_session()` fails before execution.
"""
from __future__ import annotations

import atexit
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import threading
import time
from typing import Any, Callable, Iterator

from simple_ar.runtime.hosts import HostProfile

_DEFAULT_KEEPALIVE_SEC = 25
_DEFAULT_IDLE_TTL_SEC = 300.0
_DEFAULT_MAX_CHANNELS = 6


def _credential_fingerprint(profile: HostProfile, password: str | None) -> str:
    """Return a non-secret SHA-256 fingerprint of auth inputs for cache keying."""
    material = f"pw:{password or ''}|key:{profile.identity_file or ''}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _default_connector(profile: HostProfile, password: str | None) -> Any:
    try:
        import paramiko
    except ImportError as exc:
        raise RuntimeError(
            "paramiko is required for password_env SSH hosts; install with `uv pip install paramiko`"
        ) from exc

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kwargs: dict[str, Any] = {
        "hostname": profile.host,
        "port": profile.port,
        "username": profile.user or None,
        "timeout": profile.connect_timeout_sec,
        "look_for_keys": not bool(password),
        "allow_agent": not bool(password),
    }
    if password:
        connect_kwargs["password"] = password
    elif profile.identity_file:
        connect_kwargs["key_filename"] = str(Path(profile.identity_file).expanduser())
    client.connect(**connect_kwargs)
    transport = client.get_transport()
    if transport is None:
        client.close()
        raise RuntimeError("SSH transport unavailable after connect")
    if hasattr(transport, "set_keepalive"):
        transport.set_keepalive(_DEFAULT_KEEPALIVE_SEC)
    return client


@dataclass
class _PooledConnection:
    key: tuple[str, int, str, str]
    host_key: tuple[str, int, str]
    client: Any
    semaphore: threading.BoundedSemaphore
    last_used: float = field(default_factory=time.monotonic)
    active_channels: int = 0

    def is_alive(self) -> bool:
        try:
            transport = self.client.get_transport()
            return transport is not None and bool(transport.is_active())
        except Exception:
            return False

    def close_quietly(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass


class SSHConnectionPool:
    """Process-local multiplexed Paramiko connection pool."""

    def __init__(
        self,
        *,
        connector: Callable[[HostProfile, str | None], Any] = _default_connector,
        max_channels_per_host: int = _DEFAULT_MAX_CHANNELS,
        idle_ttl_sec: float = _DEFAULT_IDLE_TTL_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._connector = connector
        self._max_channels = max(1, int(max_channels_per_host))
        self._idle_ttl_sec = max(5.0, float(idle_ttl_sec))
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, int, str, str], _PooledConnection] = {}

    def _evict_idle_locked(self) -> list[_PooledConnection]:
        now = self._clock()
        stale: list[_PooledConnection] = []
        for key, entry in list(self._entries.items()):
            if entry.active_channels <= 0 and (
                not entry.is_alive() or (now - entry.last_used) >= self._idle_ttl_sec
            ):
                stale.append(self._entries.pop(key))
        return stale

    def _acquire_entry(
        self,
        profile: HostProfile,
        password: str | None,
        *,
        force_new: bool = False,
    ) -> tuple[_PooledConnection, bool]:
        host_key = (profile.host, int(profile.port), profile.user)
        full_key = (*host_key, _credential_fingerprint(profile, password))
        to_close: list[_PooledConnection] = []

        with self._lock:
            to_close.extend(self._evict_idle_locked())
            # Close superseded connections for the same host when credentials rotated.
            for key, entry in list(self._entries.items()):
                if entry.host_key == host_key and key != full_key and entry.active_channels <= 0:
                    to_close.append(self._entries.pop(key))
            existing = self._entries.get(full_key)
            if existing is not None:
                if not force_new and existing.is_alive():
                    existing.active_channels += 1
                    existing.last_used = self._clock()
                    for old in to_close:
                        old.close_quietly()
                    return existing, True
                self._entries.pop(full_key, None)
                to_close.append(existing)

        for old in to_close:
            old.close_quietly()

        # Connect outside the global lock so slow handshakes never block other hosts.
        client = self._connector(profile, password)
        new_entry = _PooledConnection(
            key=full_key,
            host_key=host_key,
            client=client,
            semaphore=threading.BoundedSemaphore(self._max_channels),
            last_used=self._clock(),
            active_channels=1,
        )
        with self._lock:
            prev = self._entries.get(full_key)
            if prev is not None and prev.is_alive() and not force_new:
                prev.active_channels += 1
                prev.last_used = self._clock()
                new_entry.close_quietly()
                return prev, True
            self._entries[full_key] = new_entry
            if prev is not None:
                prev.close_quietly()
        return new_entry, False

    def _release_entry(self, entry: _PooledConnection, *, broken: bool = False) -> None:
        should_close = False
        with self._lock:
            entry.active_channels = max(0, entry.active_channels - 1)
            entry.last_used = self._clock()
            if broken and self._entries.get(entry.key) is entry:
                self._entries.pop(entry.key, None)
                should_close = entry.active_channels == 0
        if should_close:
            entry.close_quietly()

    @contextmanager
    def session_channel(self, profile: HostProfile) -> Iterator[Any]:
        """Yield an open Paramiko session channel, reconnecting once only if opening fails."""
        password = profile.resolve_password()
        if profile.password_env and not password:
            raise RuntimeError(
                f"SSH password environment variable {profile.password_env!r} is not set"
            )

        entry, reused = self._acquire_entry(profile, password, force_new=False)
        channel = None
        acquired_sem = False
        try:
            entry.semaphore.acquire()
            acquired_sem = True
            try:
                transport = entry.client.get_transport()
                if transport is None or not transport.is_active():
                    raise RuntimeError("SSH transport inactive before channel open")
                channel = transport.open_session(timeout=profile.connect_timeout_sec)
            except Exception:
                if not reused:
                    raise
                # Stale cached connection failed before any command was dispatched:
                # tear down old slot and reconnect once transparently.
                entry.semaphore.release()
                acquired_sem = False
                self._release_entry(entry, broken=True)
                entry, _ = self._acquire_entry(profile, password, force_new=True)
                entry.semaphore.acquire()
                acquired_sem = True
                transport = entry.client.get_transport()
                if transport is None:
                    raise RuntimeError("SSH transport unavailable after reconnect")
                channel = transport.open_session(timeout=profile.connect_timeout_sec)

            yield channel
        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass
            if acquired_sem:
                entry.semaphore.release()
            self._release_entry(entry, broken=not entry.is_alive())

    def close_all(self) -> None:
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            entry.close_quietly()

    def size(self) -> int:
        with self._lock:
            return len(self._entries)


_DEFAULT_POOL = SSHConnectionPool()
atexit.register(_DEFAULT_POOL.close_all)


def default_ssh_pool() -> SSHConnectionPool:
    return _DEFAULT_POOL
