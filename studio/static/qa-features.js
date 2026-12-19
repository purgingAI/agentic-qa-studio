/* Product models in the Test Studio: the product switch, Jira Tickets and What's New.
 *
 * Loaded after app.js and built from its pieces ($, esc, api, toast, showView, VIEW_META) and its
 * styles (card, stat, pill, tag, btn, modal), so the new screens look and behave like the rest.
 * Test cases written for a ticket are saved into the normal Test Cases list (requirement = Jira key).
 */
(() => {
  const QA = { product: null, products: [], tickets: null, ticket: null, wn: null, days: 14 };
  const qa = (p) => `/api/qa/products/${QA.product}${p}`;
  const date = (t) => t ? new Date(t * 1000).toLocaleDateString([], { day: '2-digit', month: 'short', year: 'numeric' }) : '';
  // the Test Studio's module list is fixed; the model's finer modules fold into the nearest one
  const MODULE_MAP = { 'Refunds': 'Transactions', 'Cashier Management': 'User Management', 'Profile & Security': 'User Management',
    'QR Codes': 'Cross-cutting', 'Documents': 'Cross-cutting', 'Alert Dialog': 'Cross-cutting', 'Date Filter': 'Cross-cutting', 'Other': 'Cross-cutting' };

  VIEW_META.tickets = ['Jira Tickets', 'Paste a ticket link — get test cases for it, then test the flow'];
  VIEW_META.whatsnew = ["What's New", 'Recent changes on env/dev — test the riskiest first'];
  const baseShow = showView;
  showView = function (name) {                                   // eslint-disable-line no-global-assign
    baseShow(name);
    if (name === 'tickets') loadTickets();
    if (name === 'whatsnew') loadWhatsNew();
  };

  // ── product switch ─────────────────────────────────────────────────────────────────
  async function loadProducts() {
    try { const d = await api('/api/qa/products'); QA.products = d.products; } catch { return; }
    let want = null; try { want = localStorage.getItem('qa-product'); } catch { /* private window */ }
    const live = QA.products.filter((p) => p.status === 'live');
    QA.product = (live.find((p) => p.id === want) || live[0] || {}).id;
    $('#productSwitch').innerHTML = QA.products.map((p) =>
      `<option value="${esc(p.id)}" ${p.status !== 'live' ? 'disabled' : ''} ${p.id === QA.product ? 'selected' : ''}>${esc(p.name)}${p.status !== 'live' ? ' (coming soon)' : ''}</option>`).join('');
    $('#productSwitch').onchange = (e) => {
      QA.product = e.target.value; try { localStorage.setItem('qa-product', QA.product); } catch { /* ignore */ }
      QA.tickets = QA.ticket = QA.wn = null;
      toast(`Switched to ${e.target.selectedOptions[0].textContent}`);
      const v = $$('.nav-item.active')[0]; if (v) showView(v.dataset.view);
      counts();
    };
    counts();
  }
  async function counts() {
    try { const t = await api(qa('/tickets')); $('#navCountTickets').textContent = t.tickets.length; } catch { /* ignore */ }
    try { const w = await api(qa(`/whatsnew?days=${QA.days}`)); $('#navCountNew').textContent = w.totals.features; QA.wn = w; } catch { /* ignore */ }
  }

  // ── small modal (same look as the editor) ────────────────────────────────────────────
  function modal(title, body, foot = '') {
    $('#qaTitle').innerHTML = title; $('#qaBody').innerHTML = body; $('#qaFoot').innerHTML = foot;
    $('#qaOverlay').classList.add('show');
  }
  const closeModal = () => $('#qaOverlay').classList.remove('show');
  document.addEventListener('click', (e) => { if (e.target.closest('[data-qa-close]') || e.target.id === 'qaOverlay') closeModal(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

  // ════════════════════════════════════════════════════════════════════ JIRA TICKETS ═══
  async function loadTickets() {
    try { QA.tickets = await api(qa('/tickets')); } catch (e) { $('#tkMain').innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; }
    const j = $('#tkJira');
    j.className = QA.tickets.jira ? 'pill passing' : 'btn btn-ghost btn-sm';
    j.innerHTML = QA.tickets.jira ? '<span class="dot"></span>Jira connected' : '<i class="fa-brands fa-jira"></i> Connect Jira';
    j.onclick = QA.tickets.jira ? null : () => loginDialog('jira');
    $('#tkText').hidden = QA.tickets.jira;
    $('#navCountTickets').textContent = QA.tickets.tickets.length;
    $('#tkList').innerHTML = QA.tickets.tickets.length ? QA.tickets.tickets.map((t) => {
      const s = t.last;
      return `<button class="ticket-row ${QA.ticket && QA.ticket.key === t.key ? 'active' : ''}" data-k="${esc(t.key)}">
        <b>${esc(t.key)}</b><span>${esc(t.summary)}</span>
        <small>${t.cases} test case${t.cases === 1 ? '' : 's'}${s ? ` · last run ${s.pass}/${s.total} passed` : ''}</small></button>`;
    }).join('') : '<div class="hint-box">No tickets yet. Paste a link above to start.</div>';
    $$('#tkList .ticket-row').forEach((b) => b.onclick = () => openTicket(b.dataset.k));
    if (!QA.ticket) $('#tkMain').innerHTML = `<div class="card empty-steps">
      <h3>How it works</h3>
      <ol><li>Paste a Jira ticket link.</li><li>The tool finds the code that delivered it — screens, APIs and existing tests.</li>
      <li><b>Generate test cases</b> from the ticket, or <b>upload</b> your own sheet.</li><li>Tick the ones to keep, then <b>Test this flow</b> and mark each Pass or Fail.</li></ol></div>`;
  }
  $('#tkOpen').onclick = openFromBox;
  $('#tkLink').onkeydown = (e) => { if (e.key === 'Enter') openFromBox(); };
  async function openFromBox() {
    const link = $('#tkLink').value.trim(); if (!link) return $('#tkLink').focus();
    const b = $('#tkOpen'); b.disabled = true; b.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Opening';
    try {
      QA.ticket = await api(qa('/tickets/open'), { method: 'POST', body: JSON.stringify({ link, text: $('#tkText').value }) });
      $('#tkLink').value = ''; $('#tkText').value = '';
      await loadTickets(); drawTicket();
    } catch (e) { toast(e.message, 'err'); }
    b.disabled = false; b.innerHTML = '<i class="fa-solid fa-arrow-right"></i> Open';
  }
  async function openTicket(key, text = '') {
    showView('tickets');
    try { QA.ticket = await api(qa(`/tickets/${encodeURIComponent(key)}`)); }
    catch { try { QA.ticket = await api(qa('/tickets/open'), { method: 'POST', body: JSON.stringify({ link: key, text }) }); } catch (e) { return toast(e.message, 'err'); } }
    await loadTickets(); drawTicket();
  }

  function drawTicket() {
    const t = QA.ticket, tk = t.ticket, c = t.code, app = t.platform && t.platform.id === 'merchant_app';
    const keep = t.cases.filter((x) => x.status === 'accepted');
    const lastRun = (t.runs || []).slice(-1)[0];
    $('#tkMain').innerHTML = `
      <div class="card ticket-card">
        <div class="ticket-head">
          <div><a href="${esc(tk.url)}" target="_blank" rel="noopener" class="ticket-key">${esc(t.key)} <i class="fa-solid fa-arrow-up-right-from-square"></i></a>
            <h3>${esc(tk.summary)}</h3>
            <div class="ticket-meta">${[tk.type, tk.status, tk.priority, tk.assignee].filter(Boolean).map((x) => `<span class="tag">${esc(x)}</span>`).join(' ')}</div></div>
          ${lastRun && lastRun.summary ? `<div class="run-score"><b>${lastRun.summary.pass}/${lastRun.summary.total}</b><span>passed last run</span></div>` : ''}
        </div>
        <div class="ticket-facts">
          <div><span>Code for this ticket</span><b>${c.linked ? `${c.commits.length} commits, ${c.files.length} files` : 'No commit mentions this key'}</b>${c.recent_on_dev ? '<small class="warn-text">Changed on env/dev in the last 30 days</small>' : ''}</div>
          <div><span>Modules${c.modules_guessed ? ' (guessed)' : ''}</span><b>${c.modules.map(esc).join(', ') || '—'}</b></div>
          <div><span>APIs changed</span><b>${c.endpoints.length || '—'}</b></div>
          <div><span>${app ? 'Platform' : 'Existing automated tests nearby'}</span><b>${app ? esc(t.platform.name) : (t.related.length || '—')}</b></div>
        </div>
        ${app ? `<div class="platform-note"><i class="fa-solid fa-mobile-screen-button"></i><div><b>This is a ${esc(t.platform.name)} ticket</b> — ${esc(t.platform.why)}.
          Its screens are in the mobile app, so the Merchant Portal is not opened for it. Test cases are written for the app; the backend checks still apply.</div></div>` : ''}
        ${c.other_product_files ? `<div class="hint-line" style="margin-top:8px">${c.other_product_files} file${c.other_product_files === 1 ? '' : 's'} changed under this key belong to other products (e.g. bank payouts) and are left out.</div>` : ''}
        ${tk.description ? `<details class="ticket-desc"><summary>Ticket description</summary><div>${esc(tk.description).replace(/\n/g, '<br>')}</div></details>` : ''}
        <div class="ticket-actions">
          <button class="btn btn-primary" id="tkGen"><i class="fa-solid fa-wand-magic-sparkles"></i> Generate test cases</button>
          <label class="btn btn-ghost"><i class="fa-solid fa-file-arrow-up"></i> Upload test cases<input type="file" id="tkUpload" accept=".xlsx,.csv" hidden></label>
          <span class="spacer"></span>
          <button class="btn btn-ghost" id="tkSave" ${keep.length ? '' : 'disabled'}><i class="fa-regular fa-floppy-disk"></i> Save to Test Cases</button>
          <button class="btn btn-primary" id="tkRun" ${keep.length ? '' : 'disabled'}><i class="fa-solid fa-play"></i> Test this flow (${keep.length})</button>
          <a class="btn btn-ghost" href="${qa(`/tickets/${t.key}/export`)}"><i class="fa-solid fa-file-excel"></i> Export</a>
        </div>
      </div>
      <div id="tkFlow"></div>
      <div class="case-list-head"><b>Test cases (${t.cases.length})</b>${t.cases.length ? '<span class="hint">Tick the ones to keep. Click a case to see its steps.</span>' : ''}</div>
      <div class="cases" id="tkCases">${t.cases.length ? t.cases.map(caseRow).join('') : '<div class="hint-box">No test cases yet — generate them or upload your sheet.</div>'}</div>`;
    $('#tkGen').onclick = generate;
    $('#tkUpload').onchange = (e) => upload(e.target.files[0]);
    $('#tkSave').onclick = saveToCases;
    $('#tkRun').onclick = startFlow;
    $$('#tkCases .qa-case').forEach((el) => {
      el.querySelector('.qa-case-head').onclick = (e) => { if (!e.target.closest('input,button')) el.classList.toggle('open'); };
      el.querySelector('input[type=checkbox]').onchange = (e) => setCase(el.dataset.c, { status: e.target.checked ? 'accepted' : 'draft' });
      el.querySelector('[data-del]').onclick = () => setCase(el.dataset.c, { delete: true });
    });
    $$('.ticket-row').forEach((r) => r.classList.toggle('active', r.dataset.k === t.key));
  }
  function caseRow(x) {
    const kind = { positive: 'Positive', negative: 'Negative', boundary: 'Boundary', role: 'Role / access', regression: 'Regression', e2e: 'End to end', functional: 'Functional' }[x.kind] || x.kind || '';
    return `<div class="case qa-case" data-c="${esc(x.id)}">
      <div class="qa-case-head">
        <input type="checkbox" ${x.status === 'accepted' ? 'checked' : ''} title="Keep this test case">
        <div class="qa-case-title"><b>${esc(x.title)}</b>
          <div class="qa-case-tags"><span class="tag">${esc(x.module || '—')}</span><span class="tag">${x.layer === 'BE' ? 'Backend / API' : 'Portal screen'}</span>
            <span class="tag">${esc(kind)}</span><span class="pill ${(x.priority || 'p2').toLowerCase()}">${esc(x.priority || 'P2')}</span>
            ${x.mutating ? '<span class="pill p2"><i class="fa-solid fa-triangle-exclamation"></i> changes data</span>' : ''}
            ${x.source === 'uploaded' ? '<span class="pill draft">from your sheet</span>' : x.verified ? '<span class="pill passing" title="Every screen and API it mentions exists in the code">checked against code</span>' : '<span class="pill p2" title="It mentions something the code does not have — read it before keeping it">please review</span>'}
            ${x.saved ? '<span class="pill generated">in Test Cases</span>' : ''}</div></div>
        <button class="icon-btn" data-del title="Remove"><i class="fa-regular fa-trash-can"></i></button>
      </div>
      <div class="qa-case-body">
        ${(x.preconditions || []).length ? `<div><h5>Before you start</h5><ul>${x.preconditions.map((s) => `<li>${esc(s)}</li>`).join('')}</ul></div>` : ''}
        <div><h5>Steps</h5><ol>${(x.steps || []).map((s) => `<li>${esc(s)}</li>`).join('')}</ol></div>
        <div><h5>Expected result</h5><ul>${(x.expected || []).map((s) => `<li>${esc(s)}</li>`).join('')}</ul></div>
        ${x.data ? `<div><h5>Test data</h5><p>${esc(x.data)}</p></div>` : ''}
      </div></div>`;
  }
  async function setCase(id, changes) {
    try { const t = await api(qa(`/tickets/${QA.ticket.key}/cases/${id}`), { method: 'POST', body: JSON.stringify(changes) }); QA.ticket = { ...t, related: QA.ticket.related }; drawTicket(); }
    catch (e) { toast(e.message, 'err'); }
  }
  async function generate() {
    const b = $('#tkGen'); b.disabled = true;
    b.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Writing test cases… (about a minute)';
    try {
      const t = await api(qa(`/tickets/${QA.ticket.key}/generate`), { method: 'POST', body: '{}' });
      QA.ticket = { ...t, related: QA.ticket.related }; drawTicket();
      const added = t.cases.slice(-t.added), ok = added.filter((x) => x.verified).length;
      toast(`${t.added} test cases written — ${ok} checked against the code, ${t.added - ok} to review`);
    } catch (e) { toast(e.message, 'err'); drawTicket(); }
  }
  async function upload(file) {
    if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    try {
      const r = await fetch(qa(`/tickets/${QA.ticket.key}/upload`), { method: 'POST', body: fd });
      const j = await r.json(); if (!r.ok) throw new Error(j.detail || r.status);
      QA.ticket = { ...j, related: QA.ticket.related }; drawTicket();
      toast(`${j.added} test cases read from ${file.name}`);
    } catch (e) { toast(e.message, 'err'); }
  }
  async function saveToCases() {
    const keep = QA.ticket.cases.filter((x) => x.status === 'accepted' && !x.saved);
    if (!keep.length) return toast('Every kept case is already in Test Cases');
    let n = 0;
    for (const x of keep) {
      const steps = (x.steps || []).map((s, i) => `${i + 1}. ${s}`).join('\n');
      const body = { name: x.title.slice(0, 140), module: MODULE_MAP[x.module] || x.module || 'Cross-cutting', priority: x.priority || 'P2',
        description: `For ${QA.ticket.key}: ${QA.ticket.ticket.summary}`.slice(0, 2000), prompt: steps + (x.data ? `\n\nTest data: ${x.data}` : ''),
        requirement: QA.ticket.key, preconditions: x.preconditions || [], expected: x.expected || [],
        tags: [QA.ticket.key, x.layer === 'BE' ? 'api' : 'ui', x.kind, ...(x.mutating ? ['mutating'] : [])].filter(Boolean) };
      if (!state.meta || !state.meta.modules.includes(body.module)) body.module = 'Cross-cutting';
      try { await api('/api/testcases', { method: 'POST', body: JSON.stringify(body) }); n++; await setCaseQuiet(x.id, { saved: true }); x.saved = true; }
      catch (e) { toast(`${x.title.slice(0, 40)}: ${e.message}`, 'err'); }
    }
    toast(`${n} test case${n === 1 ? '' : 's'} added to Test Cases (requirement ${QA.ticket.key})`);
    if (typeof loadCases === 'function') loadCases();
    drawTicket();
  }
  const setCaseQuiet = (id, changes) => api(qa(`/tickets/${QA.ticket.key}/cases/${id}`), { method: 'POST', body: JSON.stringify(changes) }).catch(() => null);

  // ── test this flow: one row per kept case, Pass / Fail / Blocked / Skip ──────────────
  async function startFlow() {
    const mut = QA.ticket.cases.filter((x) => x.status === 'accepted' && x.mutating).length;
    let include = false;
    if (mut) include = window.confirm(`${mut} of the kept cases change real data (refunds, payouts, users). Include them in this run?`);
    try { const run = await api(qa(`/tickets/${QA.ticket.key}/runs`), { method: 'POST', body: JSON.stringify({ include_mutating: include }) }); drawRun(run); }
    catch (e) { toast(e.message, 'err'); }
  }
  function drawRun(run) {
    const s = { pass: 0, fail: 0, blocked: 0, skip: 0, pending: 0 }; run.results.forEach((r) => s[r.result]++);
    const done = run.results.length - s.pending;
    $('#tkFlow').innerHTML = `<div class="card flow-card">
      <div class="flow-head"><b>Testing ${esc(QA.ticket.key)} — run ${esc(run.id)} on ${esc(run.env)}</b>
        <span class="spacer"></span><span class="pill passing">${s.pass} passed</span><span class="pill failed">${s.fail} failed</span><span class="pill p2">${s.blocked} blocked</span><span class="pill draft">${s.pending} to do</span></div>
      <div class="flow-bar"><i style="width:${run.results.length ? done / run.results.length * 100 : 0}%"></i></div>
      ${QA.ticket.related.length && !(QA.ticket.platform && QA.ticket.platform.id === 'merchant_app') ? `<details class="flow-auto"><summary>Also run existing automated portal tests? <span class="hint">(${QA.ticket.related.length} in these modules — pick only the ones you need)</span></summary>
        <div class="auto-list">${QA.ticket.related.map((x) => `<label><input type="checkbox" value="${esc(x.folder.replace(/^tests_pw\//, ''))}"> <b>${esc(x.id)}</b> ${esc(x.name)}${(x.tags || []).includes('mutating') ? ' <span class="pill p2">changes data</span>' : ''}</label>`).join('')}</div>
        <button class="btn btn-ghost btn-sm" id="tkAuto" disabled><i class="fa-solid fa-play"></i> Run selected</button></details>` : ''}
      ${run.results.map((r, i) => `<div class="flow-row ${r.result}" data-c="${esc(r.case)}"><span class="flow-n">${i + 1}</span>
        <div class="flow-title"><b>${esc(r.title)}</b>${r.note ? `<small>${esc(r.note)}</small>` : ''}</div>
        <div class="flow-btns">${['pass', 'fail', 'blocked', 'skip'].map((k) => `<button class="btn btn-sm ${r.result === k ? 'on-' + k : 'btn-ghost'}" data-r="${k}">${{ pass: 'Pass', fail: 'Fail', blocked: 'Blocked', skip: 'Skip' }[k]}</button>`).join('')}</div></div>`).join('')}
      ${s.pending ? '' : `<div class="flow-done"><i class="fa-solid ${s.fail ? 'fa-circle-xmark' : 'fa-circle-check'}"></i> Run finished: ${s.pass} of ${run.results.length} passed. <a class="btn btn-primary btn-sm" href="${qa(`/tickets/${QA.ticket.key}/export`)}"><i class="fa-solid fa-file-excel"></i> Export results</a></div>`}
    </div>`;
    $$('#tkFlow .flow-row').forEach((row) => $$('[data-r]', row).forEach((b) => b.onclick = async () => {
      let note = '';
      if (b.dataset.r === 'fail' || b.dataset.r === 'blocked') { note = window.prompt('What did you see?') || ''; if (b.dataset.r === 'fail' && !note.trim()) return toast('A fail needs a short note on what you saw', 'err'); }
      try { run = await api(qa(`/tickets/${QA.ticket.key}/runs/${run.id}/${row.dataset.c}`), { method: 'POST', body: JSON.stringify({ result: b.dataset.r, note }) }); drawRun(run); }
      catch (e) { toast(e.message, 'err'); }
    }));
    const auto = $('#tkAuto');
    if (auto) {
      const picked = () => $$('#tkFlow .auto-list input:checked').map((i) => i.value);
      $$('#tkFlow .auto-list input').forEach((i) => i.onchange = () => { const n = picked().length; auto.disabled = !n; auto.innerHTML = `<i class="fa-solid fa-play"></i> Run selected${n ? ` (${n})` : ''}`; });
      auto.onclick = () => { const f = picked(); if (f.length) { showView('cases'); window.startRun(f); } };   // the Studio's own run: confirms changes-data tests, opens Live Run
    }
    $('#tkFlow').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  // ═══════════════════════════════════════════════════════════════════════ WHAT'S NEW ═══
  async function loadWhatsNew() {
    if (!QA.wn) { $('#wnStats').innerHTML = ''; $('#wnTable').innerHTML = `<div class="empty"><i class="fa-solid fa-spinner fa-spin"></i> Reading the last ${QA.days} days of env/dev… (the first time can take half a minute)</div>`; try { QA.wn = await api(qa(`/whatsnew?days=${QA.days}`)); } catch (e) { $('#wnTable').innerHTML = `<div class="empty">${esc(e.message)}</div>`; return; } }
    const w = QA.wn, high = w.features.filter((f) => f.risk_score >= 75).length;
    $('#wnStats').innerHTML = [['Changes to test', w.totals.features, '', `${w.head} · last ${w.days} days`], ['High risk', high, 'bad', 'test these first'],
      ['Portal files changed', w.totals.fe_files, 'warn', 'screens'], ['Backend files changed', w.totals.be_files, 'neu', 'APIs and rules']]
      .map(([k, v, cls, n]) => `<div class="stat ${cls}"><div class="k">${k}</div><div class="v">${v.toLocaleString()}</div><div class="n">${esc(n)}</div></div>`).join('');
    drawWn();
  }
  $('#wnSearch').oninput = drawWn; $('#wnSide').onchange = drawWn;
  $$('#wnDays .chip-btn').forEach((b) => b.onclick = () => {
    QA.days = +b.dataset.d; QA.wn = null; $$('#wnDays .chip-btn').forEach((x) => x.classList.toggle('active', x === b)); loadWhatsNew().then(() => { $('#navCountNew').textContent = QA.wn ? QA.wn.totals.features : 0; });
  });
  function drawWn() {
    if (!QA.wn) return;
    if (!QA.wn.features.length) { $('#wnTable').innerHTML = `<div class="empty">No changes on ${esc(QA.wn.head)} in the last ${QA.wn.days} days — try a longer period.</div>`; return; }
    const q = $('#wnSearch').value.toLowerCase(), side = $('#wnSide').value;
    const fs = QA.wn.features.filter((f) => (!side || (side === 'fe' ? f.fe : f.be)) && (!q || [f.key, f.title, f.branch, ...f.authors, ...f.modules].join(' ').toLowerCase().includes(q)));
    $('#wnTable').innerHTML = fs.length ? `<table class="wn-table"><thead><tr><th>Risk</th><th>Change</th><th>Modules</th><th>Files</th><th>Last change</th><th></th></tr></thead><tbody>
      ${fs.map((f) => `<tr data-k="${esc(f.key)}">
        <td><span class="pill ${f.risk_score >= 75 ? 'p1' : f.risk_score >= 50 ? 'p2' : 'p3'}" title="Higher when it is large, touches money, changes an API, or lands in a module with no automated test">${f.risk_score >= 75 ? 'High' : f.risk_score >= 50 ? 'Medium' : 'Low'}</span></td>
        <td><b>${esc(f.jira || f.title)}</b><small>${esc(f.jira ? f.title : f.branch)} · ${esc(f.authors.slice(0, 2).join(', '))}</small></td>
        <td>${f.modules.slice(0, 3).map((m) => `<span class="tag">${esc(m)}</span>`).join(' ')}${f.modules.length > 3 ? ` <span class="tag">+${f.modules.length - 3}</span>` : ''}</td>
        <td class="nowrap">${f.fe ? `${f.fe} portal` : ''}${f.fe && f.be ? ' · ' : ''}${f.be ? `${f.be} backend` : ''}</td>
        <td class="nowrap">${date(f.last)}</td>
        <td class="nowrap"><button class="btn btn-ghost btn-sm" data-what><i class="fa-regular fa-lightbulb"></i> What to test</button>
          ${f.jira ? `<button class="btn btn-primary btn-sm" data-tc><i class="fa-brands fa-jira"></i> Test cases</button>` : ''}</td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">Nothing matches.</div>';
    $$('#wnTable tr[data-k]').forEach((tr) => {
      const f = QA.wn.features.find((x) => x.key === tr.dataset.k);
      tr.querySelector('[data-what]').onclick = () => whatToTest(f);
      const tc = tr.querySelector('[data-tc]'); if (tc) tc.onclick = () => openTicket(f.jira, `${f.jira}: ${f.title}`);
    });
  }
  async function whatToTest(f) {
    modal(`What to test — ${esc(f.jira || f.title)}`, '<div class="empty"><i class="fa-solid fa-spinner fa-spin"></i> Reading the code changes… (about 15 seconds)</div>',
      f.jira ? `<span class="spacer"></span><button class="btn btn-primary" id="wnTc"><i class="fa-brands fa-jira"></i> Make test cases for ${esc(f.jira)}</button>` : '');
    const tc = $('#wnTc'); if (tc) tc.onclick = () => { closeModal(); openTicket(f.jira, `${f.jira}: ${f.title}`); };
    try {
      const s = await api(qa(`/whatsnew/${encodeURIComponent(f.key)}/summary`));
      const sec = (k, t) => (s[k] || []).length ? `<div class="wt-sec"><h4>${t}</h4><ul>${s[k].map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div>` : '';
      $('#qaBody').innerHTML = sec('what_changed', 'What changed') + sec('test_fe', 'Test on the portal screens') + sec('test_be', 'Test the backend / APIs')
        + sec('regression', 'Check nothing else broke') + sec('questions', 'Ask the developer');
    } catch (e) { $('#qaBody').innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  }

  // ── sign in: Merchant Portal (for test runs) and Jira (for tickets), kept in memory only ──
  async function loginState() {
    let st; try { st = await api('/api/qa/login'); } catch { return null; }
    $('#envJira').textContent = st.jira.signed_in ? st.jira.user : 'Connect';
    $('#envJira').style.color = st.jira.signed_in ? 'var(--green-500)' : 'var(--orange-400)';
    $('#envCreds').style.color = st.portal.signed_in || (state.meta && state.meta.environment.credentials_configured) ? 'var(--green-500)' : 'var(--orange-400)';
    return st;
  }
  async function loginDialog(focus = 'portal') {
    const st = await loginState() || { portal: {}, jira: {} };
    const section = (kind, title, sub, userLabel, userPh, secretLabel, secretPh) => `
      <div class="login-sec" data-kind="${kind}"><h4>${title}${st[kind].signed_in ? ` <span class="pill passing"><span class="dot"></span>${esc(st[kind].user)}</span>` : ''}</h4>
        <p class="hint-line">${sub}</p>
        <div class="login-grid"><div class="field"><label>${userLabel}</label><input class="input" data-u placeholder="${userPh}" value="${esc(st[kind].user || '')}" autocomplete="username"></div>
          <div class="field"><label>${secretLabel}</label><input class="input" data-s type="password" placeholder="${secretPh}" autocomplete="current-password"></div></div>
        <div class="login-actions"><button class="btn btn-primary btn-sm" data-go>${st[kind].signed_in ? 'Update' : 'Sign in'}</button>${st[kind].signed_in ? '<button class="btn btn-ghost btn-sm" data-out>Sign out</button>' : ''}</div></div>`;
    modal('Sign in', section('portal', 'Merchant Portal', 'Used to run the tests. Kept only while the Test Studio is running — never saved to a file.', 'Email', 'you@example.com', 'Password', '••••••••')
      + section('jira', 'Jira', 'Used to read tickets. Use an API token from <a href="https://id.atlassian.com/manage-profile/security/api-tokens" target="_blank" rel="noopener">id.atlassian.com</a> — Jira does not accept your password here.', 'Email', 'you@example.com', 'API token', 'ATATT…'));
    $$('#qaBody .login-sec').forEach((sec) => {
      const kind = sec.dataset.kind;
      const go = async () => {
        const user = $('[data-u]', sec).value.trim(), secret = $('[data-s]', sec).value;
        if (!user || !secret) return toast('Enter both fields', 'err');
        const b = $('[data-go]', sec); b.disabled = true; b.textContent = kind === 'jira' ? 'Checking…' : 'Saving…';
        try {
          const r = await api('/api/qa/login', { method: 'POST', body: JSON.stringify({ kind, user, secret }) });
          toast(kind === 'jira' ? `Jira connected as ${r.who || user}` : `Signed in to the Merchant Portal as ${user}`);
          await refreshLoginRow(); await loginState();
          if (kind === 'jira') { QA.tickets = null; if ($$('.nav-item.active')[0]?.dataset.view === 'tickets') loadTickets(); }
          loginDialog(kind);
        } catch (e) { toast(e.message, 'err'); b.disabled = false; b.textContent = 'Sign in'; }
      };
      $('[data-go]', sec).onclick = go;
      $('[data-s]', sec).onkeydown = (e) => { if (e.key === 'Enter') go(); };
      const out = $('[data-out]', sec);
      if (out) out.onclick = async () => { await api('/api/qa/logout', { method: 'POST', body: JSON.stringify({ kind }) }); await refreshLoginRow(); await loginState(); toast('Signed out'); loginDialog(kind); };
    });
    const f = $(`#qaBody .login-sec[data-kind="${focus}"] [data-s]`); if (f) setTimeout(() => ($(`#qaBody .login-sec[data-kind="${focus}"] [data-u]`).value ? f : $(`#qaBody .login-sec[data-kind="${focus}"] [data-u]`)).focus(), 80);
  }
  QA.loginDialog = loginDialog;
  async function refreshLoginRow() {                     // the Login row, without app.js's start-up warning
    try { state.meta = await api('/api/meta'); } catch { return; }
    const env = state.meta.environment;
    $('#envCreds').textContent = env.credentials_configured ? (env.user || 'signed in') : 'Sign in';
  }
  $('#loginRow').onclick = () => loginDialog('portal');
  $('#jiraRow').onclick = () => loginDialog('jira');

  loadProducts();
  setTimeout(loginState, 600);
})();
