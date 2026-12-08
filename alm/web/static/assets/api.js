/* REST client: CSRF header, JSON errors -> toasts, 401 -> login, must_change -> change-password, project selector. */
(function () {
  'use strict';
  var store = {
    get: function (k, d) { try { return localStorage.getItem(k) || d; } catch (e) { return d; } },
    set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) { /* storage may be blocked */ } }
  };
  window.store = store;
  var q = new URLSearchParams(location.search);
  var project = q.get('project') || store.get('alm-project', '');
  if (q.get('project')) store.set('alm-project', q.get('project'));
  var csrf = '';
  var onLogin = /\/(login|change-password)\.html$/.test(location.pathname);

  function ApiError(status, err) {
    this.status = status; this.code = (err && err.code) || 'error'; this.message = (err && err.message) || 'Request failed'; this.details = err && err.details;
  }
  ApiError.prototype = Object.create(Error.prototype);

  function url(path, params) {
    var u = new URLSearchParams();
    Object.keys(params || {}).forEach(function (k) {
      var v = params[k]; if (v !== undefined && v !== null && v !== '' && v !== false) u.set(k, v === true ? '1' : v);
    });
    if (project && !u.has('project')) u.set('project', project);
    var s = u.toString();
    return path + (s ? '?' + s : '');
  }

  function toLogin() {
    if (/\/login\.html$/.test(location.pathname)) return;
    location.href = '/login.html?next=' + encodeURIComponent(location.pathname + location.search);
  }

  function call(method, path, body, opts) {
    opts = opts || {};
    var init = { method: method, credentials: 'same-origin', headers: { 'Accept': 'application/json' } };
    if (method !== 'GET') {
      if (csrf) init.headers['X-ALM-CSRF'] = csrf;
      if (opts.raw) { init.headers['Content-Type'] = 'application/octet-stream'; init.body = body; }
      else { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body || {}); }
    }
    return fetch(url(path, method === 'GET' ? body : opts.params), init).then(function (r) {
      return r.text().then(function (txt) {
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch (e) { data = null; }
        if (r.ok) return data;
        var err = new ApiError(r.status, data && data.error);
        if (r.status === 401 && !opts.noRedirect) { toLogin(); }
        else if (err.code === 'must_change_password' && !onLogin) { location.href = '/change-password.html'; }
        else if (!opts.quiet && window.toast) window.toast(err.message, 'err');
        throw err;
      });
    }, function () {
      var err = new ApiError(0, { code: 'network', message: window.T ? window.T('Network error: the console cannot be reached') : 'Network error' });
      if (!opts.quiet && window.toast) window.toast(err.message, 'err');
      throw err;
    });
  }

  window.API = {
    get: function (p, params, o) { return call('GET', p, params, o); },
    post: function (p, b, o) { return call('POST', p, b, o); },
    put: function (p, b, o) { return call('PUT', p, b, o); },
    upload: function (p, file, params) { return call('POST', p, file, { raw: true, params: params }); },
    del: function (p, b, o) { return call('DELETE', p, b, o); },
    me: function (o) { return call('GET', '/api/me', null, o).then(function (m) { csrf = m.csrf || ''; return m; }); },
    setCsrf: function (t) { csrf = t || ''; },
    project: function () { return project; },
    setProject: function (p) { project = p || ''; store.set('alm-project', project); },
    enc: encodeURIComponent,
    ApiError: ApiError
  };
})();
