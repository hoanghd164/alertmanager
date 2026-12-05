/* Mock-up data + CRUD helpers + a small simulator. Data lives in localStorage (key am-mock-v2); "Reset demo data" in Settings clears it.
   ALL tokens, chat ids and hosts below are FAKE sample values. The real console reads/writes through the JSON API; screens and flows stay the same. */
(function () {
  const KEY = 'am-mock-v2';
  const seed = () => ({
    bots: [
      { id: 'tg-main', type: 'telegram', token: '1000000001:AAFAKE-sample-token-main-0000000000', proxy: true, note: 'Main alert bot', status: 'ok' },
      { id: 'tg-ops', type: 'telegram', token: '1000000002:AAFAKE-sample-token-ops-00000000000', proxy: true, note: 'Datasource / engine notices', status: 'ok' },
      { id: 'tg-customer', type: 'telegram', token: '1000000003:AAFAKE-sample-token-cust-0000000000', proxy: false, note: 'Customer-facing bot', status: 'fail' },
    ],
    receivers: [
      { id: 'ceph-ops', bot: 'tg-main', chat: '-1000000000001', topic: '12', note: 'Ceph on-call topic' },
      { id: 'boss', bot: 'tg-main', chat: '-1000000000002', topic: '', note: 'Management group' },
      { id: 'ops-monitoring', bot: 'tg-ops', chat: '-1000000000003', topic: '3', note: 'Engine / datasource notices' },
      { id: 'customer-a', bot: 'tg-customer', chat: '-1000000000004', topic: '', note: 'Customer A status room' },
    ],
    ngroups: [
      { id: 'ceph-team', members: ['ceph-ops'], note: 'Default for Ceph rules' },
      { id: 'escalate', members: ['ceph-ops', 'boss'], note: 'Critical: team + management' },
      { id: 'platform-ops', members: ['ops-monitoring'], note: 'Datasource switch / engine health' },
    ],
    contacts: [
      { name: 'hoanghd3', tg: '@hoanghd3', note: 'Storage lead' }, { name: 'linhnt', tg: '@linhnt', note: 'On-call primary' }, { name: 'tuanpm', tg: '@tuanpm', note: 'On-call secondary' },
    ],
    rules: [
      { id: 'node-down', title: 'Node down', enable: true, type: 'states', query: 'up{job="node"}', states: [{ v: '0', name: 'down', bad: 'critical' }, { v: '1', name: 'up', bad: '' }], levels: [], unit: '', hysteresis: 0, for: '3m', repeat: '6h', on_absent: 'resolve', nodata_expire: '24h', depends_on: [], match_on: [], groups: '.*', every: '30s', notify: 'ceph-team', notify_crit: 'escalate', message: 'Node {{ labels.hostname }} is {{ state }}', drop: 'job, instance', contacts: ['hoanghd3'], runbook: 'https://wiki.example/runbooks/node-down', firing: 1, pending: 0 },
      { id: 'disk-used', title: 'Disk used', enable: true, type: 'levels', query: '100 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"} * 100 / node_filesystem_size_bytes', states: [], levels: [{ t: '70', s: 'warning' }, { t: '80', s: 'warning' }, { t: '85', s: 'warning' }, { t: '90', s: 'critical' }], unit: '%', hysteresis: 3, for: '2m', repeat: '6h', on_absent: 'nodata', nodata_expire: '24h', depends_on: ['node-down'], match_on: ['hostname'], groups: '.*', every: '30s', notify: 'ceph-team', notify_crit: 'escalate', message: 'Disk used {{ value }}{{ unit }} on {{ labels.mountpoint }}', drop: 'job, instance', contacts: ['hoanghd3'], runbook: '', firing: 2, pending: 1 },
      { id: 'ceph-health', title: 'Ceph health status', enable: true, type: 'states', query: 'ceph_health_status', states: [{ v: '0', name: 'HEALTH_OK', bad: '' }, { v: '1', name: 'HEALTH_WARN', bad: 'warning' }, { v: '2', name: 'HEALTH_ERR', bad: 'critical' }], levels: [], unit: '', hysteresis: 0, for: '1m', repeat: '', on_absent: 'nodata', nodata_expire: '24h', depends_on: [], match_on: [], groups: 'CEPH-.*', every: '30s', notify: 'ceph-team', notify_crit: 'escalate', message: 'Cluster is {{ state }}', drop: 'job, instance', contacts: ['hoanghd3', 'linhnt'], runbook: '', firing: 1, pending: 0 },
      { id: 'osd-up', title: 'Ceph OSD up', enable: true, type: 'states', query: 'ceph_osd_up', states: [{ v: '1', name: 'up', bad: '' }, { v: '0', name: 'down', bad: 'warning' }], levels: [], unit: '', hysteresis: 0, for: '2m', repeat: '', on_absent: 'nodata', nodata_expire: '24h', depends_on: ['node-down'], match_on: ['hostname'], groups: 'CEPH-.*', every: '30s', notify: 'ceph-team', notify_crit: '', message: 'OSD {{ labels.ceph_daemon }} is {{ state }}', drop: 'job, instance', contacts: [], runbook: '', firing: 0, pending: 0 },
      { id: 'pool-used', title: 'Ceph pool used', enable: true, type: 'levels', query: 'ceph_pool_percent_used * 100', states: [], levels: [{ t: '75', s: 'warning' }, { t: '85', s: 'warning' }, { t: '90', s: 'critical' }], unit: '%', hysteresis: 2, for: '5m', repeat: '12h', on_absent: 'resolve', nodata_expire: '24h', depends_on: [], match_on: [], groups: 'CEPH-.*', every: '5m', notify: 'ceph-team', notify_crit: 'escalate', message: 'Pool used is {{ value }}{{ unit }}', drop: 'job, instance', contacts: ['hoanghd3'], runbook: '', firing: 0, pending: 0 },
      { id: 'osd-latency', title: 'Ceph OSD write latency', enable: true, type: 'levels', query: 'ceph_osd_commit_latency_ms', states: [], levels: [{ t: '150', s: 'warning' }, { t: '200', s: 'critical' }], unit: 'ms', hysteresis: 10, for: '2m', repeat: '', on_absent: 'resolve', nodata_expire: '24h', depends_on: [], match_on: [], groups: 'CEPH-.*', every: '1m', notify: 'ceph-team', notify_crit: 'escalate', message: 'OSD latency {{ value }}{{ unit }}', drop: 'job, instance', contacts: [], runbook: '', firing: 0, pending: 0, lintErr: 'query rejected: parse error at char 41' },
      { id: 'rgw-5xx', title: 'RGW HTTP 5xx', enable: false, type: 'states', query: 'probe_http_status_code', states: [{ v: '4xx', name: 'client error', bad: 'warning' }, { v: '5xx', name: 'server error', bad: 'critical' }], levels: [], unit: '', hysteresis: 0, for: '2m', repeat: '', on_absent: 'nodata', nodata_expire: '24h', depends_on: [], match_on: [], groups: 'CEPH-.*', every: '30s', notify: 'ceph-team', notify_crit: '', message: 'HTTP {{ value }} {{ state }}', drop: 'job', contacts: [], runbook: '', firing: 0, pending: 0 },
    ],
    ds: [
      { name: 'CEPH-HCM01', canary: ['count(ceph_health_status)', 'count(up{job="node"})'], eps: [{ ep: '10.166.10.11:9095', prio: 10, note: 'primary', maint: '', st: 'leader', lat: 82 }, { ep: '10.166.10.12:9095', prio: 0, note: '', maint: '', st: 'eligible', lat: 95 }, { ep: '10.166.10.13:9095', prio: 0, note: '', maint: '', st: 'eligible', lat: 99 }] },
      { name: 'CEPH-HCM03', canary: ['count(ceph_health_status)'], eps: [{ ep: '10.166.30.11:9095', prio: 10, note: '', maint: '', st: 'leader', lat: 88 }, { ep: '10.166.30.12:9095', prio: 0, note: '', maint: '', st: 'eligible', lat: 101 }, { ep: '10.166.30.13:9095', prio: 0, note: 'flaky NIC', maint: '', st: 'down', lat: 0 }] },
      { name: 'CEPH-HCM07', canary: ['count(ceph_health_status)', 'count(ceph_osd_up)'], eps: [{ ep: '10.166.70.11:9095', prio: 0, note: 'cephadm: only the active mgr host has ceph metrics', maint: '', st: 'no-data', lat: 85 }, { ep: '10.166.70.12:9095', prio: 0, note: '', maint: '', st: 'leader', lat: 90 }, { ep: '10.166.70.13:9095', prio: 0, note: '', maint: '2026-12-06 06:00', st: 'maint', lat: 0 }] },
    ],
    dshist: [
      { t: '2026-12-05 14:27', g: 'CEPH-HCM03', from: '10.166.30.13:9095', to: '—', why: 'down', det: 'connect timeout 5s' },
      { t: '2026-12-04 03:10', g: 'CEPH-HCM07', from: '10.166.70.11:9095', to: '10.166.70.12:9095', why: 'no-data', det: 'canary 0/3: ceph mgr failover' },
      { t: '2026-12-02 22:41', g: 'CEPH-HCM01', from: '10.166.10.12:9095', to: '10.166.10.11:9095', why: 'failback', det: '.11 ok 3/3 for 2m' },
      { t: '2026-12-02 22:30', g: 'CEPH-HCM01', from: '10.166.10.11:9095', to: '10.166.10.12:9095', why: 'latency', det: '610 ms vs 90 ms for 5m' },
    ],
    silences: [
      { id: 's-101', rule: 'disk-used', match: 'hostname=ceph-hcm05-.*', until: '2026-12-06 06:00', reason: 'Disk replacement CEPH-HCM05', by: 'admin', hits: 14 },
      { id: 's-102', rule: '.*', match: 'group_name=CEPH-HCM07', until: '2026-12-05 18:00', reason: 'Cluster upgrade window', by: 'linhnt', hits: 58 },
    ],
    projects: [{ name: 'vng', enabled: true, def: true, rules: 7 }, { name: 'demo', enabled: false, def: false, rules: 15 }, { name: 'test', enabled: false, def: false, rules: 65 }],
    users: [{ name: 'admin', role: 'admin', last: '2026-12-05 14:20', locked: false }, { name: 'linhnt', role: 'viewer', last: '2026-12-05 09:02', locked: false }, { name: 'tuanpm', role: 'viewer', last: '2026-12-01 17:44', locked: true }],
    settings: { interval: 30, silence_existing: true, band: 'up_only', digest_threshold: 5, digest_max: 20, flap_window: 600, flap_max: 3, flap_mute: 1800, tg_workers: 8, queue_max: 1000, queue_age: 900, form_msg: 'markdown', send_msg: true, proxy_on: true, proxy: '10.0.0.10:3128',
      probe_interval: '15s', promote_after: 3, promote_min: '2m', unhealthy_after: 2, nodata_after: 2, latency_ratio: 2, latency_diff: 200, latency_for: '5m', min_active: '10m', failover_grace: 2, timeout: 5, max_workers: 16,
      log_level: 'info', log_rotate: 'size', log_max_mb: 10, log_backups: 7, hc_on: true, hc_times: '08:00, 23:00', title: 'Alertmanager', lang: 'en', theme: 'auto' },
    orphans: [
      { rule: 'osd-up', group: 'CEPH-HCM02', series: 'ceph-hcm02-14 osd.88', since: '2026-12-03 10:12', age: '2d 4h' },
      { rule: 'osd-up', group: 'CEPH-HCM02', series: 'ceph-hcm02-14 osd.89', since: '2026-12-03 10:12', age: '2d 4h' },
      { rule: 'disk-used', group: 'CEPH-HCM09', series: 'ceph-hcm09-02 /data', since: '2026-12-04 08:00', age: '1d 6h' },
    ],
  });
  let DB; try { DB = JSON.parse(localStorage.getItem(KEY)); } catch (e) {}
  if (!DB || !DB.rules) DB = seed();
  window.DB = DB;
  window.save = () => { try { localStorage.setItem(KEY, JSON.stringify(DB)); } catch (e) {} };
  window.resetDemo = () => { try { localStorage.removeItem(KEY); } catch (e) {} location.reload(); };
  window.mask = (t) => t.slice(0, 6) + '…' + t.slice(-4);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  window.esc = esc;

  /* ---------------- generic form modal ---------------- */
  /* fields: {k,label,type:text|password|select|switch|textarea|multi|number, options:[[v,label]], hint, ph, span(1-4), req, show:(vals)=>bool, validate:(v,vals)=>msg} */
  window.formModal = (o) => {
    const vals = Object.assign({}, o.values || {});
    const draw = () => {
      const f = (x) => {
        if (x.show && !x.show(vals)) return '';
        const v = vals[x.k] == null ? '' : vals[x.k], id = 'f_' + x.k; let inp;
        if (x.type === 'select') inp = `<select id="${id}" data-k="${x.k}">${x.options.map((p) => `<option value="${esc(p[0])}" ${String(p[0]) === String(v) ? 'selected' : ''}>${esc(p[1])}</option>`).join('')}</select>`;
        else if (x.type === 'switch') inp = `<div class="row" style="height:40px"><button type="button" class="switch ${v ? 'on' : ''}" data-sw="${x.k}"></button><span class="muted">${esc(x.swLabel || '')}</span></div>`;
        else if (x.type === 'textarea') inp = `<textarea id="${id}" data-k="${x.k}" rows="${x.rows || 3}" placeholder="${esc(x.ph || '')}" class="mono">${esc(v)}</textarea>`;
        else if (x.type === 'multi') inp = `<div class="chips" data-multi="${x.k}">${x.options.map((p) => `<button type="button" class="chip ${(vals[x.k] || []).includes(p[0]) ? 'on' : ''}" data-v="${esc(p[0])}">${esc(p[1])}</button>`).join('') || '<span class="muted">none defined yet</span>'}</div>`;
        else inp = `<input id="${id}" data-k="${x.k}" type="${x.type === 'password' ? 'password' : 'text'}" value="${esc(v)}" placeholder="${esc(x.ph || '')}" ${x.mono ? 'class="mono"' : ''} autocomplete="off">`;
        return `<div class="field" style="grid-column:span ${x.span || 2}"><label>${esc(x.label)}${x.req ? ' *' : ''}</label>${inp}${x.hint ? `<div class="hint">${x.hint}</div>` : ''}<div class="err" data-err="${x.k}" hidden></div></div>`;
      };
      const m = document.querySelector('.modal'); m.className = 'modal on ' + (o.wide ? 'wide' : '');
      m.innerHTML = `<div class="row" style="margin-bottom:14px"><h3 class="grow">${esc(o.title)}</h3><button class="iconbtn" style="width:34px;height:34px" data-x>${icon('x')}</button></div>
        ${o.banner ? `<div class="banner info" style="margin-bottom:14px">${icon('eye')}<div>${o.banner}</div></div>` : ''}
        <div class="formgrid">${o.fields.map(f).join('')}</div>${o.extra ? o.extra(vals) : ''}
        <div class="row" style="margin-top:18px;justify-content:flex-end;flex-wrap:wrap">${o.test ? `<button class="btn" data-test>${esc(o.test.label)}</button><span class="grow"></span>` : ''}<button class="btn" data-x>Cancel</button><button class="btn primary" data-ok>${esc(o.okLabel || 'Save')}</button></div>`;
      document.querySelector('.scrim').classList.add('on'); hydrate(m);
      m.querySelectorAll('[data-x]').forEach((b) => b.onclick = closeAll);
      m.querySelectorAll('[data-k]').forEach((i) => { i.oninput = () => { vals[i.dataset.k] = i.value; if (o.live) o.live(m, vals); }; if (i.tagName === 'SELECT') i.onchange = () => { vals[i.dataset.k] = i.value; if (o.redraw) draw(); else if (o.live) o.live(m, vals); }; });
      m.querySelectorAll('[data-sw]').forEach((b) => b.onclick = () => { vals[b.dataset.sw] = !vals[b.dataset.sw]; b.classList.toggle('on'); if (o.redraw) draw(); });
      m.querySelectorAll('[data-multi]').forEach((w) => w.onclick = (e) => { const c = e.target.closest('[data-v]'); if (!c) return; const k = w.dataset.multi, a = vals[k] = vals[k] || []; const i = a.indexOf(c.dataset.v); if (i < 0) a.push(c.dataset.v); else a.splice(i, 1); c.classList.toggle('on'); if (o.live) o.live(m, vals); });
      if (o.bind) o.bind(m, vals, draw);
      if (o.live) o.live(m, vals);
      m.querySelector('[data-ok]').onclick = () => { let bad = false;
        o.fields.forEach((x) => { const er = m.querySelector(`[data-err="${x.k}"]`); if (!er) return; let msg = '';
          if (x.req && !String(vals[x.k] == null ? '' : vals[x.k]).trim() && (!x.show || x.show(vals))) msg = 'Required';
          else if (x.validate) msg = x.validate(vals[x.k], vals) || ''; er.hidden = !msg; er.textContent = msg; if (msg) bad = true; });
        if (bad) return; if (o.onSave) o.onSave(vals); };
      if (o.test) m.querySelector('[data-test]').onclick = () => o.test.run(vals);
    };
    draw();
  };
  window.confirmDelete = (title, body, onYes, btn) => { const m = document.querySelector('.modal'); m.className = 'modal on';
    m.innerHTML = `<h3 style="margin-bottom:8px">${title}</h3><div class="muted" style="margin-bottom:14px">${body}</div><div class="row" style="justify-content:flex-end"><button class="btn" data-x>Cancel</button><button class="btn danger" data-ok>${btn || 'Delete'}</button></div>`;
    document.querySelector('.scrim').classList.add('on'); m.querySelector('[data-x]').onclick = closeAll; m.querySelector('[data-ok]').onclick = () => { closeAll(); onYes(); }; };
  window.rowMenu = (items) => `<span class="rowact">${items.map((i) => `<button class="iconbtn ${i[2] || ''}" style="width:32px;height:32px;border-radius:9px" title="${i[0]}" data-act="${i[1]}">${icon(i[3])}</button>`).join('')}</span>`;
  window.yamlBlock = (t) => `<div class="code">${esc(t)}</div>`;

  /* ---------------- YAML preview (what the console would write) ---------------- */
  window.ruleYaml = (r) => {
    const L = [`- id: ${r.id}`, `  title: ${r.title}`, `  enable: ${!!r.enable}`, `  query: ${/[:{}"*|]/.test(r.query) ? "'" + r.query.replace(/'/g, "''") + "'" : r.query}`];
    if (r.type === 'levels') { L.push(`  when: '>='`, `  levels: {${r.levels.map((l) => l.t + ': ' + l.s).join(', ')}}`, `  unit: '${r.unit}'`); if (+r.hysteresis) L.push(`  hysteresis: ${r.hysteresis}`); }
    else { L.push(`  states: {${r.states.map((s) => s.v + ': ' + s.name).join(', ')}}`, `  bad: {${r.states.filter((s) => s.bad).map((s) => s.v + ': ' + s.bad).join(', ')}}`); }
    L.push(`  for: ${r.for}`); if (r.repeat) L.push(`  repeat: ${r.repeat}`); L.push(`  every: ${r.every}`, `  groups: '${r.groups}'`);
    L.push(`  on_absent: {mode: ${r.on_absent}, expire: ${r.nodata_expire}}`);
    if (r.depends_on.length) L.push(`  depends_on: [${r.depends_on.join(', ')}]`, `  match_on: [${r.match_on.join(', ')}]`);
    L.push(r.notify_crit ? `  notify: {warning: ${r.notify}, critical: ${r.notify_crit}}` : `  notify: ${r.notify}`);
    if (r.contacts.length) L.push(`  contacts: [${r.contacts.join(', ')}]`); if (r.runbook) L.push(`  runbook: ${r.runbook}`);
    L.push(`  message: '${r.message.replace(/'/g, "''")}'`); if (r.drop) L.push(`  drop_labels: [${r.drop}]`); return L.join('\n'); };
  window.lintRule = (r) => { const e = [], w = [];
    if (!/^[a-z0-9][a-z0-9-]{1,40}$/.test(r.id || '')) e.push('id must be lowercase letters, digits and dashes (2-41 chars)');
    if (DB.rules.filter((x) => x.id === r.id && x !== r._orig).length) e.push('id already used by another rule');
    if (!r.title) e.push('title is required'); if (!r.query) e.push('query is required');
    if (r.type === 'levels') { if (!r.levels.length) e.push('add at least one level'); if (!r.unit) e.push('numeric rule needs a unit (shown in every message)');
      const t = r.levels.map((l) => +l.t); if (t.some(isNaN)) e.push('level thresholds must be numbers'); if (new Set(t).size !== t.length) e.push('duplicate thresholds');
      if (/[<>]=?\s*\d+\s*$/.test(r.query)) w.push('query ends with a threshold filter: the series disappears when OK, Resolved cannot show the value');
      const s = t.slice().sort((a, b) => a - b); const gap = s.length > 1 ? Math.min(...s.slice(1).map((v, i) => v - s[i])) : Infinity;
      if (+r.hysteresis >= gap) w.push('hysteresis is not smaller than the smallest gap between levels (' + gap + '): bands may never step down'); }
    else { if (!r.states.length) e.push('add at least one state'); if (!r.states.some((s) => s.bad)) e.push('mark at least one state as bad (warning/critical)'); }
    if (r.depends_on.includes(r.id)) e.push('a rule cannot depend on itself');
    if (r.depends_on.length && !r.match_on.length) w.push('depends_on without match_on: any firing parent will hold every series of this rule');
    if (r.on_absent === 'resolve') w.push('on_absent=resolve: a dead exporter will look like a recovery (Resolved) — consider nodata');
    if (!DB.ngroups.find((g) => g.id === r.notify)) e.push('notify group "' + r.notify + '" does not exist');
    if (!/^\d+[smhd]$/.test(r.for || '')) e.push('for must look like 30s, 2m, 1h'); return { e, w }; };

  /* ---------------- simulator (same semantics as the engine design) ---------------- */
  window.parseValues = (s) => { const out = []; s.split(',').map((x) => x.trim()).filter(Boolean).forEach((tok) => { const m = tok.match(/^(-|DOWN|[\d.]+)(?:x(\d+))?$/i); if (!m) return; const n = +(m[2] || 1); for (let i = 0; i < n; i++) out.push(m[1] === '-' ? null : m[1].toUpperCase() === 'DOWN' ? 'DOWN' : parseFloat(m[1])); }); return out; };
  const secs = (d) => { const m = String(d).match(/^(\d+)([smhd])$/); return m ? +m[1] * { s: 1, m: 60, h: 3600, d: 86400 }[m[2]] : 120; };
  window.simulate = (r, vals, interval) => {
    interval = interval || 30; const N = Math.max(1, Math.ceil(secs(r.for) / interval)), h = +r.hysteresis || 0, rows = []; let msgs = 0;
    const lv = r.type === 'levels' ? r.levels.map((l) => ({ t: +l.t, s: l.s })).sort((a, b) => a.t - b.t) : [];
    const bandOf = (v) => { if (r.type === 'levels') { let b = null; lv.forEach((l) => { if (v >= l.t) b = l; }); return b; }
      const s = r.states.find((x) => +x.v === v || (/^\dxx$/.test(x.v) && Math.floor(v / 100) === +x.v[0])); return s && s.bad ? { t: v, s: s.bad, name: s.name } : null; };
    const to = (sev) => (sev === 'critical' && r.notify_crit ? r.notify_crit : r.notify);
    const label = (s, v) => (s.s === 'critical' ? '🔥 Critical' : '⚠️ Warning') + ': ' + r.title + (r.type === 'levels' ? ' ' + v + (r.unit || '') : ' [' + (s.name || v) + ']') + ' → ' + to(s.s);
    let st = 'ok', cur = null, cnt = 0, rec = 0, abs = 0, cand = null, cc = 0, last = null;
    vals.forEach((v, i) => { let msg = '', stt = '', band = '-'; const T = Math.floor(i * interval / 60) + ':' + String(i * interval % 60).padStart(2, '0');
      if (v === null || v === 'DOWN') { abs++; rec = 0; cnt = 0; stt = 'absent ' + abs + '/' + N;
        if (st === 'pending') { st = 'ok'; stt = 'absent (pending dropped)'; }
        else if (st === 'firing' && abs >= N) { if (r.on_absent === 'nodata') { st = 'nodata'; stt = 'nodata'; msg = '❓ No data: metric stopped, last ' + last + (r.unit || '') + ' → ' + to('warning'); } else { st = 'ok'; cur = null; stt = 'resolved'; msg = '✅ Resolved (series gone) → ' + to('warning'); } msgs++; }
        else if (st === 'nodata') stt = 'nodata'; else if (st === 'ok') stt = 'absent'; }
      else { abs = 0; last = v; let sev = bandOf(v);
        if (cur && r.type === 'levels' && h) { /* hysteresis: leave a band only below (threshold - h) */ if (v >= cur.t - h && (!sev || sev.t < cur.t)) sev = cur; }
        band = sev ? sev.t : '-';
        if (!sev) { cnt = 0; cand = null; cc = 0; if (st === 'firing' || st === 'nodata') { rec++; stt = 'recover ' + rec + '/' + N; if (rec >= N) { st = 'ok'; cur = null; rec = 0; stt = 'resolved'; msg = '✅ Resolved: ' + r.title + (r.type === 'levels' ? ' ' + v + (r.unit || '') : ' ok') + ' → ' + to('warning'); msgs++; } } else { st = 'ok'; stt = 'ok'; } }
        else { rec = 0;
          if (st === 'ok' || st === 'pending') { cnt = st === 'pending' ? cnt + 1 : 1; st = 'pending'; stt = 'pending ' + cnt + '/' + N; if (cnt >= N) { st = 'firing'; cur = sev; stt = 'firing'; msg = label(sev, v); msgs++; } }
          else if (st === 'nodata') { st = 'firing'; stt = 'firing (data back)'; }
          else if (sev.t !== cur.t) { if (cand !== sev.t) { cand = sev.t; cc = 0; } cc++; stt = 'band ' + sev.t + ' ' + cc + '/' + N;
            if (cc >= N) { const worse = r.type !== 'levels' || sev.t > cur.t; cur = sev; cand = null; cc = 0; if (worse) { msg = label(sev, v); msgs++; stt = 'firing (band ' + sev.t + ')'; } else stt = 'firing (stepped down, silent)'; } }
          else { cand = null; cc = 0; stt = 'firing'; } } }
      rows.push({ i: i + 1, T, v: v === null ? '–' : v, band, st: stt, msg }); });
    return { rows, N, msgs }; };
  window.simTable = (res) => `<div class="muted" style="margin-bottom:8px">for ⇒ ${res.N} loops · ${res.msgs} message${res.msgs === 1 ? '' : 's'}</div><div class="tablewrap"><table class="t"><thead><tr><th>Loop</th><th>T+</th><th class="num">Value</th><th>Band</th><th>State</th><th>Message</th></tr></thead><tbody>${res.rows.map((x) => `<tr style="cursor:default"><td data-label="Loop">${x.i}</td><td data-label="T+" class="mono">${x.T}</td><td data-label="Value" class="num">${x.v}</td><td data-label="Band">${x.band}</td><td data-label="State">${esc(x.st)}</td><td data-label="Message">${x.msg ? '<b>' + esc(x.msg) + '</b>' : '<span class="muted">—</span>'}</td></tr>`).join('')}</tbody></table></div>`;
})();
