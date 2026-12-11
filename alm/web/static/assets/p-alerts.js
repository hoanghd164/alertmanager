(function () {
  'use strict';
  var PER = 15, qs = new URLSearchParams(location.search);
  var st = { kind: 'all', page: 1, q: qs.get('q') || '', rule: '', group: '', cat: '', sort: '', dir: '', sel: {}, items: [] };
  /* first click on a column: the direction people usually want (names A-Z; worst, biggest, newest first); second: reversed; third: default order */
  var FIRST = { severity: 'desc', rule: 'asc', group: 'asc', value: 'desc', since: 'desc' };
  var SORTS = [['', 'Default order'], ['severity', 'Severity'], ['rule', 'Rule'], ['group', 'Group'], ['value', 'Value'], ['since', 'Since']];
  var KINDS = [['all', 'All'], ['firing', 'Firing'], ['pending', 'Pending'], ['nodata', 'No data'], ['inhibited', 'Inhibited'], ['silenced', 'Silenced'], ['acked', 'Acknowledged'], ['closed', 'Closed']];

  function params() { return { state: st.kind === 'all' ? '' : st.kind, rule: st.rule, group: st.group, q: st.q, cat: st.cat, sort: st.sort, dir: st.dir, limit: PER, offset: (st.page - 1) * PER }; }
  /* one row of quick-filter buttons; hidden when there is nothing to choose from */
  function facet(label, attr, counts, on) {
    var names = Object.keys(counts || {}); if (on && names.indexOf(on) < 0) names.push(on);
    names.sort(); if (names.length < 2 && !on) return '';
    var total = names.reduce(function (a, k) { return a + (counts[k] || 0); }, 0);
    var chip = function (k, text, n) { return '<button class="chip sm ' + (on === k ? 'on' : '') + '" data-' + attr + '="' + esc(k) + '">' + esc(text) + ' <span class="n">' + num(n) + '</span></button>'; };
    return '<div class="facet"><span class="lbl">' + esc(label) + '</span><div class="chips">' + chip('', T('All'), total) + names.map(function (k) { return chip(k, k, counts[k] || 0); }).join('') + '</div></div>';
  }
  function head(label, cls, key) { return [label, cls, key, st.sort === key ? st.dir : '']; }
  function setSort(key, dir) { st.sort = key; st.dir = dir; st.page = 1; document.getElementById('fsort').value = key; go(); }
  function chips(c) {
    var s = (c && c.state) || {}, ex = (c && c.extra) || {};
    return KINDS.map(function (k) { var n = k[0] === 'all' ? Object.keys(s).reduce(function (a, x) { return a + s[x]; }, 0) : (k[0] in s ? s[k[0]] : (ex[k[0]] || 0)); return '<button class="chip ' + (st.kind === k[0] ? 'on' : '') + '" data-k="' + k[0] + '">' + esc(T(k[1])) + (n != null ? ' <span class="n">' + num(n) + '</span>' : '') + '</button>'; }).join('');
  }
  function selBar() {
    var n = Object.keys(st.sel).length, b = document.getElementById('selbar'); b.hidden = !n;
    document.getElementById('seln').textContent = T('{n} selected', { n: n });
  }
  function view() {
    return API.get('/api/alerts', params()).then(function (r) {
      if (!r.items.length && r.total > 0 && st.page > 1) { st.page = Math.ceil(r.total / PER); return view(); }       // the list shrank under the current page
      st.items = r.items; document.getElementById('chips').innerHTML = chips(r.counts);
      document.getElementById('cnt').textContent = T('{n} alerts', { n: r.total });
      var f = r.facets || {}; document.getElementById('facets').innerHTML = facet(T('Rule type'), 'cat', f.cat, st.cat) + facet(T('Group'), 'grp', f.group, st.group);
      document.getElementById('pager').innerHTML = pager(r.total, st.page, PER); hydrate(document.getElementById('pager'));
      if (!r.items.length) return '<div class="empty"><div class="big">🎉</div>' + T('No alerts match this filter.') + '</div>';
      var admin = isAdmin();
      var heads = (admin ? [['', 'sel-col']] : []).concat([head(T('Severity'), '', 'severity'), head(T('Rule'), '', 'rule'), head(T('Group'), '', 'group'), T('Series'), head(T('Value'), 'num', 'value'), head(T('Since'), '', 'since'), T('Receivers')]);
      return table(heads, r.items.map(function (a) {
        var cells = [alertBadge(a), '<b>' + esc(a.rule) + '</b>' + (window.bellUnread(a.id) ? ' <span class="newtag">' + T('NEW') + '</span>' : '') + '<div class="muted" style="font-size:12px">' + esc(a.title) + '</div>', esc(a.group), labelsHtml(a.labels, 3), '<b>' + esc(fmtVal(a.value)) + '</b>',
          '<span class="muted">' + esc(fmtTs(a.since)) + '</span>' + (a.state === 'closed' && a.ended ? '<div class="muted" style="font-size:12px">' + T('resolved {t}', { t: esc(fmtTs(a.ended)) }) + '</div>' : ''), (a.receivers || []).map(function (x) { return '<span class="pill">' + esc(x) + '</span>'; }).join(' ') || '<span class="muted">—</span>'];
        if (admin) cells.unshift(a.history ? '' : '<input type="checkbox" class="cb" data-sel="' + esc(a.id) + '" ' + (st.sel[a.id] ? 'checked' : '') + ' aria-label="' + esc(T('Select')) + '">');       // history: nothing left to act on
        return { a: 'data-id="' + esc(a.id) + '"' + (a.history ? ' data-ep="' + esc(a.since) + '"' : ''), c: cells };
      }));
    });
  }
  function go() { return reload('#tbl', view).then(selBar); }

  ALM.start({ page: 'alerts', title: T('Alerts'), sub: T('Every series the engine tracks, with its state'), doc: T('doc.alerts'), init: function () {
    var c = document.getElementById('content');
    c.innerHTML = '<div class="page-actions"><div class="chips" id="chips"></div><span class="grow"></span><span class="live"><i></i><span data-updated></span></span><button class="btn" id="refresh">' + icon('refresh') + ' ' + T('Refresh') + '</button></div>' +
      '<div class="facets" id="facets"></div>' +
      '<div class="card"><div class="card-head"><h3>' + T('Alerts') + '</h3><span class="badge b-gray" id="cnt"></span><span class="sp"></span>' +
      '<select class="select m-only" id="fsort" aria-label="' + esc(T('Sort by')) + '">' + SORTS.map(function (s) { return '<option value="' + s[0] + '">' + esc(T(s[1])) + '</option>'; }).join('') + '</select>' +
      '<select class="select" id="frule"><option value="">' + T('All rules') + '</option></select><select class="select" id="fgrp"><option value="">' + T('All groups') + '</option></select>' +
      '<label class="search" style="width:220px;height:36px">' + icon('search') + '<input id="q" placeholder="' + esc(T('Filter rule, host, group')) + '" value="' + esc(st.q) + '"></label></div>' +
      '<div class="row" id="selbar" hidden style="margin-bottom:12px;flex-wrap:wrap"><b id="seln"></b><button class="btn sm" id="bulk">' + icon('mute') + ' ' + T('Silence selected') + '</button><button class="btn sm" id="back">' + icon('check') + ' ' + T('Acknowledge selected') + '</button><button class="btn sm" id="breset" style="color:var(--crit)">' + icon('refresh') + ' ' + T('Reset selected') + '</button><button class="btn sm ghost" id="clr">' + T('Clear selection') + '</button></div>' +
      '<div class="tablewrap" id="tbl">' + skeleton(8, 6) + '</div><div class="pager" id="pager"></div></div>';
    hydrate(c);
    API.get('/api/rules', null, { quiet: true }).then(function (rs) { document.getElementById('frule').insertAdjacentHTML('beforeend', rs.map(function (r) { return '<option value="' + esc(r.id) + '">' + esc(r.id) + '</option>'; }).join('')); });
    API.get('/api/endpoints', null, { quiet: true }).then(function (e) { document.getElementById('fgrp').insertAdjacentHTML('beforeend', e.groups.map(function (g) { return '<option value="' + esc(g.name) + '">' + esc(g.name) + '</option>'; }).join('')); });
    go();
    document.getElementById('chips').onclick = function (e) { var b = e.target.closest('[data-k]'); if (b) { st.kind = b.dataset.k; st.page = 1; go(); } };
    document.getElementById('pager').onclick = function (e) { var b = e.target.closest('[data-p]'); if (b) { st.page = +b.dataset.p; go(); } };
    document.getElementById('q').oninput = debounce(function (e) { st.q = e.target.value; st.page = 1; go(); }, 300);
    document.getElementById('frule').onchange = function (e) { st.rule = e.target.value; st.page = 1; go(); };
    document.getElementById('fgrp').onchange = function (e) { st.group = e.target.value; st.page = 1; go(); };
    document.getElementById('refresh').onclick = go;
    document.getElementById('facets').onclick = function (e) {
      var b = e.target.closest('[data-cat],[data-grp]'); if (!b) return;
      if (b.dataset.cat !== undefined) st.cat = b.dataset.cat === st.cat ? '' : b.dataset.cat;
      else { st.group = b.dataset.grp === st.group ? '' : b.dataset.grp; document.getElementById('fgrp').value = st.group; }
      st.page = 1; go();
    };
    document.getElementById('fsort').onchange = function (e) { setSort(e.target.value, FIRST[e.target.value] || ''); };
    document.getElementById('clr').onclick = function () { st.sel = {}; go(); };
    document.getElementById('tbl').onclick = function (e) {
      var th = e.target.closest('[data-sort]');
      if (th) {
        var k = th.dataset.sort, other = FIRST[k] === 'asc' ? 'desc' : 'asc';
        if (st.sort !== k) setSort(k, FIRST[k]); else if (st.dir === FIRST[k]) setSort(k, other); else setSort('', '');
        return;
      }
      var cb = e.target.closest('[data-sel]');
      if (cb) { if (cb.checked) { st.sel[cb.dataset.sel] = st.items.filter(function (a) { return a.id === cb.dataset.sel; })[0]; } else delete st.sel[cb.dataset.sel]; selBar(); return; }
      var r = e.target.closest('tr[data-id]'); if (!r) return;
      if (r.dataset.ep) { if (window.bellSeen) window.bellSeen(r.dataset.id); openTimeline(r.dataset.id, r.dataset.ep); } else openAlert(r.dataset.id);
    };
    /* forget the selected alerts: the engine re-evaluates on its next loop (no cron needed). Still-bad series come back as NEW alerts and are
       sent after the rule's `for`; leftovers whose series no longer exists simply disappear. No message is sent for the forgotten ones. */
    document.getElementById('breset').onclick = function () {
      var items = Object.keys(st.sel).map(function (k) { return st.sel[k]; }).filter(Boolean);
      if (!items.length) return;
      confirmBox(T('Reset {n} alerts?', { n: num(items.length) }),
        T('Their state is forgotten on the engine’s next loop, with <b>no message</b> (no Resolved). Series whose metric is still bad come back as <b>new alerts</b> and are sent after the rule’s <b>for</b>; leftovers whose series no longer exists simply disappear.'),
        function () {
          Promise.all(items.map(function (a) { return API.post('/api/alerts/' + API.enc(a.id) + '/reset', {}, { quiet: true }).then(function () { return 1; }, function () { return 0; }); })).then(function (rs) {
            var ok = rs.reduce(function (x, y) { return x + y; }, 0);
            st.sel = {};
            toast(T('{n} reset queued · the engine applies it on its next loop', { n: num(ok) }) + (ok < items.length ? ' · ' + T('{n} failed', { n: num(items.length - ok) }) : ''), ok < items.length ? 'err' : '');
            go(); setTimeout(go, 35000);
          });
        }, T('Reset'));
    };
    document.getElementById('back').onclick = function () {
      var ids = Object.keys(st.sel).map(function (k) { return st.sel[k]; }).filter(Boolean).map(function (a) { return a.id; });
      if (ids.length) ackForm(ids, function () { st.sel = {}; go(); });
    };
    document.getElementById('bulk').onclick = function () {
      var items = Object.keys(st.sel).map(function (k) { return st.sel[k]; }).filter(Boolean);
      formModal({ title: T('Silence {n} alerts', { n: items.length }), banner: T('One silence per selected series is created. They are still tracked, just not sent.'), values: { hours: '4', reason: '' },
        fields: [{ k: 'hours', label: T('Duration'), type: 'select', options: [['1', T('1 hour')], ['4', T('4 hours')], ['24', T('24 hours')], ['168', T('7 days')]] }, { k: 'reason', label: T('Reason'), req: true, span: 4 }],
        okLabel: T('Silence'), onSave: function (v) {
          var until = Math.round(Date.now() / 1000 + 3600 * Number(v.hours));
          return Promise.all(items.map(function (a) {
            var match = {}; Object.keys(a.labels || {}).forEach(function (k) { match[k] = reEsc(a.labels[k]); });
            return API.post('/api/alerts/silence', { rule: reEsc(a.rule), match: match, until: until, reason: v.reason });
          })).then(function () { closeAll(); st.sel = {}; toast(T('{n} silences created', { n: items.length })); go(); }, function () { /* toasted */ });
        } });
    };
    setInterval(function () { if (!document.hidden && !document.querySelector('.modal.on')) go(); }, 30000);
    /* the NEW tags follow the bell: redraw the tags only, without reloading the list */
    document.addEventListener('alm:bell', function () {
      document.querySelectorAll('#tbl tr[data-id]').forEach(function (tr) {
        var tag = tr.querySelector('.newtag'), on = window.bellUnread(tr.dataset.id), b = tr.querySelector('td b');
        if (!on && tag) tag.remove(); else if (on && !tag && b) b.insertAdjacentHTML('afterend', ' <span class="newtag">' + T('NEW') + '</span>');
      });
    });
    /* an alert was reset from its drawer: re-read the list now and again after one engine loop (the engine applies it on its next loop) */
    document.addEventListener('alm:alerts-changed', function () { go(); setTimeout(go, 35000); });
  } });
})();
