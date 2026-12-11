import katex from 'katex';

const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'CODE', 'PRE', 'TEXTAREA', 'NOSCRIPT', 'SVG', 'MATH']);

// Order matters: display math ($$...$$, \[...\]) before inline ($...$, \(...\)).
const MATH_PATTERN =
  /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|(?<!\\)\$(?!\s)(?:\\\$|[^$\n])+?(?<!\s)\$)/g;

const MATHML_STYLE = `
<style data-sar-mathml>
  math { font-family: "Cambria Math", "STIX Two Math", "Latin Modern Math", "Times New Roman", serif; font-size: 1.04em; }
  math[display="block"] { display: block; margin: 0.9em auto; text-align: center; overflow-x: auto; }
  .math-block { margin: 0.9em 0; text-align: center; overflow-x: auto; }
</style>
`;

function renderSegment(token: string): string {
  let expr = token;
  let displayMode = false;
  if (token.startsWith('$$') && token.endsWith('$$') && token.length >= 4) {
    expr = token.slice(2, -2).trim();
    displayMode = true;
  } else if (token.startsWith('\\[') && token.endsWith('\\]') && token.length >= 4) {
    expr = token.slice(2, -2).trim();
    displayMode = true;
  } else if (token.startsWith('\\(') && token.endsWith('\\)') && token.length >= 4) {
    expr = token.slice(2, -2).trim();
  } else if (token.startsWith('$') && token.endsWith('$') && token.length >= 2) {
    expr = token.slice(1, -1).trim();
  }
  if (!expr) return token;
  try {
    return katex.renderToString(expr, {
      displayMode,
      throwOnError: false,
      strict: 'ignore',
      output: 'mathml',
    });
  } catch {
    return token;
  }
}

/**
 * Statically pre-render LaTeX math expressions inside an HTML document to native
 * MathML using the locally bundled KaTeX library. Requires zero external CDN or
 * inline JS execution inside the sandboxed iframe.
 */
export function renderMathInHtml(htmlSource: string): string {
  if (!htmlSource || (!htmlSource.includes('$') && !htmlSource.includes('\\(') && !htmlSource.includes('\\['))) {
    return htmlSource;
  }
  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(htmlSource, 'text/html');

    // Remove blocked external KaTeX CDN script/link tags so the iframe doesn't stall.
    doc.querySelectorAll('script[src*="katex"], link[href*="katex"]').forEach((el) => el.remove());

    const walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
    const targets: Text[] = [];
    let current = walker.nextNode();
    while (current) {
      const parent = current.parentElement;
      if (parent && !SKIP_TAGS.has(parent.tagName)) {
        const val = current.nodeValue || '';
        if (val.includes('$') || val.includes('\\(') || val.includes('\\[')) {
          targets.push(current as Text);
        }
      }
      current = walker.nextNode();
    }

    let renderedAny = false;
    for (const node of targets) {
      const text = node.nodeValue || '';
      MATH_PATTERN.lastIndex = 0;
      if (!MATH_PATTERN.test(text)) continue;
      MATH_PATTERN.lastIndex = 0;

      const frag = doc.createDocumentFragment();
      let lastIndex = 0;
      let match: RegExpExecArray | null;
      while ((match = MATH_PATTERN.exec(text)) !== null) {
        if (match.index > lastIndex) {
          frag.appendChild(doc.createTextNode(text.slice(lastIndex, match.index)));
        }
        const wrapper = doc.createElement('span');
        wrapper.innerHTML = renderSegment(match[0]);
        while (wrapper.firstChild) {
          frag.appendChild(wrapper.firstChild);
        }
        lastIndex = match.index + match[0].length;
        renderedAny = true;
      }
      if (lastIndex < text.length) {
        frag.appendChild(doc.createTextNode(text.slice(lastIndex)));
      }
      node.parentNode?.replaceChild(frag, node);
    }

    if (renderedAny && doc.head && !doc.head.querySelector('style[data-sar-mathml]')) {
      doc.head.insertAdjacentHTML('beforeend', MATHML_STYLE);
    }
    return '<!DOCTYPE html>\n' + doc.documentElement.outerHTML;
  } catch {
    return htmlSource;
  }
}
