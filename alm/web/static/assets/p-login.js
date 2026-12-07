(function () {
  'use strict';
  ALM.plain(function () {
    var next = new URLSearchParams(location.search).get('next') || '';
    if (!/^\/[A-Za-z0-9._-]+\.html(\?[^\s]*)?$/.test(next) || /login|change-password/.test(next)) next = '/overview.html';
    var lang = I18N.lang;
    document.getElementById('root').innerHTML =
      '<div class="auth"><section class="auth-art"><div class="brand" style="padding:0"><div class="logo">' + icon('logo') + '</div><span>Alert<b>Mgr</b></span></div>' +
      '<div><h2>' + T('Know before your users do.') + '</h2><p>' + T('One console for every cluster: alerts, datasources, rules and notifications.') + '</p>' +
      '<div class="pts"><div>' + icon('check') + ' ' + T('Every cluster and Prometheus replica watched') + '</div><div>' + icon('check') + ' ' + T('Automatic datasource failover with history') + '</div><div>' + icon('check') + ' ' + T('No data, flapping and node-down handled for you') + '</div></div></div>' +
      '<div class="muted" style="color:var(--navy-text);font-size:12px;z-index:1">alm web console</div></section>' +
      '<section class="auth-form"><form class="auth-card" id="f"><div><h1>' + T('Sign in') + '</h1><p class="muted" style="margin-top:6px">' + T('Use the account created with') + ' <span class="pill">alm user add</span></p></div>' +
      '<div class="banner" id="msg" hidden>' + icon('alert') + '<div id="msgt"></div></div>' +
      '<div class="field"><label for="u">' + T('Username') + '</label><input type="text" id="u" autocomplete="username" autofocus></div>' +
      '<div class="field"><label for="p">' + T('Password') + '</label><input type="password" id="p" autocomplete="current-password"></div>' +
      '<button class="btn primary" id="go" style="height:46px;justify-content:center">' + T('Sign in') + '</button>' +
      '<div class="banner info">' + icon('lock') + '<div><b>' + T('Too many attempts?') + '</b> ' + T('After 5 failed logins that user from that address, and that address itself, are locked for 60 s.') + '</div></div>' +
      '<div class="row" style="justify-content:center;gap:8px;margin-top:4px"><button type="button" class="chip ' + (lang === 'en' ? 'on' : '') + '" data-l="en">EN</button><button type="button" class="chip ' + (lang === 'vi' ? 'on' : '') + '" data-l="vi">VI</button><button type="button" class="chip" id="th">' + T('Theme') + '</button></div></form></section></div>';
    var msg = function (t) { document.getElementById('msg').hidden = !t; document.getElementById('msgt').textContent = t || ''; };
    document.querySelectorAll('[data-l]').forEach(function (b) { b.onclick = function () { I18N.set(b.dataset.l); location.reload(); }; });
    document.getElementById('th').onclick = function () { setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'); };
    document.getElementById('f').onsubmit = function (e) {
      e.preventDefault(); msg('');
      var u = document.getElementById('u').value.trim(), p = document.getElementById('p').value, go = document.getElementById('go');
      if (!u || !p) { msg(T('Enter your username and password.')); return; }
      go.disabled = true;
      API.post('/api/login', { username: u, password: p }, { quiet: true, noRedirect: true }).then(function (me) {
        API.setCsrf(me.csrf);
        if (me.user.must_change) { location.href = '/change-password.html'; return; }
        if (me.ui && me.ui.language && !store.get('alm-lang', '')) I18N.set(me.ui.language);
        location.href = next;
      }, function (err) {
        go.disabled = false;
        msg(err.code === 'invalid_credentials' ? T('Invalid username or password.') : err.code === 'too_many_attempts' ? T('Too many failed attempts. Try again in a minute.') : err.message);
      });
    };
  });
})();
