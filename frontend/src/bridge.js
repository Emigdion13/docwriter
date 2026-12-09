/* =================================================================
   BRIDGE API  (frontend/src/bridge.js)
   Wraps window.pywebview.api + event bus.
   Connects the frontend look to the Python engine.
   ================================================================= */

// Event bus
const listeners = new Map();

export const events = {
  on(name, handler) {
    if (!listeners.has(name)) listeners.set(name, new Set());
    listeners.get(name).add(handler);
  },
  off(name, handler) {
    if (listeners.has(name)) listeners.get(name).delete(handler);
  },
  emit(name, data) {
    if (listeners.has(name)) {
      listeners.get(name).forEach(fn => {
        try { fn(data); } catch (err) { console.error('Event listener error:', err); }
      });
    }
  }
};

// Expose event bus to window.vn for Python -> Frontend bridge events
if (typeof window !== 'undefined') {
  window.vn = {
    emit: (name, data) => events.emit(name, data)
  };
}

let pywebviewReadyPromise = null;

/**
 * Wait for pywebview to inject window.pywebview.api.
 */
export function waitForBridge(timeoutMs = 1200) {
  if (typeof window === 'undefined') return Promise.resolve(null);
  if (window.pywebview?.api) return Promise.resolve(window.pywebview.api);
  if (pywebviewReadyPromise) return pywebviewReadyPromise;

  pywebviewReadyPromise = new Promise((resolve) => {
    let done = false;
    const timer = setTimeout(() => {
      if (!done) {
        done = true;
        resolve(window.pywebview?.api || null);
      }
    }, timeoutMs);

    window.addEventListener('pywebviewready', () => {
      if (!done) {
        done = true;
        clearTimeout(timer);
        resolve(window.pywebview?.api || null);
      }
    }, { once: true });
  });

  return pywebviewReadyPromise;
}

/* Fallback mock data used ONLY when viewing frontend in a standalone browser without Python */
const mockSpaces = [
  {
    id: 'plain',
    name: 'Plain',
    kind: 'plain',
    colorVar: '--plain',
    locked: false,
    notes: [
      {
        id: 'Shopping list',
        title: 'Shopping list',
        modified: 'Today 09:12',
        body: `---\nimportant: true\ntags: [errands, home]\n---\n# Shopping list\n\n- [x] Coffee beans\n- [ ] Oat milk\n- [ ] Batteries for the [[Home lab]] sensors\n- [ ] Birthday card for Ana`
      },
      {
        id: 'Home lab',
        title: 'Home lab',
        modified: 'Yesterday',
        body: `---\ntags: [home, projects/homelab]\n---\n# Home lab\n\nIdeas for the little server shelf.\n\n| Device | Status |\n|---|---|\n| Raspberry Pi 5 | running |\n| NAS | ordering |\n| Air sensor | needs batteries |\n\nParts go on the [[Shopping list]].`
      }
    ],
    trash: []
  },
  {
    id: 'encrypted',
    name: 'Encrypted',
    kind: 'vault',
    colorVar: '--encrypted',
    locked: true,
    notes: [],
    trash: []
  },
  {
    id: 'personal',
    name: 'Personal',
    kind: 'vault',
    colorVar: '--personal',
    locked: true,
    // M10: this mock key file is passphrase protected, so the unlock dialog
    // shows its passphrase box in the browser preview too.
    key_wrapped: true,
    notes: [
      {
        id: 'Diary',
        title: 'Diary',
        modified: 'Monday',
        body: `---\ntags: [journal]\n---\n# Diary\n\nQuiet week. The router password lives in the [[Home lab]] note - Plain keeps the shared parts, this vault keeps mine.\n\nRead [[Plain:Shopping list]] for what to buy.`
      }
    ],
    trash: []
  },
  {
    id: 'ai',
    name: 'AI-Notes',
    kind: 'plain',
    colorVar: '--ai',
    locked: false,
    notes: [
      {
        id: '5d0c3f1e9a7b4c2d8e6f1a2b3c4d5e6f',
        title: 'Home lab check',
        modified: 'Today 09:40',
        body: `---\ntags: [projects/homelab]\n---\n# Home lab check\n\nThe air sensor in [[Plain:Home lab]] still needs batteries; they are already on [[Plain:Shopping list]].\n\n- [x] Read the Plain notes\n- [ ] Order the NAS\n\nMore in [[About AI-Notes]].`
      },
      {
        id: '9f8e7d6c5b4a43219f8e7d6c5b4a4321',
        title: 'About AI-Notes',
        modified: 'Today 08:30',
        body: `# About AI-Notes\n\nThis space belongs to AI helpers such as Claude. They write their findings, summaries, drafts and hand-over notes here, so Plain stays yours alone.`
      }
    ],
    trash: []
  }
];

/* Stand-in for the Python renderer, reached ONLY when this page is opened in a
   plain browser with no pywebview bridge (design review, CSS work).  Real
   rendering - Markdown, sanitising, link resolution - always happens in
   vaultnotes.render; this escapes the text and turns [[links]] into the same
   #vn-open/ and #vn-new/ addresses so the chips and their click handling can
   be seen without the desktop app. */
function mockTitles(spaceId) {
  const space = mockSpaces.find(x => x.id === spaceId);
  return space && !space.locked ? space.notes.map(n => n.title) : [];
}

/* One embedded note, in the shape vaultnotes.render produces (M10). */
function mockEmbedCard(title) {
  const space = mockSpaces.find(x => x.id === 'plain');
  const note = (space?.notes || []).find(n => n.title.toLowerCase() === String(title).toLowerCase())
    || (mockSpaces.find(x => x.locked === false)?.notes || []).find(n => n.title.toLowerCase() === String(title).toLowerCase());
  const inner = (note?.body || '').split('\n').map(line => `<p>${line}</p>`).join('');
  return `<div class="vn-embed"><span class="vn-embed-title">${title}</span><div class="vn-embed-body">${inner}</div></div>`;
}

/* Stand-in for the Python renderer, reached ONLY when this page is opened in a
   plain browser with no pywebview bridge (design review, CSS work).  Real
   rendering - Markdown, sanitising, link resolution - always happens in
   vaultnotes.render; this escapes the text and produces the same addresses the
   engine does (#vn-open/, #vn-new/, and M10's #vn-missing/, the "space/" prefix,
   the "#heading" suffix and ![[embeds]]) so the chips and their click handling
   can be seen without the desktop app. */
function mockPreview(space_id, body) {
  const titles = mockTitles(space_id).map(t => t.toLowerCase());
  const plainTitles = mockTitles('plain').map(t => t.toLowerCase());
  const escaped = String(body ?? '')
    .replace(MOCK_FRONT_MATTER, '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');

  return escaped
    .split('\n')
    .map(line => {
      const inner = line.replace(
        /(!)?\[\[([^\]|#]+)(?:#([^\]|]*))?(?:\|([^\]]*))?\]\]/g,
        (match, bang, target, heading, alias) => {
          let spaceName = '';
          let clean = String(target).trim();
          const colon = clean.indexOf(':');
          if (colon !== -1) {
            const head = clean.slice(0, colon).trim().toLowerCase();
            const rest = clean.slice(colon + 1).trim();
            // Naming a vault is refused by the engine, so the text stays as
            // written.  Only "Plain:" may ever appear.
            if (head !== 'plain' || !rest) return match;
            spaceName = 'plain';
            clean = rest;
          }
          clean = clean.replace(/\.md$/i, '');
          const list = spaceName === 'plain' ? plainTitles : titles;
          const known = list.includes(clean.toLowerCase());
          if (bang === '!' && known && !spaceName) {
            return mockEmbedCard(clean);
          }
          const label = (alias && alias.trim()) || String(target).trim();
          const path = spaceName ? `${spaceName}/${encodeURIComponent(clean)}` : encodeURIComponent(clean);
          const prefix = known ? '#vn-open/' : (spaceName ? '#vn-missing/' : '#vn-new/');
          const suffix = heading ? `#${encodeURIComponent(heading.trim())}` : '';
          const hint = known ? `Open ${clean}` : `${clean} is not written yet`;
          return `<a href="${prefix}${path}${suffix}" title="${hint}">${label}</a>`;
        }
      );
      // An embed that stands alone is a card, not a paragraph.
      return /^\s*<div class="vn-embed">.*<\/div>\s*$/.test(inner) ? inner : `<p>${inner}</p>`;
    })
    .join('');
}

/* Backup state for the standalone browser preview (M1's fake API).  The real
   app answers the same shape from Python (section 4.6 and 8.2). */
const MOCK_BACKUP = {
  connected: false,
  enabled: false,
  interval_minutes: 60,
  last_backup: null,
  has_folder: false,
  folder_name: 'VaultNotes Backup',
  running: false,
  kind: null,
  manifest_entries: 0,
  client_secret: false
};

const mockBackup = { ...MOCK_BACKUP };

/* Rough stand-ins for vaultnotes.frontmatter, for the browser preview only:
   the app itself always asks Python whether a note is important. */
const MOCK_FRONT_MATTER = /^---\n([\s\S]*?)\n---\n?/;

function mockImportant(body) {
  const block = MOCK_FRONT_MATTER.exec(body || '');
  return !!block && /^important:\s*(true|yes|on)\s*$/im.test(block[1]);
}

// The "tags: [a, b]" line only; vaultnotes.tags reads every form Obsidian writes.
function mockTags(body) {
  const block = MOCK_FRONT_MATTER.exec(body || '');
  const line = block && /^tags:\s*\[?([^\]\n]*)\]?\s*$/im.exec(block[1]);
  return line ? line[1].split(/[,\s]+/).map(t => t.trim()).filter(Boolean) : [];
}

function mockSetTags(body, tags) {
  const block = MOCK_FRONT_MATTER.exec(body || '');
  const line = tags.length ? `tags: [${tags.join(', ')}]` : '';
  if (!block) return line ? `---\n${line}\n---\n${body}` : body;
  const others = block[1].split('\n').filter(l => l.trim() && !/^tags:/i.test(l));
  const inner = [...others, ...(line ? [line] : [])];
  const rest = body.slice(block[0].length);
  return inner.length ? `---\n${inner.join('\n')}\n---\n${rest}` : rest;
}

function mockHasTags(tags, wanted) {
  const keys = tags.map(t => t.toLowerCase());
  return wanted.every(w => keys.some(k => k === w || k.startsWith(`${w}/`)));
}

function mockSetImportant(body, important) {
  if (mockImportant(body) === important) return body;
  if (important) return `---\nimportant: true\n---\n${body}`;
  return body.replace(MOCK_FRONT_MATTER, '');
}

/**
 * No Python, no network: walk the status bar through the same event sequence
 * the engine sends ("Backing up 3/12…" then backup_done), so the progress bar
 * and toasts can be checked in a plain browser.
 */
function simulateBackup(kind, stepMs = 420) {
  const total = 12;
  const word = kind === 'restore' ? 'Restoring' : 'Backing up';
  mockBackup.running = true;
  mockBackup.kind = kind;
  for (let done = 1; done <= total; done += 1) {
    setTimeout(() => {
      events.emit('backup_progress', {
        done,
        total,
        label: `${word} ${done}/${total}…`,
        kind
      });
    }, stepMs * done);
  }
  setTimeout(() => {
    mockBackup.running = false;
    mockBackup.kind = null;
    mockBackup.connected = true;
    if (kind !== 'restore') {
      mockBackup.last_backup = new Date().toISOString().slice(0, 19) + 'Z';
      mockBackup.has_folder = true;
      mockBackup.manifest_entries = total;
    }
    events.emit('backup_done', {
      ok: true,
      kind,
      uploaded: kind === 'restore' ? 0 : total,
      updated: 0,
      skipped: 0,
      failed: 0,
      restored: kind === 'restore' ? total : 0,
      last_backup: mockBackup.last_backup,
      message: kind === 'restore'
        ? `Restored ${total} files. Vaults still need their key files to open.`
        : `Uploaded ${total} new and 0 changed files.`,
      errors: []
    });
  }, stepMs * (total + 1));
}

/* Pretend shells for the browser preview only: each echoes what is typed and
   answers every command with one line, so the CMD space and its tabs can be
   reviewed without Python.  The desktop app runs real shells instead. */
const mockTerminal = {
  enabled: false,
  shell: 'cmd',
  recent: ['git status', 'npm run build'],
  favorites: ['python run.py --dev'],
  sessions: new Map() // id -> { shell, line }
};
let mockSessionSeq = 0;
const MOCK_SHELLS = [
  { id: 'cmd', name: 'CMD' },
  { id: 'powershell', name: 'PowerShell' },
  { id: 'bash', name: 'Git Bash' }
];
const MOCK_PROMPTS = { cmd: 'C:\\Users\\you>', powershell: 'PS C:\\Users\\you> ', bash: '$ ' };

/* The SQL space in a plain browser: two pretend connections and made-up
   rows, so the layout can be worked on without Python or a database. */
const mockSql = {
  enabled: false,
  connections: [
    {
      id: 'mock-dev', name: 'Dev ingest', engine: 'mssql', engineName: 'SQL Server',
      server: 'dev-sql01', database: 'Ingest', auth: 'windows', username: '',
      encrypt: true, trust_cert: true, file: '', where: 'dev-sql01 / Ingest', hasPassword: false
    },
    {
      id: 'mock-lite', name: 'scratch', engine: 'sqlite', engineName: 'SQLite',
      server: '', database: '', auth: 'windows', username: '', encrypt: true, trust_cert: false,
      file: 'C:\\Users\\you\\scratch.db', where: 'scratch.db', hasPassword: false
    }
  ],
  sessions: new Map(), // id -> { connection, running, results }
  queries: [
    { id: 'mock-q1', connection: 'mock-dev', name: 'Failed batches today', text: "-- the ones to look at first\nSELECT TOP 10 *\nFROM dbo.Batches\nWHERE status = 'Failed'" },
    { id: 'mock-q2', connection: 'mock-dev', name: 'Rows loaded by source', text: 'SELECT source, SUM(rows_loaded) AS rows_loaded\nFROM dbo.Batches\nGROUP BY source' },
    { id: 'mock-q3', connection: 'mock-lite', name: 'Everything', text: 'SELECT * FROM batches' }
  ]
};

function mockSqlQueries() {
  return mockSql.queries
    .map(q => ({
      id: q.id, connection: q.connection, name: q.name, modified: '2026-10-01T09:00:00Z', lastRun: q.lastRun || null,
      preview: q.text.split('\n').map(l => l.trim()).find(l => l && !l.startsWith('--')) || ''
    }))
    .sort((a, b) => a.name.localeCompare(b.name));
}
let mockSqlSeq = 0;

const MOCK_SQL_COLUMNS = [
  { name: 'batch_id', kind: 'number' },
  { name: 'source', kind: 'text' },
  { name: 'status', kind: 'text' },
  { name: 'rows_loaded', kind: 'number' },
  { name: 'started_at', kind: 'date' },
  { name: 'notes', kind: 'text' }
];

// Virtual tables in the browser preview: their rows are made up like the rest.
mockSql.vtables = [
  {
    name: 'failed_batches', rows: 10, columns: MOCK_SQL_COLUMNS.map(c => c.name),
    source: { connection: 'mock-dev', name: 'Dev ingest', where: 'dev-sql01 / Ingest' },
    query: 'SELECT TOP 10 *', created: '2026-10-01T09:00:00Z'
  }
];

function mockSqlRow(i) {
  const statuses = ['Loaded', 'Pending', 'Failed', 'Loaded', 'Loaded'];
  return [
    1000 + i,
    ['hl7-feed', 'csv-drop', 'fhir-pull'][i % 3],
    statuses[i % statuses.length],
    (i * 7919) % 50000,
    `2026-09-${String(1 + (i % 28)).padStart(2, '0')} 0${i % 10}:15:00`,
    i % 4 === 0 ? null : `run ${i}`
  ];
}

function mockSqlPublic() {
  return mockSql.connections.map(c => ({ ...c }));
}

function mockSqlResults(text) {
  const lower = text.toLowerCase();
  if (lower.includes('nope')) return { error: "Invalid object name 'nope'.", results: [], messages: [] };
  if (!lower.includes('select')) return { error: null, results: [], messages: ['(3 rows affected)'] };
  const total = lower.includes('top 10') ? 10 : 12345;
  const results = [{ columns: MOCK_SQL_COLUMNS, total }];
  if (lower.includes('count')) results.push({ columns: [{ name: 'n', kind: 'number' }], total: 1, single: [[total]] });
  return { error: null, results, messages: results.map(r => `(${r.total} rows)`) };
}

function mockSqlPage(result, offset, limit) {
  if (result.single) return result.single.slice(offset, offset + limit);
  const rows = [];
  for (let i = offset; i < Math.min(result.total, offset + limit); i++) rows.push(mockSqlRow(i));
  return rows;
}

/* A pretend Claude for the browser preview only: it answers every message with
   a short streamed reply, a tool row, and (when the message says "write") a
   refused write so the Allow card can be reviewed.  The desktop app runs the
   real Claude Code instead. */
const mockClaude = {
  enabled: false,
  chats: [], // { id, title, updated, running, project }
  projects: [], // { id, name, instructions, updated }
  denied: new Map() // chat id -> true while a denial is waiting
};

function mockClaudeProjects() {
  return mockClaude.projects
    .map(p => ({ ...p, chats: mockClaude.chats.filter(c => c.project === p.id).length }))
    .sort((a, b) => a.name.localeCompare(b.name));
}
let mockClaudeSeq = 0;
const mockClaudeAlways = new Set();
let mockEditorSeq = 0;
const mockClaudeChoice = {
  model: 'opus',
  effort: 'high',
  models: [
    { id: 'opus', label: 'Opus 5.5' }, { id: 'sonnet', label: 'Sonnet 5.5' },
    { id: 'haiku', label: 'Haiku 5.5' }, { id: 'fable', label: 'Fable 5.1' }
  ],
  efforts: ['low', 'medium', 'high', 'xhigh', 'max']
};

function mockClaudePublic() {
  return mockClaude.chats.map(c => ({ ...c }));
}

const mockMcp = { enabled: false, token: 'mock-token-for-the-browser-preview-only-xxxx' };

function mockMcpState() {
  const url = 'http://MY-PC.mshome.net:8765/mcp';
  return {
    enabled: mockMcp.enabled, running: mockMcp.enabled, host: mockMcp.enabled ? '172.25.240.1' : null,
    port: 8765, url, problem: null,
    command: mockMcp.enabled
      ? `claude mcp add --transport http vaultnotes ${url} --header "Authorization: Bearer ${mockMcp.token}"` : null,
    firewall: "New-NetFirewallRule -DisplayName 'VaultNotes MCP (Hyper-V VM)' -Direction Inbound -Protocol TCP " +
      "-LocalPort 8765 -InterfaceAlias 'vEthernet (Default Switch)' -Action Allow"
  };
}

/* The browser preview's Map: two made-up runs that keep working, one with a
   Slack asker; the code-tracer run ends after ~25 s to show Done and the fade. */
const mockMap = { runs: null, timer: null };
const MOCK_TOOLS = [
  ['Grep', 'pattern: RetryHandler'], ['Read', 'EpicHandler/Fhir/Client.cs'], ['Bash', 'git log origin/production'],
  ['mcp__plugin_slack_slack__slack_read_thread', '#support thread'], ['mcp__atlassian__getJiraIssue', 'DATAINGEST-1234'],
  ['Glob', '**/*.tf'], ['WebFetch', 'learn.microsoft.com'], [null, '']
];

function mockMapRun(id, title, project, origin, agents, ago) {
  return {
    chat: id, title, project, origin, status: 'working', started: Date.now() - ago, ended: null, elapsed_ms: ago,
    model: 'claude-opus-5-5', cost: 0.18, cost_exact: false,
    tokens: { input: 1200, output: 5400, cache_read: 210000, cache_write: 38000 },
    context: { used: 61000, window: 1000000 }, tool: { name: 'Grep', summary: 'pattern: RetryHandler' }, tools: 6,
    trail: ['Read', 'Grep', 'Agent', 'Agent', 'Read', 'Grep'],
    agents: agents.map((a, i) => ({ id: `${id}-a${i}`, kind: a[0], label: a[1], tool: null, steps: 1, done: false, ok: true, ms: 0 }))
  };
}

function mockMapState() {
  if (!mockMap.runs) {
    mockMap.runs = [
      mockMapRun('mock-juno', 'Why did PA 4417 not get its Epic notes?', 'Support',
        { who: 'Ana Ruiz', where: '#cs-escalations', via: 'slack' },
        [['code-tracer', 'Trace the DocumentReference filter'], ['log-analyst', 'Nightly job runs Dec 1-4'], ['db-sampler', 'Sample URMC PAs']], 95_000),
      mockMapRun('mock-you', 'Map space: live dashboard', 'Self Improvement',
        { who: 'You', where: 'VaultNotes chat', via: 'app' }, [['Explore', 'Find the sidebar code']], 41_000)
    ];
    const born = Date.now();
    mockMap.timer = setInterval(() => {
      for (const r of mockMap.runs) {
        if (r.status !== 'working') continue;
        const pick = () => MOCK_TOOLS[Math.floor(Math.random() * MOCK_TOOLS.length)];
        const [name, summary] = pick();
        r.tool = name ? { name, summary } : null;
        if (name) { r.tools += 1; r.trail = [...r.trail, name].slice(-8); }
        r.agents.forEach(a => {
          if (a.done) return;
          const [n, s] = pick();
          a.tool = n ? { name: n, summary: s } : null;
          a.steps += 1;
        });
        r.elapsed_ms = Date.now() - r.started;
        r.cost += 0.004 + Math.random() * 0.01;
        r.context.used += Math.floor(Math.random() * 9000);
        r.tokens.output += 300;
        if (r.chat === 'mock-juno' && Date.now() - born > 12_000 && !r.agents[0].done) r.agents[0].done = true;
        if (r.chat === 'mock-juno' && Date.now() - born > 25_000) {
          r.status = 'posted'; r.ended = Date.now(); r.cost_exact = true; r.tool = null;
          r.agents.forEach(a => { a.done = true; a.tool = null; });
        }
        events.emit('claude_map', JSON.parse(JSON.stringify(r)));
      }
    }, 1600);
  }
  return {
    runs: JSON.parse(JSON.stringify(mockMap.runs)),
    recent: [
      { chat: 'mock-r1', title: 'DATAINGEST-3696 — App Insights MFA fallback', project: 'Support', origin: { who: 'You', where: 'VaultNotes chat', via: 'app' }, status: 'replied', cost: 1.42, cost_exact: true, elapsed_ms: 412000, ended: Date.now() - 1_900_000, model: 'claude-opus-5-5' },
      { chat: 'mock-r2', title: 'Add provider for OFC', project: 'Support', origin: { who: 'Tim', where: '#dataingest', via: 'slack' }, status: 'posted', cost: 0.63, cost_exact: true, elapsed_ms: 188000, ended: Date.now() - 5_400_000, model: 'claude-opus-5-5' },
      { chat: 'mock-r3', title: 'Review PR 412', project: null, origin: { who: 'You', where: 'VaultNotes chat', via: 'app' }, status: 'failed', cost: 0.09, cost_exact: true, elapsed_ms: 32000, ended: Date.now() - 9_000_000, model: 'claude-sonnet-5-5' }
    ],
    today: { date: '2026-12-05', runs: 7, cost: 6.84, ms: 2_460_000 },
    now: Date.now()
  };
}

function mockClaudeReply(chatId, text, retry = false) {
  const chat = mockClaude.chats.find(c => c.id === chatId);
  const say = (kind, extra, ms) => setTimeout(() => events.emit('claude_event', { chat: chatId, kind, ...extra }), ms);
  const words = (retry
    ? 'Done. The note is written to **AI-Notes**.'
    : `You said: *${text.slice(0, 80)}*\n\nHere is what I found in your vault:\n\n- A note about **DATAINGEST-1234**\n- Two notes tagged \`review\`\n\n\`\`\`py\nprint("hello")\n\`\`\`\n`
  ).match(/\S+\s*/g);
  let t = 120;
  if (!retry && /agent/i.test(text)) {
    // Two agents: one finishes during the reply, one keeps working after it.
    const a = `a${mockClaudeSeq}x`;
    const b = `a${mockClaudeSeq}y`;
    say('tool', { id: `t${mockClaudeSeq}a`, name: 'Agent', summary: 'Spike iTextSharp LGPL fork' }, t);
    say('agent', { id: a, state: 'running', title: 'Spike iTextSharp LGPL fork', type: 'general-purpose', background: false }, t += 100);
    say('agent', { id: b, state: 'running', title: 'Spike AutoMapper MIT fork', type: 'general-purpose', background: true }, t += 100);
    const steps = ['Reading VerataShared.csproj', 'Running dotnet build', 'Finding iTextSharp usages', 'Running dotnet test'];
    steps.forEach((now, i) => {
      say('agent', { id: a, state: 'running', now, tools: i + 1, ms: (i + 1) * 900 }, t += 900);
      say('agent', { id: b, state: 'running', now: `Searching Compass (${i + 1}/4)`, tools: i * 2 + 1, ms: (i + 1) * 900 }, t += 50);
    });
    say('agent', { id: a, state: 'done', now: 'Builds clean; 197/197 tests pass', tools: 9, ms: 4200 }, t += 600);
    say('tool_result', { id: `t${mockClaudeSeq}a`, ok: true, preview: 'Builds clean; 197/197 tests pass' }, t += 50);
    // After the reply's "done": the background one is still going, then finishes.
    say('agent', { id: b, state: 'running', now: 'Running the CVE repro', tools: 11, ms: 9000 }, t + 2500);
    say('agent', { id: b, state: 'done', now: 'No crash at 30,000 levels', tools: 12, ms: 12000 }, t + 5500);
  }
  say('tool', { id: `t${mockClaudeSeq}`, name: 'Read', summary: 'plain/Shopping list.md' }, t);
  say('tool_result', { id: `t${mockClaudeSeq}`, ok: true, preview: '1\t# Shopping list\n2\t- [ ] Coffee beans' }, t += 400);
  for (const word of words) say('text', { text: word }, t += 45);
  const wantsWrite = !retry && /write/i.test(text);
  if (wantsWrite) mockClaude.denied.set(chatId, true);
  // Like Python, the chat stops "running" just before the page hears "done".
  setTimeout(() => {
    if (!chat) return;
    chat.running = false;
    chat.status = wantsWrite ? 'ask' : (!retry && /\b(post|slack|jira)\b/i.test(text) ? 'posted' : 'reply');
  }, t + 40);
  say('done', {
    ok: true, error: null, gone: false, cost: 0.01, ms: t,
    denials: wantsWrite
      ? [{ id: `d${mockClaudeSeq}`, tool: 'PowerShell', summary: 'python notes.py write ai "Note" --text "…"', exact: true }]
      : []
  }, t + 60);
}

function mockTermOut(id, data) {
  if (mockTerminal.sessions.has(id)) setTimeout(() => events.emit('terminal_output', { id, data }), 5);
}

function mockTermStop(id) {
  if (!mockTerminal.sessions.delete(id)) return;
  setTimeout(() => events.emit('terminal_exit', { id, code: null, stopped: true }), 5);
}

function mockTermLists() {
  return { recent: [...mockTerminal.recent], favorites: [...mockTerminal.favorites] };
}

function mockTermType(id, data) {
  const session = mockTerminal.sessions.get(id);
  const prompt = MOCK_PROMPTS[session.shell];
  for (const ch of data) {
    if (ch === '\r') {
      const cmd = session.line.trim();
      session.line = '';
      if (cmd === 'exit') {
        mockTerminal.sessions.delete(id);
        setTimeout(() => events.emit('terminal_exit', { id, code: 0, stopped: false }), 5);
        return;
      }
      mockTermOut(id, cmd ? `\r\n(preview) ${cmd}\r\n${prompt}` : `\r\n${prompt}`);
    } else if (ch === '\x7f') {
      if (session.line) {
        session.line = session.line.slice(0, -1);
        mockTermOut(id, '\b \b');
      }
    } else if (ch === '\x1b' || ch === '\x15') {
      session.line = '';
      mockTermOut(id, `\r\x1b[K${prompt}`);
    } else if (ch >= ' ') {
      session.line += ch;
      mockTermOut(id, ch);
    }
  }
}

export const bridge = {
  async get_state() {
    const api = await waitForBridge();
    if (api?.get_state) return await api.get_state();
    return {
      spaces: mockSpaces.map(s => ({
        id: s.id,
        name: s.name,
        kind: s.kind,
        locked: s.locked,
        colorVar: s.colorVar,
        note_count: s.notes.length,
        key_wrapped: !!s.key_wrapped
      })),
      look: { theme: 'nebula', effects: 'full', view_mode: 'split', editor_font_size: 13.5 },
      last_backup: null,
      backup: { ...MOCK_BACKUP },
      notes_root: 'Documents/VaultNotes',
      needs_setup: false
    };
  },

  async list_notes(space_id, query = '', sort = 'modified') {
    const api = await waitForBridge();
    if (api?.list_notes) return await api.list_notes(space_id, query, sort);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return [];
    let list = s.notes;
    // "#work budget": the #words are tags, the rest is searched for.
    const words = (query || '').toLowerCase().split(/\s+/).filter(Boolean);
    const wanted = words.filter(w => /^#[\p{L}\p{N}_/-]+$/u.test(w)).map(w => w.slice(1));
    const q = words.filter(w => !/^#[\p{L}\p{N}_/-]+$/u.test(w)).join(' ');
    if (q) list = list.filter(n => n.title.toLowerCase().includes(q) || n.body.toLowerCase().includes(q));
    if (wanted.length) list = list.filter(n => mockHasTags(mockTags(n.body), wanted));
    return list.map(n => ({
      id: n.id,
      title: n.title,
      snippet: n.body.replace(MOCK_FRONT_MATTER, '').slice(0, 80),
      modified: n.modified,
      link_count: 0,
      important: mockImportant(n.body),
      tags: mockTags(n.body)
    })).sort((a, b) => Number(b.important) - Number(a.important));
  },

  async open_note(space_id, note_id) {
    const api = await waitForBridge();
    if (api?.open_note) return await api.open_note(space_id, note_id);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return { error: 'locked', message: 'Vault is locked' };
    const n = s.notes.find(x => x.id === note_id || x.title === note_id);
    if (!n) return { error: 'not_found', message: 'Note not found' };
    return {
      id: n.id,
      title: n.title,
      body: n.body,
      modified: n.modified,
      important: mockImportant(n.body),
      tags: mockTags(n.body),
      backlinks: []
    };
  },

  async create_note(space_id, title = 'Untitled') {
    const api = await waitForBridge();
    if (api?.create_note) return await api.create_note(space_id, title);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return { error: 'locked', message: 'Vault is locked' };
    const newNote = {
      id: title,
      title,
      body: `# ${title}\n\n`,
      modified: 'just now',
      snippet: '',
      link_count: 0,
      backlinks: []
    };
    s.notes.unshift(newNote);
    return newNote;
  },

  async save_note(space_id, note_id, body) {
    const api = await waitForBridge();
    if (api?.save_note) return await api.save_note(space_id, note_id, body);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return { error: 'locked', message: 'Vault is locked' };
    const n = s.notes.find(x => x.id === note_id);
    if (!n) return { error: 'not_found', message: 'Note not found' };
    n.body = body;
    n.modified = 'just now';
    return { modified: n.modified, important: mockImportant(body), tags: mockTags(body) };
  },

  async set_important(space_id, note_id, important) {
    const api = await waitForBridge();
    if (api?.set_important) return await api.set_important(space_id, note_id, important);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return { error: 'locked', message: 'Vault is locked' };
    const n = s.notes.find(x => x.id === note_id);
    if (!n) return { error: 'not_found', message: 'Note not found' };
    const body = mockSetImportant(n.body, important);
    if (body !== n.body) {
      n.body = body;
      n.modified = 'just now';
    }
    return this.open_note(space_id, note_id);
  },

  async set_tags(space_id, note_id, tags) {
    const api = await waitForBridge();
    if (api?.set_tags) return await api.set_tags(space_id, note_id, tags);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return { error: 'locked', message: 'Vault is locked' };
    const n = s.notes.find(x => x.id === note_id);
    if (!n) return { error: 'not_found', message: 'Note not found' };
    const clean = [...new Map(tags.map(t => String(t).replace(/^#/, '').trim()).filter(Boolean)
      .map(t => [t.toLowerCase(), t])).values()];
    const body = mockSetTags(n.body, clean);
    if (body !== n.body) {
      n.body = body;
      n.modified = 'just now';
    }
    return this.open_note(space_id, note_id);
  },

  async rename_note(space_id, note_id, new_title, update_links = true) {
    const api = await waitForBridge();
    if (api?.rename_note) return await api.rename_note(space_id, note_id, new_title, update_links);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return { error: 'locked', message: 'Vault is locked' };
    const n = s.notes.find(x => x.id === note_id);
    if (!n) return { error: 'not_found', message: 'Note not found' };
    n.title = new_title;
    n.id = new_title;
    return { title: new_title, id: new_title, links_updated: 0 };
  },

  async count_links_to(space_id, note_id) {
    const api = await waitForBridge();
    if (api?.count_links_to) return await api.count_links_to(space_id, note_id);
    return { count: 0 };
  },

  async note_links(space_id, note_id) {
    const api = await waitForBridge();
    if (api?.note_links) return await api.note_links(space_id, note_id);
    return { backlinks: [], outgoing: [], link_count: 0 };
  },

  async delete_note(space_id, note_id) {
    const api = await waitForBridge();
    if (api?.delete_note) return await api.delete_note(space_id, note_id);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s) return { error: 'not_found', message: 'Space not found' };
    const idx = s.notes.findIndex(x => x.id === note_id);
    if (idx === -1) return { error: 'not_found', message: 'Note not found' };
    const [del] = s.notes.splice(idx, 1);
    s.trash.push(del);
    return { ok: true, deleted: { id: del.id, title: del.title, modified: del.modified } };
  },

  async restore_note(space_id, note_id) {
    const api = await waitForBridge();
    if (api?.restore_note) return await api.restore_note(space_id, note_id);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s) return { error: 'not_found', message: 'Space not found' };
    const idx = s.trash.findIndex(x => x.id === note_id);
    if (idx === -1) return { error: 'not_found', message: 'Note not in trash' };
    const [res] = s.trash.splice(idx, 1);
    s.notes.unshift(res);
    return { ok: true, note: { id: res.id, title: res.title, modified: res.modified } };
  },

  async list_trash(space_id) {
    const api = await waitForBridge();
    if (api?.list_trash) return await api.list_trash(space_id);
    const s = mockSpaces.find(x => x.id === space_id);
    return s ? s.trash.map(n => ({ id: n.id, title: n.title, modified: n.modified })) : [];
  },

  async move_note(space_id, note_id, target_space_id) {
    const api = await waitForBridge();
    if (api?.move_note) return await api.move_note(space_id, note_id, target_space_id);
    const src = mockSpaces.find(x => x.id === space_id);
    const dst = mockSpaces.find(x => x.id === target_space_id);
    if (!src || !dst) return { error: 'invalid_space', message: 'Space not found' };
    if (space_id === target_space_id) return { error: 'same_space', message: 'The note is already in that space' };
    if (src.locked || dst.locked) return { error: 'locked', message: 'Unlock the vault first' };
    const idx = src.notes.findIndex(x => x.id === note_id);
    if (idx === -1) return { error: 'not_found', message: 'Note not found' };
    const [moved] = src.notes.splice(idx, 1);
    dst.notes.unshift(moved);
    return { new_id: moved.id, title: moved.title, broken_links: 0 };
  },

  async import_notes(space_id) {
    const api = await waitForBridge();
    if (api?.import_notes) return await api.import_notes(space_id);
    return { error: 'import_unavailable', message: 'Import is available in the desktop app.' };
  },

  async export_note(space_id, note_id) {
    const api = await waitForBridge();
    if (api?.export_note) return await api.export_note(space_id, note_id);
    return { error: 'export_unavailable', message: 'Export is available in the desktop app.' };
  },

  async purge_note(space_id, note_id) {
    const api = await waitForBridge();
    if (api?.purge_note) return await api.purge_note(space_id, note_id);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s) return { error: 'not_found', message: 'Space not found' };
    const idx = s.trash.findIndex(x => x.id === note_id);
    if (idx === -1) return { error: 'not_found', message: 'Note not in trash' };
    const [gone] = s.trash.splice(idx, 1);
    return { ok: true, title: gone.title };
  },

  async empty_trash(space_id) {
    const api = await waitForBridge();
    if (api?.empty_trash) return await api.empty_trash(space_id);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s) return { error: 'not_found', message: 'Space not found' };
    const purged = s.trash.length;
    s.trash = [];
    return { ok: true, purged };
  },

  async render_preview(space_id, body) {
    const api = await waitForBridge();
    if (api?.render_preview) return await api.render_preview(space_id, body);
    return mockPreview(space_id, body);
  },

  /* Flip the index-th checklist item of a note's text.  The engine counts items
     the way the preview does; the browser stand-in only skips code fences. */
  async toggle_task(space_id, body, index) {
    const api = await waitForBridge();
    if (api?.toggle_task) return await api.toggle_task(space_id, body, index);
    const lines = String(body ?? '').split('\n');
    let fenced = false;
    let seen = -1;
    for (let i = 0; i < lines.length; i++) {
      if (/^\s*(```|~~~)/.test(lines[i])) { fenced = !fenced; continue; }
      const m = !fenced && /^((?:\s*>)*\s*(?:[-*+]|\d+[.)])\s+\[)([ xX])(\]\s)/.exec(lines[i]);
      if (!m || ++seen !== index) continue;
      lines[i] = lines[i].slice(0, m[1].length) + (m[2] === ' ' ? 'x' : ' ') + lines[i].slice(m[1].length + 1);
      return { ok: true, body: lines.join('\n') };
    }
    return { error: 'not_found', message: 'That checklist item is no longer in the note.' };
  },

  /* Resolve a clicked [[link]] title into a note (M10).  The engine does the
     matching, so case, ".md" and a #heading behave exactly as in the preview. */
  async open_note_by_title(space_id, title, heading = '') {
    const api = await waitForBridge();
    if (api?.open_note_by_title) return await api.open_note_by_title(space_id, title, heading);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s) return { error: 'invalid_space', message: 'Space not found' };
    if (s.locked) return { error: 'locked', message: `Unlock ${s.name} first.` };
    const wanted = String(title ?? '').trim().toLowerCase().replace(/\.md$/i, '');
    const match = s.notes.find(n => String(n.title).trim().toLowerCase() === wanted);
    if (!match) return { error: 'not_found', message: `No note named “${title}” in ${s.name}.` };
    const found = { ok: true, space_id, note_id: match.id, title: match.title };
    if (heading) found.heading = heading;
    return found;
  },

  /* Nodes and edges for the graph view (M10).  Without the desktop app the
     edges are read straight from the mock notes' bodies. */
  async get_graph(space_id) {
    const api = await waitForBridge();
    if (api?.get_graph) return await api.get_graph(space_id);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return { space_id, nodes: [], edges: [], locked: true };
    const nodes = s.notes.map(n => ({ id: n.id, title: n.title, links: 0 }));
    const byTitle = new Map(nodes.map(n => [String(n.title).toLowerCase(), n.id]));
    const edges = [];
    for (const note of s.notes) {
      const pattern = /(!)?\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]/g;
      let match = pattern.exec(String(note.body ?? ''));
      while (match !== null) {
        const clean = String(match[2]).trim().replace(/\.md$/i, '');
        const target = byTitle.get(clean.toLowerCase());
        edges.push({
          from: note.id,
          to: target ?? null,
          title: clean,
          resolved: target != null
        });
        nodes.forEach(n => { if (n.id === note.id) n.links += 1; });
        match = pattern.exec(String(note.body ?? ''));
      }
    }
    return { space_id, nodes, edges, locked: false };
  },

  async list_tags(space_id) {
    const api = await waitForBridge();
    if (api?.list_tags) return await api.list_tags(space_id);
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s || s.locked) return [];
    const counts = new Map();
    s.notes.forEach(n => mockTags(n.body).forEach(tag => {
      const row = counts.get(tag.toLowerCase()) || { tag, count: 0 };
      row.count += 1;
      counts.set(tag.toLowerCase(), row);
    }));
    return [...counts.values()].sort((a, b) => b.count - a.count || a.tag.localeCompare(b.tag));
  },

  async list_titles(space_id) {
    const api = await waitForBridge();
    if (api?.list_titles) return await api.list_titles(space_id);
    const s = mockSpaces.find(x => x.id === space_id);
    return s && !s.locked ? s.notes.map(n => n.title) : [];
  },

  async choose_key_file(space_id) {
    const api = await waitForBridge();
    if (api?.choose_key_file) return await api.choose_key_file(space_id);
    return { error: 'key_not_found', message: 'The native file picker is available in the desktop app.' };
  },

  /* A passphrase wraps the new key file (section 4.5, M10); empty keeps the
     plain form where the file itself is the secret. */
  async create_vault(space_id, passphrase = '') {
    const api = await waitForBridge();
    if (api?.create_vault) return await api.create_vault(space_id, null, passphrase || '');
    return { error: 'setup_unavailable', message: 'Vault setup is available in the desktop app.' };
  },

  async choose_notes_folder() {
    const api = await waitForBridge();
    if (api?.choose_notes_folder) return await api.choose_notes_folder();
    return { error: 'setup_unavailable', message: 'Folder selection is available in the desktop app.' };
  },

  async initialize_vaults(passphrases = null) {
    const api = await waitForBridge();
    if (api?.initialize_vaults) return await api.initialize_vaults(null, passphrases || null);
    return { error: 'setup_unavailable', message: 'Vault setup is available in the desktop app.' };
  },

  async unlock_vault(space_id, passphrase = '') {
    const api = await waitForBridge();
    if (api?.unlock_vault) return await api.unlock_vault(space_id, passphrase || '');
    const s = mockSpaces.find(x => x.id === space_id);
    if (!s) return { error: 'invalid_space', message: 'Space not found' };
    // The browser preview keeps the Personal key file wrapped (M10), so the
    // passphrase step can be tried out without the desktop app.
    if (s.key_wrapped && !String(passphrase ?? '').trim()) {
      return { error: 'passphrase_required', message: 'This key file is protected. Enter its passphrase to unlock.' };
    }
    s.locked = false;
    return { ok: true, count: s.notes.length, locks_at: Date.now() + 600000 };
  },

  async lock_vault(space_id) {
    const api = await waitForBridge();
    if (api?.lock_vault) return await api.lock_vault(space_id);
    events.emit('vault_locked', { space_id });
    return { ok: true };
  },

  async lock_all() {
    const api = await waitForBridge();
    if (api?.lock_all) return await api.lock_all();
    events.emit('vault_locked', { space_ids: ['encrypted', 'personal'] });
    return { ok: true, locked_spaces: ['encrypted', 'personal'] };
  },

  async touch() {
    const api = await waitForBridge();
    if (api?.touch) return await api.touch();
    return { locks_at: Date.now() + 600000 };
  },

  async open_external(url) {
    const api = await waitForBridge();
    if (api?.open_external) return await api.open_external(url);
    if (typeof window !== 'undefined') window.open(url, '_blank');
    return { ok: true };
  },

  async get_settings() {
    const api = await waitForBridge();
    if (api?.get_settings) return await api.get_settings();
    return {
      notes_root: 'Documents/VaultNotes',
      vaults: [],
      autolock_minutes: 10,
      look: { theme: 'nebula', effects: 'full', view_mode: 'split', editor_font_size: 13.5 },
      backup: { enabled: false, interval_minutes: 60, drive_folder_id: null, last_backup: null }
    };
  },

  /** Tells Python the page has saved everything and the window may close. */
  async ready_to_close() {
    const api = await waitForBridge();
    if (api?.ready_to_close) return await api.ready_to_close();
    return { ok: true };
  },

  async update_settings(changes) {
    const api = await waitForBridge();
    if (api?.update_settings) return await api.update_settings(changes);
    return { ok: true, ...changes };
  },

  async backup_now() {
    const api = await waitForBridge();
    if (api?.backup_now) return await api.backup_now();
    simulateBackup('backup');
    return { ok: true, started: true, folder: mockBackup.folder_name };
  },

  async choose_client_secret() {
    const api = await waitForBridge();
    if (api?.choose_client_secret) return await api.choose_client_secret();
    // The desktop app picks the file in a native dialog; the preview pretends.
    mockBackup.client_secret = true;
    return { ok: true, backup: { ...mockBackup } };
  },

  async connect_drive() {
    const api = await waitForBridge();
    if (api?.connect_drive) return await api.connect_drive();
    // The desktop app opens the browser sign-in itself; here the preview just
    // flips to "connected" so the Drive UI can be reviewed.
    mockBackup.connected = true;
    mockBackup.client_secret = true;
    return { ok: true, connected: true, folder: mockBackup.folder_name };
  },

  async disconnect_drive() {
    const api = await waitForBridge();
    if (api?.disconnect_drive) return await api.disconnect_drive();
    mockBackup.connected = false;
    mockBackup.enabled = false;
    return { ok: true, connected: false };
  },

  /* Python picks the folder itself (security rule 12f): no path from here. */
  async restore_from_drive() {
    const api = await waitForBridge();
    if (api?.restore_from_drive) return await api.restore_from_drive();
    simulateBackup('restore');
    return { ok: true, started: true };
  },

  async prune_drive_backup() {
    const api = await waitForBridge();
    if (api?.prune_drive_backup) return await api.prune_drive_backup();
    return { ok: true, removed: 0 };
  },

  /* ---- The CMD space.  Python picks the program for a shell id; the page
     never sends a path or a command line. ---- */
  async terminal_state() {
    const api = await waitForBridge();
    if (api?.terminal_state) return await api.terminal_state();
    return {
      enabled: mockTerminal.enabled,
      shells: MOCK_SHELLS,
      shell: mockTerminal.shell,
      running: [...mockTerminal.sessions].map(([id, s]) => ({ id, shell: s.shell })),
      ...mockTermLists()
    };
  },

  /** Python asks in a native Windows dialog before the shell is allowed. */
  async terminal_enable() {
    const api = await waitForBridge();
    if (api?.terminal_enable) return await api.terminal_enable();
    mockTerminal.enabled = true;
    return { ok: true, enabled: true };
  },

  async terminal_disable() {
    const api = await waitForBridge();
    if (api?.terminal_disable) return await api.terminal_disable();
    mockTerminal.enabled = false;
    for (const id of [...mockTerminal.sessions.keys()]) mockTermStop(id);
    return { ok: true, enabled: false };
  },

  async terminal_start(shell_id, cols = 80, rows = 24) {
    const api = await waitForBridge();
    if (api?.terminal_start) return await api.terminal_start(shell_id, cols, rows);
    if (!mockTerminal.enabled) return { error: 'terminal_off', message: 'The CMD space is off. Turn it on first.' };
    if (mockTerminal.sessions.size >= 8) return { error: 'too_many', message: 'Up to 8 shells can be open at once. Close a tab first.' };
    const shell = MOCK_SHELLS.find(s => s.id === shell_id) || MOCK_SHELLS[0];
    const id = `mock-${++mockSessionSeq}`;
    mockTerminal.shell = shell.id;
    mockTerminal.sessions.set(id, { shell: shell.id, line: '' });
    mockTermOut(id, `Browser preview: a pretend ${shell.name} (shell ${mockSessionSeq}). The app runs the real one.\r\n\r\n${MOCK_PROMPTS[shell.id]}`);
    return { ok: true, id, shell: shell.id, name: shell.name };
  },

  async terminal_write(session_id, data) {
    const api = await waitForBridge();
    if (api?.terminal_write) return await api.terminal_write(session_id, data);
    if (!mockTerminal.sessions.has(session_id)) return { error: 'not_running', message: 'That shell is not running any more.' };
    mockTermType(session_id, data);
    return { ok: true };
  },

  async terminal_resize(session_id, cols, rows) {
    const api = await waitForBridge();
    if (api?.terminal_resize) return await api.terminal_resize(session_id, cols, rows);
    return { ok: true };
  },

  /** Ends one tab's shell, or every shell when no id is given. */
  async terminal_stop(session_id = null) {
    const api = await waitForBridge();
    if (api?.terminal_stop) return await api.terminal_stop(session_id);
    for (const id of session_id == null ? [...mockTerminal.sessions.keys()] : [session_id]) mockTermStop(id);
    return { ok: true };
  },

  async terminal_remember(command) {
    const api = await waitForBridge();
    if (api?.terminal_remember) return await api.terminal_remember(command);
    const text = typeof command === 'string' && !/^\s/.test(command) ? command.trimEnd() : '';
    if (text) mockTerminal.recent = [text, ...mockTerminal.recent.filter(c => c !== text)].slice(0, 50);
    return { ok: true, saved: !!text, ...mockTermLists() };
  },

  async terminal_set_favorite(command, favorite) {
    const api = await waitForBridge();
    if (api?.terminal_set_favorite) return await api.terminal_set_favorite(command, favorite);
    const text = String(command).trimEnd();
    mockTerminal.favorites = favorite
      ? [...mockTerminal.favorites.filter(c => c !== text), text]
      : mockTerminal.favorites.filter(c => c !== text);
    return { ok: true, ...mockTermLists() };
  },

  async terminal_forget(command) {
    const api = await waitForBridge();
    if (api?.terminal_forget) return await api.terminal_forget(command);
    mockTerminal.recent = mockTerminal.recent.filter(c => c !== command);
    return { ok: true, ...mockTermLists() };
  },

  async terminal_clear_recent() {
    const api = await waitForBridge();
    if (api?.terminal_clear_recent) return await api.terminal_clear_recent();
    mockTerminal.recent = [];
    return { ok: true, ...mockTermLists() };
  },

  /* ---- The Claude space.  Python runs Claude Code and names every argument
     itself; the page sends only a chat id and the text typed.  A reply arrives
     as claude_event events: text, tool, tool_result and, last, done. ---- */
  async claude_state() {
    const api = await waitForBridge();
    if (api?.claude_state) return await api.claude_state();
    return {
      enabled: mockClaude.enabled,
      available: true,
      folder: 'C:\\Users\\you\\Desktop\\VaultNotes',
      chats: mockClaude.enabled ? mockClaudePublic() : [],
      projects: mockClaude.enabled ? mockClaudeProjects() : [],
      choice: { ...mockClaudeChoice }
    };
  },

  /** The model and effort for the next messages; Python checks both against its lists. */
  async claude_set_choice(model, effort) {
    const api = await waitForBridge();
    if (api?.claude_set_choice) return await api.claude_set_choice(model, effort);
    if (!mockClaudeChoice.models.some(m => m.id === model) || !mockClaudeChoice.efforts.includes(effort)) {
      return { error: 'invalid_input', message: 'Pick a model and effort from the list.' };
    }
    Object.assign(mockClaudeChoice, { model, effort });
    return { ok: true, choice: { ...mockClaudeChoice } };
  },

  /** Python asks in a native Windows dialog before Claude is allowed. */
  async claude_enable() {
    const api = await waitForBridge();
    if (api?.claude_enable) return await api.claude_enable();
    mockClaude.enabled = true;
    return { ok: true, enabled: true };
  },

  async claude_disable() {
    const api = await waitForBridge();
    if (api?.claude_disable) return await api.claude_disable();
    mockClaude.enabled = false;
    return { ok: true, enabled: false };
  },

  /** chat_id null starts a new chat (in project_id, if given); the reply follows as events. */
  async claude_send(chat_id, text, project_id = null) {
    const api = await waitForBridge();
    if (api?.claude_send) return await api.claude_send(chat_id, text, project_id);
    if (!mockClaude.enabled) return { error: 'claude_off', message: 'The Claude space is off. Turn it on first.' };
    let chat = mockClaude.chats.find(c => c.id === chat_id);
    if (chat_id && !chat) return { error: 'not_found', message: 'That chat is not in the list any more.' };
    if (chat?.running) return { error: 'busy', message: 'Claude is still replying in this chat.' };
    if (!chat && project_id && !mockClaude.projects.some(p => p.id === project_id)) {
      return { error: 'not_found', message: 'That project is not in the list any more.' };
    }
    if (!chat) {
      chat = { id: `mock${++mockClaudeSeq}`.padEnd(32, '0'), title: String(text).split('\n')[0].slice(0, 60), updated: new Date().toISOString(), running: false, project: project_id || null };
      mockClaude.chats.unshift(chat);
    }
    chat.running = true;
    chat.status = 'working';
    chat.updated = new Date().toISOString();
    mockClaudeReply(chat.id, String(text));
    return { ok: true, chat: { ...chat } };
  },

  /* ---- The VM server: VaultNotes as an MCP server on the Hyper-V Default
     Switch.  Python finds the address, makes the token and asks Windows. ---- */
  async mcp_state() {
    const api = await waitForBridge();
    if (api?.mcp_state) return await api.mcp_state();
    return mockMcpState();
  },

  async mcp_enable() {
    const api = await waitForBridge();
    if (api?.mcp_enable) return await api.mcp_enable();
    mockMcp.enabled = true;
    return { ok: true, ...mockMcpState() };
  },

  async mcp_disable() {
    const api = await waitForBridge();
    if (api?.mcp_disable) return await api.mcp_disable();
    mockMcp.enabled = false;
    return { ok: true, ...mockMcpState() };
  },

  async mcp_renew_token() {
    const api = await waitForBridge();
    if (api?.mcp_renew_token) return await api.mcp_renew_token();
    mockMcp.token = Math.random().toString(36).slice(2).padEnd(43, 'x');
    return { ok: true, ...mockMcpState() };
  },

  async claude_stop(chat_id) {
    const api = await waitForBridge();
    if (api?.claude_stop) return await api.claude_stop(chat_id);
    return { ok: true };
  },

  /** End a chat's Claude Code process: the reply and every agent running in it stop. */
  async claude_end(chat_id) {
    const api = await waitForBridge();
    if (api?.claude_end) return await api.claude_end(chat_id);
    return { ok: true };
  },

  /** A message typed while Claude replies; it gets it at its next step (queue_delivered),
      or as the next message when the reply ends (queue_sent). */
  async claude_queue(chat_id, text) {
    const api = await waitForBridge();
    if (api?.claude_queue) return await api.claude_queue(chat_id, text);
    const chat = mockClaude.chats.find(c => c.id === chat_id);
    if (!chat?.running) return { error: 'not_running', message: 'Claude is not replying any more. Send it as a message.' };
    const id = `${Date.now()}000000-${Math.random().toString(16).slice(2, 10).padEnd(8, '0')}`;
    setTimeout(() => events.emit('claude_event', { chat: chat_id, kind: 'queue_delivered', ids: [id] }), 800);
    return { ok: true, id };
  },

  /** Take back a queued message Claude has not seen yet. */
  async claude_unqueue(chat_id, queue_id) {
    const api = await waitForBridge();
    if (api?.claude_unqueue) return await api.claude_unqueue(chat_id, queue_id);
    return { error: 'delivered', message: 'Claude already has that message.' };
  },

  /** scope "exact": only that use; "tool": every use of the tool in this chat. */
  async claude_allow(chat_id, ids, scope) {
    const api = await waitForBridge();
    if (api?.claude_allow) return await api.claude_allow(chat_id, ids, scope);
    const chat = mockClaude.chats.find(c => c.id === chat_id);
    if (!chat) return { error: 'not_found', message: 'That chat is not in the list any more.' };
    chat.running = true;
    chat.status = 'working';
    mockClaudeReply(chat.id, '', true);
    return { ok: true, chat: { ...chat } };
  },

  /** Answer a permission pop-up while Claude waits: "once", "always" (saved for every
      later chat), "wide" (a folder or command prefix, saved for every later chat),
      "chat" (the tool, this chat only) or "deny" (note goes to Claude). */
  async claude_permission(chat_id, ask_id, choice, note = null) {
    const api = await waitForBridge();
    if (api?.claude_permission) return await api.claude_permission(chat_id, ask_id, choice, note);
    if (choice === 'always') mockClaudeAlways.add(`Edit(C:/mock/${ask_id}.md)`);
    if (choice === 'wide') mockClaudeAlways.add('Edit(C:/mock/**)');
    events.emit('claude_event', { chat: chat_id, kind: 'permission_done', ids: [ask_id], choice });
    return { ok: true };
  },

  /** Permission pop-ups nobody answered in time, newest first. */
  async claude_missed() {
    const api = await waitForBridge();
    if (api?.claude_missed) return await api.claude_missed();
    return { ok: true, missed: [] };
  },

  /** "allow": allow a missed question in its chat and ask Claude to redo it; "dismiss": drop it. */
  async claude_missed_answer(ask_id, choice) {
    const api = await waitForBridge();
    if (api?.claude_missed_answer) return await api.claude_missed_answer(ask_id, choice);
    return { error: 'not_found', message: 'That question is not in the list any more.' };
  },

  /** The saved "Always allow" rules. */
  async claude_always() {
    const api = await waitForBridge();
    if (api?.claude_always) return await api.claude_always();
    return { ok: true, rules: [...mockClaudeAlways].sort() };
  },

  async claude_always_remove(rule) {
    const api = await waitForBridge();
    if (api?.claude_always_remove) return await api.claude_always_remove(rule);
    if (!mockClaudeAlways.delete(rule)) return { error: 'not_found', message: 'That rule is not saved any more.' };
    return { ok: true, rules: [...mockClaudeAlways].sort() };
  },

  async claude_history(chat_id) {
    const api = await waitForBridge();
    if (api?.claude_history) return await api.claude_history(chat_id);
    return { ok: true, events: [] };
  },

  /** A picture pasted in the composer (a data: URL); returns the file path the message names. */
  async claude_paste_image(data) {
    const api = await waitForBridge();
    if (api?.claude_paste_image) return await api.claude_paste_image(data);
    if (!/^data:image\/(png|jpeg|gif|webp);base64,/.test(String(data))) {
      return { error: 'invalid_input', message: 'Only PNG, JPEG, GIF and WebP pictures can be pasted.' };
    }
    return { ok: true, path: `C:\\Users\\you\\AppData\\Local\\VaultNotes\\claude-paste\\paste-mock-${Date.now()}.png` };
  },

  /** The Map space: running replies, recent ones and today's totals.  Live
      changes arrive as claude_map events. */
  async claude_map() {
    const api = await waitForBridge();
    if (api?.claude_map) return await api.claude_map();
    return mockMapState();
  },

  /** The History space: every finished reply kept on this PC, newest first
      (numbers only; each title is looked up from the chat list). */
  async claude_runs() {
    const api = await waitForBridge();
    if (api?.claude_runs) return await api.claude_runs();
    return { ok: true, runs: mockRuns() };
  },

  /** project_id null creates a project; otherwise its name and instructions change. */
  async claude_project_save(project_id, name, instructions) {
    const api = await waitForBridge();
    if (api?.claude_project_save) return await api.claude_project_save(project_id, name, instructions);
    const clean = String(name || '').trim().slice(0, 60);
    if (!clean) return { error: 'invalid_input', message: 'Give the project a name.' };
    let project = mockClaude.projects.find(p => p.id === project_id);
    if (project_id && !project) return { error: 'not_found', message: 'That project is not in the list any more.' };
    if (!project) {
      project = { id: `proj${++mockClaudeSeq}`.padEnd(32, '0') };
      mockClaude.projects.push(project);
    }
    Object.assign(project, { name: clean, instructions: String(instructions || '').trim(), updated: new Date().toISOString() });
    return { ok: true, project: { ...project }, projects: mockClaudeProjects() };
  },

  /** Its chats stay, as ordinary chats. */
  async claude_project_delete(project_id) {
    const api = await waitForBridge();
    if (api?.claude_project_delete) return await api.claude_project_delete(project_id);
    if (!mockClaude.projects.some(p => p.id === project_id)) return { error: 'not_found', message: 'That project is not in the list any more.' };
    mockClaude.projects = mockClaude.projects.filter(p => p.id !== project_id);
    for (const c of mockClaude.chats) if (c.project === project_id) c.project = null;
    return { ok: true, projects: mockClaudeProjects(), chats: mockClaudePublic() };
  },

  /** The chat was opened after its reply ended: it stops waiting for the user. */
  async claude_seen(chat_id) {
    const api = await waitForBridge();
    if (api?.claude_seen) return await api.claude_seen(chat_id);
    const chat = mockClaude.chats.find(c => c.id === chat_id);
    if (!chat) return { error: 'not_found', message: 'That chat is not in the list any more.' };
    const changed = chat.status === 'reply';
    if (changed) chat.status = 'idle';
    return { ok: true, changed, chats: mockClaudePublic() };
  },

  async claude_project_clear(project_id) {
    const api = await waitForBridge();
    if (api?.claude_project_clear) return await api.claude_project_clear(project_id);
    const done = c => c.project === project_id && !c.running && ['idle', 'posted', 'reply'].includes(c.status);
    const removed = mockClaude.chats.filter(done).length;
    mockClaude.chats = mockClaude.chats.filter(c => !done(c));
    return { ok: true, removed, chats: mockClaudePublic() };
  },

  async claude_forget(chat_id) {
    const api = await waitForBridge();
    if (api?.claude_forget) return await api.claude_forget(chat_id);
    mockClaude.chats = mockClaude.chats.filter(c => c.id !== chat_id);
    return { ok: true, chats: mockClaudePublic() };
  },

  /* ---- The Editor space.  Python opens and saves files through native
     dialogs and hands back an opaque id per file; the page never sends a
     path.  Unsaved text stays here, in memory. ---- */
  async editor_open() {
    const api = await waitForBridge();
    if (api?.editor_open) return await api.editor_open();
    const id = `mockfile${++mockEditorSeq}`.padEnd(32, '0');
    return {
      ok: true, failed: [],
      files: [{ id, name: 'example.json', path: 'C:\\Users\\you\\example.json', encoding: 'utf-8', eol: 'CRLF',
        text: '{\n  "name": "VaultNotes",\n  "spaces": ["Plain", "AI-Notes"],\n  "editor": true\n}\n' }]
    };
  },

  async editor_save(file_id, text, eol, encoding) {
    const api = await waitForBridge();
    if (api?.editor_save) return await api.editor_save(file_id, text, eol, encoding);
    return { ok: true, file: { id: file_id, name: 'example.json', path: 'C:\\Users\\you\\example.json', encoding, eol } };
  },

  async editor_save_as(file_id, text, eol, encoding, name) {
    const api = await waitForBridge();
    if (api?.editor_save_as) return await api.editor_save_as(file_id, text, eol, encoding, name);
    const id = file_id || `mockfile${++mockEditorSeq}`.padEnd(32, '0');
    return { ok: true, file: { id, name: name || 'new.txt', path: `C:\\Users\\you\\${name || 'new.txt'}`, encoding, eol } };
  },

  /** Open a file linked in a Claude reply, by the link's token (never a path). */
  async editor_open_chat_file(token) {
    const api = await waitForBridge();
    if (api?.editor_open_chat_file) return await api.editor_open_chat_file(token);
    return { error: 'unavailable', message: 'Opening files needs the desktop app.' };
  },

  async editor_close(file_id) {
    const api = await waitForBridge();
    if (api?.editor_close) return await api.editor_close(file_id);
    return { ok: true };
  },

  /** A reply's Markdown as HTML (no note links, no embeds); the page sanitizes it. */
  async render_chat(body) {
    const api = await waitForBridge();
    if (api?.render_chat) return await api.render_chat(body);
    const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    return String(body ?? '').split(/\n{2,}/).map(block => {
      if (block.startsWith('```')) return `<pre class="code"><span class="lang">py</span><code>${esc(block.replace(/^```\w*\n?|```\s*$/g, ''))}</code></pre>`;
      const lines = block.split('\n');
      const inline = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\*(.+?)\*/g, '<em>$1</em>').replace(/`(.+?)`/g, '<code>$1</code>');
      if (lines.every(l => l.startsWith('- '))) return `<ul>${lines.map(l => `<li>${inline(l.slice(2))}</li>`).join('')}</ul>`;
      return `<p>${inline(block)}</p>`;
    }).join('');
  },
  /* ---- The SQL space.  Python opens the connections and runs the SQL; a
     run answers at once and its result arrives as a sql_done event.  The
     page never sends a file path: SQLite files are picked in a native dialog.
     ---- */
  async sql_state() {
    const api = await waitForBridge();
    if (api?.sql_state) return await api.sql_state();
    return {
      enabled: mockSql.enabled,
      driver: 'ODBC Driver 18 for SQL Server',
      connections: mockSql.enabled ? mockSqlPublic() : [],
      queries: mockSql.enabled ? mockSqlQueries() : [],
      vtables: mockSql.enabled ? mockSql.vtables.map(t => ({ ...t })) : [],
      sessions: []
    };
  },

  /** Python asks in a native Windows dialog before the SQL space is allowed. */
  async sql_enable() {
    const api = await waitForBridge();
    if (api?.sql_enable) return await api.sql_enable();
    mockSql.enabled = true;
    return { ok: true, enabled: true };
  },

  async sql_disable() {
    const api = await waitForBridge();
    if (api?.sql_disable) return await api.sql_disable();
    mockSql.enabled = false;
    mockSql.sessions.clear();
    return { ok: true, enabled: false };
  },

  /** Adds a connection, or changes the one named by connection.id.  An empty password keeps the saved one. */
  async sql_save_connection(connection, password = null) {
    const api = await waitForBridge();
    if (api?.sql_save_connection) return await api.sql_save_connection(connection, password);
    const where = connection.server + (connection.database ? ` / ${connection.database}` : '');
    const old = mockSql.connections.find(c => c.id === connection.id);
    const saved = {
      ...(old || {}), ...connection, id: old?.id || `mock-${++mockSqlSeq}`, engineName: 'SQL Server', where,
      hasPassword: connection.auth === 'sql' && Boolean(password || old?.hasPassword)
    };
    mockSql.connections = [...mockSql.connections.filter(c => c.id !== saved.id), saved];
    return { ok: true, connection: { ...saved }, connections: mockSqlPublic() };
  },

  /** Picks a SQLite file in the native dialog and saves a connection to it. */
  async sql_add_sqlite() {
    const api = await waitForBridge();
    if (api?.sql_add_sqlite) return await api.sql_add_sqlite();
    const saved = {
      id: `mock-${++mockSqlSeq}`, name: 'picked', engine: 'sqlite', engineName: 'SQLite', server: '', database: '',
      auth: 'windows', username: '', encrypt: true, trust_cert: false, file: 'C:\\data\\picked.db', where: 'picked.db', hasPassword: false
    };
    mockSql.connections.push(saved);
    return { ok: true, connection: { ...saved }, connections: mockSqlPublic() };
  },

  async sql_choose_sqlite_file(connection_id) {
    const api = await waitForBridge();
    if (api?.sql_choose_sqlite_file) return await api.sql_choose_sqlite_file(connection_id);
    return { error: 'cancelled', message: 'No file was chosen.' };
  },

  async sql_delete_connection(connection_id) {
    const api = await waitForBridge();
    if (api?.sql_delete_connection) return await api.sql_delete_connection(connection_id);
    mockSql.connections = mockSql.connections.filter(c => c.id !== connection_id);
    mockSql.queries = mockSql.queries.filter(q => q.connection !== connection_id);
    return { ok: true, connections: mockSqlPublic(), queries: mockSqlQueries() };
  },

  /** Saves SQL on a connection: new, or query.id changed (another connection moves it). */
  async sql_save_query(query) {
    const api = await waitForBridge();
    if (api?.sql_save_query) return await api.sql_save_query(query);
    if (!String(query?.name || '').trim()) return { error: 'invalid_input', message: 'Name is required.' };
    if (!String(query?.text || '').trim()) return { error: 'empty', message: 'There is no SQL to save.' };
    const old = mockSql.queries.find(q => q.id === query.id);
    const saved = { ...(old || {}), id: old?.id || `mock-q${++mockSqlSeq}`, connection: query.connection, name: query.name.trim(), text: query.text };
    mockSql.queries = [...mockSql.queries.filter(q => q.id !== saved.id), saved];
    return { ok: true, query: { ...mockSqlQueries().find(q => q.id === saved.id), text: saved.text }, queries: mockSqlQueries() };
  },

  async sql_get_query(query_id) {
    const api = await waitForBridge();
    if (api?.sql_get_query) return await api.sql_get_query(query_id);
    const found = mockSql.queries.find(q => q.id === query_id);
    if (!found) return { error: 'not_found', message: 'That saved query does not exist any more.' };
    return { ok: true, query: { ...mockSqlQueries().find(q => q.id === query_id), text: found.text } };
  },

  async sql_delete_query(query_id) {
    const api = await waitForBridge();
    if (api?.sql_delete_query) return await api.sql_delete_query(query_id);
    mockSql.queries = mockSql.queries.filter(q => q.id !== query_id);
    return { ok: true, queries: mockSqlQueries() };
  },

  async sql_test_connection(connection, password = null) {
    const api = await waitForBridge();
    if (api?.sql_test_connection) return await api.sql_test_connection(connection, password);
    await new Promise(r => setTimeout(r, 400));
    return { ok: true, elapsedMs: 400 };
  },

  /** Connects a new query tab; slow servers make this take a few seconds. */
  async sql_open(connection_id) {
    const api = await waitForBridge();
    if (api?.sql_open) return await api.sql_open(connection_id);
    const connection = connection_id === 'vt'
      ? { id: 'vt', name: 'Virtual tables', engine: 'sqlite', engineName: 'SQLite', where: 'vt.db' }
      : mockSql.connections.find(c => c.id === connection_id);
    if (!connection) return { error: 'not_found', message: 'That connection does not exist any more.' };
    await new Promise(r => setTimeout(r, 250));
    const id = `mock-session-${++mockSqlSeq}`;
    mockSql.sessions.set(id, { connection, running: null, results: [] });
    return { ok: true, id, connection: { ...connection }, name: connection.name, engine: connection.engine, running: false };
  },

  /** query_id: the saved query the tab shows, so its "last run" moves forward. */
  async sql_run(session_id, text, query_id = null) {
    const api = await waitForBridge();
    if (api?.sql_run) return await api.sql_run(session_id, text, query_id);
    const savedQuery = mockSql.queries.find(q => q.id === query_id);
    if (savedQuery) savedQuery.lastRun = new Date().toISOString();

    const session = mockSql.sessions.get(session_id);
    if (!session) return { error: 'not_open', message: 'That query tab is not connected any more.' };
    if (!String(text).trim()) return { error: 'empty', message: 'There is no SQL to run.' };
    session.lastText = String(text);
    const run = `mock-run-${++mockSqlSeq}`;
    session.running = run;
    const outcome = mockSqlResults(String(text));
    setTimeout(() => events.emit('sql_progress', { session: session_id, run, rows: 4000 }), 300);
    session.timer = setTimeout(() => {
      session.running = null;
      session.results = outcome.results;
      events.emit('sql_done', {
        session: session_id, run, ok: !outcome.error, cancelled: false, error: outcome.error,
        messages: outcome.messages, elapsedMs: 640,
        results: outcome.results.map(r => ({ columns: r.columns, total: r.total, rows: mockSqlPage(r, 0, 200) }))
      });
    }, 700);
    return { ok: true, run, batches: 1 };
  },

  /** Table and column names of a tab's database, for the editor's autocomplete. */
  async sql_schema(session_id) {
    const api = await waitForBridge();
    if (api?.sql_schema) return await api.sql_schema(session_id);
    if (!mockSql.sessions.has(session_id)) return { error: 'not_open', message: 'That query tab is not connected any more.' };
    return {
      ok: true,
      truncated: false,
      tables: [
        { schema: 'dbo', name: 'Orders', columns: ['OrderId', 'CustomerId', 'Total', 'CreatedAt'] },
        { schema: 'dbo', name: 'Customers', columns: ['CustomerId', 'Name', 'Email'] }
      ]
    };
  },

  async sql_cancel(session_id) {
    const api = await waitForBridge();
    if (api?.sql_cancel) return await api.sql_cancel(session_id);
    const session = mockSql.sessions.get(session_id);
    if (!session?.running) return { ok: true, cancelled: false };
    clearTimeout(session.timer);
    const run = session.running;
    session.running = null;
    session.results = [];
    setTimeout(() => events.emit('sql_done', {
      session: session_id, run, ok: false, cancelled: true, error: null, messages: [], elapsedMs: 120, results: []
    }), 50);
    return { ok: true, cancelled: true };
  },

  async sql_rows(session_id, result_index, offset = 0, limit = 200) {
    const api = await waitForBridge();
    if (api?.sql_rows) return await api.sql_rows(session_id, result_index, offset, limit);
    const result = mockSql.sessions.get(session_id)?.results[result_index];
    if (!result) return { error: 'not_found', message: 'That result is gone. Run the query again.' };
    await new Promise(r => setTimeout(r, 60));
    return { ok: true, offset, total: result.total, rows: mockSqlPage(result, offset, limit) };
  },

  /** A whole result as tab-separated text, header first. */
  async sql_copy(session_id, result_index) {
    const api = await waitForBridge();
    if (api?.sql_copy) return await api.sql_copy(session_id, result_index);
    const result = mockSql.sessions.get(session_id)?.results[result_index];
    if (!result) return { error: 'not_found', message: 'That result is gone. Run the query again.' };
    const lines = [result.columns.map(c => c.name).join('\t')];
    for (const row of mockSqlPage(result, 0, result.total)) lines.push(row.map(v => (v == null ? 'NULL' : v)).join('\t'));
    return { ok: true, text: lines.join('\r\n') };
  },

  /** Shares one result with AI helpers, once the user confirmed a PHI review. */
  async sql_share_result(session_id, result_index, confirmed = false) {
    const api = await waitForBridge();
    if (api?.sql_share_result) return await api.sql_share_result(session_id, result_index, confirmed);
    const result = mockSql.sessions.get(session_id)?.results[result_index];
    if (!result) return { error: 'not_found', message: 'That result is gone. Run the query again.' };
    if (confirmed !== true) return { error: 'not_confirmed', message: 'Review the result for PHI and confirm before sharing it.' };
    return {
      ok: true, result: result_index, rows: Math.min(result.total, 1000), total: result.total,
      truncated: result.total > 1000, expiresInSeconds: 1800
    };
  },

  /** Takes a tab's shared result back. */
  async sql_unshare_result(session_id) {
    const api = await waitForBridge();
    if (api?.sql_unshare_result) return await api.sql_unshare_result(session_id);
    return { ok: true };
  },

  /* ---- Virtual tables: results copied into vt.db, queried in SQL - VT ---- */
  async sql_vt_list() {
    const api = await waitForBridge();
    if (api?.sql_vt_list) return await api.sql_vt_list();
    return { ok: true, tables: mockSql.vtables.map(t => ({ ...t })) };
  },

  /** Keeps one result of a tab's last run as a virtual table; replace overwrites one of that name. */
  async sql_save_vt(session_id, result_index, name, replace = false) {
    const api = await waitForBridge();
    if (api?.sql_save_vt) return await api.sql_save_vt(session_id, result_index, name, replace);
    const session = mockSql.sessions.get(session_id);
    const result = session?.results[result_index];
    if (!result) return { error: 'not_found', message: 'That result is gone. Run the query again.' };
    if (!/^[A-Za-z_][A-Za-z0-9_]{0,62}$/.test(name)) return { error: 'invalid_input', message: 'Letters, digits and _ only.' };
    const existing = mockSql.vtables.find(t => t.name.toLowerCase() === name.toLowerCase());
    if (existing && !replace) return { error: 'exists', message: `A virtual table named ${existing.name} already exists.` };
    const table = {
      name, rows: result.total, columns: result.columns.map(c => c.name),
      source: { connection: session.connection.id, name: session.connection.name, where: session.connection.where },
      query: (session.lastText || '').split('\n')[0], created: new Date().toISOString()
    };
    mockSql.vtables = [...mockSql.vtables.filter(t => t !== existing), table].sort((a, b) => a.name.localeCompare(b.name));
    return { ok: true, table: { name, rows: table.rows, columns: table.columns }, tables: mockSql.vtables.map(t => ({ ...t })) };
  },

  /** Copies a virtual table into a tab's connection: #name (SQL Server) or temp.name (SQLite). */
  async sql_push_vt(session_id, name) {
    const api = await waitForBridge();
    if (api?.sql_push_vt) return await api.sql_push_vt(session_id, name);
    const session = mockSql.sessions.get(session_id);
    if (!session) return { error: 'not_open', message: 'That query tab is not connected any more.' };
    const table = mockSql.vtables.find(t => t.name.toLowerCase() === String(name).toLowerCase());
    if (!table) return { error: 'not_found', message: 'That virtual table does not exist any more.' };
    setTimeout(() => events.emit('sql_push_progress', { session: session_id, table: table.name, rows: Math.ceil(table.rows / 2) }), 150);
    await new Promise(r => setTimeout(r, 500));
    const target = session.connection.engine === 'sqlite' ? `temp.${table.name}` : `#${table.name}`;
    return { ok: true, target, rows: table.rows, table: table.name, columns: table.columns.map(c => ({ name: c, type: 'NVARCHAR(50)' })), elapsedMs: 500 };
  },

  async sql_rename_vt(name, new_name) {
    const api = await waitForBridge();
    if (api?.sql_rename_vt) return await api.sql_rename_vt(name, new_name);
    if (mockSql.vtables.some(t => t.name.toLowerCase() === new_name.toLowerCase() && t.name !== name)) {
      return { error: 'exists', message: `A virtual table named ${new_name} already exists.` };
    }
    mockSql.vtables = mockSql.vtables.map(t => (t.name === name ? { ...t, name: new_name } : t));
    return { ok: true, tables: mockSql.vtables.map(t => ({ ...t })) };
  },

  async sql_delete_vt(name) {
    const api = await waitForBridge();
    if (api?.sql_delete_vt) return await api.sql_delete_vt(name);
    mockSql.vtables = mockSql.vtables.filter(t => t.name !== name);
    return { ok: true, tables: mockSql.vtables.map(t => ({ ...t })) };
  },

  /** Closes one tab's connection, or every one when no id is given. */
  async sql_close(session_id = null) {
    const api = await waitForBridge();
    if (api?.sql_close) return await api.sql_close(session_id);
    if (session_id == null) mockSql.sessions.clear();
    else mockSql.sessions.delete(session_id);
    return { ok: true };
  },
};

/* Sample History rows for the browser preview (no Python). */
function mockRuns() {
  const now = Date.now(), H = 3_600_000;
  const row = (i, hoursAgo, o) => ({
    chat: `mock-run-${i}`, project: 'Support', via: 'app', who: '', where: '', status: 'replied',
    started: now - hoursAgo * H - (o.ms || 60_000), ended: now - hoursAgo * H, ms: 60_000,
    model: 'claude-opus-5-5', cost: 0.5, exact: true,
    tokens: { input: 40, output: 6_000, cache_read: 900_000, cache_write: 60_000 },
    context: { used: 80_000, window: 1_000_000 }, tools: 12, trail: ['Read', 'Grep', 'Bash'], agents: [],
    title: `Sample reply ${i}`, ...o
  });
  return [
    row(1, 0.3, { via: 'slack', who: 'Pat Example', where: '#product-dataingest', status: 'posted', title: 'Juno · Pat Example in #product-dataingest',
      ms: 14 * 60_000, cost: 3.96, tools: 61, trail: ['Agent', 'mcp__plugin_slack_slack__slack_read_thread', 'Bash', 'Agent', 'mcp__plugin_slack_slack__slack_send_message'],
      agents: [{ kind: 'code-tracer', ok: true, ms: 320_000, steps: 22 }, { kind: 'db-sampler', ok: true, ms: 280_000, steps: 15 }, { kind: 'post-auditor', ok: true, ms: 90_000, steps: 6 }] }),
    row(2, 2, { ms: 3 * 60_000, cost: 0.31, project: 'Self Improvement' }),
    row(3, 5, { via: 'slack', who: 'Ana Ruiz', where: '#support', status: 'failed', cost: 1.01, ms: 8 * 60_000, title: null }),
    row(4, 30, { cost: 0.08, ms: 40_000, project: null, exact: false }),
    row(5, 80, { status: 'stopped', cost: 0.22, ms: 2 * 60_000 })
  ];
}
