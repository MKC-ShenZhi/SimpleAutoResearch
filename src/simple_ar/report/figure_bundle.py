"""Reproducible Figure Bundles: figure + generator script + version history + structured revision requests.

Pure, zero-LLM-overhead metadata layer over existing workspace artifacts and
process invocation receipts. Never mutates or weakens provenance hashes.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path, PurePosixPath
import re
from typing import Any

from simple_ar.core.artifacts import read_json, write_json

FIGURE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".svg"})
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _figure_storage_key(rel_posix: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", rel_posix.strip("/"))
    digest = hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[:10]
    return f"{cleaned[:48]}_{digest}" if cleaned else digest


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _normalize_workspace_rel(path_str: str) -> str:
    rel = PurePosixPath(path_str.replace("\\", "/").lstrip("/"))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"Invalid workspace figure path: {path_str!r}")
    if rel.parts[0] == "workspace" and len(rel.parts) > 1:
        rel = PurePosixPath(*rel.parts[1:])
    return rel.as_posix()


def _infer_generator_script(task_root: Path, workspace: Path, rel_posix: str) -> str | None:
    """Locate the Python script that produced `rel_posix` via process receipts or source scan."""
    basename = PurePosixPath(rel_posix).name
    target_locators = {rel_posix, f"workspace/{rel_posix}"}

    # 1. Authoritative check: process invocation receipts with output bindings or argv scripts.
    processes_dir = task_root / "tools" / "processes"
    if processes_dir.is_dir():
        receipts = sorted(
            processes_dir.glob("*/invocation.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for receipt_path in receipts:
            try:
                rec = read_json(receipt_path)
            except Exception:
                continue
            outputs = ((rec.get("output_binding") or {}).get("outputs") or {})
            declared = (((rec.get("input_binding") or {}).get("workspace_artifacts") or {}).get("outputs") or [])
            matched = any(k in target_locators or k.endswith("/" + basename) for k in outputs) or any(
                str(o) in target_locators or str(o).endswith("/" + basename) for o in declared
            )
            if not matched:
                continue
            for arg in rec.get("argv") or []:
                arg_str = str(arg).replace("\\", "/")
                if arg_str.endswith(".py"):
                    cand = Path(arg)
                    try:
                        if cand.is_absolute() and cand.resolve().is_relative_to(workspace.resolve()):
                            return cand.resolve().relative_to(workspace.resolve()).as_posix()
                    except OSError:
                        pass
                    rel_arg = arg_str.removeprefix("workspace/").lstrip("./")
                    if (workspace / rel_arg).is_file():
                        return rel_arg

    # 2. Fallback: scan workspace .py scripts mentioning the figure's filename.
    if workspace.is_dir():
        for py_file in sorted(workspace.rglob("*.py")):
            if not py_file.is_file() or py_file.stat().st_size > 256_000:
                continue
            try:
                text = py_file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if basename in text:
                return py_file.relative_to(workspace).as_posix()
    return None


def _revisions_dir(task_root: Path, rel_posix: str) -> Path:
    return task_root / "tools" / "figure_revisions" / _figure_storage_key(rel_posix)


def load_figure_revisions(task_root: Path, rel_posix: str) -> list[dict[str, Any]]:
    """Return archived immutable revisions for a figure."""
    manifest_path = _revisions_dir(task_root, rel_posix) / "manifest.json"
    if not manifest_path.is_file():
        return []
    try:
        data = read_json(manifest_path)
        rows = data.get("revisions") if isinstance(data, dict) else None
        return list(rows) if isinstance(rows, list) else []
    except Exception:
        return []


def snapshot_figure_revision(task_root: Path, figure_path: str, *, note: str = "") -> dict[str, Any]:
    """Snapshot the current figure bytes into immutable version history (deduped by SHA-256)."""
    workspace = (task_root / "workspace").resolve()
    rel_posix = _normalize_workspace_rel(figure_path)
    target = (workspace / Path(*PurePosixPath(rel_posix).parts)).resolve()
    if not target.is_relative_to(workspace) or not target.is_file():
        raise ValueError(f"Figure not found in workspace: {rel_posix!r}")
    ext = target.suffix.lower()
    if ext not in FIGURE_EXTENSIONS:
        raise ValueError(f"Unsupported figure extension: {ext!r}")

    raw = target.read_bytes()
    digest = _sha256_bytes(raw)
    rev_dir = _revisions_dir(task_root, rel_posix)
    rev_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = rev_dir / "manifest.json"
    revisions = load_figure_revisions(task_root, rel_posix)

    # Deduplicate if the latest archived revision already has identical bytes.
    if revisions and revisions[-1].get("sha256") == digest:
        return revisions[-1]

    version = len(revisions) + 1
    filename = f"v{version}{ext}"
    (rev_dir / filename).write_bytes(raw)
    entry = {
        "version": version,
        "filename": filename,
        "sha256": digest,
        "size_bytes": len(raw),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "note": note.strip()[:240],
    }
    revisions.append(entry)
    write_json(manifest_path, {"figure": rel_posix, "revisions": revisions})
    return entry


def read_figure_revision_bytes(task_root: Path, figure_path: str, version: int) -> tuple[Path, bytes]:
    """Read archived bytes for a specific historical revision version."""
    rel_posix = _normalize_workspace_rel(figure_path)
    revisions = load_figure_revisions(task_root, rel_posix)
    match = next((r for r in revisions if int(r.get("version", -1)) == int(version)), None)
    if match is None:
        raise ValueError(f"Revision v{version} not found for {rel_posix!r}")
    rev_dir = _revisions_dir(task_root, rel_posix).resolve()
    target = (rev_dir / str(match["filename"])).resolve()
    if not target.is_relative_to(rev_dir) or not target.is_file():
        raise ValueError("Archived revision file unavailable")
    return target, target.read_bytes()


def discover_figure_bundles(task_root: Path) -> list[dict[str, Any]]:
    """Discover all workspace figures with generator script, hash, and revision history."""
    workspace = (task_root / "workspace").resolve()
    if not workspace.is_dir():
        return []
    bundles: list[dict[str, Any]] = []
    for item in sorted(workspace.rglob("*")):
        if not item.is_file() or item.suffix.lower() not in FIGURE_EXTENSIONS:
            continue
        rel = item.relative_to(workspace).as_posix()
        # Skip internal scratch directories
        if rel.startswith("inspection-work/") or any(part.startswith(".") for part in PurePosixPath(rel).parts):
            continue
        try:
            raw = item.read_bytes()
        except OSError:
            continue
        revisions = load_figure_revisions(task_root, rel)
        bundles.append({
            "figure_id": rel,
            "path": rel,
            "name": item.name,
            "mount": "workspace",
            "sha256": _sha256_bytes(raw),
            "size_bytes": len(raw),
            "generator_script": _infer_generator_script(task_root, workspace, rel),
            "revisions": revisions,
        })
    return bundles


def build_figure_revision_feedback(
    figure_path: str,
    *,
    generator_script: str | None,
    items: list[dict[str, Any]],
) -> str:
    """Format structured canvas region annotations into a clean, general Agent revision request."""
    rel_posix = _normalize_workspace_rel(figure_path)
    if not items:
        raise ValueError("Provide at least one figure revision item")
    lines = [
        f"请修订图表 `workspace/{rel_posix}`，按以下标注清单逐项修改绘图代码并重新运行生成更新后的图表：",
    ]
    if generator_script:
        lines.append(f"- 关联绘图脚本：`workspace/{_normalize_workspace_rel(generator_script)}`")
    lines.append("- 修订清单：")
    for idx, item in enumerate(items, start=1):
        note = str(item.get("note") or "").strip()
        if not note:
            raise ValueError(f"Revision item #{idx} requires a non-empty note")
        region = ""
        if all(isinstance(item.get(k), (int, float)) for k in ("x", "y", "w", "h")):
            x = round(float(item["x"]) * 100)
            y = round(float(item["y"]) * 100)
            w = round(float(item["w"]) * 100)
            h = round(float(item["h"]) * 100)
            region = f" [标注区域: 左上({x}%, {y}%), 宽{w}% × 高{h}%]"
        lines.append(f"  {idx}. {note}{region}")
    lines.append(
        "修改完成后，请运行绘图脚本重新生成该图表（保持真实实验数据不变），"
        "如有报告引用该图请同步更新并完成交付。"
    )
    return "\n".join(lines)
