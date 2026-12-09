/* =================================================================
   MAP  (frontend/src/ui/mapView.js)
   A live dashboard of what Claude (and Juno) is doing right now.

   Every running reply is an orb: outside, how long it has run and what it
   cost so far; on hover it opens into a card with who asked and from where,
   the crew (Claude and each sub-agent as a little figure doing its tool),
   the context ring and the token counts.  When a reply ends the orb says
   Done and fades away over 30 seconds.

   Python sends a `claude_map` event whenever a run changes (at most twice a
   second); the clock between events ticks here.  `bridge.claude_map()` is
   the picture to start from.  The same orbs also float in a corner of every
   other space, so a run is never out of sight.

   Asleep while hidden: the dashboard's own orbs, stats and Recent list are
   torn down and not touched; only the small corner orbs keep ticking.
   Opening it shows "Waking up" for WAKE_MS while it rebuilds from
   `bridge.claude_map()`, then reveals the live picture.
   ================================================================= */

import { bridge, events } from '../bridge.js';
import { icon } from '../icons.js';

const FADE_MS = 30_000;         // Done -> gone (the user asked for 30 s)
const HOLD_MS = 3_000;          // "Done" stays bright this long before fading
const TICK_MS = 1000;
const WAKE_MS = 2000;           // "Waking up" on open (the user asked for 2 s)

/* ---- small formatters ---- */
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function fmtTime(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}` : `${m}:${String(sec).padStart(2, '0')}`;
}

export function fmtCost(usd, exact = true) {
  const v = Number(usd) || 0;
  const t = v < 0.01 ? (v === 0 ? '$0.00' : '<$0.01') : v < 10 ? `$${v.toFixed(2)}` : `$${v.toFixed(1)}`;
  return exact ? t : `~${t}`;
}

export const fmtTokens = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n || 0));

function ago(ms) {
  const s = Math.round((Date.now() - ms) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return `${Math.round(s / 3600)} h ago`;
}

export const modelName = (m) => {
  if (!m) return 'Claude';
  const x = /claude-([a-z]+)-(\d+)-(\d+)/i.exec(m);
  return x ? `${x[1][0].toUpperCase()}${x[1].slice(1)} ${x[2]}.${x[3]}` : m;
};

/* Tool icons for the bubbles and the trail: the app's own line icons plus a
   few the Map needs (Slack chat, Jira ticket, globe, thought, wrench). */
const EXTRA = {
  chat: '<path d="M4 5h16v11H9l-5 4z"/><path d="M8 10h8M8 13h5"/>',
  ticket: '<path d="M3 8a2 2 0 0 0 0 4v4h18v-4a2 2 0 0 1 0-4V4H3z"/><path d="M14 4v12" stroke-dasharray="2 2"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18"/>',
  thought: '<circle cx="7" cy="12" r="1.2" fill="currentColor"/><circle cx="12" cy="12" r="1.2" fill="currentColor"/><circle cx="17" cy="12" r="1.2" fill="currentColor"/>',
  wrench: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.2L3 17.8 6.2 21l6.3-6.3a4 4 0 0 0 5.2-5.4l-2.6 2.6-2.4-.6-.6-2.4z"/>',
  list: '<path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>',
  hand: '<path d="M8 13V5.5a1.5 1.5 0 0 1 3 0V11M11 10V4.5a1.5 1.5 0 0 1 3 0V11M14 10.5V6a1.5 1.5 0 0 1 3 0v7c0 4-2.5 7-6 7s-5-2-6.5-5L3 12.5a1.5 1.5 0 0 1 2.5-1.5L8 13"/>'
};
function ico(name, size = 12) {
  if (!EXTRA[name]) return icon(name, size);
  return `<svg class="i" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${EXTRA[name]}</svg>`;
}

/* What a tool looks like over a figure's head. */
function toolLook(name) {
  const n = String(name || '');
  if (!n) return { i: 'thought', w: 'thinking' };
  if (/slack/i.test(n)) return { i: 'chat', w: 'Slack' };
  if (/atlassian|jira|confluence/i.test(n)) return { i: 'ticket', w: 'Jira' };
  if (/azure|monitor/i.test(n)) return { i: 'cloud', w: 'Azure' };
  if (/^(Read|NotebookRead)$/.test(n)) return { i: 'file', w: 'reading' };
  if (/^(Grep|Glob|ToolSearch)$/.test(n)) return { i: 'search', w: 'searching' };
  if (/^(Edit|Write|NotebookEdit|MultiEdit)$/.test(n)) return { i: 'edit', w: 'writing' };
  if (/^(Bash|PowerShell)$/.test(n)) return { i: 'terminal', w: 'running' };
  if (/sql|sdm|database/i.test(n)) return { i: 'database', w: 'querying' };
  if (/Web|search/i.test(n)) return { i: 'globe', w: 'browsing' };
  if (/^(Agent|Task)$/.test(n)) return { i: 'bot', w: 'delegating' };
  if (/Todo/i.test(n)) return { i: 'list', w: 'planning' };
  if (/AskUser|permission/i.test(n)) return { i: 'hand', w: 'asking' };
  return { i: 'wrench', w: n.replace(/^mcp__[^_]+__/, '').slice(0, 18) };
}

/* An original little Claude-coloured figure: a round body with a sparkle
   antenna, eyes that blink and feet that walk while it works. */
function figureSvg() {
  return `
  <svg class="fig-svg" viewBox="0 0 40 44" aria-hidden="true">
    <g class="fig-antenna"><path d="M20 9 V4"/><path class="fig-spark" d="M20 0.6l1.1 2.3 2.3 1.1-2.3 1.1L20 7.4l-1.1-2.3-2.3-1.1 2.3-1.1z"/></g>
    <g class="fig-feet"><rect class="fig-foot l" x="11" y="35" width="6" height="6" rx="2.5"/><rect class="fig-foot r" x="23" y="35" width="6" height="6" rx="2.5"/></g>
    <rect class="fig-arm l" x="2.5" y="20" width="6" height="8" rx="3"/>
    <rect class="fig-arm r" x="31.5" y="20" width="6" height="8" rx="3"/>
    <rect class="fig-body" x="6" y="9" width="28" height="29" rx="11"/>
    <ellipse class="fig-cheek" cx="12.5" cy="28" rx="2.6" ry="1.6"/><ellipse class="fig-cheek" cx="27.5" cy="28" rx="2.6" ry="1.6"/>
    <g class="fig-eyes"><rect x="13" y="19" width="4" height="6" rx="2"/><rect x="23" y="19" width="4" height="6" rx="2"/></g>
    <path class="fig-smile" d="M16.5 30 q3.5 3 7 0"/>
  </svg>`;
}

/* ---- one orb ---- */
function ringSvg() {
  // r=46 -> circumference ~289; the comet spins while working.
  return `
  <svg class="orb-ring" viewBox="0 0 100 100" aria-hidden="true">
    <circle class="ring-track" cx="50" cy="50" r="46"/>
    <circle class="ring-ctx" cx="50" cy="50" r="46" pathLength="100" stroke-dasharray="0 100"/>
    <circle class="ring-comet" cx="50" cy="50" r="46" pathLength="100" stroke-dasharray="12 88"/>
  </svg>`;
}

export function statusWord(s) {
  return { working: 'Working', ask: 'Needs you', replied: 'Done', posted: 'Done · posted', denied: 'Done · needs OK', failed: 'Failed', stopped: 'Stopped' }[s] || 'Working';
}
const isLive = (s) => s === 'working' || s === 'ask';

function initials(name) {
  const parts = String(name || '?').trim().split(/\s+/);
  return ((parts[0]?.[0] || '?') + (parts[1]?.[0] || '')).toUpperCase();
}

class Orb {
  constructor(map, run, { mini = false } = {}) {
    this.map = map;
    this.mini = mini;
    this.figs = new Map();
    const el = document.createElement('div');
    el.className = `orb${mini ? ' orb-mini' : ''}`;
    el.tabIndex = 0;
    el.innerHTML = `
      <div class="orb-glow"></div>
      <button class="orb-ball" type="button">
        ${ringSvg()}
        <span class="orb-core">
          <span class="orb-check" aria-hidden="true">✓</span>
          <span class="orb-time">0:00</span>
          <span class="orb-cost">$0.00</span>
          <span class="orb-from"></span>
        </span>
        <span class="orb-crew-dots"></span>
      </button>
      <div class="orb-burst" aria-hidden="true">${'<i></i>'.repeat(12)}</div>
      <div class="orb-card" role="dialog">
        <div class="card-head">
          <span class="card-status"><i></i><b></b></span>
          <span class="card-model"></span>
        </div>
        <div class="card-title"></div>
        <div class="card-asker">
          <span class="asker-face"></span>
          <span class="asker-txt"><span class="asker-who"></span><span class="asker-where"></span></span>
          <span class="asker-project"></span>
        </div>
        <div class="card-crew"><div class="crew-floor"></div></div>
        <div class="card-metrics">
          <div class="ctx">
            <svg viewBox="0 0 64 64"><circle class="ctx-track" cx="32" cy="32" r="27"/><circle class="ctx-fill" cx="32" cy="32" r="27" pathLength="100" stroke-dasharray="0 100"/></svg>
            <span class="ctx-pct">0%</span>
          </div>
          <div class="metric-grid">
            <span class="m-k">Context</span><span class="m-v ctx-txt"></span>
            <span class="m-k">Time</span><span class="m-v m-time"></span>
            <span class="m-k">Cost</span><span class="m-v m-cost"></span>
            <span class="m-k">Tokens</span><span class="m-v m-tok"></span>
            <span class="m-k">Tools</span><span class="m-v m-tools"></span>
          </div>
        </div>
        <div class="card-trail"></div>
        <div class="card-foot">Click to open the chat</div>
      </div>`;
    this.el = el;
    this.q = (s) => el.querySelector(s);
    el.querySelector('.orb-ball').addEventListener('click', () => map.onOpenChat?.(this.run.chat));
    el.querySelector('.orb-card').addEventListener('click', () => map.onOpenChat?.(this.run.chat));
    el.addEventListener('mouseenter', () => this.placeCard());
    el.addEventListener('focusin', () => this.placeCard());
    this.update(run);
  }

  /* Open the card on whichever side has room. */
  placeCard() {
    const r = this.el.getBoundingClientRect();
    const card = this.q('.orb-card');
    const h = card.offsetHeight;
    if (this.mini) {
      // Anchored at the orb's bottom, opening upward: keep its top on screen.
      const top = r.bottom + 10 - h;
      this.el.style.setProperty('--dy', `${Math.max(0, 70 - top)}px`);
      return;
    }
    const box = this.el.closest('.workspace')?.getBoundingClientRect() || { left: 0, right: innerWidth, top: 0, bottom: innerHeight };
    this.el.classList.toggle('card-left', r.right + 390 > box.right && r.left - 390 > box.left);
    // Centred on the orb, nudged up or down so the whole card stays in view.
    const mid = r.top + r.height / 2;
    const top = mid - h / 2, pad = 8;
    const dy = top < box.top + pad ? box.top + pad - top
      : top + h > box.bottom - pad ? box.bottom - pad - (top + h) : 0;
    this.el.style.setProperty('--dy', `${Math.round(dy)}px`);
  }

  update(run) {
    const prev = this.run;
    this.run = run;
    this.seenAt = performance.now();
    const st = run.status;
    const el = this.el;
    for (const s of ['working', 'ask', 'replied', 'posted', 'denied', 'failed', 'stopped']) el.classList.toggle(`st-${s}`, st === s);
    el.classList.toggle('is-live', isLive(st));
    el.classList.toggle('is-done', !isLive(st));
    el.classList.toggle('via-slack', run.origin?.via === 'slack');
    if (prev && isLive(prev.status) && !isLive(st)) el.classList.add('just-done');

    const where = run.origin?.via === 'slack' ? run.origin.where : (run.project || 'chat');
    this.q('.orb-from').textContent = where;
    this.q('.card-status b').textContent = statusWord(st);
    this.q('.card-model').textContent = modelName(run.model);
    this.q('.card-title').textContent = run.title || 'Chat';
    this.q('.asker-face').textContent = run.origin?.via === 'slack' ? initials(run.origin.who) : '';
    this.q('.asker-face').classList.toggle('is-you', run.origin?.via !== 'slack');
    this.q('.asker-who').textContent = run.origin?.who || 'You';
    this.q('.asker-where').textContent = run.origin?.via === 'slack' ? `${run.origin.where} · Slack via Juno` : 'typed in VaultNotes';
    const proj = this.q('.asker-project');
    proj.textContent = run.project || '';
    proj.hidden = !run.project;

    // Context ring: on the orb and big in the card.
    const used = run.context?.used || 0, win = run.context?.window || 200000;
    const pct = Math.min(100, (used / win) * 100);
    const level = pct >= 80 ? 'hot' : pct >= 50 ? 'warm' : 'cool';
    for (const c of [this.q('.ring-ctx'), this.q('.ctx-fill')]) {
      c.setAttribute('stroke-dasharray', `${pct.toFixed(1)} ${(100 - pct).toFixed(1)}`);
    }
    el.dataset.ctx = level;
    this.q('.ctx-pct').textContent = `${pct < 10 ? pct.toFixed(1) : Math.round(pct)}%`;
    this.q('.ctx-txt').textContent = `${fmtTokens(used)} / ${fmtTokens(win)}`;
    const t = run.tokens || {};
    this.q('.m-tok').textContent = `${fmtTokens((t.input || 0) + (t.cache_read || 0) + (t.cache_write || 0))} in · ${fmtTokens(t.output || 0)} out`;
    this.q('.m-tools').textContent = `${run.tools || 0} call${run.tools === 1 ? '' : 's'}${run.agents?.length ? ` · ${run.agents.length} agent${run.agents.length === 1 ? '' : 's'}` : ''}`;
    this.q('.card-trail').innerHTML = (run.trail || []).map((n, i, a) => {
      const look = toolLook(n);
      return `<span class="trail-chip${i === a.length - 1 && isLive(st) ? ' is-now' : ''}" title="${esc(n)}">${ico(look.i, 11)}${esc(n.replace(/^mcp__[^_]+__/, '').slice(0, 22))}</span>`;
    }).join('');

    this.updateCrew(run);
    this.tick();
  }

  /* Claude in the middle, sub-agents around it; figures are kept by id so they keep walking. */
  updateCrew(run) {
    const floor = this.q('.crew-floor');
    const live = isLive(run.status);
    const crew = [{
      id: '__main', lead: true, label: 'Claude', kind: modelName(run.model),
      tool: run.tool, done: !live, ok: run.status !== 'failed', steps: run.tools,
      waiting: live && run.waiting
    },...(run.agents || []).map(a => ({ ...a, label: a.kind, kind: a.now || a.label }))];
    const keep = new Set();
    for (const m of crew) {
      keep.add(m.id);
      let fig = this.figs.get(m.id);
      if (!fig) {
        fig = document.createElement('div');
        fig.className = `fig${m.lead ? ' fig-lead' : ''}`;
        fig.innerHTML = `<span class="fig-bubble"><span class="fb-e"></span><span class="fb-w"></span></span>${figureSvg()}<span class="fig-name"></span><span class="fig-sub"></span>`;
        fig.style.setProperty('--d', `${(this.figs.size * 0.37) % 1.2}s`);
        floor.appendChild(fig);
        this.figs.set(m.id, fig);
        requestAnimationFrame(() => fig.classList.add('in'));
      }
      const look = m.done ? { i: m.ok === false ? 'alert' : 'check', w: m.ok === false ? 'failed' : 'done' }
        : m.waiting ? { i: 'clock', w: 'waiting' }
          : !m.tool && m.now ? { i: 'bot', w: 'working' }
            : toolLook(m.tool?.name);
      fig.classList.toggle('is-done', !!m.done);
      fig.classList.toggle('is-idle', !m.done && !m.tool);
      fig.classList.toggle('is-bad', !!m.done && m.ok === false);
      if (fig.dataset.look !== look.i) { fig.dataset.look = look.i; fig.querySelector('.fb-e').innerHTML = ico(look.i, 11); }
      fig.querySelector('.fb-w').textContent = look.w;
      fig.querySelector('.fig-bubble').title = m.tool?.summary || '';
      fig.querySelector('.fig-name').textContent = m.label;
      fig.querySelector('.fig-sub').textContent = m.lead
        ? (m.waiting ? 'waiting for agents…' : m.tool?.summary || (m.done ? '' : 'thinking…')) : m.kind;
      fig.title = m.lead ? (m.tool?.summary || '') : `${m.kind}${m.tool?.summary ? ` — ${m.tool.summary}` : ''}`;
    }
    for (const [id, fig] of this.figs) {
      if (!keep.has(id)) { fig.remove(); this.figs.delete(id); }
    }
    // Tiny satellites around the closed orb: one per sub-agent.
    const dots = this.q('.orb-crew-dots');
    const n = Math.min((run.agents || []).length, 8);
    if (dots.childElementCount !== n) {
      dots.innerHTML = Array.from({ length: n }, (_, i) => `<i style="--i:${i};--n:${n}"></i>`).join('');
    }
    [...dots.children].forEach((d, i) => d.classList.toggle('done', !!run.agents[i]?.done));
  }

  elapsed() {
    const r = this.run;
    return isLive(r.status) ? r.elapsed_ms + (performance.now() - this.seenAt) : r.elapsed_ms;
  }

  tick() {
    const r = this.run;
    const ms = this.elapsed();
    this.q('.orb-time').textContent = isLive(r.status) ? fmtTime(ms) : statusWord(r.status).split(' ·')[0];
    this.q('.orb-cost').textContent = isLive(r.status) ? fmtCost(r.cost, r.cost_exact) : `${fmtTime(ms)} · ${fmtCost(r.cost, r.cost_exact)}`;
    this.q('.m-time').textContent = fmtTime(ms);
    this.q('.m-cost').textContent = `${fmtCost(r.cost, r.cost_exact)}${r.cost_exact ? '' : ' (estimate)'}`;
    // Done: hold a moment, then fade out over the rest of FADE_MS.  Driven by
    // the clock, not a CSS animation, so a hidden space fades on time too.
    if (!isLive(r.status)) {
      const since = Date.now() - (r.ended || Date.now());
      this.el.style.opacity = String(Math.max(0, Math.min(1, 1 - (since - HOLD_MS) / (FADE_MS - HOLD_MS))));
      if (since >= FADE_MS) this.map.drop(r.chat);
    } else {
      this.el.style.opacity = '';
    }
  }
}

/* ---- the space ---- */
export function createMapView({ onOpenChat, onStateChanged } = {}) {
  const el = document.createElement('section');
  el.className = 'ws-map';
  el.innerHTML = `
    <header class="map-head">
      <div class="map-brand">
        <span class="map-logo" aria-hidden="true"><i></i><i></i><i></i></span>
        <div><h2>Dashboard</h2><p>Claude and Juno at work, live</p></div>
      </div>
      <div class="map-stats">
        <div class="stat stat-live"><span class="stat-v" data-k="live">0</span><span class="stat-k">Live now</span></div>
        <div class="stat"><span class="stat-v" data-k="runs">0</span><span class="stat-k">Replies today</span></div>
        <div class="stat"><span class="stat-v" data-k="cost">$0.00</span><span class="stat-k">Spent today</span></div>
        <div class="stat"><span class="stat-v" data-k="time">0:00</span><span class="stat-k">Working time</span></div>
      </div>
    </header>
    <div class="map-stage">
      <div class="map-sky" aria-hidden="true">${'<i></i>'.repeat(28)}</div>
      <div class="map-orbits" aria-hidden="true"><span></span><span></span><span></span></div>
      <div class="map-empty">
        <div class="fig fig-lead fig-nap in">${figureSvg()}<span class="zz"><b>z</b><b>z</b><b>Z</b></span></div>
        <h3>All quiet</h3>
        <p>Juno is napping. Start a chat in Claude, or wait for a Slack ask, and it shows up here.</p>
      </div>
      <div class="map-orbs"></div>
      <div class="map-wake" aria-live="polite">
        <div class="fig fig-lead fig-waking in">${figureSvg()}</div>
        <h3>Waking up…</h3>
        <p>Catching up on what Claude and Juno did.</p>
        <span class="wake-bar" aria-hidden="true"><i></i></span>
      </div>
    </div>
    <footer class="map-recent">
      <h4>Recent</h4>
      <div class="recent-row"><span class="recent-none">Finished replies show up here.</span></div>
    </footer>`;

  const float = document.createElement('div');
  float.className = 'map-float';
  float.setAttribute('aria-label', 'Claude at work');

  el.style.setProperty('--wake', `${WAKE_MS}ms`);
  const stageOrbs = el.querySelector('.map-orbs');
  const recentRow = el.querySelector('.recent-row');
  const orbs = new Map();      // chat -> Orb on the stage
  const minis = new Map();     // chat -> Orb floating in the corner (always kept: the source of truth)
  let today = { runs: 0, cost: 0, ms: 0 };
  let recent = [];
  let visible = false;         // shown (waking or awake); hidden = asleep, `orbs` is empty
  let wakeId = 0;              // a newer show/hide cancels a pending wake
  let timer = null;

  const map = {
    onOpenChat,
    drop(chat) {
      // The stage orb's fade ends it; the floating one goes with it.
      for (const set of [orbs, minis]) {
        const o = set.get(chat);
        if (o) { o.el.remove(); set.delete(chat); }
      }
      layout();
    }
  };

  function layout() {
    el.classList.toggle('has-runs', orbs.size > 0);
    float.classList.toggle('has-runs', minis.size > 0 && !visible);
    float.classList.toggle('many', minis.size > 1);
    float.dataset.count = String(minis.size);
    // Spread the orbs: their float animation starts at a different point each.
    [...orbs.values()].forEach((o, i) => o.el.style.setProperty('--k', i));
    renderStats();
    onStateChanged?.(summary());
    if (minis.size && !timer) timer = setInterval(tickAll, TICK_MS);
    if (!minis.size && timer) { clearInterval(timer); timer = null; }
  }

  function summary() {
    const live = [...minis.values()].filter(o => isLive(o.run.status));
    return {
      live: live.length,
      cost: live.reduce((s, o) => s + (o.run.cost || 0), 0),
      ask: live.some(o => o.run.status === 'ask')
    };
  }

  function renderStats() {
    if (!visible) return;
    const live = [...orbs.values()].filter(o => isLive(o.run.status));
    const set = (k, v) => { const n = el.querySelector(`[data-k="${k}"]`); if (n && n.textContent !== v) n.textContent = v; };
    set('live', String(live.length));
    set('runs', String((today.runs || 0) + live.length));
    set('cost', fmtCost((today.cost || 0) + live.reduce((s, o) => s + (o.run.cost || 0), 0), live.every(o => o.run.cost_exact)));
    set('time', fmtTime((today.ms || 0) + live.reduce((s, o) => s + o.elapsed(), 0)));
    el.querySelector('.stat-live').classList.toggle('is-on', live.length > 0);
  }

  function renderRecent() {
    if (!visible) return;
    if (!recent.length) {
      recentRow.innerHTML = '<span class="recent-none">Finished replies show up here.</span>';
      return;
    }
    recentRow.innerHTML = recent.map(r => `
      <button class="recent-card st-${esc(r.status)}" data-chat="${esc(r.chat)}" type="button">
        <span class="rc-top"><i></i><b>${esc(statusWord(r.status))}</b><span>${esc(r.ended ? ago(r.ended) : '')}</span></span>
        <span class="rc-title">${esc(r.title || 'Chat')}</span>
        <span class="rc-meta">${esc(r.origin?.via === 'slack' ? `${r.origin.who} · ${r.origin.where}` : (r.project || 'VaultNotes chat'))}</span>
        <span class="rc-nums"><span>${esc(fmtTime(r.elapsed_ms))}</span><span>${esc(fmtCost(r.cost, r.cost_exact))}</span></span>
      </button>`).join('');
  }
  recentRow.addEventListener('click', (e) => {
    const card = e.target.closest('.recent-card');
    if (card) onOpenChat?.(card.dataset.chat);
  });

  function upsert(run) {
    if (!run?.chat) return;
    const mini = minis.get(run.chat);
    // A finished run we already let go of: do not bring it back.
    if (!mini && !isLive(run.status) && run.ended && Date.now() - run.ended > FADE_MS) return;
    if (visible) {
      const known = orbs.get(run.chat);
      if (known) known.update(run);
      else {
        const o = new Orb(map, run);
        orbs.set(run.chat, o);
        stageOrbs.appendChild(o.el);
      }
    }
    if (mini) mini.update(run);
    else {
      const m = new Orb(map, run, { mini: true });
      minis.set(run.chat, m);
      float.prepend(m.el);
    }
    if (!isLive(run.status)) finishRecent(run);
    layout();
  }

  function finishRecent(run) {
    if (recent.some(r => r.chat === run.chat && r.ended === run.ended)) return;
    recent = [{ ...run }, ...recent.filter(r => r.chat !== run.chat || r.ended !== run.ended)].slice(0, 12);
    today = { ...today, runs: (today.runs || 0) + 1, cost: (today.cost || 0) + (run.cost || 0), ms: (today.ms || 0) + (run.elapsed_ms || 0) };
    renderRecent();
  }

  function tickAll() {
    // Copies: a tick can drop its orb.  Asleep, `orbs` is empty.
    for (const set of [orbs, minis]) for (const o of [...set.values()]) o.tick();
    renderStats();
  }

  async function refresh() {
    let res;
    try { res = await bridge.claude_map(); } catch { return; }
    if (!res || res.error) return;
    today = res.today || today;
    recent = Array.isArray(res.recent) ? res.recent : [];
    renderRecent();
    const seen = new Set();
    for (const run of res.runs || []) {
      seen.add(run.chat);
      const mini = minis.get(run.chat);
      if (!mini && !isLive(run.status) && run.ended && Date.now() - run.ended > FADE_MS) continue;
      if (mini) mini.update(run);
      else {
        const m = new Orb(map, run, { mini: true });
        minis.set(run.chat, m);
        float.prepend(m.el);
      }
      if (!visible) continue;
      const known = orbs.get(run.chat);
      if (known) known.update(run);
      else {
        const o = new Orb(map, run);
        orbs.set(run.chat, o);
        stageOrbs.appendChild(o.el);
      }
    }
    layout();
  }

  /* Asleep: drop the dashboard's own orbs (and their figures/animations). */
  function sleep() {
    for (const o of orbs.values()) o.el.remove();
    orbs.clear();
  }

  events.on('claude_map', upsert);
  // A permission pop-up changes "working" into "needs you" without a new token.
  events.on('claude_event', (ev) => {
    if (ev?.kind === 'permission' || ev?.kind === 'permission_done') refresh();
  });

  return {
    element: el,
    floatElement: float,
    refresh,
    async show() {
      if (visible) { await refresh(); return; }
      const id = ++wakeId;
      visible = true;
      el.classList.add('is-visible', 'is-waking');
      layout();
      // Rebuild behind the "Waking up" screen; reveal after WAKE_MS.
      await Promise.all([refresh(), new Promise(r => setTimeout(r, WAKE_MS))]);
      if (id !== wakeId) return;   // left (or reopened) during the wake
      el.classList.remove('is-waking');
    },
    hide() {
      ++wakeId;
      visible = false;
      el.classList.remove('is-visible', 'is-waking');
      sleep();
      layout();
    },
    getState: summary
  };
}
