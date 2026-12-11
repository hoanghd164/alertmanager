/* Console runtime: icons, theme, escaping, toasts, modal/drawer, form/confirm kit, shell, partial reload. No fake data. */
(function () {
  'use strict';
var ICONS = {
    logo: '<path d="M7 18a4 4 0 0 1-.5-7.97A5.5 5.5 0 0 1 17 8.5a4.5 4.5 0 0 1 .5 9z"/>',
    dash: '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
    bell: '<path d="M6 9a6 6 0 1 1 12 0c0 5 2 6 2 7H4c0-1 2-2 2-7z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
    rule: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h6M9 17h6"/>',
    server: '<rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01M7 17h.01"/>',
    send: '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
    mute: '<path d="M11 5 6 9H3v6h3l5 4z"/><path d="m16 9 5 6M21 9l-5 6"/>',
    logs: '<path d="M4 6h16M4 12h16M4 18h10"/>',
    grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.3.9a7 7 0 0 0-2-1.2L14.2 3h-4l-.4 2.6a7 7 0 0 0-2 1.2l-2.3-.9-2 3.4 2 1.5a7 7 0 0 0 0 2.4l-2 1.5 2 3.4 2.3-.9a7 7 0 0 0 2 1.2l.4 2.6h4l.4-2.6a7 7 0 0 0 2-1.2l2.3.9 2-3.4-2-1.5c.1-.4.1-.8.1-1.2z"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    filter: '<path d="M3 5h18M6 12h12M10 19h4"/>',
    out: '<path d="M9 21H5V3h4M16 17l5-5-5-5M21 12H9"/>',
    moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
    panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
    x: '<path d="M6 6l12 12M18 6 6 18"/>',
    chev: '<path d="m6 9 6 6 6-6"/>', left: '<path d="m15 18-6-6 6-6"/>', right: '<path d="m9 18 6-6-6-6"/>',
    refresh: '<path d="M20 11a8 8 0 0 0-14-4M4 5v4h4M4 13a8 8 0 0 0 14 4M20 19v-4h-4"/>',
    dl: '<path d="M12 3v12M7 11l5 5 5-5M5 21h14"/>',
    alert: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17h.01"/>',
    check: '<path d="m5 12 5 5 9-10"/>', clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    db: '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
    zap: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>', eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>', user: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6 8-6s8 2 8 6"/>',
    book: '<path d="M4 4h7a3 3 0 0 1 3 3v14a2 2 0 0 0-2-2H4zM20 4h-6"/><path d="M20 4v15h-6"/>', copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
    globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>', more: '<path d="M12 5h.01M12 12h.01M12 19h.01"/>',
  };  var icon = function (n, cls) { return '<svg class="i ' + (cls || '') + '" viewBox="0 0 24 24">' + (ICONS[n] || '') + '</svg>'; };
  window.icon = icon;
  var hydrate = function (root) {
    (root || document).querySelectorAll('i[data-i]').forEach(function (el) { el.outerHTML = icon(el.dataset.i, el.className); });
  };
  window.hydrate = hydrate;

  /* ---------------- escaping and small formatters ---------------- */
  var ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  var esc = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return ESC[c]; }); };
  window.esc = esc;
  window.num = function (x) { var n = Number(x); return isFinite(n) ? String(n) : '0'; };
  var p2 = function (n) { return (n < 10 ? '0' : '') + n; };
  window.fmtTs = function (ts, short) {
    if (!ts) return '—';
    var d = new Date(Number(ts) * 1000); if (isNaN(d)) return esc(ts);
    var day = d.getFullYear() + '-' + p2(d.getMonth() + 1) + '-' + p2(d.getDate()), tm = p2(d.getHours()) + ':' + p2(d.getMinutes()) + ':' + p2(d.getSeconds());
    return short ? tm : day + ' ' + tm;
  };
  window.fmtDur = function (s) {
    s = Math.max(0, Math.round(Number(s) || 0)); var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    if (d) return d + 'd ' + h + 'h'; if (h) return h + 'h ' + m + 'm'; if (m) return m + 'm ' + (s % 60) + 's'; return s + 's';
  };
  window.fmtAgo = function (ts) { return ts ? window.fmtDur(Date.now() / 1000 - Number(ts)) : '—'; };
  window.fmtVal = function (v) { if (v === null || v === undefined) return '—'; var n = Number(v); return isFinite(n) ? String(Math.round(n * 1000) / 1000) : esc(v); };
  window.toLocalInput = function (ts) { var d = new Date(Number(ts) * 1000); return d.getFullYear() + '-' + p2(d.getMonth() + 1) + '-' + p2(d.getDate()) + ' ' + p2(d.getHours()) + ':' + p2(d.getMinutes()); };
  /* Strict: the Date is built, then year/month/day/hour/minute are compared back with the typed components. A rolled-over date
     (2026-02-31 -> 03-03) or a nonexistent DST time (hour skipped by the clock change) differs and gives null = format error. */
  window.parseLocalInput = function (s) {
    var m = /^(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)$/.exec(String(s || '').trim()); if (!m) return null;
    var d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]);
    if (d.getFullYear() !== +m[1] || d.getMonth() !== +m[2] - 1 || d.getDate() !== +m[3] || d.getHours() !== +m[4] || d.getMinutes() !== +m[5]) return null;
    return d.getTime() / 1000;
  };

  /* ---------------- theme ---------------- */
  var q = new URLSearchParams(location.search), root = document.documentElement;
  var wantTheme = q.get('theme') || store.get('alm-theme', '') || 'auto';
  var applyTheme = function (t) {
    root.dataset.theme = t === 'auto' ? (window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : t;
  };
  applyTheme(wantTheme);
  window.setTheme = function (t) { store.set('alm-theme', t); applyTheme(t); };
  if (store.get('alm-accent', '')) root.dataset.accent = store.get('alm-accent', '');
  window.setAccent = function (a) { if (a) root.dataset.accent = a; else delete root.dataset.accent; store.set('alm-accent', a || ''); };

  /* ---------------- toast / progress / modal / drawer ---------------- */
  window.toast = function (msg, kind) {
    var w = document.querySelector('.toasts'); if (!w) { w = document.createElement('div'); w.className = 'toasts'; document.body.appendChild(w); }
    var t = document.createElement('div'); t.className = 'toast ' + (kind || ''); t.innerHTML = icon(kind === 'err' ? 'alert' : 'check') + '<span></span>';
    t.querySelector('span').textContent = String(msg);
    w.appendChild(t); setTimeout(function () { t.remove(); }, kind === 'err' ? 6000 : 3200);
  };
  var pb, pbn = 0;
  var progress = function (on) {
    if (!pb) { pb = document.createElement('div'); pb.className = 'progressbar'; document.body.appendChild(pb); }
    if (on) { pbn++; pb.style.opacity = 1; pb.style.width = '70%'; }
    else if (--pbn <= 0) { pbn = 0; pb.style.width = '100%'; setTimeout(function () { if (!pbn) { pb.style.opacity = 0; pb.style.width = 0; } }, 250); }
  };
  window.skeleton = function (rows, cols) {
    var cells = ''; for (var c = 0; c < cols; c++) cells += '<span class="skel"></span>';
    var out = ''; for (var r = 0; r < rows; r++) out += '<div class="skelrow" style="grid-template-columns:repeat(' + num(cols) + ',1fr)">' + cells + '</div>';
    return '<div class="skelgrid">' + out + '</div>';
  };
  /* Partial reload: only `target` is replaced; `render` may be async and returns an HTML string. */
  window.reload = function (target, render, opts) {
    var el = typeof target === 'string' ? document.querySelector(target) : target; if (!el) return Promise.resolve();
    var seq = (el._seq = (el._seq || 0) + 1);
    el.classList.add('loading'); progress(true);
    return Promise.resolve().then(render).then(function (html) {
      if (seq !== el._seq) return;
      if (typeof html === 'string') { el.innerHTML = html; hydrate(el); }
      var st = document.querySelector('[data-updated]'); if (st) st.textContent = T('Updated {t}', { t: fmtTs(Date.now() / 1000, true) });
    }, function (e) {
      if (seq === el._seq) el.innerHTML = '<div class="empty"><div class="big">⚠️</div>' + esc(e && e.message || e) + '</div>';
    }).then(function () { if (seq === el._seq) el.classList.remove('loading'); progress(false); });
  };
  var scrim = function () { return document.querySelector('.scrim'); };
  window.openModal = function (html, wide) {
    var m = document.querySelector('.modal'); m.className = 'modal on' + (wide ? ' wide' : ''); m.innerHTML = html; hydrate(m); scrim().classList.add('on');
    return m;
  };
  window.closeAll = function () {
    document.querySelectorAll('.modal,.drawer,.side').forEach(function (e) { e.classList.remove('on'); });
    scrim().classList.remove('on');
  };
  window.openDrawer = function (o) {
    var d = document.querySelector('.drawer'); d.querySelector('.dt').textContent = o.title || T('Details');
    d.querySelector('[data-pane=details]').innerHTML = o.details || '<div class="empty"><div class="big">👈</div>' + T('Select a row to see its details here.') + '</div>';
    d.querySelector('[data-pane=docs]').innerHTML = o.docs || window.PAGE_DOCS || '<p class="muted">' + T('No page notes.') + '</p>';
    hydrate(d); d.classList.add('on'); scrim().classList.add('on'); d.querySelector('.tabs button[data-tab=' + (o.tab || 'details') + ']').click();
  };

  /* ---------------- tables / pagers / badges ---------------- */
  /* heads: [label | [label, 'num'|'act', sortKey, 'asc'|'desc'|'']] ; rows: [{a: 'data-id="x"', s: 'opacity:.6', c: [html cells]}] (cells are trusted HTML) */
  window.table = function (heads, rows) {
    var h = heads.map(function (x) {
      var l = Array.isArray(x) ? x[0] : x, c = Array.isArray(x) ? x[1] : '', k = Array.isArray(x) ? x[2] : '', d = Array.isArray(x) ? x[3] : '';
      if (!k) return '<th class="' + c + '">' + (l ? esc(l) : '') + '</th>';
      return '<th class="' + c + '" aria-sort="' + (d === 'asc' ? 'ascending' : d === 'desc' ? 'descending' : 'none') + '"><button type="button" class="thsort' + (d ? ' on' : '') + '" data-sort="' + esc(k) + '" title="' + esc(T('Sort by this column')) + '">' + esc(l) + ' <span class="arr">' + (d === 'asc' ? '▲' : d === 'desc' ? '▼' : '↕') + '</span></button></th>';
    }).join('');
    var b = rows.map(function (r) {
      return '<tr ' + (r.a || '') + (r.s ? ' style="' + esc(r.s) + '"' : '') + '>' + r.c.map(function (cell, i) {
        var x = heads[i], l = Array.isArray(x) ? x[0] : x, c = Array.isArray(x) ? x[1] : '';
        return '<td data-label="' + esc(l) + '"' + (c ? ' class="' + c + '"' : '') + '>' + cell + '</td>';
      }).join('') + '</tr>';
    }).join('');
    return '<table class="t"><thead><tr>' + h + '</tr></thead><tbody>' + b + '</tbody></table>';
  };
  window.pager = function (total, page, per) {
    var pages = Math.max(1, Math.ceil(total / per)), from = total ? (page - 1) * per + 1 : 0, to = Math.min(page * per, total);
    var lo = Math.max(1, Math.min(page - 2, pages - 4)), btn = '';
    for (var p = lo; p <= Math.min(pages, lo + 4); p++) btn += '<button class="' + (p === page ? 'on' : '') + '" data-p="' + p + '">' + p + '</button>';
    return '<span class="info">' + T('{a}–{b} of {n}', { a: from, b: to, n: total }) + '</span><button data-p="' + Math.max(1, page - 1) + '">' + icon('left') + '</button>' + btn +
      '<button data-p="' + Math.min(pages, page + 1) + '">' + icon('right') + '</button>';
  };
  window.rowMenu = function (items) {
    return '<span class="rowact">' + items.map(function (i) {
      return '<button class="iconbtn ' + (i[2] || '') + '" style="width:32px;height:32px;border-radius:9px" title="' + esc(i[0]) + '" aria-label="' + esc(i[0]) + '" data-act="' + esc(i[1]) + '">' + icon(i[3]) + '</button>';
    }).join('') + '</span>';
  };
  window.yamlBlock = function (t) { return '<div class="code">' + esc(t) + '</div>'; };
  var SEV = { critical: ['b-crit', T('Critical')], error: ['b-crit', T('Error')], warning: ['b-warn', T('Warning')], nodata: ['b-nodata', T('No data')], pending: ['b-info', T('Pending')],
    firing: ['b-crit', T('Firing')], inhibited: ['b-gray', T('Inhibited')], silenced: ['b-gray', T('Silenced')], info: ['b-info', T('Info')], quiet: ['b-gray', T('Quiet')], closed: ['b-gray', T('Closed')], acked: ['b-gray', T('Acknowledged')], ok: ['b-ok', T('OK')] };
  window.badge = function (kind, label) { var s = SEV[kind] || ['b-gray', kind]; return '<span class="badge ' + s[0] + '">' + esc(label || s[1]) + '</span>'; };
  /* badge describing an alert item as returned by /api/alerts */
  window.alertBadge = function (a) {
    if (a.ack) return badge('acked'); if (a.held_by) return badge('inhibited'); if (a.quiet) return badge('silenced');
    if (a.state === 'nodata') return badge('nodata'); if (a.state === 'pending') return badge('pending');
    return badge(a.severity === 'critical' || a.severity === 'error' ? 'critical' : a.severity === 'warning' ? 'warning' : 'info');
  };
  window.spark = function (pts, color, w, h) {
    w = w || 120; h = h || 56; if (!pts || pts.length < 2) return '';
    var mx = Math.max.apply(null, pts), mn = Math.min.apply(null, pts);
    var d = pts.map(function (p, i) { return [Math.round(i * (w - 4) / (pts.length - 1)) + 2, Math.round(h - 4 - (p - mn) / ((mx - mn) || 1) * (h - 10))]; });
    var line = d.map(function (p, i) { return (i ? 'L' : 'M') + p[0] + ' ' + p[1]; }).join(''), id = 'g' + Math.random().toString(36).slice(2, 7);
    return '<svg class="spark" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none"><defs><linearGradient id="' + id + '" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="' + color + '" stop-opacity=".25"/><stop offset="1" stop-color="' + color + '" stop-opacity="0"/></linearGradient></defs><path d="' + line + 'L' + (w - 2) + ' ' + h + 'L2 ' + h + 'Z" fill="url(#' + id + ')"/><path d="' + line + '" fill="none" stroke="' + color + '" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>';
  };
  window.donut = function (parts, size) {
    var tot = parts.reduce(function (a, p) { return a + p[1]; }, 0) || 1, off = 0, r = 52, c = 2 * Math.PI * r;
    var arcs = parts.map(function (p) { var l = p[1] / tot * c, s = '<circle cx="70" cy="70" r="' + r + '" fill="none" stroke="' + p[2] + '" stroke-width="20" stroke-dasharray="' + (l - 2) + ' ' + (c - l + 2) + '" stroke-dashoffset="' + (-off) + '"/>'; off += l; return s; }).join('');
    return '<svg class="donut" viewBox="0 0 140 140" width="' + (size || 150) + '" height="' + (size || 150) + '"><g transform="rotate(-90 70 70)">' + arcs + '</g><text x="70" y="68" text-anchor="middle" font-size="22" font-weight="800" fill="currentColor">' + num(parts.reduce(function (a, p) { return a + p[1]; }, 0)) + '</text><text x="70" y="86" text-anchor="middle" font-size="11" fill="#8a97b3">' + esc(T('alerts')) + '</text></svg>';
  };
  window.cliBlock = function (lines) { return '<div class="sec-title">' + T('Same from the CLI') + '</div><div class="code">' + esc(lines.join('\n')) + '</div>'; };
  window.debounce = function (fn, ms) { var t; return function () { var a = arguments, s = this; clearTimeout(t); t = setTimeout(function () { fn.apply(s, a); }, ms); }; };

  /* ---------------- generic form modal ---------------- */
  /* fields: {k,label,type:text|password|select|switch|textarea|multi,options:[[v,label]],hint(trusted html),ph,span,req,mono,show(vals),validate(v,vals)} */
  window.formModal = function (o) {
    var vals = Object.assign({}, o.values || {});
    var draw = function () {
      var f = function (x) {
        if (x.show && !x.show(vals)) return '';
        var v = vals[x.k] == null ? '' : vals[x.k], id = 'f_' + x.k, inp;
        if (x.type === 'select') inp = '<select id="' + id + '" data-k="' + esc(x.k) + '">' + x.options.map(function (p) { return '<option value="' + esc(p[0]) + '"' + (String(p[0]) === String(v) ? ' selected' : '') + '>' + esc(p[1]) + '</option>'; }).join('') + '</select>';
        else if (x.type === 'switch') inp = '<div class="row" style="height:40px"><button type="button" class="switch ' + (v ? 'on' : '') + '" data-sw="' + esc(x.k) + '" aria-label="' + esc(x.label) + '"></button><span class="muted">' + esc(x.swLabel || '') + '</span></div>';
        else if (x.type === 'textarea') inp = '<textarea id="' + id + '" data-k="' + esc(x.k) + '" rows="' + num(x.rows || 3) + '" placeholder="' + esc(x.ph || '') + '" class="mono">' + esc(v) + '</textarea>';
        else if (x.type === 'multi') inp = '<div class="chips" data-multi="' + esc(x.k) + '">' + (x.options.map(function (p) { return '<button type="button" class="chip ' + ((vals[x.k] || []).indexOf(p[0]) >= 0 ? 'on' : '') + '" data-v="' + esc(p[0]) + '">' + esc(p[1]) + '</button>'; }).join('') || '<span class="muted">' + T('none defined yet') + '</span>') + '</div>';
        else inp = '<input id="' + id + '" data-k="' + esc(x.k) + '" type="' + (x.type === 'password' ? 'password' : 'text') + '" value="' + esc(v) + '" placeholder="' + esc(x.ph || '') + '" ' + (x.mono ? 'class="mono"' : '') + ' autocomplete="off">';
        return '<div class="field" style="grid-column:span ' + num(x.span || 2) + '"><label for="' + id + '">' + (window.FH_LOOKUP && window.FH_LOOKUP(x) ? window.FH_LOOKUP(x) : esc(x.label)) + (x.req ? ' *' : '') + '</label>' + inp + (x.hint ? '<div class="hint">' + x.hint + '</div>' : '') + '<div class="err" data-err="' + esc(x.k) + '" hidden></div></div>';
      };
      var m = openModal('<div class="row" style="margin-bottom:14px"><h3 class="grow">' + esc(o.title) + '</h3><button class="iconbtn" style="width:34px;height:34px" data-x aria-label="' + esc(T('Close')) + '">' + icon('x') + '</button></div>' +
        (o.banner ? '<div class="banner info" style="margin-bottom:14px">' + icon('eye') + '<div>' + o.banner + '</div></div>' : '') +
        '<div class="formgrid">' + o.fields.map(f).join('') + '</div>' + (o.extra ? o.extra(vals) : '') +
        '<div class="row" style="margin-top:18px;justify-content:flex-end;flex-wrap:wrap">' + (o.test ? '<button class="btn" data-test>' + esc(o.test.label) + '</button><span class="grow"></span>' : '') +
        '<button class="btn" data-x>' + T('Cancel') + '</button><button class="btn ' + (o.danger ? 'danger' : 'primary') + '" data-ok>' + esc(o.okLabel || T('Save')) + '</button></div>', o.wide);
      m.querySelectorAll('[data-x]').forEach(function (b) { b.onclick = closeAll; });
      m.querySelectorAll('[data-k]').forEach(function (i) {
        i.oninput = function () { vals[i.dataset.k] = i.value; if (o.live) o.live(m, vals); };
        if (i.tagName === 'SELECT') i.onchange = function () { vals[i.dataset.k] = i.value; if (o.redraw) draw(); else if (o.live) o.live(m, vals); };
      });
      m.querySelectorAll('[data-sw]').forEach(function (b) { b.onclick = function () { vals[b.dataset.sw] = !vals[b.dataset.sw]; b.classList.toggle('on'); if (o.redraw) draw(); }; });
      m.querySelectorAll('[data-multi]').forEach(function (w) {
        w.onclick = function (e) { var c = e.target.closest('[data-v]'); if (!c) return; var k = w.dataset.multi, a = vals[k] = vals[k] || [], i = a.indexOf(c.dataset.v); if (i < 0) a.push(c.dataset.v); else a.splice(i, 1); c.classList.toggle('on'); if (o.live) o.live(m, vals); };
      });
      if (o.bind) o.bind(m, vals, draw);
      if (o.live) o.live(m, vals);
      var ok = m.querySelector('[data-ok]');
      ok.onclick = function () {
        var bad = false;
        o.fields.forEach(function (x) {
          var er = m.querySelector('[data-err="' + x.k + '"]'); if (!er) return; var msg = '';
          if (x.req && !String(vals[x.k] == null ? '' : vals[x.k]).trim() && (!x.show || x.show(vals))) msg = T('Required');
          else if (x.validate && (!x.show || x.show(vals))) msg = x.validate(vals[x.k], vals) || '';
          er.hidden = !msg; er.textContent = msg; if (msg) bad = true;
        });
        if (bad) return;
        var r = o.onSave && o.onSave(vals);
        if (r && r.then) { ok.disabled = true; r.then(function () { ok.disabled = false; }, function () { ok.disabled = false; }); }
      };
      if (o.test) m.querySelector('[data-test]').onclick = function () { o.test.run(vals); };
    };
    draw();
  };
  /* confirm dialog for dangerous actions; `body` is trusted HTML (callers esc() dynamic parts) */
  window.confirmBox = function (title, body, onYes, btn, safe) {
    var m = openModal('<h3 style="margin-bottom:8px">' + esc(title) + '</h3><div class="muted" style="margin-bottom:14px">' + body + '</div><div class="row" style="justify-content:flex-end"><button class="btn" data-x>' + T('Cancel') + '</button><button class="btn ' + (safe ? 'primary' : 'danger') + '" data-ok>' + esc(btn || T('Delete')) + '</button></div>');
    m.querySelector('[data-x]').onclick = closeAll;
    m.querySelector('[data-ok]').onclick = function () { closeAll(); onYes(); };
  };
  /* run an API call, toast the outcome, then refresh */
  window.act = function (p, okMsg, after) {
    return Promise.resolve(p).then(function (r) { if (okMsg) toast(okMsg); if (after) return after(r); return r; }, function () { /* API layer already toasted */ });
  };

  /* ---------------- shell ---------------- */
  var NAV = [['overview', T('Overview'), 'dash', 'overview.html'], ['alerts', T('Alerts'), 'bell', 'alerts.html'], ['rules', T('Rules'), 'rule', 'rules.html'],
    ['endpoints', T('Endpoints & targets'), 'server', 'endpoints.html'], ['notify', T('Notify'), 'send', 'notify.html'], ['silences', T('Silences'), 'mute', 'silences.html'],
    ['logs', T('Logs'), 'logs', 'logs.html'], ['testlab', T('Test lab'), 'zap', 'testlab.html'], ['sep'], ['settings', T('Settings'), 'gear', 'settings.html'], ['components', T('UI components'), 'grid', 'components.html']];
  var ME = null;
  window.ME = function () { return ME; };
  window.isAdmin = function () { return !!(ME && ME.user && ME.user.role === 'admin'); };

  function buildShell(cfg) {
    var b = document.body, content = document.getElementById('content'), shell = document.createElement('div'); shell.className = 'shell';
    var u = ME.user, proj = API.project() || ME.default_project || '';
    shell.innerHTML =
      '<aside class="side"><a class="brand" href="overview.html" style="text-decoration:none"><div class="logo">' + icon('logo') + '</div><span>' + esc(ME.ui.title || 'Alertmanager') + '</span></a>' +
      '<nav class="nav">' + NAV.map(function (n) { return n[0] === 'sep' ? '<div class="sep"></div>' : '<a href="' + n[3] + '" class="' + (n[0] === cfg.page ? 'active' : '') + '">' + icon(n[2]) + '<span>' + esc(n[1]) + '</span>' + (n[0] === 'alerts' ? '<em class="count" id="navcount" hidden></em>' : '') + '</a>'; }).join('') + '</nav>' +
      '<div class="side-card"><label class="muted" style="font-size:11px" for="projsel">' + T('Project') + '</label><select id="projsel" class="select" style="width:100%;height:32px;margin:4px 0 8px">' +
      (ME.projects.length ? ME.projects : [proj]).map(function (p) { return '<option ' + (p === proj ? 'selected' : '') + ' value="' + esc(p) + '">' + esc(p) + '</option>'; }).join('') +
      '</select><div class="engine" id="engstat"><span class="live"><i></i></span> <span>…</span></div></div>' +
      '<div class="side-user"><div class="avatar">' + esc((u.name || '?').charAt(0).toUpperCase()) + '</div><div class="who"><b>' + esc(u.name) + '</b><span>' + esc(u.role === 'admin' ? T('Administrator') : T('Viewer')) + '</span></div>' +
      '<a class="out" href="change-password.html" title="' + esc(T('Change password')) + '">' + icon('lock') + '</a><a class="out" href="#" id="logout" title="' + esc(T('Sign out')) + '">' + icon('out') + '</a></div></aside>' +
      '<div class="main"><header class="top"><button class="iconbtn hamb" id="hamb" aria-label="Menu">' + icon('menu') + '</button>' +
      '<div class="grow"><h1>' + esc(cfg.title || '') + '</h1><div class="sub">' + esc(cfg.sub || '') + '</div></div>' +
      '<label class="search">' + icon('search') + '<input placeholder="' + esc(T('Search alerts…  ( / )')) + '" id="gsearch"><span class="pill" style="padding:1px 6px">/</span></label>' +
      '<div class="bellwrap"><button class="iconbtn" id="bellbtn" title="' + esc(T('New alerts')) + '" aria-label="' + esc(T('New alerts')) + '" aria-expanded="false">' + icon('bell') + '<em class="bellnum" id="bellnum" hidden></em></button><div class="bellpanel" id="bellpanel" hidden></div></div>' +
      '<button class="iconbtn" id="langbtn" title="' + esc(T('Language')) + '" style="font-weight:700;font-size:12px">' + esc(window.I18N.lang.toUpperCase()) + '</button>' +
      '<button class="iconbtn" id="themebtn" title="' + esc(T('Theme')) + '"></button>' +
      '<button class="iconbtn" id="panelbtn" title="' + esc(T('Details / Docs / Live')) + '">' + icon('panel') + '</button></header></div>';
    shell.querySelector('.main').appendChild(content); b.prepend(shell);
    b.insertAdjacentHTML('beforeend', '<div class="scrim"></div><div class="modal" role="dialog" aria-modal="true"></div>' +
      '<aside class="drawer" aria-label="' + esc(T('Details')) + '"><div class="drawer-head"><b class="dt grow">' + T('Details') + '</b><button class="iconbtn" data-close aria-label="' + esc(T('Close')) + '">' + icon('x') + '</button></div>' +
      '<div style="padding:12px 20px 0"><div class="tabs"><button class="on" data-tab="details">' + T('Details') + '</button><button data-tab="docs">' + T('Docs') + '</button><button data-tab="live">' + T('Live') + '</button></div></div>' +
      '<div class="drawer-body"><div data-pane="details"></div><div data-pane="docs" hidden></div><div data-pane="live" hidden></div></div></aside>');
    window.PAGE_DOCS = cfg.doc || '';
    var tb = document.getElementById('themebtn'), paint = function () { tb.innerHTML = icon(root.dataset.theme === 'dark' ? 'sun' : 'moon'); }; paint();
    tb.onclick = function () { setTheme(root.dataset.theme === 'dark' ? 'light' : 'dark'); paint(); };
    document.getElementById('langbtn').onclick = function () { window.I18N.set(window.I18N.lang === 'vi' ? 'en' : 'vi'); location.reload(); };
    document.getElementById('hamb').onclick = function () { document.querySelector('.side').classList.add('on'); scrim().classList.add('on'); };
    document.getElementById('panelbtn').onclick = function () { openDrawer({ title: T('Panel'), tab: 'docs' }); };
    document.getElementById('logout').onclick = function (e) { e.preventDefault(); API.post('/api/logout', {}, { quiet: true, noRedirect: true }).then(function () { location.href = '/login.html'; }, function () { location.href = '/login.html'; }); };
    document.getElementById('projsel').onchange = function (e) { API.setProject(e.target.value); location.href = location.pathname; };
    scrim().onclick = closeAll; document.querySelector('[data-close]').onclick = closeAll;
    document.getElementById('gsearch').onkeydown = function (e) { if (e.key === 'Enter' && e.target.value.trim()) location.href = 'alerts.html?q=' + API.enc(e.target.value.trim()); };
    document.querySelectorAll('.drawer .tabs button').forEach(function (btn) {
      btn.onclick = function () {
        document.querySelectorAll('.drawer .tabs button').forEach(function (x) { x.classList.toggle('on', x === btn); });
        document.querySelectorAll('.drawer [data-pane]').forEach(function (p) { p.hidden = p.dataset.pane !== btn.dataset.tab; });
        if (btn.dataset.tab === 'live') {
          var pane = document.querySelector('[data-pane=live]'); pane.innerHTML = skeleton(5, 1);
          API.get('/api/events', { limit: 30 }, { quiet: true }).then(function (ev) {
            pane.innerHTML = '<div class="sec-title">' + T('Live events') + '</div><div class="feed">' + (ev || []).map(eventItem).join('') + '</div>';
            hydrate(pane);
          }, function () { pane.innerHTML = '<p class="muted">' + T('Could not load events.') + '</p>'; });
        }
      };
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); document.getElementById('gsearch').focus(); }
      if (e.key === 'Escape' && !document.querySelector('.hx.open')) closeAll();   /* an open help popover takes the first Escape (see closeQ): typed form data survives one press */
    });
    startBell();
    // engine status in the sidebar card + firing count in the nav
    API.get('/api/status', null, { quiet: true }).then(function (s) {
      var eng = s.engine || {}, el = document.getElementById('engstat');
      el.innerHTML = '<span class="live"><i></i></span> <span>' + esc(eng.alive ? T('engine up {d} · loop {i}s', { d: fmtDur(eng.up_s), i: eng.interval || '?' }) : T('engine not running')) + '</span>';
      var n = (s.alerts && s.alerts.firing) || 0, c = document.getElementById('navcount'); if (c && n) { c.textContent = n; c.hidden = false; }
    }, function () { document.getElementById('engstat').innerHTML = '<span>' + T('status unavailable') + '</span>'; });
  }

  /* ---------------- notification bell ---------------- */
  var BELL = { items: [], ids: {}, unread: 0, last: 0, newest: null, show: 'all', counts: {}, matched: 0 };      // show: not remembered, every page opens on All
  var KIND_TEXT = { alert: 'New alert', band_up: 'Got worse', nodata: 'No data', flapping: 'Flapping', ds_group_down: 'Datasource group down', resolved: 'Resolved' };
  var SHOWS = [['all', 'All'], ['active', 'Unresolved'], ['critical', 'Critical'], ['warning', 'Warning'], ['info', 'Info'], ['nodata', 'No data'], ['resolved', 'Resolved']];
  var BELL_REQ = 0;      // only the newest answer is painted: a slow poll must not undo a click
  window.bellUnread = function (id) { return Object.prototype.hasOwnProperty.call(BELL.ids, id); };
  function bellPaint(d, announce) {
    BELL.items = d.items || []; BELL.unread = d.unread || 0; BELL.last = d.last || 0; BELL.ids = {};
    BELL.counts = d.counts || {}; BELL.matched = d.matched || 0;
    (d.ids || []).forEach(function (i) { BELL.ids[i] = 1; });
    var n = document.getElementById('bellnum'); n.hidden = !BELL.unread; n.textContent = BELL.unread > 99 ? '99+' : BELL.unread;
    document.title = (BELL.unread ? '(' + (BELL.unread > 99 ? '99+' : BELL.unread) + ') ' : '') + document.title.replace(/^\(\d+\+?\) /, '');
    var top = BELL.items.length ? BELL.items[0].event : 0;
    var fresh = BELL.items.filter(function (a) { return a.event > BELL.newest && a.kind !== 'resolved'; });      // good news does not pop up
    if (announce && BELL.newest !== null && fresh.length) {
      toast(T('{n} new alerts', { n: fresh.length }) + ' · ' + (fresh[0].rule || fresh[0].title) + ' · ' + fresh[0].group, 'err');
    }
    BELL.newest = Math.max(BELL.newest || 0, top);
    if (!document.getElementById('bellpanel').hidden) bellList();
    document.dispatchEvent(new CustomEvent('alm:bell'));
  }
  function bellList() {
    var p = document.getElementById('bellpanel'), keep = p.querySelector('.bl'), pos = keep ? keep.scrollTop : 0;
    p.innerHTML = '<div class="bellhead"><b>' + T('New alerts') + '</b><span class="badge b-gray">' + num(BELL.unread) + '</span><span class="grow"></span>' +
      '<button class="btn sm" id="bellall"' + (BELL.matched ? '' : ' disabled') + '>' + icon('check') + ' ' + (BELL.show === 'all' ? T('Mark all read') : T('Mark {n} read', { n: num(BELL.matched) })) + '</button></div>' +
      '<div class="chips bellshow">' + SHOWS.filter(function (s) { return s[0] === 'all' || s[0] === 'active' || s[0] === 'resolved' ||s[0] === BELL.show || BELL.counts[s[0]]; }).map(function (s) {
        return '<button type="button" class="chip sm ' + (BELL.show === s[0] ? 'on' : '') + '" data-show="' + s[0] + '">' + esc(T(s[1])) + ' <span class="n">' + num(s[0] === 'all' ? BELL.unread : BELL.counts[s[0]] || 0) + '</span></button>';
      }).join('') + '</div><div class="bl">' +
      (BELL.items.length ? BELL.items.map(function (a, i) {
        var lab = Object.keys(a.labels || {}).filter(function (k) { return /^(instance|host|hostname|device|osd|pool|name)$/.test(k); }).map(function (k) { return a.labels[k]; }).join(' · ');
        return '<button type="button" class="bi sev-' + esc(a.kind === 'resolved' ? 'ok' : a.severity || 'info') + '" data-i="' + i + '"><span class="bt"><b>' + esc(a.rule || a.title) + '</b><time>' + esc(fmtTs(a.ts, true)) + '</time></span>' +
          '<span class="bs">' + (a.kind === 'resolved' ? '✅ ' : '') + esc(T(KIND_TEXT[a.kind] || a.kind)) + (a.severity ? ' · ' + esc(a.severity) : '') + ' · ' + esc(a.group) + (a.state === 'closed' && a.kind !== 'resolved' ?' · ✅ ' + esc(T('recovered')) : '') + '</span>' +
          (lab ? '<span class="bs mono">' + esc(lab) + '</span>' : '') + '</button>';
      }).join('') + (BELL.matched > BELL.items.length ? '<div class="empty">' + T('and {n} more', { n: num(BELL.matched - BELL.items.length) }) + '</div>' : '')
        : '<div class="empty"><div class="big">🔔</div>' + T('Nothing new.') + '</div>') + '</div>';
    hydrate(p); p.querySelector('.bl').scrollTop = pos;
  }
  function bellParams() { return BELL.show === 'all' ? {} : { show: BELL.show }; }
  function bellLoad(quietly) {
    var my = ++BELL_REQ;
    return API.get('/api/bell', bellParams(), { quiet: true }).then(function (d) { if (my === BELL_REQ) bellPaint(d, !quietly); }, function () { /* next poll */ });
  }
  function bellMark(body) {
    var my = ++BELL_REQ;
    return API.post('/api/bell/read', body, { params: bellParams() }).then(function (d) { if (my === BELL_REQ) bellPaint(d, false); }, function () { /* toasted */ });
  }
  /* opening an alert from anywhere (table, drawer) counts as reading it */
  window.bellSeen = function (id) {
    var a = BELL.items.filter(function (x) { return x.id === id; })[0];
    if (window.bellUnread(id)) bellMark({ id: id, event: a ? a.event : BELL.last });
  };
  function startBell() {
    var btn = document.getElementById('bellbtn'), p = document.getElementById('bellpanel');
    var show = function (on) { p.hidden = !on; btn.setAttribute('aria-expanded', on ? 'true' : 'false'); if (on) { bellList(); bellLoad(); } };
    btn.onclick = function () { show(p.hidden); };
    /* over the header, the filter buttons or a short list there is nothing to scroll: swallow the wheel instead of moving the page */
    p.addEventListener('wheel', function (e) {
      var l = e.target.closest('.bl');
      if (!l || l.scrollHeight <= l.clientHeight) e.preventDefault();
    }, { passive: false });
    document.addEventListener('click', function (e) { if (!p.hidden && e.target.isConnected && !e.target.closest('.bellwrap')) show(false); });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') show(false); });
    p.onclick = function (e) {
      if (e.target.closest('#bellall')) { bellMark({ all: true, upto: BELL.last, show: BELL.show }); return; }
      var f = e.target.closest('[data-show]');
      if (f) { e.stopPropagation(); BELL.show = f.dataset.show; BELL.items = []; BELL.matched = 0; bellList(); bellLoad(true); return; }     // stop: the redraw detaches the button
      var b = e.target.closest('[data-i]'); if (!b) return;
      var a = BELL.items[+b.dataset.i];
      var mark = function () { return bellMark({ id: a.id, event: a.event }); };
      if (a.ds) { mark().then(function () { location.href = 'endpoints.html'; }); return; }
      if (a.state === 'closed' && window.openTimeline) { mark(); show(false); window.openTimeline(a.id); return; }     // recovered: its timeline is kept for a while
      if (!window.openAlert) { mark(); return; }
      show(false);
      window.openAlert(a.id);                                                   // marks it read
    };
    bellLoad();
    setInterval(function () { if (!document.hidden) bellLoad(); }, 20000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) bellLoad(); });
  }

  var EV_ICON = { alert: '🔴', band_up: '🔥', band_down: '🟡', resolved: '✅', nodata: '❓', reminder: '🔔', flapping: '♻️', silenced: '🔇', inhibited: '⛔', audit: '📝', config_error: '❌' };
  window.eventItem = function (e) {
    var who = e.rule_id ? '<b>' + esc(e.rule_id) + '</b> ' : '';
    return '<div class="it"><time>' + esc(fmtTs(e.ts, true)) + '</time><div>' + (EV_ICON[e.kind] || '•') + ' ' + who + esc(e.title || e.kind || '') + (e.message ? ' · ' + esc(String(e.message).slice(0, 140)) : '') + '</div></div>';
  };

  window.addEventListener('unhandledrejection', function (e) {
    var r = e.reason; if (r && r.status !== undefined && r.code) return;     // API errors were already shown
    if (window.toast) toast(T('Unexpected error: {m}', { m: (r && r.message) || r }), 'err');
  });

  /* ALM.start({page,title,sub,doc,init}) : authenticate, build the shell, run the page */
  window.ALM = {
    start: function (cfg) {
      var go = function () {
        API.me().then(function (me) {
          ME = me;
          if (!store.get('alm-lang', '') && me.ui && me.ui.language && me.ui.language !== window.I18N.lang) { window.I18N.set(me.ui.language); location.reload(); return; }
          if (!q.get('theme') && !store.get('alm-theme', '') && me.ui && me.ui.theme) applyTheme(me.ui.theme);
          if (me.user.must_change) { location.href = '/change-password.html'; return; }
          document.title = (cfg.title || 'Alertmanager') + ' · ' + (me.ui.title || 'Alertmanager');
          document.documentElement.lang = window.I18N.lang;
          buildShell(cfg); hydrate();
          if (cfg.init) return cfg.init(me);
        }).catch(function () { /* 401 handled by the API layer; other errors already toasted */ });
      };
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
    },
    plain: function (fn) { // pages without the shell (login, change password)
      var go = function () { document.documentElement.lang = window.I18N.lang; fn(); hydrate(); };
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go); else go();
    }
  };
})();

(function () {
  'use strict';
  /* qlabel(labelHtml, yamlKey, helpText, under): label + "?" button + popover + the config key it maps to */
  window.qlabel = function (label, key, help, under) {
    return '<span class="qw">' + label + (help ? '<button type="button" class="qbtn" data-q aria-label="' + esc(T('Explain')) + '" title="' + esc(T('Explain')) + '">?</button><span class="hx' + (under ? ' under' : '') + '" role="tooltip">' + esc(help) + '</span>' : '') + '</span>' + (key ? '<code class="kp" title="' + esc(T('Matching key in the config file')) + '">' + esc(key) + '</code>' : '');
  };
  var closeQ = function () { Array.prototype.forEach.call(document.querySelectorAll('.hx.open'), function (n) { n.classList.remove('open'); }); };
  document.addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('[data-q]') : null, x = b ? b.parentNode.querySelector('.hx') : null, was = x && x.classList.contains('open');
    if (e.target.closest && e.target.closest('.hx')) return;
    closeQ(); if (x && !was) x.classList.add('open');
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeQ(); });
})();

(function () {
  'use strict';
  var FH = {
    "Name": ["channels.<name> | receivers.<name> | groups.<name> | contacts.<name>", T("Name used by rules to refer to this item. Receivers and groups share one namespace, so a group cannot have the same name as a receiver.")],
    "Bot token": ["channels.<name>.bot_token", T("Token from BotFather. It is stored in notify.yml and never shown again; leave it empty when editing to keep the current one.")],
    "Proxy": ["channels.<name>.proxy", T("Empty or default = use the proxy from Settings. none = connect directly. Or a proxy URL (scheme, host and port) for this bot only.")],
    "Bot": ["receivers.<name>.channel", T("Which bot (channel) sends the messages of this receiver.")],
    "Chat id": ["receivers.<name>.chat_id", T("Telegram chat that receives the messages. Groups and supergroups are negative numbers such as -1001234567890. Add the bot to the chat first, then read the id from getUpdates.")],
    "Topic id (optional)": ["receivers.<name>.topic_id", T("Only for forum-style supergroups: id of the topic to post into. Empty = the main chat.")],
    "Receivers": ["groups.<name>", T("The receivers that get every message sent to this group. One message is delivered to each member, so a group is the way to alert several chats at once.")],
    "Telegram handle": ["contacts.<name>", T("The @username mentioned in the message. A rule lists contact names, and the handle is what appears in the text.")],
    "Group name": ["datasources.prometheus.<GROUP>", T("A datasource group, normally one Prometheus cluster with several replicas. Rules pick groups with their `groups` regex.")],
    "Canary queries (one per line)": ["datasources.canary.<GROUP>", T("A replica is eligible for leader only if each query returns at least one series. This avoids electing a replica that is up but empty. Empty = health checks only.")],
    "Endpoints (one per line, host:port)": ["datasources.prometheus.<GROUP>[].endpoint", T("Prometheus replicas of this group. The engine queries one leader and fails over to another according to the datasource policy in Settings.")],
    "Endpoint (host:port)": ["datasources.prometheus.<GROUP>[].endpoint", T("Address of the Prometheus replica as host:port, without the URL scheme.")],
    "Priority": ["datasources.prometheus.<GROUP>[].priority", T("Higher is preferred as leader. 0 = no preference: the current leader stays until it fails (sticky).")],
    "Note": ["datasources.prometheus.<GROUP>[].note", T("Free text for people (where the replica lives, who owns it). Not used by the engine.")],
    "Until": ["datasources.prometheus.<GROUP>[].maintenance_until", T("The endpoint is skipped as leader until this time, so you can restart or upgrade it without a failover alert storm. It is written into main.yml and ends by itself.")]
  };
  /* formModal fields keep their EN label in x.label (already translated by T); look the help up by the untranslated key x.hk or by label */
  window.FH_LOOKUP = function (x) {
    if (x.nohelp) return '';                       /* explicit opt-out: the label only looks like a documented key */
    var h = FH[x.hk || x.label];
    if (!h) { for (var k in FH) { if (T(k) === x.label) { h = FH[k]; break; } } }
    return h ? qlabel(esc(x.label), h[0], h[1], true) : '';
  };
})();
