(function () {
  'use strict';
  var F = 'all', Q = '', LIST = [], NOTIFY = { groups: {}, receivers: {}, contacts: {} }, DEFMAP = false;   // DEFMAP: rule_defaults.notify is a map
  var SEVS = ['info', 'warning', 'error', 'critical'];
  var clone = function (o) { return JSON.parse(JSON.stringify(o)); };
  var zero = function (v) { return v === 0 || v === '0' || v == null ? '' : String(v); };

  /* ---------------- list ---------------- */
  /* the editor modal node is shared and wire() runs on every redraw: replace the previous handler instead of stacking another one */
  function bindOnce(node, key, fn) { if (node[key]) node.removeEventListener('click', node[key]); node[key] = fn; node.addEventListener('click', fn); }
  function chipsHtml() {
    var n = function (f) { return LIST.filter(f).length; };
    return [['all', 'All', LIST.length], ['on', 'Enabled', n(function (r) { return r.enable; })], ['off', 'Disabled', n(function (r) { return !r.enable; })], ['levels', 'Levels', n(function (r) { return r.kind === 'levels'; })],
      ['state', 'States', n(function (r) { return r.kind === 'state'; })], ['bad', 'Problems', n(function (r) { return r.lint.length || r.failing; })]]
      .map(function (c) { return '<button class="chip ' + (F === c[0] ? 'on' : '') + '" data-f="' + c[0] + '">' + esc(T(c[1])) + ' <span class="n">' + num(c[2]) + '</span></button>'; }).join('') + catChips();
  }
  /* suggested categories: the first word of the rule id (net-rx-drop -> net, ceph-osd-down -> ceph), so nothing has to be typed or remembered */
  var G = '';
  var catOf = function (r) { return String(r.id).split('-')[0]; };
  function catChips() {
    var cnt = {}; LIST.forEach(function (r) { cnt[catOf(r)] = (cnt[catOf(r)] || 0) + 1; });
    var names = Object.keys(cnt).sort(); if (names.length < 2) return '';
    return '<span class="muted" style="margin:0 4px 0 10px;align-self:center">|</span>' + names.map(function (k) { return '<button class="chip ' + (G === k ? 'on' : '') + '" data-g="' + esc(k) + '" title="' + esc(T('Rules whose id starts with {k}-', { k: k })) + '">' + esc(k) + ' <span class="n">' + num(cnt[k]) + '</span></button>'; }).join('');
  }
  function visible() {
    return LIST.filter(function (r) {
      var ok = F === 'all' || (F === 'on' && r.enable) || (F === 'off' && !r.enable) || F === r.kind || (F === 'bad' && (r.lint.length || r.failing));
      return ok && (!G || catOf(r) === G) && (!Q || (r.id + ' ' + r.title + ' ' + r.query).toLowerCase().indexOf(Q) >= 0);
    });
  }
  function listHtml() {
    var rows = visible(); document.getElementById('cnt').textContent = T('{n} rules', { n: rows.length });
    if (!rows.length) return '<div class="empty"><div class="big">🗂️</div>' + T('No rules match.') + (isAdmin() ? ' <a href="#" id="emptynew">' + T('Create one') + '</a>' : '') + '</div>';
    var admin = isAdmin();
    return table([admin ? '' : T('On'), T('Rule'), T('Type'), T('Query'), T('Groups'), T('Every / for / repeat'), T('State')].concat([[T('Actions'), 'act']]), rows.map(function (r) {
      var state = r.failing ? '<span class="badge b-warn">' + T('query failing') + '</span>' : r.firing ? '<span class="badge b-crit">' + T('{n} firing', { n: num(r.firing) }) + '</span>' : r.pending ? '<span class="badge b-info">' + T('{n} pending', { n: num(r.pending) }) + '</span>' : r.lint.length ? '<span class="badge b-warn">' + T('lint') + '</span>' : r.enable ? '<span class="badge b-ok">' + T('ok') + '</span>' : '<span class="badge b-gray">' + T('disabled') + '</span>';
      return { a: 'data-id="' + esc(r.id) + '"', s: r.enable ? '' : 'opacity:.6', c: [
        admin ? '<button class="switch ' + (r.enable ? 'on' : '') + '" data-sw="' + esc(r.id) + '" title="' + esc(T('Enable / disable')) + '" aria-label="' + esc(T('Enable / disable')) + '"></button>' : (r.enable ? '✔' : '—'),
        '<b>' + esc(r.title) + '</b><div class="muted mono" style="font-size:12px">' + esc(r.id) + (r.depends_on.length ? ' · ⛓ ' + esc(r.depends_on.join(',')) : '') + '</div>',
        '<span class="badge b-gray">' + esc(r.kind) + '</span>', '<span class="mono" style="display:block;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(r.query) + '</span>',
        '<span class="mono">' + esc(r.groups) + '</span>', '<span style="white-space:nowrap">' + esc(r.every + ' / ' + r['for'] + ' / ' + (r.repeat || T('off'))) + '</span>', state,
        rowMenu([[T('Edit'), 'edit', '', 'rule'], [T('Simulate'), 'sim', '', 'zap']].concat(admin ? [[T('Send test…'), 'stest', '', 'send'], [T('Duplicate'), 'dup', '', 'copy'], [T('Delete'), 'del', 'del', 'x']] : []))] };
    }));
  }
  function load() { return API.get('/api/rules').then(function (r) { LIST = r; document.getElementById('chips').innerHTML = chipsHtml(); return listHtml(); }); }
  var rerender = function () { return reload('#tbl', load); };

  /* ---------------- editor ---------------- */
  function blank() {
    return { id: '', title: '', enable: true, query: '', levels: { '80': 'warning' }, when: '>=', unit: '%', hysteresis: 0, 'for': '2m', repeat: 0, every: '30s', groups: '.*', on_absent: { mode: 'nodata', expire: '1d' },
      depends_on: [], match_on: [], notify: DEFMAP ? { 'default': Object.keys(NOTIFY.groups)[0] || '' } : (Object.keys(NOTIFY.groups)[0] || ''), contacts: [], runbook: '', message: '', resolved_message: '', hide_labels: [], show_labels: [] };
  }
  function lk(o, key) {                                   // case-insensitive key lookup
    var r; Object.keys(o).forEach(function (k) { if (String(k).toLowerCase() === key && r === undefined) r = o[k]; }); return r;
  }
  function toModel(d) {
    var isStates = !!d.states && !d.levels;
    var m = { id: d.id, title: d.title, enable: d.enable !== false, send_resolved: d.send_resolved !== false, type: isStates ? 'states' : 'levels', query: d.query, levels: [], states: [], unit: d.unit || '', hysteresis: d.hysteresis || 0, when: d.when || '>=',
      'for': d['for'] || '2m', repeat: zero(d.repeat), every: d.every || '30s', groups: d.groups || '.*', on_absent: (d.on_absent && d.on_absent.mode) || 'nodata', expire: (d.on_absent && d.on_absent.expire) || '1d',
      hide: (d.hide_labels || []).concat((d.drop_labels || []).filter(function (x) { return (d.hide_labels || []).indexOf(x) < 0; })).join(', '), show: (d.show_labels || []).join(', '), depends_on: (d.depends_on || []).slice(), match_on: (d.match_on || []).join(', '), notify: (d.notify && typeof d.notify === 'object' && (lk(d.notify, 'default') || lk(d.notify, 'warning'))) || '',
      notify_crit: (d.notify && typeof d.notify === 'object' && lk(d.notify, 'critical')) || '', contacts: (d.contacts || []).slice(), runbook: d.runbook || '', message: d.message || '' };
    if (typeof d.notify === 'string') m.notify = d.notify;
    if (d.levels) Object.keys(d.levels).forEach(function (t) { m.levels.push({ t: t, s: d.levels[t] }); });
    if (d.states && typeof d.states === 'object') Object.keys(d.states).forEach(function (v) { m.states.push({ v: v, name: d.states[v], bad: (d.bad && d.bad[v]) || '' }); });
    return m;
  }
  function toDict(m, base) {
    var d = Object.assign({}, base || {});
    d.id = m.id.trim(); d.title = m.title; d.enable = !!m.enable; d.query = m.query;
    if (m.send_resolved === false) d.send_resolved = false; else delete d.send_resolved;
    if (m.type === 'levels') {
      d.levels = {}; m.levels.forEach(function (l) { if (String(l.t).trim() !== '') d.levels[String(l.t).trim()] = l.s; });
      d.when = m.when || '>='; d.unit = m.unit; d.hysteresis = Number(m.hysteresis) || 0; delete d.states; delete d.bad;
    } else {
      d.states = {}; d.bad = {}; m.states.forEach(function (s) { var v = String(s.v).trim(); if (v === '') return; d.states[v] = s.name || v; if (s.bad) d.bad[v] = s.bad; });
      delete d.levels; delete d.unit; delete d.hysteresis; delete d.when;
    }
    d['for'] = m['for']; d.repeat = String(m.repeat).trim() === '' ? 0 : m.repeat; d.every = m.every; d.groups = m.groups;
    d.on_absent = { mode: m.on_absent, expire: m.expire };
    d.depends_on = m.depends_on.slice(); d.match_on = String(m.match_on).split(',').map(function (x) { return x.trim(); }).filter(Boolean);
    // notify: keep EVERY key of the original map (info/warning/error/...), apply only the default/critical fields on top.
    // A plain string = every severity to one target (never merged with rule_defaults.notify); an empty pick omits the
    // key so rule_defaults.notify is inherited (never send "").
    var on0 = base && base.notify, nm = {}, wasMap = !!on0 && typeof on0 === 'object' && !Array.isArray(on0);
    if (base && on0 !== undefined && on0 !== null) {      // nothing changed in the notify fields: send the original value untouched
      var m0 = toModel(base);
      if (String(m0.notify) === String(m.notify) && String(m0.notify_crit) === String(m.notify_crit)) { d.notify = on0; nm = null; }
    }
    if (nm === null) { /* original kept */ }
    else if (wasMap) {
      Object.keys(on0).forEach(function (k) { nm[String(k).toLowerCase()] = on0[k]; });   // normalise mixed-case keys
      var nsrc = nm['default'] ? 'default' : (nm.warning ? 'warning' : 'default');   // the key that supplied the select value (truthiness, same as toModel)
      if (m.notify) nm[nsrc] = m.notify; else delete nm[nsrc];
      if (m.notify_crit) nm.critical = m.notify_crit; else delete nm.critical;
    } else {
      if (m.notify) nm['default'] = m.notify;
      if (m.notify_crit) nm.critical = m.notify_crit;
    }
    if (nm !== null) {
      var nk = Object.keys(nm);
      // collapse {default: X} to a plain string ONLY when the original was not a map (a string never merges rule_defaults.notify)
      var keepMap = wasMap || (DEFMAP && !on0);
      if (!nk.length) delete d.notify;
      else if (nk.length === 1 && nk[0] === 'default' && !m.notify_crit && !keepMap) d.notify = nm['default'];
      else d.notify = nm;
    }
    d.contacts = m.contacts.slice(); d.runbook = m.runbook; d.message = m.message;
    delete d.drop_labels;                                   // removed key: saving converts it into hide_labels
    d.hide_labels = String(m.hide).split(',').map(function (x) { return x.trim(); }).filter(Boolean);
    d.show_labels = String(m.show).split(',').map(function (x) { return x.trim(); }).filter(Boolean);
    return d;
  }

  function openEditor(src, mode, tab0) {                  // mode: new | edit | dup
    var base = src ? clone(src) : blank(), m = toModel(base), orig = mode === 'edit' ? base.id : null, tab = tab0 || 'preview', L = { errors: [], warnings: [], yaml: '' }, simTxt = '', simHtml = '', seq = 0;
    var pasteOpen = false, pasteTxt = '', pasteMsg = '', pasteBad = false;
    /* detected labels of the query (one live query, nothing stored) and the live message preview */
    var DET = null, detBusy = false, detMsg = '', detTried = '', PV = { ok: true, text: '', errors: [], source: '' }, pvSeq = 0, pvBand = null, TQ = null;
    var detKey = function () { return m.query.trim() + '|' + m.groups; };
    var splitList = function (s) { return String(s || '').split(',').map(function (x) { return x.trim(); }).filter(Boolean); };
    var admin = isAdmin(), ro = !admin;
    if (mode === 'dup') { m.id = m.id + '-copy'; m.title = m.title + ' (copy)'; }
    var others = LIST.filter(function (x) { return x.id !== orig; }).map(function (x) { return [x.id, x.id]; });
    var routes = Object.keys(NOTIFY.groups).concat(Object.keys(NOTIFY.receivers)).map(function (n) { return [n, n]; });
    var dis = ro ? ' disabled' : '';
    var sel = function (f, opts, val, attr) { return '<select data-f="' + f + '"' + dis + (attr || '') + '>' + opts.map(function (o) { return '<option value="' + esc(o[0]) + '"' + (String(o[0]) === String(val) ? ' selected' : '') + '>' + esc(o[1]) + '</option>'; }).join('') + '</select>'; };
    var RH = {
      "id": ["id", T("Stable identifier of the rule. Alert state, silences and history follow the id, not the title, so renaming the id makes a new rule and leaves the old state orphaned.")],
      "title": ["title", T("Human name shown in messages and lists. Safe to change at any time. Placeholders such as {{ labels.cn }} or {{ labels.hostname }} are filled from the alerting series (message header and Alerts page).")],
      "type": ["levels | states", T("levels: a number compared with thresholds (CPU %, disk %). states: a code or status mapped to names (up/down, HTTP 4xx/5xx). In the YAML there is no `type` key: the rule has either `levels` or `states`.")],
      "enable": ["enable", T("Off = the rule is not evaluated and sends nothing. Use it to park a rule without deleting it.")],
      "query": ["query", T("PromQL returning one value per series. Do not filter with a comparison (> 90) in the query: when the value is fine the series would vanish and the rule could not tell \"OK\" from \"no data\". Let the levels do the comparing.")],
      "levels": ["levels", T("Thresholds mapped to a severity, for example 75 → warning, 90 → critical. The highest threshold reached is the current band. Operator is `when` (default: value above or equal).")],
      "when": ["when", T("How the value is compared with each threshold: >= (default) and > fire when the value is high, <= and < fire when it is low (days left, free space). With <= or <, give thresholds from high to low (30 warning, 7 critical).")],
      "unit": ["unit, hysteresis", T("Unit is only text printed after the value (%, ms…). Hysteresis stops flapping around a threshold on the way down: a band is left only when the value drops below (threshold − hysteresis), and Resolved follows the same rule. With 75 and hysteresis 3, it stays in band 75 until the value is under 72. It has no effect going up.")],
      "states": ["states, bad", T("Maps a value to a name, then bad maps a name to a severity (ok = not bad). Ranges such as 4xx or 5xx are allowed for HTTP-like codes.")],
      "for": ["for", T("How long a bad condition must last before the alert fires. It is counted in samples: N = for ÷ max(every, engine interval), rounded up. With for 2m and interval 30s you need 4 bad samples in a row; a good sample resets the count. Recovery uses the same N good samples before Resolved.")],
      "repeat": ["repeat", T("Reminder period while the alert stays open (for example 6h). Empty or 0 = no reminders, the alert is announced once.")],
      "every": ["every", T("Evaluation period of this rule. It cannot be faster than the engine interval (Settings → Loop interval): a smaller value is raised to it and lint warns you. A larger value makes the rule run only on the loops that fall due.")],
      "groups": ["groups", T("Regex matched against the whole datasource group (cluster) name. `.*` = every group; `CEPH-.*` = only the Ceph clusters. The rule is evaluated once per matching group.")],
      "on_absent": ["on_absent.mode", T("What to do when a series that was bad disappears (exporter down, host removed, label changed). nodata: keep the alert open and send \"No data\". resolve: treat it as recovered.")],
      "expire": ["on_absent.expire", T("A No-data entry is closed silently (no message) after this long, so removed hosts do not stay open forever. Default 24h.")],
      "show": ["show_labels", T("Labels printed as their own line of the message, in the order given, for example path gives a line Path: /etc/nginx/cert.pem. A label the series does not have is skipped. Pick them from the detected labels so the name is always right.")],
      "hide": ["hide_labels", T("Labels left out of the message, for example job or prometheus, to keep it short. Only the text changes: the alert keeps all its labels, so editing this is always safe, and {{ labels.x }} in the message still works for hidden labels. Add datasource_group to also hide the Datasource_group line for this rule (the Settings switch does it for every rule).")],
      "depends_on": ["depends_on", T("Parent rules. While a parent is pending or firing for the same target (see match_on) in the same group, this rule's messages are held, so you get one \"Node down\" instead of fifty child alerts.")],
      "match_on": ["match_on", T("Labels that must be equal on parent and child to count as the same target, for example hostname. Both rules must still carry the label.")],
      "notify": ["notify (or notify.default)", T("Receiver or group that gets the messages. If you also pick a critical target below, the YAML becomes notify: {default: …, critical: …}.")],
      "notify_crit": ["notify.critical", T("Optional separate receiver or group for critical severity (for example the on-call chat). Empty = critical goes to the same place as the rest.")],
      "contacts": ["contacts", T("People mentioned (@user) in the message so Telegram notifies them personally. Names come from the Notify page (contacts).")],
      "message": ["message", T("Custom text template for this rule. Placeholders: {{ value }}, {{ unit }}, {{ state }}, {{ labels.x }}. Empty = the default message.")],
      "runbook": ["runbook", T("Link to the procedure for this alert, added to the message so whoever is on duty knows what to do.")]
    };
    var field = function (label, html, span, hint) {
      var mk = /data-(?:f|multi|swf)="(\w+)"/.exec(html), nm = html.indexOf('data-lv=') >= 0 ? 'levels' : html.indexOf('data-st=') >= 0 ? 'states' : (mk ? mk[1] : ''), h = RH[nm];
      return '<div class="field" style="grid-column:span ' + num(span || 2) + '"><label>' + (h ? qlabel(label, h[0], h[1], true) : label) + '</label>' + html + (hint ? '<div class="hint">' + hint + '</div>' : '') + '</div>';
    };
    var inp = function (f, ph, mono) { return '<input data-f="' + f + '" type="text" value="' + esc(m[f]) + '" placeholder="' + esc(ph || '') + '" ' + (mono ? 'class="mono"' : '') + dis + ' autocomplete="off">'; };
    var chipsOf = function (k, opts) { return '<div class="chips" data-multi="' + k + '">' + (opts.map(function (p) { return '<button type="button" class="chip ' + (m[k].indexOf(p[0]) >= 0 ? 'on' : '') + '" data-v="' + esc(p[0]) + '"' + dis + '>' + esc(p[1]) + '</button>'; }).join('') || '<span class="muted">' + T('none') + '</span>') + '</div>'; };
    var sevOpts = SEVS.map(function (s) { return [s, s]; });

    function yamlTools() {
      return '<div class="row" style="margin-bottom:10px;gap:8px"><button type="button" class="btn sm" data-ycopy>' + icon('copy') + ' ' + T('Copy YAML') + '</button>' +
        (ro ? '' : '<button type="button" class="btn sm" data-ypaste>' + icon('dl') + ' ' + T('Paste YAML') + '</button>') + '</div>' +
        (pasteOpen && !ro ? '<div style="margin-bottom:12px"><textarea id="ypt" rows="9" class="mono" style="width:100%" placeholder="' + esc(T('Paste one rule here (the same text the YAML tab shows)')) + '">' + esc(pasteTxt) + '</textarea>' +
          '<div class="row" style="margin-top:8px;gap:8px"><button type="button" class="btn primary sm" data-yapply>' + T('Apply to form') + '</button><button type="button" class="btn sm" data-ycancel>' + T('Cancel') + '</button></div>' +
          '<div class="hint' + (pasteBad ? ' err' : '') + '" id="ypm" style="margin-top:6px" aria-live="polite">' + esc(pasteMsg) + '</div></div>' : '');
    }
    function right() {
      if (tab === 'preview') return previewPane();
      if (tab === 'yaml') return yamlTools() + (L.errors.length ? '<div class="banner" style="margin-bottom:10px">' + icon('alert') + '<div>' + T('The rule has {n} error(s): see the Lint tab.', { n: num(L.errors.length) }) + '</div></div>' : '') + yamlBlock(L.yaml || T('(nothing to show yet)'));
      if (tab === 'lint') {
        var h = L.errors.map(function (x) { return '<div class="it e">' + icon('alert') + '<div><b>' + T('Error') + '</b> ' + esc(x) + '</div></div>'; }).join('') + L.warnings.map(function (x) { return '<div class="it w">' + icon('alert') + '<div><b>' + T('Warning') + '</b> ' + esc(x) + '</div></div>'; }).join('');
        return '<div class="lint">' + (h || '<div class="it o">' + icon('check') + '<div>' + T('No problems found.') + '</div></div>') + '</div>';
      }
      var lv = m.levels.map(function (l) { return Number(l.t); }).filter(function (x) { return !isNaN(x); }).sort(function (a, b) { return a - b; });
      var def = m.type === 'levels' ? ((lv[0] || 70) - 10) + ', ' + ((lv[0] || 70) + 2) + 'x4, ' + ((lv[0] || 70) - 1) + ', ' + ((lv[lv.length - 1] || 90) + 1) + 'x4, -x4, ' + ((lv[0] || 70) - 10) + 'x4' : '1, 0x6, -x4, 1x4';
      return '<div class="row" style="margin-bottom:10px;flex-wrap:wrap"><input id="simv" class="mono grow" style="height:38px;border:1px solid var(--line);border-radius:10px;padding:0 10px;background:var(--card);min-width:200px" value="' + esc(simTxt || def) + '"><button class="btn primary sm" id="simgo">' + icon('zap') + ' ' + T('Run') + '</button></div>' +
        '<div class="hint muted" style="font-size:12px;margin-bottom:10px">' + T('Numbers, <span class="mono">NxK</span> = repeat K times, <span class="mono">-</span> = series missing, <span class="mono">DOWN</span> = datasource down. No Prometheus needed.') + '</div><div id="simout">' + simHtml + '</div>';
    }
    function simTable(res) {
      return '<div class="muted" style="margin-bottom:8px">' + T('{l} loops · {n} message(s)', { l: num(res.n_loops), n: num(res.n_messages) }) + '</div><div class="tablewrap scroll">' + table([T('Loop'), T('T+'), [T('Value'), 'num'], T('Band'), T('State'), T('Message')], res.rows.map(function (x) {
        return { c: [num(x.loop), '<span class="mono">' + esc(fmtDur(x.t)) + '</span>', x.value == null ? '–' : esc(fmtVal(x.value)), esc(x.band), esc(x.state), x.messages.length ? x.messages.map(function (t) { return '<b>' + esc(t) + '</b>'; }).join('<br>') : '<span class="muted">—</span>'] };
      })) + '</div>';
    }
    function lint() {
      var my = ++seq;
      return API.post('/api/rules/lint', { rule: toDict(m, base), orig_id: orig }, { quiet: true }).then(function (r) { if (my !== seq) return; L = r; upd(); }, function () { /* server down: keep old result */ });
    }
    var lintSoon = debounce(lint, 400);

    /* ---- label pickers (Hide / Extra lines): chips of the labels the metric really has, so a name is never mistyped ---- */
    function pickNames(k) {
      var all = DET ? DET.labels.map(function (x) { return x.name; }) : [];
      if (k === 'hide' && all.indexOf('datasource_group') < 0) all.push('datasource_group');      // the fixed Datasource_group line has no label
      splitList(m[k]).forEach(function (c) { if (all.indexOf(c) < 0) all.push(c); });             // names typed by hand stay visible
      return all;
    }
    function pickHtml(k) {
      var cur = splitList(m[k]), names = pickNames(k), sample = {};
      if (DET) DET.labels.forEach(function (x) { sample[x.name] = x.sample; });
      if (!DET) return '<span class="muted" style="font-size:12px">' + T('Press “Detect labels” (under the query) to pick from the labels your metric really has.') + '</span>' +
        names.map(function (n) { return '<button type="button" class="chip ' + (cur.indexOf(n) >= 0 ? 'on' : '') + '" data-pk="' + k + '" data-v="' + esc(n) + '"' + dis + '>' + esc(n) + '</button>'; }).join('');
      return names.map(function (n) { return '<button type="button" class="chip ' + (cur.indexOf(n) >= 0 ? 'on' : '') + '" data-pk="' + k + '" data-v="' + esc(n) + '" title="' + esc(sample[n] === undefined ? '' : n + ' = ' + sample[n]) + '"' + dis + '>' + esc(n) + '</button>'; }).join('');
    }
    function refreshPick(k) { var o = document.getElementById('pk_' + k); if (o) o.innerHTML = pickHtml(k); }
    /* Test query result: real series under the query, so labels and values can be matched against the rule */
    function tqHtml() {
      var r = TQ; if (!r) return '';
      var head = r.example ? T('The query returns nothing right now. One example series from the last 7 days:') :
        !r.rows.length ? T('No data: the query returns nothing, and no example was found in the last 7 days.') :
        T('Showing {n} of {t} series (alerting first)', { n: num(r.rows.length), t: num(r.series_count) });
      var cnt = Object.keys(r.counts || {}).map(function (k) { return k + ': ' + num(r.counts[k]); }).join(' · ');
      var sec = r.took_ms / 1000, lim = r.limit_s;
      var verdict = r.slow ? '<div class="banner" style="margin:8px 0 4px">' + icon('alert') + '<div>' + esc(T('Took {t} s, longer than the engine’s query timeout ({l} s): in production this query FAILS and the rule never alerts. Make it lighter (filter in the query, a recording rule in Prometheus) or raise the timeout.', { t: sec.toFixed(1), l: num(lim) })) + '</div></div>' :
        sec > lim * 0.5 ? '<div class="hint" style="margin:8px 0 4px;color:var(--warn)">' + esc(T('Took {t} s: over half of the engine’s query timeout ({l} s). It may fail when Prometheus is busy.', { t: sec.toFixed(1), l: num(lim) })) + '</div>' :
        '<div class="hint" style="margin:8px 0 4px;color:var(--ok)">' + esc(T('Took {t} s: well within the engine’s query timeout ({l} s).', { t: sec.toFixed(2), l: num(lim) })) + '</div>';
      return verdict + '<div class="hint" style="margin:8px 0 4px">' + esc(head + (cnt ? ' · ' + cnt : '')) + '</div>' +
        (r.missing_labels.length ? '<div class="banner" style="margin-bottom:8px">' + icon('alert') + '<div>' + esc(T('Used by the rule but not found in these series: {x}', { x: r.missing_labels.join(', ') })) + '</div></div>' : '') +
        (r.rows.length ? '<div class="tablewrap" style="max-height:260px;overflow:auto">' + table([[T('Value'), 'num'], T('Level'), T('Labels')], r.rows.map(function (x) {
          var cls = x.severity === 'critical' ? 'b-crit' : x.severity === 'warning' ? 'b-warn' : x.severity === 'ok' ? 'b-ok' : x.severity === 'info' ? 'b-info' : 'b-gray';
          return { c: ['<b>' + esc(x.value == null ? '–' : fmtVal(x.value)) + '</b>', x.severity ? '<span class="badge ' + cls + '">' + esc(x.severity) + '</span>' : '<span class="muted">—</span>',
            Object.keys(x.labels).map(function (k) { return '<button type="button" class="pill" data-lbl="' + esc(k) + '" data-val="' + esc(x.labels[k]) + '"' + (ro ? ' disabled' : '') + ' title="' + esc(T('Click to exclude or keep only this value in the query')) + '" style="white-space:normal;word-break:break-all;cursor:pointer">' + esc(k + '=' + x.labels[k]) + '</button>'; }).join(' ')] };
        })) + '</div>' + tqPick() : '');
    }
    /* a label clicked in the result: offer to add it to the query as a matcher (excluded, kept, or as a regex) */
    var TQSEL = null;
    function tqPick() {
      if (!TQSEL) return '';
      return '<div class="banner info" style="margin-top:8px"><div class="grow"><b class="mono">' + esc(TQSEL.k + '="' + TQSEL.v + '"') + '</b><div class="row" style="margin-top:8px;gap:8px;flex-wrap:wrap">' +
        '<button type="button" class="btn sm" data-mop="!=">' + esc(T('Exclude')) + ' <span class="mono">!=</span></button><button type="button" class="btn sm" data-mop="=">' + esc(T('Only this')) + ' <span class="mono">=</span></button>' +
        '<button type="button" class="btn sm" data-mop="!~">' + esc(T('Exclude (regex)')) + ' <span class="mono">!~</span></button><button type="button" class="btn sm ghost" data-mop="">' + esc(T('Cancel')) + '</button></div></div></div>';
    }
    function showTq() { var o = document.getElementById('tqr'); if (o) o.innerHTML = tqHtml(); }
    function setDet() {
      var o = document.getElementById('dtm'); if (o) o.textContent = detBusy ? '…' : detMsg;
      var b = document.querySelector('[data-detect]'); if (b) b.disabled = detBusy;
    }
    function detect() {
      if (!m.query.trim()) { detMsg = T('Write the query first.'); setDet(); return Promise.resolve(); }
      var key = detKey(); detTried = key; detBusy = true; setDet();
      return API.post('/api/rules/detect-labels', { query: m.query, groups: m.groups }, { quiet: true }).then(function (r) {
        r.key = key; DET = r; detBusy = false;
        detMsg = T('{n} labels · {s} series · group {g}', { n: num(r.labels.length), s: num(r.series_count), g: r.group });
        setDet(); refreshPick('hide'); refreshPick('show'); preview();
      }, function (e) { detBusy = false; detMsg = '✘ ' + ((e && e.message) || e); setDet(); preview(); });
    }
    /* ---- live preview of the Telegram message (a real series when the labels were detected, else a made-up host) ---- */
    /* a new, pasted or edited query: look for a real series by itself (once per query + groups), so the preview is not a made-up host */
    var detectSoon = debounce(function () { if (m.query.trim() && !detBusy && detTried !== detKey() && document.getElementById('rp')) detect(); }, 1500);
    function preview() {
      if (ro) return Promise.resolve();                                   // read-only viewers cannot call the preview API
      if (m.query.trim() && detTried !== detKey()) detectSoon();
      if (!m.id.trim() || !m.query.trim()) { ++pvSeq; PV = { ok: true, text: '', errors: [], source: '' }; if (tab === 'preview') upd(); return Promise.resolve(); }   // a blank new rule: nothing to render yet
      var my = ++pvSeq, body = { rule: toDict(m, base) };
      if (DET && DET.sample && DET.key === detKey()) { body.labels = DET.sample.labels; body.group = DET.group; if (DET.sample.value != null) body.value = DET.sample.value; }
      return API.post('/api/rules/preview', body, { quiet: true }).then(function (r) { if (my === pvSeq) { PV = r; if (tab === 'preview') upd(); } },
        function (e) { if (my === pvSeq) { PV = { ok: false, errors: [(e && e.message) || String(e)], text: '' }; if (tab === 'preview') upd(); } });
    }
    var previewSoon = debounce(preview, 450);
    function previewPane() {
      if (ro) return '<div class="muted">' + T('The message preview is available to administrators.') + '</div>';
      var live = DET && DET.sample && DET.key === detKey();
      var note = live && DET.example === 'history' ? T('The query returns nothing right now: the labels come from a series it returned in the last 7 days (group {g}). Values are samples.', { g: DET.group }) :
        live && DET.example === 'metric' ? T('The query returned nothing in the last 7 days: the labels come from another series of the same metric (group {g}). Values are samples.', { g: DET.group }) :
        live && PV.source === 'live-labels' ? T('Real labels from your query (group {g}). That series is healthy right now (value {v}), so the values shown are samples of each level.', { g: DET.group, v: fmtVal(DET.sample.value) }) :
        live ? T('Real series from your query: its labels and value (group {g}).', { g: DET.group }) :
        detBusy ? T('Looking for a real series…') :
        T('Made-up example: no real series was found, so values like example-cluster stand for the labels of your metric.');
      /* one level at a time (chips), as its Alert + Resolved pair */
      var all = PV.messages || [], alerts = all.filter(function (x) { return x.kind === 'alert'; });
      var cur = alerts.filter(function (x) { return x.band === pvBand; })[0] || alerts[0];
      var chips = alerts.length > 1 ? '<div class="chips" style="margin:6px 0">' + alerts.map(function (x) {
        return '<button type="button" class="chip ' + (x === cur ? 'on' : '') + '" data-pvb="' + esc(x.band) + '">' + esc((x.severity || '?') + (m.type === 'levels' ? ' ' + m.when + ' ' : ' · ') + x.band) + '</button>';
      }).join('') + '</div>' : '';
      var msgs = all.filter(function (x) { return cur && x.band === cur.band; }).map(function (x) {
        return '<div class="muted" style="font-size:12px;font-weight:600;margin:10px 0 4px">' + esc(x.kind === 'resolved' ? T('Resolved') : T('Alert') + (x.severity ? ' · ' + x.severity : '')) + '</div><pre class="code" style="white-space:pre-wrap">' + esc(x.text) + '</pre>';
      }).join('');
      if (!m.id.trim() || !m.query.trim()) return '<div class="muted" style="padding:6px 2px">' + T('Fill in the rule id and the query: the message preview appears as soon as the rule is valid.') + '</div>';
      return '<div class="muted" style="font-size:12px;margin-bottom:6px">' + T('Updates as you type. Nothing is sent.') + '</div><div class="hint" style="margin-bottom:4px">' + esc(note) + '</div>' +
        (PV.ok ? chips + '<div style="max-height:65vh;overflow:auto">' + (msgs || '<pre class="code">…</pre>') + '</div>' :
          '<div class="banner" style="margin-bottom:10px">' + icon('alert') + '<div>' + T('Fix this to see the preview:') + '<ul style="margin:6px 0 0 16px">' + (PV.errors || []).map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul></div></div>');
    }
    function upd() { var p = document.getElementById('rp'); if (!p) return; p.innerHTML = right(); hydrate(p); wireRight(); var n = L.errors.length + L.warnings.length, b = document.getElementById('lintn'); if (b) { b.textContent = n || ''; b.hidden = !n; } }

    function draw() {
      var lvRows = m.levels.map(function (l, i) {
        return '<div class="erow" style="grid-template-columns:110px 1fr 36px"><input type="text" data-lv="' + i + ':t" class="mono" value="' + esc(l.t) + '" placeholder="75"' + dis + '>' + sel('', sevOpts, l.s, ' data-lvs="' + i + '"').replace('data-f=""', '') + '<button class="iconbtn del" style="width:36px;height:36px" data-rm="lv:' + i + '"' + dis + ' aria-label="' + esc(T('Remove')) + '">' + icon('x') + '</button></div>';
      }).join('');
      var stRows = m.states.map(function (l, i) {
        return '<div class="erow" style="grid-template-columns:90px 1fr 140px 36px"><input type="text" data-st="' + i + ':v" class="mono" value="' + esc(l.v) + '" placeholder="1 or 5xx"' + dis + '><input type="text" data-st="' + i + ':name" value="' + esc(l.name) + '" placeholder="' + esc(T('name')) + '"' + dis + '>' +
          '<select data-st="' + i + ':bad"' + dis + '><option value="">' + T('ok (not bad)') + '</option>' + sevOpts.map(function (o) { return '<option' + (o[0] === l.bad ? ' selected' : '') + '>' + o[0] + '</option>'; }).join('') + '</select><button class="iconbtn del" style="width:36px;height:36px" data-rm="st:' + i + '"' + dis + ' aria-label="' + esc(T('Remove')) + '">' + icon('x') + '</button></div>';
      }).join('');
      var title = mode === 'new' ? T('New rule') : mode === 'dup' ? T('Duplicate rule') : (ro ? T('Rule') : T('Edit rule')) + ' · ' + orig;
      var mm = openModal('<div class="row" style="margin-bottom:14px"><h3 class="grow">' + esc(title) + '</h3><button class="iconbtn" style="width:34px;height:34px" data-x aria-label="' + esc(T('Close')) + '">' + icon('x') + '</button></div>' +
        '<div class="split"><div><div class="formgrid">' +
        field(T('Rule id') + ' *', inp('id', 'disk-used', true), 2, T('Stable id: state follows it, not the title')) + field(T('Title') + ' *', inp('title', 'Disk used'), 2) +
        field(T('Type'), sel('type', [['levels', T('levels — numbers vs thresholds')], ['states', T('states — codes / status values')]], m.type), 2) +
        field(T('Enabled'), '<div class="row" style="height:40px"><button type="button" class="switch ' + (m.enable ? 'on' : '') + '" data-swf="enable"' + dis + ' aria-label="' + esc(T('Enabled')) + '"></button><span class="muted">' + (m.enable ? T('evaluated every loop') : T('ignored')) + '</span></div>', 2) +
        field(T('Send Resolved message'), '<div class="row" style="height:40px"><button type="button" class="switch ' + (m.send_resolved ? 'on' : '') + '" data-swf="send_resolved"' + dis + ' aria-label="' + esc(T('Send Resolved message')) + '"></button><span class="muted">' + (m.send_resolved ? T('sent when it recovers') : T('closes silently')) + '</span></div>', 4, T('Off for one-time events (for example a failover): the alert still closes and stays in history.')) +
        field(T('PromQL query') + ' *', '<textarea data-f="query" rows="3" class="mono" placeholder="100 - node_filesystem_avail_bytes * 100 / node_filesystem_size_bytes"' + dis + '>' + esc(m.query) + '</textarea><div class="row" style="margin-top:6px"><button type="button" class="btn sm" data-testq>' + icon('zap') + ' ' + T('Test query') + '</button>' + (ro ? '' : '<button type="button" class="btn sm" data-detect>' + icon('search') + ' ' + T('Detect labels') + '</button>') + '<span class="muted" style="font-size:12px" id="tq"></span><span class="muted" style="font-size:12px" id="dtm">' + esc(detMsg) + '</span></div><div id="tqr">' + tqHtml() + '</div>', 4, T('Do not end with a filter like <span class="mono">&gt; 90</span>: the series would vanish when OK.')) +
        (m.type === 'levels' ? field(T('Levels (threshold → severity)'), lvRows + (ro ? '' : '<button type="button" class="btn sm" data-add="lv">' + icon('rule') + ' ' + T('Add level') + '</button>'), 2) +
          field(T('Compare (when)'), sel('when', [['>=', T('>= value at or above threshold')], ['>', T('> value above threshold')], ['<=', T('<= value at or below threshold')], ['<', T('< value below threshold')]], m.when), 2, T('Use <span class="mono">&lt;=</span> or <span class="mono">&lt;</span> for "low is bad" (days left, free space): list thresholds from high to low, e.g. 30 warning, 7 critical')) +
          field(T('Unit & hysteresis'), '<div class="row"><input type="text" data-f="unit" style="width:90px" value="' + esc(m.unit) + '" placeholder="%"' + dis + '><input type="text" data-f="hysteresis" style="width:110px" value="' + esc(m.hysteresis) + '" placeholder="' + esc(T('hysteresis')) + '"' + dis + '></div>', 2, T('Hysteresis: leave a band only below (threshold − h)'))
          : field(T('States (value → name → severity)'), stRows + (ro ? '' : '<button type="button" class="btn sm" data-add="st">' + icon('rule') + ' ' + T('Add state') + '</button>'), 4, T('Values may be ranges like <span class="mono">4xx</span>, <span class="mono">5xx</span>.'))) +
        field('for', inp('for', '2m', true), 1, T('= N loops')) + field('repeat', inp('repeat', T('6h (empty = off)'), true), 1) + field('every', inp('every', '30s', true), 1) + field('groups', inp('groups', '.*', true), 1, T('Datasource group regex')) +
        field(T('When series disappear (on_absent)'), sel('on_absent', [['nodata', T('nodata — keep alert open, send "No data"')], ['resolve', T('resolve — treat as recovered')]], m.on_absent), 2) + field(T('Close No data after'), inp('expire', '1d', true), 2, T('Silent close')) +
        field(T('Extra lines (show labels)'), inp('show', 'path, cn', true) + '<div class="chips" id="pk_show" style="margin-top:8px">' + pickHtml('show') + '</div>', 4, T('Each label picked here becomes its own line in the message, for example <span class="mono">Path: /etc/nginx/...</span>.')) +
        field(T('Hide labels (message only)'), inp('hide', 'job, prometheus', true) + '<div class="chips" id="pk_hide" style="margin-top:8px">' + pickHtml('hide') + '</div>', 4, T('Safe: only shortens the message. To merge several series into one alert, use <span class="mono">max by (...)</span> in the query.')) +
        field(T('Depends on (parent rules)'), chipsOf('depends_on', others), 3, T('While a parent is firing for the same target, this rule stays quiet.')) + field(T('match_on labels'), inp('match_on', 'hostname', true), 1) +
        field(T('Notify (warning / default)'), sel('notify', routes.length ? routes : [['', '—']], m.notify), 2) + field(T('Notify critical (optional)'), sel('notify_crit', [['', T('— same as above —')]].concat(routes), m.notify_crit), 2) +
        field(T('Contacts (shown in message)'), chipsOf('contacts', Object.keys(NOTIFY.contacts).map(function (c) { return [c, c]; })), 4) +
        field(T('Message'), '<textarea data-f="message" rows="2" class="mono"' + dis + '>' + esc(m.message) + '</textarea>', 3, T('Placeholders: <span class="mono">{{ value }} {{ unit }} {{ state }} {{ labels.x }}</span>')) + field(T('Runbook URL'), inp('runbook', 'URL'), 1) +
        '</div></div><div style="position:sticky;top:0"><div class="tabs" id="rt" style="margin-bottom:12px"><button data-t="preview" class="' + (tab === 'preview' ? 'on' : '') + '">' + T('Preview') + '</button><button data-t="yaml" class="' + (tab === 'yaml' ? 'on' : '') + '">YAML</button><button data-t="lint" class="' + (tab === 'lint' ? 'on' : '') + '">' + T('Lint') + ' <span class="badge b-warn" id="lintn" hidden></span></button><button data-t="sim" class="' + (tab === 'sim' ? 'on' : '') + '">' + T('Simulate') + '</button></div><div id="rp"></div></div></div>' +
        '<div class="row" style="margin-top:18px;justify-content:flex-end;flex-wrap:wrap"><span class="muted grow" style="font-size:12.5px">' + T('Saved to the rules file with an automatic backup, then hot reloaded.') + '</span><button class="btn" data-x>' + T('Close') + '</button>' + (ro ? '' : '<button class="btn primary" data-save>' + (mode === 'edit' ? T('Save changes') : T('Create rule')) + '</button>') + '</div>', true);
      wire(mm); upd();
    }
    function wire(mm) {
      mm.querySelectorAll('[data-x]').forEach(function (b) { b.onclick = closeAll; });
      var changed = function () { lintSoon(); previewSoon(); };
      mm.querySelectorAll('[data-f]').forEach(function (i) {
        i.oninput = function () { m[i.dataset.f] = i.value; if (i.dataset.f === 'hide' || i.dataset.f === 'show') refreshPick(i.dataset.f); changed(); };
        if (i.tagName === 'SELECT') i.onchange = function () {
          m[i.dataset.f] = i.value;
          if (i.dataset.f === 'type') { if (m.type === 'states' && !m.states.length) m.states = [{ v: '1', name: 'ok', bad: '' }, { v: '0', name: 'down', bad: 'warning' }]; if (m.type === 'levels' && !m.levels.length) m.levels = [{ t: '80', s: 'warning' }]; draw(); }
          changed();
        };
      });
      mm.querySelectorAll('[data-lv]').forEach(function (i) { i.oninput = function () { var p = i.dataset.lv.split(':'); m.levels[+p[0]][p[1]] = i.value; changed(); }; });
      mm.querySelectorAll('[data-lvs]').forEach(function (i) { i.onchange = function () { m.levels[+i.dataset.lvs].s = i.value; changed(); }; });
      mm.querySelectorAll('[data-st]').forEach(function (i) { i.oninput = i.onchange = function () { var p = i.dataset.st.split(':'); m.states[+p[0]][p[1]] = i.value; changed(); }; });
      mm.querySelectorAll('[data-rm]').forEach(function (b) { b.onclick = function () { var p = b.dataset.rm.split(':'); (p[0] === 'lv' ? m.levels : m.states).splice(+p[1], 1); draw(); lint(); preview(); }; });
      mm.querySelectorAll('[data-add]').forEach(function (b) { b.onclick = function () { if (b.dataset.add === 'lv') m.levels.push({ t: '', s: 'warning' }); else m.states.push({ v: '', name: '', bad: 'warning' }); draw(); }; });
      mm.querySelectorAll('[data-swf]').forEach(function (b) { b.onclick = function () { var k = b.dataset.swf; m[k] = !m[k]; draw(); lint(); preview(); }; });
      mm.querySelectorAll('[data-multi]').forEach(function (w) { w.onclick = function (e) { var c = e.target.closest('[data-v]'); if (!c || ro) return; var a = m[w.dataset.multi], i = a.indexOf(c.dataset.v); if (i < 0) a.push(c.dataset.v); else a.splice(i, 1); c.classList.toggle('on'); changed(); }; });
      mm.querySelector('[data-testq]').onclick = function () {
        var out = document.getElementById('tq');
        if (!ro) {                                                        // the query as typed (saved or not), with real series below
          if (!m.query.trim()) { out.textContent = T('Write the query first.'); return; }
          out.textContent = '…'; TQ = null; showTq();
          API.post('/api/rules/test-query', { rule: toDict(m, base) }, { quiet: true }).then(function (r) {
            out.textContent = '✔ ' + T('{n} series · {ms} ms via {g}', { n: num(r.series_count), ms: num(r.took_ms), g: r.group }); TQ = r; showTq();
          }, function (e) { out.textContent = '✘ ' + e.message; });
          return;
        }
        if (!orig) { out.textContent = T('Save the rule first: the test runs the saved query.'); return; }
        out.textContent = '…';
        API.post('/api/rules/' + API.enc(orig) + '/test', {}, { quiet: true }).then(function (r) { out.textContent = '✔ ' + T('{n} series · {ms} ms via {g} ({e})', { n: num(r.series_count), ms: num(Math.round(r.took_ms || 0)), g: r.group, e: r.endpoint }) + (m.query !== base.query ? ' · ' + T('saved version tested') : ''); },
          function (e) { out.textContent = '✘ ' + e.message; });
      };
      var dbtn = mm.querySelector('[data-detect]'); if (dbtn) dbtn.onclick = function () { detect(); };
      bindOnce(mm, '_h1', function (e) {                                // labels in the Test query result: exclude / keep a value in the query text
        if (ro) return;
        var p = e.target.closest('[data-lbl]'), o = e.target.closest('[data-mop]');
        if (p) { TQSEL = { k: p.dataset.lbl, v: p.dataset.val }; showTq(); return; }
        if (!o || !TQSEL) return;
        var op = o.dataset.mop, sel = TQSEL; TQSEL = null;
        if (!op) { showTq(); return; }
        API.post('/api/rules/add-matcher', { query: m.query, label: sel.k, op: op, value: op === '!~' || op === '=~' ? reEsc(sel.v) : sel.v }, { quiet: true }).then(function (r) {
          if (!r.selectors) { toast(T('No metric selector found in the query to add it to.'), 'err'); showTq(); return; }
          m.query = r.query; var q = mm.querySelector('textarea[data-f="query"]'); if (q) q.value = r.query;
          lintSoon(); previewSoon(); mm.querySelector('[data-testq]').click();        // run the new query right away
        }, function (er) { toast((er && er.message) || String(er), 'err'); showTq(); });
      });
      bindOnce(mm, '_h2', function (e) {                                // chips of detected labels: toggle the name in the comma list
        var c = e.target.closest('[data-pk]'); if (!c || ro) return;
        var k = c.dataset.pk, cur = splitList(m[k]), n = c.dataset.v, i = cur.indexOf(n);
        if (i < 0) cur.push(n); else cur.splice(i, 1);
        m[k] = cur.join(', ');
        var el = mm.querySelector('[data-f="' + k + '"]'); if (el) el.value = m[k];
        c.classList.toggle('on'); changed();
      });
      mm.querySelectorAll('#rt button').forEach(function (b) { b.onclick = function () { tab = b.dataset.t; mm.querySelectorAll('#rt button').forEach(function (x) { x.classList.toggle('on', x === b); }); upd(); }; });
      var sv = mm.querySelector('[data-save]');
      if (sv) sv.onclick = function () {
        sv.disabled = true;
        API.post('/api/rules/lint', { rule: toDict(m, base), orig_id: orig }, { quiet: true }).then(function (r) {
          L = r; if (r.errors.length) { tab = 'lint'; draw(); toast(T('{n} error(s): fix them before saving', { n: num(r.errors.length) }), 'err'); sv.disabled = false; return; }
          var body = { rule: toDict(m, base), orig_id: orig };
          return (mode === 'edit' ? API.put('/api/rules/' + API.enc(orig), body) : API.post('/api/rules', body)).then(function (res) {
            closeAll(); rerender(); toast(T('Rule “{id}” saved · {n} warning(s) · hot reloaded', { id: res.id, n: num((res.warnings || []).length) }));
          });
        }).then(null, function () { sv.disabled = false; });
      };
    }
    function copyYaml(t) { copyText(t); }
    /* a copy from the page often loses the indent of the first line ("- id:" at column 0, the rest at 4): re-indent it */
    function fixIndent(t) {
      var ls = t.replace(/\r/g, '').split('\n'), i = 0, r = 1e9, j;
      while (i < ls.length && !ls[i].trim()) i++;
      if (i >= ls.length || !/^- /.test(ls[i])) return t;
      for (j = i + 1; j < ls.length; j++) if (ls[j].trim()) r = Math.min(r, ls[j].match(/^ */)[0].length);
      if (r >= 2 && r < 1e9) ls[i] = new Array(r - 1).join(' ') + ls[i];
      return ls.join('\n');
    }
    function pasteCheck(txt) {
      return API.post('/api/rules/check-yaml', { text: txt, with_rules: true }, { quiet: true }).then(function (r) {
        var fx = fixIndent(txt);
        return (r.yaml_error && fx !== txt) ? API.post('/api/rules/check-yaml', { text: fx, with_rules: true }, { quiet: true }) : r;
      });
    }
    function applyPaste() {
      var say = function (t, bad) { pasteMsg = t; pasteBad = !!bad; var e = document.getElementById('ypm'); if (e) { e.textContent = t; e.className = 'hint' + (bad ? ' err' : ''); } };
      if (!pasteTxt.trim()) { say(T('Paste a rule first'), true); return; }
      say('…', false);
      pasteCheck(pasteTxt).then(function (r) {
        if (r.yaml_error) { var ye = r.yaml_error; say(T('YAML error') + ' · ' + (ye.line ? T('line {l}, col {c}', { l: num(ye.line), c: num(ye.column || 1) }) + ': ' : '') + String(ye.message || ''), true); return; }
        if (r.count !== 1) { say(T('Paste exactly one rule (found {n}); use Import YAML for several', { n: num(r.count || 0) }), true); return; }
        var it = r.rules[0];
        if (it.errors.length) { say(T('The rule has {n} error(s)', { n: num(it.errors.length) }) + ': ' + it.errors.slice(0, 3).join(' · '), true); return; }
        base = clone(it.rule); m = toModel(base);
        pasteOpen = false; pasteTxt = ''; pasteMsg = ''; pasteBad = false;
        draw(); lint(); preview();
        toast(T('Form filled from the YAML: review it and press Save'));
      }, function () { say(T('Could not check the YAML (server error)'), true); });
    }
    function wireRight() {
      document.querySelectorAll('[data-pvb]').forEach(function (b) { b.onclick = function () { pvBand = b.dataset.pvb; upd(); }; });
      var yc = document.querySelector('[data-ycopy]');
      if (yc) yc.onclick = function () { copyYaml(L.yaml || ''); };
      var yp = document.querySelector('[data-ypaste]');
      if (yp) yp.onclick = function () { pasteOpen = !pasteOpen; upd(); var t = document.getElementById('ypt'); if (t) t.focus(); };
      var yt = document.getElementById('ypt');
      if (yt) yt.oninput = function () { pasteTxt = yt.value; };
      var ya = document.querySelector('[data-yapply]'); if (ya) ya.onclick = applyPaste;
      var yx = document.querySelector('[data-ycancel]'); if (yx) yx.onclick = function () { pasteOpen = false; upd(); };
      var g = document.getElementById('simgo'); if (!g) return;
      g.onclick = function () {
        simTxt = document.getElementById('simv').value; g.disabled = true;
        API.post('/api/rules/simulate', { rule: toDict(m, base), values: simTxt, interval: 30 }).then(function (res) { simHtml = simTable(res); document.getElementById('simout').innerHTML = simHtml; hydrate(document.getElementById('simout')); g.disabled = false; })
          .catch(function () { g.disabled = false; simHtml = ''; var so = document.getElementById('simout'); if (so) so.innerHTML = ''; });      /* a failed run must not leave the previous table looking current */
      };
    }
    draw(); lint();
    if (!ro && m.query.trim() && mode !== 'new') detect(); else preview();     // an existing rule: detect its labels once, so the preview is a real series
  }

  function openByIdThen(id, mode, tab) {
    return API.get('/api/rules/' + API.enc(id)).then(function (r) { openEditor(r.rule, mode, tab); });
  }

  /* per-rule import failures: id + the reason, not only a count */
  function importErrors(errs) {
    var rows = errs.map(function (e) { return '<div class="it e">' + icon('alert') + '<div><b>' + esc(e && e.id ? e.id : '?') + '</b> ' + esc(e && e.error ? e.error : '') + '</div></div>'; }).join('');
    var m = openModal('<h3 style="margin-bottom:8px">' + T('Import finished with errors') + '</h3><div style="max-height:50vh;overflow:auto;margin-bottom:14px">' + rows + '</div><div class="row" style="justify-content:flex-end"><button class="btn" data-x>' + T('Close') + '</button></div>');
    m.querySelector('[data-x]').onclick = closeAll;
  }

  /* live check of the Import YAML textarea: debounced, stale responses ignored, server text only via textContent */
  var ckSeq = 0, ckTimers = {};
  function ckLine(cls, text) {
    var d = document.createElement('div'); d.className = 'it ' + cls;
    var b = document.createElement('div'); b.textContent = text; d.appendChild(b); return d;
  }
  function renderCheck(m, r) {
    var box = m.querySelector('#ckst'), ok = m.querySelector('[data-ok]'); if (!box) return;
    box.textContent = '';
    var lines = [], bad = false;
    if (r.yaml_error) {
      bad = true;
      var ye = r.yaml_error, pos = ye.line ? T('line {l}, col {c}', { l: num(ye.line), c: num(ye.column || 1) }) + ': ' : '';
      lines.push(['e', pos + String(ye.message || '')]);
    } else {
      (r.rules || []).forEach(function (x) {
        (x.errors || []).forEach(function (e) { bad = true; lines.push(['e', String(x.id) + ': ' + String(e)]); });
        (x.warnings || []).forEach(function (w) { lines.push(['w', String(x.id) + ': ' + String(w)]); });
      });
      if (!lines.length || !bad) lines.unshift(['o', T('YAML OK · {n} rule(s)', { n: num(r.count || 0) })]);
    }
    var MAXL = 8;
    lines.slice(0, MAXL).forEach(function (l) { box.appendChild(ckLine(l[0], l[1])); });
    if (lines.length > MAXL) box.appendChild(ckLine('w', T('+{n} more', { n: num(lines.length - MAXL) })));
    if (ok) ok.disabled = bad;
  }
  function checkNow(m, v) {
    var text = String(v.text || ''), box = m.querySelector('#ckst'), ok = m.querySelector('[data-ok]'), my = ++ckSeq;
    if (!text.trim()) { if (box) box.textContent = ''; if (ok) ok.disabled = false; return; }
    API.post('/api/rules/check-yaml', { text: text }, { quiet: true }).then(function (r) { if (my === ckSeq) renderCheck(m, r); },
      function (e) { if (my === ckSeq && box) { box.textContent = ''; box.appendChild(ckLine('w', String((e && e.message) || e))); if (ok) ok.disabled = false; } });
  }
  function checkSoon(m, v) {
    clearTimeout(ckTimers.t);
    ckTimers.t = setTimeout(function () { checkNow(m, v); }, 400);
  }

  function copyText(t) {
    var ok = function () { toast(T('YAML copied')); }, fb = function () {
      var a = document.createElement('textarea'); a.value = t; a.style.position = 'fixed'; a.style.opacity = '0'; document.body.appendChild(a); a.select();
      var good = false; try { good = document.execCommand('copy'); } catch (e) { good = false; } a.remove();
      if (good) ok(); else toast(T('Copy failed: select the YAML and copy it by hand'), 'err');
    };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(t).then(ok, fb); else fb();
  }
  /* ready-to-edit manifests of both rule types, from the server so they always lint clean for this project */
  function showSamples() {
    API.get('/api/rules/samples').then(function (smp) {
      var part = function (k, label) {
        return '<div class="row" style="margin:14px 0 6px"><div class="sec-title grow" style="margin:0">' + esc(label) + '</div><button type="button" class="btn sm" data-cp="' + k + '">' + icon('copy') + ' ' + T('Copy YAML') + '</button></div>' + yamlBlock(smp[k]);
      };
      var mm = openModal('<div class="row" style="margin-bottom:6px"><h3 class="grow">' + esc(T('Sample rules (both types)')) + '</h3><button class="iconbtn" style="width:34px;height:34px" data-x aria-label="' + esc(T('Close')) + '">' + icon('x') + '</button></div>' +
        '<div class="muted" style="font-size:13px">' + T('Copy a sample, then in New rule open the YAML tab and press Paste YAML (or use Import YAML). Edit id, query and levels/states to fit your metric.') + '</div>' +
        part('levels', T('levels — numbers vs thresholds')) + part('states', T('states — codes / status values')) +
        '<div class="row" style="margin-top:16px;justify-content:flex-end"><button class="btn" data-x>' + T('Close') + '</button></div>', true);
      mm.querySelectorAll('[data-x]').forEach(function (b) { b.onclick = closeAll; });
      mm.querySelectorAll('[data-cp]').forEach(function (b) { b.onclick = function () { copyText(smp[b.dataset.cp]); }; });
    }, function () { /* toasted */ });
  }
  function srcNote(m, src) {
    var o = m.querySelector('#stsrc'); if (!o) return;
    o.textContent = src === 'live' ? T('Real data: labels and value come from a series of the live query that is alerting now.') :
      src === 'live-labels' ? T('Real labels from a live series, but no series is alerting now, so the value is a sample of the chosen level.') : '';
  }
  function sendTest(id) {
    var tgt = Object.keys(NOTIFY.groups).concat(Object.keys(NOTIFY.receivers)).map(function (n) { return [n, n]; });
    var pseq = 0;                                              // a late preview response must never overwrite a newer one
    API.post('/api/rules/' + API.enc(id) + '/send-test', { preview: true }, { quiet: true }).then(function (pv) {
      var dflt = tgt.some(function (o) { return o[0] === pv.default_target; }) ? pv.default_target : (tgt[0] || [''])[0];
      var body = function (v, pvw) { var b = { band: v.band, kind: v.kind || 'alert' }; if (pvw) b.preview = true; else b.target = v.target; return b; };
      var show = function (m, v) {
        var o = m.querySelector('#stp'); if (!o) return;
        var my = ++pseq;
        API.post('/api/rules/' + API.enc(id) + '/send-test', body(v, true), { quiet: true }).then(function (r) { if (my === pseq) { o.textContent = r.text; srcNote(m, r.source); } }, function (e) { if (my === pseq) { o.textContent = e.message || String(e); srcNote(m, ''); } });
      };
      formModal({ title: T('Send a test alert') + ' · ' + id, okLabel: T('Send now'),
        banner: T('Sends the real message of this rule (labels and value of a live series) to the chosen Telegram target right now. It is delivered even if “Send messages” is off, because an administrator asked for it. The text starts with [TEST]. Nothing is stored.'),
        values: { target: dflt, band: pv.band, kind: 'alert' },
        fields: [{ k: 'target', label: T('Send to'), type: 'select', options: tgt.length ? tgt : [['', '—']], span: 2 }, { k: 'kind', label: T('Message type'), type: 'select', options: [['alert', T('Alert')], ['resolved', T('Resolved (shows Duration)')]], span: 2 }, { k: 'band', label: T('Level / state'), type: 'select', options: pv.bands.map(function (b) { return [b, b]; }), span: 2 }],
        extra: function () { return '<div class="sec-title" style="margin-top:14px">' + T('Message preview') + '</div><pre class="code" id="stp" style="white-space:pre-wrap">' + esc(pv.text) + '</pre><div class="hint" id="stsrc"></div>'; },
        bind: function (m) { srcNote(m, pv.source); },
        live: function (m, v) { var sig = v.band + '|' + v.kind; if (sig !== show.last) { show.last = sig; if (show.last !== undefined && (show.n = (show.n || 0) + 1) > 1) show(m, v); } },
        onSave: function (v) {
          return API.post('/api/rules/' + API.enc(id) + '/send-test', body(v, false), { quiet: true }).then(function (r) {
            var bad = r.results.filter(function (x) { return !x.ok; });
            closeAll();
            if (bad.length) toast(T('Not sent: {d}', { d: bad.map(function (x) { return x.receiver + ' — ' + x.detail; }).join('; ') }), 'err');
            else toast(T('Test alert sent to {n}', { n: r.results.map(function (x) { return x.receiver; }).join(', ') }));
          }, function (e) { toast(e.message || String(e), 'err'); });
        } });
    }, function (e) { toast(e.message || String(e), 'err'); });
  }

  ALM.start({ page: 'rules', title: T('Rules'), sub: T('Create, edit, test and delete alert rules · hot reloaded, nothing to restart'), doc: T('doc.rules'), init: function () {
    var admin = isAdmin(), c = document.getElementById('content');
    c.innerHTML = '<div class="page-actions"><div class="chips" id="chips"></div><span class="grow"></span>' +
      '<label class="search" style="width:240px;height:40px">' + icon('search') + '<input id="q" placeholder="' + esc(T('Search id, title, query')) + '"></label>' +
      '<button class="btn" id="exp">' + icon('copy') + ' ' + T('Export') + '</button>' + '<button class="btn" id="smp">' + icon('book') + ' ' + T('Sample YAML') + '</button>' + (admin ? '<button class="btn" id="imp">' + icon('dl') + ' ' + T('Import YAML') + '</button><button class="btn primary" id="new">' + icon('rule') + ' ' + T('New rule') + '</button>' : '') + '</div>' +
      '<div class="card"><div class="card-head"><h3>' + T('Rules') + '</h3><span class="badge b-gray" id="cnt"></span><span class="sp"></span><span class="muted" style="font-size:12.5px">' + T('Click a row to edit') + '</span></div><div class="tablewrap" id="tbl">' + skeleton(6, 7) + '</div></div>';
    hydrate(c);
    API.get('/api/notify', null, { quiet: true }).then(function (n) { NOTIFY = n; }, function () { /* editor still works without the lists */ }).then(function () {
      return API.get('/api/settings', null, { quiet: true }).then(function (s) { var dn = s && s['default'] && s['default'].rule_defaults && s['default'].rule_defaults.notify; DEFMAP = !!dn && typeof dn === 'object' && !Array.isArray(dn); }, function () { /* keep false */ });
    }).then(function () {
      return load().then(function (html) { document.getElementById('tbl').innerHTML = html; hydrate(document.getElementById('tbl')); });
    }).then(function () { var e = new URLSearchParams(location.search).get('edit'); if (e) openByIdThen(e, 'edit'); });
    document.getElementById('chips').onclick = function (e) { var g = e.target.closest('[data-g]'); var b = g ? g : e.target.closest('[data-f]'); if (g) G = G === g.dataset.g ? '' : g.dataset.g; if (b) { if (!g) F = b.dataset.f; reload('#tbl', function () { document.getElementById('chips').innerHTML = chipsHtml(); return listHtml(); }); } };
    document.getElementById('q').oninput = debounce(function (e) { Q = e.target.value.toLowerCase(); reload('#tbl', listHtml); }, 250);
    document.getElementById('exp').onclick = function () {
      Promise.all(LIST.map(function (r) { return API.get('/api/rules/' + API.enc(r.id)).then(function (x) { return x.yaml; }); })).then(function (ys) {
        var blob = new Blob(['rules:\n' + ys.join('')], { type: 'text/yaml' }), a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'rules-' + (ME().default_project || 'export') + '.yml'; document.body.appendChild(a); a.click(); a.remove(); toast(T('Exported {n} rules', { n: ys.length }));
      }, function () { /* toasted */ });
    };
    document.getElementById('smp').onclick = showSamples;
    if (admin) {
      document.getElementById('new').onclick = function () { openEditor(null, 'new'); };
      document.getElementById('imp').onclick = function () {
        formModal({ title: T('Import rules from YAML'), banner: T('Rules are linted first. Existing ids are skipped unless you tick overwrite.'), okLabel: T('Validate & import'),
          fields: [{ k: 'text', label: 'YAML', type: 'textarea', rows: 9, span: 4, ph: 'rules:\n  - id: my-rule\n    title: My rule\n    query: up\n    states: {0: down, 1: up}\n    bad: {0: critical}', req: true }, { k: 'ow', label: T('Overwrite'), type: 'switch', swLabel: T('replace rules with the same id'), span: 4 }],
          extra: function () { return '<div id="ckst" class="lint" style="margin-top:10px" aria-live="polite"></div>'; },
          live: function (m, v) { checkSoon(m, v); },
          onSave: function (v) { return act(API.post('/api/rules/import', { text: v.text, overwrite: !!v.ow }), null, function (r) { closeAll(); toast(T('{a} imported, {b} skipped, {c} failed', { a: num(r.imported.length), b: num(r.skipped.length), c: num(r.errors.length) }), r.errors.length ? 'err' : ''); rerender(); if (r.errors.length) importErrors(r.errors); }); } });
      };
    }
    document.getElementById('tbl').onclick = function (e) {
      var t = e.target.closest('tr[data-id]');
      if (!t) { if (e.target.id === 'emptynew') { e.preventDefault(); openEditor(null, 'new'); } return; }
      var id = t.dataset.id, r = LIST.filter(function (x) { return x.id === id; })[0], sw = e.target.closest('[data-sw]'), a = e.target.closest('[data-act]');
      if (sw) { act(API.post('/api/rules/' + API.enc(id) + '/enable', { enabled: !r.enable }), T('Rule “{id}” {s} · hot reloaded', { id: id, s: r.enable ? T('disabled') : T('enabled') }), rerender); return; }
      if (a && a.dataset.act === 'del') {
        var kids = LIST.filter(function (x) { return x.depends_on.indexOf(id) >= 0; }).map(function (x) { return x.id; });
        confirmBox(T('Delete rule “{id}”?', { id: id }), T('{n} open alert(s) of this rule will be closed <b>silently</b>. The rules file is backed up first.', { n: num(r.firing + r.pending + r.nodata) }) +
          (kids.length ? '<div class="banner crit" style="margin-top:12px">' + icon('alert') + '<div>' + T('Used by <b>{k}</b> via depends_on — they will lose their parent.', { k: esc(kids.join(', ')) }) + '</div></div>' : '') +
          '<label class="row" style="margin-top:14px;gap:8px;cursor:pointer"><input type="checkbox" id="purgeh"><span>' + T('Also delete its history (events, baselines, silences aimed exactly at this rule). <b>This cannot be undone.</b>') + '</span></label>',
          function () {
            // the query string goes through opts.params (the client appends ?project=... itself); the row disappears at once, then the list is re-read
            act(API.del('/api/rules/' + API.enc(id), {}, purge ? { params: { purge_history: true } } : undefined), T('Rule deleted · backup saved'), function () {
              LIST = LIST.filter(function (x) { return x.id !== id; });
              var tb = document.getElementById('tbl'), ch = document.getElementById('chips');
              if (tb) { tb.innerHTML = listHtml(); hydrate(tb); }
              if (ch) ch.innerHTML = chipsHtml();
              return rerender();
            });
          });
        var purge = false, ph = document.getElementById('purgeh');
        if (ph) ph.onchange = function () { purge = ph.checked; };
        return;
      }
      if (a && a.dataset.act === 'dup') { openByIdThen(id, 'dup'); return; }
      if (a && a.dataset.act === 'sim') { openByIdThen(id, 'edit', 'sim'); return; }
      if (a && a.dataset.act === 'stest') { sendTest(id); return; }
      openByIdThen(id, 'edit');
    };
  } });
})();
