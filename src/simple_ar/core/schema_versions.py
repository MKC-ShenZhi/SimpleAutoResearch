"""Centralized registry of persisted schema versions and internal protocol labels.

Keeping active on-disk ``schema_version`` strings and runtime protocol tags in
one zero-dependency module avoids scattering undocumented magic strings across
gateways while preserving strict backward compatibility with saved sessions.

User-facing surfaces (UI copy, CLI messages, docs) should display clear domain
terms from :data:`PROTOCOL_LABELS` via :func:`describe_protocol` rather than
raw internal ``*.vN`` tags.
"""
from __future__ import annotations

from typing import Final

# ── Active persisted JSON artifact schemas ───────────────────────────────────
SCHEMA_SESSION_MANIFEST: Final[str] = "session_manifest.v2"
SCHEMA_BUDGET_LEDGER: Final[str] = "budget_ledger.v1"
SCHEMA_PROCESS_INVOCATION: Final[str] = "process_invocation.v1"
SCHEMA_SSH_REMOTE: Final[str] = "ssh_remote.v1"
SCHEMA_REPORT_EXPORT: Final[str] = "report_export.v1"
SCHEMA_REPORT_EXPORT_HTML: Final[str] = "report_export_html.v1"
SCHEMA_REVIEW_REPORT: Final[str] = "review_report.v1"
SCHEMA_DELIVERY_REVIEW: Final[str] = "delivery_review.v3"
SCHEMA_DOCUMENT_BUNDLE: Final[str] = "document_bundle.v1"
SCHEMA_FIGURE_BUNDLE: Final[str] = "figure_bundle.v1"
SCHEMA_PUBLICATION_BYTES: Final[str] = "publication_bytes.v1"

# ── Active runtime & inspection protocol identifiers ─────────────────────────
PROTOCOL_WORKING_CONTEXT: Final[str] = "working.v4"
PROTOCOL_WORK_LIFECYCLE: Final[str] = "integrated.v3"
PROTOCOL_DELIVERY_REVIEW: Final[str] = "task.v5"
PROTOCOL_ECONOMIC_CHECKPOINT: Final[str] = "economic.v3"
PROTOCOL_NATIVE_HISTORY: Final[str] = "closed_observations.v1"
PROTOCOL_SHARED_EXECUTION: Final[str] = "shared.v2"
PROTOCOL_INSPECTION_EVIDENCE: Final[str] = "presented.v6"
PROTOCOL_INSPECTION_MATERIAL: Final[str] = "operations.v3"
PROTOCOL_PRIORITY_SOURCE: Final[str] = "priority.v4"

# Compatibility sets accepted when reading/resuming previously saved sessions.
SHARED_EXECUTION_PROTOCOLS: Final[frozenset[str]] = frozenset({"shared.v1", PROTOCOL_SHARED_EXECUTION})
WORK_MATERIAL_POLICIES: Final[frozenset[str]] = frozenset({"operations.v1", PROTOCOL_INSPECTION_MATERIAL})
PRIORITY_SOURCE_POLICIES: Final[frozenset[str]] = frozenset({PROTOCOL_PRIORITY_SOURCE})
PRESENTED_EVIDENCE_POLICIES: Final[frozenset[str]] = frozenset({PROTOCOL_INSPECTION_EVIDENCE})
INTEGRATED_WORK_LIFECYCLE_SET: Final[frozenset[str]] = frozenset({PROTOCOL_WORK_LIFECYCLE})

# Human-readable domain labels for diagnostics / UI surfaces (no raw *.vN jargon).
PROTOCOL_LABELS: Final[dict[str, str]] = {
    PROTOCOL_WORKING_CONTEXT: "Working Context",
    PROTOCOL_WORK_LIFECYCLE: "Integrated Research Lifecycle",
    PROTOCOL_DELIVERY_REVIEW: "Independent Delivery Review",
    PROTOCOL_ECONOMIC_CHECKPOINT: "Economic Memory Checkpointing",
    PROTOCOL_NATIVE_HISTORY: "Closed-Observation Turn History",
    PROTOCOL_SHARED_EXECUTION: "Shared Sandboxed Execution",
    PROTOCOL_INSPECTION_EVIDENCE: "Presented Evidence Verification",
    PROTOCOL_INSPECTION_MATERIAL: "Operational Material Inspection",
    PROTOCOL_PRIORITY_SOURCE: "Priority Source Priming",
    SCHEMA_SESSION_MANIFEST: "Session Manifest",
    SCHEMA_BUDGET_LEDGER: "Budget Ledger",
    SCHEMA_PROCESS_INVOCATION: "Process Execution Receipt",
    SCHEMA_SSH_REMOTE: "Remote SSH Execution Receipt",
    SCHEMA_REPORT_EXPORT: "Publication Export Manifest",
    SCHEMA_REPORT_EXPORT_HTML: "Academic HTML Export Manifest",
    SCHEMA_REVIEW_REPORT: "Visual Inspection Report",
    SCHEMA_DELIVERY_REVIEW: "Delivery Review Context",
    SCHEMA_DOCUMENT_BUNDLE: "Ingested Document Bundle",
}


def describe_protocol(identifier: str) -> str:
    """Return a clean human-readable label for a protocol or schema tag."""
    if identifier in PROTOCOL_LABELS:
        return PROTOCOL_LABELS[identifier]
    base = identifier.split(".", 1)[0].replace("_", " ").strip()
    return base.title() if base else identifier
