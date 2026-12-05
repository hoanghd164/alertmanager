(function () {
  'use strict';
  var S = { lv: '', src: 'engine', q: '' }, rows = [], timer = null, newest = 0, wrapOn = true;
  var LV = [['', 'All levels'], ['ERROR', 'ERROR'], ['WARNING', 'WARN'], ['INFO', 'INFO'], ['DEBUG', 'DEBUG']];
  var lvChips = function () { return LV.map(function (l) { return '<button class="chip ' + (S.lv === l[0] ? 'on' : '') + '" data-l="' + l[0] + '">' + esc(l[0] === '' ? T(l[1]) : l[1]) + '</button>'; }).join(''); };
  function mark(text) {
    var t = esc(text); if (!S.q) return t;
    try { return t.replace(new RegExp('(' + esc(S.q) + ')', 'ig'), '<mark>$1</mark>'); } catch (e) { return t; }
  }
  function line(r, isNew) {
    var lv = r.level === 'WARNING' ? 'WARN' : r.level;
    return '<div class="logline ' + (isNew ? 'new' : '') + '" data-i="' + num(rows.indexOf(r)) + '"><span class="t muted">' + esc(r.time ? r.time.slice(5) : '') + '</span><span class="lv ' + esc(lv) + '">' + esc(lv) + '</span><span class="src muted">' + esc(r.logger) + '</span><span class="msg">' + mark(r.msg) + '</span></div>';
  }
  var query = function (extra) { return Object.assign({ source: S.src, level: S.lv, q: S.q, limit: 300 }, extra || {}); };
  function paint() {
    document.getElementById('count').textContent = T('{n} lines shown', { n: rows.length });
    return rows.length ? rows.slice().reverse().map(function (r) { return line(r); }).join('') : '<div class="empty"><div class="big">🔍</div>' + T('No log lines match.') + '</div>';
  }
  function load() {
    return API.get('/api/logs', query()).then(function (r) { rows = r; newest = r.length ? r[r.length - 1].ts : 0; return paint(); });
  }
  function tick() {
    API.get('/api/logs', query({ after: newest, limit: 200 }), { quiet: true }).then(function (r) {
      if (!r.length) return; var box = document.getElementById('box'); newest = r[r.length - 1].ts;
      var html = r.slice().reverse().map(function (x) { rows.push(x); return line(x, true); }).join('');
      var empty = box.querySelector('.empty'); if (empty) box.innerHTML = '';
      box.insertAdjacentHTML('afterbegin', html); document.getElementById('count').textContent = T('{n} lines shown', { n: rows.length });
    }, function () { /* keep polling */ });
  }
  function filterChanged() { return reload('#box', load); }
  ALM.start({ page: 'logs', title: T('Logs'), sub: T('Engine, supervisor and web logs · read only'), doc: T('doc.logs'), init: function () {
    var c = document.getElementById('content');
    c.innerHTML = '<div class="card"><div class="card-head" style="margin-bottom:12px"><div class="chips" id="lv"></div><span class="sp"></span>' +
      '<select class="select" id="src"><option value="engine">' + T('Engine') + '</option><option value="supervisor">' + T('Supervisor') + '</option><option value="web">' + T('Web') + '</option></select>' +
      '<label class="search" style="width:240px;height:40px">' + icon('search') + '<input id="q" placeholder="' + esc(T('Search text (regex ok)')) + '"></label></div>' +
      '<div class="row" style="margin-bottom:12px;flex-wrap:wrap"><label class="row" style="gap:8px"><button class="switch" id="tail" aria-label="' + esc(T('Live tail')) + '"></button><b>' + T('Live tail') + '</b></label>' +
      '<span class="live" id="liveind" hidden><i></i>' + T('streaming') + '</span><span class="sp grow"></span><span class="muted" id="count"></span>' +
      '<button class="btn sm" id="wrap">' + icon('logs') + ' ' + T('Wrap') + '</button><button class="btn sm" id="refresh">' + icon('refresh') + ' ' + T('Refresh') + '</button></div>' +
      '<div class="logbox" id="box">' + skeleton(8, 1) + '</div></div>';
    hydrate(c);
    document.getElementById('lv').innerHTML = lvChips(); filterChanged();
    document.getElementById('lv').onclick = function (e) { var b = e.target.closest('[data-l]'); if (b) { S.lv = b.dataset.l; document.getElementById('lv').innerHTML = lvChips(); filterChanged(); } };
    document.getElementById('src').onchange = function (e) { S.src = e.target.value; filterChanged(); };
    document.getElementById('q').oninput = debounce(function (e) { S.q = e.target.value; filterChanged(); }, 350);
    document.getElementById('refresh').onclick = filterChanged;
    document.getElementById('wrap').onclick = function () { wrapOn = !wrapOn; document.querySelectorAll('.logline .msg').forEach(function (m) { m.style.whiteSpace = wrapOn ? 'pre-wrap' : 'nowrap'; }); };
    var tail = document.getElementById('tail');
    tail.onclick = function () {
      tail.classList.toggle('on'); var on = tail.classList.contains('on'); document.getElementById('liveind').hidden = !on; clearInterval(timer);
      if (on) timer = setInterval(function () { if (!document.hidden) tick(); }, 2000);
    };
    document.getElementById('box').onclick = function (e) {
      var l = e.target.closest('.logline'); if (!l) return; var r = rows[+l.dataset.i]; if (!r) return;
      var lv = r.level === 'WARNING' ? 'WARN' : r.level;
      openDrawer({ title: T('Log line'), details: '<span class="badge ' + (lv === 'ERROR' || lv === 'CRITICAL' ? 'b-crit' : lv === 'WARN' ? 'b-warn' : 'b-info') + '">' + esc(lv) + '</span><dl class="kv"><dt>' + T('Time') + '</dt><dd class="mono">' + esc(r.time) + '</dd><dt>' + T('Logger') + '</dt><dd>' + esc(r.logger) + '</dd><dt>' + T('Source') + '</dt><dd>' + esc(S.src) + '</dd></dl><div class="sec-title">' + T('Message') + '</div><div class="code" style="white-space:pre-wrap">' + esc(r.msg) + '</div>' + cliBlock(['alm logs ' + S.src + ' -f']) });
    };
  } });
})();
