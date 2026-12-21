// Zasya moderator page (admin.html). Standalone: it shares only i18n.js, auth-rules.js and
// styles.css with the other pages. Moderators sign in with their personal account (client
// "web"): the session is an HttpOnly cookie that no script can read, and the per-session CSRF
// token is kept in memory only and sent as X-CSRF-Token on every POST. A reload restores both
// from GET /api/auth/me. No token is ever put in a URL, localStorage or sessionStorage.
(() => {
  'use strict';

  const API = ''; // same origin as the server
  // Queues: fix photos to check, reported posts (whole issues), reported photos, hidden photos,
  // photos the AI check missed, rejected uploads, every post; then the Users tab.
  const QUEUE_TABS = ['fixes', 'reported', 'flagged', 'hidden', 'unchecked', 'rejections', 'all'];
  const TABS = [...QUEUE_TABS, 'users'];
  const HOT_TABS = ['fixes', 'reported', 'flagged', 'unchecked']; // work waiting for a moderator
  const FLAG_REASONS = ['person', 'not_hazard', 'inappropriate', 'other'];
  const ISSUE_FLAG_REASONS = ['fake', 'duplicate', 'wrong_place', 'inappropriate', 'other'];
  const FIX_REJECT_REASONS = ['not_fixed', 'different_place', 'unclear', 'inappropriate'];
  const AI_VERDICTS = ['fixed', 'not_fixed', 'different_place', 'unclear'];
  const AI_STATES = ['approved', 'unchecked', 'skipped'];
  const REJECT_REASONS = ['person_main_subject', 'not_a_hazard', 'inappropriate', 'screenshot_or_meme', 'unclear',
    'inappropriate_text'];
  const ACTIONS = ['approve', 'hide', 'restore', 'delete', 'delete_issue', 'keep', 'fix_approve', 'fix_reject', 'fix_dismiss'];
  const USER_ACTIONS = ['ban', 'unban'];
  // Why a post was removed or an account banned: told to the person (server.py REMOVAL_REASONS, BAN_REASONS).
  const REMOVAL_REASONS = ['not_hazard', 'person', 'inappropriate', 'fake', 'duplicate', 'wrong_place', 'other'];
  const BAN_REASONS = ['spam', 'abuse', 'fake', 'other'];
  const USERS_LIMIT = 50; // the server returns at most this many search results
  const rules = window.ZasyaAuth;

  const $ = (sel) => document.querySelector(sel);
  // Same localStorage format as app.js, so language and theme carry over from the public site.
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
  };
  // The shared admin token is retired: drop one an older version of this page left in this tab.
  try { sessionStorage.removeItem('zasya_admin_token'); } catch { /* storage blocked */ }
  const tabFromHash = () => (TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : null);
  const freshUsers = () => ({ items: [], loaded: false, loading: false, error: false });

  const state = {
    lang: store.get('zasya_lang', 'mn'),
    theme: store.get('zasya_theme', 'light'),
    user: null,           // the signed-in account (User JSON from the server)
    csrf: '',             // this session's CSRF token: memory only
    gen: 0,               // bumped on every sign-in and sign-out; late answers for an older session are dropped
    view: 'boot',         // boot | login | notmod | board
    tab: tabFromHash() || 'fixes',
    summary: null,
    items: [],
    itemsKind: null,      // which tab `items` were loaded for
    more: false,          // All posts: older posts can be loaded (the last page was full)
    loadingMore: false,   // ... and they are on their way
    loading: false,
    error: false,
    busy: new Set(),      // rows with an action in flight ('<tab>:<rowKey>')
    rejectOpen: null,     // the fix whose "Why reject it?" reasons are showing
    reopening: false,     // "Reopen" (a fixed issue by its number) is on its way
    users: freshUsers(),  // the Users tab's search results
    busyUsers: new Set(), // user ids with a ban / unban in flight
    pwShown: false,
    signingOut: false,
  };
  if (!window.I18N[state.lang]) state.lang = 'mn';

  // ---------------------------------------------------------------- i18n (same helpers as app.js)
  const dict = () => window.I18N[state.lang] || window.I18N.mn;
  function t(key, vars = {}) {
    let s = dict()[key] ?? window.I18N.en[key] ?? key;
    for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(v);
    return s;
  }
  // Own keys only: a custom tag like 'constructor' must not find Object.prototype.constructor.
  const own = (table, key) => (Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined);
  const tagLabel = (tag) => own(dict().tag_label, tag) || own(window.I18N.en.tag_label, tag) || String(tag).replace(/-/g, ' ');
  const place = (name) => (name ? own(dict().place, name) || name : '');
  function areaLabel(i) {
    if (!i.district) return place(i.province);
    return `${place(i.province)}, ${place(i.district)}${dict().district_suffix}`;
  }
  const MN_UNITS = { year: 'жилийн', month: 'сарын', week: 'долоо хоногийн', day: 'өдрийн', hour: 'цагийн', minute: 'минутын' };
  function timeAgo(iso) {
    const secs = (Date.parse(iso) - Date.now()) / 1000;
    if (Number.isNaN(secs)) return '';
    const units = [['year', 31536000], ['month', 2592000], ['week', 604800], ['day', 86400], ['hour', 3600], ['minute', 60]];
    const hit = units.find(([, s]) => Math.abs(secs) >= s);
    if (state.lang === 'mn') {
      if (!hit) return 'дөнгөж сая';
      const n = Math.round(Math.abs(secs) / hit[1]);
      if (hit[0] === 'day' && n === 1) return 'өчигдөр';
      return `${n} ${MN_UNITS[hit[0]]} өмнө`;
    }
    const rtf = new Intl.RelativeTimeFormat('en', { numeric: 'auto' });
    return hit ? rtf.format(Math.round(secs / hit[1]), hit[0]) : rtf.format(0, 'minute');
  }
  function fmtDateTime(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleString(state.lang === 'mn' ? 'mn-MN' : 'en-GB',
      { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  }
  function fmtDate(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleDateString(state.lang === 'mn' ? 'mn-MN' : 'en-GB', { year: 'numeric', month: 'short', day: 'numeric' });
  }
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const int = (v) => (Number.isFinite(Number(v)) ? Math.trunc(Number(v)) : 0);

  // ---------------------------------------------------------------- API
  // Same origin, so the browser attaches the session cookie itself. POSTs carry the CSRF token.
  async function request(path, { method = 'GET', body } = {}) {
    const headers = {};
    if (method === 'POST') {
      headers['Content-Type'] = 'application/json';
      if (state.csrf) headers['X-CSRF-Token'] = state.csrf;
    }
    let res;
    try {
      res = await fetch(API + path, {
        method,
        headers,
        body: method === 'POST' ? JSON.stringify(body || {}) : undefined,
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

  // Calls made while signed in. "csrf_failed" means the token in memory is stale (this browser
  // signed in again in another tab, say): fetch the current one once and retry, but only if
  // the cookie still belongs to the same person.
  async function adminApi(path, opts = {}, retried = false) {
    const gen = state.gen;
    try {
      return await request(path, opts);
    } catch (e) {
      if (e.code !== 'csrf_failed' || retried) throw e;
      const me = await request('/api/auth/me').catch(() => null);
      if (gen !== state.gen) throw e;
      if (!me?.user || !state.user || int(me.user.id) !== int(state.user.id) || !me.csrf_token) {
        throw Object.assign(new Error('session'), { status: 401, code: 'auth_required' });
      }
      state.csrf = me.csrf_token;
      return adminApi(path, opts, true);
    }
  }
  const post = (path, body) => adminApi(path, { method: 'POST', body });

  // The server's answer codes a moderator can meet, in their words.
  const ERROR_KEYS = {
    cannot_ban_moderator: 'adm_err_cannot_ban',
    already_reviewed: 'adm_err_reviewed',
    own_claim: 'adm_err_own_claim',
    fix_pending: 'adm_err_fix_pending',
    not_open: 'adm_err_not_open',
    not_fixed: 'adm_err_not_fixed',
  };
  function errorText(e) {
    if (e.code === 'network') return t('load_error');
    if (e.status === 429) return t('err_rate_limited');
    if (own(ERROR_KEYS, e.code)) return t(ERROR_KEYS[e.code]);
    if (e.status === 404) return t('adm_err_gone');
    return e.message || t('load_error');
  }

  // Failures any signed-in call can hit. Returns true when handled here.
  function handleAuthError(e) {
    if (e.status === 401 || e.code === 'csrf_failed') { endSession('adm_err_session'); return true; }
    if (e.code === 'account_banned') { endSession('err_account_banned'); return true; }
    if (e.code === 'not_moderator') { showNotMod(); return true; }
    return false;
  }

  // ---------------------------------------------------------------- views
  function show(view) {
    state.view = view;
    $('#bootView').hidden = view !== 'boot';
    $('#loginView').hidden = view !== 'login';
    $('#notModView').hidden = view !== 'notmod';
    $('#boardView').hidden = view !== 'board';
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
    document.title = `${t('adm_title')} · ${t('app_name')}`;
    document.querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.dataset.t); });
    document.querySelectorAll('[data-t-ph]').forEach((el) => { el.placeholder = t(el.dataset.tPh); });
    document.querySelectorAll('.seg button').forEach((b) => b.classList.toggle('on', b.dataset.lang === state.lang));
    applyTheme();
    setPwShown(state.pwShown);
    renderWho();
  }

  // Show / hide the typed password. Always hidden again before it is sent.
  function setPwShown(on) {
    state.pwShown = on;
    document.querySelectorAll('[data-pw-toggle]').forEach((b) => {
      const input = document.getElementById(b.dataset.pwToggle);
      if (input) input.type = on ? 'text' : 'password';
      b.textContent = t(on ? 'pw_hide' : 'pw_show');
      b.setAttribute('aria-label', t(on ? 'pw_hide_label' : 'pw_show_label'));
    });
  }

  // Usernames are user-provided: always textContent, never markup.
  function renderWho() {
    const name = state.user?.username ?? '';
    $('#whoAmI').textContent = name ? t('adm_signed_in_as', { name }) : '';
    $('#notModBody').textContent = name ? t('adm_notmod_body', { name }) : '';
  }

  function renderTabs() {
    const s = state.summary || {};
    for (const k of TABS) {
      const tab = $(`#tab-${k}`);
      const on = k === state.tab;
      tab.setAttribute('aria-selected', on);
      tab.tabIndex = on ? 0 : -1;
      const count = tab.querySelector('b');
      if (!count) continue; // the Users tab has no count
      const n = s[k] == null ? null : int(s[k]);
      count.textContent = n == null ? '–' : n;
      // Work waiting for a moderator is in the accent colour; history stays neutral.
      count.classList.toggle('hot', !!n && HOT_TABS.includes(k));
    }
    const users = state.tab === 'users';
    $('#queuePanel').hidden = users;
    $('#usersPanel').hidden = !users;
    $('#reopenForm').hidden = state.tab !== 'fixes';
    if (!users) {
      $('#queuePanel').setAttribute('aria-labelledby', `tab-${state.tab}`);
      $('#tabHelp').textContent = t(`adm_help_${state.tab}`);
    }
  }

  // ---------------------------------------------------------------- queue rows
  // Each row's key: a fix photo's id (Fixes), an issue's id (Reported posts), else a report's id.
  function rowKey(item, kind = state.itemsKind) {
    if (kind === 'fixes') return int(item.fix_id);
    if (kind === 'reported') return int(item.issue_id);
    return int(item.report_id);
  }
  // state.busy holds '<tab>:<rowKey>', so a fix and a report with the same number never share it.
  const busyKey = (item, kind = state.itemsKind) => `${kind}:${rowKey(item, kind)}`;

  // Photo addresses come from the server; only its moderator photo addresses are ever fetched.
  const ADMIN_PHOTO = /^\/api\/admin\/(?:reports|fixes)\/\d+\/(?:photo|thumb)$/;
  const photoUrl = (u) => (typeof u === 'string' && ADMIN_PHOTO.test(u) ? u : null);
  // A report row's photo: the addresses the server gave, else the report's own.
  function reportUrls(r) {
    const id = int(r.report_id);
    return {
      thumb: photoUrl(r.thumb_url) || `/api/admin/reports/${id}/thumb`,
      full: photoUrl(r.photo_url) || `/api/admin/reports/${id}/photo`,
    };
  }

  // The row's photo (its thumbnail, opening full size), or an empty box when it has none (a fix
  // marked by the old votes, a post whose photos are all hidden).
  function photoBox(thumb, full, caption) {
    if (!thumb && !full) {
      return `<div class="adm-photo empty"><span class="adm-photo-msg">${esc(t('adm_fix_no_photo'))}</span></div>`;
    }
    return `
        <button type="button" class="adm-photo" data-photo data-full="${esc(full || thumb)}" data-caption="${esc(caption)}" aria-label="${esc(t('adm_view_photo'))}">
          <img alt="" data-src="${esc(thumb || full)}">
          <span class="adm-photo-msg">${esc(t('adm_photo_failed'))}</span>
        </button>`;
  }

  const tagsHtml = (x) => (Array.isArray(x.tags) && x.tags.length ? x.tags : ['other'])
    .map((tag) => `<span class="tag">${esc(tagLabel(tag))}</span>`).join('');
  const openLink = (issue) => `<a href="./#issue=${issue}" target="_blank" rel="noopener">${esc(t('adm_open_issue'))}</a>`;
  const bannedPill = (u) => (u.banned ? `<span class="pill warn">${esc(t('adm_banned'))}</span>` : '');

  // Who sent a report. Reports from before accounts existed (and demo data) have no reporter.
  function reporterLine(rep) {
    const label = `<span class="eyebrow">${esc(t('adm_reporter'))}</span>`;
    if (!rep) return `<div class="adm-reporter">${label}<span class="none">${esc(t('adm_reporter_none'))}</span></div>`;
    return `<div class="adm-reporter">${label}<button type="button" class="link-btn" data-find-user>${esc(rep.username)}</button>` +
      `${bannedPill(rep)}</div>`;
  }

  function reportRow(r) {
    const id = int(r.report_id);
    const issue = int(r.issue_id);
    const busy = state.busy.has(busyKey(r));
    const off = busy ? ' disabled' : '';
    const flags = int(r.flag_count);
    const reasons = FLAG_REASONS.filter((k) => int(r.flag_reasons?.[k]) > 0)
      .map((k) => `${esc(t(`flag_${k}`))} <b>${int(r.flag_reasons[k])}</b>`).join(' · ');
    const ai = AI_STATES.includes(r.moderation) ? r.moderation : 'skipped';
    const rep = r.reporter && r.reporter.id != null ? r.reporter : null;
    const repOff = busy || (rep && state.busyUsers.has(int(rep.id))) ? ' disabled' : '';
    const { thumb, full } = reportUrls(r);
    return `
      <li class="adm-row${busy ? ' busy' : ''}" data-id="${id}" tabindex="-1" aria-busy="${busy}">
        ${photoBox(thumb, full, `#${issue} · ${t('adm_report', { n: id })}`)}
        <div class="adm-body">
          <div class="adm-ids">
            <b>#${issue}</b>
            <span>${esc(t('adm_report', { n: id }))}</span>
            <span>${esc(t('adm_issue_reports', { n: int(r.issue_report_count) }))}</span>
            ${r.hidden ? '' : openLink(issue)}
          </div>
          <div class="item-top">${tagsHtml(r)}</div>
          <p class="adm-desc${r.description ? '' : ' none'}">${esc(r.description || t('no_description'))}</p>
          <div class="meta">
            <span>${esc(areaLabel(r))}</span>
            <span>${esc(fmtDateTime(r.created_at))} (${esc(timeAgo(r.created_at))})</span>
          </div>
          ${reporterLine(rep)}
          ${flags ? `<div class="adm-flags"><span class="eyebrow">${esc(t('adm_flags', { n: flags }))}</span>${reasons}</div>` : ''}
          <div class="adm-status">
            ${r.hidden ? `<span class="pill warn">${esc(t(r.hidden_reason === 'moderator' ? 'adm_hidden_moderator' : 'adm_hidden_flags'))}</span>` : ''}
            <span class="pill ${ai === 'unchecked' ? 'warn' : 'muted'}">${esc(t(`adm_ai_${ai}`))}</span>
            <span class="pill muted">${esc(t('adm_faces', { n: int(r.faces_blurred) }))}</span>
            ${r.is_demo ? `<span class="pill demo">${esc(t('demo'))}</span>` : ''}
          </div>
        </div>
        <div class="adm-actions">
          ${r.hidden
            ? `<button type="button" class="btn" data-act="restore"${off}>${esc(t('adm_restore'))}</button>`
            : `${state.itemsKind !== 'all' || flags || (ai === 'unchecked' && !r.reviewed)
              ? `<button type="button" class="btn" data-act="approve"${off}>${esc(t('adm_approve'))}</button>` : ''}
               <button type="button" class="btn outline" data-act="hide"${off}>${esc(t('adm_hide'))}</button>`}
          <button type="button" class="btn outline" data-act="delete"${off}>${esc(t('adm_delete_photo'))}</button>
          <button type="button" class="link-btn" data-act="delete_issue"${off}>${esc(t('adm_delete_issue'))}</button>
          ${rep ? `<button type="button" class="link-btn" data-act="${rep.banned ? 'unban' : 'ban'}"${repOff}>${esc(t(rep.banned ? 'adm_unban_reporter' : 'adm_ban_reporter'))}</button>` : ''}
        </div>
      </li>`;
  }

  // The fix photo's AI line: its verdict and how sure it is, with its reason in the language shown.
  function aiLine(ai) {
    if (!ai || typeof ai !== 'object' || !AI_VERDICTS.includes(ai.verdict)) return esc(t('adm_fix_ai_none'));
    const conf = Number(ai.confidence);
    const p = Number.isFinite(conf) ? Math.round(Math.min(1, Math.max(0, conf)) * 100) : 0;
    const pick = state.lang === 'mn' ? [ai.reason_mn, ai.reason_en] : [ai.reason_en, ai.reason_mn];
    const reason = pick.find((x) => typeof x === 'string' && x.trim()) || '';
    return `${esc(t('adm_fix_ai', { verdict: t(`adm_fix_ai_${ai.verdict}`), p }))}${reason ? ` <span>${esc(reason)}</span>` : ''}`;
  }

  // One fix photo to check: the photo, the issue's earlier ones, how far from the issue it was
  // taken, who sent it (with their record) and the AI's verdict when the server has the AI check on.
  // Waiting: Approve / Reject. Marked fixed by the AI or by the old votes: Confirm / Reject and
  // reopen. Reopened by a new report: Restore Fixed / Keep open.
  function fixRow(c) {
    const id = int(c.fix_id);
    const issue = int(c.issue_id);
    const busy = state.busy.has(busyKey(c));
    const off = busy ? ' disabled' : '';
    const by = c.reviewed_by;
    const unconfirmed = c.status === 'approved' && (by === 'ai' || by === 'votes');
    const cl = c.claimant && typeof c.claimant === 'object' && c.claimant.id != null ? c.claimant : null;
    const clOff = busy || (cl && state.busyUsers.has(int(cl.id))) ? ' disabled' : '';
    const acc = Number(c.accuracy);
    const before = (Array.isArray(c.before) ? c.before : []).filter((b) => b && (photoUrl(b.thumb_url) || photoUrl(b.photo_url)));
    const thumbs = before.map((b) => {
      const thumb = photoUrl(b.thumb_url);
      const full = photoUrl(b.photo_url) || thumb;
      const caption = `#${issue} · ${t('adm_report', { n: int(b.report_id) })}`;
      const labels = [b.after_claim ? t('adm_fix_new_report') : '', b.by_claimant ? t('adm_fix_by_claimant') : ''].filter(Boolean);
      return `
              <figure class="adm-before-item">
                <button type="button" class="adm-thumb" data-photo data-full="${esc(full)}" data-caption="${esc(caption)}" aria-label="${esc(`${t('adm_view_photo')}: ${caption}`)}">
                  <img alt="" data-src="${esc(thumb || full)}">
                </button>
                ${labels.length ? `<figcaption class="eyebrow">${esc(labels.join(' · '))}</figcaption>` : ''}
              </figure>`;
    }).join('');
    const pills = [
      c.status === 'approved' && by === 'ai' ? `<span class="pill warn">${esc(t('adm_fix_by_ai'))}</span>` : '',
      c.status === 'approved' && by === 'votes' ? `<span class="pill warn">${esc(t('adm_fix_votes', { n: int(c.votes) }))}</span>` : '',
      c.status === 'reopened' ? `<span class="pill muted">${esc(t('adm_fix_reopened'))}</span>` : '',
      c.issue_hidden ? `<span class="pill warn">${esc(t('adm_fix_issue_hidden'))}</span>` : '',
      int(c.faces_blurred) > 0 ? `<span class="pill muted">${esc(t('adm_faces', { n: int(c.faces_blurred) }))}</span>` : '',
      c.is_demo ? `<span class="pill demo">${esc(t('demo'))}</span>` : '',
    ].join('');
    const action = (kind, key, cls) => `<button type="button" class="${cls}" data-act="${kind}"${off}>${esc(t(key))}</button>`;
    const canReject = c.status === 'pending' || unconfirmed;
    const open = canReject && state.rejectOpen === id;
    const rejectBtn = (key) => `<button type="button" class="btn outline" data-act="fix_reject" aria-expanded="${open}"${off}>${esc(t(key))}</button>`;
    let main = '';
    if (c.status === 'pending') main = action('fix_approve', 'adm_fix_approve', 'btn') + rejectBtn('adm_fix_reject');
    else if (unconfirmed) main = action('fix_approve', 'adm_fix_confirm', 'btn') + rejectBtn('adm_fix_reject_reopen');
    else if (c.status === 'reopened') main = action('fix_approve', 'adm_fix_restore', 'btn') + action('fix_dismiss', 'adm_fix_dismiss', 'btn outline');
    const stats = cl ? t('adm_fix_claimant_stats', {
      date: fmtDate(cl.created_at), a: int(cl.fixes_approved), r: int(cl.fixes_rejected_30d), n: int(cl.reports_on_issue),
    }) : '';
    return `
      <li class="adm-row fix${busy ? ' busy' : ''}" data-id="${id}" tabindex="-1" aria-busy="${busy}">
        ${photoBox(photoUrl(c.thumb_url), photoUrl(c.photo_url), `#${issue} · ${t('adm_fix_id', { n: id })}`)}
        <div class="adm-body">
          <div class="adm-ids">
            <b>#${issue}</b>
            <span>${esc(t('adm_fix_id', { n: id }))}</span>
            ${c.issue_hidden ? '' : openLink(issue)}
          </div>
          <div class="item-top">${tagsHtml(c)}</div>
          <div class="adm-before">
            <span class="eyebrow">${esc(t('adm_fix_before'))}</span>
            ${thumbs ? `<div class="adm-before-row">${thumbs}</div>` : `<span class="none">${esc(t('adm_fix_no_photo'))}</span>`}
          </div>
          <div class="meta">
            <span>${esc(t('adm_fix_distance', { n: int(c.distance_m) }))}</span>
            ${Number.isFinite(acc) && acc > 0 ? `<span>±${Math.round(acc)} m</span>` : ''}
            <span>${esc(fmtDateTime(c.created_at))} (${esc(timeAgo(c.created_at))})</span>
            ${c.province ? `<span>${esc(areaLabel(c))}</span>` : ''}
          </div>
          ${cl ? `<div class="adm-reporter"><span class="eyebrow">${esc(t('adm_fix_sender'))}</span>` +
            `<button type="button" class="link-btn" data-find-user>${esc(cl.username)}</button>${bannedPill(cl)}` +
            `<span class="adm-stats">${esc(stats)}</span></div>` : ''}
          ${int(c.reports_after) > 0 ? `<div class="adm-status"><span class="pill warn">${esc(t('adm_fix_reports_after', { n: int(c.reports_after) }))}</span></div>` : ''}
          <p class="adm-ai">${aiLine(c.ai)}</p>
          ${pills ? `<div class="adm-status">${pills}</div>` : ''}
        </div>
        <div class="adm-actions">
          ${main}
          ${cl ? `<button type="button" class="link-btn" data-act="${cl.banned ? 'unban' : 'ban'}"${clOff}>${esc(t(cl.banned ? 'adm_unban_sender' : 'adm_ban_sender'))}</button>` : ''}
        </div>
        ${open ? `
        <div class="adm-reject" role="group" aria-labelledby="rejTitle${id}" aria-busy="${busy}">
          <span class="eyebrow" id="rejTitle${id}">${esc(t('adm_fix_reject_title'))}</span>
          <div class="chips">
            ${FIX_REJECT_REASONS.map((r) => `<button type="button" class="chip" data-reject-reason="${r}"${off}>${esc(t(`adm_fix_rej_${r}`))}</button>`).join('')}
            <button type="button" class="link-btn" data-reject-cancel${off}>${esc(t('cancel'))}</button>
          </div>
        </div>` : ''}
      </li>`;
  }

  // One reported post (a whole issue): its cover photo, what it is, and how often and why people
  // reported it (moderators only). Keep takes it off the list; Delete whole issue removes it.
  function postRow(p) {
    const issue = int(p.issue_id);
    const busy = state.busy.has(busyKey(p));
    const off = busy ? ' disabled' : '';
    const flags = int(p.flag_count);
    const reasons = ISSUE_FLAG_REASONS.filter((k) => int(p.flag_reasons?.[k]) > 0)
      .map((k) => `${esc(t(`post_flag_${k}`))} <b>${int(p.flag_reasons[k])}</b>`).join(' · ');
    const cover = p.cover_report_id == null ? null : int(p.cover_report_id);
    return `
      <li class="adm-row${busy ? ' busy' : ''}" data-id="${issue}" tabindex="-1" aria-busy="${busy}">
        ${photoBox(photoUrl(p.thumb_url), photoUrl(p.photo_url), cover == null ? `#${issue}` : `#${issue} · ${t('adm_report', { n: cover })}`)}
        <div class="adm-body">
          <div class="adm-ids">
            <b>#${issue}</b>
            <span>${esc(t('adm_issue_reports', { n: int(p.report_count) }))}</span>
            ${openLink(issue)}
          </div>
          <div class="item-top">${tagsHtml(p)}</div>
          <p class="adm-desc${p.description ? '' : ' none'}">${esc(p.description || t('no_description'))}</p>
          <div class="meta">
            <span>${esc(areaLabel(p))}</span>
            <span>${esc(fmtDateTime(p.created_at))} (${esc(timeAgo(p.created_at))})</span>
          </div>
          <div class="adm-flags"><span class="eyebrow">${esc(t('adm_post_flags', { n: flags }))}</span>${reasons}</div>
          <div class="adm-status">
            ${p.status === 'fixed' ? `<span class="pill fixed">${esc(t('fixed'))}</span>` : ''}
            ${p.status !== 'fixed' && p.fix_pending ? `<span class="pill pending">${esc(t('fix_pending_badge'))}</span>` : ''}
            ${p.is_demo ? `<span class="pill demo">${esc(t('demo'))}</span>` : ''}
          </div>
        </div>
        <div class="adm-actions">
          <button type="button" class="btn" data-act="keep"${off}>${esc(t('adm_keep'))}</button>
          <button type="button" class="link-btn" data-act="delete_issue"${off}>${esc(t('adm_delete_issue'))}</button>
        </div>
      </li>`;
  }

  function rejectionRow(r) {
    const reason = REJECT_REASONS.includes(r.reason) ? t(`adm_rej_${r.reason}`) : String(r.reason ?? '');
    const lat = Number(r.lat);
    const lng = Number(r.lng);
    // The server keeps only a rough place (~100 m) for rejected uploads.
    const coords = Number.isFinite(lat) && Number.isFinite(lng) ? `${lat.toFixed(3)}, ${lng.toFixed(3)}` : '';
    return `
      <li class="adm-row rej" data-rej="${int(r.id)}">
        <div class="adm-when">${esc(timeAgo(r.created_at))}<small>${esc(fmtDateTime(r.created_at))}</small></div>
        <div class="adm-body">
          <div class="item-top"><span class="tag">${esc(reason)}</span></div>
          <div class="meta">
            ${r.province ? `<span>${esc(areaLabel(r))}</span>` : ''}
            ${coords ? `<span>${esc(coords)}</span>` : ''}
          </div>
          <div class="meta"><span>${esc(t('adm_rejection', { n: int(r.id) }))}</span><span>${esc(t('adm_not_stored'))}</span></div>
        </div>
      </li>`;
  }

  const ROWS = { fixes: fixRow, reported: postRow, rejections: rejectionRow };

  // Where in a row keyboard focus was, as a selector that finds it again in the redrawn row.
  function focusSelector(el) {
    for (const attr of ['data-act', 'data-reject-reason', 'data-full']) {
      const v = el.getAttribute(attr);
      if (v != null) return `[${attr}="${CSS.escape(v)}"]`;
    }
    for (const attr of ['data-reject-cancel', 'data-find-user']) if (el.hasAttribute(attr)) return `[${attr}]`;
    return '';
  }

  function renderQueue() {
    const list = $('#queue');
    // Remember what had keyboard focus so a re-render doesn't throw it back to <body>.
    const active = document.activeElement;
    const focusRow = list.contains(active) ? active.closest('.adm-row')?.dataset.id : null;
    const focusSel = focusRow && !active.matches('.adm-row') ? focusSelector(active) : '';
    list.setAttribute('aria-busy', state.loading);
    if (state.error) {
      list.innerHTML = `<li class="adm-empty">${esc(t('load_error'))}<button type="button" class="link-btn" data-retry>${esc(t('retry'))}</button></li>`;
    } else if (!state.items.length || state.itemsKind !== state.tab) {
      const key = state.loading ? 'loading' : QUEUE_TABS.includes(state.tab) ? `adm_empty_${state.tab}` : '';
      list.innerHTML = key ? `<li class="adm-empty">${esc(t(key))}</li>` : '';
    } else {
      list.innerHTML = state.items.map(own(ROWS, state.itemsKind) || reportRow).join('');
    }
    prunePhotos();
    attachPhotos();
    const more = state.tab === 'all' && state.itemsKind === 'all' && state.more && !state.error && !!state.items.length;
    $('#moreRow').hidden = !more;
    $('#moreBtn').disabled = state.loadingMore;
    $('#moreBtn').setAttribute('aria-busy', state.loadingMore);
    if (focusRow) {
      const row = list.querySelector(`.adm-row[data-id="${CSS.escape(focusRow)}"]`);
      const target = focusSel ? row?.querySelector(focusSel) : row;
      (target && !target.disabled ? target : row)?.focus();
    }
  }

  // ---------------------------------------------------------------- users tab
  function userRow(u) {
    const id = int(u.id);
    const busy = state.busyUsers.has(id);
    const mod = u.role === 'moderator'; // the server refuses to ban moderators, so no button
    return `
      <li class="adm-row usr${busy ? ' busy' : ''}" data-user="${id}" tabindex="-1" aria-busy="${busy}">
        <div class="adm-body">
          <div class="adm-ids"><b>${esc(u.username)}</b><span class="adm-email">${esc(u.email)}</span></div>
          <div class="meta">
            <span>${esc(t('adm_joined', { date: fmtDate(u.created_at) }))}</span>
            <span>${esc(t('adm_user_reports', { n: int(u.report_count) }))}</span>
          </div>
          <div class="adm-status">
            ${mod ? `<span class="pill">${esc(t('adm_role_moderator'))}</span>` : ''}
            ${u.banned ? `<span class="pill warn">${esc(t('adm_banned'))}${BAN_REASONS.includes(u.ban_reason) ? `: ${esc(t(`ban_reason_${u.ban_reason}`))}` : ''}</span>` : ''}
            <span class="pill muted">${esc(t(u.email_verified ? 'adm_email_ok' : 'adm_email_pending'))}</span>
          </div>
          ${u.banned && u.ban_note ? `<p class="adm-desc">${esc(u.ban_note)}</p>` : ''}
        </div>
        <div class="adm-actions">
          ${mod ? '' : `<button type="button" class="btn outline" data-uact="${u.banned ? 'unban' : 'ban'}"${busy ? ' disabled' : ''}>${esc(t(u.banned ? 'adm_unban' : 'adm_ban'))}</button>`}
        </div>
      </li>`;
  }

  function renderUsers() {
    const list = $('#users');
    const u = state.users;
    const active = document.activeElement;
    const focusId = list.contains(active) ? active.closest('.adm-row')?.dataset.user : null;
    list.setAttribute('aria-busy', u.loading);
    $('#usersNote').hidden = u.error || u.items.length < USERS_LIMIT;
    $('#usersNote').textContent = t('adm_users_limit', { n: USERS_LIMIT });
    if (u.error) {
      list.innerHTML = `<li class="adm-empty">${esc(t('load_error'))}<button type="button" class="link-btn" data-retry>${esc(t('retry'))}</button></li>`;
    } else if (!u.items.length) {
      list.innerHTML = u.loading || u.loaded ? `<li class="adm-empty">${esc(t(u.loading ? 'loading' : 'adm_empty_users'))}</li>` : '';
    } else {
      list.innerHTML = u.items.map(userRow).join('');
    }
    if (focusId) {
      const row = list.querySelector(`.adm-row[data-user="${focusId}"]`);
      const btn = row?.querySelector('[data-uact]');
      (btn && !btn.disabled ? btn : row)?.focus();
    }
  }

  let userSeq = 0;
  async function loadUsers() {
    const seq = ++userSeq;
    const u = state.users;
    const q = $('#userQuery').value.trim().slice(0, 100);
    u.loading = true;
    u.error = false;
    renderUsers();
    try {
      const data = await adminApi(`/api/admin/users?q=${encodeURIComponent(q)}`);
      if (seq !== userSeq) return; // a newer search superseded this one
      u.items = Array.isArray(data.items) ? data.items : [];
      u.loaded = true;
    } catch (e) {
      if (seq !== userSeq) return;
      u.loading = false;
      if (handleAuthError(e) && state.view !== 'board') return;
      u.error = true;
      console.error(e);
    }
    u.loading = false;
    renderUsers();
  }

  // The reporter's name in a queue row opens the Users tab searched for that account.
  function findUser(name) {
    if (!name) return;
    $('#userQuery').value = name;
    if (state.tab === 'users') loadUsers();
    else selectTab('users');
    $('#tab-users').focus();
  }

  // ---------------------------------------------------------------- photos (fetched with the session cookie -> blob: URLs)
  // Rows show thumbnails (360 px, a few dozen KB); a full photo is fetched only when it is opened.
  // Keys: the moderator photo addresses the listed rows use (/api/admin/reports/{id}/thumb,
  // /api/admin/fixes/{id}/photo, ...): a fix's photo, the earlier photos next to it, a post's cover.
  const photos = new Map();   // address -> blob: URL in use
  const pending = new Map();  // address -> Promise<url | null>
  let observer = null;

  // Every photo address of the rows listed now (none after sign-out, none for rejected uploads).
  function listedUrls() {
    const urls = new Set();
    if (!state.user || state.itemsKind === 'rejections' || !QUEUE_TABS.includes(state.itemsKind)) return urls;
    const add = (u) => { const ok = photoUrl(u); if (ok) urls.add(ok); };
    for (const x of state.items) {
      if (state.itemsKind === 'fixes' || state.itemsKind === 'reported') {
        add(x.thumb_url);
        add(x.photo_url);
        if (Array.isArray(x.before)) for (const b of x.before) if (b) { add(b.thumb_url); add(b.photo_url); }
      } else {
        const { thumb, full } = reportUrls(x);
        urls.add(thumb);
        urls.add(full);
      }
    }
    return urls;
  }

  // Revoke the blob URLs of rows that are no longer listed (all of them after sign-out).
  function prunePhotos() {
    const keep = listedUrls();
    for (const [key, url] of photos) {
      if (!keep.has(key)) { URL.revokeObjectURL(url); photos.delete(key); }
    }
  }

  function attachPhotos() {
    observer?.disconnect();
    observer = 'IntersectionObserver' in window
      ? new IntersectionObserver((entries) => {
        for (const en of entries) {
          if (en.isIntersecting) { observer.unobserve(en.target); showPhoto(en.target); }
        }
      }, { rootMargin: '400px 0px' })
      : null;
    document.querySelectorAll('#queue img[data-src]').forEach((img) => {
      if (photos.has(img.dataset.src) || !observer) showPhoto(img);
      else observer.observe(img);
    });
  }

  // One photo address -> a blob: URL (null if it can't be had, or its row went meanwhile).
  function fetchPhoto(url) {
    if (!photoUrl(url)) return Promise.resolve(null);
    if (photos.has(url)) return Promise.resolve(photos.get(url));
    if (!pending.has(url)) {
      const gen = state.gen;
      pending.set(url, (async () => {
        try {
          const res = await fetch(API + url, { cache: 'no-store', credentials: 'same-origin' });
          if (res.status === 401) { if (state.gen === gen) endSession('adm_err_session'); return null; }
          if (!res.ok) return null;
          const blob = await res.blob();
          // The row may have gone (tab switch, action, sign-out) while this was loading.
          if (state.gen !== gen || !listedUrls().has(url)) return null;
          if (!photos.has(url)) photos.set(url, URL.createObjectURL(blob));
          return photos.get(url);
        } catch {
          return null;
        } finally {
          pending.delete(url);
        }
      })());
    }
    return pending.get(url);
  }

  async function showPhoto(img) {
    const url = await fetchPhoto(img.dataset.src);
    if (!img.isConnected) return;
    const box = img.parentElement;
    if (url) { img.src = url; box.classList.add('loaded'); } else box.classList.add('failed');
  }

  async function openPhoto(full, caption) {
    const url = await fetchPhoto(full);
    if (!url) return;
    const dlg = $('#photoDlg');
    $('#photoBig').src = url;
    $('#photoCaption').textContent = caption || '';
    if (!dlg.open) dlg.showModal();
  }
  $('#photoDlg').addEventListener('close', () => { $('#photoBig').removeAttribute('src'); });
  $('#photoDlg').addEventListener('click', (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });

  // ---------------------------------------------------------------- data
  async function loadSummary() {
    const gen = state.gen;
    try {
      const summary = await adminApi('/api/admin/summary');
      if (gen !== state.gen) return;
      state.summary = summary;
      renderTabs();
    } catch (e) {
      if (gen === state.gen && !handleAuthError(e)) console.error(e);
    }
  }

  let loadSeq = 0;
  async function loadQueue({ quiet = false } = {}) {
    const seq = ++loadSeq;
    const tab = state.tab;
    state.loading = true;
    state.error = false;
    if (!quiet || state.itemsKind !== tab) { state.items = []; state.itemsKind = tab; renderQueue(); }
    try {
      const data = await adminApi(`/api/admin/queue?kind=${encodeURIComponent(tab)}`);
      if (seq !== loadSeq) return; // a newer request superseded this one
      state.items = Array.isArray(data.items) ? data.items : [];
      state.itemsKind = tab;
      state.more = !!data.more;
    } catch (e) {
      if (seq !== loadSeq) return;
      state.loading = false;
      if (handleAuthError(e) && state.view !== 'board') return;
      state.error = true;
      console.error(e);
    }
    state.loading = false;
    renderQueue();
  }

  // All posts: the next page, the posts older than the last one shown, added below it.
  async function loadMore() {
    const last = state.items[state.items.length - 1];
    if (state.tab !== 'all' || state.itemsKind !== 'all' || !state.more || state.loadingMore || !last) return;
    const seq = loadSeq;
    const gen = state.gen;
    state.loadingMore = true;
    renderQueue();
    try {
      const data = await adminApi(`/api/admin/queue?kind=all&before=${int(last.report_id)}`);
      if (seq !== loadSeq || gen !== state.gen || state.itemsKind !== 'all') return;
      const seen = new Set(state.items.map((x) => int(x.report_id)));
      state.items = state.items.concat((Array.isArray(data.items) ? data.items : []).filter((x) => !seen.has(int(x.report_id))));
      state.more = !!data.more;
    } catch (e) {
      if (gen === state.gen && !handleAuthError(e)) toast(errorText(e), 3600);
    } finally {
      state.loadingMore = false;
      if (gen === state.gen) renderQueue();
    }
  }

  // All posts keeps a post after hide, restore or approve (it is still a post): its row changes in
  // place, so the older pages already loaded stay.
  function afterAction(kind, x) {
    if (kind === 'hide') return { ...x, hidden: true, hidden_reason: 'moderator' };
    // approve and restore clear a photo's flags (server.py admin_report_action)
    const cleared = { ...x, flag_count: 0, flag_reasons: {}, reviewed: true };
    return kind === 'restore' ? { ...cleared, hidden: false, hidden_reason: null } : cleared;
  }

  function loadTab({ quiet = false } = {}) {
    if (state.tab === 'users') loadUsers();
    else loadQueue({ quiet });
  }

  function refreshAll({ quiet = true } = {}) {
    loadSummary();
    loadTab({ quiet });
  }

  function selectTab(tab, { focus = false } = {}) {
    if (!TABS.includes(tab)) return;
    if (tab !== state.tab) {
      state.tab = tab;
      state.rejectOpen = null;
      if (location.hash !== `#${tab}`) history.replaceState(null, '', `#${tab}`);
      renderTabs();
      loadTab();
    }
    if (focus) $(`#tab-${tab}`).focus();
  }

  // ---------------------------------------------------------------- sign-in and session
  function setLoginError(msg) { $('#loginError').textContent = msg || ''; }

  function showLogin(msg = '') {
    show('login');
    setPwShown(false);
    setLoginError(msg);
    ($('#identInput').value ? $('#pwInput') : $('#identInput')).focus();
  }

  function loginErrorText(e) {
    if (e.code === 'account_locked') {
      return t('err_account_locked', { min: Math.max(1, Math.ceil(Number(e.data?.retry_after) / 60) || 60) });
    }
    if (e.code === 'account_banned') return t('err_account_banned');
    if (e.code === 'invalid_credentials' || e.status === 401) return t('err_invalid_credentials');
    return errorText(e);
  }

  async function signIn() {
    const btn = $('#loginBtn');
    const ident = $('#identInput').value.trim();
    const password = $('#pwInput').value;
    setLoginError('');
    if (!ident || !password) { setLoginError(t('adm_err_missing')); return; }
    // Neither a possible username nor an email address: no account can match, so don't send it.
    const isEmail = ident.includes('@');
    if (isEmail ? !rules.validEmail(ident) : !rules.validUsername(ident)) { setLoginError(t('err_invalid_credentials')); return; }
    setPwShown(false);
    btn.disabled = true;
    try {
      const data = await request('/api/auth/login', {
        method: 'POST',
        body: { identifier: isEmail ? rules.normEmail(ident) : rules.normUsername(ident), password, client: 'web' },
      });
      $('#pwInput').value = '';
      startSession(data.user, data.csrf_token, { focus: true });
    } catch (e) {
      setLoginError(loginErrorText(e));
      $('#pwInput').select();
    } finally {
      btn.disabled = false;
    }
  }

  // Signed in (fresh login or restored from the cookie): this account gets the board only if
  // it is a moderator. The server checks that again on every call.
  function startSession(user, csrf, { focus = false } = {}) {
    forgetBoard();
    state.gen++;
    state.user = user && typeof user === 'object' ? user : null;
    state.csrf = typeof csrf === 'string' ? csrf : '';
    renderWho();
    if (!state.user) { showLogin(t('load_error')); return; }
    if (state.user.role !== 'moderator') { showNotMod(); return; }
    enterBoard({ focus });
  }

  function enterBoard({ focus = false } = {}) {
    show('board');
    state.error = false;
    renderTabs();
    renderQueue();
    renderUsers();
    refreshAll({ quiet: false });
    if (focus) $(`#tab-${state.tab}`).focus();
  }

  function showNotMod() {
    forgetBoard();
    state.gen++; // answers still on their way belong to the board that just closed
    renderWho();
    show('notmod');
    $('#notModSignOut').focus();
  }

  // Restore the session from the cookie when the page loads.
  async function restore() {
    show('boot');
    try {
      const me = await request('/api/auth/me');
      startSession(me.user, me.csrf_token);
    } catch (e) {
      showLogin(e.status === 401 || e.status === 403 ? '' : errorText(e));
    }
  }

  // Drop everything the board loaded: queue rows, photos (blob: URLs), user search results.
  function forgetBoard() {
    state.summary = null;
    state.items = [];
    state.itemsKind = null;
    state.busy.clear();
    state.rejectOpen = null;
    state.users = freshUsers();
    state.busyUsers.clear();
    loadSeq++; // drop any queue response still on its way
    userSeq++;
    observer?.disconnect();
    prunePhotos(); // nothing is listed any more -> revokes every blob URL
    if ($('#photoDlg').open) $('#photoDlg').close();
    if ($('#confirmDlg').open) $('#confirmDlg').close();
    $('#queue').innerHTML = '';
    $('#users').innerHTML = '';
    $('#userQuery').value = '';
  }

  // The session is over (signed out, expired, revoked): forget it here and show the sign-in form.
  function endSession(msgKey) {
    if (!state.user && state.view === 'login') return;
    forgetBoard();
    state.gen++;
    state.user = null;
    state.csrf = '';
    renderWho();
    showLogin(msgKey ? t(msgKey) : '');
  }

  async function signOut() {
    if (state.signingOut || !state.user) return;
    state.signingOut = true;
    try {
      await adminApi('/api/auth/logout', { method: 'POST' });
    } catch (e) {
      // 401: the session had already ended on the server, so there is nothing left to end.
      if (e.status !== 401) { toast(errorText(e), 3600); return; }
    } finally {
      state.signingOut = false;
    }
    endSession();
  }

  // ---------------------------------------------------------------- moderator actions
  // A yes / no question. With `reasons` ({keys, prefix, told}) it also asks why: a reason is chosen
  // (OK waits for one) and an optional note written; the answer is then {reason, note}, or null.
  function confirmDlg(title, body, okLabel, reasons = null) {
    const dlg = $('#confirmDlg');
    $('#confirmTitle').textContent = title;
    $('#confirmBody').textContent = body;
    $('#confirmOk').textContent = okLabel;
    const picker = $('#confirmReasons');
    let chosen = null;
    $('#confirmReason').hidden = !reasons;
    $('#confirmNote').value = '';
    picker.innerHTML = reasons ? reasons.keys.map((k) =>
      `<button type="button" class="chip" role="radio" aria-checked="false" data-reason="${esc(k)}">${esc(t(`${reasons.prefix}${k}`))}</button>`).join('') : '';
    $('#confirmTold').textContent = reasons ? reasons.told : '';
    $('#confirmOk').disabled = !!reasons;
    const onPick = (e) => {
      const chip = e.target.closest('[data-reason]');
      if (!chip) return;
      chosen = chip.dataset.reason;
      picker.querySelectorAll('[data-reason]').forEach((c) => {
        const on = c === chip;
        c.classList.toggle('on', on);
        c.setAttribute('aria-checked', on);
      });
      $('#confirmOk').disabled = false;
    };
    picker.addEventListener('click', onPick);
    const form = dlg.querySelector('form');
    dlg.returnValue = '';
    dlg.showModal();
    return new Promise((resolve) => {
      // Decide on the click itself (submit fires synchronously; the close event is queued and
      // reads a returnValue a later dialog may have changed). Closing any other way = cancel.
      const onSubmit = (e) => done(e.submitter?.value === 'ok');
      const onClose = () => done(false);
      function done(ok) {
        form.removeEventListener('submit', onSubmit);
        dlg.removeEventListener('close', onClose);
        picker.removeEventListener('click', onPick);
        $('#confirmOk').disabled = false;
        if (!reasons) resolve(ok);
        else resolve(ok && chosen ? { reason: chosen, note: $('#confirmNote').value.trim().slice(0, 300) } : null);
      }
      form.addEventListener('submit', onSubmit);
      dlg.addEventListener('close', onClose);
    });
  }

  // The request for a moderator action on a row: [path, body].
  function actionRequest(kind, item, kindAtStart, reason) {
    const id = rowKey(item, kindAtStart);
    const issue = int(item.issue_id);
    switch (kind) {
      case 'delete_issue': return [`/api/admin/issues/${issue}/delete`];
      case 'keep': return [`/api/admin/issues/${issue}/keep`];
      case 'fix_approve': return [`/api/admin/fixes/${id}/approve`];
      case 'fix_reject': return [`/api/admin/fixes/${id}/reject`, { reason }];
      case 'fix_dismiss': return [`/api/admin/fixes/${id}/dismiss`];
      default: return [`/api/admin/reports/${id}/${kind}`];
    }
  }

  // What the toast says once it is done. "Approve" on a fix photo approves a waiting one, confirms
  // one the AI or the old votes approved, or restores one a new report reopened.
  function doneKey(kind, item) {
    if (kind !== 'fix_approve') return `adm_done_${kind}`;
    if (item.status === 'reopened') return 'adm_done_fix_restore';
    if (item.status === 'approved') return 'adm_done_fix_confirm';
    return 'adm_done_fix_approve';
  }

  // Approve on a fix photo does whatever the photo's state is when the server gets it: if a new
  // report reopened an issue the AI had marked fixed, "Confirm" would quietly restore Fixed; a new
  // report can also arrive while a photo waits. So before approving, read the queue again: if this
  // row changed (state, or new reports since the photo), it is shown as it is now instead.
  async function fixRowChanged(item) {
    const data = await adminApi('/api/admin/queue?kind=fixes');
    const now = (Array.isArray(data.items) ? data.items : []).find((x) => int(x.fix_id) === int(item.fix_id));
    if (!now) return false; // decided or gone: the server's answer says which
    return now.status !== item.status || (now.reviewed_by ?? null) !== (item.reviewed_by ?? null) ||
      int(now.reports_after) > int(item.reports_after);
  }

  async function act(kind, item, { reason } = {}) {
    if (!ACTIONS.includes(kind)) return;
    if (kind === 'fix_reject' && !FIX_REJECT_REASONS.includes(reason)) return;
    const kindAtStart = state.itemsKind;
    const key = busyKey(item, kindAtStart);
    const id = rowKey(item, kindAtStart);
    const issue = int(item.issue_id);
    if (state.busy.has(key) || $('#confirmDlg').open) return;
    // Hide and delete say why: the sender (every sender, for a whole issue) is told.
    let why = null;
    const removal = (told) => ({ keys: REMOVAL_REASONS, prefix: 'rm_reason_', told });
    if (kind === 'hide') {
      why = await confirmDlg(t('adm_confirm_hide_title'), t('adm_confirm_hide_body'), t('adm_hide'), removal(t('adm_reason_told')));
      if (!why) return;
    }
    if (kind === 'delete') {
      why = await confirmDlg(t('adm_confirm_photo_title'), t('adm_confirm_photo_body', { n: id, i: issue }),
        t('adm_delete'), removal(t('adm_reason_told')));
      if (!why) return;
    }
    if (kind === 'delete_issue') {
      why = await confirmDlg(t('adm_confirm_issue_title', { i: issue }),
        t('adm_confirm_issue_body', { n: int(item.issue_report_count ?? item.report_count) }), t('adm_delete'),
        removal(t('adm_reason_told_issue')));
      if (!why) return;
    }
    if (!state.user) return; // signed out while the dialog was open
    const [path, body] = why ? [actionRequest(kind, item, kindAtStart)[0], why] : actionRequest(kind, item, kindAtStart, reason);
    const gen = state.gen;
    state.busy.add(key);
    renderQueue();
    try {
      if (kind === 'fix_approve' && kindAtStart === 'fixes' && await fixRowChanged(item)) {
        if (gen !== state.gen) return;
        state.busy.delete(key);
        toast(t('adm_err_fix_changed'), 3600);
        refreshAll();
        return;
      }
      await post(path, body);
      if (gen !== state.gen) return;
      toast(t(doneKey(kind, item)));
      state.busy.delete(key);
      if (kindAtStart === 'fixes' && state.rejectOpen === id) state.rejectOpen = null;
      if (kindAtStart === 'all' && state.itemsKind === 'all' && ['hide', 'restore', 'approve'].includes(kind)) {
        state.items = state.items.map((x) => (rowKey(x) === id ? afterAction(kind, x) : x));
        renderQueue();
        loadSummary();
        return;
      }
      // Every other action takes the row out of the queue it was in: drop it now (and the issue's
      // other rows when the whole issue went), move focus to its neighbour, then resync.
      if (state.itemsKind === kindAtStart) {
        const at = state.items.findIndex((x) => rowKey(x) === id);
        state.items = state.items.filter((x) => (kind === 'delete_issue' ? int(x.issue_id) !== issue : rowKey(x) !== id));
        renderQueue();
        const rows = document.querySelectorAll('#queue .adm-row');
        (rows[Math.min(Math.max(at, 0), rows.length - 1)] || $(`#tab-${state.tab}`))?.focus();
      }
      if (kindAtStart === 'all') loadSummary(); // a reload would drop the older pages shown
      else refreshAll();
    } catch (e) {
      if (gen !== state.gen) return;
      state.busy.delete(key);
      if (handleAuthError(e) && state.view !== 'board') return;
      toast(errorText(e), 3600);
      // Gone, or another moderator decided first: the queue as it is now. Else the counts only.
      if (e.status === 404 || e.code === 'already_reviewed') {
        if (state.rejectOpen === id) state.rejectOpen = null;
        refreshAll();
      } else {
        renderQueue();
        loadSummary();
      }
    }
  }

  // "Reject" on a fix photo: show its reasons (focus on the first) or put them away (focus back on
  // the button). One row's at a time.
  function toggleReject(id) {
    const rowId = id ?? state.rejectOpen;
    state.rejectOpen = id;
    renderQueue();
    const row = rowId == null ? null : document.querySelector(`#queue .adm-row[data-id="${int(rowId)}"]`);
    const target = id != null ? row?.querySelector('[data-reject-reason]') : row?.querySelector('[data-act="fix_reject"]');
    (target && !target.disabled ? target : row)?.focus();
  }

  // Reopen a fixed issue by its number (Fixes tab): it becomes Open and its fix photo goes.
  async function reopenIssue() {
    const input = $('#reopenId');
    const raw = input.value.trim();
    const id = /^\d{1,12}$/.test(raw) ? int(raw) : 0;
    if (id < 1) {
      input.setAttribute('aria-invalid', 'true');
      toast(t('adm_err_issue_number'), 3600);
      input.focus();
      input.select();
      return;
    }
    input.removeAttribute('aria-invalid');
    if (state.reopening || $('#confirmDlg').open) return;
    if (!(await confirmDlg(t('adm_reopen_confirm_title', { i: id }), t('adm_reopen_confirm_body'), t('adm_reopen')))) return;
    if (!state.user) return;
    const gen = state.gen;
    state.reopening = true;
    $('#reopenBtn').disabled = true;
    try {
      await post(`/api/admin/issues/${id}/reopen`);
      if (gen !== state.gen) return;
      toast(t('adm_done_reopen', { i: id }));
      if (input.value.trim() === raw) input.value = '';
    } catch (e) {
      if (gen !== state.gen) return;
      if (handleAuthError(e) && state.view !== 'board') return;
      toast(errorText(e), 3600);
    } finally {
      state.reopening = false;
      $('#reopenBtn').disabled = false;
    }
    if (gen === state.gen && state.view === 'board') refreshAll();
  }

  // Ban / unban an account (from a queue row's reporter or fix photo's sender, or the Users tab).
  async function setBanned(kind, u) {
    if (!USER_ACTIONS.includes(kind) || !u || u.id == null) return;
    const id = int(u.id);
    const name = String(u.username ?? '');
    if (state.busyUsers.has(id) || $('#confirmDlg').open) return;
    const why = await confirmDlg(t(`adm_confirm_${kind}_title`, { name }), t(`adm_confirm_${kind}_body`), t(`adm_${kind}`),
      kind === 'ban' ? { keys: BAN_REASONS, prefix: 'ban_reason_', told: t('adm_reason_told_ban') } : null);
    if (!why) return;
    if (!state.user) return;
    const gen = state.gen;
    state.busyUsers.add(id);
    renderQueue();
    renderUsers();
    try {
      const res = await post(`/api/admin/users/${id}/${kind}`, kind === 'ban' ? why : undefined);
      if (gen !== state.gen) return;
      state.busyUsers.delete(id);
      const banned = typeof res.user?.banned === 'boolean' ? res.user.banned : kind === 'ban';
      for (const r of state.items) {
        if (r.reporter && int(r.reporter.id) === id) r.reporter.banned = banned;
        if (r.claimant && int(r.claimant.id) === id) r.claimant.banned = banned;
      }
      for (const x of state.users.items) if (int(x.id) === id) Object.assign(x, res.user || {}, { banned });
      renderQueue();
      renderUsers();
      toast(t(`adm_done_${kind}`, { name }));
    } catch (e) {
      if (gen !== state.gen) return;
      state.busyUsers.delete(id);
      if (handleAuthError(e) && state.view !== 'board') return;
      toast(errorText(e), 3600);
      renderQueue();
      renderUsers();
    }
  }

  // ---------------------------------------------------------------- toast
  let toastTimer;
  function toast(msg, ms = 2400) {
    const el = $('#toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), ms);
  }

  // ---------------------------------------------------------------- events
  $('#loginForm').addEventListener('submit', (e) => {
    e.preventDefault();
    signIn();
  });
  document.querySelectorAll('[data-pw-toggle]').forEach((b) => b.addEventListener('click', () => setPwShown(!state.pwShown)));
  $('#notModSignOut').addEventListener('click', () => signOut());
  $('#signOutBtn').addEventListener('click', () => signOut());
  $('#refreshBtn').addEventListener('click', () => refreshAll());

  $('#tabs').addEventListener('click', (e) => {
    const tab = e.target.closest('[data-tab]');
    if (tab) selectTab(tab.dataset.tab);
  });
  $('#tabs').addEventListener('keydown', (e) => {
    const i = TABS.indexOf(state.tab);
    const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    selectTab(TABS[(next + TABS.length) % TABS.length], { focus: true });
  });

  $('#queue').addEventListener('click', (e) => {
    if (e.target.closest('[data-retry]')) { state.error = false; refreshAll({ quiet: false }); return; }
    const row = e.target.closest('.adm-row[data-id]');
    if (!row) return;
    const item = state.items.find((x) => rowKey(x) === int(row.dataset.id));
    if (!item) return;
    const person = state.itemsKind === 'fixes' ? item.claimant : item.reporter; // who sent it
    const btn = e.target.closest('[data-act]');
    const reason = e.target.closest('[data-reject-reason]');
    const photo = e.target.closest('[data-photo]');
    if (btn) {
      if (btn.disabled) return;
      const kind = btn.dataset.act;
      if (USER_ACTIONS.includes(kind)) setBanned(kind, person);
      else if (kind === 'fix_reject') toggleReject(state.rejectOpen === rowKey(item) ? null : rowKey(item));
      else act(kind, item);
    } else if (reason) {
      if (!reason.disabled) act('fix_reject', item, { reason: reason.dataset.rejectReason });
    } else if (e.target.closest('[data-reject-cancel]')) {
      toggleReject(null);
    } else if (e.target.closest('[data-find-user]')) {
      findUser(person?.username);
    } else if (photo && !photo.classList.contains('failed')) {
      openPhoto(photo.dataset.full, photo.dataset.caption);
    }
  });
  // Esc puts a fix photo's reject reasons away.
  $('#queue').addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || state.rejectOpen == null || !e.target.closest('.adm-row.fix')) return;
    e.preventDefault();
    toggleReject(null);
  });
  $('#moreBtn').addEventListener('click', loadMore);
  $('#reopenForm').addEventListener('submit', (e) => {
    e.preventDefault();
    reopenIssue();
  });
  $('#reopenId').addEventListener('input', (e) => { e.target.removeAttribute('aria-invalid'); });

  $('#users').addEventListener('click', (e) => {
    if (e.target.closest('[data-retry]')) { loadUsers(); return; }
    const btn = e.target.closest('[data-uact]');
    const row = e.target.closest('.adm-row[data-user]');
    if (!btn || btn.disabled || !row) return;
    const u = state.users.items.find((x) => int(x.id) === int(row.dataset.user));
    if (u) setBanned(btn.dataset.uact, u);
  });

  let searchTimer;
  $('#userQuery').addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadUsers, 300);
  });
  $('#userSearch').addEventListener('submit', (e) => {
    e.preventDefault();
    clearTimeout(searchTimer);
    loadUsers();
  });

  window.addEventListener('hashchange', () => {
    const tab = tabFromHash();
    if (!tab) return;
    if (state.view === 'board') selectTab(tab);
    else state.tab = tab; // opened once signed in
  });

  $('#themeBtn').addEventListener('click', () => {
    state.theme = state.theme === 'dark' ? 'light' : 'dark';
    store.set('zasya_theme', state.theme);
    applyTheme();
  });
  document.querySelectorAll('.seg button').forEach((b) => b.addEventListener('click', () => {
    state.lang = b.dataset.lang;
    store.set('zasya_lang', state.lang);
    applyStaticText();
    if (state.view === 'board') { renderTabs(); renderQueue(); renderUsers(); }
  }));

  // ---------------------------------------------------------------- boot
  applyStaticText();
  restore();
})();
