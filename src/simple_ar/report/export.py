"""Export existing report artifacts through Pandoc, without running research."""
from __future__ import annotations

from copy import deepcopy
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unicodedata
from typing import Any, Callable, Literal
from urllib.parse import unquote, urlsplit


class ReportExportError(ValueError):
    pass


class ReportExportResourceError(ReportExportError):
    """Resource owner refused further dispatch; do not attempt later checks."""
    failure_kind = 'resource_exhausted'


def validate_publication_checks(checks: dict[str, Any]) -> None:
    """Bound user literals only; no policy discovery, regex or inferred identity."""
    if not isinstance(checks, dict) or not checks or set(checks) - {'max_pages', 'forbidden_identifiers'}:
        raise ReportExportError('checks requires max_pages and/or forbidden_identifiers')
    if 'max_pages' in checks and (type(checks['max_pages']) is not int or checks['max_pages'] < 1):
        raise ReportExportError('max_pages must be a positive integer')
    if 'forbidden_identifiers' in checks:
        items = checks['forbidden_identifiers']
        if (not isinstance(items, list) or not 1 <= len(items) <= 32
                or any(not isinstance(item, str) or not item.strip() or len(item) > 200
                       or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in item) for item in items)
                or len(set(items)) != len(items)):
            raise ReportExportError('forbidden_identifiers requires 1 to 32 unique nonblank literals, at most 200 characters each, without control characters')


def publication_template_inputs(root: Path, template: dict[str, Any]) -> dict[str, Path]:
    """Explicit, flat trusted-TeX bundle; no discovery, downloads or scripts.

    Paths are relative to the manuscript, companions to the template directory.
    Copy companions to the project root so ordinary TeX class/style lookup works.
    This bounds imported bytes, not the behavior of trusted TeX or installed packages.
    """
    root = root.resolve()
    name = template['path']
    relative = Path(name)
    if (relative.is_absolute() or '\\' in name or '..' in relative.parts
            or relative.suffix.lower() not in {'.tex', '.latex'}):
        raise ReportExportError('Use a manuscript-relative Pandoc .tex/.latex template without traversal')
    assets = template.get('assets', [])
    if len(assets) > 32 or len({item.lower() for item in assets}) != len(assets):
        raise ReportExportError('Template companions must be unique, at most 32 files')
    files = {'template.latex': root / relative}
    for asset in assets:
        if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}', asset)
                or Path(asset).suffix.lower() not in {'.cls', '.sty', '.bst', '.tex', '.png', '.jpg', '.jpeg', '.pdf'}
                or asset.lower() in {'main.tex', 'main.pdf', 'body.tex', 'references.bib', 'source.md', 'template.latex'}):
            raise ReportExportError('Unsupported or reserved template companion filename')
        files[asset] = root / relative.parent / asset
    total = 0
    for target, path in files.items():
        resolved = path.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file():
            raise ReportExportError('Missing or out-of-scope template input: ' + str(path))
        if any(part.startswith('.') for part in (*path.relative_to(root).parts, *resolved.relative_to(root).parts)):
            raise ReportExportError('Private template inputs are not supported')
        total += resolved.stat().st_size
        if total > 16_000_000:
            raise ReportExportError('Template bundle exceeds 16 MB')
    text = files['template.latex'].read_text(encoding='utf-8')
    header_hook = re.search(r'\$for\(header-includes\)\$\s*\$header-includes\$\s*\$endfor\$', text)
    if ('$body$' not in text or header_hook is None or r'\begin{document}' not in text
            or not header_hook.end() <= text.index(r'\begin{document}') < text.index('$body$')):
        raise ReportExportError('Pandoc template requires $body$ and the standard header-includes hook in the preamble')
    # Pandoc partials could read an unlisted file during template expansion.
    # Support variables/conditionals/loops only, not partial/function syntax.
    # Consume every slot in order, including escaped literal dollars ($$), so
    # parentheses in ordinary TeX between slots are not mistaken for partials.
    directives = [match[1] for match in re.finditer(r'\$\$|\$([^$]*)\$', text) if match[1] is not None]
    # Reject alternative braced directives as well, so a partial cannot evade
    # this deliberately narrow dialect. No fallback to Pandoc's partial search.
    if '${' in text or any(('(' in item or ')' in item)
            and not re.fullmatch(r'(?:if|elseif|for)\([A-Za-z0-9_.-]+\)', item) for item in directives):
        raise ReportExportError('Pandoc template partials/functions are not supported; inline them explicitly')
    if template.get('engine', 'pdflatex') not in {'pdflatex', 'xelatex'}:
        raise ReportExportError('Supported template engines: pdflatex, xelatex; BibTeX only')
    if template.get('top_level_division') not in {None, 'section', 'chapter', 'part'}:
        raise ReportExportError('Supported top-level divisions: section, chapter, part')
    return files


def _run(argv: list[str], *, cwd: Path, text: str | None = None, timeout: int = 60,
         env: dict[str, str] | None = None) -> str:
    result = subprocess.run(argv, cwd=cwd, input=text, text=True, encoding="utf-8",
                            errors="replace", capture_output=True, timeout=timeout, env=env)
    if result.returncode:
        raise ReportExportError(f"{Path(argv[0]).name} failed: {(result.stderr or result.stdout)[-2500:]}")
    return result.stdout


def _nodes(value: Any):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _nodes(item)
    elif isinstance(value, list):
        for item in value:
            yield from _nodes(item)


def _asset_path(root: Path, target: str, *, resolve_image: Callable[[Path], Path] | None = None) -> Path:
    url = urlsplit(target)
    # Native Windows drive paths are local paths, not URL schemes. Only the
    # explicit authority resolver may admit them (including another drive).
    native_absolute = resolve_image is not None and len(url.scheme) == 1 and Path(target).is_absolute()
    if (url.scheme and not native_absolute) or url.netloc or url.query or url.fragment:
        raise ReportExportError(f"Export requires a local image inside the report directory: {target}")
    candidate = root / unquote(target if native_absolute else url.path)
    path = resolve_image(candidate) if resolve_image is not None else candidate.resolve()
    if (resolve_image is None and not path.is_relative_to(root)) or not path.is_file():
        raise ReportExportError(f"Missing or out-of-scope report image: {target}")
    if path.suffix.lower() not in {".svg", ".png", ".jpg", ".jpeg", ".pdf"}:
        raise ReportExportError(f"Unsupported report image format: {path.suffix}")
    return path


def report_image_targets(markdown: str) -> list[str]:
    """Parse CommonMark images, including reference links, excluding code."""
    from markdown_it import MarkdownIt
    def images(tokens):
        for token in tokens:
            if token.type == 'image':
                yield token.attrGet('src')
            if token.children:
                yield from images(token.children)
    return list(dict.fromkeys(images(MarkdownIt().parse(markdown))))


def missing_report_images(markdown: str, required: list[str]) -> list[str]:
    """Compare declared body assets with actual CommonMark image nodes."""
    import posixpath
    from urllib.parse import unquote
    normalize = lambda value: posixpath.normpath(unquote(value))
    present = {normalize(path) for path in report_image_targets(markdown)}
    return [path for path in required if normalize(path) not in present]


def _copy_image(source: Path, output: Path, index: int | str, *, convert_svg: bool = True,
                runner: Callable | None = None,
                validate_asset: Callable[[Path], str | None] | None = None) -> str:
    assets = output / "figures"
    assets.mkdir(exist_ok=True)
    target = assets / f"figure-{index}{source.suffix.lower()}"
    digest = validate_asset(source) if validate_asset is not None else None
    content = source.read_bytes()
    if digest is not None and hashlib.sha256(content).hexdigest() != digest:
        raise ReportExportError('Image input changed during copying')
    target.write_bytes(content)
    if source.suffix.lower() == ".svg":
        # Framework figures are self-contained. Do not follow external image or
        # stylesheet references while converting a supplied SVG.
        text = content.decode('utf-8')
        references = re.findall(r"url\(([^)]*)\)", text, re.I)
        if re.search(r"<!DOCTYPE[^>]*\[|<!ENTITY|@import|<\?xml-stylesheet", text, re.I) or any(
            not css.strip().strip("'\"").startswith("#") for css in references
        ):
            raise ReportExportError("SVG contains external resource references; use a self-contained figure.")
        # Plotting libraries can emit an external DTD declaration even when
        # every rendered element is self-contained. Remove that declaration
        # before parsing/conversion; do not fetch it or allow internal entities.
        normalized = re.sub(r"<!DOCTYPE[^>]*>", "", text, flags=re.I)
        import xml.etree.ElementTree as ET
        try:
            svg = ET.fromstring(normalized)
        except ET.ParseError as exc:
            raise ReportExportError("Malformed SVG image.") from exc
        if svg.tag not in {"svg", "{http://www.w3.org/2000/svg}svg"} or any(
            element.tag.rsplit("}", 1)[-1] in {"script", "foreignObject"} for element in svg.iter()
        ):
            raise ReportExportError("Export requires a static SVG figure.")
        # Rasterized plot components (for example a heatmap) are still
        # self-contained when embedded in an image element. They are not
        # external fetches or a promise that every mark is editable vector art.
        for element in svg.iter():
            for name, value in element.attrib.items():
                if name.rsplit("}", 1)[-1] != "href":
                    continue
                value = value.strip()
                if not (value.startswith("#") or (
                        element.tag.rsplit("}", 1)[-1] == "image"
                        and re.fullmatch(r"data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=\s]+", value, re.I))):
                    raise ReportExportError("SVG contains external resource references; use a self-contained figure.")
        if normalized != text:
            target.write_text(normalized, encoding="utf-8")
        if not convert_svg:
            return target.relative_to(output).as_posix()
        converter = shutil.which("rsvg-convert")
        if not converter:
            raise ReportExportError("SVG export needs rsvg-convert (librsvg); the original report is unchanged.")
        pdf = target.with_suffix(".pdf")
        (runner or _run)([converter, "--format=pdf", "--output", str(pdf), str(target)], cwd=output)
        target = pdf
    return target.relative_to(output).as_posix()


def _copy_experiment_records(root: Path, output: Path) -> list[str]:
    """Copy the native recorded package, not arbitrary local link targets."""
    package_path = root / "experiment_evidence.json"
    package = json.loads(package_path.read_text(encoding="utf-8"))
    if package.get("schema_version") != "report_experiment_evidence.v1":
        raise ReportExportError("Unrecognized experiment record package.")
    sources = package.get("source_artifacts")
    if not isinstance(sources, list) or any(not isinstance(row, dict)
            or not isinstance(row.get("copied_path"), str)
            or not re.fullmatch(r"experiment_sources/[0-9]{3}(?:\.[A-Za-z0-9_-]+)?", row["copied_path"]) for row in sources):
        raise ReportExportError("Experiment record source manifest is invalid.")
    paths = list(dict.fromkeys(["experiment_evidence.md", "experiment_evidence.json",
                               *(row["copied_path"] for row in sources)]))
    for relative in paths:
        source = root / relative
        if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(root):
            raise ReportExportError(f"Missing or out-of-scope experiment attachment: {relative}")
    for relative in paths:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, target)
    return paths


def _plain_inlines(inlines: list[dict]) -> str:
    return " ".join(str(node.get("c", "")) for node in _nodes(inlines) if node.get("t") == "Str")


def _inline_text(inlines: list[dict]) -> str:
    return "".join(node["c"] if node.get("t") == "Str" else
                   " " if node.get("t") in {"Space", "SoftBreak", "LineBreak"} else
                   node["c"][-1] if node.get("t") in {"Code", "Math"} else ""
                   for node in _nodes(inlines))


def _metadata_text(value: Any) -> str:
    if isinstance(value, dict) and value.get("t") == "MetaInlines":
        return _inline_text(value["c"])
    if isinstance(value, dict) and value.get("t") == "MetaString":
        return value["c"]
    return ""


def _literal_inlines(text: str) -> list[dict]:
    return [{"t": "Space"} if token.isspace() else {"t": "Str", "c": token}
            for token in re.split(r"(\s+)", text) if token]


def _bind_figure_captions(ast: dict, captions: dict[str, list[dict]], *,
                          caption_owner: Literal['manifest', 'markdown', 'adjacent'] = 'manifest') -> list[str]:
    """Bind recorded figure captions, for both legacy and modern Pandoc ASTs.

    Managed exports retain manifest precedence; canonical Markdown exports use
    recorded captions only when Pandoc has no authored caption. Only an
    AST-identical adjacent paragraph (optionally wrapped in emphasis) is
    redundant. Adjacent ownership explicitly binds the following paragraph;
    otherwise the converter never infers caption prose.
    Walk block containers too, without rebinding a modern Figure's inner image.
    """
    if caption_owner not in {'manifest', 'markdown', 'adjacent'}:
        raise ReportExportError('Unknown figure caption owner')
    bound, blocks = [], []
    pending_caption = None
    adjacent_figure = None
    for block in ast["blocks"]:
        if adjacent_figure is not None:
            if block.get('t') not in {'Para', 'Plain'}:
                raise ReportExportError('Each figure needs an immediately following caption paragraph')
            figure, image, path = adjacent_figure
            caption = deepcopy(block['c'])
            if figure['t'] == 'Figure':
                figure['c'][1] = [None, [{'t': 'Plain', 'c': caption}]]
            else:
                image['c'][1] = caption
                image['c'][-1][1] = 'fig:'
            bound.append(path)
            adjacent_figure = None
            continue
        if pending_caption is not None and block.get("t") in {"Para", "Plain"}:
            inlines = block["c"]
            if len(inlines) == 1 and inlines[0].get("t") == "Emph":
                inlines = inlines[0]["c"]
            if inlines == pending_caption:
                pending_caption = None
                continue
        pending_caption = None
        standalone = block.get("t") == "Figure" or (block.get("t") in {"Para", "Plain"}
            and len(block["c"]) == 1 and block["c"][0].get("t") == "Image")
        images = [node for node in _nodes(block) if node.get("t") == "Image"] if standalone else []
        if len(images) == 1:
            image = images[0]
            path = image["c"][-1][0]
            # Modern Figure captions are separate from accessibility alt text.
            # Legacy implicit figures render the image alt only with the fig: marker.
            caption = image['c'][1] if image['c'][-1][1].startswith('fig:') else []
            authored = bool(caption)
            if block['t'] == 'Figure':
                short_caption, long_caption = block['c'][1]
                authored = bool(short_caption) or any(row.get('c') for row in long_caption)
                caption = (long_caption[0]['c'] if len(long_caption) == 1
                           and long_caption[0].get('t') in {'Para', 'Plain'} else [])
            if caption_owner == 'adjacent':
                adjacent_figure = (block, image, path)
            elif path in captions and (caption_owner == 'manifest' or not authored):
                caption = deepcopy(captions[path])
                image["c"][1] = caption
                if block["t"] == "Figure":
                    block["c"][1] = [None, [{"t": "Plain", "c": deepcopy(caption)}]]
                else:
                    image["c"][-1][1] = "fig:"  # legacy implicit-figure marker
                bound.append(path)
            pending_caption = None if caption_owner == 'adjacent' else (caption or None)
        if not standalone:
            def visit(value: Any) -> None:
                if isinstance(value, list):
                    if any(isinstance(row, dict) and row.get('t') in {'Para', 'Plain', 'Figure'} for row in value):
                        nested = {'blocks': value}
                        bound.extend(_bind_figure_captions(nested, captions, caption_owner=caption_owner))
                        value[:] = nested['blocks']
                    else:
                        for row in value:
                            visit(row)
                elif isinstance(value, dict):
                    visit(value.get('c'))
            visit(block.get('c'))
        blocks.append(block)
    if adjacent_figure is not None:
        raise ReportExportError('Each figure needs an immediately following caption paragraph')
    ast["blocks"] = blocks
    return bound


def _tex_literal(text: str) -> str:
    """Escape text, grouping each macro/UTF-8 glyph for seqsplit's scanner."""
    # seqsplit scans tokens and otherwise discards ordinary space tokens.
    escapes = {" ": r"\ ", "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$",
               "&": r"\&", "#": r"\#", "%": r"\%", "_": r"\_",
               "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join("{" + escapes.get(char, char) + "}" if char in escapes or ord(char) > 127
                   else char for char in text)


def _breakable_code(text: str) -> str:
    """Let seqsplit wrap escaped code, including unpunctuated identifiers."""
    return r"\texttt{\seqsplit{" + _tex_literal(text) + "}}"


def _tex_group_end(text: str, start: int) -> int:
    """Read a writer-produced TeX argument, including escaped/nested braces."""
    if text[start] not in '{[':
        raise ReportExportError('Expected a Pandoc TeX argument')
    closing = ['}' if text[start] == '{' else ']']
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == '\\':
            index += 2
            continue
        if char == '%':
            newline = text.find('\n', index)
            index = len(text) if newline < 0 else newline + 1
            continue
        if char == '{':
            closing.append('}')
        elif char == '}':
            if closing[-1] != '}':
                raise ReportExportError('Unbalanced Pandoc figure argument; editable source retained')
            closing.pop()
        elif char == ']' and closing[-1] == ']':
            closing.pop()
        if not closing:
            return index + 1
        index += 1
    raise ReportExportError('Unbalanced Pandoc figure argument; editable source retained')


def _paginate_figure_tex(body: str) -> str:
    """Separate graphics from unscaled content in the actual LaTeX writer output.

    Both legacy implicit figures and modern Figure blocks go through this one
    boundary. Caption TeX (including citations, math, labels and optional short
    captions) is left verbatim. Unknown compound graphics fail rather than
    silently clipping or scaling caption text with the image.
    """
    def allocate_content(content: str) -> str:
        images = list(re.finditer(r'\\includegraphics\*?(?![A-Za-z@])', content))
        if not images:
            return content
        if len(images) != 1:
            raise ReportExportError('Figure pagination requires one graphic per float; '
                'split compound figures into separate figures in the editable source')
        # Writers can put the ENTIRE figure in an anchor/formatting argument.
        # Preserve the common enclosing scope rather than cutting that valid
        # group into independently unbalanced before/image/after arguments.
        # Graphic-only wrappers stay with the image below, so they cannot
        # accidentally resize the caption together with it.
        captions = list(re.finditer(r'\\caption\*?(?![A-Za-z@])', content))
        cursor = 0
        while captions and cursor < images[0].start():
            if content[cursor] == '\\':
                cursor += 2
            elif content[cursor] == '%':
                newline = content.find('\n', cursor)
                cursor = len(content) if newline < 0 else newline + 1
            elif content[cursor] == '{':
                end = _tex_group_end(content, cursor)
                if images[0].end() < end and all(cursor < caption.start() < end for caption in captions):
                    return (content[:cursor + 1] + allocate_content(content[cursor + 1:end - 1])
                            + content[end - 1:])
                cursor = end
            else:
                cursor += 1
        start = images[0].start()
        end = images[0].end()
        while end < len(content) and content[end].isspace():
            end += 1
        # graphicx accepts optional bounding-box arguments as well as keys.
        while end < len(content) and content[end] == '[':
            end = _tex_group_end(content, end)
            while end < len(content) and content[end].isspace():
                end += 1
        if end == len(content) or content[end] != '{':
            raise ReportExportError('Unsupported Pandoc graphic argument; editable source retained')
        end = _tex_group_end(content, end)
        # New Pandoc wraps graphics in pandocbounded. Keep the wrapper with
        # the graphic, never split its braces across the caption boxes.
        wrapper = re.search(r'\\pandocbounded\s*\{\s*$', content[:start])
        if wrapper:
            wrapper_end = _tex_group_end(content, content.index('{', wrapper.start()))
            if content[end:wrapper_end - 1].strip():
                raise ReportExportError('Unsupported compound pandocbounded figure; editable source retained')
            start, end = wrapper.start(), wrapper_end
        before, image, after = content[:start], content[start:end], content[end:]
        # A linked image or nested subfigure must not be cut inside a group.
        # Captions themselves can contain arbitrarily nested TeX arguments.
        for fragment in (before, after):
            cursor = 0
            while cursor < len(fragment):
                if fragment[cursor] == '\\':
                    cursor += 2
                elif fragment[cursor] == '%':
                    newline = fragment.find('\n', cursor)
                    cursor = len(fragment) if newline < 0 else newline + 1
                elif fragment[cursor] == '{':
                    cursor = _tex_group_end(fragment, cursor)
                elif fragment[cursor] == '}':
                    raise ReportExportError('Unsupported nested Pandoc figure graphic; editable source retained')
                else:
                    cursor += 1
        return '\n\\sarfigurecontent{' + before + '}{' + image + '}{' + after + '}\n'

    def allocate(match: re.Match) -> str:
        star, placement, content = match.group(1, 2, 3)
        return (r'\begin{figure' + star + '}' + (placement or '[htbp]')
                + allocate_content(content) + r'\end{figure' + star + '}')

    return re.sub(r'\\begin\{figure(\*?)\}(\[[^\]\n]*\])?(.*?)\\end\{figure\1\}',
                  allocate, body, flags=re.S)


def _figure_pagination_preamble() -> str:
    # Typeset each part ONCE, inside the real class's float. In particular,
    # measuring a caption must not step counters twice, write duplicate list
    # entries or discard hyperlink destinations. Ship its original box intact.
    # Only the image box is resized. Dimensions are evaluated at the float,
    # after all template packages/font/geometry setup, not in Python/preamble.
    return r"""\usepackage{graphicx}
\providecommand{\pandocbounded}[1]{#1}
\makeatletter
\def\sarmaxwidth{\ifdim\Gin@nat@width>\linewidth\linewidth\else\Gin@nat@width\fi}
\def\sarmaxheight{\ifdim\Gin@nat@height>\textheight\textheight\else\Gin@nat@height\fi}
\setkeys{Gin}{width=\sarmaxwidth,height=\sarmaxheight,keepaspectratio}
\newsavebox{\sarfigurebefore}
\newsavebox{\sarfigureimage}
\newsavebox{\sarfigureafter}
\newdimen\sarfigureavailable
\newdimen\sarfigurereserve
\newcommand{\sarfigurecontent}[3]{%
  \par
  \setbox\sarfigurebefore=\vbox{\hsize=\linewidth #1\par}%
  \setbox\sarfigureimage=\hbox{#2}%
  \setbox\sarfigureafter=\vbox{\hsize=\linewidth #3\par}%
  \sarfigureavailable=\@colht
  \ifdim\sarfigureavailable>\textheight \sarfigureavailable=\textheight\fi
  \sarfigurereserve=2\intextsep
  \ifdim\textfloatsep>\sarfigurereserve \sarfigurereserve=\textfloatsep\fi
  \ifdim\dbltextfloatsep>\sarfigurereserve \sarfigurereserve=\dbltextfloatsep\fi
  \ifdim\floatsep>\sarfigurereserve \sarfigurereserve=\floatsep\fi
  \advance\sarfigureavailable by -\sarfigurereserve
  \advance\sarfigureavailable by -\ht\sarfigurebefore
  \advance\sarfigureavailable by -\dp\sarfigurebefore
  \advance\sarfigureavailable by -\ht\sarfigureafter
  \advance\sarfigureavailable by -\dp\sarfigureafter
  \ifdim\sarfigureavailable>0pt\else
    \PackageError{simple-ar}{Figure caption cannot fit on one page}%
      {The template's caption and float spacing leave no room for the image.
       Use a larger page area or split the figure in the editable source.
       Caption text has not been reduced or rewritten.}%
  \fi
  \ifdim\wd\sarfigureimage>\linewidth
    \sbox\sarfigureimage{\resizebox{\linewidth}{!}{\usebox\sarfigureimage}}%
  \fi
  \ifdim\dimexpr\ht\sarfigureimage+\dp\sarfigureimage\relax>\sarfigureavailable
    \sbox\sarfigureimage{\resizebox*{!}{\sarfigureavailable}{\usebox\sarfigureimage}}%
  \fi
  \vbox{\box\sarfigurebefore\nointerlineskip
    \hbox to\linewidth{\hfil\usebox\sarfigureimage\hfil}%
    \nointerlineskip\box\sarfigureafter}%
}
\makeatother
"""


def _natural_table_widths(table: dict) -> list[float]:
    """Balance the available space between content length and all columns."""
    fields = table['c']
    count = len(fields[2])
    if len(fields) == 5:
        rows = [fields[3], *fields[4]]
        blocks = lambda cell: cell
    else:
        rows = [*fields[3][1], *(row for body in fields[4] for row in [*body[2], *body[3]]),
                *fields[5][1]]
        rows = [row[1] for row in rows]
        if any(len(row) != count or any(cell[2] != 1 or cell[3] != 1 for cell in row) for row in rows):
            return [1 / count] * count
        blocks = lambda cell: cell[-1]
    weights = [6] * count
    for row in rows:
        for column, cell in enumerate(row[:count]):
            pieces = [node['c'] if node['t'] == 'Str' else node['c'][-1]
                for node in _nodes(blocks(cell)) if node.get('t') in {'Str', 'Code', 'Math'}]
            text = ' '.join(pieces)
            width = sum(2 if unicodedata.east_asian_width(char) in {'F', 'W'} else 1 for char in text)
            weights[column] = max(weights[column], min(width, 32))
    total = sum(weights)
    minimum = min(1 / 16, 1 / count)
    return [minimum + (1 - count * minimum) * weight / total for weight in weights]


def _breakable_technical_text(text: str, *, table_code: bool = False) -> str:
    """Break technical text at natural separators before splitting long tokens."""
    result = []
    for part in re.split(r'([/_.\-\s])', text):
        if not part:
            continue
        if len(part) == 1 and (part in '/_.-' or part.isspace()):
            result.append(_tex_literal(part) + r'\allowbreak{}')
        elif len(part) > 24 or table_code and any(char.isalpha() for char in part):
            result.append(r'\seqsplit{' + _tex_literal(part) + '}')
        else:
            result.append(_tex_literal(part))
    return ''.join(result)


def _prepare_technical_content(fragments: Any, output: Path, *, natural_layout: bool = False) -> list[str]:
    """Prepare only the TeX AST; canonical code and display text stay intact."""
    # A technical compound can overflow a table cell below the ordinary
    # 32-character identifier boundary (operators and mixed letter/digit IDs
    # have no dependable language hyphenation). Keep ordinary words and their
    # interword spacing under TeX's native handling.
    # Use TeX's discretionary splitting, not content-specific abbreviations or
    # inferred column roles. Numeric literals and math remain unchanged.
    # Link destinations are not Str nodes and remain unchanged.
    table_words = {id(word) for table in _nodes(fragments) if table.get('t') == 'Table'
                   for word in _nodes(table.get('c')) if word.get('t') == 'Str'
                   and not word['c'].isalpha() and any(char.isalpha() for char in word['c'])}
    table_code = {id(code) for table in _nodes(fragments) if table.get('t') == 'Table'
                  for code in _nodes(table.get('c')) if code.get('t') == 'Code'}
    block_index = 0
    code_files = []
    for node in _nodes(fragments):
        if node.get('t') == 'Table':
            # Pandoc <=2.9/API1.20 uses five Table fields with numeric widths;
            # modern Table uses six fields with alignment/ColWidth pairs. Both
            # select nonwrapping natural columns when every width is default.
            # Let the writer wrap within the available width without scaling
            # type or losing longtable paging. Any authored width is preserved.
            columns = node['c'][2]
            if len(node['c']) == 5:
                if columns and (all(width == 0 for width in columns)
                        or natural_layout and len(set(columns)) == 1):
                    node['c'][2] = _natural_table_widths(node) if natural_layout else [1 / len(columns)] * len(columns)
            elif len(node['c']) == 6:
                widths = [width for _, width in columns]
                default = all(width['t'] == 'ColWidthDefault' for width in widths)
                equal = all(width['t'] == 'ColWidth' for width in widths) and len({width['c'] for width in widths}) == 1
                if columns and (default or natural_layout and equal):
                    values = _natural_table_widths(node) if natural_layout else [1 / len(columns)] * len(columns)
                    for column, value in zip(columns, values, strict=True):
                        column[1] = {'t': 'ColWidth', 'c': value}
            else:
                raise ReportExportError('Unsupported Pandoc Table protocol; preserve the source and renderer version')
        elif node.get("t") == "CodeBlock":
            block_index += 1
            path = output / "code" / f"block-{block_index}.txt"
            path.parent.mkdir(exist_ok=True)
            # External verbatim input cannot terminate a TeX environment or
            # execute commands. Only exporter-owned filenames enter TeX.
            path.write_text(node["c"][1], encoding="utf-8")
            code_files.append(path.relative_to(output).as_posix())
            node.update(t="RawBlock", c=["latex",
                r"\VerbatimInput[breaklines=true,breakanywhere=true,breaksymbolleft={},breaksymbolright={},breakanywheresymbolpre={},breakanywheresymbolpost={}]{" + path.relative_to(output).as_posix() + "}"])
        elif node.get("t") == "Code":
            text = node['c'][1]
            node.update(t="RawInline", c=["latex", r'\texttt{' + _breakable_technical_text(text, table_code=id(node) in table_code) + '}'
                if natural_layout else _breakable_code(text)])
        elif (node.get("t") == "Str" and not any(char.isspace() for char in node["c"])
                and (id(node) in table_words or "/" in node["c"] or len(node["c"]) >= 32)):
            # Long prose tokens also occur as checksums/identifiers. Keep
            # their surrounding font; math and link targets are separate nodes.
            text = node['c']
            node.update(t="RawInline", c=["latex", _breakable_technical_text(text) if natural_layout
                else r"\seqsplit{" + _tex_literal(text) + "}"])
    return code_files


def _scientific_unicode_symbols() -> dict[str, str]:
    """One fixed glyph map shared by engine admission and the pdfLaTeX preamble."""
    greek = dict(zip("αβγδεζηθικλμνξοπρστυφχψω", (
        "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi o pi rho sigma tau upsilon phi chi psi omega"
    ).split(), strict=True))
    greek.update(dict(zip("ΓΔΘΛΞΠΣΥΦΨΩ", "Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split(), strict=True)))
    symbols = {char: "\\" + name if name != "o" else "o" for char, name in greek.items()}
    symbols.update({"ς": r"\varsigma", "ϑ": r"\vartheta", "ϕ": r"\varphi", "ϵ": r"\varepsilon",
                    "∞": r"\infty", "≤": r"\leq", "≥": r"\geq", "≠": r"\neq",
                    "≪": r"\ll", "≫": r"\gg",
                    "←": r"\leftarrow", "→": r"\rightarrow", "↔": r"\leftrightarrow",
                    "≈": r"\approx", "±": r"\pm", "∓": r"\mp", "×": r"\times",
                    "÷": r"\div", "∈": r"\in", "∉": r"\notin", "∂": r"\partial",
                    "∇": r"\nabla", "∑": r"\sum", "∏": r"\prod", "∫": r"\int",
                    "√": r"\surd", "µ": r"\mu", "−": "-"})
    for chars, operator in (("₀₁₂₃₄₅₆₇₈₉", "_"), ("⁰¹²³⁴⁵⁶⁷⁸⁹", "^")):
        symbols.update({char: "{}" + operator + "{" + str(number) + "}"
                        for number, char in enumerate(chars)})
    for chars, operator in (("₊₋₌₍₎", "_"), ("⁺⁻⁼⁽⁾", "^")):
        symbols.update({char: "{}" + operator + "{" + sign + "}"
                        for char, sign in zip(chars, "+-=()", strict=True)})
    return symbols


def _scientific_unicode_preamble(*fragments: str) -> str:
    """Declare scientific glyphs for pdfLaTeX without rewriting source prose.

    Pandoc preserves bare Greek letters and many mathematical symbols. Their
    fixed TeX equivalents work in prose, math and escaped code alike; this is
    not a general multilingual font system or permission to inject a preamble.
    """
    symbols = _scientific_unicode_symbols()
    present = set("".join(fragments)) & symbols.keys()
    return "".join(f"\\DeclareUnicodeCharacter{{{ord(char):04X}}}{{\\ensuremath{{{symbols[char]}}}}}\n"
                   for char in sorted(present))


ARTICLE_RENDERING_VERSION = 'article-rendering.v3'
ARTICLE_RENDERING_VERSIONS = frozenset({'article-rendering.v1', 'article-rendering.v2', ARTICLE_RENDERING_VERSION})


def article_rendering_plan(*fragments: str, version: str = ARTICLE_RENDERING_VERSION) -> dict:
    """Content-only, versioned admission; installed tools never select the engine.

    Western Windows-1252 text and the existing scientific glyph map use pdfLaTeX.
    Other characters require XeLaTeX. This is not a font-coverage assertion: the
    actual compile must reject missing glyphs, including unsupported scripts.
    """
    if version not in ARTICLE_RENDERING_VERSIONS:
        raise ReportExportError('Unsupported article rendering version; retain the saved publication')
    symbols = _scientific_unicode_symbols()
    unsupported = set()
    for char in set(''.join(fragments)) - symbols.keys():
        try:
            char.encode('cp1252')
        except UnicodeEncodeError:
            unsupported.add(ord(char))
    return {'schema_version': version, 'engine': 'xelatex' if unsupported else 'pdflatex',
        'unicode_character_count': len(unsupported),
        'unicode_samples': [f'U+{code:04X}' for code in sorted(unsupported)[:16]]}


def _article_template(engine: str, *, version: str) -> str:
    """Bundled presentation only; the shared converter owns content and processes."""
    fonts = (r"\usepackage[T1]{fontenc}\usepackage[utf8]{inputenc}\usepackage{textcomp}" if engine == 'pdflatex'
        else r"\usepackage[UTF8,scheme=plain,fontset=fandol]{ctex}")
    if engine == 'xelatex' and version == 'article-rendering.v3':
        fonts += (r"\setmainfont{DejaVu Sans}\setsansfont{DejaVu Sans}"
                  r"\setmonofont{DejaVu Sans Mono}")
    title = (r"\maketitle" if version == 'article-rendering.v1' else
        r"\makeatletter\begin{center}{\LARGE\bfseries \@title\par}\end{center}\makeatother")
    return (r"""% General article; no venue or author metadata is inferred.
\documentclass[11pt,a4paper]{article}
""" + fonts + r"""
\tracinglostchars=3
\usepackage[margin=25mm]{geometry}
\usepackage{amsmath,amssymb,xcolor}
\usepackage[numbers,square,comma]{natbib}
\usepackage[unicode,hidelinks]{hyperref}
$for(header-includes)$
$header-includes$
$endfor$
\pdfstringdefDisableCommands{\def\seqsplit#1{#1}}
\title{$title$}
\author{}
\date{}
""" + (r"\setcounter{secnumdepth}{0}" + '\n' if version == 'article-rendering.v3' else '') + r"""
\begin{document}
""" + title + r"""
$if(subtitle)$
\begin{center}{\large $subtitle$\par}\end{center}
$endif$
$body$
$if(bibliography)$
\bibliographystyle{$biblio-style$}
\bibliography{references}
$endif$
\end{document}
""")


def export_acm_report(report_dir: Path, output_dir: Path, *, title: str | None = None,
                      compile_pdf: bool = False, render_preview: bool = False, body_name: str = "report_body.md",
                      runner: Callable | None = None, validate_asset: Callable[[Path], str | None] | None = None,
                      resolve_image: Callable[[Path], Path] | None = None,
                      caption_owner: Literal['manifest', 'markdown'] = 'manifest',
                      adjacent_captions: bool = False,
                      template: dict[str, Any] | None = None,
                      layout: Literal['article', 'acm'] | None = None,
                      article_rendering: dict[str, Any] | None = None,
                      technical_rendering: Literal['legacy', 'natural'] | None = None,
                      citation_style: Literal['numeric', 'template'] | None = None,
                      checks: dict[str, Any] | None = None,
                      preflight: Callable[[dict[str, int]], None] | None = None) -> dict[str, Any]:
    """Compatibility entry point for the shared Pandoc publication converter.

    Pandoc and optional TeX/librsvg are external rendering dependencies. No
    model is called and no upstream evidence or session state is changed.
    Managed report consumers keep manifest captions by default; direct canonical
    workspace publication explicitly selects Markdown ownership.
    Adjacent captions are explicitly selected complete paragraphs, including
    authored labels; ordinary following prose is not guessed to be a caption.
    Only an explicit image resolver can extend image authority; validate_asset
    verifies bytes and never relaxes the default report-directory boundary.
    Templates retain their separate manuscript-directory trust contract. Explicit
    article selects pdfLaTeX or XeLaTeX by versioned content rules; omitted layout retains historical ACM.
    Built-in layouts and user templates are mutually exclusive.
    Omitted citation_style retains historical rendering and manifest shape;
    'template' explicitly preserves layout defaults, 'numeric' selects bracketed
    natbib display and a numeric default bibliography style. Records/keys stay intact.
    """
    root, output = report_dir.resolve(), output_dir.resolve()
    if layout not in {None, 'article', 'acm'}:
        raise ReportExportError('layout must be article or acm')
    if layout is not None and template is not None:
        raise ReportExportError('Choose a built-in layout or a supplied template, not both')
    if citation_style is not None and citation_style not in {'numeric', 'template'}:
        raise ReportExportError('citation_style must be numeric or template')
    template_files = publication_template_inputs(root, template) if template is not None else {}
    article = layout == 'article'
    engine = template.get('engine', 'pdflatex') if template_files else 'pdflatex'
    if article_rendering is not None and not article:
        raise ReportExportError('article_rendering requires layout=article')
    if technical_rendering is not None and (article or template_files
            or technical_rendering not in {'legacy', 'natural'}):
        raise ReportExportError('Unsupported ACM technical rendering policy')
    natural_acm = not article and not template_files and (
        technical_rendering == 'natural' or layout == 'acm' and technical_rendering is None)
    if article_rendering is not None and article_rendering not in (
            {'schema_version': version} for version in ARTICLE_RENDERING_VERSIONS):
        raise ReportExportError('Unsupported article rendering policy; retain the saved publication')
    numeric_citations = citation_style == 'numeric' or article and citation_style is None
    if caption_owner not in {'manifest', 'markdown'}:
        raise ReportExportError('Unknown figure caption owner')
    if adjacent_captions and caption_owner != 'markdown':
        raise ReportExportError('Following-paragraph captions require Markdown ownership')
    if render_preview and not compile_pdf:
        raise ReportExportError("render_preview requires compile_pdf=true")
    if checks is not None:
        validate_publication_checks(checks)
        if not compile_pdf:
            raise ReportExportError('checks requires compile_pdf=true')
    if Path(body_name).name != body_name:
        raise ReportExportError("Report body must be a filename inside the report directory")
    body_path = root / body_name
    run = runner or _run
    if not body_path.is_file():
        raise ReportExportError("Expected report_body.md from report assembly; display-only report.md loses citation keys.")
    if output.exists():
        raise ReportExportError("Choose a new output directory; existing exports are retained.")
    pandoc = shutil.which("pandoc")
    if not pandoc:
        raise ReportExportError(
            "Pandoc is not installed in this environment, so Markdown-to-LaTeX export cannot run here. "
            "Use export_report(markdown=..., format='html') for a standalone academic HTML report with zero Pandoc/LaTeX dependencies, "
            "compile an existing .tex file directly with export_report(markdown='file.tex', compile_pdf=True) if TeX is installed, "
            "or compile on a configured remote host with Pandoc/TeX."
        )
    source_bytes = body_path.read_bytes()
    source = source_bytes.decode('utf-8')
    # Pandoc otherwise expands tabs before parsing literal code. Preserve
    # code bytes here; TeX owns their display width, not source normalization.
    ast = json.loads(run([pandoc, "--preserve-tabs", "--from=markdown-raw_tex-raw_html+tex_math_single_backslash", "--to=json"], cwd=root, text=source))
    source_metadata = ast.get("meta", {})
    source_title = _metadata_text(source_metadata.get("title"))
    source_subtitle = _metadata_text(source_metadata.get("subtitle"))
    ast["meta"] = {}  # Input metadata must not supply a TeX preamble or includes.
    captions = {}
    parsed_captions = {}
    figure_variants = {}
    figure_manifest = root / "figures/figures_manifest.json"
    if figure_manifest.exists() and not figure_manifest.resolve().is_relative_to(root):
        raise ReportExportError("Figure manifest escapes the report directory")
    if figure_manifest.is_file():
        for row in json.loads(figure_manifest.read_text(encoding="utf-8")).get("figures", []):
            if row.get("exports"):
                figure_variants[row["path"]] = row["exports"]
            if not row.get("caption"):
                continue
            # Parse identical literals once in this export only. Never combine
            # separate captions into one Markdown document (references/notes
            # could then change their meaning).
            literal = row['caption']
            if literal not in parsed_captions:
                parsed_captions[literal] = json.loads(run([pandoc, "--preserve-tabs", "--from=markdown-raw_tex-raw_html+tex_math_single_backslash", "--to=json"],
                    cwd=root, text=literal))["blocks"]
            parsed = parsed_captions[literal]
            if len(parsed) != 1 or parsed[0].get("t") not in {"Para", "Plain"}:
                raise ReportExportError("Recorded figure caption must be one Markdown paragraph.")
            if row['path'] in captions and captions[row['path']] != parsed[0]['c']:
                raise ReportExportError("Conflicting recorded captions for the same figure path.")
            captions[row["path"]] = parsed[0]["c"]
    bound_captions = _bind_figure_captions(ast, captions,
        caption_owner='adjacent' if adjacent_captions else caption_owner)
    source_ast = deepcopy(ast)
    source_ast["meta"] = {key: {"t": "MetaInlines", "c": _literal_inlines(value)}
                          for key, value in (("title", source_title), ("subtitle", source_subtitle)) if value}
    blocks = ast["blocks"]
    # Explicit titles are literal prose, not one unbreakable identifier.
    title_inlines = _literal_inlines(title or source_title)
    subtitle_inlines = _literal_inlines(source_subtitle)
    renders_title = not template_files or '$title$' in template_files['template.latex'].read_text(encoding='utf-8')
    renders_subtitle = not template_files or '$subtitle$' in template_files['template.latex'].read_text(encoding='utf-8')
    if blocks and blocks[0].get("t") == "Header" and blocks[0]["c"][0] == 1:
        header = blocks[0]
        # A distinct authored heading is body content. Only remove it when it
        # supplies the title or duplicates the separately supplied title.
        same_title = " ".join(_inline_text(header["c"][2]).split()).casefold() == \
            " ".join(_inline_text(title_inlines).split()).casefold()
        if renders_title and (not title_inlines or same_title):
            blocks.pop(0)
        if not title_inlines:
            title_inlines = header["c"][2]
    if not title_inlines:
        title_inlines = [{"t": "Str", "c": "Research report"}]
    if subtitle_inlines and not renders_subtitle:
        blocks.insert(0, {"t": "Para", "c": deepcopy(subtitle_inlines)})
    abstract: list[dict] = []
    # Only the historical ACM layout owns abstract projection. A general
    # article keeps authored sections; a supplied template may omit or conditionally suppress $abstract$; moving
    # authored sections into its metadata would silently lose content. Keep
    # its complete body rather than guessing document roles from headings.
    for index, block in enumerate(blocks if not template_files and not article else []):
        if block.get("t") == "Header" and _plain_inlines(block["c"][2]).lower() in {
            "abstract", "abstract / executive summary", "summary", "executive summary",
        }:
            end = index + 1
            while end < len(blocks) and blocks[end].get("t") != "Header":
                end += 1
            abstract = blocks[index + 1:end]
            del blocks[index:end]
            break
    # Managed reports start at H2; supplied manuscripts can start at H1 or
    # deeper. Normalize the actual body base, preserving relative hierarchy.
    heading_base = min((node['c'][0] for node in _nodes(blocks)
                        if node.get('t') == 'Header'), default=1)
    for node in _nodes(blocks):
        if node.get("t") == "Header":
            node["c"][0] -= heading_base - 1
    citations = {citation["citationId"] for node in _nodes([blocks, abstract])
                 if node.get("t") == "Cite" for citation in node["c"][0]}
    bibliography_path = root / "references.bib"
    if bibliography_path.exists() and not bibliography_path.resolve().is_relative_to(root):
        raise ReportExportError("Bibliography escapes the report directory")
    bibliography = bibliography_path.read_text(encoding="utf-8") if bibliography_path.is_file() else ""
    if article:
        policy = article_rendering or {'schema_version': ARTICLE_RENDERING_VERSION}
        # Consume the existing, authorized Pandoc AST after caption binding.
        # Ignore locator strings, discarded YAML and non-rendered attributes;
        # include literal code/math which the technical preamble later rewrites.
        visible_text = []
        for node in _nodes([title_inlines, subtitle_inlines, blocks, abstract]):
            if node.get('t') == 'Str':
                visible_text.append(node['c'])
            elif node.get('t') in {'Code', 'CodeBlock', 'Math'}:
                visible_text.append(node['c'][-1])
        plan = article_rendering_plan(*visible_text, bibliography, version=policy['schema_version'])
        article_rendering = plan
        engine = plan['engine']
    from simple_ar.literature.bibtex import bibtex_keys
    keys = bibtex_keys(bibliography)
    if citations - keys:
        raise ReportExportError("Unresolved bibliography keys: " + ", ".join(sorted(citations - keys)))
    image_sources = {node["c"][-1][0]: _asset_path(root, node["c"][-1][0], resolve_image=resolve_image)
                     for node in _nodes([blocks, abstract]) if node.get("t") == "Image"}
    variant_sources = {}
    for url in image_sources:
        variants = figure_variants.get(url, {})
        if not isinstance(variants, dict):
            raise ReportExportError("Recorded figure exports must be a format-to-path map.")
        variant_sources[url] = {}
        for format_name, target in variants.items():
            if format_name not in {"png", "svg", "pdf", "jpg", "jpeg"} or not isinstance(target, str):
                raise ReportExportError("Unsupported recorded figure export.")
            asset = _asset_path(root, target, resolve_image=resolve_image)
            if asset.suffix.lower().lstrip(".") != format_name:
                raise ReportExportError("Recorded figure export format does not match its file.")
            variant_sources[url][format_name] = asset
    if validate_asset is not None:
        for path in image_sources.values():
            validate_asset(path)
        for variants in variant_sources.values():
            for path in variants.values():
                validate_asset(path)
    output.mkdir(parents=True)
    manifest: dict[str, Any] = {"schema_version": "report_export.v1", "format": "acmart-manuscript",
                               "source_report": str(body_path), "status": "exporting",
                               "compiled": False, "quality_checked": False,
                               "figure_caption_owner": caption_owner,
                               "bound_figure_captions": bound_captions,
                               "public_artifacts": ["main.tex", "body.tex", "references.bib",
                                                    "source.md", "template.latex", "README.txt", "export.json"]}
    if layout is not None:
        manifest['layout'] = layout
    if natural_acm:
        manifest['technical_rendering'] = 'natural'
    if adjacent_captions:
        manifest['figure_caption_source'] = 'adjacent'
    if article:
        manifest['format'] = 'article'
        manifest['article_rendering'] = article_rendering
    if citation_style is not None:
        manifest['citation_style'] = citation_style
    if render_preview:
        manifest['pdf_preview'] = {'rendered': False, 'visual_reviewed': False,
            'dpi': 120, 'max_dimension_px': 1600, 'pages': []}
    if checks is not None:
        manifest['checks'] = {'rules': deepcopy(checks), 'status': 'blocked',
            'scope': 'User-declared rules only; no official certification. Literal absence does not establish anonymity. Images, metadata and indirect identity are not covered.',
            'results': {key: {'status': 'blocked', 'error': 'No compiled PDF checked'} for key in checks}}
    try:
        if template_files:
            manifest['format'] = 'pandoc-latex-template'
            manifest['template'] = {'path': template['path'], 'engine': template.get('engine', 'pdflatex'),
                'inputs': {}, 'trust': 'User-supplied trusted TeX; restricted compilation is not a sandbox'}
            for target, path in template_files.items():
                content = path.read_bytes()
                digest = hashlib.sha256(content).hexdigest()
                if validate_asset is not None:
                    bound_digest = validate_asset(path)
                    if bound_digest is not None and bound_digest != digest:
                        raise ReportExportError('Template input changed during copying')
                (output / target).write_bytes(content)
                manifest['public_artifacts'].append(target)
                manifest['template']['inputs'][path.relative_to(root).as_posix()] = digest
            manifest['compliance'] = {'official_requirements': 'unverified', 'anonymity': 'unverified',
                'page_limits': 'unverified', 'visual_layout': 'unverified',
                'citation_keys': 'checked', 'markdown_image_paths': 'checked'}
        image_targets = {url: _copy_image(path, output, index, runner=runner, validate_asset=validate_asset)
                         for index, (url, path) in enumerate(image_sources.items(), start=1)}
        # The body may prefer a PNG preview while its registered figure has
        # editable vector exports. Preserve those variants without changing
        # the chosen display image or copying unrelated source directories.
        manifest["figure_exports"] = {}
        for index, url in enumerate(image_sources, start=1):
            for format_name, source_asset in variant_sources[url].items():
                copied = _copy_image(source_asset, output, f"{index}-source-{format_name}", convert_svg=False,
                    runner=runner, validate_asset=validate_asset)
                manifest["figure_exports"].setdefault(url, {})[format_name] = copied
        recorded_links = {node["c"][-1][0] for node in _nodes([blocks, abstract]) if node.get("t") == "Link"}
        copied_records = _copy_experiment_records(root, output) if recorded_links & {
            "experiment_evidence.md", "experiment_evidence.json"} else []
        manifest["experiment_record_files"] = copied_records
        external_sources: list[str] = []
        for node in _nodes([blocks, abstract, source_ast]):
            if node.get("t") == "Image":
                node["c"][-1][0] = image_targets[node["c"][-1][0]]
            elif node.get("t") == "Link":
                target = node["c"][-1][0]
                url = urlsplit(target)
                if target in image_targets:
                    node["c"][-1][0] = image_targets[target]
                elif not url.scheme and not url.netloc and url.path and target not in {"references.bib", *copied_records}:
                    # Source evidence may live outside this report. Do not
                    # silently copy data or ship dangling filesystem links.
                    external_sources.append(target)
                    node.update(t="Span", c=[node["c"][0], node["c"][1]])
        manifest["external_source_references"] = list(dict.fromkeys(external_sources))
        manifest["external_sources_included"] = False
        publication_view = {
            'schema_version': 'publication_view.v1',
            'input_body_sha256': hashlib.sha256(source_bytes).hexdigest(),
            'caption_owner': caption_owner,
            'scope': 'Logical Pandoc document after caption binding and output-local image/link conversion; '
                     'before TeX-only transformations. No pagination, visual or scientific certification. '
                     'The source heading is retained; publication title intent is recorded separately.',
            'title_intent': {'explicit_title': title, 'publication_title': deepcopy(title_inlines),
                'template_renders_title': renders_title},
            'image_mapping': {url: {
                'display': image_targets[url],
                'files': list(dict.fromkeys([image_targets[url],
                    f'figures/figure-{index}{path.suffix.lower()}',
                    *manifest['figure_exports'].get(url, {}).values()]))}
                for index, (url, path) in enumerate(image_sources.items(), start=1)},
            'logical_document': source_ast,
        }
        if adjacent_captions:
            publication_view['caption_source'] = 'adjacent'
        # The producer knows which copied/generated assets make the editable
        # project portable. Diagnostic ASTs, checks, previews and build products
        # remain on disk and byte-bound; they are not project deliverables.
        manifest['public_artifacts'].extend(copied_records)
        for image in publication_view['image_mapping'].values():
            manifest['public_artifacts'].extend(image['files'])
        natural_layout = (article and article_rendering['schema_version'] == 'article-rendering.v3') or natural_acm or bool(template_files)
        manifest['public_artifacts'].extend(_prepare_technical_content([title_inlines, subtitle_inlines, blocks, abstract], output,
            natural_layout=natural_layout))

        division = template.get('top_level_division') if template_files else None
        body_tex = run([pandoc, "--from=json", "--to=latex", "--natbib", "--no-highlight",
            *(['--top-level-division=' + division] if division else [])],
            cwd=output, text=json.dumps({**ast, 'blocks': blocks})).strip()
        body_tex = _paginate_figure_tex(body_tex)
        (output / "body.tex").write_text(body_tex + "\n", encoding="utf-8")
        (output / "references.bib").write_text(bibliography, encoding="utf-8")
        markdown = run([pandoc, "--from=json", "--to=markdown", "--wrap=none",
                        *(['--standalone'] if source_ast['meta'] else [])],
                        cwd=output, text=json.dumps(source_ast))
        (output / "source.md").write_text(markdown, encoding="utf-8")
        publication_view['source_markdown_sha256'] = hashlib.sha256((output / 'source.md').read_bytes()).hexdigest()
        main = _article_template(engine, version=article_rendering['schema_version']) if article else (
            "% acmart manuscript demonstration; no conference submission metadata is inferred.\n"
            "\\documentclass[manuscript,screen,nonacm]{acmart}\n"
            "\\usepackage{longtable,booktabs,array,calc}\n"
            "\\usepackage{fvextra,seqsplit,etoolbox,xparse}\n"
            # Titles/captions are moving arguments: preserve the library call
            # through TeX expansion, and retain literal text in PDF metadata.
            "\\robustify\\seqsplit\n"
            "\\pdfstringdefDisableCommands{\\def\\seqsplit#1{#1}}\n"
            # acmart enables expansion even when a minimal TeX installation
            # falls back to bitmap fonts. Keep protrusion, but do not require
            # scalable fonts just to export an otherwise valid manuscript.
            "\\microtypesetup{expansion=false}\n"
            + '$for(header-includes)$\n$header-includes$\n$endfor$\n'
            +
            "\\providecommand{\\tightlist}{\\setlength{\\itemsep}{0pt}\\setlength{\\parskip}{0pt}}\n"
            "\\providecommand{\\passthrough}[1]{#1}\n"
            "\\settopmatter{printacmref=false}\n"
            "\\citestyle{acmnumeric}\n"
            # ACM can emit literal nested brackets for missing authors/dates.
            # xparse collects balanced optional delimiters before natbib sees
            # the label. Keep this in the portable source, not a build-time
            # rewrite of .bbl; no publication fields or keys are substituted.
            "\\let\\saroriginalbibitem\\bibitem\n"
            "\\RenewDocumentCommand{\\bibitem}{o m}{%\n"
            "  \\IfNoValueTF{#1}{\\saroriginalbibitem{#2}}{\\saroriginalbibitem[{#1}]{#2}}}\n"
            # No author metadata was supplied. Suppress acmart's empty default
            # address footnote; users can add real authors/addresses themselves.
            "\\authorsaddresses{}\n"
            "\\setlength{\\emergencystretch}{1em}\n"
            "\\title[Research report]{$title$}\n"
            + "$if(subtitle)$\\subtitle{$subtitle$}\n$endif$"
            + "\\begin{document}\n"
            + "$if(abstract)$\\begin{abstract}\n$abstract$\n\\end{abstract}\n$endif$"
            + "\\maketitle\n$body$\n"
            + "$if(bibliography)$\\bibliographystyle{ACM-Reference-Format}\n\\bibliography{references}\n$endif$"
            + "\\end{document}\n"
        )
        if not template_files:
            (output / 'template.latex').write_text(main, encoding='utf-8')
        # The same standalone Pandoc expansion owns both built-in and supplied
        # layouts. Only exporter-created metadata reaches the trusted template;
        # canonical YAML/raw TeX remains excluded by the existing reader.
        preamble = ("\\usepackage{longtable,booktabs,array,calc}\n"
            "\\usepackage{fvextra,seqsplit,etoolbox}\n"
            "\\robustify\\seqsplit\n"
            "\\providecommand{\\tightlist}{\\setlength{\\itemsep}{0pt}\\setlength{\\parskip}{0pt}}\n"
            "\\providecommand{\\passthrough}[1]{#1}\n"
            "\\setlength{\\emergencystretch}{1em}\n") if template_files or article else ''
        preamble += _figure_pagination_preamble()
        if natural_layout and any(node.get('t') == 'Table' for node in _nodes(blocks)):
            preamble += "\\AtBeginEnvironment{longtable}{\\setlength{\\tabcolsep}{2pt}}\n"
        if adjacent_captions:
            # The author supplies the complete caption, including any label.
            # Let a supplied template load caption with its own options first.
            # Keep TeX's figure counter/references, but do not print a second label.
            preamble += ("\\makeatletter\n"
                "\\AtEndPreamble{%\n"
                "  \\@ifpackageloaded{caption}{}{\\RequirePackage{caption}}%\n"
                "  \\captionsetup[figure]{labelformat=empty}%\n"
                "}\n\\makeatother\n")
        if numeric_citations and citations:
            # Templates/classes may already load natbib (even before this
            # header hook). Configure after preamble setup but before the aux
            # file is read: AtBeginDocument is too late for author-year templates
            # with a numeric bibliography on the second TeX pass.
            # Pandoc emits citet/citeyearpar for narrative/suppress-author
            # citations: numeric presentation must not expose an authorless
            # record's key as an author or year through those commands either.
            preamble += ("\\makeatletter\n"
                "\\AtEndPreamble{\\@ifpackageloaded{natbib}{%\n"
                "  \\setcitestyle{numbers,square,comma}%\n"
                "  \\let\\citet\\citep\\let\\citeyearpar\\citep\n"
                "}{\\PackageError{simple-ar}{citation_style=numeric requires natbib}%\n"
                "  {Load natbib in the trusted publication template.}}}\n"
                "\\makeatother\n")
        if engine == 'pdflatex':
            # Metadata is rendered by the final standalone writer. Include its
            # actual Unicode (also an explicit title absent from source.md),
            # without dispatching separate fragment conversions to discover it.
            preamble += _scientific_unicode_preamble(
                json.dumps([title_inlines, subtitle_inlines, abstract], ensure_ascii=False), body_tex, bibliography, source)
        def meta_tex(value: str) -> dict:
            return {'t': 'MetaBlocks', 'c': [{'t': 'RawBlock', 'c': ['latex', value]}]}
        metadata = {'title': {'t': 'MetaInlines', 'c': title_inlines},
            'header-includes': {'t': 'MetaList', 'c': [meta_tex(preamble)]}}
        if subtitle_inlines and renders_subtitle:
            metadata['subtitle'] = {'t': 'MetaInlines', 'c': subtitle_inlines}
        if abstract:
            metadata['abstract'] = {'t': 'MetaBlocks', 'c': abstract}
        if citations:
            metadata['bibliography'] = {'t': 'MetaString', 'c': 'references.bib'}
            # plainnat prints an authorless entry's key in the bibliography.
            # plainurl supplies numeric labels while retaining URL/DOI fields;
            # plain would lose reader-facing locators. Do not rewrite records.
            # A template with its own literal bibliography style still owns it.
            default_bst = ('plainurl' if numeric_citations else 'plainnat') if template_files else (
                'plainurl' if article else 'ACM-Reference-Format')
            metadata['biblio-style'] = {'t': 'MetaString', 'c': default_bst}
        main = run([pandoc, '--from=json', '--to=latex', '--natbib', '--no-highlight', '--wrap=none',
            '--standalone', '--template=template.latex'], cwd=output,
            text=json.dumps({**ast, 'meta': metadata,
                'blocks': [{'t': 'RawBlock', 'c': ['latex', r'\input{body.tex}']}]}))
        (output / "main.tex").write_text(main, encoding="utf-8")
        publication_view['presentation'] = {'citation_style': 'numeric' if numeric_citations else citation_style,
            'engine': engine,
            'inputs': {key: hashlib.sha256((output/key).read_bytes()).hexdigest() for key in
                dict.fromkeys(['main.tex', 'body.tex', 'references.bib', 'template.latex', *template_files])}}
        view_path = output / 'publication_view.json'
        view_path.write_text(json.dumps(publication_view, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        manifest['inspection_view'] = {'path': view_path.name,
            'sha256': hashlib.sha256(view_path.read_bytes()).hexdigest(), 'schema': 'publication_view.v1'}
        readme = (
            "Editable ACM acmart manuscript demonstration, not a conference-specific submission.\n"
            "Edit main.tex/body.tex/references.bib and the figures. The export does not certify research claims.\n"
            "Class and bibliography style: https://ctan.org/pkg/acmart (install via your TeX distribution).\n"
            "Dependencies: pdflatex, bibtex, acmart and its packages; Pandoc for regeneration; librsvg for SVG conversion.\n"
            "Technical text wrapping requires fvextra and seqsplit from your TeX distribution.\n"
            "Fenced code is literal editable input in code/block-*.txt; keep code/ with the project.\n"
            "Install the full CM-Super font package for Computer Modern fallback text symbols; its minimal 10pt-only subset may prevent restricted builds at other sizes.\n"
            "Compile in this directory: pdflatex -no-shell-escape -halt-on-error main.tex; bibtex main; "
            "pdflatex -no-shell-escape -halt-on-error main.tex (twice).\n"
            "main.tex protects ACM's incomplete-record citation labels using xparse, including ordinary clean builds. "
            "Missing authors/dates remain missing; BibTeX may warn about those fields. Do not replace them with guesses.\n"
            "source.md uses the exported figure paths, not the original report directory.\n"
            "Native experiment record links and their explicitly registered source copies travel with this project.\n"
            "Other local source-evidence links are retained as labels; their original targets are listed in export.json.\n"
            "No arbitrary linked datasets or source directories are copied automatically.\n"
            "The built-in compile option restricts file access and records logs. Add author/venue metadata yourself.\n"
        )
        if template_files:
            readme = (
                'Editable publication converted with the explicitly supplied Pandoc LaTeX template.\n'
                'Canonical Markdown, bibliography and figure inputs were not edited. source.md uses portable figure paths.\n'
                'Keep template.latex, companion files, code/ and figures/ with main.tex/body.tex/references.bib.\n'
                'Supported contract: $body$, $title$, $abstract$, the standard '
                '$for(header-includes)$$header-includes$$endfor$ hook (required in preamble), '
                '$bibliography$, $biblio-style$; no Pandoc partials, scripts, filters, downloads or arbitrary metadata.\n'
                'header-includes contains renderer-owned support only; source YAML contributes only title and subtitle text.\n'
                'Templates own class, packages, title/abstract placement and BibTeX style. '
                'Only pdflatex or xelatex with BibTeX is supported; no Biber or external build recipes.\n'
                'Body hierarchy uses the declared top_level_division when supplied; no class-name inference.\n'
                'pdfLaTeX support covers ordinary Latin text and the bounded scientific Greek/math helper, not CJK.\n'
                'Broader Unicode requires optional xelatex and suitable installed fonts/packages selected by the template; '
                'no fonts are provisioned and CJK rendering is unverified.\n'
                'Fenced code remains literal in code/block-*.txt; fvextra and seqsplit are required.\n'
                'Trusted TeX can execute TeX primitives and installed packages. No shell escape is enabled; '
                'file restrictions and resource limits are not a security sandbox. Use only trusted templates/companions.\n'
                'No official requirements, author anonymity, page limit or visual compliance is certified. '
                'Inspect export.json, build.log and any requested full preview independently.\n'
                'Missing authors/dates remain missing. External evidence paths are listed in export.json, not copied.\n'
                f"Rebuild here: {template.get('engine', 'pdflatex')} -no-shell-escape -halt-on-error main.tex; "
                'bibtex main (if cited); repeat the TeX command twice.\n')
        if article:
            readme = (
                'Editable general article, single-column A4 with 25 mm margins. No venue format is claimed.\n'
                'Keep main.tex/body.tex/template.latex/references.bib, code/ and figures/ together.\n'
                'source.md retains the authored title, sections, exact citations and portable image paths.\n'
                'Dependencies: Pandoc; selected TeX engine, geometry, natbib, hyperref, '
                'amsmath/amssymb, longtable/booktabs/array/calc, fvextra/seqsplit/etoolbox; '
                'BibTeX and plainurl (TeX urlbst package) for cited references; librsvg for SVG conversion.\n'
                'No automatic installation, font download or custom build script. '
                'Engine selection uses the existing Pandoc visible text (including code/math/captions) and bibliography, '
                'not Markdown locators or discarded YAML, and never an installed-tool fallback. Windows-1252 text and the fixed '
                'scientific Unicode map use pdfLaTeX; other characters select XeLaTeX with CTeX/Fandol. '
                + ('XeLaTeX also requires DejaVu Sans and DejaVu Sans Mono. '
                   if article_rendering['schema_version'] == 'article-rendering.v3' else '') +
                'pdfLaTeX uses fontenc/inputenc/textcomp. Unsupported scripts/fonts require a trusted supplied template.\n'
                f"Selected engine: {engine}; policy: {article_rendering['schema_version']}. See export.json article_rendering.\n"
                'Missing dependencies or glyphs fail publication; no substitution, source edits or engine retry.\n'
                'Citations are numeric by default; bibliography records and missing metadata are not rewritten.\n'
                f'Rebuild here: {engine} -no-shell-escape -halt-on-error main.tex; '
                'bibtex main (if cited); repeat the selected TeX command twice.\n'
                + ('The framework embeds a Unicode map for Adobe-GB1 fonts in its compiled PDF. '
                   'A standalone XeLaTeX rebuild may require a viewer with CJK maps; re-export through '
                   'the framework for the same portable PDF.\n' if engine == 'xelatex' else '') +
                'The shared renderer restricts file access and records logs; TeX is not a security sandbox.\n'
                'No scientific, visual, anonymity or page-limit compliance is certified. '
                'Inspect the PDF and any requested previews independently.\n')
        if citation_style is not None:
            readme += ('Explicit citation_style: ' + citation_style + '.\n'
                + ('Natbib citations use bracketed numbers, including narrative and suppress-author citations. '
                   'The template must load natbib. '
                   + ('Default biblio-style is plainurl (TeX urlbst package, retaining URL/DOI); an explicit template style remains authoritative. '
                      if template_files else 'Built-in article uses plainurl. ' if article else 'Built-in ACM retains ACM-Reference-Format. ')
                   +
                   'Class, body, bibliography records and exact citation keys are preserved; no author/year fields are inferred.\n'
                   if citation_style == 'numeric' else
                   ('Template citation defaults are preserved (built-in article remains numeric).\n' if article else
                    'Template citation defaults are preserved (built-in ACM remains acmnumeric).\n')))
        readme += ('Figure pagination measures captions once using the selected template at its native font size. '
            'Only graphics are reduced to the remaining page area; small graphics are not enlarged. '
            'Captions that leave no image area fail with a simple-ar TeX error. '
            'Compound/nested graphics require separate figures; inspect image readability in all-page previews.\n')
        readme += ('export.json public_artifacts lists the portable editable project and compiled PDF, when available. '
            'The logical inspection view, build logs, check evidence and preview pages remain in the original '
            'export for diagnosis; they are not required project inputs. Rebuilding generates new build logs.\n')
        (output / 'README.txt').write_text(readme, encoding='utf-8')
        manifest["status"] = "exported"
        # Forecast the bounded PDF suffix without reserving/charging it. Each
        # physical invocation still goes through the core process ledger.
        pdf_needs = {'process_invocations': 0, 'process_wall_seconds': 0}
        if render_preview or (checks is not None and 'max_pages' in checks):
            pdf_needs['process_invocations'] += 1
            pdf_needs['process_wall_seconds'] = max(pdf_needs['process_wall_seconds'],30)
        if checks is not None and 'forbidden_identifiers' in checks:
            pdf_needs['process_invocations'] += 1
            pdf_needs['process_wall_seconds'] = max(pdf_needs['process_wall_seconds'],30)
        if render_preview:
            pdf_needs['process_invocations'] += 1
            pdf_needs['process_wall_seconds'] = max(pdf_needs['process_wall_seconds'],90)
        if compile_pdf:
            manifest.update(_compile(output, bool(citations), runner=runner,
                **({'preflight': preflight, 'following_processes': pdf_needs} if preflight is not None else {}),
                **({'engine': engine} if template_files or article else {}),
                **({'fail_on_missing_glyphs': True} if article or template_files else {})))
        if manifest['compiled'] and preflight is not None and pdf_needs['process_invocations']:
            preflight(pdf_needs)
        pdf_info = {}  # Same-export observations only; never upgrade history.
        if checks is not None:
            if manifest['compiled']:
                _check_publication_pdf(output, manifest['checks'], runner=run, pdf_info=pdf_info)
            if manifest['checks']['status'] != 'passed':
                manifest['status'] = 'checks_failed'
                manifest['error'] = ((manifest.get('compile_note', '') + ' ') if article and not manifest['compiled'] else '') + 'Declared publication checks did not pass; inspect checks.results. Editable project retained; no automatic revision or recompilation.'
        if render_preview:
            if not manifest['compiled']:
                raise ReportExportError(manifest.get('compile_note') or "PDF compilation did not produce a PDF; requested preview unavailable")
            manifest['pdf_preview'].update(_render_pdf_preview(output, runner=run, pdf_info=pdf_info))
    except ReportExportResourceError as exc:
        manifest.update(status='failed', failure_kind=exc.failure_kind, error=str(exc))
        raise ReportExportResourceError(f"Export stopped; retained files and export.json at {output}: {exc}") from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        manifest.update(status="failed", error=str(exc))
        raise ReportExportError(f"Export failed; retained files and export.json at {output}: {exc}") from exc
    finally:
        if manifest['compiled'] and (output / 'main.pdf').is_file():
            manifest['public_artifacts'].append('main.pdf')
        manifest['public_artifacts'] = sorted({path for path in manifest['public_artifacts']
            if path == 'export.json' or (output / path).is_file()})
        (output / "export.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _pdf_information(pdf: Path, *, runner: Callable, cache: dict) -> str:
    """One byte-bound metadata observation, including failures, per export."""
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    if cache:
        if cache['sha256'] != digest:
            raise ReportExportError('PDF changed after metadata observation; retain both versions')
        if 'error' in cache:
            raise ReportExportError(cache['error'])
        return cache['text']
    cache['sha256'] = digest
    try:
        executable = shutil.which('pdfinfo')
        if not executable:
            raise ReportExportError('Required Poppler tool unavailable: pdfinfo')
        text = runner([executable, str(pdf)], cwd=pdf.parent, timeout=30, env={'LC_ALL': 'C'})
        if len(text.encode('utf-8', errors='strict')) > 64_000 or '\ufffd' in text:
            raise ReportExportError('Poppler output exceeds check bound or contains replacement characters; no complete check')
        if hashlib.sha256(pdf.read_bytes()).hexdigest() != digest:
            raise ReportExportError('PDF changed during metadata observation')
        cache['text'] = text
        return text
    except ReportExportResourceError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        cache['error'] = str(exc)
        raise


def _check_publication_pdf(output: Path, receipt: dict[str, Any], *, runner: Callable,
                           pdf_info: dict | None = None) -> None:
    """Independent observations through the existing runner and process owner."""
    pdf = output / 'main.pdf'
    results = receipt['results']
    try:
        if pdf.is_symlink() or not pdf.is_file() or not 0 < pdf.stat().st_size <= 32_000_000:
            raise ReportExportError('Checks require a nonempty PDF no larger than 32 MB')
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    except OSError as exc:
        for row in results.values():
            row.update(status='blocked', error=str(exc))
        return
    except ReportExportError as exc:
        for row in results.values():
            row.update(status='blocked', error=str(exc))
        return
    receipt['pdf_sha256'] = digest
    evidence = output / 'checks'
    evidence.mkdir()
    for rule, row in results.items():
        try:
            if rule == 'max_pages':
                text = _pdf_information(pdf, runner=runner, cache=pdf_info if pdf_info is not None else {})
            else:
                executable = shutil.which('pdftotext')
                if not executable:
                    raise ReportExportError('Required Poppler tool unavailable: pdftotext')
                text = runner([executable, '-enc', 'UTF-8', str(pdf), '-'], cwd=output,
                    timeout=30, env={'LC_ALL': 'C'})
            raw = text.encode('utf-8', errors='strict')
            if rule != 'max_pages' and (len(raw) > 1_000_000 or '\ufffd' in text):
                raise ReportExportError('Poppler output exceeds check bound or contains replacement characters; no complete check')
            path = evidence / ('pdfinfo.txt' if rule == 'max_pages' else 'text.txt')
            path.write_bytes(raw)
            row.clear()
            row.update(evidence=path.relative_to(output).as_posix(),
                evidence_sha256=hashlib.sha256(raw).hexdigest())
            if rule == 'max_pages':
                counts = re.findall(r'^Pages:\s*([0-9]+)\s*$', text, re.M)
                if len(counts) != 1 or int(counts[0]) < 1:
                    raise ReportExportError('Poppler did not report one positive PDF page count')
                count = int(counts[0])
                row.update(status='passed' if count <= receipt['rules'][rule] else 'failed',
                    page_count=count, max_pages=receipt['rules'][rule], scope='All PDF pages, including references and appendices')
            else:
                if not text.strip():
                    raise ReportExportError('PDF has no extractable text; literal check unavailable')
                matches = [{'literal': literal, 'count': text.count(literal)}
                           for literal in receipt['rules'][rule] if literal in text]
                row.update(status='failed' if matches else 'passed', matches=matches,
                    matching='Case-sensitive exact Unicode substrings; no normalization, regex, whitespace joining or OCR',
                    scope='Extracted text only; absence does not establish anonymity. Images, metadata and indirect identity are not covered.')
        except ReportExportResourceError as exc:
            row.update(status='blocked', error=str(exc))
            raise
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            row.update(status='blocked', error=str(exc))
    # Pin both observations to the same visible PDF, including failed rules.
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != digest:
        for row in results.values():
            row.update(status='blocked', error='PDF changed during checks; observations cannot be combined')
    receipt['status'] = ('passed' if all(row['status'] == 'passed' for row in results.values())
                         else 'blocked' if any(row['status'] == 'blocked' for row in results.values()) else 'failed')


def _pdf_preview_command(executable: str, source: str, first: int, last: int,
                         *, prefix: Path | None = None) -> list[str]:
    argv = [executable, '-png', '-r', '120', '-scale-to', '1600', '-f', str(first), '-l', str(last)]
    return [*argv, '-singlefile', source] if prefix is None else [*argv, source, str(prefix)]


def render_pdf_page(content: bytes, page: int) -> tuple[bytes, int]:
    """Render one page of the caller's already read PDF version to PNG."""
    from io import BytesIO
    from pypdf import PdfReader

    executable = shutil.which('pdftoppm')
    if executable is None:
        raise ReportExportError('PDF page preview requires Poppler pdftoppm')
    count = len(PdfReader(BytesIO(content)).pages)
    if not 1 <= page <= count:
        raise ValueError('PDF page is outside the document')
    rendered = subprocess.run(_pdf_preview_command(executable, '-', page, page),
        input=content, capture_output=True, timeout=30, check=False)
    if rendered.returncode != 0 or not rendered.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ReportExportError('Poppler could not render the selected PDF page')
    return rendered.stdout, count


def _render_pdf_preview(output: Path, *, runner: Callable, pdf_info: dict | None = None) -> dict[str, Any]:
    """Render all actual pages; never infer visual quality."""
    pdftoppm = shutil.which('pdftoppm')
    if not pdftoppm:
        raise ReportExportError("PDF preview requires Poppler pdfinfo and pdftoppm; compiled PDF and editable source retained")
    pdf = output / 'main.pdf'
    if not pdf.is_file() or not pdf.stat().st_size:
        raise ReportExportError("Compiled PDF is missing or empty; requested preview unavailable")
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    info = _pdf_information(pdf, runner=runner, cache=pdf_info if pdf_info is not None else {})
    counts = re.findall(r'^Pages:\s*([0-9]+)\s*$', info, re.M)
    if len(counts) != 1:
        raise ReportExportError("Poppler did not report one PDF page count; no bounded full preview")
    page_count = int(counts[0])
    if page_count < 1:
        raise ReportExportError(f"PDF has {page_count} pages; full preview requires at least one page")
    previews = output / 'previews'
    previews.mkdir()
    runner(_pdf_preview_command(pdftoppm, str(pdf), 1, page_count, prefix=previews / 'page'),
        cwd=output, timeout=90)
    expected = [previews / f'page-{page:0{len(str(page_count))}d}.png' for page in range(1, page_count + 1)]
    if set(previews.iterdir()) != set(expected):
        raise ReportExportError("Poppler preview files do not match every requested PDF page; retained output is incomplete or unexpected")
    # Pillow already validates image inputs for inspect_images. Check dimensions
    # before decoding; 4 pages at 5 MiB each fit that tool's 20 MiB input bound.
    from PIL import Image
    for path in expected:
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 5 * 1024 * 1024:
            raise ReportExportError("PDF preview page is missing or exceeds 5 MiB; no complete bounded preview")
        try:
            with Image.open(path) as image:
                if image.format != 'PNG' or not (1 <= image.width <= 1600 and 1 <= image.height <= 1600):
                    raise ReportExportError("PDF preview page exceeds the 1600 pixel dimension limit or is not PNG")
                image.verify()
            with Image.open(path) as image:
                image.load()
        except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise ReportExportError(f"Invalid PDF preview PNG; retained page {path.name}: {exc}") from exc
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != digest:
        raise ReportExportError('PDF changed during preview rendering; retained pages cannot certify this version')
    return {'rendered': True, 'page_count': page_count,
            'pages': [path.relative_to(output).as_posix() for path in expected]}


def _missing_tex_glyphs(output: Path, text: str) -> list[str]:
    log = output / 'main.log'
    if log.is_file():
        text += '\n' + log.read_text(encoding='utf-8', errors='replace')
    return list(dict.fromkeys(re.findall(r'Missing character:[^\n]*', text)))


def _embed_adobe_gb1_unicode(pdf: Path) -> None:
    """Make XeTeX's Adobe-GB1 CID fonts readable without viewer-side CMaps."""
    from importlib import resources
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    writer.clone_document_from_reader(PdfReader(pdf))
    fonts = []
    visited = set()

    def visit(resource):
        resource = resource.get_object()
        if id(resource) in visited:
            return
        visited.add(id(resource))
        font_resources = resource.get('/Font')
        for ref in font_resources.get_object().values() if font_resources else ():
            font = ref.get_object()
            if (font.get('/Subtype') != '/Type0' or font.get('/Encoding') not in {'/Identity-H', '/Identity-V'}
                    or font.get('/ToUnicode')):
                continue
            descendants = font.get('/DescendantFonts', [])
            info = descendants[0].get_object().get('/CIDSystemInfo') if descendants else None
            info = info.get_object() if info else {}
            if info.get('/Registry') == 'Adobe' and info.get('/Ordering') == 'GB1':
                fonts.append(font)
        xobjects = resource.get('/XObject')
        for ref in xobjects.get_object().values() if xobjects else ():
            nested = ref.get_object().get('/Resources')
            if nested is not None:
                visit(nested)

    for page in writer.pages:
        if page.get('/Resources') is not None:
            visit(page['/Resources'])
    if not fonts:
        return

    # The bundled Adobe resource retains its original copyright and license.
    cmap = resources.files('simple_ar').joinpath('report_templates/cmaps/Adobe-GB1-UCS2.gz')
    if not cmap.is_file():
        cmap = Path(__file__).resolve().parents[3] / 'templates/report/cmaps/Adobe-GB1-UCS2.gz'
    stream = DecodedStreamObject()
    stream.set_data(gzip.decompress(cmap.read_bytes()))
    reference = writer._add_object(stream.flate_encode())
    for font in fonts:
        font[NameObject('/ToUnicode')] = reference
    with tempfile.NamedTemporaryFile(dir=pdf.parent, suffix='.pdf', delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            writer.write(temporary)
            temporary.close()
            os.replace(temporary_path, pdf)
        finally:
            temporary_path.unlink(missing_ok=True)


def _compile(output: Path, has_citations: bool, *, runner: Callable | None = None,
             engine: str = 'pdflatex', preflight: Callable[[dict[str, int]], None] | None = None,
             following_processes: dict[str, int] | None = None,
             fail_on_missing_glyphs: bool = False) -> dict[str, Any]:
    if engine not in {'pdflatex', 'xelatex'}:
        raise ReportExportError('Unsupported TeX engine')
    latex, bibtex = shutil.which(engine), shutil.which("bibtex")
    if not latex or (has_citations and not bibtex):
        if fail_on_missing_glyphs:
            missing = [name for name, available in ((engine, latex), ('bibtex', bibtex if has_citations else True))
                if not available]
            return {'status': 'compile_failed', 'compiled': False,
                'compile_note': 'Missing publication dependencies: ' + ', '.join(missing)
                    + ('; Unicode content selected XeLaTeX, requiring CTeX and Fandol fonts.' if engine == 'xelatex' else '.')
                    + ' Editable project retained; no engine fallback or automatic installation.'}
        return {"status": "exported", "compiled": False, "compile_note": "TeX unavailable in this environment; editable source retained. Use format='html' for zero-TeX standalone HTML output, or compile on a host with TeX installed."}
    env = {**os.environ, "openin_any": "p", "openout_any": "p", "shell_escape": "f"}
    command = [latex, "-no-shell-escape", "-halt-on-error", "-interaction=nonstopmode", "main.tex"]
    commands = [command, *([[bibtex, "main"]] if has_citations else []), command, command]
    logs: list[str] = []
    try:
        if preflight is not None:
            preflight({'process_invocations': len(commands) + (following_processes or {}).get('process_invocations', 0),
                # Sequential processes settle unused time between invocations;
                # their timeout sum is not a minimum execution cost.
                'process_wall_seconds': max(90,(following_processes or {}).get('process_wall_seconds',0))})
        for argv in commands:
            logs.append((runner or _run)(argv, cwd=output, timeout=90, env=env))
            if fail_on_missing_glyphs:
                missing = _missing_tex_glyphs(output, logs[-1])
                if missing:
                    raise ReportExportError('Required glyphs are missing: ' + '; '.join(missing))
    except ReportExportResourceError as exc:
        logs.append(str(exc))
        raise
    except (OSError, subprocess.SubprocessError, ReportExportError) as exc:
        logs.append(str(exc))
        note = str(exc)
        if fail_on_missing_glyphs:
            missing = _missing_tex_glyphs(output, note)
            if missing:
                note = 'Required glyphs are missing: ' + '; '.join(missing)
            note = (f'Publication {engine} compilation failed; '
                + ('check the Unicode packages and fonts selected for this publication. ' if engine == 'xelatex' else '')
                + 'No engine fallback or content substitution. ' + note)
        return {"status": "compile_failed", "compiled": False, "compile_note": note}
    finally:
        (output / "build.log").write_text("\n".join(logs), encoding="utf-8")
    compiled = (output / "main.pdf").is_file()
    if compiled and engine == 'xelatex':
        _embed_adobe_gb1_unicode(output / 'main.pdf')
    final_log = (output / "main.log").read_text(encoding="utf-8", errors="replace") if (output / "main.log").is_file() else ""
    warnings = re.findall(r"(?:Class \w+ Warning|LaTeX Warning|Package \w+ Warning):[^\n]*|Overfull \\[hv]box[^\n]*|Missing character:[^\n]*", final_log)
    return {"status": "compiled" if compiled else "compile_failed", "compiled": compiled,
            "compile_warnings": list(dict.fromkeys(warnings))}


def _collect_local_tex_inputs(tex_text: str, root: Path, *, _seen: set[Path] | None = None, _depth: int = 0) -> list[Path]:
    """Collect workspace-local ``\\input{...}`` companion `.tex` files safely (bounded depth, no traversal)."""
    if _depth >= 3:
        return []
    seen = _seen if _seen is not None else set()
    found: list[Path] = []
    # Strip % comments
    clean = "\n".join(re.sub(r"(?<!\\)%.*$", "", ln) for ln in tex_text.splitlines())
    for match in re.finditer(r"\\input\{([^}]+)\}", clean):
        raw_ref = match.group(1).strip()
        if not raw_ref or ".." in Path(raw_ref).parts or Path(raw_ref).is_absolute():
            continue
        cand = root / (raw_ref if raw_ref.endswith(".tex") else f"{raw_ref}.tex")
        try:
            resolved = cand.resolve(strict=True)
        except OSError:
            continue
        if not resolved.is_relative_to(root) or not resolved.is_file() or resolved in seen:
            continue
        if any(part.startswith(".") for part in resolved.relative_to(root).parts):
            continue
        seen.add(resolved)
        found.append(resolved)
        nested = resolved.read_text(encoding="utf-8", errors="replace")
        found.extend(_collect_local_tex_inputs(nested, root, _seen=seen, _depth=_depth + 1))
    return found


def _select_tex_engine(tex_text: str, *, requested: str = "auto") -> str:
    if requested in {"pdflatex", "xelatex"}:
        return requested
    # Detect explicit XeLaTeX packages or non-Latin CJK characters
    if re.search(r"\\usepackage(?:\[[^\]]*\])?\{[^}]*(?:xeCJK|ctex|fontspec)[^}]*\}", tex_text):
        return "xelatex"
    if re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", tex_text):
        return "xelatex"
    return "pdflatex"


def export_tex_report(
    report_dir: Path,
    output_dir: Path,
    *,
    body_name: str = "main.tex",
    compile_pdf: bool = True,
    render_preview: bool = False,
    runner: Callable | None = None,
    preflight: Callable[[dict[str, int]], None] | None = None,
    validate_asset: Callable[[Path], str | None] | None = None,
    resolve_image: Callable[[Path], Path] | None = None,
    checks: dict[str, Any] | None = None,
    engine: str = "auto",
) -> dict[str, Any]:
    """Compile an authored workspace `.tex` manuscript directly through the shared TeX runner.

    Requires zero Pandoc. Copies the `.tex` manuscript, optional `references.bib`,
    local `\\input{...}` companions, and referenced `\\includegraphics` figures into
    a fresh immutable export project with full SHA-256 asset validation and
    `pdflatex`/`xelatex` + `bibtex` compilation.
    """
    from simple_ar.report.html_export import latex_image_targets

    root = report_dir.resolve()
    output = output_dir.resolve()
    if render_preview and not compile_pdf:
        raise ReportExportError("render_preview requires compile_pdf=true")
    if checks is not None:
        validate_publication_checks(checks)
        if not compile_pdf:
            raise ReportExportError("checks requires compile_pdf=true")
    if Path(body_name).name != body_name or Path(body_name).suffix.lower() != ".tex":
        raise ReportExportError("Native TeX export requires a .tex filename inside the manuscript directory")
    body_path = root / body_name
    if not body_path.is_file():
        raise ReportExportError(f"TeX manuscript not found: {body_path}")
    if output.exists():
        raise ReportExportError("Choose a new output directory; existing exports are retained.")

    source_bytes = body_path.read_bytes()
    tex_text = source_bytes.decode("utf-8")
    selected_engine = _select_tex_engine(tex_text, requested=engine)
    run = runner or _run

    manifest: dict[str, Any] = {
        "schema_version": "report_export.v1",
        "format": "latex-source",
        "source_tex": body_name,
        "engine": selected_engine,
        "status": "preparing",
        "compiled": False,
        "figures": [],
        "public_artifacts": ["main.tex", "export.json"],
    }
    if checks is not None:
        manifest["checks"] = {"rules": deepcopy(checks), "status": "not_run", "results": {}}
    if render_preview:
        manifest["pdf_preview"] = {"rendered": False, "page_count": 0, "pages": []}

    output.mkdir(parents=True, exist_ok=True)
    try:
        (output / "main.tex").write_bytes(source_bytes)

        # Copy optional references.bib
        bib_path = root / "references.bib"
        has_bib_file = False
        if bib_path.is_file():
            if bib_path.is_symlink() or not bib_path.resolve().is_relative_to(root):
                raise ReportExportError("references.bib escapes the manuscript directory")
            bib_digest = validate_asset(bib_path) if validate_asset is not None else None
            bib_bytes = bib_path.read_bytes()
            if bib_digest is not None and hashlib.sha256(bib_bytes).hexdigest() != bib_digest:
                raise ReportExportError("references.bib changed during copying")
            (output / "references.bib").write_bytes(bib_bytes)
            manifest["public_artifacts"].append("references.bib")
            has_bib_file = True

        # Copy workspace-local \input{...} companions preserving relative layout
        for inc_path in _collect_local_tex_inputs(tex_text, root):
            inc_digest = validate_asset(inc_path) if validate_asset is not None else None
            inc_bytes = inc_path.read_bytes()
            if inc_digest is not None and hashlib.sha256(inc_bytes).hexdigest() != inc_digest:
                raise ReportExportError(f"Included TeX input changed during copying: {inc_path.name}")
            rel = inc_path.relative_to(root)
            dest = output / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(inc_bytes)
            manifest["public_artifacts"].append(rel.as_posix())

        # Copy referenced \includegraphics targets preserving relative paths for LaTeX
        img_targets = latex_image_targets(tex_text, root, prefer_raster=False)
        for target in img_targets:
            src_img = _asset_path(root, target, resolve_image=resolve_image)
            img_digest = validate_asset(src_img) if validate_asset is not None else None
            img_bytes = src_img.read_bytes()
            if img_digest is not None and hashlib.sha256(img_bytes).hexdigest() != img_digest:
                raise ReportExportError(f"Image input changed during copying: {target}")
            rel_target = Path(target)
            if rel_target.is_absolute() or ".." in rel_target.parts:
                # Flatten out-of-dir mounted image under figures/ and keep record
                dest = output / "figures" / src_img.name
            else:
                dest = output / rel_target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(img_bytes)
            rel_posix = dest.relative_to(output).as_posix()
            manifest["figures"].append({"source": target, "copied": rel_posix})
            manifest["public_artifacts"].append(rel_posix)

        clean_tex = "\n".join(re.sub(r"(?<!\\)%.*$", "", ln) for ln in tex_text.splitlines())
        has_citations = has_bib_file and bool(
            re.search(r"\\(?:cite[pt]?|bibliography)\b", clean_tex)
        )
        manifest["status"] = "exported"

        pdf_needs = {"process_invocations": 0, "process_wall_seconds": 0}
        if render_preview or (checks is not None and "max_pages" in checks):
            pdf_needs["process_invocations"] += 1
            pdf_needs["process_wall_seconds"] = max(pdf_needs["process_wall_seconds"], 30)
        if checks is not None and "forbidden_identifiers" in checks:
            pdf_needs["process_invocations"] += 1
            pdf_needs["process_wall_seconds"] = max(pdf_needs["process_wall_seconds"], 30)
        if render_preview:
            pdf_needs["process_invocations"] += 1
            pdf_needs["process_wall_seconds"] = max(pdf_needs["process_wall_seconds"], 90)

        if compile_pdf:
            manifest.update(
                _compile(
                    output,
                    has_citations,
                    runner=runner,
                    engine=selected_engine,
                    preflight=preflight,
                    following_processes=pdf_needs if preflight is not None else None,
                    fail_on_missing_glyphs=False,
                )
            )
        if manifest["compiled"] and preflight is not None and pdf_needs["process_invocations"]:
            preflight(pdf_needs)
        pdf_info: dict[str, str] = {}
        if checks is not None:
            if manifest["compiled"]:
                _check_publication_pdf(output, manifest["checks"], runner=run, pdf_info=pdf_info)
            if manifest["checks"]["status"] != "passed":
                manifest["status"] = "checks_failed"
                manifest["error"] = (
                    "Declared publication checks did not pass; inspect checks.results. "
                    "Editable project retained; no automatic revision or recompilation."
                )
        if render_preview:
            if not manifest["compiled"]:
                raise ReportExportError(
                    manifest.get("compile_note")
                    or "PDF compilation did not produce a PDF; requested preview unavailable"
                )
            manifest["pdf_preview"].update(_render_pdf_preview(output, runner=run, pdf_info=pdf_info))
    except ReportExportResourceError as exc:
        manifest.update(status="failed", failure_kind=exc.failure_kind, error=str(exc))
        raise ReportExportResourceError(f"Export stopped; retained files and export.json at {output}: {exc}") from exc
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        manifest.update(status="failed", error=str(exc))
        raise ReportExportError(f"Export failed; retained files and export.json at {output}: {exc}") from exc
    finally:
        if manifest["compiled"] and (output / "main.pdf").is_file():
            manifest["public_artifacts"].append("main.pdf")
        manifest["public_artifacts"] = sorted(
            {path for path in manifest["public_artifacts"] if path == "export.json" or (output / path).is_file()}
        )
        (output / "export.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
