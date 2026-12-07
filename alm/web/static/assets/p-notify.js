(function () {
  'use strict';
  var TAB = 'bots', N = null;
  var KIND = { bots: 'bot', receivers: 'receiver', groups: 'group', contacts: 'contact' };
  var used = function (id) { return (N.used_by && N.used_by[id]) || []; };
  /* "N use(s)" is a button (data-act="used"): it opens the list of what references the name; the tooltip shows the names too */
  var usedHtml = function (id) {
    var u = used(id);
    return u.length ? '<button type="button" class="pill" data-act="used" style="cursor:pointer" title="' + esc(u.join(', ')) + '">' + T('{n} use(s)', { n: num(u.length) }) + ' ▸</button>' : '<span class="muted">—</span>';
  };
  var SETTING_NAMES = { datasource_notify: 'Datasource notices go to', healthcheck: 'Health check message', rule_defaults: 'Rule defaults (default notify)' };
  function showUsed(id) {
    var by = { rule: [], setting: [], group: [], receiver: [] };
    used(id).forEach(function (w) { var i = String(w).indexOf(':'), k = String(w).slice(0, i), n = String(w).slice(i + 1); (by[k] || (by[k] = [])).push(n); });
    var block = function (title, items) { return items.length ? '<div class="sec-title" style="margin-top:14px">' + esc(title) + ' · ' + num(items.length) + '</div><div class="row" style="flex-wrap:wrap;gap:6px">' + items.join('') + '</div>' : ''; };
    var html = block(T('Rules'), by.rule.map(function (r) { return '<a class="pill" href="rules.html?edit=' + esc(API.enc(r)) + '">' + esc(r) + '</a>'; })) +
      block(T('Settings'), by.setting.map(function (s) { return '<a class="pill" href="settings.html">' + esc(SETTING_NAMES[s] ? T(SETTING_NAMES[s]) : s) + '</a>'; })) +
      block(T('Groups'), by.group.map(function (g) { return '<span class="pill">' + esc(g) + '</span>'; })) +
      block(T('Receivers'), by.receiver.map(function (r) { return '<span class="pill">' + esc(r) + '</span>'; }));
    var m = openModal('<div class="row" style="margin-bottom:6px"><h3 class="grow">' + esc(T('“{n}” is used by', { n: id })) + '</h3><button class="iconbtn" style="width:34px;height:34px" data-x aria-label="' + esc(T('Close')) + '">' + icon('x') + '</button></div>' +
      '<div class="muted" style="font-size:13px">' + T('A name in use cannot be deleted: change these first.') + '</div>' + html +
      '<div class="row" style="margin-top:16px;justify-content:flex-end"><button class="btn" data-x>' + T('Close') + '</button></div>');
    m.querySelectorAll('[data-x]').forEach(function (b) { b.onclick = closeAll; });
  }
  var admin = function () { return isAdmin(); };
  var acts = function (items) { return admin() ? rowMenu(items) : rowMenu(items.filter(function (i) { return i[1] === 'test' || i[1] === 'check'; })); };

  function botsView() {
    var ids = Object.keys(N.channels);
    return table([T('Bot'), T('Type'), T('Token'), T('Proxy'), T('Used by'), [T('Actions'), 'act']], ids.map(function (id) {
      var c = N.channels[id];
      return { a: 'data-id="' + esc(id) + '"', c: ['<b>' + esc(id) + '</b>', esc(c.type || 'telegram'), c.has_token ? '<span class="mono">' + esc(c.bot_token) + '</span>' : '<span class="badge b-warn">' + T('no token') + '</span>', esc(c.proxy || 'default'), usedHtml(id),
        acts([[T('Check (getMe)'), 'check', '', 'zap'], [T('Edit'), 'edit', '', 'rule'], [T('Delete'), 'del', 'del', 'x']])] };
    }));
  }
  function recvView() {
    var ids = Object.keys(N.receivers);
    return table([T('Receiver'), T('Bot'), T('Chat id'), T('Topic'), T('Used by'), [T('Actions'), 'act']], ids.map(function (id) {
      var r = N.receivers[id];
      return { a: 'data-id="' + esc(id) + '"', c: ['<b>' + esc(id) + '</b>', esc(r.channel), '<span class="mono">' + esc(r.chat_id) + '</span>', r.topic_id ? '<span class="mono">' + esc(r.topic_id) + '</span>' : '—', usedHtml(id),
        acts([[T('Send test'), 'test', '', 'send'], [T('Edit'), 'edit', '', 'rule'], [T('Delete'), 'del', 'del', 'x']])] };
    }));
  }
  function groupView() {
    var ids = Object.keys(N.groups);
    return table([T('Group'), T('Receivers'), T('Used by'), [T('Actions'), 'act']], ids.map(function (id) {
      return { a: 'data-id="' + esc(id) + '"', c: ['<b>' + esc(id) + '</b>', (N.groups[id] || []).map(function (m) { return '<span class="pill">' + esc(m) + '</span>'; }).join(' '), usedHtml(id),
        acts([[T('Send test'), 'test', '', 'send'], [T('Edit'), 'edit', '', 'rule'], [T('Delete'), 'del', 'del', 'x']])] };
    }));
  }
  function contactView() {
    var ids = Object.keys(N.contacts);
    return table([T('Contact'), T('Handle'), [T('Actions'), 'act']], ids.map(function (id) {
      return { a: 'data-id="' + esc(id) + '"', c: ['<b>' + esc(id) + '</b>', '<span class="mono">' + esc(N.contacts[id]) + '</span>', acts([[T('Edit'), 'edit', '', 'rule'], [T('Delete'), 'del', 'del', 'x']])] };
    }));
  }
  var VIEW = { bots: botsView, receivers: recvView, groups: groupView, contacts: contactView };
  var EMPTY = { bots: T('No bots yet. Add one to start sending.'), receivers: T('No receivers yet.'), groups: T('No groups yet.'), contacts: T('No contacts yet.') };
  var TITLE = { bots: T('Bots'), receivers: T('Receivers'), groups: T('Groups'), contacts: T('Contacts') };
  function fetchN() { return API.get('/api/notify').then(function (n) { N = n; return n; }); }
  function panel() {
    return fetchN().then(function () {
      var n = Object.keys(N[TAB === 'bots' ? 'channels' : TAB]).length;
      document.getElementById('cnt').textContent = n; document.getElementById('ptitle').textContent = TITLE[TAB];
      document.getElementById('warns').innerHTML = (N.warnings || []).map(function (w) { return '<div class="banner" style="margin-bottom:10px">' + icon('alert') + '<div>' + esc(w) + '</div></div>'; }).join(''); hydrate(document.getElementById('warns'));
      return n ? VIEW[TAB]() : '<div class="empty"><div class="big">📬</div>' + EMPTY[TAB] + '</div>';
    });
  }
  var refresh = function () { return reload('#tbl', panel); };

  function form(kind, id) {                                   // id = null -> create
    var ed = id != null, nameField = { k: 'id', label: T('Name'), req: true, mono: true, ph: 'my-name', validate: function (v) { return /^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(v || '') ? '' : T('letters, digits, - _ .'); } };
    var save = function (item) { var p = ed ? API.put('/api/notify/' + kind + '/' + API.enc(id), item) : API.post('/api/notify/' + kind, item); return act(p, T('Saved · hot reloaded'), function (r) { closeAll(); refresh(); if (r && r.warnings && r.warnings.length) toast(r.warnings[0], 'err'); }); };
    if (kind === 'bot') {
      var c = ed ? N.channels[id] : {};
      return formModal({ title: ed ? T('Edit bot · {n}', { n: id }) : T('Add bot'), banner: T('The token is stored in <span class="mono">notify.yml</span> and never shown again: leave it empty to keep the current one.'), values: { id: id || '', token: '', proxy: c.proxy || '' },
        fields: [nameField, { k: 'token', label: T('Bot token'), type: 'password', span: 2, ph: ed ? T('(unchanged)') : '123456:ABC…', req: !ed }, { k: 'proxy', label: T('Proxy'), span: 4, ph: 'default | none | proxy URL', mono: true, hint: T('Empty = default (settings). <span class="mono">none</span> = direct.') }],
        onSave: function (v) { var item = { id: v.id, type: 'telegram' }; if (v.token) item.bot_token = v.token; if (v.proxy) item.proxy = v.proxy; return save(item); } });
    }
    if (kind === 'receiver') {
      var r = ed ? N.receivers[id] : {};
      return formModal({ title: ed ? T('Edit receiver · {n}', { n: id }) : T('Add receiver'), banner: T('A receiver is one Telegram chat (and optionally one forum topic) reached through a bot.'), values: { id: id || '', channel: r.channel || Object.keys(N.channels)[0] || '', chat_id: r.chat_id != null ? String(r.chat_id) : '', topic_id: r.topic_id != null ? String(r.topic_id) : '' },
        fields: [nameField, { k: 'channel', label: T('Bot'), type: 'select', options: Object.keys(N.channels).map(function (k) { return [k, k]; }) },
          { k: 'chat_id', label: T('Chat id'), req: true, mono: true, ph: '-1001234567890', validate: function (v) { return /^-?\d+$/.test((v || '').trim()) ? '' : T('a number like -1001234567890'); } },
          { k: 'topic_id', label: T('Topic id (optional)'), mono: true, validate: function (v) { return !v || /^[1-9]\d*$/.test(v.trim()) ? '' : T('a positive number'); } }],
        onSave: function (v) { var item = { id: v.id, channel: v.channel, chat_id: v.chat_id.trim() }; if (v.topic_id) item.topic_id = v.topic_id.trim(); return save(item); } });
    }
    if (kind === 'group') {
      return formModal({ title: ed ? T('Edit group · {n}', { n: id }) : T('Add group'), banner: T('A group sends to all its receivers. Rules point at a group or a single receiver.'), values: { id: id || '', members: ed ? (N.groups[id] || []).slice() : [] },
        fields: [nameField, { k: 'members', label: T('Receivers'), type: 'multi', span: 4, options: Object.keys(N.receivers).map(function (k) { return [k, k]; }), validate: function (v) { return v && v.length ? '' : T('pick at least one receiver'); } }],
        onSave: function (v) { return save({ id: v.id, members: v.members }); } });
    }
    return formModal({ title: ed ? T('Edit contact · {n}', { n: id }) : T('Add contact'), values: { id: id || '', value: ed ? N.contacts[id] : '' },
      fields: [nameField, { k: 'value', label: T('Telegram handle'), req: true, mono: true, ph: '@username' }], onSave: function (v) { return save({ id: v.id, value: v.value }); } });
  }
  function sendTest(id) {
    formModal({ title: T('Send test to {n}', { n: id }), banner: T('A message is really sent to the chat(s). Use it to verify the bot can post.'), values: { text: '' }, okLabel: T('Send test'),
      fields: [{ k: 'text', label: T('Text (optional)'), span: 4, ph: T('default test text') }],
      onSave: function (v) { return act(API.post('/api/notify/test', { name: id, text: v.text || null }), null, function (res) { closeAll(); toast(res.map(function (x) { return x[0] + ': ' + (x[1] ? 'OK' : x[2]); }).join(' | '), res.every(function (x) { return x[1]; }) ? '' : 'err'); }); } });
  }

  ALM.start({ page: 'notify', title: T('Notify'), sub: T('Bots, receivers, groups and contacts · who hears about which alert'), doc: T('doc.notify'), init: function () {
    var c = document.getElementById('content');
    c.innerHTML = '<div class="page-actions"><div class="tabs" id="tabs">' + ['bots', 'receivers', 'groups', 'contacts'].map(function (t, i) { return '<button data-t="' + t + '" class="' + (i ? '' : 'on') + '">' + esc(TITLE[t]) + '</button>'; }).join('') + '</div><span class="grow"></span>' + (admin() ? '<button class="btn primary" id="add">' + icon('send') + ' ' + T('Add') + '</button>' : '') + '</div>' +
      '<div id="warns"></div><div class="card"><div class="card-head"><h3 id="ptitle"></h3><span class="badge b-gray" id="cnt"></span></div><div class="tablewrap" id="tbl">' + skeleton(4, 5) + '</div></div>';
    hydrate(c); refresh();
    document.getElementById('tabs').onclick = function (e) { var b = e.target.closest('button'); if (!b) return; TAB = b.dataset.t; document.querySelectorAll('#tabs button').forEach(function (x) { x.classList.toggle('on', x === b); }); refresh(); };
    if (admin()) document.getElementById('add').onclick = function () { form(KIND[TAB], null); };
    document.getElementById('tbl').onclick = function (e) {
      var tr = e.target.closest('tr[data-id]'); if (!tr) return; var id = tr.dataset.id, a = e.target.closest('[data-act]'), what = a ? a.dataset.act : (admin() ? 'edit' : '');
      if (what === 'check') { API.post('/api/notify/check', { id: id }).then(function (r) { toast(id + ': ' + (r.ok ? T('getMe OK') : r.detail), r.ok ? '' : 'err'); }); return; }
      if (what === 'used') return showUsed(id);
      if (what === 'test') return sendTest(id);
      if (what === 'edit') return form(KIND[TAB], id);
      if (what === 'del') {
        var u = used(id);
        if (TAB !== 'contacts' && u.length) { toast(T('“{n}” is in use by {u}', { n: id, u: u.slice(0, 5).join(', ') }), 'err'); return; }
        confirmBox(T('Delete “{n}”?', { n: id }), T('The change is written to <span class="mono">notify.yml</span> (with a backup) and hot reloaded.'), function () { act(API.del('/api/notify/' + KIND[TAB] + '/' + API.enc(id)), T('Deleted'), refresh); });
      }
    };
  } });
})();
