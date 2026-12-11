"""SSHRemoteBackend: execute bounded research processes on a remote Linux/GPU host.

Implements the `ExecutionBackend` protocol with:
- Dual transport: OpenSSH CLI (keys / ~/.ssh/config / ProxyJump) and Paramiko
  (password_env cloud containers on Windows where sshpass is unavailable).
- Incremental gzipped-tar workspace sync over SSH stdin/stdout (zero rsync
  dependency on Windows, safe path-traversal checks).
- Real-time stdout/stderr streaming wired into `ThrottledProcessProgress`.
- Durable local `process_invocation.v1` receipts and `BudgetLedger` settlement,
  so remote runs obey the exact same provenance and accounting invariants as
  local runs.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import fnmatch
import io
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import shlex
import shutil
import subprocess
import tarfile
import threading
import time
from typing import Any, Callable, Protocol

from simple_ar.core.artifacts import write_json
from simple_ar.core.budget import BudgetLedger
from simple_ar.core.process import (
    ProcessResult,
    ProcessSpec,
    ThrottledProcessProgress,
    settle_process_record,
)
from simple_ar.runtime.backend import (
    BackendCapabilities,
    HostTelemetry,
    SyncSummary,
)
from simple_ar.runtime.hosts import HostProfile
from simple_ar.runtime.local_backend import parse_nvidia_smi_csv


@dataclass(frozen=True)
class RemoteExecResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False


class SSHTransport(Protocol):
    """Minimal byte-oriented SSH execution transport (mockable in unit tests)."""

    def exec_command(
        self,
        command: str,
        *,
        stdin_bytes: bytes | None = None,
        timeout_sec: float = 60.0,
        on_chunk: Callable[[str, str], None] | None = None,
    ) -> RemoteExecResult:
        ...


class OpenSSHTransport:
    """Uses system `ssh` binary (supports SSH keys, ~/.ssh/config, ProxyJump)."""

    def __init__(self, profile: HostProfile) -> None:
        self._profile = profile

    def _base_argv(self) -> list[str]:
        ssh = shutil.which("ssh") or "ssh"
        argv = [
            ssh,
            "-o", "BatchMode=yes",
            "-o", f"ConnectTimeout={int(max(1, self._profile.connect_timeout_sec))}",
            "-p", str(self._profile.port),
        ]
        if self._profile.identity_file:
            argv.extend(["-i", str(Path(self._profile.identity_file).expanduser())])
        target = f"{self._profile.user}@{self._profile.host}" if self._profile.user else self._profile.host
        argv.append(target)
        return argv

    def exec_command(
        self,
        command: str,
        *,
        stdin_bytes: bytes | None = None,
        timeout_sec: float = 60.0,
        on_chunk: Callable[[str, str], None] | None = None,
    ) -> RemoteExecResult:
        argv = [*self._base_argv(), command]
        if on_chunk is None:
            try:
                completed = subprocess.run(
                    argv,
                    input=stdin_bytes,
                    capture_output=True,
                    timeout=timeout_sec,
                    check=False,
                )
                return RemoteExecResult(completed.returncode, completed.stdout, completed.stderr)
            except subprocess.TimeoutExpired as exc:
                return RemoteExecResult(
                    124,
                    exc.stdout or b"",
                    exc.stderr or b"",
                    timed_out=True,
                )

        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        if stdin_bytes is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_bytes)
                proc.stdin.close()
            except OSError:
                pass

        out_buf = bytearray()
        err_buf = bytearray()

        def _drain(stream, name: str, buf: bytearray) -> None:
            if stream is None:
                return
            while chunk := stream.read(4096):
                buf.extend(chunk)
                on_chunk(name, chunk.decode("utf-8", errors="replace"))

        t_out = threading.Thread(target=_drain, args=(proc.stdout, "stdout", out_buf), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, "stderr", err_buf), daemon=True)
        t_out.start()
        t_err.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait(timeout=5)
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        return RemoteExecResult(
            124 if timed_out else (proc.returncode if proc.returncode is not None else 1),
            bytes(out_buf),
            bytes(err_buf),
            timed_out=timed_out,
        )


class ParamikoTransport:
    """Uses Paramiko for password_env cloud containers (e.g. Paratera/AutoDL on Windows)."""

    def __init__(self, profile: HostProfile) -> None:
        self._profile = profile

    def exec_command(
        self,
        command: str,
        *,
        stdin_bytes: bytes | None = None,
        timeout_sec: float = 60.0,
        on_chunk: Callable[[str, str], None] | None = None,
    ) -> RemoteExecResult:
        try:
            import paramiko
        except ImportError as exc:
            raise RuntimeError(
                "paramiko is required for password_env SSH hosts; install with `uv pip install paramiko`"
            ) from exc

        password = self._profile.resolve_password()
        if self._profile.password_env and not password:
            raise RuntimeError(
                f"SSH password environment variable {self._profile.password_env!r} is not set"
            )

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        connect_kwargs: dict[str, Any] = {
            "hostname": self._profile.host,
            "port": self._profile.port,
            "username": self._profile.user or None,
            "timeout": self._profile.connect_timeout_sec,
            "look_for_keys": not bool(password),
            "allow_agent": not bool(password),
        }
        if password:
            connect_kwargs["password"] = password
        elif self._profile.identity_file:
            connect_kwargs["key_filename"] = str(Path(self._profile.identity_file).expanduser())

        client.connect(**connect_kwargs)
        try:
            transport = client.get_transport()
            if transport is None:
                raise RuntimeError("SSH transport unavailable after connect")
            channel = transport.open_session(timeout=self._profile.connect_timeout_sec)
            channel.exec_command(command)
            if stdin_bytes is not None:
                channel.sendall(stdin_bytes)
                channel.shutdown_write()

            out_buf = bytearray()
            err_buf = bytearray()
            deadline = time.monotonic() + max(0.5, timeout_sec)
            timed_out = False
            while True:
                progressed = False
                if channel.recv_ready():
                    chunk = channel.recv(4096)
                    if chunk:
                        out_buf.extend(chunk)
                        if on_chunk is not None:
                            on_chunk("stdout", chunk.decode("utf-8", errors="replace"))
                        progressed = True
                if channel.recv_stderr_ready():
                    chunk = channel.recv_stderr(4096)
                    if chunk:
                        err_buf.extend(chunk)
                        if on_chunk is not None:
                            on_chunk("stderr", chunk.decode("utf-8", errors="replace"))
                        progressed = True
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    channel.close()
                    break
                if not progressed:
                    time.sleep(0.05)

            code = 124 if timed_out else channel.recv_exit_status()
            return RemoteExecResult(code, bytes(out_buf), bytes(err_buf), timed_out=timed_out)
        finally:
            client.close()


def _should_exclude(rel_posix: str, patterns: tuple[str, ...]) -> bool:
    parts = PurePosixPath(rel_posix).parts
    for pat in patterns:
        if fnmatch.fnmatch(rel_posix, pat) or any(fnmatch.fnmatch(part, pat) for part in parts):
            return True
    return False


def _local_manifest(root: Path, excludes: tuple[str, ...]) -> dict[str, list[int]]:
    manifest: dict[str, list[int]] = {}
    if not root.is_dir():
        return manifest
    for item in sorted(root.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(root).as_posix()
        if _should_exclude(rel, excludes):
            continue
        st = item.stat()
        manifest[rel] = [int(st.st_size), int(st.st_mtime)]
    return manifest


def _pack_tar_gz(root: Path, rel_paths: list[str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel in rel_paths:
            src = root / Path(rel)
            if src.is_file():
                tf.add(src, arcname=rel, recursive=False)
    return buf.getvalue()


def _extract_tar_gz_safe(tar_bytes: bytes, dest_root: Path) -> tuple[int, int]:
    if not tar_bytes:
        return 0, 0
    dest_resolved = dest_root.resolve()
    files = 0
    total_bytes = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            rel = PurePosixPath(member.name)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe tar member path from remote host: {member.name!r}")
            target = (dest_resolved / Path(*rel.parts)).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ValueError(f"Remote tar member escapes workspace: {member.name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = tf.extractfile(member)
            if extracted is None:
                continue
            data = extracted.read()
            target.write_bytes(data)
            files += 1
            total_bytes += len(data)
    return files, total_bytes


class SSHRemoteBackend:
    """ExecutionBackend that runs processes on a registered SSH/GPU host."""

    def __init__(
        self,
        profile: HostProfile,
        *,
        task_id: str = "default",
        local_workspace: Path | None = None,
        transport: SSHTransport | None = None,
    ) -> None:
        self.kind = "ssh"
        self.host_id = profile.host_id
        self.profile = profile
        self._task_id = re.sub(r"[^A-Za-z0-9._-]", "_", task_id) or "default"
        self._local_workspace = local_workspace.resolve() if local_workspace else None
        self._cached_remote_manifest: dict[str, list[int]] | None = None
        if transport is not None:
            self._transport = transport
        elif profile.password_env:
            self._transport = ParamikoTransport(profile)
        else:
            self._transport = OpenSSHTransport(profile)

    @property
    def remote_workspace(self) -> str:
        return posixpath.join(self.profile.remote_root.rstrip("/"), self._task_id, "workspace")

    def probe(self) -> BackendCapabilities:
        cmd = (
            "printf 'OS='; uname -s -m; "
            f"printf 'PY='; command -v {shlex.quote(self.profile.python)} || echo missing; "
            "printf 'UV='; command -v uv >/dev/null 2>&1 && echo yes || echo no; "
            "printf 'GPU_BEGIN\\n'; "
            "nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total "
            "--format=csv,noheader,nounits 2>/dev/null || true; "
            "printf 'GPU_END\\n'"
        )
        res = self._transport.exec_command(cmd, timeout_sec=self.profile.connect_timeout_sec)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SSH probe failed for {self.host_id}: {err or f'exit {res.returncode}'}")
        text = res.stdout.decode("utf-8", errors="replace")
        os_line = ""
        py_line = self.profile.python
        uv_ok = False
        gpu_lines: list[str] = []
        in_gpu = False
        for line in text.splitlines():
            if line == "GPU_BEGIN":
                in_gpu = True
                continue
            if line == "GPU_END":
                in_gpu = False
                continue
            if in_gpu:
                gpu_lines.append(line)
            elif line.startswith("OS="):
                os_line = line[3:].strip()
            elif line.startswith("PY="):
                val = line[3:].strip()
                if val and val != "missing":
                    py_line = val
            elif line.startswith("UV="):
                uv_ok = line[3:].strip() == "yes"
        gpus = parse_nvidia_smi_csv("\n".join(gpu_lines))
        gpu_summary = ""
        if gpus:
            first = gpus[0]
            mem = f" {round(first.memory_total_mb / 1024)}GB" if first.memory_total_mb else ""
            gpu_summary = f"{first.name}{mem}" + (f" x{len(gpus)}" if len(gpus) > 1 else "")
        return BackendCapabilities(
            backend_kind="ssh",
            host_id=self.host_id,
            platform=os_line or "linux",
            python_path=py_line,
            uv_available=uv_ok,
            gpu_summary=gpu_summary,
            sandbox_available=False,
        )

    def telemetry(self) -> HostTelemetry:
        cmd = (
            "nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total "
            "--format=csv,noheader,nounits 2>/dev/null || true"
        )
        try:
            res = self._transport.exec_command(cmd, timeout_sec=min(10.0, self.profile.connect_timeout_sec))
        except Exception as exc:
            return HostTelemetry(
                host_id=self.host_id,
                status="offline",
                platform="linux",
                note=str(exc)[:180],
            )
        if res.returncode != 0:
            return HostTelemetry(
                host_id=self.host_id,
                status="offline",
                platform="linux",
                note=res.stderr.decode("utf-8", errors="replace").strip()[:180],
            )
        gpus = parse_nvidia_smi_csv(res.stdout.decode("utf-8", errors="replace"))
        return HostTelemetry(
            host_id=self.host_id,
            status="online",
            platform="linux",
            gpus=gpus,
        )

    def prepare_workspace(
        self,
        local_workspace: Path,
        *,
        exclude: tuple[str, ...] = (),
    ) -> SyncSummary:
        started = time.monotonic()
        local_root = local_workspace.resolve()
        excludes = tuple(dict.fromkeys([*self.profile.sync_excludes, *exclude]))
        local_files = _local_manifest(local_root, excludes)

        # Reuse in-memory remote manifest cache when available to eliminate
        # redundant SSH round-trips on consecutive remote commands.
        remote_ws = shlex.quote(self.remote_workspace)
        if self._cached_remote_manifest is not None:
            remote_manifest = self._cached_remote_manifest
        else:
            manifest_cmd = (
                f"mkdir -p {remote_ws} && "
                f"cat {remote_ws}/.sar_sync_manifest.json 2>/dev/null || echo '{{}}'"
            )
            m_res = self._transport.exec_command(manifest_cmd, timeout_sec=self.profile.connect_timeout_sec)
            try:
                remote_manifest = json.loads(m_res.stdout.decode("utf-8", errors="replace") or "{}")
                if not isinstance(remote_manifest, dict):
                    remote_manifest = {}
            except json.JSONDecodeError:
                remote_manifest = {}
            self._cached_remote_manifest = dict(remote_manifest)

        changed = [
            rel for rel, meta in local_files.items()
            if remote_manifest.get(rel) != meta
        ]
        if not changed:
            return SyncSummary(
                direction="push",
                files_transferred=0,
                bytes_transferred=0,
                elapsed_sec=round(time.monotonic() - started, 3),
                note="up-to-date",
            )

        payload = _pack_tar_gz(local_root, changed)
        push_cmd = f"mkdir -p {remote_ws} && tar -xzf - -C {remote_ws}"
        p_res = self._transport.exec_command(push_cmd, stdin_bytes=payload, timeout_sec=120.0)
        if p_res.returncode != 0:
            err = p_res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Remote workspace sync push failed: {err}")

        # Update remote manifest so subsequent calls skip unchanged files.
        merged_manifest = {**remote_manifest, **{rel: local_files[rel] for rel in changed}}
        m_bytes = json.dumps(merged_manifest, sort_keys=True).encode("utf-8")
        self._transport.exec_command(
            f"cat > {remote_ws}/.sar_sync_manifest.json",
            stdin_bytes=m_bytes,
            timeout_sec=self.profile.connect_timeout_sec,
        )
        self._cached_remote_manifest = merged_manifest
        return SyncSummary(
            direction="push",
            files_transferred=len(changed),
            bytes_transferred=len(payload),
            elapsed_sec=round(time.monotonic() - started, 3),
        )

    def collect_artifacts(
        self,
        local_workspace: Path,
        *,
        paths: tuple[str, ...] = (),
    ) -> SyncSummary:
        started = time.monotonic()
        local_root = local_workspace.resolve()
        local_root.mkdir(parents=True, exist_ok=True)
        remote_ws = shlex.quote(self.remote_workspace)
        excludes = self.profile.sync_excludes

        if paths:
            rel_list = " ".join(shlex.quote(p) for p in paths)
            pull_cmd = f"cd {remote_ws} && tar -czf - --ignore-failed-read {rel_list} 2>/dev/null || true"
        else:
            # Pull non-excluded files that are new/modified and within max_pull_file_mb.
            # Large datasets and checkpoints remain on remote NVMe instead of saturating SSH.
            local_files = _local_manifest(local_root, excludes)
            max_bytes = int(max(1.0, self.profile.max_pull_file_mb) * 1024 * 1024)
            py_script = (
                "import fnmatch, json, os, pathlib, sys, tarfile\n"
                "root = pathlib.Path(sys.argv[1])\n"
                "local_m = json.loads(sys.stdin.read() or '{}')\n"
                "excludes = json.loads(sys.argv[2])\n"
                "max_bytes = int(sys.argv[3])\n"
                "def skip(rel):\n"
                "    parts = pathlib.PurePosixPath(rel).parts\n"
                "    return any(fnmatch.fnmatch(rel, p) or any(fnmatch.fnmatch(pt, p) for pt in parts) for p in excludes)\n"
                "changed = []\n"
                "skipped_large = []\n"
                "for item in sorted(root.rglob('*')):\n"
                "    if not item.is_file(): continue\n"
                "    rel = item.relative_to(root).as_posix()\n"
                "    if skip(rel): continue\n"
                "    st = item.stat()\n"
                "    if st.st_size > max_bytes:\n"
                "        skipped_large.append(rel)\n"
                "        continue\n"
                "    if local_m.get(rel) != [int(st.st_size), int(st.st_mtime)]:\n"
                "        changed.append(rel)\n"
                "if skipped_large:\n"
                "    sys.stderr.write('SKIPPED_LARGE=' + str(len(skipped_large)) + '\\n')\n"
                "if changed:\n"
                "    with tarfile.open(fileobj=sys.stdout.buffer, mode='w|gz') as tf:\n"
                "        for rel in changed:\n"
                "            tf.add(root / rel, arcname=rel, recursive=False)\n"
            )
            pull_cmd = (
                f"{shlex.quote(self.profile.python)} -c {shlex.quote(py_script)} "
                f"{remote_ws} {shlex.quote(json.dumps(list(excludes)))} {max_bytes}"
            )
            p_res = self._transport.exec_command(
                pull_cmd,
                stdin_bytes=json.dumps(local_files).encode("utf-8"),
                timeout_sec=120.0,
            )
            if p_res.returncode != 0:
                err = p_res.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Remote artifact pull failed: {err}")
            files, nbytes = _extract_tar_gz_safe(p_res.stdout, local_root)
            note = ""
            err_text = p_res.stderr.decode("utf-8", errors="replace")
            for line in err_text.splitlines():
                if line.startswith("SKIPPED_LARGE="):
                    note = f"retained {line.split('=', 1)[1]} large file(s) (> {self.profile.max_pull_file_mb:g} MB) on remote host"
            if files > 0:
                updated_manifest = _local_manifest(local_root, excludes)
                self._transport.exec_command(
                    f"cat > {remote_ws}/.sar_sync_manifest.json",
                    stdin_bytes=json.dumps(updated_manifest, sort_keys=True).encode("utf-8"),
                    timeout_sec=self.profile.connect_timeout_sec,
                )
                self._cached_remote_manifest = updated_manifest
            return SyncSummary(
                direction="pull",
                files_transferred=files,
                bytes_transferred=nbytes,
                elapsed_sec=round(time.monotonic() - started, 3),
                note=note,
            )

        p_res = self._transport.exec_command(pull_cmd, timeout_sec=120.0)
        files, nbytes = _extract_tar_gz_safe(p_res.stdout, local_root)
        return SyncSummary(
            direction="pull",
            files_transferred=files,
            bytes_transferred=nbytes,
            elapsed_sec=round(time.monotonic() - started, 3),
        )

    def _remap_path(self, value: str, local_ws: Path) -> str:
        try:
            candidate = Path(value).resolve()
            if candidate.is_relative_to(local_ws):
                rel = candidate.relative_to(local_ws).as_posix()
                return self.remote_workspace if rel == "." else posixpath.join(self.remote_workspace, rel)
        except OSError:
            pass
        return value

    def _remap_argv(self, argv: list[str], local_ws: Path) -> list[str]:
        if not argv:
            return []
        remapped = [self._remap_path(arg, local_ws) for arg in argv]
        first_name = Path(argv[0]).name.lower()
        if first_name in {"python", "python3", "python.exe", "python3.exe"}:
            remapped[0] = self.profile.python
        return remapped

    def run(
        self,
        spec: ProcessSpec,
        *,
        budget_ledger: BudgetLedger | None = None,
        progress_callback: Callable[[float, str, str], None] | None = None,
    ) -> ProcessResult:
        if budget_ledger is not None and spec.output_dir is None:
            raise ValueError("Budget-backed remote process execution requires an output directory")

        local_ws = self._local_workspace or spec.cwd.resolve()
        if spec.output_dir is not None:
            spec.output_dir.mkdir(parents=True, exist_ok=True)

        reservation_id = f"process-{spec.invocation_id}"
        if budget_ledger is not None:
            budget_ledger.reserve(
                reservation_id,
                {"process_invocations": 1},
                session_id=spec.session_id,
                attempt_id=spec.attempt_id,
                purpose=f"ssh_process:{self.host_id}",
            )

        now_iso = datetime.now(timezone.utc).isoformat()
        record: dict[str, Any] = {
            "schema_version": "process_invocation.v1",
            "invocation_id": spec.invocation_id,
            "session_id": spec.session_id,
            "attempt_id": spec.attempt_id,
            "argv": list(spec.display_argv or spec.argv),
            "cwd": str(spec.cwd.resolve()),
            "timeout_sec": spec.timeout_sec,
            "status": "starting",
            "started_at": now_iso,
            "launch_transport": "ssh_remote.v1",
            "execution_host": self.host_id,
            "remote_workspace": self.remote_workspace,
        }
        if spec.input_binding is not None:
            record.update(input_binding=spec.input_binding, environment=spec.env)
        if budget_ledger is not None:
            record["budget"] = {"reservation_id": reservation_id}

        def save() -> None:
            if spec.output_dir is not None:
                write_json(spec.output_dir / "invocation.json", record)

        save()
        started = time.monotonic()
        throttled = (
            ThrottledProcessProgress(progress_callback, started=started, interval_sec=5.0)
            if progress_callback is not None else None
        )

        # 1. Sync workspace -> remote
        if progress_callback is not None:
            try:
                progress_callback(0.0, "sync", f"[{self.host_id}] syncing workspace...")
            except OSError:
                pass
        push_summary = self.prepare_workspace(local_ws)

        # 2. Execute command remotely
        remote_cwd = self._remap_path(str(spec.cwd.resolve()), local_ws)
        remote_argv = self._remap_argv(spec.argv, local_ws)
        remote_cache = posixpath.join(self.profile.remote_root.rstrip("/"), ".cache")
        env_exports = (
            f"MPLBACKEND=Agg OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 "
            f"HF_HOME={shlex.quote(posixpath.join(remote_cache, 'huggingface'))} "
            f"TORCH_HOME={shlex.quote(posixpath.join(remote_cache, 'torch'))} "
            f"PIP_CACHE_DIR={shlex.quote(posixpath.join(remote_cache, 'pip'))}"
        )
        remote_cmd = (
            f"mkdir -p {shlex.quote(remote_cwd)} {shlex.quote(remote_cache)} && "
            f"cd {shlex.quote(remote_cwd)} && "
            f"{env_exports} " + " ".join(shlex.quote(a) for a in remote_argv)
        )

        record["status"] = "running"
        save()

        def _on_chunk(stream_name: str, text: str) -> None:
            if throttled is not None:
                throttled.feed(stream_name, text)

        exec_res = self._transport.exec_command(
            remote_cmd,
            timeout_sec=spec.timeout_sec,
            on_chunk=_on_chunk if throttled is not None else None,
        )

        # 3. Sync artifacts remote -> local
        pull_summary = self.collect_artifacts(local_ws)
        duration_sec = round(time.monotonic() - started, 3)

        stdout_bytes = exec_res.stdout
        stderr_bytes = exec_res.stderr
        stdout_text = stdout_bytes[-spec.tail_bytes :].decode("utf-8", errors="replace").replace("\r\n", "\n")
        stderr_text = stderr_bytes[-spec.tail_bytes :].decode("utf-8", errors="replace").replace("\r\n", "\n")

        streams_meta: dict[str, Any] = {}
        for name, raw in (("stdout", stdout_bytes), ("stderr", stderr_bytes)):
            meta: dict[str, Any] = {
                "bytes_seen": len(raw),
                "tail_bytes_discarded": max(0, len(raw) - spec.tail_bytes),
                "log_bytes_discarded": max(0, len(raw) - spec.log_bytes),
            }
            if spec.output_dir is not None:
                log_path = spec.output_dir / f"{name}.log"
                log_path.write_bytes(raw[: spec.log_bytes])
                meta["log_path"] = str(log_path)
            streams_meta[name] = meta

        stop_reason = "timeout" if exec_res.timed_out else None
        record.update(
            status="stopped" if stop_reason else "finished",
            returncode=exec_res.returncode,
            stop_reason=stop_reason,
            duration_sec=duration_sec,
            finished_at=datetime.now(timezone.utc).isoformat(),
            streams=streams_meta,
            output={"stdout": stdout_text, "stderr": stderr_text},
            sync={"push": push_summary.to_dict(), "pull": pull_summary.to_dict()},
        )
        save()
        if budget_ledger is not None:
            settle_process_record(record, budget_ledger)
        return ProcessResult(
            returncode=exec_res.returncode,
            stop_reason=stop_reason,
            stdout=stdout_text,
            stderr=stderr_text,
            duration_sec=duration_sec,
            record=record,
        )
