"""Process execution, sandbox wiring, diagnostics, and terminal delivery pinning."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Any

from simple_ar.core.artifacts import read_json
from simple_ar.core.process import ProcessSpec, process_observation, run_process, settle_process_record
from simple_ar.tools.workspace_models import (
    DeliveryRequest,
    _Run,
    _process_artifact_record,
    resolve_mounted_path,
)


class WorkspaceProcessMixin:
    """Process execution, sandbox configuration, and invocation diagnostics mixin."""

    def process_sandbox(self, cwd: Path, *, extra_read: tuple[Path, ...] = (),
                        python: Path | None = None, writable: Path | None = None):
        if not self.sandbox_execution:
            return None
        from simple_ar.core.process_sandbox import ProcessSandbox
        workspace = self.workspace.resolve()
        working = cwd.resolve()
        relative = working.relative_to(workspace) if working.is_relative_to(workspace) else Path('.')
        # Independent inspection owns only its own scratch directory. It can
        # read the task workspace but cannot change the candidate under review.
        permitted = (writable.resolve() if writable is not None else
            workspace.joinpath(*relative.parts[:2])
            if len(relative.parts) >= 2 and relative.parts[0] == 'inspection-work' else workspace)
        return ProcessSandbox(workspace=workspace, writable=permitted, python=python or self.python,
                              extra_read=extra_read, allow_gpu=self.sandbox_gpu)


    def _process_diagnostic_path(self, value: str, *, write: bool = False) -> Path | None:
        """Read an invocation's own diagnostics, without changing saved mounts.

        A receipt identifies logs, not execution success or scientific evidence.
        No task-root alias, process inventory, output directory or replay is granted.
        """
        path = Path(value)
        processes = self.root / 'tools' / 'processes'
        if not path.is_absolute() or not path.is_relative_to(processes):
            return None
        parts = path.relative_to(processes).parts
        if write or len(parts) not in {1, 2}:
            raise ValueError('Only invocation diagnostics may be read; no process-root access or writes')
        # This temporary resolver scope is never published as a mount/binding.
        # Starting at tools checks its links as well as processes and the leaf.
        scope = {'diagnostic': self.root / 'tools'}
        directory = processes / parts[0]
        receipt = resolve_mounted_path(scope, str(directory / 'invocation.json'), discovery=True)
        if not receipt.is_file():
            raise ValueError('Diagnostic directory has no existing process invocation receipt')
        record = read_json(receipt)
        if (not isinstance(record, dict) or record.get('schema_version') != 'process_invocation.v1'
                or record.get('invocation_id') != parts[0]):
            raise ValueError('Diagnostic directory has no matching process invocation receipt')
        if len(parts) == 2 and parts[1] != 'invocation.json':
            if parts[1] not in {'stdout.log', 'stderr.log'}:
                raise ValueError('Only invocation.json and its recorded stdout/stderr logs are diagnostic files')
            streams = record.get('streams')
            stream = streams.get(parts[1][:-4]) if isinstance(streams, dict) else None
            if not isinstance(stream, dict) or stream.get('log_path') != str(directory / parts[1]):
                raise ValueError('Diagnostic log is not identified by this process receipt')
        admitted = resolve_mounted_path(scope, value, discovery=True)
        if not (admitted.is_dir() if len(parts) == 1 else admitted.is_file()):
            raise ValueError('Recorded process diagnostic is unavailable')
        return admitted

    def _diagnostic_visible(self, path: Path) -> bool:
        try:
            return self._process_diagnostic_path(str(path)) is not None
        except (OSError, ValueError):
            return False


    def _run(self, request: _Run, identity: str, *, sandboxed: bool = False) -> dict[str, Any]:
        cwd = self.resolve(request.cwd, write=True)
        argv = self.process_argv(request.argv, resolve_mounts=not request.literal_argv)
        output = self.root / "tools" / "processes" / identity
        receipt = output / "invocation.json"
        if receipt.exists():
            record = read_json(receipt)
            if record["status"] not in {"finished", "stopped"}:
                raise ValueError("Existing invocation is live or unknown; cannot replay it")
            # Even historical searches without artifact declarations retain
            # their actual command. An attempt identity is not a query cache.
            if (record.get('invocation_id') != identity or record.get('argv') != argv
                    or record.get('cwd') != str(cwd.resolve()) or record.get('timeout_sec') != request.timeout_sec):
                raise ValueError('Retained process command changed; no reconciliation or replay')
            import simple_ar.tools.workspace as _ws_mod
            _ws_mod.settle_process_record(record, self.ledger)
            interpreted = _process_artifact_record(record)
            binding, outputs = interpreted.binding, interpreted.complete_outputs
            if binding is not None:
                if binding['request'] != request.model_dump(exclude_none=True):
                    raise ValueError('Retained process artifact request changed; no replay')
                current = self.process_artifact_binding(request.model_dump(exclude_none=True), identity=identity)
                if ({key: value for key, value in current.items() if key != 'inputs'}
                        != {key: value for key, value in binding.items() if key != 'inputs'}):
                    raise ValueError('Retained process inputs changed; no replay')
                self._check_process_inputs(binding, identity=identity,
                    completed_outputs=interpreted.successful_outputs or {})
                if record.get('returncode') == 0 and not record.get('stop_reason') and not record.get('output_binding_error'):
                    if outputs is None or self._version_hashes(outputs) != outputs:
                        raise ValueError('Retained process outputs changed or unbound; no replay')
            elif request.inputs or request.outputs or request.input_snapshot is not None:
                raise ValueError('Historical process lacks declared artifact binding; no retroactive binding or replay')
            return {**process_observation(record, output), "receipt": str(receipt.relative_to(self.root)),
                **({'output_binding_error': record['output_binding_error']} if record.get('output_binding_error') else {})}
        # Public process arguments were validated at admission. Internal fixed
        # searches have their own filename bound and no artifact declarations;
        # do not reinterpret that owned command as another public invocation.
        binding = (self.process_artifact_binding(request.model_dump(exclude_none=True), identity=identity)
                   if request.inputs or request.outputs or request.input_snapshot is not None else None)
        progress_sink = self.process_progress
        progress_cb = (
            (lambda elapsed, stream, line: progress_sink(f"  [{int(elapsed)}s {stream}] {line}"))
            if callable(progress_sink) else None
        )
        spec = ProcessSpec(
            argv=argv, cwd=cwd, timeout_sec=request.timeout_sec,
            env=self.process_environment(), output_dir=output, invocation_id=identity,
            tail_bytes=12000, log_bytes=200000,
            input_binding={'workspace_artifacts': binding} if binding is not None else None,
            sandbox=self.process_sandbox(cwd) if sandboxed else None,
        )
        backend = getattr(self, 'execution_backend', None)
        if backend is not None and getattr(backend, 'kind', None) not in {'local', 'linux_sandbox'}:
            result = backend.run(spec, budget_ledger=self.ledger, progress_callback=progress_cb)
        else:
            import simple_ar.tools.workspace as _ws_mod
            if _ws_mod.run_process is not run_process:
                result = _ws_mod.run_process(spec, budget_ledger=self.ledger, progress_callback=progress_cb)
            elif backend is not None:
                result = backend.run(spec, budget_ledger=self.ledger, progress_callback=progress_cb)
            else:
                result = run_process(spec, budget_ledger=self.ledger, progress_callback=progress_cb)
        if binding is not None and result.returncode == 0 and not result.stop_reason:
            from simple_ar.core.artifacts import write_json

            record = read_json(receipt)
            phase = 'outputs'
            try:
                record['output_binding'] = {'version': 1, 'outputs': self._version_hashes(binding['outputs'])}
                phase = 'inputs'
                self._check_process_inputs(binding, identity=identity,
                    completed_outputs=record['output_binding']['outputs'])
            except (OSError, ValueError) as exc:
                record.pop('output_binding', None)
                record['output_binding_error'] = str(exc)
                record['output_binding_error_kind'] = phase
            write_json(receipt, record)
            if record.get('output_binding_error'):
                return {**process_observation(record, output), "receipt": str(receipt.relative_to(self.root)),
                    'output_binding_error': record['output_binding_error']}
        return {**process_observation(result.record, output), "receipt": str(receipt.relative_to(self.root))}

    def _process_delivery(self, request: _Run, identity: str, *, recovering: bool) -> tuple[dict[str, Any], dict[str, str]]:
        """The process owner pins its declared final outputs before the outer observation.

        Never attach a new success claim to an old or interrupted unbound run.
        Recovery consumes recorded output bytes, not another process or model.
        """
        from simple_ar.core.artifacts import write_json

        record = self.root / 'tools' / 'processes' / identity / 'terminal_delivery.json'
        binding = request.model_dump(exclude_none=True)
        if recovering:
            if not record.is_file():
                raise ValueError('Successful process has no bound terminal delivery; retain its receipt and inspect outputs. No replay or retroactive delivery')
            saved = read_json(record)
            if saved['request'] != binding:
                raise ValueError('Retained terminal process request changed; no replay or delivery')
            delivery = self.resolve_delivery(DeliveryRequest.model_validate(saved['delivery']))
            if self.artifact_hashes(delivery['artifacts']) != saved['artifact_sha256']:
                raise ValueError('Terminal process outputs changed or are missing; no replay or delivery')
            return delivery, saved['artifact_sha256']
        assert request.delivery is not None
        delivery = self.resolve_delivery(request.delivery)
        hashes = self.artifact_hashes(delivery['artifacts'])
        write_json(record, {'request': binding, 'delivery': delivery, 'artifact_sha256': hashes})
        return delivery, hashes

    def process_argv(self, argv: list[str], *, resolve_mounts: bool = True) -> list[str]:
        """Bind the task interpreter and whole mount arguments, never source text."""
        result = [str(self.resolve(value)) if resolve_mounts and next(iter(PurePosixPath(value).parts), None)
                in self.mounts else value for value in argv]
        if result and result[0] in {"python", "python3"}:
            result[0] = str(self.python)
        return result

    def process_environment(self) -> dict[str, str]:
        """Same filtered task environment for approval and new process launches."""
        env = {name: os.environ[name] for name in ("PATH", "LANG", "SYSTEMROOT", "WINDIR") if name in os.environ}
        inherited_path = env.get("PATH", "")
        env["PATH"] = str(self.python.parent) + (os.pathsep + inherited_path if inherited_path else "")
        # Tools may need a writable cache home; never inherit the operator's
        # profile or rely on a library's relative fallback when HOME is absent.
        env.update(HOME=str(self.workspace), MPLBACKEND="Agg", OPENBLAS_NUM_THREADS="1",
                   OMP_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
        return env

