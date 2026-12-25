"""Bounded local process I/O shared by experiment and CodeTask execution.

This controls process lifetime and output, not CPU, GPU or network isolation.
Callers own environment policy, metrics and experiment authorization.
"""

from __future__ import annotations

import codecs
from contextlib import ExitStack, contextmanager
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from simple_ar.core.process_sandbox import ProcessSandbox, sandbox_command

from simple_ar.core.artifacts import read_json, write_json
from simple_ar.core.budget import BudgetConflictError, BudgetLedger


# Start a trusted local interpreter before resolving/chdir/exec of user work.
# Popen itself can block in vfork while execing a FUSE-backed executable; its
# caller cannot poll a timeout or cancel until it has a child PID. This same-PID
# exec transport moves those operations under the ordinary process-group watch.
_POSIX_EXEC_BOOTSTRAP = """import json, os, sys
fd = int(sys.argv[1])
os.set_inheritable(fd, False)
try:
    with os.fdopen(int(sys.argv[2]), 'r', encoding='utf-8') as source:
        environment = json.load(source)
    os.chdir(sys.argv[3])
    os.execvpe(sys.argv[4], sys.argv[4:], environment)
except OSError as exc:
    payload = {'errno': exc.errno, 'message': str(exc.strerror or exc)[:250],
               'filename': str(exc.filename or sys.argv[4])[:250]}
    os.write(fd, json.dumps(payload).encode('utf-8'))
    os._exit(127)
"""


@contextmanager
def _spawn_process(spec: ProcessSpec):
    options = dict(env=spec.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    argv = sandbox_command(spec.sandbox, spec.cwd, spec.argv) if spec.sandbox else spec.argv
    if os.name == 'nt':
        yield subprocess.Popen(argv, cwd=spec.cwd, **options,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP), lambda: None
        return
    # /proc exposes the running binary without traversing a remote venv path.
    # Other POSIX hosts resolve their interpreter once before launching work.
    interpreter = os.readlink('/proc/self/exe') if sys.platform.startswith('linux') else str(Path(sys.executable).resolve())
    reader, writer = os.pipe()
    try:
        # An anonymous descriptor preserves the exact approved environment,
        # including for non-Python commands. Bootstrap Python may otherwise
        # coerce locale variables. No secrets enter command arguments or logs.
        try:
            with tempfile.TemporaryFile() as environment:
                environment.write(json.dumps(dict(os.environ) if spec.env is None else spec.env).encode('utf-8'))
                environment.seek(0)
                process = subprocess.Popen([interpreter, '-I', '-S', '-c', _POSIX_EXEC_BOOTSTRAP,
                    str(writer), str(environment.fileno()), str(spec.cwd), *argv],
                    **options, start_new_session=True, pass_fds=(writer, environment.fileno()))
        finally:
            os.close(writer)

        def launch_error():
            raw = os.read(reader, 4096)  # After wait; success closed this fd at exec.
            return json.loads(raw) if raw else None

        yield process, launch_error
    finally:
        os.close(reader)


@dataclass(frozen=True)
class ProcessSpec:
    argv: list[str]
    cwd: Path
    timeout_sec: float
    env: dict[str, str] | None = None
    output_dir: Path | None = None
    tail_bytes: int = 200_000
    log_bytes: int = 2_000_000  # Per stream; keep draining after this limit.
    invocation_id: str = field(default_factory=lambda: uuid4().hex)
    session_id: str = ""
    attempt_id: str = ""
    input_binding: dict | None = None
    display_argv: list[str] | None = None
    sandbox: ProcessSandbox | None = None


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stop_reason: str | None
    stdout: str
    stderr: str
    duration_sec: float
    record: dict


def with_process_outputs(spec: ProcessSpec) -> ProcessSpec:
    """Bind argv and environment to the same invocation-owned output directory."""
    if spec.output_dir is None:
        if any("{output_dir}" in arg for arg in spec.argv):
            raise ValueError("Command contains {output_dir} without a process output directory")
        return spec
    invocation_dir = (spec.output_dir / spec.invocation_id).absolute()
    outputs_dir = invocation_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ if spec.env is None else spec.env)
    environment["SIMPLE_AR_OUTPUT_DIR"] = str(outputs_dir)
    return replace(spec, output_dir=invocation_dir, env=environment,
                   argv=[arg.replace("{output_dir}", str(outputs_dir)) for arg in spec.argv])


def confine_process(spec: ProcessSpec, sandbox: ProcessSandbox) -> ProcessSpec:
    """Expose this invocation's output directory without exposing its receipts."""
    outputs = (spec.output_dir / 'outputs',) if spec.output_dir is not None else ()
    return replace(spec, sandbox=replace(sandbox, extra_write=(*sandbox.extra_write, *outputs)))


class _Capture:
    def __init__(self, spec: ProcessSpec, name: str) -> None:
        self.tail = bytearray()
        self.total = 0
        self.written = 0
        self.spec = spec
        self.path = spec.output_dir / f"{name}.log" if spec.output_dir else None

    def drain(self, stream, callback: Callable[[str], None] | None) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        log = None
        try:
            log = self.path.open("wb") if self.path else None
            while raw := stream.read(8192):
                self.total += len(raw)
                self.tail.extend(raw)
                del self.tail[: max(0, len(self.tail) - self.spec.tail_bytes)]
                if log is not None:
                    chunk = raw[: max(0, self.spec.log_bytes - self.written)]
                    log.write(chunk)
                    log.flush()
                    self.written += len(chunk)
                if callback is not None:
                    callback(decoder.decode(raw))
            if callback is not None:
                callback(decoder.decode(b"", final=True))
        finally:
            stream.close()
            if log is not None:
                log.close()

    def metadata(self) -> dict:
        return {
            "bytes_seen": self.total,
            "tail_bytes_discarded": max(0, self.total - len(self.tail)),
            "log_bytes_discarded": max(0, self.total - self.written) if self.path else None,
            "log_path": str(self.path) if self.path else None,
            "observation_source": "final_tail",
            "observation_bytes_discarded": max(0, self.total - len(self.tail)),
            "final_tail_available": True,
        }


class ThrottledProcessProgress:
    """Thread-safe throttled live-tail observer for long-running processes.

    Captures the latest non-empty trimmed line across stdout/stderr (handling
    carriage-return progress bars) and emits at most once per ``interval_sec``.
    Display-sink errors (e.g. ``BrokenPipeError``) are suppressed so a closed
    terminal or UI listener never aborts an active computation.
    """

    def __init__(
        self,
        callback: Callable[[float, str, str], None],
        *,
        started: float | None = None,
        interval_sec: float = 5.0,
        max_line_chars: int = 240,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if interval_sec <= 0 or max_line_chars < 16:
            raise ValueError("interval_sec must be positive and max_line_chars >= 16")
        self._callback: Callable[[float, str, str], None] | None = callback
        self._clock = clock
        self._started = clock() if started is None else started
        self._interval = interval_sec
        self._max_chars = max_line_chars
        self._lock = threading.Lock()
        self._buffers: dict[str, str] = {"stdout": "", "stderr": ""}
        self._latest_line: str = ""
        self._latest_stream: str = "stdout"
        self._dirty = False
        self._last_emit: float | None = None

    def feed(self, stream: str, chunk: str) -> None:
        if not chunk:
            return
        emit_args: tuple[float, str, str] | None = None
        with self._lock:
            if self._callback is None:
                return
            buf = self._buffers.get(stream, "") + chunk
            # Normalize CR-based progress bars (e.g. tqdm) alongside newlines.
            parts = re.split(r"[\r\n]+", buf)
            self._buffers[stream] = parts[-1][-self._max_chars * 2 :] if parts else ""
            for candidate in parts[:-1]:
                trimmed = candidate.strip()
                if trimmed:
                    self._latest_line = trimmed[: self._max_chars]
                    self._latest_stream = stream
                    self._dirty = True
            now = self._clock()
            if self._dirty and (self._last_emit is None or now - self._last_emit >= self._interval):
                self._last_emit = now
                self._dirty = False
                emit_args = (max(0.0, now - self._started), self._latest_stream, self._latest_line)
        if emit_args is not None:
            self._emit(*emit_args)

    def tick(self) -> None:
        """Flush a pending line once ``interval_sec`` has elapsed since last emit."""
        emit_args: tuple[float, str, str] | None = None
        with self._lock:
            if self._callback is None or not self._dirty:
                return
            now = self._clock()
            if self._last_emit is None or now - self._last_emit >= self._interval:
                self._last_emit = now
                self._dirty = False
                emit_args = (max(0.0, now - self._started), self._latest_stream, self._latest_line)
        if emit_args is not None:
            self._emit(*emit_args)

    def _emit(self, elapsed: float, stream: str, line: str) -> None:
        cb = self._callback
        if cb is None:
            return
        try:
            cb(elapsed, stream, line)
        except OSError:
            with self._lock:
                self._callback = None


def process_observation(record: dict, output_dir: Path, *, tail_bytes: int = 12000) -> dict:
    """Project finalized output without executing or rewriting an invocation.

    New receipts own the exact decoded final tails. Legacy logs contain a
    bounded prefix, so their last bytes cannot stand in for a lost final tail.
    """
    if record["status"] not in {"finished", "stopped"}:
        raise ValueError("Only finalized process records have recoverable output")
    if tail_bytes < 1:
        raise ValueError("A positive legacy tail limit is required")
    streams = {name: dict(record.get("streams", {}).get(name, {}))
               for name in ("stdout", "stderr")}
    if "output" in record:
        output = {name: record["output"][name] for name in streams}
    else:
        output = {}
        for name, metadata in streams.items():
            with (output_dir / f"{name}.log").open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - tail_bytes))
                raw = handle.read(tail_bytes)
            output[name] = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
            seen = metadata.get("bytes_seen")
            metadata.update(
                observation_source="legacy_log_tail", final_tail_available=False,
                observation_bytes_discarded=max(0, seen - len(raw)) if seen is not None else None,
            )
            # Missing historical measurements are unknown, never zero omissions.
            metadata.setdefault("log_bytes_discarded", None)
            metadata.setdefault("tail_bytes_discarded", None)
    return {"returncode": record["returncode"], "stop_reason": record.get("stop_reason"),
            **output, "streams": streams}


def run_process(
    spec: ProcessSpec,
    *,
    output_callback: Callable[[str, str], None] | None = None,
    cancel: threading.Event | None = None,
    budget_ledger: BudgetLedger | None = None,
    output_complete_callback: Callable[[], None] | None = None,
    accounting_purpose: str = "local_process",
    progress_callback: Callable[[float, str, str], None] | None = None,
    progress_interval_sec: float = 5.0,
) -> ProcessResult:
    """Execute one invocation, optionally reserving and settling shared budget.

    Ledger-backed calls require persistent output. Reusing an invocation ID never
    starts another process; recovery settles its existing record explicitly.
    """
    if budget_ledger is None:
        return _run_process(spec, output_callback=output_callback, cancel=cancel,
                            output_complete_callback=output_complete_callback,
                            progress_callback=progress_callback,
                            progress_interval_sec=progress_interval_sec)
    if spec.output_dir is None:
        raise ValueError("Ledger-backed execution requires a persistent output_dir")
    reservation = f"process-{spec.invocation_id}"
    if any(entry.reservation_id == reservation for entry in budget_ledger.entries):
        raise BudgetConflictError("Invocation already reserved; reconcile its record instead of rerunning it")
    budget_ledger.reserve(
        reservation, {"process_invocations": 1, "process_wall_seconds": spec.timeout_sec},
        session_id=spec.session_id, attempt_id=spec.attempt_id,
        logical_call_id=spec.invocation_id, purpose=accounting_purpose,
    )
    try:
        result = _run_process(spec, output_callback=output_callback, cancel=cancel,
                              output_complete_callback=output_complete_callback,
                              progress_callback=progress_callback,
                              progress_interval_sec=progress_interval_sec)
    except BaseException:
        record_path = spec.output_dir / "invocation.json"
        if record_path.is_file():
            record = read_json(record_path)
            if record["invocation_id"] != spec.invocation_id or record["status"] == "launch_failed":
                budget_ledger.release(reservation, reason="Process was not launched")
            elif record["status"] in {"finished", "stopped"}:
                settle_process_record(record, budget_ledger)
            else:
                budget_ledger.mark_unknown(reservation, reason="Process supervision interrupted; inspect invocation before continuing")
        else:
            budget_ledger.release(reservation, reason="Preflight failed before invocation record was written")
        raise
    settle_process_record(result.record, budget_ledger)
    return result


def verify_process_accounting(record: dict, ledger: BudgetLedger, *, session_id: str,
                              attempt_id: str, timeout_sec: int,
                              accounting_purpose: str = 'local_process') -> None:
    """Read-only verification of a finalized physical invocation and its ledger."""
    invocation, duration = record['invocation_id'], record['duration_sec']
    if (not isinstance(invocation, str) or not re.fullmatch(r'[0-9a-f]{32}', invocation)
            or record['status'] not in {'finished', 'stopped'}
            or record['session_id'] != session_id or record['attempt_id'] != attempt_id
            or record['timeout_sec'] != timeout_sec or type(duration) not in (int, float)
            or not math.isfinite(duration) or duration < 0):
        raise ValueError('Invalid finalized process identity or wall-clock observation')
    entries = [entry for entry in ledger.entries if entry.reservation_id == f'process-{invocation}']
    if len(entries) != 1:
        raise ValueError('Process lacks its unique physical reservation')
    entry = entries[0]
    if (entry.logical_call_id != invocation or entry.attempt_id != attempt_id
            or entry.session_id != session_id or entry.status != 'settled'
            or entry.purpose != accounting_purpose or entry.actual_source != 'executor_wall_clock'
            or entry.reserved != {'process_invocations': 1, 'process_wall_seconds': timeout_sec}
            or entry.actual != {'process_invocations': 1, 'process_wall_seconds': duration}
            or type(entry.actual.get('process_invocations')) is not int):
        raise ValueError('Physical process accounting differs from its reservation and observed wall clock')


def settle_process_record(record: dict, ledger: BudgetLedger) -> None:
    """Idempotently reconcile a finalized executor record without running code."""
    if record["status"] not in {"finished", "stopped"}:
        raise ValueError("Only finalized process records can settle measured consumption")
    ledger.settle(
        f"process-{record['invocation_id']}",
        {"process_invocations": 1, "process_wall_seconds": record["duration_sec"]},
        actual_source="executor_wall_clock",
    )


def _is_local_pid_alive(pid: int) -> bool | None:
    """Return True if a local OS process with `pid` is currently running, False if exited, None if unknown."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                err = ctypes.get_last_error()
                # ERROR_INVALID_PARAMETER (87) -> process does not exist; ACCESS_DENIED (5) -> exists
                if err == 5:
                    return True
                return False
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return None
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def probe_process_liveness(
    record: dict,
    *,
    project_root: Path | None = None,
    remote_timeout_sec: float = 5.0,
) -> dict[str, Any]:
    """Non-destructively probe whether a recorded `running` process still appears alive.

    Checks local OS PID liveness for local executions, and optionally probes a
    recorded remote SSH PID/PGID via the pooled SSH transport without killing
    or restarting anything. Never fabricates liveness when unknown.
    """
    remote_host = record.get("remote_host")
    remote_pid = record.get("remote_pid") or record.get("remote_pgid")
    if isinstance(remote_host, str) and remote_host.strip():
        if isinstance(remote_pid, int) and remote_pid > 0 and project_root is not None:
            try:
                from simple_ar.runtime.hosts import HostCatalog
                from simple_ar.runtime.ssh_pool import default_ssh_pool

                host = HostCatalog.discover(project_root).get(remote_host.strip())
                with default_ssh_pool().session_channel(host) as channel:
                    channel.settimeout(remote_timeout_sec)
                    channel.exec_command(
                        f"kill -0 {int(remote_pid)} 2>/dev/null && echo ALIVE || echo DEAD"
                    )
                    raw_out = channel.makefile("r").read()
                    out = (
                        raw_out.decode("utf-8", errors="replace").strip()
                        if isinstance(raw_out, (bytes, bytearray))
                        else str(raw_out).strip()
                    )
                    if out == "ALIVE":
                        return {"alive": True, "kind": "remote_ssh", "pid": int(remote_pid), "host": remote_host, "detail": f"Remote process {remote_pid} on {remote_host} is still alive"}
                    if out == "DEAD":
                        return {"alive": False, "kind": "remote_ssh", "pid": int(remote_pid), "host": remote_host, "detail": f"Remote process {remote_pid} on {remote_host} is not running"}
            except Exception as exc:
                return {"alive": None, "kind": "remote_ssh", "pid": int(remote_pid), "host": remote_host, "detail": f"Remote liveness probe inconclusive: {exc}"}
        return {"alive": None, "kind": "remote_ssh", "pid": remote_pid if isinstance(remote_pid, int) else None, "host": remote_host, "detail": "Remote execution has no probeable remote PID"}

    pid = record.get("pid")
    if isinstance(pid, int) and pid > 0:
        alive = _is_local_pid_alive(pid)
        detail = (
            f"Local process pid={pid} is still alive" if alive is True
            else f"Local process pid={pid} has exited" if alive is False
            else f"Local process pid={pid} liveness inconclusive"
        )
        return {"alive": alive, "kind": "local_pid", "pid": pid, "detail": detail}
    return {"alive": None, "kind": "unknown", "pid": None, "detail": "No PID recorded on receipt"}


def reconcile_interrupted_process(
    receipt_path: Path,
    ledger: BudgetLedger,
    *,
    reason: str = "Interrupted by client shutdown; confirmed stopped without replay",
    force: bool = False,
    liveness_probe: Callable[[dict], dict[str, Any]] | None = None,
) -> dict:
    """Finalize an orphaned 'running' process receipt as 'stopped' without replaying it.

    When `force=False` (default) and a liveness probe reports the process is still
    alive (`alive is True`), refuses to mark it stopped so long-running jobs are
    not accidentally orphaned. Preserves audit integrity: accounts for the spent
    process invocation and bounded elapsed wall time in BudgetLedger and records
    empty/available tails rather than re-executing a side-effecting command.
    """
    from datetime import datetime, timezone

    record = read_json(receipt_path)
    if record.get("status") in {"finished", "stopped"}:
        settle_process_record(record, ledger)
        return record
    if not force:
        probe_fn = liveness_probe or probe_process_liveness
        probe = probe_fn(record)
        if probe.get("alive") is True:
            raise RuntimeError(
                f"Process appears to still be running ({probe.get('detail')}); "
                "wait for it to finish or confirm force=True before reconciling as stopped."
            )
    now = datetime.now(timezone.utc)
    timeout_sec = float(record.get("timeout_sec") or 60.0)
    duration_sec = 0.0
    started_raw = record.get("started_at")
    if isinstance(started_raw, str) and started_raw.strip():
        try:
            started_dt = datetime.fromisoformat(started_raw.replace("Z", "+00:00"))
            duration_sec = max(0.0, min(timeout_sec, (now - started_dt).total_seconds()))
        except ValueError:
            duration_sec = 0.0
    output_dir = receipt_path.parent
    output: dict[str, str] = {}
    streams: dict[str, dict] = {}
    for stream_name in ("stdout", "stderr"):
        log_path = output_dir / f"{stream_name}.log"
        text = ""
        size = 0
        if log_path.is_file():
            raw = log_path.read_bytes()
            size = len(raw)
            text = raw[-12000:].decode("utf-8", errors="replace").replace("\r\n", "\n")
        output[stream_name] = text
        streams[stream_name] = {
            "bytes_seen": size,
            "log_bytes_written": size,
            "log_bytes_discarded": 0,
            "tail_bytes_discarded": max(0, size - 12000),
            "observation_source": "interrupted_reconcile",
            "final_tail_available": False,
        }
    record.update(
        status="stopped",
        returncode=None,
        stop_reason=reason,
        duration_sec=round(duration_sec, 3),
        finished_at=now.isoformat(),
        output=output,
        streams=streams,
    )
    write_json(receipt_path, record)
    settle_process_record(record, ledger)
    return record


def _run_process(
    spec: ProcessSpec,
    *,
    output_callback: Callable[[str, str], None] | None,
    cancel: threading.Event | None,
    output_complete_callback: Callable[[], None] | None = None,
    progress_callback: Callable[[float, str, str], None] | None = None,
    progress_interval_sec: float = 5.0,
) -> ProcessResult:
    """Run argv without a shell; return bounded tails and observed execution facts.

    Output callbacks receive decoded chunks. A callback error ends the process and
    is raised in the caller; it must not silently turn into a successful experiment.
    Windows uses a Job Object attached immediately after spawn. The small attachment
    window is recorded explicitly; this is not a hostile-code sandbox.
    """
    if not spec.argv or spec.timeout_sec <= 0 or spec.tail_bytes < 1 or spec.log_bytes < 0:
        raise ValueError("argv, positive timeout/tail limit and nonnegative log limit are required")
    if not spec.cwd.is_dir():
        raise ValueError(f"Working directory not found: {spec.cwd}")
    if cancel is not None and cancel.is_set():
        raise ValueError("Process cancelled before launch")
    if spec.output_dir:
        spec.output_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": "process_invocation.v1",
        "invocation_id": spec.invocation_id,
        "session_id": spec.session_id,
        "attempt_id": spec.attempt_id,
        "argv": list(spec.argv if spec.display_argv is None else spec.display_argv),
        "cwd": str(spec.cwd.resolve()),
        "status": "starting",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "timeout_sec": spec.timeout_sec,
        "environment_policy": "inherited" if spec.env is None else "caller_supplied",
        "resource_enforcement": {"cpu": "not_enforced", "gpu": "not_enforced", "memory": "not_enforced"},
    }
    if spec.display_argv is not None:
        record["argv_redacted"] = True
    if spec.input_binding is not None:
        # The caller owns this authority/source identity; retain it with the
        # actual expanded argv/environment before launch, in the same record.
        record.update(input_binding=spec.input_binding, environment=spec.env)
    if os.name != 'nt':
        record['launch_transport'] = 'isolated_python_exec.v1'
    if spec.sandbox is not None:
        record['execution_scope'] = 'workspace'

    def save() -> None:
        if spec.output_dir:
            write_json(spec.output_dir / "invocation.json", record)

    save()
    started = time.monotonic()
    with ExitStack() as resources:
        try:
            process, launch_error = resources.enter_context(_spawn_process(spec))
        except (OSError, ValueError) as exc:
            record.update(status="launch_failed", error=str(exc))
            save()
            raise
        return _watch_process(spec, process, record, save, started, launch_error,
            output_callback=output_callback, cancel=cancel,
            output_complete_callback=output_complete_callback,
            progress_callback=progress_callback,
            progress_interval_sec=progress_interval_sec)


def _watch_process(spec, process, record, save, started, launch_error, *,
                   output_callback, cancel, output_complete_callback,
                   progress_callback=None, progress_interval_sec=5.0):
    """One lifetime/output owner, including actual command startup on POSIX."""
    job = None
    captures = {name: _Capture(spec, name) for name in ("stdout", "stderr")}
    errors: list[Exception] = []
    failed = threading.Event()
    throttled = (ThrottledProcessProgress(progress_callback, started=started,
                                          interval_sec=progress_interval_sec)
                 if progress_callback is not None else None)

    def drain(name: str) -> None:
        try:
            def on_chunk(chunk: str) -> None:
                if output_callback is not None:
                    output_callback(name, chunk)
                if throttled is not None:
                    throttled.feed(name, chunk)

            callback = on_chunk if (output_callback is not None or throttled is not None) else None
            captures[name].drain(getattr(process, name), callback)
        except Exception as exc:
            errors.append(exc)
            failed.set()

    threads = [threading.Thread(target=drain, args=(name,), daemon=True) for name in captures]
    stop_reason = None
    try:
        if os.name == "nt":
            from simple_ar.core.process_windows import ProcessJob

            job = ProcessJob(process)
        record.update(
            pid=process.pid, status="running",
            process_tree="windows_job_after_spawn" if job else "posix_process_group",
        )
        save()
        for thread in threads:
            thread.start()
        while process.poll() is None:
            if failed.is_set():
                stop_reason = "output_error"
                break
            if cancel is not None and cancel.is_set():
                stop_reason = "cancelled"
                break
            if time.monotonic() - started >= spec.timeout_sec:
                stop_reason = "timeout"
                break
            if throttled is not None:
                throttled.tick()
            failed.wait(0.05)
    except Exception as exc:
        record.update(status="execution_error", error=str(exc))
        save()
        raise
    finally:
        # Also close descendants after a successful parent exit: otherwise an
        # inherited output pipe can keep readers (and GPU workers) alive.
        if job is not None:
            job.close()
        elif os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=5)
        for name, thread in zip(captures, threads):
            if thread.ident is None:
                getattr(process, name).close()
        if any(thread.is_alive() for thread in threads):
            raise RuntimeError("Process descendants retained output pipes after termination")
    failure = launch_error()
    if failure is not None:
        record.update(status='launch_failed', error=failure['message'],
            finished_at=datetime.now(timezone.utc).isoformat(), duration_sec=time.monotonic() - started)
        save()
        raise OSError(failure['errno'], failure['message'], failure['filename'])
    if output_complete_callback is not None:
        output_complete_callback()
    duration = time.monotonic() - started
    if errors:
        stop_reason = "output_error"
    record.update(
        status="stopped" if stop_reason else "finished",
        stop_reason=stop_reason, returncode=process.returncode,
        finished_at=datetime.now(timezone.utc).isoformat(), duration_sec=duration,
        streams={name: capture.metadata() for name, capture in captures.items()},
        output={name: capture.tail.decode("utf-8", errors="replace").replace("\r\n", "\n")
                for name, capture in captures.items()},
    )
    save()
    if errors:
        raise errors[0]
    return ProcessResult(
        returncode=process.returncode, stop_reason=stop_reason,
        stdout=record["output"]["stdout"],
        stderr=record["output"]["stderr"],
        duration_sec=duration, record=record,
    )
