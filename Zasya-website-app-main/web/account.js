// Zasya account page (account.html): where the links in Zasya's emails land.
//   #verify=<token>  confirm an email address (at once, no password)
//   #reset=<token>   choose a new password
//   (nothing)        ask for a password-reset link, or for a new confirmation email
// The token travels in the #fragment, which browsers never send to a server or in a Referer.
// It is taken out of the address bar and this history entry at once and kept in memory only.
// Standalone like admin.js: it shares only i18n.js, auth-rules.js and styles.css.
(() => {
  'use strict';

  const API = ''; // same origin as the server
  const TOKEN_RE = /^[A-Za-z0-9_-]{20,128}$/; // same check as the server (secrets.token_urlsafe(32): 43 characters)
  const VIEWS = ['verify', 'reset', 'forgot', 'resend'];
  const rules = window.ZasyaAuth;

  const $ = (sel) => document.querySelector(sel);
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
  };

  const state = {
    lang: store.get('zasya_lang', 'mn'),
    theme: store.get('zasya_theme', 'light'),
    view: null,
    verifyToken: '',   // memory only, until the address is confirmed
    resetToken: '',    // memory only, until the new password is saved
    tried: false,      // the reset form was submitted once: unmet rules now show as errors
    serverFailed: [],  // rule codes the server rejected for the password as typed
    pwShown: false,
    busy: false,
  };
  if (!window.I18N[state.lang]) state.lang = 'mn';

  // ---------------------------------------------------------------- i18n (same helpers as app.js)
  const dict = () => window.I18N[state.lang] || window.I18N.mn;
  function t(key, vars = {}) {
    let s = dict()[key] ?? window.I18N.en[key] ?? key;
    for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(v);
    return s;
  }
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // Messages are kept as i18n keys (data-msg) so switching language translates them again.
  function say(el, key) {
    el.dataset.msg = key || '';
    el.textContent = key ? t(key) : '';
    el.hidden = !key;
  }

  // ---------------------------------------------------------------- API
  async function post(path, body) {
    let res;
    try {
      res = await fetch(API + path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        cache: 'no-store',
        credentials: 'same-origin',
      });
    } catch {
      throw Object.assign(new Error('network'), { status: 0, code: 'network' });
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw Object.assign(new Error(data.message || res.statusText), { status: res.status, code: data.error || '', data });
    return data;
  }

  function errorKey(e) {
    if (e.status === 429) return 'err_rate_limited';
    if (e.code === 'bad_email') return 'err_bad_email';
    if (e.code === 'token_invalid') return 'err_token_invalid';
    if (e.code === 'weak_password') return 'err_weak_password';
    return 'load_error';
  }

  // ---------------------------------------------------------------- views
  function show(view) {
    state.view = view;
    for (const v of VIEWS) $(`#${v}View`).hidden = v !== view;
  }

  // A used or expired link: say so above the form that gets a new one.
  function linkInvalid(view) {
    for (const v of ['forgot', 'resend']) say($(`#${v}View [data-notice]`), v === view ? 'err_token_invalid' : '');
    openEmailForm(view);
  }

  function openEmailForm(view) {
    show(view);
    say($(`#${view}Error`), '');
    say($(`#${view}Sent`), '');
    $(`#${view}Email`).focus();
  }

  function applyTheme() {
    document.documentElement.dataset.theme = state.theme;
    const btn = $('#themeBtn');
    const label = t(state.theme === 'dark' ? 'theme_light' : 'theme_dark');
    btn.setAttribute('aria-pressed', state.theme === 'dark');
    btn.setAttribute('aria-label', label);
    btn.title = label;
  }

  function applyStaticText() {
    document.documentElement.lang = state.lang;
    document.title = `${t('account')} · ${t('app_name')}`;
    document.querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.dataset.t); });
    document.querySelectorAll('[data-msg]').forEach((el) => { if (el.dataset.msg) el.textContent = t(el.dataset.msg); });
    document.querySelectorAll('.seg button').forEach((b) => b.classList.toggle('on', b.dataset.lang === state.lang));
    applyTheme();
    setPwShown(state.pwShown);
    renderRules();
  }

  // Show / hide both password fields. Always hidden again before the password is sent.
  function setPwShown(on) {
    state.pwShown = on;
    document.querySelectorAll('[data-pw-toggle]').forEach((b) => {
      for (const id of b.dataset.pwToggle.split(' ')) {
        const input = document.getElementById(id);
        if (input) input.type = on ? 'text' : 'password';
      }
      b.textContent = t(on ? 'pw_hide' : 'pw_show');
      b.setAttribute('aria-label', t(on ? 'pw_hide_label' : 'pw_show_label'));
    });
  }

  // ---------------------------------------------------------------- routing
  function route() {
    const m = location.hash.match(/^#(verify|reset)=([^&]*)/);
    if (!m) {
      if (!state.view) openEmailForm('forgot');
      return;
    }
    // Out of the address bar and this history entry before anything else happens.
    history.replaceState(null, '', location.pathname + location.search);
    let token = '';
    try { token = decodeURIComponent(m[2]); } catch { /* malformed: rejected as invalid below */ }
    if (m[1] === 'verify') startVerify(token);
    else startReset(token);
  }

  // ---------------------------------------------------------------- #verify=<token>
  // Opening the link is enough: the page posts the token at once and says so. Whoever got the
  // email without signing up can take the account over with "Forgot password?" (that note shows
  // once the address is confirmed).
  function startVerify(token) {
    state.verifyToken = '';
    if (!TOKEN_RE.test(token)) { linkInvalid('resend'); return; }
    state.verifyToken = token;
    show('verify');
    submitVerify();
  }

  async function submitVerify() {
    if (state.busy || !state.verifyToken) return;
    state.busy = true;
    say($('#verifyError'), '');
    $('#verifyRetry').hidden = true;
    $('#verifyNotYou').hidden = true;
    say($('#verifyMsg'), 'verifying');
    $('#verifyMsg').className = 'acct-msg';
    try {
      await post('/api/auth/verify-email', { token: state.verifyToken });
      state.verifyToken = '';
      say($('#verifyMsg'), 'email_verified_ok');
      $('#verifyMsg').className = 'acct-msg ok';
      $('#verifyNotYou').hidden = false;
      $('#verifyMsg').focus();
    } catch (e) {
      say($('#verifyMsg'), '');
      if (e.code === 'token_invalid') {
        state.verifyToken = '';
        linkInvalid('resend');
        return;
      }
      // A limit or no network: the link is still good, so it can be tried again.
      say($('#verifyError'), errorKey(e));
      $('#verifyRetry').hidden = false;
      $('#verifyBtn').focus();
    } finally {
      state.busy = false;
    }
  }

  // ---------------------------------------------------------------- #reset=<token>
  function startReset(token) {
    state.resetToken = '';
    if (!TOKEN_RE.test(token)) { linkInvalid('forgot'); return; }
    state.resetToken = token;
    state.tried = false;
    state.serverFailed = [];
    $('#resetForm').reset();
    $('#resetForm').hidden = false;
    say($('#resetDone'), '');
    say($('#resetError'), '');
    setPwShown(false);
    renderRules();
    show('reset');
    $('#newPw').focus();
  }

  // Live checklist of the password rules. Unmet rules turn into errors after the first try.
  function renderRules() {
    const list = $('#pwRules');
    const pw = $('#newPw').value;
    const failed = new Set([...rules.passwordFailures(pw), ...state.serverFailed]);
    list.innerHTML = rules.PASSWORD_RULES.map((code) => {
      let cls = '';
      if (failed.has(code)) cls = state.tried || state.serverFailed.includes(code) ? 'bad' : '';
      else if (pw) cls = 'ok';
      const status = t(cls === 'ok' ? 'pw_rule_met' : 'pw_rule_unmet');
      return `<li class="${cls}">${esc(t(`pw_rule_${code}`))}<span class="sr-only"> (${esc(status)})</span></li>`;
    }).join('');
  }

  async function submitReset() {
    if (state.busy || !state.resetToken) return;
    const pw = $('#newPw').value;
    const again = $('#repeatPw').value;
    state.tried = true;
    renderRules();
    if (rules.passwordFailures(pw).length) { say($('#resetError'), 'err_weak_password'); $('#newPw').focus(); return; }
    if (pw !== again) { say($('#resetError'), 'passwords_differ'); $('#repeatPw').focus(); return; }
    say($('#resetError'), '');
    setPwShown(false);
    state.busy = true;
    $('#resetBtn').disabled = true;
    try {
      await post('/api/auth/password-reset/confirm', { token: state.resetToken, password: pw });
      state.resetToken = '';
      $('#resetForm').reset();
      $('#resetForm').hidden = true;
      say($('#resetDone'), 'reset_done');
      $('#resetDone').focus();
    } catch (e) {
      if (e.code === 'token_invalid') {
        state.resetToken = '';
        $('#resetForm').reset();
        linkInvalid('forgot');
      } else {
        if (e.code === 'weak_password') {
          const codes = Array.isArray(e.data?.failed) ? e.data.failed : [];
          state.serverFailed = codes.filter((c) => rules.PASSWORD_RULES.includes(c));
          renderRules();
        }
        say($('#resetError'), errorKey(e));
      }
    } finally {
      state.busy = false;
      $('#resetBtn').disabled = false;
    }
  }

  // ---------------------------------------------------------------- email forms
  // Both answer the same whether or not an account uses the address (no account enumeration),
  // so the page always shows the same "if an account exists, we sent a link" message.
  const EMAIL_FORMS = {
    forgot: { path: '/api/auth/password-reset/request', sent: 'reset_sent' },
    resend: { path: '/api/auth/resend-verification', sent: 'resend_sent' },
  };

  async function sendEmailForm(view) {
    const conf = EMAIL_FORMS[view];
    const input = $(`#${view}Email`);
    const btn = $(`#${view}Btn`);
    if (btn.disabled) return;
    const email = rules.normEmail(input.value);
    say($(`#${view}Error`), '');
    say($(`#${view}Sent`), '');
    if (!rules.validEmail(email)) { say($(`#${view}Error`), 'err_bad_email'); input.focus(); return; }
    btn.disabled = true;
    try {
      await post(conf.path, { email });
      say($(`#${view}View [data-notice]`), '');
      say($(`#${view}Sent`), conf.sent);
    } catch (e) {
      say($(`#${view}Error`), errorKey(e));
    } finally {
      btn.disabled = false;
    }
  }

  // ---------------------------------------------------------------- events
  $('#resetForm').addEventListener('submit', (e) => { e.preventDefault(); submitReset(); });
  $('#newPw').addEventListener('input', () => {
    state.serverFailed = []; // those were for the password as it was
    renderRules();
    if (state.tried && !rules.passwordFailures($('#newPw').value).length && $('#resetError').dataset.msg === 'err_weak_password') {
      say($('#resetError'), '');
    }
  });
  $('#repeatPw').addEventListener('input', () => {
    if ($('#resetError').dataset.msg === 'passwords_differ' && $('#repeatPw').value === $('#newPw').value) say($('#resetError'), '');
  });
  document.querySelectorAll('[data-pw-toggle]').forEach((b) => b.addEventListener('click', () => setPwShown(!state.pwShown)));
  $('#verifyBtn').addEventListener('click', submitVerify);
  for (const view of Object.keys(EMAIL_FORMS)) {
    $(`#${view}Form`).addEventListener('submit', (e) => { e.preventDefault(); sendEmailForm(view); });
  }
  document.querySelectorAll('[data-view]').forEach((b) => b.addEventListener('click', () => {
    const view = b.dataset.view;
    // Carry a typed address over to the other form.
    const from = state.view && EMAIL_FORMS[state.view] ? $(`#${state.view}Email`).value : '';
    say($(`#${view}View [data-notice]`), '');
    if (from && !$(`#${view}Email`).value) $(`#${view}Email`).value = from;
    openEmailForm(view);
  }));
  // A second link opened in this same tab only changes the fragment.
  window.addEventListener('hashchange', route);

  $('#themeBtn').addEventListener('click', () => {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    store.set('zasya_theme', state.theme);
    applyTheme();
  });
  document.querySelectorAll('.seg button').forEach((b) => b.addEventListener('click', () => {
    state.lang = b.dataset.lang;
    store.set('zasya_lang', state.lang);
    applyStaticText();
  }));

  // ---------------------------------------------------------------- boot
  applyStaticText();
  route();
})();
