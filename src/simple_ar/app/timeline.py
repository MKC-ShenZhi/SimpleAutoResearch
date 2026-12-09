"""Pure read-only projection of session turns and tool actions into a chronological timeline."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from simple_ar.core.artifacts import read_json


def _short_target(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    norm = text.replace("\\", "/").rstrip("/")
    parts = [p for p in norm.split("/") if p]
    return parts[-1] if parts else norm


def _format_tool_label(
    tool_name: str,
    result_record: dict[str, Any],
    *,
    execution_host: str | None = None,
) -> tuple[str, float | None]:
    data = result_record.get("data") if isinstance(result_record.get("data"), dict) else {}
    summary = str(result_record.get("summary") or "").strip()
    duration: float | None = None
    if isinstance(data.get("duration_sec"), (int, float)):
        duration = round(float(data["duration_sec"]), 1)

    if tool_name == "write_file":
        target = _short_target(data.get("path") or data.get("locator"))
        return (f"写入 {target}" if target else "写入文件"), duration
    if tool_name == "edit_file":
        target = _short_target(data.get("path") or data.get("locator"))
        return (f"编辑 {target}" if target else "编辑文件"), duration
    if tool_name == "read_file":
        target = _short_target(data.get("path") or data.get("locator"))
        return (f"读取 {target}" if target else "读取文件"), duration
    if tool_name == "list_directory":
        target = _short_target(data.get("path") or "workspace")
        return f"查看目录 {target}", duration
    if tool_name == "search_files":
        return "搜索工作区文本", duration
    if tool_name == "run_process":
        prefix = f"远端运行 ({execution_host})" if execution_host else "运行命令"
        receipt = str(data.get("receipt") or "")
        hint = _short_target(receipt)
        if summary and len(summary) <= 60:
            return f"{prefix} · {summary}", duration
        return (f"{prefix}" + (f" · {hint}" if hint and hint != "invocation.json" else "")), duration
    if tool_name in {"inspect_artifacts", "review_result", "inspect_candidate"}:
        return "独立复审产物", duration
    if tool_name in {"export_report", "prepare_report"}:
        return "导出研究报告", duration
    if tool_name == "deliver_result":
        return "正式交付成果", duration
    if tool_name in {"search_literature", "fetch_paper"}:
        return "检索学术文献", duration
    return (tool_name or "工具操作"), duration


def project_timeline(
    root: Path,
    state: dict[str, Any],
    *,
    sanitize: Callable[[str], str],
    execution_host: str | None = None,
    max_turns: int = 40,
) -> list[dict[str, Any]]:
    """Project `actions.json` turns into an interleaved prose + tool timeline."""
    turns = state.get("turns") or []
    if not isinstance(turns, list):
        return []
    start_idx = max(0, len(turns) - max_turns)
    items: list[dict[str, Any]] = []

    for idx in range(start_idx, len(turns)):
        turn = turns[idx]
        if not isinstance(turn, dict):
            continue
        reply_text = ""
        reply_ref = turn.get("reply")
        if isinstance(reply_ref, str) and reply_ref:
            try:
                reply_path = root / reply_ref
                if reply_path.is_file():
                    raw_content = read_json(reply_path).get("content") or ""
                    reply_text = sanitize(str(raw_content).strip()[:32768])
            except Exception:
                reply_text = ""

        projected_tools: list[dict[str, Any]] = []
        for ref in turn.get("tools") or []:
            if not isinstance(ref, dict):
                continue
            res_ref = ref.get("result")
            rec: dict[str, Any] = {}
            if isinstance(res_ref, str) and res_ref:
                try:
                    res_path = root / res_ref
                    if res_path.is_file():
                        loaded = read_json(res_path)
                        if isinstance(loaded, dict):
                            rec = loaded
                except Exception:
                    rec = {}
            tool_name = str(rec.get("tool_name") or ref.get("tool") or "action")
            status = str(rec.get("status") or "ok")
            error = sanitize(str(rec.get("error") or "").strip()[:240])
            summary = sanitize(str(rec.get("summary") or "").strip()[:240])
            label, duration_sec = _format_tool_label(tool_name, rec, execution_host=execution_host)
            projected_tools.append({
                "tool": tool_name,
                "status": status,
                "label": sanitize(label),
                "summary": summary,
                "error": error,
                "duration_sec": duration_sec,
            })

        if not reply_text and not projected_tools:
            continue
        items.append({
            "turn": idx,
            "request_count": int(turn.get("request_count") or 1),
            "reply": reply_text,
            "tools": projected_tools,
        })

    return items
