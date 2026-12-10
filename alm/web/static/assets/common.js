/* Helpers shared by several pages: label chips, alert table, alert drawer, silence form. */
(function () {
  'use strict';
  var RE_SPECIAL = new RegExp('[.*+?^' + '$' + '{}()|\\[\\]\\\\]', 'g');
  window.reEsc = function (s) { return String(s).replace(RE_SPECIAL, '\\$&'); };
  window.labelsHtml = function (labels, max) {
    var ks = Object.keys(labels || {}).filter(function (k) { return k !== '__name__'; }); max = max || 3;
    var out = ks.slice(0, max).map(function (k) { return '<span class="pill">' + esc(k + '=' + labels[k]) + '</span>'; }).join('');
    return '<div class="kvl">' + out + (ks.length > max ? '<span class="pill">+' + num(ks.length - max) + '</span>' : '') + '</div>';
  };
  window.matchToText = function (m) {
    if (m && typeof m === 'object') return Object.keys(m).map(function (k) { return k + '=' + m[k]; }).join(', ');
    return String(m == null ? '' : m);
  };
  window.textToMatch = function (t) {
    var out = {}; String(t || '').split(/,\s*(?=[A-Za-z_]\w*=)/).forEach(function (p) {          /* a comma inside a value (a,b / {1,3}) does not start a new pair */ var i = p.indexOf('='); if (i > 0) out[p.slice(0, i).trim()] = p.slice(i + 1).trim(); });
    return out;
  };
  window.alertsTable = function (items) {
    if (!items.length) return '<div class="empty"><div class="big">🎉</div>' + T('No alerts match this filter.') + '</div>';
    return table([T('Severity'), T('Rule'), T('Group'), T('Series'), [T('Value'), 'num'], T('Since'), T('Receivers')], items.map(function (a) {
      return { a: 'data-id="' + esc(a.id) + '"', c: [alertBadge(a), '<b>' + esc(a.rule) + '</b>', esc(a.group), labelsHtml(a.labels, 2),
        '<b>' + esc(fmtVal(a.value)) + '</b>', '<span class="muted">' + esc(fmtTs(a.since)) + '</span>',
        (a.receivers || []).map(function (r) { return '<span class="pill">' + esc(r) + '</span>'; }).join(' ') || '<span class="muted">—</span>'] };
    }));
  };
  window.silenceAlertQuick = function (a, secs) {
    var match = {}; Object.keys(a.labels || {}).forEach(function (k) { if (k !== '__name__') match[k] = reEsc(a.labels[k]); });
    return API.post('/api/alerts/silence', { rule: reEsc(a.rule), match: match, until: Math.round(Date.now() / 1000 + secs), reason: 'silenced from the console' });
  };
  /* real [TEST] message of one tracked series (its labels, value, group); read only: no state, outbox or history changes */
  /* the rule's query narrowed to this one alert: copy it into Grafana, or run it here once on the alert's datasource group */
  window.alertQuery = function (a) {
    API.post('/api/alerts/' + API.enc(a.id) + '/query', {}, { quiet: true }).then(function (r) {
      var m = openModal('<div class="row" style="margin-bottom:10px"><h3 class="grow">' + esc(T('Query of this alert')) + '</h3><button class="iconbtn" style="width:34px;height:34px" data-x aria-label="' + esc(T('Close')) + '">' + icon('x') + '</button></div>' +
        '<div class="muted" style="font-size:13px;margin-bottom:8px">' + T('The rule’s query with every label of this alert added. Run it on the Prometheus of group <b>{g}</b> (in Grafana pick the datasource of that group).', { g: esc(r.group) }) + '</div>' +
        '<div class="code mono" style="white-space:pre-wrap;word-break:break-all">' + esc(r.query) + '</div>' +
        '<div class="row" style="margin-top:12px;gap:8px"><button class="btn sm" data-cp>' + icon('copy') + ' ' + T('Copy') + '</button><button class="btn primary sm" data-run>' + icon('zap') + ' ' + T('Run now') + '</button></div><div id="aqout" style="margin-top:12px"></div>');
      m.querySelectorAll('[data-x]').forEach(function (b) { b.onclick = closeAll; });
      m.querySelector('[data-cp]').onclick = function () {
        var ok = function () { toast(T('Copied')); }, fb = function () {
          var t = document.createElement('textarea'); t.value = r.query; t.style.position = 'fixed'; t.style.opacity = '0'; document.body.appendChild(t); t.select();
          var good = false; try { good = document.execCommand('copy'); } catch (e) { good = false; } t.remove(); if (good) ok(); else toast(T('Copy failed: select the query and copy it by hand'), 'err');
        };
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(r.query).then(ok, fb); else fb();
      };
      m.querySelector('[data-run]').onclick = function () {
        var o = document.getElementById('aqout'); o.innerHTML = '<span class="muted">…</span>';
        API.post('/api/alerts/' + API.enc(a.id) + '/query', { run: true }, { quiet: true }).then(function (x) {
          o.innerHTML = '<div class="hint" style="margin-bottom:6px">' + esc(x.error ? '✘ ' + x.error : T('{n} series · {ms} ms via {e}', { n: num(x.series_count), ms: num(x.took_ms), e: x.endpoint })) + '</div>' +
            (x.series && x.series.length ? table([[T('Value'), 'num'], T('Labels')], x.series.map(function (s) { return { c: ['<b>' + esc(s.value) + '</b>', labelsHtml(s.labels, 12)] }; })) : (x.error ? '' : '<div class="muted">' + T('No series: the alert may have recovered, or a label comes from label_join / label_replace.') + '</div>'));
        }, function (e) { o.innerHTML = '<span class="muted">✘ ' + esc((e && e.message) || e) + '</span>'; });
      };
    }, function (e) { toast((e && e.message) || String(e), 'err'); });
  };
  window.alertSendTest = function (a) {
    var url = '/api/alerts/' + API.enc(a.id) + '/send-test', pseq = 0;
    Promise.all([API.get('/api/notify', null, { quiet: true }), API.post(url, { preview: true }, { quiet: true })]).then(function (res) {
      var n = res[0], pv = res[1], tgt = Object.keys(n.groups).concat(Object.keys(n.receivers)).map(function (x) { return [x, x]; });
      var dflt = tgt.some(function (o) { return o[0] === pv.default_target; }) ? pv.default_target : (tgt[0] || [''])[0];
      var show = function (m, v) {
        var o = m.querySelector('#stp'); if (!o) return; var my = ++pseq;
        API.post(url, { preview: true, kind: v.kind }, { quiet: true }).then(function (r) { if (my === pseq) o.textContent = r.text; }, function (e) { if (my === pseq) o.textContent = e.message || String(e); });
      };
      formModal({ title: T('Send a test of this alert') + ' · ' + a.rule, okLabel: T('Send now'),
        banner: T('Sends the real message of this series (its labels, value and group) to the chosen Telegram target right now, marked [TEST]. Nothing is stored: the alert state, history and outbox stay unchanged. It is delivered even if “Send messages” is off.'),
        values: { target: dflt, kind: 'alert' },
        fields: [{ k: 'target', label: T('Send to'), type: 'select', options: tgt.length ? tgt : [['', '—']], span: 2 }, { k: 'kind', label: T('Message type'), type: 'select', options: [['alert', T('Alert')], ['resolved', T('Resolved (shows Duration)')]], span: 2 }],
        extra: function () {
          return '<div class="sec-title" style="margin-top:14px">' + T('Message preview') + '</div><pre class="code" id="stp" style="white-space:pre-wrap">' + esc(pv.text) + '</pre>' +
            (pv.source === 'live' ? '<div class="hint" style="margin-top:8px">' + T('Labels and value come from a live query of this series, like a real alert.') + '</div>' :
              '<div class="banner" style="margin-top:10px">' + icon('alert') + '<div>' + T('This series could not be matched in a live query (Prometheus unreachable, or the series is gone), so the labels and value stored in the database are used. They may be outdated.') + '</div></div>');
        },
        live: function (m, v) { if (v.kind !== show.last) { var first = show.last === undefined; show.last = v.kind; if (!first) show(m, v); } },
        onSave: function (v) {
          return API.post(url, { target: v.target, kind: v.kind }, { quiet: true }).then(function (r) {
            var bad = r.results.filter(function (x) { return !x.ok; });
            closeAll();
            if (bad.length) toast(T('Not sent: {d}', { d: bad.map(function (x) { return x.receiver + ' — ' + x.detail; }).join('; ') }), 'err');
            else toast(T('Test alert sent to {n}', { n: r.results.map(function (x) { return x.receiver; }).join(', ') }));
          }, function (e) { toast(e.message || String(e), 'err'); });
        } });
    }, function (e) { toast(e.message || String(e), 'err'); });
  };
  /* acknowledge alerts (ids = alert ids): a display mark, the engine keeps sending as before; `done` runs after success */
  window.ackForm = function (ids, done) {
    formModal({ title: T('Acknowledge {n} alert(s)', { n: ids.length }), values: { until: '', reason: '' },
      banner: T('Marks them as known: they leave the Alerts and Firing lists (see Acknowledged) until they recover or the time you choose. Sending is not changed; use Silence to stop messages.'),
      fields: [{ k: 'until', label: T('Until'), nohelp: true, type: 'select', options: [['', T('Until it recovers')], ['+1h', T('1 hour')], ['+24h', T('24 hours')], ['+168h', T('7 days')]] },
        { k: 'reason', label: T('Reason'), nohelp: true, req: true, span: 4, hint: T('Shown to everyone who sees this alert.') }],
      okLabel: T('Acknowledge'), onSave: function (v) {
        var body = { reason: v.reason }; if (v.until) body.until = v.until;
        var req = ids.length === 1 ? API.post('/api/alerts/' + API.enc(ids[0]) + '/ack', body) : API.post('/api/alerts/ack', Object.assign({ ids: ids }, body));
        return act(req, T('Acknowledged'), function (r) {
          closeAll(); if (r && r.failed && r.failed.length) toast(T('{n} could not be acknowledged', { n: num(r.failed.length) }), 'err');
          document.dispatchEvent(new CustomEvent('alm:alerts-changed')); if (done) done();
        });
      } });
  };
  window.openAlert = function (id) {
    if (window.bellSeen) window.bellSeen(id);
    openDrawer({ title: T('Alert'), details: skeleton(6, 1) });
    API.get('/api/alerts/' + API.enc(id)).then(function (a) {
      var d = '<div>' + alertBadge(a) + '</div><dl class="kv"><dt>' + T('Rule') + '</dt><dd>' + esc(a.rule) + '</dd><dt>' + T('Group') + '</dt><dd>' + esc(a.group) + '</dd><dt>' + T('Labels') + '</dt><dd>' + labelsHtml(a.labels, 12) +
        '</dd><dt>' + T('Value') + '</dt><dd><b>' + esc(fmtVal(a.value)) + '</b></dd><dt>' + T('State') + '</dt><dd>' + esc(a.state) + (a.band != null ? ' · ' + esc(a.band) : '') + '</dd><dt>' + T('Since') + '</dt><dd>' + esc(fmtTs(a.since)) +
        '</dd><dt>' + T('Notified') + '</dt><dd>' + esc(fmtTs(a.notified_at)) + '</dd><dt>' + T('Receivers') + '</dt><dd>' + esc((a.receivers || []).join(', ') || '—') + '</dd>' +
        (a.held_by ? '<dt>' + T('Held by') + '</dt><dd>' + esc(a.held_by) + '</dd>' : '') +
        (a.ack ? '<dt>' + T('Acknowledged') + '</dt><dd>' + esc(a.ack.by) + ' · ' + esc(fmtTs(a.ack.ts)) + (a.ack.until ? ' · ' + T('until {t}', { t: esc(fmtTs(a.ack.until)) }) : '') + '<div class="muted">' + esc(a.ack.reason) + '</div></dd>' : '') + '</dl>';
      if (isAdmin()) d += '<div class="sec-title">' + T('Actions') + '</div><div class="row" style="flex-wrap:wrap"><button class="btn sm" id="dsil">' + icon('mute') + ' ' + T('Silence 1h') + '</button><button class="btn sm" id="dack">' + icon('check') + ' ' + (a.ack ? T('Remove acknowledgement') : T('Acknowledge…')) + '</button><button class="btn sm" id="dtest">' + icon('send') + ' ' + T('Send test') + '</button><button class="btn sm" id="dquery">' + icon('zap') + ' ' + T('Show query') + '</button><button class="btn sm" id="dreset" style="color:var(--crit)">' + icon('refresh') + ' ' + T('Reset alert') + '</button><a class="btn sm" href="rules.html?edit=' + API.enc(a.rule) + '">' + icon('rule') + ' ' + T('Open rule') + '</a></div>';
      d += '<div class="sec-title">' + T('Timeline') + '</div><div class="feed">' + ((a.timeline || []).map(eventItem).join('') || '<span class="muted">' + T('No events.') + '</span>') + '</div>' +
        cliBlock(['alm alert show ' + a.id, 'alm silence add --rule ' + a.rule + ' --for 1h', 'alm alert reset ' + a.id + ' --yes']);
      var dr = document.querySelector('.drawer [data-pane=details]'); dr.innerHTML = d; hydrate(dr);
      var b = document.getElementById('dsil');
      if (b) b.onclick = function () { act(silenceAlertQuick(a, 3600), T('Silence created for 1h')); };
      var ab = document.getElementById('dack');
      if (ab) ab.onclick = function () {
        if (a.ack) act(API.del('/api/alerts/' + API.enc(a.id) + '/ack'), T('Acknowledgement removed'), function () { closeAll(); document.dispatchEvent(new CustomEvent('alm:alerts-changed')); });
        else ackForm([a.id], closeAll);
      };
      var tb = document.getElementById('dtest'); if (tb) tb.onclick = function () { alertSendTest(a); };
      var qb = document.getElementById('dquery'); if (qb) qb.onclick = function () { alertQuery(a); };
      var rb = document.getElementById('dreset');
      if (rb) rb.onclick = function () {                       // forget this one alert (keeps the rule): if still bad it alerts again after `for`
        API.post('/api/alerts/' + API.enc(a.id) + '/reset', { dry: true }, { quiet: true }).then(function (pv) {
          var again = pv.will_realert_after ? T('If the metric is still bad it comes back as a <b>new alert</b> and is sent after the rule’s <b>for</b> ({f}): a way to test alerting.', { f: esc(pv.will_realert_after) })
            : T('The rule is missing or disabled, so the alert will not come back.');
          confirmBox(T('Reset this alert?'), T('Its state is forgotten on the engine’s next loop, with <b>no message</b> (no Resolved). The rule and its baseline stay.') + '<div style="margin-top:10px">' + again + '</div>', function () {
            act(API.post('/api/alerts/' + API.enc(a.id) + '/reset', {}), T('Reset queued · the engine applies it on its next loop'), function () {
              closeAll(); document.dispatchEvent(new CustomEvent('alm:alerts-changed'));
            });
          }, T('Reset'));
        }, function (e) { toast(e.message || String(e), 'err'); });
      };
    }, function () { closeAll(); });
  };
  /* create / edit silence form; `done` runs after a successful save */
  window.silenceForm = function (s, done, preset) {
    var ed = !!(s && s.id), v0 = s ? { rule: s.rule, match: matchToText(s.match), until: toLocalInput(s.until), reason: s.reason } :
      Object.assign({ rule: '.*', match: '', until: toLocalInput(Date.now() / 1000 + 7200), reason: '' }, preset || {});
    var seq = 0;
    formModal({ title: ed ? T('Edit silence {id}', { id: s.id }) : T('New silence'), values: v0,
      banner: T('Preview:') + ' <b id="pv">…</b>',
      live: debounce(function (m, v) {
        var el = m.querySelector('#pv'); if (!el) return; var my = ++seq;
        API.post('/api/silences/preview', { rule: v.rule, match: textToMatch(v.match) }, { quiet: true }).then(function (r) { if (my === seq) el.textContent = T('matches {n} series right now', { n: (r && r.matches) || 0 }); }, function () { if (my === seq) el.textContent = '?'; });
      }, 350),
      fields: [{ k: 'rule', label: T('Rule (regex)'), mono: true, req: true, validate: function (v) { try { new RegExp(v || ''); return ''; } catch (e) { return T('not a valid regex'); } }, hint: T('<span class="mono">.*</span> = every rule') },
        { k: 'match', label: T('Labels (label=regex, comma separated)'), mono: true, span: 2, ph: 'hostname=ceph-hcm05-.*, group_name=CEPH-HCM05',
          validate: function (v) { if (!v) return ''; var ps = v.split(/,\s*(?=[A-Za-z_]\w*=)/); if (ps.some(function (p) { return !/^\s*\w+=.+$/.test(p); })) return T('use label=regex'); return ps.some(function (p) { try { new RegExp(p.slice(p.indexOf('=') + 1).trim()); return false; } catch (e) { return true; } }) ? T('not a valid regex') : ''; } },
        { k: 'until', label: T('Until'), nohelp: true, mono: true, req: true, ph: 'YYYY-MM-DD HH:MM', validate: function (v) { var t = parseLocalInput(v); return t === null ? 'YYYY-MM-DD HH:MM' : t < Date.now() / 1000 && !(ed && v === v0.until) ? T('must be in the future') : ''; } },
        { k: 'reason', label: T('Reason'), span: 4, req: true, hint: T('Shown in the log and to whoever sees the muted alert.') }],
      onSave: function (v) {
        var body = { rule: v.rule, match: textToMatch(v.match), reason: v.reason };
        if (!ed || v.until !== v0.until) body.until = parseLocalInput(v.until);       /* an unchanged `until` (forever / already expired) is not resent: the server keeps the stored value */
        return act(ed ? API.put('/api/silences/' + API.enc(s.id), body) : API.post('/api/silences', body), T('Silence saved'), function () { closeAll(); if (done) done(); });
      } });
  };
  window.simTable = function (res) {
    return '<div class="muted" style="margin-bottom:8px">' + T('{l} loops \u00B7 {n} message(s)', { l: num(res.n_loops), n: num(res.n_messages) }) + '</div><div class="tablewrap scroll">' + table([T('Loop'), T('T+'), [T('Value'), 'num'], T('Band'), T('State'), T('Message')], res.rows.map(function (x) {
      return { c: [num(x.loop), '<span class="mono">' + esc(fmtDur(x.t)) + '</span>', x.value == null ? '\u2013' : esc(fmtVal(x.value)), esc(x.band), esc(x.state), x.messages.length ? x.messages.map(function (t) { return '<b>' + esc(t) + '</b>'; }).join('<br>') : '<span class="muted">\u2014</span>'] };
    })) + '</div>';
  };
})();
