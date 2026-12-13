(function () {
  'use strict';
  var S = {}, DIRTY = {}, CONSOLE = {}, NT = { groups: {}, receivers: {} };
  var $ = function (id) { return document.getElementById(id); };
  var get = function (p) { return p.split('.').reduce(function (o, k) { return o == null ? undefined : o[k]; }, S); };
  /* [path, label, description, type] ; type: num | sw | text | list | [options] */
  var SECS = [
    ['engine', T('Engine'), [['interval', T('Loop interval (s)'), T('How often rules are evaluated. Use your scrape interval or more.'), 'num'], ['startup.silence_existing', T('Silence existing on first run'), T('Conditions already bad when the state is empty are recorded, not announced.'), 'sw'],
      ['timeline_keep', T('Keep timeline after resolve'), T('Step-by-step history of an alert. 0 = delete when resolved; at most 90d. Open alerts are always kept.'), 'text'],
      ['notify_band_change', T('Band step-down notices'), T('up_only = silent when a band improves; improving = send "Improving"; both = send again.'), ['up_only', 'improving', 'both']]]],
    ['spam', T('Anti-spam'), [['digest.threshold', T('Digest threshold'), T('More than N messages of one kind in a loop become one digest. 0 = off.'), 'num'], ['digest.max_items', T('Digest lines'), T('Lines listed in a digest.'), 'num'],
      ['flapping.window_seconds', T('Flapping window (s)'), T('Failing again within this time after Resolved counts as a reopen.'), 'num'], ['flapping.max_reopens', T('Max reopens'), T('Reopens before the series is muted.'), 'num'], ['flapping.mute_seconds', T('Mute time (s)'), T('How long a flapping series stays muted.'), 'num']]],
    ['sender', T('Sender (Telegram)'), [['msg.send_msg', T('Send messages'), T('Master switch. Off = decide and log, never send.'), 'sw'], ['msg.show_group', T('Show Datasource_group'), T('Off = no Datasource_group line in alert messages.'), 'sw'], ['msg.form_msg', T('Message format'), T('markdown = code block, html = table, text = plain.'), ['markdown', 'html', 'text']],
      ['msg.telegram_workers', T('Sender threads'), T('Parallel Telegram senders.'), 'num'], ['msg.queue_max_size', T('Queue size'), T('Messages kept while sending.'), 'num'], ['msg.queue_max_age_seconds', T('Drop after (s)'), T('A queued message older than this is dropped (Telegram outage).'), 'num'],
      ['msg.per_chat_rate', T('Per-chat rate (msg/min)'), T('Pacing per chat to stay under Telegram limits.'), 'num'], ['telegram_proxies.enable', T('Use proxy'), T('HTTP proxy towards api.telegram.org.'), 'sw'], ['telegram_proxies.ipaddr', T('Proxy address'), T('host or IP'), 'text'],
      ['telegram_proxies.port', T('Proxy port'), '', 'num'], ['datasource_notify', T('Datasource notices go to'), T('Receiver or group that hears about leader switches.'), 'notify']]],
    ['policy', T('Datasource policy (leader election)'), [['datasource_policy.probe_interval', T('Probe interval'), T('Light probe of every endpoint (ready + latency + canary).'), 'text'], ['datasource_policy.promote_after', T('Promote after (probes)'), T('A candidate must pass this many probes in a row.'), 'num'],
      ['datasource_policy.promote_min_seconds', T('Promote minimum time (s)'), T('and stay good at least this long.'), 'num'], ['datasource_policy.unhealthy_after', T('Unhealthy after (probes)'), T('Leader failing this many probes → switch.'), 'num'],
      ['datasource_policy.nodata_after', T('No-data after (probes)'), T('Canary empty this many probes → switch.'), 'num'], ['datasource_policy.latency_ratio', T('Latency ratio'), T('Switch only if the leader is this many times slower…'), 'num'],
      ['datasource_policy.latency_min_diff_ms', T('Latency min. difference (ms)'), T('…and at least this much slower…'), 'num'], ['datasource_policy.latency_for', T('Latency for'), T('…continuously for this long.'), 'text'],
      ['datasource_policy.min_active_seconds', T('Keep leader at least (s)'), T('No switch back and forth faster than this.'), 'num'], ['datasource_policy.failover_grace_loops', T('Grace loops after a switch'), T('No "No data" counting right after a switch.'), 'num'],
      ['datasource_policy.timeout_seconds', T('Query timeout (s)'), T('Per HTTP query.'), 'num'], ['datasource_policy.max_workers', T('Fetch threads'), T('Parallel Prometheus queries.'), 'num'], ['datasource_policy.max_series', T('Max series per query'), T('Larger answers are truncated.'), 'num']]],
    ['logging', T('Logging'), [['logging.levels', T('Log levels'), T('Which kinds of lines are written to the log file.'), 'levels'], ['logging.rotate', T('Rotation'), '', ['size', 'daily', 'none']], ['logging.max_mb', T('Max size (MB)'), '', 'num'], ['logging.backups', T('Files kept'), '', 'num']]],
    ['ruledef', T('Rule defaults'), [['rule_defaults.notify', T('Default notify'), T('Receiver or group a rule uses when it names none.'), 'notify'], ['rule_defaults.for', T('Default for'), T('Pending time before firing, e.g. 2m.'), 'text'], ['rule_defaults.every', T('Default every'), T('Evaluation period, e.g. 30s.'), 'text']]],
    ['qapi', T('Query API (read only)'), [['query_api.enable', T('Allow API queries'), T('Lets a client with a token run PromQL through alm. GET only, nothing can be changed.'), 'sw'], ['query_api.debug_enable', T('Allow debug tokens'), T('Lets a token of scope debug read alm itself: logs, alerts, state and the database (SELECT only, credential tables closed). GET only, nothing can be changed.'), 'sw'], ['query_api.rate_per_min', T('Requests per minute (per token)'), T('0 = unlimited. Raise it for a heavy session, then set it back.'), 'num']]],
    ['health', T('Health check message'), [['healthcheck.enable', T('Send heartbeat'), T('A "still running" message with counts.'), 'sw'], ['healthcheck.schedules', T('Times'), T('Daily times, comma separated.'), 'list'], ['healthcheck.notify', T('Send to'), T('Receiver or group.'), 'notify']]]
  ];
  var CONSOLE_ROWS = [['title', T('Title'), '', 'text'], ['language', T('Default language'), '', ['en', 'vi']], ['theme', T('Default theme'), '', ['auto', 'light', 'dark']]];

  function valOf(p, t) { var v = p.charAt(0) === '#' ? CONSOLE[p.slice(1)] : get(p); if (p in DIRTY) v = DIRTY[p]; return t === 'list' && Array.isArray(v) ? v.join(', ') : v; }
  var LVLS = ['debug', 'info', 'warning', 'error', 'critical'];
  /* the levels written to the log: the saved `logging.levels` list when it is not empty, else the old threshold `logging.level` and everything above it */
  function levelsOf(v) {
    if (Array.isArray(v) && v.length) return v.map(function (x) { return String(x).toLowerCase(); });
    var i = LVLS.indexOf(String(get('logging.level') || 'info').toLowerCase());
    return LVLS.slice(i < 0 ? 1 : i);
  }
  function ctl(p, t) {
    var v = valOf(p, t);
    if (t === 'sw') return '<div class="row" style="justify-content:flex-end"><button class="switch ' + (v ? 'on' : '') + '" data-k="' + esc(p) + '" data-t="sw" aria-label="' + esc(p) + '"></button></div>';
    if (t === 'levels') {                                     // pick any of the log levels, or All; an empty saved list falls back to the old threshold `level`
      var on = levelsOf(v), allOn = LVLS.every(function (x) { return on.indexOf(x) >= 0; });
      return '<div class="chips" data-lvls="' + esc(p) + '">' + '<button type="button" class="chip ' + (allOn ? 'on' : '') + '" data-lvl="*"' + (isAdmin() ? '' : ' disabled') + '>' + esc(T('All')) + '</button>' +
        LVLS.map(function (x) { return '<button type="button" class="chip ' + (on.indexOf(x) >= 0 ? 'on' : '') + '" data-lvl="' + x + '"' + (isAdmin() ? '' : ' disabled') + '>' + x + '</button>'; }).join('') + '</div>';
    }
    if (t === 'notify' && v !== null && typeof v === 'object') {       // a per-severity map ({default:, critical:}): shown, edited in main.yml
      return '<span class="mono muted" style="font-size:12.5px">' + esc(Object.keys(v).map(function (k) { return k + ': ' + v[k]; }).join(' · ')) + '</span><div class="muted" style="font-size:12px">' + esc(T('A per-severity map: edit it in main.yml.')) + '</div>';
    }
    if (t === 'notify') {                                   // a receiver or group picked from the real list: a typed name could be wrong
      var gs = Object.keys(NT.groups), rs = Object.keys(NT.receivers), cur = v == null ? '' : String(v);
      var opt = function (n) { return '<option value="' + esc(n) + '"' + (n === cur ? ' selected' : '') + '>' + esc(n) + '</option>'; };
      return '<select data-k="' + esc(p) + '" data-t="sel"' + (isAdmin() ? '' : ' disabled') + '><option value=""' + (cur === '' ? ' selected' : '') + '>' + esc(T('— nobody (only logged) —')) + '</option>' +
        (gs.length ? '<optgroup label="' + esc(T('Groups')) + '">' + gs.map(opt).join('') + '</optgroup>' : '') + (rs.length ? '<optgroup label="' + esc(T('Receivers')) + '">' + rs.map(opt).join('') + '</optgroup>' : '') +
        (cur !== '' && gs.indexOf(cur) < 0 && rs.indexOf(cur) < 0 ? '<option value="' + esc(cur) + '" selected>' + esc(cur) + ' ⚠ ' + esc(T('not found in Notify')) + '</option>' : '') + '</select>';
    }
    if (Array.isArray(t)) return '<select data-k="' + esc(p) + '" data-t="sel"' + (isAdmin() ? '' : ' disabled') + '>' + t.map(function (o) { return '<option' + (String(o) === String(v) ? ' selected' : '') + '>' + esc(o) + '</option>'; }).join('') + '</select>';
    return '<input data-k="' + esc(p) + '" data-t="' + esc(t) + '" class="' + (t === 'num' ? 'mono' : '') + '" value="' + esc(v == null ? '' : v) + '"' + (isAdmin() ? '' : ' disabled') + '>';
  }
  var HELP = {
    "interval": T("The engine tick. A rule's `every` is raised to this value if lower (that is the warning you see in rule lint); a larger `every` runs only on the ticks that fall due. Smaller = faster detection but more Prometheus queries. Keep it at or above your scrape interval."),
    "startup.silence_existing": T("On the first evaluation of a rule with empty state (fresh install, after Reset state), conditions that are already bad are recorded silently instead of announced, so you do not get a storm of old problems. If such a series later gets worse, its first message is sent normally. Off = everything already firing is announced at once."),
    "notify_band_change": T("What to send when an open alert moves to another level band. up_only (default): only escalations are sent; a step down is recorded silently, so recipients may not see it. improving: a step down sends a message labelled \"Improving \u2b07\ufe0f (was \u2192 now)\", the clearest option. both: a step down is sent like a normal alert, indistinguishable from an escalation except by its value. A rule can override it with `band_change`."),
    "msg.send_msg": T("Master switch for alerts only. Off = the engine still evaluates and logs every decision but sends nothing (useful for staging or maintenance). Test messages from Notify are always sent regardless of this switch."),
    "msg.show_group": T("Whether alert messages carry the Datasource_group line (the Prometheus group the data came from). Turn it off if the group name tells your readers nothing. Only the text changes; routing and the group filter of rules are unaffected."),
    "msg.form_msg": T("Telegram text format. markdown: monospace code block (default, aligned columns). html: table-like layout. text: plain, no formatting. Change it only if your clients render one of them badly."),
    "msg.telegram_workers": T("Number of threads sending to Telegram in parallel. More threads drain a backlog faster, but the per-chat rate below still caps each chat."),
    "msg.queue_max_size": T("Upper bound of the outgoing queue while Telegram is slow or unreachable."),
    "msg.queue_max_age_seconds": T("A queued message older than this is dropped instead of sent. After a long Telegram outage you do not want to receive hour-old alerts as if they were new."),
    "msg.per_chat_rate": T("Maximum messages per minute to one chat. Telegram limits groups to about 20 per minute; messages above the rate wait in the queue and are paced out instead of being rejected."),
    "telegram_proxies.enable": T("Send Telegram traffic through an HTTP proxy. alm ignores the HTTP_PROXY / HTTPS_PROXY environment variables on purpose, so this setting (with address and port below) is the only way to use a proxy. It applies to api.telegram.org only."),
    "rule_defaults.notify": T("The receiver or group a rule falls back to when it does not set its own notify. Changing it here changes every rule that relies on the default; the Notify page lists, under “used by”, which rules and settings still reference a name before you delete it. A rule left with no notify at all is a lint error and the change is refused."),
    "rule_defaults.for": T("Pending time used by every rule that does not set its own `for` (a bad value must last this long before the first message)."),
    "rule_defaults.every": T("Evaluation period used by every rule that does not set its own `every`. It is raised to the loop interval if lower."),
    "datasource_notify": T("Receiver or group that gets \"Datasource switched / down\" messages (leader changes). Empty = nobody is told; the event is only logged."),
    "datasource_policy.probe_interval": T("How often every Prometheus endpoint is probed: a readiness check, its latency and a small canary query. Accepts durations such as 15s or 1m. All the counters below (\u2026after probes) count these probes."),
    "datasource_policy.promote_after": T("A better-ranked endpoint takes over as leader only after passing this many probes in a row, and (next option) after being healthy long enough. This stops the leader from switching back and forth."),
    "datasource_policy.promote_min_seconds": T("The candidate must also have stayed healthy for at least this many seconds before it is promoted. Both this and \"Promote after\" must be satisfied."),
    "datasource_policy.unhealthy_after": T("Consecutive failed probes before the leader is declared unhealthy and the engine switches to another endpoint."),
    "datasource_policy.nodata_after": T("Consecutive probes where the canary query returns nothing before the leader is treated as having no data (Prometheus is up but empty, for example right after a restart) and the engine switches."),
    "datasource_policy.latency_ratio": T("Latency switch needs three conditions together: the leader's smoothed latency is more than this many times the best alternative, it is slower by at least \"Latency min. difference\", and this lasts for \"Latency for\". Any one missing = no switch."),
    "datasource_policy.latency_min_diff_ms": T("Absolute floor for the latency switch: the leader must be slower than the best alternative by at least this many milliseconds, so two very fast endpoints (5 ms vs 12 ms) never trigger a switch just because of the ratio."),
    "datasource_policy.latency_for": T("How long the slow condition must hold continuously before switching (duration, e.g. 5m). Filters out short latency spikes."),
    "datasource_policy.min_active_seconds": T("Minimum time a leader is kept before a latency-based switch is allowed. Failures (unhealthy, no data) can still switch earlier."),
    "datasource_policy.failover_grace_loops": T("After a switch, the first N loops do not count absent series or \"No data\", because the new endpoint may need a moment to return the same data. Avoids a burst of false No-data alerts right after a failover."),
    "datasource_policy.timeout_seconds": T("HTTP timeout of each Prometheus request (queries and probes)."),
    "datasource_policy.max_workers": T("Size of the thread pool for Prometheus queries and probes. Raise it if loops take long with many rules; lower it to go easier on Prometheus."),
    "datasource_policy.max_series": T("Per-query series cap. A larger answer is truncated and flagged (the rule shows as capped) to protect memory. Raise it only if a rule legitimately matches that many series."),
    "digest.threshold": T("Merges messages sent in the same loop. If one loop produces more than this many messages of the same rule, kind, severity and chat, they become one digest. 0 = off. Independent of the flapping options: it counts messages across series in one loop, not repeats of one alert."),
    "digest.max_items": T("How many lines a digest lists; the rest is summarised as a count."),
    "flapping.window_seconds": T("Flapping is one alert going Resolved and then bad again and again. Failing again within this many seconds after Resolved counts as a reopen, and the message is tagged Flapping."),
    "flapping.max_reopens": T("After this many reopens inside the window, one \"Flapping muted\" message is sent and the series goes silent for \"Mute time\". Its Resolved message is held until the mute ends."),
    "flapping.mute_seconds": T("How long a flapping series stays muted. Messages held during the mute are not lost: Resolved is delivered after it ends."),
    "logging.levels": T("Pick the kinds of lines that are written to the log file: debug (fine detail), info (normal activity such as messages sent), warning (something odd but handled), error (something failed), critical (the engine cannot continue). All = every kind. Only the picked kinds are written, so leaving out info keeps the file small but hides normal activity. At least one must stay selected."),
    "logging.rotate": T("size: rotate when the file reaches \"Max size\" and keep \"Files kept\" old files. daily: new file each day. none: never rotate (the file grows forever)."),
    "healthcheck.enable": T("Sends a \"still running\" message with counts at the times below, so silence can be told apart from a dead engine. Pair it with an external check if you need to know the whole host is down."),
    "healthcheck.schedules": T("Daily times in HH:MM, comma separated, for example 08:00, 23:00."),
    "timeline_keep": T("Click an alert to see how it developed: first bad value, every confirmed level change, and the changes that did not last long enough to count. This is how long that history stays after the alert resolved. Durations such as 1d, 7d, 30d; 0 deletes it within a minute of resolving.")
  };
  function keyOf(p) { return p.charAt(0) === '#' ? 'projects.yml › web.' + p.slice(1) : 'main.yml › default.' + p; }
  function sec(id, ttl, rows) {
    return '<div class="card" id="s-' + id + '"><div class="card-head"><h3>' + esc(ttl) + '</h3></div>' + rows.map(function (r) { var hp = HELP[r[0]]; return '<div class="setrow"><div>' + qlabel('<b>' + esc(r[1]) + '</b>', keyOf(r[0]), hp) + '<div class="d">' + esc(r[2]) + '</div></div><div>' + ctl(r[0], r[3]) + '</div></div>'; }).join('') + '</div>';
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
  /* clipboard with a fallback for plain-http consoles, where navigator.clipboard does not exist */
  function copyText(t) {
    var ok = function () { toast(T('Token copied')); }, fb = function () {
      var a = document.createElement('textarea'); a.value = t; a.style.position = 'fixed'; a.style.opacity = '0'; document.body.appendChild(a); a.select();
      var good = false; try { good = document.execCommand('copy'); } catch (e) { good = false; } a.remove();
      if (good) ok(); else toast(T('Copy failed: select the token and copy it by hand'), 'err');
    };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(t).then(ok, fb); else fb();
  }
  /* tokens of the read-only query API (admins). A token is shown once, at creation; only its hash is kept on the server. */
  function tokensCard(q) {
    if (!isAdmin() || !q) return '';
    return '<div class="card" id="s-qtok"><div class="card-head"><h3>' + T('API tokens') + '</h3>' + (q.enabled ? '<span class="badge b-ok">' + T('API on') + '</span>' : '<span class="badge b-gray">' + T('API off') + '</span>') + '<span class="sp"></span><button class="btn sm primary" id="tknew">' + icon('lock') + ' ' + T('New token') + '</button></div>' +
      (q.tokens.length ? '<div class="tablewrap">' + table([T('Name'), T('Scope'), T('Created'), T('Expires'), T('Last used'), [T('Actions'), 'act']], q.tokens.map(function (t) {
        return { c: ['<b>' + esc(t.name) + '</b><div class="muted" style="font-size:12px">' + esc(t.created_by || '') + '</div>', '<span class="badge ' + (t.scope === 'debug' ? 'b-warn' : 'b-gray') + '">' + esc(t.scope === 'debug' ? T('debug') : T('metrics')) + '</span>', esc(fmtTs(t.created)), esc(fmtTs(t.expires)) + (t.expired ? ' <span class="badge b-warn">' + T('expired') + '</span>' : ''),
          esc(t.last_used ? fmtTs(t.last_used) : '—'), '<button class="btn sm danger" data-tkr="' + esc(t.id) + '" data-tkn="' + esc(t.name) + '">' + T('Revoke') + '</button>'] };
      })) + '</div>' : '<div class="muted">' + T('No tokens yet.') + '</div>') +
      '<div class="hint" style="margin-top:10px">' + T('Endpoints (GET, header Authorization: Bearer): <span class="mono">/api/ext/groups</span>, <span class="mono">query</span>, <span class="mono">query_range</span>, <span class="mono">series</span>.') + '</div>' +
      '<div class="hint" style="margin-top:6px">' + T('Scope debug also reads alm itself under <span class="mono">/api/ext/debug/</span>: status, alerts, alerts/ID/timeline, events, logs, rules, silences, endpoints, targets, settings, notify, config-check, db, db/TABLE, db/sql?sql=SELECT…') + '</div></div>';
  }
  function wireTokens(s) {
    var n = $('tknew'); if (!n) return;
    n.onclick = function () {
      formModal({ title: T('New token'), values: { name: '', hours: '24', scope: 'query' }, banner: T('Anyone holding the token can read every metric until it expires or is revoked. Scope debug can also read logs, alerts and the database of alm.'),
        fields: [{ k: 'name', label: T('Name'), nohelp: true, req: true }, { k: 'scope', label: T('Scope'), type: 'select', options: [['query', T('Metrics only')], ['debug', T('Debug (metrics + alm data)')]] }, { k: 'hours', label: T('Valid for'), type: 'select', options: [['1', T('1 hour')], ['8', T('8 hours')], ['24', T('24 hours')], ['168', T('7 days')], ['720', T('30 days')]] }],
        okLabel: T('Create'), onSave: function (v) {
          return API.post('/api/query-tokens', { name: v.name, hours: Number(v.hours), scope: v.scope }).then(function (r) {
            closeAll();
            var m = openModal('<h3 style="margin-bottom:10px">' + T('Copy the token now') + '</h3><div class="banner" style="margin-bottom:10px">' + icon('alert') + '<div>' + T('It is shown only this once.') + '</div></div><div class="code mono" style="word-break:break-all">' + esc(r.token) + '</div><div class="row" style="margin-top:14px;justify-content:flex-end;gap:8px"><button class="btn primary" data-tkc>' + icon('copy') + ' ' + T('Copy') + '</button><button class="btn" data-x>' + T('Close') + '</button></div>');
            m.querySelector('[data-tkc]').onclick = function () { copyText(r.token); };
            m.querySelectorAll('[data-x]').forEach(function (b) { b.onclick = function () { closeAll(); paint(); }; });
          }, function () { /* toasted */ });
        } });
    };
    s.querySelectorAll('[data-tkr]').forEach(function (b) {
      b.onclick = function () { confirmBox(T('Revoke token “{n}”?', { n: b.dataset.tkn }), T('It stops working immediately.'), function () { act(API.del('/api/query-tokens/' + API.enc(b.dataset.tkr)), T('Token revoked'), paint); }, T('Revoke')); };
    });
  }
  var ORPH = [], ORPH_PAGE = 1, ORPH_PER = 10;
  function orphHtml(list) {
    if (list !== undefined) { ORPH = list; ORPH_PAGE = 1; }
    if (!ORPH.length) return '<div class="empty"><div class="big">🧹</div>' + T('No orphan entries.') + '</div>';
    var pages = Math.max(1, Math.ceil(ORPH.length / ORPH_PER)); if (ORPH_PAGE > pages) ORPH_PAGE = pages;
    return table([T('Rule'), T('Group'), T('Series'), T('Reason'), [T('Age'), 'num']], ORPH.slice((ORPH_PAGE - 1) * ORPH_PER, ORPH_PAGE * ORPH_PER).map(function (o) { return { c: [esc(o.rule), esc(o.group), labelsHtml(o.labels, 2), esc(o.reason), esc(fmtDur(o.age_s))] }; })) +
      '<div class="pager">' + pager(ORPH.length, ORPH_PAGE, ORPH_PER) + '</div>';
  }
  function maintCard(db, orph, rules) {
    var a = isAdmin(), t = db.tables || {};
    return '<div class="card" id="s-maint"><div class="card-head"><h3>' + T('Maintenance') + '</h3></div>' +
      '<div class="kpis" style="margin-bottom:14px"><div class="kpi"><b>' + esc(Math.round(db.size_mb * 10) / 10) + ' MB</b><span>' + T('state DB (SQLite, WAL)') + '</span></div><div class="kpi"><b>' + num(t.series) + '</b><span>' + T('tracked series') + '</span></div><div class="kpi"><b>' + num(orph.length) + '</b><span>' + T('orphan / No-data entries') + '</span></div><div class="kpi"><b>' + esc(db.integrity) + '</b><span>' + T('integrity check') + '</span></div></div>' +
      (a ? '<div class="row" style="flex-wrap:wrap;margin-bottom:16px"><button class="btn" id="dbbak">' + icon('dl') + ' ' + T('Back up DB now') + '</button><button class="btn" id="dbvac">' + icon('check') + ' ' + T('Check & vacuum') + '</button><button class="btn" id="cfgchk">' + icon('eye') + ' ' + T('Check configuration') + '</button><button class="btn" id="cfgexp">' + icon('dl') + ' ' + T('Export config (.tar.gz)') + '</button><button class="btn" id="cfgimp">' + icon('dl') + ' ' + T('Restore config from file') + '</button><input type="file" id="cfgfile" accept=".gz,.tgz" hidden>' +
        '<button class="btn" data-eng="reload">' + icon('refresh') + ' ' + T('Reload config') + '</button><button class="btn" data-eng="pause">' + T('Pause engine') + '</button><button class="btn" data-eng="resume">' + T('Resume engine') + '</button></div>' : '') +
      '<div id="chkout"></div><div class="sec-title">' + T('Orphan entries') + '</div><div class="tablewrap" id="orph">' + orphHtml(orph) + '</div>' +
      (a ? '<div class="row" style="margin:12px 0;flex-wrap:wrap"><span class="muted">' + T('Close No-data entries older than') + '</span><input id="older" class="mono" value="24h" style="width:80px;height:36px;border:1px solid var(--line);border-radius:9px;padding:0 10px;background:var(--card)"><button class="btn" id="prunep">' + T('Preview') + '</button><button class="btn danger" id="prune">' + T('Close silently…') + '</button></div>' +
        '<div class="danger-zone"><b>' + T('Danger zone') + '</b><div class="muted" style="margin:4px 0 10px">' + T('Forget alert state. Open alerts are dropped without Resolved; the next loop re-evaluates from scratch (first-run rules apply again).') + '</div><div class="row" style="flex-wrap:wrap"><select class="select" id="rr"><option value="">' + T('Every rule') + '</option>' + rules.map(function (r) { return '<option>' + esc(r.id) + '</option>'; }).join('') + '</select><button class="btn danger" id="reset">' + T('Reset state…') + '</button></div>' +
        '<div class="muted" style="margin:14px 0 10px">' + T('Restore the default configuration of this project: default settings, no datasources, empty notify, one disabled “up” rule, empty engine log and alert state. Old files are kept in .backup.') + '</div><div class="row"><button class="btn danger" id="cfgdef">' + T('Restore default config…') + '</button></div></div>' : '') + '</div>';
  }
  function parseDur(s) { var m = /^\s*(\d+)\s*([smhdw])\s*$/.exec(s); return m ? Number(m[1]) * ({ s: 1, m: 60, h: 3600, d: 86400, w: 604800 }[m[2]]) : null; }

  /* No project folder (all deleted by hand, or a fresh install): every project-bound call fails, so show ONLY the Projects card to
     create one; the chosen project is then selected and its settings page loads. */
  function paintEmpty(pj) {
    API.setProject('');
    $('secs').innerHTML = '<div class="banner info" style="margin-bottom:14px">' + icon('eye') + '<div>' + T('There is no project yet. Create one (the name is up to you), then use Restore config from file to load an export.') + '</div></div>' + projectsCard(pj);
    $('snav').innerHTML = '';
    if (!isAdmin()) return;
    $('np').onclick = function () {
      formModal({ title: T('New project'), values: { name: '' }, banner: T('A project is a folder under config/ with its own rules and settings. Created disabled.'),
        fields: [{ k: 'name', label: T('Name'), nohelp: true, req: true, mono: true, validate: function (v) { return !/^[A-Za-z0-9][A-Za-z0-9_-]{1,40}$/.test(v || '') ? T('letters, digits, - _') : ''; } }],
        onSave: function (v) { return act(API.post('/api/projects', { name: v.name, copy_from: null }), T('Project created (disabled)'), function () { closeAll(); API.setProject(v.name); paint(); }); } });
    };
  }
  function paint() {
    return API.get('/api/projects').then(function (pj) {
      if (!pj.projects.length) { paintEmpty(pj); return null; }
      if (API.project() && !pj.projects.some(function (p) { return p.name === API.project(); })) API.setProject('');      // a stale choice
      return paintFull();
    });
  }
  function paintFull() {
    return Promise.all([API.get('/api/settings'), API.get('/api/projects'), API.get('/api/users'), API.get('/api/db'), API.get('/api/state/orphans'), API.get('/api/rules'),
      API.get('/api/notify', null, { quiet: true }).then(function (n) { return n; }, function () { return null; }),
      isAdmin() ? API.get('/api/query-tokens', null, { quiet: true }).then(function (q) { return q; }, function () { return null; }) : null]).then(function (r) {
      NT = { groups: (r[6] && r[6].groups) || {}, receivers: (r[6] && r[6].receivers) || {} };            // a failed read leaves the list empty, the select still works
      S = r[0].default; CONSOLE = r[0].console || {}; DIRTY = {}; setDirty();
      var all = SECS.map(function (s) { return sec(s[0], s[1], s[2]) + (s[0] === 'qapi' ? tokensCard(r[7]) : ''); }).join('') + sec('console', T('Console'), CONSOLE_ROWS.map(function (x) { return ['#' + x[0], x[1], x[2], x[3]]; })) + projectsCard(r[1]) + usersCard(r[2]) + maintCard(r[3], r[4], r[5]);
      $('secs').innerHTML = all; hydrate($('secs'));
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
    if (!s._lvlBound) {                                       // wire() runs after every repaint: bind ONCE, or one click would toggle several times
      s._lvlBound = true;
      s.addEventListener('click', function (e) {              // log level chips: toggle one level, or All
        var c = e.target.closest('[data-lvl]'); if (!c || !isAdmin()) return;
        var box = c.closest('[data-lvls]'), k = box.dataset.lvls, cur = levelsOf(valOf(k, 'levels')), n = c.dataset.lvl, next;
        if (n === '*') next = LVLS.slice();
        else next = cur.indexOf(n) >= 0 ? cur.filter(function (x) { return x !== n; }) : cur.concat([n]);
        if (!next.length) { toast(T('Keep at least one log level.'), 'err'); return; }
        DIRTY[k] = LVLS.filter(function (x) { return next.indexOf(x) >= 0; });             // canonical order
        box.outerHTML = ctl(k, 'levels'); setDirty();
      });
    }
    var snav = $('snav'); snav.onclick = function (e) { var a = e.target.closest('a'); if (!a) return; e.preventDefault(); $('s-' + a.dataset.n).scrollIntoView({ behavior: 'smooth', block: 'start' }); };
    var ob = $('orph'); if (ob) ob.onclick = function (e) { var b = e.target.closest('[data-p]'); if (b) { ORPH_PAGE = +b.dataset.p; ob.innerHTML = orphHtml(); hydrate(ob); } };
    if (!isAdmin()) return;
    wireTokens(s);
    $('np').onclick = function () {
      formModal({ title: T('New project'), values: { name: '', from: '' }, banner: T('A project is a folder under config/ with its own rules and settings. Created disabled.'),
        fields: [{ k: 'name', label: T('Name'), nohelp: true, req: true, mono: true, validate: function (v) { return !/^[A-Za-z0-9][A-Za-z0-9_-]{1,40}$/.test(v || '') ? T('letters, digits, - _') : pj.projects.some(function (p) { return p.name === v; }) ? T('already exists') : ''; } },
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
    function impList(label, arr) { return arr && arr.length ? '<div style="margin-top:6px"><b>' + label + ' (' + num(arr.length) + ')</b>: <span class="mono">' + arr.map(esc).join(', ') + '</span></div>' : ''; }
    $('cfgimp').onclick = function () { $('cfgfile').click(); };
    $('cfgfile').onchange = function () {
      var f = this.files && this.files[0]; this.value = ''; if (!f) return;
      if (f.size > 1048576) { toast(T('File too large (max 1 MB)'), 'err'); return; }
      API.upload('/api/config/import', f).then(function (r) {
        var body = impList(T('New'), r.added) + impList(T('Changed'), r.changed) + impList(T('Removed'), r.removed) + impList(T('Ignored'), r.skipped) +
          '<div style="margin-top:6px">' + T('Unchanged files: {n}', { n: num((r.unchanged || []).length) }) + '</div>' +
          '<div style="margin-top:10px">' + T('Everything listed as New, Changed or Removed replaces the current configuration of this project. The old files are kept in the project .backup folder. The database, users and which projects are enabled are not touched.') + '</div>';
        confirmBox(T('Restore configuration from this file?'), body, function () {
          act(API.upload('/api/config/import', f, { apply: true }), null, function (r2) {
            toast(T('Configuration restored · {n} file(s) written · engine reload requested', { n: num((r2.added || []).length + (r2.changed || []).length) }));
            paint();
          });
        }, T('Restore'));
      }, function () { /* the API layer already toasted */ });
    };
    $('cfgdef').onclick = function () {
      API.post('/api/config/reset', {}).then(function (r) {
        var body = impList(T('New'), r.added) + impList(T('Changed'), r.changed) + impList(T('Removed'), r.removed) +
          '<div style="margin-top:6px">' + T('Engine log: {n} file(s) emptied', { n: num((r.log_cleared || []).length) }) + '</div>';
        formModal({ title: T('Restore default config?'), banner: T('This replaces the settings, datasources, notify and all rules of this project, and empties its alert state and engine log. Old files are kept in .backup. Users and the database tables stay. Type <b>RESET</b> to confirm.') + body, danger: true,
          fields: [{ k: 'c', label: T('Confirmation'), mono: true, req: true, validate: function (v) { return v !== 'RESET' ? T('type RESET') : ''; } }], okLabel: T('Restore default config'),
          live: function (m, v) { var b = m.querySelector('[data-ok]'); if (b) b.disabled = v.c !== 'RESET'; },
          onSave: function () { closeAll(); return act(API.post('/api/config/reset', { apply: true, confirm: 'RESET' }), T('Default configuration restored · engine reload requested'), paint); } });
      }, function () { /* the API layer already toasted */ });
    };
    $('cfgexp').onclick = function () {
      confirmBox(T('Export configuration?'), T('One .tar.gz with main.yml (settings, datasources), notify.yml and every rule file. The state database is not included. It contains bot tokens and datasource credentials: keep it private.'), function () {
        var pr = API.project();
        window.location.href = '/api/config/export' + (pr ? '?project=' + encodeURIComponent(pr) : '');
      }, T('Download'), true);
    };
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
        live: function (m, v) { var b = m.querySelector('[data-ok]'); if (b) b.disabled = v.c !== 'RESET'; },        // grey until RESET is typed
        onSave: function () { closeAll(); return act(API.post('/api/state/reset', { rule: r || null, confirm: 'RESET', wait: false }), T('Reset queued · the engine applies it on its next loop (about 30 s)'), function () { setTimeout(paint, 35000); }); } });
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
    if (patch.query_api && patch.query_api.debug_enable === true) {
      confirmBox(T('Allow debug tokens?'), T('A debug token can read logs, alerts, settings and the database of this project from outside the console (never passwords or token hashes, and nothing can be changed). Create them with a short validity and revoke them when done.'), function () { send(patch, cons); }, T('Allow'));
      return;
    }
    if (patch.query_api && patch.query_api.enable === true) {
      confirmBox(T('Open the query API?'), T('Holders of a token will be able to read every metric of this project from outside the console. Tokens can be revoked at any time.'), function () { send(patch, cons); }, T('Open it'));
      return;
    }
    send(patch, cons);
  }
  function send(patch, cons) {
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
