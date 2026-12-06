(function () {
  'use strict';
  var S = {}, DIRTY = {}, CONSOLE = {};
  var $ = function (id) { return document.getElementById(id); };
  var get = function (p) { return p.split('.').reduce(function (o, k) { return o == null ? undefined : o[k]; }, S); };
  /* [path, label, description, type] ; type: num | sw | text | list | [options] */
  var SECS = [
    ['engine', T('Engine'), [['interval', T('Loop interval (s)'), T('How often rules are evaluated. Use your scrape interval or more.'), 'num'], ['startup.silence_existing', T('Silence existing on first run'), T('Conditions already bad when the state is empty are recorded, not announced.'), 'sw'],
      ['notify_band_change', T('Band step-down notices'), T('up_only = silent when a band improves; improving = send "Improving"; both = send again.'), ['up_only', 'improving', 'both']]]],
    ['spam', T('Anti-spam'), [['digest.threshold', T('Digest threshold'), T('More than N messages of one kind in a loop become one digest. 0 = off.'), 'num'], ['digest.max_items', T('Digest lines'), T('Lines listed in a digest.'), 'num'],
      ['flapping.window_seconds', T('Flapping window (s)'), T('Failing again within this time after Resolved counts as a reopen.'), 'num'], ['flapping.max_reopens', T('Max reopens'), T('Reopens before the series is muted.'), 'num'], ['flapping.mute_seconds', T('Mute time (s)'), T('How long a flapping series stays muted.'), 'num']]],
    ['sender', T('Sender (Telegram)'), [['msg.send_msg', T('Send messages'), T('Master switch. Off = decide and log, never send.'), 'sw'], ['msg.form_msg', T('Message format'), T('markdown = code block, html = table, text = plain.'), ['markdown', 'html', 'text']],
      ['msg.telegram_workers', T('Sender threads'), T('Parallel Telegram senders.'), 'num'], ['msg.queue_max_size', T('Queue size'), T('Messages kept while sending.'), 'num'], ['msg.queue_max_age_seconds', T('Drop after (s)'), T('A queued message older than this is dropped (Telegram outage).'), 'num'],
      ['msg.per_chat_rate', T('Per-chat rate (msg/min)'), T('Pacing per chat to stay under Telegram limits.'), 'num'], ['telegram_proxies.enable', T('Use proxy'), T('HTTP proxy towards api.telegram.org.'), 'sw'], ['telegram_proxies.ipaddr', T('Proxy address'), T('host or IP'), 'text'],
      ['telegram_proxies.port', T('Proxy port'), '', 'num'], ['datasource_notify', T('Datasource notices go to'), T('Receiver or group that hears about leader switches.'), 'text']]],
    ['policy', T('Datasource policy (leader election)'), [['datasource_policy.probe_interval', T('Probe interval'), T('Light probe of every endpoint (ready + latency + canary).'), 'text'], ['datasource_policy.promote_after', T('Promote after (probes)'), T('A candidate must pass this many probes in a row.'), 'num'],
      ['datasource_policy.promote_min_seconds', T('Promote minimum time (s)'), T('and stay good at least this long.'), 'num'], ['datasource_policy.unhealthy_after', T('Unhealthy after (probes)'), T('Leader failing this many probes → switch.'), 'num'],
      ['datasource_policy.nodata_after', T('No-data after (probes)'), T('Canary empty this many probes → switch.'), 'num'], ['datasource_policy.latency_ratio', T('Latency ratio'), T('Switch only if the leader is this many times slower…'), 'num'],
      ['datasource_policy.latency_min_diff_ms', T('Latency min. difference (ms)'), T('…and at least this much slower…'), 'num'], ['datasource_policy.latency_for', T('Latency for'), T('…continuously for this long.'), 'text'],
      ['datasource_policy.min_active_seconds', T('Keep leader at least (s)'), T('No switch back and forth faster than this.'), 'num'], ['datasource_policy.failover_grace_loops', T('Grace loops after a switch'), T('No "No data" counting right after a switch.'), 'num'],
      ['datasource_policy.timeout_seconds', T('Query timeout (s)'), T('Per HTTP query.'), 'num'], ['datasource_policy.max_workers', T('Fetch threads'), T('Parallel Prometheus queries.'), 'num'], ['datasource_policy.max_series', T('Max series per query'), T('Larger answers are truncated.'), 'num']]],
    ['logging', T('Logging'), [['logging.level', T('Level'), '', ['debug', 'info', 'warning', 'error']], ['logging.rotate', T('Rotation'), '', ['size', 'daily', 'none']], ['logging.max_mb', T('Max size (MB)'), '', 'num'], ['logging.backups', T('Files kept'), '', 'num']]],
    ['health', T('Health check message'), [['healthcheck.enable', T('Send heartbeat'), T('A "still running" message with counts.'), 'sw'], ['healthcheck.schedules', T('Times'), T('Daily times, comma separated.'), 'list'], ['healthcheck.notify', T('Send to'), T('Receiver or group.'), 'text']]]
  ];
  var CONSOLE_ROWS = [['title', T('Title'), '', 'text'], ['language', T('Default language'), '', ['en', 'vi']], ['theme', T('Default theme'), '', ['auto', 'light', 'dark']]];

  function valOf(p, t) { var v = p.charAt(0) === '#' ? CONSOLE[p.slice(1)] : get(p); if (p in DIRTY) v = DIRTY[p]; return t === 'list' && Array.isArray(v) ? v.join(', ') : v; }
  function ctl(p, t) {
    var v = valOf(p, t);
    if (t === 'sw') return '<div class="row" style="justify-content:flex-end"><button class="switch ' + (v ? 'on' : '') + '" data-k="' + esc(p) + '" data-t="sw" aria-label="' + esc(p) + '"></button></div>';
    if (Array.isArray(t)) return '<select data-k="' + esc(p) + '" data-t="sel"' + (isAdmin() ? '' : ' disabled') + '>' + t.map(function (o) { return '<option' + (String(o) === String(v) ? ' selected' : '') + '>' + esc(o) + '</option>'; }).join('') + '</select>';
    return '<input data-k="' + esc(p) + '" data-t="' + esc(t) + '" class="' + (t === 'num' ? 'mono' : '') + '" value="' + esc(v == null ? '' : v) + '"' + (isAdmin() ? '' : ' disabled') + '>';
  }
  function spamHelp() {
    return '<div class="banner info" id="help-spam" hidden style="display:none;margin-bottom:12px;flex-direction:column">' +
      '<div>' + T('Two independent protections against two kinds of spam.') + '</div>' +
      '<div style="margin-top:8px"><b>' + T('Digest (horizontal spam)') + '</b> · <code>digest.threshold</code>, <code>digest.max_items</code><br>' +
      T('If one loop produces more than "Digest threshold" messages of the same rule, kind, severity and chat, they are merged into one digest listing at most "Digest lines" lines.') + '</div>' +
      '<div style="margin-top:8px"><b>' + T('Flapping (vertical spam)') + '</b> · <code>flapping.window_seconds</code>, <code>flapping.max_reopens</code>, <code>flapping.mute_seconds</code><br>' +
      T('For one alert that keeps going Resolved then bad again. Failing again within "Flapping window" after Resolved is a reopen (message tagged Flapping). After "Max reopens" reopens, one "Flapping muted" message is sent and the series stays silent for "Mute time"; its Resolved message is held until the mute ends.') + '</div>' +
      '<div style="margin-top:8px" class="muted">' + T('The two do not depend on each other, but Flapping messages are normal messages, so many flapping alerts at once can still be merged by a digest.') + '</div></div>';
  }
  function sec(id, ttl, rows) {
    var help = id === 'spam' ? '<span class="sp"></span><button class="btn sm" data-help="spam" aria-label="' + esc(T('Explain')) + '" title="' + esc(T('Explain')) + '">?</button>' : '';
    return '<div class="card" id="s-' + id + '"><div class="card-head"><h3>' + esc(ttl) + '</h3>' + help + '</div>' + (id === 'spam' ? spamHelp() : '') + rows.map(function (r) { return '<div class="setrow"><div><b>' + esc(r[1]) + '</b><div class="d">' + esc(r[2]) + '</div></div><div>' + ctl(r[0], r[3]) + '</div></div>'; }).join('') + '</div>';
  }
  var typeOf = {}; SECS.forEach(function (s) { s[2].forEach(function (r) { typeOf[r[0]] = r[3]; }); }); CONSOLE_ROWS.forEach(function (r) { typeOf['#' + r[0]] = r[3]; });
  function setDirty() { var n = Object.keys(DIRTY).length; var b = $('savebar'); b.hidden = !n; b.style.display = n ? 'flex' : 'none'; }

  function projectsCard(pj) {
    var a = isAdmin();
    return '<div class="card" id="s-projects"><div class="card-head"><h3>' + T('Projects') + '</h3><span class="sp"></span>' + (a ? '<button class="btn sm primary" id="np">' + icon('dash') + ' ' + T('New project') + '</button>' : '') + '</div><div class="tablewrap">' +
      table([T('Project'), T('Engine'), T('Default')].concat(a ? [[T('Actions'), 'act']] : []), pj.projects.map(function (p) {
        var c = ['<b>' + esc(p.name) + '</b>', a ? '<button class="switch ' + (p.enabled ? 'on' : '') + '" data-pe="' + esc(p.name) + '" aria-label="' + esc(T('Engine')) + '"></button>' : (p.enabled ? badge('ok', T('on')) : badge('closed', T('off'))),
          p['default'] ? '<span class="badge b-ok">' + T('default') + '</span>' : (a ? '<button class="btn sm" data-pd="' + esc(p.name) + '">' + T('Make default') + '</button>' : '—')];
        if (a) c.push(rowMenu([[T('Delete'), 'del', 'del', 'x']]));
        return { a: 'data-p="' + esc(p.name) + '"', c: c };
      })) + '</div></div>';
  }
  function usersCard(us) {
    return '<div class="card" id="s-users"><div class="card-head"><h3>' + T('Users') + '</h3><span class="badge b-gray">' + T('read only') + '</span></div><div class="banner info" style="margin-bottom:12px">' + icon('lock') + '<div>' + T('Users are managed from the CLI only. This list is informational.') + '</div></div><div class="tablewrap">' +
      table([T('User'), T('Role'), T('Last login'), T('State')], us.map(function (u) { return { c: ['<b>' + esc(u.name) + '</b>', esc(u.role), esc(fmtTs(u.last_login)), u.locked ? '<span class="badge b-warn">' + T('locked') + '</span>' : u.must_change ? '<span class="badge b-info">' + T('must change password') + '</span>' : '<span class="badge b-ok">' + T('active') + '</span>'] }; })) +
      '</div><div class="code" style="margin-top:12px">alm user add NAME --role viewer\nalm user passwd NAME\nalm user lock NAME | unlock NAME | del NAME</div></div>';
  }
  function orphHtml(list) {
    if (!list.length) return '<div class="empty"><div class="big">🧹</div>' + T('No orphan entries.') + '</div>';
    return table([T('Rule'), T('Group'), T('Series'), T('Reason'), [T('Age'), 'num']], list.slice(0, 200).map(function (o) { return { c: [esc(o.rule), esc(o.group), labelsHtml(o.labels, 2), esc(o.reason), esc(fmtDur(o.age_s))] }; }));
  }
  function maintCard(db, orph, rules) {
    var a = isAdmin(), t = db.tables || {};
    return '<div class="card" id="s-maint"><div class="card-head"><h3>' + T('Maintenance') + '</h3></div>' +
      '<div class="kpis" style="margin-bottom:14px"><div class="kpi"><b>' + esc(Math.round(db.size_mb * 10) / 10) + ' MB</b><span>' + T('state DB (SQLite, WAL)') + '</span></div><div class="kpi"><b>' + num(t.series) + '</b><span>' + T('tracked series') + '</span></div><div class="kpi"><b>' + num(orph.length) + '</b><span>' + T('orphan / No-data entries') + '</span></div><div class="kpi"><b>' + esc(db.integrity) + '</b><span>' + T('integrity check') + '</span></div></div>' +
      (a ? '<div class="row" style="flex-wrap:wrap;margin-bottom:16px"><button class="btn" id="dbbak">' + icon('dl') + ' ' + T('Back up DB now') + '</button><button class="btn" id="dbvac">' + icon('check') + ' ' + T('Check & vacuum') + '</button><button class="btn" id="cfgchk">' + icon('eye') + ' ' + T('Check configuration') + '</button>' +
        '<button class="btn" data-eng="reload">' + icon('refresh') + ' ' + T('Reload config') + '</button><button class="btn" data-eng="pause">' + T('Pause engine') + '</button><button class="btn" data-eng="resume">' + T('Resume engine') + '</button></div>' : '') +
      '<div id="chkout"></div><div class="sec-title">' + T('Orphan entries') + '</div><div class="tablewrap" id="orph">' + orphHtml(orph) + '</div>' +
      (a ? '<div class="row" style="margin:12px 0;flex-wrap:wrap"><span class="muted">' + T('Close No-data entries older than') + '</span><input id="older" class="mono" value="24h" style="width:80px;height:36px;border:1px solid var(--line);border-radius:9px;padding:0 10px;background:var(--card)"><button class="btn" id="prunep">' + T('Preview') + '</button><button class="btn danger" id="prune">' + T('Close silently…') + '</button></div>' +
        '<div class="danger-zone"><b>' + T('Danger zone') + '</b><div class="muted" style="margin:4px 0 10px">' + T('Forget alert state. Open alerts are dropped without Resolved; the next loop re-evaluates from scratch (first-run rules apply again).') + '</div><div class="row" style="flex-wrap:wrap"><select class="select" id="rr"><option value="">' + T('Every rule') + '</option>' + rules.map(function (r) { return '<option>' + esc(r.id) + '</option>'; }).join('') + '</select><button class="btn danger" id="reset">' + T('Reset state…') + '</button></div></div>' : '') + '</div>';
  }
  function parseDur(s) { var m = /^\s*(\d+)\s*([smhdw]?)\s*$/.exec(s); return m ? Number(m[1]) * ({ '': 1, s: 1, m: 60, h: 3600, d: 86400, w: 604800 }[m[2]]) : null; }

  function paint() {
    return Promise.all([API.get('/api/settings'), API.get('/api/projects'), API.get('/api/users'), API.get('/api/db'), API.get('/api/state/orphans'), API.get('/api/rules')]).then(function (r) {
      S = r[0].default; CONSOLE = r[0].console || {}; DIRTY = {}; setDirty();
      var all = SECS.map(function (s) { return sec(s[0], s[1], s[2]); }).join('') + sec('console', T('Console'), CONSOLE_ROWS.map(function (x) { return ['#' + x[0], x[1], x[2], x[3]]; })) + projectsCard(r[1]) + usersCard(r[2]) + maintCard(r[3], r[4], r[5]);
      $('secs').innerHTML = all; hydrate($('secs'));
      $('secs').onclick = function (e) { var b = e.target.closest ? e.target.closest('[data-help]') : null; if (!b) return; var h = $('help-' + b.getAttribute('data-help')); if (h) { var open = h.style.display === 'none'; h.hidden = !open; h.style.display = open ? 'flex' : 'none'; } };
      var nav = SECS.map(function (s) { return [s[0], s[1]]; }).concat([['console', T('Console')], ['projects', T('Projects')], ['users', T('Users')], ['maint', T('Maintenance')]]);
      $('snav').innerHTML = nav.map(function (n) { return '<a href="#s-' + n[0] + '" data-n="' + n[0] + '">' + esc(n[1]) + '</a>'; }).join('');
      wire(r[1]);
    });
  }
  function wire(pj) {
    var s = $('secs');
    s.querySelectorAll('[data-k]').forEach(function (i) {
      var k = i.dataset.k, t = i.dataset.t;
      var ch = function () { if (t === 'sw') { DIRTY[k] = !valOf(k, 'sw'); i.classList.toggle('on'); } else DIRTY[k] = t === 'num' ? (i.value.trim() === '' ? null : Number(i.value)) : t === 'list' ? i.value.split(',').map(function (x) { return x.trim(); }).filter(Boolean) : i.value; setDirty(); };
      if (!isAdmin() && t === 'sw') i.disabled = true;
      if (t === 'sw') i.onclick = ch; else i.oninput = i.onchange = ch;
    });
    var snav = $('snav'); snav.onclick = function (e) { var a = e.target.closest('a'); if (!a) return; e.preventDefault(); $('s-' + a.dataset.n).scrollIntoView({ behavior: 'smooth', block: 'start' }); };
    if (!isAdmin()) return;
    $('np').onclick = function () {
      formModal({ title: T('New project'), values: { name: '', from: '' }, banner: T('A project is a folder under config/ with its own rules and settings. Created disabled.'),
        fields: [{ k: 'name', label: T('Name'), req: true, mono: true, validate: function (v) { return !/^[a-z0-9][a-z0-9_-]{1,40}$/.test(v || '') ? T('lowercase letters, digits, - _') : pj.projects.some(function (p) { return p.name === v; }) ? T('already exists') : ''; } },
          { k: 'from', label: T('Copy from'), type: 'select', options: [['', T('Blank template')]].concat(pj.projects.map(function (p) { return [p.name, p.name]; })) }],
        onSave: function (v) { return act(API.post('/api/projects', { name: v.name, copy_from: v.from || null }), T('Project created (disabled)'), function () { closeAll(); paint(); }); } });
    };
    s.querySelectorAll('[data-pe]').forEach(function (b) { b.onclick = function () { var n = b.dataset.pe, on = b.classList.contains('on'); act(API.post('/api/projects/' + API.enc(n) + '/' + (on ? 'disable' : 'enable'), {}), on ? T('Engine for “{n}” will stop', { n: n }) : T('Engine for “{n}” will start', { n: n }), paint); }; });
    s.querySelectorAll('[data-pd]').forEach(function (b) { b.onclick = function () { act(API.post('/api/projects/' + API.enc(b.dataset.pd) + '/default', {}), T('Default project: {n}', { n: b.dataset.pd }), paint); }; });
    s.querySelectorAll('tr[data-p] [data-act]').forEach(function (b) {
      b.onclick = function () { var n = b.closest('tr').dataset.p; confirmBox(T('Delete project “{n}”?', { n: n }), T('The folder is moved to <span class="mono">config/.trash/</span>, never erased.'), function () { act(API.del('/api/projects/' + API.enc(n)), T('Project moved to .trash'), paint); }); };
    });
    $('dbbak').onclick = function () { act(API.post('/api/db/backup', {}), null, function (r) { toast(T('Backup written: {p}', { p: r.path || r.dest || 'ok' })); }); };
    $('dbvac').onclick = function () { act(API.post('/api/db/vacuum', {}), T('Integrity check ok · vacuum done'), paint); };
    $('cfgchk').onclick = function () {
      API.get('/api/config/check', { network: false }).then(function (rs) { $('chkout').innerHTML = '<div class="tablewrap" style="margin-bottom:14px">' + table([T('Status'), T('Check'), T('Detail')], rs.map(function (x) { return { c: [badge(x.status === 'PASS' ? 'ok' : x.status === 'WARN' ? 'warning' : 'critical', x.status), esc(x.name), esc(x.detail)] }; })) + '</div>'; });
    };
    s.querySelectorAll('[data-eng]').forEach(function (b) { b.onclick = function () { act(API.post('/api/engine/' + b.dataset.eng, { wait: false }), T('Request sent to the engine: {k}', { k: b.dataset.eng })); }; });
    $('prunep').onclick = function () {
      var o = parseDur($('older').value); if (o == null) { toast(T('Use a duration like 24h'), 'err'); return; }
      API.post('/api/state/prune', { older_s: o, dry: true }).then(function (r) { toast(T('{n} entries older than {d} would be closed (dry run)', { n: num(r.count), d: $('older').value })); });
    };
    $('prune').onclick = function () {
      var o = parseDur($('older').value); if (o == null) { toast(T('Use a duration like 24h'), 'err'); return; }
      confirmBox(T('Close No-data entries older than {d}?', { d: $('older').value }), T('They are closed <b>silently</b> (no Resolved message). The engine applies it on its next loop.'), function () {
        act(API.post('/api/state/prune', { older_s: o, dry: false }), T('Request queued · applied by the engine'), paint);
      }, T('Close silently'));
    };
    $('reset').onclick = function () {
      var r = $('rr').value;
      formModal({ title: r ? T('Reset state of {r}', { r: r }) : T('Reset state'), banner: T('This cannot be undone. Type <b>RESET</b> to confirm.'), danger: true, fields: [{ k: 'c', label: T('Confirmation'), mono: true, req: true, validate: function (v) { return v !== 'RESET' ? T('type RESET') : ''; } }], okLabel: T('Reset state'),
        onSave: function () { return act(API.post('/api/state/reset', { rule: r || null, confirm: 'RESET' }), T('State reset requested'), function () { closeAll(); paint(); }); } });
    };
  }
  function save() {
    var patch = {}, cons = {}, bad = false;
    Object.keys(DIRTY).forEach(function (p) {
      var v = DIRTY[p]; if (typeof v === 'number' && isNaN(v)) { bad = true; return; }
      if (p.charAt(0) === '#') { cons[p.slice(1)] = v; return; }
      var parts = p.split('.'), o = patch; parts.slice(0, -1).forEach(function (k) { o = o[k] = o[k] || {}; }); o[parts[parts.length - 1]] = v;
    });
    if (bad) { toast(T('A number field is not a number'), 'err'); return; }
    var calls = [];
    if (Object.keys(patch).length) calls.push(API.put('/api/settings', { patch: patch }));
    if (Object.keys(cons).length) calls.push(API.put('/api/settings/console', cons));
    Promise.all(calls).then(function (rs) {
      var w = []; rs.forEach(function (r) { (r && r.warnings || []).forEach(function (x) { w.push(x); }); });
      toast(T('Saved · validated · backup written · hot reloaded') + (w.length ? ' · ' + T('{n} warning(s)', { n: num(w.length) }) : ''));
      if (cons.language) { I18N.set(cons.language); }
      paint(); if (w.length) toast(w[0], 'err');
    }, function () { /* toasted */ });
  }
  ALM.start({ page: 'settings', title: T('Settings'), sub: T('Engine, anti-spam, sender, datasource policy, logging, projects and maintenance'), doc: T('doc.settings'), init: function () {
    $('content').innerHTML = '<div class="sgrid"><nav class="snav card" style="padding:10px" id="snav"></nav><div id="secs" style="display:flex;flex-direction:column;gap:20px;min-width:0">' + skeleton(6, 2) + '</div></div>' +
      '<div id="savebar" class="card" hidden style="position:sticky;bottom:12px;display:none;align-items:center;gap:12px;border:1px solid var(--primary);z-index:20">' + icon('alert') + '<b class="grow">' + T('Unsaved changes') + '</b><button class="btn" id="discard">' + T('Discard') + '</button><button class="btn primary" id="saveset">' + T('Save & hot reload') + '</button></div>';
    hydrate($('content'));
    $('saveset').onclick = save; $('discard').onclick = function () { paint(); };
    paint();
  } });
})();
