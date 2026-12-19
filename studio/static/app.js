/* ============================================================================
   OpenWallet Test Studio -- front end
   ----------------------------------------------------------------------------
   Deliberately dependency-free: no framework, no build step, no node_modules.
   Open the file, read it top to bottom, change it. That is the whole point.
   ========================================================================== */

const $  = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  cases: [],
  meta: null,
  selected: new Set(),
  filters: { search: '', module: '', priority: '', status: '', tag: '' },
  quick: 'all',
  editing: null,      // folder name when editing, null when creating
  detail: null,       // folder name currently open in the detail modal
  expanded: new Set(),// folders showing their scenario list inline
  run: null,          // active run object
  socket: null,
};

/* ------------------------------------------------------------------ helpers */

const esc = (s) => String(s ?? '').replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  let data = null;
  try { data = await res.json(); } catch { /* some endpoints return text */ }
  if (!res.ok) {
    const err = new Error((data && (data.error || data.detail)) || `${res.status} ${res.statusText}`);
    err.payload = data;
    err.status = res.status;
    throw err;
  }
  return data;
}

let toastTimer;
function toast(message, kind = '') {
  const el = $('#toast');
  el.textContent = message;
  el.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, 4200);
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const pad2 = (n) => String(n).padStart(2, '0');

/* Format an epoch-seconds timestamp as "06 Sep 2026, 21:04:04".
 *
 * This used to be `new Date(ts * 1000).toLocaleString()`, which renders in whatever locale
 * the browser happens to use. On a US-locale browser that produces "9/6/2026, 9:04:04 PM"
 * -- which reads as 9 June to anyone who writes dates day-first, so the date looked wrong.
 * It also disagreed with report.html, which prints "%d %b %Y, %H:%M:%S".
 *
 * A written-out month cannot be misread, and this now matches the report exactly. */
function fmtTime(ts) {
  if (!ts) return '--';
  const d = new Date(ts * 1000);
  if (Number.isNaN(d.getTime())) return '--';
  return `${pad2(d.getDate())} ${MONTHS[d.getMonth()]} ${d.getFullYear()}, `
       + `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/* Durations, matching framework/reporting/html_report.py::_fmt_duration exactly.
 *
 * Three bugs are avoided here, and all three came from rounding the parts separately:
 *   119.6  -> "1m 60s"   because minutes floored to 1 while the remainder rounded to 60
 *   3599.7 -> "59m 60s"  same cause
 *   59.96  -> "60.0s"    the "< 60" branch was chosen on the raw value, then toFixed(1)
 *                        rounded it up to 60 anyway
 * Rounding to whole seconds ONCE and then choosing the branch removes all of them. */
function fmtDur(s) {
  if (s == null) return '--';
  const total = Math.round(s);
  if (total < 60) return `${s.toFixed(1)}s`;
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const sec = total % 60;
  return h ? `${h}h ${m}m ${sec}s` : `${m}m ${sec}s`;
}

/* ------------------------------------------------------------- navigation */

const VIEW_META = {
  cases:      ['Test Cases',  'Author, organise and run your OpenWallet scenarios'],
  run:        ['Live Run',    'Watch pytest drive Chrome in real time'],
  reports:    ['Reports',     'Every run, with full evidence'],
  guardrails: ['Guardrails',  'The safety contract applied to every prompt'],
  help:       ['How to use',  'The loop: create, generate, run, report'],
};

function showView(name) {
  $$('.view').forEach((v) => { v.hidden = v.id !== `view-${name}`; });
  $$('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === name));
  const [title, lede] = VIEW_META[name] || ['', ''];
  $('#viewTitle').textContent = title;
  $('#viewLede').textContent = lede;
  $('#btnNew').style.display = name === 'cases' ? '' : 'none';
  if (name === 'reports') loadReports();
  if (name === 'guardrails') loadSystemPrompt();
}

/* ------------------------------------------------------------------- meta */

async function loadMeta() {
  state.meta = await api('/api/meta');
  const env = state.meta.environment;
  $('#envName').textContent = env.env;
  $('#envName').title = env.env;
  $('#envTarget').textContent = env.base_url.replace(/^https?:\/\//, '');
  $('#envTarget').title = env.base_url;
  $('#envBrowser').textContent = env.browser + (env.headless ? ' (headless)' : '');
  $('#envCreds').textContent = env.credentials_configured ? (env.user || 'signed in') : 'Sign in';
  $('#envCreds').style.color = env.credentials_configured ? 'var(--green-500)' : 'var(--red-400)';

  const moduleOptions = state.meta.modules.map((m) => `<option>${esc(m)}</option>`).join('');
  $('#eModule').innerHTML = moduleOptions;
  $('#fModule').innerHTML = '<option value="">All modules</option>' + moduleOptions;

  if (!env.credentials_configured) {
    toast('Sign in to the Merchant Portal (Login, bottom left) before running tests', 'err');
  }
}

/* -------------------------------------------------------------- test cases */

async function loadCases() {
  const data = await api('/api/testcases');
  state.cases = data.testcases;
  state.cases.forEach((c) => { c.status = normaliseStatus(c); });
  $('#navCountCases').textContent = data.count;

  // The tag list is derived from the data, not hardcoded: new tags appear in the filter
  // automatically as soon as a test case uses one.
  const tags = [...new Set(state.cases.flatMap((c) => c.tags || []))].sort();
  const current = $('#fTag').value;
  $('#fTag').innerHTML = '<option value="">All tags</option>'
    + tags.map((t) => `<option${t === current ? ' selected' : ''}>${esc(t)}</option>`).join('');

  renderStats();
  renderQuickChips();
  renderCases();
}

/* The five states a test case can be in, and how each is worded and coloured.
 *
 * "known-defect" earns its own state rather than being lumped in with failures. Those
 * tests carry @pytest.mark.bug_guard and fail ON PURPOSE, to pin a defect the product has
 * not fixed yet. Showing four of them as "broken" makes a healthy suite look like a
 * disaster, and buries the failures that actually need attention. */
/* The five states a case can be in, and the words used for them EVERYWHERE -- the chip,
 * the filter pill, the badge on the row and the sentence in the empty state. They used to
 * drift: the chip said "Needs a look" while the pill for the same filter said "Failing",
 * which reads as two different filters.
 *
 * "Never run" became "Not run yet" because it was being read as "this never runs". It
 * means the case is written and runnable and no run has covered it yet -- which, nine
 * times out of ten, is because it was only just added. */
const STATUS_META = {
  'passing':      { label: 'Passing',       cls: 'ok',    icon: 'fa-circle-check',
                    hint: 'Passed on the most recent run that covered it' },
  'failing':      { label: 'Needs a look',  cls: 'bad',   icon: 'fa-circle-xmark',
                    hint: 'Failed and was not expected to' },
  'known-defect': { label: 'Known defect',  cls: 'known', icon: 'fa-triangle-exclamation',
                    hint: 'Fails on purpose. It pins a product bug that is not fixed yet, '
                        + 'and turns green by itself once it is' },
  'never-run':    { label: 'Not run yet',   cls: 'neu',   icon: 'fa-circle-minus',
                    hint: 'Written and runnable, but no run has covered it yet — '
                        + 'usually just added' },
  'not-covered':  { label: 'Not covered yet', cls: 'gap', icon: 'fa-circle-half-stroke',
                    hint: 'Fails on purpose, and the gap is OURS rather than the '
                        + 'product’s — the check is written down and not '
                        + 'finished. Turns green when we finish it, not when the product '
                        + 'changes' },
  'no-code':      { label: 'Awaiting code', cls: 'warn',  icon: 'fa-pen-ruler',
                    hint: 'Described here, but the test itself has not been written' },
};
const statusMeta = (s) => STATUS_META[s] || { label: s || 'unknown', cls: 'neu', icon: 'fa-circle' };

/* Statuses written by older versions, before status was derived from the reports. Mapping
 * them keeps the screen sensible if the browser is refreshed against a server that has not
 * been restarted yet -- otherwise every filter would read zero and look broken. */
const LEGACY_STATUS = {
  generated: 'never-run',
  draft: 'no-code',
  broken: 'failing',
};
function normaliseStatus(c) {
  if (!c.has_code) return 'no-code';
  if (STATUS_META[c.status]) return c.status;
  return LEGACY_STATUS[c.status] || 'never-run';
}

/* Quick views are shortcuts that SET the dropdown filters, not a second filter running
 * alongside them. That is deliberate: when a chip and a dropdown can each hide rows
 * independently, an empty list has two possible causes and the screen looks broken. This
 * way the dropdowns always show exactly why you are seeing what you are seeing. */
/* The quick views, in three rows that each answer ONE question.
 *
 * They used to be a single row of nine chips mixing four unrelated questions -- which
 * portal, what state, what priority, what kind -- so "Partner portal" sat between
 * "Merchant portal" and "Failing" as though the three were alternatives. They are not:
 * you can want the failing checks IN the partner portal, and the flat row gave no way to
 * see that, let alone ask for it.
 *
 * Grouped, each row is a dimension and the rows combine. Portal narrows WHERE, status
 * narrows HOW IT WENT, and the two together are the question somebody actually has. */
const QUICK_GROUPS = [
  {
    key: 'portal',
    label: 'Portal',
    hint: 'Two different products behind the same URL',
    views: [
      { key: 'all',      label: 'Both portals',    sets: { portal: '' },
        hint: 'Everything, merchant and partner' },
      { key: 'merchant', label: 'Merchant portal', sets: { portal: 'merchant' },
        hint: 'Transactions, stores, payouts, users — the merchant product' },
      { key: 'partner',  label: 'Partner portal',  sets: { portal: 'partner' },
        hint: 'Merchants, commissions, company profile — the partner product' },
    ],
  },
  {
    key: 'status',
    label: 'Last result',
    hint: 'What happened the last time each case ran',
    views: [
      // Words and explanations come from STATUS_META, so a chip and the filter pill it
      // produces can never describe the same filter differently.
      ...['passing', 'failing', 'known-defect', 'not-covered', 'never-run',
          'no-code'].map((status) => ({
        key: status,
        label: STATUS_META[status].label,
        hint: STATUS_META[status].hint,
        sets: { status },
      })),
    ],
  },
  {
    key: 'kind',
    label: 'Kind',
    hint: 'What sort of check it is',
    views: [
      { key: 'p1',       label: 'P1 only',      sets: { priority: 'P1' },
        hint: 'The highest priority cases' },
      { key: 'smoke',    label: 'Smoke',        sets: { tag: 'smoke' },
        hint: 'The quick confidence set' },
      { key: 'mutating', label: 'Changes data', sets: { tag: 'mutating' },
        hint: 'These CREATE or CHANGE something in the environment. UAT is shared' },
    ],
  },
];

/* Flattened, because everything downstream works a chip at a time. */
const QUICK_VIEWS = QUICK_GROUPS.flatMap((g) => g.views);

/* Which portal a case belongs to.
 *
 * Derived from the module rather than stored on the case, because it is not an extra fact
 * somebody has to remember to set -- the Partner module IS the partner portal, and a case
 * filed anywhere else is a merchant one. One place to change if a third portal ever turns
 * up, and no case can be mislabelled by forgetting a field. */
function portalOf(c) {
  return (c.module || '').toLowerCase() === 'partner' ? 'partner' : 'merchant';
}

const EMPTY_FILTERS = { search: '', module: '', priority: '', status: '', tag: '',
                        portal: '' };

/* Does a case pass every filter EXCEPT the named one? Used to count what each chip would
 * show if you clicked it, so a chip never promises rows it cannot deliver. */
function matches(c, filters, skip) {
  const f = filters;
  if (skip !== 'module'   && f.module   && c.module !== f.module) return false;
  if (skip !== 'priority' && f.priority && c.priority !== f.priority) return false;
  if (skip !== 'status'   && f.status   && c.status !== f.status) return false;
  if (skip !== 'tag'      && f.tag      && !(c.tags || []).includes(f.tag)) return false;
  if (skip !== 'portal'   && f.portal   && portalOf(c) !== f.portal) return false;

  const term = (f.search || '').trim().toLowerCase();
  if (!term) return true;
  // Every word must appear somewhere, so "store refund" narrows rather than widens.
  // The scenario titles are searched too: somebody looking for "select all" is looking for
  // a check, and it is named inside two cases whose own titles never mention it.
  const hay = [c.id, c.name, c.description, c.prompt, c.module, c.priority,
               (c.tags || []).join(' '),
               (c.scenarios || []).map((s) => `${s.title} ${s.summary}`).join(' '),
              ].join(' ').toLowerCase();
  return term.split(/\s+/).every((word) => hay.includes(word));
}

function visibleCases() {
  return state.cases.filter((c) => matches(c, state.filters, null));
}

/* activeQuick() lived here. It answered "which ONE chip is on", which stopped being a
 * sensible question once the chips became three independent dimensions -- a portal AND a
 * status can both be on at once, and that combination is the useful one. activeInGroup(),
 * below renderQuickChips, answers it per group instead. */

/* How many individual checks the suite contains, as opposed to how many test cases.
 *
 * A case here is a feature area and almost all of them hold several scenarios -- TC_037
 * holds eight. Showing only the case count understated the coverage three-fold, and that
 * understated figure is the one people quoted. Both numbers are shown, because each alone
 * misleads: 42 cases sounds thin, 85 checks sounds unstructured, together they are right. */
function scenarioTotal(cases) {
  return cases.reduce((n, c) => n + (c.scenario_count || 0), 0);
}

function renderStats() {
  const c = state.cases;
  const byStatus = (s) => c.filter((x) => x.status === s).length;
  const checks = scenarioTotal(c);
  const cards = [
    { k: 'Test cases',    v: c.length,                  cls: '',      set: {},
      note: 'feature areas' },
    { k: 'Checks',        v: checks,                    cls: '',      set: {},
      note: 'scenarios inside them' },
    { k: STATUS_META['passing'].label,      v: byStatus('passing'),
      cls: 'ok',    set: { status: 'passing' } },
    { k: STATUS_META['failing'].label,      v: byStatus('failing'),
      cls: 'bad',   set: { status: 'failing' }, note: 'not expected to fail' },
    { k: STATUS_META['known-defect'].label + 's', v: byStatus('known-defect'),
      cls: 'known', set: { status: 'known-defect' }, note: 'fail on purpose' },
    { k: STATUS_META['never-run'].label,    v: byStatus('never-run'),
      cls: 'neu',   set: { status: 'never-run' }, note: 'no run has covered them' },
    { k: 'Modules',       v: new Set(c.map((x) => x.module)).size, cls: '', set: {} },
  ];
  // The Partner portal only earns a card once there is something in it. On a suite with
  // no partner cases this would be a card reading 0 that filters to an empty list, which
  // is worse than not being there.
  const partnerCases = c.filter((x) => portalOf(x) === 'partner');
  if (partnerCases.length) {
    cards.push({
      k: 'Partner portal', v: partnerCases.length, cls: 'portal',
      set: { portal: 'partner' },
      note: `${scenarioTotal(partnerCases)} checks`,
    });
  }
  $('#stats').innerHTML = cards.map((s, i) =>
    `<button class="stat ${s.cls}" data-card="${i}" title="Filter by ${esc(s.k)}">
       <div class="k">${esc(s.k)}</div>
       <div class="v">${s.v}</div>
       ${s.note ? `<div class="n">${esc(s.note)}</div>` : ''}
     </button>`
  ).join('');

  $$('#stats .stat').forEach((btn) => btn.addEventListener('click', () => {
    const card = cards[Number(btn.dataset.card)];
    applyFilters({ ...EMPTY_FILTERS, ...card.set });
  }));
}

/* Render the quick-view chips, each carrying the number of cases it would show. A chip
 * that would show nothing is disabled rather than hidden: keeping it in place means the
 * row does not reflow as results change, and "Failing 0" is genuinely good news worth
 * seeing. */
/* Which chip in a group is currently on, if any. */
function activeInGroup(group) {
  const f = state.filters;
  // The widest chip in a group ("Both portals") wins only when none of the narrower ones
  // does, so selecting Partner does not light up Both as well.
  const narrow = group.views.filter((v) => Object.values(v.sets).some(Boolean));
  for (const view of narrow) {
    if (Object.entries(view.sets).every(([k, v]) => f[k] === v)) return view.key;
  }
  const wide = group.views.find((v) => !Object.values(v.sets).some(Boolean));
  if (wide && narrow.every((v) => !Object.entries(v.sets).every(([k, x]) => f[k] === x))) {
    return wide.key;
  }
  return '';
}

function renderQuickChips() {
  const html = QUICK_GROUPS.map((group) => {
    const active = activeInGroup(group);
    const chips = group.views.map((q) => {
      // Count exactly what clicking this chip would show. A chip changes ONE dimension
      // and leaves the others alone, so the probe has to do the same -- a count computed
      // against filters the click would discard is a number that never appears.
      const probe = { ...state.filters, ...q.sets };
      const n = state.cases.filter((c) => matches(c, probe, null)).length;
      const empty = n === 0 && Object.values(q.sets).some(Boolean);
      const cls = ['chip-btn', active === q.key ? 'active' : '', empty ? 'zero' : ''];
      return `<button class="${cls.filter(Boolean).join(' ')}" data-quick="${esc(q.key)}"
                ${empty ? 'disabled' : ''} aria-pressed="${active === q.key}"
                ${empty ? 'title="Nothing matches this right now"' : ''}>
                ${esc(q.label)}<span class="chip-n">${n}</span></button>`;
    }).join('');
    return `<div class="chip-group">
        <span class="chip-group-label" title="${esc(group.hint)}">${esc(group.label)}</span>
        <div class="chip-row">${chips}</div>
      </div>`;
  }).join('');

  // One explanation line, in a fixed place, instead of a tooltip per chip.
  //
  // The browser's own tooltip appears under the cursor, which on the middle row means on
  // top of the row below it -- so finding out what a chip meant hid the chips you were
  // comparing it against. Here it is always in the same place, it never covers anything,
  // and it reads without having to hover at all.
  $('#quickChips').innerHTML = html + `<div class="chip-hint" id="chipHint"></div>`;

  const hint = $('#chipHint');
  const settled = () => {
    const on = QUICK_VIEWS.filter(
      (q) => Object.values(q.sets).some(Boolean)
        && Object.entries(q.sets).every(([k, v]) => state.filters[k] === v));
    hint.textContent = on.length
      ? on.map((q) => q.hint || q.label).join('  ·  ')
      : 'Pick a portal, a result or a kind. They combine — a portal and a result together '
        + 'answers "what needs looking at in the partner portal?".';
    hint.classList.toggle('muted', on.length === 0);
  };
  settled();

  $$('#quickChips .chip-btn').forEach((btn) => {
    const q = QUICK_VIEWS.find((x) => x.key === btn.dataset.quick);
    if (!q) return;
    const show = () => {
      hint.textContent = q.hint || q.label;
      hint.classList.remove('muted');
    };
    btn.addEventListener('mouseenter', show);
    btn.addEventListener('focus', show);
    btn.addEventListener('mouseleave', settled);
    btn.addEventListener('blur', settled);
    btn.addEventListener('click', () => {
      // Each chip changes only its own dimension. Clicking "Partner portal" used to clear
      // the status too, so you could not ask for the failing checks in one portal -- which
      // is the first thing anybody wants.
      const already = Object.entries(q.sets).every(([k, v]) => state.filters[k] === v);
      const cleared = Object.fromEntries(Object.keys(q.sets).map((k) => [k, '']));
      applyFilters({ ...state.filters, ...(already ? cleared : q.sets) });
    });
  });
}

/* The single path through which filters change: update state, sync every control to it,
 * then redraw. Nothing else writes state.filters. */
function applyFilters(next) {
  state.filters = { ...EMPTY_FILTERS, ...next };
  const f = state.filters;
  $('#fSearch').value = f.search;
  $('#fModule').value = f.module;
  $('#fPriority').value = f.priority;
  $('#fStatus').value = f.status;
  $('#fTag').value = f.tag;
  // The portal has no dropdown of its own -- it is set by the quick chips -- so
  // there is no control to sync, only the pill and the description above.
  $('#fSearchClear').hidden = !f.search;
  renderQuickChips();
  renderCases();
}

/* Module collapse state survives a reload -- with 500 cases, having every group spring
 * back open on every refresh would make the page unusable. */
function collapsedModules() {
  try { return new Set(JSON.parse(localStorage.getItem('p10_collapsed') || '[]')); }
  catch { return new Set(); }
}
function saveCollapsed(set) {
  try { localStorage.setItem('p10_collapsed', JSON.stringify([...set])); } catch {}
}

function highlight(text, term) {
  const safe = esc(text || '');
  if (!term) return safe;
  // Escape regex metacharacters so a search for "product/service" cannot blow up.
  const words = term.trim().split(/\s+/).filter((w) => w.length > 1)
                    .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (!words.length) return safe;
  return safe.replace(new RegExp(`(${words.join('|')})`, 'gi'), '<span class="hit">$1</span>');
}

function caseRow(c, term) {
  const checked = state.selected.has(c.folder) ? 'checked' : '';
  const sel = state.selected.has(c.folder) ? 'selected' : '';
  const tags = (c.tags || []).filter((t) => t !== c.priority).slice(0, 3)
    .map((t) => `<span class="tag">${esc(t)}</span>`).join('');
  const m = statusMeta(c.status);
  const when = c.last_run_at ? `Last run ${c.last_run_at}` : 'Not run yet';
  // Which engines this case can actually be run by, read from disk on the server. Shown so
  // the migration's progress is visible at a glance, and so it is obvious why a case
  // cannot be selected when Playwright is the chosen engine.
  const engines = (c.engines || []);
  const engineBadges = engines.length
    // Engine badges were migration progress: which cases had been converted to
    // Playwright and which had not. Selenium is retired, so every row would carry the
    // same badge, and a badge that never varies is noise on every line.
    ? ''
    : '';
  // Selecting this case runs every scenario in it. Saying how many, right on the row and
  // before anything is selected, is the difference between "I am running one test" and
  // "I am running eight checks" -- and it is the honest size of the row.
  const n = c.scenario_count || 0;
  const open = state.expanded.has(c.folder);
  const checksPill = n
    ? `<button class="pill checks ${open ? 'open' : ''}" data-act="scenarios"
         title="${open ? 'Hide' : 'Show'} the ${n} check${n === 1 ? '' : 's'} this case runs"
         aria-expanded="${open}">
         <i class="fa-solid fa-list-check"></i>${n} check${n === 1 ? '' : 's'}
         <i class="caret fa-solid fa-chevron-down"></i></button>`
    : '';
  return `
    <article class="case dense st-${m.cls} ${sel} ${open ? 'expanded' : ''}" data-folder="${esc(c.folder)}">
      <input type="checkbox" class="cb" ${checked} ${c.has_code ? '' : 'disabled'}
             title="${c.has_code ? 'Select for a run' : 'No code generated yet'}">
      <div class="body">
        <span class="tid">${highlight(c.id, term)}</span>
        <span class="nm">${highlight(c.name, term)}</span>
        <span class="meta-inline">
          ${tags}
          ${portalOf(c) === 'partner'
            ? `<span class="pill portal-partner" title="The Partner portal: a different product behind the same URL, with merchants and commissions in place of transactions and stores">Partner</span>`
            : ''}
          <span class="pill ${c.priority.toLowerCase()}">${esc(c.priority)}</span>
          ${checksPill}
          ${engineBadges}
          <span class="pill st-${esc(m.cls)}" title="${esc(when)}">
            <i class="fa-solid ${m.icon}"></i>${esc(m.label)}</span>
        </span>
        ${open ? scenarioList(c, term) : ''}
      </div>
      <div class="acts"><button class="btn btn-ghost btn-sm" data-act="view">Open</button></div>
    </article>`;
}

/* The scenarios inside one case, as a numbered list.
 *
 * Numbered because the first question anybody asks of a list like this is "how many", and
 * a number beside each line answers it without counting. Each line carries what the author
 * wrote about it where there is a docstring, and a note where a marker changes what a
 * result means -- a scenario tagged bug_guard FAILS on purpose, and a reader who does not
 * know that reads a healthy suite as a broken one. */
function scenarioList(c, term) {
  const rows = (c.scenarios || []).map((s) => {
    const notes = (s.notes || [])
      .map((x) => `<span class="tag note-${esc(x.split(' ')[0])}">${esc(x)}</span>`).join('');
    // Where a scenario is parametrised it runs more than once. The count is shown when it
    // is knowable from the source and "once per role" when the cases are computed -- a
    // number nobody can check is what this whole screen is meant to stop producing.
    const rerun = s.runs === null
      ? `<span class="tag">once per ${esc((s.varies_by || []).join(' and ') || 'case')}</span>`
      : (s.runs > 1 ? `<span class="tag">&times;${s.runs}</span>` : '');
    const onlyOn = (s.engines || []).length === 1 && (c.engines || []).length > 1
      ? ''
      : '';
    return `<li>
      <span class="s-title">${highlight(s.title, term)}</span>
      ${notes}${rerun}${onlyOn}
      ${s.summary ? `<div class="s-sum">${highlight(s.summary, term)}</div>` : ''}
    </li>`;
  }).join('');
  return `<ol class="scenarios">${rows}</ol>`;
}

function renderCases() {
  const list = visibleCases();
  const wrap = $('#caseList');
  const term = state.filters.search.trim().toLowerCase();
  const total = state.cases.length;

  // Both numbers, always. The case count alone is what made the suite read as a third of
  // its real size, and the check count alone loses the structure.
  const shownChecks = scenarioTotal(list);
  $('#resultCount').textContent = list.length === total
    ? `${total} test case${total === 1 ? '' : 's'} · ${shownChecks} checks`
    : `${list.length} of ${total} shown · ${shownChecks} checks`;

  renderActiveFilters();
  const runnableNow = list.filter((c) => c.has_code);
  const runBtn = $('#btnRunFiltered');
  if (runBtn) {
    runBtn.disabled = runnableNow.length === 0;
    $('#runFilteredCount').textContent = runnableNow.length;
    const nowChecks = scenarioTotal(runnableNow);
    runBtn.title = runnableNow.length
      ? `Run the ${runnableNow.length} test case${runnableNow.length === 1 ? '' : 's'} currently shown `
        + `— ${nowChecks} individual check${nowChecks === 1 ? '' : 's'}`
      : 'Nothing to run in the current view';
  }

  if (!list.length) {
    const isEmpty = total === 0;
    // Say exactly WHY nothing matched. An empty list with no explanation is the single
    // fastest way to make a working filter look broken.
    const active = describeFilters();
    wrap.innerHTML = `
      <div class="empty">
        <div class="big">${isEmpty ? '🧪' : '🔍'}</div>
        <h3>${isEmpty ? 'No test cases yet' : 'Nothing matches these filters'}</h3>
        <p>${isEmpty
          ? 'A test case starts as a name, a description and a prompt. Create one here, then ask the assistant in chat to write the code for it.'
          : `No test case is ${active.join(' and ')}. Widen the search, or clear the filters to see all ${total}.`}</p>
        ${isEmpty
          ? '<button class="btn btn-primary" onclick="openEditor()"><i class="fa-solid fa-plus"></i> Create the first one</button>'
          : '<button class="btn btn-primary" onclick="clearFilters()"><i class="fa-solid fa-rotate-left"></i> Show all test cases</button>'}
      </div>`;
    return;
  }

  // Group by module. Searching collapses nothing -- when you search you want to see hits.
  const groups = new Map();
  list.forEach((c) => {
    if (!groups.has(c.module)) groups.set(c.module, []);
    groups.get(c.module).push(c);
  });

  const collapsed = collapsedModules();
  const moduleHtml = ([module, cases]) => {
    const isCollapsed = !term && collapsed.has(module);
    const pass = cases.filter((c) => c.status === 'passing').length;
    const fail = cases.filter((c) => c.status === 'failing').length;
    const known = cases.filter((c) => c.status === 'known-defect').length;
    const other = cases.length - pass - fail - known;
    const runnable = cases.filter((c) => c.has_code);
    const picked = runnable.filter((c) => state.selected.has(c.folder)).length;
    const boxState = picked === 0 ? '' : (picked === runnable.length ? 'checked' : 'indeterminate');
    const mutating = runnable.some((c) => (c.tags || []).includes('mutating'));
    const groupChecks = scenarioTotal(cases);
    const runChecks = scenarioTotal(runnable);
    return `
      <section class="group ${isCollapsed ? 'collapsed' : ''}" data-module="${esc(module)}">
        <div class="group-head">
          <input type="checkbox" class="cb gcb" data-group-cb="${esc(module)}"
                 ${boxState === 'checked' ? 'checked' : ''}
                 ${runnable.length ? '' : 'disabled'}
                 title="Select every test in ${esc(module)}"
                 aria-label="Select every test in ${esc(module)}">
          <button class="group-toggle" data-toggle="${esc(module)}"
                  aria-expanded="${!isCollapsed}">
            <i class="caret fa-solid fa-chevron-down"></i>
            <span class="gname">${esc(module)}</span>
            <span class="gcount" title="${cases.length} test case${cases.length === 1 ? '' : 's'}">${cases.length}</span>
            ${groupChecks ? `<span class="gchecks" title="${groupChecks} individual check${groupChecks === 1 ? '' : 's'} across those cases">${groupChecks} checks</span>` : ''}
          </button>
          <span class="gstats">
            ${pass ? `<span class="dot-stat ok"><i></i>${pass} passing</span>` : ''}
            ${fail ? `<span class="dot-stat bad"><i></i>${fail} failing</span>` : ''}
            ${known ? `<span class="dot-stat known"><i></i>${known} known</span>` : ''}
            ${other ? `<span class="dot-stat neu"><i></i>${other}</span>` : ''}
          </span>
          ${runnable.length ? `
            <button class="btn btn-run btn-sm group-run" data-group-run="${esc(module)}"
                    title="Run all ${runnable.length} test case${runnable.length === 1 ? '' : 's'} in ${esc(module)} &mdash; ${runChecks} check${runChecks === 1 ? '' : 's'} in total${mutating ? '. Includes tests that change data.' : ''}">
              <i class="fa-solid fa-play"></i> Run ${runnable.length}
              ${mutating ? '<i class="fa-solid fa-triangle-exclamation warn-ico" title="Includes tests that change data"></i>' : ''}
            </button>` : ''}
        </div>
        <div class="group-body">${cases.map((c) => caseRow(c, term)).join('')}</div>
      </section>`;
  };

  /* Modules sit under the portal they belong to.
   *
   * Before this, "Partner" was simply another module between "Manage Approvals" and
   * "Payouts" -- two entirely different products interleaved in one alphabetical list,
   * with nothing to say that the Partner group was not just another merchant feature.
   * Anybody demonstrating this had to explain it out loud every time.
   *
   * The band is only drawn when both portals are on screen. Filtered to one, it would be
   * a header over the entire list stating something the chip above already says. */
  const byPortal = new Map([['merchant', []], ['partner', []]]);
  [...groups.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .forEach((entry) => byPortal.get(portalOf(entry[1][0])).push(entry));

  const shown = [...byPortal.entries()].filter(([, mods]) => mods.length);
  const html = shown.map(([portal, mods]) => {
    const cases = mods.flatMap(([, c]) => c);
    const checks = scenarioTotal(cases);
    const body = mods.map(moduleHtml).join('');
    if (shown.length === 1) return body;        // one portal on screen: no band needed
    const title = portal === 'partner' ? 'Partner portal' : 'Merchant portal';
    const blurb = portal === 'partner'
      ? 'Merchants, commissions and the company profile. A different product, reached '
        + 'through the same URL with partner credentials.'
      : 'Transactions, stores, payouts, settlements and users.';
    return `
      <section class="portal-band portal-${portal}">
        <header class="portal-head">
          <span class="portal-name">${esc(title)}</span>
          <span class="portal-count">${cases.length} case${cases.length === 1 ? '' : 's'}
            &middot; ${checks} check${checks === 1 ? '' : 's'}</span>
          <span class="portal-blurb">${esc(blurb)}</span>
        </header>
        ${body}
      </section>`;
  }).join('');

  wrap.innerHTML = html;

  // A half-selected group shows the indeterminate dash, which cannot be set from markup.
  [...groups.entries()].forEach(([module, cases]) => {
    const runnable = cases.filter((c) => c.has_code);
    const picked = runnable.filter((c) => state.selected.has(c.folder)).length;
    const box = wrap.querySelector(`[data-group-cb="${CSS.escape(module)}"]`);
    if (box) box.indeterminate = picked > 0 && picked < runnable.length;
  });
}

/* A plain-English description of what is currently filtering the list. */
function describeFilters() {
  const f = state.filters;
  const out = [];
  if (f.portal)   out.push(f.portal === 'partner' ? 'in the Partner portal'
                                                  : 'in the Merchant portal');
  if (f.search)   out.push(`matching "${f.search}"`);
  if (f.module)   out.push(`in ${f.module}`);
  if (f.priority) out.push(`at ${f.priority}`);
  if (f.status)   out.push(statusMeta(f.status).label.toLowerCase());
  if (f.tag)      out.push(`tagged ${f.tag}`);
  return out.length ? out : ['shown'];
}

/* Show each active filter as a removable pill, so it is always obvious what is hiding
 * rows and any one of them can be lifted without clearing the rest. */
function renderActiveFilters() {
  const host = $('#activeFilters');
  if (!host) return;
  const f = state.filters;
  const pills = [];
  const add = (key, text) => pills.push(
    `<button class="fpill" data-drop="${key}" title="Remove this filter">
       ${esc(text)}<i class="fa-solid fa-xmark"></i></button>`);

  if (f.portal)   add('portal', f.portal === 'partner' ? 'Partner portal'
                                                      : 'Merchant portal');
  if (f.search)   add('search', `"${f.search}"`);
  if (f.module)   add('module', f.module);
  if (f.priority) add('priority', f.priority);
  if (f.status)   add('status', statusMeta(f.status).label);
  if (f.tag)      add('tag', f.tag);

  host.innerHTML = pills.length
    ? pills.join('') + `<button class="fpill clear" data-drop="all">Clear all</button>`
    : '';

  $$('#activeFilters .fpill').forEach((btn) => btn.addEventListener('click', () => {
    const key = btn.dataset.drop;
    applyFilters(key === 'all' ? EMPTY_FILTERS : { ...state.filters, [key]: '' });
  }));
}

function clearFilters() {
  applyFilters(EMPTY_FILTERS);
}

/* ------------------------------------------------------------- selection */

function toggleSelect(folder, on) {
  if (on) state.selected.add(folder); else state.selected.delete(folder);
  renderCases();
  renderRunbar();
}

function renderRunbar() {
  const bar = $('#runbar');
  const n = state.selected.size;
  bar.classList.toggle('show', n > 0);
  // What is about to run, stated before it runs. Selecting four cases can start twenty
  // checks, and a bar that said "4 tests selected" made the run look shorter than it is.
  const picked = state.cases.filter((c) => state.selected.has(c.folder));
  const checks = scenarioTotal(picked);
  $('#runbarCount').textContent = checks
    ? `${n} test case${n === 1 ? '' : 's'} selected — ${checks} check${checks === 1 ? '' : 's'}`
    : `${n} test case${n === 1 ? '' : 's'} selected`;
  const names = picked.map((c) => c.id);
  $('#runbarNames').textContent = names.slice(0, 6).join(', ') + (names.length > 6 ? '...' : '');
}

/* ---------------------------------------------------------------- editor */

function openEditor(folder = null) {
  state.editing = folder;
  const c = folder ? state.cases.find((x) => x.folder === folder) : null;

  $('#editorTitle').textContent = c ? `Edit ${c.id}` : 'New Test Case';
  $('#eName').value        = c ? c.name : '';
  $('#eDescription').value = c ? c.description : '';
  $('#ePrompt').value      = c ? c.prompt : '';
  $('#eModule').value      = c ? c.module : 'Cross-cutting';
  $('#ePriority').value    = c ? c.priority : 'P2';
  $('#eTags').value        = c ? (c.tags || []).join(', ') : '';
  $('#ePre').value         = c ? (c.preconditions || []).join('\n') : '';
  $('#eExpected').value    = c ? (c.expected || []).join('\n') : '';
  $('#eAuthor').value      = c ? c.author : (localStorage.getItem('p10_author') || '');
  $('#eRequirement').value = c ? c.requirement : '';
  $('#guardOut').innerHTML = '';
  $('#editorHint').textContent = c
    ? 'Editing metadata only -- the generated code is not touched.'
    : 'This creates a folder under tests/. Ask the assistant in chat to write the code.';

  $('#editorOverlay').classList.add('show');
  setTimeout(() => $('#eName').focus(), 120);
  screenPrompt();
}

function closeOverlays() {
  $$('.overlay').forEach((o) => o.classList.remove('show'));
}

function collectEditor() {
  const lines = (v) => v.split('\n').map((s) => s.trim()).filter(Boolean);
  return {
    name: $('#eName').value.trim(),
    description: $('#eDescription').value.trim(),
    prompt: $('#ePrompt').value.trim(),
    module: $('#eModule').value,
    priority: $('#ePriority').value,
    tags: $('#eTags').value.split(',').map((s) => s.trim()).filter(Boolean),
    author: $('#eAuthor').value.trim(),
    requirement: $('#eRequirement').value.trim(),
    preconditions: lines($('#ePre').value),
    expected: lines($('#eExpected').value),
  };
}

async function saveCase() {
  const body = collectEditor();
  if (body.name.length < 3) { toast('Give the test case a name (3+ characters)', 'err'); return; }
  if (!body.prompt)         { toast('The prompt is what the test will actually do -- add one', 'err'); return; }

  localStorage.setItem('p10_author', body.author);
  const btn = $('#btnSave');
  btn.disabled = true;

  try {
    if (state.editing) {
      await api(`/api/testcases/${encodeURIComponent(state.editing)}`,
        { method: 'PATCH', body: JSON.stringify(body) });
      toast('Test case updated', 'ok');
    } else {
      const res = await api('/api/testcases', { method: 'POST', body: JSON.stringify(body) });
      toast(`${res.testcase.id} created -- now ask the assistant to write the code`, 'ok');
    }
    closeOverlays();
    await loadCases();
  } catch (err) {
    if (err.status === 422 && err.payload && err.payload.guardrails) {
      renderGuard(err.payload.guardrails, '#guardOut');
      toast('Blocked by the safety guardrails', 'err');
    } else {
      toast(err.message, 'err');
    }
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------- guardrails */

function renderGuard(verdict, target) {
  const el = $(target);
  if (!el) return;
  const blocked = verdict.blocked || [];
  const warnings = verdict.warnings || [];

  if (!blocked.length && !warnings.length) {
    el.innerHTML = `<div class="guard ok">
      <h5><i class="fa-solid fa-circle-check"></i> Prompt looks safe</h5>
      No blocked patterns and nothing to flag.</div>`;
    return;
  }

  let html = '';
  if (blocked.length) {
    html += `<div class="guard block"><h5><i class="fa-solid fa-ban"></i> Blocked -- this cannot be saved</h5><ul>` +
      blocked.map((f) => `<li><strong>${esc(f.category)}:</strong> ${esc(f.message)}
        <br><code>${esc(f.matched)}</code></li>`).join('') + `</ul></div>`;
  }
  if (warnings.length) {
    html += `<div class="guard warn"><h5><i class="fa-solid fa-triangle-exclamation"></i> Worth a second look</h5><ul>` +
      warnings.map((f) => `<li><strong>${esc(f.category)}:</strong> ${esc(f.message)}</li>`).join('') +
      `</ul></div>`;
  }
  el.innerHTML = html;
}

let screenTimer;
function screenPrompt() {
  clearTimeout(screenTimer);
  screenTimer = setTimeout(async () => {
    const text = [$('#eName').value, $('#eDescription').value, $('#ePrompt').value].join('\n');
    if (!text.trim()) { $('#guardOut').innerHTML = ''; return; }
    try {
      const verdict = await api('/api/guardrails/screen',
        { method: 'POST', body: JSON.stringify({ prompt: text }) });
      renderGuard(verdict, '#guardOut');
    } catch { /* screening is advisory; never block typing */ }
  }, 380);
}

async function loadSystemPrompt() {
  if ($('#systemPrompt').dataset.loaded) return;
  const res = await fetch('/api/guardrails/system-prompt');
  $('#systemPrompt').textContent = await res.text();
  $('#systemPrompt').dataset.loaded = '1';
}

/* ----------------------------------------------------------------- detail */

/* The full account of what a case checks, for the detail panel.
 *
 * The list on the case row is deliberately terse -- a title and a line. Here there is room
 * for the steps each scenario narrates, which is the closest thing to a manual test script
 * the suite contains, and the thing somebody reproducing a failure by hand actually wants.
 * Collapsed by default so the panel stays readable; a case with eight scenarios and five
 * steps each is forty lines nobody asked for. */
function detailScenarios(c) {
  const scenarios = c.scenarios || [];
  if (!scenarios.length) {
    return c.has_code
      ? `<div class="block-label">What this case checks</div>
         <div class="prose" style="color:var(--grey-500)">
           No individual checks could be read from the code. That usually means the test
           functions are not named <code>test_*</code>.</div>`
      : '';
  }
  const rows = scenarios.map((s) => {
    const notes = (s.notes || [])
      .map((x) => `<span class="tag note-${esc(x.split(' ')[0])}">${esc(x)}</span>`).join('');
    const rerun = s.runs === null
      ? `<span class="tag">runs once per ${esc((s.varies_by || []).join(' and ') || 'case')}</span>`
      : (s.runs > 1 ? `<span class="tag">runs ${s.runs} times</span>` : '');
    const engines = (s.engines || [])
      .map((e) => `<span class="pill eng-${esc(e)}">${e === 'playwright' ? 'PW' : 'SE'}</span>`)
      .join('');
    const steps = (s.steps || []).length
      ? `<details class="s-steps"><summary>${s.steps.length} step${s.steps.length === 1 ? '' : 's'}</summary>
           <ol>${s.steps.map((t) => `<li>${esc(t)}</li>`).join('')}</ol></details>`
      : '';
    return `<li>
      <div class="s-head">
        <span class="s-title">${esc(s.title)}</span>
        ${notes}${rerun}${engines}
      </div>
      ${s.summary ? `<div class="s-sum">${esc(s.summary)}</div>` : ''}
      ${steps}
      <code class="s-fn">${esc(s.function)}</code>
    </li>`;
  }).join('');
  const n = scenarios.length;
  return `
    <div class="block-label">What this case checks
      <span class="gchecks">${n} check${n === 1 ? '' : 's'}</span></div>
    <ol class="scenarios detail">${rows}</ol>`;
}

async function openDetail(folder) {
  state.detail = folder;
  const c = await api(`/api/testcases/${encodeURIComponent(folder)}`);
  $('#detailTitle').innerHTML = `<span class="tid" style="margin-right:10px">${esc(c.id)}</span>${esc(c.name)}`;

  const list = (items) => items && items.length
    ? `<ul style="margin:0;padding-left:20px;color:var(--grey-700);line-height:1.7">${
        items.map((i) => `<li>${esc(i)}</li>`).join('')}</ul>`
    : `<span style="color:var(--grey-400)">--</span>`;

  $('#detailBody').innerHTML = `
    <div class="kv">
      <span class="k">Module</span><span>${esc(c.module)}</span>
      <span class="k">Priority</span><span><span class="pill ${c.priority.toLowerCase()}">${esc(c.priority)}</span></span>
      <span class="k">Status</span><span><span class="pill ${esc(c.status)}"><span class="dot"></span>${esc(c.status)}</span></span>
      <span class="k">Tags</span><span>${(c.tags || []).map((t) => `<span class="tag">${esc(t)}</span>`).join(' ') || '--'}</span>
      <span class="k">Author</span><span>${esc(c.author) || '--'}</span>
      <span class="k">Requirement</span><span>${esc(c.requirement) || '--'}</span>
      <span class="k">Folder</span><span style="font-family:var(--mono);font-size:var(--text-xs)">tests/${esc(c.folder)}</span>
      <span class="k">Updated</span><span>${esc(c.updated_at) || '--'}</span>
    </div>

    <div class="block-label">Description</div>
    <div class="prose">${esc(c.description) || '<span style="color:var(--grey-400)">--</span>'}</div>

    <div class="block-label">Prompt</div>
    <pre class="code">${esc(c.prompt)}</pre>

    <div class="block-label">Preconditions</div>${list(c.preconditions)}

    <div class="block-label">Expected results</div>${list(c.expected)}

    ${detailScenarios(c)}

    <div class="block-label">Generated code ${c.has_code ? '' : '&mdash; not written yet'}</div>
    ${c.has_code
      ? `<pre class="code">${esc(c.code)}</pre>`
      : `<div class="guard warn" style="margin-top:0">
           <h5><i class="fa-solid fa-wand-magic-sparkles"></i> No code yet</h5>
           Copy the assistant brief below and paste it into your chat. The assistant will write
           <code>test_case.py</code> into <code>tests/${esc(c.folder)}/</code> and this test
           becomes runnable.
         </div>
         <div class="copy-wrap" style="margin-top:12px">
           <button class="btn btn-ghost btn-sm copy-btn" onclick="copyText(window.__brief)">
             <i class="fa-regular fa-copy"></i> Copy brief
           </button>
           <pre class="code">${esc(c.assistant_prompt)}</pre>
         </div>`}
  `;
  window.__brief = c.assistant_prompt;
  $('#btnRunOne').disabled = !c.has_code;
  $('#btnRunOne').title = c.has_code ? '' : 'Generate the code first';
  $('#detailOverlay').classList.add('show');
}

function copyText(text) {
  navigator.clipboard.writeText(text)
    .then(() => toast('Copied to clipboard', 'ok'))
    .catch(() => toast('Could not copy', 'err'));
}

/* -------------------------------------------------------------------- run */

async function startRun(folders) {
  if (!folders.length) { toast('Select at least one test case', 'err'); return; }

  // Some tests change real data in shared UAT -- TC_020 issues an actual 1 AED refund that
  // cannot be reversed from the portal. Running those must be a decision, not a side
  // effect of clicking "Run all", so they are named explicitly before anything starts.
  const mutating = state.cases.filter(
    (c) => folders.includes(c.folder) && (c.tags || []).includes('mutating'));
  if (mutating.length) {
    const names = mutating.map((c) => `  - ${c.id}  ${c.name}`).join('\n');
    const ok = confirm(
      `${mutating.length} of these ${folders.length} tests CHANGE REAL DATA in UAT:\n\n` +
      `${names}\n\n` +
      'They create, modify or refund real records. A refund cannot be undone from the ' +
      'portal.\n\nRun them anyway?');
    if (!ok) return;
  }

  try {
    const run = await api('/api/runs', {
      method: 'POST',
      body: JSON.stringify({
        folders,
        // One engine. Still sent, because the API and saved runs both carry the
        // field, and a run saved before the retirement still names selenium -- the
        // server resolves anything it does not know to the engine that exists.
        engine: 'playwright',
        headless: $('#optHeadless').checked,
        pace: ($('#optPace') || {}).value || 'normal',
        screenshots: 'always',
      }),
    });
    state.run = run;
    closeOverlays();
    showView('run');
    $('#console').innerHTML = '';
    connectSocket(run.id);
    const engineLabel = 'Playwright';
    toast(`Run started on ${engineLabel} -- ${folders.length} test${folders.length === 1 ? '' : 's'}`, 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

function connectSocket(runId) {
  if (state.socket) { try { state.socket.close(); } catch {} }
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const sock = new WebSocket(`${proto}://${location.host}/ws/runs/${runId}`);
  state.socket = sock;

  sock.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);
    if (msg.type === 'snapshot') {
      (msg.run.lines || []).forEach((l) => appendLine(l.text));
      (msg.run.events || []).forEach(handleEvent);
      updateRunHeader(msg.run);
    } else if (msg.type === 'line') {
      appendLine(msg.text);
    } else if (msg.type === 'event') {
      handleEvent(msg.event);
    } else if (msg.type === 'status') {
      updateRunHeader(msg.run);
    } else if (msg.type === 'finished') {
      updateRunHeader(msg.run);
      finishRun(msg.run);
    }
  };
  sock.onclose = () => { state.socket = null; };
}

function appendLine(text) {
  const box = $('#console');
  const span = document.createElement('span');
  let cls = '';
  if (/PASSED|passed/.test(text)) cls = 'pass';
  else if (/FAILED|ERROR|failed|Traceback/.test(text)) cls = 'fail';
  else if (/warning|WARN/i.test(text)) cls = 'warn';
  else if (/^\s*\d{2}:\d{2}:\d{2}\s+STEP/.test(text)) cls = 'step';
  else if (/^(platform|rootdir|cachedir|plugins|configfile|collecting)/.test(text)) cls = 'dim';
  span.className = `ln ${cls}`;
  span.textContent = text;
  box.appendChild(span);
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

/* The live counters. `known` is tracked apart from `failed` for the same reason the
 * report separates them: a bug guard failing is the expected result, and a run that ends
 * "4 failed" in red reads as a disaster when it is actually a clean run. */
const runCounts = { total: 0, done: 0, passed: 0, failed: 0, known: 0 };

/* Is this nodeid one of the tests that fails on purpose? Answered from the case list the
 * page already holds, since the run events do not carry the marker. */
function isBugGuard(nodeid) {
  const folder = (nodeid || '').split('::')[0].split('/').slice(-3, -1).join('/');
  const c = state.cases.find((x) => x.folder === folder);
  return !!(c && (c.tags || []).includes('bug-guard'));
}

function handleEvent(event) {
  switch (event.event) {
    case 'collected':
      runCounts.total = event.count; runCounts.done = 0;
      runCounts.passed = 0; runCounts.failed = 0; runCounts.known = 0;
      renderCounters();
      break;
    case 'test_started':
      // The scenario, not the case. Eight checks in one case produced eight identical
      // lines, and a line that does not change for a minute reads as a stuck run.
      $('#runMeta').textContent = event.scenario
        ? `Running ${event.id} -- ${event.scenario}`
        : `Running ${event.id} -- ${event.name}`;
      break;
    case 'test_finished':
      runCounts.done += 1;
      if (event.outcome === 'passed') runCounts.passed += 1;
      else if (isBugGuard(event.nodeid)) runCounts.known += 1;
      else runCounts.failed += 1;
      renderCounters();
      break;
    case 'run_finished':
      {
        const sm = event.summary || {};
        const known = sm.known_defects ?? runCounts.known;
        $('#runMeta').textContent =
          `Finished in ${fmtDur(event.duration)} -- ${sm.passed}/${sm.total} passed`
          + (known ? `, ${known} known ${known === 1 ? 'defect' : 'defects'}` : '')
          + ((sm.unexpected ?? runCounts.failed) ? `, ${sm.unexpected ?? runCounts.failed} failed` : '');
      }
      break;
  }
}

function renderCounters() {
  const pct = runCounts.total ? (runCounts.done / runCounts.total) * 100 : 0;
  $('#runProgress').style.width = `${pct}%`;
  $('#runCounters').innerHTML = `
    <span class="pill draft" title="Individual checks, not test cases -- one case usually holds several">${runCounts.done} / ${runCounts.total} checks</span>
    <span class="pill passing"><span class="dot"></span>${runCounts.passed} passed</span>
    ${runCounts.known ? `<span class="pill known"><span class="dot"></span>${runCounts.known} known</span>` : ''}
    <span class="pill broken"><span class="dot"></span>${runCounts.failed} failed</span>`;
}

function updateRunHeader(run) {
  const el = $('#runStatus');
  el.className = `pill ${run.status === 'passed' ? 'passing' : run.status}`;
  el.innerHTML = run.status === 'running'
    ? `<span class="spinner"></span> running`
    : `<span class="dot"></span> ${esc(run.status)}`;
  $('#btnStop').disabled = run.status !== 'running';
  state.run = run;
}

function finishRun(run) {
  const btn = $('#btnOpenReport');
  const pdf = $('#btnRunPdf');
  if (run.report_path) {
    btn.href = `/reports/${encodeURIComponent(run.id)}/report.html`;
    btn.style.display = '';
    pdf.style.display = '';
    pdf.onclick = () => downloadPdf(run.id, pdf);
  }
  toast(run.status === 'passed' ? 'Run passed' : `Run ${run.status}`,
        run.status === 'passed' ? 'ok' : 'err');
  loadCases();
}

/* ---------------------------------------------------------------- reports */

async function loadReports() {
  const wrap = $('#reportsWrap');
  let data;
  try {
    data = await api('/api/reports');
  } catch (err) {
    wrap.innerHTML = `<div class="empty"><div class="big">⚠️</div>
      <h3>Could not load reports</h3><p>${esc(err.message)}</p></div>`;
    return;
  }

  $('#navCountReports').textContent = data.total ?? data.reports.length;

  if (!data.reports.length) {
    wrap.innerHTML = `<div class="empty"><div class="big">📄</div>
      <h3>No reports yet</h3><p>Run a test case and its report will appear here.</p></div>`;
    return;
  }

  const hidden = (data.total ?? data.reports.length) - data.reports.length;

  wrap.innerHTML = `<table class="rtable">
    <thead><tr><th>Run</th><th>Started</th><th>Covers</th><th>Duration</th><th>Result</th>
    <th>Pass rate</th><th>Size</th><th style="text-align:right">Report</th></tr></thead><tbody>
    ${data.reports.map((r) => {
      const s = r.summary || {};
      const failed = (s.failed || 0) + (s.error || 0);
      const total = s.total ?? 0;
      // Bug guards fail on purpose to pin a defect the product has not fixed. Counting
      // them as failures makes a healthy run look broken, so they are shown apart.
      const known = s.known_defects ?? 0;
      const unexpected = s.unexpected ?? Math.max(0, failed - known);
      const cls = unexpected ? 'broken' : (known ? 'known' : (total ? 'passing' : 'draft'));
      const label = total
        ? [`${s.passed || 0} passed`,
           unexpected ? `${unexpected} failed` : '',
           known ? `${known} known ${known === 1 ? 'defect' : 'defects'}` : '']
            .filter(Boolean).join(', ')
        : 'no tests ran';
      const folder = encodeURIComponent(r.folder);
      // What the run covered, beside the number it explains. "1015 passed" against runs
      // that touched the portal zero times -- they were the framework checking itself --
      // reads as a thousand OpenWallet checks, and there are 269.
      const selfChecks = r.suite === 'self_checks';
      const covers = r.suite_label || '';
      const coversTitle = r.suite_note || '';
      return `<tr${selfChecks ? ' style="opacity:.62"' : ''}>
        <td style="font-family:var(--mono);font-size:var(--text-xs)">${esc(r.run_id)}</td>
        <td style="white-space:nowrap">${esc(r.started_at_display) || fmtTime(r.started_at)}</td>
        <td style="white-space:nowrap"><span class="pill ${selfChecks ? 'draft' : 'passing'}"
              title="${esc(coversTitle)}">${esc(covers)}</span></td>
        <td>${fmtDur(r.duration)}</td>
        <td><span class="pill ${cls}"><span class="dot"></span>${label}</span></td>
        <td><strong>${s.pass_rate ?? 0}%</strong></td>
        <td style="color:var(--grey-500)">${r.size_kb} KB</td>
        <td style="text-align:right;white-space:nowrap">
          <a class="btn btn-ghost btn-sm" target="_blank" rel="noopener noreferrer"
             href="/reports/${folder}/report.html">
            <i class="fa-solid fa-arrow-up-right-from-square"></i> Open</a>
          <button class="btn btn-primary btn-sm" data-pdf="${esc(r.folder)}"
                  title="Render a colour PDF of this report">
            <i class="fa-regular fa-file-pdf"></i> PDF</button>
        </td>
      </tr>`;
    }).join('')}</tbody></table>
    ${hidden > 0
      ? `<p style="color:var(--grey-500);font-size:var(--text-xs);margin:12px 2px 0">
           Showing the 60 most recent runs. ${hidden} older ${hidden === 1 ? 'report is' : 'reports are'}
           on disk under <code>reports/</code> but not listed here.</p>`
      : ''}`;
}

/* Rendering a PDF spawns a headless Chrome and takes a few seconds, so this fetches it
 * with a visible progress state rather than using a plain link that would appear to do
 * nothing. The blob is then handed to the browser as a download. */
async function downloadPdf(folder, btn) {
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span> Rendering...';
  try {
    const res = await fetch(`/api/reports/${encodeURIComponent(folder)}/pdf`);
    if (!res.ok) {
      let detail = res.statusText;
      try { detail = (await res.json()).detail || detail; } catch { /* keep statusText */ }
      throw new Error(detail);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `openwallet-test-report-${folder}.pdf`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast(`PDF downloaded (${Math.round(blob.size / 1024)} KB)`, 'ok');
  } catch (err) {
    toast(`PDF failed: ${err.message}`, 'err');
  } finally {
    btn.disabled = false;
    btn.innerHTML = original;
  }
}

/* ------------------------------------------------------------------ wiring */

document.addEventListener('DOMContentLoaded', async () => {
  $$('.nav-item').forEach((b) => b.addEventListener('click', () => showView(b.dataset.view)));
  $('#btnNew').addEventListener('click', () => openEditor());
  $('#btnRefresh').addEventListener('click', async () => {
    await Promise.all([loadMeta(), loadCases()]);
    toast('Reloaded from disk', 'ok');
  });
  $('#btnSave').addEventListener('click', saveCase);
  $$('[data-close]').forEach((b) => b.addEventListener('click', closeOverlays));
  $$('.overlay').forEach((o) => o.addEventListener('click', (e) => {
    if (e.target === o) closeOverlays();
  }));
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeOverlays();
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && $('#editorOverlay').classList.contains('show')) {
      saveCase();
    }
  });

  ['#eName', '#eDescription', '#ePrompt'].forEach((sel) =>
    $(sel).addEventListener('input', screenPrompt));

  // Debounced so typing stays smooth even with hundreds of cases rendered.
  let searchTimer;
  $('#fSearch').addEventListener('input', (e) => {
    const value = e.target.value;
    $('#fSearchClear').hidden = !value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.filters.search = value;
      renderQuickChips();   // counts follow the search term
      renderCases();
    }, 120);
  });
  $('#fSearchClear').addEventListener('click', () => {
    applyFilters({ ...state.filters, search: '' });
    $('#fSearch').focus();
  });

  ['fModule', 'fPriority', 'fStatus', 'fTag'].forEach((id) =>
    $(`#${id}`).addEventListener('change', (e) => {
      applyFilters({ ...state.filters, [id.slice(1).toLowerCase()]: e.target.value });
    }));

  // Expand / collapse every module at once
  $('#btnExpandAll').addEventListener('click', () => {
    const groups = $$('.group');
    const anyOpen = groups.some((g) => !g.classList.contains('collapsed'));
    const collapsed = new Set();
    groups.forEach((g) => {
      g.classList.toggle('collapsed', anyOpen);
      if (anyOpen) collapsed.add(g.dataset.module);
    });
    saveCollapsed(collapsed);
    $('#btnExpandAll').innerHTML = anyOpen
      ? '<i class="fa-solid fa-angles-down"></i> Expand all'
      : '<i class="fa-solid fa-angles-up"></i> Collapse all';
  });

  // "/" focuses search, Escape clears it -- the fastest way through a long list.
  document.addEventListener('keydown', (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test((e.target.tagName || ''));
    if (e.key === '/' && !typing) { e.preventDefault(); $('#fSearch').focus(); }
    if (e.key === 'Escape' && e.target === $('#fSearch')) {
      applyFilters({ ...state.filters, search: '' });
    }
  });

  $('#caseList').addEventListener('click', (e) => {
    // Run this whole module. Checked first so it never also collapses the group.
    const groupRun = e.target.closest('[data-group-run]');
    if (groupRun) {
      e.stopPropagation();
      const module = groupRun.dataset.groupRun;
      const folders = visibleCases()
        .filter((c) => c.module === module && c.has_code)
        .map((c) => c.folder);
      startRun(folders);
      return;
    }

    // The group checkbox selects or clears every runnable test in that module.
    const groupCb = e.target.closest('[data-group-cb]');
    if (groupCb) {
      e.stopPropagation();
      const module = groupCb.dataset.groupCb;
      const runnable = visibleCases().filter((c) => c.module === module && c.has_code);
      const allOn = runnable.every((c) => state.selected.has(c.folder));
      runnable.forEach((c) => allOn ? state.selected.delete(c.folder)
                                    : state.selected.add(c.folder));
      renderCases(); renderRunbar();
      return;
    }

    const head = e.target.closest('[data-toggle]');
    if (head) {
      const group = head.closest('.group');
      group.classList.toggle('collapsed');
      const collapsed = collapsedModules();
      if (group.classList.contains('collapsed')) collapsed.add(group.dataset.module);
      else collapsed.delete(group.dataset.module);
      saveCollapsed(collapsed);
      return;
    }

    const card = e.target.closest('.case');
    if (!card) return;
    const folder = card.dataset.folder;
    if (e.target.classList.contains('cb')) { toggleSelect(folder, e.target.checked); return; }
    // Expanding the checks must not also open the detail modal, so it is handled before
    // the body click below -- the pill lives inside the body.
    if (e.target.closest('[data-act="scenarios"]')) {
      if (state.expanded.has(folder)) state.expanded.delete(folder);
      else state.expanded.add(folder);
      renderCases();
      return;
    }
    // A click inside the expanded list is for reading, not for opening the modal.
    if (e.target.closest('.scenarios')) return;
    if (e.target.closest('[data-act="view"]') || e.target.closest('.body')) openDetail(folder);
  });

  $('#btnSelectAll').addEventListener('click', () => {
    // "Shown" means what the current filters and quick view leave on screen.
    const runnable = visibleCases().filter((c) => c.has_code);
    const allOn = runnable.every((c) => state.selected.has(c.folder));
    runnable.forEach((c) => allOn ? state.selected.delete(c.folder) : state.selected.add(c.folder));
    renderCases(); renderRunbar();
  });
  // "Run these" runs exactly what the filters currently leave on screen -- so "show me the
  // refund tests" then "run them" is two clicks, which is how the demo actually goes.
  $('#btnRunFiltered').addEventListener('click', () => {
    startRun(visibleCases().filter((c) => c.has_code).map((c) => c.folder));
  });

  $('#btnClearSel').addEventListener('click', () => {
    state.selected.clear(); renderCases(); renderRunbar();
  });
  $('#btnRun').addEventListener('click', () => startRun(Array.from(state.selected)));
  $('#btnRunOne').addEventListener('click', () => state.detail && startRun([state.detail]));
  $('#btnEdit').addEventListener('click', () => { closeOverlays(); openEditor(state.detail); });
  $('#btnDelete').addEventListener('click', async () => {
    const c = state.cases.find((x) => x.folder === state.detail);
    if (!c || !confirm(`Delete ${c.id} "${c.name}"?\n\nThis removes tests/${c.folder}/ from disk.`)) return;
    await api(`/api/testcases/${encodeURIComponent(state.detail)}`, { method: 'DELETE' });
    state.selected.delete(state.detail);
    closeOverlays(); await loadCases(); renderRunbar();
    toast('Test case deleted', 'ok');
  });

  $('#btnStop').addEventListener('click', async () => {
    if (!state.run) return;
    try {
      await api(`/api/runs/${encodeURIComponent(state.run.id)}/stop`, { method: 'POST' });
      toast('Stopping the run...');
    } catch (err) { toast(err.message, 'err'); }
  });

  $('#reportsWrap').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-pdf]');
    if (btn) downloadPdf(btn.dataset.pdf, btn);
  });

  $('#btnCopySystem').addEventListener('click', () => copyText($('#systemPrompt').textContent));
  $('#guardTest').addEventListener('input', async (e) => {
    const text = e.target.value;
    if (!text.trim()) { $('#guardTestOut').innerHTML = ''; return; }
    const verdict = await api('/api/guardrails/screen',
      { method: 'POST', body: JSON.stringify({ prompt: text }) });
    renderGuard(verdict, '#guardTestOut');
  });

  try {
    await loadMeta();
    await loadCases();
    await loadReports();
  } catch (err) {
    toast(`Could not reach the Studio API: ${err.message}`, 'err');
  }
});

window.openEditor = openEditor;
window.clearFilters = clearFilters;
window.copyText = copyText;
