// Privacy policy, terms of use and support (privacy.html, terms.html, support.html). Each page
// holds its text in both languages and CSS shows the one <html lang> names; this file switches
// language and theme, and fills in what comes from the server: the contact address
// (ZASYA_CONTACT_EMAIL), the company that runs the service (company.txt) and, on the privacy page,
// the protections this server has switched on and where its map tiles come from (all from
// /api/meta). The app opens these pages as privacy.html?lang=en (or mn) to match its own language;
// theme-init.js applies that before first paint.
// Standalone like account.js: it shares only i18n.js, auth-rules.js and styles.css.
(() => {
  'use strict';

  const API = ''; // same origin as the server
  const rules = window.ZasyaAuth;

  const $ = (sel) => document.querySelector(sel);
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
  };

  // ?lang= (a link from the app) wins over the saved language, for this visit only.
  const asked = new URLSearchParams(location.search).get('lang');
  const state = {
    lang: window.I18N[asked] ? asked : store.get('zasya_lang', 'mn'),
    theme: store.get('zasya_theme', 'light'),
    meta: null,       // /api/meta, once it has answered
    metaFailed: false,
  };
  if (!window.I18N[state.lang]) state.lang = 'mn';
  const page = { terms: 'terms_of_use', support: 'support' }[document.body.dataset.page] || 'privacy_policy';

  // ---------------------------------------------------------------- i18n (same helpers as app.js)
  const dict = () => window.I18N[state.lang] || window.I18N.mn;
  function t(key, vars = {}) {
    let s = dict()[key] ?? window.I18N.en[key] ?? key;
    for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(v);
    return s;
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
    document.documentElement.lang = state.lang; // shows this language's text (styles.css .legal)
    document.title = `${t(page)} · ${t('app_name')}`;
    document.querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.dataset.t); });
    document.querySelectorAll('.seg button').forEach((b) => b.classList.toggle('on', b.dataset.lang === state.lang));
    // Links between the pages keep the language shown (it may have come from ?lang=).
    document.querySelectorAll('a[href^="privacy.html"], a[href^="terms.html"], a[href^="support.html"]').forEach((a) => {
      a.setAttribute('href', `${a.getAttribute('href').split('?')[0]}?lang=${state.lang}`);
    });
    applyTheme();
    renderServer();
  }

  // ---------------------------------------------------------------- from the server
  // The contact address as a mailto: link; not set, a line asking the operator to set it.
  function renderContact(el) {
    const raw = typeof state.meta?.contact_email === 'string' ? state.meta.contact_email.trim() : '';
    const email = rules.validEmail(raw) ? raw : '';
    el.classList.toggle('unset', !email);
    if (email) {
      const a = document.createElement('a');
      a.href = `mailto:${email}`;
      a.textContent = email;
      el.replaceChildren(a);
    } else {
      el.textContent = state.meta ? t('contact_unset') : state.metaFailed ? t('legal_unknown') : '…';
    }
  }

  // "tile.openstreetmap.org (© OpenStreetMap contributors)": the host the map pictures come from
  // and the attribution's text (the attribution is HTML: parsed inertly, shown as text only).
  function tilesText(m) {
    const url = typeof m.tile_url === 'string' ? m.tile_url : '';
    let host = '';
    try { host = new URL(url.replace('{s}.', '')).host; } catch { /* not a URL */ }
    const html = typeof m.tile_attribution === 'string' ? m.tile_attribution : '';
    const credit = new DOMParser().parseFromString(html, 'text/html').body.textContent.replace(/\s+/g, ' ').trim();
    if (!host) return credit || t('legal_unknown');
    return credit ? `${host} (${credit})` : host;
  }

  // One detail of the company that runs the service (company.txt): data-co="name" | "register" |
  // "address" | "phone". Name and address in the language of the text around it (each page holds
  // both), the other language when that one is empty; the phone as a tel: link. The phone is
  // optional: without one its row (the <dt> before it too) is left out.
  function renderCompany(el) {
    const co = state.meta?.company || {};
    const field = el.dataset.co;
    const lang = el.closest('[lang]')?.getAttribute('lang') === 'en' ? 'en' : 'mn';
    const other = lang === 'en' ? 'mn' : 'en';
    const pick = (v) => (typeof v === 'string' ? v.trim() : '');
    const value = field === 'name' || field === 'address'
      ? pick(co[`${field}_${lang}`]) || pick(co[`${field}_${other}`])
      : pick(co[field]);
    const hide = field === 'phone' && !value && !!state.meta;
    el.hidden = hide;
    if (el.previousElementSibling?.tagName === 'DT') el.previousElementSibling.hidden = hide;
    el.classList.toggle('unset', !value);
    if (!value) {
      el.textContent = state.meta ? t('company_unset') : state.metaFailed ? t('legal_unknown') : '…';
    } else if (field === 'phone' && /^\+?[\d\s()-]{5,}$/.test(value)) {
      const a = document.createElement('a');
      a.href = `tel:${value.replace(/[^\d+]/g, '')}`;
      a.textContent = value;
      el.replaceChildren(a);
    } else {
      el.textContent = value;
    }
  }

  function renderServer() {
    document.querySelectorAll('[data-contact]').forEach(renderContact);
    document.querySelectorAll('[data-co]').forEach(renderCompany);
    const m = state.meta;
    const mod = m?.moderation || {};
    document.querySelectorAll('[data-now]').forEach((el) => {
      const what = el.dataset.now;
      if (!m) el.textContent = state.metaFailed ? t('legal_unknown') : '…';
      else if (what === 'tiles') el.textContent = tilesText(m);
      else el.textContent = t(mod[what] ? 'legal_on' : 'legal_off');
    });
  }

  async function loadMeta() {
    try {
      const res = await fetch(`${API}/api/meta`, { cache: 'no-store', credentials: 'omit' });
      if (!res.ok) throw new Error(res.statusText);
      state.meta = await res.json();
    } catch (e) {
      state.metaFailed = true;
      console.error(e);
    }
    renderServer();
  }

  // ---------------------------------------------------------------- events
  $('#themeBtn').addEventListener('click', () => {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    store.set('zasya_theme', state.theme);
    applyTheme();
  });
  document.querySelectorAll('.seg button[data-lang]').forEach((b) => b.addEventListener('click', () => {
    state.lang = b.dataset.lang;
    store.set('zasya_lang', state.lang);
    applyStaticText();
  }));

  applyStaticText();
  loadMeta();
})();
