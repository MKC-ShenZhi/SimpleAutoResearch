"""Explicitly mounted workspace tools; authorization, not a filesystem sandbox."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import io
import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tempfile
import zipfile
from typing import Any, Iterable

from simple_ar.core.artifacts import (is_private_path_name as _private_name,
    file_stat_version, read_json, replace_exact_spans)
from simple_ar.core.budget import BudgetError, BudgetExceededError, BudgetLedger
from simple_ar.core.process import run_process, settle_process_record  # noqa: F401
from simple_ar.tools.specs import ToolResult, tool_completion



from simple_ar.tools.workspace_models import (  # noqa: F401
    CandidateReviewRequest,
    DeliveryRequest,
    FileWindow,
    PartialProjectDelivery,
    ReportDelivery,
    ReviewedDeliveryRequest,
    _AnchoredReplacement,
    _COPY_MAX_BYTES,
    _ContextEdit,
    _Copy,
    _CopyProject,
    _Edit,
    _FULL_DIGEST_MAX_BYTES,
    _List,
    _Path,
    _ProcessArtifactRecord,
    _Project,
    _ProjectResults,
    _Question,
    _Replacement,
    _Run,
    _Search,
    _TOOLS,
    _Write,
    _process_artifact_record,
    missing_delivery_files,
    prepared_report_delivery_schema,
    resolve_mounted_path,
    resolve_source_mount,
    validate_delivery_patterns,
    validate_workspace_arguments,
    workspace_history_identity,
    workspace_observation_view,
    workspace_tool_specs,
)
from simple_ar.tools.workspace_delivery import (  # noqa: F401
    RetainedDelivery,
    bind_project_inventory,
    current_delivery_turn,
    list_project_files,
    read_terminal_delivery,
)


from simple_ar.runtime.local_backend import LocalExecutionBackend
from simple_ar.tools.workspace_process import WorkspaceProcessMixin
from simple_ar.tools.workspace_provenance import WorkspaceProvenanceMixin


class WorkspaceToolGateway(WorkspaceProcessMixin, WorkspaceProvenanceMixin):
    @classmethod
    def for_task(cls, root: Path, config: dict, ledger: BudgetLedger, *,
                 record_artifacts: Any = None, create_workspace: bool = True) -> "WorkspaceToolGateway":
        """Open the native workspace with the task's saved execution settings."""
        evidence = root / 'evidence'
        if create_workspace:
            evidence.mkdir(exist_ok=True)
        execution_backend = None
        host_id = config.get('execution_host')
        if isinstance(host_id, str) and host_id.strip():
            from simple_ar.runtime.hosts import HostCatalog
            from simple_ar.runtime.ssh_backend import SSHRemoteBackend

            profile = HostCatalog.discover().get(host_id.strip())
            execution_backend = SSHRemoteBackend(
                profile, task_id=root.name, local_workspace=root / 'workspace'
            )
        return cls(root, {**{alias: Path(path) for alias, path in config['sources'].items()},
            'evidence': evidence, 'records': root / 'attempts'}, ledger,
            project_python=Path(config['project_python']) if config.get('project_python') else None,
            record_artifacts=record_artifacts, create_workspace=create_workspace,
            process_artifact_paths=config.get('process_artifact_paths'),
            candidate_review_protocol=config.get('candidate_review_protocol'),
            sandbox_execution=config.get('sandbox_execution', False),
            sandbox_gpu=config.get('sandbox_gpu', False),
            execution_backend=execution_backend)

    def has_started(self, identity: str) -> bool:
        return (self.root / 'tools' / 'processes' / identity / 'invocation.json').is_file()

    def can_reconcile(self, name: str, identity: str) -> bool:
        if name == 'copy_project':
            return (self.root / 'attempts' / identity / 'project-copy.json').is_file()
        if name in {'run_process', 'search_files'}:
            receipt = self.root / 'tools' / 'processes' / identity / 'invocation.json'
            if not receipt.is_file():
                return False
            if read_json(receipt).get('status') not in {'finished', 'stopped'}:
                raise RuntimeError('Process is live or unknown; cannot replay')
            return True
        return False

    def __init__(self, root: Path, sources: dict[str, Path], ledger: BudgetLedger,
                 project_python: Path | None = None, record_artifacts: Any | None = None,
                 create_workspace: bool = True, process_artifact_paths: str | None = None,
                 candidate_review_protocol: str | None = None,
                 sandbox_execution: bool = False, sandbox_gpu: bool = False,
                 execution_backend: Any | None = None) -> None:
        if process_artifact_paths not in (None, 'cwd.v1'):
            raise ValueError('Unsupported saved process artifact paths')
        self.process_artifact_paths = process_artifact_paths
        if candidate_review_protocol not in (None, 'candidate.v1'):
            raise ValueError('Unsupported saved candidate review protocol')
        self.candidate_review_protocol = candidate_review_protocol
        self.root = root.resolve()
        # Keep a venv's entry path, not its resolved system-Python symlink.
        self.python = (project_python or Path(sys.executable)).expanduser().absolute()
        if not self.python.is_file():
            raise ValueError("Task Python interpreter is unavailable")
        self.workspace = self.root / "workspace"
        if create_workspace:
            self.workspace.mkdir(exist_ok=True)
        elif not self.workspace.is_dir():
            raise ValueError('Existing task workspace is unavailable')
        self.mounts = {"workspace": self.workspace, **{name: path.resolve() for name, path in sources.items()}}
        if "workspace" in sources:
            raise ValueError("Sources cannot replace the writable workspace mount")
        if any(_private_name(path.name) for path in self.mounts.values()):
            raise ValueError("Private/runtime files cannot be mounted as task sources")
        self.ledger = ledger
        self.record_artifacts = record_artifacts
        self.sandbox_execution = sandbox_execution
        self.sandbox_gpu = sandbox_gpu
        self.execution_backend = execution_backend or LocalExecutionBackend(
            python=self.python, sandbox=sandbox_execution
        )
        self.process_progress: Any = None


    def within_task_scope(self, name: str, binding: dict[str, Any]) -> bool:
        if not self.sandbox_execution or name != 'run_process':
            return False
        arguments = json.loads(binding['call']['function']['arguments'])
        return not arguments.get('host_access', False)

    def resolve(self, value: str, *, write: bool = False) -> Path:
        diagnostic = self._process_diagnostic_path(value, write=write)
        if diagnostic is not None:
            return diagnostic
        return resolve_mounted_path(self.mounts, value, write=write)


    def resolve_material_root(self, value: str) -> Path:
        return resolve_mounted_path(self.mounts, value, discovery=True)

    def material_boundary(self, value: str) -> Path:
        """Return the existing mount grant after admitting a discovery root."""
        path = self.resolve_material_root(value)
        return max((root for root in self.mounts.values() if path.is_relative_to(root)),
                   key=lambda root: len(root.parts))

    def locator(self, value: str) -> str:
        """Expose a short authorized mount spelling, never a new access grant."""
        path = self.resolve(value)
        return min((f'{name}/{path.relative_to(root).as_posix()}'
                    for name, root in self.mounts.items() if path.is_relative_to(root)),
                   key=lambda locator: (len(locator), locator), default=str(path))

    def resolved_versions(self, versions: dict[str, str]) -> dict[Path, str]:
        """Normalize authorized aliases; never read bytes or transfer roles."""
        result = {}
        for locator, digest in versions.items():
            path = self.resolve(locator)
            if path in result and result[path] != digest:
                raise ValueError('Conflicting hashes for aliases of the same artifact')
            result[path] = digest
        return result

    def artifact_hashes(self, locators: Iterable[str]) -> dict[str, str]:
        """Bind current authorized files without loading whole artifacts into memory."""
        hashes = {}
        for locator in locators:
            path = self.resolve(locator)
            if not path.is_file():
                raise ValueError(f'Retained artifact is missing: {locator}')
            with path.open('rb') as handle:
                hashes[locator] = hashlib.file_digest(handle, 'sha256').hexdigest()
        return hashes

    def working_result(self, observations: Iterable[dict], *, saved_delivery: dict | None,
                       completions: dict | None = None) -> dict[str, Any]:
        """Project existing owner receipts, without checking bytes or adopting work.

        A recorded version is not a current version check. Only referenced files
        are resolved; process declarations and directory contents are never outputs.
        """
        identities, artifacts, last_delivery, latest_produced = [], [], None, None
        session_id = None
        last_operation, next_action = None, ''
        for event in observations:
            observed = event['observation']
            name, data = observed.get('tool_name'), observed.get('data') or {}
            last_operation = {'tool_name': name, 'status': observed.get('status'),
                              'failure_kind': data.get('failure_kind')}
            next_action = data.get('next_action') or next_action
            successful = observed.get('status') == 'ok'
            metadata = observed.get('metadata') or {}
            owner = {'record': 'records/' + event['record'].removeprefix('attempts/'), 'tool_name': name,
                     'request_count': event['request_count']}
            groups = []
            pinned = metadata.get('delivery_hashes') if successful else None
            completion = tool_completion(name, completions)
            delivery = (data.get(completion.field) if completion.field else data
                        ) if completion is not None and completion.kind == 'delivery' else None
            if successful and isinstance(delivery, dict) and delivery == saved_delivery:
                last_delivery = {**owner, 'summary': delivery.get('summary', ''),
                    'report': delivery.get('report'), 'artifact_count': len(delivery.get('artifacts', [])),
                    'unresolved': delivery.get('unresolved', []), 'limitations': delivery.get('limitations', []),
                    'version_binding': 'recorded' if isinstance(pinned, dict) and bool(pinned)
                        and set(pinned) == set(delivery.get('artifacts', [])) and all(
                        isinstance(digest, str) and re.fullmatch(r'[0-9a-fA-F]{64}', digest)
                        for digest in pinned.values()) else 'unknown',
                    'acceptance': 'saved_delivery_only',
                    'scope': 'Recorded delivery for this request count; no current acceptance or byte verification.'}
            if isinstance(pinned, dict):
                groups.append((owner, pinned, 'delivery_binding'))
            # Professional owners may have recorded their actual output bytes
            # in the accepted observation. Registration without an original
            # observation binding is not enough to upgrade historical files.
            versions = data.get('artifact_sha256')
            inspection = metadata.get('inspection_binding') or {}
            if isinstance(inspection, dict) and data.get('record') and inspection.get('assessment_sha256'):
                versions = {**(versions if isinstance(versions, dict) else {}),
                            data['record']: inspection['assessment_sha256']}
            owner_output = successful and name not in {'finish_professional_work', 'return_source_work'} and isinstance(versions, dict)
            process_output = successful and name == 'run_process' and isinstance(data.get('receipt'), str)
            if owner_output or process_output:
                try:
                    from simple_ar.tools.professional_outcomes import accepted_native_result
                    if session_id is None:
                        session_id = read_json(self.root / 'session_manifest.json')['session_id']
                    accepted_native_result(self.root, session_id, observed, Path(event['record']).parent.name,
                                           require_content_binding=True)
                except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                    pass
                else:
                    if owner_output:
                        groups.append((owner, versions, 'professional_output_binding'))
                    if process_output:
                        # The invocation owns its outputs, including recovered
                        # runs. Reuse the accepted observation above.
                        try:
                            receipt = self._process_diagnostic_path(str(self.root / data['receipt']))
                            if receipt is not None and receipt.name == 'invocation.json':
                                raw = receipt.read_bytes()
                                if hashlib.sha256(raw).hexdigest() != data.get('receipt_sha256'):
                                    raise ValueError('Process receipt is not bound to the accepted observation')
                                process = json.loads(raw.decode('utf-8'))
                                outputs = _process_artifact_record(process).recorded_outputs
                                if (receipt.parent.name == Path(event['record']).parent.name
                                        and process.get('invocation_id') == receipt.parent.name and outputs is not None):
                                    groups.append(({**owner, 'receipt': str(receipt)},
                                                   outputs, 'process_output_binding'))
                        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                            pass  # Unbound historical execution is not production proof.
            # Existing native artifact identities remain visible even without a
            # version binding; primitive write receipts already own their digest.
            native = dict.fromkeys(observed.get('artifacts') or [])
            if successful and name in {'write_file', 'edit_file', 'copy_file'} and data.get('absolute_path'):
                groups.append((owner, {data['absolute_path']: data.get('sha256')}, 'write_binding'))
            groups.append((owner, native, 'native_artifact'))
            produced, seen = [], set()
            for provenance, versions, kind in groups:
                for locator, digest in versions.items():
                    if not isinstance(locator, str):
                        continue
                    bound = isinstance(digest, str) and re.fullmatch(r'[0-9a-fA-F]{64}', digest) is not None
                    row = {'locator': locator, 'recorded_sha256': digest if bound else None,
                           'version_binding': 'recorded' if bound else 'unknown',
                           'current_version': 'unchecked', 'provenance': {**provenance, 'kind': kind}}
                    try:
                        path = self.resolve(locator)
                        if not path.is_relative_to(self.workspace):
                            continue  # Source aliases never become current workspace work.
                        row['locator'] = 'workspace/' + path.relative_to(self.workspace).as_posix()
                        row['absolute_path'] = str(path)
                        if path in seen:
                            continue  # Prefer the owner binding over an unversioned alias.
                        seen.add(path)
                        row['presence'] = 'present' if path.is_file() else 'missing'
                        if row['presence'] == 'present' and row['locator'] not in artifacts:
                            artifacts.append(row['locator'])
                    except (OSError, ValueError):
                        row['presence'] = 'inaccessible'
                    identities.append(row)
                    if bound:
                        produced.append(row)
            if produced:
                latest_produced = {**owner,
                    **({'receipt': produced[0]['provenance']['receipt']}
                       if 'receipt' in produced[0]['provenance'] else {}), 'identities': produced}
        return {'artifacts': artifacts, 'identities': identities, 'last_delivery': last_delivery,
                'latest_produced': latest_produced, 'acceptance': 'not_inferred',
                'last_operation': last_operation,
                'next_action': next_action or 'Resume this saved task after addressing the stop condition; completed work and accounting are retained.'}

    def _version_hashes(self, locators: Iterable[str]) -> dict[str, str]:
        """Bound only declared files, with finite streamed I/O."""
        hashes, total = {}, 0
        for locator in locators:
            path = resolve_mounted_path(self.mounts, locator, discovery=True)
            if not path.is_file():
                raise ValueError(f'Declared process artifact is missing: {locator}')
            digest = hashlib.sha256()
            with path.open('rb') as handle:
                while raw := handle.read(65536):
                    total += len(raw)
                    if total > _FULL_DIGEST_MAX_BYTES:
                        raise ValueError('Declared process artifact binding exceeds 64 MiB')
                    digest.update(raw)
            hashes[locator] = digest.hexdigest()
        return hashes

    def approval_binding(self, call: dict[str, Any]) -> dict[str, Any]:
        """Bind the effective operation without granting execution or retaining mutable caller data."""
        # Pin the effective command/environment and directly mentioned text files.
        arguments = validate_workspace_arguments("run_process",
            json.loads(call["function"]["arguments"])).model_dump()
        observed = {}
        cwd = self.resolve(arguments.get("cwd", "workspace"), write=True)
        argv = self.process_argv(arguments.get("argv", []),
            resolve_mounts=not arguments.get('literal_argv', False))
        for value in argv:
            # argv includes literals and source text (e.g. python -c), not
            # exclusively filenames. The whole command is pinned below;
            # only existing, directly referenced files add content digests.
            try:
                candidate = (cwd / value).resolve()
                if candidate.is_file() and candidate.stat().st_size <= 256000:
                    with candidate.open("rb") as handle:
                        observed[value] = hashlib.file_digest(handle, "sha256").hexdigest()
            except (OSError, ValueError):
                continue
        payload = {"call": deepcopy(call), "files": observed,
            "argv": argv, "cwd": str(cwd), "environment": self.process_environment()}
        artifacts = self.process_artifact_binding(arguments)
        if artifacts is not None:
            payload['artifacts'] = artifacts
        return payload

    @staticmethod
    def approval_digest(binding: dict[str, Any]) -> str:
        return hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()

    def approval_token(self, call: dict[str, Any]) -> str:
        """Identify the actual command and its bound inputs for approval."""
        return self.execution_approval(call)['token']

    def execution_approval(self, call: dict[str, Any], *, pending: dict | None = None,
                           owner: Any = None) -> dict[str, Any]:
        """Read the effective binding and token together, without approving work.

        The caller supplies its policy-authorized professional owner, if any.
        No application load, dispatch, ledger settlement or record write occurs.
        A nested action owns its own attempt and retained approval; the parent
        inspection must never supply their identity or historical token shape.
        """
        if owner is None:
            binding = self.approval_binding(call)
            return {'binding': binding, 'token': self.approval_digest(binding)}
        active = (pending or {}).get('action') or pending or {}
        name = call['function']['name']
        binding = owner.approval_binding(json.loads(call['function']['arguments']),
            identity=active['attempt'],
            **({'for_preparation': True} if name == 'prepare_code_task' else {}))
        retained = active.get('execution_approval') or active.get('implementation_approval')
        if (name == 'execute_implementation' and active.get('call') == call
                and retained and 'binding' in retained
                and 'process_artifacts' not in retained['binding']):
            # Recompute current bytes, preserving only the original schema.
            # A legacy approval is never upgraded to a stronger proof on read.
            binding = {key: value for key, value in binding.items() if key != 'process_artifacts'}
        return {'binding': binding,
            'token': self.approval_digest({'call': call, 'inputs': binding})}


    def call(self, name: str, arguments: dict[str, Any], *, identity: str) -> ToolResult:
        try:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}", identity):
                raise ValueError("Invalid durable tool invocation identity")
            model = validate_workspace_arguments(name, arguments,
                candidate_review_protocol=self.candidate_review_protocol)
            metadata = {}
            if name == "compile_python":
                target = self.resolve(model.path, write=True)
                with target.open('rb') as handle:
                    raw = handle.read(256001)
                if len(raw) > 256000:
                    raise ValueError('Python file exceeds the syntax check size limit')
                try:
                    compile(raw, str(target), 'exec', dont_inherit=True)
                except SyntaxError as exc:
                    return ToolResult(tool_name=name, status='error', error=f'Line {exc.lineno}: {exc.msg}')
                return ToolResult(tool_name=name, status='ok', data={'path': model.path})
            if name == 'copy_project':
                return self._copy_project(model, identity)
            if name == "copy_file":
                source = self.resolve(model.source)
                with source.open('rb') as handle:
                    if os.fstat(handle.fileno()).st_size > _COPY_MAX_BYTES:
                        raise ValueError('Copy source exceeds 64 MiB')
                    raw = handle.read(_COPY_MAX_BYTES + 1)
                if len(raw) > _COPY_MAX_BYTES:
                    raise ValueError('Copy source exceeds 64 MiB')
                digest = hashlib.sha256(raw).hexdigest()
                if digest != model.source_sha256:
                    raise ValueError('Copy source changed; inspect its current version')
                target = self.resolve(model.path, write=True)
                copied = self._commit_file(target, model, raw, name=name, identity=identity,
                    max_bytes=_COPY_MAX_BYTES)
                return ToolResult(tool_name=name, status=copied.status, error=copied.error,
                    data={**copied.data, 'source': model.source, 'source_sha256': digest}
                    if copied.ok or 'conflict' in copied.data else copied.data)
            if name in {"deliver_result", "review_result"}:
                if isinstance(model, CandidateReviewRequest):
                    # Normalize once at the result boundary. The original
                    # candidate request stays in its accepted action receipt;
                    # existing delivery/inspection owners bind these actual bytes.
                    model = DeliveryRequest.model_validate(model.model_dump(exclude={'review_scope'}))
                if isinstance(model, ReviewedDeliveryRequest):
                    data = ({'reviewed_candidate': model.reviewed_candidate} if model.reviewed_candidate
                        else self.resolve_delivery(DeliveryRequest.model_validate(model.model_dump())))
                else:
                    data = self.resolve_delivery(model)
            elif name == "ask_user":
                data = model.model_dump()
            elif name == "run_process":
                recovering = (self.root / "tools" / "processes" / identity / "invocation.json").exists()
                wall = self.ledger.remaining('process_wall_seconds') if self.ledger is not None else None
                calls = self.ledger.remaining('process_invocations') if self.ledger is not None else None
                if (not recovering and (calls is None or calls >= 1)
                        and wall is not None and 1 <= wall < model.timeout_sec):
                    return ToolResult(tool_name=name, status='blocked',
                        error='Process timeout exceeds the remaining wall allowance. Choose a shorter check '
                              'if it still answers the question, or report the missing allowance.',
                        data={'max_timeout_sec': int(wall), 'executed': False})
                data = self._run(model, identity, sandboxed=self.sandbox_execution and not model.host_access)
                if not recovering:
                    receipt = self.root / data['receipt']
                    data['receipt_sha256'] = hashlib.sha256(receipt.read_bytes()).hexdigest()
                if data.get('output_binding_error'):
                    return ToolResult(tool_name=name, status='error', data=data,
                        error=data['output_binding_error'],
                        summary=('Command reported exit 0, but required artifact binding failed. Use stdout and stderr '
                                 'to diagnose the cause. For a shell pipeline, exit 0 may only describe its last command.'))
                if model.delivery is not None:
                    if data.get('returncode') != 0 or data.get('stop_reason'):
                        return ToolResult(tool_name=name, status='blocked', data=data,
                            error='Final process failed or stopped; no delivery. Inspect the retained process receipt and correct or explicitly deliver existing work separately.')
                    data['delivery'], metadata['delivery_hashes'] = self._process_delivery(model, identity, recovering=recovering)
                elif data.get('returncode') != 0 or data.get('stop_reason'):
                    return ToolResult(tool_name=name, status='error', data=data,
                        error='Process failed or stopped; inspect returncode and retained stderr before correcting the same work.',
                        summary='Process did not complete successfully; logs and invocation retained.')
            elif name == "search_files":
                data = self._search(model, identity)
            elif name == "list_project_results":
                data = self._project_results(model)
            elif name == "inspect_project":
                from simple_ar.research.preparation import inspect_project_preparation
                from simple_ar.code_task.review_pipeline import build_review_index
                from simple_ar.core.artifacts import write_json

                target = self.resolve(model.path)
                boundary = self.material_boundary(str(target))
                data_paths = tuple(self.resolve(path) for path in model.data_paths)
                # CodeTask's example-file visibility cannot expand this
                # gateway's grant. Delegate to the existing mount resolver.
                def accessible(path: Path) -> bool:
                    try:
                        self.resolve(str(path))
                    except ValueError:
                        return False
                    return True
                index = build_review_index(target, access_boundary=boundary, path_filter=accessible)
                facts = inspect_project_preparation(target, data_paths=data_paths, index=index,
                                                    access_boundary=boundary)
                # The attempt owns this derived observation, not the source
                # acquisition store. It cannot become original paper evidence.
                record = self.root / "attempts" / identity / "project_inspection.json"
                write_json(record, facts)
                data = {key: facts[key] for key in (
                    "schema_version", "project", "file_count", "runtime",
                    "data_paths", "notes", "limitations")}
                data["task_python"] = str(self.python)
                data["inspection_record"] = str(record)
                data["declared_project"] = facts["declared_project"]
                probe = facts["dependency_probe"]
                data["dependency_probe"] = {**probe, "packages": probe["packages"][:50]}
                if len(probe["packages"]) > 50:
                    data["dependency_probe"]["packages_omitted"] = len(probe["packages"]) - 50
                for key in ("entrypoint_candidates", "declared_entrypoints", "notebook_candidates", "project_skills",
                            "document_paths", "test_files"):
                    data[key] = facts[key][:30]
                    if len(facts[key]) > 30:
                        data[key + "_omitted"] = len(facts[key]) - 30
                # Text remains available at exact original paths and in the
                # attempt record; the overview is not a second summary model.
                data["reading_coverage"] = facts["reading_coverage"]
            else:
                target = self.resolve(model.path, write=name in {"write_file", "edit_file"})
                if name == "list_directory":
                    if model.recursive:
                        return ToolResult(tool_name=name, data=self._list_files(target, model))
                    children = sorted(target.iterdir(), key=lambda p: p.name)
                    children = [p for p in children if not _private_name(p.name)
                                and fnmatch.fnmatchcase(p.name, model.file_glob)]
                    if target.is_relative_to(self.root / 'tools' / 'processes'):
                        children = [p for p in children if self._diagnostic_visible(p)]
                    selected = children[model.offset:model.offset + model.limit]
                    data = {"entries": [{"name": p.name, "path": str(p), "directory": p.is_dir(), "symlink": p.is_symlink()}
                                        for p in selected], "next_offset": model.offset + len(selected),
                            "has_more": model.offset + len(selected) < len(children)}
                elif name == "read_file":
                    raw, data = self._read_file_window(target, model)
                    data = {"text": raw.decode("utf-8", errors="replace"), "path": model.path, **data}
                else:
                    delivery = None
                    if name == "write_file" and model.delivery is not None:
                        delivery = self.resolve_delivery(model.delivery, writing=target)
                    if name == "edit_file":
                        # Reuse the same atomic writer below, rather than a
                        # second patch/runtime path. Recheck after preparing
                        # edits so changes since this snapshot are rejected.
                        original, conflict = self._write_precondition(target, model, name)
                        if conflict is not None:
                            return conflict
                        assert original is not None
                        text = original.decode("utf-8")
                        if model.replacements:
                            if model.old_text is not None or model.new_text is not None:
                                raise ValueError("Use replacements or old_text/new_text, not both")
                            replacements = (
                                change.exact_replacement(text) if isinstance(change, _AnchoredReplacement)
                                else (change.old_text, change.new_text) for change in model.replacements)
                        elif model.old_text is not None and model.new_text is not None:
                            # _Edit already validated these exact field bounds.
                            replacements = [(model.old_text, model.new_text)]
                        else:
                            raise ValueError("Supply replacements or both old_text and new_text")
                        text = replace_exact_spans(text, replacements)
                        model = _Write(path=model.path, expected_sha256=hashlib.sha256(original).hexdigest(),
                            content=text)
                    encoded = model.content.encode("utf-8")
                    if len(encoded) > 256000:
                        raise ValueError("File exceeds the per-write byte limit")
                    committed = self._commit_file(target, model, encoded, name=name, identity=identity)
                    if not committed.ok:
                        return committed
                    data = committed.data
                    if name == 'edit_file':
                        # Snapshot precisely the bytes accepted by the atomic
                        # writer, never a later reread or reconstructed patch.
                        data['authored_text'] = encoded.decode('utf-8')
                        if self.candidate_review_protocol == 'candidate.v1':
                            data['previous_sha256'] = model.expected_sha256
                    if delivery is not None:
                        data["delivery"] = delivery
            if name in {"read_file", "write_file", "edit_file", "list_directory"}:
                data["absolute_path"] = str(target)
            return ToolResult(tool_name=name, data=data, metadata=metadata)
        except (ValueError, KeyError, BudgetError) as exc:
            return ToolResult(tool_name=name, status="blocked", error=str(exc),
                data={'failure_kind': 'resource_exhausted'} if isinstance(exc, BudgetExceededError) else {})
        except OSError as exc:
            return ToolResult(tool_name=name, status="error", error=str(exc))

    def _commit_file(self, target: Path, request: _Write | _Copy, encoded: bytes, *,
                     name: str, identity: str, max_bytes: int = 256000) -> ToolResult:
        original, conflict = self._write_precondition(target, request, name, max_bytes=max_bytes)
        if conflict is not None:
            return conflict
        if original is not None:
            backup = self.root / "tools" / "edits" / identity / "previous"
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(original)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(encoded)
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return ToolResult(tool_name=name, data={"path": request.path, "absolute_path": str(target),
            "workspace_path": "workspace/" + target.relative_to(self.workspace).as_posix(),
            "sha256": hashlib.sha256(encoded).hexdigest()})

    def _write_precondition(self, target: Path, request: _Write | _Edit | _Copy,
                            name: str, *, max_bytes: int = 256000) -> tuple[bytes | None, ToolResult | None]:
        """Observe only an already authorized writable target, without mutation."""
        original, current = None, None
        if target.exists():
            if not target.is_file():
                raise ValueError("Write target must be a regular file")
            with target.open("rb") as handle:
                if os.fstat(handle.fileno()).st_size > max_bytes:
                    raise ValueError("Existing file exceeds the bounded copy size" if name == 'copy_file' else "Existing file exceeds the editable text bound")
                original = handle.read(max_bytes + 1)
            if len(original) > max_bytes:
                raise ValueError("Existing file exceeds the bounded copy size" if name == 'copy_file' else "Existing file exceeds the editable text bound")
            current = hashlib.sha256(original).hexdigest()
        expected = request.expected_sha256
        reason = ("missing_expected_sha256" if current is not None and not expected
                  and not isinstance(request, _ContextEdit) else
                  "sha256_mismatch" if current is not None and expected is not None and current != expected else
                  "target_missing" if current is None and (expected or name == "edit_file") else "")
        if not reason:
            return original, None
        return original, ToolResult(tool_name=name, status="blocked", data={
            "executed": False, "path": request.path, "absolute_path": str(target),
            "current_sha256": current, "expected_sha256": expected, "conflict": reason,
            "retry": "Snapshot only. Retry must explicitly supply the matching expected_sha256; any subsequent change is still rejected.",
        }, error="File write precondition failed: " + reason)

    def copy_registered_project(self, source: Path, candidate: Path,
                                files: dict[str, str]) -> None:
        """Materialize exact registered members using the existing copy owner.

        This is an internal publication operation, not filesystem discovery or
        a new public grant. Registered membership replaces incidental source
        discovery; mounted private/link/environment rules and copy bounds still
        apply. The existing materializer remains the sole byte-copy writer.
        """
        from simple_ar.code_task.workspace.copy import CopyReport, _CopySelection, _materialize_selection
        from simple_ar.code_task.generation.run_plan import ImplementationRunPlan

        ImplementationRunPlan.validate_outputs(list(files))
        source = self.resolve(str(source))
        destination = candidate.absolute()
        candidate = self.resolve(str(candidate), write=True)
        if (candidate == self.workspace or candidate.is_relative_to(source) or source.is_relative_to(candidate)
                or candidate != destination or not source.is_dir()
                or candidate.exists() and any(candidate.iterdir())):
            raise ValueError('Registered project copy requires a source and empty publication candidate')
        if not files or len(files) > 4096:
            raise ValueError('Registered project exceeds existing workspace copy bounds')
        selected = tuple((self.resolve_material_root(str(source / name)), Path(name)) for name in files)
        sizes = [path.stat().st_size for path, _ in selected]
        if any(size > 64 * 1024 * 1024 for size in sizes) or sum(sizes) > 128 * 1024 * 1024:
            raise ValueError('Registered project exceeds existing workspace copy bounds')
        expected = {str(source / name): digest for name, digest in files.items()}
        if self.artifact_hashes(expected) != expected:
            raise ValueError('Registered project inputs changed before copying')
        def allowed(path: Path) -> bool:
            try:
                return (self.resolve_material_root(str(path)) == path
                    and path.relative_to(source).as_posix() in files)
            except (ValueError, OSError, RuntimeError):
                return False

        for name in files:
            self.resolve(str(candidate / name), write=True)
        _materialize_selection(_CopySelection(source, candidate, selected, CopyReport(0, 0, 0, ()),
            max_file_bytes=64 * 1024 * 1024, max_total_bytes=128 * 1024 * 1024, path_allowed=allowed))
        actual = self.bind_inventory(candidate, identity='registered-project-copy')['file_hashes']
        if actual != {str(candidate / name): digest for name, digest in files.items()}:
            raise ValueError('Registered project copy omitted or changed members; candidate was not published')
        if self.artifact_hashes(expected) != expected:
            raise ValueError('Registered project inputs changed during copying')

    def _project_results(self, request: _ProjectResults) -> dict:
        from simple_ar.tools.delivery_versions import DeliveryVersions
        from simple_ar.tools.project_results import discover_project_tasks

        root = self.resolve_material_root(request.path)

        def admit(path: Path) -> Path:
            return self.resolve_material_root(str(path))

        if request.deliveries:
            versions = DeliveryVersions(root, authorize=admit).catalog()
            rows = [{
                **{key: row[key] for key in ('version', 'status', 'project_root', 'artifact_count', 'unresolved')},
                'summary': (row['summary'] or '')[:360],
                'method_count': len(row['method_paths']),
                'method_paths': row['method_paths'][:12],
            } for row in reversed(versions)]
            skipped = 0
        else:
            tasks, skipped = discover_project_tasks(root, authorize=admit)
            rows = [{'path': self.locator(str(task.path)), 'goal': task.goal[:360],
                     'status': task.status} for task in tasks]
        end = request.offset + request.limit
        return {'path': request.path, 'entries': rows[request.offset:end], 'skipped': skipped,
                'next_offset': end if end < len(rows) else None}

    def _copy_project(self, request: _CopyProject, identity: str) -> ToolResult:
        from simple_ar.core.artifacts import generation_candidate, read_json, write_json
        from simple_ar.code_task.workspace.copy import CopyReport, copy_code_workspace

        if request.delivery_group is not None and request.delivery_version is None:
            raise ValueError('Select a retained delivery version to copy a delivery group')
        source = self.resolve(request.source)
        target = self.resolve(request.path, write=True)
        if (target == self.workspace or source == target
                or source.is_relative_to(target) or target.is_relative_to(source)
                or not source.is_dir()):
            raise ValueError('Use a project directory and a distinct new workspace subdirectory')
        record = self.root / 'attempts' / identity / 'project-copy.json'
        if record.exists():
            saved = read_json(record)
            if saved['request'] != request.model_dump():
                raise ValueError('Project copy identity is bound to a different request')
            data = saved['data']
            expected = {str(target / path): digest for path, digest in data['files'].items()}
            # Never re-copy a failed/interrupted operation, or replace user edits.
            if (data['absolute_path'] != str(target) or not target.is_dir()
                    or any(Path(path).is_symlink() or self.resolve(path) != Path(path) for path in expected)
                    or self.artifact_hashes(expected) != expected):
                raise ValueError('Published project is missing or changed; inspect the retained copy before continuing')
            return ToolResult(tool_name='copy_project', data=data)
        if target.exists():
            raise ValueError('Project destination already exists; preserve its changes and use a new directory')

        def allowed(path: Path) -> bool:
            try:
                return self.resolve(str(path)) == path
            except (ValueError, OSError, RuntimeError):
                return False

        with generation_candidate(target) as candidate:
            retained = None
            if request.delivery_version is None:
                report = copy_code_workspace(source, candidate, max_file_bytes=request.max_file_bytes,
                    max_files=request.max_files, max_total_bytes=request.max_total_bytes, path_allowed=allowed)
                hashes = self.artifact_hashes(str(path) for path in candidate.rglob('*') if path.is_file())
                files = {str(Path(path).relative_to(candidate)): digest for path, digest in hashes.items()}
            else:
                from simple_ar.tools.delivery_versions import DeliveryVersions

                owner = DeliveryVersions(source, authorize=lambda path: self.resolve_material_root(str(path)))
                projection, members = owner.snapshot(request.delivery_version, [request.delivery_group or 'code_project'],
                    max_bytes=request.max_total_bytes)
                if len(members) > request.max_files or any(len(raw) > request.max_file_bytes for _, raw in members):
                    raise ValueError('Retained project exceeds the selected copy limits')
                project_root = PurePosixPath(projection.get('project_root', ''))
                files = {}
                for locator, raw in members:
                    relative = PurePosixPath(locator).relative_to(project_root)
                    output = resolve_mounted_path({'workspace': candidate}, f'workspace/{relative.as_posix()}', write=True)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    with output.open('xb') as stream:
                        stream.write(raw)
                    files[relative.as_posix()] = projection['files'][locator]['sha256']
                report = CopyReport(len(files), sum(len(raw) for _, raw in members), 0, ())
                retained = {'session': projection['session'], 'version': projection['version']}
            if not files:
                raise ValueError('Project selection contains no copyable files')
            if request.archive_name is not None:
                archive = candidate / request.archive_name
                if archive.exists():
                    raise ValueError('Archive name conflicts with a copied input; choose another name')
                with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as package:
                    for relative in sorted(files):
                        package.write(candidate / relative, arcname=Path(relative).as_posix())
                with archive.open('rb') as handle:
                    files[request.archive_name] = hashlib.file_digest(handle, 'sha256').hexdigest()
            data = {'absolute_path': str(target), 'source': str(source), 'copy': report.to_json(), 'files': files}
            if retained is not None:
                data['retained_delivery'] = retained
            # The existing attempt owns this receipt. Save before publishing so
            # a lost outer result can validate the tree, not blindly copy again.
            if target.exists():
                raise ValueError('Project destination appeared during copying; it was not replaced')
            write_json(record, {'request': request.model_dump(), 'data': data})
        return ToolResult(tool_name='copy_project', data=data)

    def resolve_delivery(self, request: DeliveryRequest, *, writing: Path | None = None,
                         current_outputs: tuple[Path, ...] = ()) -> dict[str, Any]:
        retained = tuple(self.record_artifacts() if self.record_artifacts is not None else ()) + current_outputs
        def resolve_artifact(value: str) -> Path:
            path = self.resolve(value)
            evidence = self.mounts.get('evidence')
            registered = any(path == output or (output.is_dir() and path.is_relative_to(output)) for output in retained)
            if not path.is_relative_to(self.workspace) and not registered and not (
                evidence == self.root / 'evidence' and path.is_relative_to(evidence)
            ):
                raise ValueError('Delivery requires workspace output, retained evidence or registered domain output; external sources and unregistered attempt records are not deliverables')
            return path

        paths, artifacts = [], []
        for value in request.artifacts:
            path = resolve_artifact(value)
            if path.is_dir():
                inventory = self._list_files(path, _List(path=value, recursive=True, limit=200))
                if inventory['has_more'] or inventory['inventory_truncated']:
                    raise ValueError('Delivery directory exceeds the bounded inventory; select smaller directories or explicit files')
                selected = [entry['path'] for entry in inventory['entries']]
                if writing is not None and writing.is_relative_to(path):
                    selected.append(str(writing))
                if not selected:
                    raise ValueError('Delivery directory contains no accessible artifact files')
            else:
                selected = [value]
            for locator in selected:
                resolved = resolve_artifact(locator)
                if resolved not in paths:
                    paths.append(resolved)
                    artifacts.append(locator)
        if writing is not None and writing not in paths:
            raise ValueError("Final delivery must include the file being written")
        if any(path != writing and not path.is_file() for path in paths):
            raise ValueError("Delivery references a missing workspace file")
        if request.project_root is not None:
            project = self.resolve(request.project_root)
            if not project.is_dir() or not project.is_relative_to(self.workspace):
                raise ValueError('Reusable project root must be a workspace directory')
            if not any(path.is_relative_to(project) for path in paths):
                raise ValueError('Reusable project must include at least one delivered artifact')
        return {**request.model_dump(), 'artifacts': artifacts}

    def _read_file_window(self, target: Path, request: FileWindow, *,
                          require_digest: bool = False) -> tuple[bytes, dict[str, Any]]:
        """Read one authorized opened version; no decoding, accounting or records.

        Delivery needs a streamed digest even for a large byte window. Ordinary
        read_file retains its original optional full-digest policy.
        """
        with target.open('rb') as handle:
            def version(stat: os.stat_result | None = None) -> tuple:
                stat = stat if stat is not None else os.fstat(handle.fileno())
                return (str(target), *file_stat_version(stat))

            before = version()
            path_before = version(target.stat())
            # Handle and path timestamps are not interchangeable on every
            # platform. Compare file identity/size/mtime across them, then
            # compare each source to itself after the read.
            if before[:-1] != path_before[:-1]:
                raise ValueError('File changed during material read; inspect its current window')
            size = before[3]
            request.validate_read_size(size, full_digest_max_bytes=_FULL_DIGEST_MAX_BYTES)
            digest = None
            if size <= 256000 or request.full_digest or require_digest:
                digest = hashlib.file_digest(handle, 'sha256').hexdigest()
            offset = request.offset_bytes
            if request.start_line is not None:
                handle.seek(0)
                lines = io.BytesIO(handle.read(256001)).readlines()
                offset = sum(map(len, lines[:request.start_line - 1]))
                raw = b''.join(lines[request.start_line - 1:
                    request.start_line - 1 + request.max_lines])[:request.max_bytes]
            else:
                handle.seek(offset)
                raw = handle.read(request.max_bytes)
                if 'max_lines' in request.model_fields_set:
                    raw = b''.join(io.BytesIO(raw).readlines()[:request.max_lines])
            after = version()
            path_after = version(target.stat())
            if after != before or self.resolve(request.path) != target or path_after != path_before:
                # Distributed filesystems (e.g. JuiceFS) can flush deferred write
                # metadata on the first read, advancing mtime/ctime without
                # altering file identity, size, or bytes. Accept only when path,
                # inode, size, and re-verified bytes all remain unchanged and
                # subsequent stat has stabilized.
                same_identity = (
                    self.resolve(request.path) == target
                    and after[:4] == before[:4]
                    and path_after[:4] == path_before[:4]
                    and after[:-1] == path_after[:-1]
                )
                verified = False
                if same_identity:
                    if digest is not None:
                        handle.seek(0)
                        digest_after = hashlib.file_digest(handle, 'sha256').hexdigest()
                        verified = digest_after == digest
                    else:
                        handle.seek(offset)
                        raw_after = handle.read(len(raw))
                        verified = raw_after == raw
                    if verified:
                        verified = (version() == after and version(target.stat()) == path_after
                                    and self.resolve(request.path) == target)
                if not verified:
                    raise ValueError('File changed during material read; inspect its current window')
        data = {'sha256': digest, 'size_bytes': size,
            'next_offset_bytes': offset + len(raw), 'has_more': offset + len(raw) < size}
        if request.start_line is not None:
            data.update(start_line=request.start_line, offset_bytes=offset)
        return raw, data

    def delivery_hashes(self, delivery: dict, retained: dict[str, str] | None) -> dict[str, str]:
        """Bind the current inventory while preserving any accepted version."""
        hashes = self.artifact_hashes(delivery['artifacts'])
        if retained is not None and hashes != retained:
            raise ValueError('Final work outputs changed before delivery binding; no delivery or replay')
        return hashes

    def delivery_summary(self, delivery: dict[str, Any], hashes: dict[str, str]) -> str:
        """Materialize only at the common post-production delivery binding.

        resolve_delivery also serves producer preflight, where a new file may
        not exist yet. Never read a summary there. The caller supplies the normal
        delivery hashes, not a second summary version or a new source authority.
        """
        if delivery.get('summary_source') is None:
            return delivery['summary']
        window = FileWindow.model_validate(delivery['summary_source'])
        target = self.resolve(window.path)
        locator = next((value for value in delivery['artifacts'] if self.resolve(value) == target), None)
        if locator is None:
            raise ValueError('Summary source must belong to the actual delivery')
        raw, observed = self._read_file_window(target, window, require_digest=True)
        if observed['sha256'] != hashes.get(locator):
            raise ValueError('Summary source changed during delivery binding')
        # Replacement decoding would silently change the selected bytes. A
        # split UTF-8 character, binary data or empty window must fail closed.
        text = raw.decode('utf-8')
        if not text.strip() or any((ord(char) < 32 or 127 <= ord(char) <= 159)
                and char not in '\n\r\t\f' for char in text):
            raise ValueError('Summary source requires a nonempty UTF-8 text window without control characters')
        return text

    def _list_files(self, target: Path, request: _List) -> dict[str, Any]:
        return list_project_files(target, request, resolve=self.resolve, listed_path=self._listed_path,
            path_allowed=self._diagnostic_visible
                if target.is_relative_to(self.root / 'tools' / 'processes') else None)

    def _listed_path(self, path: Path, requested: str) -> str:
        if not requested:
            self.resolve(requested)  # Reject an empty locator through the shared access rule.
        if Path(requested).is_absolute():
            return str(path)
        alias = next(iter(PurePosixPath(requested).parts), None)
        if alias not in self.mounts:
            return self.locator(str(path))
        return f"{alias}/{path.relative_to(self.mounts[alias]).as_posix()}"

    def _search(self, request: _Search, identity: str) -> dict[str, Any]:
        executable = shutil.which("rg")
        if "\n" in request.query or "\r" in request.query:
            raise ValueError("Search one literal line at a time")
        target = self.resolve(request.path)
        files, seen, visited, skipped_large, has_more = [], 0, 0, 0, False
        # Enumerate only authorized, non-symlink files. rg (or Python fallback)
        # receives explicit filenames, never an unrestricted recursive root.
        walk = os.walk(target, followlinks=False) if target.is_dir() else [(target.parent, [], [target.name])]
        for directory, dirs, names in walk:
            dirs[:] = sorted(d for d in dirs if not _private_name(d)
                             and not (Path(directory) / d).is_symlink()
                             and not (Path(directory) / d / "pyvenv.cfg").is_file())
            for name in sorted(names):
                visited += 1
                if visited > 4096:
                    has_more = True
                    break
                path = Path(directory) / name
                if path.is_symlink() or not fnmatch.fnmatchcase(name, request.file_glob):
                    continue
                try:
                    relative = self._listed_path(path, request.path)
                    path = self.resolve(relative)
                except ValueError:
                    continue
                if not path.is_file():
                    continue
                if path.stat().st_size > 256000:
                    skipped_large += 1
                    continue
                seen += 1
                if seen <= request.offset_files:
                    continue
                if len(files) == request.max_files:
                    has_more = True
                    break
                files.append(str(path))
            if has_more:
                break
        if not files:
            return {"text": "", "searched_files": 0, "has_more_files": has_more,
                    "skipped_large_files": skipped_large, "next_offset_files": request.offset_files}
        if executable is None:
            return self._search_python_fallback(
                request, files, has_more=has_more, skipped_large=skipped_large, visited=visited
            )
        argv = [executable, "--no-config", "--fixed-strings", "--line-number", "--with-filename",
                "--color=never", "--max-count=30", "--max-columns=300", "--max-columns-preview"]
        if not request.case_sensitive:
            argv.append("--ignore-case")
        # The public arbitrary-command argv bound is separate from this fixed
        # search command's explicitly bounded filename batch.
        command = _Run.model_construct(argv=argv + ["--", request.query] + files, cwd="workspace", timeout_sec=15)
        result = self._run(command, identity)
        with (self.root / result["receipt"]).parent.joinpath("stdout.log").open("rb") as handle:
            raw = handle.read(12001)
        text = raw[:12000].decode("utf-8", errors="replace")
        if not Path(request.path).is_absolute():
            for alias, root in self.mounts.items():
                text = text.replace(str(root) + os.sep, alias + "/")
        return {"text": text, "searched_files": len(files), "has_more_files": has_more,
                "next_offset_files": request.offset_files + len(files), "skipped_large_files": skipped_large,
                "inventory_truncated": visited > 4096,
                "output_truncated": len(raw) > 12000, "matches_per_file_limit": 30,
                "returncode": result["returncode"], "stop_reason": result["stop_reason"],
                "stderr": result["stderr"], "receipt": result["receipt"]}

    def _search_python_fallback(
        self,
        request: _Search,
        files: list[str],
        *,
        has_more: bool,
        skipped_large: int,
        visited: int,
    ) -> dict[str, Any]:
        """Bounded literal-substring search over authorized files when ripgrep is absent."""
        needle = request.query if request.case_sensitive else request.query.lower()
        chunks: list[str] = []
        total_bytes = 0
        output_truncated = False
        for file_str in files:
            try:
                content = Path(file_str).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            display_path = file_str
            if not Path(request.path).is_absolute():
                for alias, root in self.mounts.items():
                    display_path = display_path.replace(str(root) + os.sep, alias + "/")
                display_path = display_path.replace("\\", "/")
            matches_in_file = 0
            for lineno, line in enumerate(content.splitlines(), start=1):
                haystack = line if request.case_sensitive else line.lower()
                if needle in haystack:
                    matches_in_file += 1
                    preview = line[:300] + ("..." if len(line) > 300 else "")
                    entry = f"{display_path}:{lineno}:{preview}\n"
                    encoded_len = len(entry.encode("utf-8"))
                    if total_bytes + encoded_len > 12000:
                        output_truncated = True
                        break
                    chunks.append(entry)
                    total_bytes += encoded_len
                    if matches_in_file >= 30:
                        break
            if output_truncated:
                break
        text = "".join(chunks)
        return {
            "text": text,
            "searched_files": len(files),
            "has_more_files": has_more,
            "next_offset_files": request.offset_files + len(files),
            "skipped_large_files": skipped_large,
            "inventory_truncated": visited > 4096,
            "output_truncated": output_truncated,
            "matches_per_file_limit": 30,
            "returncode": 0 if text else 1,
            "stop_reason": None,
            "stderr": "",
            "search_backend": "python_fallback",
        }

