/* Mock-up runtime: icons, shell (sidebar/topbar/drawer), theme, toasts, fake data, partial reload helper.
   In the real console the shell is a server template; the partial-reload pattern (swap one panel only) stays the same. */
(function () {
  const ICONS = {
    logo: '<path d="M7 18a4 4 0 0 1-.5-7.97A5.5 5.5 0 0 1 17 8.5a4.5 4.5 0 0 1 .5 9z"/>',
    dash: '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
    bell: '<path d="M6 9a6 6 0 1 1 12 0c0 5 2 6 2 7H4c0-1 2-2 2-7z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
    rule: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h6M9 17h6"/>',
    server: '<rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01M7 17h.01"/>',
    send: '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
    mute: '<path d="M11 5 6 9H3v6h3l5 4z"/><path d="m16 9 5 6M21 9l-5 6"/>',
    logs: '<path d="M4 6h16M4 12h16M4 18h10"/>',
    grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.3.9a7 7 0 0 0-2-1.2L14.2 3h-4l-.4 2.6a7 7 0 0 0-2 1.2l-2.3-.9-2 3.4 2 1.5a7 7 0 0 0 0 2.4l-2 1.5 2 3.4 2.3-.9a7 7 0 0 0 2 1.2l.4 2.6h4l.4-2.6a7 7 0 0 0 2-1.2l2.3.9 2-3.4-2-1.5c.1-.4.1-.8.1-1.2z"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    filter: '<path d="M3 5h18M6 12h12M10 19h4"/>',
    out: '<path d="M9 21H5V3h4M16 17l5-5-5-5M21 12H9"/>',
    moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
    panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
    x: '<path d="M6 6l12 12M18 6 6 18"/>',
    chev: '<path d="m6 9 6 6 6-6"/>', left: '<path d="m15 18-6-6 6-6"/>', right: '<path d="m9 18 6-6-6-6"/>',
    refresh: '<path d="M20 11a8 8 0 0 0-14-4M4 5v4h4M4 13a8 8 0 0 0 14 4M20 19v-4h-4"/>',
    dl: '<path d="M12 3v12M7 11l5 5 5-5M5 21h14"/>',
    alert: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17h.01"/>',
    check: '<path d="m5 12 5 5 9-10"/>', clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    db: '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
    zap: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>', eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>', user: '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6 8-6s8 2 8 6"/>',
    book: '<path d="M4 4h7a3 3 0 0 1 3 3v14a2 2 0 0 0-2-2H4zM20 4h-6"/><path d="M20 4v15h-6"/>', copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
    globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>', more: '<path d="M12 5h.01M12 12h.01M12 19h.01"/>',
  };
  const icon = (n, cls) => `<svg class="i ${cls || ''}" viewBox="0 0 24 24">${ICONS[n] || ''}</svg>`;
  window.icon = icon;
  const hydrate = (root) => (root || document).querySelectorAll('i[data-i]').forEach((el) => { el.outerHTML = icon(el.dataset.i, el.className); });
  window.hydrate = hydrate;

  /* ---------------- theme ---------------- */
  const store = { get: (k, d) => { try { return localStorage.getItem(k) || d; } catch (e) { return d; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} } };
  const q = new URLSearchParams(location.search);
  const root = document.documentElement;
  root.dataset.theme = q.get('theme') || store.get('am-theme', 'light');
  if (q.get('accent') || store.get('am-accent', '')) root.dataset.accent = q.get('accent') || store.get('am-accent', '');
  window.setTheme = (t) => { root.dataset.theme = t; store.set('am-theme', t); };
  window.setAccent = (a) => { if (a) root.dataset.accent = a; else delete root.dataset.accent; store.set('am-accent', a || ''); };

  /* ---------------- toast / progress / modal / drawer ---------------- */
  window.toast = (msg, kind) => {
    let w = document.querySelector('.toasts'); if (!w) { w = document.createElement('div'); w.className = 'toasts'; document.body.appendChild(w); }
    const t = document.createElement('div'); t.className = 'toast ' + (kind || ''); t.innerHTML = icon(kind === 'err' ? 'alert' : 'check') + '<span>' + msg + '</span>';
    w.appendChild(t); setTimeout(() => t.remove(), 3200);
  };
  let pb; const progress = (on) => { if (!pb) { pb = document.createElement('div'); pb.className = 'progressbar'; document.body.appendChild(pb); }
    if (on) { pb.style.opacity = 1; pb.style.width = '70%'; } else { pb.style.width = '100%'; setTimeout(() => { pb.style.opacity = 0; pb.style.width = 0; }, 250); } };
  /* partial reload: only `target` is swapped; shell and the rest of the page stay. */
  window.reload = (target, render, ms) => { const el = typeof target === 'string' ? document.querySelector(target) : target; el.classList.add('loading'); progress(true);
    setTimeout(() => { el.innerHTML = render(); hydrate(el); el.classList.remove('loading'); progress(false); const st = document.querySelector('[data-updated]'); if (st) st.textContent = 'Updated ' + new Date().toTimeString().slice(0, 8); }, ms || 450); };
  window.skeleton = (rows, cols) => '<div style="display:grid;gap:14px;padding:6px 0">' + Array.from({ length: rows }, () => '<div style="display:grid;grid-template-columns:repeat(' + cols + ',1fr);gap:16px">' + '<span class="skel"></span>'.repeat(cols) + '</div>').join('') + '</div>';
  window.openModal = (html) => { let m = document.querySelector('.modal'); const s = document.querySelector('.scrim'); m.innerHTML = html; hydrate(m); m.classList.add('on'); s.classList.add('on'); s.dataset.for = 'modal'; };
  window.closeAll = () => { document.querySelectorAll('.modal,.drawer,.side').forEach((e) => e.classList.remove('on')); document.querySelector('.scrim').classList.remove('on'); };
  window.openDrawer = (o) => { const d = document.querySelector('.drawer'); d.querySelector('.dt').textContent = o.title || 'Details';
    d.querySelector('[data-pane=details]').innerHTML = o.details || '<div class="empty"><div class="big">👈</div>Select a row to see its details here.</div>';
    d.querySelector('[data-pane=docs]').innerHTML = o.docs || document.body.dataset.docs || '<p class="muted">No page notes.</p>'; hydrate(d);
    d.classList.add('on'); document.querySelector('.scrim').classList.add('on'); d.querySelector('.tabs button[data-tab=' + (o.tab || 'details') + ']').click(); };

  /* ---------------- shell ---------------- */
  const NAV = [['overview', 'Overview', 'dash', 'overview.html'], ['alerts', 'Alerts', 'bell', 'alerts.html', 7], ['rules', 'Rules', 'rule', 'rules.html'],
    ['endpoints', 'Endpoints & targets', 'server', 'endpoints.html'], ['notify', 'Notify', 'send', 'notify.html'], ['silences', 'Silences', 'mute', 'silences.html'],
    ['logs', 'Logs', 'logs', 'logs.html'], ['testlab', 'Test lab', 'zap', 'testlab.html'], ['sep'], ['settings', 'Settings', 'gear', 'settings.html'], ['components', 'UI components', 'grid', 'components.html']];
  function buildShell() {
    const b = document.body, page = b.dataset.page; if (b.dataset.shell === 'none') return;
    const content = document.getElementById('content'); const shell = document.createElement('div'); shell.className = 'shell';
    shell.innerHTML = `
      <aside class="side"><div class="brand"><div class="logo">${icon('logo')}</div><span>Alert<b>Mgr</b></span></div>
        <nav class="nav">${NAV.map((n) => n[0] === 'sep' ? '<div class="sep"></div>' : `<a href="${n[3]}" class="${n[0] === page ? 'active' : ''}" ${n[3][0] === '#' ? 'data-soon="' + n[1] + '"' : ''}>${icon(n[2])}<span>${n[1]}</span>${n[4] ? '<em class="count" style="font-style:normal">' + n[4] + '</em>' : ''}</a>`).join('')}</nav>
        <div class="side-card"><b>Project vng</b><div class="engine"><span class="live"><i></i></span> engine up 3d 4h · loop 30s</div></div>
        <div class="side-user"><div class="avatar">A</div><div class="who"><b>admin</b><span>admin@vng · Administrator</span></div><a class="out" href="login.html" title="Sign out">${icon('out')}</a></div></aside>
      <div class="main"><header class="top"><button class="iconbtn hamb" id="hamb" aria-label="Menu">${icon('menu')}</button>
        <div class="grow"><h1>${b.dataset.title || ''}</h1><div class="sub">${b.dataset.sub || ''}</div></div>
        <label class="search">${icon('search')}<input placeholder="Search rules, alerts, hosts…  ( / )" id="gsearch"><span class="pill" style="padding:1px 6px">/</span></label>
        <button class="iconbtn" id="themebtn" title="Theme"></button>
        <button class="iconbtn" id="panelbtn" title="Details / Docs / Live">${icon('panel')}</button>
        <button class="iconbtn" data-soon="Notifications">${icon('bell')}<span class="dot"></span></button></header></div>`;
    shell.querySelector('.main').appendChild(content); b.prepend(shell);
    b.insertAdjacentHTML('beforeend', `<div class="scrim"></div><div class="modal"></div>
      <aside class="drawer"><div class="drawer-head"><b class="dt grow">Details</b><button class="iconbtn" data-close>${icon('x')}</button></div>
        <div style="padding:12px 20px 0"><div class="tabs"><button class="on" data-tab="details">Details</button><button data-tab="docs">Docs</button><button data-tab="live">Live</button></div></div>
        <div class="drawer-body"><div data-pane="details"></div><div data-pane="docs" hidden></div><div data-pane="live" hidden></div></div></aside>`);
    const tb = document.getElementById('themebtn'); const paint = () => { tb.innerHTML = icon(root.dataset.theme === 'dark' ? 'sun' : 'moon'); }; paint();
    tb.onclick = () => { setTheme(root.dataset.theme === 'dark' ? 'light' : 'dark'); paint(); };
    document.getElementById('hamb').onclick = () => { document.querySelector('.side').classList.add('on'); document.querySelector('.scrim').classList.add('on'); };
    document.getElementById('panelbtn').onclick = () => openDrawer({ title: 'Panel', tab: 'docs' });
    document.querySelector('.scrim').onclick = closeAll; document.querySelector('[data-close]').onclick = closeAll;
    document.querySelectorAll('.drawer .tabs button').forEach((btn) => btn.onclick = () => { document.querySelectorAll('.drawer .tabs button').forEach((x) => x.classList.toggle('on', x === btn));
      document.querySelectorAll('.drawer [data-pane]').forEach((p) => p.hidden = p.dataset.pane !== btn.dataset.tab);
      if (btn.dataset.tab === 'live') document.querySelector('[data-pane=live]').innerHTML = '<div class="sec-title">Live events</div><div class="feed">' + EVENTS.map((e) => `<div class="it"><time>${e[0]}</time><div>${e[1]}</div></div>`).join('') + '</div>'; });
    document.addEventListener('click', (e) => { const s = e.target.closest('[data-soon]'); if (s) { e.preventDefault(); toast(s.dataset.soon + ' page: next batch of mock-ups'); } });
    document.addEventListener('keydown', (e) => { if (e.key === '/' && document.activeElement.tagName !== 'INPUT') { e.preventDefault(); document.getElementById('gsearch').focus(); } if (e.key === 'Escape') closeAll(); });
  }

  /* ---------------- fake data ---------------- */
  const EVENTS = [['14:31:30', '✅ <b>node-down</b> ceph-hcm01-20 resolved · 6m 30s'], ['14:27:10', '🔀 <b>CEPH-HCM03</b> endpoint .13 → cooldown'], ['14:25:00', '🔴 <b>node-down</b> ceph-hcm01-20 firing'], ['14:25:00', '⛔ disk-used ceph-hcm01-20 inhibited by node-down'],
    ['14:22:31', '⚠️ <b>disk-used</b> ceph-hcm01-07 82%'], ['14:20:31', '🔥 <b>disk-used</b> ceph-hcm01-12 91%'], ['14:18:02', '❓ <b>osd-up</b> ceph-hcm01-05 osd.42 no data'], ['14:02:44', '🔀 <b>CEPH-HCM07</b> leader .11 → .12 (no data)']];
  window.EVENTS = EVENTS;
  const SEV = { crit: ['b-crit', 'Critical'], warn: ['b-warn', 'Warning'], nodata: ['b-nodata', 'No data'], pend: ['b-info', 'Pending'], inh: ['b-gray', 'Inhibited'], sil: ['b-gray', 'Silenced'] };
  window.sevBadge = (k) => `<span class="badge ${SEV[k][0]}">${SEV[k][1]}</span>`;
  const rules = ['disk-used', 'node-down', 'ceph-health', 'osd-up', 'pool-used', 'osd-latency', 'mon-quorum', 'rgw-5xx'];
  const kinds = ['crit', 'warn', 'warn', 'nodata', 'pend', 'inh', 'sil', 'warn', 'crit', 'warn'];
  window.ALERTS = Array.from({ length: 34 }, (_, i) => { const k = kinds[i % kinds.length], g = 'CEPH-HCM0' + (1 + (i * 3) % 9), r = rules[(i * 5) % rules.length];
    return { id: 1000 + i, kind: k, rule: r, group: g, host: 'ceph-' + g.slice(5).toLowerCase() + '-' + String(7 + (i * 7) % 33).padStart(2, '0'), val: r === 'node-down' ? 'down' : r === 'osd-up' ? 'osd.' + (40 + i) : (68 + (i * 7) % 29) + '%',
      since: String(8 + (i * 3) % 14).padStart(2, '0') + ':' + String((i * 17) % 60).padStart(2, '0'), to: k === 'crit' ? 'escalate' : 'ceph-team' }; });
  window.LOGS = (() => { const L = []; const lv = ['INFO', 'INFO', 'INFO', 'WARN', 'INFO', 'ERROR', 'INFO', 'DEBUG'];
    const msg = ['-> Finished loop {n} (1.8{m}s): 64 rules, 30 endpoints, 412 queries, 86410 series, 7 open alerts, 1 msgs sent', '[send] alert disk-used [ceph-hcm01-12, /var/lib/ceph] Critical: Disk used 91% -> escalate',
      '[failover] group CEPH-HCM03: 10.166.30.13:9095 unreachable, using 10.166.30.11:9095 for this loop', '[digest] alert Node down: 8 messages merged into one', 'Telegram rate limited (429), waiting 7s',
      'Telegram request failed: ReadTimeout (retry 1/3)', '[HEALTH] group=CEPH-HCM01 order=[10.166.10.11:9095, 10.166.10.12:9095] maintenance=[]', 'Config reloaded: 64 rules, 0 stale entries dropped'];
    for (let i = 0; i < 60; i++) { const k = i % 8, s = 59 - i; L.push({ t: '2026-12-05 14:' + String(31 - Math.floor(s / 2)).padStart(2, '0') + ':' + (s % 2 === 0 ? '32' : '02'), lv: lv[k], src: k === 5 ? 'engine.err' : 'engine', msg: msg[k].replace('{n}', 8812 - i).replace('{m}', i % 9) }); }
    return L.reverse().reverse(); })();
  window.spark = (pts, color, w, h) => { w = w || 120; h = h || 56; const mx = Math.max(...pts), mn = Math.min(...pts), d = pts.map((p, i) => [Math.round(i * (w - 4) / (pts.length - 1)) + 2, Math.round(h - 4 - (p - mn) / ((mx - mn) || 1) * (h - 10))]);
    const line = d.map((p, i) => (i ? 'L' : 'M') + p[0] + ' ' + p[1]).join(''); const id = 'g' + Math.random().toString(36).slice(2, 7);
    return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".25"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs><path d="${line}L${w - 2} ${h}L2 ${h}Z" fill="url(#${id})"/><path d="${line}" fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>`; };
  window.donut = (parts, size) => { const tot = parts.reduce((a, p) => a + p[1], 0); let off = 0; const r = 52, c = 2 * Math.PI * r;
    return `<svg class="donut" viewBox="0 0 140 140" width="${size || 150}" height="${size || 150}"><g transform="rotate(-90 70 70)">${parts.map((p) => { const l = p[1] / tot * c, s = `<circle cx="70" cy="70" r="${r}" fill="none" stroke="${p[2]}" stroke-width="20" stroke-dasharray="${l - 2} ${c - l + 2}" stroke-dashoffset="${-off}"/>`; off += l; return s; }).join('')}</g><text x="70" y="68" text-anchor="middle" font-size="22" font-weight="800" fill="currentColor">${tot}</text><text x="70" y="86" text-anchor="middle" font-size="11" fill="#8a97b3">alerts</text></svg>`; };

  document.addEventListener('DOMContentLoaded', () => { buildShell(); hydrate(); if (window.pageInit) window.pageInit();
    const o = q.get('open'); if (o === 'row') setTimeout(() => { const r = document.querySelector('tr[data-id],.logline'); if (r) r.click(); }, 300); if (o === 'menu') document.getElementById('hamb').click(); const dm = q.get('demo'); if (dm && window.demos && window.demos[dm]) setTimeout(window.demos[dm], 350); if (o === 'modal') setTimeout(() => window.confirmHtml && openModal(confirmHtml), 300); });
})();
