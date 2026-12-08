(function () {
  'use strict';
  var S = { lv: '', src: 'engine', q: '' }, rows = [], timer = null, newest = 0, wrapOn = true, epoch = 0;
  var LV = [['', 'All levels'], ['ERROR', 'ERROR'], ['WARNING', 'WARN'], ['INFO', 'INFO'], ['DEBUG', 'DEBUG']];
  var lvChips = function () { return LV.map(function (l) { return '<button class="chip ' + (S.lv === l[0] ? 'on' : '') + '" data-l="' + l[0] + '">' + esc(l[0] === '' ? T(l[1]) : l[1]) + '</button>'; }).join(''); };
  var MAXROWS = 5000, uid = 0, seen = {};   /* seen: (ts:seq) -> row, for the lines whose ts equals `newest` (the only ones a `>=` poll can repeat) */
  var hash = function (t) { var h = 5381, i; t = String(t).split('\n')[0]; for (i = 0; i < t.length; i++) h = ((h * 33) ^ t.charCodeAt(i)) >>> 0; return h; };
  /* (ts, seq, hash of the first line): a multi-line entry can grow (same key, longer msg); the hash keeps a changed seq (file rotated
     or cut mid-second) from silently pointing at a different line */
  var rkey = function (r) { return r.ts + ':' + (r.seq === undefined ? '' : r.seq) + ':' + hash(r.msg); };
  function mark(text) {                       /* highlight on the RAW text, escape each piece: a match can never split an HTML entity */
    text = String(text === null || text === undefined ? '' : text); if (!S.q) return esc(text);
    var low = text.toLowerCase(), needle = S.q.toLowerCase(), out = '', last = 0, i;   /* plain substring: no RegExp, so no ReDoS in the browser */
    if (low.length !== text.length) return esc(text);                                    /* case mapping changed the length: skip highlighting */
    while ((i = low.indexOf(needle, last)) !== -1) {
      out += esc(text.slice(last, i)) + '<mark>' + esc(text.slice(i, i + needle.length)) + '</mark>'; last = i + needle.length;
    }
    return out + esc(text.slice(last));
  }
  function setMsg(el, text) { el.innerHTML = mark(text); }                    /* mark() escapes every piece */
  function line(r, isNew) {
    var lv = r.level === 'WARNING' ? 'WARN' : r.level;
    return '<div class="logline ' + (isNew ? 'new' : '') + '" data-i="' + num(r._k) + '"><span class="t muted">' + esc(r.time ? r.time.slice(5) : '') + '</span><span class="lv ' + esc(lv) + '">' + esc(lv) + '</span><span class="src muted" title="' + esc(r.logger) + '">' + esc(r.logger) + '</span><span class="msg">' + mark(r.msg) + '</span></div>';
  }
  var query = function (extra) { return Object.assign({ source: S.src, level: S.lv, q: S.q, limit: 300 }, extra || {}); };
  function paint() {
    document.getElementById('count').textContent = T('{n} lines shown', { n: rows.length });
    return rows.length ? rows.slice().reverse().map(function (r) { return line(r); }).join('') : '<div class="empty"><div class="big">🔍</div>' + T('No log lines match.') + '</div>';
  }
  function remember() {
    seen = {}; rows.forEach(function (r) { if (r.ts === newest) seen[rkey(r)] = r; });
  }
  function load() {
    var my = ++epoch;
    return API.get('/api/logs', query()).then(function (r) {
      if (my !== epoch) return paint();
      var sn = document.getElementById('skipnote'); if (sn) sn.hidden = true;
      r.forEach(function (x) { x._k = ++uid; });
      rows = r; newest = r.length ? r[r.length - 1].ts : 0; remember(); return paint();
    });
  }
  function tick() {
    var my = epoch;                                                           /* a response from before a filter change is ignored */
    API.get('/api/logs', query({ after: newest, limit: 2000, meta: 1 }), { quiet: true }).then(function (res) {
      if (my !== epoch) return;
      var r = res.items || [], note = document.getElementById('skipnote'); if (note) note.hidden = !res.truncated;
      var fresh = [];
      r.forEach(function (x) {                                                /* `>=` polling repeats the newest second: skip known lines, refresh grown ones */
        var old = seen[rkey(x)];
        if (!old) { fresh.push(x); return; }
        if (old.msg !== x.msg) {
          old.msg = x.msg; var el = document.querySelector('.logline[data-i="' + num(old._k) + '"] .msg'); if (el) setMsg(el, old.msg);
        }
      });
      if (!fresh.length) return; var box = document.getElementById('box');
      var top = fresh[fresh.length - 1].ts; if (top > newest) { newest = top; seen = {}; }
      fresh.forEach(function (x) { x._k = ++uid; if (x.ts === newest) seen[rkey(x)] = x; rows.push(x); });
      var html = fresh.slice().reverse().map(function (x) { return line(x, true); }).join('');
      var empty = box.querySelector('.empty'); if (empty) box.innerHTML = '';
      box.insertAdjacentHTML('afterbegin', html);
      if (rows.length > MAXROWS) {                                              /* cap memory and DOM: oldest lines are at the bottom */
        rows.splice(0, rows.length - MAXROWS);
        while (box.children.length > MAXROWS) box.removeChild(box.lastChild);
      }
      document.getElementById('count').textContent = T('{n} lines shown', { n: rows.length });
    }, function () { /* keep polling */ });
  }
  function filterChanged() { return reload('#box', load); }
  ALM.start({ page: 'logs', title: T('Logs'), sub: T('Engine, supervisor and web logs · read only'), doc: T('doc.logs'), init: function () {
    var c = document.getElementById('content');
    c.innerHTML = '<div class="card"><div class="card-head" style="margin-bottom:12px"><div class="chips" id="lv"></div><span class="sp"></span>' +
      '<select class="select" id="src"><option value="engine">' + T('Engine') + '</option><option value="supervisor">' + T('Supervisor') + '</option><option value="web">' + T('Web') + '</option></select>' +
      '<label class="search" style="width:240px;height:40px">' + icon('search') + '<input id="q" placeholder="' + esc(T('Search text')) + '"></label></div>' +
      '<div class="row" style="margin-bottom:12px;flex-wrap:wrap"><label class="row" style="gap:8px"><button class="switch" id="tail" aria-label="' + esc(T('Live tail')) + '"></button><b>' + T('Live tail') + '</b></label>' +
      '<span class="live" id="liveind" hidden><i></i>' + T('streaming') + '</span><span class="sp grow"></span><span class="muted" id="count"></span>' +
      '<button class="btn sm" id="wrap">' + icon('logs') + ' ' + T('Wrap') + '</button><button class="btn sm" id="refresh">' + icon('refresh') + ' ' + T('Refresh') + '</button></div>' +
      '<div class="banner" id="skipnote" hidden>' + T('Some log lines were skipped (too many new lines while the tab was hidden).') + '</div><div class="logbox" id="box">' + skeleton(8, 1) + '</div></div>';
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
      var l = e.target.closest('.logline'); if (!l) return; var k = +l.dataset.i, r = rows.find(function (x) { return x._k === k; }); if (!r) return;
      var lv = r.level === 'WARNING' ? 'WARN' : r.level;
      openDrawer({ title: T('Log line'), details: '<span class="badge ' + (lv === 'ERROR' || lv === 'CRITICAL' ? 'b-crit' : lv === 'WARN' ? 'b-warn' : 'b-info') + '">' + esc(lv) + '</span><dl class="kv"><dt>' + T('Time') + '</dt><dd class="mono">' + esc(r.time) + '</dd><dt>' + T('Logger') + '</dt><dd>' + esc(r.logger) + '</dd><dt>' + T('Source') + '</dt><dd>' + esc(S.src) + '</dd></dl><div class="sec-title">' + T('Message') + '</div><div class="code" style="white-space:pre-wrap">' + esc(r.msg) + '</div>' + cliBlock(['alm logs ' + S.src + ' -f']) });
    };
  } });
})();
