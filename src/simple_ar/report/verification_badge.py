"""Objective, ledger-grounded verification badges for reports and desktop delivery cards.

Strict truthfulness invariant: every badge is derived solely from persisted,
immutable task records (`delivery.json`, process receipts, inspection results,
and task config). Checks that were never executed are NEVER reported as passed.
"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from simple_ar.core.artifacts import read_json


def collect_verification_badges(task_root: Path) -> list[dict[str, Any]]:
    """Collect factual verification badges from a task directory (pure read-only)."""
    root = Path(task_root).resolve()
    badges: list[dict[str, Any]] = []

    # 1. Process-bound artifact provenance (SHA-256 output_binding count)
    bound_outputs: set[str] = set()
    processes_dir = root / "tools" / "processes"
    if processes_dir.is_dir():
        for receipt in processes_dir.glob("*/invocation.json"):
            try:
                rec = read_json(receipt)
            except Exception:
                continue
            outputs = ((rec.get("output_binding") or {}).get("outputs") or {})
            if isinstance(outputs, dict):
                bound_outputs.update(str(k) for k in outputs)
    if bound_outputs:
        badges.append({
            "kind": "provenance",
            "tone": "emerald",
            "label": f"{len(bound_outputs)} 项产物已哈希溯源",
            "detail": "Artifacts bound via SHA-256 process output_binding receipts",
        })

    # 2. Independent delivery review status (only if actually recorded)
    try:
        from simple_ar.tools.delivery_review import recorded_delivery_review
        from simple_ar.tools.workspace_delivery import RetainedDelivery

        if (root / "delivery.json").is_file():
            review = recorded_delivery_review(RetainedDelivery(root))
            if isinstance(review, dict):
                findings = review.get("findings") or []
                required = [f for f in findings if isinstance(f, dict) and f.get("severity") == "required"]
                if not required:
                    badges.append({
                        "kind": "review",
                        "tone": "emerald",
                        "label": "独立复审已通过",
                        "detail": str(review.get("record") or ""),
                    })
                else:
                    badges.append({
                        "kind": "review",
                        "tone": "amber",
                        "label": f"独立复审 {len(required)} 项待处理",
                        "detail": str(review.get("record") or ""),
                    })
    except Exception:
        pass

    # 3. Completed multimodal visual inspections
    visual_ok = 0
    attempts_dir = root / "attempts"
    if attempts_dir.is_dir():
        for res_file in attempts_dir.glob("*/native_result.json"):
            try:
                rec = read_json(res_file)
            except Exception:
                continue
            if rec.get("tool_name") == "inspect_images" and rec.get("status") == "ok":
                visual_ok += 1
    if visual_ok > 0:
        badges.append({
            "kind": "vision",
            "tone": "sky",
            "label": f"视觉审图 {visual_ok} 轮通过",
            "detail": "Multimodal figure inspection completed",
        })

    # 4. Remote SSH compute provenance
    actions_path = root / "actions.json"
    if actions_path.is_file():
        try:
            cfg = read_json(actions_path).get("config") or {}
            host_id = str(cfg.get("execution_host") or "").strip()
            if host_id:
                badges.append({
                    "kind": "compute",
                    "tone": "zinc",
                    "label": f"远端算力 · {host_id}",
                    "detail": "Executed via SSHRemoteBackend",
                })
        except Exception:
            pass

    return badges


def render_badges_html(badges: list[dict[str, Any]] | None) -> str:
    """Render factual badges as a clean inline header strip for HTML reports."""
    if not badges:
        return ""
    palette = {
        "emerald": ("#ecfdf5", "#065f46", "#a7f3d0"),
        "sky": ("#f0f9ff", "#075985", "#bae6fd"),
        "amber": ("#fffbeb", "#92400e", "#fde68a"),
        "zinc": ("#f4f4f5", "#3f3f46", "#e4e4e7"),
    }
    pills: list[str] = []
    for item in badges:
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        bg, fg, border = palette.get(str(item.get("tone") or "zinc"), palette["zinc"])
        pills.append(
            f'<span style="display:inline-flex;align-items:center;padding:2px 10px;'
            f'border-radius:999px;font-size:12px;font-weight:500;'
            f'background:{bg};color:{fg};border:1px solid {border};">'
            f"{html.escape(label)}</span>"
        )
    if not pills:
        return ""
    return (
        '<div class="sar-verification-badges" '
        'style="display:flex;flex-wrap:wrap;gap:6px;margin:0 0 1.25rem 0;">'
        + "".join(pills)
        + "</div>\n"
    )
