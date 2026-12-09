(function () {
  'use strict';
  var RULES = [], NOTIFY = null;
  var ruleOpts = function () { return RULES.map(function (r) { return '<option value="' + esc(r.id) + '">' + esc(r.id + ' — ' + r.title) + '</option>'; }).join(''); };
  var defVals = function (kind) { return kind === 'levels' ? '10, 85x4, 60, -x4, 10x4' : '1, 0x6, -x4, 1x4'; };
  var kindOf = function (id) { var r = RULES.filter(function (x) { return x.id === id; })[0]; return r ? r.kind : 'levels'; };
  var $ = function (id) { return document.getElementById(id); };

  function holdSpec(rows) {                                 // parent simulation rows -> hold spec for the child
    var parts = [];
    rows.forEach(function (r) {
      var s = String(r.state).toLowerCase(), h = (s.indexOf('firing') >= 0 || s.indexOf('recover') === 0 || s.indexOf('absent') === 0) ? 'inhibited' : s.indexOf('pending') === 0 ? 'parent_pending' : '';
      if (h) parts.push(r.loop + ':' + h);
    });
    return parts.join(',');
  }

  ALM.start({ page: 'testlab', title: T('Test lab'), sub: T('Try rules and notifications without Prometheus and without waiting'), doc: T('doc.testlab'), init: function () {
    var c = $('content'), admin = isAdmin();
    c.innerHTML = (admin ? '' : '<div class="banner info" style="margin-bottom:16px">' + icon('lock') + '<div>' + T('Viewers can read the lab but not run it: ask an administrator.') + '</div></div>') +
      '<div class="grid" style="gap:20px">' +
      '<div class="card"><div class="card-head"><h3>' + T('Rule simulation') + '</h3></div><div class="row" style="flex-wrap:wrap;margin-bottom:10px"><select class="select" id="sr"></select><input id="sv" class="mono grow" style="height:38px;border:1px solid var(--line);border-radius:10px;padding:0 10px;background:var(--card);min-width:220px"><input id="si" class="mono" style="width:80px;height:38px;border:1px solid var(--line);border-radius:10px;padding:0 10px;background:var(--card)" value="30" aria-label="' + esc(T('Interval (s)')) + '"><button class="btn primary" id="sgo"' + (admin ? '' : ' disabled') + '>' + icon('zap') + ' ' + T('Run') + '</button></div>' +
      '<div class="muted" style="font-size:12px;margin-bottom:10px">' + T('Numbers, <span class="mono">NxK</span> = repeat K times, <span class="mono">-</span> = series missing, <span class="mono">DOWN</span> = datasource down.') + '</div><div id="sout"></div></div>' +
      '<div class="card"><div class="card-head"><h3>' + T('Scenario: parent → child') + '</h3></div><div class="banner info" style="margin-bottom:12px">' + icon('eye') + '<div>' + T('While the parent is pending or firing, the child rule is held (depends_on). Pick two rules and give each its values.') + '</div></div>' +
      '<div class="formgrid"><div class="field" style="grid-column:span 2"><label for="pr">' + T('Parent rule') + '</label><select id="pr"></select></div><div class="field" style="grid-column:span 2"><label for="cr">' + T('Child rule') + '</label><select id="cr"></select></div>' +
      '<div class="field" style="grid-column:span 2"><label for="pv">' + T('Parent values') + '</label><input id="pv" type="text" class="mono"></div><div class="field" style="grid-column:span 2"><label for="cv">' + T('Child values') + '</label><input id="cv" type="text" class="mono"></div></div>' +
      '<div class="row" style="margin:12px 0"><button class="btn primary" id="ago"' + (admin ? '' : ' disabled') + '>' + icon('zap') + ' ' + T('Run scenario') + '</button></div><div id="aout"></div></div>' +
      '<div class="card"><div class="card-head"><h3>' + T('Send a [TEST] message') + '</h3></div><div class="banner" style="margin-bottom:12px">' + icon('alert') + '<div>' + T('The message is really delivered to the chosen receiver or group.') + '</div></div>' +
      '<div class="row" style="flex-wrap:wrap"><select class="select" id="tr"></select><input id="tt" type="text" class="grow" style="height:38px;border:1px solid var(--line);border-radius:10px;padding:0 10px;background:var(--card);min-width:220px" placeholder="' + esc(T('default test text')) + '"><button class="btn primary" id="tgo"' + (admin ? '' : ' disabled') + '>' + icon('send') + ' ' + T('Send test') + '</button></div><div id="tout" style="margin-top:12px"></div></div></div>';
    hydrate(c);
    Promise.all([API.get('/api/rules'), API.get('/api/notify')]).then(function (r) {
      RULES = r[0]; NOTIFY = r[1];
      ['sr', 'pr', 'cr'].forEach(function (id) { $(id).innerHTML = ruleOpts(); });
      if (RULES.length > 1) $('cr').selectedIndex = 1;
      $('sv').value = defVals(kindOf($('sr').value)); $('pv').value = defVals(kindOf($('pr').value)); $('cv').value = defVals(kindOf($('cr').value));
      $('tr').innerHTML = Object.keys(NOTIFY.groups).concat(Object.keys(NOTIFY.receivers)).map(function (n) { return '<option>' + esc(n) + '</option>'; }).join('');
    });
    $('sr').onchange = function () { $('sv').value = defVals(kindOf($('sr').value)); };
    $('pr').onchange = function () { $('pv').value = defVals(kindOf($('pr').value)); };
    $('cr').onchange = function () { $('cv').value = defVals(kindOf($('cr').value)); };
    $('sgo').onclick = function () {
      reload('#sout', function () { return API.post('/api/rules/simulate', { rule: $('sr').value, values: $('sv').value, interval: Number($('si').value) || 30 }).then(simTable); });
    };
    $('ago').onclick = function () {
      reload('#aout', function () {
        return API.post('/api/rules/simulate', { rule: $('pr').value, values: $('pv').value, interval: 30 }).then(function (p) {
          var hold = holdSpec(p.rows);
          return API.post('/api/rules/simulate', { rule: $('cr').value, values: $('cv').value, interval: 30, hold: hold || null }).then(function (ch) {
            return '<div class="sec-title">' + T('Parent: {r}', { r: esc($('pr').value) }) + '</div>' + simTable(p) + '<div class="sec-title" style="margin-top:16px">' + T('Child: {r}', { r: esc($('cr').value) }) + (hold ? '' : ' <span class="muted">(' + T('parent never active') + ')</span>') + '</div>' + simTable(ch);
          });
        });
      });
    };
    $('tgo').onclick = function () {
      var name = $('tr').value; if (!name) return;
      confirmBox(T('Send test to {n}?', { n: name }), T('A message is really sent.'), function () {
        API.post('/api/notify/test', { name: name, text: $('tt').value || null }).then(function (res) {
          $('tout').innerHTML = table([T('Receiver'), T('Result'), T('Detail')], res.map(function (x) { return { c: ['<b>' + esc(x[0]) + '</b>', x[1] ? badge('ok', 'OK') : badge('critical', T('Failed')), esc(x[2])] }; }));
        });
      }, T('Send test'), true);
    };
  } });
})();
