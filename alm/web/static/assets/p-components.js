(function () {
  'use strict';
  /* Pattern library: every block below uses the real helpers of app.js, so this page doubles as a visual regression page. */
  ALM.start({ page: 'components', title: T('UI components'), sub: T('The pattern library every page is built from'), doc: T('doc.components'), init: function () {
    var c = document.getElementById('content');
    var accents = ['', 'teal', 'violet', 'orange'].map(function (a) { return '<button class="btn sm" data-accent="' + a + '">' + esc(a || 'blue') + '</button>'; }).join('');
    c.innerHTML = '<div class="grid g-2">' +
      '<div class="card"><div class="sec-title">' + T('Theme & accent') + '</div><div class="row" style="flex-wrap:wrap"><button class="btn sm" data-theme="light">' + T('Light') + '</button><button class="btn sm" data-theme="dark">' + T('Dark') + '</button>' + accents + '</div>' +
      '<div class="sec-title" style="margin-top:16px">' + T('Status colours') + '</div><div class="swatches"><div class="sw" style="background:var(--crit)">crit</div><div class="sw" style="background:var(--warn)">warn</div><div class="sw" style="background:var(--ok)">ok</div><div class="sw" style="background:var(--info)">info</div><div class="sw" style="background:var(--nodata)">no data</div></div></div>' +
      '<div class="card"><div class="sec-title">' + T('Badges') + '</div><div class="row" style="flex-wrap:wrap">' + ['critical', 'warning', 'pending', 'nodata', 'inhibited', 'silenced'].map(function (k) { return badge(k); }).join('') + badge('ok', T('Resolved')) + '</div>' +
      '<div class="sec-title" style="margin-top:16px">' + T('Buttons') + '</div><div class="row" style="flex-wrap:wrap"><button class="btn primary">' + icon('check') + ' ' + T('Primary') + '</button><button class="btn">' + T('Secondary') + '</button><button class="btn danger">' + T('Danger') + '</button><button class="btn ghost">' + T('Ghost') + '</button><button class="btn sm">' + T('Small') + '</button><button class="btn" disabled>' + T('Disabled') + '</button></div>' +
      '<div class="sec-title" style="margin-top:16px">' + T('Toggle & chips') + '</div><div class="row" style="flex-wrap:wrap"><button class="switch on" data-tog aria-label="on"></button><button class="switch" data-tog aria-label="off"></button><div class="chips"><span class="chip on">' + T('All') + ' <span class="n">34</span></span><span class="chip">' + T('Critical') + ' <span class="n">8</span></span></div></div></div></div>' +
      '<div class="grid g-2"><div class="card"><div class="sec-title">' + T('Form (rule editor pattern)') + '</div><div class="grid g-2" style="gap:14px"><div class="field"><label for="c1">' + T('Rule id') + '</label><input id="c1" type="text" value="disk-used"><div class="hint">' + T('Stable id: state follows it, not the title') + '</div></div>' +
      '<div class="field"><label for="c2">' + T('Notify (warning / default)') + '</label><select id="c2"><option>team</option><option>escalate</option></select></div></div>' +
      '<div class="lint" style="margin-top:14px"><div class="it e">' + icon('alert') + '<div><b>' + T('Error') + '</b> ' + T('sample lint error') + '</div></div><div class="it w">' + icon('alert') + '<div><b>' + T('Warning') + '</b> ' + T('sample lint warning') + '</div></div><div class="it o">' + icon('check') + '<div>' + T('No problems found.') + '</div></div></div></div>' +
      '<div class="card"><div class="sec-title">' + T('Feedback') + '</div><div class="row" style="flex-wrap:wrap"><button class="btn" id="t_ok">' + T('Success toast') + '</button><button class="btn" id="t_err">' + T('Error toast') + '</button><button class="btn" id="m_conf">' + T('Confirm dialog') + '</button><button class="btn" id="m_form">' + T('Form dialog') + '</button><button class="btn" id="d_open">' + T('Open drawer') + '</button></div>' +
      '<div class="banner" style="margin-top:14px">' + icon('alert') + '<div>' + T('Banners explain consequences before a dangerous action.') + '</div></div></div></div>' +
      '<div class="card" style="margin-top:20px"><div class="sec-title">' + T('Table') + '</div>' + table([T('Severity'), T('Rule'), [T('Value'), 'num']], [{ c: [badge('critical'), '<b>disk-used</b>', '91%'] }, { c: [badge('warning'), '<b>osd-up</b>', '0'] }]) + '</div>';
    hydrate(c);
    c.addEventListener('click', function (e) {
      var t = e.target.closest('button'); if (!t) return;
      if (t.dataset.theme) setTheme(t.dataset.theme); if (t.dataset.accent !== undefined && t.hasAttribute('data-accent')) setAccent(t.dataset.accent);
      if (t.hasAttribute('data-tog')) t.classList.toggle('on');
      if (t.id === 't_ok') toast(T('Saved · hot reloaded')); if (t.id === 't_err') toast(T('Something failed'), 'err');
      if (t.id === 'm_conf') confirmBox(T('Delete rule “{id}”?', { id: 'disk-used' }), T('Nothing is deleted in this demo.'), function () { toast(T('Cancelled in demo')); });
      if (t.id === 'm_form') formModal({ title: T('Example form'), fields: [{ k: 'a', label: T('Name'), nohelp: true, req: true }], onSave: function () { closeAll(); } });
      if (t.id === 'd_open') openDrawer({ title: T('Drawer'), details: '<p>' + T('Row details go here.') + '</p>' });
    });
  } });
})();
