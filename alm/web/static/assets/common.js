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
      d += '<div class="sec-title">' + T('Timeline') + '</div><div class="feed" id="tlmini">' + ((a.timeline || []).map(eventItem).join('') || '<span class="muted">' + T('No events.') + '</span>') + '</div>' +
        cliBlock(['alm alert show ' + a.id, 'alm silence add --rule ' + a.rule + ' --for 1h', 'alm alert reset ' + a.id + ' --yes']);
      var dr = document.querySelector('.drawer [data-pane=details]'); dr.innerHTML = d; hydrate(dr);
      timelineMini(document.getElementById('tlmini'), a.id);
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

/* ---------------- the timeline of one alert (drawer summary + full window) ---------------- */
(function () {
  'use strict';
  var COLORS = { critical: 'var(--crit)', error: '#f0611a', warning: '#f79009', info: 'var(--primary)', ok: 'var(--ok)', pending: 'var(--muted)', nodata: 'var(--muted)' };
  var color = function (s) { return COLORS[s] || COLORS.info; };
  var CANCEL = { try_cancel: 1, recover_cancel: 1 };

  /* name and colour of the level a step is about; a candidate level is known by its band key only */
  function levelOf(d, s) {
    if (s.kind === 'try' || s.kind === 'try_cancel') {
      if (d.kind === 'state') return { text: d.states[s.band] || s.band, sev: s.sev };
      var hit = d.levels.filter(function (l) { return l.value === Number(s.band); })[0];
      return { text: hit ? hit.sev : s.band, sev: hit ? hit.sev : s.sev };
    }
    return { text: d.kind === 'state' && d.states[s.band] ? d.states[s.band] : (s.sev || 'alert'), sev: s.sev };
  }
  function val(d, v) {
    if (v === null || v === undefined) return '\u2014';
    if (d.kind === 'state') return d.states[String(v)] || fmtVal(v);
    return fmtVal(v) + (d.unit || '');
  }
  /* "warning > 75 → warning > 85": only the thresholds that differ, plus the other parts of the rule that were edited */
  function changeText(d, c) {
    if (!c) return '';
    var list = function (side) { return (side.levels || []).map(function (l) { return l[1] + ' ' + side.when + ' ' + fmtVal(l[0]) + (d.unit || ''); }); };
    var a = list(c.old), b = list(c.new), parts = [];
    var gone = a.filter(function (x) { return b.indexOf(x) < 0; }), added = b.filter(function (x) { return a.indexOf(x) < 0; });
    if (gone.length || added.length) parts.push((gone.join(', ') || '—') + ' → ' + (added.join(', ') || '—'));
    if (c.fields.indexOf('for') >= 0) parts.push('for ' + (c.old['for'] || '0') + ' → ' + (c['new']['for'] || '0'));
    if (c.fields.indexOf('hysteresis') >= 0) parts.push('hysteresis ' + c.old.hysteresis + ' → ' + c['new'].hysteresis);
    if (c.fields.indexOf('query') >= 0) parts.push(T('query changed'));
    if (c.fields.indexOf('states') >= 0 || c.fields.indexOf('bad') >= 0) parts.push(T('states changed'));
    return parts.join(' · ');
  }
  function what(d, s) {
    var l = levelOf(d, s).text;
    if (s.kind === 'rule') return T('Rule edited: {c}', { c: changeText(d, s.change) });
    if (s.by_rule) return s.kind === 'resolved' ? T('Resolved because the threshold was changed') : T('Changed to {l} because the threshold was changed', { l: l });
    return { start: T('First bad value, waiting for confirmation'), fired: T('Firing: {l}', { l: l }), try: T('Moving to {l}: checking', { l: l }),
      try_cancel: T('Back before enough checks: {l} cancelled', { l: l }), level: T('Changed to {l}', { l: l }), recovering: T('Back to normal: checking'),
      recover_cancel: T('Bad again before enough checks: not resolved'), resolved: T('Resolved'), nodata: T('No data'), back: T('Data is back'),
      notice: T('Message sent again') }[s.kind] || s.kind;
  }
  function checks(s) {
    if (!s.need) return CANCEL[s.kind] ? num(s.n) : '';
    if (CANCEL[s.kind]) return T('stopped at {n}/{m}', { n: s.n, m: s.need });
    if (s.kind === 'start' || s.kind === 'try' || s.kind === 'recovering') return '1/' + s.need;
    if (s.kind === 'fired' || s.kind === 'level' || s.kind === 'resolved' || s.kind === 'nodata') return s.need + '/' + s.need;
    return '';
  }
  function message(s) {
    if (s.msg) return '<span class="tl-pill sent">' + T('sent') + '</span>';
    if (CANCEL[s.kind]) return '<span class="tl-pill cancel">' + T('ignored') + '</span>';
    if (s.kind === 'fired' || s.kind === 'level' || s.kind === 'resolved' || s.kind === 'nodata') return '<span class="tl-pill">' + T('not sent') + '</span>';
    return '';
  }
  function mark(s) { return s.msg ? 'sent' : CANCEL[s.kind] ? 'cancel' : 'quiet'; }
  function stepColor(d, s) { return s.kind === 'rule' ? color('info') : s.kind === 'resolved' ||s.kind === 'recover_cancel' ? color('ok') : s.kind === 'nodata' ? color('nodata') : s.kind === 'start' ? color('pending') : color(levelOf(d, s).sev); }
  var shown = function (d) { return d.steps.filter(function (s) { return s.kind !== 'try' && s.kind !== 'recovering' && s.kind !== 'start' && s.kind !== 'back'; }); };

  /* drawer: the last few steps */
  window.timelineMini = function (box, id) {
    API.get('/api/alerts/' + API.enc(id) + '/timeline', null, { quiet: true }).then(function (d) {
      var list = shown(d).slice(-6);
      if (!list.length) return;
      box.innerHTML = list.map(function (s) {
        return '<div class="tl-line"><i class="tl-dot ' + mark(s) + '" style="--c:' + stepColor(d, s) + '"></i><time>' + esc(fmtTs(s.ts, true)) + '</time><span>' + esc(what(d, s)) + '</span><b>' + esc(val(d, s.value)) + '</b></div>';
      }).join('') + '<button class="btn sm primary" type="button" id="tlfull" style="margin-top:10px">' + icon('zap') + ' ' + T('Full timeline') + '</button>';
      hydrate(box);
      box.querySelector('#tlfull').onclick = function () { openTimeline(id); };
    }, function () { /* no timeline: the event list stays */ });
  };

  function flow(d) {
    var nodes = [];
    var node = function (label, sub, c, cls) { nodes.push('<div class="tl-node ' + (cls || '') + '" style="--c:' + c + '"><b>' + esc(label) + '</b><small>' + esc(sub) + '</small></div>'); };
    var at = function (s) { return fmtTs(s.ts, true) + ' \u00b7 ' + val(d, s.value); };
    d.steps.forEach(function (s, i) {
      if (s.kind === 'start') node(T('Pending'), at(s), color('pending'));
      else if (s.kind === 'fired' || s.kind === 'level') node(levelOf(d, s).text, at(s), stepColor(d, s));
      else if (s.kind === 'try_cancel') node(levelOf(d, s).text + ' ?', fmtTs(s.ts, true) + ' \u00b7 ' + checks(s), stepColor(d, s), 'no');
      else if (s.kind === 'recover_cancel') node(T('OK') + ' ?', fmtTs(s.ts, true) + ' \u00b7 ' + checks(s), color('ok'), 'no');
      else if (s.kind === 'nodata') node(T('No data'), at(s), color('nodata'));
      else if (s.kind === 'rule') node(T('Rule edited'), fmtTs(s.ts, true) + ' · ' + changeText(d, s.change), color('info'), 'edit');
      else if (s.kind === 'resolved') node(T('Resolved'), at(s), color('ok'));
      else if (d.open && i === d.steps.length - 1 && (s.kind === 'try' || s.kind === 'recovering'))
        node((s.kind === 'try' ? levelOf(d, s).text : T('OK')) + ' \u2026', T('checking now'), s.kind === 'try' ? stepColor(d, s) : color('ok'), 'no');
    });
    return '<div class="tl-flow">' + nodes.join('<span class="muted">\u2192</span>') + '</div>';
  }

  function chart(d, v) {
    var pts = v.points.length ? v.points : d.steps.filter(function (s) { return s.value !== null; }).map(function (s) { return [s.ts, s.value]; });
    if (!pts.length) return '<div class="muted">' + T('No values to draw.') + '</div>';
    var marks = d.steps.filter(function (s) { return s.value !== null && (s.kind === 'fired' || s.kind === 'level' || s.kind === 'resolved' || s.msg || CANCEL[s.kind]); });
    var edits = d.steps.filter(function (s) { return s.kind === 'rule' && s.change; });
    var moved = edits.filter(function (s) { return s.change.old.levels.length && s.change['new'].levels.length; });
    var asLevels = function (side) { return side.levels.map(function (l) { return { value: l[0], sev: l[1] }; }); };
    var now = moved.length ? asLevels(moved[moved.length - 1].change['new']) : d.levels;      /* labelled on the right */
    var xs = pts.map(function (p) { return p[0]; }).concat(marks.map(function (s) { return s.ts; }), edits.map(function (s) { return s.ts; }));
    var ys = pts.map(function (p) { return p[1]; }).concat(marks.map(function (s) { return s.value; }), now.map(function (l) { return l.value; }));
    moved.forEach(function (s) { ys = ys.concat(asLevels(s.change.old).map(function (l) { return l.value; })); });
    var x0 = Math.min.apply(null, xs), x1 = Math.max.apply(null, xs), y0 = Math.min.apply(null, ys), y1 = Math.max.apply(null, ys);
    if (x1 <= x0) x1 = x0 + 60;
    var pad = (y1 - y0) * 0.1 || 1; y0 -= pad; y1 += pad;
    var X = function (t) { return 80 + (t - x0) / (x1 - x0) * 760; }, Y = function (n) { return 260 - (n - y0) / (y1 - y0) * 240; };
    var s = '';
    var prev = -99;                                   /* labels sit right of the plot, pushed apart when levels are close */
    var line = function (l, from, to) { return '<line x1="' + from + '" x2="' + to + '" y1="' + Y(l.value) + '" y2="' + Y(l.value) + '" stroke="' + color(l.sev) + '" stroke-dasharray="5 5" opacity=".6"/>'; };
    var since = 70;
    moved.forEach(function (m) {                      /* the thresholds in force before each edit */
      var low = 999;                                  /* bottom-up, so close levels do not print over each other */
      asLevels(m.change.old).sort(function (a, b) { return a.value - b.value; }).forEach(function (l) {
        low = Math.min(Y(l.value) - 5, low - 13);
        s += line(l, since, X(m.ts)) + '<text x="' + (since + 6) + '" y="' + low + '">' + esc(l.sev + ' ' + fmtVal(l.value)) + '</text>';
      });
      since = X(m.ts);
    });
    now.slice().sort(function (a, b) { return b.value - a.value; }).forEach(function (l) {
      var ly = Math.max(Y(l.value) + 4, prev + 13); prev = ly;
      s += line(l, since, 850) + '<text x="858" y="' + ly + '">' + esc(l.sev + ' ' + fmtVal(l.value)) + '</text>';
    });
    edits.forEach(function (m) {
      var x = X(m.ts), left = x > 700;
      s += '<line x1="' + x + '" x2="' + x + '" y1="14" y2="262" stroke="var(--text)" stroke-width="1.4" stroke-dasharray="2 4"/>' +
        '<text x="' + (left ? x - 6 : x + 6) + '" y="12" text-anchor="' + (left ? 'end' : 'start') + '">' + esc(T('Rule edited')) + '<title>' + esc(changeText(d, m.change)) + '</title></text>';
    });
    var long = x1 - x0 > 86400, short = x1 - x0 < 600;
    for (var i = 0; i <= 6; i++) {
      var t = x0 + (x1 - x0) * i / 6, f = fmtTs(t);
      s += '<text x="' + X(t) + '" y="284" text-anchor="middle">' + esc(long ? f.slice(5, 16) : short ? f.slice(11, 19) : f.slice(11, 16)) + '</text>';
    }
    for (var j = 0; j <= 4; j++) { var n = y0 + (y1 - y0) * j / 4; s += '<text x="62" y="' + (Y(n) + 4) + '" text-anchor="end">' + esc(String(Math.round(n * 100) / 100)) + '</text>'; }
    s += '<polyline fill="none" stroke="var(--primary)" stroke-width="2.2" points="' + pts.map(function (p) { return X(p[0]) + ',' + Y(p[1]); }).join(' ') + '"/>';
    marks.forEach(function (m) {
      var c = stepColor(d, m), k = mark(m);
      s += '<circle cx="' + X(m.ts) + '" cy="' + Y(m.value) + '" r="6.5" stroke="' + c + '" stroke-width="3" fill="' + (k === 'sent' ? c : 'var(--card)') + '"' + (k === 'cancel' ? ' stroke-dasharray="3 2"' : '') + '><title>' + esc(fmtTs(m.ts) + ' \u00b7 ' + val(d, m.value) + ' \u00b7 ' + what(d, m)) + '</title></circle>';
    });
    return '<div class="tl-chart"><svg viewBox="0 0 940 292" role="img" aria-label="' + esc(T('Value over time')) + '">' + s + '</svg></div>' +
      '<div class="tl-legend"><span><i class="tl-dot sent"></i>' + T('confirmed and sent') + '</span><span><i class="tl-dot quiet"></i>' + T('confirmed, not sent') + '</span><span><i class="tl-dot cancel"></i>' + T('not enough checks, ignored') + '</span></div>' +
      (v.points.length ? '' : '<div class="muted" style="font-size:12px;margin-top:6px">' + T('Prometheus gave no values for this series: the line joins the recorded steps only.') + (v.error ? ' (' + esc(v.error) + ')' : '') + '</div>');
  }

  window.openTimeline = function (id, episode) {
    var params = episode ? { episode: episode } : null;
    API.get('/api/alerts/' + API.enc(id) + '/timeline', params).then(function (d) {
      closeAll();
      var labs = Object.keys(d.labels || {}).filter(function (k) { return /^(instance|host|hostname|device|osd|pool|name)$/.test(k); }).map(function (k) { return d.labels[k]; }).join(' \u00b7 ');
      var first = d.steps[0], dur = (d.ended || d.now) - d.episode;
      var peak = null; if (d.kind === 'levels') d.steps.forEach(function (s) { if (s.value === null) return; var low = d.when.charAt(0) === '<'; if (peak === null || (low ? s.value < peak : s.value > peak)) peak = s.value; });
      var kpi = function (label, value) { return '<div><span class="muted">' + label + '</span><b>' + esc(value) + '</b></div>'; };
      var rows = d.steps.slice().reverse();
      var why = '', edit = null;
      d.steps.forEach(function (s) {
        if (s.kind === 'rule') edit = s;
        else if (s.by_rule && edit) {
          var info = { c: esc(changeText(d, edit.change)), t: esc(fmtTs(edit.ts)), v: esc(val(d, s.value)) };
          why = s.kind === 'resolved' ? T('Resolved at {v} because the rule was edited at {t} ({c}), not because the value fell under the old threshold.', info)
            : T('The level changed at {v} because the rule was edited at {t} ({c}).', info);
        }
      });
      var m = openModal('<div class="row" style="margin-bottom:6px"><h3 class="grow">' + esc(d.rule) + (labs ? ' \u00b7 ' + esc(labs) : '') + '</h3>' +
        (d.need ? '<a class="btn sm" style="margin-right:8px" href="rules.html?edit=' + API.enc(d.rule) + '">' + icon('rule') + ' ' + T('Open rule') + '</a>' : '') + '<button class="iconbtn" style="width:34px;height:34px" data-x aria-label="' + esc(T('Close')) + '">' + icon('x') + '</button></div>' +
        '<div class="muted">' + T('Group') + ' ' + esc(d.group) + (d.for_s ? ' \u00b7 every ' + esc(fmtDur(d.every_s)) + ' \u00b7 for ' + esc(fmtDur(d.for_s)) : '') + '</div>' +
        (d.episodes.length > 1 ? '<div style="margin-top:10px"><select class="select" id="tlep" aria-label="' + esc(T('Episode')) + '">' + d.episodes.map(function (e) { return '<option value="' + e + '"' + (Math.abs(e - d.episode) < 0.001 ? ' selected' : '') + '>' + T('Episode from {t}', { t: esc(fmtTs(e)) }) + '</option>'; }).join('') + '</select></div>' : '') +
        '<div class="tl-kpis">' + kpi(T('Started'), fmtTs(d.episode) + (first ? ' \u00b7 ' + val(d, first.value) : '')) + (peak !== null ? kpi(T('Worst'), val(d, peak)) : '') +
        kpi(d.open ? T('Now') : T('Ended'), d.open ? val(d, d.value) + ' \u00b7 ' + (d.severity || d.state) : fmtTs(d.ended)) + kpi(T('Lasted'), fmtDur(Math.max(0, Math.round(dur)))) + kpi(T('Messages sent'), num(d.sent)) + '</div>' +
        (why ? '<div class="banner" style="margin-top:12px">' + icon('alert') + '<div>' + why + '</div></div>' : '') +
        (d.full ? '' : '<div class="banner" style="margin-top:12px">' + icon('alert') + '<div>' + T('This alert began before step recording: only confirmed changes are shown for that part.') + '</div></div>') +
        '<div class="sec-title">' + T('Flow') + '</div>' + (d.steps.length ? flow(d) : '<span class="muted">' + T('No events.') + '</span>') +
        '<div class="sec-title">' + T('Value over time') + '</div><div id="tlchart">' + skeleton(3, 1) + '</div>' +
        '<div class="sec-title">' + T('Step by step') + '</div><div class="tablewrap">' + table([T('Time'), T('Value'), T('What happened'), T('Checks'), T('Message')], rows.map(function (s) {
          return { s: CANCEL[s.kind] ? 'opacity:.65' : '', c: ['<span class="mono">' + esc(fmtTs(s.ts, d.ended - d.episode < 86400 || d.now - d.episode < 86400)) + '</span>', '<b>' + esc(val(d, s.value)) + '</b>', esc(what(d, s)), esc(checks(s)), message(s)] };
        })) + '</div>', true);
      m.querySelector('[data-x]').onclick = closeAll;
      var sel = m.querySelector('#tlep'); if (sel) sel.onchange = function () { openTimeline(id, sel.value); };
      var box = m.querySelector('#tlchart');
      var draw = function (v) { if (box.isConnected) box.innerHTML = chart(d, v); };
      API.get('/api/alerts/' + API.enc(id) + '/values', params, { quiet: true }).then(draw, function (err) {
        var why = (err && err.message) || '';
        draw({ points: [], error: why });
      });
    }, function () { /* toasted */ });
  };
})();
