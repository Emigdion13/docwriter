/* =================================================================
   CLAUDE PROJECT DIALOG  (frontend/src/ui/claudeProjectDialog.js)
   Create or edit a Claude project: a name, and instructions every chat
   in it starts with.  Resolves { action: 'save', name, instructions },
   { action: 'delete' }, { action: 'clear' } or null.  "Clear finished"
   shows only when finished chats exist (count passed in as `finished`).  Python checks and cleans both fields.
   ================================================================= */

import { icon } from '../icons.js';

const MAX_NAME = 60;
const MAX_INSTRUCTIONS = 8000;

export function projectDialog({ project = null, finished = 0 } = {}) {
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.className = 'overlay';
    overlay.style.setProperty('--c', 'var(--claude)');
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.innerHTML = `
      <form class="dialog cl-project-dialog" novalidate>
        <h3></h3>
        <p class="dlg-sub">Chats in a project start with its instructions. The app's own rules still win:
          the Encrypted vault stays out, and notes go only to AI-Notes.</p>
        <label class="field">
          <span>Name</span>
          <div class="field-row"><input name="name" type="text" autocomplete="off" spellcheck="false"
            placeholder="e.g. DataIngest tickets"></div>
        </label>
        <label class="field">
          <span>Instructions</span>
          <textarea name="instructions" rows="9" spellcheck="true"
            placeholder="How Claude should work in this project: context, the notes to read first, the tone, the format you want…"></textarea>
          <em class="cl-project-count"></em>
        </label>
        <div class="dlg-actions">
          <button class="btn danger cl-project-del" type="button" data-x="delete">${icon('trash', 14)}<span>Delete</span></button>
          <button class="btn cl-project-clear" type="button" data-x="clear">${icon('trash', 14)}<span></span></button>
          <button class="btn" type="button" data-x="cancel">Cancel</button>
          <button class="btn primary" type="submit" data-x="ok"></button>
        </div>
      </form>
    `;
    const form = overlay.querySelector('form');
    const name = form.elements.name;
    const instructions = form.elements.instructions;
    const count = overlay.querySelector('.cl-project-count');
    overlay.querySelector('h3').textContent = project ? 'Edit project' : 'New project';
    overlay.querySelector('[data-x="ok"]').textContent = project ? 'Save' : 'Create project';
    // A new project has nothing to delete (.btn's display would beat `hidden`, so remove it).
    if (!project) overlay.querySelector('[data-x="delete"]').remove();
    const clearBtn = overlay.querySelector('[data-x="clear"]');
    if (!project || !finished) clearBtn.remove();
    else clearBtn.querySelector('span').textContent = `Clear ${finished} finished`;
    name.maxLength = MAX_NAME;
    instructions.maxLength = MAX_INSTRUCTIONS;
    name.value = project?.name || '';
    instructions.value = project?.instructions || '';

    const paintCount = () => {
      count.textContent = `${instructions.value.length.toLocaleString()} / ${MAX_INSTRUCTIONS.toLocaleString()}`;
    };
    paintCount();
    instructions.addEventListener('input', paintCount);

    const done = (value) => {
      overlay.classList.remove('open');
      setTimeout(() => overlay.remove(), 260);
      resolve(value);
    };

    overlay.querySelector('[data-x="cancel"]').onclick = () => done(null);
    const del = overlay.querySelector('[data-x="delete"]');
    if (del) del.onclick = () => done({ action: 'delete' });
    const clear = overlay.querySelector('[data-x="clear"]');
    if (clear) clear.onclick = () => done({ action: 'clear' });
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      if (!name.value.trim()) {
        name.focus();
        return;
      }
      done({ action: 'save', name: name.value.trim(), instructions: instructions.value });
    });
    // Ctrl+Enter saves from the instructions box; Enter there adds a line.
    instructions.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        form.requestSubmit();
      }
    });
    overlay.addEventListener('mousedown', (e) => {
      if (e.target === overlay) done(null);
    });
    overlay.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        done(null);
      }
    });

    document.getElementById('overlays-root')?.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('open'));
    setTimeout(() => name.focus(), 60);
  });
}
