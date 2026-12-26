# Changelog

[中文版](CHANGELOG_zh.md)

User-visible additions, improvements and fixes in reverse chronological order.
See [Usage](docs/USAGE.md) for current instructions and [Showcase](docs/showcase/README.md) for evidence and limits.

## Unreleased (v2.13 — M1, M2, M3 & M4)

### Added

- **One-Click Desktop Launchers & Packaged Distribution Readiness (`desktop.py`, `pyproject.toml`, `scripts/`)**:
  - Added `[project.gui-scripts]` entry `simple-ar-desktop-gui` (windowless `pythonw.exe`-backed executable on Windows with zero console flash) alongside bundled `desktop_assets` and `desktop_icon.ico` verified in clean-venv wheel builds.
  - Hardened `simple-ar-desktop` with safe default root resolution (`resolve_desktop_roots`: derives `<project-root>/runs` automatically, honors `SIMPLE_AR_PROJECT_ROOT`, and falls back to `~/SimpleAutoResearch` when invoked from protected OS/system directories), native Windows error dialogs when running windowless, and a headless `--check` self-test verifying asset serving and `/api/meta`.
  - Added cross-platform launcher scripts: `scripts/launch-desktop.ps1`, `scripts/install-desktop-shortcut.ps1` (creates/removes Windows Desktop & Start Menu `.lnk` shortcuts with the bundled icon), and `scripts/launch-desktop.sh` (macOS/Linux).
- **Centralized Schema & Protocol Registry (`core/schema_versions.py`)**: consolidated active persisted `schema_version` and internal runtime protocol identifiers with human-readable domain labels (`describe_protocol`), ensuring user-facing surfaces stay free of internal `*.vN` jargon while preserving full backward compatibility with historical sessions.
- **Long-Horizon Context Engineering Safeguards (`core/context_guards.py`, `core/working_context.py`, `app/tool_messages.py`)**:
  - **Short-Horizon Recent-Turn Floor (`recent_turn_floor=3`)**: protects the latest 3 non-empty turns (`T`, `T-1`, `T-2`) before optional preferred historical observations can fill the working ceiling, preventing large old artifacts from causing turn-to-turn amnesia.
  - **Deterministic Runtime State Card (`build_runtime_state_card`)**: projects the latest 12 accepted journaled tool calls (`turn | tool | target | status | sha`) deterministically into `base_context['recent_actions_card']` (~250–350 tokens, zero LLM summarization, never evicted by file reads).
  - **Observation Masking (`mask_stale_tool_block`, `observation_mask_after_turns=4`, `observation_mask_min_bytes=8192`, `observation_mask_pressure_ratio=0.70`)**: pressure-gated masking that keeps 100% verbatim history (and byte-stable KV prompt-cache prefixes) below 70% window utilization, then folds oversized `ok` tool outputs (`> 8 KiB`) from older retained turns into compact pointer stubs (`path`, `record`, `original_bytes`, `original_sha256`) while always keeping recent turns, errors/blocked outputs, review/delivery records, and assistant `reasoning_content` verbatim.
  - **Higher Context Headroom & Hysteresis Compaction (`steady_working_target=80%`, `hysteresis_high_ratio=0.85`, `hysteresis_low_ratio=0.55`)**: raises steady working-set utilization from 60% to 80% for both coordinator and reviewer contexts, holding prompt prefixes byte-stable until 85% window utilization to maximize KV prompt-cache reuse before compacting down toward 55%.
  - **Generic Repeated-Call Stuck Guard (`detect_stuck_loop`)**: domain-agnostic detector emitting a single-line advisory `stuck_loop_notice` when consecutive recent turns invoke the exact same `(tool, canonical_args)` on unchanged input file hashes (clears automatically after any intervening file edit).
- **Native `.tex` PDF Compilation in `export_report` (`report/export.py:export_tex_report`, `tools/publication.py`)**: compiles authored `.tex` manuscripts (`\documentclass[sigconf,nonacm]{acmart}`, `article`, etc.) directly via sandboxed `pdflatex`/`xelatex + bibtex` with zero Pandoc required, automatically binding `references.bib`, workspace-local `\input{...}` companions, and `\includegraphics` targets (`prefer_raster=False`) for full byte-bound PDF + TeX + HTML dual-format provenance.
- **Process Liveness Probing (`core/process.py:probe_process_liveness`, `ui.py`)**: checks local OS PID liveness (Windows `OpenProcess`/`GetExitCodeProcess` and POSIX `kill(pid, 0)`) and optional remote SSH PID/PGID liveness before `reconcile_interrupted_process` marks an orphaned `running` process as `stopped`, preventing accidental interruption of active long-running jobs unless `force=True`.

### Improved

- **Desktop UI Code Splitting & Lazy Views (`desktop-ui/vite.config.ts`, `desktop-ui/src/App.tsx`)**: split vendor bundles (`vendor-react`, `vendor-katex`, `vendor-markdown`, `vendor-icons`) via Rollup `manualChunks` and lazy-loaded `SettingsView` and `ArtifactDrawer`, cutting the main entry chunk to `~92 kB` (`~25 kB` gzip) with zero Vite chunk-size warnings.
- **Clean `acmart` HTML Export (`report/html_export.py`)**: stripped ACM accessibility/frontmatter macros (`\Description{...}`, `\shortauthors`, `\acmPrice`, `\acmSubmissionID`, `\thanks`, author notes) and converted `\begin{acks}...\end{acks}` into an `Acknowledgments` heading so dual-format ACM PDF + HTML deliveries render with zero leaked LaTeX commands.
- **Transparent High-DPI VLM Transport Downsampling & Non-Blocking Convergence (`reviewing/visual.py`, `tools/visual.py`)**: `inspect_images` now automatically downsamples oversized publication figures (`> 4.19M` pixels) in-transit via Lanczos before calling the VLM while keeping the workspace original figure untouched and SHA-256 bound (disclosing exact dimensions in `metadata.vlm_transport_resized`), and emits a deterministic non-blocking summary when `blocking_count == 0` to prevent endless cosmetic re-export loops.
- **Process-Budget Pacing Awareness (`core/budget.py`, `tools/publication.py`)**: `budget_pacing_notice` now monitors `process_invocations` alongside `llm_requests` and `total_tokens`, warning early when remaining process capacity approaches compound PDF export requirements (4–6 processes) so runs converge cleanly to `review_result` and `deliver_result` instead of hitting a surprise resource pause.
- **Bounded Independent Review Pacing (`tools/inspection_messages.py`, `tools/inspection.py`)**: caps independent review investigation rounds at `8` tool rounds for initial reviews and `4` for incremental re-reviews (enforced via `force_close` and stated upfront in the reviewer system prompt) and directs reviewers to consolidate programmatic checks into one script rather than sequential micro-scripts, preventing a single review from exhausting the shared task request budget.
- **Process-Wide arXiv Request Throttling & 429 Cross-Provider Fallback (`literature/arxiv_client.py`)**: enforces a process-wide 3.0s minimum interval across separate `ArxivSearchClient` instances and adds explicit cross-provider fallback guidance (`openalex` / `Crossref`) to `ArxivRateLimitError` messages.
- **Clearer Export & Literature Ingest Hints (`report/export.py`, `tools/publication.py`, `research/documents/ingest.py`)**: clarifies missing-Pandoc/TeX fallback paths, documents omitting `layout`/`template` when compiling standalone `.tex` files, and gives actionable guidance when `find_source_passages` receives a search result file instead of an ingested `document_bundle.v1` JSON.

### Fixed

- **Clean-Machine Wheel Packaging Dependencies (`pyproject.toml`, `uv.lock`)**: explicitly declared direct runtime dependencies (`httpx`, `paramiko`, `pillow`, `requests`) that previously relied on transitive installs (preventing `ModuleNotFoundError: httpx` when `openai>=3` switched to `httpx2`), verified via an isolated clean-venv wheel install and `simple-ar-desktop --check`.

## 2026-12-25 (v2.12)

### Added

- **Persistent Multiplexed SSH Pool (`SSHConnectionPool`)**: added `runtime/ssh_pool.py` with keepalive, credential-hash keyed connection reuse, bounded channel concurrency, idle eviction, and in-memory remote manifest caching (`~3.8×` faster repeated remote commands).
- **Unified Project-Local Secrets & Host/Model Management UI**: added `integrations/local_env.py` for atomic project-local `.env` secret storage with live hot-reload (zero Windows system-env or `%APPDATA%` writes), model profile deletion, `routes.image` (`image_generate`) routing and `max_images` controls, and an SSH/GPU Hosts management tab (`HostsSettingsTab`) with password updates and one-click GPU probing consolidated under the bottom-left Settings entry.
- **Native PDF Preview, Text Selection & OS File Context Menu**: enabled `text_select=True` in `pywebview` for full drag-selection/copy across conversations and previews; switched PDF preview in `ArtifactDrawer` to the built-in native browser/WebView2 PDF viewer (zero Poppler dependency, with optional Poppler page-raster fallback); added reusable right-click `FileContextMenu` and header actions for **Reveal in Folder**, **Open with Default App** (blocking direct execution of script/executable suffixes), and **Copy Relative / Absolute Path**.
- **Built-In LaTeX (`.tex`) → Academic HTML Export & Offline Math Preview**: extended `report/html_export.py` to export `.tex` + `references.bib` + `\input{...}` + `\includegraphics` directly using brace-balanced LaTeX parsing, nested `tabular` column specs, `\citet`/`\cite`, and `.aux`/counter-based `\label`/`\ref`/`\eqref`/`\autoref` cross-reference resolution; added `desktop-ui/src/utils/htmlMath.ts` for offline KaTeX → native MathML pre-rendering inside sandboxed HTML previews.
- **Explicit Interrupted-Process Recovery & Automatic Model-Retry on Resume**: added `core/process.py` `reconcile_interrupted_process` plus a one-click confirmation banner in `SessionView` to finalize orphaned `running` processes as `stopped` without replaying them (honestly settling the budget ledger); wired `ui.py` `resume` to invoke the engine's audited `retry_model=True` flow automatically when a failed LLM turn has no durable reply.

### Improved

- **~150–360× Faster Desktop Session Switching & Polling**: removed global `self.lock` contention during disk scans in `Workspace.delivery()`, added stat-validated read caching (with 50ms clock-skew guard, env-secret fingerprint, and automatic bypass during active approval proposals), reversed turn-reply collection to read only the latest 16 replies, and upgraded `App.tsx` with instant cached session switching, stale-response guards, and non-overlapping chained polling.
- **Desktop Ergonomics & Typography**: sorted sidebar sessions by most recent activity with flush right-aligned relative timestamps (`刚刚`/`5m`/`2h`/`2d`), auto-scrolled conversations to the bottom on session open/switch while respecting manual scroll-up, separated standalone budget top-ups (`仅追加额度`) from top-up-and-resume (`追加并继续`), displayed live queued feedback bubbles while tasks are running, and upgraded exported HTML typography to modern CJK-friendly fonts with `lining-nums tabular-nums` and horizontally scrollable `.table-wrap` containers.
- **Long-Session Context & Pacing Reliability**: raised steady working-set headroom (`60%` of context target, `min 48k`) to prevent long-session turn amnesia, added absolute token/request floors to `budget_pacing_notice`, capped non-blocking visual polish loops to 2 rounds, and kept progress commentary aligned with the user's request language.

### Fixed

- **Dual-Format PDF + HTML Publication Provenance & HTML Exporter Polish** *(surfaced and verified by live Paratera Linux E2E research runs)*:
  - Fixed `tools/publication.py` `_bound_publication` rejecting `format="html"` exports when `compile_pdf` kept its historical `True` default; updated `check_report_delivery` and `check_requested_delivery` to validate multi-format deliveries (`['pdf', 'html']`, `['pdf', 'tex', 'html']`) per format against the exact same current manuscript version (including byte-identical HTML copies and externally compiled `.tex` PDFs); exposed `theme` (`academic_paper`, `technical_report`, `engineering_rfc`, `systematic_review`) on `PublicationRequest`.
  - Extended `report/html_export.py` `_latex_to_markdown_for_html` to convert `\begin{equation}` / `\begin{align}` / `\[...\]` into `$$...$$` display math blocks, preserve `\%` inside KaTeX math spans, normalize LaTeX quotes/dashes/control spaces (`et al.\ `, `---`, `--`, `` ``...'' ``) outside math, and toggle `prefer_raster` in `latex_image_targets` so `pdflatex` external PDF provenance matches `.pdf` graphics while HTML embeds sibling `.png`.
- **Independent Review Visual Deadlock**: clarified `tools/inspection.py` so verifying an existing SHA-256 hash-bound independent visual-review artifact (`feedback.md` / `review.json`) satisfies visual checks (with absence of fresh direct viewing disclosed in `limitations`) instead of deadlocking as `unresolved`; restored strict plain-text terminal JSON validation.
- **Graceful Desktop Shutdown**: closed pooled SSH channels before joining worker threads (8s grace window) in `desktop.py` so closing the desktop window mid-command cleanly finalizes receipts instead of leaving orphaned processes.
- **Provider Tool-Call JSON Recovery & Local HTTP Noise**: normalized trailing `Extra data` on tool-call arguments at the single `LLMClient` boundary and historical readers, exempted `*_env` variable-name keys from UI redaction, allowed `data:` images in UI CSP, and silenced benign client-abort `WinError 10053` / `BrokenPipeError` logs.

### Verification

- **Paratera Linux End-to-End Research Runs** (`bubblewrap` sandbox + live `DeepSeek-V4.1-Flash-1017` + live `gpt-5.4` vision route + mandatory independent review):
  - **ML Probability Calibration & Label-Noise Ablation** (810 CV folds, 2 VLM-checked figures, 12-page `pdflatex` PDF + 955 KB `academic_paper` HTML): **`completed`** (`78` reqs, `5.24M` tok, `32` artifacts, independent review passed, `0` unresolved).
  - **Scientific ODE Bug Diagnosis & 4th-Order RK4 Verification** (read-only `--source` mount, 3 bugs fixed, `7/7` tests, global order `4.106`, parameter recovery matching ground truth, 7-page PDF + 797 KB HTML): **`completed`** (`65` reqs, `4.24M` tok, `20` artifacts, independent review passed, `0` unresolved).
  - **Cross-Session Artifact Reuse & Identifiability Follow-Up** (`--from-session` + `--reuse artifacts` byte-identical reuse of the repaired ODE package, 40 fits, 2 VLM checks, `engineering_rfc` 381 KB HTML): **`completed`** (`48` reqs, `3.01M` tok, `17` artifacts, independent review passed, `0` unresolved).
  - **ACM Two-Column Literature Survey + `.tex`→HTML** (`--allow-network`, 16 arXiv records, 7-page `acmart` PDF with `0` undefined refs/cites, 3 VLM checks, 888 KB HTML verified at `0` LaTeX/math leaks after `c0e03dce`): **`partial` / `paused`** (`108` reqs, `6.12M` tok; surfaced the `.tex`→HTML edge cases fixed in `c0e03dce`; raw `bash pdflatex` external PDF requires explicit `run_process(inputs=...)` edges to satisfy strict external-PDF provenance).
- **Automated Regression Suite on Paratera Linux (`c0e03dce`)**: `82/82` across all 14 v2.12 & benchmark-adapter test suites (`23.8s`) + `526/526` `simple_ar.app.dev_checks quick core release` (`261.7s, 1 skipped`); `desktop-ui` `tsc --noEmit` `0` errors.

## 2026-12-09

### Added

- **Multi-Theme HTML Reports & Factual Verification Badges**: added four declarative HTML themes (`academic_paper`, `systematic_review`, `engineering_rfc`, `technical_report`) in `report/html_export.py` and `report/verification_badge.py` (`collect_verification_badges`, `render_badges_html`), surfacing strictly factual badges from persisted receipts/reviews (independent review pass, visual inspection pass, zero-exit execution count, byte-bound publication) in both exported HTML and the desktop `SessionView` delivery card.
- **Native Multi-Session Concurrency (`SessionWorkerPool`)**: added `app/worker_pool.py` replacing the global single-worker lock in `ui.py` with per-task non-reentrant locking and bounded parallel execution (`max_concurrent=4`), plus non-blocking remote-host GPU contention hints when multiple sessions share the same SSH host.
- **Role-Based `[routes]` Settings UI & Session Title Management**: added atomic `save_routes` in `integrations/model_settings.py` and a dedicated Role-Based Model Routes card in `SettingsView` (`text`, `vision`, `review`, `writing`, `code`); added smart short titles and inline session renaming (`display_title` persisted in task metadata without mutating the immutable `topic` prompt) in `Sidebar`.
- **Remote SSH / GPU Execution (`SSHRemoteBackend`)**: added `runtime/hosts.py` (`hosts.toml` host catalog supporting `identity_file`, `password_env`, `read_only_mounts`, and `max_pull_file_mb`) and `runtime/ssh_backend.py` (dual OpenSSH / Paramiko transport, incremental gzipped-tar sync with remote cache isolation `HF_HOME`/`TORCH_HOME`/`PIP_CACHE_DIR`, live `nvidia-smi` GPU telemetry, and durable local `process_invocation.v1` receipts with SHA-256 provenance and `BudgetLedger` settlement).
- **Reproducible Figure Bundles & Canvas Revision (`FigureBundle`)**: added `report/figure_bundle.py` (automatic generator-script linkage, SHA-256 deduplicated immutable revision snapshots `v1`/`v2` under `tools/figure_revisions/`, and structured revision feedback) and `FigureInspectorModal` in the desktop UI (`Figure | Code` toggle, version history switcher, interactive drag-to-circle region annotations, and one-click revision dispatch).
- **Pure-Python Academic HTML Export & Sandboxed Preview**: added `report/html_export.py` (self-contained HTML with Base64-embedded figures, KaTeX math, and print-to-PDF CSS requiring zero Pandoc/LaTeX), `format="html"` in `export_report`, and sandboxed `<iframe srcDoc>` rendering with a `Preview | Source` toggle in `ArtifactDrawer`.
- **Role-Based `review` Model Routing & Ergonomics**: added optional `routes.review` in `models.toml` (falling back cleanly to `writing` → main profile), budget-aware self-pacing (`budget_pacing_notice` with a `CRITICAL` final-turn convergence tier), 5s throttled live process progress streaming (`ThrottledProcessProgress`), and mid-session `allow_vision` permission granting.

### Improved

- **Desktop Workbench UX**: retired legacy `ui_assets/` in favor of the unified React `desktop-ui`; upgraded `SessionView` to a borderless editorial timeline (`app/timeline.py` + `TimelineFeed.tsx`) with compact single-line collapsible tool-action groups; consolidated bottom-bar permission toggles into a viewport-clamped `CapabilitiesPopover`; added `RemoteHostPanel` (Host GPU telemetry card + rolling live SSH terminal) and `NewResearchView` host selector with one-click GPU probing.
- **System-Level Efficiency & Architecture**: added `core/payload_sanitize.py` to strip oversized inline `data:image/...;base64,...` strings from LLM observation projections without altering disk bytes or hashes, scaled warm-window observation folding dynamically by `ModelProfile.context_input_tokens`, strengthened incremental re-review deduplication and `blocking` vs `advisory` convergence, introduced `ExecutionBackend` + portable `AppPaths` (locking WebView2 cache under install/project `data/webview_cache` with zero `%APPDATA%` writes), and decomposed `workspace.py` (`workspace_process.py`, `workspace_provenance.py`) and `cli/main.py` (`cli/render.py`) while pruning 45 retired contract tags.

### Fixed

- Enabled `'html'` as a first-class byte-bound publication format in `ReportDelivery.formats` and `check_report_delivery` (while keeping `'pdf'` strict), unblocking independent whole-delivery review and final delivery for HTML-requested tasks.
- Fixed `llm.py` `_reconcile_failed_budget_attempt` ordering so explicit provider `4xx` rejections (`400`/`401`/`403`/`404`) release budget reservations instead of marking operations `unknown` and blocking session continuation; fixed mid-run `auto_approve` toggles in `ui.py` to take effect dynamically; decoupled transient conversational status inquiries from final delivery acceptance criteria in `tools/inspection.py` and `ask_user` guidance; made `ArtifactDrawer` drag-resizable and expandable.
- Fixed `BudgetRingPopover` displaying stale/exhausted counts after `authorize_remaining` by using authoritative `resources.remaining`, and switched it to viewport-clamped `fixed` positioning so sidebars never clip it on narrow windows.
- Added a bounded pure-Python fallback for `search_files` when `ripgrep` (`rg`) is unavailable on Windows, and added strict leading-object `raw_decode` recovery for provider tool-call JSON `Extra data` errors.

## 2026-11-22

### Added

- Desktop workbench now includes a compact circular budget ring (`BudgetRingPopover`) beside the composer model selector with hover/click progress meters and inline additive budget top-ups (`authorize_remaining`), plus a one-click session reuse button (`--from-session`) in the session header.
- Added two opt-in CLI execution flags for Linux and cloud GPU workflows:
  - `--sandbox-gpu`: with `--sandbox-execution`, binds host `/dev/nvidia*` and `/dev/dri` devices into the Linux `bubblewrap` sandbox while keeping `--unshare-all` network and filesystem isolation, with upfront namespace readiness probing;
  - `--auto-approve-execution`: for dedicated cloud GPU containers where `bubblewrap` user namespaces are disabled, automatically approves execution proposals at the CLI callback layer after logging each exact command and approval token without weakening core `ToolApplication` token verification or audit trails.

### Improved

- Architecture consolidation and decoupling: removed all `code_task/` and `report/writing.py` imports from native tool paths (`tools/document_work.py`, `tools/materials.py`, `tools/visual.py`) via shared modules (`core/budget.py`, `core/artifacts.py`, `core/retained_response.py`, `reviewing/visual.py`), and decomposed `app/tool_application.py` from 4,763 to 2,778 lines across four cohesive mixins (`tool_config.py`, `tool_memory.py`, `tool_legacy.py`, `tool_recovery.py`).
- Unified default task budgets (`30 turns / 1,200,000 tokens`) across CLI and desktop UI, reinforced batched read/edit and read-only tool hygiene (reserving `run_process` for actual computation rather than reading files) in both producer and independent reviewer contracts, and refined figure layout guidance.
- Streamlined user and developer documentation (`docs/USAGE*.md`, `docs/WORKFLOWS*.md`, `docs/DEVELOPMENT*.md`, `docs/CLI_REFERENCE*.md`) to match the current `pywebview` + React desktop workbench and native workflows.

### Fixed

- Blocked recursive self-copy in `workspace.py` (`copy_project`) when the destination directory lies inside the source tree.
- Fixed CLI status rendering withholding the stop reason (`Saved stop detail withheld`) when remaining tokens are insufficient before model dispatch; it now reports `Insufficient remaining budget before dispatch` clearly.

## 2026-11-21

### Added

- Desktop workbench now supports one-click budget continuation (`authorize_remaining`): when a session pauses due to exhausted model request, token, or process allowances, users can authorize additional remaining budget inline and resume seamlessly on the original session and ledger.

### Improved

- Decoupled the steady working-set target (`steady_working_target`) from the hardware context window under `economic.v3` (including bounded `operation_overview` admission), pruned unreachable `$defs` in `CommonToolSpec.service_parameters_schema()` and redundant Pydantic string `"title"` metadata, and preserved all `working.v4` observation invariants and `read_history` pagination contracts (keeping long-session per-turn input around ~38k–48k tokens on average).
- Hardened independent review closure: cleanly unwraps and audits pure tool-call wrappers around `record_inspection` arguments (e.g., `{"arguments": {...}}`) and distinguishes unavailable session capabilities (disclosed in `limitations`) from feasible unfinished investigations (`incomplete`).
- Enabled natural separator-first identifier wrapping (`natural_layout`) for supplied conference LaTeX templates (e.g., NeurIPS / EMNLP) to prevent awkward mid-word line breaks in inline code and tables.

## 2026-11-20

### Added

- Rebuilt the local desktop workbench (`simple-ar-desktop`) with a modern React + Tailwind + KaTeX UI hosted in a native WebView2 window (`pywebview`), featuring dark/light themes, a three-pane layout, automatic start on creation, auto-approve & mid-session permission grants, one-click stop, real-time ledger aggregation, session archive/delete, inline assistant replies with LaTeX math rendering, and Markdown/image/paginated PDF previews.
- Added an in-app Model & Connection Settings view backed by the shared `models.toml` catalog (with editable config path) and Windows Credential Manager, plus a bottom-bar model switcher.

### Improved

- Completed deep codebase slimming and decoupling: decomposed five monolith modules (`tool_application.py`, `inspection.py`, `workspace.py`, `writing.py`, `cli/main.py`), extracted lightweight `app/services.py`, and retired the pre-v2.10 `research_application.py` legacy engine and dead adapters (net reduction of >12,600 lines; native v2.10 runtime is now completely decoupled from legacy orchestration).
- Explanatory and Q&A tasks can now deliver directly in the chat reply without forcing placeholder `.md` artifact files.
- Ordinary CLI tasks support Ctrl+C work-boundary pause and resume with the existing task and ledger.
- The retained delivery catalog surfaces delivered `SKILL.md` paths so new tasks can pick a method version before adopting project outputs.
- Interrupted declared measurements, source summaries, and table analyses can resume from saved receipts in the original session.
- Writing and recovery reuse checked material windows and saved assemblies; interactive CodeTask execution confirms steps directly in the executor.

### Fixed

- Fixed lingering background `pythonw.exe` processes after closing the desktop window by shutting down the local HTTP server and signaling cooperative boundary pauses cleanly on exit.
- Fixed an `AttributeError` when running workspace processes without a bound ledger, and included the `path` field in retained material observation checks to avoid false content-change rejections.

## 2026-11-18

### Improved

- PDF preview transfers one rendered page at a time, restores the last viewed page after reopening, and transfers the complete file on download.

### Fixed

- Export with a supplied LaTeX template reports missing glyphs and retains the editable project without offering an incomplete PDF for delivery.

## 2026-11-16

### Added

- Tasks can discover retained deliveries in a mounted task directory and copy a selected project or retained artifacts into a new workspace with their saved layout.
- The local UI previews authorized PDFs page by page using Poppler. Resume commands accept a stable feedback submission ID for safe retries.

### Improved

- New ordinary research tasks can collect multiple full-text sources in one operation by default; explicit source limits and saved task settings remain in effect.
- Document work can retain the materials and figures the task actually needs without a fixed twelve-item ceiling or a separate legacy aggregate copy limit; the shared file-copy and access boundaries still apply.
- The research retry API and CLI use the same saved task and ledger, including validated CodeTask sources. An explicit resource continuation can resume a partial delivery with its saved work and outstanding review; completed tasks stay completed. Historical sessions retain their original continuation contract.
- New standalone CodeTask runs created by the CLI or Python use their task ledger for planning, edits, repair, review and execution; embedded work keeps the parent ledger.
- New scoped and standalone CLI or Python code work can create projects without a prescribed entrypoint, validate the result and revise the accepted project; explicit external-agent and historical generated-project contracts keep their own behavior. Python callers can explicitly select the retained generator when needed.
- CodeTask reuses the running Python version and recorded initial syntax findings. Environment and dependency probes use the task process ledger, leaving necessary execution capacity intact.
- Retained work hands original observations to the material owner without an extra handoff read. Research and writing derive source previews, passages and their versions from the same read; independent review can use observations without inheriting an opinion. Feedback continuations can find recent partial deliveries, unresolved work and earlier completed results; common document work can use delivered files and related feedback when needed.
- Common article revisions can return either local replacements or a complete revised draft, using the existing writing and review flow.
- Feedback can explicitly require independent review through the existing task submission; the review choice and feedback are adopted together without changing the task ledger.
- Terminal and local UI feedback share the saved submission journal and review choice. Both show effective creation settings from the same task owner.

### Fixed

- Independent review retains supported checks when an outcome cites a file outside the delivery. That outcome stays unconfirmed until its delivery is established.
- Workspace write receipts provide reusable paths for process declarations. PDF export supports common scientific comparison and arrow symbols in pdfLaTeX.
- Resuming a task without its injected search provider no longer silently substitutes a same-named built-in provider.
- Working views prioritize the current task and evidence ahead of optional history. Resuming a partial delivery brings forward outstanding independent findings and matching source text.
- Passage lookup searches the full retained source bundle instead of hiding later passages behind the ingestion chunk limit.
- Common research design retains the caller's execution context and applies an explicitly prepared project and its metric boundaries even without a separate context description.
- Structured research preserves the requested attempt capacity when no model is enabled without authorizing model calls.
- Generated-project review no longer blocks on guessed artifact paths or source-text heuristics; actual validation and required-output checks retain their role, and potential metric defaults remain advisory.
- Common research work carries the original request and feedback into planning, reading, synthesis and design, and honors older callers' deterministic planning and planning limits. Source selection retains an explicit publication range; new and historical research use the same source-version selection when combining retained bundles with new material, preserve the selected acquisition and extraction records, and do not charge old retrievals to the current allowance. Idea assessment can reuse that reading without replacing the initial assessment with the subsequent design review.
- Research feasibility review uses the caller's saved reviewer connection and the same task ledger.
- Structured data analysis can request independent review of its results and supporting materials without also requesting a report.
- A connection or resource failure before review starts is reported without inventing an interrupted inspection.
- Document revisions retain prior citation mappings without requiring a bibliography, resolve aliases to their recorded identities, and use the same file inheritance rules for production and acceptance.
- Document and article responses bound to their recorded inputs can recover after later instruction changes without another authoring call.
- If section writing stops before completion, already saved sections are available as an explicitly incomplete draft. New work records local budget refusals before dispatch so that the checkpoint can continue with the original goal and task budget; unknown model calls are not replayed. Text artifacts preserve the supplied newline bytes on Windows as well as other platforms.
- Structured research can request other supported outcomes alongside a declared measurement; deterministic work no longer marks those outcomes complete merely because collection or measurement finished.
- Ad hoc environment checks in ordinary tasks can reach the appropriate execution approval without a fixed experiment contract.
- An explicitly selected final independent review remains required for the same work, including text-only delivery and an expanded or narrowed artifact inventory, when preparation, resources or execution prevent it from completing. New shared tasks do not treat permission-only updates as changed research claims.
- Historical research sessions using planned edits retain that mode instead of silently switching to direct editing.
- Structured chat setup can carry a confirmed request for independent review into the existing delivery condition.

## 2026-11-15

### Improved

- New scoped work on existing code uses the authorized task directly for editing, without a separate model-generated patch plan. Deterministic patch and validator checks remain; when independent delivery review is required, it owns the advisory model review and covers changed code. New standalone and programmatically initialized CodeTask runs use the same editor and retain approval of actual edits; saved runs and explicit plan reviews keep their existing behavior. Eligible new-project work also uses task isolation and the same review choice.
- Common research sessions can retry a failed explicit measurement in the same task and process ledger. New tasks can retain an applicable prepared environment and unchanged comparison measurements when correcting a condition; report continuation, including earlier native contracts, reuses the saved Writer, model and budget. Caller-directed measurements without research or a model can start through the same research entry.
- Structured research continuation can add materials, revise source and report settings, and explicitly require independent review in the original task. Attempt and no-progress allowances use the same recorded continuation as other resources.
- Adding a reference retains unchanged source observations and table analysis for reuse; a summary still has to address the updated research inputs.
- New document revisions can name the existing draft directly and retain its references while adding new ones. Structured tasks may reuse existing results without being directed to run a new script.

### Fixed

- An explicitly configured independent review cannot be waived by the producer; the common and structured research entries both accept the requirement. Local candidate checks retain their requested scope, and an applicable final review can be reused; changed claims receive a new check when required. Unfinished work can be delivered as partial.
- CodeTask generation, review and repair use the task's supplied model ledger and operation identity even when the caller provides an unbound or partially bound client; execution uses the same ledger when it is already bound to the client.
- Common report writing keeps review advice distinct from required revision or verification across editing and audit; saved opinions keep their original contract. Drafting and recovery use the same reference-aware input view when a previous citation map is supplied.
- The common research entry preserves unlimited model allowances supplied through the older service contract; new direct-entry defaults remain bounded.
- Structured source collection aligns its default fetch attempts with the permitted document count, so a multi-source request is not cut short by a single-document default.
- A selected independent review can use remaining capacity when a forecast for a later decision would prevent its actual work; the review's own follow-up capacity and results are retained.
- Workspace-isolated execution retains system alternatives links so standard tools using those links remain available.

## 2026-11-14

### Improved

- Saved shared research sessions can request or refresh reports through the same Writer, authorization and budget used by their ordinary work.
- Working views prepare retained navigation in groups, and preserve an opportunity for an independent check once useful work exists.
- New scoped code work can update authorized tests alongside source, while retaining the validator and explicitly protected files as read-only.
- Task-isolated execution now covers eligible copied-code work and workspace measurements, with the same process ledger and retained approvals for work outside that scope.
- Shared code preparation checks its own process budget; later measurements use the same ledger when actually requested.
- New tasks keep reused delivery files and completed review evidence accessible without automatically treating the entire previous delivery as new work. Actionable review findings retain their supporting observations.

### Fixed

- When resources allow only a final independent opinion, the review receives delivery source text within its available capacity; follow-up reviews retain execution results associated with relevant materials.
- Common document work for structured reports applies the selected article or section method, template, review and writing limits, including alongside execution or analysis work. Saved sessions retain their original contract.
- Research source bundles produced from supplied documents can be queried and passed to document work through the same source owner.
- Section writing can retrieve additional retained passages from selected sources and preserve those reads across recovery.
- Independent inspection can continue from its original records after a model request is refused before dispatch; authorized work in a final decision is no longer discarded solely because the batch contains multiple actions.

## 2026-11-13

### Added

- Linux tasks can authorize ordinary workspace execution and report rendering through bubblewrap, avoiding per-command approval while retaining process records and budgets.

### Improved

- Continuing work can find the last complete retained delivery in shared and professional work views. New reviews prioritize current artifacts and related executions while keeping other history available on demand.
- New document work selects related review guidance and working notes within the shared task budget; complete records remain available on demand.
- New independent reviews can carry initially supplied source windows in working memory and reread the original observations when needed.
- Working-memory compaction omits duplicate provider reasoning metadata while retaining the original records.
- When a new ordinary task cannot afford another decision, it can perform one useful action for continuation or submit an actual delivery with the work; independent review and unfinished requirements still follow the recorded result.
- Merging retained sources shares the existing text capacity across documents; supplied file observations show whether their versions still match. Independent review shares source preparation across compatible targets and evidence.
- Independent review can cite successful process receipts directly, retain applicable execution results across review turns and correct missing or unavailable execution references.

### Fixed

- Candidate checks distinguish a local investigation from a complete delivery review, so a selected subset is not mistaken for the final inventory. Saved tasks retain their existing contract.
- Workspace files load independently of slow delivery details, and workspace build logs can be viewed.
- Reusing retained project files no longer depends on unrelated unknown model charges; the original ledger remains unchanged.
- Processes can record both versions of an in-place file edit. A later actual edit can replace a failed output while preserving the failure receipt.
- Publication export preserves distinct first sections and retains authored titles and subtitles from Markdown metadata.
- Invalid tool-call JSON reports the parsing location without executing the operation.

## 2026-11-12

### Improved

- A pending execution can be declined with a reason, returning a not-executed result to the task or independent review without abandoning the work.
- Continuing work reuses related review guidance. Working views and individual delivery checks share receipt and accounting reads, and avoid repeating file text or serializing unchanged material. Outstanding-concern checks expand only opinions that can affect required findings; other records remain available. Delivery still checks applicable artifacts and evidence.
- New tasks focus their working view on the current request and relevant material; older records remain available on demand.
- Shared work context no longer adds a fixed byte limit to professional handoffs; document work fits its input using the sender's model-aware JSON request counter.
- A task can deliver a previously reviewed claim directly, without recreating its summary and inventory; changed requests or artifacts still require an applicable review.
- Workspace actions can explicitly submit their own completed or partial output through the common delivery path.
- New ordinary tasks can choose direct delivery when independent review is unnecessary; the default and saved task contracts retain their review behavior, and required findings remain open.

### Fixed
- Material reads and delivery retention handle filesystem timestamp differences without rejecting stable files or reusing a stale version.
- External agent launches use the shared process runner and retain unknown model charges in the task ledger. Completed handoffs can reuse their original plan and result; interrupted or unaccounted work is not rerun automatically.
- Review guidance uses recorded copy relationships across paths instead of treating unrelated files with identical contents as copies.
- Independent review can identify a non-text file without claiming its contents were read, and reports an unfinished candidate review clearly.
- XeLaTeX export embeds the Adobe-GB1 Unicode mapping needed by readers without CJK maps. Full-page preview no longer rejects reports solely for exceeding twelve pages.

## 2026-11-11

### Improved

- Ordinary project reuse can carry a delivered subset in its original layout, without importing undelivered project files or the previous task's authority.
- Report export can use complete captions written directly after figures, keeping authored labels without duplication; article and ACM layouts improve dense table spacing and technical wrapping.
- Preparing a decision reuses related feedback and recent work without pulling every file read by an earlier review into the current view; current deliveries still check whether opinions apply to their actual outputs.
- The working view no longer repeats locators for material it already displays; the index of material in retained messages remains available.
- Independent review uses workspace paths, recorded action locations and short concern references, retaining original file, version, receipt and prior-finding bindings.

### Fixed

- Independent review now offers a process working-directory default within its allowed work area.
- A report candidate declared complete surfaces known publication gaps before a final-scope review; incomplete candidates can still be investigated.
- Independent review can accept opinions with redundant empty fields while retaining the original response and checks for substantive findings, evidence and versions.
- Report export can be approved after a previously remembered process without treating publication settings as command arguments.

## 2026-11-10

### Improved

- General article export preserves authored heading numbers and improves technical-table wrapping and mixed-language font support.
- Project inspection lists indexed `SKILL.md` methods for the task to read and assess before reuse.
- Report export lets users choose the figure-caption source and set the top-level division of supplied templates.
- Command-line report export can use a compact general article layout; ACM and custom templates remain available.
- A decision reuses applicable delivery-review results across its working views and prepares unchanged recorded work once per selected history.

### Fixed

- Candidate review keeps room to act on its result without reserving another full context for a hypothetical exit in advance.
- Independent delivery review distinguishes delivered files from accessible evidence and checks requested outcomes against the actual delivery. Complete reviews can reassess an earlier concern using that check's supplied evidence; historical records retain their original scope.
- Independent review can locate the recorded edit call behind a current artifact and inspect it alongside the result.
- A prior candidate's unresolved statements remain visible as prior claims instead of becoming automatic current obligations after further work.
- Independent review retains supported findings when another check lacks a valid receipt; the unverified check remains incomplete, and source ranges come from the presented material.
- Repeated reading no longer restricts the next decision to editing; saved tasks retain their records and can continue with authorized checks or other work.
- The workspace starts file browsing in accessible task work and marks saved sources that are unavailable under the current read grants.
- Independent delivery review can find recorded task executions and copy the task workspace into its own area for checks; historical execution remains distinct from an independent result.
- Current source observations remain eligible for the working view after a memory checkpoint when context permits, including during independent inspection.

## 2026-11-09

### Improved

- Independent delivery review can reassess a specific finding against its supplied evidence while recording other unchecked claims separately. Whole-delivery review gives different originals a chance to enter the working set. Existing inspection records keep their original interpretation.
- A delivery-ready candidate can include its final report and summary source, so an applicable independent opinion can be reused for the same delivery.
- Approved operations can be reused within the same task when explicitly authorized; execution and accounting still use the shared task boundary.
- DeepSeek V4.1 Chat connections can optionally use the model's tokenizer for input reservation. The provider's usage remains authoritative.

### Fixed

- Independent review offers evidence identifiers for sources actually presented during that review; rejected opinions retain their original diagnostics.
- Candidate review keeps room to act on an opinion and report the result, without reserving an entire speculative repair cycle. Delivery guidance now reflects the tools actually offered for the remaining resources.
- Independent review avoids repeating retained windows of the same source version and keeps space for current targets, manuscripts and summaries.

## 2026-11-07

### Improved

- New ordinary tasks use native tool batches on the shared queue. Complete work units retain the original reply, actions and receipts in working history, without an outer work-selection response or a second action compilation. Candidate review and final delivery use observed production; ordinary services cannot silently introduce either effect. Independent inspection retains its native operations and independent opinions on the same ledger. Saved task history and recovery remain available. Early candidate checks now accept the current claim, existing files and known gaps through a dedicated request, without final report or publication declarations. Final delivery keeps its full acceptance checks; unchanged observed file hashes remain reusable for guarded edits.

## 2026-11-06

### Improved

- New ordinary tasks explicitly choose work, review or delivery on the same queue, with recent complete work and necessary original windows prioritized in the shared material view. They can investigate unfinished candidates before publication, keep selected historical observations with reused inputs, and protect the next checking step on the shared ledger. Final delivery retains its output, publication and opinion checks; accepted process lineage can bind externally built PDFs.
- New document work selects actual observations through the shared model-capacity view while retaining complete source records. Retained delivery versions can become new task inputs through CLI, task configuration or the workspace, preserving file layout and independent permissions and accounting.
- Source work shares the journal's material and note selection instead of treating an authorized directory as a permanent selection of its entire history. Working input favors recent revision material while keeping explicit source selections, file-version checks and original receipts.
- New ordinary tasks can investigate, edit and run approved commands in the shared loop, then submit useful candidates directly to delivery for independent acceptance. Mandatory source-role handoffs are retired from this path; saved tasks retain their original behavior. Independent inspection can copy projects into its own work directory.

### Fixed

- New ordinary process artifact declarations resolve plain relative paths against the command working directory consistently across approval, execution and provenance; explicit mount access and historical declarations keep their saved rules.
- New task and inspection conversations can continue from closed tool outcomes when a provider reply lacks required reasoning history, preserving the original reply, executed effects and charges without replaying operations or inventing reasoning. Saved task contracts keep their original behavior.

## 2026-11-05

### Improved

- Document work retains draft text and original observations through correctable selection errors. Referenced local assets keep their paths and version-bound copies across revisions, and unresolved local links are checked before output. Copy relationships enter shared provenance; exact text measurements support local revision, and coordination receives the actual candidate without a separate viewing inspection. Independent delivery checks and saved receipt recovery remain distinct.
- Ordinary coordination can use read-only directory navigation to route work without misusing analysis or inspection tools for discovery; file production remains with its existing owners.
- Ordinary coordination submits candidates to delivery's independent investigation instead of scheduling separate local audits. Standalone inspection APIs and saved task routes remain available.
- Source work runs directly in the shared action loop: independent reads and copies can be batched, while edits, approved execution and result interpretation can alternate without a complete-package gate. Known partial files survive failed model decisions; unknown charges remain protected. Source workers retain shared history access and optional-tool discovery. Coordination receives current versions and gaps, with independent acceptance still owned by delivery. Saved source contracts retain their original behavior.

### Fixed

- Interrupted native model decisions without a saved reply can be explicitly retried in the same task, retaining known work and unknown charges. Saved replies and tool effects keep their existing receipt recovery paths.
- Tool discovery and context admission resolve the source-work role before iterating over tools or capacity candidates, avoiding repeated history reads; actual action admission still checks the current role.
- POSIX command supervision now covers changing to the working directory and loading the approved executable, including shared-filesystem startup stalls. Command arguments, environment, process-group cleanup and launch-failure accounting remain bound to the original invocation.

## 2026-11-04

### Improved

- New ordinary tasks dispatch source and document production through operations that return editable, version-bound candidates. Producers and inspectors own file-level work; explicit caller APIs remain available. All work shares the native queue, command approvals, accounting and independent delivery checks. Saved task contracts remain recoverable.
- Candidate production, checking and eligible same-version delivery use one action queue across feedback and recovery. Working memory retains results, judgments and open questions; it no longer plans subsequent actions.
- Independent checks keep evidence and findings with the claims they support, test comparisons and interpretations against original evidence, and reuse applicable execution records.

### Fixed

- Complete UTF-8 text containing a literal replacement character remains readable and reusable when its exact file hash matches; invalid or truncated byte windows remain uninspected.
- New independent checks retain their own execution outputs and diagnostics in the bounded working view after history compaction; notes no longer provide the only account of earlier calculations. Historical task contracts remain unchanged.
- When a new inspection offers only its final opinion, a strict JSON text response receives the same evidence and version validation as a native opinion call, preserving the original response and usage.
- New delivery reviews retain original independent investigation across rejected opinions and revisions. Mixed reasoning can cite verified execution records; changed inputs require renewed applicability checks.
- Independent checks retain their original closed turns when estimating input capacity after compaction, so working notes do not prevent further source investigation.
- Commands and publication share a filtered task environment with a task-owned home directory, allowing tools to build caches without inheriting the operator's profile.

## 2026-11-03

### Added

- Ordinary tasks support continued feedback with `start --interactive`: inspect status, revise results, leave and resume the same task while retaining its permissions, records and allowances.

### Improved

- Working memory separates current understanding, source citations and the complete archive. Shortening note citations no longer resupplies all previously handed-off history; original text remains retrievable under current permissions and version checks.
- The local interface accepts feedback while work is running, shows pending input, and avoids duplicate execution when the same submission is resent.
- Terminal and interface reuse share retained-delivery checks. Reusing an ordinary project does not load its old model or inherit execution permissions and allowances.
- Terminal and local-interface views share saved task status and pending command approvals; viewing status does not call a model or execute commands.
- Submission, review and final delivery share artifact checks while retaining historical recovery and rechecks after version changes.
- Retain complete edited text with its version for optional reuse in later work. Large snapshots do not displace required input; authored text remains distinct from source-read evidence.
- Ordinary tasks can submit a usable candidate for independent checking before final delivery and revise it afterward. An unchanged claim and artifacts reuse an applicable opinion; necessary unfinished checks and required findings still prevent completion.
- Edited Markdown can proceed directly to delivery review without a publication step. Inspection distinguishes reading material from adopting computation results; historical task rules and explicit computation dependency checks remain intact.

### Fixed

- New tasks and independent checks pass original user requests separately from derived working context. Assistant-authored plans, notes and observations no longer appear as user messages; saved historical layouts remain intact.
- Prevent optional-material bookkeeping from falsely overflowing the context limit. Capacity is checked against the complete final input while retaining the latest action and required instructions.
- Inspection records its actual scope and method, distinguishing unperformed checks, established defects and optional suggestions. Claimed executed calculations must link to actual execution receipts from that inspection.
- The last affordable decision offers only a delivery or question that can end the task, avoiding a read that is then cancelled. Useful partial work can be delivered with its unfinished requirements.

## 2026-11-02

### Improved

- General document conversion validates the consumed manuscript and assets, allowing edited documents to be exported again while explicit computation results retain execution and dependency checks.
- Working memory and independent checks share source validation, retaining original observations and historical task rules when work continues.
- Result views and execution checks share process-record interpretation while distinguishing recorded versions from current validity.

### Fixed

- Follow-up revisions can access accepted findings and their original records, retaining relevant suggestions and cross-file findings. Opinions whose acceptance cannot be confirmed are not treated as valid conclusions.
- Some malformed historical material records no longer interrupt discovery of other materials.
- New execution results retain a receipt binding; missing provenance is not reconstructed for historical results.

Complete figure-and-text feedback, independent review reliability and total cost still require real-task acceptance.

## 2026-10-31

### Improved

- Export English or Chinese LaTeX and PDF in an article layout when requested, with editable sources. Tasks without a PDF requirement can still deliver Markdown.
- CLI and UI share task configuration preview and creation checks. Delivery views show recorded limitations and the independent model's review; the opinion is not proof of scientific correctness.
- Reuse verified inspection results when presenting delivery feedback, while retaining the original receipts, versions and accounting.

### Fixed

- Preserve the model budget when a structured task uses an injected model client.
- Preserve observed paired differences without inferring whether a natural-language hypothesis is true solely from metric preference and mean direction.
- Audit result claims before generating the report and data files, keeping their verdicts consistent when supporting evidence is missing.
- Require supplied measurements, results, or source text for analysis verdicts and goal judgments; a file path or reference alone does not prove a scientific conclusion.
- Retain relevant required findings for follow-up work when a later, narrower check passes.
- Show the actual pending command when an inspection needs execution approval in the UI.

Complete feedback delivery, independent review quality and total cost still require real-task acceptance on one version.

## 2026-10-30

### Improved

- New tasks use one delivery owner to review the request, completion claim and actual outputs, including deliveries without report metadata and direct text answers. Local opinions inform that review instead of adding another acceptance gate. Saved tasks keep their original rules.
- Package review prioritizes current manuscript, code and result text, reusing valid reads and filling unread ranges. Original sources remain available for investigation. Large material follows existing capacity rules; complete reading does not establish correctness.
- Follow-up work receives exact review findings and affected-version status, with full source bindings and usage retained in the original records instead of crowding out source text with repeated metadata.
- Publication exports deliver the editable sources, templates, figure assets and requested PDF by default. Internal document trees, build logs and previews remain available for diagnosis without automatically entering delivery review. Whole-project byte bindings and historical recovery rules remain intact.

### Fixed

- A task stop now prevents new requests inside review, summaries and model batches. In-flight calls settle normally, while completed work, checkpoints and accounting remain intact.
- Unfinished checks retain their actual cause instead of misreporting a local input-capacity failure after settled calls as unknown provider state. A fully returned opinion with invalid references or format can receive one correction within the original allowance after investigation closes. Failures cannot pass or replay automatically.

Complete feedback delivery and lower total cost still require real-task acceptance.

## 2026-10-29

### Improved

- The default input working set is now 64k and remains configurable. Working summaries inherit task output capacity. Recent operations and current materials take priority; older work is compacted in batches under actual pressure and remains available from its records, reducing repeated text and summaries. Original records and charges remain intact. Complete feedback delivery and lower total cost still need real-task acceptance.
- Independent checks can retain working notes from their own read records, sharing context and call-budget management with ordinary tasks. Author notes do not become independent evidence, and saved historical checks retain their original rules.

### Fixed

- Resource exhaustion in search, execution and other operations now pauses shared-loop work instead of buying further investigation of the same blocker. Existing artifacts, failures and accounting remain available for revised requests or explicitly authorized continuation.
- Saved requests that failed preflight can resume after configuration is restored, without submitting duplicate feedback. Completed clarification turns still wait for a caller response.

## 2026-10-28

### Improved

- Source and manuscript work use the shared action loop directly. Valid previously read text can be reused without first creating a work scope or note.
- Feedback and result snapshots retain prior deliveries and actual generated outputs; later diagnostic attachments no longer hide existing work. Progress, production records and current checks remain distinct.
- Independent review can investigate authorized material, and publication checks the requested export of the same manuscript. Process diagnostics can be read without another command.
- Organized public documentation into getting started, task guides, references and contribution. Extension setup is part of configuration; cases retain actual costs, while internal acceptance records leave the user guides.

An initial draft has been formally delivered. The latest unassisted feedback remains unclosed; lower total task cost has not been demonstrated.

## 2026-10-27

### Improved

- New tasks load tools on demand and share the action loop for source and manuscript work. Original text and work notes replace background paid summaries.
- Formal report review checks the original request, feedback and actual deliverables; local consistency checks do not replace package review.

### Fixed

- Truncated responses retain their actual finish reason and cannot execute incomplete tool arguments. Invalid review evidence produces an explicit error.
- Feedback reaches the relevant revision operations. Another successful version cannot clear changed copies, stale outputs or unresolved findings.
- Publication supports images from authorized directories and can recover saved review receipts. Closing instructions share the material context budget.

## 2026-10-26

### Improved

- Python task creation defaults to the shared operations loop. Chinese Markdown and ordinary source delivery do not require a PDF.
- Read material and review share a bounded working view. Independent investigation supports multiple targets without a mandatory six-turn cutoff; incomplete rechecks retain required findings.
- Named connections expose stream settings. Delivery can quote actual file windows, and publication checks only dependencies used by the current export.

### Fixed

- Unreadable review targets fail before a model call without overwriting valid findings.
- Failed decisions support explicit connection changes or supplied resources. Unknown usage remains reserved and stopped calls do not replay tools.
- Production and delivery are checked separately, preserving valid work after preparation failures without pairing changed source with stale output.

## 2026-10-25

### Improved

- Ordinary CLI, structured entry and Python creation share the action loop, replacing mandatory specialist handoffs and duplicate Writer control for new tasks. Saved tasks retain their contracts.
- Working views and notes survive feedback. Independent review locates evidence; publication binds the manuscript and assets to their versions.
- Consolidated duplicate orchestration tests while retaining execution, approval, feedback and historical recovery checks.

### Fixed

- Delivery failures retain completed execution and identify missing work. A textual completion claim cannot substitute for formal delivery.
- Revised manuscripts can be republished at the same path. PDF-only requests need not include TeX; image review uses the configured output limit.

At this date, a cold start had not delivered within its fixed budget and development recovery had not closed feedback. Engineering changes do not establish general success.

## 2026-10-24

### Added

- Task TOML can select trusted local Skills and read-only/plan tools; see [configuration and trust boundaries](docs/CONFIG_REFERENCE.md#trusted-local-packages).
- New tasks can reference saved artifact groups, verifying material bytes without inheriting permissions, budgets or execution state.

### Improved

- Goals, material roles and delivery requirements are stored separately. Project copies preserve unchanged members; source delivery does not require a report.
- Writing can reuse checked candidates and original evidence. Large attachments expose reading coverage and retain gaps for unread material.

### Fixed

- Corrected candidate paths, material versions and extension trace isolation to avoid pairing new source with old execution.
- Explicit recovery after a complete save avoids duplicate execution. Long captions and narrow tables wrap better; content that cannot fit produces an error.

Project continuity, coordination efficiency and overall slimming remain in development and have not passed full acceptance.

## 2026-10-23

### Added

- Professional requests accept a goal, material directories and delivery requirements. Complete work includes source, data and actual generated outputs.

### Improved

- Tools load on demand and professional operations reuse read material. Settled format errors permit bounded correction while retaining original responses and accounting.

### Fixed

- Ordinary entry points retain complete work. Unread attachments produce specific gaps rather than repeated manuscript edits that conceal material-selection failures.
- Drafts, evidence and deliverable attachments are distinct. Authors organize tables, figures and captions rather than relying on the assembler to insert them.

Complete delivery and feedback were still unverified at this date. Later entries record progress without rewriting historical failures.

## 2026-10-20

### Added

- **Public main examples:** a six-page saved-results report with a five-panel figure and four tables, and a ten-page robotics survey with two figures, two tables and references. Include original generated files, offline rebuild instructions, costs and human involvement.

### Improved

- **Development branch:** share actual observed source text between investigation and writing; reuse existing evidence and apply version-bound feedback edits.
- **Development branch:** delegate material selection and captions to professional owners; require explicit delivery, a question or a stop near budget limits rather than labeling incomplete work successful.

### Fixed

- Expose available partial outputs and unfinished work, recheck execution authorization and source/publication versions, and preserve historical task contracts during recovery.

## 2026-10-19

### Improved

- Reuse observed materials and existing articles across professional work, retaining the relationship between conversation context and original source versions.
- Support source-bound numeric citations in publication; distinguish existing prose from new factual evidence.

### Fixed

- Improve task continuation, directory resolution and runnable implementation handoff. Failures retain already-produced usable outputs.

## 2026-10-18 — V2.9 release preparation

- Publish a real saved-result figure replay example, source/data and before/after images; no API or training is needed for replay.
- Document case checks, costs, known failures and benchmark status separately from capability claims. V2.9 is a development milestone; package metadata remains `0.1.0`, with no new tag or license selection.
- Align bilingual connection/continuation instructions with current behavior. Verify the existing eight basic scenarios on the frozen installation; no new product behavior or tests.

## 2026-10-17

- New native tasks protect a follow-up opportunity and require an explicit closing action batch when no further decision fits. Invalid closing batches are retained without execution, not marked successful; saved admission policies and ledgers remain unchanged.
- Public Python task creation accepts explicit `allow_vision=True` inspection authorization, using existing named vision routing and the shared request/token ledger; it does not grant source network access or image generation.
- Completed-response corrections now distinguish unchanged historical unknown charges from uncertainty introduced by the current operation. Original charges, shared limits, transport-stop rules and exact source checks remain intact.
- Public Python creation no longer applies the legacy 16-stage default to individual native operations. Explicit and saved attempt limits remain unchanged, without increasing process allowances.

## 2026-10-16

- Native task contracts can be explicitly revised without resetting history or usage. Old approvals/results do not qualify changed conditions; report-only changes retain valid measurements. Fixed research/execution combinations use their declared obligations rather than the task label or autonomous mode, including summary and verified external-baseline inputs; historical run adoption remains with its original owner.
- `create_research_task` and all new structured CLI tasks share one creation path for sources, code, analysis and reports. Retire duplicate CLI admission lists and old-controller fallback; domain owners compute omitted limits while explicit zero remains zero. Source reading need not force scientific design, and code outputs can accompany summary or measurements. Deferred work and injected services retain the original task/ledger. Explicit compatibility APIs and historical continuation remain; this is not a version freeze.
- Consolidate `research-brief` into the structured summary entry, retaining its CLI inputs and historical continuation; retire its app-only request/result wrapper. Fixed multi-condition measurements share one verified environment preparation instead of falling back to a second public controller. Explicit budgets and original ledgers remain authoritative.
- Declared or accepted-design measurements can produce and revise a report without inventing a code change. Reports consume actual measurements and matching receipt-bound analysis, including paired/candidate-only summaries; historical composition bindings stay unchanged. Caller action sets use the task attempt allowance instead of an unrelated 32-action ceiling.
- Code generation uses observed package metadata and explicit task requirements, not a fixed library catalog, keyword-selected substitutes or guessed experiment budgets. Uninspected target interpreters remain unknown; observed GPU availability is not execution permission. Saved plans retain their original fields.
- CodeTask planning and bounded repair retain declared new-file targets without fabricating source snippets or requiring a reproduction task label. Missing required files block validation before starting a checker; explicit files remain hash-bound through recovery and delivery.
- Code, preparation and measurements share one task. Copied/sparse greenfield sources can retain an unchanged baseline before generation; missing or failed required measurements block code work. Ordinary benchmarks may use the same command in separate validator and measurement processes; strict reproduction keeps its distinct checker. Feedback retains source lineage, completed preparation and the original ledger. Candidate-only results do not invent a control. Historical sessions, baseline reuse and research-led design retain their supported behavior.

## 2026-10-15

- Structured scientific execution shares backend and attempt-bound budget services across measurement and revision paths; explicit retries also require finite process budgets. Consolidate report source identities and retire unused duplicate work-plan context while preserving saved records.
- Sync and streamed SDK failures share redacted transport-stage and cause diagnostics. Explicitly confirmed interrupted native tools restore as failed observations without replay or releasing unknown usage.
- Directory-based writing and inspection now read relevant file contents and continuations before selecting evidence windows, with shared budgets, version checks and historical receipt compatibility.
- Verification-only `review_document` requests can explicitly include a final delivery. Successful inspection commits through the existing terminal owner without another model decision; unresolved findings remain partial, and changed artifacts or failed reviews cannot be delivered.
- Scoped `start` repairs share the native session and CodeTask execution owner, retaining explicit approval, the validator, candidate versions and the original ledger. Unverified or changed candidates cannot be delivered as completed repairs.
- Planning shares source preparation and completed-response correction; cached source windows respect the caller's limit. Independent manuscript reviews may correct one complete but invalid-format response, never an unknown or unfinished request.
- PDF exports preserve spaces in inline commands and quoted paths while retaining safe escaping and long-token wrapping.
- New structured reports select and validate their writing method in the writing owner before creating a session; explicit sectional controls and historical checkpoints retain their original behavior.
- Registered project revisions use the native task while preserving patch budgets and the checker. Current verified native CodeTask projects can also be reused; original tasks, records and ledgers stay unchanged.
- Greenfield planning no longer derives module counts from resource ceilings. Offline generation keeps an explicit unfinished development scaffold instead of keyword-selected placeholder modules; saved plans are unchanged.
- Research CodeTask configuration retains workspace filters, file-size limits and source-venv selection through preparation and reload. Candidate feedback keeps the resolved interpreter and rejects lossy source copies instead of silently dropping changes.
- Technical code/report requests for existing or empty greenfield projects use the native owner without a second research plan. Generation and feedback retain scope, budgets and whole-project/API checks; reports use actual implementation evidence and saved Writer methods, with current-manuscript delivery checks. Task output caps survive routing; scientific, scaffold and historical contracts retain their owner.
- Optional `connect_retry_attempts` increases attempts only for verified pre-dispatch connection failures, without expanding uncertain-response replay or changing saved budgets.

## 2026-10-14

- Share whole-article drafting, independent inspection and bounded candidate corrections in the writing owner. Zero rounds inspect without rewriting; positive rounds adopt only complete independently checked candidates. Original responses and historical sectional/checking contracts remain recoverable.
- Consolidate equivalent review/checkpoint tests while retaining rejected opinions, unknown usage and candidate-adoption protections.

## 2026-10-13

- Centralize attempt result commits and research continuation decisions; native recovery asks domain owners instead of inspecting tool-specific receipt layouts.
- Code edits share atomic writes and verified rollback; CodeTask owns authorized technical verification and repair. Failed restoration or changed protected assets stop automatic correction. Execution consumes the original process record without rebuilding timeout results through exceptions.
- Report evidence joins bind comparisons and implementation history to the measured revision. Retire unused persistent research-index production and example settings; canonical source retrieval and historical cleanup remain.
- Whole-article writing enforces fixed section order and citation ceilings without switching to the sectional runtime; rejected responses and historical writing contracts remain intact.
- Project copies can include a portable ZIP with the same reported exclusions.
- Model inspection reads the current directory's `.env`, matching task startup.
- Markdown exports preserve authored figure captions instead of replacing them with stale metadata.
- Offline code generation produces a development scaffold and actionable unfinished-runner errors, without fabricated measurement scores.
- Reorganize bilingual documentation into getting started, task guides and references; add real figure/report showcases with provenance, and condense changelogs while retaining dates and migration notes.

## 2026-10-12

- New code projects use one architecture planning step instead of four mandatory stages and planning review. `tool_agent` is a deprecated alias for `compact`; unfinished historical plans migrate without resetting their budget.
- New structured reports use whole-article drafting; explicit section/review controls and historical checkpoints retain their method.
- Writing can combine explicit source files with delegated selection from material directories.
- ACM exports rebuild without manual bibliography repair, preserving supplied metadata and citations introduced by figure captions.
- Failed native decisions can explicitly switch to a compatible named Chat connection using `--retry-model --model profile:NAME` or `route:NAME`. Ordinary resume keeps its saved connection.
- Native continuation can authorize more resources after closed calls with finite retained charges; unresolved calls or side effects still block authorization.
- Authorized final processes can deliver outputs on success, and Python commands use the selected task environment.

## 2026-10-11

- Add an optional `writing` route for focused native writing, sharing the task budget. Native work requires Chat; composition also supports Responses.
- Native composition drafts a whole article in one request and creates a new version on feedback. This does not add automatic factual review.
- Publication exports include the editable project, figures and code attachments, with optional PDF page previews.
- Code preparation can start from a goal or existing project without a fixed entry filename or preselected file list.
- Native tasks retain working plans and useful source/execution context through history compaction; omitted records remain readable.
- Add `copy_project` for editable project copies, without installation or execution.
- Native resume supports explicit remaining-resource authorization and `--retry-model` for terminated failed decisions. Async image operations share a cancellable deadline and never resubmit an accepted task.

## 2026-10-10

- Bare `start` now asks for a natural-language task; use `--guided` for structured setup. Existing structured commands remain available.
- LiteLLM moves to the optional `litellm` extra; default SDK connections do not require it.
- Native `focus_work` can use the code route within the same task. Continuation can explicitly add materials/access or use a supplied Python environment.
- Add native table analysis and experimental article composition from supplied files or retained passages; supplied results remain unverified evidence.
- Native tools support authorized absolute paths, bounded search and atomic edits across multiple matching spans.
- Final writes/exports can explicitly deliver project outputs without another model turn; failed publication preserves the prior project.
- Raising a request ceiling no longer reduces retained context. New tasks preserve model identity on resume, and uncertain uncapped Chat streams stop without automatic replay.

## 2026-10-09

- Guided setup displays named connections and their streaming, timeout and credential status.
- Bug repair can use both output streams, request missing source context and report saved validation results without repeating execution.
- Search stops calls to a rate-limited provider for the batch and continues with caches/other providers. Follow-ups prioritize unanswered questions before acquiring new sources.
- Optional Tavily `web` discovery and HTML/text extraction require `TAVILY_API_KEY`; PDF acquisition retains its separate permissions.
- Reusing reports preserves original sources and citation identities while keeping old prose separate from evidence.
- Reproduction setup requires an explicit compatible interpreter when project requirements exclude the current Python. Result attachments no longer have an eight-file ceiling.
- Joint revision continues from the latest complete candidate and pauses if inspection cannot finish. Authorized edits can create helper files; ACM exports accept self-contained PNG/JPEG images inside SVG.

## 2026-10-08

- Saved tasks can tune timeout, output limits and retries while retaining model/endpoint identity. Unchanged completed reading results survive batch failures.
- Scripted analysis supports table-only outputs, multiple named figures and helper modules in portable packages.
- Reports and portable analyses remain reusable after their old code workspace is unavailable; project editing still requires a valid workspace.
- Linked-source acquisition supports explicit source-host proxies/trusted CAs and bounded redirects. Improve passage retrieval, source identity and full-text allocation.
- Guided repair reserves validation capacity and pauses on failed checks. Normal edits can span up to four authorized files within the existing total size limit.
- Experimental automatic drafting uses joint drafts up to 2,000 words and section checkpoints for longer/unsized plans; guided reports remain joint by default.
- Report feedback preserves citation keys and source bundles. ACM exports retain vector figures and fit tall images to the page; document extraction records malformed Unicode limitations.

## 2026-10-07

- Add `results` and `start --from-session --reuse` for writing from registered outputs without rerunning them; `--reuse code_project` continues a validated project in a new isolated task.
- Add `image` generation/reference editing and `image-review` through separate named connections. Completed requests are reusable; visual feedback does not automatically edit images.
- Images support synchronous `openai_images` and explicit `cctq_images_async` polling/download without resubmission.
- Add `--scripted` goal-driven analysis and `start --kind figure` for editable method diagrams without dummy data.
- Confirmed reproduction setup can acquire papers, public project ZIPs and single-file data. Default bounds are 3 assets, 20 MiB per download and 80 MiB/5,000 expanded ZIP entries; acquisition runs no project code.
- Surveys can perform one bounded gap-driven follow-up, including source-linked documents and publication-year constraints.
- Named TOML profiles support text/code routing, `simple-ar models`, optional HTTP/2 and `proxy_env`. Streaming preserves completed content despite a missing usage tail while retaining unknown interrupted usage.

## 2026-10-06

- Reports show unresolved findings for the adopted draft and enforce measured hard length ranges during revision.
- Guided compact reports default to joint drafting/document review, with genre guidance and explicit sample bases for data comparisons.
- Reproduction can run a configured short check before measurement; failure or timeout stops the experiment.
- Paired experiment figures use Matplotlib and provide SVG/PDF/PNG variants. Accepted plans select inline figures while retaining complete linked packages.
- Source lookups retain supplied reads and relevant method/condition passages; fix document headings misclassified as bibliography or table content.
- Code model concerns remain advisory, while definite scope/interface/validation failures still block. Improve Python API checks and patch context from imports/callers.
- Direct-material report work avoids redundant planning calls, and renamed or translated report headings retain their measurement evidence.

## 2026-10-05

- `start --kind bug_fix --project-python PATH` selects an existing interpreter without creating an environment or installing dependencies.
- Data analysis can add writing with `--with-report`; analysis-only remains API-free.
- Matplotlib figures provide editable-text SVG, vector PDF and PNG, preserving missing-value gaps and paired comparisons.
- Local-material report tasks can write directly from originals without mandatory intermediate notes or synthesis.
- Code planning, repair and review share targeted source context; reading a collaborator file does not authorize editing it.
- Guided reproduction accepts `--output-files` for named invocation outputs, without scanning directories or guessing attachments from stdout.
- Setup preserves explicit choices and leaves optional unknowns unset. Declared project data is copied/protected in the workspace; external inputs stay in place.

## 2026-10-04

- Add optional `start --chat` clarification and `--resume-setup` for saved setup conversations, separate from execution recovery.
- `project-info` exposes instructions/dependencies/entry candidates; confirmed reproduction can prepare a task venv and explicitly install a project.
- Add paired differences/standard errors, min–max box plots, matrix heatmaps and descriptive Pearson correlation. Outputs imply neither significance nor causality.
- `report.review_scope = "document"` enables whole-document review; `draft_scope = "document"` supports joint drafting with the full source strategy.
- Adaptive plans connect claims/evidence/figures to stable sections and save accepted outlines before drafting.
- Omitted `research.max_pdf_pages` extracts all PDF pages instead of stopping at 20; explicit limits and extraction gaps remain visible.
- Missing bibliography fields can be completed from saved front matter without overwriting supplied values. Code context prioritizes named definitions and actual failure locations.

## 2026-10-03

- Independent report review uses the original request, adopted prose and primary passages rather than repeating drafting conclusions.
- Experiment reports offer `data_tables = "linked"|"full"` for linked records or additional summary tables; ACM exports include the registered evidence package.
- Candidate verification/final audit enforce complete-document length requirements, including protected attachments.
- Review can select scalar evidence directly; quotations still require the correct source and unchanged words.
- Recovery preserves completed reads and unresolved findings. A correction closes only its own issues, and superseded-draft notes do not become current evidence.
- JSON parsing preserves valid escapes and rejects broken structures; ACM text wrapping preserves numerical content and link targets.

## 2026-10-02

- Planning, writing and review receive the full saved task. Guided material writing enables `report.outline_strategy = "adaptive"`.
- `execution.output_files` registers selected files under `SIMPLE_AR_OUTPUT_DIR`; missing attachments remain distinct from execution success.
- Data reports retain copied inputs/recomputed results; `report.data_tables = "linked"|"full"` controls linked records versus additional row tables.
- Independent manuscript inspection is separate from verification of old findings; verification requests seek evidence before rewriting.
- `analysis.series_layout = "shared"` offers common axes/legends, preserving missing gaps and point limits without normalization or sampling.
- Incomplete streams are not adopted, and seed lists require explicit command bindings to expand execution.
- Artifact previews/search respect size limits, and cleanup preserves source/recovery records.

## 2026-10-01

- Add a numbered `start` menu for surveys, bounded repair, prepared reproduction, material writing and descriptive data analysis.
- Model-free table analysis delivers input copies, statistics, editable plots and rebuild instructions; packages can feed later writing.
- Material writing defaults to `material_report`, retaining explicit templates and saved choices.
- Reading notes preserve claim conditions with a bounded original-text follow-up. Reports retain unresolved required work even for single sections.
- Bibliography exposes metadata conflicts; Markdown assembly preserves subheadings/fenced code and removes duplicate labels.
- **Entrypoint migration:** console scripts resolve `simple_ar.cli.main:main`. Python callers should import from `simple_ar.cli.main`; rebuild/reinstall after this change.

## 2026-09-30

- Standalone material-writing/descriptive-data tasks reuse research sessions without fabricated research prerequisites.
- Guided prepared reproduction saves explicit project/evaluation/execution conditions; reports distinguish recorded execution from supplied assertions.

## 2026-09-29

- Research design/CodeTask can request bounded source reads before editing; missing future measurements alone do not block a ready design, and repeated abstention remains visible.
- Reports retain accepted-plan measurement history, including failed follow-ups; technical repair/retest preserves implementation lineage and cumulative usage.

## 2026-09-28

- Add bounded cross-document report review with recoverable findings; audit distinguishes unresolved factual issues from session completion, and rejected corrections are not adopted.
- Feasibility uses precise source evidence/bounded reads rather than treating missing context as proof of impossibility.

## 2026-09-27

- Preserve accepted routes, declared reading limits and the distinction between preparation and execution authorization.
- Interrupted/config-free continuation restores saved inputs without resetting usage or silently switching model-backed work offline.
- Preserve external virtualenv paths and follow-up implementation/protocol lineage. Provider failure stops queued calls; concurrency and compatible-provider thinking settings are configurable.

## 2026-09-26

- Plans enforce configured process authorization: research actions wait for accepted design, and survey/unconfigured process actions are rejected. Design clarification can inspect source/evidence and reselect an unfixed candidate without changing comparison conditions.
- CodeTask TOML supports opt-in `{config_dir}` paths and required-path checks. Task assets/interpreters belong in task TOML; `.env` remains global connection settings. Request construction does not launch/probe an interpreter.
- Baseline reuse compares protocol conditions independently of hypothesis/candidate wording. Explicit revisions recheck assets, retaining valid unchanged measurements; fixed-command seeds and external interpreter settings survive design/preparation.
- Reports show declared key metrics with detailed measurement links and distinguish derived deltas from measurements.
- Reorganize both READMEs around tasks/quick starts/results/continuation; keep four self-contained examples (survey, continual learning, digits, multifile review), with regression assets in fixtures and offline smoke in scripts.
- Explicit continuation retries a settled blocked step while preserving history, measurements and accounting; interrupted-result recovery remains separate.

## 2026-09-25

- Design gaps can return to bounded clarification and a fresh isolated CodeTask workspace, retaining frozen inputs/valid baselines. A baseline without its own cwd uses the prepared workspace.
- Empty edit proposals can request one bounded source expansion without enlarging edit permissions.
- Carriage-return progress uses transient Rich updates; ordinary/raw logs remain intact and redirected output omits frames.
- Invalid model-selected task plans receive one correction instead of silent fallback. Normalize `summary` to `summarize`; preparation settings no longer leak into implementation parameters.
- Saved decision replies bind exact input/execution/report revisions; conflicting replay is rejected, and report/reanalysis cannot bypass pending decisions.

## 2026-09-24

- Separate goal judgments from execution status; automatic delivery uses concise analysis for unmet/uncertain goals and reproduction structure for reproduction tasks.
- Add `assisted`, `checkpoints` (default) and `autonomous` interaction policies with persisted accept/reject/revise decisions. Required facts/permissions always pause before downstream work.
- New research sessions default to uncapped request/total-token usage; optional caps and independent process/iteration/attempt limits remain. Fix TOML `research.max_iterations` mapping.
- Explicit goal/output/material/execution revisions preserve history and reuse measurements only when command/schema/protocol/preparation/protected assets match.
- Idempotent continuation authorization adds prospective resource allowances and attempt/no-progress capacity without resetting consumption or resolving unknown usage; authorization alone does not reopen completed sessions.
- `research-report --refresh` rebuilds writing/review/audit from retained analysis, without reanalysis or measurement. Recovery respects saved limits/settings and accepted-plan execution conditions.

## 2026-09-23

- Add `research-session --session-root PATH --reanalyze` to reconsider saved measurements without rerunning them or implicitly requesting a report.
- Keep original preparation refs separate from revision workspaces; passed preparation is recognized from its completed attempt.
- Count edit correction only after a new proposal returns; stale exact-match failures permit one regenerated proposal before stopping.
- Analysis uses accepted conditions and one bounded correction for unusable follow-up advice. Fixed commands forbid unbound seed supplements, not authorized candidate revisions.
- Same-session passed baseline reuse without asset snapshots is marked unverified integrity; external reuse still requires snapshots.

## 2026-09-22

- CodeTask model-edit failures remain execution failures rather than offline empty proposals; explicit offline mode remains available.
- Analysis receives the accepted protocol's seed-extension facts and cannot invent seed mechanisms or derive seeds from iteration numbers.

## 2026-09-21

- `research.materials_only` supports supplied documents without fabricated search artifacts. Plans enforce configured protocol boundaries and dispatch from persisted capability results rather than a fixed stage list.
- Summaries become explicit plan actions, retaining `outputs/research_summary.*` compatibility copies and the stable CLI `summary: <path>` line.
- Add bounded bug repair through isolated CodeTask and short `patched` validation, without fabricated design/literature/baseline steps.
- Planning inherits the connection's output cap; design prompts specify protocol types/seed-pair exclusivity. Optional `SIMPLE_AR_LLM_STREAM=true` enables Chat streaming; Responses stays non-streamed.
- Baseline `run`/`skip`/`reuse` decisions are explicit and check commands, schema, conditions, lineage and protected assets. Imported CodeTask `auto` remains undecided for design; repeated measurements/literature baseline names do not imply an extra control run.
- Explicit seed protocols can support one bounded `supplement_baseline -> supplement_candidate -> reanalysis` round, binding current implementation/measurement refs and preventing repeated seeds. Original-baseline and current-candidate workspace choices retain their lineage.
- Document the V2.8 prepared-project milestone and V2.9 development scope without claiming frozen-version or paper-quality acceptance; historical runs included repairs/recovery.

## 2026-09-17

- Reports share per-run `P1`, `P2`, … citation keys across Writer/tools/assembly.
- Reviewer `revision_instructions` reach both normal and schema-recovery Writer prompts.

## 2026-09-15

- Reports retain initial patches plus repair deltas and distinguish declared hardware/runtime from observed execution.
- Paired measurement figures are enabled by default, selecting at most four metrics; `[report.figures] enabled = false` or `mode = "off"` disables them. Evidence-linked negative outcomes no longer trigger unsupported-claim warnings.
- Optional failed/invalid idea comparison can use a recorded readiness fallback only when a ready candidate exists; explicit continuation can retry comparison without replaying completed research.
- `research-report --refresh` reanalyzes saved measurements and adds reports without retraining/deleting drafts. Model-backed analysis distinguishes candidate comparisons from causal ablations and does not infer support from mixed/unfavorable metrics.
- Reports prioritize design sources and preserve reading evidence/link limitations. Research TOML can select a candidate idea.
- Rich CLI relays search/read/CodeTask/experiment/Writer/Reviewer progress and log locations; redirected output stays static.
- Explicit per-call output caps take precedence over reasoning-output fallback settings.

## 2026-09-14

- Provider attempts default to 180 seconds; `SIMPLE_AR_LLM_TIMEOUT_SEC=0`/`off`/`none` explicitly disables timeout. Output tokens remain uncapped unless configured.
- Analysis receives selected design or prepared execution protocol, preserving hypothesis, metric/evidence refs and directions; proposed environments are not verified preparation.
- Reports use paper-shaped experiment sections and compact aggregate/seed summaries, retaining full measurements. Review can revise minor citation/metric/unsupported-claim findings.
- `max_section_tokens = 0` removes the default section cap; compatible Chat reasoning-effort settings are supported, and reasoning-only replies get actionable diagnostics.
- Research TOML forwards `[report.figures]`, full-text/PDF controls, paired commands and protected protocols; completed resume does not rerun the matrix.
- Missing selected contracts stop before CodeTask preparation. Add a Mammoth/CIFAR-100 diagnostic adapter with task-level provenance, without claiming full research-to-paper acceptance.

## 2026-09-13

- `research-session --config` supports explicit overrides, file-relative paths, model/output limits and budgets; `--session-root` resumes saved evidence/usage. Workspace `auto` copies uncommitted source and honors protected paths.
- Additional resource authorization preserves unknown historical use and does not replenish on replay. Closed-attempt reservations remain unknown rather than refunded.
- Reports receive complete patch/repair/metric context without the twelve-metric cutoff; valid reviewed rewrites and minor factual corrections stay within existing limits. Failed/fallback reviews do not clear unresolved findings; drafts survive Reviewer failure.
- Remove prose-number whitelists and blanket non-ASCII identifier rejection. Planning concerns/resource-loop observations remain advisory; syntax/interface/scope checks still apply. Retired-review refresh does not rerun experiments.
- Compact/multistep plans agree on entrypoints, accept valid single-file layouts and reject empty plans unless fallback was explicitly enabled. Remove name-based label-leakage blocking; static checks do not certify semantic integrity.
- Fix task exclusion parsing, candidate motivation refs, edit-budget versus filesystem-error reporting and cached-review gates. Checkpoint identity follows template/criteria contents rather than installation paths.
- Consolidate implementation through validation and format/transport retry handling, preserving explicit approvals and failures.

## 2026-09-12

- **CLI migration:** retire eight-stage `run`/`resume`, `research-experiment` and segmented `research-code-task` creation. Use `research-session`, `research-session --code-task-config` or standalone `code-task`; legacy flags/`--synthesis-file` are not translated. `research-brief` shares the canonical lifecycle; use its printed synthesis path.
- **History/config/API migration:** v1 sessions are read-only; `research-session-migrate` creates a successor with selected small evidence, mappings/skips and no imported historical budget. `research-session-continue` uses canonical retry and `research-report` accepts canonical sessions only. Replace `ResearchSessionRequest`/`run_research_session` with `research_application.create_session`, and `SessionController.execute()` with `execute_attempt()`. Remove unused setup hooks and `execute.ablation.repair_context`/contract-truncation/repair-memory ablations; unsupported fields fail validation. SurveyBench retires `run-topic`/`resume-latest` in favor of explicit export.
- **Dependency and execution defaults:** scikit-learn moves to the `examples` extra (`uv run --extra examples ...`). Ordinary CodeTask uses one approved patch plan; explicit work-plan/batch workflows remain. Omitting both `--command` and `--code-task-config` supports literature-only summaries/reports without process budgets. Packaged report templates work outside the checkout.
- Canonical execution requires explicit commands and finite process budgets, with shared accounting/output capture/process-tree cleanup. `execution.code_task.code_root` prepares existing projects; `max_repairs` explicitly bounds technical repair/retest (default off). Paired execution measures all baselines before one implementation, retains failed/missing seeds and versions, and uses invocation-specific `SIMPLE_AR_OUTPUT_DIR`. Protected-asset hashes and protocol/schema identities gate comparisons; historical results are `legacy_unverified`.
- Reports checkpoint writing/review before assembly/audit, retain implementation evidence and distinguish declared conditions, observed metrics and derived statistics. Citation cleanup records affected claims; metric audits check source/value/unit/condition, leaving prose semantics `semantic_unchecked`. Warnings allow delivery, failed audits block it.
- Remove guessed repairs that rename modules, invent aliases/entrypoints/presets/resource implementations, erase APIs or manufacture fixed metrics. Model failures remain failures; authorized repair shares syntax/API validation and rollback, preserves original failure evidence and never treats valid low scores as technical failure.
- Consolidate retired pipeline/session/report layers into the canonical application and read-only history tools. Add bounded CSV text-baseline preparation, paired descriptive statistics, explicit experiment recovery/revision snapshots and focused check groups; examples expose separate response caps/deterministic planning without implicitly installing or downloading project dependencies.

## 2026-09-11

- Add shared persistent `BudgetLedger` accounting for reservations, observed/estimated usage, unknown consumption and idempotent settlement; explicit per-call output caps are sent and validated.
- Normalize text, Markdown/TXT and TOML metadata into versioned briefs/role-aware assets, with visible missing/unsupported-input diagnostics.
- Add reloadable application research actions, revision/pause/completion state, snapshots, work-plan/readiness views and single-writer session locking; later code/experiment/report requests initially stop at a summary boundary.
- Evidence queries retain document identity/revision, exact locations, extraction status and real neighboring text; dangling refs fail.
- Add bounded candidate readiness assessment with evidence gaps/risks, without claiming novelty or executing code.
- Fix stale session writes and recovery after completed attempts, retaining saved limits and conservative timeout accounting.

## 2026-09-06

- Clarify `research-session` as the formal mainline; diagnostic capability commands and temporary `run/resume` compatibility have separate scope.
- Share canonical Search/Read/Synthesis with compatibility consumers; `SearchRequest.stop_after_papers` bounds search and expanded queries reach execution.
- Report inputs/appendices preserve baseline/patched comparisons, deltas, resource changes and all recorded metrics, including nested artifact refs.
- Citation assembly carries selected metadata into `References`, `references.bib` and `citation_map.json`; audit reads the body separately. Equivalent decimals/scientific notation/thousands separators no longer cause numeric mismatches; unused unselected papers are informational.
- Synthesis restores only unique shortened chunk IDs, rejecting ambiguous/invented refs. Failed repairs preserve initial benchmark evidence.
- Record the prepared tiny-MLP V2.8 research-to-report milestone; its single-direction scope and non-frozen historical execution do not certify general paper quality.

## 2026-09-05

- `research-session` supports explicitly enabled bounded model screening/reranking and structured reading notes; deterministic provenance checks and offline mode remain.
- Reading handoffs preserve screening decisions, notes and source refs for synthesis.
- Add local/Linux research-to-report examples and document online limits.

## 2026-09-02

- Canonical `research-session` shares core/research/experiment/report boundaries; the monolithic pipeline becomes frozen compatibility code.
- Remove redundant planning/decision/tool/service layers while retaining explicit entrypoint/artifact compatibility.
- Align workflow/configuration/development guides with the slimmer structure.

## 2026-09-01

- Synthesis accepts validated bounded model candidate lists and narrowly normalizes optional scalar-list fields.
- Design/candidate selection prioritizes readiness and carries the selected idea's own baseline hints/outcome; explicit selection remains supported.
- Passed selected CodeTask candidates can continue with `--with-report`; interrupted candidate summaries remain inspectable.
- `simple-ar status` shows saved research attempts/budgets/decisions and continuation hints without rerunning work.
- `research-brief`/`research-session --cache-dir` reuse downloaded full text across sessions; PDF reuse performs a light header check.

## 2026-08-31

- `research-session --code-task-config` uses the existing project CodeTask backend for its experiment attempt.
- Read-only transition recommendations distinguish report-ready results from caller-owned repair/redesign.
- Add `research-session-continue` for one explicit recovery experiment, preserving failed parents and research evidence.

## 2026-08-30

- Add `research-report` and `research-session --with-report` for appended writing/review/audit without repeating research/experiments; preflight prevents invalid continuations from spending calls.
- Design can select an existing evidence-grounded synthesis idea with an optional model; `--model`/injected clients support planning, synthesis and analysis. Requested model analysis without a client fails visibly.
- Add bounded `research-code-task` candidate runs and passed single-candidate `--with-report`, with read-only saved-result restoration.
- Iteration policies constrain caller-proposed transitions; `parent_attempt_id` supports explicit branches and lineage without automatic scheduling.
- Handoffs preserve capability diagnostics/failed execution evidence and resolve relative session roots correctly.

## 2026-08-29

- `responses`/`chat` retry only their selected API; cross-API fallback requires explicit `auto`. Usage summaries show provider attempts/retries.
- Atomic code writes tolerate bounded transient Windows locks.
- Add explicit capability registration, deterministic planning, typed reading/analysis handoffs and synthesis-to-experiment conversion.
- Comparison requires metric directions and retains execution-status changes; missing evidence remains partial/inconclusive, including missing figures and dangling reading refs.
- Validate next capabilities before creating attempts; transition adapters translate results without scheduling work.

## 2026-08-17

- Online model failures stop after bounded retries by default; offline mode and explicit `[llm].allow_fallback = true` retain deterministic fallback.
- Document evidence-grounded hypothesis/experiment/result/iteration goals as development scope.

## 2026-08-16

- Add opt-in capability registration, declared artifacts, attempt-local storage and bounded sessions.
- Add the offline `examples/capability_package_minimal/` reference and `simple-ar-checks core` group.

## 2026-07-18

- Normalize compatible Chat content blocks/singleton objects and report-body aliases while preserving `draft_markdown`.
- `--report-reviewer llm|disabled` can disable review-guided revisions while retaining evidence audit. SurveyBench exposes `--without-review-guided-revision` and `--reuse-full-run`, writing a variant while restoring source reports.
- SurveyBench standard/thorough generation and documented evaluation use `gpt-4o`; historical `gpt-5.1` development scores are not relabelled.
- Paper reports number sections/subsections, leaving Abstract/References unnumbered; retrieval coverage does not dictate reader headings.
- Adaptive outlines get one invalid-plan correction; fallback retains section source budgets. Long sections get one bounded evidence-preserving completion pass, preserving richer earlier prose and completion instructions.

## 2026-07-12

- ARC batches expose `--planning-review-rounds`, summarize repair/execution/failure counts and add `evidence` export without rerunning experiments.
- SurveyBench mixed summaries prefer `score-thorough/` with `score/` fallback and grouped Outline/Content/Richness tables; `native_command.json` stays beside each score.
- Long-form prompts retain section word/citation/subheading requirements; Abstract/Introduction/Conclusion need no forced subheadings.

## 2026-07-11

- Add `[report.longform]` planning/coverage/visual controls and compact Writer/Reviewer guidance without extra default calls.
- SurveyBench `--thorough` uses separate high-budget configurations/results.
- Migrate `[report.survey]` to `[report.longform]`, retaining the former as an alias. SVGs can use taxonomy/visual plans without benchmark reference surveys.

## 2026-07-09

- `[report.figures]` adds optional deterministic SVGs; `survey_long` can use them without model calls.
- `read_min_shortlist` backfills plausible papers, prioritizing missing required facets.
- Add survey contracts/adaptive outlines/source routing and balanced `cost_profile`; unlimited source batching requires explicit `"thorough"`.
- SurveyBench exports copy relative figure assets and use larger shortlists/adaptive balanced plans.

## 2026-07-08

- Add SurveyBench topic listing, Markdown validation/export, native content/quiz evaluation and grouped JSON/Markdown summaries.
- Bounded topic runs use dedicated benchmark output directories; `HumanSurvey` stays evaluation-only and native judge prompts are unchanged.
- Add `survey_long` and reviewer criteria; optional `--normalize-headings` adapts numbering only.

## 2026-07-05

- Task contracts assign implementation obligations to files and retain coverage/repair evidence; ARC `--include-contract` makes rubric obligations opt-in.
- ARC adds leaf-targeted `arc-native` scoring, `summarize` and completed-run `refresh` variants. Totals include original execution cost, with postprocessing shown separately; `--topic-set all` includes ML17.
- Benchmark artifact scans report wrong output locations; output watchdogs stop obvious floods and feed repair diagnostics. Pipe-mode batch logging enforces timeouts.
- Generation unwraps single fenced `content` and reports concrete file-validation failures.
- Cross-file return-contract checks detect mapping/sequence drift and rerun review after repair. At this date local public/private API alias repair could precede model repair; later cleanup retires it.

## 2026-07-04

- Planning/review distinguish runtime/output placeholders from source files and carry metric/artifact/resource/interface contracts into generation/repair.
- Static resource-risk observations support timeout/flood diagnosis; repeated live warnings are suppressed while full logs remain.
- Entry points must preserve tracebacks when catching broad exceptions; repair rejects unapproved public API signature drift.
- Generation rejects self-reported unresolved defects. At this date non-ASCII identifiers and name-based active-learning leakage checks could block output; September entries retire those rules.

## 2026-07-03

- ARC writes per-topic runtime/API stats and selects code evidence by entrypoint/import graph/task relevance; strict scoring emphasizes number grounding, coverage and verdict/data consistency.
- `retry-unfinished` refreshes completed finalize/score work without reexecution; completed-state detection reads both analysis metadata layouts.
- Result analysis accepts cells/condition summaries/method-size records and metric aliases such as `test_accuracy`/`accuracy`.
- Repair uses failure graphs/logs/validation/history and source error tokens when no traceback path exists; `no_change` is explicit and destructive API rewrites are rejected.
- File snapshots support rollback; benchmark attempts archive logs/results/diagnoses. File plans separate runtime directories/placeholders, and repair schemas spell out required fields.

## 2026-06-30

- Add auditable greenfield planning/generation substeps and targeted planning patch requests.
- Repair reuses prior context; summaries expose blockers, gaps, attempted fixes and continuation guidance.
- Structured `replace_block`/`rewrite_function` actions enforce unique matches, AST boundaries, API diffs and compilation before whole-file fallback.
- Result analysis discovers nested aggregate/metric shapes; successful analysis/scoring omit full prompts, retaining failure diagnostics. Child processes suppress bytecode writes.
- ARC adds `proxy`, `arc-auto` and independent-review `strict` score profiles; evidence plans preserve condition/seed/metric/claim obligations across generation and repair.
- Runtime placeholders/defensive anti-placeholder prose no longer cause false missing-source findings; review checks planned exports, and configured entrypoints stay distinct from profile suggestions.

## 2026-06-28

- `SIMPLE_AR_LLM_API` defaults to `responses`, with explicit `chat` for compatible gateways. A transport-probe script compares API/backend behavior; temporary cross-API recovery at this date is superseded by August's explicit-mode policy.
- Compact per-file context/output budgets reduce oversized generation requests; review uses bounded clusters with `review_index.json`/`review_clusters.json`, including existing-project patches.
- Planning normalizes project-root prefixes and checks structural blockers, preserving other risks. At this date unresolved planning-review blockers can stop generation.
- File/line budgets fail visibly rather than truncating; summaries refresh after reruns and review excludes dependency/cache/build directories.
- Evidence-backed missing deliverable/schema/trust findings can block while ordinary model review remains advisory.

## 2026-06-27

- Add staged greenfield `tool_agent` planning with `--planning-mode compact`/`[execute].planning_mode` alternative. `planning_review_rounds` controls bounded review (default 2); October retires mandatory stages.
- `SIMPLE_AR_JSON_RESPONSE_FORMAT` supports `off` (default), `auto` and `json_object`; `SIMPLE_AR_LLM_API` selects Responses/Chat.
- `[models.code_task]` routes planner/writer/reviewer/editor/repair roles. Generation uses compact contracts, dependency advice, prior APIs and shared result schemas, preserving multiline requirements and CPU-only constraints.
- Planning/generation stop after bounded retries unless offline or `[execute].allow_planning_fallback = true`. Stage `llm_retry_attempts` defaults to 3; ARC prepared configs use 4 and accept `--llm-retry-attempts N`.
- Review rejects hollow metrics/stub execution and requires implementation fixes. Historical scaffold fallback is explicit rather than mixed into model runs.

## 2026-06-26

- Repair carries prior attempts/context across execute runs and explains why a repeated failure survived.
- Repeated ineffective quick patches are skipped in favor of bounded broader diagnosis.

## 2026-06-25

- Add `src/simple_ar/result_analysis/` for normalized result bundles, metric/issues summaries and optional model analysis.
- Runtime repair first diagnoses root cause/target files using logs, APIs, task/dependency/result contracts.
- Data/source/field failures include configuration and producer/consumer context rather than only entrypoints.

## 2026-06-24

- Reject apparent benchmark success with no condition evidence and all-zero non-resource metrics.
- Repair preserves runtime failures rather than swallowing them into zero-valued output.
- Diagnosis prioritizes failed stderr and actual project roles over fixed filenames/static warnings.

## 2026-06-23

- Dependency advice scans the current environment and shows task-relevant packages without treating the catalog as a whitelist.
- Bounded review/runtime regeneration refreshes file/review metadata, including partial repairs, and checks compilation before reruns.
- LiteLLM retry backoff is configurable through `SIMPLE_AR_LLM_RETRY_ATTEMPTS`, `SIMPLE_AR_LLM_RETRY_BASE_DELAY_SEC` and `SIMPLE_AR_LLM_RETRY_MAX_DELAY_SEC`.
- ARC `benchmark.metric_directions` uses declared objectives plus `runtime_sec = "resource"`; structural completeness counts are not universal objectives.

## 2026-06-22

- Parse both `name: value` and `METRIC name=value`; generated entrypoints omit descriptive nonnumeric fields from metric printing.
- Fix project-root context for worktree/monorepo subdirectories and propagate embedded large-edit approval.
- Report retry/recovery is section-local rather than degrading the entire document after one malformed section.
- Preserve greenfield entrypoints within file budgets; external-agent ingestion excludes caches/metadata/review notes from deliverable counts and still validates candidates.

## 2026-06-18

- `code-task init --kind greenfield` needs no code root, creates an `empty` workspace and writes `code_task/workspace/generated_project/`.
- Add compact code-task memory/edit/review/repair indexes and automatic older-event compaction; canonical logs/patches/results remain authoritative.
- Resource probes/decisions and dependency advice inform generation without automatic installation.
- Add read-only memory/file/search/symbol/related-file/recent-edit tools.
- `[implementation]` can hand greenfield work to `fake`, `local_llm`, `codex`, `claude_code`, `opencode` or `external_cli`; snapshots/hashes validate returned candidates and an empty handoff gets one bounded retry.
- Standalone/embedded greenfield work shares generation/review/validation/run paths and task memory. Reserved `delegated_workspace` records a dry-run then fails explicitly; add a larger ML-suite example.

## 2026-06-14

- Add a permissioned common tool registry/trace/schema boundary and `simple-ar tools schema`, `tools call`, `tools serve-mcp` (stdio read-only experiment tools).
- Add workspace-scoped external-agent handoff/ingestion, backend wrappers and captured execution diagnostics; returned files remain untrusted until validation.
- `[implementation].agent_mode` supports `model`/`handoff`; `delegated_workspace` is reserved and fails. Enabled `external_agent` can launch backends; default invocation planning remains non-executing.
- `agent_model` is optional; empty examples use account defaults. Windows command shims are resolved and Codex uses an absolute handoff root/`--skip-git-repo-check`.
- Reruns archive stale handoffs in ignored cache; `clean --shared-cache` includes these transcripts. Greenfield ingestion requires nonempty `generated_files/`.

## 2026-06-13

- Add `diagnosis.json/.md`, `read_experiment_diagnosis` and diagnosis-aware failure inspection, combining guard/review/metric/log evidence.
- Reports and repair share diagnosis context; stage summaries show actual result/log artifacts.
- Fix schema repair to edit the actual generated `main.py`; medium-light examples/plans use meaningful modules and larger budgets.

## 2026-06-12

- Add unified historical pipeline sections `[task]`, `[implementation]`, `[execution]`, `[resource]`, `[evaluation]`, `[generation]`, normalized with legacy CodeTask compatibility.
- Design emits experiment/result/resource/dependency/domain contracts; failed contract validation stops generation. Add bounded greenfield implementation and read-only experiment tools.
- Canonical results retain legacy `metrics`/`returncode`/`timed_out`, comparisons and timeout/exit/missing/NaN/Inf guards.
- Embedded patched benchmarks validate before reporting; bounded greenfield/CodeTask repair retains evidence and resource/review/guard signals.
- Stage reruns archive prior reviewed outputs unless `--overwrite-stage-artifacts` or `[run].overwrite_stage_artifacts = true`.
- Generated-project review preserves failed model projects by default; `[generation].allow_fallback_scaffold` explicitly enables historical scaffold fallback. Task-file excerpts reach generation.

## 2026-06-05

- Add templated bounded Writer/Reviewer/revision, source backtracking, report memory and `[report.audit]` with `report_audit.json`.
- Report rerun policies support `overwrite`, `archive` and `variant`; model drafting shares one review path and records fallback.
- Embedded reports retain deterministic baseline/patched evidence; embedded first batches stay small.
- `code-task execute` runs to real review gates; `--interactive` exposes primitive debugging and `--yes` auto-approves gates. Planning failure stops unless `--allow-planning-fallback` is explicit.
- Short citation keys and configurable `max_section_sources` improve source access; `0` exposes all selected paper handles while full-text reads stay bounded.
- Surveys draft evidence-heavy sections before introductory prose; optional `batch_refine` integrates source batches and `review_source_batches = true` checks each batch.
- `clean --shared-cache` covers research/provider caches; examples consolidate maintained report/code/greenfield paths.

## 2026-06-03

- Recognize scholarly download paths without `.pdf`; bounded overfetch helps fill the selected document budget.
- Compact metadata retains source plans and separates retained-paper gaps from unrelated full-text success.
- Use a compact papers → notes → synthesis → contract handoff; older card/evidence diagnostics require `[run].debug_artifacts = true`.
- Reading owns semantic screening/shortlists, using coarse batches then reranking; Rich shows stage purposes.
- Artifact retrieval excludes generated intermediate evidence from original source material.

## 2026-06-02

- Section-aware extraction/chunks and method/dataset/code-link cards improve source provenance and report context.
- `[research.budget].novelty_backend = "local"` provides lexical risk hints, not novelty proof.
- CodeTask `[edit_scope]` allowlists/protected patterns apply through indexing, planning, proposals, repair and application.
- `simple-ar clean RUN_DIR` previews/confirms rebuildable caches/index rows; debug-only tool/governance artifacts remain optional.
- Explicit LLM planning still runs with query expansion off; `[research].max_queries` bounds it. Selection preserves required-facet diversity.
- Evidence packs reference cards/artifacts instead of duplicating text; Rich output clarifies stages/status.

## 2026-05-31

- Add Pydantic/Rich/LiteLLM/pyalex infrastructure; TOML schemas reject malformed types earlier.
- Optional `parser_backend = "unstructured"` records missing-parser failures; `index_backend = "lancedb"|"hybrid_lancedb"` retains portable `chunks.jsonl`.
- SQLite/LanceDB accelerators share `.simple_ar_cache/research_index` by run ID; compact runs retain source documents/index while debug diagnostics are optional.
- State-backed pipeline pointers replace reverse directory lookup; compact metadata stops pointing at removed diagnostics.
- Group research/CodeTask/domain modules by lifecycle; remove broad `simple_ar.pipeline`, `simple_ar.artifacts`, `simple_ar.prompts` facades and redundant `coding` package.

## 2026-05-27

- Failure-safe full-text caches retain fetch failures and allow metadata/abstract-only evidence.
- Saved/local extraction feeds chunks and exposes `fulltext_extraction.json`; local examples enable `use_fulltext = true`.
- Document Markdown/text/basic HTML parsing, best-effort PDF extraction and inactive vector retrieval.

## 2026-05-26

- Add research questions/structured `query_specs`, optional `[research].planner` and bounded facet-driven follow-up/coverage review.
- Add Semantic Scholar between OpenAlex/arXiv, local keyword search and open-access/PDF hints.
- Document stores retain source hashes/cache/extraction state; portable chunks and optional SQLite FTS feed evidence-linked paper/claim cards.
- Full-text manifests record budgets/skips; remote PDF download stays off by default.
- Group planning/traces/review and split CLI syntax from TOML configuration references.

## 2026-05-24

- Add `planning/research_plan.json` with questions, queries, sources, local inputs, cache/index preferences and budgets.
- Run TOML supports `[research]` sources/queries/local_documents/cache/index_backend and `[research.budget]`.
- Search routes through OpenAlex/arXiv/local connectors while retaining explicit fixture/cache compatibility.

## 2026-05-23

- Embedded CodeTask uses repo maps, context, work plans/batches and reviewed edits/validation; reports retain batch/work-plan evidence.
- `[execute].stream_benchmark_output` relays stdout/stderr with `auto`/`line`/`summary` modes, including carriage-return progress.
- Small serial work items can form one bounded batch; large batches retain explicit approval and apply-time budget records.
- Add the medium-review example and task-oriented documentation for copy/worktree/sparse-copy workflows.

## 2026-05-22

- Separate benchmark success from objective `regressed`/`mixed`/`inconclusive` verdicts.
- Select actual implementation work items; manual validate/run and repair application synchronize current state, clearing superseded failures only after passing results.
- Failure analysis recognizes metric floors/timing budgets; TOML plus `code-task execute` becomes the documented main route.
- Add `controlled_patch` backend metadata and reserved `external_agent` invocation planning with conservative permissions; external execution is off by default.

## 2026-05-21

- Enforce normal/large/absolute edit budgets and explicit `--allow-large-edits`.
- `code-task execute --config` reads `[execute]`, `[models.code_task]`, `[budget]` and routes planner/editor/repair.
- Batch targets constrain proposals; protected tests/benchmarks remain read-only and state retains validation/run/repair links.
- Reject over-budget edits and accidental unified-diff fragments in JSON `old`/`new`; `apply-edits` reports readable failures. Reviewed flows can stop at `execute --to-step propose-edits`.

## 2026-05-20

- Add layered repo maps and `code-task map`, `locate`, `context` for bounded editable/read-only context.
- Add `work-plan` and `batch --work-item W1` with attempt/batch records; execute includes these steps unless explicitly offline.
- Planning uses current context packs, and patch application refreshes indexes/maps.
- Add `simple-ar-checks`/`scripts/run_checks.py` grouped developer checks.

## 2026-05-19

- Add `git_worktree` and experimental `sparse_copy` beside default `copy`, with include/exclude patterns and recorded workspace choices.
- `[workspace]`/CLI expose mode and source-venv reuse; setup hooks were recorded only, later removed as non-executing.
- Indexing/edit scope excludes Git/env/credential/venv/cache paths; initialization errors show actionable guidance.

## 2026-05-18

- Embedded `code_task_project` can generate a task file from research/code context.
- `[code_task].task_file` becomes optional for embedded runs; standalone `code-task init` still requires it.

## 2026-05-17

- Add `code-task execute` with plan/proposal review gates and `code-task init --config`.
- Add embedded `code_task_project`, TOML `run/resume --config` and project/task/benchmark/interpreter options; reports append deterministic Code Task Evidence.
- `--primary-metric`/`--metric-direction METRIC=DIRECTION` support comparisons; unknown directions retain deltas without improvement verdicts.
- Tests/benchmarks are protected across proposals/repair/apply. Multiple ordered exact edits are supported; invalid proposals report `patch_apply_failed`.
- Validation-only diagnosis and bounded repair proposals prioritize changed implementation files; summaries/status expose outcomes, repair and comparison guidance.

## 2026-05-16

- Add `code-task probe` and environment reports for OS/Python/tools/GPU/dependency/test signals.
- Add `baseline`, labeled baseline/patched records and conservative comparisons.
- `--env-mode current|external`/`--python` select benchmark interpreters; planning uses saved environment/validation/baseline context.

## 2026-05-14

- Tighten report prompts/checks against toy-demo overclaims and distinguish fixture traceability from real literature evidence.
- Metric-table quality checks apply only when parsed metrics exist.
- Document standalone CodeTask versus embedded demonstration boundaries.

## 2026-05-13

- Reports automatically choose literature-only or experiment structure based on result availability.
- `--report-mode auto|research_only|experiment` explicitly selects historical run/resume report structure.
- Report contracts allow synthesis-to-report without `results.json` and record the selected mode.

## 2026-05-12

- Add `report_quality.json` for citation/metric/runtime/fallback checks and automatic CodeTask summaries after runs/failure analysis.
- Add the experimental embedded `llm_code_task_toy_spam` workflow.
- Patch records retain changed-file hashes instead of full workspace manifests.
- Consolidate public usage/workflow/development guides and remove overlapping CodeTask/artifact/config/extension documents.

## 2026-05-11

- Add `code-task validate` for syntax/static warnings and strict hazards, and `run` for bounded benchmark execution/logs/metrics.
- Add `analyze-failure` and `repair` for diagnosis and unapplied repair proposals.
- Group run/repair artifacts and provide a realistic isolated-workspace example with dedicated usage documentation.

## 2026-05-10

- Add `code-task propose-edits` and `apply-edits` for reviewed JSON old/new replacements.
- Save `patch.diff`, proposed/applied edit records and changed-file status.

## 2026-05-09

- Add `code-task init` for isolated project copies and Python-aware file/symbol indexes.
- Add `plan` and `decide-plan` for reviewable patches and explicit approval/rejection/revision.
- Keep source and metadata under `code_task/workspace` and `code_task/meta`.

## 2026-05-08

- Add `simple-ar inspect`/`search-artifacts`, source-only chunking and optional `--include-operational`.
- Add source plans/activity/evidence records and retrieval snippets for reading/synthesis/reporting.
- Expose `--retrieval-top-k`, `--no-retrieval` and explicit `--allow-fixture-fallback`.
- Improve citation consistency and OpenAlex/arXiv/provider-cache search ordering.

## 2026-05-06

- Introduce the V1 teaching pipeline: plan, search, read, synthesize, design, code, run and report, with file contracts and resumable runs.
- Add OpenAI-compatible calls/progress/usage and `.env` connection/cost settings.
- Add OpenAlex/arXiv metadata, local caches and offline fixtures.
- Add `toy_text_classification`, timeout-bounded subprocess logs/metrics and BibTeX from known metadata.
