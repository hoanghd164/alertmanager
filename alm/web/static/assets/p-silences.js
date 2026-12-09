(function () {
  'use strict';
  var F = 'active', rows = [];
  var chips = function () { return [['active', 'Active'], ['expired', 'Expired'], ['all', 'All']].map(function (c) { return '<button class="chip ' + (F === c[0] ? 'on' : '') + '" data-f="' + c[0] + '">' + esc(T(c[1])) + '</button>'; }).join(''); };
  function view() {
    return API.get('/api/silences', { active_only: F === 'active' }).then(function (all) {
      rows = all.filter(function (s) { return F === 'all' || F === 'active' || !s.active; });
      document.getElementById('cnt').textContent = rows.length;
      if (!rows.length) return '<div class="empty"><div class="big">🔔</div>' + T('No silences here.') + '</div>';
      var admin = isAdmin();
      return table([T('Id'), T('Rule'), T('Labels'), T('Until'), T('Reason'), [T('Muted'), 'num'], T('By')].concat(admin ? [[T('Actions'), 'act']] : []), rows.map(function (s) {
        var c = ['<span class="mono" style="white-space:nowrap">' + esc(s.id) + '</span>', '<span class="mono">' + esc(s.rule) + '</span>', '<span class="mono">' + esc(matchToText(s.match) || '—') + '</span>',
          s.active ? esc(fmtTs(s.until)) + '<div class="muted" style="font-size:11.5px">' + T('{d} left', { d: esc(fmtDur(s.remaining_s)) }) + '</div>' : '<span class="badge b-gray">' + T('expired') + '</span>',
          '<div style="max-width:320px;white-space:normal;word-break:break-word">' + esc(s.reason) + '</div>', num(s.hits), esc(s.created_by)];
        if (admin) c.push(rowMenu((s.active ? [[T('Expire now'), 'exp', '', 'clock']] : []).concat([[T('Edit'), 'edit', '', 'rule'], [T('Delete'), 'del', 'del', 'x']])));
        return { a: 'data-id="' + esc(s.id) + '"', c: c };
      }));
    });
  }
  var rr = function () { document.getElementById('chips').innerHTML = chips(); return reload('#tbl', view); };
  ALM.start({ page: 'silences', title: T('Silences'), sub: T('Mute matching alerts for a while · they are still tracked, just not sent'), doc: T('doc.silences'), init: function () {
    var c = document.getElementById('content');
    c.innerHTML = '<div class="page-actions"><div class="chips" id="chips"></div><span class="grow"></span>' + (isAdmin() ? '<button class="btn primary" id="add">' + icon('mute') + ' ' + T('New silence') + '</button>' : '') + '</div>' +
      '<div class="card"><div class="card-head"><h3>' + T('Silences') + '</h3><span class="badge b-gray" id="cnt"></span></div><div class="tablewrap" id="tbl">' + skeleton(4, 6) + '</div></div>';
    hydrate(c); rr();
    if (isAdmin()) document.getElementById('add').onclick = function () { silenceForm(null, rr); };
    document.getElementById('chips').onclick = function (e) { var b = e.target.closest('[data-f]'); if (b) { F = b.dataset.f; rr(); } };
    document.getElementById('tbl').onclick = function (e) {
      var tr = e.target.closest('tr[data-id]'); if (!tr || !isAdmin()) return;
      var s = rows.filter(function (x) { return x.id === tr.dataset.id; })[0], a = e.target.closest('[data-act]'), act = a ? a.dataset.act : 'edit';
      if (act === 'edit') return silenceForm(s, rr);
      if (act === 'exp') return act2(API.post('/api/silences/' + API.enc(s.id) + '/expire', {}), T('Silence expired · alerts resume'));
      confirmBox(T('Delete silence {id}?', { id: s.id }), T('Muted alerts resume sending on the next loop.'), function () { act2(API.del('/api/silences/' + API.enc(s.id)), T('Silence deleted')); });
    };
    function act2(p, msg) { return window.act(p, msg, rr); }
  } });
})();
