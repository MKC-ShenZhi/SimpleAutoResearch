"""Deterministic long-horizon context engineering safeguards.

Provides pure, disk-read-only helpers for:
1. Runtime State Card (`build_runtime_state_card`): deterministic compact index of
   the latest accepted tool actions projected directly from the immutable journal.
2. Observation Masking (`mask_stale_tool_block`): folds oversized `ok` tool outputs
   from older turns into compact pointer stubs while keeping recent turns, errors,
   review/delivery records, and assistant `reasoning_content` 100% intact.
3. Generic Stuck Loop Guard (`detect_stuck_loop`): detects repeated identical calls
   on unchanged input file hashes across consecutive recent turns and emits a single
   advisory runtime notice without mutating receipts, permissions, or history.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

# Tools whose outputs are compact coordination/review/delivery milestones that
# must remain verbatim even in older turns when retained in native history.
_NEVER_MASK_TOOLS = frozenset({
    "review_result",
    "deliver_result",
    "ask_user",
    "update_work_plan",
})

# Argument keys commonly carrying file/asset paths for target summary & hash binding.
_PATH_ARG_KEYS = (
    "path",
    "markdown",
    "file",
    "source",
    "target",
    "src",
    "dst",
    "destination",
    "image",
    "pdf",
)
_PATH_LIST_ARG_KEYS = ("inputs", "images", "paths", "files", "targets", "artifacts")


def _safe_json_loads(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _extract_target_label(tool_name: str, arguments: Mapping[str, Any] | None) -> str:
    """Return a concise, deterministic target label for a tool call."""
    if not isinstance(arguments, Mapping):
        return ""
    for key in _PATH_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:80]
    if tool_name == "run_process":
        argv = arguments.get("argv")
        if isinstance(argv, list) and argv:
            joined = " ".join(str(x) for x in argv[:4])
            return joined[:80]
    if tool_name == "search_sources":
        q = arguments.get("query") or arguments.get("queries")
        if isinstance(q, str) and q.strip():
            return q.strip()[:80]
        if isinstance(q, list) and q:
            return str(q[0])[:80]
    if tool_name == "search_files":
        pat = arguments.get("pattern") or arguments.get("query")
        if isinstance(pat, str) and pat.strip():
            return pat.strip()[:80]
    for key in _PATH_LIST_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, list) and val:
            first = str(val[0]).strip()
            suffix = f" (+{len(val) - 1})" if len(val) > 1 else ""
            return f"{first[:64]}{suffix}"
    return ""


def _extract_output_sha(result: Mapping[str, Any]) -> str:
    """Extract a short hex digest from a recorded tool result if present."""
    data = result.get("data")
    if isinstance(data, Mapping):
        for key in ("sha256", "output_sha256", "file_sha256"):
            val = data.get(key)
            if isinstance(val, str) and len(val) >= 8:
                return val[:12]
        art_hashes = data.get("artifact_sha256")
        if isinstance(art_hashes, Mapping) and art_hashes:
            first_val = next(iter(art_hashes.values()), "")
            if isinstance(first_val, str) and len(first_val) >= 8:
                return first_val[:12]
    meta = result.get("metadata")
    if isinstance(meta, Mapping):
        val = meta.get("sha256")
        if isinstance(val, str) and len(val) >= 8:
            return val[:12]
    return ""


def build_runtime_state_card(
    turns: Sequence[Mapping[str, Any]],
    read_json: Callable[[str], Any],
    *,
    max_entries: int = 12,
) -> dict[str, Any] | None:
    """Project a compact, deterministic table of recent tool actions from the journal.

    Never summarizes with an LLM and never mutates stored state. Bounded to at
    most `max_entries` rows (~250-350 tokens) so it stays pinned in `base_context`
    even when large files are read.
    """
    entries: list[dict[str, Any]] = []
    for turn_idx in range(len(turns) - 1, -1, -1):
        if len(entries) >= max_entries:
            break
        turn = turns[turn_idx]
        tools = turn.get("tools") or ()
        if not tools:
            continue
        calls_by_id: dict[str, Mapping[str, Any]] = {}
        reply_ref = turn.get("reply")
        if isinstance(reply_ref, str) and reply_ref:
            try:
                reply = read_json(reply_ref)
                if isinstance(reply, Mapping):
                    for call in reply.get("tool_calls") or ():
                        cid = call.get("id")
                        if isinstance(cid, str):
                            calls_by_id[cid] = call
            except Exception:
                pass
        for item in reversed(tools):
            if len(entries) >= max_entries:
                break
            result_ref = item.get("result")
            if not isinstance(result_ref, str) or not result_ref:
                continue
            try:
                result = read_json(result_ref)
            except Exception:
                continue
            if not isinstance(result, Mapping):
                continue
            tool_name = str(result.get("tool_name") or "")
            if not tool_name:
                continue
            call = calls_by_id.get(str(item.get("id") or ""))
            raw_args = (call.get("function") or {}).get("arguments") if isinstance(call, Mapping) else None
            parsed_args = _safe_json_loads(raw_args)
            target = _extract_target_label(tool_name, parsed_args if isinstance(parsed_args, Mapping) else None)
            status = str(result.get("status") or "unknown")
            data = result.get("data") if isinstance(result.get("data"), Mapping) else {}
            if tool_name == "run_process" and isinstance(data.get("returncode"), int):
                status = f"{status}(rc={data['returncode']})"
            elif tool_name == "export_report" and isinstance(data.get("project"), str):
                target = target or str(data["project"])
            row: dict[str, Any] = {
                "turn": turn_idx,
                "tool": tool_name,
                "status": status,
            }
            if target:
                row["target"] = target
            sha = _extract_output_sha(result)
            if sha:
                row["sha"] = sha
            entries.append(row)
    if not entries:
        return None
    entries.reverse()
    return {
        "entries": entries,
        "total_turns": len(turns),
        "scope": (
            "Deterministic index of recent journaled tool actions (not a replacement for "
            "current file verification or read_history)."
        ),
    }


def mask_stale_tool_block(
    block: Sequence[Mapping[str, Any]],
    *,
    min_bytes: int = 2048,
) -> list[dict[str, Any]]:
    """Return a non-mutating copy of an older turn block with oversized `ok` tool outputs folded.

    Preserves:
    - Assistant messages (including `tool_calls` and `reasoning_content` for thinking models),
    - Tool outputs <= `min_bytes`,
    - All `error` / `blocked` / non-`ok` tool outputs (so failures remain visible),
    - Review, delivery, plan, and user-question tool outputs.
    """
    masked: list[dict[str, Any]] = []
    for msg in block:
        if msg.get("role") != "tool":
            masked.append(dict(msg))
            continue
        content = msg.get("content")
        if not isinstance(content, str):
            masked.append(dict(msg))
            continue
        raw_bytes = content.encode("utf-8", errors="replace")
        if len(raw_bytes) <= min_bytes:
            masked.append(dict(msg))
            continue
        parsed = _safe_json_loads(content)
        if not isinstance(parsed, Mapping):
            masked.append(dict(msg))
            continue
        tool_name = str(parsed.get("tool_name") or parsed.get("tool") or "")
        status = str(parsed.get("status") or "")
        if status != "ok" or tool_name in _NEVER_MASK_TOOLS:
            masked.append(dict(msg))
            continue

        pointer: dict[str, Any] = {}
        data = parsed.get("data") if isinstance(parsed.get("data"), Mapping) else {}
        for key in ("path", "workspace_path", "project", "record", "offset_bytes", "next_offset_bytes", "size_bytes", "returncode"):
            if key in data and data[key] is not None:
                pointer[key] = data[key]
            elif key in parsed and parsed[key] is not None:
                pointer[key] = parsed[key]
        artifacts = parsed.get("artifacts")
        if isinstance(artifacts, list) and artifacts:
            pointer["artifacts"] = artifacts[:6]
            if len(artifacts) > 6:
                pointer["artifacts_total"] = len(artifacts)

        stub = {
            "masked_observation": True,
            "tool_name": tool_name or "tool",
            "status": status,
            "original_bytes": len(raw_bytes),
            "original_sha256": hashlib.sha256(raw_bytes).hexdigest()[:12],
            "pointer": pointer,
            "hint": "Older large tool output folded to keep recent context intact; use read_history or read_file if exact bytes are needed.",
        }
        new_msg = dict(msg)
        new_msg["content"] = json.dumps(stub, ensure_ascii=False, separators=(",", ":"))
        masked.append(new_msg)
    return masked


def _hash_referenced_inputs(
    arguments: Mapping[str, Any],
    resolve_path: Callable[[str], Path | None] | None,
) -> tuple[tuple[str, str], ...]:
    """Compute a bounded read-only tuple of `(arg_path, sha256_prefix)` for files referenced in `arguments`."""
    if resolve_path is None:
        return ()
    candidates: list[str] = []
    for key in _PATH_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())
    for key in _PATH_LIST_ARG_KEYS:
        val = arguments.get(key)
        if isinstance(val, list):
            for item in val[:8]:
                if isinstance(item, str) and item.strip():
                    candidates.append(item.strip())
    digests: list[tuple[str, str]] = []
    for raw in sorted(set(candidates))[:8]:
        try:
            resolved = resolve_path(raw)
        except Exception:
            resolved = None
        if resolved is None or not resolved.is_file():
            digests.append((raw, "missing"))
            continue
        try:
            if resolved.stat().st_size > 16_000_000:
                digests.append((raw, f"large:{resolved.stat().st_size}:{resolved.stat().st_mtime_ns}"))
            else:
                with resolved.open("rb") as fh:
                    digests.append((raw, hashlib.file_digest(fh, "sha256").hexdigest()[:16]))
        except OSError:
            digests.append((raw, "unreadable"))
    return tuple(digests)


def detect_stuck_loop(
    turns: Sequence[Mapping[str, Any]],
    read_json: Callable[[str], Any],
    *,
    resolve_path: Callable[[str], Path | None] | None = None,
    window: int = 4,
    repeat_threshold: int = 2,
) -> str | None:
    """Detect consecutive identical tool calls on unchanged inputs across recent turns.

    100% domain-agnostic: checks whether the exact same `(tool_name, canonical_args)`
    has been invoked at least `repeat_threshold` times in the last `window` turns
    with no intervening mutating tool call changing the referenced files (and identical
    current input file hashes). Returns a concise advisory string or `None`.
    """
    if repeat_threshold < 2 or not turns:
        return None
    recent_turns = turns[-window:]
    calls: list[tuple[int, str, str, str, tuple[tuple[str, str], ...]]] = []
    base_idx = max(0, len(turns) - len(recent_turns))
    for offset, turn in enumerate(recent_turns):
        turn_idx = base_idx + offset
        tools = turn.get("tools") or ()
        if not tools:
            continue
        calls_by_id: dict[str, Mapping[str, Any]] = {}
        reply_ref = turn.get("reply")
        if isinstance(reply_ref, str) and reply_ref:
            try:
                reply = read_json(reply_ref)
                if isinstance(reply, Mapping):
                    for c in reply.get("tool_calls") or ():
                        cid = c.get("id")
                        if isinstance(cid, str):
                            calls_by_id[cid] = c
            except Exception:
                pass
        for item in tools:
            result_ref = item.get("result")
            if not isinstance(result_ref, str) or not result_ref:
                continue
            try:
                result = read_json(result_ref)
            except Exception:
                continue
            if not isinstance(result, Mapping):
                continue
            tool_name = str(result.get("tool_name") or "")
            if not tool_name:
                continue
            call = calls_by_id.get(str(item.get("id") or ""))
            raw_args = (call.get("function") or {}).get("arguments") if isinstance(call, Mapping) else None
            parsed_args = _safe_json_loads(raw_args)
            if isinstance(parsed_args, Mapping):
                canonical_args = json.dumps(parsed_args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                input_hashes = _hash_referenced_inputs(parsed_args, resolve_path)
            else:
                canonical_args = str(raw_args or "")
                input_hashes = ()
            status = str(result.get("status") or "unknown")
            calls.append((turn_idx, tool_name, canonical_args, status, input_hashes))

    if len(calls) < repeat_threshold:
        return None

    # Check if the trailing call(s) repeat an identical `(tool_name, canonical_args, input_hashes)`
    # with no intervening file mutation (write_file/edit_file/copy_file/run_process with ok status).
    last_turn, last_tool, last_args, last_status, last_hashes = calls[-1]
    streak = 1
    seen_turns = {last_turn}
    for turn_idx, tool_name, canonical_args, status, input_hashes in reversed(calls[:-1]):
        if (tool_name, canonical_args, input_hashes) == (last_tool, last_args, last_hashes):
            streak += 1
            seen_turns.add(turn_idx)
        elif tool_name in {"write_file", "edit_file", "copy_file", "copy_project"} and status == "ok":
            # A successful file mutation intervened, breaking a true unchanged-input loop.
            break

    # Require repetition across distinct turns (or >= repeat_threshold identical calls in a row)
    if streak >= repeat_threshold and (len(seen_turns) >= 2 or streak >= repeat_threshold + 1):
        return (
            f"Repeated-call guard: `{last_tool}` was invoked {streak} times across recent turns "
            f"with identical arguments and unchanged input files (latest status={last_status!r}). "
            "Do not repeat the same unchanged call; inspect the error/state, modify inputs, "
            "choose a different tool, or report the blocker honestly."
        )
    return None
