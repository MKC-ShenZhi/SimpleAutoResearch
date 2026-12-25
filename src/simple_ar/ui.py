"""Local thin client. Start with python -m simple_ar.ui --help.

Only the worker liveness/stop signal is volatile. All research state belongs to
ToolApplication and its original session, supply, approval and ledger owners.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import io
from itertools import islice
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from simple_ar.app.tool_application import ExecutionRejection, ToolApplication
from simple_ar.app.reuse import ReuseAccess
from simple_ar.app.task_view import read_task_view, saved_model_recipients
from simple_ar.app.task_creation import (NativeTaskInputs, apply_task_config,
    native_creation_options, prepare_client_inputs, read_task_config_bytes)
from simple_ar.integrations.llm import LLMClient
from simple_ar.integrations.model_profiles import load_model_catalog
from simple_ar.tools.project_results import discover_project_tasks
from simple_ar.tools.sources import SourceToolGateway
from simple_ar.tools.workspace import (RetainedDelivery, current_delivery_turn, resolve_mounted_path,
    resolve_source_mount)


def native_arguments() -> NativeTaskInputs:
    return NativeTaskInputs()


_BLOCKED_EXTERNAL_OPEN_SUFFIXES = frozenset({
    '.exe', '.bat', '.cmd', '.com', '.msi', '.ps1', '.vbs', '.vbe', '.js', '.jse',
    '.wsf', '.wsh', '.scr', '.pif', '.reg', '.sh', '.bash', '.zsh', '.app',
})


def _open_path_in_os(target: Path, *, reveal: bool) -> None:
    """Reveal a validated workspace path in the OS file manager or open it with the default app."""
    resolved = target.resolve()
    if not resolved.exists():
        raise ValueError('目标文件或目录不存在')
    if not reveal and resolved.is_file() and resolved.suffix.lower() in _BLOCKED_EXTERNAL_OPEN_SUFFIXES:
        raise ValueError(f'出于安全保护，不支持直接执行 {resolved.suffix} 文件；请使用“在文件夹中显示”。')
    if os.name == 'nt':
        if reveal:
            if resolved.is_dir():
                subprocess.Popen(['explorer', str(resolved)])
            else:
                subprocess.Popen(['explorer', f'/select,{resolved}'])
        else:
            os.startfile(str(resolved))  # type: ignore[attr-defined]
    elif sys.platform == 'darwin':
        cmd = ['open', '-R', str(resolved)] if reveal else ['open', str(resolved)]
        subprocess.Popen(cmd)
    else:
        open_target = resolved.parent if (reveal and resolved.is_file()) else resolved
        subprocess.Popen(['xdg-open', str(open_target)])


_REPARSE_ATTR = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
_ENV_SECRET_KEY_RE = re.compile(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', re.I)
_INLINE_SECRET_RE = re.compile(
    r'(?im)(["\w-]*(?:api[_-]?key|password|secret|access_token)["\w-]*\s*[:=]\s*)[^\n,}]+'
)
_DATA_SECRET_KEY_RE = re.compile(r'(?i)api[_-]?key|password|secret|access_token')
_CACHE_FRESHNESS_NS = 50_000_000  # 50 ms guard against coarse filesystem clocks


def _env_secret_stamp() -> tuple[tuple[str, int], ...]:
    return tuple(
        (name, hash(value))
        for name, value in os.environ.items()
        if len(value) >= 6 and _ENV_SECRET_KEY_RE.search(name)
    )


def _stat_fingerprint(paths: list[Path]) -> tuple | None:
    """Return a stat-based fingerprint, or None if any file changed within 50ms."""
    now_ns = time.time_ns()
    items: list[tuple] = []
    for path in paths:
        key = str(path)
        try:
            st = os.stat(path)
        except OSError:
            items.append((key, None))
            continue
        if abs(now_ns - st.st_mtime_ns) < _CACHE_FRESHNESS_NS:
            return None
        items.append((key, st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino))
    return tuple(items)


def bounded(path: Path, root: Path) -> Path:
    """Reject links (including junctions and linked ancestors), not just escapes."""
    path, root = Path(os.path.abspath(path)), Path(os.path.abspath(root))
    if not path.is_relative_to(root):
        raise ValueError('Outside explicitly granted root')
    for part in (path, *path.parents):
        try:
            st = os.lstat(part)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise ValueError('Linked paths are not available')
        if _REPARSE_ATTR and (getattr(st, 'st_file_attributes', 0) & _REPARSE_ATTR):
            if getattr(part, 'is_junction', lambda: False)():
                raise ValueError('Linked paths are not available')
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Outside explicitly granted root')
    return path


def _env_secret_values() -> tuple[str, ...]:
    return tuple(
        value
        for name, value in os.environ.items()
        if len(value) >= 6 and _ENV_SECRET_KEY_RE.search(name)
    )


def public_text(text: str, *, _secrets: tuple[str, ...] | None = None) -> str:
    # Never serialize runtime configuration/exception objects. Also mask known
    # environment credentials in user-authored records and source previews.
    secrets_list = _env_secret_values() if _secrets is None else _secrets
    for value in secrets_list:
        if value in text:
            text = text.replace(value, '[redacted]')
    return _INLINE_SECRET_RE.sub(r'\1"[redacted]"', text)


def public_data(value, *, _secrets: tuple[str, ...] | None = None):
    secrets_list = _env_secret_values() if _secrets is None else _secrets
    if isinstance(value, dict):
        return {key: ('[redacted]' if (not key.lower().endswith('_env')
                                      and _DATA_SECRET_KEY_RE.search(key))
                      else public_data(item, _secrets=secrets_list)) for key, item in value.items()}
    if isinstance(value, list):
        return [public_data(item, _secrets=secrets_list) for item in value]
    return public_text(value, _secrets=secrets_list) if isinstance(value, str) else value


class Workspace:
    def __init__(self, project: Path, reads: list[Path], tasks: Path):
        self.project = bounded(project, project)
        self.reads = [bounded(p, p) for p in [project, *reads]]
        self.tasks = bounded(tasks, tasks)
        if not self.project.is_dir() or any(not p.exists() for p in self.reads):
            raise ValueError('Explicit project/read roots must exist')
        self.tasks.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.workers: dict[str, tuple[threading.Thread, threading.Event]] = {}
        from simple_ar.app.worker_pool import SessionWorkerPool
        self.pool = SessionWorkerPool(self.lock, self.workers, max_concurrent=4)
        self.errors: dict[str, str] = {}
        self.live_progress: dict[str, dict[str, Any]] = {}
        self._telemetry_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._snapshot_cache: dict[str, tuple[tuple, list[Path], dict[str, Any]]] = {}
        self._delivery_cache: dict[str, tuple[tuple, list[Path], dict[str, Any]]] = {}
        self.auto_approve: set[str] = set()
        self.creation_key = secrets.token_bytes(32)

    def task(self, name: str) -> Path:
        # Discovery exposes native direct-child names, not an ASCII identifier.
        # Keep '.' for a task rooted at the launch directory and for creation
        # allow a not-yet-existing child; the native task owner validates state.
        child = Path(name)
        if name != '.' and (not name or name == '..' or child.anchor or child.name != name):
            raise ValueError('Use a direct task directory name')
        return bounded(self.tasks / name, self.tasks)

    def read(self, path: Path) -> Path:
        for root in self.reads:
            try:
                return resolve_source_mount(bounded(path, root))
            except ValueError:
                pass
        raise ValueError('Material is outside launch grants')

    def record(self, root: Path, name: str) -> dict:
        path = bounded(root / name, root)
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('Record exceeds display limit')
        return json.loads(path.read_text(encoding='utf-8'))

    def profiles(self) -> list[dict]:
        catalog = load_model_catalog()
        rows = []
        try:
            default_name = catalog.select(purpose='text')[0] if catalog else None
        except ValueError:
            default_name = None
        for name, profile in (catalog.profiles.items() if catalog else []):
            if 'text' not in profile.capabilities or profile.api != 'openai_chat':
                continue
            try:
                binding, identity = self.connection('profile:' + name)
                rows.append(dict(selector='profile:' + name, model=profile.model, default=name == default_name, recipients=saved_model_recipients(binding),
                    binding_id=identity, input_price=profile.input_price_per_million,
                    output_price=profile.output_price_per_million))
            except Exception:
                continue
        return rows

    def model_settings(self) -> dict:
        import os
        from simple_ar.integrations.model_credentials import read_key
        from simple_ar.integrations.model_settings import read_settings, settings_path

        path = settings_path()
        raw, catalog = read_settings(path)
        default_text = None
        if catalog:
            try:
                default_text = catalog.select(purpose='text')[0]
            except ValueError:
                default_text = None
        items = []
        for name, profile in (catalog.profiles.items() if catalog else []):
            env_name = profile.api_key_env or ''
            if env_name and os.environ.get(env_name, '').strip():
                cred = 'env'
            elif env_name and read_key(env_name, profile.base_url):
                cred = 'keyring'
            else:
                cred = 'missing'
            items.append(dict(
                name=name,
                api=profile.api,
                base_url=profile.base_url,
                model=profile.model,
                api_key_env=env_name,
                capabilities=list(profile.capabilities),
                credential_source=cred,
                is_default=name == default_text,
            ))
        return dict(
            path=str(path),
            catalog_sha256=hashlib.sha256(raw).hexdigest(),
            default_text=default_text,
            routes=dict(catalog.routes) if catalog else {},
            profiles=items,
        )

    def save_model_routes(self, data: dict) -> dict:
        from simple_ar.integrations.model_settings import read_settings, save_routes, settings_path

        path = settings_path()
        raw, _ = read_settings(path)
        expected_sha = data.get('catalog_sha256')
        if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError('模型目录已变化，请刷新设置后重试。')
        routes = data.get('routes')
        if not isinstance(routes, dict):
            raise ValueError('路由配置格式无效。')
        save_routes(path, raw, routes=routes)
        return dict(settings=self.model_settings(), profiles=self.profiles())

    def save_model_profile(self, data: dict) -> dict:
        from simple_ar.integrations.model_settings import read_settings, save_profile, settings_path

        path = settings_path()
        raw, _ = read_settings(path)
        expected_sha = data.get('catalog_sha256')
        if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError('模型目录已变化，请刷新设置后重试。')
        save_profile(
            path,
            raw,
            name=str(data.get('name', '')),
            endpoint=str(data.get('base_url', '')),
            model=str(data.get('model', '')),
            reference=str(data.get('api_key_env', '')),
            key=str(data.get('api_key', '')),
            default=bool(data.get('default', False)),
            env_file=self.project / '.env',
        )
        return dict(settings=self.model_settings(), profiles=self.profiles())

    def delete_model_profile(self, data: dict) -> dict:
        from simple_ar.integrations.model_settings import delete_profile, read_settings, settings_path

        path = settings_path()
        raw, _ = read_settings(path)
        expected_sha = data.get('catalog_sha256')
        if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError('模型目录已变化，请刷新设置后重试。')
        delete_profile(path, raw, name=str(data.get('name', '')))
        return dict(settings=self.model_settings(), profiles=self.profiles())

    def set_models_config_path(self, data: dict) -> dict:
        import os

        raw_path = str(data.get('path', '')).strip()
        if not raw_path:
            os.environ.pop('SIMPLE_AR_MODELS_CONFIG', None)
        else:
            target = Path(raw_path).expanduser().resolve()
            if target.suffix.lower() != '.toml':
                raise ValueError('模型配置文件路径需要以 .toml 结尾。')
            if target.exists() and target.is_dir():
                raise ValueError('请选择具体的 .toml 文件路径，而不是目录。')
            os.environ['SIMPLE_AR_MODELS_CONFIG'] = str(target)
        return dict(settings=self.model_settings(), profiles=self.profiles())

    def vision_route_status(self) -> dict:
        """Report whether models.toml declares a usable vision route (non-secret)."""
        try:
            catalog = load_model_catalog()
            if catalog is None:
                return {'available': False, 'profile': None, 'model': None}
            name = catalog.routes.get('vision')
            if not name or name not in catalog.profiles:
                return {'available': False, 'profile': None, 'model': None}
            profile = catalog.profiles[name]
            if 'vision' not in profile.capabilities or not profile.has_credential():
                return {'available': False, 'profile': name, 'model': profile.model}
            return {'available': True, 'profile': name, 'model': profile.model}
        except Exception:
            return {'available': False, 'profile': None, 'model': None}

    def hosts(self) -> dict:
        """List registered remote SSH execution hosts (secret-free)."""
        from simple_ar.runtime.hosts import HostCatalog

        catalog = HostCatalog.discover(self.project)
        return {
            'source_path': str(catalog.source_path) if catalog.source_path else None,
            'hosts': catalog.list_public(),
        }

    def probe_host(self, host_id: str) -> dict:
        """Run a read-only SSH capability probe for a registered host."""
        from simple_ar.runtime.hosts import HostCatalog
        from simple_ar.runtime.ssh_backend import SSHRemoteBackend

        profile = HostCatalog.discover(self.project).get(host_id)
        backend = SSHRemoteBackend(profile)
        return backend.probe().to_dict()

    def host_telemetry(self, host_id: str) -> dict:
        """Fetch a read-only GPU/host telemetry snapshot (with a short 4s per-host TTL cache)."""
        from simple_ar.runtime.hosts import HostCatalog
        from simple_ar.runtime.ssh_backend import SSHRemoteBackend

        now = time.monotonic()
        with self.lock:
            cached = self._telemetry_cache.get(host_id)
            if cached is not None and (now - cached[0]) < 4.0:
                return dict(cached[1])

        profile = HostCatalog.discover(self.project).get(host_id)
        backend = SSHRemoteBackend(profile)
        result = backend.telemetry().to_dict()
        with self.lock:
            self._telemetry_cache[host_id] = (time.monotonic(), dict(result))
        return result

    def _hosts_config_path(self) -> Path:
        from simple_ar.runtime.hosts import HostCatalog

        catalog = HostCatalog.discover(self.project)
        if catalog.source_path is not None:
            return catalog.source_path
        explicit = os.environ.get('SIMPLE_AR_HOSTS_CONFIG', '').strip()
        if explicit:
            return Path(explicit).expanduser().resolve()
        return (self.project / '.local' / 'hosts.toml').resolve()

    def save_host_entry(self, data: dict) -> dict:
        from simple_ar.runtime.hosts import save_host

        path = self._hosts_config_path()
        port_raw = data.get('port', 22)
        try:
            port = int(port_raw)
        except (TypeError, ValueError):
            raise ValueError('SSH 端口必须是 1-65535 的整数。') from None
        max_pull_raw = data.get('max_pull_file_mb', 50.0)
        try:
            max_pull = float(max_pull_raw)
        except (TypeError, ValueError):
            max_pull = 50.0
        save_host(
            path,
            host_id=str(data.get('host_id', '')),
            host=str(data.get('host', '')),
            port=port,
            user=str(data.get('user', '')),
            remote_root=str(data.get('remote_root', '~/simple_ar_remote')),
            python=str(data.get('python', 'python3')),
            identity_file=str(data.get('identity_file', '')),
            password_env=str(data.get('password_env', '')),
            password=str(data.get('password', '')),
            max_pull_file_mb=max_pull,
            env_file=self.project / '.env',
        )
        with self.lock:
            self._telemetry_cache.pop(str(data.get('host_id', '')).strip(), None)
        return self.hosts()

    def delete_host_entry(self, data: dict) -> dict:
        from simple_ar.runtime.hosts import delete_host

        path = self._hosts_config_path()
        delete_host(path, host_id=str(data.get('host_id', '')))
        return self.hosts()

    def figures(self, name: str) -> list[dict]:
        """Discover reproducible figure bundles (image + generator script + revisions)."""
        from simple_ar.report.figure_bundle import discover_figure_bundles

        root = self.task(name)
        return discover_figure_bundles(root)

    def figure_revision_download(self, name: str, figure_path: str, version: int) -> tuple[Path, bytes]:
        """Serve archived bytes for a specific historical figure revision."""
        from simple_ar.report.figure_bundle import read_figure_revision_bytes

        root = self.task(name)
        return read_figure_revision_bytes(root, figure_path, version)

    def creation_defaults(self) -> dict:
        args = native_arguments()
        options = native_creation_options(args)
        limits = ToolApplication.creation_limits(args.max_turns, args.max_tokens, args.max_images)
        return {key: options[key] for key in ('max_turns', 'max_tokens', 'max_images',
                    'allow_execution', 'sandbox_execution', 'sandbox_gpu', 'allow_network', 'allow_vision',
                    'independent_review_required')} | {
            key: limits[key] for key in ('process_invocations', 'process_wall_seconds')}

    def connection(self, selector: str) -> tuple[dict, str]:
        if not isinstance(selector, str) or not selector.startswith('profile:'):
            raise ValueError('Select an explicit named profile')
        binding = LLMClient.from_env(selector).connection_binding()
        if not binding or binding.get('settings', {}).get('api_mode') != 'chat':
            raise ValueError('A named Chat binding is required')
        return binding, hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()

    def extension_grants(self, entries: list[Path]) -> dict[str, str]:
        """Access preflight only; the extension owner validates/freezes contracts.

        Inspect descriptor path references before freeze_extensions can read them.
        Do not import Python or treat read_only/plan as an OS sandbox.
        """
        descriptors = {}
        for entry in entries:
            path = self.read(entry)
            path = self.read(path / 'extension.toml') if path.is_dir() else path
            if path.stat().st_size > 65536:
                raise ValueError('Extension descriptor exceeds display limit')
            raw = path.read_bytes()
            doc = tomllib.loads(raw.decode('utf-8'))
            meta = doc.get('extension', {})
            references = [*meta.get('resources', [])]
            if meta.get('instructions'):
                references.append(meta['instructions'])
            references.extend(tool['implementation'] for tool in doc.get('tools', []))
            for reference in references:
                self.read(path.parent / reference)
            descriptors[str(path)] = hashlib.sha256(raw).hexdigest()
        return descriptors

    def creation_inputs(self, data: dict) -> tuple[NativeTaskInputs, str | None]:
        args = native_arguments()
        config_digest = None
        if data.get('task_config'):
            args.task_config = self.read(Path(data['task_config']).expanduser().absolute())
            config_digest = apply_task_config(args)
            if ('output_root' in args._explicit_start_destinations
                    and args.output_root != self.tasks.resolve()):
                raise ValueError('Task output_root must match the UI launch task root')
        else:
            args.request = data['goal']
            args.model = data['model']
            args.source = [Path(p) for p in data['materials']]
            if data.get('from_session'):
                args.from_session = Path(data['from_session'])
                args.reuse = data.get('reuse', ['artifacts'])
                args.reuse_version = data.get('reuse_version')
            args.allow_execution = data.get('execution') is True
            args.sandbox_execution = data.get('sandbox_execution') is True
            args.sandbox_gpu = data.get('sandbox_gpu') is True
            args.allow_network = data.get('network') is True
            args.allow_vision = data.get('allow_vision') is True
            args.independent_review_required = data.get('independent_review_required')
            for field, destination in (('max_turns', 'max_turns'), ('max_tokens', 'max_tokens'),
                    ('process_invocations', 'max_processes'), ('process_wall_seconds', 'max_process_seconds')):
                if field not in data:
                    continue
                value = data[field]
                allowed = {int, float} if field == 'process_wall_seconds' else {int}
                if type(value) not in allowed:
                    raise ValueError('Use numeric hard caps; task owner validates their bounds')
                setattr(args, destination, value)
        # Check every material before common migration inspects package contents.
        for field in ('source', 'document', 'material', 'data_path'):
            setattr(args, field, [self.read(Path(p).expanduser().absolute()) for p in getattr(args, field)])
        for field in ('project', 'data_file'):
            if getattr(args, field) is not None:
                setattr(args, field, self.read(getattr(args, field)))
        args.extensions = [self.read(p) for p in args.extensions]
        if args.from_session is not None:
            args.from_session = self.read(args.from_session)
        # Common creation rechecks declared analysis packages. Grant their
        # explicitly referenced attachments BEFORE that owner opens any bytes.
        # This is path admission, not a second package validator or importer.
        self.material_grants(args.material)
        if not (args.request or args.goal or '').strip():
            raise ValueError('Supply a nonempty task goal')
        prepare_client_inputs(args, access=ReuseAccess(authorize=self.read, preflight=self.material_grants))
        args.source = [self.read(p) for p in args.source]
        args.request = args.request or args.goal
        catalog = load_model_catalog()
        if catalog is None or (args.model and args.model != 'env' and not args.model.startswith(('profile:', 'route:'))):
            raise ValueError('Select a named Chat connection')
        name, _ = catalog.select(None if args.model == 'env' else args.model, purpose='text')
        args.model = 'profile:' + name
        _, identity = self.connection(args.model)
        if not data.get('task_config') and data.get('binding_id') != identity:
            raise ValueError('Connection changed after selection')
        return args, config_digest

    def material_grants(self, paths: list[Path]) -> None:
        """Admit selected package references before the common importer reads them."""
        for path in paths:
            path = self.read(path)
            if path.is_file() and path.suffix.lower() == '.json':
                if path.stat().st_size > 16 * 1024 * 1024:
                    raise ValueError('Material exceeds UI inspection limit')
                payload = json.loads(path.read_text(encoding='utf-8-sig'))
                schema = str(payload.get('schema_version', '')) if isinstance(payload, dict) else ''
                if schema.startswith('table_analysis.'):
                    self.read(path.parent / payload['source']['path'])
                elif schema.startswith('code_analysis.'):
                    for relative in [*payload['files'], 'outputs/results.json']:
                        self.read(path.parent / relative)

    def creation_configuration(self, root: Path, goal: str, options: dict) -> tuple:
        descriptors = self.extension_grants(options['extensions'])
        result = ToolApplication.preview_creation(root, goal, **options)
        for extension in result[0].get('extensions', []):
            if descriptors.get(extension['path']) != extension['descriptor_sha256']:
                raise ValueError('Extension descriptor changed during inspection')
        return result

    def creation_identity(self, args: NativeTaskInputs, config_digest: str | None,
                          options: dict, result: tuple) -> tuple[str, dict | None]:
        image = None
        if args.max_images:
            name, profile = load_model_catalog().select(purpose='image')
            image = {'profile': name, **profile.model_dump(mode='json')}
        frozen = dict(goal=args.request, task_config=str(args.task_config) if args.task_config else None,
                      config_digest=config_digest, options=options,
                      configuration=ToolApplication.creation_binding(result), image=image)
        seal = hmac.new(self.creation_key, json.dumps(frozen, sort_keys=True, default=str,
            allow_nan=False).encode(), hashlib.sha256).hexdigest()
        return seal, image

    def preview_creation(self, data: dict) -> dict:
        args, digest = self.creation_inputs(data)
        options = native_creation_options(args)
        config, _, limits, attempts = result = self.creation_configuration(self.tasks, args.request, options)
        seal, image = self.creation_identity(args, digest, options, result)
        binding = config['model_connection']
        recipients = saved_model_recipients(binding)
        if config.get('vision_connection'):
            recipients['vision'] = saved_model_recipients(config['vision_connection'])['task']
        if image:
            recipients['image'] = {k: image[k] for k in ('profile', 'api', 'base_url', 'model')}
        return dict(preview_id=seal, goal=args.request, task_config=str(args.task_config) if args.task_config else None,
            task_config_fields=getattr(args, '_task_config_fields', []),
            creation_declarations=config['creation_declarations'],
            task_root=str(self.tasks), model=config['model'],
            binding_id=hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest(),
            recipients=recipients, sources=config['sources'], project_python=config['project_python'],
            access={k: config.get(k, False) for k in ('allow_execution', 'sandbox_execution', 'allow_network', 'allow_vision')},
            independent_review_required=config.get('independent_review_required', False),
            limits=limits, attempts=attempts, extensions=config.get('extensions', []))

    def listing(self, *, include_timestamps: bool = False) -> list[dict]:
        from datetime import datetime

        tasks, _ = discover_project_tasks(self.tasks)
        with self.lock:
            live = {name for name, (thread, _) in self.workers.items() if thread.is_alive()}
        keyed: list[tuple[float, str, dict]] = []
        for task in tasks:
            name = '.' if task.path == self.tasks else task.path.name
            entry: dict = dict(task=name, topic=task.goal, status=task.status)
            if name in live:
                entry['worker_live'] = True
            sort_ts = 0.0
            try:
                manifest_path = task.path / 'session_manifest.json'
                if manifest_path.is_file():
                    sort_ts = max(sort_ts, manifest_path.stat().st_mtime)
                    manifest_data = json.loads(manifest_path.read_text(encoding='utf-8'))
                    custom = str(manifest_data.get('display_title') or '').strip()
                    if custom:
                        entry['display_title'] = custom
                    for field in ('updated_at', 'created_at'):
                        raw_ts = manifest_data.get(field)
                        if isinstance(raw_ts, str) and raw_ts.strip():
                            try:
                                parsed = datetime.fromisoformat(raw_ts.replace('Z', '+00:00'))
                                sort_ts = max(sort_ts, parsed.timestamp())
                            except ValueError:
                                pass
                actions_path = task.path / 'actions.json'
                if actions_path.is_file():
                    sort_ts = max(sort_ts, actions_path.stat().st_mtime)
            except Exception:
                pass
            if include_timestamps and sort_ts > 0:
                entry['updated_at'] = int(sort_ts)
            keyed.append((sort_ts, name, entry))
        keyed.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [entry for _, _, entry in keyed]

    def validate_sources(self, root: Path) -> None:
        config = self.record(root, 'actions.json')['config']
        for extension in config.get('extensions', []):
            descriptor = self.read(Path(extension['path']))
            if self.extension_grants([descriptor]).get(str(descriptor)) != extension['descriptor_sha256']:
                raise ValueError('Retained extension descriptor changed')
            for relative in extension['files']:
                self.read(descriptor.parent / relative)
        for source in config.get('sources', {}).values():
            path = Path(source)
            if path.is_relative_to(root / 'evidence'):
                bounded(path, root)
            else:
                self.read(path)

    def _invalidate_task_cache(self, name: str | None) -> None:
        if not name:
            return
        with self.lock:
            self._snapshot_cache.pop(name, None)
            self._delivery_cache.pop(name, None)

    def delivery(self, name: str) -> dict:
        """Original reuse owner checks bytes; old delivery presence is only history."""
        root = self.task(name)
        env_stamp = _env_secret_stamp()
        with self.lock:
            worker = self.workers.get(name)
            live = bool(worker and worker[0].is_alive())
            cached = self._delivery_cache.get(name)
        if cached is not None:
            cached_key, tracked_paths, cached_result = cached
            fp = _stat_fingerprint(tracked_paths)
            if fp is not None and (live, env_stamp, fp) == cached_key:
                return dict(cached_result)

        manifest = self.record(root, 'session_manifest.json')
        state = self.record(root, 'actions.json')
        saved = self.record(root, 'delivery.json') if (root / 'delivery.json').exists() else {}
        result = dict(label='历史交付 / 未验证为当前请求成果', current=False,
                      summary=saved.get('summary'), unresolved=saved.get('unresolved', []),
                      limitations=saved.get('limitations', []), files=[])
        from simple_ar.tools.delivery_versions import DeliveryVersions
        try:
            result['versions'] = [dict(number=row['version'], status=row['status'],
                summary=row['summary'], file_count=row['artifact_count'],
                origin=dict(from_session=str(root), reuse_version=row['version'], reuse=['artifacts']))
                for row in DeliveryVersions(root, authorize=lambda path: bounded(path, root)).catalog()]
        except (OSError, ValueError, KeyError, TypeError):
            result['versions'] = []
        tracked_paths = [
            root / 'session_manifest.json',
            root / 'actions.json',
            root / 'delivery.json',
            root / 'workspace',
            root / 'evidence',
        ]
        if live or current_delivery_turn(manifest, state) is None:
            fp = _stat_fingerprint(tracked_paths)
            if fp is not None:
                with self.lock:
                    self._delivery_cache[name] = ((live, env_stamp, fp), tracked_paths, dict(result))
            return result
        try:
            for directory in ('workspace', 'evidence'):
                if not bounded(root / directory, root).is_dir():
                    return result
            def admit(path):
                if path.is_relative_to(root):
                    return bounded(path, root)
                return self.read(path)
            reader = RetainedDelivery(root, authorize=admit)
            groups = reader.reusable_materials()
            files, unavailable = [], set()
            for group, paths in groups.items():
                for path in paths:
                    for mount in ('workspace', 'evidence'):
                        if path.is_relative_to(root / mount):
                            relative = path.relative_to(root / mount).as_posix()
                            try:
                                resolved_file = self.file(name, mount, relative)
                            except ValueError:
                                # The native owner already checked every
                                # delivered byte. HTTP preview policy is a
                                # separate, narrower display capability.
                                unavailable.add(path)
                                break
                            tracked_paths.append(resolved_file)
                            files.append(dict(group=group, mount=mount, path=relative, name=path.name))
                            break
            with self.lock:
                worker_after = self.workers.get(name)
                live_after = bool(worker_after and worker_after[0].is_alive())
            if (live_after
                    or self.record(root, 'session_manifest.json') != manifest
                    or self.record(root, 'actions.json') != state):
                return result
            result.update(current=True, label='当前可复用交付（原 owner 核查；不认证科研质量）',
                          files=files, unavailable_file_count=len(unavailable))
            from simple_ar.tools.delivery_review import recorded_delivery_review
            try:
                result['review'] = recorded_delivery_review(reader)
            except (OSError, ValueError, KeyError, TypeError):
                result['review_notice'] = '检查意见记录不可核对；不推断检查结果。'
            from simple_ar.report.verification_badge import collect_verification_badges
            result['verification_badges'] = collect_verification_badges(root)
            fp = _stat_fingerprint(tracked_paths)
            if fp is not None:
                with self.lock:
                    self._delivery_cache[name] = ((live, env_stamp, fp), tracked_paths, dict(result))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            result['diagnostic'] = public_text(str(exc))
        return result

    def task_view(self, root: Path) -> dict:
        """Supply UI read grants; the app layer owns saved-task interpretation."""
        def admit_execution():
            self.validate_sources(root)
            for directory in ('workspace', 'evidence'):
                if not bounded(root / directory, root).is_dir():
                    raise ValueError('Prepared task directory unavailable')

        return read_task_view(root, read_record=lambda name: self.record(root, name),
            authorize_execution=admit_execution, native_recipe=ToolApplication.RECIPE)

    def snapshot(self, name: str) -> dict:
        root = self.task(name)
        env_stamp = _env_secret_stamp()
        with self.lock:
            worker = self.workers.get(name)
            live = bool(worker and worker[0].is_alive())
            stopping = bool(live and worker[1].is_set())
            error = self.errors.get(name)
            live_progress = dict(self.live_progress[name]) if live and name in self.live_progress else None
            local_workers = [task for task, (thread, _) in self.workers.items() if thread.is_alive()]
            auto_approve = name in self.auto_approve
            cached = self._snapshot_cache.get(name)
        live_fields = dict(
            task=name,
            mode='live execution' if live else 'saved results browser',
            worker_live=live,
            stop_requested=stopping,
            worker_error=error,
            live_progress=live_progress,
            local_workers=local_workers,
            auto_approve=auto_approve,
        )
        if cached is not None:
            cached_key, tracked_paths, base_payload = cached
            fp = _stat_fingerprint(tracked_paths)
            if fp is not None and (env_stamp, fp) == cached_key:
                return dict(base_payload, **live_fields)

        view = self.task_view(root)
        source_access = {}
        tracked_paths = [
            root / 'session_manifest.json',
            root / 'actions.json',
            root / 'budget_ledger.json',
            root / 'delivery.json',
            root / 'tools' / 'submissions' / 'feedback.json',
            root / 'workspace',
            root / 'evidence',
        ]
        for mount in view.get('sources', []):
            try:
                src_path = self.file(name, mount, '')
                source_access[mount] = True
                tracked_paths.append(src_path)
            except (OSError, ValueError, KeyError):
                source_access[mount] = False
        replies = []
        timeline = []
        execution_host = None
        try:
            state = self.record(root, 'actions.json')
            raw_host = (state.get('config') or {}).get('execution_host')
            if isinstance(raw_host, str) and raw_host.strip():
                execution_host = raw_host.strip()
            from simple_ar.app.timeline import project_timeline

            timeline = project_timeline(
                root, state, sanitize=public_text, execution_host=execution_host
            )
            turns = state.get('turns', [])
            for idx in range(len(turns) - 1, -1, -1):
                turn = turns[idx]
                reply_ref = turn.get('reply')
                if not reply_ref:
                    continue
                try:
                    content = (self.record(root, reply_ref).get('content') or '').strip()
                except Exception:
                    continue
                if content:
                    replies.append(dict(
                        turn=idx,
                        request_count=turn.get('request_count', 1),
                        content=public_text(content[:32768]),
                    ))
                    if len(replies) >= 16:
                        break
            replies.reverse()
        except Exception:
            replies = []
        base_payload = dict(
            view,
            source_access=source_access,
            execution_host=execution_host,
            replies=replies,
            timeline=timeline,
        )
        # Never cache snapshots with an active pending/approval proposal because
        # approval tokens bind to external input/script bytes inside mounted roots.
        if view.get('pending') is None and view.get('approval') is None:
            fp = _stat_fingerprint(tracked_paths)
            if fp is not None:
                with self.lock:
                    self._snapshot_cache[name] = ((env_stamp, fp), tracked_paths, base_payload)
        return dict(base_payload, **live_fields)

    def file(self, name: str, mount: str, relative: str) -> Path:
        root = self.task(name)
        if mount in {'workspace', 'evidence'}:
            base = bounded(root / mount, root)
        else:
            source = self.record(root, 'actions.json')['config']['sources'][mount]
            base = self.read(Path(source))
        if base.is_dir():
            bounded(base / relative, base)
            path = resolve_mounted_path({'view': base}, 'view/' + (relative or '.'))
            parts = path.relative_to(base).parts
        else:
            if relative:
                raise ValueError('File mount has no children')
            path, parts = base, (base.name,)
        # Shared resolvers own native private/runtime exclusions. These extra
        # HTTP preview exclusions concern mounted contents (or a file root's
        # basename), not names of explicitly granted directory ancestors.
        if any(p.startswith('.') or re.search(r'(?i)(credential|secret|^keys?$|\.pem$|\.key$|^models\.toml$)', p)
               or mount != 'workspace' and re.search(r'(?i)(^logs?$|\.log$)', p) for p in parts):
            raise ValueError('Private/configuration files cannot be served')
        return path

    def source_preview(self, name: str, mount: str, relative: str) -> dict | None:
        path = self.file(name, mount, relative)
        if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('Preview/download limit is 16 MiB')
        root = self.task(name)
        if mount == 'workspace' or any(path.is_relative_to(root / d) for d in ('workspace', 'attempts')):
            return None
        # Only an explicitly clicked, currently authorized file is inspected.
        # The source owner recognizes the declared schema and owns coverage.
        try:
            return SourceToolGateway.inventory_source(path)
        except (ValueError, TypeError, KeyError):
            return None  # Malformed declarations remain downloadable text.

    def download(self, name: str, mount: str, relative: str) -> tuple[Path, bytes]:
        path = self.file(name, mount, relative)
        if not path.is_file():
            raise ValueError('Select a regular file')
        with path.open('rb') as stream:
            raw = stream.read(16 * 1024 * 1024 + 1)
        if len(raw) > 16 * 1024 * 1024:
            raise ValueError('Preview/download limit is 16 MiB')
        return path, raw

    def mutate(self, data: dict) -> dict:
        op = data['op']
        name = data.get('task', '')
        try:
            return self._mutate_impl(data)
        finally:
            if name and op not in {'reveal_file', 'open_file_external', 'resolve_file_path', 'preview_create'}:
                self._invalidate_task_cache(name)

    def _mutate_impl(self, data: dict) -> dict:
        op = data['op']
        name = data.get('task', '')
        if op == 'save_model_profile':
            return self.save_model_profile(data)
        if op == 'delete_model_profile':
            return self.delete_model_profile(data)
        if op == 'save_model_routes':
            return self.save_model_routes(data)
        if op == 'set_models_config_path':
            return self.set_models_config_path(data)
        if op == 'save_host':
            return self.save_host_entry(data)
        if op == 'delete_host':
            return self.delete_host_entry(data)
        if op == 'rename_task':
            from simple_ar.core.artifacts import read_json, write_json

            root = self.task(name)
            manifest_path = root / 'session_manifest.json'
            if not manifest_path.is_file():
                raise ValueError('目标不是有效的会话目录。')
            title = str(data.get('title') or '').strip()
            if len(title) > 120:
                raise ValueError('会话标题不能超过 120 个字符。')
            manifest = read_json(manifest_path)
            if title:
                manifest['display_title'] = title
            else:
                manifest.pop('display_title', None)
            write_json(manifest_path, manifest)
            return {'task': name, 'display_title': title or None}
        if op == 'set_auto_approve':
            root = self.task(name)
            enabled = data.get('auto_approve') is True
            with self.lock:
                if enabled:
                    self.auto_approve.add(name)
                else:
                    self.auto_approve.discard(name)
            return {'task': name, 'auto_approve': enabled}
        if op in {'archive_task', 'delete_task'}:
            if not name or name == '.':
                raise ValueError('不能归档或删除当前任务根目录。')
            root = self.task(name)
            if not (root / 'session_manifest.json').is_file():
                raise ValueError('目标不是有效的会话目录。')
            with self.lock:
                worker = self.workers.get(name)
                if worker and worker[0].is_alive():
                    raise ValueError('该会话正在运行，请先停止后再清理。')
                self.auto_approve.discard(name)
                self.errors.pop(name, None)
                if op == 'archive_task':
                    archive_dir = self.tasks / '.archived'
                    archive_dir.mkdir(parents=True, exist_ok=True)
                    dest = archive_dir / name
                    if dest.exists():
                        dest = archive_dir / f'{name}-{secrets.token_hex(3)}'
                    root.rename(dest)
                    return {'task': name, 'archived_to': str(dest)}
                if data.get('confirmed') is not True:
                    raise ValueError('彻底删除会话需要显式确认。')
                import shutil
                shutil.rmtree(root)
                return {'task': name, 'deleted': True}
        if op == 'grant_access':
            root = self.task(name)
            with self.lock:
                self.pool.ensure_can_mutate(name)
                self.validate_sources(root)
                changes = {}
                if data.get('allow_execution') is True:
                    changes['allow_execution'] = True
                if data.get('allow_network') is True:
                    changes['allow_network'] = True
                if data.get('allow_vision') is True:
                    changes['allow_vision'] = True
                if not changes:
                    raise ValueError('请选择要授予的权限（允许执行、联网检索或自动审图）。')
                ToolApplication.load(root).supply(
                    supply_id=str(data.get('supply_id') or secrets.token_hex(8)),
                    reason='用户在桌面工作台授予会话权限',
                    changes=changes,
                )
                if data.get('auto_approve') is True:
                    self.auto_approve.add(name)
            return {'task': name, 'granted': sorted(changes)}
        if op == 'revise_figure':
            from simple_ar.report.figure_bundle import (
                build_figure_revision_feedback,
                discover_figure_bundles,
                snapshot_figure_revision,
            )

            root = self.task(name)
            figure_path = str(data.get('figure') or '').strip()
            items = data.get('items')
            if not figure_path or not isinstance(items, list) or not items:
                raise ValueError('请提供目标图表路径及至少一条修订意见。')
            bundles = discover_figure_bundles(root)
            matched = next((b for b in bundles if b['path'] == figure_path or f"workspace/{b['path']}" == figure_path), None)
            generator_script = matched['generator_script'] if matched else data.get('generator_script')
            snapshot_entry = snapshot_figure_revision(
                root, figure_path, note='; '.join(str(it.get('note', '')).strip() for it in items[:3])
            )
            feedback_text = build_figure_revision_feedback(
                figure_path,
                generator_script=generator_script,
                items=items,
            )
            submission_id = str(data.get('submission_id') or f'figrev-{secrets.token_hex(6)}')
            for path in ('session_manifest.json', 'actions.json',
                         'tools/submissions/feedback.json', 'tools/submissions/.feedback.lock'):
                bounded(root / path, root)
            receipt = ToolApplication.submit_feedback(
                root,
                submission_id=submission_id,
                feedback=feedback_text,
                independent_review_required=data.get('independent_review_required'),
            )
            result = {
                'task': name,
                'figure': figure_path,
                'archived_revision': snapshot_entry,
                'submission': receipt,
                'message': f"已归档当前版本为 v{snapshot_entry['version']} 并提交图表修订请求",
            }
            with self.lock:
                if receipt['status'] != 'applied' and not self.pool.is_live(name) and self.pool.live_count() < self.pool.max_concurrent:
                    try:
                        self.validate_sources(root)
                    except (OSError, ValueError, KeyError, TypeError):
                        pass
                    else:
                        self.dispatch(name, root, {'submission_id': submission_id})
            return result
        if op == 'feedback':
            root = self.task(name)
            for path in ('session_manifest.json', 'actions.json',
                         'tools/submissions/feedback.json', 'tools/submissions/.feedback.lock'):
                bounded(root / path, root)
            # Reception has its own original owner/lock. A running worker must
            # not prevent acceptance or write feedback into a loaded snapshot.
            receipt = ToolApplication.submit_feedback(root, submission_id=data['submission_id'],
                feedback=data['feedback'], independent_review_required=data.get('independent_review_required'))
            result = {'task': name, 'submission': receipt,
                'message': '意见已加入排队，当前步骤完成后将立即采纳'}
            with self.lock:
                if receipt['status'] == 'applied':
                    result['message'] = '该意见已被采纳，无需重复提交'
                elif self.pool.is_live(name):
                    result['message'] = '意见已加入排队，当前步骤完成后将立即采纳'
                elif self.pool.live_count() >= self.pool.max_concurrent:
                    result['message'] = '意见已保存，但当前已达最大并行任务数，稍后可手动点击继续'
                else:
                    try:
                        self.validate_sources(root)
                    except (OSError, ValueError, KeyError, TypeError):
                        result['message'] = '意见已保存；请先恢复原始目录授权后再继续执行'
                    else:
                        self.dispatch(name, root, {'submission_id': data['submission_id']})
                        result['message'] = '反馈已提交并继续执行'
            return result
        if op in {'reveal_file', 'open_file_external', 'resolve_file_path'}:
            mount = str(data.get('mount') or 'workspace').strip()
            relative = str(data.get('path') or '').strip()
            target = self.file(name, mount, relative)
            if op == 'resolve_file_path':
                return {'task': name, 'path': str(target.resolve())}
            reveal = op == 'reveal_file'
            _open_path_in_os(target, reveal=reveal)
            return {
                'task': name,
                'path': str(target.resolve()),
                'message': '已在系统文件夹中显示' if reveal else '已使用系统默认应用打开',
            }
        if op == 'stop':
            with self.lock:
                worker = self.workers.get(name)
                if not worker or not worker[0].is_alive():
                    raise ValueError('No local worker; external processes are not controlled here')
                worker[1].set()
            return {'message': '已请求安全暂停，等待当前步骤完成后自动保存并暂停'}
        with self.lock:
            if op in {'preview_create', 'create'}:
                if self.pool.live_count() >= self.pool.max_concurrent:
                    raise ValueError(f'已达到最大并行会话上限（{self.pool.max_concurrent}），请先等待或暂停一个会话。')
            else:
                self.pool.ensure_can_mutate(name)
            if op == 'preview_create':
                return self.preview_creation(data)
            if op == 'create':
                if data.get('confirmed') is not True:
                    raise ValueError('Confirm displayed access and hard caps')
                args, digest = self.creation_inputs(data)
                root = self.task('task-' + secrets.token_hex(8))
                options = native_creation_options(args)
                descriptors = self.extension_grants(options['extensions'])

                def verify(result):
                    # The creation owner already resolved these input values.
                    # Compare the file snapshot and actual binding before committing.
                    if args.task_config and hashlib.sha256(read_task_config_bytes(
                            self.read(args.task_config))).hexdigest() != digest:
                        raise ValueError('Task configuration changed during creation')
                    for extension in result[0].get('extensions', []):
                        if descriptors.get(extension['path']) != extension['descriptor_sha256']:
                            raise ValueError('Extension descriptor changed during inspection')
                    identity, _ = self.creation_identity(args, digest, options, result)
                    if not hmac.compare_digest(str(data.get('preview_id', '')), identity):
                        raise ValueError('Effective configuration changed; preview and confirm again')

                raw_host = str(data.get('execution_host') or '').strip()
                if raw_host:
                    from simple_ar.runtime.hosts import HostCatalog

                    HostCatalog.discover(self.project).get(raw_host)
                ToolApplication.create(root, args.request, verify_creation=verify, **options)
                if raw_host:
                    from simple_ar.core.artifacts import read_json, write_json

                    actions_path = root / 'actions.json'
                    saved_actions = read_json(actions_path)
                    saved_actions.setdefault('config', {})['execution_host'] = raw_host
                    write_json(actions_path, saved_actions)
                if data.get('auto_approve') is True and options.get('allow_execution'):
                    self.auto_approve.add(root.name)
                return {'task': root.name}
            root = self.task(name)
            # Launch grants also constrain execution of retained tasks. An old
            # manifest cannot silently add arbitrary host materials to a run.
            self.validate_sources(root)
            if op == 'switch':
                if data.get('confirmed') is not True:
                    raise ValueError('Confirm the selected recipient connection')
                binding, identity = self.connection(data['model'])
                if data.get('binding_id') != identity:
                    raise ValueError('Connection changed after confirmation')
                ToolApplication.load(root).switch_model(data['model'], switch_id=data['switch_id'],
                    reason=data['reason'], expected_connection=binding)
                return {'task': name}
            if op == 'authorize_remaining':
                raw_allowances = data.get('allowances')
                if not isinstance(raw_allowances, dict) or not raw_allowances:
                    raise ValueError('请至少指定一项要追加的资源额度。')
                allowed_dims = {'llm_requests', 'total_tokens', 'process_invocations', 'process_wall_seconds'}
                allowances: dict[str, int | float] = {}
                for dim, val in raw_allowances.items():
                    if dim not in allowed_dims:
                        raise ValueError(f'不支持的资源维度：{dim}')
                    if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
                        raise ValueError(f'追加额度必须为正数：{dim}')
                    allowances[dim] = float(val) if dim == 'process_wall_seconds' else int(val)
                auth_id = str(data.get('authorization_id') or secrets.token_hex(8))
                auto_resume = data.get('auto_resume', True) is not False
                default_reason = '用户在桌面工作台追加额度并继续任务' if auto_resume else '用户在桌面工作台仅追加剩余额度'
                reason = str(data.get('reason') or default_reason).strip()
                if auto_resume:
                    self.dispatch(name, root, {
                        'resource_allowances': allowances,
                        'authorization_id': auth_id,
                        'authorization_reason': reason,
                    })
                    return {'task': name, 'authorized': allowances, 'auto_resume': True, 'message': '已追加额度并继续执行'}
                # Official standalone capacity grant: commits to BudgetLedger
                # without dispatching any model or tool call.
                ToolApplication.load(root).run(
                    resource_allowances=allowances,
                    authorization_id=auth_id,
                    authorization_reason=reason,
                    should_stop=lambda: True,
                    progress=lambda _: None,
                )
                return {'task': name, 'authorized': allowances, 'auto_resume': False, 'message': '已追加剩余额度（未自动续跑，可随时发送新指令）'}
            if op == 'reconcile_interrupted_process':
                from simple_ar.core.artifacts import read_json as _read_json, write_json as _write_json
                from simple_ar.core.budget import BudgetLedger
                from simple_ar.core.process import probe_process_liveness, reconcile_interrupted_process

                proc_dir = root / 'tools' / 'processes'
                if not proc_dir.is_dir():
                    raise ValueError('未找到可恢复的中断进程记录。')
                ledger = BudgetLedger.load(root / 'budget_ledger.json')
                force_reconcile = bool(data.get('force', False))
                reconciled_ids: list[str] = []
                for child in sorted(proc_dir.iterdir()):
                    receipt_path = child / 'invocation.json'
                    if not receipt_path.is_file():
                        continue
                    bounded(receipt_path, root)
                    rec = _read_json(receipt_path)
                    if rec.get('status') not in {'finished', 'stopped'}:
                        reconcile_interrupted_process(
                            receipt_path,
                            ledger,
                            reason='Interrupted by client shutdown; confirmed stopped by user (no replay)',
                            force=force_reconcile,
                            liveness_probe=lambda r: probe_process_liveness(r, project_root=self.project),
                        )
                        reconciled_ids.append(str(rec.get('invocation_id') or child.name))
                if not reconciled_ids:
                    raise ValueError('当前没有未结束的中断进程记录。')
                manifest_path = root / 'session_manifest.json'
                if manifest_path.is_file():
                    manifest = _read_json(manifest_path)
                    manifest['status_reason'] = (
                        f"已确认中断进程已结束（未重放）：{', '.join(reconciled_ids)}"
                    )
                    _write_json(manifest_path, manifest)
                auto_resume = data.get('auto_resume', True) is not False
                if auto_resume:
                    self.dispatch(name, root, {})
                    return {
                        'task': name,
                        'reconciled': reconciled_ids,
                        'auto_resume': True,
                        'message': f"已确认 {len(reconciled_ids)} 个中断进程结束（未重放）并继续执行",
                    }
                return {
                    'task': name,
                    'reconciled': reconciled_ids,
                    'auto_resume': False,
                    'message': f"已确认 {len(reconciled_ids)} 个中断进程结束（未重放），可点击继续",
                }
            if op not in {'resume', 'approve', 'reject'}:
                raise ValueError('Unsupported operation')
            kwargs = {}
            if op in {'approve', 'reject'}:
                approval = self.snapshot_unlocked_approval(root)
                if not approval or data['token'] != approval:
                    raise ValueError('Approval differs from current pending proposal')
            if op == 'reject':
                rejection = ExecutionRejection(data.get('reason', ''))
                used = False

                def reject_proposal(_call, token):
                    nonlocal used
                    if not used and token == approval:
                        used = True
                        return rejection
                    return False

                kwargs['approve'] = reject_proposal
            elif op == 'approve':
                remember = data.get('remember_execution', False)
                if type(remember) is not bool:
                    raise ValueError('Remembering execution must be a boolean choice')
                kwargs['approved_execution'] = data['token']
                kwargs['remember_execution'] = remember
            elif op == 'resume':
                if data.get('auto_approve') is True:
                    self.auto_approve.add(name)
                elif data.get('auto_approve') is False:
                    self.auto_approve.discard(name)
                if data.get('retry_model') is True or self._needs_model_retry(root):
                    kwargs['retry_model'] = True
            self.dispatch(name, root, kwargs)
            return {'task': name, 'message': 'Worker dispatched; task outcome remains in original manifest'}

    def _needs_model_retry(self, root: Path) -> bool:
        """Return True when the pending operation is a failed model call without a durable reply."""
        try:
            state = self.record(root, 'actions.json')
        except Exception:
            return False
        pending = state.get('pending')
        if not isinstance(pending, dict):
            return False
        active = pending.get('action') if pending.get('inspection') else pending
        if not isinstance(active, dict) or active.get('kind') != 'model':
            return False
        attempt_id = active.get('attempt')
        if not isinstance(attempt_id, str) or not attempt_id:
            return False
        attempt_dir = root / 'attempts' / attempt_id
        if not (attempt_dir / 'attempt_manifest.json').is_file() or (attempt_dir / 'native_result.json').is_file():
            return False
        try:
            manifest = self.record(root, f'attempts/{attempt_id}/attempt_manifest.json')
        except Exception:
            return False
        return manifest.get('status') == 'failed'

    def dispatch(self, name: str, root: Path, kwargs: dict) -> None:
        """Launch a local worker under self.lock; no input or task state is owned here."""
        self.pool.ensure_can_dispatch(name)
        try:
            host_id = (read_json(root / 'actions.json').get('config') or {}).get('execution_host')
            self.pool.register_host(name, host_id if isinstance(host_id, str) else None)
        except Exception:
            self.pool.register_host(name, None)
        stop = threading.Event()
        run_kwargs = dict(kwargs)
        if 'approve' not in run_kwargs:
            def _dynamic_approve(_call, _token) -> bool:
                with self.lock:
                    return name in self.auto_approve
            run_kwargs['approve'] = _dynamic_approve

        def record_progress(message: str) -> None:
            text = public_text(str(message).strip()[:300])
            if not text:
                return
            with self.lock:
                prev = self.live_progress.get(name)
                lines = list(prev.get('lines', [])) if isinstance(prev, dict) else []
                lines.append(text)
                if len(lines) > 80:
                    lines = lines[-80:]
                self.live_progress[name] = {'message': text, 'updated_at': time.time(), 'lines': lines}

        def run():
            try:
                ToolApplication.load(root).run(**run_kwargs, progress=record_progress, should_stop=stop.is_set)
            except Exception:
                with self.lock:
                    self.errors[name] = 'Worker could not continue; inspect original task records with CLI'
            finally:
                with self.lock:
                    self.live_progress.pop(name, None)
                    self._snapshot_cache.pop(name, None)
                    self._delivery_cache.pop(name, None)

        thread = threading.Thread(target=run, daemon=True)
        self.errors.pop(name, None)
        self._snapshot_cache.pop(name, None)
        self._delivery_cache.pop(name, None)
        self.workers[name] = thread, stop
        thread.start()

    def snapshot_unlocked_approval(self, root: Path) -> str | None:
        approval = self.task_view(root)['approval']
        return approval['token'] if approval else None


def server(workspace: Workspace, port: int = 0) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # URLs and task content never enter access logs.

        def send(self, status, content, kind='application/json', *, headers=None, allow_inline_style=False):
            raw = content if isinstance(content, bytes) else json.dumps(public_data(content), ensure_ascii=False).encode()
            try:
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                style_src = "style-src 'self' 'unsafe-inline'" if allow_inline_style else "style-src 'self'"
                self.send_header(
                    'Content-Security-Policy',
                    f"default-src 'self'; img-src 'self' blob: data:; frame-src 'self' blob:; object-src 'self' blob:; script-src 'self'; {style_src}; frame-ancestors 'none'",
                )
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

        def guard(self, mutation=False):
            if self.headers.get('Host') != self.server.authority:
                raise PermissionError
            if mutation and self.headers.get('Origin') != self.server.origin:
                raise PermissionError
            if self.headers.get('Authorization') != 'Bearer ' + token:
                raise PermissionError

        def do_GET(self):
            try:
                url = urlsplit(self.path)
                if url.path == '/' or url.path == '/desktop' or url.path.startswith('/desktop/'):
                    if self.headers.get('Host') != self.server.authority:
                        raise PermissionError
                    assets_root = (Path(__file__).parent / 'desktop_assets').resolve()
                    rel = url.path[len('/desktop/'):] if url.path.startswith('/desktop/') else ''
                    target = bounded(assets_root / (rel or 'index.html'), assets_root)
                    if not target.is_file():
                        target = bounded(assets_root / 'index.html', assets_root)
                    mime = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
                    if target.suffix.lower() in {'.js', '.mjs'}:
                        mime = 'application/javascript; charset=utf-8'
                    elif target.suffix.lower() == '.css':
                        mime = 'text/css; charset=utf-8'
                    elif target.suffix.lower() == '.html':
                        mime = 'text/html; charset=utf-8'
                    self.send(200, target.read_bytes(), mime, allow_inline_style=True)
                    return
                self.guard()
                q = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
                if url.path == '/api/meta':
                    self.send(200, dict(project=str(workspace.project), reads=list(map(str, workspace.reads)),
                                        tasks=str(workspace.tasks), profiles=workspace.profiles(),
                                        creation_defaults=workspace.creation_defaults(),
                                        platform=sys.platform,
                                        vision_route=workspace.vision_route_status()))
                elif url.path == '/api/model-settings':
                    self.send(200, workspace.model_settings())
                elif url.path == '/api/hosts':
                    self.send(200, workspace.hosts())
                elif url.path == '/api/hosts/probe':
                    self.send(200, workspace.probe_host(q['host']))
                elif url.path == '/api/hosts/telemetry':
                    self.send(200, workspace.host_telemetry(q['host']))
                elif url.path == '/api/tasks':
                    self.send(200, workspace.listing(include_timestamps=q.get('meta') == '1'))
                elif url.path == '/api/task':
                    self.send(200, workspace.snapshot(q['task']))
                elif url.path == '/api/delivery':
                    self.send(200, workspace.delivery(q['task']))
                elif url.path == '/api/figures':
                    self.send(200, workspace.figures(q['task']))
                elif url.path == '/api/figure-revision':
                    p, raw = workspace.figure_revision_download(q['task'], q['figure'], int(q['version']))
                    kind = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
                    self.send(200, raw, kind)
                elif url.path == '/api/source-preview':
                    self.send(200, workspace.source_preview(q['task'], q['mount'], q.get('path', '')))
                elif url.path == '/api/files':
                    p = workspace.file(q['task'], q['mount'], q.get('path', ''))
                    if p.is_dir():
                        rows = []
                        children = list(islice(p.iterdir(), 257))
                        if len(children) > 256:
                            raise ValueError('Choose a narrower directory (256 entries maximum)')
                        for child in sorted(children):
                            try:
                                rel = (Path(q.get('path', '')) / child.name).as_posix()
                                checked = workspace.file(q['task'], q['mount'], rel)
                                rows.append(dict(name=child.name, path=rel, directory=checked.is_dir()))
                            except ValueError:
                                continue
                        self.send(200, rows)
                    else:
                        self.send(200, [dict(name=p.name, path='', directory=False)])
                elif url.path == '/api/pdf-page':
                    from simple_ar.report.export import render_pdf_page

                    p, raw = workspace.download(q['task'], q['mount'], q.get('path', ''))
                    if p.suffix.lower() != '.pdf':
                        raise ValueError('Page preview requires a PDF')
                    page, count = render_pdf_page(raw, int(q['page']))
                    self.send(200, page, 'image/png', headers={'X-PDF-Pages': str(count)})
                elif url.path == '/api/file':
                    p, raw = workspace.download(q['task'], q['mount'], q.get('path', ''))
                    kind = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
                    if p.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp', '.pdf', '.zip'}:
                        raw = public_text(raw.decode('utf-8')).encode()
                        kind = 'text/plain; charset=utf-8'
                    self.send(200, raw, kind)
                else:
                    self.send(404, {'error': 'Unknown route'})
            except PermissionError:
                self.send(403, {'error': 'Local host/session protection rejected request'})
            except Exception:
                self.send(400, {'error': 'Unavailable record, path or configuration; inspect launch grants and original task'})

        def do_POST(self):
            op = None
            try:
                self.guard(mutation=True)
                if self.path != '/api/action' or self.headers.get_content_type() != 'application/json':
                    raise ValueError
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 65536:
                    raise ValueError
                data = json.loads(self.rfile.read(size))
                op = data.get('op') if isinstance(data, dict) else None
                self.send(200, workspace.mutate(data))
            except PermissionError:
                self.send(403, {'error': 'Local host/origin/session protection rejected request'})
            except ValueError as exc:
                if op in {'save_model_profile', 'delete_model_profile', 'save_model_routes', 'set_models_config_path', 'save_host', 'delete_host', 'rename_task', 'switch', 'grant_access', 'authorize_remaining', 'archive_task', 'delete_task', 'revise_figure', 'reveal_file', 'open_file_external', 'resolve_file_path', 'reconcile_interrupted_process'} and str(exc):
                    self.send(400, {'error': public_text(str(exc))})
                else:
                    self.send(400, {'error': 'Action rejected; check confirmation, caps, current proposal and original task records'})
            except Exception:
                self.send(400, {'error': 'Action rejected; check confirmation, caps, current proposal and original task records'})

    httpd = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    httpd.daemon_threads = True
    httpd.authority = f'127.0.0.1:{httpd.server_port}'
    httpd.origin = 'http://' + httpd.authority
    httpd.session_token = token
    return httpd


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root', type=Path, required=True)
    parser.add_argument('--read-root', type=Path, action='append', default=[])
    parser.add_argument('--task-root', type=Path, required=True)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    # A thin HTTP consumer never asks the launch terminal CLI intake questions.
    sys.stdin = io.StringIO()
    workspace = Workspace(args.project_root.absolute(), [p.absolute() for p in args.read_root],
                          args.task_root.absolute())
    httpd = server(workspace, args.port)
    print(f'Open {httpd.origin}/desktop/#{httpd.session_token}', flush=True)
    print('Keep this process alive. Stop requests wait for action boundaries; no provider cancellation.', flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        with workspace.lock:
            workers = list(workspace.workers.values())
            for _, stop in workers:
                stop.set()
        if any(thread.is_alive() for thread, _ in workers):
            print('Waiting for current actions to return and save boundary stops; no provider cancellation.', flush=True)
        for thread, _ in workers:
            thread.join()


if __name__ == '__main__':
    main()
