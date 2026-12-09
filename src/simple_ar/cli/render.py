"""Terminal rendering helpers for status, inspection, artifact search, and native task results."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from simple_ar.cli.code_task_commands import _print_code_task_status
from simple_ar.core.artifacts import read_json
from simple_ar.core.console import print_line
from simple_ar.retrieval.index import build_artifact_index
from simple_ar.retrieval.search import search_artifacts

_TERMINAL_STOP_REASON = 'Caller requested boundary stop'


def _print_status(run_dir: Path) -> None:
    session_manifest_path = run_dir / "session_manifest.json"
    if session_manifest_path.exists():
        _print_research_session_status(run_dir)
        return

    manifest_path = run_dir / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"Missing manifest.json in {run_dir}")
    manifest = read_json(manifest_path)
    if manifest.get("workflow") == "code_task":
        _print_code_task_status(run_dir, manifest)
        return

    state_path = run_dir / "pipeline_state.json"
    state = read_json(state_path) if state_path.exists() else {}

    print_line(f"Run: {run_dir}")
    print_line(f"Topic: {manifest.get('topic', '')}")
    if state:
        print_line(
            "Pipeline: "
            f"{state.get('status', 'unknown')} "
            f"(last={state.get('last_stage', 'none')}, next={state.get('next_stage', 'none')})"
        )

    print_line("Stages:")
    for item in manifest.get("stages", []):
        marker = _stage_status(item)
        outputs = item.get("outputs", [])
        output_text = ", ".join(str(name) for name in outputs) if isinstance(outputs, list) else ""
        suffix = f" -> {output_text}" if output_text else ""
        print_line(f"- {item['stage_number']:02d} {item['stage']}: {marker}{suffix}")

    report_dir = run_dir / "08-report"
    report_path = report_dir / "report.md"
    report_manifest_path = report_dir / "manifest.json"
    if report_path.exists() or report_manifest_path.exists():
        print_line("Report:")
        if report_path.exists():
            print_line(f"- report.md: {report_path}")
        if report_manifest_path.exists():
            print_line(f"- manifest.json: {report_manifest_path}")


def _print_research_session_status(run_dir: Path) -> None:
    """Print the persisted checkpoint for a capability-oriented session."""

    from simple_ar.core.capabilities import CapabilityRegistry
    from simple_ar.core.session import SessionController

    try:
        controller = SessionController.load(
            run_dir,
            registry=CapabilityRegistry(),
        )
        snapshot = controller.status_snapshot()
        attempts = controller.list_attempts()
    except (FileNotFoundError, KeyError, OSError, TypeError, ValueError) as exc:
        raise SystemExit(f"Could not read research session {run_dir}: {exc}") from exc

    print_line(f"Session: {run_dir}")
    print_line(f"Session ID: {snapshot['session_id']}")
    print_line(f"Topic: {snapshot['topic']}")
    print_line(f"Profile: {snapshot.get('profile') or 'none'}")
    print_line(
        "Status: "
        f"{snapshot['status']} "
        f"(current={snapshot.get('current_attempt') or 'none'}, "
        f"attempts={snapshot['attempt_count']})"
    )
    if controller.manifest.transition_recipe == 'native-tools-v1':
        for line in _delivery_version_lines(controller.store.root):
            print_line(line)

    # Historical sessions recorded next-step decisions. Display those facts
    # without executing the retired workflow or rewriting its manifest.
    decision = snapshot.get("last_decision")
    if (
        snapshot.get("status") == "running"
        and snapshot.get("running_attempts") == 0
        and isinstance(decision, dict)
        and decision.get("action") == "accept"
        and decision.get("result_status") == "completed"
        and decision.get("next_capability") == "report"
    ):
        print_line("Handoff: ready_for_report (next=report)")
    elif (
        snapshot.get("status") == "running"
        and snapshot.get("running_attempts") == 0
        and isinstance(decision, dict)
        and decision.get("action") in {"repair", "revise"}
        and decision.get("next_capability")
    ):
        print_line(
            "Continuation: explicit "
            f"{decision['action']} -> {decision['next_capability']}"
        )

    budget = snapshot["budget"]
    print_line(
        "Budget: "
        f"{budget['attempts']}/{budget['max_attempts']} attempts, "
        f"{budget['no_progress']}/{budget['max_no_progress']} no-progress"
    )

    print_line(
        "Attempt summary: "
        f"{snapshot['completed_attempts']} completed, "
        f"{snapshot['failed_attempts']} failed, "
        f"{snapshot['blocked_attempts']} blocked, "
        f"{snapshot['running_attempts']} running"
    )
    print_line("Attempts:")
    if not attempts:
        print_line("- none")
    else:
        for attempt in attempts:
            capability = attempt.capability or "unknown"
            parent = f", parent={attempt.parent_attempt}" if attempt.parent_attempt else ""
            print_line(
                f"- {attempt.attempt_id}: {capability} {attempt.status}{parent}"
            )

    if isinstance(decision, dict):
        target = decision.get("next_capability") or "stop"
        print_line(
            "Last decision: "
            f"{decision.get('action', 'unknown')} -> {target} "
            f"({decision.get('result_status', 'unknown')})"
        )


def _print_inspect(run_dir: Path) -> None:
    """Build an artifact index and print a compact run summary."""
    index = build_artifact_index(run_dir)
    artifacts = _artifact_rows(index)
    print_line(f"Run: {run_dir}")
    print_line(f"Artifacts: {len(artifacts)}")
    print_line(f"Index: {run_dir / 'artifact_index.json'}")

    by_kind = _count_by(artifacts, "kind")
    if by_kind:
        print_line("Kinds:")
        for name, count in by_kind.items():
            print_line(f"- {name}: {count}")

    by_stage = _count_by(artifacts, "stage")
    if by_stage:
        print_line("Stages:")
        for name, count in by_stage.items():
            print_line(f"- {name}: {count}")

    if artifacts:
        print_line("Largest artifacts:")
        for artifact in sorted(artifacts, key=lambda item: int(item.get("bytes", 0)), reverse=True)[:5]:
            size = _format_bytes(int(artifact.get("bytes", 0)))
            print_line(
                f"- {artifact.get('path', '')} "
                f"({artifact.get('kind', 'unknown')}, {size})"
            )


def _print_artifact_search(
    run_dir: Path,
    query: str,
    *,
    top_k: int,
    include_operational: bool = False,
) -> None:
    """Search run artifacts and print top snippets with source provenance."""
    results = search_artifacts(
        run_dir,
        query,
        top_k=top_k,
        include_operational=include_operational,
    )
    matches = results.get("matches", [])
    print_line(f"Run: {run_dir}")
    print_line(f"Query: {query}")
    print_line(f"Chunks searched: {results.get('chunk_count', 0)}")
    for skipped in results.get("skipped_files", []):
        print_line(f"Not searched: {skipped['path']} ({skipped['reason']}, {_format_bytes(skipped['bytes'])})")
    print_line(f"Matches: {len(matches)}")
    print_line(f"Operational metadata included: {include_operational}")
    print_line(f"Results: {run_dir / 'artifact_search_results.json'}")
    for match in matches:
        path = match.get("path", "")
        line_start = match.get("line_start", "")
        line_end = match.get("line_end", "")
        score = match.get("score", "")
        snippet = str(match.get("snippet", "")).strip()
        print_line(f"- {path}:{line_start}-{line_end} score={score}")
        if snippet:
            print_line(f"  {snippet}")


def _artifact_rows(index: dict[str, object]) -> list[dict[str, object]]:
    rows = index.get("artifacts", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _count_by(rows: list[dict[str, object]], field: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = row.get(field)
        key = str(value) if value else "root"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: item[0]))


def _format_bytes(value: int) -> str:
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value / (1024 * 1024):.1f} MiB"


def _format_status_number(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        sign = "+" if number > 0 else ""
        return f"{sign}{number:.6g}"
    return str(value)


def _stage_status(item: dict[str, object]) -> str:
    """Return a readable stage status for old and new manifests."""
    value = item.get("status")
    if isinstance(value, str) and value:
        return value
    return "done" if item.get("completed") else "pending"


def _delivery_version_lines(root: Path, versions: list[dict] | None = None) -> list[str]:
    """Discover retained bytes from original attempts, without changing state."""
    from simple_ar.tools.delivery_versions import DeliveryVersions

    if versions is None:
        if not (root / 'session_manifest.json').is_file():
            return []
        try:
            versions = DeliveryVersions(root).catalog()
        except (OSError, ValueError, KeyError, TypeError):
            return ['Retained byte versions unavailable / 保留字节版本不可用；请检查原始交付回执。']
    retained = sum(version['status'] == 'retained' for version in versions)
    lines = [f'Retained byte versions / 已保留字节版本: {retained}']
    if not retained and (root / 'delivery.json').is_file():
        lines.append('Historical delivery bytes unavailable / 历史交付缺少可还原字节；不会从当前文件补建。')
    for version in versions:
        number = version['version']
        if version['status'] != 'retained':
            lines.append(f"- version={number}; request={version['request_count']}; "
                f"unavailable / 历史字节不可还原; observation={version['observation']}")
            continue
        lines.append(f"- version={number}; request={version['request_count']}; files={version['artifact_count']}; "
            f"binding={version['binding']}; receipt={version['receipt']}")
        if version['method_paths']:
            lines.append('  Project methods / 项目方法: ' + ', '.join(version['method_paths']))
    if retained:
        lines.append('Reuse: simple-ar start --from-session SESSION --reuse artifacts --reuse-version N --goal "Your changes"; '
            'new work snapshots the selected version. / 新任务按原布局保全所选历史版本，不续行旧任务。')
        lines.append('Retained bytes do not establish current completion or scientific acceptance. / '
            '保留字节不代表当前请求完成或科研验收。')
    return lines


def _render_native_result(app: Any, status: dict[str, Any], *, task_view: dict | None = None) -> None:
    """Read the existing owners; never commit, reconcile or certify a result."""
    from simple_ar.core.console import make_console
    from rich.console import Group
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    root = app.session.store.root
    def location(path: Path) -> str:
        try:
            return str(path.relative_to(root))
        except ValueError:
            return str(path)

    if task_view is None:
        task_view = status.get('task_view')
    if task_view is not None:
        status = {**status, **task_view['manifest']}
    pending = (task_view.get('pending') if task_view is not None else app.state.get('pending')) or {}
    reason = str(status.get("status_reason") or "")
    # Exception messages can contain provider URLs, headers or credentials.
    if (
        reason.startswith("BudgetExceededError:")
        or "exceeds the remaining token allowance" in reason
        or (
            reason.startswith("RuntimeError: Operation failed; inspect saved diagnostics: LLMError: ")
            and "LLM budget prevented provider attempt " in reason
        )
    ):
        reason = "Insufficient remaining budget before dispatch / 发送前剩余额度不足"
    elif reason.startswith("BudgetUnknownError:"):
        reason = "Prior usage is unknown / 先前用量未核清"
    elif reason.startswith("Process requires explicit approval"):
        reason = "Process awaits explicit approval / 执行等待明确授权"
    elif reason == _TERMINAL_STOP_REASON:
        reason = "Paused at a work boundary / 已在工作边界暂停"
    elif reason.startswith(('LLM', 'Connect', 'Timeout')):
        reason = "Model connection or response failed / 模型连接或响应失败；已保存调用记录"
    elif ":" in reason:
        reason = "Saved stop detail withheld; inspect session_manifest.json locally"
    elif reason not in {
        "", "Delivery manifest saved; scientific quality requires independent checking",
        "Model returned prose without a delivery or question; inspect the saved reply before continuing",
        "Shared model request allowance exhausted, including professional calls; existing artifacts are retained, not marked complete",
    }:
        reason = "See saved status_reason in session_manifest.json / 原因见已保存状态记录"
    lines = [f"Status: {status['status']}", f"Reason / 原因: {reason or 'not recorded'}",
             f"Saved session / 会话: {root}", "Locations below are relative to this session unless absolute.",
             f"Workspace / 工作区: {location(app.workspace.workspace)}", "Attempts / 尝试记录: attempts"]
    if task_view is not None:
        if task_view['requests']:
            lines.append('Request / 当前请求: ' + task_view['requests'][-1])
        for row in task_view.get('activity', [])[:6]:
            lines.append(f"Recent action / 最近动作: {row.get('tool', 'action')} | "
                         f"{row.get('status', 'unavailable')} | {row['record']}")
        if task_view.get('approval_unavailable'):
            lines.append(task_view['approval_unavailable'])
        approval = task_view.get('approval')
        if approval:
            import json
            lines.append('Pending approval / 待审批: ' + json.dumps(approval, ensure_ascii=False))
    if pending.get("kind") in {"model", "tool"}:
        lines.append(f"Pending action / 待处理动作: {pending['kind']}")
    attempt = pending.get("attempt") or status.get("current_attempt")
    if isinstance(attempt, str) and attempt not in {".", ".."} and Path(attempt).name == attempt and "\\" not in attempt:
        lines.append(f"Selected attempt / 当前尝试: attempts/{attempt}")
    if status['status'] not in {"completed", "partial"}:
        lines.append("Current request has no confirmed delivery / 当前请求未确认交付")
        lines.append(f'Continue / 继续: simple-ar start --resume-task "{root}"')
        if status.get('status_reason') != _TERMINAL_STOP_REASON:
            lines.append('Resolve the stop condition first; approvals, unavailable services and exhausted budgets require action. / 先处理授权、服务或额度等停止条件，再继续原任务。')
        retained = status.get('retained_work') or {}
        last = retained.get('last_operation') or {}
        failure = {'image_reference': 'Image references are missing or outside this manuscript / 正文图片缺失或引用超出稿件目录',
            'review_incomplete': 'Independent inspection did not complete / 独立审阅未完成，有效意见如已保存可继续使用',
            'composition_incomplete': 'Document preparation did not complete / 文稿处理未完成，已有候选如已保存可继续修改'}.get(last.get('failure_kind'))
        if failure:
            lines.append(f'Issue / 问题: {failure}')
        for locator in retained.get('artifacts', [])[:6]:
            try:
                path = app.workspace.resolve(locator)
                if path.is_file() and path.is_relative_to(app.workspace.workspace):
                    lines.append(f'Retained work, not accepted / 已保留，未验收: {location(path)}')
            except (OSError, ValueError, TypeError):
                continue
    else:
        lines.append("Session status is terminal; partial retains unresolved work. Delivery binding and quality are not certified.")
    if app.session.store.exists("delivery.json"):
        lines.append("Saved delivery record / 已保存交付记录: delivery.json")
        lines.append("Request/version binding not checked here; this record may precede the current feedback.")
        try:
            delivery = app.session.store.read_json("delivery.json")
            if task_view is not None:
                lines.append('Recorded summary / 交付说明: ' + delivery.get('summary', ''))
            artifacts = delivery["artifacts"]
            if not isinstance(artifacts, list):
                raise ValueError("Invalid saved artifact list")
            for unresolved in delivery.get('unresolved', []):
                lines.append(f"Unfinished / 未完成: {unresolved}")
            for limitation in delivery.get('limitations', []):
                lines.append(f"Delivery limitation / 交付局限: {limitation}")
            for locator in artifacts[:4]:
                try:
                    path = app.workspace.resolve(locator)
                    lines.append(f"Recorded artifact / 记录位置: {location(path)}" +
                                 ("" if path.is_file() else " (missing or not a file)"))
                except (OSError, ValueError, TypeError):
                    lines.append("Recorded artifact location unavailable or outside allowed paths")
            if len(artifacts) > 4:
                lines.append(f"Other recorded locations: {len(artifacts) - 4}; see delivery.json")
        except (OSError, ValueError, KeyError, TypeError):
            lines.append("Saved delivery record unreadable; no delivery inferred")
        if status['status'] in {'completed', 'partial'}:
            try:
                from simple_ar.tools.delivery_review import recorded_delivery_review
                from simple_ar.tools.workspace import RetainedDelivery
                review = recorded_delivery_review(RetainedDelivery(root))
                if review:
                    lines.append('Recorded independent model opinion / 独立模型检查记录；不证明科研正确性:')
                    lines.extend(f"- {row['message']}" for row in review['findings'])
                    lines.extend(f"- {limit}" for limit in review['limitations'])
                    lines.append(f"Opinion record / 意见记录: {review['record']}")
                else:
                    lines.append('No independent opinion available in this view / 当前视图没有可展示的独立检查意见，不应据此认为已核查')
            except (OSError, ValueError, KeyError, TypeError):
                lines.append('Independent opinion unavailable / 检查意见记录不可核对')
    else:
        lines.append("No saved delivery record / 无已保存交付记录")

    if status.get('delivery_versions_error'):
        lines.append('Retained byte versions unavailable / 保留字节版本不可用；请检查原始交付回执。')
    else:
        lines.extend(_delivery_version_lines(root, status.get('delivery_versions')))
    budget = task_view['resources'] if task_view is not None else app.ledger.snapshot()
    entries = app.ledger.entries
    table = Table("Resource", "Cumulative accounting / 累计账目", "Remaining / 剩余", expand=True)
    for dimension, remaining in budget["remaining"].items():
        settled = sum(entry.actual.get(dimension, 0) for entry in entries if entry.status == "settled")
        held = sum(entry.reserved.get(dimension, 0) for entry in entries if entry.status == "reserved")
        unknown = [entry for entry in entries if entry.status == "unknown" and dimension in entry.reserved]
        accounting = f"settled={settled}; reserved={held}"
        if unknown:
            accounting += (f"; unreconciled={len(unknown)} "
                           f"(known={sum(entry.actual.get(dimension, 0) for entry in unknown)}, "
                           f"reservation={sum(entry.reserved[dimension] for entry in unknown)})")
        available = str(remaining) if remaining is not None else (
            "unknown" if dimension in budget["unknown_dimensions"] else "no finite limit")
        table.add_row(Text(dimension), Text(accounting), Text(available))
    note = Text("Settled includes recorded estimates. Unreconciled reservations are not measured usage. "
                "Remaining follows the saved ledger allowance; it does not promise another request will fit. "
                "Saved artifacts and successful tools do not establish acceptance.")
    make_console().print(Panel(Group(Text("\n".join(lines)), table, note), title="Task result / 任务读出"))


