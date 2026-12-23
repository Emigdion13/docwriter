/* =================================================================
   CLAUDE VIEW  (frontend/src/ui/claudeView.js)
   The Claude space: a chat with Claude Code instead of a terminal.  Python
   runs Claude Code and sends what it does as claude_event events (text,
   tool, tool_result, done); this file only draws them.  Each chat is a
   thread that keeps its own scroll position, so a reply keeps arriving
   while another chat is open.  The view follows the newest text only while
   it is already at the bottom, and a "Latest" button brings you back.
   ================================================================= */

import DOMPurify from 'dompurify';

import { bridge, events } from '../bridge.js';
import { icon } from '../icons.js';
import { projectDialog } from './claudeProjectDialog.js';
import { confirmAction } from './dialogs.js';
import { renderMermaidBlocks } from './mermaid.js';

// The same sanitizing as a note's preview.
const SANITIZE = {
  ADD_TAGS: [
    'div', 'span', 'code', 'pre', 'article', 'blockquote', 'table', 'thead',
    'tbody', 'tr', 'th', 'td', 'ul', 'ol', 'li', 'a', 'strong', 'em',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'hr'
  ],
  ADD_ATTR: ['class', 'href', 'title', 'data-file']
};

// Each reply text element's block (for redrawing diagrams on a theme change).
const blockOf = new WeakMap();
// How long text is gathered before the Markdown is drawn again.
const RENDER_MS = 90;
// Within this many pixels of the bottom still counts as "at the bottom".
const STICK_PX = 48;
// Python's message when Allow starts a retry; shown as a note, not a bubble.
const RETRY_PREFIX = 'I have now allowed this';
// Events that arrive before claude_send has told us the new chat's id.
const EARLY_LIMIT = 500;

const STARTERS = [
  { label: 'What is in my AI-Notes?', text: 'What is in my AI-Notes? List the notes with one line each.' },
  { label: 'Summarize my recent Plain notes', text: 'Summarize my five most recently changed Plain notes.' },
  { label: 'Write an AI-Notes note…', text: 'Write a note in AI-Notes about ' }
];

export function createClaudeView({ onStateChanged, notify, onOpenFile }) {
  const root = document.createElement('div');
  root.className = 'ws-claude';
  root.innerHTML = `
    <div class="term-head">
      <div class="crumb"><span class="crumb-dot"></span><span>Claude</span><span class="sep">/</span><button class="cl-crumb-proj" id="cl-proj" type="button" hidden title="Edit this project"></button><span class="sep" id="cl-proj-sep" hidden>/</span><span id="cl-where">New chat</span></div>
      <div class="term-actions">
        <div class="cl-pick" id="cl-pick" hidden>
          <select id="cl-model" aria-label="Model" title="Model for the next message"></select>
          <select id="cl-effort" aria-label="Effort" title="Effort for the next message"></select>
        </div>
        <span class="cl-vertex" id="cl-vertex" hidden></span>
        <span class="meta" id="cl-status"></span>
        <button class="btn icon cl-missed-btn" id="cl-missed" type="button" aria-label="Missed questions" title="Questions that timed out while you were away: allow them now">
          ${icon('clock', 16)}<span class="cl-missed-count" hidden></span>
        </button>
        <button class="btn icon" id="cl-rules" type="button" aria-label="Always-allowed rules" title="What Claude may always do without asking">
          ${icon('shield', 16)}
        </button>
        <button class="btn icon" id="cl-new-chat" type="button" aria-label="New chat" title="New chat (Ctrl+Shift+T)">
          ${icon('plus', 16)}
        </button>
      </div>
    </div>
    <div class="cl-stage" id="cl-stage">
      <div class="cl-start" id="cl-start">
        <div class="term-off-ic" id="cl-start-ic">${icon('sparkle', 40)}</div>
        <h2 id="cl-start-h">Ask Claude about your vault</h2>
        <p id="cl-start-p">Claude reads your notes and writes to AI-Notes. It asks before it changes anything else.</p>
        <div class="cl-proj-card" id="cl-proj-card" hidden>
          <div class="cl-proj-card-h"><span>Instructions</span>
            <button class="btn small" id="cl-proj-edit" type="button">${icon('edit', 13)}<span>Edit</span></button></div>
          <p class="cl-proj-ins" id="cl-proj-ins"></p>
        </div>
        <div class="cl-starters" id="cl-starters"></div>
      </div>
      <button class="btn cl-jump" id="cl-jump" type="button" hidden>${icon('down', 14)}<span>Latest</span></button>
    </div>
    <section class="cl-agents" id="cl-agents" aria-label="Agents" hidden>
      <button class="cl-agents-h" id="cl-agents-h" type="button" aria-expanded="true" aria-controls="cl-agents-list">
        <span class="cl-agents-dot"></span><span class="cl-agents-title" id="cl-agents-title"></span>
        <span class="cl-agents-chev">${icon('down', 12)}</span>
      </button>
      <ul class="cl-agents-list" id="cl-agents-list" aria-live="polite"></ul>
    </section>
    <form class="cl-composer" id="cl-composer" autocomplete="off">
      <textarea id="cl-input" rows="1" maxlength="100000" spellcheck="true"
        placeholder="Message Claude…  (Enter sends, Shift+Enter adds a line)" aria-label="Message Claude"></textarea>
      <button class="btn primary cl-send" id="cl-send" type="submit" aria-label="Send" title="Send (Enter)">${icon('right', 16)}</button>
      <button class="btn cl-stop" id="cl-stop" type="button" aria-label="Stop" title="Stop (Esc)" hidden>${icon('stop', 16)}</button>
    </form>
    <p class="cl-foot" id="cl-foot"></p>
    <div class="term-off cl-off">
      <div class="term-off-ic">${icon('sparkle', 40)}</div>
      <span class="hud-tag">Claude</span>
      <h2>Claude, in a tab of its own</h2>
      <p>
        Chat with Claude Code about your vault without a terminal: replies are drawn as
        text you can scroll, with what it does folded into one line each.
      </p>
      <p class="term-warn">
        ${icon('shield', 15)}
        <span>It runs Claude Code from your notes folder and can send the notes it reads
        to Anthropic. It asks before it writes or runs anything, and the Encrypted vault is
        always kept out. Windows will ask you to confirm.</span>
      </p>
      <p class="term-warn cl-missing" id="cl-missing" hidden>
        ${icon('alert', 15)}
        <span>Claude Code was not found on this PC. Install it, then reopen this tab.</span>
      </p>
      <button class="btn primary" id="cl-enable" type="button">${icon('sparkle', 16)}Turn on the Claude space…</button>
    </div>
  `;

  const stage = root.querySelector('#cl-stage');
  const startEl = root.querySelector('#cl-start');
  const jump = root.querySelector('#cl-jump');
  const form = root.querySelector('#cl-composer');
  const input = root.querySelector('#cl-input');
  const sendBtn = root.querySelector('#cl-send');
  const stopBtn = root.querySelector('#cl-stop');
  const whereEl = root.querySelector('#cl-where');
  const statusEl = root.querySelector('#cl-status');
  const footEl = root.querySelector('#cl-foot');
  const vertexEl = root.querySelector('#cl-vertex');
  const pickEl = root.querySelector('#cl-pick');
  const modelSel = root.querySelector('#cl-model');
  const effortSel = root.querySelector('#cl-effort');
  const agentsEl = root.querySelector('#cl-agents');
  const agentsHead = root.querySelector('#cl-agents-h');
  const agentsTitle = root.querySelector('#cl-agents-title');
  const agentsList = root.querySelector('#cl-agents-list');

  const projEl = root.querySelector('#cl-proj');
  const projSep = root.querySelector('#cl-proj-sep');
  const projCard = root.querySelector('#cl-proj-card');

  let info = { enabled: false, available: true, folder: '', chats: [], projects: [], vertex: null, choice: null };
  let visible = false;

  /* A thread is one chat: { key, id, title, project, el, inner, running, loaded, stick, scrollTop,
     draft, assistant, tools, cards, status, agents }.  `id` is null until the first message is sent;
     `project` is the project a new chat goes in (Python keeps it once the chat exists). */
  const threads = [];
  let active = null;
  let threadSeq = 0;
  const early = new Map();
  let replaying = false; // history is being drawn: repaint once at the end
  const seenSending = new Set(); // chat ids whose claude_seen call is on its way

  const byChat = (id) => (id ? threads.find(t => t.id === id) : undefined);
  const projectOf = (id) => (id ? info.projects.find(p => p.id === id) : undefined);

  // ---------------------------------------------------------------- state
  function publicState() {
    return {
      enabled: info.enabled,
      available: info.available,
      chats: info.chats,
      projects: info.projects || [],
      running: info.chats.filter(c => c.running).length,
      activeId: active?.id || null,
      activeProject: (active && projectOf(active.project)?.id) || null
    };
  }

  /* The project of the open chat: in the header, and on a new chat's start screen. */
  function paintProject(empty) {
    const project = info.enabled ? projectOf(active?.project) : undefined;
    projEl.hidden = projSep.hidden = !project;
    projEl.textContent = project?.name || '';
    projCard.hidden = !project || !empty;
    root.querySelector('#cl-start-h').textContent = project ? project.name : 'Ask Claude about your vault';
    root.querySelector('#cl-start-p').textContent = project
      ? 'A new chat in this project. Claude starts it with the instructions below.'
      : 'Claude reads your notes and writes to AI-Notes. It asks before it changes anything else.';
    root.querySelector('#cl-start-ic').innerHTML = icon(project ? 'folder' : 'sparkle', 40);
    const ins = root.querySelector('#cl-proj-ins');
    ins.textContent = project?.instructions || 'No instructions yet. Add some to tell Claude how to work here.';
    ins.classList.toggle('is-empty', !project?.instructions);
    root.querySelector('#cl-starters').hidden = !!project;
  }

  function paint() {
    root.classList.toggle('is-off', !info.enabled);
    root.querySelector('#cl-missing').hidden = info.available !== false;
    root.querySelector('#cl-enable').disabled = info.available === false;
    whereEl.textContent = !info.enabled ? 'Off' : (active?.title || 'New chat');
    paintMissed();
    const t = active;
    const empty = !!t && !t.inner.childElementCount;
    startEl.hidden = !(info.enabled && empty);
    paintProject(empty);
    statusEl.textContent = t?.status || '';
    // While Claude replies, Send queues the message for its next step.
    sendBtn.title = t?.running ? 'Queue for Claude\'s next step (Enter)' : 'Send (Enter)';
    stopBtn.hidden = !t?.running;
    input.placeholder = t?.running
      ? 'Queue a message…  Claude gets it at its next step'
      : 'Message Claude…  (Enter sends, Shift+Enter adds a line)';
    input.disabled = !info.enabled;
    footEl.textContent = info.enabled && info.folder ? `Runs in ${info.folder} · the Encrypted vault is kept out` : '';
    paintVertex();
    paintChoice();
    paintAgents();
    updateJump();
    onStateChanged?.(publicState());
    markSeen();
  }

  /* Whether PHI may go in AI-Notes: Python checks Vertex and AI-Notes
     encryption; this only shows the answer.  Anything unknown counts as no. */
  function paintVertex() {
    const v = info.vertex;
    const ready = v?.ready === true;
    vertexEl.hidden = !info.enabled;
    vertexEl.classList.toggle('on', ready);
    vertexEl.innerHTML = `${icon(ready ? 'shield' : 'alert', 12)}<span>${ready ? 'Vertex ready' : 'No PHI'}</span>`;
    vertexEl.title = typeof v?.reason === 'string' ? v.reason : 'Vertex status unknown: no PHI';
    vertexEl.setAttribute('aria-label', vertexEl.title);
  }

  /* The model and effort dropdowns.  Python sends the options and checks
     what comes back; the options are rebuilt only when the list changes. */
  function fillSelect(select, options, value) {
    const key = JSON.stringify(options);
    if (select.dataset.key !== key) {
      select.replaceChildren(...options.map(o => {
        const opt = document.createElement('option');
        opt.value = o.id;
        opt.textContent = o.label;
        return opt;
      }));
      select.dataset.key = key;
    }
    if (document.activeElement !== select) select.value = value;
  }

  function paintChoice() {
    const c = info.choice;
    pickEl.hidden = !info.enabled || !c;
    if (pickEl.hidden) return;
    fillSelect(modelSel, c.models, c.model);
    fillSelect(effortSel, c.efforts.map(e => ({ id: e, label: `${e} effort` })), c.effort);
    const model = c.models.find(m => m.id === c.model)?.label || c.model;
    pickEl.title = `Using ${model} at ${c.effort} effort. Changes apply from the next message.`;
  }

  async function changeChoice() {
    const res = await bridge.claude_set_choice(modelSel.value, effortSel.value);
    if (res?.error) notify?.(res.message || 'That model or effort could not be picked.');
    else info.choice = res.choice; // on an error the old pick is painted back
    modelSel.blur();
    effortSel.blur();
    paintChoice();
  }

  modelSel.addEventListener('change', changeChoice);
  effortSel.addEventListener('change', changeChoice);

  function setStatus(thread, text) {
    thread.status = text;
    if (thread === active) statusEl.textContent = text;
  }

  // --------------------------------------------------------------- agents
  /* What each agent Claude started is doing.  Python sends `agent` events
     (state, title, now, tools, ms); each chat keeps the latest per agent, and
     the open chat's are drawn in a small panel above the message box.  The
     panel stays until the next message, so a finished agent can still be read. */
  const AGENT_ROWS = 6;
  const AGENT_ICONS = { running: 'bot', done: 'check', failed: 'alert', stopped: 'stop' };
  const AGENT_WORDS = { running: 'Working', done: 'Done', failed: 'Failed', stopped: 'Stopped' };
  const AGENTS_KEY = 'vaultnotes.claude.agentsCollapsed';
  let agentsCollapsed = false;
  try { agentsCollapsed = localStorage.getItem(AGENTS_KEY) === '1'; } catch { /* private mode: fine */ }
  let agentTimer = null;

  const busyAgents = (thread) => [...thread.agents.values()].filter(a => a.state === 'running').length;

  function updateAgent(thread, ev) {
    if (typeof ev.id !== 'string' || !ev.id) return;
    const now = Date.now();
    let a = thread.agents.get(ev.id);
    if (!a) {
      a = { id: ev.id, title: 'Agent', type: '', background: false, now: '', tools: 0, state: 'running',
        start: now, end: null, seq: thread.agents.size };
      thread.agents.set(ev.id, a);
    }
    if (typeof ev.title === 'string' && ev.title) a.title = ev.title;
    if (typeof ev.type === 'string') a.type = ev.type;
    if (typeof ev.background === 'boolean') a.background = ev.background;
    if (typeof ev.now === 'string' && ev.now) a.now = ev.now;
    if (Number.isInteger(ev.tools)) a.tools = ev.tools;
    if (Number.isInteger(ev.ms)) a.start = now - ev.ms; // Claude Code's own clock for this agent
    if (ev.state in AGENT_WORDS) a.state = ev.state;
    a.end = a.state === 'running' ? null : (a.end ?? now);
    const busy = busyAgents(thread);
    if (thread.running && busy) setStatus(thread, busy === 1 ? '1 agent working…' : `${busy} agents working…`);
  }

  /* Claude Code's process for this chat is gone (Stop ends it, or Python says
     `agents_gone`), so an agent still marked running went with it.  A reply
     that simply ends does not count: agents may keep working after it.  Any
     later event for an agent puts it back to running. */
  function endAgents(thread, why) {
    for (const a of thread.agents.values()) {
      if (a.state !== 'running') continue;
      a.state = 'stopped';
      a.end = Date.now();
      a.now = why;
    }
  }

  /* A new message: finished agents leave the panel, running ones stay. */
  function clearFinishedAgents(thread) {
    for (const [id, a] of thread.agents) if (a.state !== 'running') thread.agents.delete(id);
  }

  function elapsed(a) {
    const s = Math.max(0, Math.floor(((a.end ?? Date.now()) - a.start) / 1000));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const ss = String(s % 60).padStart(2, '0');
    return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
  }

  function agentRow(a) {
    const li = document.createElement('li');
    li.className = `cl-agent ${a.state}`;
    li.dataset.id = a.id;
    li.innerHTML = `
      <span class="cl-agent-ic">${icon(AGENT_ICONS[a.state] || 'bot', 13)}</span>
      <div class="cl-agent-main">
        <div class="cl-agent-top"><span class="cl-agent-name"></span><span class="cl-agent-time"></span></div>
        <div class="cl-agent-now"></div>
        <div class="cl-agent-meta"></div>
      </div>
    `;
    li.querySelector('.cl-agent-name').textContent = a.title;
    li.querySelector('.cl-agent-time').textContent = elapsed(a);
    li.querySelector('.cl-agent-now').textContent = a.now || (a.state === 'running' ? 'Starting…' : AGENT_WORDS[a.state]);
    li.querySelector('.cl-agent-meta').textContent = [
      a.type,
      a.background ? 'background' : '',
      a.tools ? `${a.tools} ${a.tools === 1 ? 'tool' : 'tools'}` : '',
      a.state === 'running' ? '' : AGENT_WORDS[a.state]
    ].filter(Boolean).join(' · ');
    li.title = [a.title, a.now].filter(Boolean).join('\n');
    return li;
  }

  function paintAgents() {
    const list = active ? [...active.agents.values()] : [];
    agentsEl.hidden = !info.enabled || !list.length;
    if (agentsEl.hidden) {
      stopAgentTimer();
      return;
    }
    const busy = list.filter(a => a.state === 'running').length;
    const failed = list.filter(a => a.state === 'failed').length;
    const noun = (n) => (n === 1 ? 'agent' : 'agents');
    agentsTitle.textContent = busy
      ? `${busy} ${noun(busy)} working`
      : `${list.length} ${noun(list.length)} finished${failed ? ` · ${failed} failed` : ''}`;
    agentsEl.classList.toggle('busy', busy > 0);
    agentsEl.classList.toggle('collapsed', agentsCollapsed);
    agentsHead.setAttribute('aria-expanded', String(!agentsCollapsed));
    // Working ones first, in the order they started; then the finished ones, newest first.
    list.sort((x, y) => (x.state === 'running') !== (y.state === 'running')
      ? (x.state === 'running' ? -1 : 1)
      : (x.state === 'running' ? x.seq - y.seq : y.seq - x.seq));
    const rows = list.slice(0, AGENT_ROWS).map(agentRow);
    if (list.length > AGENT_ROWS) {
      const more = document.createElement('li');
      more.className = 'cl-agent-more';
      more.textContent = `+${list.length - AGENT_ROWS} more`;
      rows.push(more);
    }
    agentsList.replaceChildren(...rows);
    if (busy && visible) startAgentTimer();
    else stopAgentTimer();
  }

  /* Once a second, only the clocks of the working agents move. */
  function startAgentTimer() {
    if (agentTimer) return;
    agentTimer = setInterval(() => {
      if (!active || !visible) {
        stopAgentTimer();
        return;
      }
      for (const el of agentsList.querySelectorAll('.cl-agent.running')) {
        const a = active.agents.get(el.dataset.id);
        if (a) el.querySelector('.cl-agent-time').textContent = elapsed(a);
      }
    }, 1000);
  }

  function stopAgentTimer() {
    clearInterval(agentTimer);
    agentTimer = null;
  }

  agentsHead.addEventListener('click', () => {
    agentsCollapsed = !agentsCollapsed;
    try { localStorage.setItem(AGENTS_KEY, agentsCollapsed ? '1' : '0'); } catch { /* private mode: fine */ }
    paintAgents();
  });

  // ------------------------------------------------------------ scrolling
  function atBottom(thread) {
    return thread.el.scrollHeight - thread.el.scrollTop - thread.el.clientHeight < STICK_PX;
  }

  function follow(thread) {
    if (thread.stick && thread === active && visible) thread.el.scrollTop = thread.el.scrollHeight;
  }

  function updateJump() {
    jump.hidden = !active || active.stick || !active.inner.childElementCount;
  }

  jump.onclick = () => {
    if (!active) return;
    active.stick = true;
    active.el.scrollTo({ top: active.el.scrollHeight, behavior: 'smooth' });
    updateJump();
  };

  // -------------------------------------------------------------- markdown
  async function renderBlock(block) {
    block.timer = null;
    if (block.rendering) {
      block.dirty = true;
      return;
    }
    block.rendering = true;
    const raw = block.raw;
    const seq = block.seq = (block.seq || 0) + 1;
    let html = null;
    try {
      html = await bridge.render_chat(raw);
    } catch {
      html = null;
    }
    block.rendering = false;
    if (!block.el.isConnected) return;
    if (typeof html === 'string') {
      block.el.innerHTML = DOMPurify.sanitize(html, SANITIZE);
      decorate(block.el);
      // ```mermaid blocks become diagrams once the text is complete: a block
      // still being written would not parse and would flicker.
      if (block.final) {
        renderMermaidBlocks(block.el, () => block.seq === seq && block.el.isConnected, addDiagramButtons);
      }
    } else {
      block.el.textContent = raw;
    }
    if (block.dirty || block.raw !== raw) {
      block.dirty = false;
      scheduleRender(block);
    }
    follow(block.thread);
  }

  function scheduleRender(block, now = false) {
    if (block.timer) {
      if (!now) return;
      clearTimeout(block.timer);
    }
    block.timer = setTimeout(() => renderBlock(block), now ? 0 : RENDER_MS);
  }

  /* A Copy button on every code block. */
  function decorate(el) {
    for (const pre of el.querySelectorAll('pre')) {
      if (pre.querySelector('.cl-copy')) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'cl-copy';
      button.textContent = 'Copy';
      button.setAttribute('aria-label', 'Copy this code');
      pre.appendChild(button);
    }
  }

  /* Copy (the mermaid source, ready to paste into a note) and Expand. */
  function addDiagramButtons(figure, source) {
    figure.dataset.source = source;
    const bar = document.createElement('div');
    bar.className = 'cl-diagram-bar';
    bar.innerHTML = '<button class="cl-diagram-expand" type="button">Expand</button>' +
      '<button class="cl-diagram-copy" type="button" title="Copy the diagram\'s Mermaid text">Copy</button>';
    figure.appendChild(bar);
  }

  function showDiagram(figure) {
    const svg = figure.querySelector('svg');
    if (!svg) return;
    const overlay = document.createElement('div');
    overlay.className = 'overlay cl-diagram-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-label', 'Diagram');
    const panel = document.createElement('div');
    panel.className = 'cl-diagram-panel';
    const big = svg.cloneNode(true);
    big.removeAttribute('style'); // Mermaid caps the width inline; let it fill the panel.
    panel.appendChild(big);
    overlay.appendChild(panel);
    const close = () => {
      document.removeEventListener('keydown', onKey, true);
      overlay.remove();
    };
    const onKey = (e) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        close();
      }
    };
    overlay.addEventListener('click', close);
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('open'));
  }

  // Diagrams are drawn in the theme's colours: draw them again when it changes.
  new MutationObserver(() => {
    for (const el of root.querySelectorAll('.cl-md')) {
      const block = blockOf.get(el);
      if (block?.final && el.querySelector('.vn-mermaid')) scheduleRender(block, true);
    }
  }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  async function copyText(text, button) {
    try {
      await navigator.clipboard.writeText(text);
      if (button) {
        const was = button.dataset.label || button.textContent;
        button.dataset.label = was;
        button.textContent = 'Copied';
        setTimeout(() => { button.textContent = was; }, 1200);
      }
    } catch {
      notify?.('Copying was blocked. Select the text and press Ctrl+C.');
    }
  }

  root.addEventListener('click', (e) => {
    const copyCode = e.target.closest('.cl-copy');
    if (copyCode) {
      const pre = copyCode.closest('pre');
      copyText((pre.querySelector('code') || pre).textContent, copyCode);
      return;
    }
    const copyDiagram = e.target.closest('.cl-diagram-copy');
    if (copyDiagram) {
      copyText(copyDiagram.closest('.vn-mermaid').dataset.source || '', copyDiagram);
      return;
    }
    const expand = e.target.closest('.cl-diagram-expand');
    if (expand) {
      showDiagram(expand.closest('.vn-mermaid'));
      return;
    }
    const copyMsg = e.target.closest('.cl-msg-copy');
    if (copyMsg) {
      const msg = copyMsg.closest('.cl-msg');
      copyText([...msg.querySelectorAll('.cl-md')].map(b => b.dataset.raw || b.textContent).join('\n\n'), copyMsg);
      return;
    }
    const link = e.target.closest('.cl-md a[href]');
    if (link) {
      e.preventDefault();
      const file = link.dataset.file;
      if (file) {
        onOpenFile?.(file);
        return;
      }
      const href = link.getAttribute('href') || '';
      if (/^(https?:|mailto:)/i.test(href)) bridge.open_external(href);
    }
  });

  // -------------------------------------------------------------- messages
  function buildThread(id, title, project = null) {
    const thread = {
      key: ++threadSeq, id, title: title || 'New chat', project, running: false, loaded: !id, stick: true, scrollTop: 0,
      draft: '', assistant: null, tools: new Map(), cards: [], status: '', queue: [], settled: new Map(),
      agents: new Map()
    };
    thread.el = document.createElement('div');
    thread.el.className = 'cl-thread';
    thread.inner = document.createElement('div');
    thread.inner.className = 'cl-inner';
    thread.el.appendChild(thread.inner);
    stage.insertBefore(thread.el, startEl);
    thread.el.addEventListener('scroll', () => {
      thread.stick = atBottom(thread);
      if (thread === active) updateJump();
    }, { passive: true });
    new ResizeObserver(() => {
      follow(thread);
      if (thread === active) updateJump();
    }).observe(thread.inner);
    threads.push(thread);
    return thread;
  }

  /* The assistant message is complete: draw its last text, and add its Copy bar. */
  function closeAssistant(thread) {
    const a = thread.assistant;
    if (!a) return;
    finishBlock(a);
    if (a.el.querySelector('.cl-md') && !a.el.querySelector('.cl-actions')) {
      const bar = document.createElement('div');
      bar.className = 'cl-actions';
      bar.innerHTML = `<button class="cl-msg-copy" type="button">${icon('copy', 13)}<span>Copy</span></button>`;
      a.body.appendChild(bar);
    }
    thread.assistant = null;
  }

  function addUser(thread, text) {
    closeAssistant(thread);
    const el = document.createElement('div');
    el.className = 'cl-msg user';
    const bubble = document.createElement('div');
    bubble.className = 'cl-bubble';
    bubble.textContent = text; // what someone typed is text, never HTML
    el.appendChild(bubble);
    thread.inner.appendChild(el);
  }

  /* A message queued while Claude replies.  Shown faded with a remove button
     until Claude takes it (queue_delivered) or it goes out as the next message. */
  function addQueued(thread, text) {
    const el = document.createElement('div');
    el.className = 'cl-msg user queued';
    const bubble = document.createElement('div');
    bubble.className = 'cl-bubble';
    bubble.textContent = text; // what someone typed is text, never HTML
    const tag = document.createElement('div');
    tag.className = 'cl-queued-tag';
    tag.innerHTML = '<span>Queued: Claude gets it at its next step</span>' +
      '<button class="cl-unqueue" type="button" aria-label="Remove from queue" title="Remove from queue">✕</button>';
    bubble.appendChild(tag);
    el.appendChild(bubble);
    thread.inner.appendChild(el);
    const item = { id: null, text, el, removing: false };
    thread.queue.push(item);
    return item;
  }

  function dropQueued(thread, item) {
    thread.queue = thread.queue.filter(q => q !== item);
  }

  /* Claude has it now: an ordinary bubble, where it was typed. */
  function markDelivered(thread, item) {
    dropQueued(thread, item);
    item.el.classList.remove('queued');
    item.el.querySelector('.cl-queued-tag')?.remove();
  }

  function queuedByIds(thread, ids) {
    const want = new Set(Array.isArray(ids) ? ids : []);
    return thread.queue.filter(q => q.id && want.has(q.id));
  }

  async function pushQueued(thread, item) {
    const res = await bridge.claude_queue(thread.id, item.text);
    if (res?.error) {
      item.el.remove();
      dropQueued(thread, item);
      returnToComposer(thread, item.text);
      notify?.(res.message || 'That message could not be queued.');
      paint();
      return;
    }
    item.id = res.id;
    // The reply may have ended (or the hook taken it) while this call was on its way.
    const settled = thread.settled.get(res.id);
    if (settled === 'delivered') markDelivered(thread, item);
    else if (settled) {
      item.el.remove();
      dropQueued(thread, item);
    }
  }

  /* What became of queued messages, by id, for ones whose id arrives late. */
  function settle(thread, ids, kind) {
    for (const id of Array.isArray(ids) ? ids : []) thread.settled.set(id, kind);
    while (thread.settled.size > 200) thread.settled.delete(thread.settled.keys().next().value);
  }

  /* Text that did not reach Claude goes back into the composer, ahead of any draft. */
  function returnToComposer(thread, text) {
    if (!text) return;
    const draft = (thread === active ? input.value : thread.draft) || '';
    const merged = draft.trim() ? `${text}\n\n${draft}` : text;
    if (thread === active) {
      input.value = merged;
      autosize();
    }
    thread.draft = merged;
  }

  function queueMessage(thread, text) {
    input.value = '';
    thread.draft = '';
    autosize();
    thread.stick = true;
    const item = addQueued(thread, text);
    // A brand-new chat has no id until claude_send answers; send() pushes it then.
    if (thread.id) pushQueued(thread, item);
    follow(thread);
    paint();
  }

  stage.addEventListener('click', async (e) => {
    const button = e.target.closest('.cl-unqueue');
    if (!button) return;
    const thread = threads.find(t => t.queue.some(q => q.el.contains(button)));
    const item = thread?.queue.find(q => q.el.contains(button));
    if (!item || item.removing) return;
    item.removing = true;
    if (item.id) {
      const res = await bridge.claude_unqueue(thread.id, item.id);
      if (res?.error) {
        item.removing = false;
        if (res.error === 'delivered') markDelivered(thread, item);
        else notify?.(res.message || 'That message could not be removed.');
        return;
      }
    }
    // No id: Python never had it (a new chat still starting), so just drop it.
    item.el.remove();
    dropQueued(thread, item);
    returnToComposer(thread, item.text);
    paint();
  });

  function addNote(thread, text, kind = '') {
    closeAssistant(thread);
    const el = document.createElement('div');
    el.className = `cl-note ${kind}`.trim();
    el.textContent = text;
    thread.inner.appendChild(el);
    return el;
  }

  function ensureAssistant(thread) {
    if (thread.assistant) return thread.assistant;
    const el = document.createElement('div');
    el.className = 'cl-msg assistant';
    el.innerHTML = `<div class="cl-avatar">${icon('sparkle', 14)}</div><div class="cl-body"></div>`;
    thread.inner.appendChild(el);
    thread.assistant = { el, body: el.querySelector('.cl-body'), block: null };
    return thread.assistant;
  }

  /* A text block gets no more text (a tool call or the end of the reply
     follows): draw it once more, now with its diagrams. */
  function finishBlock(a) {
    if (!a.block || a.block.final) return;
    a.block.final = true;
    scheduleRender(a.block, true);
  }

  function appendText(thread, text) {
    const a = ensureAssistant(thread);
    if (!a.block) {
      const el = document.createElement('div');
      el.className = 'cl-md preview';
      a.body.appendChild(el);
      a.block = { el, raw: '', timer: null, rendering: false, dirty: false, final: false, thread };
      blockOf.set(el, a.block);
    }
    a.block.raw += text;
    a.block.el.dataset.raw = a.block.raw;
    scheduleRender(a.block);
    setStatus(thread, 'Writing…');
  }

  function addTool(thread, ev) {
    const a = ensureAssistant(thread);
    finishBlock(a);
    a.block = null; // the next text is a new paragraph block
    const row = document.createElement('details');
    row.className = 'cl-tool running';
    row.innerHTML = `
      <summary><span class="cl-tool-ic">${icon('terminal', 13)}</span><span class="cl-tool-name"></span><span class="cl-tool-sum"></span><span class="cl-tool-state"></span></summary>
      <pre class="cl-tool-out"></pre>
    `;
    row.querySelector('.cl-tool-name').textContent = ev.name || 'Tool';
    row.querySelector('.cl-tool-sum').textContent = ev.summary || '';
    row.querySelector('.cl-tool-out').textContent = '';
    row.querySelector('summary').title = ev.summary || '';
    a.body.appendChild(row);
    if (ev.id) thread.tools.set(ev.id, row);
    setStatus(thread, `Using ${ev.name || 'a tool'}…`);
  }

  function toolResult(thread, ev) {
    const row = thread.tools.get(ev.id);
    if (!row) return;
    row.classList.remove('running');
    row.classList.add(ev.ok ? 'ok' : 'bad');
    row.querySelector('.cl-tool-state').textContent = ev.ok ? '' : 'refused or failed';
    const out = row.querySelector('.cl-tool-out');
    out.textContent = ev.preview || '';
    out.hidden = !ev.preview;
    setStatus(thread, 'Thinking…');
  }

  function addCard(thread, denials) {
    closeAssistant(thread);
    const card = document.createElement('div');
    card.className = 'cl-deny';
    card.innerHTML = `
      <div class="cl-deny-h">${icon('shield', 15)}<span>Claude needs your OK</span></div>
      <ul class="cl-deny-list"></ul>
      <div class="cl-deny-actions">
        <button class="btn primary" type="button" data-act="exact">Allow and continue</button>
        <button class="btn" type="button" data-act="tool"></button>
        <button class="btn" type="button" data-act="dismiss">Not now</button>
      </div>
    `;
    const list = card.querySelector('.cl-deny-list');
    for (const d of denials) {
      const li = document.createElement('li');
      const tool = document.createElement('b');
      tool.textContent = d.tool;
      const what = document.createElement('code');
      what.textContent = d.summary;
      li.append(tool, ' ', what);
      list.appendChild(li);
    }
    const tools = [...new Set(denials.map(d => d.tool))];
    card.querySelector('[data-act="tool"]').textContent = `Allow every ${tools.join(' and ')} in this chat`;
    const exact = card.querySelector('[data-act="exact"]');
    exact.disabled = !denials.every(d => d.exact);
    if (exact.disabled) exact.title = 'This can only be allowed for the whole tool.';
    card.dataset.ids = JSON.stringify(denials.map(d => d.id));
    card.dataset.exact = String(!exact.disabled);
    thread.inner.appendChild(card);
    thread.cards.push(card);
  }

  /* A card whose chance has passed: Python forgets a refusal when the next message goes out. */
  function expireCards(thread) {
    for (const card of thread.cards.splice(0)) card.remove();
  }

  stage.addEventListener('click', async (e) => {
    const button = e.target.closest('.cl-deny [data-act]');
    if (!button) return;
    const card = button.closest('.cl-deny');
    const thread = threads.find(t => t.cards.includes(card));
    if (!thread) return;
    const act = button.dataset.act;
    if (act === 'dismiss') {
      card.remove();
      thread.cards = thread.cards.filter(c => c !== card);
      return;
    }
    const buttons = [...card.querySelectorAll('button')];
    buttons.forEach(b => { b.disabled = true; });
    thread.running = true;
    thread.stick = true;
    setStatus(thread, 'Allowed. Claude is retrying…');
    paint();
    const res = await bridge.claude_allow(thread.id, JSON.parse(card.dataset.ids), act);
    if (res?.error) {
      thread.running = false;
      setStatus(thread, '');
      buttons.forEach(b => { b.disabled = false; });
      card.querySelector('[data-act="exact"]').disabled = card.dataset.exact !== 'true';
      notify?.(res.message || 'That could not be allowed.');
      paint();
      return;
    }
    card.classList.add('done');
    card.querySelector('.cl-deny-h span').textContent = 'Allowed';
    card.querySelector('.cl-deny-actions').remove();
    thread.cards = thread.cards.filter(c => c !== card);
    refreshChats();
  });

  function finish(thread, ev) {
    thread.running = false;
    setStatus(thread, '');
    if (ev.stopped) endAgents(thread, 'Stopped');
    closeAssistant(thread);
    // interrupted: Stop ended the reply; agents running in the background go on.
    if (ev.stopped || ev.interrupted) addNote(thread, 'Stopped.');
    else if (ev.error) addNote(thread, ev.error, 'error');
    if (Array.isArray(ev.denials) && ev.denials.length) addCard(thread, ev.denials);
    if (Array.isArray(ev.hook_blocked) && ev.hook_blocked.length) {
      // A hook refused these: an "Allow" button could not change its answer, so none is shown.
      addNote(thread, `Blocked by a hook, not by a permission: ${ev.hook_blocked.join(', ')}. Allowing it would not help.`);
    }
    if (ev.gone) thread.id = null; // it never got going: the next message starts the chat fresh
  }

  /* Claude Code compacted the conversation: older messages now live on as a summary. */
  function compactedNote(ev) {
    const how = ev.trigger === 'auto' ? 'Conversation compacted automatically' : 'Conversation compacted';
    const sizes = Number.isInteger(ev.before) && Number.isInteger(ev.after)
      ? ` (${Math.round(ev.before / 1000)}k → ${Math.round(ev.after / 1000)}k tokens)` : '';
    return `${how}${sizes}. Claude now works from a summary of the earlier messages.`;
  }

  /* One event from Python, or one replayed from history (replay: true). */
  function handle(thread, ev) {
    switch (ev.kind) {
      case 'user':
        if (String(ev.text).startsWith(RETRY_PREFIX)) addNote(thread, 'Allowed. Claude retried.');
        else addUser(thread, ev.text);
        break;
      case 'text': appendText(thread, ev.text); break;
      case 'tool': addTool(thread, ev); break;
      case 'tool_result': toolResult(thread, ev); break;
      case 'agent': if (!replaying) updateAgent(thread, ev); break;
      case 'agents_gone': endAgents(thread, 'Ended when Claude Code closed'); break;
      case 'permission_auto':
        addNote(thread, `Refused without asking: ${ev.tool} ${ev.summary || ''}. ${ev.message || ''}`.trim(), 'error');
        break;
      case 'done': finish(thread, ev); refreshChats(); break;
      case 'status':
        // Compaction can run a minute with nothing else printed: show it instead of looking frozen.
        if (ev.status === 'compacting') setStatus(thread, 'Compacting the conversation… this can take a minute.');
        else if (String(thread.status).startsWith('Compacting')) setStatus(thread, thread.running ? 'Thinking…' : '');
        break;
      case 'compacted': addNote(thread, compactedNote(ev), 'divider'); break;
      case 'turn_start':
        // Claude started a reply by itself: an agent it left working in the background finished.
        thread.running = true;
        thread.stick = true;
        setStatus(thread, 'An agent finished. Claude is reading what it found…');
        refreshChats();
        break;
      case 'queue_delivered':
        settle(thread, ev.ids, 'delivered');
        for (const item of queuedByIds(thread, ev.ids)) markDelivered(thread, item);
        break;
      case 'queue_sent':
        settle(thread, ev.ids, 'sent');
        // Left over when the reply ended: it goes out now as the next message.
        for (const item of queuedByIds(thread, ev.ids)) {
          item.el.remove();
          dropQueued(thread, item);
        }
        expireCards(thread);
        clearFinishedAgents(thread);
        addUser(thread, String(ev.text || ''));
        thread.running = true;
        thread.stick = true;
        setStatus(thread, 'Thinking…');
        break;
      case 'queue_returned':
        // Stopped, failed or waiting for an Allow: back in the composer, unsent.
        settle(thread, ev.ids, 'returned');
        for (const item of queuedByIds(thread, ev.ids)) {
          item.el.remove();
          dropQueued(thread, item);
        }
        if (ev.message) {
          thread.running = false;
          setStatus(thread, '');
          addNote(thread, ev.message, 'error');
        }
        returnToComposer(thread, String(ev.text || ''));
        break;
      default: break;
    }
    follow(thread);
    if (thread === active && !replaying) paint();
  }

  // ------------------------------------------------------ permission pop-ups
  /* Claude is waiting on these.  One pop-up at a time, oldest first, shown in
     whichever space is open; the rest wait in line.  Python decides what each
     answer may do; this only draws the question and sends the choice back. */
  const askQueue = [];      // { ev, at }
  let askShown = null;      // { item, overlay, timer }

  function enqueueAsk(ev) {
    if (!ev?.id || askQueue.some(a => a.ev.id === ev.id) || askShown?.item.ev.id === ev.id) return;
    askQueue.push({ ev, at: Date.now() });
    if (!askShown) showNextAsk();
    else paintAskCount();
  }

  function dropAsks(ids) {
    if (!Array.isArray(ids) || !ids.length) return;
    for (let i = askQueue.length - 1; i >= 0; i--) if (ids.includes(askQueue[i].ev.id)) askQueue.splice(i, 1);
    if (askShown && ids.includes(askShown.item.ev.id)) closeAsk();
    else paintAskCount();
  }

  function paintAskCount() {
    const more = askShown?.overlay.querySelector('.cl-ask-more');
    if (more) more.textContent = askQueue.length ? `${askQueue.length} more waiting` : '';
  }

  function closeAsk() {
    if (!askShown) return;
    const { overlay, timer } = askShown;
    clearInterval(timer);
    overlay.classList.remove('open');
    setTimeout(() => overlay.remove(), 260);
    askShown = null;
    setTimeout(showNextAsk, 120);
  }

  const ASK_LABELS = {
    once: 'Allowed once', always: 'Always allowed', wide: 'Always allowed', chat: 'Allowed for this chat', deny: 'Denied',
  };

  function showNextAsk() {
    if (askShown || !askQueue.length) return;
    const item = askQueue.shift();
    const { ev } = item;
    const overlay = document.createElement('div');
    overlay.className = 'overlay cl-ask-overlay';
    overlay.setAttribute('role', 'alertdialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.innerHTML = `
      <div class="dialog cl-ask-dialog">
        <div class="confirm-mark">${icon('shield', 26)}</div>
        <h3>Claude needs your OK</h3>
        <p class="dlg-sub"><span class="cl-ask-chat"></span> <span class="cl-ask-more"></span></p>
        <div class="cl-ask-what"><b class="cl-ask-tool"></b><code class="cl-ask-summary"></code></div>
        <textarea class="cl-ask-note" rows="2" maxlength="2000"
          placeholder="Optional: tell Claude why, if you say no"></textarea>
        <p class="cl-ask-timer">${icon('clock', 13)}<span></span></p>
        <div class="dlg-actions cl-ask-actions">
          <button class="btn danger" type="button" data-a="deny">Deny</button>
          <button class="btn" type="button" data-a="chat"></button>
          <button class="btn" type="button" data-a="always">Always allow</button>
          <button class="btn cl-ask-wide" type="button" data-a="wide"></button>
          <button class="btn primary" type="button" data-a="once">Allow once</button>
        </div>
      </div>
    `;
    // Text, never HTML: tool input comes from Claude.
    overlay.querySelector('.cl-ask-chat').textContent = ev.title ? `In “${ev.title}”` : '';
    overlay.querySelector('.cl-ask-tool').textContent = ev.tool;
    overlay.querySelector('.cl-ask-summary').textContent = ev.summary || '(no details)';
    const chatBtn = overlay.querySelector('[data-a="chat"]');
    chatBtn.textContent = `Allow every ${ev.tool} in this chat`;
    chatBtn.hidden = !ev.chat_rule;
    const alwaysBtn = overlay.querySelector('[data-a="always"]');
    alwaysBtn.disabled = !ev.always;
    alwaysBtn.title = ev.always
      ? 'Never ask again for exactly this, in any chat (you can remove it with the shield button)'
      : 'This cannot be allowed for good: it acts outside this PC or cannot be matched exactly.';
    // A folder or command prefix, worked out by Python ("Always allow edits in C:/repo").
    const wideBtn = overlay.querySelector('[data-a="wide"]');
    wideBtn.textContent = ev.wide || '';
    wideBtn.title = ev.wide
      ? `${ev.wide}: never ask again for this, in any chat (you can remove it with the shield button)`
      : '';
    wideBtn.hidden = !ev.wide;

    const timerText = overlay.querySelector('.cl-ask-timer span');
    const tick = () => {
      const left = Math.max(0, Math.round((ev.timeout || 600) - (Date.now() - item.at) / 1000));
      const m = Math.floor(left / 60);
      const s = String(left % 60).padStart(2, '0');
      timerText.textContent = left
        ? `Claude is waiting. No answer in ${m}:${s} counts as Deny.`
        : 'Time is up: Claude was told no. It will show up as a card in the chat.';
      if (!left && !item.expired) {
        // Python closes it when the tool gives up; this is the backstop, so a
        // dead pop-up never blocks the app or hides the questions behind it.
        item.expired = true;
        overlay.querySelectorAll('.cl-ask-actions button').forEach(b => { b.disabled = true; });
        setTimeout(() => { if (askShown?.item === item) closeAsk(); }, 4000);
      }
    };
    tick();
    const timer = setInterval(tick, 1000);

    overlay.querySelector('.cl-ask-actions').addEventListener('click', async (e) => {
      const button = e.target.closest('[data-a]');
      if (!button || button.disabled) return;
      const act = button.dataset.a;
      const note = overlay.querySelector('.cl-ask-note').value.trim();
      const buttons = [...overlay.querySelectorAll('.cl-ask-actions button')];
      buttons.forEach(b => { b.disabled = true; });
      const res = await bridge.claude_permission(ev.chat, ev.id, act, act === 'deny' && note ? note : null);
      if (res?.error) {
        notify?.(res.message || 'That answer could not be given.');
        if (res.error === 'not_found') { closeAsk(); return; }
        buttons.forEach(b => { b.disabled = false; });
        alwaysBtn.disabled = !ev.always;
        return;
      }
      const thread = byChat(ev.chat);
      if (thread) {
        addNote(thread, `${ASK_LABELS[act]}: ${ev.tool} ${ev.summary || ''}`.trim());
        follow(thread);
        if (thread === active) paint();
      }
      closeAsk();
    });
    // No Escape or click-outside: a stray key must not answer for you.
    overlay.addEventListener('keydown', (e) => { if (e.key === 'Escape') e.stopPropagation(); });

    document.getElementById('overlays-root')?.appendChild(overlay);
    askShown = { item, overlay, timer };
    paintAskCount();
    requestAnimationFrame(() => overlay.classList.add('open'));
    setTimeout(() => overlay.querySelector('[data-a="once"]')?.focus(), 60);
  }

  /* Pop-ups that timed out while nobody was there: the toolbar count and the list. */
  function paintMissed() {
    const count = root.querySelector('.cl-missed-count');
    if (!count) return;
    const n = info.enabled ? Number(info.missed) || 0 : 0;
    count.hidden = !n;
    count.textContent = n > 9 ? '9+' : String(n);
    root.querySelector('#cl-missed').classList.toggle('has-missed', n > 0);
  }

  async function openMissed() {
    const res = await bridge.claude_missed();
    if (res?.error) { notify?.(res.message || 'The missed questions could not be read.'); return; }
    const overlay = document.createElement('div');
    overlay.className = 'overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.innerHTML = `
      <div class="dialog cl-rules-dialog">
        <h3>Missed questions</h3>
        <p class="dlg-sub">Claude asked these while you were away and was told no when time ran out.
          "Allow &amp; redo" allows that exact action in its chat and asks Claude to do it now.</p>
        <ul class="cl-rules-list cl-missed-list"></ul>
        <div class="dlg-actions"><button class="btn primary" type="button" data-x="close">Done</button></div>
      </div>
    `;
    const list = overlay.querySelector('.cl-missed-list');
    let items = res.missed || [];
    const draw = () => {
      list.innerHTML = '';
      info.missed = items.length;
      paintMissed();
      if (!items.length) {
        const none = document.createElement('li');
        none.className = 'cl-rules-empty';
        none.textContent = 'Nothing missed. Questions that time out show up here.';
        list.appendChild(none);
      }
      for (const m of items) {
        const li = document.createElement('li');
        const what = document.createElement('div');
        what.className = 'cl-missed-what';
        // Text, never HTML: tool input comes from Claude.
        const head = document.createElement('div');
        head.className = 'cl-missed-head';
        const when = new Date(m.at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
        head.textContent = `${when} · ${m.title || 'Chat'}${m.running ? ' (still replying)' : ''}`;
        const code = document.createElement('code');
        code.textContent = `${m.tool} ${m.summary || ''}`.trim();
        what.append(head, code);
        const allow = document.createElement('button');
        allow.type = 'button';
        allow.className = 'btn primary';
        allow.textContent = 'Allow & redo';
        allow.title = m.running
          ? 'Allow it in that chat; Claude gets the go-ahead at its next step'
          : 'Allow it in that chat and ask Claude to do it now';
        const drop = document.createElement('button');
        drop.type = 'button';
        drop.className = 'btn icon';
        drop.title = 'Dismiss: leave it refused';
        drop.setAttribute('aria-label', 'Dismiss');
        drop.innerHTML = icon('x', 14);
        const answer = async (choice) => {
          allow.disabled = drop.disabled = true;
          const out = await bridge.claude_missed_answer(m.id, choice);
          if (out?.error && out.error !== 'not_found') {
            notify?.(out.message || 'That could not be done.');
            allow.disabled = drop.disabled = false;
            return;
          }
          items = items.filter(x => x.id !== m.id);
          draw();
          if (choice === 'allow' && !out?.error) {
            const thread = byChat(m.chat);
            if (thread && !out.queued) {
              thread.running = true;
              thread.stick = true;
              setStatus(thread, 'Allowed. Claude is retrying…');
            }
            notify?.(out.queued ? `Allowed. “${m.title}” gets it at its next step.` : `Allowed. “${m.title}” is redoing it.`);
            refreshChats();
          }
        };
        allow.onclick = () => answer('allow');
        drop.onclick = () => answer('dismiss');
        li.append(what, allow, drop);
        list.appendChild(li);
      }
    };
    draw();
    const done = () => {
      overlay.classList.remove('open');
      setTimeout(() => overlay.remove(), 260);
    };
    overlay.querySelector('[data-x="close"]').onclick = done;
    overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) done(); });
    overlay.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); done(); } });
    document.getElementById('overlays-root')?.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('open'));
    setTimeout(() => overlay.querySelector('[data-x="close"]')?.focus(), 60);
  }

  /* The saved "Always allow" rules, each with a Remove button. */
  async function openRules() {
    const res = await bridge.claude_always();
    if (res?.error) { notify?.(res.message || 'The rules could not be read.'); return; }
    const overlay = document.createElement('div');
    overlay.className = 'overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.innerHTML = `
      <div class="dialog cl-rules-dialog">
        <h3>Always allowed</h3>
        <p class="dlg-sub">Claude does these without asking, in every chat. Remove one and it asks again from the next message.</p>
        <ul class="cl-rules-list"></ul>
        <div class="dlg-actions"><button class="btn primary" type="button" data-x="close">Done</button></div>
      </div>
    `;
    const list = overlay.querySelector('.cl-rules-list');
    const draw = (rules) => {
      list.innerHTML = '';
      if (!rules.length) {
        const none = document.createElement('li');
        none.className = 'cl-rules-empty';
        none.textContent = 'Nothing yet. Pick "Always allow" in a permission pop-up to add one.';
        list.appendChild(none);
      }
      for (const rule of rules) {
        const li = document.createElement('li');
        const code = document.createElement('code');
        code.textContent = rule;
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'btn icon';
        remove.title = 'Remove: Claude asks again';
        remove.setAttribute('aria-label', `Remove ${rule}`);
        remove.innerHTML = icon('trash', 14);
        remove.onclick = async () => {
          remove.disabled = true;
          const out = await bridge.claude_always_remove(rule);
          if (out?.error && out.error !== 'not_found') {
            notify?.(out.message || 'That rule could not be removed.');
            remove.disabled = false;
            return;
          }
          draw(out?.rules || rules.filter(r => r !== rule));
        };
        li.append(code, remove);
        list.appendChild(li);
      }
    };
    draw(res.rules || []);
    const done = () => {
      overlay.classList.remove('open');
      setTimeout(() => overlay.remove(), 260);
    };
    overlay.querySelector('[data-x="close"]').onclick = done;
    overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) done(); });
    overlay.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); done(); } });
    document.getElementById('overlays-root')?.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('open'));
    setTimeout(() => overlay.querySelector('[data-x="close"]')?.focus(), 60);
  }

  events.on('claude_event', (ev) => {
    if (!ev?.chat) return;
    // Pop-ups are app-wide: shown even before the chat's thread exists.
    // ...and the chat list shows the chat as waiting for the user meanwhile.
    if (ev.kind === 'permission') { enqueueAsk(ev); refreshChats(); return; }
    if (ev.kind === 'permission_done') {
      if (typeof ev.missed === 'number') { info.missed = ev.missed; paintMissed(); }
      dropAsks(ev.ids); refreshChats(); return;
    }
    // A tool on this PC (juno-watch) started a chat: list it and say so.
    if (ev.kind === 'inbox') {
      // Draw it like a chat typed here: the request as the first bubble, then the
      // reply as it streams.  Opening it before Claude Code writes its history
      // file would otherwise show an empty chat.
      const open = byChat(ev.chat);
      if (!open && typeof ev.text === 'string') {
        const thread = buildThread(ev.chat, ev.title, ev.project_id || null);
        thread.loaded = true; // drawn live from here: no history replay on top
        addUser(thread, ev.text);
        thread.running = true;
        setStatus(thread, 'Thinking…');
        for (const kept of early.get(ev.chat) || []) handle(thread, kept);
        early.delete(ev.chat);
      } else if (open && open.loaded && typeof ev.text === 'string') {
        // A follow-up in the same Slack thread: the next message of this chat.
        // (A chat not loaded yet replays its history, follow-up included, when opened.)
        expireCards(open);
        addUser(open, ev.text);
        open.running = true;
        open.stick = true;
        setStatus(open, 'Thinking…');
        paint();
      }
      refreshChats();
      notify?.(ev.followup
        ? `Follow-up in ${ev.project || 'a project'}: ${ev.title || 'chat'}`
        : `New request in ${ev.project || 'a project'}: ${ev.title || 'chat'}`);
      return;
    }
    if (ev.kind === 'done') dropAsks(ev.asks_gone);
    const thread = byChat(ev.chat);
    if (!thread) {
      // claude_send has not answered yet: keep it for the chat it is for.
      const kept = early.get(ev.chat) || [];
      if (kept.length < EARLY_LIMIT) kept.push(ev);
      early.set(ev.chat, kept);
      // A chat not open in this page (it was reloaded) still gets its new status.
      if (ev.kind === 'done') refreshChats();
      return;
    }
    handle(thread, ev);
  });

  // ---------------------------------------------------------------- chats
  /* A new reply stops waiting for the user once they look at it: its chat is
     open, the Claude space is showing and the window has focus. */
  function markSeen() {
    const id = active?.id;
    if (!id || !visible || active.running || !document.hasFocus() || seenSending.has(id)) return;
    if (info.chats.find(c => c.id === id)?.status !== 'reply') return;
    seenSending.add(id);
    bridge.claude_seen(id).then((res) => {
      seenSending.delete(id);
      if (res?.error || !res?.chats) return;
      info.chats = res.chats;
      paint();
    });
  }
  window.addEventListener('focus', () => markSeen());

  async function refreshChats() {
    const res = await bridge.claude_state();
    if (res?.error) return;
    info = { ...info, ...res };
    syncProjects();
    paint();
  }

  /* Python owns which project a chat is in: follow it, and let go of deleted projects. */
  function syncProjects() {
    for (const t of threads) {
      if (t.id) {
        const row = info.chats.find(c => c.id === t.id);
        if (row) t.project = row.project || null;
      } else if (t.project && !projectOf(t.project)) {
        t.project = null;
      }
    }
  }

  /** Create a project (no id) or edit one.  A new project opens a new chat in it. */
  async function editProject(projectId = null) {
    if (!info.enabled) return null;
    const project = projectOf(projectId) || null;
    if (projectId && !project) return null;
    const answer = await projectDialog({ project, finished: project ? finishedIn(project.id).length : 0 });
    if (!answer) return null;
    if (answer.action === 'delete') return deleteProject(project.id);
    if (answer.action === 'clear') return clearProject(project.id);
    const res = await bridge.claude_project_save(project?.id || null, answer.name, answer.instructions);
    if (res?.error) {
      notify?.(res.message || 'The project could not be saved.');
      return null;
    }
    info.projects = res.projects || info.projects;
    if (!project) newChat(res.project.id);
    paint();
    return res.project;
  }

  /* Mirrors ClaudeManager.clear_project: running, asking and failed chats stay. */
  function finishedIn(projectId) {
    return info.chats.filter(c => c.project === projectId && !c.running && ['idle', 'posted', 'reply'].includes(c.status));
  }

  async function clearProject(projectId) {
    const project = projectOf(projectId);
    const n = project ? finishedIn(projectId).length : 0;
    if (!n) return null;
    const ok = await confirmAction({
      title: `Clear ${n} finished chat${n === 1 ? '' : 's'} from “${project.name}”?`,
      message: 'They leave the list. Chats still replying, waiting on you or failed stay. Claude Code keeps its own history files.',
      confirmLabel: 'Clear chats',
      danger: true,
      iconName: 'trash'
    });
    if (!ok) return null;
    const res = await bridge.claude_project_clear(projectId);
    if (res?.error) {
      notify?.(res.message || 'The chats could not be cleared.');
      return null;
    }
    const kept = new Set((res.chats || []).map(c => c.id));
    for (const thread of [...threads]) {
      if (!thread.id || kept.has(thread.id)) continue;
      threads.splice(threads.indexOf(thread), 1);
      thread.el.remove();
      if (active === thread) active = null;
    }
    info.chats = res.chats || [];
    if (res.projects) info.projects = res.projects;
    if (!active) newChat(projectId);
    paint();
    notify?.(`${res.removed} chat${res.removed === 1 ? '' : 's'} cleared.`);
    return true;
  }

  async function deleteProject(projectId) {
    const project = projectOf(projectId);
    if (!project) return null;
    const ok = await confirmAction({
      title: `Delete “${project.name}”?`,
      message: 'Its instructions are deleted. Its chats stay in the list, as ordinary chats.',
      confirmLabel: 'Delete project',
      danger: true,
      iconName: 'trash'
    });
    if (!ok) return null;
    const res = await bridge.claude_project_delete(projectId);
    if (res?.error) {
      notify?.(res.message || 'The project could not be deleted.');
      return null;
    }
    info.projects = res.projects || [];
    if (res.chats) info.chats = res.chats;
    syncProjects();
    paint();
    return true;
  }

  projEl.onclick = () => { if (active?.project) editProject(active.project); };
  root.querySelector('#cl-proj-edit').onclick = () => { if (active?.project) editProject(active.project); };

  function show_(thread) {
    if (active && active !== thread) {
      active.draft = input.value;
      active.scrollTop = active.el.scrollTop;
    }
    active = thread;
    for (const t of threads) t.el.classList.toggle('on', t === thread);
    input.value = thread.draft || '';
    autosize();
    paint();
    requestAnimationFrame(() => {
      if (active !== thread) return;
      if (thread.stick) thread.el.scrollTop = thread.el.scrollHeight;
      else thread.el.scrollTop = thread.scrollTop;
      updateJump();
      if (visible) input.focus();
    });
  }

  /** A blank chat, in `projectId` when given (the chat column's project view). */
  function newChat(projectId = null) {
    if (!info.enabled) return null;
    const project = projectOf(projectId)?.id || null;
    // An empty draft is reused instead of piling up.
    const blank = threads.find(t => !t.id && !t.inner.childElementCount && !t.running);
    const thread = blank || buildThread(null, 'New chat', project);
    thread.project = project;
    show_(thread);
    return thread;
  }

  async function openChat(id) {
    if (!info.enabled) return;
    let thread = byChat(id);
    if (!thread) {
      const row = info.chats.find(c => c.id === id);
      if (!row) return;
      thread = buildThread(id, row.title, row.project || null);
      thread.loaded = false;
    }
    show_(thread);
    if (!thread.loaded) {
      thread.loaded = true;
      const res = await bridge.claude_history(id);
      if (res?.error) {
        notify?.(res.message || 'The earlier messages could not be read.');
      } else if (res.events?.length) {
        thread.stick = true;
        replaying = true;
        for (const ev of res.events) handle(thread, ev);
        replaying = false;
        closeAssistant(thread);
        for (const row of thread.inner.querySelectorAll('.cl-tool.running')) row.classList.remove('running');
        setStatus(thread, '');
      } else {
        addNote(thread, 'The earlier messages are not shown here, but Claude still remembers them. Carry on below.');
      }
      paint();
    }
  }

  async function forget(id) {
    const res = await bridge.claude_forget(id);
    if (res?.error) {
      notify?.(res.message || 'That chat could not be removed.');
      return;
    }
    const thread = byChat(id);
    if (thread) {
      threads.splice(threads.indexOf(thread), 1);
      thread.el.remove();
      if (active === thread) {
        active = null;
        newChat();
      }
    }
    info.chats = res.chats || info.chats.filter(c => c.id !== id);
    paint();
  }

  // ------------------------------------------------------------- composer
  function autosize() {
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 220)}px`;
  }

  async function send(text) {
    const thread = active;
    text = String(text ?? '').trim();
    if (!thread || !text || !info.enabled) return false;
    if (thread.running) {
      // Like the CLI: typed while Claude works, handed over at its next step.
      queueMessage(thread, text);
      return true;
    }
    expireCards(thread);
    clearFinishedAgents(thread);
    addUser(thread, text);
    thread.running = true;
    thread.stick = true;
    setStatus(thread, 'Thinking…');
    input.value = '';
    thread.draft = '';
    autosize();
    paint();
    const res = await bridge.claude_send(thread.id, text, thread.id ? null : thread.project);
    if (res?.error) {
      thread.running = false;
      setStatus(thread, '');
      addNote(thread, res.message || 'The message could not be sent.', 'error');
      if (res.error === 'not_found') thread.id = null;
      takeBackUnsent(thread);
      paint();
      return false;
    }
    if (res.terminal) {
      takeBackUnsent(thread);
      // A command that needs Claude Code's own screen (/mcp, /login...): Python
      // opened it in a terminal window, and this chat has no reply coming.
      thread.running = false;
      setStatus(thread, '');
      addNote(thread, `Opened ${res.terminal} in a terminal window. Finish there and close it; ` +
        'new chats pick up what you changed.');
      paint();
      return true;
    }
    thread.title = res.chat.title || thread.title;
    thread.project = res.chat.project || null;
    if (!thread.id) {
      thread.id = res.chat.id;
      for (const ev of early.get(thread.id) || []) handle(thread, ev);
      early.delete(thread.id);
    }
    // Typed before the new chat had an id: hand them over now (or send them, if it already ended).
    const waiting = thread.queue.filter(q => !q.id && !q.removing);
    if (waiting.length && thread.running) {
      for (const item of waiting) pushQueued(thread, item);
    } else if (waiting.length) {
      takeBackUnsent(thread);
    }
    refreshChats();
    return true;
  }

  /* Queued messages Python never got go back into the composer. */
  function takeBackUnsent(thread) {
    const unsent = thread.queue.filter(q => !q.id);
    for (const item of unsent.reverse()) {
      item.el.remove();
      dropQueued(thread, item);
      returnToComposer(thread, item.text);
    }
  }

  /* Stop the reply.  Claude Code stops the agents working in the chat with it,
     so when some are, ask first: they may be the long job the user wants. */
  async function stop() {
    const thread = active;
    if (!thread?.running || !thread.id) return;
    await refreshChats();
    const agents = info.chats.find(c => c.id === thread.id)?.agents || 0;
    if (agents > 0) {
      const ok = await confirmAction({
        title: 'Stop the agents too?',
        message: `Stopping this reply also stops ${agents === 1 ? 'the agent' : `the ${agents} agents`} `
          + 'working in the background in this chat.',
        confirmLabel: 'Stop everything', cancelLabel: 'Keep going', danger: true,
      });
      if (!ok) return;
    }
    if (thread.running && thread.id) await bridge.claude_stop(thread.id);
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    send(input.value);
  });
  stopBtn.onclick = () => stop();
  input.addEventListener('input', autosize);

  /* A pasted picture: Python saves it on this PC and the message names the file
     ("[Image: C:\...\paste-….png]"); Claude opens it with its Read tool. */
  function readAsDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
  }

  function insertAtCursor(text) {
    const start = input.selectionStart ?? input.value.length;
    const end = input.selectionEnd ?? start;
    const before = input.value.slice(0, start);
    const after = input.value.slice(end);
    const lead = before && !before.endsWith('\n') ? '\n' : '';
    const tail = after && !after.startsWith('\n') ? '\n' : '';
    input.value = before + lead + text + tail + after;
    const caret = (before + lead + text).length;
    input.setSelectionRange(caret, caret);
    if (active) active.draft = input.value;
    autosize();
  }

  input.addEventListener('paste', async (e) => {
    const files = [...(e.clipboardData?.items || [])]
      .filter(item => item.kind === 'file' && item.type.startsWith('image/'))
      .map(item => item.getAsFile())
      .filter(Boolean);
    if (!files.length) return; // plain text pastes as usual
    e.preventDefault();
    for (const file of files) {
      let res;
      try {
        res = await bridge.claude_paste_image(await readAsDataUrl(file));
      } catch {
        res = { error: 'internal_error' };
      }
      if (res?.error || !res?.path) {
        notify?.(res?.message || 'That picture could not be pasted.');
        continue;
      }
      insertAtCursor(`[Image: ${res.path}]`);
    }
    input.focus();
  });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send(input.value);
    } else if (e.key === 'Escape' && active?.running) {
      e.preventDefault();
      stop();
    }
  });

  // A new chat stays in the open chat's project, like Ctrl+Shift+T in a project.
  root.querySelector('#cl-new-chat').onclick = () => { newChat(active?.project || null); };
  root.querySelector('#cl-rules').onclick = () => openRules();
  root.querySelector('#cl-missed').onclick = () => openMissed();
  root.querySelector('#cl-enable').onclick = () => enable();

  const starters = root.querySelector('#cl-starters');
  for (const s of STARTERS) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn cl-starter';
    button.textContent = s.label;
    button.onclick = () => {
      input.value = s.text;
      autosize();
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    };
    starters.appendChild(button);
  }

  // --------------------------------------------------------------- public
  async function refresh() {
    const res = await bridge.claude_state();
    if (res?.error) return publicState();
    info = { ...info, ...res };
    syncProjects();
    // A reloaded page: Claude may still be waiting on pop-ups.
    for (const ev of res.asks || []) enqueueAsk(ev);
    paint();
    return publicState();
  }

  async function enable() {
    const res = await bridge.claude_enable();
    if (res?.error) {
      if (res.error !== 'cancelled') notify?.(res.message || 'The Claude space could not be turned on.');
      return false;
    }
    info.enabled = true;
    await refreshChats();
    if (visible && !active) newChat();
    paint();
    return true;
  }

  async function disable() {
    await bridge.claude_disable();
    info.enabled = false;
    info.chats = [];
    info.projects = [];
    for (const t of threads.splice(0)) t.el.remove();
    active = null;
    early.clear();
    paint();
  }

  return {
    element: root,
    refresh,
    enable,
    disable,
    getState: publicState,
    newChat,
    openChat,
    forget,
    stop,
    editProject,
    deleteProject,

    async show() {
      visible = true;
      await refreshChats();
      if (info.enabled && !active) newChat();
      paint();
      requestAnimationFrame(() => {
        if (active) follow(active);
        if (info.enabled) input.focus();
      });
    },

    hide() {
      visible = false;
    },

    focus() {
      input.focus();
    },

    /** Puts a message in a new chat and sends it (used by the palette). */
    async ask(text) {
      if (!info.enabled) return false;
      newChat();
      return send(text);
    }
  };
}
