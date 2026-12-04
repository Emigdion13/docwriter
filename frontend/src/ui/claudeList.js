/* =================================================================
   CLAUDE LIST  (frontend/src/ui/claudeList.js)
   The Claude space's middle column.  At home it lists the Projects, then
   the chats that are in no project, newest first.  Opening a project shows
   only its chats, and a new chat there starts with the project's
   instructions.  The ✕ takes a chat off the list (Claude Code keeps its own
   history file).  Each row's icon colour shows its status: working, needs
   you (a pop-up, or a reply not opened yet), posted, or failed.
   ================================================================= */

import { icon } from '../icons.js';

function when(stamp) {
  if (!stamp) return '';
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return '';
  const today = new Date();
  const sameDay = date.toDateString() === today.toDateString();
  return sameDay
    ? date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
    : date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

/* Python's chat status (claude_chat._Chat.status), shown as the icon's colour
   and a word under the title, so a glance tells which chats need you. */
const STATUS = {
  working: 'Working…',
  ask: 'Needs your OK',
  reply: 'New reply',
  posted: 'Posted',
  failed: 'Failed',
  idle: ''
};
/* A project shows its most urgent chat. */
const URGENCY = ['ask', 'reply', 'failed', 'working', 'posted', 'idle'];
const needsYou = (status) => status === 'ask' || status === 'reply';

function statusOf(chat) {
  if (chat.status in STATUS) return chat.status;
  return chat.running ? 'working' : 'idle';
}

function mostUrgent(chats) {
  let best = 'idle';
  for (const c of chats) {
    const s = statusOf(c);
    if (URGENCY.indexOf(s) < URGENCY.indexOf(best)) best = s;
  }
  return best;
}

function setStatusClass(el, status) {
  for (const s of Object.keys(STATUS)) el.classList.toggle(`st-${s}`, s === status);
}

export function createClaudeList({ onOpen, onNew, onForget, onOpenProject, onEditProject }) {
  const section = document.createElement('section');
  section.className = 'cmdlist claudelist glass';
  section.setAttribute('aria-label', 'Claude chats');

  section.innerHTML = `
    <div class="nl-head">
      <button class="btn icon small cl-back" id="cl-back" type="button" aria-label="All projects and chats" title="Back to all chats" hidden>
        ${icon('left', 15)}
      </button>
      <div class="cl-head-txt">
        <div class="nl-title" id="cl-head-title">Chats</div>
        <div class="nl-count" id="cl-count">0 chats</div>
      </div>
      <div class="nl-actions">
        <button class="btn icon small" id="cl-edit-proj" type="button" aria-label="Edit project" title="Edit the name and instructions" hidden>
          ${icon('edit', 15)}
        </button>
        <button class="btn icon small" id="cl-new" type="button" aria-label="New chat" title="New chat (Ctrl+Shift+T)">
          ${icon('plus', 15)}
        </button>
      </div>
    </div>
    <label class="search">
      ${icon('search', 15)}
      <input id="cl-filter" placeholder="Filter chats" autocomplete="off" spellcheck="false" aria-label="Filter chats">
    </label>
    <div class="cmd-scroll" id="cl-scroll"></div>
    <p class="sql-driver">Claude Code keeps what was said in its own history. Here only the titles are kept.</p>
  `;

  const filter = section.querySelector('#cl-filter');
  const scroll = section.querySelector('#cl-scroll');
  let last = { enabled: false, chats: [], projects: [], activeId: null };
  /** The project being shown, or null for the home list. */
  let openProject = null;

  filter.addEventListener('input', () => render(last));
  filter.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && filter.value) {
      e.stopPropagation();
      filter.value = '';
      render(last);
    }
  });

  section.querySelector('#cl-new').onclick = () => onNew?.(openProject);
  section.querySelector('#cl-back').onclick = () => showHome();
  section.querySelector('#cl-edit-proj').onclick = () => { if (openProject) onEditProject?.(openProject); };

  section.addEventListener('click', (e) => {
    if (e.target.closest('.cl-new-proj')) {
      onEditProject?.(null);
      return;
    }
    const proj = e.target.closest('.cl-proj-row');
    if (proj) {
      if (e.target.closest('.cl-proj-edit')) onEditProject?.(proj.dataset.id);
      else if (e.target.closest('.cl-open')) showProject(proj.dataset.id);
      return;
    }
    const row = e.target.closest('.cl-row');
    if (!row) return;
    if (e.target.closest('.cl-x')) onForget?.(row.dataset.id);
    else if (e.target.closest('.cl-open')) onOpen?.(row.dataset.id);
  });

  /** Show one project's chats; `quiet` skips opening a new chat in it. */
  function showProject(id, quiet = false) {
    openProject = id;
    filter.value = '';
    render(last);
    scroll.scrollTop = 0;
    if (!quiet) onOpenProject?.(id);
  }

  function showHome() {
    openProject = null;
    filter.value = '';
    render(last);
    scroll.scrollTop = 0;
  }

  function smallButton(cls, label, title, iconName) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = `btn icon small ${cls}`;
    button.setAttribute('aria-label', label);
    button.title = title;
    button.innerHTML = icon(iconName, 14); // a fixed icon, never data
    return button;
  }

  function chatRow(chat, active, projectName) {
    const el = document.createElement('div');
    el.className = 'cmd-row cl-row';
    el.classList.toggle('on', chat.id === active);
    el.setAttribute('role', 'listitem');
    el.dataset.id = chat.id;

    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'sql-open cl-open';
    open.innerHTML = `<span class="ic">${icon('sparkle', 15)}</span><span class="txt"><span class="nm"></span><span class="sub"></span></span><span class="cl-dot"></span>`;
    // rule 12a: a title is what someone typed, so it is text, never HTML
    const title = chat.title || 'Chat';
    open.querySelector('.nm').textContent = title;
    const status = statusOf(chat);
    const label = STATUS[status];
    const time = status === 'working' ? label : [label, when(chat.updated)].filter(Boolean).join(' · ');
    open.querySelector('.sub').textContent = projectName ? `${projectName} · ${time}` : time;
    setStatusClass(open, status);
    open.title = label ? `${title} (${label.replace('…', '')})` : title;

    el.append(open, smallButton('cl-x', `Remove “${title}” from the list`, 'Remove from the list', 'x'));
    return el;
  }

  function projectRow(project, chats) {
    const el = document.createElement('div');
    el.className = 'cmd-row cl-row cl-proj-row';
    el.setAttribute('role', 'listitem');
    el.dataset.id = project.id;

    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'sql-open cl-open';
    open.innerHTML = `<span class="ic cl-proj-ic">${icon('folder', 15)}</span><span class="txt"><span class="nm"></span><span class="sub"></span></span><span class="cl-dot"></span>`;
    open.querySelector('.nm').textContent = project.name;
    const waiting = chats.filter(c => needsYou(statusOf(c))).length;
    const working = chats.filter(c => statusOf(c) === 'working').length;
    open.querySelector('.sub').textContent = [
      plural(project.chats || 0, 'chat'),
      waiting ? `${waiting} need${waiting === 1 ? 's' : ''} you` : '',
      working ? `${working} working` : ''
    ].filter(Boolean).join(' · ');
    setStatusClass(open, mostUrgent(chats));
    open.title = `Open “${project.name}”`;

    el.append(open, smallButton('cl-proj-edit', `Edit “${project.name}”`, 'Edit the name and instructions', 'edit'));
    return el;
  }

  function sectionEl(title, rows, action) {
    const el = document.createElement('div');
    el.className = 'cmd-sec';
    const head = document.createElement('div');
    head.className = 'cmd-sec-h';
    const label = document.createElement('span');
    label.textContent = title;
    head.appendChild(label);
    if (action) head.appendChild(action);
    const list = document.createElement('div');
    list.className = 'cmd-rows';
    list.setAttribute('role', 'list');
    list.setAttribute('aria-label', title);
    list.append(...rows);
    el.append(head, list);
    return el;
  }

  function empty(message) {
    const el = document.createElement('div');
    el.className = 'cmd-empty';
    el.textContent = message;
    return el;
  }

  function newProjectButton() {
    const button = smallButton('cl-new-proj', 'New project', 'New project', 'plus');
    button.disabled = !last.enabled;
    return button;
  }

  function render(state) {
    last = { chats: [], projects: [], activeId: null, ...state };
    const projects = last.projects || [];
    const byId = new Map(projects.map(p => [p.id, p]));
    if (openProject && !byId.has(openProject)) openProject = null; // it was deleted
    const q = filter.value.trim().toLowerCase();
    const matches = (c) => !q || (c.title || '').toLowerCase().includes(q);
    const project = openProject ? byId.get(openProject) : null;

    section.querySelector('#cl-back').hidden = !project;
    section.querySelector('#cl-edit-proj').hidden = !project;
    section.querySelector('#cl-head-title').textContent = project ? project.name : 'Chats';
    section.querySelector('#cl-new').title = project ? `New chat in “${project.name}” (Ctrl+Shift+T)` : 'New chat (Ctrl+Shift+T)';
    filter.placeholder = project ? 'Filter chats in this project' : 'Filter chats and projects';

    if (project) {
      const chats = last.chats.filter(c => c.project === project.id);
      const shown = chats.filter(matches);
      scroll.replaceChildren(
        ...(shown.length
          ? shown.map(c => chatRow(c, last.activeId))
          : [empty(q ? 'No chat matches.' : 'No chats in this project yet. Write a message to start one.')])
      );
      section.querySelector('#cl-count').textContent = plural(chats.length, 'chat');
    } else {
      const loose = last.chats.filter(c => !c.project || !byId.has(c.project));
      // A filter looks through every chat, and says which project each one is in.
      const chatsShown = q ? last.chats.filter(matches) : loose;
      const projShown = projects.filter(p => !q || p.name.toLowerCase().includes(q));
      const projRows = projShown.length
        ? projShown.map(p => projectRow(p, last.chats.filter(c => c.project === p.id)))
        : [empty(q ? 'No project matches.' : 'No projects yet. A project keeps instructions its chats start with.')];
      const chatRows = chatsShown.length
        ? chatsShown.map(c => chatRow(c, last.activeId, q ? byId.get(c.project)?.name : ''))
        : [empty(q ? 'No chat matches.' : 'No chats yet. Write a message to start one.')];
      scroll.replaceChildren(
        sectionEl('Projects', projRows, newProjectButton()),
        sectionEl('Chats', chatRows)
      );
      const waiting = last.chats.filter(c => needsYou(statusOf(c))).length;
      section.querySelector('#cl-count').textContent =
        `${plural(last.chats.length, 'chat')} · ${plural(projects.length, 'project')}` +
        (waiting ? ` · ${waiting} need${waiting === 1 ? 's' : ''} you` : '');
    }
    section.classList.toggle('is-off', !last.enabled);
    filter.disabled = !last.enabled;
    section.querySelector('#cl-new').disabled = !last.enabled;
    section.querySelector('#cl-edit-proj').disabled = !last.enabled;
  }

  return {
    element: section,
    render,
    /** The project being shown, or null. */
    project: () => openProject,
    showProject,
    showHome,
    focusFilter() {
      filter.focus();
      filter.select();
    }
  };
}
