/* Alertmanager UI — Alpine.js component. All data comes from /api/*, nothing reloads the page. */
function app() {
  const SERIES = ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#4a3aa7'];
  return {
    tabs: [
      { id: 'overview', key: 'nav.overview' }, { id: 'metrics', key: 'nav.metrics' }, { id: 'rules', key: 'nav.rules' },
      { id: 'silences', key: 'nav.silences' }, { id: 'settings', key: 'nav.settings' }, { id: 'projects', key: 'nav.projects' }, { id: 'testlab', key: 'nav.testlab' },
    ],
    tab: 'overview', project: null, projects: [], theme: 'light', lang: 'en', toasts: [], modal: null, modalInput: '', saving: false,
    me: null, authed: false, login: { user: '', pass: '', remember: true, error: '', busy: false }, appTitle: 'Alertmanager',
    chartH: 360,
    // overview
    ov: null, ovLoading: false, ovFilter: '', events: [], stats: null, timer: null,
    // metrics
    ds: null, dsLoading: false, live: null, liveLoading: false, liveFilter: '', liveOnlyBad: false, liveOpen: {},
    targets: null, targetsLoading: false, targetFilter: '', metricsSub: 'live', metricsGroup: '',
    promq: 'up', promRes: null, promLoading: false,
    // rules
    rulesData: null, ruleSearch: '', ruleFile: null, ruleIdx: null, ed: null, edOld: null, edDirty: false,
    edLint: { errors: [], warnings: [], preview: [], internal: [], checked: false }, edSamples: '',
    // projects / console
    pj: { list: [], supervisor: {}, loading: false, newName: '', copyFrom: '', busy: false },
    console: { title: '', language: 'en', theme: 'auto', auth: { username: '', password: '', has_password: false }, dirty: false },
    // silences
    sil: { list: [], now: 0, loading: false, match: '', rule: '', duration: 3600, until: '', reason: '', busy: false },
    // settings
    logs: { file: 'info', q: '', lines: 300, follow: false, data: null, loading: false, timer: null },
    settings: null, sd: null, setMode: 'form', setYaml: '', setDirty: false, setLists: {}, dsGroups: [], tgTesting: false,
    // test lab
    presets: [], tl: { mode: null, running: false, status: null, ticks: [], total: 0, series: [], rule: null, logs: [], name: '', preset: null, expected: [], got: [] },
    suite: { total: 0, done: 0, pass: 0, fail: 0, results: {}, lines: [] },
    custom: { title: '', useYaml: false, ruleYaml: 'title: My rule\nquery: my_metric\nwhen: ">="\nlevels: {80: warning, 90: critical}\nunit: "%"\nverify: 2\nmessage: Usage is {{ value }}{{ unit }}\n',
              series: [{ labels: 'name=rbd, pool_id=2', values: '50, 76x5, 86x5, 76x5, 60x5' }], verify: null, silence: '', band: '', restart_at: null, tick_ms: 150 },

    // ------------------------------------------------------------ i18n / theme
    t(key, vars) {
      const row = (window.I18N || {})[key]; let s = row ? (this.lang === 'vi' ? (row[1] || row[0]) : row[0]) : key;
      if (vars) for (const [k, v] of Object.entries(vars)) s = s.replace('{' + k + '}', v);
      return s;
    },
    setLang(l) { this.lang = l; try { localStorage.setItem('lang', l); } catch (e) {} document.documentElement.lang = l; },
    applyTheme(pref) {
      const sys = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
      const eff = pref === 'auto' ? sys : pref;
      document.documentElement.dataset.theme = eff; this.theme = eff;
    },
    toggleTheme() { const next = this.theme === 'dark' ? 'light' : 'dark'; try { localStorage.setItem('theme', next); } catch (e) {} this.applyTheme(next); },
    setChartH(h) { this.chartH = h; try { localStorage.setItem('chartH', h); } catch (e) {} },

    // ------------------------------------------------------------ boot / auth
    async init() {
      try { this.chartH = Number(localStorage.getItem('chartH') || 360); } catch (e) {}
      let stored = null; try { stored = { lang: localStorage.getItem('lang'), theme: localStorage.getItem('theme') }; } catch (e) { stored = {}; }
      try { this.me = await fetch('/api/me').then(r => r.json()); } catch (e) { this.me = { auth_required: false, language: 'en', theme: 'auto' }; }
      this.appTitle = this.me.title || 'Alertmanager'; document.title = this.appTitle;
      this.setLang(stored.lang || this.me.language || 'en');
      this.applyTheme(stored.theme || this.me.theme || 'auto');
      document.addEventListener('click', e => { const b = e.target.closest('.btn'); if (b) this.ripple(b, e); });
      this.authed = !this.me.auth_required || !!this.me.user;
      if (this.authed) await this.start();
    },
    async start() {
      const p = await this.api('/api/projects');
      this.projects = p.projects;
      let stored = null; try { stored = localStorage.getItem('project'); } catch (e) {}
      this.project = this.projects.includes(stored) ? stored : p.default;
      const parts = decodeURIComponent(location.hash.slice(1)).split('|');
      this.switchTab(parts[0] || 'overview');
      if (parts[0] === 'rules' && parts[1]) { await this.loadRules(); this.openRule(parts[1], Number(parts[2] || 0)); }
      if (parts[0] === 'testlab' && parts[1] === 'case') { await this.loadPresets(); if (!this.rulesData) await this.loadRules(); const c = this.presets[Number(parts[2] || 0)]; if (c) this.runCase(c); }
      if (parts[0] === 'metrics' && parts[1]) { this.metricsSub = parts[1]; if (parts[1] === 'targets') this.loadTargets(); }
      clearInterval(this.timer);
      this.timer = setInterval(() => { if (this.tab === 'overview' && this.authed) this.loadOverview(); }, 10000);
    },
    async doLogin() {
      this.login.busy = true; this.login.error = '';
      try {
        const res = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: this.login.user, password: this.login.pass, remember: this.login.remember }) });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) { this.login.error = res.status === 429 ? this.t('login.locked', { s: data.retry_after || 60 }) : this.t('login.wrong'); return; }
        this.me.user = data.user; this.authed = true; this.login.pass = '';
        await this.start();
      } catch (e) { this.login.error = e.message; } finally { this.login.busy = false; }
    },
    async doLogout() { try { await fetch('/api/logout', { method: 'POST' }); } catch (e) {} this.authed = false; this.me.user = null; this.ov = null; this.rulesData = null; this.settings = null; },
    changeProject() { try { localStorage.setItem('project', this.project); } catch (e) {} this.ov = this.stats = this.rulesData = this.settings = this.sd = this.live = this.ds = this.targets = null; this.ed = this.edOld = null; this.events = []; this.sil.list = []; this.switchTab(this.tab, true); },
    switchTab(id, force) {
      if (this.tab === id && !force && id !== 'overview') return;
      this.tab = id; if (!location.hash.startsWith('#' + id + '|')) location.hash = id;
      if (id === 'overview') { this.loadOverview(); this.loadStats(); }
      if (id === 'metrics' && !this.ds) { this.loadDatasources(); if (this.metricsSub === 'live') this.loadLive(); }
      if (id === 'rules' && !this.rulesData) this.loadRules();
      if (id === 'silences') this.loadSilences();
      if (id === 'projects') { this.loadProjects(); this.loadConsole(); }
      if (id === 'settings' && !this.settings) { this.loadSettings(); this.loadLogs(); }
      if (id === 'testlab' && !this.presets.length) { this.loadPresets(); if (!this.rulesData) this.loadRules(); }
    },
    ripple(btn, e) {
      const r = document.createElement('span'); r.className = 'ripple';
      const rect = btn.getBoundingClientRect(), size = Math.max(rect.width, rect.height);
      r.style.cssText = `width:${size}px;height:${size}px;left:${e.clientX - rect.left - size / 2}px;top:${e.clientY - rect.top - size / 2}px`;
      btn.appendChild(r); setTimeout(() => r.remove(), 500);
    },
    async api(path, opts = {}) {
      const url = path + (path.includes('?') ? '&' : '?') + 'project=' + encodeURIComponent(this.project || '');
      let res;
      try { res = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...opts, body: opts.body ? JSON.stringify(opts.body) : undefined }); }
      catch (e) { throw new Error(this.t('noreach', { host: location.host })); }
      const data = await res.json().catch(() => ({}));
      if (res.status === 401 && data.login) { this.authed = false; throw new Error(this.t('login.title')); }
      if (!res.ok) { const err = new Error(data.error || res.statusText); err.data = data; throw err; }
      return data;
    },
    toast(text, kind = '') { const id = Date.now() + Math.random(); this.toasts.push({ id, text, kind }); setTimeout(() => this.toasts = this.toasts.filter(t => t.id !== id), 3500); },
    fail(e) { this.toast(e.message || String(e), 'error'); console.error(e); },
    confirm(title, text, ok, danger = true) { this.modal = { title, text, ok: () => { this.modal = null; ok(); }, danger, okLabel: danger ? this.t('delete') : this.t('ok') }; },
    showMsg(text) { this.modal = { title: this.t('l.msgtitle'), pre: text }; },

    // ------------------------------------------------------------ formatting helpers
    ago(s) { if (s == null) return '–'; s = Math.max(0, Math.round(s)); if (s < 60) return s + 's'; if (s < 3600) return Math.floor(s / 60) + 'm ' + (s % 60) + 's'; if (s < 86400) return Math.floor(s / 3600) + 'h ' + Math.floor(s % 3600 / 60) + 'm'; return Math.floor(s / 86400) + 'd ' + Math.floor(s % 86400 / 3600) + 'h'; },
    fmtTime(ts) { return ts ? new Date(ts * 1000).toLocaleString(this.lang === 'vi' ? 'vi-VN' : undefined) : ''; },
    fmtNum(v) { return v == null ? '' : (Number.isInteger(v) ? v : Number(v).toFixed(2)); },
    fmtSize(b) { return b > 1048576 ? (b / 1048576).toFixed(1) + ' MB' : b > 1024 ? Math.round(b / 1024) + ' KB' : b + ' B'; },
    sevClass(s) { s = String(s || '').toLowerCase(); if (s.includes('critical')) return 'critical'; if (s.includes('error') || s.includes('config_error')) return 'error'; if (s.includes('flapping') || s.includes('warn')) return 'warning'; if (s.includes('resolved') || s === 'config' || s.includes('improving')) return 'good'; if (s.includes('silenced') || s.includes('muted')) return 'neutral'; return 'info'; },
    seriesColor(i) { return SERIES[i % SERIES.length]; },
    alertStatus(a) {
      if (!a.alert) return { key: 'st.pending', cls: 'info' };
      if (a.flap_muted_until > (this.ov?.now || 0)) return { key: 'st.flapmuted', cls: 'neutral' };
      if (a.silenced) return { key: 'st.silenced', cls: 'neutral' };
      if (a.quiet || a.silence) return { key: 'st.muted', cls: 'neutral' };
      if (a.recovering) return { key: 'st.recovering', cls: 'warning' };
      if (a.flaps) return { key: 'st.flapping', cls: 'warning' };
      return { key: 'st.alerting', cls: 'critical' };
    },

    // ------------------------------------------------------------ overview
    async loadOverview(manual) {
      this.ovLoading = true;
      try { this.ov = await this.api('/api/overview'); const ev = await this.api('/api/events?limit=60'); this.events = ev.events; if (manual) this.loadStats(); }
      catch (e) { if (manual) this.fail(e); } finally { this.ovLoading = false; }
    },
    async loadStats() { try { this.stats = await this.api('/api/stats'); } catch (e) { /* no store yet */ } },
    get filteredAlerts() { const q = this.ovFilter.toLowerCase(); return (this.ov?.alerts || []).filter(a => !q || JSON.stringify(a).toLowerCase().includes(q)); },
    get dsUp() {
      const out = { up: 0, down: 0, total: 0 };
      if (!this.ov) return out;
      for (const info of Object.values(this.ov.groups)) for (const ep of info.endpoints) { out.total++; if ((info.health[ep]?.disabled_until || 0) > this.ov.now) out.down++; else out.up++; }
      return out;
    },
    get groupNames() { return Object.keys(this.ov?.groups || this.ds?.groups || {}); },
    silenceFromAlert(a) {
      this.sil.match = Object.entries(a.labels || {}).filter(([k]) => k !== 'group_name').map(([k, v]) => k + '=' + v.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join(', ');
      this.sil.rule = '^' + a.title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '$'; this.sil.reason = '';
      this.switchTab('silences');
    },
    barsSvg(days) {
      const W = 320, H = 110, pad = 18, n = days.length, bw = (W - pad * 2) / n;
      const max = Math.max(1, ...days.map(d => Math.max(d.alert, d.RESOLVED)));
      let s = `<svg class="chart" viewBox="0 0 ${W} ${H}">`;
      s += `<line class="axis" x1="${pad}" x2="${W - pad}" y1="${H - 20}" y2="${H - 20}"/>`;
      days.forEach((d, i) => {
        const x = pad + i * bw, h1 = (H - 24) * d.alert / max, h2 = (H - 24) * d.RESOLVED / max;
        s += `<rect class="bar" x="${x + 1}" y="${H - 20 - h1}" width="${bw / 2 - 1.5}" height="${h1}" rx="2"><title>${d.day}: ${d.alert}</title></rect>`;
        s += `<rect x="${x + bw / 2 + 0.5}" y="${H - 20 - h2}" width="${bw / 2 - 1.5}" height="${h2}" rx="2" fill="var(--good)"><title>${d.day}: ${d.RESOLVED}</title></rect>`;
        if (i % Math.ceil(n / 7) === 0) s += `<text x="${x + bw / 2}" y="${H - 6}" text-anchor="middle">${d.day.slice(5)}</text>`;
      });
      return s + '</svg>';
    },

    // ------------------------------------------------------------ endpoint maintenance
    maintenance(group, ep, on) {
      if (!on) { this.setMaint({ group, endpoint: ep, off: true }); return; }
      this.modalInput = '60';
      this.modal = { title: this.t('ep.maint.btn'), text: this.t('ep.maint.q', { ep }), input: '60', okLabel: this.t('ok'), danger: false,
        ok: v => { this.modal = null; this.setMaint({ group, endpoint: ep, minutes: Number(v) || 60 }); } };
    },
    async setMaint(body) {
      try { await this.api('/api/datasources/maintenance', { method: 'POST', body }); this.toast(this.t('saved'), 'success'); this.loadDatasources(); this.settings = null; }
      catch (e) { this.fail(e); }
    },
    epSpec(group, ep) { return (this.ov?.groups?.[group]?.specs || []).find(s => s.endpoint === ep) || {}; },

    // ------------------------------------------------------------ metrics
    async loadDatasources() { this.dsLoading = true; try { this.ds = await this.api('/api/datasources'); } catch (e) { this.fail(e); } finally { this.dsLoading = false; } },
    async loadLive() { this.liveLoading = true; try { this.live = await this.api('/api/metrics/live' + (this.metricsGroup ? '?group=' + encodeURIComponent(this.metricsGroup) : '')); } catch (e) { this.fail(e); } finally { this.liveLoading = false; } },
    get liveRules() { const q = this.liveFilter.toLowerCase(); return (this.live?.rules || []).filter(r => (!q || (r.title + r.query).toLowerCase().includes(q)) && (!this.liveOnlyBad || r.alerting)); },
    async loadTargets() { this.targetsLoading = true; try { this.targets = await this.api('/api/prom/targets' + (this.metricsGroup ? '?group=' + encodeURIComponent(this.metricsGroup) : '')); } catch (e) { this.fail(e); } finally { this.targetsLoading = false; } },
    get filteredTargets() { const q = this.targetFilter.toLowerCase(); return (this.targets?.targets || []).filter(t => !q || JSON.stringify(t.labels).toLowerCase().includes(q) || (t.lastError || '').toLowerCase().includes(q)); },
    async runQuery() { this.promLoading = true; try { this.promRes = await this.api('/api/prom/query?q=' + encodeURIComponent(this.promq) + (this.metricsGroup ? '&group=' + encodeURIComponent(this.metricsGroup) : '')); } catch (e) { this.fail(e); } finally { this.promLoading = false; } },
    async probe(endpoints) {
      for (const ep of String(endpoints || '').split(/[,\s]+/).filter(Boolean)) {
        try { const r = await this.api('/api/test/datasource', { method: 'POST', body: { endpoint: ep } }); this.toast(`${ep}: ${r.up ? 'up ' + r.latency_ms + ' ms' : 'down · ' + r.error}`, r.up ? 'success' : 'error'); } catch (e) { this.fail(e); }
      }
    },

    // ------------------------------------------------------------ rules
    get severities() { return this.rulesData?.severities || ['info', 'warning', 'error', 'critical']; },
    get ruleTitles() {
      const out = [];
      for (const f of this.rulesData?.files || []) for (const r of f.rules) if (r.title && !out.some(o => o.key === r.title)) out.push({ key: r.title, label: r.title + '  (' + f.file + ')' });
      return out;
    },
    async loadRules() { try { this.rulesData = await this.api('/api/rules'); if (!this.custom.title && this.ruleTitles.length) this.custom.title = (this.ruleTitles.find(r => r.key === 'Ceph Pool Percent Used') || this.ruleTitles[0]).key; } catch (e) { this.fail(e); } },
    matchRule(r) { const q = this.ruleSearch.toLowerCase(); return !q || JSON.stringify(r).toLowerCase().includes(q); },
    openRule(file, idx) {
      if (this.edDirty && !window.confirm(this.t('discard'))) return;
      const f = this.rulesData.files.find(x => x.file === file); const r = f.rules[idx];
      this.ruleFile = file; this.ruleIdx = idx; this.edDirty = false;
      this.edLint = { errors: [], warnings: [], preview: [], internal: [], checked: false };
      if (f.v2[idx]) { this.edOld = null; this.ed = this.fromRule(r); this.$nextTick(() => this.lintRule(false)); }
      else { this.ed = null; this.edOld = r; }
    },
    addRule(file) {
      if (this.edDirty && !window.confirm(this.t('discard'))) return;
      this.ruleFile = file; this.ruleIdx = null; this.edOld = null; this.edDirty = true;
      this.ed = this.fromRule({ title: '', query: '', when: '>=', levels: { 80: 'warning', 90: 'critical' }, unit: '%', message: '{{ value }}{{ unit }}' });
      this.edLint = { errors: [], warnings: [], preview: [], internal: [], checked: false };
    },
    convertOld() {
      const o = this.edOld; const states = {}; let bad = [];
      if (o.compare === '==' || o.compare === '!=') {
        for (const d of o.values?.threshold_warn || []) for (const [k, v] of Object.entries(d)) { states[k] = String(v).replace(/[^\w\s]/g, '').trim(); bad.push(Number(k)); }
        for (const d of o.values?.threshold_info || []) for (const [k, v] of Object.entries(d)) states[k] = String(v).replace(/[^\w\s]/g, '').trim();
      }
      const msg = (o.alerts?.[0]?.message?.[0] || '').replace('{{ unit }}', Object.keys(states).length ? '{{ state }}' : '{{ unit }}');
      const r = Object.keys(states).length ? { title: o.title, query: o.query, states, bad, message: msg }
        : { title: o.title, query: o.query, when: o.compare, levels: Object.fromEntries((o.values?.threshold_warn || []).map(d => [Object.keys(d)[0], 'warning'])), unit: (o.values?.threshold_unit?.[0]?.unit || '').replace(/[^\w%\s]/g, '').trim(), message: msg };
      this.edOld = null; this.ed = this.fromRule({ ...r, verify: o.msg?.verify, resend: o.msg?.resend }); this.ruleIdx = null; this.edDirty = true;
      this.toast(this.t('r.draft'), 'success');
    },
    fromRule(r) {
      const lv = o => Object.entries(o || {}).map(([t, sev]) => ({ t: Number(t), sev })).sort((a, b) => a.t - b.t);
      const badMap = Array.isArray(r.bad) ? Object.fromEntries(r.bad.map(v => [v, 'warning'])) : (r.bad || {});
      const rawStates = r.states === 'http' ? { http: true } : (r.states || {});
      const httpNames = !!(rawStates.http || rawStates.HTTP);
      const stateKeys = Object.keys(rawStates).filter(k => k.toLowerCase() !== 'http');
      // bad values/ranges that have no row of their own (e.g. 5xx with standard HTTP names)
      for (const b of Object.keys(badMap)) if (!stateKeys.includes(String(b))) stateKeys.push(String(b));
      return {
        title: r.title || '', query: r.query || '', enable: r.enable !== false, kind: r.states ? 'state' : 'numeric',
        when: r.when || '>=', unit: r.unit ?? '', levels: lv(r.levels),
        httpNames,
        states: stateKeys.map(v => ({ v: isNaN(v) ? v : Number(v), name: rawStates[v] && rawStates[v] !== true ? rawStates[v] : '', bad: v in badMap, sev: badMap[v] || 'warning' })),
        message: Array.isArray(r.message) ? r.message.join(' ') : (r.message || ''), resolved_message: r.resolved_message || '',
        verify: r.verify ?? null, resend: r.resend ?? null, repeat: r.repeat ?? '',
        silence_existing: r.silence_existing === undefined ? '' : String(r.silence_existing), notify_band_change: r.notify_band_change || '',
        contacts: (r.contacts || []).join(', '), drop_labels: (r.drop_labels || []).join(', '),
        rename_labels: Object.entries(r.rename_labels || {}).map(([a, b]) => a + '=' + b).join(', '),
        useNotify: !!r.notify, notify: { bot_id: r.notify?.bot_id || '', chat_id: r.notify?.chat_id || '', topic_id: r.notify?.topic_id ?? '' },
        overrides: (r.overrides || []).map(o => ({ match: Object.entries(o.match || {}).map(([a, b]) => a + '=' + b).join(', '), unit: o.unit ?? '', levels: lv(o.levels) })),
      };
    },
    toRule(e) {
      const list = s => String(s || '').split(/[,\n]+/).map(x => x.trim()).filter(Boolean);
      const map = s => Object.fromEntries(list(s).filter(x => x.includes('=')).map(x => x.split('=').map(y => y.trim())));
      const lv = arr => Object.fromEntries(arr.filter(l => l.t !== '' && l.t !== null).map(l => [l.t, l.sev]));
      const r = { title: e.title, query: e.query };
      if (!e.enable) r.enable = false;
      if (e.kind === 'numeric') {
        r.when = e.when; r.levels = lv(e.levels); r.unit = e.unit;
        const ov = e.overrides.map(o => { const x = { match: map(o.match), levels: lv(o.levels) }; if (o.unit) x.unit = o.unit; return x; });
        if (ov.length) r.overrides = ov;
      } else {
        const named = e.states.filter(s => s.v !== '' && s.v !== null && s.name);
        r.states = e.httpNames ? { http: true, ...Object.fromEntries(named.map(s => [s.v, s.name])) } : Object.fromEntries(e.states.filter(s => s.v !== '' && s.v !== null).map(s => [s.v, s.name]));
        const bad = e.states.filter(s => s.bad && s.v !== '');
        r.bad = bad.every(s => s.sev === 'warning') ? bad.map(s => s.v) : Object.fromEntries(bad.map(s => [s.v, s.sev]));
      }
      r.message = e.message;
      if (e.resolved_message) r.resolved_message = e.resolved_message;
      if (e.verify !== null && e.verify !== '') r.verify = e.verify;
      if (e.resend !== null && e.resend !== '') r.resend = e.resend;
      if (e.repeat !== null && String(e.repeat).trim() !== '') r.repeat = String(e.repeat).trim();
      if (e.silence_existing !== '') r.silence_existing = e.silence_existing === 'true';
      if (e.notify_band_change) r.notify_band_change = e.notify_band_change;
      if (e.contacts) r.contacts = list(e.contacts);
      if (e.drop_labels) r.drop_labels = list(e.drop_labels);
      if (e.rename_labels) r.rename_labels = map(e.rename_labels);
      if (e.useNotify) { r.notify = { bot_id: e.notify.bot_id, chat_id: e.notify.chat_id }; if (e.notify.topic_id !== '' && e.notify.topic_id !== null) r.notify.topic_id = isNaN(e.notify.topic_id) ? e.notify.topic_id : Number(e.notify.topic_id); }
      return r;
    },
    async lintRule(dirty = false) {
      if (!this.ed) return; if (dirty) this.edDirty = true;
      try {
        const samples = this.edSamples.split(/[,\s]+/).filter(Boolean);
        const r = await this.api('/api/rules/lint', { method: 'POST', body: { rule: this.toRule(this.ed), samples } });
        this.edLint = { ...r, preview: r.preview || [], checked: true };
      } catch (e) { this.edLint = { errors: [e.message], warnings: [], preview: [], internal: [], checked: true }; }
    },
    async saveRule() {
      const f = this.rulesData.files.find(x => x.file === this.ruleFile);
      const rules = f.rules.slice(); const r = this.toRule(this.ed);
      if (this.ruleIdx === null) rules.push(r); else rules[this.ruleIdx] = r;
      this.saving = true;
      try {
        const res = await this.api('/api/rules/' + encodeURIComponent(this.ruleFile), { method: 'PUT', body: { rules } });
        this.toast(this.t('saved') + ' ' + this.ruleFile + (res.warnings?.length ? ' (!)' : ''), 'success');
        const idx = this.ruleIdx === null ? rules.length - 1 : this.ruleIdx;
        await this.loadRules(); this.edDirty = false; this.openRule(this.ruleFile, idx);
      } catch (e) { this.fail(e); if (e.data?.errors) this.edLint.errors = e.data.errors; } finally { this.saving = false; }
    },
    deleteRule() {
      const title = this.ed?.title || this.edOld?.title;
      if (this.ruleIdx === null) { this.ed = null; this.edDirty = false; return; }
      this.confirm(this.t('delete'), this.t('r.delete.q', { t: title, f: this.ruleFile }), async () => {
        const f = this.rulesData.files.find(x => x.file === this.ruleFile);
        const rules = f.rules.filter((_, i) => i !== this.ruleIdx);
        try { await this.api('/api/rules/' + encodeURIComponent(this.ruleFile), { method: 'PUT', body: { rules } }); this.toast(this.t('deleted'), 'success'); this.ed = this.edOld = null; this.ruleIdx = null; this.edDirty = false; await this.loadRules(); }
        catch (e) { this.fail(e); }
      });
    },
    promptNewFile() {
      this.modalInput = '';
      this.modal = { title: this.t('r.newfile'), text: this.t('r.newfile.hint'), input: '', okLabel: this.t('ok'), danger: false,
        ok: async name => { this.modal = null; try { await this.api('/api/rules/files', { method: 'POST', body: { name } }); this.toast(this.t('created') + ' ' + name, 'success'); await this.loadRules(); } catch (e) { this.fail(e); } } };
    },
    testThisRule() { this.custom.useYaml = true; this.custom.ruleYaml = this.toYaml(this.toRule(this.ed)); this.switchTab('testlab'); },
    toYaml(obj, ind = 0) {
      const pad = ' '.repeat(ind); let out = '';
      const scalar = v => typeof v === 'string' ? (/^[\w .{}%/-]+$/.test(v) && !/^\d/.test(v) && !['true', 'false', 'null'].includes(v) ? v : JSON.stringify(v)) : String(v);
      for (const [k, v] of Object.entries(obj)) {
        if (Array.isArray(v)) {
          if (!v.length) { out += `${pad}${k}: []\n`; continue; }
          if (v.every(x => typeof x !== 'object')) { out += `${pad}${k}: [${v.map(scalar).join(', ')}]\n`; continue; }
          out += `${pad}${k}:\n`; for (const x of v) out += `${pad}  -\n` + this.toYaml(x, ind + 4);
        } else if (v && typeof v === 'object') {
          const flat = Object.values(v).every(x => typeof x !== 'object');
          out += flat ? `${pad}${k}: {${Object.entries(v).map(([a, b]) => `${a}: ${scalar(b)}`).join(', ')}}\n` : `${pad}${k}:\n` + this.toYaml(v, ind + 2);
        } else out += `${pad}${k}: ${scalar(v)}\n`;
      }
      return out;
    },

    // ------------------------------------------------------------ projects / console
    async loadProjects() {
      this.pj.loading = true;
      try { const r = await this.api('/api/projects'); this.pj.list = r.detail; this.pj.supervisor = r.supervisor; this.projects = r.projects; if (!this.pj.copyFrom) this.pj.copyFrom = this.project; }
      catch (e) { this.fail(e); } finally { this.pj.loading = false; }
    },
    async setEnabled(p, on) { try { await this.api(`/api/projects/${encodeURIComponent(p.name)}/enabled`, { method: 'POST', body: { enabled: on } }); this.toast(this.t('p.enable.note'), 'success'); await this.loadProjects(); } catch (e) { this.fail(e); } },
    async setDefaultProject(p) { try { await this.api(`/api/projects/${encodeURIComponent(p.name)}/default`, { method: 'POST' }); await this.loadProjects(); } catch (e) { this.fail(e); } },
    async createProject() {
      this.pj.busy = true;
      try { await this.api('/api/projects', { method: 'POST', body: { name: this.pj.newName, copy_from: this.pj.copyFrom } }); this.toast(this.t('created') + ' ' + this.pj.newName, 'success'); this.pj.newName = ''; await this.loadProjects(); }
      catch (e) { this.fail(e); } finally { this.pj.busy = false; }
    },
    deleteProject(p) {
      if (p.enabled) { this.toast(this.t('p.disable.first'), 'error'); return; }
      this.confirm(this.t('delete'), this.t('p.delete.q', { n: p.name }), async () => {
        try { await this.api(`/api/projects/${encodeURIComponent(p.name)}`, { method: 'DELETE' }); this.toast(this.t('deleted'), 'success'); if (this.project === p.name) { this.project = null; } await this.loadProjects(); if (!this.project) { this.project = this.pj.list[0]?.name; this.changeProject(); } }
        catch (e) { this.fail(e); }
      });
    },
    async loadConsole() { try { const c = await this.api('/api/console'); this.console = { ...c, dirty: false }; } catch (e) { this.fail(e); } },
    async saveConsole() {
      this.saving = true;
      try { await this.api('/api/console', { method: 'PUT', body: this.console }); this.toast(this.t('saved'), 'success'); await this.loadConsole(); this.me = await fetch('/api/me').then(r => r.json()).catch(() => this.me); this.appTitle = this.me.title || 'Alertmanager'; document.title = this.appTitle; }
      catch (e) { this.fail(e); } finally { this.saving = false; }
    },

    // ------------------------------------------------------------ silences
    async loadSilences() { this.sil.loading = true; try { const r = await this.api('/api/silences'); this.sil.list = r.silences; this.sil.now = r.now; } catch (e) { this.fail(e); } finally { this.sil.loading = false; } },
    async addSilence() {
      this.sil.busy = true;
      try {
        const body = { match: this.sil.match, rule: this.sil.rule, reason: this.sil.reason };
        if (this.sil.duration === 'custom') body.until = this.sil.until; else body.duration_seconds = Number(this.sil.duration);
        await this.api('/api/silences', { method: 'POST', body });
        this.toast(this.t('saved'), 'success'); this.sil.match = this.sil.rule = this.sil.reason = ''; await this.loadSilences();
      } catch (e) { this.fail(e); } finally { this.sil.busy = false; }
    },
    deleteSilence(s) { this.confirm(this.t('delete'), this.t('s.delete.q'), async () => { try { await this.api('/api/silences/' + s.id, { method: 'DELETE' }); await this.loadSilences(); } catch (e) { this.fail(e); } }); },

    // ------------------------------------------------------------ settings
    async loadSettings() {
      try {
        this.settings = await this.api('/api/settings'); this.setYaml = this.settings.yaml; this.setDirty = false;
        const d = JSON.parse(JSON.stringify(this.settings.default));
        const ensure = (o, path, dflt) => { let c = o; for (const k of path.slice(0, -1)) { if (!c[k] || typeof c[k] !== 'object') c[k] = {}; c = c[k]; } if (c[path.at(-1)] === undefined) c[path.at(-1)] = dflt; };
        ensure(d, ['startup', 'silence_existing'], true); ensure(d, ['notify_band_change'], 'up_only');
        ensure(d, ['rule_defaults', 'notify', 'bot_id'], ''); ensure(d, ['rule_defaults', 'verify'], 1); ensure(d, ['rule_defaults', 'resend'], 0);
        ensure(d, ['datasource_policy', 'proxies', 'enable'], false); ensure(d, ['datasource_policy', 'telegram_workers'], 4);
        ensure(d, ['msg', 'telegram_proxies', 'enable'], false); ensure(d, ['msg', 'default_bot', 'enable'], false); ensure(d, ['msg', 'form_msg'], 'text');
        ensure(d, ['msg', 'queue_max_age_seconds'], 900); ensure(d, ['msg', 'queue_max_size'], 1000);
        ensure(d, ['digest', 'threshold'], 5); ensure(d, ['digest', 'max_items'], 20);
        ensure(d, ['flapping', 'window_seconds'], 600); ensure(d, ['flapping', 'max_reopens'], 3); ensure(d, ['flapping', 'mute_seconds'], 1800);
        ensure(d, ['healthcheck', 'telegram', 'bot_id'], ''); ensure(d, ['healthcheck', 'enable'], false);
        ensure(d, ['logging', 'level'], 'info'); ensure(d, ['logging', 'rotate'], 'size'); ensure(d, ['logging', 'max_mb'], 10);
        ensure(d, ['logging', 'backups'], 7); ensure(d, ['logging', 'dir'], 'log'); ensure(d, ['logging', 'console'], true);
        ensure(d, ['database', 'type'], 'file');
        ensure(d, ['web', 'auth', 'username'], ''); ensure(d, ['web', 'auth', 'password'], ''); ensure(d, ['web', 'language'], 'en'); ensure(d, ['web', 'theme'], 'auto'); ensure(d, ['web', 'title'], 'Alertmanager');
        this.sd = d;
        this.setLists = { config_files: (d.config_files || []).join(', '), contacts: (d.rule_defaults.contacts || []).join(', '), drop_labels: (d.rule_defaults.drop_labels || []).join(', '),
          rename_labels: Object.entries(d.rule_defaults.rename_labels || {}).map(([a, b]) => a + '=' + b).join(', '), schedules: (d.healthcheck.schedules || []).map(s => typeof s === 'string' ? s : JSON.stringify(s)).join(', ') };
        const prom = d.datasources?.prometheus || {};
        const toRow = ep => {
          if (typeof ep !== 'object' || ep === null) return { endpoint: String(ep), priority: 0, maint: false, until: '', note: '' };
          const until = ep.maintenance_until ? String(ep.maintenance_until).slice(0, 16) : '';
          return { endpoint: ep.endpoint || '', priority: Number(ep.priority || 0), maint: !!ep.maintenance || !!until, until, note: ep.note || '' };
        };
        this.dsGroups = (Array.isArray(prom) ? [['DEFAULT', prom]] : Object.entries(prom)).map(([name, eps]) => ({ name, eps: (eps || []).map(toRow) }));
      } catch (e) { this.fail(e); }
    },
    async saveSettings() {
      this.saving = true;
      try {
        if (this.setMode === 'yaml') await this.api('/api/settings', { method: 'PUT', body: { yaml: this.setYaml } });
        else {
          const d = JSON.parse(JSON.stringify(this.sd)); const list = s => String(s || '').split(/[,\n]+/).map(x => x.trim()).filter(Boolean);
          d.config_files = list(this.setLists.config_files); d.rule_defaults.contacts = list(this.setLists.contacts); d.rule_defaults.drop_labels = list(this.setLists.drop_labels);
          d.rule_defaults.rename_labels = Object.fromEntries(list(this.setLists.rename_labels).filter(x => x.includes('=')).map(x => x.split('=').map(y => y.trim())));
          d.healthcheck.schedules = list(this.setLists.schedules);
          if (d.rule_defaults.repeat === '' || d.rule_defaults.repeat == null) delete d.rule_defaults.repeat;
          const fromRow = r => {
            const o = { endpoint: r.endpoint.trim() };
            if (Number(r.priority)) o.priority = Number(r.priority);
            if (r.maint) { if (r.until) o.maintenance_until = r.until.length === 16 ? r.until + ':00' : r.until; else o.maintenance = true; }
            if (r.note) o.note = r.note;
            return Object.keys(o).length === 1 ? o.endpoint : o;
          };
          d.datasources = { ...(d.datasources || {}), prometheus: Object.fromEntries(this.dsGroups.filter(g => g.name).map(g => [g.name, g.eps.filter(r => r.endpoint.trim()).map(fromRow)])) };
          for (const n of [d.rule_defaults.notify, d.msg.default_bot, d.healthcheck.telegram]) if (n && (n.topic_id === '' || n.topic_id === null)) delete n.topic_id;
          delete d.web;                       // console options live in projects.yml (Projects tab)
          await this.api('/api/settings', { method: 'PUT', body: { default: d } });
        }
        this.toast(this.t('c.saved'), 'success'); await this.loadSettings();
        this.me = await fetch('/api/me').then(r => r.json()).catch(() => this.me);
      } catch (e) { this.fail(e); } finally { this.saving = false; }
    },
    logHint() {
      const l = this.sd?.logging || {}; const keep = Number(l.backups || 0);
      if (l.rotate === 'none') return this.t('c.rot.none');
      if (l.rotate === 'daily') return this.t('c.rot.daily', { k: keep });
      return this.t('c.rot.size', { m: l.max_mb || 10, k: keep, t: Number(l.max_mb || 10) * (keep + 1) });
    },
    async loadLogs() {
      this.logs.loading = true;
      try {
        this.logs.data = await this.api(`/api/logs?file=${this.logs.file}&lines=${this.logs.lines}&q=${encodeURIComponent(this.logs.q)}`);
        this.$nextTick(() => { const el = this.$refs.logbox; if (el) el.scrollTop = el.scrollHeight; });
      } catch (e) { this.fail(e); } finally { this.logs.loading = false; }
    },
    followLogs() { clearInterval(this.logs.timer); if (this.logs.follow) this.logs.timer = setInterval(() => { if (this.tab === 'settings') this.loadLogs(); }, 3000); },
    async testTelegram(n) {
      this.tgTesting = true;
      try { const r = await this.api('/api/test/telegram', { method: 'POST', body: { bot_id: n.bot_id, chat_id: n.chat_id, topic_id: n.topic_id } }); this.toast(r.ok ? this.t('c.tgtest.ok') : 'Telegram: ' + (r.response?.description || r.status), r.ok ? 'success' : 'error'); }
      catch (e) { this.fail(e); } finally { this.tgTesting = false; }
    },

    // ------------------------------------------------------------ test lab
    async loadPresets() { try { this.presets = (await this.api('/api/testlab/presets')).presets; } catch (e) { this.fail(e); } },
    get presetGroups() { const g = {}; for (const p of this.presets) { const k = p.name.split('/')[0]; (g[k] = g[k] || []).push(p); } return Object.entries(g); },
    resetRun(mode, name) { this.tl = { mode, running: true, status: null, ticks: [], total: 0, series: [], rule: null, logs: [], name, preset: null, expected: [], got: [] }; },
    async runCase(p) {
      if (this.tl.running) return;
      this.resetRun('case', p.name); this.tl.preset = p.index; this.tl.expected = p.expect;
      try { const r = await this.api('/api/testlab/run', { method: 'POST', body: { mode: 'case', index: p.index } }); this.poll(r.job); } catch (e) { this.fail(e); this.tl.running = false; }
    },
    async runCustom() {
      if (this.tl.running) return;
      const spec = { series: this.custom.series.map(s => ({ labels: s.labels, values: s.values })), tick_ms: this.custom.tick_ms, override: {} };
      if (this.custom.useYaml) spec.rule_yaml = this.custom.ruleYaml; else spec.title = this.custom.title;
      if (this.custom.verify) spec.override.verify = this.custom.verify;
      if (this.custom.silence) spec.override.silence_existing = this.custom.silence === 'true';
      if (this.custom.band) spec.override.notify_band_change = this.custom.band;
      if (this.custom.restart_at) spec.restart_at = this.custom.restart_at;
      this.resetRun('custom', this.t('l.custom') + ': ' + (this.custom.useYaml ? 'YAML' : this.custom.title));
      try { const r = await this.api('/api/testlab/run', { method: 'POST', body: { mode: 'custom', spec } }); this.poll(r.job); } catch (e) { this.fail(e); this.tl.running = false; }
    },
    async runSuite() {
      if (this.tl.running) return;
      this.resetRun('suite', this.t('l.suite')); this.suite = { total: this.presets.length + 2, done: 0, pass: 0, fail: 0, results: {}, lines: [] };
      try { const r = await this.api('/api/testlab/run', { method: 'POST', body: { mode: 'suite' } }); this.poll(r.job); } catch (e) { this.fail(e); this.tl.running = false; }
    },
    async poll(job) {
      let offset = 0;
      const step = async () => {
        let r;
        try { r = await this.api(`/api/testlab/jobs/${job}?offset=${offset}`); } catch (e) { this.fail(e); this.tl.running = false; return; }
        offset = r.offset;
        for (const l of r.lines) this.consume(l);
        if (r.status === 'running') setTimeout(step, 350);
        else { this.tl.running = false; if (r.status === 'failed' && !this.tl.status) this.tl.status = 'FAIL'; }
      };
      step();
    },
    consume(l) {
      if (l.type === 'start') { this.tl.total = l.ticks; this.tl.rule = l.rule; this.tl.series = l.series; }
      else if (l.type === 'tick') this.tl.ticks.push(l);
      else if (l.type === 'done') { this.tl.status = l.status; if (l.expected) { this.tl.expected = l.expected; this.tl.got = l.got; } if (this.tl.mode === 'suite') this.suite.done = this.suite.total; }
      else if (l.type === 'case') { this.suite.lines.push(l); this.suite.done++; this.suite.results[l.name] = l.status; if (l.status === 'PASS') this.suite.pass++; else this.suite.fail++; }
      else if (l.type === 'error') { this.tl.logs.push(l.error); this.tl.status = 'FAIL'; }
      else if (l.type === 'log') this.tl.logs.push(l.line);
    },
    lineSvg(tl) {
      const W = 1000, H = this.chartH, L = 52, R = 56, T = 22, B = 30, n = tl.total || tl.ticks.length;
      const vals = []; for (const t of tl.ticks) for (const v of Object.values(t.values)) if (v !== null) vals.push(v);
      const thr = (tl.rule?.thresholds || []).map(t => Number(t[0]));
      const all = [...vals, ...thr]; let lo = Math.min(0, ...all), hi = Math.max(1, ...all);
      if (all.length && Math.min(...all) > 0) { const span = hi - Math.min(...all) || 1; lo = Math.max(0, Math.min(...all) - span * 0.25); }
      hi = hi + (hi - lo) * 0.12;
      const fmtTick = v => (hi - lo) >= 5 ? String(Math.round(v)) : String(Math.round(v * 100) / 100);
      const fmtVal = v => Number.isInteger(v) ? String(v) : String(Math.round(v * 100) / 100);
      const step = (W - L - R) / Math.max(1, n - 1);
      const x = i => L + (i - 1) * step, y = v => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
      let s = `<svg class="chart" viewBox="0 0 ${W} ${H}">`;
      for (const t of tl.ticks) if (t.down) s += `<rect class="down" x="${x(t.tick) - step / 2}" y="${T}" width="${step}" height="${H - T - B}"/>`;
      for (let k = 0; k <= 4; k++) { const v = lo + (hi - lo) * k / 4; s += `<line class="grid" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${fmtTick(v)}</text>`; }
      let lastY = -99;
      for (const t of [...thr].sort((p, q) => q - p)) {
        const crit = (tl.rule?.levels?.[t] || '') === 'critical'; const ty = y(t);
        let ly = ty + 4; if (ly - lastY < 13) ly = lastY + 13; lastY = ly;
        s += `<line class="thr ${crit ? 'critical' : ''}" x1="${L}" x2="${W - R}" y1="${ty}" y2="${ty}"/><text class="thr-label ${crit ? 'critical' : ''}" x="${W - R + 6}" y="${ly}" text-anchor="start">${t}</text>`;
      }
      s += `<line class="axis" x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}"/>`;
      const every = Math.ceil(n / 24);
      for (let i = 1; i <= n; i += every) s += `<text x="${x(i)}" y="${H - 9}" text-anchor="middle">t${i}</text>`;
      tl.series.forEach((name, si) => {
        let d = '', pen = false;
        for (const t of tl.ticks) { const v = t.values[name]; if (v === null || v === undefined) { pen = false; continue; } d += (pen ? 'L' : 'M') + x(t.tick).toFixed(1) + ' ' + y(v).toFixed(1) + ' '; pen = true; }
        s += `<path class="line" d="${d}" style="stroke:${this.seriesColor(si)}"/>`;
        let prev = null;
        for (const t of tl.ticks) {
          const v = t.values[name]; if (v === null || v === undefined) { prev = null; continue; }
          s += `<circle cx="${x(t.tick)}" cy="${y(v)}" r="3.5" fill="${this.seriesColor(si)}"><title>t${t.tick} ${name}: ${v}</title></circle>`;
          if (n <= 40 || v !== prev) s += `<text class="val" x="${x(t.tick)}" y="${y(v) - 10 - si * 12}" text-anchor="middle" style="fill:${this.seriesColor(si)}">${fmtVal(v)}</text>`;
          prev = v;
        }
      });
      for (const t of tl.ticks) t.messages.forEach((m, mi) => {
        const name = tl.series.find(nm => t.values[nm] !== null && t.values[nm] !== undefined) || tl.series[0];
        const v = t.values[name]; const cy = v === null || v === undefined ? T + 8 : y(v);
        s += `<circle class="mark ${this.sevClass(m.severity)}" cx="${x(t.tick)}" cy="${cy}" r="${9 + mi * 4}"><title>t${t.tick} ${m.severity}: ${m.message}</title></circle>`;
      });
      return s + '</svg>';
    },
  };
}
