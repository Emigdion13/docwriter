/* =================================================================
   HISTORY  (frontend/src/ui/historyView.js)
   Every finished Claude reply, the same picture the Dashboard showed
   live, kept so it can be looked back at and evaluated: who asked and
   from where, how it ended, time, cost, model, tokens, context and the
   agents that worked.

   Python appends one row per finished reply (vaultnotes.claude_runs);
   `bridge.claude_runs()` reads them, newest first.  The rows hold no
   titles (they may hold PHI): Python adds each chat's title from the
   chat list, so a removed chat shows "Removed chat".
   ================================================================= */

import { bridge, events } from '../bridge.js';
import { fmtCost, fmtTime, fmtTokens, modelName, statusWord } from './mapView.js';

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const DAY = 86_400_000;
const PERIODS = [['today', 'Today'], ['7d', '7 days'], ['30d', '30 days'], ['all', 'All']];
const SOURCES = [['all', 'All'], ['slack', 'Juno (Slack)'], ['app', 'Chats']];

function since(period) {
  if (period === 'today') { const d = new Date(); d.setHours(0, 0, 0, 0); return d.getTime(); }
  if (period === '7d') return Date.now() - 7 * DAY;
  if (period === '30d') return Date.now() - 30 * DAY;
  return 0;
}

function when(ms) {
  if (!ms) return '';
  const d = new Date(ms), today = new Date();
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (d.toDateString() === today.toDateString()) return `Today ${time}`;
  if (d.toDateString() === new Date(Date.now() - DAY).toDateString()) return `Yesterday ${time}`;
  return `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${time}`;
}

const tokensIn = (t = {}) => (t.input || 0) + (t.cache_read || 0) + (t.cache_write || 0);
const ctxPct = (c = {}) => (c.window ? Math.min(100, (c.used / c.window) * 100) : 0);
const from = (r) => (r.via === 'slack' ? `${r.who || 'Someone'} · ${r.where || 'Slack'}` : (r.project || 'VaultNotes chat'));

export function createHistoryView({ onOpenChat, onStateChanged } = {}) {
  const el = document.createElement('section');
  el.className = 'ws-history';
  el.innerHTML = `
    <header class="map-head hist-head">
      <div class="map-brand">
        <span class="hist-logo" aria-hidden="true"></span>
        <div><h2>History</h2><p>Every finished reply, to look back and evaluate</p></div>
      </div>
      <div class="map-stats">
        <div class="stat"><span class="stat-v" data-k="runs">0</span><span class="stat-k">Replies</span></div>
        <div class="stat"><span class="stat-v" data-k="cost">$0.00</span><span class="stat-k">Spent</span></div>
        <div class="stat"><span class="stat-v" data-k="avg">$0.00</span><span class="stat-k">Avg / reply</span></div>
        <div class="stat"><span class="stat-v" data-k="time">0:00</span><span class="stat-k">Avg time</span></div>
        <div class="stat"><span class="stat-v" data-k="agents">0</span><span class="stat-k">Agents / reply</span></div>
      </div>
    </header>
    <div class="hist-bar">
      <div class="hist-chips" data-group="period">${PERIODS.map(([k, t]) => `<button type="button" data-v="${k}">${t}</button>`).join('')}</div>
      <div class="hist-chips" data-group="source">${SOURCES.map(([k, t]) => `<button type="button" data-v="${k}">${t}</button>`).join('')}</div>
      <input class="hist-search" type="search" placeholder="Filter by title, person, channel, project, model…" aria-label="Filter the history">
    </div>
    <div class="hist-table" role="table" aria-label="Finished replies">
      <div class="hist-row hist-th" role="row">
        <span>When</span><span>Request</span><span>Status</span><span class="num">Time</span><span class="num">Cost</span>
        <span>Model</span><span class="num">Tokens in / out</span><span class="num">Context</span><span class="num">Agents</span>
      </div>
      <div class="hist-body"></div>
    </div>`;

  const body = el.querySelector('.hist-body');
  const search = el.querySelector('.hist-search');
  let runs = [];
  let period = '7d', source = 'all', query = '';
  let open = null;          // "chat:ended" of the expanded row
  let visible = false, stale = true, timer = null;

  function pick(group, value) {
    if (group === 'period') period = value; else source = value;
    for (const b of el.querySelectorAll(`[data-group="${group}"] button`)) b.classList.toggle('on', b.dataset.v === value);
    render();
  }
  for (const box of el.querySelectorAll('.hist-chips')) {
    box.addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) pick(box.dataset.group, b.dataset.v); });
  }
  pick('period', period); pick('source', source);
  search.addEventListener('input', () => { query = search.value.trim().toLowerCase(); render(); });

  function shown() {
    const start = since(period);
    return runs.filter(r => (r.ended || 0) >= start
      && (source === 'all' || r.via === source)
      && (!query || [r.title, r.who, r.where, r.project, r.model, r.status, ...(r.agents || []).map(a => a.kind)]
        .some(v => String(v || '').toLowerCase().includes(query))));
  }

  function renderStats(rows) {
    const n = rows.length;
    const cost = rows.reduce((s, r) => s + (r.cost || 0), 0);
    const ms = rows.reduce((s, r) => s + (r.ms || 0), 0);
    const agents = rows.reduce((s, r) => s + (r.agents?.length || 0), 0);
    const exact = rows.every(r => r.exact);
    const set = (k, v) => { el.querySelector(`[data-k="${k}"]`).textContent = v; };
    set('runs', String(n));
    set('cost', fmtCost(cost, exact));
    set('avg', n ? fmtCost(cost / n, exact) : '—');
    set('time', n ? fmtTime(ms / n) : '—');
    set('agents', n ? (agents / n).toFixed(1) : '—');
    onStateChanged?.(summary());
  }

  function detail(r) {
    const t = r.tokens || {};
    const agents = (r.agents || []).length
      ? (r.agents || []).map(a => `
          <li class="${a.ok ? '' : 'bad'}"><b>${esc(a.kind || 'agent')}</b>
            <span>${esc(fmtTime(a.ms))}</span><span>${esc(a.steps)} step${a.steps === 1 ? '' : 's'}</span>
            <span>${a.ok ? 'ok' : 'failed'}</span></li>`).join('')
      : '<li class="none">No sub-agents: Claude did it alone.</li>';
    return `
      <div class="hist-detail">
        <div class="hd-col">
          <h5>Tokens</h5>
          <dl>
            <dt>Input</dt><dd>${esc(fmtTokens(t.input))}</dd>
            <dt>Cache read</dt><dd>${esc(fmtTokens(t.cache_read))}</dd>
            <dt>Cache write</dt><dd>${esc(fmtTokens(t.cache_write))}</dd>
            <dt>Output</dt><dd>${esc(fmtTokens(t.output))}</dd>
            <dt>Context</dt><dd>${esc(fmtTokens(r.context?.used))} / ${esc(fmtTokens(r.context?.window))}</dd>
            <dt>Tool calls</dt><dd>${esc(r.tools || 0)}</dd>
          </dl>
        </div>
        <div class="hd-col">
          <h5>Agents</h5>
          <ul class="hd-agents">${agents}</ul>
          <h5>Last tools</h5>
          <div class="hd-trail">${(r.trail || []).map(n => `<span class="trail-chip" title="${esc(n)}">${esc(n.split('__').pop().slice(0, 26))}</span>`).join('') || '<span class="none">—</span>'}</div>
        </div>
        <div class="hd-foot">
          <span>${esc(r.started ? new Date(r.started).toLocaleString() : '')} → ${esc(r.ended ? new Date(r.ended).toLocaleTimeString() : '')}${r.exact ? '' : ' · cost is an estimate'}</span>
          ${r.title ? `<button type="button" class="btn hd-open" data-chat="${esc(r.chat)}">Open chat</button>` : '<span class="none">The chat was removed</span>'}
        </div>
      </div>`;
  }

  function render() {
    if (!visible) { stale = true; return; }
    const rows = shown();
    renderStats(rows);
    if (!rows.length) {
      body.innerHTML = `<div class="hist-empty">${runs.length ? 'Nothing matches these filters.' : 'Finished replies are kept here from now on. Start a chat or wait for a Juno request.'}</div>`;
      return;
    }
    body.innerHTML = rows.map(r => {
      const key = `${r.chat}:${r.ended}`;
      const pct = ctxPct(r.context);
      return `
        <div class="hist-item${open === key ? ' open' : ''}" data-key="${esc(key)}">
          <button type="button" class="hist-row st-${esc(r.status)}${r.via === 'slack' ? ' via-slack' : ''}" role="row" aria-expanded="${open === key}">
            <span class="hc-when">${esc(when(r.ended))}</span>
            <span class="hc-req"><b>${esc(r.title || 'Removed chat')}</b><small>${esc(from(r))}</small></span>
            <span class="hc-st"><i></i>${esc(statusWord(r.status))}</span>
            <span class="num">${esc(fmtTime(r.ms))}</span>
            <span class="num hc-cost">${esc(fmtCost(r.cost, r.exact))}</span>
            <span>${esc(modelName(r.model))}</span>
            <span class="num">${esc(fmtTokens(tokensIn(r.tokens)))} / ${esc(fmtTokens(r.tokens?.output))}</span>
            <span class="num hc-ctx" data-ctx="${pct >= 80 ? 'hot' : pct >= 50 ? 'warm' : 'cool'}">${pct < 10 ? pct.toFixed(1) : Math.round(pct)}%</span>
            <span class="num">${esc(r.agents?.length || 0)}</span>
          </button>
          ${open === key ? detail(r) : ''}
        </div>`;
    }).join('');
  }

  body.addEventListener('click', (e) => {
    const openBtn = e.target.closest('.hd-open');
    if (openBtn) { onOpenChat?.(openBtn.dataset.chat); return; }
    const row = e.target.closest('.hist-row');
    if (!row) return;
    const key = row.parentElement.dataset.key;
    open = open === key ? null : key;
    render();
  });

  function summary() {
    const start = since('today');
    const today = runs.filter(r => (r.ended || 0) >= start);
    return { today: today.length, cost: today.reduce((s, r) => s + (r.cost || 0), 0) };
  }

  async function refresh() {
    let res;
    try { res = await bridge.claude_runs(); } catch { return; }
    if (!res || res.error) return;
    runs = Array.isArray(res.runs) ? res.runs : [];
    stale = false;
    render();
    onStateChanged?.(summary());
  }

  // A reply that just ended is a new row: read again (once, after the last word settles).
  events.on('claude_map', (run) => {
    if (!run || run.status === 'working' || run.status === 'ask') return;
    clearTimeout(timer);
    timer = setTimeout(refresh, 800);
  });

  return {
    element: el,
    refresh,
    async show() { visible = true; el.classList.add('is-visible'); if (stale) render(); await refresh(); },
    hide() { visible = false; el.classList.remove('is-visible'); },
    getState: summary
  };
}
