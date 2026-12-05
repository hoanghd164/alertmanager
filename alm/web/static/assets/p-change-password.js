(function () {
  'use strict';
  ALM.plain(function () {
    API.me({ quiet: true }).then(function (me) { draw(me); }, function () { /* redirected to login */ });
    function draw(me) {
      document.getElementById('root').innerHTML =
        '<div class="auth"><section class="auth-art"><div class="brand" style="padding:0"><div class="logo">' + icon('logo') + '</div><span>Alert<b>Mgr</b></span></div>' +
        '<div><h2>' + T('Secure your account.') + '</h2><p>' + T('The default password must be replaced before you can use the console.') + '</p></div>' +
        '<div class="muted" style="color:var(--navy-text);font-size:12px;z-index:1">' + T('Other users are managed from the CLI:') + ' <span class="mono">alm user add|passwd|del</span></div></section>' +
        '<section class="auth-form"><form class="auth-card" id="f"><div><h1>' + T('Change password') + '</h1><p class="muted" style="margin-top:6px">' + T('Signed in as') + ' <b>' + esc(me.user.name) + '</b></p></div>' +
        (me.user.must_change ? '<div class="banner">' + icon('alert') + '<div><b>' + T('First login.') + '</b> ' + T('You are using the default password. Choose a new one to continue.') + '</div></div>' : '') +
        '<div class="field"><label for="op">' + T('Current password') + '</label><input type="password" id="op" autocomplete="current-password"></div>' +
        '<div class="field"><label for="np">' + T('New password') + '</label><input type="password" id="np" placeholder="' + esc(T('At least 12 characters')) + '" autocomplete="new-password"><div class="meter" id="meter"><i></i><i></i><i></i><i></i></div></div>' +
        '<div class="field"><label for="cp">' + T('Confirm new password') + '</label><input type="password" id="cp" autocomplete="new-password"><div class="err" id="cperr" hidden>' + T('Passwords do not match') + '</div></div>' +
        '<div class="checks" id="checks"><div data-r="len">\u25CB ' + T('12+ characters') + '</div><div data-r="mix">\u25CB ' + T('upper, lower and a digit') + '</div><div data-r="new">\u25CB ' + T('different from the current password') + '</div></div>' +
        '<div class="banner" id="msg" hidden>' + icon('alert') + '<div id="msgt"></div></div>' +
        '<button class="btn primary" id="go" style="height:46px;justify-content:center" disabled>' + T('Save and continue') + '</button>' +
        (me.user.must_change ? '' : '<a class="btn" href="overview.html" style="justify-content:center">' + T('Cancel') + '</a>') + '</form></section></div>';
      hydrate();
      var $ = function (id) { return document.getElementById(id); };
      var chk = function () {
        var o = $('op').value, p = $('np').value, c = $('cp').value;
        var r = { len: p.length >= 12, mix: /[a-z]/.test(p) && /[A-Z]/.test(p) && /\d/.test(p), 'new': !!p && p !== o && p.toLowerCase() !== 'admin' && p.toLowerCase() !== me.user.name.toLowerCase() };
        document.querySelectorAll('#checks div').forEach(function (d) { var ok = r[d.dataset.r]; d.className = ok ? 'ok' : ''; d.textContent = (ok ? '● ' : '○ ') + d.textContent.slice(2); });
        var s = Object.keys(r).filter(function (k) { return r[k]; }).length + (p.length >= 16 ? 1 : 0);
        document.querySelectorAll('#meter i').forEach(function (e, i) { e.className = i < s ? (s <= 1 ? 'on1' : s <= 2 ? 'on2' : 'on3') : ''; });
        $('cperr').hidden = !(c && c !== p);
        $('go').disabled = !(o && r.len && r.mix && r['new'] && c === p);
      };
      ['op', 'np', 'cp'].forEach(function (id) { $(id).oninput = chk; });
      chk();
      $('f').onsubmit = function (e) {
        e.preventDefault(); $('go').disabled = true; $('msg').hidden = true;
        API.post('/api/password', { old: $('op').value, 'new': $('np').value }, { quiet: true }).then(function (m) {
          API.setCsrf(m.csrf); toast(T('Password changed. Redirecting…')); setTimeout(function () { location.href = '/overview.html'; }, 700);
        }, function (err) { $('go').disabled = false; $('msg').hidden = false; $('msgt').textContent = err.message; });
      };
    }
  });
})();
