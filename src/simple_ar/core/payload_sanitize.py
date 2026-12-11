"""System-level payload sanitization and model-aware observation window policy.

Pure, side-effect-free projections applied only when rendering observations for
LLM consumption. Disk files, receipts, SHA-256 provenance hashes, and tool-call
arguments are never mutated.
"""
from __future__ import annotations

import json
import re
from typing import Any

# Matches inline data URIs such as `data:image/png;base64,iVBORw0KGgo...`
# with at least 256 base64 payload characters so small inline fixtures stay intact.
_DATA_URI_BASE64_RE = re.compile(
    r"data:([A-Za-z0-9.+_-]+/[A-Za-z0-9.+_-]+);base64,([A-Za-z0-9+/=\r\n]{256,})"
)

_FOLDABLE_OBSERVATION_FIELDS = ("stdout", "stderr", "text", "content")


def strip_inline_base64(text: str, *, min_payload_chars: int = 256) -> str:
    """Replace oversized inline base64 data URIs with a lossless-metadata marker."""
    if "base64," not in text:
        return text

    def _replace(match: re.Match[str]) -> str:
        mime = match.group(1)
        payload = match.group(2)
        if len(payload) < min_payload_chars:
            return match.group(0)
        return f"[base64 {mime} omitted: {len(payload)} chars]"

    return _DATA_URI_BASE64_RE.sub(_replace, text)


def sanitize_observation_payload(value: Any, *, min_payload_chars: int = 256) -> Any:
    """Recursively strip oversized inline base64 payloads from observation dicts/lists/strings."""
    if isinstance(value, str):
        return strip_inline_base64(value, min_payload_chars=min_payload_chars)
    if isinstance(value, list):
        changed = False
        out_list = []
        for item in value:
            cleaned = sanitize_observation_payload(item, min_payload_chars=min_payload_chars)
            if cleaned is not item:
                changed = True
            out_list.append(cleaned)
        return out_list if changed else value
    if isinstance(value, dict):
        changed = False
        out_dict = {}
        for k, v in value.items():
            cleaned = sanitize_observation_payload(v, min_payload_chars=min_payload_chars)
            if cleaned is not v:
                changed = True
            out_dict[k] = cleaned
        return out_dict if changed else value
    return value


def hot_observation_turns(context_input_tokens: int | None) -> int:
    """Scale the full-fidelity recent observation window with the active model's capacity.

    Larger-context models (128k/256k/1M) retain proportionally more full-detail
    recent turns rather than being artificially capped at a small fixed limit.
    """
    if context_input_tokens is None or context_input_tokens <= 0:
        return 5
    if context_input_tokens <= 32_000:
        return 3
    if context_input_tokens <= 64_000:
        return 5
    if context_input_tokens <= 128_000:
        return 8
    if context_input_tokens <= 256_000:
        return 12
    return 16


def warm_text_char_limit(context_input_tokens: int | None) -> int:
    """Max retained characters per verbose text field in warm (older) observations."""
    if context_input_tokens is None or context_input_tokens <= 64_000:
        return 1600
    if context_input_tokens <= 128_000:
        return 2800
    return 4000


def fold_warm_observation(
    view: dict[str, Any],
    *,
    record: str,
    max_text_chars: int = 1600,
) -> dict[str, Any]:
    """Compact oversized text fields in older (warm-window) tool observations.

    Preserves all status, error, hash, and structural metadata; full bytes
    remain immutable on disk at `record`.
    """
    data = view.get("data")
    if not isinstance(data, dict):
        return view
    changed = False
    folded = dict(data)
    head_len = max(200, max_text_chars // 2)
    tail_len = max(200, max_text_chars - head_len)
    for field in _FOLDABLE_OBSERVATION_FIELDS:
        raw = folded.get(field)
        if isinstance(raw, str) and len(raw) > max_text_chars:
            omitted = len(raw) - head_len - tail_len
            folded[field] = (
                f"{raw[:head_len]}\n"
                f"... [{omitted} chars folded from older turn; full record at {record}] ...\n"
                f"{raw[-tail_len:]}"
            )
            changed = True
    if not changed:
        return view
    return {**view, "data": folded}


def parse_tool_json_object(raw: Any) -> Any:
    """Parse tool-call JSON arguments with strict leading-object recovery on trailing Extra data.

    Some providers append duplicate JSON or trailing text after a complete JSON
    object ("Extra data"). Only recover when `raw_decode` yields a valid leading
    dict; never guess or repair malformed JSON.
    """
    try:
        return json.loads(raw)
    except json.JSONDecodeError as decode_exc:
        if decode_exc.msg == "Extra data" and isinstance(raw, str):
            candidate, _ = json.JSONDecoder().raw_decode(raw.lstrip())
            if isinstance(candidate, dict):
                return candidate
        raise


def normalize_tool_call_arguments(raw: Any) -> Any:
    """Normalize trailing Extra-data tool-call JSON strings once at the LLM ingestion boundary."""
    if not isinstance(raw, str):
        return raw
    try:
        json.loads(raw)
        return raw
    except json.JSONDecodeError as decode_exc:
        if decode_exc.msg == "Extra data":
            try:
                candidate, _ = json.JSONDecoder().raw_decode(raw.lstrip())
                if isinstance(candidate, dict):
                    return json.dumps(candidate, ensure_ascii=False)
            except json.JSONDecodeError:
                return raw
        return raw
