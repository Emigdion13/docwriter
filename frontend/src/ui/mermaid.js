/* =================================================================
   MERMAID  (frontend/src/ui/mermaid.js)
   Draws ```mermaid code blocks in the preview as diagrams, like
   Obsidian does. Mermaid is a big library, so it is loaded only the
   first time a note actually has a mermaid block.
   ================================================================= */

import DOMPurify from 'dompurify';

let loading = null;
let counter = 0;

function loadMermaid() {
  if (!loading) loading = import('mermaid').then(module => module.default);
  return loading;
}

/* The app's light theme is Arctic; the others are dark. */
function mermaidTheme() {
  return document.documentElement.getAttribute('data-theme') === 'arctic' ? 'default' : 'dark';
}

/* The fenced blocks the renderer labelled `mermaid`. */
function mermaidBlocks(container) {
  return [...container.querySelectorAll('pre.code')].filter(pre =>
    (pre.querySelector(':scope > .lang')?.textContent || '').trim().toLowerCase() === 'mermaid');
}

/**
 * Replaces every mermaid code block in `container` with its diagram.
 * `isCurrent()` turns false when a newer render has started, and then this one
 * stops touching the page. A block that does not parse stays a code block
 * with the error under it, so a typo never hides the text.
 * `onDrawn(figure, source)` runs for each drawn diagram (the chat adds its
 * Copy and Expand buttons there).
 */
export async function renderMermaidBlocks(container, isCurrent = () => true, onDrawn = null) {
  const blocks = mermaidBlocks(container);
  if (!blocks.length) return;

  let mermaid;
  try {
    mermaid = await loadMermaid();
  } catch {
    return; // Leave the code blocks as they are.
  }
  if (!isCurrent()) return;

  mermaid.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
    theme: mermaidTheme(),
    fontFamily: 'Inter, system-ui, sans-serif',
    // Plain SVG text instead of HTML labels, so the sanitizer below can keep
    // the whole drawing without allowing HTML inside SVG.
    flowchart: { htmlLabels: false },
    htmlLabels: false
  });

  for (const pre of blocks) {
    if (!isCurrent() || !pre.isConnected) return;
    const source = pre.querySelector('code')?.textContent || '';
    const id = `vn-mermaid-${++counter}`;
    try {
      const { svg } = await mermaid.render(id, source);
      if (!isCurrent() || !pre.isConnected) return;
      const figure = document.createElement('div');
      figure.className = 'vn-mermaid';
      figure.innerHTML = DOMPurify.sanitize(svg, {
        USE_PROFILES: { svg: true, svgFilters: true },
        ADD_TAGS: ['style']
      });
      pre.replaceWith(figure);
      onDrawn?.(figure, source);
    } catch (err) {
      // Mermaid may leave its scratch element behind after a failed render.
      document.getElementById(id)?.remove();
      document.getElementById(`d${id}`)?.remove();
      if (!isCurrent() || !pre.isConnected) return;
      pre.querySelector(':scope > .vn-mermaid-error')?.remove();
      const note = document.createElement('div');
      note.className = 'vn-mermaid-error';
      note.textContent = `Diagram could not be drawn: ${String(err?.message || err).split('\n')[0]}`;
      pre.appendChild(note);
    }
  }
}
