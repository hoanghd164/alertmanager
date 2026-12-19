(function () {
  'use strict';
  var PER = 8, st = { kind: 'all', page: 1, q: '', tab: 'alerts', win: '24h' }, ov = null;
  var KINDS = [['all', 'All', null], ['critical', 'Critical', 'critical'], ['warning', 'Warning', 'warning'], ['pending', 'Pending', 'pending'], ['nodata', 'No data', 'nodata'], ['inhibited', 'Inhibited', 'inhibited'], ['silenced', 'Silenced', 'silenced']];

  function counts() {
    var a = (ov.status.alerts) || {};
    return { all: (a.firing || 0) + (a.pending || 0) + (a.nodata || 0), critical: a.critical || 0, warning: a.warning || 0, pending: a.pending || 0, nodata: a.nodata || 0, inhibited: a.inhibited || 0, silenced: a.silenced || 0 };
  }
  function chips() {
    var c = counts();
    return KINDS.map(function (k) { return '<button class="chip ' + (st.kind === k[0] ? 'on' : '') + '" data-k="' + k[0] + '">' + esc(T(k[1])) + ' <span class="n">' + num(c[k[0]]) + '</span></button>'; }).join('');
  }
  function params() {
    var p = { limit: PER, offset: (st.page - 1) * PER, q: st.q };
    if (st.kind === 'critical' || st.kind === 'warning') { p.severity = st.kind; p.state = 'firing'; }
    else if (st.kind !== 'all') p.state = st.kind;
    return p;
  }
  function alertsPanel() {
    return API.get('/api/alerts', params()).then(function (r) {
      if (!r.items.length && r.total > 0 && st.page > 1) { st.page = Math.ceil(r.total / PER); return alertsPanel(); }
      document.getElementById('cnt').textContent = T('{n} alerts', { n: r.total });
      document.getElementById('pager').innerHTML = pager(r.total, st.page, PER); hydrate(document.getElementById('pager'));
      return alertsTable(r.items);
    });
  }
  function dsPanel() {
    document.getElementById('pager').innerHTML = '';
    return API.get('/api/endpoints/history', { since: st.win, limit: 50 }).then(function (rows) {
      document.getElementById('cnt').textContent = T('{n} switches', { n: rows.length });
      if (!rows.length) return '<div class="empty"><div class="big">✅</div>' + T('No datasource switches in this period.') + '</div>';
      return table([T('Time'), T('Group'), T('From'), T('To'), T('Reason')], rows.map(function (h) {
        return { c: ['<span class="mono">' + esc(fmtTs(h.ts)) + '</span>', esc(h.grp), '<span class="mono">' + esc(h.from_ep || '—') + '</span>', '<span class="mono">' + esc(h.to_ep || '—') + '</span>', badge(h.reason === 'down' ? 'critical' : h.reason === 'failback' ? 'ok' : 'nodata', h.reason) + ' ' + esc(h.detail || '')] };
      }));
    });
  }
  function rulesPanel() {
    document.getElementById('pager').innerHTML = '';
    return API.get('/api/rules').then(function (rows) {
      rows.sort(function (a, b) { return (b.firing + b.pending) - (a.firing + a.pending); });
      document.getElementById('cnt').textContent = T('{n} rules', { n: rows.length });
      return table([T('Rule'), T('Type'), [T('Firing'), 'num'], [T('Pending'), 'num'], T('Every')], rows.map(function (r) {
        return { c: ['<b>' + esc(r.title) + '</b><div class="muted mono">' + esc(r.id) + '</div>', esc(r.kind), '<span class="num">' + num(r.firing) + '</span>', num(r.pending), esc(r.every)] };
      }));
    });
  }
  var PANELS = { alerts: alertsPanel, ds: dsPanel, rules: rulesPanel };
  var TITLES = { alerts: 'Open alerts', ds: 'Datasource switches', rules: 'Rules by activity' };

  function go() {
    document.getElementById('panelTitle').textContent = T(TITLES[st.tab]);
    document.getElementById('chips').hidden = st.tab !== 'alerts'; document.getElementById('winsel').hidden = st.tab !== 'ds';
    document.getElementById('chips').innerHTML = chips();
    return reload('#tbl', PANELS[st.tab]);
  }

  function statCards() {
    var s = ov.status, a = s.alerts || {}, loops = ov.loops || [], eps = [], healthy = 0, total = 0, cool = 0;
    (ov.endpoints.groups || []).forEach(function (g) { g.endpoints.forEach(function (e) { total++; if (e.role === 'cooldown' || e.state === 'down') cool++; else if (e.role !== 'maint') healthy++; eps.push(e); }); });
    var lp = s.loop || {}, fir = loops.map(function (l) { return l.firing; }), dur = loops.map(function (l) { return l.dur; });
    return '<div class="card stat"><div class="ico ic-crit">' + icon('bell') + '</div><div class="num">' + num(a.firing) + '</div><div class="delta">' + T('firing · {c} critical · {w} warning', { c: num(a.critical), w: num(a.warning) }) + '</div>' + spark(fir, '#f04438') + '</div>' +
      '<div class="card stat"><div class="ico ic-ok">' + icon('server') + '</div><div class="num">' + num(healthy) + ' / ' + num(total) + '</div><div class="delta">' + T('endpoints usable · {n} down or in cooldown', { n: num(cool) }) + '</div></div>' +
      '<div class="card stat"><div class="ico ic-info">' + icon('zap') + '</div><div class="num">' + esc(Math.round((lp.dur || 0) * 100) / 100) + ' s</div><div class="delta">' + T('loop · p95 {p} s · queue {q}', { p: esc(Math.round((lp.p95_s || 0) * 100) / 100), q: num((s.sender || {}).queued) }) + '</div>' + spark(dur, '#2e90fa') + '</div>';
  }
  function sideCards() {
    var COL = ['#0b63f6', '#f79009', '#f04438', '#7a5af8', '#12b76a', '#2e90fa', '#667085'];
    var by = {}; ov._alerts.forEach(function (a) { by[a.group] = (by[a.group] || 0) + 1; });
    var ks = Object.keys(by).sort(function (x, y) { return by[y] - by[x]; }), parts = ks.slice(0, 6).map(function (k, i) { return [k, by[k], COL[i]]; });
    var rest = ks.slice(6).reduce(function (n, k) { return n + by[k]; }, 0); if (rest) parts.push([T('others'), rest, COL[6]]);
    var d1 = '<div class="card-head"><h3>' + T('Alerts by cluster') + '</h3></div>' + (parts.length ? '<div class="donut-wrap">' + donut(parts, 150) + '<div class="legend">' + parts.map(function (p) { return '<div><i style="background:' + p[2] + '"></i>' + esc(p[0]) + '<b>' + num(p[1]) + '</b></div>'; }).join('') + '</div></div>' : '<div class="empty"><div class="big">🎉</div>' + T('No open alerts.') + '</div>');
    var d2 = '<div class="card-head"><h3>' + T('Datasource health') + '</h3><span class="sp"></span><a href="endpoints.html">' + T('View all') + '</a></div>' + ((ov.endpoints.groups || []).slice(0, 6).map(function (g) {
      var lead = g.endpoints.filter(function (e) { return e.role === 'active'; })[0], bad = g.endpoints.filter(function (e) { return e.role === 'cooldown' || e.state === 'down'; }).length;
      var ok = g.endpoints.length ? Math.round(100 * (g.endpoints.length - bad) / g.endpoints.length) : 0;
      return '<div class="ds-item"><div class="l1">' + esc(g.name) + ' ' + (lead ? '<span class="badge b-ok">' + T('leader {a}', { a: esc(String(lead.addr || '').replace(/^[A-Za-z][A-Za-z0-9+.-]*:\/\//, '').split(/[:\/]/)[0]) }) + '</span>' : '<span class="badge b-crit">' + T('no leader') + '</span>') + (bad ? '<span class="badge b-warn">' + T('{n} down', { n: num(bad) }) + '</span>' : '') + '<span>' + (lead && lead.latency_ms ? esc(Math.round(lead.latency_ms)) + ' ms' : '') + '</span></div><div class="bar ' + (bad ? 'warn' : '') + '"><i style="width:' + num(ok) + '%"></i></div></div>';
    }).join('') || '<div class="empty">' + T('No datasource groups yet.') + '</div>');
    var d3 = '<div class="card-head"><h3>' + T('Recent events') + '</h3></div><div class="feed">' + (ov.events.map(eventItem).join('') || '<span class="muted">' + T('No events.') + '</span>') + '</div>';
    return [d1, d2, d3];
  }

  ALM.start({ page: 'overview', title: T('Overview'), sub: T('Everything the engine is doing right now'), doc: T('doc.overview'), init: function (me) {
    var c = document.getElementById('content');
    c.innerHTML = '<div class="page-actions"><div class="tabs" id="mainTabs"><button class="on" data-v="alerts">' + T('Alerts') + '</button><button data-v="ds">' + T('Datasources') + '</button><button data-v="rules">' + T('Rules') + '</button></div>' +
      '<span class="grow"></span><span class="live"><i></i><span data-updated></span></span><select class="select" id="winsel" hidden><option value="1h">' + T('Last 1 hour') + '</option><option value="6h">' + T('Last 6 hours') + '</option><option value="24h" selected>' + T('Last 24 hours') + '</option><option value="7d">' + T('Last 7 days') + '</option></select>' +
      '<button class="btn" id="refresh">' + icon('refresh') + ' ' + T('Refresh') + '</button></div>' +
      '<section class="grid g-main"><div class="grid" style="gap:20px;min-width:0"><div class="grid g-stats" id="stats">' + skeleton(2, 3) + '</div>' +
      '<div class="card" id="mainPanel"><div class="card-head"><h3 id="panelTitle"></h3><span class="badge b-gray" id="cnt"></span><span class="sp"></span>' +
      '<label class="search" style="width:220px;height:36px">' + icon('search') + '<input id="q" placeholder="' + esc(T('Filter rule, host, group')) + '"></label></div>' +
      '<div class="chips" id="chips" style="margin-bottom:12px"></div><div class="tablewrap" id="tbl">' + skeleton(6, 5) + '</div><div class="pager" id="pager"></div></div></div>' +
      '<div class="aside" style="display:grid;gap:20px;align-content:start"><div class="card" id="side1"></div><div class="card" id="side2"></div><div class="card" id="side3"></div></div></section>';
    hydrate(c);
    var load = function () {
      return Promise.all([API.get('/api/overview'), API.get('/api/alerts', { limit: 500 })]).then(function (r) {
        ov = r[0]; ov._alerts = r[1].items;
        document.getElementById('stats').innerHTML = statCards(); hydrate(document.getElementById('stats'));
        var s = sideCards(); ['side1', 'side2', 'side3'].forEach(function (id, i) { var el = document.getElementById(id); el.innerHTML = s[i]; hydrate(el); });
        document.getElementById('side3').insertAdjacentHTML('beforeend', '');
        return go();
      });
    };
    load();
    document.getElementById('chips').onclick = function (e) { var b = e.target.closest('[data-k]'); if (b) { st.kind = b.dataset.k; st.page = 1; go(); } };
    document.getElementById('pager').onclick = function (e) { var b = e.target.closest('[data-p]'); if (b) { st.page = +b.dataset.p; go(); } };
    document.getElementById('q').oninput = debounce(function (e) { st.q = e.target.value; st.page = 1; go(); }, 300);
    document.getElementById('winsel').onchange = function (e) { st.win = e.target.value; go(); };
    document.getElementById('refresh').onclick = function () { load().then(function () { toast(T('Refreshed')); }); };
    document.getElementById('mainTabs').onclick = function (e) {
      var b = e.target.closest('button'); if (!b) return; st.tab = b.dataset.v; st.page = 1;
      document.querySelectorAll('#mainTabs button').forEach(function (x) { x.classList.toggle('on', x === b); }); go();
    };
    document.getElementById('tbl').onclick = function (e) { var r = e.target.closest('tr[data-id]'); if (r) openAlert(r.dataset.id); };
    setInterval(function () { if (!document.hidden) load(); }, 30000);
  } });
})();
