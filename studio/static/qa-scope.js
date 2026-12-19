/* Release Scope, Live Agent and Devices.
 *
 * Release Scope  paste a release (scope list, BRD, Figma, Jira links, rules) → the analysis stages → a readiness
 *                matrix (scope item × product: is it in the code?) → test cases per product → run them live.
 * Live Agent     the run as it happens: the product's real screen streaming in (browser or phone), what the
 *                runner is doing and why, every check, and a box to answer it when it needs an OTP.
 * Devices        phones lent by testers' laptops (phone helper): start emulators, install the Customer / Biz APKs, drive them by hand.
 * Built from app.js's pieces ($, $$, esc, api, toast, showView, VIEW_META) like qa-features.js.
 */
(() => {
  const S = { list: [], scope: null, tab: null, poll: null, run: null, events: [], since: 0, agPoll: null, dev: null, sel: new Set() };
  const PRODUCTS = [['biz_app', 'OpenWallet Biz App', 'fa-mobile-screen-button'], ['customer_app', 'Customer App', 'fa-mobile-screen'],
    ['merchant_portal', 'Merchant Portal', 'fa-store'], ['admin_console', 'Admin Console', 'fa-shield-halved']];
  const PNAME = Object.fromEntries(PRODUCTS.map(([id, n]) => [id, n]));
  const PICON = Object.fromEntries(PRODUCTS.map(([id, , i]) => [id, i]));
  const READY = { 'built': ['Built', 'ok', 'Screens and APIs for this are in the code'], 'api-only': ['API only', 'warn', 'The back end has it; no screen found in this product yet'],
    'screens-only': ['Screens only', 'warn', 'Screens found, no matching API'], 'not-found': ['Not found', 'bad', 'Nothing in this product’s code matches yet'] };
  const VERDICT = { pass: ['Passed', 'passing'], fail: ['Failed', 'failed'], blocked: ['Blocked', 'p2'], skipped: ['Skipped', 'draft'] };
  const ago = (t) => { const s = Math.round(Date.now() / 1000 - t); return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : new Date(t * 1000).toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }); };

  VIEW_META.scope = ['Release Scope', 'Paste a release — the tool plans the testing across every product and runs it live'];
  VIEW_META.agent = ['Live Agent', 'Test cases executing on the real product, step by step'];
  VIEW_META.devices = ['Devices', 'Test phones plugged into testers\' laptops — streamed here, driven over adb'];
  const prevShow = showView;
  showView = function (name) {                                   // eslint-disable-line no-global-assign
    prevShow(name);
    if (name !== 'scope') stopPoll();
    if (name === 'scope') loadScopes();
    if (name === 'agent') loadAgent();
    if (name === 'devices') loadDevices();
    else if (S.devTimer) { clearInterval(S.devTimer); S.devTimer = null; }
  };
  const stopPoll = () => { if (S.poll) { clearTimeout(S.poll); S.poll = null; } };

  // ═══════════════════════════════════════════════════════════════════ RELEASE SCOPE ═══
  async function loadScopes(open) {
    try { const d = await api('/api/qa/scopes'); S.list = d.scopes; S.jira = d.jira; } catch (e) { return toast(e.message, 'err'); }
    $('#navCountScope').textContent = S.list.length;
    $('#scList').innerHTML = S.list.map((x) => `<button class="ticket-row ${S.scope && S.scope.id === x.id ? 'active' : ''}" data-s="${esc(x.id)}">
      <b>${esc(x.title)}</b><span>${x.items} scope items · ${x.tickets} tickets</span>
      <small>${x.cases} test cases${x.last_run ? ` · last run ${x.last_run.pass}/${x.last_run.total} passed` : ''}</small></button>`).join('')
      || '<div class="hint-box">No release scopes yet.</div>';
    $$('#scList .ticket-row').forEach((b) => b.onclick = () => openScope(b.dataset.s));
    const want = open || (S.scope && S.scope.id) || (S.list[0] && S.list[0].id);
    if (want) openScope(want); else drawNew();
  }
  $('#scNew').onclick = () => { S.scope = null; stopPoll(); $$('#scList .ticket-row').forEach((b) => b.classList.remove('active')); drawNew(); };

  function drawNew() {
    $('#scMain').innerHTML = `<div class="card scope-new">
      <h3><i class="fa-solid fa-diagram-project"></i> New release scope</h3>
      <p class="hint-line">Paste everything you have — the numbered scope, the BRD link, Figma links, Jira links and the business rules, as you would in an email. The tool reads the tickets and the BRD, finds what is built in each product's code, and writes the test cases for every product.</p>
      <div class="field"><label>Release name</label><input class="input" id="scTitle" placeholder="e.g. Payment Links — Oct release"></div>
      <div class="field"><label>Scope</label><textarea class="textarea" id="scText" rows="16" placeholder="Total Scope
1. Create Payment link from App
2. View, share and manage payment links from OpenWallet Biz app
3. …

BRD - https://your-org.atlassian.net/wiki/…
Payment links - App journeys https://www.figma.com/design/…
Jira links - https://your-org.atlassian.net/browse/QA-1136 …

Only the creator and Admin can update/cancel.
1/3/6/12/24 is the expiry hours."></textarea></div>
      ${S.jira ? '<div class="hint-line"><i class="fa-solid fa-circle-check" style="color:var(--green-500)"></i> Jira is connected — tickets and the BRD will be read.</div>'
        : '<div class="hint-line warn-text"><i class="fa-solid fa-triangle-exclamation"></i> Jira is not connected — tickets and the BRD will not be read. <a href="#" id="scJira">Connect Jira</a></div>'}
      <div class="ticket-actions"><span class="spacer"></span><button class="btn btn-primary" id="scGo"><i class="fa-solid fa-wand-magic-sparkles"></i> Analyse release</button></div></div>`;
    const j = $('#scJira'); if (j) j.onclick = (e) => { e.preventDefault(); QA_login('jira'); };
    $('#scGo').onclick = async () => {
      const text = $('#scText').value.trim(); if (!text) return $('#scText').focus();
      const b = $('#scGo'); b.disabled = true; b.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Starting';
      try { const s = await api('/api/qa/scopes', { method: 'POST', body: JSON.stringify({ title: $('#scTitle').value, text }) }); await loadScopes(s.id); }
      catch (e) { toast(e.message, 'err'); b.disabled = false; b.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles"></i> Analyse release'; }
    };
  }
  const QA_login = (k) => { const r = document.getElementById(k === 'jira' ? 'jiraRow' : 'loginRow'); if (r) r.click(); };

  async function openScope(id) {
    stopPoll();
    try { S.scope = await api(`/api/qa/scopes/${id}`); } catch (e) { return toast(e.message, 'err'); }
    $$('#scList .ticket-row').forEach((b) => b.classList.toggle('active', b.dataset.s === id));
    if (!S.tab || !S.scope.cases.some((c) => c.product === S.tab)) S.tab = (PRODUCTS.find(([p]) => S.scope.cases.some((c) => c.product === p)) || [null])[0];
    S.sel = new Set(S.scope.cases.filter((c) => c.status === 'accepted' && c.run !== 'manual' && c.priority === 'P1').map((c) => c.id));
    drawScope();
    if (S.scope.analysis.state === 'running') S.poll = setTimeout(() => refreshScope(id), 1500);
  }
  async function refreshScope(id) {
    try { const s = await api(`/api/qa/scopes/${id}`); const was = S.scope && S.scope.cases.length; S.scope = s; if (!S.tab && s.cases.length) S.tab = s.cases[0].product;
      if (s.analysis.state !== 'running' && s.cases.length && !was) S.sel = new Set(s.cases.filter((c) => c.run !== 'manual' && c.priority === 'P1').map((c) => c.id));
      drawScope(); } catch { /* keep polling */ }
    if (S.scope && S.scope.id === id && S.scope.analysis.state === 'running') S.poll = setTimeout(() => refreshScope(id), 1500);
    else loadScopesQuiet();
  }
  async function loadScopesQuiet() { try { const d = await api('/api/qa/scopes'); S.list = d.scopes; $('#navCountScope').textContent = S.list.length; } catch { /* ignore */ } }

  function drawScope() {
    const s = S.scope, p = s.parsed, a = s.analysis || {}, plan = s.plan || { items: [], rules: [] };
    const lastRun = (s.runs || []).slice(-1)[0];
    const res = (lastRun && lastRun.results) || {};
    const running = a.state === 'running';
    const counts = Object.fromEntries(PRODUCTS.map(([id]) => [id, s.cases.filter((c) => c.product === id).length]));
    $('#scMain').innerHTML = `
      <div class="card scope-head">
        <div class="scope-title"><div><span class="eyebrow">Release scope</span><h3>${esc(s.title)}</h3></div>
          ${lastRun && lastRun.summary ? `<div class="run-score"><b>${lastRun.summary.pass}/${lastRun.summary.total}</b><span>passed in the last live run</span></div>` : ''}</div>
        <div class="scope-sources">
          <span class="src"><i class="fa-solid fa-list-ol"></i> ${p.items.length} scope items</span>
          ${p.jira.length ? `<span class="src"><i class="fa-brands fa-jira"></i> ${p.jira.map((k) => { const t = (s.tickets || {})[k] || {}; return `<a href="https://your-org.atlassian.net/browse/${esc(k)}" target="_blank" rel="noopener" title="${esc(t.summary || t.error || '')}" class="${t.summary ? 'got' : ''}">${esc(k)}</a>`; }).join(' ')}</span>` : ''}
          ${p.brd.map((b) => `<span class="src"><i class="fa-brands fa-confluence"></i> <a href="${esc(b.url)}" target="_blank" rel="noopener">${esc((s.brd && s.brd.title) || b.label || 'BRD')}</a></span>`).join('')}
          ${p.figma.map((f) => `<span class="src"><i class="fa-brands fa-figma"></i> <a href="${esc(f.url)}" target="_blank" rel="noopener">${esc(f.label || f.name)}</a></span>`).join('')}
          <span class="src"><i class="fa-solid fa-scale-balanced"></i> ${p.rules.length} business rules</span>
        </div>
        <div class="pipeline">${(a.stages || []).map((st, i) => `<div class="stage ${st.state}"><span class="stage-ico">${{ done: '<i class="fa-solid fa-check"></i>', running: '<i class="fa-solid fa-spinner fa-spin"></i>', skipped: '<i class="fa-solid fa-minus"></i>', error: '<i class="fa-solid fa-xmark"></i>' }[st.state] || i + 1}</span>
          <div><b>${esc(st.label)}</b><small>${esc(st.detail || (st.state === 'waiting' ? 'waiting' : ''))}</small></div></div>`).join('')}</div>
        ${a.state === 'error' ? `<div class="platform-note bad"><i class="fa-solid fa-triangle-exclamation"></i><div>${esc(a.error || 'The analysis stopped.')} <button class="btn btn-ghost btn-sm" id="scRe">Analyse again</button></div></div>` : ''}
        ${!running && a.state !== 'error' ? `<div class="ticket-actions"><span class="hint-line">${a.finished ? `Analysed ${ago(a.finished)}` : ''}</span><span class="spacer"></span>
          <button class="btn btn-ghost btn-sm" id="scRe"><i class="fa-solid fa-rotate"></i> Analyse again</button></div>` : ''}
      </div>

      ${plan.items.length ? `<div class="card">
        <div class="card-h"><h3><i class="fa-solid fa-table-cells"></i> Where each scope item lives — and is it in the code?</h3><span class="hint-line">from each product's knowledge graph (screens + API endpoints on env/dev)</span></div>
        <div class="matrix-wrap"><table class="matrix"><thead><tr><th>Scope item</th>${PRODUCTS.map(([id, n, ic]) => `<th><i class="fa-solid ${ic}"></i> ${n}</th>`).join('')}</tr></thead><tbody>
        ${plan.items.map((it) => `<tr><td><b>${it.n}.</b> ${esc(it.text)}${it.focus ? `<small>${esc(it.focus)}</small>` : ''}</td>
          ${PRODUCTS.map(([pid]) => { const r = ((s.readiness || {})[pid] || { items: {} }).items[String(it.n)];
            if (!it.products.includes(pid)) return '<td class="na">·</td>';
            if (!r) return `<td><span class="rd wait">${running ? '<i class="fa-solid fa-spinner fa-spin"></i>' : '?'}</span></td>`;
            const [lab, cls, why] = READY[r.state]; const tip = [why, r.endpoints.length ? `APIs: ${r.endpoints.slice(0, 6).join(', ')}` : '', r.screens.length ? `Screens: ${r.screens.slice(0, 6).join(', ')}` : '', r.app_text && r.app_text.length ? `In the app: ${r.app_text.slice(0, 4).join(', ')}` : '', r.note].filter(Boolean).join('\n');
            return `<td><span class="rd ${cls}" title="${esc(tip)}">${lab}</span><small>${r.endpoints.length} API · ${r.screens.length + (r.app_text || []).length} screen${r.tests.length ? ` · ${r.tests.length} tests` : ''}</small></td>`; }).join('')}</tr>`).join('')}
        </tbody></table></div></div>` : ''}

      ${(plan.rules || []).length ? `<div class="card"><div class="card-h"><h3><i class="fa-solid fa-scale-balanced"></i> Business rules — each one becomes a test</h3></div>
        <div class="rules">${plan.rules.map((r) => { const n = s.cases.filter((c) => c.rule && sim(c.rule, r.text)).length;
          return `<div class="rule"><div><b>${esc(r.text)}</b><small>${esc(r.how_to_test || '')}</small></div><div class="rule-p">${(r.products || []).map((x) => `<span class="tag"><i class="fa-solid ${PICON[x] || 'fa-cube'}"></i> ${esc(PNAME[x] || x)}</span>`).join(' ')}</div><span class="pill ${n ? 'passing' : 'draft'}">${n} case${n === 1 ? '' : 's'}</span></div>`; }).join('')}</div></div>` : ''}

      ${s.cases.length || running ? `<div class="card plan-card">
        <div class="card-h"><h3><i class="fa-solid fa-clipboard-check"></i> Test plan</h3><span class="spacer"></span>
          <label class="btn btn-ghost btn-sm"><i class="fa-solid fa-file-arrow-up"></i> Upload cases for ${esc(PNAME[S.tab] || 'this product')}<input type="file" id="scUpload" accept=".xlsx,.csv" hidden></label>
          <a class="btn btn-ghost btn-sm" href="/api/qa/scopes/${esc(s.id)}/export"><i class="fa-solid fa-file-excel"></i> Export plan</a></div>
        <div class="ptabs">${PRODUCTS.map(([id, n, ic]) => `<button class="ptab ${S.tab === id ? 'active' : ''}" data-t="${id}" ${counts[id] ? '' : 'disabled'}><i class="fa-solid ${ic}"></i> ${n} <span class="count">${counts[id]}</span></button>`).join('')}</div>
        <div id="scCases">${running && !s.cases.length ? '<div class="empty"><i class="fa-solid fa-spinner fa-spin"></i> Claude is writing the test cases for every product, grounded on each product’s real screens and APIs…</div>' : casesHtml(s, res)}</div>
        <div class="run-bar"><label class="chk"><input type="checkbox" id="scAll"> All in this tab</label>
          <label class="chk" title="Payment links are created on UAT. Money is never paid or refunded."><input type="checkbox" id="scMut" checked> Allow creating test data on UAT</label>
          <span class="spacer"></span><span class="hint-line" id="scSelN"></span>
          <button class="btn btn-primary" id="scRun"><i class="fa-solid fa-robot"></i> Run selected live</button></div>
      </div>` : ''}`;
    $$('#scMain #scRe').forEach((b) => b.onclick = async () => { try { await api(`/api/qa/scopes/${s.id}/analyse`, { method: 'POST', body: '{}' }); openScope(s.id); } catch (e) { toast(e.message, 'err'); } });
    $$('#scMain .ptab').forEach((b) => b.onclick = () => { S.tab = b.dataset.t; drawScope(); });
    wireCases();
    const up = $('#scUpload'); if (up) up.onchange = () => uploadCases(up.files[0]);
    const all = $('#scAll'); if (all) all.onchange = () => { s.cases.filter((c) => c.product === S.tab && c.run !== 'manual').forEach((c) => all.checked ? S.sel.add(c.id) : S.sel.delete(c.id)); drawScope(); };
    const run = $('#scRun'); if (run) run.onclick = runSelected;
    selCount();
  }
  const sim = (a, b) => { const w = (x) => new Set(x.toLowerCase().match(/[a-z0-9]{4,}/g) || []); const A = w(a), B = w(b); let n = 0; A.forEach((x) => B.has(x) && n++); return n >= Math.min(2, B.size); };

  function casesHtml(s, res) {
    const cs = s.cases.filter((c) => c.product === S.tab);
    if (!cs.length) return '<div class="empty">No cases for this product.</div>';
    return cs.map((c) => { const r = res[c.id]; const v = r && VERDICT[r.verdict];
      return `<div class="pcase ${c.status === 'rejected' ? 'rejected' : ''}" data-c="${esc(c.id)}">
        <label class="pc-sel"><input type="checkbox" ${S.sel.has(c.id) ? 'checked' : ''} ${c.run === 'manual' ? 'disabled title="Manual — the runner cannot do this one"' : ''}></label>
        <div class="pc-main"><div class="pc-top"><span class="pc-id">${esc(c.id)}</span><b>${esc(c.title)}</b></div>
          <div class="pc-tags">${c.item ? `<span class="tag">Scope ${esc(c.item)}</span>` : ''}<span class="pill ${(c.priority || 'P2').toLowerCase()}">${esc(c.priority || 'P2')}</span><span class="tag">${esc(c.kind || '')}</span>
            ${c.rule ? `<span class="tag rule-tag" title="${esc(c.rule)}"><i class="fa-solid fa-scale-balanced"></i> rule</span>` : ''}
            ${c.verified ? '<span class="tag ok-tag" title="Every screen / API it cites exists in the code"><i class="fa-solid fa-circle-check"></i> grounded</span>' : c.source === 'generated' && (c.cites || []).length ? '<span class="tag warn-tag" title="Cites something not found in the code — review it"><i class="fa-solid fa-circle-question"></i> review</span>' : ''}
            ${c.gap ? `<span class="tag gap-tag" title="${esc(c.gap)}"><i class="fa-solid fa-person-digging"></i> not in code yet</span>` : ''}
            ${c.mutating ? '<span class="tag">creates data</span>' : ''}${c.run === 'manual' ? '<span class="tag">manual</span>' : '<span class="tag live-tag"><i class="fa-solid fa-robot"></i> live</span>'}
            ${c.source === 'uploaded' ? '<span class="tag">uploaded</span>' : ''}</div>
          <details><summary>Steps and expected results</summary><div class="pc-body"><ol>${(c.steps || []).map((x) => `<li>${esc(x)}</li>`).join('')}</ol>
            <div class="pc-exp"><b>Expected</b><ul>${(c.expected || []).map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div>
            ${(c.preconditions || []).length ? `<div class="pc-exp"><b>Before you start</b><ul>${c.preconditions.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
            ${c.notes ? `<div class="hint-line">${esc(c.notes)}</div>` : ''}</div></details>
          ${r ? `<div class="pc-res ${r.verdict}"><span class="pill ${v[1]}">${v[0]}</span> ${esc(r.summary || '')}${r.final && lastRunId() ? ` <a href="#" data-shot="${esc(r.final)}">screenshot</a>` : ''}</div>` : ''}
        </div>
        <button class="btn btn-ghost btn-sm" data-rej title="${c.status === 'rejected' ? 'Keep' : 'Drop'} this case"><i class="fa-solid ${c.status === 'rejected' ? 'fa-rotate-left' : 'fa-trash-can'}"></i></button></div>`; }).join('');
  }
  const lastRunId = () => ((S.scope.runs || []).slice(-1)[0] || {}).run;
  function wireCases() {
    $$('#scCases .pcase').forEach((row) => {
      const id = row.dataset.c, box = $('.pc-sel input', row);
      box.onchange = () => { box.checked ? S.sel.add(id) : S.sel.delete(id); selCount(); };
      $('[data-rej]', row).onclick = async () => { const c = S.scope.cases.find((x) => x.id === id);
        try { S.scope = { ...await api(`/api/qa/scopes/${S.scope.id}/cases/${id}`, { method: 'POST', body: JSON.stringify({ status: c.status === 'rejected' ? 'accepted' : 'rejected' }) }), analysis: S.scope.analysis }; S.sel.delete(id); drawScope(); } catch (e) { toast(e.message, 'err'); } };
      const sh = $('[data-shot]', row); if (sh) sh.onclick = (e) => { e.preventDefault(); shotModal(lastRunId(), sh.dataset.shot, S.scope.cases.find((x) => x.id === id).title); };
    });
  }
  function selCount() {
    const n = [...S.sel].filter((id) => S.scope.cases.some((c) => c.id === id && c.status !== 'rejected')).length;
    const el = $('#scSelN'); if (el) el.textContent = `${n} selected across ${new Set(S.scope.cases.filter((c) => S.sel.has(c.id)).map((c) => c.product)).size} products`;
    const b = $('#scRun'); if (b) b.disabled = !n;
  }
  async function uploadCases(file) {
    if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    try { const r = await fetch(`/api/qa/scopes/${S.scope.id}/upload?product=${S.tab}`, { method: 'POST', body: fd }); const j = await r.json(); if (!r.ok) throw new Error(j.detail || r.status);
      toast(`${j.added} test cases read from ${file.name}`); openScope(S.scope.id); } catch (e) { toast(e.message, 'err'); }
  }
  async function runSelected() {
    const ids = [...S.sel].filter((id) => S.scope.cases.some((c) => c.id === id && c.status !== 'rejected'));
    const need = new Set(S.scope.cases.filter((c) => ids.includes(c.id)).map((c) => c.product));
    try {
      const login = await api('/api/qa/login');
      const miss = [...need].filter((p) => !(login[p === 'merchant_portal' ? 'portal' : p] || {}).signed_in);
      if (miss.length && !window.confirm(`No sign-in saved for ${miss.map((m) => PNAME[m]).join(', ')}. The runner will ask you when it reaches a sign-in screen. Start anyway?`)) return signInDialog(miss[0]);
      const r = await api(`/api/qa/scopes/${S.scope.id}/run`, { method: 'POST', body: JSON.stringify({ cases: ids, allow_mutating: $('#scMut').checked }) });
      S.run = r.run; showView('agent');
    } catch (e) { toast(e.message, 'err'); }
  }

  // ── sign-ins for Admin Console and the apps (memory only, like the portal's) ──────────────────
  function signInDialog(focus) {
    const kinds = [['admin_console', 'Admin Console', 'Email', 'Password'], ['customer_app', 'Customer App', 'Mobile number', 'PIN / password'], ['biz_app', 'OpenWallet Biz App', 'Mobile / email', 'PIN / password'], ['portal', 'Merchant Portal', 'Email', 'Password']];
    $('#qaTitle').innerHTML = 'Sign-ins for the live runner';
    $('#qaBody').innerHTML = `<p class="hint-line">The runner types these where a sign-in screen asks — Claude only ever sees placeholders. Kept in memory while the Studio runs, never saved.</p>` + kinds.map(([k, n, u, p]) => `
      <div class="login-sec" data-kind="${k}"><h4>${n} <span class="pill draft" data-st>…</span></h4><div class="login-grid">
      <div class="field"><label>${u}</label><input class="input" data-u autocomplete="off"></div><div class="field"><label>${p}</label><input class="input" data-s type="password" autocomplete="off"></div></div>
      <div class="login-actions"><button class="btn btn-primary btn-sm" data-go>Save</button></div></div>`).join('');
    $('#qaFoot').innerHTML = '';
    $('#qaOverlay').classList.add('show');
    api('/api/qa/login').then((st) => $$('#qaBody .login-sec').forEach((sec) => { const x = st[sec.dataset.kind] || {}; const pill = $('[data-st]', sec);
      pill.className = 'pill ' + (x.signed_in ? 'passing' : 'draft'); pill.textContent = x.signed_in ? x.user : 'not set'; if (x.user) $('[data-u]', sec).value = x.user; }));
    $$('#qaBody .login-sec').forEach((sec) => { $('[data-go]', sec).onclick = async () => {
      const user = $('[data-u]', sec).value.trim(), secret = $('[data-s]', sec).value; if (!user || !secret) return toast('Enter both fields', 'err');
      try { await api('/api/qa/login', { method: 'POST', body: JSON.stringify({ kind: sec.dataset.kind, user, secret }) }); toast('Saved'); signInDialog(sec.dataset.kind); } catch (e) { toast(e.message, 'err'); } }; });
    const f = $(`#qaBody .login-sec[data-kind="${focus}"] [data-u]`); if (f) setTimeout(() => f.focus(), 80);
  }
  window.qaSignIns = signInDialog;

  function shotModal(rid, name, title) {
    $('#qaTitle').innerHTML = esc(title || 'Screenshot');
    $('#qaBody').innerHTML = `<img class="shot-big" src="/api/qa/agent/runs/${esc(rid)}/shot/${esc(name)}" alt="">`;
    $('#qaFoot').innerHTML = '';
    $('#qaOverlay').classList.add('show');
  }

  // ═══════════════════════════════════════════════════════════════════════ LIVE AGENT ═══
  async function loadAgent() {
    if (S.agPoll) { clearTimeout(S.agPoll); S.agPoll = null; }
    let d; try { d = await api('/api/qa/agent/runs'); } catch (e) { return toast(e.message, 'err'); }
    if (!S.run && d.current) S.run = d.current.id;
    if (!S.run) return drawAgentIdle(d.past);
    S.events = []; S.since = 0; S.view = null;
    $('#agMain').innerHTML = agentShell();
    $('#agBack').onclick = () => { S.run = null; loadAgent(); };
    pollAgent();
  }
  function drawAgentIdle(past) {
    $('#agMain').innerHTML = `<div class="card scope-new"><h3><i class="fa-solid fa-robot"></i> No live run right now</h3>
      <p class="hint-line">Start one from <b>Release Scope</b>: tick test cases and press <b>Run selected live</b>. The runner opens each product — the apps on the emulator, the portals in Chrome — and works through every case while you watch here.</p>
      <div class="ticket-actions"><button class="btn btn-primary" id="agGo"><i class="fa-solid fa-diagram-project"></i> Go to Release Scope</button><button class="btn btn-ghost" id="agSign"><i class="fa-solid fa-key"></i> Sign-ins for the runner</button></div></div>
      ${past.length ? `<div class="card"><div class="card-h"><h3>Earlier runs</h3></div>${past.map((r) => `<button class="ticket-row" data-r="${esc(r.id)}"><b>${esc(r.title)}</b><span>${r.summary ? `${r.summary.pass} passed · ${r.summary.fail} failed · ${r.summary.blocked} blocked of ${r.summary.total}` : esc(r.state)}</span><small>${ago(r.started)}</small></button>`).join('')}</div>` : ''}`;
    $('#agGo').onclick = () => showView('scope');
    $('#agSign').onclick = () => signInDialog('admin_console');
    $$('#agMain [data-r]').forEach((b) => b.onclick = () => { S.run = b.dataset.r; loadAgent(); });
  }
  const agentShell = () => `
    <div class="ag-top card"><button class="btn btn-ghost btn-sm" id="agBack" title="All runs"><i class="fa-solid fa-arrow-left"></i></button>
      <div class="ag-title"><span class="eyebrow">Live run</span><b id="agTitle">…</b></div>
      <div class="ag-prods" id="agProds"></div><span class="spacer"></span>
      <span class="pill" id="agState"><span class="dot"></span> …</span>
      <button class="btn btn-danger btn-sm" id="agStop"><i class="fa-solid fa-stop"></i> Stop</button></div>
    <div class="ag-grid">
      <div class="ag-stage card"><div class="ag-now" id="agNow"></div><div class="ag-screen" id="agScreen"></div></div>
      <div class="ag-side">
        <div class="card ag-ask" id="agAsk" hidden></div>
        <div class="card ag-feed"><div class="card-h"><h3><i class="fa-solid fa-wave-square"></i> What the runner is doing</h3></div><div id="agFeed"></div></div>
      </div>
    </div>
    <div class="card"><div class="card-h"><h3><i class="fa-solid fa-list-check"></i> Results</h3><span class="spacer"></span><span id="agSum"></span></div><div id="agResults"></div></div>`;

  async function pollAgent() {
    if (!$('#agFeed') || !S.run) return;
    let v; try { v = await api(`/api/qa/agent/runs/${S.run}?since=${S.since}`); } catch (e) { toast(e.message, 'err'); return; }
    S.events.push(...v.events); S.since += v.events.length; S.view = v;
    drawAgent(v);
    const live = ['running', 'waiting', 'queued'].includes(v.state);
    $('#navAgentLive').hidden = !live;
    if (live && $$('.nav-item.active')[0]?.dataset.view === 'agent') S.agPoll = setTimeout(pollAgent, 900);
  }
  function drawAgent(v) {
    const live = ['running', 'waiting', 'queued'].includes(v.state);
    $('#agTitle').textContent = v.title;
    const st = $('#agState'); st.className = `pill ${live ? (v.state === 'waiting' ? 'p2' : 'running') : v.summary.fail ? 'failed' : 'passing'}`;
    st.innerHTML = `<span class="dot"></span> ${{ running: 'running', waiting: 'waiting for you', queued: 'starting', done: 'finished', stopped: 'stopped' }[v.state] || v.state}`;
    $('#agStop').hidden = !live;
    $('#agStop').onclick = async () => { await api(`/api/qa/agent/runs/${v.id}/stop`, { method: 'POST', body: '{}' }); toast('Stopping after this step'); };
    // products in story order with their progress
    const byP = {}; v.items.forEach((i) => { (byP[i.product] = byP[i.product] || { n: 0, done: 0, pass: 0, fail: 0 }).n++; });
    v.results.forEach((r) => { const b = byP[r.product]; if (b) { b.done++; if (r.verdict === 'pass') b.pass++; if (r.verdict === 'fail') b.fail++; } });
    $('#agProds').innerHTML = Object.entries(byP).map(([p, b]) => `<span class="ag-prod ${v.current && v.current.product === p ? 'on' : b.done === b.n ? (b.fail ? 'bad' : 'ok') : ''}"><i class="fa-solid ${PICON[p] || 'fa-cube'}"></i> ${esc(PNAME[p] || p)} <b>${b.done}/${b.n}</b></span>`).join('<i class="fa-solid fa-chevron-right sep"></i>');
    // the screens: one per lane (Admin Console, Merchant Portal and the phone run side by side)
    const scr = $('#agScreen'), lanes = v.lanes || [];
    const sig = lanes.map((l) => l.id).join('|') + `|${live}`;
    if (scr.dataset.sig !== sig) {
      scr.dataset.sig = sig;
      scr.className = `ag-screen lanes-${Math.min(lanes.length, 3)}`;
      scr.innerHTML = lanes.map((l) => {
        const last = [...S.events].reverse().find((e) => e.shot && e.lane === l.id);
        const src = live ? `/api/qa/live?src=run:${v.id}:${l.id}` : (last ? `/api/qa/agent/runs/${v.id}/shot/${last.shot}` : '');
        const head = `<div class="lane-h" data-lh="${esc(l.id)}"></div>`;
        return `<div class="lane" data-lane="${esc(l.id)}">${head}${l.kind === 'android'
          ? `<div class="phone"><div class="phone-notch"></div><img src="${src}" alt="live app screen"></div>`
          : `<div class="browser"><div class="browser-bar"><span></span><span></span><span></span><div class="browser-url">${esc(l.name)}</div></div><img src="${src}" alt="live browser"></div>`}</div>`;
      }).join('');
    }
    lanes.forEach((l) => { const h = $(`#agScreen [data-lh="${l.id}"]`); if (!h) return;
      h.className = `lane-h ${l.state}`;
      h.innerHTML = `<i class="fa-solid ${PICON[(l.current || {}).product || l.product] || 'fa-cube'}"></i> <b>${esc(l.name)}</b> <span>${l.done}/${l.total}</span>
        <small>${l.current ? esc(l.current.title) : l.state === 'done' ? 'finished' : 'waiting'}</small>`; });
    const active = lanes.filter((l) => l.state === 'running').length;
    const secs = Math.round(((v.finished || Date.now() / 1000) - v.started));
    $('#agNow').innerHTML = live ? `<span class="eyebrow">${active} product${active === 1 ? '' : 's'} running side by side · ${v.results.length} of ${v.items.length} cases done · ${secs}s</span>`
      : `<span class="eyebrow">Run finished in ${secs}s</span><b>${v.summary.pass} of ${v.summary.total} passed</b>`;
    // ask box
    const ask = $('#agAsk');
    if (v.state === 'waiting' && v.question) {
      if (ask.hidden || ask.dataset.q !== v.question) {
        ask.hidden = false; ask.dataset.q = v.question;
        ask.innerHTML = `<div class="ask-h"><i class="fa-solid fa-hand"></i> The runner needs you</div><p>${esc(v.question)}</p>
          <div class="ask-row"><input class="input" id="agAns" placeholder="Type the answer (e.g. the OTP)" autocomplete="off"><button class="btn btn-primary" id="agSend">Send</button></div>`;
        const send = async () => { const t = $('#agAns').value.trim(); if (!t) return; await api(`/api/qa/agent/runs/${v.id}/answer`, { method: 'POST', body: JSON.stringify({ text: t }) }); ask.hidden = true; ask.dataset.q = ''; };
        $('#agSend').onclick = send; $('#agAns').onkeydown = (e) => { if (e.key === 'Enter') send(); }; $('#agAns').focus();
      }
    } else { ask.hidden = true; ask.dataset.q = ''; }
    // feed (newest first, last 60)
    const ev = S.events.filter((e) => e.kind !== 'note' || true).slice(-60).reverse();
    $('#agFeed').innerHTML = ev.map((e) => feedRow(v.id, e)).join('') || '<div class="empty">Waiting for the first step…</div>';
    $$('#agFeed [data-shot]').forEach((a) => a.onclick = () => shotModal(v.id, a.dataset.shot, a.dataset.t));
    // results
    const s = v.summary;
    $('#agSum').innerHTML = `<span class="pill passing">${s.pass} passed</span> <span class="pill failed">${s.fail} failed</span> <span class="pill p2">${s.blocked} blocked</span>${s.skipped ? ` <span class="pill draft">${s.skipped} skipped</span>` : ''} <span class="pill draft">${s.total - v.results.length} to go</span>`;
    const resBy = Object.fromEntries(v.results.map((r) => [r.case, r]));
    const curIds = new Set(lanes.filter((l) => l.current).map((l) => l.current.id));
    $('#agResults').innerHTML = `<table class="wn-table"><tbody>${v.items.map((i) => { const r = resBy[i.id]; const isCur = curIds.has(i.id); const vv = r && VERDICT[r.verdict];
      return `<tr class="${isCur ? 'cur' : ''}"><td class="nowrap"><i class="fa-solid ${PICON[i.product]}"></i> ${esc(PNAME[i.product])}</td><td><b>${esc(i.id)}</b> ${esc(i.title)}${r && r.replayed ? ` <span class="tag live-tag" title="Replayed ${r.replayed} learned actions without the model, then Claude checked the results"><i class="fa-solid fa-bolt"></i> learned path · ${r.seconds}s</span>` : r && r.seconds ? ` <span class="tag">${r.seconds}s</span>` : ''}${r ? `<small>${esc(r.summary || '')}</small>` : ''}
        ${r && r.checks && r.checks.length ? `<div class="checks">${r.checks.map((c) => `<span class="chk-i ${c.ok ? 'ok' : 'bad'}" title="${esc(c.evidence || '')}"><i class="fa-solid ${c.ok ? 'fa-check' : 'fa-xmark'}"></i> ${esc(c.expected)}</span>`).join('')}</div>` : ''}</td>
        <td class="nowrap">${r ? `<span class="pill ${vv[1]}">${vv[0]}</span>${r.final ? ` <button class="btn btn-ghost btn-sm" data-fs="${esc(r.final)}" data-t="${esc(i.title)}"><i class="fa-regular fa-image"></i></button>` : ''}` : isCur ? '<span class="pill running"><span class="dot"></span> running</span>' : '<span class="pill draft">queued</span>'}</td></tr>`; }).join('')}</tbody></table>`;
    $$('#agResults [data-fs]').forEach((b) => b.onclick = () => shotModal(v.id, b.dataset.fs, b.dataset.t));
  }
  function feedRow(rid, e) {
    const t = new Date(e.t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const shot = e.shot ? `<button class="feed-shot" data-shot="${esc(e.shot)}" data-t="${esc(e.text)}"><img src="/api/qa/agent/runs/${esc(rid)}/shot/${esc(e.shot)}" loading="lazy" alt=""></button>` : '';
    if (e.kind === 'step') return `<div class="feed step">${shot}<div><b>${esc(e.text)}</b>${e.thought ? `<small>${esc(e.thought)}</small>` : ''}</div><time>${t}</time></div>`;
    if (e.kind === 'check') return `<div class="feed check ${e.ok ? 'ok' : 'bad'}"><i class="fa-solid ${e.ok ? 'fa-circle-check' : 'fa-circle-xmark'}"></i><div><b>${esc(e.text)}</b>${e.evidence ? `<small>${esc(e.evidence)}</small>` : ''}</div><time>${t}</time></div>`;
    if (e.kind === 'result') { const v = VERDICT[e.verdict] || ['', 'draft']; return `<div class="feed result ${e.verdict}"><span class="pill ${v[1]}">${v[0]}</span><div>${esc(e.text)}</div><time>${t}</time></div>`; }
    if (e.kind === 'case') return `<div class="feed case"><i class="fa-solid fa-flag-checkered"></i><div><b>${esc(e.text)}</b><small>${esc(PNAME[e.product] || '')} · ${e.step_count || 0} steps written</small></div><time>${t}</time></div>`;
    if (e.kind === 'product') return `<div class="feed product"><i class="fa-solid ${PICON[e.product] || 'fa-cube'}"></i><div><b>${esc(e.text)}</b></div><time>${t}</time></div>`;
    if (e.kind === 'note') return `<div class="feed note"><i class="fa-solid fa-brain"></i><div>Remembered <b>${esc(e.text)}</b> for later cases</div><time>${t}</time></div>`;
    if (e.kind === 'ask') return `<div class="feed ask"><i class="fa-solid fa-hand"></i><div><b>Asked you:</b> ${esc(e.text)}</div><time>${t}</time></div>`;
    return `<div class="feed ${e.kind}"><i class="fa-solid fa-circle-info"></i><div>${esc(e.text)}</div><time>${t}</time></div>`;
  }

  // ═══════════════════════════════════════════════════════════════════════════ DEVICES ═══
  async function loadDevices() {
    clearTimeout(S.devTimer);
    let st; try { st = await api('/api/qa/devices'); } catch (e) { return toast(e.message, 'err'); }
    const sig = JSON.stringify(st) + S.devSel;
    if (sig === S.devSig && $('#dvMain').innerHTML) { S.devTimer = setTimeout(() => $$('.nav-item.active')[0]?.dataset.view === 'devices' && loadDevices(), 5000); return; }
    S.devSig = sig;
    S.dev = st;
    const devs = st.devices || [];
    if (!devs.find((d) => d.id === S.devSel)) S.devSel = (devs.find((d) => d.mine && d.booted) || devs[0] || {}).id;
    const d = devs.find((x) => x.id === S.devSel);
    const booting = (st.laptops || []).some((l) => l.booting.length);
    $('#dvMain').innerHTML = `<div class="dv-grid">
      <div class="card dv-phone-card">${d ? `<div class="dv-title"><b>${esc(d.model)}</b><small>${esc(d.host)}${d.owner ? ` · ${esc(d.owner)}` : ''}</small></div>
        ${d.booted ? `<div class="phone big"><div class="phone-notch"></div><img id="dvScreen" src="/api/qa/live?src=device:${encodeURIComponent(d.id)}&t=${Date.now()}" alt="phone screen" title="Click to tap"></div>
        <div class="dv-ctrl"><button class="btn btn-ghost btn-sm" data-k="back"><i class="fa-solid fa-arrow-left"></i> Back</button><button class="btn btn-ghost btn-sm" data-k="home"><i class="fa-solid fa-house"></i> Home</button>
          <button class="btn btn-ghost btn-sm" data-sw="up"><i class="fa-solid fa-angles-up"></i></button><button class="btn btn-ghost btn-sm" data-sw="down"><i class="fa-solid fa-angles-down"></i></button></div>
        <div class="ask-row"><input class="input" id="dvType" placeholder="Type into the focused field"><button class="btn btn-ghost btn-sm" id="dvTypeGo">Type</button></div>`
        : d.state === 'unauthorized' ? '<div class="empty"><i class="fa-solid fa-hand-pointer" style="font-size:36px;opacity:.5"></i><p>Look at the phone: tap <b>Allow</b> on “Allow USB debugging?” (tick “Always allow from this computer”).</p></div>'
        : '<div class="empty"><i class="fa-solid fa-spinner fa-spin"></i><p>Android is still starting on this device…</p></div>'}
        ${d.locked ? '<p class="hint-line" style="color:var(--red-500,#b91c1c)"><i class="fa-solid fa-lock"></i> The phone is locked — unlock it, or set its screen lock to None/Swipe for testing.</p>' : ''}`
        : `<div class="empty"><i class="fa-solid fa-mobile-screen-button" style="font-size:42px;opacity:.4"></i><p>${booting ? 'An emulator is starting — about a minute.' : 'No phone is connected yet.'}</p>
           <p class="hint-line">Plug your test phone (with the testing builds installed) into your laptop by USB, then <b>Connect my laptop</b> on the right. The runner drives the real apps on it — no emulator needed.</p></div>`}</div>
      <div class="dv-side">
        <div class="card"><div class="card-h"><h3><i class="fa-solid fa-laptop"></i> Laptops lending phones</h3><button class="btn btn-primary btn-sm" id="dvPair"><i class="fa-solid fa-link"></i> Connect my laptop</button></div>
          <div id="dvPairBox"></div>
          ${(st.laptops || []).map((l) => `<div class="dv-lap"><div><b><i class="fa-solid ${l.id === 'local' ? 'fa-server' : 'fa-laptop'}"></i> ${esc(l.host)}</b><small>${l.owner ? esc(l.owner) : ''}${l.os ? ` · ${esc(l.os)}` : ''}</small></div>
            <button class="btn btn-ghost btn-sm" data-wifi="${esc(l.id)}" title="Add a phone over Wi-Fi through this laptop"><i class="fa-solid fa-wifi"></i> Add phone over Wi-Fi</button>
            ${[...new Set((l.found || []).map((f) => f.addr.split(':')[0]))].map((ip) => `<div class="dv-found"><i class="fa-solid fa-wifi"></i> A phone at <b>${esc(ip)}</b> has Wireless debugging on but is not paired with this laptop yet.
              <button class="btn btn-primary btn-sm" data-wifi="${esc(l.id)}" data-ip="${esc(ip)}">Pair it</button></div>`).join('')}
            <div class="dv-avds">${l.avds.map((a) => l.running.includes(a) ? `<span class="tag ok-tag"><i class="fa-solid fa-circle"></i> ${esc(a)}</span>`
              : l.booting.includes(a) ? `<span class="tag"><i class="fa-solid fa-spinner fa-spin"></i> ${esc(a)}</span>`
              : `<button class="btn btn-ghost btn-sm" data-boot="${esc(l.id)}" data-avd="${esc(a)}"><i class="fa-solid fa-power-off"></i> ${esc(a)}</button>`).join('') || '<small>no emulators</small>'}</div></div>`).join('') || '<div class="hint-line">No laptop connected.</div>'}
          <div id="dvWifiBox"></div>
        </div>
        <div class="card"><div class="card-h"><h3><i class="fa-solid fa-mobile-retro"></i> Phones &amp; emulators</h3></div>
          ${devs.map((x) => `<button class="dv-dev ${x.id === S.devSel ? 'on' : ''}" data-dev="${esc(x.id)}"><i class="fa-solid ${x.kind === 'emulator' ? 'fa-display' : 'fa-mobile-screen-button'}"></i><div><b>${esc(x.model)}</b><small>${x.kind === 'phone' ? `${x.link === 'wifi' ? '<i class="fa-solid fa-wifi"></i> Wi-Fi' : '<i class="fa-brands fa-usb"></i> USB'}${x.android ? ` · Android ${esc(x.android)}` : ''} · ` : 'emulator · '}${esc(x.host)}${x.state === 'unauthorized' ? ' · <b>allow USB debugging on the phone</b>' : x.state === 'busy' ? ' · <b>not answering — restart it</b>' : x.locked ? ' · <b>locked</b>' : x.booted ? '' : ' · starting'}</small></div>
            <span class="dv-apps">${['customer_app', 'biz_app'].map((p) => `<i class="fa-solid ${PICON[p]} ${x.installed[p] ? 'have' : ''}" title="${PNAME[p]}: ${x.installed[p] ? 'installed' : 'not installed'}"></i>`).join('')}</span></button>`).join('') || '<div class="hint-line">None yet.</div>'}
          ${d && d.kind === 'phone' && d.booted ? `<div class="dv-sub">Connection</div><div class="dv-app"><i class="fa-solid ${d.link === 'wifi' ? 'fa-wifi' : 'fa-plug'}"></i><div><b>${d.link === 'wifi' ? 'Over Wi-Fi' : 'USB cable'}</b><small>${d.link === 'wifi' ? esc(d.serial) : 'Move it to Wi-Fi and the cable can go (phone and laptop on the same Wi-Fi)'}</small></div>
            ${d.link === 'wifi' ? `<button class="btn btn-ghost btn-sm" data-wforget="${esc(d.serial)}">Forget</button>` : '<button class="btn btn-ghost btn-sm" id="dvToWifi"><i class="fa-solid fa-wifi"></i> Switch to Wi-Fi</button>'}</div>` : ''}
          ${d ? `<div class="dv-sub">On this phone</div>${['customer_app', 'biz_app'].map((p) => { const pkg = d.installed[p], m = (st.apks || {})[p] || {};
            return `<div class="dv-app"><i class="fa-solid ${PICON[p]}"></i><div><b>${PNAME[p]}</b><small>${pkg ? `${esc(pkg)}${m.version && m.package === pkg ? ` · v${esc(m.version)}` : ''}` : 'not installed'}</small></div>
              ${pkg ? `<button class="btn btn-ghost btn-sm" data-launch="${p}"><i class="fa-solid fa-play"></i> Open</button>` : ''}</div>`; }).join('')}` : ''}</div>
        <div class="card"><div class="card-h"><h3><i class="fa-solid fa-box-archive"></i> App builds</h3></div>
          <p class="hint-line">Upload the latest build (Firebase App Distribution .apk) once; install it on any connected phone.</p>
          <div id="dvApks"><div class="empty"><i class="fa-solid fa-spinner fa-spin"></i></div></div>
          <label class="btn btn-ghost btn-sm" style="margin-top:8px"><i class="fa-solid fa-upload"></i> Upload an APK<input type="file" id="dvUp" accept=".apk" hidden></label></div>
      </div></div>`;
    $('#dvPair').onclick = pairLaptop;
    $$('#dvMain [data-wifi]').forEach((b) => b.onclick = () => wifiForm(b.dataset.wifi, b.dataset.ip));
    const tw = $('#dvToWifi'); if (tw) tw.onclick = async () => { tw.disabled = true; tw.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Switching';
      try { const r = await wifi({ where: d.where, action: 'from_usb', serial: d.serial }); toast(`On Wi-Fi: ${r.out} — you can unplug the cable`); } catch (e) { toast(e.message, 'err'); } S.devSig = ''; loadDevices(); };
    $$('#dvMain [data-wforget]').forEach((b) => b.onclick = async () => { try { await wifi({ where: d.where, action: 'forget', addr: b.dataset.wforget }); toast('Disconnected'); } catch (e) { toast(e.message, 'err'); } S.devSig = ''; loadDevices(); });
    $$('#dvMain [data-boot]').forEach((b) => b.onclick = async () => { b.disabled = true; try { await api('/api/qa/devices/boot', { method: 'POST', body: JSON.stringify({ where: b.dataset.boot, avd: b.dataset.avd }) }); toast(`Starting ${b.dataset.avd}`); } catch (e) { toast(e.message, 'err'); } loadDevices(); });
    $$('#dvMain [data-dev]').forEach((b) => b.onclick = () => { S.devSel = b.dataset.dev; loadDevices(); });
    S.devTimer = setTimeout(() => $$('.nav-item.active')[0]?.dataset.view === 'devices' && !S.devBusy && loadDevices(), booting || !devs.length || (d && !d.booted) ? 4000 : 5000);
    const scr = $('#dvScreen');
    if (scr) scr.onclick = (e) => { const r = scr.getBoundingClientRect(); ctrl({ action: 'tap', fx: (e.clientX - r.left) / r.width, fy: (e.clientY - r.top) / r.height }); };
    $$('#dvMain [data-k]').forEach((b) => b.onclick = () => ctrl({ action: b.dataset.k }));
    $$('#dvMain [data-sw]').forEach((b) => b.onclick = () => ctrl({ action: 'swipe', dir: b.dataset.sw }));
    $$('#dvMain [data-launch]').forEach((b) => b.onclick = () => ctrl({ action: 'launch', product: b.dataset.launch }));
    const tg = $('#dvTypeGo'); if (tg) tg.onclick = () => { ctrl({ action: 'type', text: $('#dvType').value }); $('#dvType').value = ''; };
    const up = $('#dvUp'); if (up) up.onchange = () => uploadApk(up.files[0]);
    drawApks();
  }
  const wifi = (body) => api('/api/qa/devices/wifi', { method: 'POST', body: JSON.stringify(body) });
  function wifiForm(where, ip) {
    S.devBusy = true;
    $('#dvWifiBox').innerHTML = `<div class="dv-pair">
      <p><b>Phone over Wi-Fi</b> — Android 11+, phone and this laptop on the same Wi-Fi.</p>
      <p><b>1.</b> On the phone: Developer options → <b>Wireless debugging</b> → <b>Pair device with pairing code</b>. Keep that screen open — the address fills in here by itself; type the 6-digit code:</p>
      <div class="ask-row"><input class="input" id="wfPairAddr" placeholder="IP address & port, e.g. 127.0.0.1:37155"><input class="input" id="wfCode" placeholder="6-digit code" maxlength="6" style="max-width:120px"><button class="btn btn-primary btn-sm" id="wfPair">Pair</button></div>
      <p><b>2.</b> Back on the Wireless debugging screen, type the <b>IP address & Port</b> shown at the top (a different port):</p>
      <div class="ask-row"><input class="input" id="wfAddr" placeholder="e.g. 127.0.0.1:41235"><button class="btn btn-primary btn-sm" id="wfConn">Connect</button></div>
      <p class="hint-line">Pair once per laptop; after that the helper reconnects by itself. Already on USB? Pick the phone below and use <b>Switch to Wi-Fi</b> instead (works on older Android too).</p></div>`;
    const go = async (btn, body, ok) => { btn.disabled = true; try { await wifi({ where, ...body }); toast(ok); return true; } catch (e) { toast(e.message, 'err'); return false; } finally { btn.disabled = false; } };
    $('#wfPair').onclick = async () => {
      const b = $('#wfPair'); b.disabled = true;
      try {
        const r = await wifi({ where, action: 'pair', addr: $('#wfPairAddr').value, code: $('#wfCode').value });
        if (r.out && /connected/.test(JSON.stringify(r))) { toast('Paired and connected over Wi-Fi'); S.devBusy = false; S.devSig = ''; clearInterval(S.wfPoll); setTimeout(loadDevices, 1500); return; }
        toast('Paired — now connect (step 2)'); $('#wfAddr').value = $('#wfPairAddr').value.split(':')[0] + ':'; $('#wfAddr').focus();
      } catch (e) { toast(e.message, 'err'); } finally { b.disabled = false; }
    };
    // the phone announces itself while its "Pair device with pairing code" screen is open: fill the address in
    if (ip) { $('#wfPairAddr').value = ip + ':'; $('#wfAddr').value = ip + ':'; }
    clearInterval(S.wfPoll);
    S.wfPoll = setInterval(async () => {
      if (!$('#wfPairAddr')) return clearInterval(S.wfPoll);
      let st; try { st = await api('/api/qa/devices'); } catch { return; }
      const lap = (st.laptops || []).find((l) => l.id === where); if (!lap) return;
      const pick = (kind) => (lap.found || []).find((f) => f.kind === kind && (!ip || f.addr.startsWith(ip + ':')));
      const pr = pick('pairing'), cn = pick('connect');
      if (pr && $('#wfPairAddr').value !== pr.addr) { $('#wfPairAddr').value = pr.addr; $('#wfCode').focus(); toast('Found the phone’s pairing screen — type the 6-digit code'); }
      if (cn && !/:\d+$/.test($('#wfAddr').value)) $('#wfAddr').value = cn.addr;
    }, 2000);
    $('#wfConn').onclick = async () => { if (await go($('#wfConn'), { action: 'connect', addr: $('#wfAddr').value }, 'Connected over Wi-Fi')) { S.devBusy = false; S.devSig = ''; setTimeout(loadDevices, 1500); } };
    setTimeout(() => { S.devBusy = false; }, 180000);
  }
  async function pairLaptop() {
    let r; try { r = await api('/api/qa/helper/pair', { method: 'POST', body: '{}' }); } catch (e) { return toast(e.message, 'err'); }
    S.devBusy = true;
    $('#dvPairBox').innerHTML = `<div class="dv-pair">
      <p><b>1.</b> Plug the test phone into your laptop by USB. On the phone: Settings → About → tap <b>Build number</b> 7 times, then Developer options → <b>USB debugging</b> on (Xiaomi/POCO: also <b>USB debugging (Security settings)</b>). The laptop needs <code>adb</code> (Android platform-tools).</p>
      <p><b>2.</b> <a href="${esc(r.download)}" download><i class="fa-solid fa-download"></i> Download phone_helper.py</a> (Python 3, nothing to install).</p>
      <p><b>3.</b> Run this in the folder you downloaded it to, and leave it running:</p>
      <div class="dv-cmd"><code id="dvCmd">${esc(r.command)}</code><button class="btn btn-ghost btn-sm" id="dvCopy"><i class="fa-regular fa-copy"></i></button></div>
      <p class="hint-line">Tap <b>Allow</b> when the phone asks “Allow USB debugging?”. It appears here within a few seconds; cases you run use your own phone first. Keep the phone unlocked (or set screen lock to None for testing). Windows: <code>python</code> instead of <code>python3</code>.</p></div>`;
    $('#dvCopy').onclick = () => { navigator.clipboard.writeText(r.command).then(() => toast('Copied')); };
    setTimeout(() => { S.devBusy = false; }, 60000);
  }
  async function ctrl(body) { try { await api('/api/qa/devices/control', { method: 'POST', body: JSON.stringify({ ...body, device: S.devSel }) }); } catch (e) { toast(e.message, 'err'); } }
  async function drawApks() {
    let d; try { d = await api('/api/qa/devices/downloads'); } catch { return; }
    const el = $('#dvApks'); if (!el) return;
    const dev = (S.dev.devices || []).find((x) => x.id === S.devSel);
    el.innerHTML = d.apks.length ? d.apks.map((a) => `<div class="dv-apk"><div><b>${esc(a.label || a.name)}</b><small>${esc(a.package || '?')} · v${esc(a.version || '?')} · ${a.mb} MB · ${ago(a.modified)}</small></div>
      <select class="select" data-p>${PRODUCTS.filter(([p]) => p.endsWith('_app')).map(([p, n]) => `<option value="${p}" ${a.product === p ? 'selected' : ''}>${n}</option>`).join('')}</select>
      <button class="btn btn-primary btn-sm" data-f="${esc(a.file)}" ${dev && dev.booted ? `title="Install on ${esc(dev.model)}"` : 'disabled title="Connect a phone first"'}>Install</button></div>`).join('') : '<div class="hint-line">No builds uploaded yet.</div>';
    $$('#dvApks [data-f]').forEach((b) => b.onclick = async () => {
      const prod = $('[data-p]', b.parentElement).value; b.disabled = true; b.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Installing'; S.devBusy = true;
      try { const m = await api('/api/qa/devices/install', { method: 'POST', body: JSON.stringify({ file: b.dataset.f, product: prod, device: S.devSel }) }); toast(`${PNAME[m.product]} ${m.version || ''} installed — its knowledge graph is being refreshed`); }
      catch (e) { toast(e.message, 'err'); }
      S.devBusy = false; loadDevices();
    });
  }
  async function uploadApk(file) {
    if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    toast(`Uploading ${file.name}…`);
    try { const r = await fetch('/api/qa/devices/upload', { method: 'POST', body: fd }); const j = await r.json(); if (!r.ok) throw new Error(j.detail || r.status); toast(`${j.name} uploaded — install it on a phone`); drawApks(); }
    catch (e) { toast(e.message, 'err'); }
  }

  // live badge in the rail even when another view is open
  setInterval(async () => { try { const d = await api('/api/qa/agent/runs'); $('#navAgentLive').hidden = !d.current; if (d.current && !S.run) S.run = d.current.id; } catch { /* ignore */ } }, 5000);
  loadScopesQuiet();
})();
