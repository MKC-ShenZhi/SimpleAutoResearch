"""Pure-Python self-contained academic HTML export for environments without Pandoc/LaTeX.

Renders workspace Markdown into a single standalone HTML file with Base64-embedded
local figures, print-ready academic typography (browser Print -> Save as PDF),
and preserved LaTeX math delimiters (with optional KaTeX auto-render).
Never claims or substitutes for compiled PDF output.
"""
from __future__ import annotations

import base64
import html
import mimetypes
from pathlib import Path
import re
from typing import Any, Callable

from simple_ar.core.artifacts import write_json
from simple_ar.core.schema_versions import SCHEMA_REPORT_EXPORT_HTML
from simple_ar.report.export import ReportExportError, _asset_path

_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}

_ACADEMIC_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Noto Sans SC", sans-serif;
  font-variant-numeric: lining-nums tabular-nums;
  font-feature-settings: "lnum" 1, "tnum" 1;
  font-size: 15px;
  line-height: 1.72;
  color: #1f2937;
  background: #ffffff;
  max-width: 860px;
  margin: 0 auto;
  padding: 2.2rem 2rem 3.5rem;
  overflow-wrap: break-word;
  word-wrap: break-word;
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3, h4, h5, h6 {
  font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei UI", "Noto Sans SC", sans-serif;
  color: #0f172a;
  font-weight: 650;
  margin-top: 1.65em;
  margin-bottom: 0.55em;
  line-height: 1.35;
}
h1 { font-size: 1.8rem; border-bottom: 1.5px solid #d1d5db; padding-bottom: 0.45rem; }
h2 { font-size: 1.32rem; border-bottom: 1px solid #e5e7eb; padding-bottom: 0.25rem; }
h3 { font-size: 1.1rem; }
p { margin: 0.72em 0; }
ol, ul { padding-left: 1.45em; }
li { margin: 0.35em 0; }
a { color: #1d4ed8; text-decoration: none; }
a:hover { text-decoration: underline; }
code {
  font-family: "JetBrains Mono", "Cascadia Code", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.88em;
  background: #f3f4f6;
  padding: 0.12em 0.35em;
  border-radius: 4px;
}
pre {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 0.9rem 1rem;
  overflow-x: auto;
  line-height: 1.48;
  max-width: 100%;
}
pre code { background: transparent; padding: 0; font-size: 0.86em; }
blockquote {
  margin: 1em 0;
  padding: 0.45rem 1rem;
  border-left: 3.5px solid #64748b;
  background: #f8fafc;
  color: #334155;
}
.table-wrap {
  width: 100%;
  overflow-x: auto;
  margin: 1.2rem 0;
  -webkit-overflow-scrolling: touch;
}
table {
  border-collapse: collapse;
  width: 100%;
  margin: 0;
  font-size: 0.91em;
  font-variant-numeric: lining-nums tabular-nums;
}
thead th {
  border-top: 2px solid #1f2937;
  border-bottom: 1.5px solid #1f2937;
  padding: 0.5rem 0.65rem;
  text-align: left;
  font-weight: 600;
  white-space: nowrap;
}
tbody td {
  border-bottom: 1px solid #e5e7eb;
  padding: 0.45rem 0.65rem;
  vertical-align: top;
}
tbody tr:last-child td { border-bottom: 2px solid #1f2937; }
figure {
  margin: 1.4rem auto;
  text-align: center;
  page-break-inside: avoid;
}
figure img {
  max-width: 100%;
  height: auto;
  border: 1px solid #e5e7eb;
  border-radius: 4px;
}
figcaption {
  margin-top: 0.45rem;
  font-size: 0.88em;
  color: #4b5563;
}
hr { border: 0; border-top: 1px solid #d1d5db; margin: 1.8rem 0; }
@media (max-width: 640px) {
  body { padding: 1.25rem 1.1rem 2.5rem; font-size: 14.5px; }
  h1 { font-size: 1.45rem; }
  h2 { font-size: 1.18rem; }
}
@media print {
  body { max-width: none; padding: 0; font-size: 11pt; }
  .table-wrap { overflow: visible; }
  pre, figure, table { break-inside: avoid; }
}
""".strip()

_KATEX_HEAD = """
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css" crossorigin="anonymous">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js" crossorigin="anonymous"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js" crossorigin="anonymous"
  onload="if (window.renderMathInElement) { renderMathInElement(document.body, { delimiters: [ {left: '$$', right: '$$', display: true}, {left: '\\\\[', right: '\\\\]', display: true}, {left: '$', right: '$', display: false}, {left: '\\\\(', right: '\\\\)', display: false} ], throwOnError: false }); }"></script>
""".strip()


def _data_uri_for_image(
    source_dir: Path,
    target: str,
    *,
    validate_asset: Callable[[Path], str | None] | None,
    resolve_image: Callable[[Path], Path] | None,
    embedded: list[str],
) -> str:
    cleaned = target.strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):
        cleaned = cleaned[1:-1].strip()
    if re.match(r"^(?:https?:|data:|//)", cleaned, flags=re.IGNORECASE):
        raise ReportExportError(f"Unsupported remote or data URI image target in standalone HTML export: {cleaned}")
    path = _asset_path(source_dir, cleaned, resolve_image=resolve_image)
    if validate_asset is not None:
        validate_asset(path)
    ext = path.suffix.lower()
    mime = _IMAGE_MIME.get(ext) or mimetypes.guess_type(path.name)[0]
    if mime is None or not mime.startswith("image/"):
        raise ReportExportError(f"Unsupported image format for standalone HTML export: {path.name}")
    raw = path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    embedded.append(cleaned)
    return f"data:{mime};base64,{b64}"


def _render_inline(
    text: str,
    *,
    image_resolver: Callable[[str], str],
) -> str:
    placeholders: list[str] = []

    def stash(fragment: str) -> str:
        idx = len(placeholders)
        placeholders.append(fragment)
        return f"\x00PH{idx}\x00"

    # 1. Protect inline code spans first.
    def _code_repl(match: re.Match[str]) -> str:
        return stash(f"<code>{html.escape(match.group(1))}</code>")

    work = re.sub(r"`([^`\n]+)`", _code_repl, text)

    # 2. Protect inline/display math delimiters so markdown formatting does not corrupt LaTeX.
    def _math_repl(match: re.Match[str]) -> str:
        return stash(html.escape(match.group(0)))

    work = re.sub(r"\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|(?<!\\)\$(?!\s)([^$\n]+?)(?<!\s)\$", _math_repl, work)

    # 3. Images: ![alt](target)
    def _img_repl(match: re.Match[str]) -> str:
        alt = html.escape(match.group(1))
        uri = image_resolver(match.group(2))
        return stash(f'<img src="{uri}" alt="{alt}">')

    work = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _img_repl, work)

    # 4. Links: [label](href)
    def _link_repl(match: re.Match[str]) -> str:
        label = html.escape(match.group(1))
        href = match.group(2).strip()
        if not re.match(r"^(?:https?://|mailto:|#)", href, flags=re.IGNORECASE):
            return stash(label)
        return stash(f'<a href="{html.escape(href, quote=True)}" rel="noopener noreferrer">{label}</a>')

    work = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _link_repl, work)

    # Escape remaining HTML, then apply simple bold/italic formatting.
    escaped = html.escape(work)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", escaped)

    for idx, fragment in enumerate(placeholders):
        escaped = escaped.replace(f"\x00PH{idx}\x00", fragment)
    return escaped


def _is_table_separator(line: str) -> bool:
    stripped = line.strip().strip("|")
    if not stripped or "-" not in stripped:
        return False
    return all(re.fullmatch(r":?-{2,}:?", cell.strip()) for cell in stripped.split("|"))


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _markdown_to_html_body(markdown_text: str, *, image_resolver: Callable[[str], str]) -> tuple[str, str]:
    lines = markdown_text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    inferred_title = ""
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block
        fence_match = re.match(r"^(`{3,}|~{3,})(.*)$", stripped)
        if fence_match:
            fence = fence_match.group(1)
            lang = html.escape(fence_match.group(2).strip())
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith(fence):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            cls = f' class="language-{lang}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_lines))}</code></pre>")
            continue

        # Display math block $$ ... $$
        if stripped.startswith("$$"):
            math_lines = [line]
            if stripped != "$$" and stripped.endswith("$$") and len(stripped) > 4:
                i += 1
            else:
                i += 1
                while i < n:
                    math_lines.append(lines[i])
                    if lines[i].strip().endswith("$$"):
                        i += 1
                        break
                    i += 1
            out.append(f'<div class="math-block">{html.escape(chr(10).join(math_lines))}</div>')
            continue

        # Headings
        heading_match = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            raw_heading = heading_match.group(2).strip()
            if level == 1 and not inferred_title:
                inferred_title = raw_heading
            out.append(f"<h{level}>{_render_inline(raw_heading, image_resolver=image_resolver)}</h{level}>")
            i += 1
            continue

        # Horizontal rule
        if re.fullmatch(r"(?:-{3,}|\*{3,}|_{3,})", stripped):
            out.append("<hr>")
            i += 1
            continue

        # Standalone figure image: ![caption](path)
        fig_match = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", stripped)
        if fig_match:
            caption = fig_match.group(1).strip()
            uri = image_resolver(fig_match.group(2))
            cap_html = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
            out.append(f'<figure><img src="{uri}" alt="{html.escape(caption)}">{cap_html}</figure>')
            i += 1
            continue

        # Pipe table
        if "|" in line and i + 1 < n and _is_table_separator(lines[i + 1]):
            headers = _split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_table_row(lines[i]))
                i += 1
            th_html = "".join(f"<th>{_render_inline(cell, image_resolver=image_resolver)}</th>" for cell in headers)
            body_rows = []
            for row in rows:
                padded = row + [""] * max(0, len(headers) - len(row))
                tds = "".join(
                    f"<td>{_render_inline(cell, image_resolver=image_resolver)}</td>"
                    for cell in padded[: len(headers)]
                )
                body_rows.append(f"<tr>{tds}</tr>")
            out.append(f'<div class="table-wrap"><table><thead><tr>{th_html}</tr></thead><tbody>{"".join(body_rows)}</tbody></table></div>')
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                quote_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            inner = "<br>".join(_render_inline(q, image_resolver=image_resolver) for q in quote_lines)
            out.append(f"<blockquote><p>{inner}</p></blockquote>")
            continue

        # Unordered / ordered list
        if re.match(r"^[-*+]\s+", stripped):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*+]\s+", lines[i]):
                item_text = re.sub(r"^\s*[-*+]\s+", "", lines[i]).strip()
                items.append(f"<li>{_render_inline(item_text, image_resolver=image_resolver)}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                item_text = re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip()
                items.append(f"<li>{_render_inline(item_text, image_resolver=image_resolver)}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        # Paragraph
        para_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith("#")
                or nxt.startswith(">")
                or nxt.startswith("```")
                or nxt.startswith("~~~")
                or nxt.startswith("$$")
                or re.match(r"^[-*+]\s+", nxt)
                or re.match(r"^\d+\.\s+", nxt)
                or ("|" in lines[i] and i + 1 < n and _is_table_separator(lines[i + 1]))
            ):
                break
            para_lines.append(nxt)
            i += 1
        out.append(f"<p>{_render_inline(' '.join(para_lines), image_resolver=image_resolver)}</p>")

    return "\n".join(out), inferred_title


HTML_THEMES: dict[str, dict[str, str]] = {
    "academic_paper": {
        "label": "Academic Paper",
        "css": "",
    },
    "systematic_review": {
        "label": "Systematic Review (PRISMA)",
        "css": (
            "body { max-width: 940px; }\n"
            "h1 { color: #0f172a; border-bottom: 2px solid #0284c7; }\n"
            "h2 { color: #0369a1; }\n"
            "thead th { background: #f0f9ff; border-top-color: #0284c7; border-bottom-color: #0284c7; }\n"
        ),
    },
    "engineering_rfc": {
        "label": "Engineering RFC / Evaluation",
        "css": (
            'body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", sans-serif; max-width: 960px; }\n'
            "h1 { border-bottom: 2px solid #18181b; letter-spacing: -0.01em; }\n"
            "pre { background: #0f172a; color: #e2e8f0; border-color: #1e293b; }\n"
            "pre code { color: #e2e8f0; }\n"
            "blockquote { border-left-color: #2563eb; background: #eff6ff; color: #1e3a8a; }\n"
        ),
    },
    "technical_report": {
        "label": "Technical Report",
        "css": (
            'body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", sans-serif; max-width: 920px; }\n'
            "h1 { border-bottom: 2px solid #059669; }\n"
            "thead th { background: #ecfdf5; }\n"
        ),
    },
}


_YAML_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
_YAML_TITLE_RE = re.compile(r'^\s*title\s*:\s*["\']?(.+?)["\']?\s*$', re.MULTILINE)


def _strip_yaml_frontmatter(markdown_text: str) -> tuple[str, str | None]:
    """Strip leading YAML frontmatter from Markdown and return (body, optional title)."""
    match = _YAML_FRONTMATTER_RE.match(markdown_text)
    if not match:
        return markdown_text, None
    fm_block = match.group(1)
    title_match = _YAML_TITLE_RE.search(fm_block)
    fm_title = title_match.group(1).strip() if title_match else None
    return markdown_text[match.end():], fm_title


def _parse_bibtex_entries(bib_path: Path) -> dict[str, str]:
    """Extract concise human-readable citations keyed by BibTeX citekey."""
    if not bib_path.is_file():
        return {}
    text = bib_path.read_text(encoding="utf-8", errors="replace")
    entries: dict[str, str] = {}
    for match in re.finditer(r"@\w+\s*\{\s*([^,\s]+)\s*,", text):
        key = match.group(1).strip()
        start = match.end()
        depth = 1
        pos = start
        while pos < len(text) and depth > 0:
            ch = text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1
        body = text[start : max(start, pos - 1)]

        def _field(name: str) -> str:
            m = re.search(rf"(?i)\b{name}\s*=\s*(\{{([^{{}}]*|\{{[^{{}}]*\}})*\}}|\"[^\"]*\")", body)
            if not m:
                return ""
            val = m.group(1).strip().strip("{}\"").replace("{", "").replace("}", "")
            return re.sub(r"\s+", " ", val).strip()

        author = _field("author")
        title = _field("title")
        year = _field("year")
        venue = _field("booktitle") or _field("journal") or _field("eprint")
        parts = [p for p in (author, f"({year})" if year else "", f'"{title}"' if title else "", venue) if p]
        entries[key] = ". ".join(parts) if parts else key
    return entries


def _resolve_latex_graphic_target(target: str, source_dir: Path, *, prefer_raster: bool = True) -> str:
    """Resolve a LaTeX \\includegraphics path.

    When ``prefer_raster=True`` (HTML export), prefer a sibling browser-embeddable
    raster image when the source references a ``.pdf`` or extensionless path.
    When ``prefer_raster=False`` (external PDF provenance), preserve explicit
    extensions and resolve extensionless names in standard pdfLaTeX order.
    """
    cleaned = target.strip()
    p = source_dir / cleaned
    if prefer_raster:
        if p.suffix.lower() == ".pdf" or not p.suffix:
            for ext in (".png", ".jpg", ".jpeg", ".svg", ".webp"):
                alt = p.with_suffix(ext)
                if alt.is_file():
                    return alt.relative_to(source_dir).as_posix()
        return cleaned
    if p.suffix and p.is_file():
        return cleaned
    if not p.suffix:
        for ext in (".pdf", ".png", ".jpg", ".jpeg"):
            alt = p.with_suffix(ext)
            if alt.is_file():
                return alt.relative_to(source_dir).as_posix()
    return cleaned


def _expand_latex_inputs(tex_text: str, source_dir: Path, *, depth: int = 0) -> str:
    """Safely expand workspace-local \\input{file} directives (bounded depth, no traversal)."""
    if depth >= 2:
        return tex_text
    base = source_dir.resolve()

    def _repl(match: re.Match[str]) -> str:
        raw_ref = match.group(1).strip()
        if not raw_ref or ".." in Path(raw_ref).parts:
            return ""
        cand = base / (raw_ref if raw_ref.endswith(".tex") else f"{raw_ref}.tex")
        try:
            resolved = cand.resolve(strict=True)
        except OSError:
            return ""
        if not resolved.is_relative_to(base) or not resolved.is_file():
            return ""
        return _expand_latex_inputs(resolved.read_text(encoding="utf-8", errors="replace"), base, depth=depth + 1)

    return re.sub(r"\\input\{([^}]+)\}", _repl, tex_text)


def latex_image_targets(tex_text: str, source_dir: Path, *, prefer_raster: bool = True) -> list[str]:
    """Extract unique resolved image targets referenced by \\includegraphics in LaTeX."""
    expanded = _expand_latex_inputs(tex_text, source_dir)
    lines = [re.sub(r"(?<!\\)%.*$", "", ln) for ln in expanded.splitlines()]
    clean = "\n".join(lines)
    targets: list[str] = []
    for match in re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", clean):
        resolved = _resolve_latex_graphic_target(match.group(1), source_dir, prefer_raster=prefer_raster)
        if resolved and resolved not in targets:
            targets.append(resolved)
    return targets


def _consume_balanced(text: str, pos: int, open_ch: str = "{", close_ch: str = "}") -> tuple[str, int] | None:
    """Read one balanced `{...}` or `[...]` group starting at `pos` (after optional whitespace)."""
    n = len(text)
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    if pos >= n or text[pos] != open_ch:
        return None
    depth = 1
    start = pos + 1
    pos += 1
    while pos < n and depth > 0:
        ch = text[pos]
        if ch == "\\" and pos + 1 < n:
            pos += 2
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
        pos += 1
    if depth != 0:
        return None
    return text[start : pos - 1], pos


def _strip_latex_commands(text: str, commands: set[str], *, req_args: int = 1) -> str:
    """Remove LaTeX commands with optional `[...]` and `req_args` brace-balanced `{...}` arguments."""
    pattern = re.compile(r"\\(" + "|".join(sorted(commands, key=len, reverse=True)) + r")(?![A-Za-z])\*?")
    out: list[str] = []
    pos = 0
    while True:
        match = pattern.search(text, pos)
        if not match:
            out.append(text[pos:])
            break
        out.append(text[pos : match.start()])
        cursor = match.end()
        while True:
            opt = _consume_balanced(text, cursor, "[", "]")
            if opt is None:
                break
            cursor = opt[1]
        for _ in range(req_args):
            grp = _consume_balanced(text, cursor, "{", "}")
            if grp is None:
                break
            cursor = grp[1]
        pos = cursor
    return "".join(out)


def _convert_latex_tabulars(text: str) -> str:
    """Convert `tabular`, `tabular*`, and `tabularx` environments to Markdown tables with brace-balanced col specs."""
    start_re = re.compile(r"\\begin\{(tabular\*?|tabularx)\}")
    out: list[str] = []
    pos = 0
    while True:
        match = start_re.search(text, pos)
        if not match:
            out.append(text[pos:])
            break
        out.append(text[pos : match.start()])
        env = match.group(1)
        end_tag = f"\\end{{{env}}}"
        end_idx = text.find(end_tag, match.end())
        if end_idx == -1:
            out.append(text[match.start() :])
            break

        cursor = match.end()
        # Optional vertical alignment [t|b|c]
        opt = _consume_balanced(text, cursor, "[", "]")
        if opt is not None:
            cursor = opt[1]
        # tabular* / tabularx take {width}{colspec}; tabular takes {colspec}
        arg_count = 2 if env in {"tabular*", "tabularx"} else 1
        for _ in range(arg_count):
            grp = _consume_balanced(text, cursor, "{", "}")
            if grp is not None:
                cursor = grp[1]

        raw_tab = text[cursor:end_idx]
        # Strip table rule / spacing macros cleanly
        raw_tab = _strip_latex_commands(raw_tab, {"cline", "cmidrule", "addlinespace", "setlength", "renewcommand"}, req_args=1)
        raw_tab = re.sub(r"\\(?:toprule|midrule|bottomrule|hline|noalign\{[^}]*\})(?:\[[^\]]*\])?", "", raw_tab)
        # Unwrap \multicolumn{n}{spec}{content} -> content
        mc_re = re.compile(r"\\multicolumn(?![A-Za-z])")
        while True:
            m_mc = mc_re.search(raw_tab)
            if not m_mc:
                break
            c = m_mc.end()
            g1 = _consume_balanced(raw_tab, c)
            g2 = _consume_balanced(raw_tab, g1[1]) if g1 else None
            g3 = _consume_balanced(raw_tab, g2[1]) if g2 else None
            if not g3:
                break
            raw_tab = raw_tab[: m_mc.start()] + g3[0] + raw_tab[g3[1] :]

        rows = [r.strip() for r in re.split(r"\\\\(?:[ \t]*\[[^\]]*\])?", raw_tab) if r.strip()]
        md_rows: list[str] = []
        col_count = 0
        for row in rows:
            cells = [re.sub(r"\s+", " ", c.strip()).replace("|", "\\|") for c in re.split(r"(?<!\\)&", row)]
            if not any(cells):
                continue
            if not md_rows:
                col_count = len(cells)
                md_rows.append("| " + " | ".join(cells) + " |")
                md_rows.append("| " + " | ".join("---" for _ in range(col_count)) + " |")
            else:
                padded = (cells + [""] * col_count)[:col_count]
                md_rows.append("| " + " | ".join(padded) + " |")
        if md_rows:
            out.append("\n\n" + "\n".join(md_rows) + "\n\n")
        pos = end_idx + len(end_tag)
    return "".join(out)


def _collect_latex_labels(body: str, *, source_dir: Path, stem: str | None = None) -> dict[str, tuple[str, str]]:
    """Map LaTeX \\label{key} to (number, kind) using adjacent .aux when present, else source counters."""
    labels: dict[str, tuple[str, str]] = {}

    def _infer_kind(key: str, default: str = "section") -> str:
        low = key.lower()
        if low.startswith(("fig:", "fig-", "figure:")):
            return "figure"
        if low.startswith(("tab:", "tab-", "tbl:", "table:")):
            return "table"
        if low.startswith(("eq:", "eq-", "eqn:")):
            return "equation"
        return default

    # 1. Structural scan over body as fallback counters
    sec, subsec, subsub, fig, tab, eq = 0, 0, 0, 0, 0, 0
    current_num, current_kind = "", "section"
    env_stack: list[str] = []
    token_re = re.compile(
        r"\\(section|subsection|subsubsection)\*?\{|"
        r"\\(begin|end)\{(figure\*?|table\*?|equation\*?|align\*?)\}|"
        r"\\label\{([^}]+)\}"
    )
    for m in token_re.finditer(body):
        if m.group(1):
            cmd = m.group(1)
            if cmd == "section":
                sec += 1
                subsec = 0
                subsub = 0
                current_num, current_kind = str(sec), "section"
            elif cmd == "subsection":
                subsec += 1
                subsub = 0
                current_num, current_kind = f"{sec}.{subsec}", "section"
            else:
                subsub += 1
                current_num, current_kind = f"{sec}.{subsec}.{subsub}", "section"
        elif m.group(2):
            action, env = m.group(2), m.group(3).rstrip("*")
            if action == "begin":
                env_stack.append(env)
                if env == "figure":
                    fig += 1
                    current_num, current_kind = str(fig), "figure"
                elif env == "table":
                    tab += 1
                    current_num, current_kind = str(tab), "table"
                elif env in {"equation", "align"}:
                    eq += 1
                    current_num, current_kind = str(eq), "equation"
            elif env_stack:
                env_stack.pop()
        elif m.group(4):
            key = m.group(4).strip()
            if key and current_num:
                labels[key] = (current_num, _infer_kind(key, current_kind))

    # 2. Prefer exact compiled numbers from adjacent .aux file if present
    aux_candidates = [source_dir / f"{stem}.aux"] if stem else []
    aux_candidates.extend(sorted(source_dir.glob("*.aux")))
    for aux_path in aux_candidates:
        if not aux_path.is_file():
            continue
        try:
            aux_text = aux_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for am in re.finditer(r"\\newlabel\{([^}]+)\}\{\{([^}]*)\}", aux_text):
            key, num = am.group(1).strip(), am.group(2).strip()
            if key and num:
                labels[key] = (num, _infer_kind(key, labels.get(key, ("", "section"))[1]))
        if labels:
            break
    return labels


def _latex_to_markdown_for_html(
    tex_text: str, *, source_dir: Path, stem: str | None = None
) -> tuple[str, str | None]:
    """Convert a LaTeX manuscript (`.tex` + optional `references.bib`) to Markdown for HTML export."""
    expanded = _expand_latex_inputs(tex_text, source_dir)
    # Strip % comments (not escaped \%)
    lines = [re.sub(r"(?<!\\)%.*$", "", ln) for ln in expanded.splitlines()]
    clean = "\n".join(lines)

    # Extract \title{...} with balanced braces
    tex_title: str | None = None
    m_title = re.search(r"\\title(?![A-Za-z])", clean)
    if m_title:
        c = m_title.end()
        opt = _consume_balanced(clean, c, "[", "]")
        if opt is not None:
            c = opt[1]
        grp = _consume_balanced(clean, c)
        if grp is not None:
            tex_title = re.sub(r"\\\\", " ", grp[0])
            tex_title = re.sub(r"\s+", " ", tex_title).strip()

    body_match = re.search(r"\\begin\{document\}(.*?)\\end\{document\}", clean, re.DOTALL)
    body = body_match.group(1) if body_match else clean

    # Collect \label{...} numbers BEFORE stripping \label commands
    label_map = _collect_latex_labels(body, source_dir=source_dir, stem=stem)

    # Strip ACM/LaTeX frontmatter metadata and non-content environments inside \begin{document}
    body = re.sub(r"\\begin\{CCSXML\}.*?\\end\{CCSXML\}", "", body, flags=re.DOTALL)
    body = _strip_latex_commands(body, {"renewcommand", "newcommand", "setlength", "addtolength", "setcounter"}, req_args=2)
    body = _strip_latex_commands(
        body,
        {
            "title", "subtitle", "author", "affiliation", "institution", "city", "country",
            "email", "orcid", "keywords", "ccsdesc", "setcopyright", "copyrightyear",
            "acmYear", "acmDOI", "acmISBN", "acmConference", "acmBooktitle",
            "acmPrice", "acmSubmissionID", "shortauthors", "Description",
            "thanks", "titlenote", "subtitlenote", "authornote", "authornotemark",
            "received", "label", "bibliographystyle", "bibliography", "vspace", "hspace",
            "pagestyle", "thispagestyle", "settopmatter",
        },
        req_args=1,
    )

    # Resolve cross-references (\ref, \eqref, \autoref, \cref, \Cref)
    _KIND_PREFIX = {"section": "Section", "figure": "Figure", "table": "Table", "equation": "Equation"}

    def _ref_repl(match: re.Match[str]) -> str:
        cmd = match.group(1)
        keys = [k.strip() for k in match.group(2).split(",") if k.strip()]
        out_refs: list[str] = []
        for k in keys:
            num, kind = label_map.get(k, (k.split(":")[-1], "section"))
            if cmd == "eqref":
                out_refs.append(f"({num})")
            elif cmd in {"autoref", "Cref", "cref"}:
                prefix = _KIND_PREFIX.get(kind, "Section")
                if cmd == "cref":
                    prefix = prefix.lower()
                out_refs.append(f"{prefix} {num}")
            else:
                out_refs.append(num)
        return ", ".join(out_refs)

    body = re.sub(r"\\(eq|auto|[Cc])?ref\{([^}]+)\}", lambda m: _ref_repl(
        re.match(r"\\([A-Za-z]+)\{([^}]+)\}", m.group(0))  # type: ignore[arg-type]
    ), body)

    # Resolve citations against adjacent references.bib if present
    bib_entries = _parse_bibtex_entries(source_dir / "references.bib")
    cited_order: list[str] = []

    def _cite_repl(match: re.Match[str]) -> str:
        kind = match.group(1)
        keys = [k.strip() for k in match.group(2).split(",") if k.strip()]
        parts_c: list[str] = []
        for k in keys:
            if k not in cited_order:
                cited_order.append(k)
            num = cited_order.index(k) + 1
            if kind == "t" and k in bib_entries:
                first = bib_entries[k].split(".")[0].split(" and ")[0].strip()
                parts_c.append(f"{first} [{num}]" if first else f"[{num}]")
            else:
                parts_c.append(str(num))
        if kind == "t":
            return ", ".join(parts_c)
        return f"[{', '.join(parts_c)}]"

    body = re.sub(r"\\cite([pt]?)(?:\[[^\]]*\])*\{([^}]+)\}", _cite_repl, body)

    # Convert tabular / tabular* / tabularx environments with brace-balanced colspecs
    body = _convert_latex_tabulars(body)

    # Convert \includegraphics to Markdown image (preferring adjacent .png if .pdf is referenced)
    def _img_repl(match: re.Match[str]) -> str:
        target = _resolve_latex_graphic_target(match.group(1), source_dir)
        return f"\n\n![Figure]({target})\n\n"

    body = re.sub(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", _img_repl, body)

    # Convert display math environments into KaTeX-compatible $$ ... $$ blocks
    def _eq_repl(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        return f"\n\n$$\n{inner}\n$$\n\n" if inner else ""

    def _aligned_repl(match: re.Match[str]) -> str:
        env = match.group(1).rstrip("*")
        inner = match.group(2).strip()
        if not inner:
            return ""
        katex_env = {"align": "aligned", "gather": "gathered"}.get(env, env)
        return f"\n\n$$\n\\begin{{{katex_env}}}\n{inner}\n\\end{{{katex_env}}}\n$$\n\n"

    body = re.sub(r"\\begin\{equation\*?\}(.*?)\\end\{equation\*?\}", _eq_repl, body, flags=re.DOTALL)
    body = re.sub(
        r"\\begin\{(align\*?|aligned|gather\*?|gathered|multline\*?)\}(.*?)\\end\{\1\}",
        _aligned_repl,
        body,
        flags=re.DOTALL,
    )
    body = re.sub(r"\\\[(.*?)\\\]", _eq_repl, body, flags=re.DOTALL)

    # Structural blocks
    body = re.sub(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", r"\n\n## Abstract\n\n\1\n\n", body, flags=re.DOTALL)
    body = re.sub(r"\\begin\{acks\}(.*?)\\end\{acks\}", r"\n\n## Acknowledgments\n\n\1\n\n", body, flags=re.DOTALL)
    body = re.sub(r"\\section\*?\{([^}]+)\}", r"\n\n## \1\n\n", body)
    body = re.sub(r"\\subsection\*?\{([^}]+)\}", r"\n\n### \1\n\n", body)
    body = re.sub(r"\\subsubsection\*?\{([^}]+)\}", r"\n\n#### \1\n\n", body)
    body = re.sub(r"\\paragraph\*?\{([^}]+)\}", r"\n\n**\1.** ", body)
    body = re.sub(r"\\caption\{((?:[^{}]|\{[^{}]*\})*)\}", r"\n\n*\1*\n\n", body)
    body = re.sub(r"\\item(?:\[[^\]]*\])?\s+", "\n- ", body)
    body = re.sub(r"\\textbf\{((?:[^{}]|\{[^{}]*\})*)\}", r"**\1**", body)
    body = re.sub(r"\\(?:textit|emph)\{((?:[^{}]|\{[^{}]*\})*)\}", r"*\1*", body)
    body = re.sub(r"\\texttt\{((?:[^{}]|\{[^{}]*\})*)\}", r"`\1`", body)
    body = re.sub(r"\\href\{([^}]+)\}\{([^}]+)\}", r"[\2](\1)", body)
    body = re.sub(r"\\url\{([^}]+)\}", r"`\1`", body)
    # Strip zero-arg layout switches & environment wrappers while keeping content
    body = re.sub(
        r"\\(?:maketitle|tableofcontents|centering|raggedright|raggedleft|noindent|clearpage|newpage|"
        r"smallskip|medskip|bigskip|tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|huge|Huge)(?![A-Za-z])",
        "",
        body,
    )
    body = re.sub(r"\\(?:begin|end)\{(?:figure\*?|table\*?|itemize|enumerate|description|center|quote|minipage)\}(?:\[[^\]]*\])*(?:\{[^}]*\})?", "", body)

    # Collapse multi-line bullet continuations inside list items so Markdown does not split <li> + <p>
    body = re.sub(r"(?m)^(- [^\n]+)\n(?![ \t]*(?:\n|- |##|\$\$|\||!\[))([ \t]+\S[^\n]*)", lambda m: f"{m.group(1)} {m.group(2).strip()}", body)

    # Protect math spans ($...$, $$...$$) so LaTeX prose typography rules never corrupt KaTeX math
    # (in particular, `\%` inside math MUST stay `\%` so KaTeX does not treat `%` as a comment!)
    math_stash: list[str] = []

    def _stash_math(match: re.Match[str]) -> str:
        idx = len(math_stash)
        math_stash.append(match.group(0))
        return f"\x00MTH{idx}\x00"

    body = re.sub(r"\$\$[\s\S]+?\$\$|(?<!\\)\$(?!\s)([^$\n]+?)(?<!\s)\$", _stash_math, body)

    # Prose-only LaTeX typography cleanup: quotes, dashes, control spaces, escaped punctuation
    body = body.replace("``", "\u201c").replace("''", "\u201d")
    body = re.sub(r"(?<![`\\])`([A-Za-z0-9])", "\u2018\\1", body)
    body = re.sub(r"\\ +", " ", body)
    # Convert em/en dashes outside Markdown table separator rows (`|---|---|`)
    prose_lines: list[str] = []
    for ln in body.splitlines():
        if _is_table_separator(ln):
            prose_lines.append(ln)
        else:
            ln = re.sub(r"(?<!-)---(?!-)", "\u2014", ln)
            ln = re.sub(r"(?<!-)--(?!-)", "\u2013", ln)
            prose_lines.append(ln)
    body = "\n".join(prose_lines)
    body = body.replace("\\%", "%").replace("\\_", "_").replace("\\&", "&").replace("~", " ")

    for idx, frag in enumerate(math_stash):
        body = body.replace(f"\x00MTH{idx}\x00", frag)

    parts = []
    if tex_title:
        parts.append(f"# {tex_title}\n")
    parts.append(body.strip())
    if cited_order:
        ref_lines = ["\n## References\n"]
        for idx, key in enumerate(cited_order, 1):
            ref_lines.append(f"{idx}. {bib_entries.get(key, key)}")
        parts.append("\n".join(ref_lines))
    return "\n\n".join(parts), tex_title


def export_html_report(
    source_dir: Path,
    output_dir: Path,
    *,
    title: str | None = None,
    body_name: str = "report.md",
    theme: str = "academic_paper",
    badges: list[dict[str, Any]] | None = None,
    validate_asset: Callable[[Path], str | None] | None = None,
    resolve_image: Callable[[Path], Path] | None = None,
    include_katex_cdn: bool = True,
) -> dict[str, Any]:
    """Export workspace Markdown or LaTeX (`.tex`) + referenced images into a standalone academic HTML file."""
    if theme not in HTML_THEMES:
        raise ReportExportError(
            f"Unsupported HTML theme {theme!r}; choose from {', '.join(sorted(HTML_THEMES))}"
        )
    source_dir = Path(source_dir).resolve()
    output_dir = Path(output_dir).resolve()
    source_path = source_dir / body_name
    if not source_path.is_file():
        raise ReportExportError(f"Report source not found: {source_path}")
    raw_text = source_path.read_text(encoding="utf-8")
    if source_path.suffix.lower() == ".tex":
        markdown_text, fm_title = _latex_to_markdown_for_html(
            raw_text, source_dir=source_dir, stem=source_path.stem
        )
    else:
        markdown_text, fm_title = _strip_yaml_frontmatter(raw_text)

    embedded_images: list[str] = []

    def resolve_img(target: str) -> str:
        return _data_uri_for_image(
            source_dir,
            target,
            validate_asset=validate_asset,
            resolve_image=resolve_image,
            embedded=embedded_images,
        )

    body_html, inferred_title = _markdown_to_html_body(markdown_text, image_resolver=resolve_img)
    doc_title = (title or inferred_title or fm_title or source_path.stem).strip()
    katex_block = _KATEX_HEAD if include_katex_cdn else ""
    theme_css = HTML_THEMES[theme]["css"]
    from simple_ar.report.verification_badge import render_badges_html

    badges_html = render_badges_html(badges)
    document = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{html.escape(doc_title)}</title>\n"
        f"  <style>\n{_ACADEMIC_CSS}\n{theme_css}\n  </style>\n"
        + (f"  {katex_block}\n" if katex_block else "")
        + "</head>\n"
        "<body>\n"
        "<article>\n"
        f"{badges_html}"
        f"{body_html}\n"
        "</article>\n"
        "</body>\n"
        "</html>\n"
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "source.md").write_text(markdown_text, encoding="utf-8")
    (output_dir / "index.html").write_text(document, encoding="utf-8")
    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_REPORT_EXPORT_HTML,
        "status": "exported",
        "format": "html",
        "theme": theme,
        "compiled": False,
        "title": doc_title,
        "source": body_name,
        "html": "index.html",
        "embedded_images": list(dict.fromkeys(embedded_images)),
        "self_contained": True,
        "note": "Standalone academic HTML with Base64-embedded figures; does not substitute for compiled PDF.",
    }
    write_json(output_dir / "export.json", manifest)
    return manifest
