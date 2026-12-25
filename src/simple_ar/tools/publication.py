"""Template-first publication export through the shared rendering process owner."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Literal, Callable, Iterable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from simple_ar.core.budget import BudgetError
from simple_ar.core.capabilities import ArtifactStore
from simple_ar.core.process import ProcessSpec, run_process
from simple_ar.report.export import (ReportExportError, ReportExportResourceError, export_acm_report,
    export_tex_report, _asset_path, _collect_local_tex_inputs, ARTICLE_RENDERING_VERSION,
    ARTICLE_RENDERING_VERSIONS, publication_template_inputs, report_image_targets, validate_publication_checks)
from simple_ar.report.html_export import export_html_report
from simple_ar.tools.specs import CommonToolSpec, ToolResult
from simple_ar.tools.workspace import DeliveryRequest, _private_name, resolve_mounted_path


PUBLICATION_ASSET_PROTOCOL = 'referenced.v2'
PUBLICATION_CONSUMER_PROTOCOL = 'consumed.v3'
_PUBLICATION_BYTES_CONTRACT = 'publication_bytes.v1'


def _general_conversion(binding: dict) -> bool:
    """Consume authored bytes without adopting an earlier computation."""
    identity = binding.get('report_identity')
    return (binding.get('consumer_contract') == _PUBLICATION_BYTES_CONTRACT
            and not binding.get('candidate_result')
            and (identity is None or isinstance(identity, dict) and identity.get('kind') == 'conversion'))


def _authorized_image(workspace: Any, path: Path) -> Path:
    """Normalize authored relative paths without erasing forbidden lexical hops."""
    if any(_private_name(part) for part in path.parts if part not in {'.', '..'}):
        raise ValueError('Private/runtime publication images are not supported')
    if any(parent.is_symlink() or parent.is_junction() for parent in (path, *path.parents)):
        raise ValueError('Symlink publication images are not supported')
    return workspace.resolve(os.path.abspath(path))


def _input_key(root: Path, path: Path) -> str:
    # An explicit source grant can live on another drive. Absolute keys still
    # compose with Path / key and never create a new authority grant.
    try:
        return Path(os.path.relpath(path, root)).as_posix()
    except ValueError:
        return path.as_posix()


class PublicationTemplate(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    path: str = Field(min_length=1, max_length=500,
        description='Trusted workspace Pandoc LaTeX template, relative to the Markdown directory. Requires $body$ after \\begin{document} and the standard $for(header-includes)$$header-includes$$endfor$ hook in the preamble for renderer-owned support. Source YAML metadata is excluded. No partials/scripts/downloads. Not arbitrary conference TeX or a sandbox.')
    assets: list[str] = Field(default_factory=list, max_length=32,
        description='Explicit flat companion filenames beside the template: cls/sty/bst/tex/png/jpg/jpeg/pdf, at most 16 MB total. Copied to project root; reference those names there. No automatic directory copy.')
    engine: str = Field(default='pdflatex', pattern='^(pdflatex|xelatex)$',
        description='Installed trusted TeX engine; xelatex for multilingual fonts supplied by template. BibTeX only; no custom build commands.')
    top_level_division: Literal['section', 'chapter', 'part'] | None = Field(default=None,
        exclude_if=lambda value: value is None,
        description='Optional Pandoc body heading level required by the supplied layout, e.g. chapter for a report/book template. No class-name inference or scientific restructuring. Omit to retain the historical section-based body.')


class PublicationChecks(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    max_pages: int | None = Field(default=None, gt=0,
        description='User-declared maximum for all PDF pages, including references and appendices; not an inferred venue policy.')
    forbidden_identifiers: list[str] | None = Field(default=None, min_length=1, max_length=32,
        description='User-supplied exact case-sensitive Unicode literals, 1–32 unique nonblank strings of at most 200 characters without controls. Checks extracted text only; no regex, OCR or anonymity certification.')

    @model_validator(mode='after')
    def validate_rules(self) -> PublicationChecks:
        validate_publication_checks(self.model_dump(exclude_none=True))
        return self


class PublicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    markdown: str = Field(description="Workspace Markdown (`.md`) or authored LaTeX (`.tex`) manuscript file. Both `.md` and `.tex` support `format='html'` (zero Pandoc/TeX) AND native PDF compilation (`compile_pdf=true`; `.tex` compiles directly via pdflatex/xelatex + bibtex with automatic byte-bound PDF provenance and zero Pandoc). Local image paths are relative to it; modern tasks authorize referenced images through existing workspace/source grants. references.bib and trusted templates retain manuscript-directory scope.")
    title: str = Field(default="", max_length=500)
    compile_pdf: bool = Field(default=True,
        description='Compile the explicitly requested publication to PDF. Set false for an editable TeX project only. Ordinary Markdown/figure delivery does not require this export tool; the historical default within an export request is unchanged.')
    format: Literal['latex', 'html'] | None = Field(default=None,
        exclude_if=lambda value: value is None,
        description='Optional export format. Omit or set "latex" for the standard TeX/PDF exporter. Set "html" for the built-in pure-Python self-contained academic HTML exporter (supports both `.md` and `.tex` + `references.bib`, Base64-embeds figures, renders tables/math/verification badges, zero Pandoc/LaTeX required — do not write custom HTML converter scripts). HTML export never satisfies an explicit PDF requirement.')
    theme: Literal['academic_paper', 'technical_report', 'engineering_rfc', 'systematic_review'] | None = Field(default=None,
        exclude_if=lambda value: value is None,
        description='Optional HTML visual theme when format="html": "academic_paper" (default), "technical_report", "engineering_rfc", or "systematic_review".')
    layout: Literal['article', 'acm'] | None = Field(default=None,
        exclude_if=lambda value: value is None,
        description='Markdown (`.md`) only — omit when `markdown` is a `.tex` file (authored `.tex` owns its own \\documentclass). Built-in layout: article is a single-column report; acm is the ACM manuscript. Article selects pdfLaTeX or XeLaTeX with CTeX/Fandol from the content. Choose layout or a trusted template; omit both for historical ACM. This does not request export or certify quality.')
    citation_style: Literal['numeric', 'template'] | None = Field(default=None,
        exclude_if=lambda value: value is None,
        description='Optional publication presentation choice. Select numeric for readable bracketed numbers, including narrative citations and authorless sources; supplied templates must load natbib and the default bibliography style becomes plainurl (TeX urlbst package, retaining URL/DOI; a literal template style still owns its choice). Select template to explicitly honor template citation defaults (built-in ACM stays numeric). May be chosen from the ordinary publication goal; no hashes or source metadata edits needed. Omit/null preserves historical rendering, request bindings and manifest shape. Exact citekeys, BibTeX records and template class/body remain unchanged.')
    caption_source: Literal['markdown', 'manifest', 'adjacent'] | None = Field(default=None,
        exclude_if=lambda value: value is None,
        description='Choose figure captions in the Markdown image text, in figures/figures_manifest.json, or in the paragraph immediately following each image (adjacent). Adjacent paragraphs are complete captions, including any authored labels; their labels are not duplicated. Omit for the existing authoring owner (Markdown for an ordinary file); ordinary prose is never inferred to be a caption.')
    checks: PublicationChecks | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional finite rules explicitly supplied by the user. Requires compile_pdf=true and installed Poppler tools. Missing tools, bounded-output failure or rule failure retain diagnostics and prevent final delivery. No automatic edits or recompile; absence of literals never certifies anonymity.')
    template: PublicationTemplate | None = Field(default=None,
        description='Markdown (`.md`) only — omit for authored `.tex` files. Explicit user-provided trusted template bundle, mutually exclusive with layout. Omit both for the historical ACM manuscript layout. Compilation does not establish anonymous/page/official compliance.')
    render_preview: bool = Field(default=False, exclude_if=lambda value: value is False,
        description="Explicitly render every compiled PDF page with Poppler at 120 DPI, scaled to a maximum 1600 pixels per dimension. Requires compile_pdf=true. Returns PNG locators for optional inspect_images; rendering is not visual review. Note: PDF compilation uses up to 4 process_invocations and render_preview=true adds 2 more (6 total); omit render_preview on final re-exports once layout is verified. Incomplete previews prevent delivery. False preserves historical request bindings.")
    delivery: DeliveryRequest | None = Field(default=None,
        description="Optional explicit final delivery after successful export/compilation. Exported files are added automatically; artifacts selects other already-existing outputs or retained task evidence. Disclose unresolved work. This does not certify scientific or visual quality. Request this operation alone when delivering.")
    @model_validator(mode="after")
    def validate_preview(self) -> PublicationRequest:
        if self.layout is not None and self.template is not None:
            raise ValueError('Choose a built-in layout or a supplied template, not both')
        if self.theme is not None and self.format != 'html':
            raise ValueError('theme is only supported with format="html"')
        if self.format == 'html':
            if self.template is not None or self.layout is not None:
                raise ValueError('format="html" cannot be combined with LaTeX layout or template')
            if self.render_preview or self.checks is not None:
                raise ValueError('format="html" does not support PDF render_preview or PDF checks')
            return self
        if self.render_preview and not self.compile_pdf:
            raise ValueError("render_preview requires compile_pdf=true")
        if self.checks is not None and not self.compile_pdf:
            raise ValueError('checks requires compile_pdf=true')
        return self


class ExportRequest(PublicationRequest):
    """Saved Writer preparation compatibility; ordinary exports use PublicationRequest."""
    candidate_result: str = Field(default='',max_length=500,exclude_if=lambda value:not value,
        description='Same-task writing-work receipt for historical prepared-publication control; not final delivery.')

    @model_validator(mode='after')
    def validate_candidate(self) -> ExportRequest:
        if self.candidate_result and self.delivery is not None:
            raise ValueError('Candidate preparation has no final delivery authority')
        return self


def publication_tool_specs(*, preparation: bool = True, sandbox_execution: bool = False) -> list[CommonToolSpec]:
    return [CommonToolSpec(name="export_report", domain="publication", permission_level="execution",
        completion={'field': 'delivery', 'closing': True},
        risk_level="medium", input_schema=(ExportRequest if preparation else PublicationRequest).model_json_schema(),
        description=("Export workspace Markdown, bibliography and figures as an editable TeX project. "
            "Choose the built-in article or ACM layout, or a trusted Pandoc template; omitting both preserves ACM. "
            "Use for requested publication, not ordinary Markdown delivery. Compilation and optional page checks "
            "or previews require their dependencies. "
            + ("Rendering processes use the authorized workspace scope without per-command approval. "
               if sandbox_execution else "Execution requires approval and is not sandboxed. ")
            + "No shell escape or official template discovery. Rendering and literal checks do not certify "
            "scientific, visual or venue compliance. Failed checks retain the project."))]


def export_input_binding(source: Path, request: ExportRequest, *, output_root: Path | None = None,
                         include_images: bool = True, image_paths: list[str] | None = None,
                         image_binding_version: int = 1, workspace: Any = None,
                         saved: dict | None = None) -> dict[str, Any]:
    """Pin authoring inputs once for approval and export recovery, without secrets."""
    root = source.parent.resolve()
    inputs = {}
    fields = request.model_dump(exclude_none=True)
    for path in (source, root / 'references.bib', root / 'figures/figures_manifest.json'):
        if path.exists() and not path.resolve().is_relative_to(root):
            raise ValueError('Export input escapes the manuscript directory')
        key = path.relative_to(root).as_posix()
        inputs[key] = None
        if path.is_file():
            with path.open('rb') as file:
                inputs[key] = hashlib.file_digest(file, 'sha256').hexdigest()
    if source.suffix.lower() == '.tex' and source.is_file():
        tex_text = source.read_text(encoding='utf-8')
        for inc_path in _collect_local_tex_inputs(tex_text, root):
            if output_root is not None and inc_path.is_relative_to(output_root.resolve()):
                raise ValueError('Derived publication files cannot supply authoring TeX inputs')
            with inc_path.open('rb') as file:
                inputs[_input_key(root, inc_path)] = hashlib.file_digest(file, 'sha256').hexdigest()
    if request.layout == 'article' and (saved is None or 'article_rendering' in saved):
        # Pin policy and original input bytes before any execution. The already
        # authorized Pandoc pass, not another parser, owns visible-text selection.
        # Unversioned article receipts retain their historical binding.
        policy = saved['article_rendering'] if saved is not None else {'schema_version': ARTICLE_RENDERING_VERSION}
        if policy not in ({'schema_version': version} for version in ARTICLE_RENDERING_VERSIONS):
            raise ValueError('Unsupported article rendering policy; retain the saved publication')
        fields['article_rendering'] = policy
    if (request.format != 'html' and request.layout in {None, 'acm'} and request.template is None
            and (saved is None or 'technical_rendering' in saved)):
        policy = saved['technical_rendering'] if saved is not None else 'natural'
        if policy != 'natural':
            raise ValueError('Unsupported ACM technical rendering policy; retain the saved publication')
        fields['technical_rendering'] = policy
    if request.template is not None:
        for path in publication_template_inputs(root, request.template.model_dump()).values():
            authorized = resolve_mounted_path({'workspace': root}, str(path))
            if output_root is not None and authorized.is_relative_to(output_root.resolve()):
                raise ValueError('Derived publication files cannot supply a new template')
            with authorized.open('rb') as file:
                inputs[authorized.relative_to(root).as_posix()] = hashlib.file_digest(file, 'sha256').hexdigest()
    if not include_images:
        return {**fields, 'inputs': inputs}
    if image_binding_version not in {1, 2}:
        raise ValueError('Unsupported publication image binding version; preserve the receipt')
    if image_binding_version == 2:
        if workspace is None:
            raise ValueError('Referenced publication images require workspace authority')
        if source.suffix.lower() == '.tex':
            from simple_ar.report.html_export import latex_image_targets

            targets = latex_image_targets(
                source.read_text(encoding='utf-8'),
                root,
                prefer_raster=(request.format == 'html'),
            )
        else:
            targets = report_image_targets(source.read_text(encoding='utf-8'))
        manifest_path = root / 'figures/figures_manifest.json'
        variants = {}
        if manifest_path.is_file():
            for row in json.loads(manifest_path.read_bytes()).get('figures', []):
                if row.get('exports'):
                    variants[row['path']] = row['exports']
        referenced = list(targets)
        for target in targets:
            exports = variants.get(target, {})
            if not isinstance(exports, dict):
                raise ValueError('Recorded figure exports must be a format-to-path map')
            for format_name, variant in exports.items():
                if format_name not in {'png', 'svg', 'pdf', 'jpg', 'jpeg'} or not isinstance(variant, str):
                    raise ValueError('Unsupported recorded figure export')
                referenced.append(variant)
        total = 0
        if len(referenced) > 4096:
            raise ValueError('Publication image input count exceeds 4096')
        for target in dict.fromkeys(referenced):
            path = _asset_path(root, target, resolve_image=lambda path: _authorized_image(workspace, path))
            if output_root is not None and path.is_relative_to(output_root.resolve()):
                raise ValueError('Derived publication files cannot supply authoring images')
            total += path.stat().st_size
            if total > 256_000_000:
                raise ValueError('Publication image inputs exceed 256 MB')
            with path.open('rb') as file:
                inputs[_input_key(root, path)] = hashlib.file_digest(file, 'sha256').hexdigest()
        return {**fields, 'inputs': inputs, 'image_binding_version': 2}
    if image_paths is not None:
        # Recovery checks the renderer's retained dependencies. New approvals
        # still inventory potential images; existing publications do not depend
        # on unrelated workspace files appearing later.
        if len(image_paths)>4096:
            raise ValueError('Publication image input count exceeds 4096')
        total = 0
        for key in image_paths:
            if key in inputs:
                continue
            path = resolve_mounted_path({'workspace': root}, str(root/key))
            if (not path.is_file() or path.suffix.lower() not in {'.png','.jpg','.jpeg','.svg','.pdf'}
                    or output_root is not None and path.is_relative_to(output_root.resolve())):
                raise ValueError('Invalid retained publication image input')
            total += path.stat().st_size
            if total>256_000_000:
                raise ValueError('Publication image inputs exceed 256 MB')
            with path.open('rb') as file:
                inputs[key] = hashlib.file_digest(file, 'sha256').hexdigest()
        return {**fields, 'inputs':inputs, 'image_binding_version':1}
    # Approval must cover actual figure bytes, including standalone Markdown
    # images without a generated manifest. Bind the authorized local image
    # inventory rather than introducing a second Markdown/Pandoc parser here.
    directories, visited, entries, image_bytes = [root], set(), 0, 0
    while directories:
        directory = directories.pop()
        if directory in visited:
            continue
        visited.add(directory)
        for candidate in sorted(directory.iterdir()):
            if output_root is not None and candidate.resolve().is_relative_to(output_root.resolve()):
                continue  # Derived exports are not authoring inputs.
            entries += 1
            if entries > 4096:
                raise ValueError('Publication image inventory exceeds 4096 entries; use a focused manuscript directory')
            try:
                path = resolve_mounted_path({'workspace': root}, str(candidate))
            except ValueError:
                # Private paths are not authoring inputs. An escaping symlink
                # cannot be silently omitted from an approval inventory.
                if not candidate.resolve().is_relative_to(root):
                    raise ValueError('Publication asset escapes the manuscript directory')
                continue
            if path.is_dir():
                directories.append(path)
            elif path.is_file() and path.suffix.lower() in {'.png', '.jpg', '.jpeg', '.svg', '.pdf'}:
                key = path.relative_to(root).as_posix()
                if key in inputs:
                    continue
                image_bytes += path.stat().st_size
                if image_bytes > 256_000_000:
                    raise ValueError('Publication image inventory exceeds 256 MB; use a focused manuscript directory')
                with path.open('rb') as file:
                    inputs[key] = hashlib.file_digest(file, 'sha256').hexdigest()
    return {**fields, 'inputs': inputs, 'image_binding_version': 1}


def _publication_inputs(source: Path, request: ExportRequest, saved: dict, manifest: dict,
                        current: dict, *, output_root: Path) -> dict:
    """Validate consumed dependencies; older receipts retain their full inventory.

    Approval inventory authorizes potential assets. Only the renderer knows
    which of them the parsed manuscript actually consumes. Its bound manifest
    must cover base inputs and remain a subset of that original approval.
    """
    expected = manifest.get('consumed_inputs', saved['inputs'])
    if 'consumed_inputs' in manifest:
        base = export_input_binding(source, request, output_root=output_root, include_images=False, saved=saved)['inputs']
        if (not isinstance(expected, dict) or not base.keys() <= expected.keys()
                or any(key not in saved['inputs'] or saved['inputs'][key] != value
                       for key, value in expected.items())):
            raise ValueError('Publication consumed inputs do not match the approved inventory')
    if any(key not in current['inputs'] or current['inputs'][key] != value for key, value in expected.items()):
        raise ValueError('Publication authoring inputs changed')
    if 'consumed_inputs' not in manifest and current['inputs'] != expected:
        raise ValueError('Publication authoring inputs changed')
    return expected


def _publication_artifacts(workspace: Any, project: str, manifest: dict,
                           inventory: Iterable[str]) -> list[str]:
    """Consume producer-declared project files; retain old whole-directory contracts."""
    inventory = list(inventory)
    if 'public_artifacts' not in manifest:
        return inventory
    files = manifest['public_artifacts']
    if (not isinstance(files, list) or any(not isinstance(path, str) or not path
            or '\\' in path or Path(path).is_absolute() or '..' in Path(path).parts
            or Path(path).as_posix() != path for path in files)
            or len(set(files)) != len(files)):
        raise ValueError('Invalid publication project artifact set')
    artifacts = [f'{project}/{path}' for path in files]
    if any(path not in inventory for path in artifacts):
        raise ValueError('Publication project artifact is missing from its retained inventory')
    root = workspace.resolve(project)
    # Existing terminal bindings can also own the original claimed manuscript.
    # It is outside the generated project, and remains part of that delivery.
    artifacts.extend(path for path in inventory if not workspace.resolve(path).is_relative_to(root))
    return artifacts


class PublicationToolGateway:
    def within_task_scope(self, name: str, binding: dict[str, Any]) -> bool:
        return name == 'export_report' and self.workspace.sandbox_execution

    @property
    def context_tools(self) -> set[str]:
        return {'export_report'} if self.owned_execution else set()

    def can_reconcile(self, name: str, identity: str) -> bool:
        return name == 'export_report' and (
            self.workspace.workspace / 'publications' / identity / 'export.json').is_file() and self.has_started(identity)

    def has_started(self, identity: str) -> bool:
        return (self.root / 'tools' / 'publications' / identity / 'request.json').is_file()

    def __init__(self, root: Path, workspace: Any, ledger: Any, *,
                 report_source: Callable[[str], dict | None] | None = None,
                 candidate_source: Callable[[str, str], dict] | None = None,
                 owned_execution: bool = False, asset_protocol: str | None = None,
                 legacy_report_status: bool = True, work_lifecycle: str | None = None) -> None:
        if asset_protocol not in {None, PUBLICATION_ASSET_PROTOCOL, PUBLICATION_CONSUMER_PROTOCOL}:
            raise ValueError('Unsupported publication asset protocol')
        self.root, self.workspace, self.ledger = root, workspace, ledger
        self.report_source = report_source
        self.candidate_source, self.owned_execution = candidate_source, owned_execution
        self.asset_protocol = asset_protocol
        # Internal load-time contract selection; never an ExportRequest option.
        self.legacy_report_status = legacy_report_status
        if work_lifecycle not in {None, 'integrated.v3'}:
            raise ValueError('Unsupported publication work lifecycle')
        self.work_lifecycle = work_lifecycle

    def input_binding(self, source: Path, request: ExportRequest, *, saved: dict | None = None,
                      include_images: bool = True, image_paths: list[str] | None = None) -> dict:
        version = (saved.get('image_binding_version', 1) if saved is not None else
            2 if self.asset_protocol in {PUBLICATION_ASSET_PROTOCOL, PUBLICATION_CONSUMER_PROTOCOL} else 1)
        consumer = (saved.get('consumer_contract') if saved is not None else
                    _PUBLICATION_BYTES_CONTRACT if self.asset_protocol == PUBLICATION_CONSUMER_PROTOCOL
                    and not request.candidate_result else None)
        if consumer not in {None, _PUBLICATION_BYTES_CONTRACT}:
            raise ValueError('Unsupported saved publication consumer contract')
        binding = export_input_binding(source, request, output_root=self.workspace.workspace / 'publications',
            include_images=include_images, image_paths=image_paths,
            image_binding_version=version, workspace=self.workspace, saved=saved)
        if consumer is not None:
            binding['consumer_contract'] = consumer
        return binding

    def _source_identity(self, request: ExportRequest) -> dict | None:
        if request.candidate_result:
            if self.candidate_source is None:
                raise ValueError('Candidate preparation requires a registered writing-work owner')
            source = self.candidate_source(request.markdown, request.candidate_result)
            if source.get('kind') != 'publication_candidate' or source.get('adopted') is not False:
                raise ValueError('Candidate source must prove explicitly unadopted writing work')
        else:
            source = self.report_source(request.markdown) if self.report_source else None
        if source is not None and request.caption_source is not None:
            caption_owner = source.get('figure_caption_owner', 'markdown' if request.candidate_result else None)
            selected_owner = 'markdown' if request.caption_source == 'adjacent' else request.caption_source
            if caption_owner is not None and selected_owner != caption_owner:
                raise ValueError('Choose the caption source bound by the writing owner')
        if source is not None and 'publication_options' in source:
            excluded = {'markdown', 'delivery', 'candidate_result'}
            expected = ExportRequest(markdown='', **source['publication_options']).model_dump(exclude=excluded)
            if request.model_dump(exclude=excluded) != expected:
                raise ValueError('Publication options differ from the admitted document work')
        return source

    def approval_binding(self, arguments: dict, *, identity: str,
                         image_paths: list[str] | None = None, saved: dict | None = None) -> dict:
        request = ExportRequest.model_validate(arguments)
        source = self.workspace.resolve(request.markdown, write=True)
        binding = self.input_binding(source, request, saved=saved, image_paths=image_paths)
        if request.candidate_result:
            binding['report_identity'] = self._source_identity(request)
        return binding

    def execute_tool(self, name: str, context: Any, arguments: dict, *, approval: dict | None = None) -> ToolResult:
        if name not in self.context_tools or approval is None:
            return ToolResult(tool_name=name, status='blocked', error='Publication needs bound execution approval')
        if not self.has_started(context.attempt.attempt_id) and approval.get('binding') != self.approval_binding(
                arguments, identity=context.attempt.attempt_id):
            return ToolResult(tool_name=name, status='blocked', error='Publication inputs changed after approval')
        return self.call(name, arguments, identity=context.attempt.attempt_id)

    def inspection_source(self, result_ref: str, *, session_id: str) -> dict:
        """Read a proved prepared view; rendering success grants no adoption."""
        from simple_ar.tools.professional_outcomes import accepted_native_result, native_result_path
        path = native_result_path(self.root, self.workspace, result_ref)
        relative = path.relative_to((self.root/'attempts').resolve())
        observed = json.loads(path.read_bytes())
        _, receipt_sha = accepted_native_result(self.root, session_id, observed, relative.parts[0])
        data = observed.get('data', {})
        if (observed.get('tool_name') != 'export_report' or observed.get('status') != 'ok'
                or observed.get('error') or not data.get('candidate_preparation')):
            raise ValueError('Publication receipt is not complete candidate preparation')
        owner = ArtifactStore(self.root/'tools/publications'/relative.parts[0])
        saved, result = owner.read_json('request.json'), owner.read_json('result.json')
        request = {key: value for key, value in saved.items()
            if key not in {'inputs', 'image_binding_version', 'output_binding_version', 'report_identity',
                           'article_rendering', 'technical_rendering', 'consumer_contract'}}
        manifest = ArtifactStore(self.workspace.resolve(data['project'])).read_json('export.json')
        binding = self.approval_binding(request, identity=relative.parts[0],
            saved=saved,
            image_paths=list(manifest['consumed_inputs']) if 'consumed_inputs' in manifest else None)
        inputs = _publication_inputs(self.workspace.resolve(saved['markdown']),
            ExportRequest.model_validate(request), saved, manifest, binding,
            output_root=self.workspace.workspace / 'publications')
        if not _general_conversion(saved):
            self.workspace.check_artifact_producers(os.path.abspath(self.workspace.resolve(saved['markdown']).parent/key)
                for key, digest in inputs.items() if digest is not None)
        if ({**binding, 'inputs': inputs} != {key: value for key, value in saved.items()
                if key != 'output_binding_version'} | {'inputs': inputs}):
            raise ValueError('Prepared publication source or inputs changed')
        hashes = result['artifact_sha256']
        if (data.get('artifact_sha256') != hashes or self.workspace.artifact_hashes(hashes) != hashes
                or data.get('report_identity') != saved.get('report_identity')
                or result.get('report_identity') != saved.get('report_identity')
                or data['project'] != f'workspace/publications/{relative.parts[0]}'):
            raise ValueError('Prepared publication outputs or source identity changed')
        project = self.workspace.resolve(data['project'])
        manifest = ArtifactStore(project).read_json('export.json')
        if manifest != data.get('manifest') or manifest.get('status') not in {'exported', 'compiled'}:
            raise ValueError('Prepared publication manifest is incomplete or changed')
        ref = manifest.get('inspection_view', {})
        if ref.get('path') != 'publication_view.json' or ref.get('schema') != 'publication_view.v1':
            raise ValueError('Publication has no supported actual inspection view')
        view_path = project/'publication_view.json'
        view = json.loads(view_path.read_bytes())
        if (hashlib.sha256(view_path.read_bytes()).hexdigest() != ref['sha256']
                or view.get('schema_version') != ref['schema']
                or view.get('input_body_sha256') != binding['inputs'][Path(saved['markdown']).name]
                or view.get('source_markdown_sha256') != hashlib.sha256((project/'source.md').read_bytes()).hexdigest()
                or view.get('caption_owner') != saved['report_identity'].get('figure_caption_owner', 'markdown')):
            raise ValueError('Prepared inspection view differs from its candidate or actual export')
        return {'contract': 'prepared_publication.v1', 'prepared_result': self.workspace.locator(str(path)),
            'prepared_result_sha256': receipt_sha, 'source': saved['report_identity'],
            'view_path': self.workspace.locator(str(view_path)), 'view_sha256': ref['sha256'],
            'view': view, 'adopted': False,
            'pages': data.get('preview_images', []), 'visual_reviewed': False}

    def _bound_publication(self, saved: dict, result: dict, data: dict) -> tuple[dict, list[str]]:
        """Validate one export's actual source, assets, policy and output bytes."""
        project = self.workspace.resolve(data['project'])
        hashes = result.get('artifact_sha256')
        if (not hashes or data.get('artifact_sha256') != hashes
                or self.workspace.artifact_hashes(hashes) != hashes
                or ArtifactStore(project).read_json('export.json') != data['manifest']
                or saved.get('report_identity') != result.get('report_identity')
                or saved.get('report_identity') != data.get('report_identity')):
            raise ValueError('Publication project or owner evidence changed')
        request = ExportRequest.model_validate({key: value for key, value in saved.items()
            if key not in {'inputs', 'image_binding_version', 'output_binding_version',
                           'report_identity', 'article_rendering', 'technical_rendering', 'consumer_contract'}})
        source = self.workspace.resolve(saved['markdown'])
        manifest = data['manifest']
        current = self.input_binding(source, request, saved=saved,
            image_paths=list(manifest['consumed_inputs']) if 'consumed_inputs' in manifest else None)
        inputs = _publication_inputs(source, request, saved, manifest, current,
            output_root=self.workspace.workspace / 'publications')
        if (saved.get('consumer_contract') != result.get('consumer_contract')
                or saved.get('consumer_contract') != data.get('consumer_contract')):
            raise ValueError('Publication consumer contract differs from its bound result')
        if _general_conversion(saved):
            is_html = request.format == 'html'
            if (saved.get('output_binding_version') != 1 or not isinstance(manifest.get('consumed_inputs'), dict)
                    or manifest.get('status') not in {'exported', 'compiled'}
                    or (is_html and manifest.get('format') != 'html')
                    or (not is_html and request.compile_pdf and manifest.get('compiled') is not True)
                    or (not is_html and request.checks is not None and (manifest.get('compiled') is not True
                        or manifest.get('checks', {}).get('status') != 'passed'))
                    or (not is_html and request.render_preview and (manifest.get('compiled') is not True
                        or manifest.get('pdf_preview', {}).get('rendered') is not True))):
                raise ValueError('General publication has no successful bound rendering/check outcome')
        else:
            self.workspace.check_artifact_producers(os.path.abspath(source.parent / key)
                for key, digest in inputs.items() if digest is not None)
        return inputs, _publication_artifacts(self.workspace, data['project'], manifest, hashes)

    def delivery_issues(self, observations: list[dict]) -> list[str]:
        return self.delivery_issues_for(observations, None, [])

    def delivery_issues_for(self, observations: list[dict], delivery: dict | None,
                            adoptions: list[dict], *, require_current_origin: bool = True) -> list[str]:
        """Validate delivered general exports independently of a report claim.

        Conversion proves consumed bytes, never adoption of their computation.
        Requested formats and authored report identities have their own checks.
        """
        if delivery is None:
            return []
        try:
            for _ in self._delivered_conversions(observations, delivery['artifacts']):
                pass
        except (ValueError, OSError, KeyError, RuntimeError) as exc:
            return [str(exc)]
        return []

    def _delivered_conversions(self, observations: list[dict], artifacts: list[str]):
        """Yield byte-verified consumed inputs of delivered general exports."""
        delivered = {self.workspace.resolve(path) for path in artifacts}
        for observed in observations:
            data = observed.get('data') or {}
            if (observed.get('tool_name') != 'export_report' or observed.get('status') != 'ok'
                    or observed.get('error') or not observed.get('contract_current', True)
                    or data.get('consumer_contract') != _PUBLICATION_BYTES_CONTRACT
                    or data.get('candidate_preparation')):
                continue
            project = data.get('project', '')
            if not isinstance(project, str) or not re.fullmatch(
                    r'workspace/publications/[A-Za-z0-9][A-Za-z0-9_-]{0,100}', project):
                continue
            root = self.workspace.resolve(project)
            if not any(path.is_relative_to(root) for path in delivered):
                continue
            owner = ArtifactStore(self.root / 'tools/publications' / root.name)
            saved, result = owner.read_json('request.json'), owner.read_json('result.json')
            if not _general_conversion(saved):
                continue
            consumed, public = self._bound_publication(saved, result, data)
            # A delivered input alone (including one inside the project) cannot
            # select an export. Require an actual public conversion output.
            if not any(self.workspace.resolve(path) in delivered
                       and self.workspace.resolve(path).is_relative_to(root) for path in public):
                continue
            source = self.workspace.resolve(saved['markdown'])
            yield source, consumed

    def conversion_inputs(self, observations: list[dict], artifacts: list[str]) -> dict[Path, str]:
        """Historical producer-gate exception; task.v4 no longer consumes it.

        Keep saved task.v1/v2/v3 delivery semantics. Explicit execution/unit
        selectors must still check their original inputs without this exception.
        """
        inputs = {}
        for source, consumed in self._delivered_conversions(observations, artifacts):
            for name, digest in consumed.items():
                if digest is None:
                    continue
                path = self.workspace.resolve(os.path.abspath(source.parent / name))
                if path in inputs and inputs[path] != digest:
                    raise ValueError('Delivered publications bind conflicting input versions')
                inputs[path] = digest
        return inputs

    def check_requested_delivery(self, observations: list[dict], artifacts: list[str], *,
                                 formats: list[str], manuscript: str | None,
                                 proposed: dict | None = None) -> set[Path]:
        """Validate operation publication roles without requiring a Writer identity.

        A Markdown-only report needs no export. If publication files are in the
        delivery, their provenance still matters even without TeX/PDF formats.
        Multi-format deliveries (e.g. compiled PDF + standalone HTML of the same
        manuscript version) are validated per format against current disk bytes.
        The legacy canonical-report caller retains check_report_delivery and its
        stronger authoring identity. A proposed export is only a preflight;
        actual outputs are checked again after production.
        """
        delivered = {self.workspace.resolve(path) for path in artifacts}
        source_path = self.workspace.resolve(manuscript) if manuscript is not None else None
        external_allowed = (
            self.work_lifecycle == 'integrated.v3' and proposed is None
            and 'pdf' in formats and source_path is not None
            and ('tex' not in formats or (source_path.suffix.lower() == '.tex' and source_path in delivered))
            and any(path.suffix.lower() == '.pdf' for path in delivered)
        )
        if not set(formats) - {'markdown'} and not external_allowed:
            published = any(row.get('tool_name') == 'export_report' and row.get('status') == 'ok'
                and row.get('data', {}).get('project')
                and any(path.is_relative_to(self.workspace.resolve(row['data']['project']))
                        for path in delivered) for row in observations)
            if not published:
                return set()
        try:
            return self.check_report_delivery(observations, None, artifacts,
                formats=formats, manuscript=manuscript, proposed=proposed)
        except ValueError as builtin_error:
            if not external_allowed:
                raise
            try:
                verified = self._external_pdf_delivery(artifacts, manuscript)
                if 'html' in formats:
                    verified = verified | self.check_report_delivery(
                        observations, None, artifacts, formats=['html'], manuscript=manuscript, proposed=None
                    )
                if 'tex' in formats and source_path is not None and source_path.suffix.lower() == '.tex':
                    verified = verified | {source_path}
                return verified
            except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
                raise ValueError(f'{builtin_error} External publication: {exc}') from exc

    def _external_pdf_delivery(self, artifacts: list[str], manuscript: str) -> set[Path]:
        """Consume the process owner's accepted version graph, without adopting content.

        Explicit process inputs are conservative all-inputs-to-all-outputs edges.
        Neither filenames nor today's hashes manufacture missing historical edges.
        The independent delivery reviewer still owns scientific/visual correctness.
        """
        source = self.workspace.resolve(manuscript)
        request = ExportRequest(markdown=manuscript)
        binding = export_input_binding(source, request, image_binding_version=2,
            workspace=self.workspace, output_root=self.workspace.workspace / 'publications')
        required = {self.workspace.resolve(os.path.abspath(source.parent / name)): digest
                    for name, digest in binding['inputs'].items() if digest is not None}
        pdfs = [path for path in artifacts if self.workspace.resolve(path).suffix.lower() == '.pdf']
        versions = self.workspace.artifact_hashes(pdfs)
        sources = self.workspace.artifact_sources(versions)
        failures, verified = [], set()
        for name, provenance in sources.items():
            try:
                # A filename alone cannot establish even the PDF container role.
                # This bounded signature check proves neither completeness nor
                # readable pages, scientific correctness or visual quality.
                with self.workspace.resolve(name).open('rb') as handle:
                    if b'%PDF-' not in handle.read(1024):
                        raise ValueError('External publication has no PDF header in its first 1024 bytes')
                graph = provenance.get('lineage') or {}
                nodes = {node['id']: node for node in graph.get('nodes', [])}
                root = nodes.get(graph.get('root'))
                if root is None or root['state'] != 'recorded':
                    raise ValueError('PDF has no accepted, version-bound producer')
                pending, visited, process = [root['id']], set(), False
                while pending:
                    number = pending.pop()
                    if number in visited:
                        continue
                    visited.add(number)
                    node = nodes[number]
                    if node['state'] not in {'recorded', 'ordinary'}:
                        raise ValueError('PDF has failed, unknown or ambiguous consumed ancestry')
                    if node.get('producer') is not None:
                        if not node.get('owner', {}).get('trusted'):
                            raise ValueError('PDF process receipt is not accepted')
                        process = True
                    pending.extend(edge['node'] for edge in node['edges'] if edge['kind'] != 'previous')
                if not process:
                    raise ValueError('PDF has no actual process producer')
                # The supplied manuscript and assets are publication inputs.
                # Their ancestry was checked above, at its recorded versions.
                # Only the build up to those inputs must still be current.
                dependencies = self.workspace.artifact_dependencies(
                    {name: provenance}, stop_at=frozenset(required))
                consumed = {self.workspace.resolve(path): digest for path, digest in dependencies.items()}
                if any(consumed.get(path) != digest for path, digest in required.items()):
                    raise ValueError('PDF does not explicitly consume this manuscript, figures and bibliography')
                if self.workspace.artifact_hashes(dependencies) != dependencies:
                    raise ValueError('External publication consumed inputs changed')
                if self.workspace.artifact_hashes([name]) != {name: versions[name]}:
                    raise ValueError('External publication PDF changed during validation')
                verified.add(self.workspace.resolve(name))
            except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
                failures.append(str(exc))
        if verified:
            return verified
        raise ValueError('; '.join(dict.fromkeys(failures)) or 'No delivered process-bound PDF')

    def check_report_delivery(self, observations: list[dict], identity: dict | None, artifacts: list[str], *,
                              formats: list[str], manuscript: str | None, proposed: dict | None = None) -> set[Path]:
        """Prove requested publication roles belong to this authoring version."""
        source = manuscript or (identity or {}).get('manuscript')
        if not source:
            raise ValueError('Canonical conversion delivery must identify its actual input manuscript')
        if identity is not None and set(formats) <= {'markdown'}:
            return set()
        if proposed is not None:
            if proposed.get('candidate_result'):
                raise ValueError('Candidate preparation cannot satisfy final publication delivery')
            if self.workspace.resolve(proposed['markdown']) != self.workspace.resolve(source):
                raise ValueError('Proposed publication uses a different authoring version')
            if 'pdf' in formats and (not proposed.get('compile_pdf', True) or proposed.get('format') == 'html'):
                raise ValueError('The declared PDF obligation requires compilation')
            return set()  # Recheck actual owner results before terminal commit.
        delivered = {self.workspace.resolve(path) for path in artifacts}
        requested = set(formats) - {'markdown'}
        delivered_html_digests: dict[str, Path] = {}
        if 'html' in requested:
            for path in delivered:
                if path.suffix.lower() in {'.html', '.htm'} and path.is_file():
                    try:
                        with path.open('rb') as handle:
                            delivered_html_digests[hashlib.file_digest(handle, 'sha256').hexdigest()] = path
                    except OSError:
                        pass
        satisfied: set[str] = set()
        verified_paths: set[Path] = set()
        failures = []
        for row in observations:
            data = row.get('data') or {}
            if data.get('candidate_preparation') or data.get('report_identity', {}).get('kind') == 'publication_candidate':
                continue
            if row.get('tool_name') != 'export_report' or row.get('status') != 'ok' or not data.get('project'):
                continue
            try:
                project = self.workspace.resolve(data['project'])
            except (ValueError,OSError,TypeError):
                continue  # An inaccessible historical project cannot select a delivery role.
            row_is_html = data.get('manifest', {}).get('format') == 'html'
            # Select delivered publication roles before validating historical
            # inputs. A shared manuscript path can have many immutable exports.
            matched_html_copy: Path | None = None
            if row_is_html and 'html' in requested:
                idx_path = project / 'index.html'
                if idx_path in delivered:
                    matched_html_copy = idx_path
                elif idx_path.is_file() and delivered_html_digests:
                    idx_rel = f"{data['project']}/index.html"
                    idx_digest = (data.get('artifact_sha256') or {}).get(idx_rel)
                    if idx_digest and idx_digest in delivered_html_digests:
                        matched_html_copy = delivered_html_digests[idx_digest]
                if matched_html_copy is None:
                    continue
            elif not any(path.is_relative_to(project) for path in delivered):
                continue
            if not requested:
                required = {project / 'index.html'} if row_is_html else {project / 'source.md'}
                if not required.issubset(delivered):
                    continue
            elif row_is_html:
                if 'html' not in requested:
                    continue
            else:
                if not (requested & {'pdf', 'tex'}):
                    continue
                if 'pdf' in requested and (project / 'main.pdf') not in delivered:
                    continue
            try:
                owner = ArtifactStore(self.root / 'tools/publications' / project.name)
                saved, result = owner.read_json('request.json'), owner.read_json('result.json')
                if (self.workspace.resolve(saved['markdown']) != self.workspace.resolve(source)
                        or saved.get('report_identity') != identity or data.get('report_identity') != identity
                        or result.get('report_identity') != identity):
                    continue
                _, public = self._bound_publication(saved, result, data)
                pub_set = {self.workspace.resolve(path) for path in public}
                if not requested:
                    return pub_set
                if row_is_html:
                    idx_path = project / 'index.html'
                    if idx_path.is_file() and matched_html_copy is not None and matched_html_copy.is_file():
                        satisfied.add('html')
                        verified_paths.update(pub_set)
                        verified_paths.add(matched_html_copy)
                else:
                    row_required = {project / 'main.pdf'} if 'pdf' in requested else set()
                    if 'pdf' in requested and data['manifest'].get('compiled') is not True:
                        continue
                    if 'tex' in requested:
                        row_required.update(pub_set)
                    if row_required.issubset(delivered) and all(path.is_file() for path in row_required):
                        if 'pdf' in requested:
                            satisfied.add('pdf')
                        if 'tex' in requested:
                            satisfied.add('tex')
                        verified_paths.update(pub_set)
                    else:
                        missing = sorted(str(path.relative_to(self.workspace.workspace)) for path in row_required - delivered)
                        if missing:
                            failures.append('Requested report formats need the complete publication files: '
                                + ', '.join(missing) + '. Deliver the exporter artifact set for an editable TeX project.')
                if requested <= satisfied:
                    return verified_paths
            except (ValueError,OSError,KeyError,TypeError,RuntimeError) as exc:
                # Rejected candidates remain history, not a veto over another
                # genuinely current publication delivered for the same source.
                failures.append(str(exc))
        if requested and requested <= satisfied:
            return verified_paths
        if failures:
            raise ValueError('; '.join(dict.fromkeys(failures)))
        if self.work_lifecycle == 'integrated.v3' and identity is None:
            raise ValueError('Requested report formats need a byte-bound publication of the same manuscript, '
                'figures and bibliography. Use export_report, or deliver an already executed PDF whose '
                'accepted process receipts explicitly bind those input versions and the PDF output. '
                'An editable TeX project still requires the complete exporter artifact set. '
                'Publication provenance does not replace independent content and visual review.')
        raise ValueError('Requested report formats need a byte-bound publication of the same manuscript, figures and bibliography. '
            'Use export_report with the current Markdown and required assets; its delivery field can include the other '
            'requested artifacts and finish after actual compilation and independent review. '
            'Re-running a generic process cannot create this publication receipt.')

    def call(self, name: str, arguments: dict[str, Any], *, identity: str) -> ToolResult:
        try:
            if name != "export_report" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}", identity):
                raise ValueError("Invalid publication invocation")
            request = ExportRequest.model_validate(arguments)
            if request.candidate_result and not self.owned_execution:
                raise ValueError('This task retains its historical publication execution contract')
            source = self.workspace.resolve(request.markdown, write=True)
            allowed_suffixes = {".md", ".tex"}
            if not source.is_file() or source.suffix.lower() not in allowed_suffixes or source.stat().st_size > 256000:
                raise ValueError("Use an existing workspace Markdown (`.md`) or LaTeX (`.tex`) file no larger than 256 KiB")
            if source.suffix.lower() == ".tex" and request.format != "html" and (request.layout is not None or request.template is not None):
                raise ValueError("Authored .tex manuscripts own their own document class and preamble; omit layout and template")
            if request.delivery is not None:
                self.workspace.resolve_delivery(request.delivery)  # Reject invalid extra artifacts before rendering.
            prefix = f"workspace/publications/{identity}"
            output = self.workspace.resolve(prefix, write=True)
            owner = ArtifactStore(self.root / "tools" / "publications" / identity)
            saved = owner.read_json('request.json') if owner.exists('request.json') else None
            retained_manifest = ArtifactStore(output).read_json('export.json') if saved is not None and (output/'export.json').is_file() else {}
            binding = self.input_binding(source, request, saved=saved,
                include_images=saved is None or 'image_binding_version' in saved,
                image_paths=list(retained_manifest['consumed_inputs']) if 'consumed_inputs' in retained_manifest else None)
            consumed = (retained_manifest.get('consumed_inputs') if saved is not None else
                export_input_binding(source, request, output_root=self.workspace.workspace / 'publications',
                    include_images=False)['inputs'])
            if saved is not None and consumed is not None:
                consumed = _publication_inputs(source, request, saved, retained_manifest, binding,
                    output_root=self.workspace.workspace / 'publications')
            producer_cache = {}
            report_identity = self._source_identity(request)
            if report_identity is not None:
                binding['report_identity'] = report_identity
            if (request.caption_source == 'manifest'
                    and not (source.parent / 'figures/figures_manifest.json').is_file()
                    and not (request.candidate_result and (report_identity or {}).get('provided_figure_captions'))):
                raise ValueError('The selected caption manifest is not present in the manuscript directory')
            general_conversion = _general_conversion(binding)
            if not general_conversion:
                self.workspace.check_artifact_producers((os.path.abspath(source.parent / key)
                    for key, digest in (consumed if consumed is not None else binding['inputs']).items()
                    if digest is not None), cache=producer_cache)
            if saved is not None:
                output_binding_version = saved.get('output_binding_version')
                if output_binding_version not in {None, 1}:
                    raise ValueError('Unsupported publication output binding version; preserve the receipt')
                # Historical exports only pinned the Markdown body. Restore
                # their recorded version; do not invent missing past bindings.
                if 'image_binding_version' in saved:
                    current = {**binding, 'inputs': saved['inputs']} if consumed is not None else binding
                elif 'inputs' in saved:
                    # Old terminal exports retain their recorded coverage;
                    # never upgrade their historical approval after the fact.
                    current = {**request.model_dump(exclude_none=True), 'inputs': {
                        key: binding['inputs'].get(key) for key in saved['inputs']}}
                else:
                    current = {**request.model_dump(exclude_none=True), 'sha256': binding['inputs'][source.name]}
                recorded_inputs = {key: value for key, value in saved.items() if key != 'output_binding_version'}
                if recorded_inputs != current:
                    raise ValueError("Export inputs changed; retain the previous version")
                if not (output / "export.json").is_file():
                    raise ValueError("Interrupted export has no terminal manifest; inspect process receipts, do not replay")
                manifest = ArtifactStore(output).read_json("export.json")
            else:
                # Mark new requests before rendering so an interrupted commit
                # cannot be mistaken for a historical, unbound export.
                owner.write_json("request.json", {**binding, 'output_binding_version': 1})
                render_source = source
                staged_hashes = {}
                if request.candidate_result:
                    # Freeze presentation dependencies in this approved operation;
                    # never repair or enrich an older candidate in place.
                    staged = owner.root / 'source'
                    staged.mkdir()
                    for key, digest in binding['inputs'].items():
                        if digest is None:
                            continue
                        if binding.get('image_binding_version') == 2 and (Path(key).is_absolute() or '..' in Path(key).parts):
                            continue  # Images retain their explicit original workspace authority.
                        raw = (source.parent / key).read_bytes()
                        if hashlib.sha256(raw).hexdigest() != digest:
                            raise ValueError('Candidate input changed while preparing publication')
                        target = staged / key
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(raw)
                        staged_hashes[key] = digest
                    captions = report_identity.get('provided_figure_captions', {})
                    if captions:
                        manifest_path = staged / 'figures/figures_manifest.json'
                        manifest_path.parent.mkdir(parents=True, exist_ok=True)
                        existing = json.loads(manifest_path.read_bytes()) if manifest_path.exists() else {'figures': []}
                        by_path = {row['path']: row for row in existing['figures']}
                        for path, caption in captions.items():
                            by_path[path] = {**by_path.get(path, {}), 'path': path, 'caption': caption}
                        existing['figures'] = list(by_path.values())
                        manifest_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                        staged_hashes['figures/figures_manifest.json'] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
                    render_source = staged / source.name
                count = 0

                def preflight(amounts):
                    # Read the existing ledger's spendable capacity, including
                    # its active floors and unresolved prior usage. This is a
                    # forecast, not another reservation or an allowance grant.
                    if self.ledger is None:
                        return
                    for dimension, needed in amounts.items():
                        if not needed or self.ledger.limits.get(dimension) is None:
                            continue
                        available = self.ledger.remaining(dimension)
                        if available is None or available < needed:
                            reason = 'prior consumption is unknown' if available is None else f'{available} remaining'
                            raise ReportExportResourceError(
                                f'Publication requires capacity for {needed} {dimension} before the next compound rendering stage; {reason}. '
                                'Retain the editable project and process receipts; no aggregate charge or automatic retry.')

                def render(argv, *, cwd, text=None, timeout=60, env=None):
                    nonlocal count
                    count += 1
                    process_id = f"{identity}-render-{count}"
                    logs = self.root / "tools" / "processes" / process_id
                    command = list(argv)
                    if text is not None:
                        logs.mkdir(parents=True, exist_ok=True)
                        input_path = logs / "input.txt"
                        input_path.write_text(text, encoding="utf-8")
                        command.append(str(input_path))  # Pandoc accepts a file instead of stdin.
                    environment = self.workspace.process_environment()
                    environment.update({key: value for key, value in (env or {}).items()
                                        if key in {"openin_any", "openout_any", "shell_escape", "LC_ALL"}})
                    try:
                        result = run_process(ProcessSpec(argv=command, cwd=cwd, timeout_sec=timeout,
                            env=environment, output_dir=logs, invocation_id=process_id,
                            attempt_id=identity, tail_bytes=12000, log_bytes=2000000,
                            sandbox=self.workspace.process_sandbox(cwd,
                                extra_read=(*((render_source.parent,) if request.candidate_result else ()),
                                            *((input_path,) if text is not None else ())))), budget_ledger=self.ledger)
                    except BudgetError as exc:
                        raise ReportExportResourceError(
                            f"Rendering budget unavailable: {exc}. Retain the export and process receipts; "
                            f"inspect {logs / 'invocation.json'} if present before deciding whether to continue.") from exc
                    if result.returncode or result.stop_reason or any(
                            stream["log_bytes_discarded"] for stream in result.record["streams"].values()):
                        raise ReportExportError(
                            f"Renderer failed or output truncated; read {logs / 'stdout.log'} and "
                            f"{logs / 'stderr.log'} for diagnostics, and {logs / 'invocation.json'} "
                            "for the actual execution record. Retain the failed export; do not replay its identity.")
                    return (logs / "stdout.log").read_text(encoding="utf-8", errors="replace")

                def validate_asset(path):
                    if request.candidate_result and path.is_relative_to(render_source.parent):
                        if not path.resolve().is_relative_to(render_source.parent.resolve()):
                            raise ReportExportError('Prepared asset escapes its bound source directory')
                        digest = hashlib.sha256(path.read_bytes()).hexdigest()
                        if staged_hashes.get(path.relative_to(render_source.parent).as_posix()) != digest:
                            raise ReportExportError('Prepared candidate asset changed during rendering')
                        key = path.relative_to(render_source.parent).as_posix()
                        if consumed is not None and key in binding['inputs']:
                            consumed[key] = binding['inputs'][key]
                        return digest
                    authorized = self.workspace.resolve(str(path))
                    if not general_conversion:
                        self.workspace.check_artifact_producers([str(authorized)], cache=producer_cache)
                    key = _input_key(source.parent, authorized)
                    with authorized.open('rb') as file:
                        digest = hashlib.file_digest(file, 'sha256').hexdigest()
                    if binding['inputs'].get(key) != digest:
                        raise ReportExportError('Figure/template is outside the bound authoring inputs or changed during rendering')
                    if consumed is not None:
                        consumed[key] = digest
                    return digest

                def resolve_image(path):
                    # Candidate staging owns body/template bytes, while images
                    # retain the original manuscript's explicit path authority.
                    # Preserve lexical hops until the authority helper sees them.
                    if request.candidate_result and path.is_relative_to(render_source.parent):
                        path = source.parent / path.relative_to(render_source.parent)
                    return _authorized_image(self.workspace, path)

                try:
                    if request.format == 'html':
                        from simple_ar.report.verification_badge import collect_verification_badges

                        manifest = export_html_report(
                            render_source.parent,
                            output,
                            title=request.title or None,
                            body_name=source.name,
                            theme=request.theme or 'academic_paper',
                            badges=collect_verification_badges(self.root),
                            validate_asset=validate_asset,
                            **({'resolve_image': resolve_image}
                               if binding.get('image_binding_version') == 2 else {}),
                        )
                    elif source.suffix.lower() == '.tex':
                        manifest = export_tex_report(
                            render_source.parent,
                            output,
                            body_name=source.name,
                            compile_pdf=request.compile_pdf,
                            render_preview=request.render_preview,
                            runner=render,
                            preflight=preflight,
                            validate_asset=validate_asset,
                            **({'resolve_image': resolve_image}
                               if binding.get('image_binding_version') == 2 else {}),
                            **({'checks': request.checks.model_dump(exclude_none=True)}
                               if request.checks is not None else {}),
                        )
                    else:
                        caption_owner = ('markdown' if request.caption_source == 'adjacent' else
                            request.caption_source or (report_identity or {}).get('figure_caption_owner', 'markdown'))
                        manifest = export_acm_report(render_source.parent, output, title=request.title or None,
                            body_name=source.name, compile_pdf=request.compile_pdf, render_preview=request.render_preview, runner=render,
                            preflight=preflight,
                            validate_asset=validate_asset,
                            **({'resolve_image': resolve_image}
                               if binding.get('image_binding_version') == 2 else {}),
                            caption_owner=caption_owner,
                            **({'adjacent_captions': True} if request.caption_source == 'adjacent' else {}),
                            **({'layout': request.layout} if request.layout is not None else {}),
                            **({'article_rendering': binding.get('article_rendering',
                                {'schema_version': 'article-rendering.v1'})} if request.layout == 'article' else {}),
                            **({'technical_rendering': binding.get('technical_rendering', 'legacy')}
                               if request.layout in {None, 'acm'} and request.template is None else {}),
                            **({'citation_style': request.citation_style} if request.citation_style is not None else {}),
                            **({'checks': request.checks.model_dump(exclude_none=True)} if request.checks is not None else {}),
                            **({'template': request.template.model_dump()} if request.template is not None else {}))
                except ReportExportError:
                    if not (output / 'export.json').is_file():
                        raise
                    # A failed preview can still retain accurate compilation
                    # evidence. Return that terminal manifest without delivery.
                    manifest = ArtifactStore(output).read_json('export.json')
                if request.candidate_result and any(hashlib.sha256((render_source.parent/key).read_bytes()).hexdigest() != digest
                        for key, digest in staged_hashes.items()):
                    raise ReportExportError('Prepared candidate inputs changed during publication')
            if report_identity is not None and self._source_identity(request) != report_identity:
                raise ValueError('Canonical authoring identity changed during publication')
            if completed_view := (report_identity or {}).get('prepared_publication'):
                inspected = self.workspace.resolve(completed_view['view_path'])
                if hashlib.sha256(inspected.read_bytes()).hexdigest() != completed_view['view_sha256']:
                    raise ValueError('Independently inspected publication view changed')
                before, after = json.loads(inspected.read_bytes()), ArtifactStore(output).read_json('publication_view.json')
                if before != after:
                    changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
                    raise ValueError('Publication differs from the independently inspected candidate in '
                        + ', '.join(changed) + '; retain both without delivery')
            if not general_conversion:
                self.workspace.check_artifact_producers((os.path.abspath(source.parent / key)
                    for key, digest in (consumed if consumed is not None else binding['inputs']).items()
                    if digest is not None), cache=producer_cache, refresh=True)
            if saved is None or self.report_source is not None or request.candidate_result:
                current = self.input_binding(source, request, saved=binding,
                    image_paths=list(consumed) if consumed is not None else None)
                _publication_inputs(source, request, binding,
                    {'consumed_inputs': consumed} if consumed is not None else {}, current,
                    output_root=self.workspace.workspace / 'publications')
            if saved is None and consumed is not None and (output/'export.json').is_file():
                # Dependency facts belong to the byte-bound publication, not
                # another mutable task state or a second Markdown parser.
                manifest['consumed_inputs'] = consumed
                ArtifactStore(output).write_json('export.json', manifest)
            artifacts = [f"{prefix}/{file}" for file in ("main.tex", "body.tex", "references.bib", "source.md", "index.html", "export.json", "main.pdf")
                         if (output / file).is_file()]
            completed = manifest['status'] in {'exported', 'compiled'}
            if request.checks is not None:
                completed = completed and manifest.get('compiled') is True and manifest.get('checks', {}).get('status') == 'passed'
            if request.render_preview:
                completed = completed and manifest.get('compiled') is True and manifest.get('pdf_preview', {}).get('rendered') is True
            hashes = None
            if completed or request.checks is not None or (saved is not None and owner.exists('result.json')):
                if saved is not None and not owner.exists('result.json'):
                    if output_binding_version is not None:
                        raise ValueError('Interrupted publication has no successful output byte binding; inspect retained files and process receipts, do not replay')
                    return ToolResult(tool_name=name, status='blocked', artifacts=artifacts,
                        error='Historical publication has no output byte binding; its manifest records past rendering only. Inspect the retained project or request a new export identity; no automatic delivery or recompilation.',
                        data={'historical_manifest': manifest, 'project': prefix, 'artifacts': artifacts,
                            'output_integrity': 'historical_unbound',
                            'scope': 'Historical rendering receipt only; current project bytes and compilation are unverified.'})
                # Workspace owns bounded directory expansion and file digests.
                # Integrity still covers every project byte, including internal
                # views, logs and previews; it is not the public delivery set.
                artifacts = self.workspace.resolve_delivery(DeliveryRequest(
                    summary='Editable publication project', artifacts=[prefix]))['artifacts']
                # A terminal publication owns its actual editable source too.
                # Retained inventories, including older exports, stay exact.
                source_locator = self.workspace.locator(str(source))
                retained = owner.read_json('result.json').get('artifact_sha256') if saved is not None else None
                claim = request.delivery.report if request.delivery is not None else None
                if ((saved is None and claim is not None
                        and (not self.legacy_report_status or claim.status == 'canonical')
                        and claim.manuscript and self.workspace.resolve(claim.manuscript) == source)
                        or retained is not None and source_locator in retained):
                    artifacts.append(source_locator)
                hashes = self.workspace.artifact_hashes(artifacts)
                if saved is not None:
                    if not retained or retained != hashes:
                        raise ValueError('Publication project files changed or are missing; saved rendering applies only to the original byte-bound version, not this project. Preserve both versions; no replay')
                    if owner.read_json('result.json').get('consumer_contract') != binding.get('consumer_contract'):
                        raise ValueError('Publication consumer contract changed; preserve the original')
                else:
                    if request.checks is not None:
                        receipt = manifest.get('checks', {})
                        observed = {f'{prefix}/main.pdf': receipt.get('pdf_sha256')}
                        observed.update({f"{prefix}/{row['evidence']}": row['evidence_sha256']
                            for row in receipt.get('results', {}).values() if 'evidence_sha256' in row})
                        if any(digest is not None and hashes.get(path) != digest for path, digest in observed.items()):
                            raise ValueError('Publication PDF/check evidence changed after observation; retain files and process receipts, no delivery or replay')
                # Classify only after the original complete byte binding has
                # passed. Missing public files and unexpected internal files
                # must take the same integrity path on recovery.
                artifacts = _publication_artifacts(self.workspace, prefix, manifest, hashes)
                if saved is None:
                    owner.write_json('result.json', {'artifact_sha256': hashes,
                        **({'consumer_contract': binding['consumer_contract']} if 'consumer_contract' in binding else {}),
                        **({'report_identity': report_identity} if report_identity is not None else {})})
            elif 'public_artifacts' in manifest:
                # A failed, never-bound export has no successful hash receipt
                # to verify or invent; expose only its actually retained project.
                inventory = self.workspace.resolve_delivery(DeliveryRequest(
                    summary='Retained failed publication project', artifacts=[prefix]))['artifacts']
                artifacts = _publication_artifacts(self.workspace, prefix, manifest, inventory)
            preview_images = [f"{prefix}/{path}" for path in manifest.get('pdf_preview', {}).get('pages', [])]
            delivery = None
            if completed and request.delivery is not None:
                if request.compile_pdf and not (output / 'main.pdf').is_file():
                    raise ValueError('Compiled publication PDF is missing; no delivery')
                delivery = self.workspace.resolve_delivery(request.delivery.model_copy(update={
                    'artifacts': [*request.delivery.artifacts, *artifacts]}))
            return ToolResult(tool_name=name, status="ok" if completed else "error",
                error='' if completed else str((manifest.get('error') if request.checks is not None else None)
                    or manifest.get('compile_note') or manifest.get('error') or 'Publication did not complete; inspect the retained manifest'),
                data={"manifest": manifest, "project": prefix, "artifacts": artifacts,
                    **({'consumer_contract': binding['consumer_contract']} if 'consumer_contract' in binding else {}),
                    **({'failure_kind': manifest['failure_kind'],
                        'next_action': 'Rendering resource allowance exhausted. Retain the manuscript and failed publication; explicit resource authorization is required before new rendering.'}
                       if manifest.get('failure_kind') == 'resource_exhausted' else {}),
                    **({'report_identity': report_identity} if report_identity is not None else {}),
                    **({'candidate_preparation': {'source_result': request.candidate_result,
                        'adopted': False, 'delivery_authority': False}}
                       if request.candidate_result else {}),
                    **({'artifact_sha256': hashes, 'output_integrity': 'byte_bound'} if hashes is not None else {}),
                    **({'delivery': delivery} if delivery is not None else {}),
                    **({'preview_images': preview_images,
                        'preview_scope': 'All PDF pages rendered; visual quality not reviewed. Pass these locators to inspect_images in groups of at most four if review is needed.'}
                       if request.render_preview and completed else {}),
                    "scope": (manifest['checks']['scope'] if request.checks is not None and 'checks' in manifest
                              else "Rendering only; scientific and visual quality need independent inspection")}, artifacts=artifacts)
        except Exception as exc:
            retained = []
            if 'request' in locals():
                try:
                    source = self.workspace.resolve(request.markdown)
                    if source.is_file() and source.is_relative_to(self.workspace.workspace):
                        retained.append(request.markdown)
                except (ValueError, OSError):
                    pass
            return ToolResult(tool_name=name, status="error",
                artifacts=retained, summary='Export stopped; source manuscript retained.',
                data={'incomplete': True,
                    **({'failure_kind': 'resource_exhausted'} if isinstance(exc, ReportExportResourceError) else {}),
                    'next_action': ('Rendering resource allowance exhausted; retain existing artifacts and request explicit resource authorization before new rendering.'
                        if isinstance(exc, ReportExportResourceError) else
                        'Correct the reported source/asset or build issue, then export a new version. Do not repeat an unchanged failed export.')},
                error=f"Publication unavailable ({type(exc).__name__}: {exc}); inspect saved export/process records. Source and failed version retained; no blind replay.")
