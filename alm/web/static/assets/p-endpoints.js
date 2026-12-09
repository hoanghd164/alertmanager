(function () {
  'use strict';
  var T_ = 'ds', GROUPS = [], epRe = /^[\w.-]+:\d{2,5}$/, HG = '', DAYS = 30;
  /* result of the last Probe click per endpoint ("group|addr"): the page shows it at once, the engine's own state catches up later */
  var PROBED = {}, POLL_T = 0, POLL_N = 0, PKEY = 'alm.probed';
  try { PROBED = JSON.parse(sessionStorage.getItem(PKEY) || '{}') || {}; } catch (e) { PROBED = {}; }     // survives F5 (this tab only)
  function saveProbed() {
    var now = Date.now(), k;
    for (k in PROBED) if (now - PROBED[k].t > 600000) delete PROBED[k];                                  // forget results older than 10 min
    try { sessionStorage.setItem(PKEY, JSON.stringify(PROBED)); } catch (e) { /* private mode: keep it in memory only */ }
  }
  function withProbe(g, e) {
    var p = PROBED[g + '|' + e.addr];
    if (!p || e.role === 'maint' || !(e.state === 'unknown' || Date.now() - p.t < 60000)) return e;   // the engine's state wins once it knows the endpoint
    var o = Object.assign({}, e, { state: p.state, latency_ms: p.latency_ms, last_err: p.err || '', canary_ok: p.canary_ok, canary_total: p.canary_total, probed: true });
    if (o.role === 'standby' && o.state === 'down') o.role = 'cooldown';
    return o;
  }
  function epBadge(e) {
    if (e.role === 'maint') return '<span class="badge b-warn">' + T('maintenance') + '</span>';
    if (e.role === 'active') return '<span class="badge b-ok">' + T('leader') + '</span>';
    if (e.role === 'cooldown' || e.state === 'down') return '<span class="badge b-crit">' + T('down') + '</span>';
    if (e.state === 'unknown') return '<span class="badge b-gray">' + T('waiting for the engine') + '</span>';
    if (e.probed && e.state === 'up') return '<span class="badge b-ok">' + T('up') + '</span>';
    if (e.state === 'nodata' || e.state === 'no_data' || e.state === 'no-data') return '<span class="badge b-nodata">' + T('no data') + '</span>';
    return '<span class="badge b-info">' + T('standby') + '</span>';
  }
  var admin = function () { return isAdmin(); };
  var epPayload = function (e, over) { return Object.assign({ addr: e.addr, priority: e.priority, note: e.note, maintenance_until: e.maintenance_until }, over || {}); };

  function dsView() {
    return API.get('/api/endpoints').then(function (r) {
      GROUPS = r.groups;
      if (!GROUPS.length) return '<div class="empty card"><div class="big">🛰️</div>' + T('No datasource groups yet.') + '</div>';
      /* endpoints the engine has not probed yet (just added): re-read the panel every 5 s, at most 30 times (~2.5 min: the engine
         probes in its next loop and publishes one loop later), no page reload */
      var unk = GROUPS.some(function (g) { return g.endpoints.some(function (e) { return e.state === 'unknown' && e.role !== 'maint'; }); });
      clearTimeout(POLL_T);
      if (unk && r.engine_alive && POLL_N < 30) { POLL_N++; POLL_T = setTimeout(function () { if (T_ === 'ds' && !document.hidden) refreshPanel(); }, 5000); } else if (!unk) POLL_N = 0;
      var banner = r.engine_alive ? '' : '<div class="banner crit" style="margin-bottom:14px">' + icon('alert') + '<div>' + T('The engine of this project is not running, so endpoint states are not updated. Start it (alm-supervisor) — use Probe to test an endpoint meanwhile.') + '</div></div>';
      return banner + GROUPS.map(function (g) {
        var lead = g.endpoints.filter(function (e) { return e.role === 'active'; })[0], a = admin();
        var probedUp = !lead && g.endpoints.some(function (e) { var w = withProbe(g.name, e); return w.probed && w.state === 'up'; });
        return '<div class="card" style="margin-bottom:20px" data-g="' + esc(g.name) + '"><div class="card-head"><h3>' + esc(g.name) + '</h3>' +
          (lead ? '<span class="badge b-ok">' + T('leader {a}', { a: esc(lead.addr) }) + '</span>' :
            probedUp ? '<span class="badge b-warn" title="' + esc(T('The probe answered, but the engine has not elected a leader yet. If this stays, check that the engine is running.')) + '">' + T('probe OK · no leader elected yet') + '</span>' :
            '<span class="badge b-crit">' + T('no usable endpoint') + '</span>') + '<span class="sp"></span>' +
          (a ? '<button class="btn sm" data-ga="probe">' + icon('refresh') + ' ' + T('Probe') + '</button>' : '') +
          (a ? '<button class="btn sm" data-ga="addep">' + icon('server') + ' ' + T('Add endpoint') + '</button><button class="btn sm" data-ga="editg">' + icon('rule') + ' ' + T('Edit group') + '</button><button class="btn sm" data-ga="delg" style="color:var(--crit)">' + icon('x') + ' ' + T('Delete') + '</button>' : '') + '</div>' +
          '<div class="row" style="flex-wrap:wrap;margin-bottom:10px;gap:6px"><span class="muted" style="font-size:12.5px">' + T('Canary:') + '</span>' + (g.canary.map(function (c) { return '<span class="pill">' + esc(c) + '</span>'; }).join('') || '<span class="muted">' + T('none — health only') + '</span>') + '</div>' +
          '<div class="tablewrap">' + table([T('Endpoint'), T('State'), [T('Latency'), 'num'], [T('Priority'), 'num'], T('Note'), [T('Actions'), 'act']], g.endpoints.map(function (e0) {
            var e = withProbe(g.name, e0);
            return { a: 'data-ep="' + esc(e.addr) + '"', c: ['<span class="mono"><b>' + esc(e.addr) + '</b></span>', epBadge(e) + (e.maintenance_until ? '<div class="muted" style="font-size:11.5px">' + T('until {t}', { t: esc(fmtTs(e.maintenance_until)) }) + '</div>' : '') + (e.last_err && e.state === 'down' ? '<div class="muted" style="font-size:11.5px">' + esc(e.last_err) + '</div>' : ''),
              e.latency_ms ? esc(Math.round(e.latency_ms)) + ' ms' : '—', e.priority ? esc(e.priority) : '—', '<span class="muted">' + esc(e.note) + '</span>',
              rowMenu(a ? [[T('Probe now'), 'probe', '', 'zap'], [e.role === 'maint' ? T('End maintenance') : T('Maintenance'), 'maint', '', 'clock'], [T('Edit'), 'edit', '', 'rule'], [T('Remove'), 'rm', 'del', 'x']] : '')] };
          })) + '</div></div>';
      }).join('');
    });
  }
  function targetsView() {
    return API.get('/api/targets').then(function (r) {
      var down = r.items.filter(function (i) { return i.health !== 'up'; }).slice(0, 50);
      var head = '<div class="card" style="margin-bottom:20px"><div class="card-head"><h3>' + T('Scrape targets') + '</h3><span class="badge b-gray">' + T('{u} / {t} up', { u: num(r.up), t: num(r.total) }) + '</span><span class="sp"></span><span class="muted" style="font-size:12.5px">' +
        (r.ts ? T('cached · {a} ago', { a: esc(fmtAgo(r.ts)) }) : T('no data cached yet')) + '</span>' + (admin() ? '<button class="btn sm" id="trefresh">' + icon('refresh') + ' ' + T('Fetch now') + '</button>' : '') + '</div>';
      var sum = r.summary.length ? '<div class="tablewrap">' + table([T('Group'), T('Job'), [T('Up / total'), 'num'], [T('Down'), 'num'], T('Watched by')], r.summary.map(function (s) {
        return { c: [esc(s.group), esc(s.job), esc(s.up + ' / ' + s.total), s.down ? '<b style="color:var(--crit)">' + num(s.down) + '</b>' : '0', (s.watched_by || []).map(function (x) { return '<span class="pill">' + esc(x) + '</span>'; }).join(' ') + (s.parent_firing ? ' <span class="badge b-crit">' + T('{n} firing', { n: num(s.parent_firing) }) + '</span>' : '') + (!(s.watched_by || []).length ? (s.watched === null ? '<span class="badge b-gray" title="' + esc(T('unknown: rule(s) without a job matcher may apply: {ids}', { ids: (s.unscoped_rules || []).join(', ') })) + '">' + T('unknown') + '</span>' : '<span class="badge b-warn">' + T('no parent rule') + '</span>') : '')] };
      })) + '</div></div>' : '<div class="empty"><div class="big">📡</div>' + T('No targets cached yet. The engine stores them when it runs.') + '</div></div>';
      var cov = r.coverage.filter(function (c) { return c.watched === false; });
      var unk = r.coverage.filter(function (c) { return c.watched === null; });
      var grid = '<div class="grid g-2"><div class="card"><div class="card-head"><h3>' + T('Down now') + '</h3></div><div class="feed">' + (down.map(function (d) { return '<div class="it"><time>' + esc(d.group) + '</time><div><b>' + esc(d.hostname || d.instance) + '</b> ' + esc(d.job) + ' · ' + esc(d.last_error || d.health) + '</div></div>'; }).join('') || '<span class="muted">' + T('Nothing is down.') + '</span>') + '</div></div>' +
        '<div class="card"><div class="card-head"><h3>' + T('Coverage') + '</h3></div>' + (cov.map(function (c) { return '<div class="banner" style="margin-bottom:10px">' + icon('alert') + '<div>' + T('<b>{j}</b> has no parent rule: its targets can die silently.', { j: esc(c.job) }) + '</div></div>'; }).join('') +
          unk.map(function (c) { return '<div class="banner info" style="margin-bottom:10px">' + icon('alert') + '<div>' + T('<b>{j}</b>: unknown, rule(s) without a job matcher may apply: {ids}', { j: esc(c.job), ids: esc((c.unscoped_rules || []).join(', ')) }) + '</div></div>'; }).join('') +
          r.coverage.filter(function (c) { return c.watched; }).map(function (c) { return '<div class="banner info" style="margin-bottom:10px">' + icon('check') + '<div>' + T('<b>{j}</b> is covered by {r}.', { j: esc(c.job), r: esc(c.parent_rules.join(', ')) }) + '</div></div>'; }).join('') || ((cov.length || unk.length) ? '' : '<span class="muted">—</span>')) + '</div></div>';
      return lookupCard() + head + sum + grid;
    });
  }
  function lookupCard() {
    return '<div class="card" style="margin-bottom:20px"><div class="card-head"><h3>' + T('Look up a host') + '</h3></div>' +
      '<div class="row" style="flex-wrap:wrap"><input id="hostq" class="mono grow" style="height:38px;border:1px solid var(--line);border-radius:10px;padding:0 10px;background:var(--card);min-width:240px" placeholder="' + esc(T('Hostname or instance, e.g. ceph-01 or 10.0.0.5:9100')) + '" value="' + esc(HOSTQ) + '">' +
      '<button class="btn primary" id="hostgo">' + icon('search') + ' ' + T('Look up') + '</button></div><div id="hostout" style="margin-top:12px"></div></div>';
  }
  function hostResult(r) {
    var rows = r.items.map(function (i) {
      return { c: [esc(i.group), esc(i.job), '<span class="mono">' + esc(i.instance) + '</span>', i.health === 'up' ? badge('ok', T('up')) : badge('critical', i.health), '<span class="muted">' + esc(i.last_error || '') + '</span>'] };
    });
    var parents = r.parent_rules.length ? r.parent_rules.map(function (x) { return '<span class="pill">' + esc(x) + '</span>'; }).join(' ') :
      r.watched === null ? '<div class="banner info" style="margin:0">' + icon('alert') + '<div>' + T('Unknown: rule(s) without a job matcher may apply: {ids}', { ids: esc((r.unscoped_rules || []).join(', ')) }) + '</div></div>' :
      '<div class="banner" style="margin:0">' + icon('alert') + '<div>' + T('No rule watches this host’s job: its targets can die silently.') + '</div></div>';
    var alerts = r.parent_alerts.length ? '<div class="muted" style="margin:10px 0 4px">' + T('Open alerts on the parent rules') + '</div>' + r.parent_alerts.map(function (a) {
      return '<div><span class="pill">' + esc(a.rule) + '</span> ' + esc(a.state) + ' · ' + esc(a.group) + '</div>'; }).join('') : '';
    var held = r.held_children.length ? '<div class="muted" style="margin:10px 0 4px">' + T('Child alerts held because of them') + '</div>' + r.held_children.map(function (c) {
      return '<div><span class="pill">' + esc(c.rule) + '</span> <span class="mono">' + esc(Object.keys(c.labels || {}).map(function (k) { return k + '=' + c.labels[k]; }).join(', ')) + '</span></div>'; }).join('') : '';
    return '<div class="tablewrap">' + table([T('Group'), T('Job'), T('Instance'), T('Health'), T('Last error')], rows) + '</div>' +
      '<div class="muted" style="margin:12px 0 4px">' + T('Parent rules (they watch this job)') + '</div>' + parents + alerts + held;
  }
  function lookupHost() {
    var q = document.getElementById('hostq'), out = document.getElementById('hostout'); if (!q || !out) return;
    HOSTQ = q.value.trim(); if (!HOSTQ) { out.innerHTML = ''; return; }
    out.innerHTML = skeleton(2, 3);
    API.get('/api/targets/host', { host: HOSTQ }, { quiet: true }).then(function (r) { out.innerHTML = hostResult(r); hydrate(out); }, function (e) {
      out.innerHTML = '<div class="banner' + (e.status === 404 ? ' info' : ' crit') + '">' + icon(e.status === 404 ? 'eye' : 'alert') + '<div>' + (e.status === 404 ? T('No target matches “{h}”.', { h: esc(HOSTQ) }) : esc(e.message)) + '</div></div>';
    });
  }
  function histView() {
    return API.get('/api/endpoints/history', { group: HG, limit: 200 }).then(function (rows) {
      var opts = '<option value="">' + T('All groups') + '</option>' + GROUPS.map(function (g) { return '<option value="' + esc(g.name) + '"' + (g.name === HG ? ' selected' : '') + '>' + esc(g.name) + '</option>'; }).join('');
      return '<div class="card"><div class="card-head"><h3>' + T('Endpoint switches') + '</h3><span class="sp"></span><select class="select" id="hg">' + opts + '</select></div><div class="tablewrap">' + (rows.length ? table([T('Time'), T('Group'), T('From'), T('To'), T('Reason'), T('Notified')], rows.map(function (h) {
        return { c: ['<span class="mono">' + esc(fmtTs(h.ts)) + '</span>', esc(h.grp), '<span class="mono">' + esc(h.from_ep || '—') + '</span>', '<span class="mono">' + esc(h.to_ep || '—') + '</span>', badge(h.reason === 'down' ? 'critical' : h.reason === 'failback' ? 'ok' : h.reason === 'latency' ? 'warning' : 'nodata', h.reason) + ' ' + esc(h.detail || ''), h.notified ? '✔' : '—'] };
      })) : '<div class="empty"><div class="big">✅</div>' + T('No switches recorded.') + '</div>') + '</div><div class="muted" style="margin-top:10px;font-size:12.5px">' + T('Kept forever.') + '</div></div>';
    });
  }
  function statsView() {
    return API.get('/api/endpoints/stats', { days: DAYS }).then(function (rows) {
      var opts = [7, 30, 90].map(function (d) { return '<option value="' + d + '"' + (d === DAYS ? ' selected' : '') + '>' + T('{n} days', { n: d }) + '</option>'; }).join('');
      var V = { stable: 'b-ok', flapping: 'b-crit', 'data moves': 'b-nodata', 'no data': 'b-gray' };
      return '<div class="card"><div class="card-head"><h3>' + T('Stability') + '</h3><span class="sp"></span><select class="select" id="sd">' + opts + '</select></div><div class="tablewrap">' + (rows.length ? table([T('Group'), T('Endpoint'), [T('Leader %'), 'num'], [T('Avail %'), 'num'], [T('Switches'), 'num'], [T('No data'), 'num'], [T('Latency p95'), 'num'], T('Verdict')], rows.map(function (r) {
        return { c: [esc(r.group), '<span class="mono">' + esc(r.endpoint) + '</span>', esc(r.leader_pct), r.avail_pct == null ? '—' : esc(r.avail_pct), num(r.switches), num(r.nodata), r.lat_p95 == null ? '—' : esc(Math.round(r.lat_p95)) + ' ms', '<span class="badge ' + (V[r.verdict] || 'b-gray') + '">' + esc(r.verdict) + '</span>'] };
      })) : '<div class="empty"><div class="big">📊</div>' + T('No statistics yet.') + '</div>') + '</div></div>';
    });
  }
  var HOSTQ = '';
  var VIEWS = { ds: dsView, targets: targetsView, hist: histView, stats: statsView };
  var refreshPanel = function () { return reload('#panel', VIEWS[T_]); };

  /* probe a group (or all), remember the result and redraw only the panel: no page reload */
  function probeAndShow(group, addr, quiet) {
    POLL_N = 0;                                             // a fresh action restarts the wait for the engine
    return API.post('/api/endpoints/probe', group ? { group: group } : {}).then(function (r) {
      var t = Date.now();
      r.groups.forEach(function (g) { g.endpoints.forEach(function (e) { PROBED[g.name + '|' + e.addr] = { state: e.state, latency_ms: e.latency_ms, err: e.err, canary_ok: e.canary_ok, canary_total: e.canary_total, t: t }; }); });
      saveProbed();
      if (!quiet) probeToast(r, addr);
      return T_ === 'ds' ? refreshPanel() : r;
    });
  }
  function probeToast(r, addr) {
    var eps = []; r.groups.forEach(function (g) { g.endpoints.forEach(function (e) { if (!addr || e.addr === addr) eps.push(e); }); });
    var bad = eps.filter(function (e) { return !e.ok; });
    if (addr && eps[0]) { var e = eps[0]; toast(e.ok ? T('{a}: ready · {ms} ms · canary {c}', { a: e.addr, ms: num(Math.round(e.latency_ms || 0)), c: (e.canary_ok == null ? '-' : e.canary_ok + '/' + e.canary_total) }) : e.addr + ': ' + (e.err || e.state), e.ok ? '' : 'err'); return; }
    toast(T('Probed {n} endpoints · {k} not ready', { n: num(eps.length), k: num(bad.length) }), bad.length ? 'err' : '');
  }
  /* a 409 that lists rule ids (rules whose `groups` regex still points at the group): confirm, then retry with force */
  function refsConfirm(e, title, btn, retry) {
    if (!e || e.status !== 409 || !Array.isArray(e.details) || !e.details.length) { if (window.toast && e) toast(e.message, 'err'); return Promise.reject(e); }
    return new Promise(function (resolve, reject) {
      confirmBox(title, T('These rules reference the group through <span class="mono">groups</span>:') + '<div style="margin:8px 0">' + e.details.map(function (x) { return '<span class="pill">' + esc(x) + '</span>'; }).join(' ') + '</div>' + T('They will stop matching it.'),
        function () { retry().then(resolve, reject); }, btn);
    });
  }
  function grpForm(g) {
    var ed = !!g;
    formModal({ title: ed ? T('Edit group · {n}', { n: g.name }) : T('Add datasource group'), banner: T('A group is a set of <b>replicas of the same Prometheus</b>. Different clusters belong in different groups.'),
      values: ed ? { name: g.name, canary: g.canary.join('\n') } : { name: '', canary: 'count(ceph_health_status)', eps: '' },
      fields: [{ k: 'name', label: T('Group name'), req: true, mono: true, ph: 'CEPH-HCM09', validate: function (v) { return !/^[A-Za-z0-9_-]{2,40}$/.test(v || '') ? T('letters, digits, - and _') : GROUPS.some(function (x) { return x.name === v && (!ed || x !== g); }) ? T('already exists') : ''; } },
        { k: 'canary', label: T('Canary queries (one per line)'), type: 'textarea', rows: 3, span: 4, hint: T('A replica must return at least one series for each to be eligible. Leave empty for health-only checks.') },
        { k: 'eps', label: T('Endpoints (one per line, host:port)'), type: 'textarea', rows: 3, span: 4, show: function () { return !ed; }, ph: '10.166.90.11:9095\n10.166.90.12:9095', req: true,
          validate: function (v) { return (v || '').split('\n').filter(function (l) { return l.trim(); }).some(function (l) { return !epRe.test(l.trim()); }) ? T('each line must be host:port') : ''; } }],
      onSave: function (v) {
        var can = (v.canary || '').split('\n').map(function (x) { return x.trim(); }).filter(Boolean);
        var eps = ed ? g.endpoints.map(function (e) { return epPayload(e); }) : v.eps.split('\n').map(function (x) { return x.trim(); }).filter(Boolean).map(function (a) { return { addr: a }; });
        var body = { name: v.name, endpoints: eps, canary: can };
        var save = function (force) { return ed ? API.put('/api/endpoints/groups/' + API.enc(g.name), force ? Object.assign({ force: true }, body) : body, { quiet: true }) : API.post('/api/endpoints/groups', body); };
        return act(save(false).catch(function (e) { return refsConfirm(e, T('Rename group “{g}”?', { g: g.name }), T('Rename anyway'), function () { return save(true); }); }), T('Group saved · hot reloaded'), function () { closeAll(); refreshPanel().then(function () { return probeAndShow(v.name, null, true); }, function () { /* toasted */ }); });
      } });
  }
  function epForm(g, e) {
    var ed = !!e;
    formModal({ title: ed ? T('Edit endpoint') : T('Add endpoint to {g}', { g: g.name }), values: ed ? { ep: e.addr, prio: e.priority || 0, note: e.note } : { ep: '', prio: 0, note: '' },
      fields: [{ k: 'ep', label: T('Endpoint (host:port)'), req: true, mono: true, ph: '10.166.10.14:9095', validate: function (v) { return !epRe.test(v || '') ? T('host:port, e.g. 10.0.0.5:9090') : g.endpoints.some(function (x) { return x.addr === v && x !== e; }) ? T('already in this group') : ''; } },
        { k: 'prio', label: T('Priority'), mono: true, hint: T('Higher is preferred. 0 = no preference (sticky leader).'), validate: function (v) { return isNaN(Number(v)) ? T('number') : ''; } }, { k: 'note', label: T('Note'), span: 4 }],
      onSave: function (v) {
        var body = { addr: v.ep, priority: Number(v.prio) || 0, note: v.note }; if (ed && e.maintenance_until) body.maintenance_until = e.maintenance_until;
        var p = ed ? API.put('/api/endpoints/groups/' + API.enc(g.name) + '/endpoints/' + API.enc(e.addr), body) : API.post('/api/endpoints/groups/' + API.enc(g.name) + '/endpoints', body);
        return act(p, T('Endpoint saved'), function () { closeAll(); refreshPanel().then(function () { return probeAndShow(g.name, v.ep, false); }, function () { /* toasted */ }); });
      } });
  }
  function maintForm(g, e) {
    formModal({ title: T('Maintenance · {a}', { a: e.addr }), banner: T('During maintenance the endpoint is never queried and its availability alerts are dropped. The engine switches leader if needed (and tells you).'), values: { until: toLocalInput(Date.now() / 1000 + 7200) },
      fields: [{ k: 'until', label: T('Until'), req: true, mono: true, ph: 'YYYY-MM-DD HH:MM', validate: function (v) { var t = parseLocalInput(v); return t === null ? 'YYYY-MM-DD HH:MM' : t <= Date.now() / 1000 ? T('must be in the future') : ''; } }], okLabel: T('Start maintenance'),
      onSave: function (v) { return act(API.post('/api/endpoints/groups/' + API.enc(g.name) + '/endpoints/' + API.enc(e.addr) + '/maintenance', { until: parseLocalInput(v.until) }), T('Maintenance until {t}', { t: v.until }), function () { closeAll(); refreshPanel(); }); } });
  }

  ALM.start({ page: 'endpoints', title: T('Endpoints & targets'), sub: T('Prometheus servers the engine queries, and the targets they scrape'), doc: T('doc.endpoints'), init: function () {
    var c = document.getElementById('content');
    c.innerHTML = '<div class="page-actions"><div class="tabs" id="tabs"><button data-t="ds" class="on">' + T('Datasources') + '</button><button data-t="targets">' + T('Targets') + '</button><button data-t="hist">' + T('History') + '</button><button data-t="stats">' + T('Stability') + '</button></div>' +
      '<span class="grow"></span>' + (admin() ? '<button class="btn" id="probe">' + icon('refresh') + ' ' + T('Probe all') + '</button>' : '') + (admin() ? '<button class="btn primary" id="addg">' + icon('server') + ' ' + T('Add group') + '</button>' : '') + '</div><div id="panel">' + skeleton(5, 4) + '</div>';
    hydrate(c); refreshPanel();
    document.getElementById('tabs').onclick = function (e) {
      var b = e.target.closest('button'); if (!b) return; T_ = b.dataset.t; document.querySelectorAll('#tabs button').forEach(function (x) { x.classList.toggle('on', x === b); });
      if (document.getElementById('addg')) document.getElementById('addg').hidden = T_ !== 'ds'; refreshPanel();
    };
    if (admin()) document.getElementById('addg').onclick = function () { grpForm(null); };
    if (document.getElementById('probe')) document.getElementById('probe').onclick = function () { var b = this; b.disabled = true; probeAndShow(null, null, false).then(function () { b.disabled = false; }, function () { b.disabled = false; }); };
    var panel = document.getElementById('panel');
    panel.onkeydown = function (e) { if (e.key === 'Enter' && e.target.id === 'hostq') { e.preventDefault(); lookupHost(); } };
    panel.onchange = function (e) {
      if (e.target.id === 'hg') { HG = e.target.value; refreshPanel(); } if (e.target.id === 'sd') { DAYS = Number(e.target.value); refreshPanel(); }
    };
    panel.onclick = function (e) {
      if (e.target.closest('#hostgo')) { lookupHost(); return; }
      if (e.target.closest('#trefresh')) { API.get('/api/targets', { refresh: true }).then(function () { refreshPanel(); }); return; }
      var card = e.target.closest('[data-g]'); if (!card || T_ !== 'ds') return;
      var g = GROUPS.filter(function (x) { return x.name === card.dataset.g; })[0], ga = e.target.closest('[data-ga]'), tr = e.target.closest('tr[data-ep]'), a = e.target.closest('[data-act]');
      if (ga) {
        var k = ga.dataset.ga;
        if (k === 'probe') { probeAndShow(g.name, null, false); return; }
        if (k === 'addep') return epForm(g); if (k === 'editg') return grpForm(g);
        if (k === 'delg') return confirmBox(T('Delete group “{g}”?', { g: g.name }), T('Open alerts of this group are closed <b>silently</b> and its state is dropped. History is kept.') + '<div class="banner crit" style="margin-top:12px">' + icon('alert') + '<div>' + T('Rules whose <span class="mono">groups</span> regex matched it will simply stop matching.') + '</div></div>',
          function () { act(API.del('/api/endpoints/groups/' + API.enc(g.name), {}, { quiet: true }).catch(function (e) { return refsConfirm(e, T('Delete group “{g}”?', { g: g.name }), T('Delete anyway'), function () { return API.del('/api/endpoints/groups/' + API.enc(g.name), { force: true }); }); }), T('Group deleted'), refreshPanel); });
      }
      if (tr) {
        var ep = g.endpoints.filter(function (x) { return x.addr === tr.dataset.ep; })[0], what = a ? a.dataset.act : (admin() ? 'edit' : '');
        var base = '/api/endpoints/groups/' + API.enc(g.name) + '/endpoints/' + API.enc(ep.addr);
        if (what === 'probe') { probeAndShow(g.name, ep.addr, false); return; }
        if (what === 'maint') { if (ep.role === 'maint') return act(API.post(base + '/maintenance', { until: null }), T('Maintenance ended · probing'), refreshPanel); return maintForm(g, ep); }
        if (what === 'rm') {
          if (g.endpoints.length <= 1) { toast(T('A group needs at least one endpoint — delete the group instead'), 'err'); return; }
          return confirmBox(T('Remove {a}?', { a: ep.addr }), ep.role === 'active' ? T('This is the <b>current leader</b>: the engine will switch to another replica and notify. State and alerts are kept (same group).') : T('Alerts are not affected: state belongs to the group, not to one endpoint.'),
            function () { act(API.del(base), T('Endpoint removed'), refreshPanel); }, T('Remove'));
        }
        if (what === 'edit') epForm(g, ep);
      }
    };
  } });
})();
