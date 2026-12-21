(() => {
  'use strict';

  const API = ''; // same origin as the server
  const UB = [47.918, 106.917];
  // The phone layout (full-screen map, list in a bottom sheet): the same query as styles.css.
  const PHONE_MQ = window.matchMedia('(max-width: 820px), (max-height: 500px) and (pointer: coarse)');
  const RM_MQ = window.matchMedia('(prefers-reduced-motion: reduce)');
  const isPhone = () => PHONE_MQ.matches;
  const motion = () => !RM_MQ.matches;
  const PRIMARY_SORTS = ['priority', 'likes', 'newest'];
  const EXTRA_SORTS = ['reports', 'oldest', 'updated'];
  const SORTS = [...PRIMARY_SORTS, ...EXTRA_SORTS];
  const RANKED_SORTS = ['priority', 'reports', 'likes'];
  const STATUSES = ['open', 'fixed', 'all'];
  const DAYS = ['', '7', '30', '90'];
  const MIN_REPORTS = ['', '2', '5', '10'];
  // Quick chips for the commonest types; types the Filters window shows before "{n} more"; the
  // server's list limit (a list this long may have been cut short: "1000+"); the rows a phone's
  // sheet holds while it is down (enough to fill any screen as it is pulled up).
  const QUICK_TYPES = 4, DIALOG_TYPES = 6, LIST_LIMIT = 1000, PEEK_ROWS = 30;
  const DEFAULT_FILTERS = { q: '', sort: 'priority', status: 'open', area: '', days: '', minReports: '', tags: [], inView: false };
  // Types the server no longer has (their issues are "other" now): dropped from saved filters.
  const RETIRED_TAGS = ['flooding', 'stray-dogs'];
  const rules = window.ZasyaAuth;

  const $ = (sel) => document.querySelector(sel);
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
  };

  // The filters as last left (localStorage). A value this page can't show falls back to its
  // default: the status buttons need exactly one of theirs to be chosen.
  function savedFilters() {
    const saved = store.get('zasya_filters', {});
    const f = { ...DEFAULT_FILTERS, ...(saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {}) };
    if (typeof f.q !== 'string') f.q = '';
    if (!SORTS.includes(f.sort)) f.sort = DEFAULT_FILTERS.sort;
    if (!STATUSES.includes(f.status)) f.status = DEFAULT_FILTERS.status;
    if (typeof f.area !== 'string') f.area = '';
    if (!DAYS.includes(String(f.days))) f.days = '';
    f.days = String(f.days);
    if (!MIN_REPORTS.includes(String(f.minReports))) f.minReports = '';
    f.minReports = String(f.minReports);
    f.tags = Array.isArray(f.tags) ? f.tags.filter((x) => typeof x === 'string' && !RETIRED_TAGS.includes(x)) : [];
    f.inView = f.inView === true;
    return f;
  }

  const state = {
    lang: store.get('zasya_lang', 'mn'),
    theme: store.get('zasya_theme', 'light'),
    filters: savedFilters(),
    meta: null,
    issues: [],
    selected: null,   // full issue detail
    photoIdx: 0,
    flagOpen: null,   // report id whose "Report photo" reasons are showing
    flagBusy: false,
    postFlagOpen: false, // the open issue's "Report post" reasons are showing
    postFlagBusy: false,
    deleteBusy: false, // one of your own reports is being deleted
    blockBusy: false,  // the sender of a report is being blocked
    likeBusy: false,
    likeSeq: 0,       // bumped when a like's answer is shown: detail reloads asked for before it are older
    loading: true,
    error: false,
    deviceId: store.get('zasya_device', null),
    // The signed-in account. Memory only: a reload restores both from GET /api/auth/me.
    user: null,       // User JSON from the server
    csrf: '',         // this session's CSRF token, sent as X-CSRF-Token on signed-in POSTs
    gen: 0,           // bumped on every sign-in and sign-out; late answers for an older session are dropped
    authReady: false, // /api/auth/me has answered (until then the masthead shows neither Sign in nor a name)
  };
  if (!state.deviceId) {
    const bytes = crypto.getRandomValues(new Uint8Array(12));
    state.deviceId = 'web-' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    store.set('zasya_device', state.deviceId);
  }

  // The map page, from moment to moment (nothing of it is saved).
  let draft = null;          // the Filters window's copy of the filters while it is open
  let tagsExpanded = false;  // the window shows every type, not only the first DIALOG_TYPES
  let sortMenuOpen = false;
  let listKey = '';          // what the list shows (a map move that changes nothing skips the redraw)
  let listTail = null;       // the rows after the first PEEK_ROWS, not drawn while the sheet is down
  let markerSig = '';        // which pins the map has (an identical list keeps them)
  let litId = null;          // the highlighted pin's issue
  let opening = null;        // the issue being fetched to open
  let openSeq = 0;           // bumped by every open and close: a late answer for an older one is dropped
  let lastPointerAt = 0;     // the last touch or click anywhere (focus that follows one is not the keyboard's)
  let menuDismissed = false; // the press going on put a menu away (on the map, that is all it does)
  let focusQuiet = false;    // the page itself is moving focus (see quietFocus)
  let loadCtrl = null;       // aborts a list request a newer one replaced
  let lastLoad = Promise.resolve(true);
  let typesKey = '';         // the quick type chips as drawn
  // "Show {n} issues": the count for the window's filters, fetched (debounced) and kept 30 s.
  const preview = { timer: 0, ctrl: null, n: null, cache: new Map(), sayTimer: 0 };
  // The phone's bottom sheet: snap (peek, half, full), visible height, the list-mode peek height
  // (it also bounds the "in this area" box), a drag in progress, and the counts of its second line.
  const sheet = { snap: 'peek', h: 0, peekList: 80, drag: null, raf: 0, quietUntil: 0, n: 0, total: 0 };
  const SNAPS = ['peek', 'half', 'full'];
  // Phones push one history entry for an open issue, so Back closes it; closing it otherwise goes
  // back over that entry, and the next open waits until that is done.
  const nav = { backing: null, done: null };
  const here = { marker: null, circle: null }; // "My location": the square and its accuracy circle

  // ---------------------------------------------------------------- i18n
  const dict = () => window.I18N[state.lang] || window.I18N.mn;
  function t(key, vars = {}) {
    let s = dict()[key] ?? window.I18N.en[key] ?? key;
    for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(v);
    return s;
  }
  // Own keys only: a custom tag like 'constructor' must not find Object.prototype.constructor.
  const own = (table, key) => (Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined);
  // A count of a list the server may have cut short at its limit.
  const fmtCount = (n) => (n >= LIST_LIMIT ? `${LIST_LIMIT}+` : String(n));
  // Counted text. English has its own words for one (`${key}_one`); Mongolian doesn't, and never
  // borrows the English one: only an own key of the language shown counts.
  function tn(key, n, vars = {}) {
    const one = `${key}_one`;
    return t(n === 1 && own(dict(), one) !== undefined ? one : key, { n, ...vars });
  }
  const tagLabel = (tag) => own(dict().tag_label, tag) || own(window.I18N.en.tag_label, tag) || tag.replace(/-/g, ' ');
  const place = (name) => (name ? own(dict().place, name) || name : '');
  function areaLabel(i) {
    if (!i.district) return place(i.province);
    return `${place(i.province)}, ${place(i.district)}${dict().district_suffix}`;
  }
  // The short form for a list row: a district (only Ulaanbaatar's have one) alone, else the aimag.
  const shortArea = (i) => (i.district ? `${place(i.district)}${dict().district_suffix}` : place(i.province));
  // Browsers rarely ship Mongolian relative-time data, so format it ourselves.
  const MN_UNITS = { year: 'жилийн', month: 'сарын', week: 'долоо хоногийн', day: 'өдрийн', hour: 'цагийн', minute: 'минутын' };
  function timeAgo(iso) {
    const secs = (Date.parse(iso) - Date.now()) / 1000;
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
  const fmtDate = (iso) => new Date(iso).toLocaleDateString(state.lang === 'mn' ? 'mn-MN' : 'en-GB', { year: 'numeric', month: 'short', day: 'numeric' });
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const int = (v) => (Number.isFinite(Number(v)) ? Math.trunc(Number(v)) : 0);
  // Small pictures (list rows, the strip under the photo, report rows) use the server's thumbnail
  // (360 px, a few dozen KB); only the big photo loads the full one.
  const small = (x) => x.thumb_url || x.photo_url || '';

  // Messages are kept as i18n keys (data-msg, data-vars) so switching language translates them again.
  function say(el, key, vars) {
    el.dataset.msg = key || '';
    el.dataset.vars = vars ? JSON.stringify(vars) : '';
    el.textContent = key ? t(key, vars) : '';
    el.hidden = !key;
  }

  const SEV_VAR = { l1: 'sev1', l2: 'sev2', l3: 'sev3', l4: 'sev4', ok: 'done' };

  // Priority level from how many people reported it (drives pin colour).
  function level(i) {
    if (i.status === 'fixed') return 'ok';
    const n = i.report_count;
    return n >= 10 ? 'l4' : n >= 5 ? 'l3' : n >= 2 ? 'l2' : 'l1';
  }

  // ---------------------------------------------------------------- API
  // Same origin, so the browser attaches the session cookie (if any) itself. `csrf`: a signed-in
  // POST, which carries this session's CSRF token (true), or the token given (a string).
  // `signal`: aborts it (the error's code is then 'aborted'). `cache`: lists ask with 'no-cache', so
  // an unchanged one comes back as a 304 for its ETag (the server never matches the personal list of
  // an account that blocked someone: that one is private, no-store); everything else is 'no-store'.
  async function api(path, { method = 'GET', body, csrf = false, signal, cache = 'no-store' } = {}) {
    const headers = {};
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const token = typeof csrf === 'string' ? csrf : csrf ? state.csrf : '';
    if (token) headers['X-CSRF-Token'] = token;
    const aborted = () => Object.assign(new Error('aborted'), { status: 0, code: 'aborted' });
    let res;
    try {
      res = await fetch(API + path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        cache,
        credentials: 'same-origin',
        signal,
      });
    } catch {
      if (signal?.aborted) throw aborted();
      throw Object.assign(new Error('network'), { status: 0, code: 'network' });
    }
    const data = await res.json().catch(() => ({}));
    if (signal?.aborted) throw aborted();
    if (!res.ok) throw Object.assign(new Error(data.message || res.statusText), { status: res.status, code: data.error || '', data });
    return data;
  }

  // Server or network error -> [i18n key, vars] for say() / t().
  function errorMsg(e) {
    if (e.code === 'network') return ['load_error'];
    if (e.status === 429 || e.code === 'rate_limited') return ['err_rate_limited'];
    if (e.code === 'busy') return ['err_busy'];
    if (e.code === 'csrf_failed') return ['err_session_ended'];
    if (e.code === 'account_locked') {
      return ['err_account_locked', { min: Math.max(1, Math.ceil(Number(e.data?.retry_after) / 60) || 60) }];
    }
    if (e.code && own(window.I18N.en, `err_${e.code}`)) return [`err_${e.code}`];
    return ['err_generic', { msg: e.message || String(e.status || '') }];
  }

  const issueUrl = (id) => `/api/issues/${id}?device_id=${encodeURIComponent(state.deviceId)}`;

  // The list's query for these filters (the applied ones, or the Filters window's draft). No
  // limit: the server's (LIST_LIMIT) holds. `forCsv`: the CSV download, which on the desktop also
  // takes "only what's visible on the map" (the map's bounds).
  function queryParams(forCsv = false, f = state.filters) {
    const p = new URLSearchParams();
    p.set('sort', f.sort);
    p.set('status', f.status);
    if (f.q.trim()) p.set('q', f.q.trim());
    if (f.days) p.set('days', f.days);
    if (f.minReports) p.set('min_reports', f.minReports);
    if (f.tags.length) p.set('tag', f.tags.join(','));
    if (f.area) {
      const [prov, dist] = f.area.split('|');
      p.set('province', prov);
      if (dist) p.set('district', dist);
    }
    if (forCsv && f.inView && !isPhone() && map) {
      const b = map.getBounds();
      p.set('bbox', [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()].map((n) => n.toFixed(5)).join(','));
    }
    return p.toString();
  }

  // Loads the list for the applied filters (`data`: the answer the Filters window already fetched
  // for them). Resolves true once that list is shown, false when a newer load replaced it.
  let loadSeq = 0;
  function loadIssues({ data = null } = {}) {
    lastLoad = loadList(data);
    return lastLoad;
  }
  async function loadList(data) {
    const seq = ++loadSeq;
    loadCtrl?.abort(); // the older request's answer would be dropped anyway
    const ctrl = loadCtrl = data ? null : new AbortController();
    state.loading = true;
    renderList();
    try {
      const res = data || await api('/api/issues?' + queryParams(), { cache: 'no-cache', signal: ctrl.signal });
      if (seq !== loadSeq) return false; // a newer request superseded this one
      state.issues = data ? data.issues.slice() : res.issues; // a copy: the kept answer stays as it came
      state.error = false;
    } catch (e) {
      if (seq !== loadSeq || e.code === 'aborted') return false;
      state.error = true;
      console.error(e);
    }
    if (loadCtrl === ctrl) loadCtrl = null;
    state.loading = false;
    renderList();
    renderMarkers();
    return true;
  }

  async function loadMeta() {
    try {
      state.meta = await api('/api/meta');
      setTiles(tileConfig(state.meta) || DEFAULT_TILES);
      renderStats();
      renderAreaSelect();
      renderQuickChips();   // the commonest types
      if (draft) { renderTagChips(); renderDraft(); }
      renderAbout();
      renderAppDialog();
    } catch (e) {
      if (!tileLayer) setTiles(DEFAULT_TILES);
      console.error(e);
    }
  }

  // ---------------------------------------------------------------- map
  // With reduced motion on, zooms and pans jump instead of gliding.
  const map = L.map('map', {
    zoomControl: true, preferCanvas: false, zoomAnimation: motion(), fadeAnimation: motion(), markerZoomAnimation: motion(),
  }).setView(UB, 12);
  // Leaflet 1.9's hasLayer throws on undefined where 1.7 (which markercluster 1.5.3 was written
  // for) answered false. markercluster's zoomToShowLayer asks about the pin's cluster, and a pin
  // removed while the map was still flying to it (the list reloaded, e.g. after deleting your
  // report) has none: answer false again, so the leftover listener does nothing.
  const hasLayer = map.hasLayer;
  map.hasLayer = (layer) => !!layer && hasLayer.call(map, layer);

  // Phones: the map's buttons ride above its credit line (styles.css, --attr-h), however many
  // lines the tile provider's credit wraps to, so they never cover it.
  const attrEl = map.attributionControl?.getContainer();
  if (attrEl && 'ResizeObserver' in window) {
    new ResizeObserver(() => $('.map-wrap').style.setProperty('--attr-h', `${attrEl.offsetHeight}px`)).observe(attrEl);
  }

  // Map tiles come from the provider the server is set up with (ZASYA_TILE_URL and
  // ZASYA_TILE_ATTRIBUTION); the page's Content-Security-Policy allows images from that host only.
  // config.js (loaded just before this file) has them, so they start loading at once; without it
  // they come with /api/meta, and if that can't be had either, OpenStreetMap's, the server's
  // default. The tiles are muted per theme in CSS (.leaflet-tile-pane) so the pins carry the colour.
  const DEFAULT_TILES = {
    url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  };
  let tileLayer = null;

  // { url, attribution } from config.js or /api/meta, or null if it has no usable tile address.
  function tileConfig(m) {
    const url = m?.tile_url;
    const attribution = m?.tile_attribution;
    if (typeof url !== 'string' || !/^https?:\/\/[^\s"'<>\\]+$/.test(url) || !url.includes('{z}')) return null;
    return { url, attribution: typeof attribution === 'string' ? attribution : '' };
  }

  function setTiles(conf) {
    if (tileLayer?.options.zasyaUrl === conf.url) return;
    tileLayer?.remove();
    // The server sends Referrer-Policy: no-referrer, but tile providers ask for a Referer (OSM's
    // policy; API keys tied to a site): tiles (only) send this site's origin.
    tileLayer = L.tileLayer(conf.url, {
      maxZoom: 19,
      referrerPolicy: 'strict-origin-when-cross-origin',
      attribution: conf.attribution,
      zasyaUrl: conf.url,
    }).addTo(map);
  }
  const earlyTiles = tileConfig(window.ZASYA_CONFIG);
  if (earlyTiles) setTiles(earlyTiles);

  const LEVEL_ORDER = ['ok', 'l1', 'l2', 'l3', 'l4'];
  const cluster = L.markerClusterGroup({
    animate: motion(), // its own setting, apart from the map's: clusters split and spiderfy at once too
    showCoverageOnHover: false,
    maxClusterRadius: 45,
    iconCreateFunction(c) {
      const kids = c.getAllChildMarkers();
      const top = kids.reduce((best, m) => (LEVEL_ORDER.indexOf(m.options.level) > LEVEL_ORDER.indexOf(best) ? m.options.level : best), 'ok');
      const size = kids.length >= 50 ? 48 : kids.length >= 10 ? 42 : 36;
      return L.divIcon({ html: `<div class="cluster ${top}">${kids.length}</div>`, className: '', iconSize: [size, size] });
    },
  });
  map.addLayer(cluster);
  const markers = new Map();

  // An open issue with a fix photo waiting to be checked gets a small accent dot (.pin.pend).
  const fixPending = (i) => i.status === 'open' && !!i.fix_pending;

  function pinIcon(i, selected) {
    const lv = level(i);
    const size = { ok: 24, l1: 24, l2: 27, l3: 30, l4: 34 }[lv];
    const label = i.status === 'fixed' ? '✓' : int(i.report_count);
    return L.divIcon({
      className: selected ? 'sel' : '',
      html: `<div class="pin ${lv}${fixPending(i) ? ' pend' : ''}">${label}</div>`,
      iconSize: [size, size + 7],
      iconAnchor: [size / 2, size + 8],
    });
  }

  // The pins. A reload that brings the same issues with the same figures (a like, a sign-in)
  // keeps the ones there and only moves the highlight.
  function renderMarkers() {
    const sig = state.issues.map((i) => `${i.id}:${i.status}:${i.report_count}:${i.fix_pending ? 1 : 0}`).sort().join(',');
    if (sig === markerSig) { highlightMarker(state.selected?.id ?? null); return; }
    markerSig = sig;
    cluster.clearLayers();
    markers.clear();
    const selId = state.selected?.id ?? null;
    const list = state.issues.map((i) => {
      const m = L.marker([i.lat, i.lng], {
        icon: pinIcon(i, i.id === selId),
        level: level(i),
        title: i.tags.map(tagLabel).join(', '),
        zIndexOffset: i.id === selId ? 100000 : i.report_count * 10,
      });
      m.on('click', () => openIssue(i.id));
      m.on('mouseover', () => document.querySelector(`.item[data-id="${i.id}"]`)?.classList.add('hover'));
      m.on('mouseout', () => document.querySelector(`.item[data-id="${i.id}"]`)?.classList.remove('hover'));
      markers.set(i.id, m);
      return m;
    });
    cluster.addLayers(list);
    litId = selId;
  }

  // The open issue's pin: outlined in ink and raised over the others. Only the pin that had it and
  // the one that gets it are redrawn.
  function highlightMarker(id) {
    for (const mid of new Set([litId, id])) {
      const m = mid == null ? null : markers.get(mid);
      const issue = m && state.issues.find((x) => x.id === mid);
      if (!issue) continue;
      m.setIcon(pinIcon(issue, mid === id));
      m.setZIndexOffset(mid === id ? 100000 : issue.report_count * 10);
    }
    litId = id;
  }

  // Phones list what the map shows; the desktop does with "only what's visible on the map".
  map.on('moveend', () => { if (isPhone() || state.filters.inView) renderList({ fromMove: true }); });

  // ---------------------------------------------------------------- rendering
  function applyTheme() {
    document.documentElement.dataset.theme = state.theme;
    const btn = $('#themeBtn');
    const label = t(state.theme === 'dark' ? 'theme_light' : 'theme_dark');
    btn.setAttribute('aria-pressed', state.theme === 'dark');
    btn.setAttribute('aria-label', label);
    btn.title = label;
    // the phone menu's Light / Dark
    document.querySelectorAll('[data-theme-set]').forEach((b) => {
      const on = b.dataset.themeSet === state.theme;
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', String(on));
    });
  }

  function setTheme(theme) {
    state.theme = theme;
    store.set('zasya_theme', state.theme);
    applyTheme();
  }

  function applyStaticText() {
    document.documentElement.lang = state.lang;
    document.title = `${t('app_name')} · ${t('tagline')}`;
    document.querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.dataset.t); });
    document.querySelectorAll('[data-t-ph]').forEach((el) => { el.placeholder = t(el.dataset.tPh); });
    document.querySelectorAll('[data-t-aria]').forEach((el) => { el.setAttribute('aria-label', t(el.dataset.tAria)); });
    document.querySelectorAll('[data-t-title]').forEach((el) => { el.title = t(el.dataset.tTitle); });
    document.querySelectorAll('[data-msg]').forEach((el) => {
      if (el.dataset.msg) el.textContent = t(el.dataset.msg, el.dataset.vars ? JSON.parse(el.dataset.vars) : {});
    });
    document.querySelectorAll('button[data-lang]').forEach((b) => {
      b.classList.toggle('on', b.dataset.lang === state.lang);
      b.setAttribute('aria-pressed', String(b.dataset.lang === state.lang));
    });
    applyTheme();
    renderFilterState(); // the quick chips
    renderLegend();
    setPwShown(auth.pwShown);
    renderAccount();
    renderDeleteWho();
    renderAuthText();
    renderTermsLabel();
    renderSignUpNotes();
  }

  function renderStats() {
    const s = state.meta?.stats;
    if (!s) return;
    $('#stats').innerHTML = `
      <div class="stat open"><b>${s.open}</b><span class="eyebrow">${esc(t('stat_open'))}</span></div>
      <div class="stat"><b>${s.fixed}</b><span class="eyebrow">${esc(t('stat_fixed'))}</span></div>
      <div class="stat"><b>${s.reports_7d}</b><span class="eyebrow">${esc(t('stat_week'))}</span></div>`;
  }

  function renderAreaSelect() {
    if (!state.meta) return;
    const sel = $('#area');
    let html = `<option value="">${esc(t('all_areas'))}</option>`;
    for (const [prov, districts] of Object.entries(state.meta.areas)) {
      if (districts.length) {
        html += `<optgroup label="${esc(place(prov))}"><option value="${esc(prov)}">${esc(place(prov))} · ${esc(t('all_districts'))}</option>`;
        for (const d of districts) html += `<option value="${esc(prov)}|${esc(d)}">${esc(place(d))}${esc(dict().district_suffix)}</option>`;
        html += '</optgroup>';
      } else {
        html += `<option value="${esc(prov)}">${esc(place(prov))}</option>`;
      }
    }
    sel.innerHTML = html;
    sel.value = (draft || state.filters).area;
  }

  // The types in the order both the chips and the Filters window use: the ones with open issues,
  // most first (the server's order), then the other known ones, "Other" last.
  function typeOrder() {
    const known = Object.keys(window.I18N.en.tag_label);
    const ranked = (state.meta?.tags || []).filter((x) => x.count > 0 && x.tag !== 'other').map((x) => x.tag);
    return [...ranked, ...known.filter((k) => k !== 'other' && !ranked.includes(k)), 'other'];
  }

  // The quick type chips: the commonest known types, then any other type that is chosen.
  function quickTypes() {
    const known = Object.keys(window.I18N.en.tag_label);
    const top = typeOrder().filter((x) => x !== 'other' && known.includes(x)).slice(0, QUICK_TYPES);
    return [...top, ...state.filters.tags.filter((x) => !top.includes(x))];
  }

  // The Filters window's types, with their open-issue counts: the first DIALOG_TYPES, then
  // "{n} more". A chosen type the order no longer has (no open issues now) still shows, to be unchosen.
  function renderTagChips() {
    const counts = Object.fromEntries((state.meta?.tags || []).map((x) => [x.tag, x.count]));
    const chosen = (draft || state.filters).tags;
    const order = typeOrder();
    const all = [...order, ...chosen.filter((x) => !order.includes(x))];
    $('#tagChips').innerHTML = all.map((tag, idx) => {
      const on = chosen.includes(tag);
      const n = own(counts, tag);
      return `<button type="button" class="chip${on ? ' on' : ''}" data-tag="${esc(tag)}" aria-pressed="${on}"${idx >= DIALOG_TYPES && !tagsExpanded ? ' hidden' : ''}>` +
        `${esc(tagLabel(tag))}${n ? ` <small>${int(n)}</small>` : ''}</button>`;
    }).join('');
    const more = $('#tagMore');
    more.hidden = all.length <= DIALOG_TYPES;
    more.textContent = tagsExpanded ? t('show_fewer') : t('n_more', { n: all.length - DIALOG_TYPES });
    more.setAttribute('aria-expanded', String(tagsExpanded));
  }

  // The legend: a card on the desktop's map, a line at the top of the phone's list. The last cell
  // is the dot an open issue's pin gets while a fix photo for it is being checked.
  function renderLegend() {
    const rows = [['sev1', '1'], ['sev2', '2–4'], ['sev3', '5–9'], ['sev4', '10+'], ['done', t('legend_fixed')]];
    const html = `<span class="eyebrow">${esc(t('legend_title'))}</span><div class="legend-row">` +
      rows.map(([c, label]) => `<div${c === 'done' ? ' style="margin-left:10px"' : ''}><i style="background:var(--${c})"></i><span>${esc(label)}</span></div>`).join('') +
      `<div><i class="pend-dot"></i><span>${esc(t('legend_pending'))}</span></div>` +
      '</div>';
    document.querySelectorAll('[data-legend]').forEach((el) => { el.innerHTML = html; });
  }

  // "How it works": the same paragraphs as the app's page (mobile/src/i18n.js has the same keys).
  const HOW_KEYS = ['how_report', 'how_tags', 'how_score', 'how_formula', 'how_fixed', 'how_flag', 'how_officials', 'how_account'];
  function renderAbout() {
    const tags = Object.keys(window.I18N.en.tag_label).map(tagLabel).join(' · ');
    $('#aboutBody').innerHTML = HOW_KEYS.map((k) => `<p>${esc(t(k, { tags }))}</p>`).join('');
    renderContact($('#aboutContact'));
  }

  // The window for where reports can't be sent from (see canReportHere): open this site on a phone,
  // and why not here (a computer or tablet, or a phone browser without a camera or location for
  // pages); and a button for each store the server links to (app_links, from /api/meta or, before
  // it answers, config.js), else "coming soon".
  function renderAppDialog() {
    $('#appStepOpen').textContent = t('app_step_open', { site: location.host });
    say($('#appDesktop'), onPhone() ? 'app_browser_cant' : 'app_on_phone');
    const links = state.meta?.app_links || window.ZASYA_CONFIG?.app_links || {};
    const stores = [['ios', 'App Store'], ['android', 'Google Play']]
      .filter(([k]) => typeof links[k] === 'string' && /^https:\/\//i.test(links[k]));
    const el = $('#appLinks');
    if (stores.length) {
      el.replaceChildren(...stores.map(([k, name]) => {
        const a = document.createElement('a');
        a.className = 'btn sm';
        a.href = links[k];
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.textContent = name;
        return a;
      }));
    } else {
      el.textContent = t('app_soon');
    }
  }

  // The server's contact address (ZASYA_CONTACT_EMAIL), as a mailto: link. Not set: a line asking
  // the operator to set it. Nothing until /api/meta has answered.
  function renderContact(el) {
    const raw = typeof state.meta?.contact_email === 'string' ? state.meta.contact_email.trim() : '';
    const email = rules.validEmail(raw) ? raw : '';
    el.classList.toggle('unset', !!state.meta && !email);
    if (email) {
      const a = document.createElement('a');
      a.href = `mailto:${email}`;
      a.textContent = email;
      el.replaceChildren(a);
    } else {
      el.textContent = state.meta ? t('contact_unset') : '';
    }
  }

  // Phones: the part of the map nothing covers, i.e. below the search bar and the chips and above
  // the sheet at its list-mode peek. Fixed while the sheet moves, so pulling it never changes the list.
  function areaBounds() {
    const sz = map.getSize();
    const mapTop = $('#map').getBoundingClientRect().top;
    const top = Math.max(0, $('#mapbar').getBoundingClientRect().bottom - mapTop);
    const bottom = sz.y - sheet.peekList;
    if (!sz.y || bottom - top < 40) return map.getBounds();
    return L.latLngBounds(map.containerPointToLatLng([0, bottom]), map.containerPointToLatLng([sz.x, top]));
  }

  // The listed issues, in the server's order: on phones those in that part of the map; on the
  // desktop all of them, or those on the map with "only what's visible on the map".
  function visibleIssues() {
    if (isPhone()) {
      const b = areaBounds();
      return state.issues.filter((i) => b.contains([i.lat, i.lng]));
    }
    if (!state.filters.inView) return state.issues;
    const b = map.getBounds();
    return state.issues.filter((i) => b.contains([i.lat, i.lng]));
  }

  // "9 reports · 55 likes · Sukhbaatar · 6 days ago": one run of text (styles.css .meta-line).
  // The place is short here; its title has the full one.
  function metaLine(i) {
    const parts = [
      `<span><b>${int(i.report_count)}</b> ${esc(t('n_reports', { n: '' }).trim())}</span>`,
      `<span><b>${int(i.like_count)}</b> ${esc(t('n_likes', { n: '' }).trim())}</span>`,
    ];
    const short = shortArea(i);
    if (short) parts.push(`<span title="${esc(areaLabel(i))}">${esc(short)}</span>`);
    parts.push(`<span>${esc(timeAgo(i.created_at))}</span>`);
    return parts.join(' ');
  }

  // The count and the list. `fromMove`: after the map moved; when the same issues are listed the
  // rows are left as they are.
  function renderList({ fromMove = false } = {}) {
    const list = $('#list');
    const f = state.filters;
    const phone = isPhone();
    $('#csvLink').href = `${API}/api/issues.csv?${queryParams(true)}`; // desktop: what the list shows
    if (state.loading && !state.issues.length) {
      listKey = '';
      listTail = null;
      list.innerHTML = `<li class="loading">${esc(t('loading'))}</li>`;
      $('#count').textContent = phone ? t('loading') : '';
      renderSheetLine(0, 0);
      return;
    }
    if (state.error) {
      listKey = '';
      listTail = null;
      list.innerHTML = `<li class="empty">${esc(t('load_error'))}<br><br><button class="btn outline" id="retryBtn">${esc(t('retry'))}</button></li>`;
      $('#retryBtn').onclick = () => { loadMeta(); loadIssues(); };
      $('#count').textContent = phone ? t('load_error') : '';
      renderSheetLine(0, 0);
      return;
    }
    const items = visibleIssues();
    const total = state.issues.length;
    $('#count').textContent = phone
      ? (items.length ? tn('n_in_area', items.length) : t('none_in_area'))
      : tn('n_issues', items.length, { n: f.inView ? items.length : fmtCount(items.length) });
    renderSheetLine(items.length, total);
    const key = [state.lang, f.sort, f.status, state.selected?.id ?? '', total, items.map((i) => i.id).join(',')].join('|');
    if (fromMove && key === listKey) return;
    listKey = key;
    listTail = null;
    if (!total) {
      list.innerHTML = `<li class="empty">${esc(t('empty'))}</li>`;
      return;
    }
    if (!items.length) {
      // phones: nothing here, but there is elsewhere
      list.innerHTML = phone
        ? `<li class="empty">${esc(total >= LIST_LIMIT ? t('list_capped', { n: LIST_LIMIT }) : tn('n_outside', total, { n: fmtCount(total) }))}` +
          `<br><br><button type="button" class="btn outline" data-show-all>${esc(t('show_all_on_map'))}</button></li>`
        : `<li class="empty">${esc(t('empty'))}</li>`;
      return;
    }
    const ranked = RANKED_SORTS.includes(f.sort) && f.status !== 'fixed';
    const rows = (from, to) => items.slice(from, to).map((i, idx) => rowHtml(i, from + idx, ranked)).join('');
    // A phone's sheet that is down shows no rows: only the first few are drawn, so panning the map
    // doesn't rebuild up to a thousand no one sees. The rest come when the sheet goes up (setSheet).
    const cut = phone && sheet.snap === 'peek' && !state.selected ? PEEK_ROWS : items.length;
    list.innerHTML = rows(0, cut);
    if (items.length > cut) listTail = () => rows(cut, items.length);
  }

  // One row of the list; `idx` its place (the rank, when the sort ranks).
  function rowHtml(i, idx, ranked) {
    return `
      <li class="item${state.selected?.id === i.id ? ' selected' : ''}" data-id="${i.id}" tabindex="0">
        <div>
          <div class="rank${ranked ? '' : ' none'}">${ranked ? idx + 1 : ''}</div>
          <i class="sev" style="background:var(--${SEV_VAR[level(i)]})"></i>
        </div>
        <div class="item-body">
          <div class="item-top">
            ${i.tags.map((x) => `<span class="tag">${esc(tagLabel(x))}</span>`).join('') || `<span class="tag">${esc(tagLabel('other'))}</span>`}
            ${i.status === 'fixed' ? `<span class="pill fixed">${esc(t('fixed'))}</span>` : ''}
            ${fixPending(i) ? `<span class="pill pending">${esc(t('fix_pending_badge'))}</span>` : ''}
          </div>
          <p class="desc${i.description ? '' : ' none'}">${esc(i.description || t('no_description'))}</p>
          <p class="meta-line">${metaLine(i)}</p>
        </div>
        ${small(i) ? `<img class="thumb" src="${esc(small(i))}" alt="" loading="lazy" decoding="async">` : '<div class="thumb"></div>'}
      </li>`;
  }

  // The rows held back while the sheet was down, after the ones drawn (which keep their focus).
  function showListTail() {
    if (!listTail) return;
    const tail = listTail;
    listTail = null;
    $('#list').insertAdjacentHTML('beforeend', tail());
  }

  // The phone sheet's second line, under the count: how to open it while it is down; once up,
  // that the list was cut short, or how many issues are outside this part of the map. Without
  // counts: the last ones (the sheet moved).
  function renderSheetLine(n = sheet.n, total = sheet.total) {
    sheet.n = n;
    sheet.total = total;
    const el = $('#sheetLine');
    if (!isPhone()) { el.hidden = true; return; }
    let html = '';
    if (state.error && !state.loading) html = `<button type="button" class="link-btn" data-retry>${esc(t('retry'))}</button>`;
    else if (sheet.snap === 'peek' || (state.loading && !state.issues.length)) html = esc(t('sheet_hint'));
    else if (total >= LIST_LIMIT) html = esc(t('list_capped', { n: LIST_LIMIT }));
    else if (total > n) {
      html = `${esc(tn('n_outside', total - n))} · <button type="button" class="link-btn" data-show-all>${esc(t('show_all'))}</button>`;
    }
    el.innerHTML = html;
    el.hidden = !html;
  }

  // Room around a fitted map: on phones the search bar and the sheet (at most half up) cover it.
  function fitPadding() {
    if (!isPhone()) return { padding: [24, 24] };
    const top = $('#mapbar').getBoundingClientRect().bottom;
    return { paddingTopLeft: [16, top + 12], paddingBottomRight: [16, Math.min(sheet.h, sheetSizes().half) + 12] };
  }

  // Every loaded issue on the map ("Show all").
  function showAllOnMap() {
    if (!state.issues.length) return;
    map.fitBounds(L.latLngBounds(state.issues.map((i) => [i.lat, i.lng])), { ...fitPadding(), maxZoom: 15, animate: motion() });
  }

  // The new count, read out once (after a search or filters were applied, never after a map move).
  function announceCount() {
    const el = $('#srStatus');
    el.textContent = '';
    requestAnimationFrame(() => { el.textContent = $('#count').textContent; });
  }

  // One issue, over the list. Desktop: the photo first. Phones (in the sheet): a summary first
  // (what, where, the figures and the buttons), so the half-open sheet shows what matters; then the
  // photos, whether it is fixed (or a fix photo is being checked), the dates, the reports and
  // "Report post".
  function renderDetail() {
    const el = $('#detail');
    const i = state.selected;
    $('#panel').classList.toggle('has-detail', !!i);
    if (!i) { el.hidden = true; return; }
    el.hidden = false;
    const phone = isPhone();
    const photos = i.reports;
    const idx = Math.min(state.photoIdx, photos.length - 1);
    const gmaps = `https://www.google.com/maps/dir/?api=1&destination=${i.lat},${i.lng}`;
    const first = photos[0]?.created_at || i.created_at;
    const last = photos[photos.length - 1]?.created_at || i.updated_at;
    const where = phone ? [areaLabel(i), timeAgo(first)].filter(Boolean).join(' · ') : areaLabel(i);
    const head = `
      <div class="detail-head">
        <button class="icon-btn" id="backBtn" aria-label="${esc(t('back_to_list'))}">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15.4 5.4 14 4l-8 8 8 8 1.4-1.4L8.8 12z"/></svg>
        </button>
        <strong>#${i.id}</strong>
        <span class="detail-pills">
          <span class="pill ${i.status === 'fixed' ? 'fixed' : 'open'}">${esc(t(i.status === 'fixed' ? 'fixed' : 'open'))}</span>
          ${fixPending(i) ? `<span class="pill pending">${esc(t('fix_pending_badge'))}</span>` : ''}
          ${i.is_demo ? `<span class="pill demo">${esc(t('demo'))}</span>` : ''}
        </span>
      </div>`;
    const gallery = `
      <div class="gallery">
        <a href="${esc(photos[idx].photo_url)}" target="_blank" rel="noopener">
          <img class="main" src="${esc(photos[idx].photo_url)}" alt="">
        </a>
      </div>
      ${photos.length > 1 ? `<div class="thumbs">${photos.map((p, n) =>
        `<img src="${esc(small(p))}" data-idx="${n}" class="${n === idx ? 'on' : ''}" alt="" loading="lazy" decoding="async">`).join('')}</div>` : ''}`;
    const summary = `
        <div class="detail-title">
          <h2>${i.tags.map((x) => esc(tagLabel(x))).join(' · ') || esc(tagLabel('other'))}</h2>
          <div class="meta"><span>${esc(where)}</span></div>
        </div>
        <div class="figures">
          <div class="figure"><b>${int(i.score)}</b><span class="eyebrow">${esc(t('score'))}</span></div>
          <div class="figure"><b>${i.report_count}</b><span class="eyebrow">${esc(t('n_reports', { n: '' }).trim())}</span></div>
          <div class="figure"><b>${i.like_count}</b><span class="eyebrow">${esc(t('n_likes', { n: '' }).trim())}</span></div>
        </div>
        <div class="actions">
          <button class="btn ${i.liked ? 'on' : ''}" id="likeBtn" aria-pressed="${!!i.liked}" aria-busy="${state.likeBusy}">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 21h4V9H2v12Zm20-11a2 2 0 0 0-2-2h-6.3l1-4.6v-.3c0-.4-.2-.8-.4-1.1L13.2 1 6.6 7.6C6.2 8 6 8.5 6 9v10a2 2 0 0 0 2 2h9c.8 0 1.5-.5 1.8-1.2l3-7.1c.1-.2.2-.5.2-.7v-2Z"/></svg>
            <span>${esc(t(i.liked ? 'liked' : 'like'))}</span>
            <span class="like-n">${int(i.like_count)}</span>
          </button>
          <a class="btn outline" href="${gmaps}" target="_blank" rel="noopener">
            <svg viewBox="0 0 24 24"><path d="M21.7 11.3 12.7 2.3a1 1 0 0 0-1.4 0l-9 9a1 1 0 0 0 0 1.4l9 9a1 1 0 0 0 1.4 0l9-9a1 1 0 0 0 0-1.4ZM14 14.5V12h-4v3H8v-4a1 1 0 0 1 1-1h5V7.5l3.5 3.5-3.5 3.5Z"/></svg>
            ${esc(t('directions'))}
          </a>
          <button class="btn outline" id="copyBtn">
            <svg viewBox="0 0 24 24"><path d="M16 1H4a2 2 0 0 0-2 2v14h2V3h12V1Zm3 4H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2Zm0 16H8V7h11v14Z"/></svg>
            ${esc(t('copy_link'))}
          </button>
        </div>`;
    const rest = `
        ${fixBlock(i)}
        <dl class="dl">
          <dt>${esc(t('first_reported'))}</dt><dd>${esc(fmtDate(first))} (${esc(timeAgo(first))})</dd>
          <dt>${esc(t('last_report'))}</dt><dd>${esc(fmtDate(last))} (${esc(timeAgo(last))})</dd>
          <dt>${esc(t('coordinates'))}</dt><dd>${i.lat.toFixed(6)}, ${i.lng.toFixed(6)}</dd>
        </dl>
        <div>
          <h3 class="section-title">${esc(t('reports_title'))} <span style="color:var(--muted)">${photos.length}</span></h3>
          <ul class="reports" id="reportRows">
            ${photos.slice().reverse().map((p) => `
              <li data-report="${Number(p.id)}"${p.mine === true ? ' class="mine"' : ''}>
                <div>
                  <p class="${p.description ? '' : 'desc none'}">${esc(p.description || t('no_description'))}</p>
                  <small>${esc(timeAgo(p.taken_at || p.created_at))}${p.accuracy ? ` · ±${Math.round(p.accuracy)} m` : ''}</small>
                  <div class="flag-line">${reportActions(p)}</div>
                </div>
                <img src="${esc(small(p))}" data-idx="${photos.indexOf(p)}" alt="" loading="lazy" decoding="async">
                ${state.flagOpen === p.id && !p.flagged_by_me && p.mine !== true ? flagPicker() : ''}
              </li>`).join('')}
          </ul>
        </div>
        <div class="post-flag" id="postFlag">
          ${i.flagged_by_me
            ? `<small class="flagged" id="postFlagged" tabindex="-1">${esc(t('post_flagged_already'))}</small>`
            : `<button type="button" class="link-btn flag-btn" id="postFlagBtn" data-post-flag aria-expanded="${state.postFlagOpen}">${esc(t('post_flag'))}</button>`}
          ${state.postFlagOpen && !i.flagged_by_me ? postFlagPicker() : ''}
        </div>`;
    el.innerHTML = phone
      ? `${head}<div class="detail-body detail-summary">${summary}</div>${gallery}<div class="detail-body">${rest}</div>`
      : `${head}${gallery}<div class="detail-body">${summary}${rest}</div>`;
    el.querySelectorAll('img[data-idx]').forEach((img) => img.addEventListener('click', () => {
      state.photoIdx = +img.dataset.idx;
      renderDetail();
      el.scrollTop = phone ? el.querySelector('.gallery').offsetTop - el.querySelector('.detail-head').offsetHeight : 0;
    }));
    $('#backBtn').onclick = () => closeIssue({ focusRow: true });
    $('#likeBtn').onclick = onLike;
    $('#postFlag').addEventListener('click', (e) => {
      const reason = e.target.closest('[data-post-reason]');
      if (e.target.closest('[data-post-flag]')) togglePostFlag(!state.postFlagOpen);
      else if (e.target.closest('[data-post-cancel]')) togglePostFlag(false);
      else if (reason) flagIssue(reason.dataset.postReason);
    });
    $('#copyBtn').onclick = async () => {
      const url = `${location.origin}${location.pathname}#issue=${i.id}`;
      try { await navigator.clipboard.writeText(url); toast(t('copied')); } catch { prompt('', url); }
    };
    $('#reportRows').addEventListener('click', (e) => {
      const row = e.target.closest('li[data-report]');
      if (!row) return;
      const id = +row.dataset.report;
      if (e.target.closest('[data-flag]')) toggleFlagPicker(state.flagOpen === id ? null : id, id);
      else if (e.target.closest('[data-flag-cancel]')) toggleFlagPicker(null, id);
      else if (e.target.closest('[data-reason]')) flagReport(id, e.target.closest('[data-reason]').dataset.reason);
      else if (e.target.closest('[data-delete]')) deleteReport(id);
      else if (e.target.closest('[data-block]')) blockAuthor(id);
    });
  }

  // Under each report: "Your report" and Delete when the signed-in account sent it (the server's
  // "mine"), else "Report photo" (or that this device already reported it) and "Block sender".
  function reportActions(p) {
    if (p.mine === true) {
      return `<span class="eyebrow mine-label">${esc(t('your_report'))}</span>` +
        `<button type="button" class="link-btn flag-btn" data-delete${state.deleteBusy ? ' disabled' : ''}>${esc(t('delete'))}</button>`;
    }
    const block = `<button type="button" class="link-btn flag-btn block-btn" data-block${state.blockBusy ? ' disabled' : ''}>${esc(t('block_person'))}</button>`;
    if (p.flagged_by_me) return `<small class="flagged">${esc(t('flagged_already'))}</small>${block}`;
    return `<button type="button" class="link-btn flag-btn" data-flag aria-expanded="${state.flagOpen === p.id}">${esc(t('flag_photo'))}</button>${block}`;
  }

  // Whether it is fixed. Saying so takes a photo at the place in the Zasya app (the website can't
  // take one), and the issue moves to Fixed only once that photo has been checked. Fixed: the
  // approved "after" photo (only one a moderator approved is ever sent), never part of the gallery.
  // Open: the signed-in account's own photo waiting, someone's photo waiting, or how to say it's fixed.
  function fixBlock(i) {
    const note = `<p class="help">${esc(t('fixed_note'))}</p>`;
    if (i.status === 'fixed') {
      const a = i.after_photo;
      const full = a && typeof a.photo_url === 'string' ? a.photo_url : '';
      if (!full) return note;
      const when = a.created_at && !Number.isNaN(Date.parse(a.created_at)) ? ` <small>${esc(fmtDate(a.created_at))}</small>` : '';
      return `
        <figure class="after-photo">
          <a href="${esc(full)}" target="_blank" rel="noopener"><img src="${esc(a.thumb_url || full)}" alt="${esc(t('after_photo'))}" loading="lazy" decoding="async"></a>
          <figcaption><span class="eyebrow">${esc(t('after_photo'))}</span>${when}</figcaption>
        </figure>
        ${note}`;
    }
    let body;
    if (i.my_fix === 'pending') body = `<strong>${esc(t('fix_mine_pending'))}</strong><p class="help">${esc(t('fix_pending_help'))}</p>`;
    else if (i.fix_pending) body = `<p>${esc(t('fix_pending_body'))}</p>`;
    else body = `${i.my_fix === 'rejected' ? `<p class="help">${esc(t('fix_mine_rejected'))}</p>` : ''}<p>${esc(t('fix_prompt_web'))}</p>`;
    return `<div class="fix-box">${body}</div>`;
  }

  // ---------------------------------------------------------------- photo flags
  const FLAG_REASONS = ['person', 'not_hazard', 'inappropriate', 'other'];

  function flagPicker() {
    const off = state.flagBusy ? ' disabled' : '';
    return `
      <div class="flag-pick" role="group" aria-labelledby="flagTitle" aria-busy="${state.flagBusy}">
        <span class="eyebrow" id="flagTitle">${esc(t('flag_title'))}</span>
        <div class="chips">
          ${FLAG_REASONS.map((r) => `<button type="button" class="chip" data-reason="${r}"${off}>${esc(t(`flag_${r}`))}</button>`).join('')}
          <button type="button" class="link-btn" data-flag-cancel${off}>${esc(t('cancel'))}</button>
        </div>
      </div>`;
  }

  // Open the reason picker under one report (or close it: id = null) and keep keyboard focus
  // on that report's row.
  function toggleFlagPicker(id, rowId) {
    if (state.flagBusy) return;
    state.flagOpen = id;
    renderDetailKeepScroll();
    const row = $('#detail').querySelector(`li[data-report="${rowId}"]`);
    (id ? row?.querySelector('[data-reason]') : row?.querySelector('[data-flag]'))?.focus();
  }

  // Like YouTube's "Report": the flag goes to the moderators, who decide. Flags never hide a photo
  // by themselves, and how many a photo has is never shown here (the server doesn't send it).
  async function flagReport(reportId, reason) {
    const i = state.selected;
    if (!i || state.flagBusy || !FLAG_REASONS.includes(reason)) return;
    state.flagBusy = true;
    const pick = $('#detail').querySelector(`li[data-report="${reportId}"] .flag-pick`);
    if (pick) {
      pick.setAttribute('aria-busy', 'true');
      pick.querySelectorAll('button').forEach((b) => { b.disabled = true; });
    }
    try {
      await api(`/api/reports/${reportId}/flag`, {
        method: 'POST',
        body: { device_id: state.deviceId, reason },
      });
      state.flagBusy = false;
      state.flagOpen = null;
      toast(t('flag_thanks'), 3600);
      const flagged = i.reports.find((p) => p.id === reportId);
      if (flagged) flagged.flagged_by_me = true; // shown straight away, confirmed by the reload below
      renderDetailKeepScroll();
      if (state.selected?.id === i.id) await reloadSelected();
    } catch (e) {
      state.flagBusy = false;
      if (e.status === 404) {
        state.flagOpen = null;
        toast(t('flag_gone'));
        reloadSelected();
      } else {
        toast(e.status === 429 ? t('err_rate_limited') : t('load_error'));
        renderDetailKeepScroll();
      }
    }
  }

  // ---------------------------------------------------------------- post reports
  // "Report post": the whole issue (fake, a duplicate, in the wrong place, offensive), as anonymous
  // as "Report photo" (this device). It goes to the moderators' "Reported posts"; nothing is hidden
  // by it and no count is shown.
  const ISSUE_FLAG_REASONS = ['fake', 'duplicate', 'wrong_place', 'inappropriate', 'other'];
  let postFlagSeq = 0; // bumped when an issue opens or closes: a late answer leaves the new one alone

  function postFlagPicker() {
    const off = state.postFlagBusy ? ' disabled' : '';
    return `
      <div class="flag-pick" role="group" aria-labelledby="postFlagTitle" aria-busy="${state.postFlagBusy}">
        <span class="eyebrow" id="postFlagTitle">${esc(t('post_flag_title'))}</span>
        <div class="chips">
          ${ISSUE_FLAG_REASONS.map((r) => `<button type="button" class="chip" data-post-reason="${r}"${off}>${esc(t(`post_flag_${r}`))}</button>`).join('')}
          <button type="button" class="link-btn" data-post-cancel${off}>${esc(t('cancel'))}</button>
        </div>
      </div>`;
  }

  // Show the reasons (focus on the first) or put them away (focus back on "Report post").
  function togglePostFlag(open) {
    if (state.postFlagBusy || !state.selected) return;
    state.postFlagOpen = open;
    renderDetailKeepScroll();
    const box = $('#postFlag');
    (open ? box?.querySelector('[data-post-reason]') : box?.querySelector('[data-post-flag]'))?.focus();
  }

  async function flagIssue(reason) {
    const i = state.selected;
    if (!i || state.postFlagBusy || !ISSUE_FLAG_REASONS.includes(reason)) return;
    const seq = postFlagSeq;
    const hadFocus = $('#postFlag')?.contains(document.activeElement);
    state.postFlagBusy = true;
    const pick = $('#postFlag')?.querySelector('.flag-pick');
    if (pick) {
      pick.setAttribute('aria-busy', 'true');
      pick.querySelectorAll('button').forEach((b) => { b.disabled = true; });
    }
    try {
      await api(`/api/issues/${i.id}/flag`, { method: 'POST', body: { device_id: state.deviceId, reason } });
      toast(t('post_flag_thanks'), 3600);
      if (seq !== postFlagSeq) return; // closed, or another issue opened, meanwhile
      state.postFlagBusy = false;
      state.postFlagOpen = false;
      if (state.selected?.id !== i.id) return;
      state.selected.flagged_by_me = true; // shown straight away, confirmed by the reload below
      renderDetailKeepScroll();
      if (hadFocus) quietFocus($('#postFlagged'));
      await reloadSelected();
    } catch (e) {
      if (seq !== postFlagSeq) return;
      state.postFlagBusy = false;
      if (e.status === 404) {
        state.postFlagOpen = false;
        if (state.selected?.id === i.id) issueGone();
        else { toast(t('issue_gone'), 3600); loadMeta(); loadIssues(); }
      } else {
        toast(e.status === 429 || e.code === 'rate_limited' ? t('err_rate_limited') : t('load_error'));
        if (state.selected?.id === i.id) {
          renderDetailKeepScroll();
          if (hadFocus) quietFocus($('#postFlag')?.querySelector('[data-post-reason]'));
        }
      }
    }
  }

  // ---------------------------------------------------------------- your own reports
  // A yes / no question in a <dialog>. Resolves true only for the OK button; Esc, Cancel or
  // closing it any other way is a no. (Same as the moderator page's.) `links`: the Terms of use and
  // Privacy policy links show under the text (agreeing to them).
  function confirmDlg(title, body, okLabel, { links = false } = {}) {
    const dlg = $('#confirmDlg');
    $('#confirmTitle').textContent = title;
    $('#confirmBody').textContent = body;
    $('#confirmOk').textContent = okLabel;
    $('#confirmLinks').hidden = !links;
    const form = dlg.querySelector('form');
    dlg.returnValue = '';
    dlg.showModal();
    return new Promise((resolve) => {
      // Decide on the click itself (submit fires synchronously; the close event is queued and
      // reads a returnValue a later dialog may have changed).
      const onSubmit = (e) => done(e.submitter?.value === 'ok');
      const onClose = () => done(false);
      function done(ok) {
        form.removeEventListener('submit', onSubmit);
        dlg.removeEventListener('close', onClose);
        resolve(ok);
      }
      form.addEventListener('submit', onSubmit);
      dlg.addEventListener('close', onClose);
    });
  }

  // Delete one of your own reports (and its photo). The server checks that the signed-in account
  // sent it. The issue goes too when it was its last visible report.
  async function deleteReport(reportId) {
    const i = state.selected;
    const p = i?.reports.find((x) => x.id === reportId);
    if (!p || p.mine !== true || state.deleteBusy || $('#confirmDlg').open) return;
    // "mine" comes from the browser's cookie, which another tab may have signed in meanwhile.
    if (!state.authReady) await restored;
    if (!state.user) await refreshMe();
    if (!state.user) { openAuth(); return; }
    const last = i.reports.length === 1;
    const ok = await confirmDlg(t('delete_report_title'),
      `${t('delete_report_body')}${last ? ` ${t('delete_report_last')}` : ''}`, t('delete'));
    if (!ok || state.selected?.id !== i.id || !state.user) return;
    const gen = state.gen;
    state.deleteBusy = true;
    renderDetailKeepScroll();
    try {
      const res = await authed(`/api/reports/${reportId}/delete`, {});
      state.deleteBusy = false; // the report is gone whoever is signed in now: the page catches up
      toast(t('report_deleted'));
      if (res.issue_deleted) {
        if (state.selected?.id === i.id) closeIssue();
      } else if (state.selected?.id === i.id) {
        await reloadSelected();
      }
      loadMeta();   // counts and tags
      loadIssues(); // the issue's counts, cover photo and description, or the issue itself
    } catch (e) {
      state.deleteBusy = false;
      if (gen !== state.gen) return;
      if (e.status === 401 || e.code === 'csrf_failed') {
        endSession();
        openAuth({ notice: 'err_session_ended' });
      } else if (e.status === 404) {
        toast(t('flag_gone'), 3600); // deleted or hidden meanwhile
        reloadSelected();
      } else {
        toast(t(...errorMsg(e)), 3600);
        if (e.code === 'not_owner') reloadSelected();
      }
    } finally {
      state.deleteBusy = false;
      if (state.selected?.id === i.id) renderDetailKeepScroll();
    }
  }

  // ---------------------------------------------------------------- blocking someone
  // "Block sender" under someone else's report: from now on the signed-in account sees nothing that
  // person sent (the server leaves their reports out of this account's lists, map and issues, and an
  // issue only they reported goes), and the photo is reported to the moderators. "Show blocked
  // people again" in the account menu undoes it.
  async function blockAuthor(reportId) {
    const i = state.selected;
    const p = i?.reports.find((x) => x.id === reportId);
    if (!p || p.mine === true || state.blockBusy || $('#confirmDlg').open) return;
    if (!state.authReady) await restored;
    if (!state.user) await refreshMe();
    if (!state.user) { openAuth({ notice: 'block_sign_in' }); return; }
    const ok = await confirmDlg(t('block_title'), t('block_body'), t('block_ok'));
    if (!ok || state.selected?.id !== i.id || !state.user) return;
    const gen = state.gen;
    state.blockBusy = true;
    renderDetailKeepScroll();
    try {
      const res = await authed(`/api/reports/${reportId}/block`, { device_id: state.deviceId });
      state.blockBusy = false;
      preview.cache.clear(); // counts fetched before still had their reports
      toast(t('blocked_done'), 3600);
      if (gen === state.gen) refreshMe(); // blocked_count, for "Show blocked people again"
      if (res.issue_hidden) {
        if (state.selected?.id === i.id) closeIssue(); // nothing of it is left for this account
      } else if (state.selected?.id === i.id) {
        // Without that hint the reload finds out: a 404 means only the blocked person had reported
        // it, so it just closes (the "blocked" toast stays; no "removed or hidden" over it).
        await reloadSelected({ gone: closeIssue });
      }
      loadIssues(); // their issues, cover photos and descriptions go from this account's list
    } catch (e) {
      state.blockBusy = false;
      if (gen !== state.gen) return;
      if (e.status === 401 || e.code === 'csrf_failed') {
        endSession();
        openAuth({ notice: 'err_session_ended' });
      } else if (e.status === 404) {
        toast(t('flag_gone'), 3600); // hidden or deleted meanwhile
        reloadSelected();
      } else {
        toast(t(...errorMsg(e)), 3600); // own_report, rate_limited
      }
    } finally {
      state.blockBusy = false;
      if (state.selected?.id === i.id) renderDetailKeepScroll();
    }
  }

  // ---------------------------------------------------------------- the terms, for older accounts
  // Accounts from before the terms (and App Review's, made on the command line) agree to them once,
  // here, before they like: the server answers 403 terms_required until they have.
  async function agreeToTerms() {
    if (!state.user || $('#confirmDlg').open) return false;
    const ok = await confirmDlg(t('terms_update_title'), t('terms_update_body'), t('terms_agree'), { links: true });
    if (!ok || !state.user) return false;
    const gen = state.gen;
    try {
      const res = await authed('/api/auth/accept-terms', { accept_terms: true });
      if (gen !== state.gen) return false;
      if (res?.user) setUser(res.user);
      return true;
    } catch (e) {
      if (gen === state.gen) {
        if (e.status === 401 || e.code === 'csrf_failed') {
          endSession();
          openAuth({ notice: 'err_session_ended' });
        } else {
          toast(t(...errorMsg(e)), 3600);
        }
      }
      return false;
    }
  }

  // Re-render the open issue in place: same scroll position, and keyboard focus back on the
  // button that had it (the detail's markup is rebuilt).
  function renderDetailKeepScroll() {
    const el = $('#detail');
    const top = el.scrollTop;
    const focusId = el.contains(document.activeElement) ? document.activeElement.id : '';
    renderDetail();
    el.scrollTop = top;
    if (focusId) quietFocus(document.getElementById(focusId));
  }

  // Focus the page moves itself (a redrawn button, the back button of an issue just opened): unlike
  // the keyboard's Tab into the phone's sheet, it doesn't pull the sheet up.
  function quietFocus(el, opts) {
    if (!el) return;
    focusQuiet = true;
    try { el.focus(opts); } finally { focusQuiet = false; }
  }

  // A fresh copy of one issue: the open detail (if it is still this one) and its list row.
  function applyIssue(issue) {
    if (state.selected?.id === issue.id) {
      state.selected = issue;
      state.photoIdx = Math.min(state.photoIdx, issue.reports.length - 1);
      renderDetailKeepScroll();
    }
    const idx = state.issues.findIndex((x) => x.id === issue.id);
    if (idx >= 0) {
      // The list item's fields only (fix_pending is one of them: the row's badge and the pin's dot).
      const {
        reports, liked, flagged_by_me, my_fix, after_photo, photo_count, fixed_votes_needed, voted_fixed, ...summary
      } = issue;
      state.issues[idx] = { ...state.issues[idx], ...summary };
      renderList();
      renderMarkers(); // redraws the pins only if a status, a count or a waiting fix photo changed
    }
  }

  // Re-fetch the open issue in place (after a flag, a sign-in or a sign-out), keeping the
  // reader's scroll position. "liked" comes from the session cookie, the rest from this device.
  // `gone`: what to do when the issue no longer exists for this reader (default: say so and close).
  async function reloadSelected({ gone = issueGone } = {}) {
    const id = state.selected?.id;
    if (!id) return;
    const seq = state.likeSeq;
    try {
      const issue = await api(issueUrl(id));
      if (state.selected?.id !== id) return; // the reader moved on
      if (seq !== state.likeSeq) return;     // a like's answer came meanwhile, and is newer
      applyIssue(issue);
    } catch (e) {
      if (e.status === 404 && state.selected?.id === id) gone();
    }
  }

  // ---------------------------------------------------------------- actions
  // Open one issue. `focus`: keyboard focus goes to its back button (opened from the list);
  // `snap`: the phone sheet's position for it (default: up to half, full stays full); `fromUrl`:
  // the address already says #issue=id (a shared link, Back or Forward).
  async function openIssue(id, { fly = true, focus = false, snap = null, fromUrl = false } = {}) {
    if (opening === id) return;
    opening = id;
    const seq = ++openSeq;
    try {
      if (nav.backing) await nav.backing; // the history step of the issue just closed comes first
      if (seq !== openSeq) return;
      if (!fromUrl) setIssueHash(id);
      const issue = await api(issueUrl(id));
      if (seq !== openSeq) return; // closed, or another one opened, meanwhile
      state.selected = issue;
      state.photoIdx = 0;
      state.flagOpen = null;
      state.postFlagOpen = false;
      state.postFlagBusy = false;
      postFlagSeq++;
      renderDetail();
      $('#detail').scrollTop = 0;
      highlightMarker(id);
      document.querySelectorAll('.item').forEach((el) => el.classList.toggle('selected', +el.dataset.id === id));
      if (isPhone()) setSheet(snap || (sheet.snap === 'full' ? 'full' : 'half'));
      if (focus) quietFocus($('#backBtn'), { preventScroll: true });
      if (fly) focusIssueOnMap(issue);
    } catch (e) {
      if (seq !== openSeq) return;
      if (e.status === 404) issueGone();
      else { toast(t('load_error')); closeIssue(); }
    } finally {
      if (opening === id) opening = null;
    }
  }

  // The issue's pin on the map: out of its cluster, and clear of the search bar and the sheet.
  function focusIssueOnMap(issue) {
    const ll = L.latLng(issue.lat, issue.lng);
    const m = markers.get(issue.id);
    if (!m) { panIntoView(ll, 17); return; }
    // markercluster glides over to a pin off the map (panTo, animated): with reduced motion, jump there first
    if (!motion() && !map.getBounds().contains(ll)) map.setView(ll, map.getZoom(), { animate: false });
    cluster.zoomToShowLayer(m, () => panIntoView(ll));
  }

  // Desktop: centre the map on it. Phones: unless it is already in sight, put it in the middle of
  // the map's free band, between the search bar and the sheet. `zoom`: to that zoom, always moving.
  function panIntoView(ll, zoom) {
    if (!isPhone()) { map.setView(ll, zoom || map.getZoom(), { animate: motion() }); return; }
    const z = zoom || map.getZoom();
    const sz = map.getSize();
    const top = $('#mapbar').getBoundingClientRect().bottom;
    if (!zoom) {
      const p = map.latLngToContainerPoint(ll); // the pin's foot: the pin stands about 44 px above it
      if (p.x > 16 && p.x < sz.x - 16 && p.y - 44 > top && p.y < sz.y - sheet.h - 4) return;
    }
    const dy = sz.y / 2 - (top + (sz.y - sheet.h - top) / 2);
    map.setView(map.unproject(map.project(ll, z).add([0, dy]), z), z, { animate: motion() });
  }

  // The open (or clicked) issue no longer exists publicly: its photos were hidden or it was
  // deleted since the list was loaded. Say so and drop it from the list and map.
  function issueGone() {
    toast(t('issue_gone'), 3600);
    closeIssue();
    loadMeta();
    loadIssues();
  }

  // Back to the list. `viaHistory`: Back already took the address there. `focusRow`: keyboard
  // focus goes back to the issue's row (or the count, when the row is gone).
  function closeIssue({ viaHistory = false, focusRow = false } = {}) {
    const old = state.selected?.id;
    openSeq++; // an issue still being fetched doesn't open after all
    state.selected = null;
    state.flagOpen = null;
    state.postFlagOpen = false;
    state.postFlagBusy = false;
    postFlagSeq++;
    renderDetail();
    highlightMarker(null);
    document.querySelectorAll('.item.selected').forEach((el) => el.classList.remove('selected'));
    if (!viaHistory) clearIssueHash();
    if (isPhone()) setSheet(sheet.snap, { animate: false }); // the sheet's head is the list's again
    if (focusRow) {
      // The page's own move, so the sheet stays where it is (Esc: the issue first, then the sheet),
      // with the row scrolled into the part of it that is up.
      const row = old != null ? document.querySelector(`.item[data-id="${old}"]`) : null;
      quietFocus(row || $('#count'), { preventScroll: isPhone() });
      if (row && isPhone()) revealInSheet(row);
    }
  }

  // Phones: scroll the list so `el` is in the part of the sheet that is up (at half the list
  // doesn't scroll by hand). Down at peek none of it shows, and it is left as it is.
  function revealInSheet(el) {
    const body = $('#sheetBody');
    const box = body.getBoundingClientRect();
    const bottom = Math.min(box.bottom, window.innerHeight - $('#safeProbe').offsetHeight);
    const r = el.getBoundingClientRect();
    if (bottom - box.top < r.height) return;
    if (r.top < box.top) body.scrollTop -= box.top - r.top;
    else if (r.bottom > bottom) body.scrollTop += r.bottom - bottom;
  }

  // The address of an open issue (#issue=id, for copying and reloading). Phones add one history
  // entry for it, so the browser's Back closes it instead of leaving the site; the desktop
  // replaces the address, as it always has. An address that already names an issue (that entry,
  // or a shared link opened here) is replaced, so Back never lands on an issue that was left.
  function setIssueHash(id) {
    const url = `#issue=${id}`;
    if (location.hash === url) return;
    if (isPhone() && !history.state?.zasyaDetail && !/issue=\d/.test(location.hash)) history.pushState({ zasyaDetail: true }, '', url);
    else history.replaceState(history.state, '', url);
  }

  function clearIssueHash() {
    if (history.state?.zasyaDetail) {
      nav.backing = new Promise((res) => { nav.done = res; setTimeout(res, 400); });
      history.back();
    } else if (location.hash) {
      history.replaceState(null, '', location.pathname + location.search);
    }
  }

  // Back, Forward, or an edited address: open or close the issue it names.
  function syncFromUrl() {
    nav.done?.();
    nav.backing = null;
    nav.done = null;
    const m = location.hash.match(/issue=(\d+)/);
    if (m) {
      if (state.selected?.id !== +m[1]) openIssue(+m[1], { fromUrl: true });
    } else if (state.selected) {
      // Back is a way back to the list too: keyboard focus that was in the issue goes to its row
      closeIssue({ viaHistory: true, focusRow: $('#detail').contains(document.activeElement) });
    }
  }

  // ---------------------------------------------------------------- likes (need an account)
  // Liking needs a signed-in account with a confirmed email that isn't banned; the server checks
  // all of it again. Signed out, the Like button opens the sign-in window and the like is sent
  // once the account can like.
  async function onLike() {
    const i = state.selected;
    if (!i || state.likeBusy) return;
    if (!state.authReady) await restored; // a shared link opened just now: the session may still be loading
    if (state.selected?.id !== i.id) return;
    let u = state.user;
    if (!u) { openAuth({ intent: 'like', likeId: i.id }); return; }
    let switched = false;
    if (!u.email_verified) {
      const before = int(u.id);
      u = (await refreshMe()).user; // confirmed in another tab since?
      if (!u) { openAuth({ intent: 'like', likeId: i.id, notice: 'err_session_ended' }); return; }
      if (state.selected?.id !== i.id) return;
      // Another account signed in meanwhile (another tab): the button pressed showed the old
      // account's "Like", and this one may like the issue already. Like it, never take it back.
      switched = int(u.id) !== before;
    }
    if (u.banned) { toast(t('err_account_banned'), 4200); return; }
    if (!u.email_verified) { toast(t('err_email_not_verified'), 4200); openMenu({ focus: true }); return; }
    if (u.terms_accepted === false && !(await agreeToTerms())) return;
    if (state.selected?.id !== i.id) return;
    likeIssue(i.id, { ensure: switched });
  }

  // Toggle this account's like. `ensure` (after signing in for this like, or when another account
  // took over the page): only make sure the issue is liked. The account may have liked it already
  // (in the app, say), and a like is a toggle.
  async function likeIssue(id, { ensure = false } = {}) {
    if (state.likeBusy) return;
    const gen = state.gen;
    state.likeBusy = true;
    $('#likeBtn')?.setAttribute('aria-busy', 'true');
    try {
      let issue = null;
      if (ensure) {
        issue = await api(issueUrl(id));
        if (gen !== state.gen) return;
      }
      if (!issue?.liked) {
        const updated = await authed(`/api/issues/${id}/like`, {});
        if (gen !== state.gen) return;
        issue = keepDeviceFields(updated);
      }
      state.likeSeq++; // reloads still on their way were asked before this like: theirs is older
      applyIssue(issue);
    } catch (e) {
      if (gen === state.gen) likeFailed(e, id);
    } finally {
      state.likeBusy = false;
      $('#likeBtn')?.setAttribute('aria-busy', 'false');
    }
  }

  // The like answer is sent without this device's id (likes belong to the account), so its
  // "flagged_by_me" (the post's and each photo's) is not this device's: keep the ones the page has.
  function keepDeviceFields(issue) {
    const cur = state.selected?.id === issue.id ? state.selected : null;
    if (!cur) return issue;
    const flagged = new Set(cur.reports.filter((p) => p.flagged_by_me).map((p) => p.id));
    return {
      ...issue,
      flagged_by_me: !!(issue.flagged_by_me || cur.flagged_by_me),
      reports: issue.reports.map((p) => (flagged.has(p.id) ? { ...p, flagged_by_me: true } : p)),
    };
  }

  function likeFailed(e, id) {
    if (e.status === 401 || e.code === 'csrf_failed') {
      // The session ended (expired, signed out in another tab, revoked): sign in again for it.
      endSession();
      openAuth({ intent: 'like', likeId: id, notice: 'err_session_ended' });
    } else if (e.code === 'email_not_verified') {
      if (state.user) setUser({ ...state.user, email_verified: false });
      toast(t('err_email_not_verified'), 4200);
      openMenu({ focus: true });
    } else if (e.code === 'account_banned') {
      if (state.user) setUser({ ...state.user, banned: true });
      toast(t('err_account_banned'), 4200);
    } else if (e.code === 'terms_required') {
      // The account hasn't agreed to the terms yet (the page didn't know): agree, then like.
      if (state.user) setUser({ ...state.user, terms_accepted: false });
      agreeToTerms().then((ok) => { if (ok) likeIssue(id, { ensure: true }); });
    } else if (e.status === 404) {
      if (state.selected?.id === id) issueGone();
      else { toast(t('issue_gone'), 3600); loadMeta(); loadIssues(); } // the reader moved on meanwhile
    } else {
      toast(t(...errorMsg(e)), 3600);
    }
  }

  let toastTimer;
  function toast(msg, ms = 2200) {
    const el = $('#toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), ms);
  }

  // ---------------------------------------------------------------- reporting from a phone's browser
  // The website takes reports too, but only on a phone, and only as the app does: a photo taken
  // here and now with the camera (getUserMedia, never a file picker, so nothing from the gallery or
  // a computer) and the phone's precise position. Anywhere else "Report a problem" opens the window
  // that says to report from a phone. For a report sent with a website sign-in the server checks
  // the phone and the accuracy again (server.py web_photo_problem); the app is not affected.
  const WEB_ACCURACY_M = 100;  // server.py WEB_MAX_ACCURACY_M
  const NEARBY_M = 40;         // "is this the same issue?", asked as the app asks it (its NEARBY_RADIUS_M)
  const PHOTO_MAX_SIDE = 2400; // the app sends photos at most this size too
  // A phone's browser (server.py PHONE_UA_RE); tablets and computers say otherwise.
  const PHONE_UA = /iPhone|iPod|Android.*Mobile|Mobile.*Firefox|Windows Phone|IEMobile|Opera Mini/i;
  const onPhone = () => PHONE_UA.test(navigator.userAgent) && window.matchMedia('(pointer: coarse)').matches;
  const canReportHere = () => onPhone() && window.isSecureContext && !!navigator.mediaDevices?.getUserMedia
    && 'geolocation' in navigator;

  const rp = {
    gen: 0,          // bumped as the window opens and closes: late camera, position and server answers are dropped
    cam: 'off',      // off | starting | live | denied | failed
    stream: null,
    shot: '',        // the photo taken, a JPEG data: URL (the server takes it as it is)
    loc: 'waiting',  // waiting | denied | failed | ok
    locAsked: false, // the location was asked for (after the camera: see askLocation)
    watch: null,
    fix: null,       // the newest position: { lat, lng, accuracy }
    nearby: [],      // issues within NEARBY_M of where that was last asked (nearAt)
    nearAt: null,
    joinId: null,    // the issue this photo joins; null: a new issue
    decided: false,  // "is this the same issue?" was answered
    tags: [],
    busy: false,
    done: null,      // the server's answer, once sent
  };

  // Metres between two { lat, lng } (haversine).
  function metersBetween(a, b) {
    const r = Math.PI / 180, dLat = (b.lat - a.lat) * r, dLng = (b.lng - a.lng) * r;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(dLng / 2) ** 2;
    return 12742000 * Math.asin(Math.sqrt(h));
  }

  // "Report a problem". Reporting needs a signed-in account with a confirmed email that has agreed
  // to the terms (the server checks it all again): signed out, the sign-in window comes first and
  // the report window opens once the account may report.
  async function startReport() {
    closeMenu();
    if (!canReportHere()) {
      renderAppDialog();
      $('#appDlg').showModal();
      return;
    }
    if (!state.authReady) await restored;
    let u = state.user;
    if (!u) { openAuth({ intent: 'report' }); return; }
    if (!u.email_verified) {
      u = (await refreshMe()).user; // confirmed in another tab since?
      if (!u) { openAuth({ intent: 'report', notice: 'err_session_ended' }); return; }
    }
    if (u.banned) { toast(t('err_account_banned'), 4200); return; }
    if (!u.email_verified) { toast(t('err_email_not_verified'), 4200); openMenu({ focus: true }); return; }
    if (u.terms_accepted === false && !(await agreeToTerms())) return;
    openReport();
  }

  function openReport() {
    rp.gen++;
    Object.assign(rp, {
      cam: 'off', shot: '', loc: 'waiting', locAsked: false, fix: null, nearby: [], nearAt: null, joinId: null,
      decided: false, tags: [], busy: false, done: null,
    });
    $('#rpDesc').value = '';
    say($('#rpError'), '');
    $('#rpNearby').dataset.key = '';
    $('#rpHelp').dataset.kind = '';
    $('#rpHelp').dataset.key = '';
    $('#reportDlg').showModal();
    $('#rpCompose').scrollTop = 0;
    startCamera(); // then the location (askLocation)
    const gen = rp.gen;
    setTimeout(() => { if (gen === rp.gen) askLocation(); }, 8000); // the camera's question left unanswered
    renderReport();
  }

  // The back camera, live in the window. Taking the photo stops it (the camera light goes off).
  async function startCamera() {
    stopCamera();
    const gen = rp.gen;
    rp.cam = 'starting';
    renderReport();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 2560 }, height: { ideal: 1920 } },
      });
      if (gen !== rp.gen || rp.shot || !$('#reportDlg').open) { stream.getTracks().forEach((tr) => tr.stop()); return; }
      rp.stream = stream;
      const video = $('#rpVideo');
      video.srcObject = stream;
      await video.play().catch(() => {});
      rp.cam = 'live';
    } catch (e) {
      if (gen !== rp.gen) return;
      rp.cam = e?.name === 'NotAllowedError' || e?.name === 'SecurityError' ? 'denied' : 'failed';
    }
    renderReport();
    askLocation(); // the camera's question is answered: now the location's
  }

  // The location is asked for once the camera's question is answered, never at the same time: a
  // phone shows one such question at a time, and a second one asked meanwhile can go unseen. Where
  // the browser can tell (the Permissions API), a location blocked already shows its steps at once
  // (no page can ask again: only the settings can unblock it), and one allowed in the settings
  // while the window is open starts by itself.
  async function askLocation() {
    if (rp.locAsked || !$('#reportDlg').open) return;
    rp.locAsked = true;
    const gen = rp.gen;
    let permission = 'prompt';
    try {
      const status = await navigator.permissions?.query({ name: 'geolocation' });
      if (status) {
        permission = status.state;
        status.onchange = () => {
          if (gen === rp.gen && status.state === 'granted' && !rp.fix && rp.watch === null) startLocating();
          else if (gen === rp.gen && status.state === 'denied' && !rp.fix) { stopLocating(); rp.loc = 'denied'; renderReport(); }
        };
      }
    } catch { /* no Permissions API: just ask */ }
    if (gen !== rp.gen) return;
    if (permission === 'denied') {
      rp.loc = 'denied';
      renderReport();
    } else {
      startLocating();
      renderReport();
    }
  }

  function stopCamera() {
    rp.stream?.getTracks().forEach((tr) => tr.stop());
    rp.stream = null;
    $('#rpVideo').srcObject = null;
    if (rp.cam === 'live' || rp.cam === 'starting') rp.cam = 'off';
  }

  // The frame on screen now, as a JPEG at most PHOTO_MAX_SIDE on its long side.
  function takePhoto() {
    const video = $('#rpVideo');
    if (rp.cam !== 'live' || !video.videoWidth) return;
    const scale = Math.min(1, PHOTO_MAX_SIDE / Math.max(video.videoWidth, video.videoHeight));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
    rp.shot = canvas.toDataURL('image/jpeg', 0.85);
    stopCamera();
    say($('#rpError'), '');
    renderReport();
    $('#rpRetake').focus();
  }

  function retakePhoto() {
    rp.shot = '';
    startCamera();
  }

  // The phone's position, kept up to date while the window is open: the newest one is sent.
  function startLocating() {
    stopLocating();
    const gen = rp.gen;
    rp.loc = 'waiting';
    rp.watch = navigator.geolocation.watchPosition((pos) => {
      if (gen !== rp.gen) return;
      const { latitude: lat, longitude: lng, accuracy } = pos.coords;
      rp.fix = { lat, lng, accuracy };
      rp.loc = 'ok';
      renderReport();
      loadNearby();
    }, (err) => {
      if (gen !== rp.gen || rp.fix) return; // a position already came: keep it
      rp.loc = err.code === err.PERMISSION_DENIED ? 'denied' : 'failed';
      if (rp.loc === 'denied') stopLocating(); // a new watch starts once it is allowed (askLocation)
      renderReport();
    }, { enableHighAccuracy: true, maximumAge: 0, timeout: 30000 });
  }

  function stopLocating() {
    if (rp.watch !== null) navigator.geolocation.clearWatch(rp.watch);
    rp.watch = null;
  }

  // Issues already reported within NEARBY_M: "is this the same issue?" Asked again only after the
  // phone has moved a little, and not once it was answered.
  async function loadNearby() {
    const fix = rp.fix;
    if (!fix || fix.accuracy > WEB_ACCURACY_M || rp.decided || (rp.nearAt && metersBetween(rp.nearAt, fix) < 15)) return;
    const gen = rp.gen;
    rp.nearAt = { lat: fix.lat, lng: fix.lng };
    try {
      const res = await api(`/api/issues/nearby?lat=${fix.lat}&lng=${fix.lng}&radius=${NEARBY_M}`);
      if (gen !== rp.gen) return;
      rp.nearby = Array.isArray(res.issues) ? res.issues : [];
      renderReport();
    } catch {
      if (gen === rp.gen) rp.nearAt = null; // asked again with the next position
    }
  }

  // Why Submit is off: '' when the report can be sent.
  function reportBlocker() {
    if (rp.busy) return '';
    if (!rp.shot) return 'send_needs_photo';
    if (!rp.fix || rp.fix.accuracy > WEB_ACCURACY_M) return 'send_needs_location';
    return '';
  }

  function renderReport() {
    if (!$('#reportDlg').open) return;
    const done = !!rp.done;
    $('#rpCompose').hidden = done;
    $('#rpDone').hidden = !done;
    $('#rpSend').hidden = done;
    $('#rpView').hidden = !done;
    $('#rpFinish').hidden = !done;
    if (done) {
      $('#rpDoneBody').textContent = rp.done.joined
        ? t('thanks_joined', { n: int(rp.done.issue?.report_count) }) : t('thanks_new');
      $('#rpDoneFaces').hidden = !int(rp.done.faces_blurred);
      say($('#rpWhy'), '');
      return;
    }
    // the camera, or the photo taken with it
    const shot = $('#rpShot');
    $('#rpVideo').hidden = !!rp.shot || (rp.cam !== 'live' && rp.cam !== 'starting');
    shot.hidden = !rp.shot;
    if (rp.shot && shot.getAttribute('src') !== rp.shot) shot.src = rp.shot;
    say($('#rpCamMsg'), rp.shot ? '' : { starting: 'camera_starting', denied: 'need_camera_web', failed: 'camera_failed' }[rp.cam] || '');
    const camBroken = rp.cam === 'denied' || rp.cam === 'failed';
    $('#rpShutter').hidden = !!rp.shot || camBroken;
    $('#rpShutter').disabled = rp.cam !== 'live';
    $('#rpRetake').hidden = !rp.shot;
    $('#rpCamRetry').hidden = !!rp.shot || !camBroken;
    // where
    const loc = $('#rpLoc');
    const precise = !!rp.fix && rp.fix.accuracy <= WEB_ACCURACY_M;
    const lost = rp.loc === 'denied' || (rp.loc === 'failed' && !rp.fix);
    if (rp.loc === 'denied') say(loc, 'need_location_web');
    else if (lost) say(loc, 'location_failed');
    else if (!rp.fix) say(loc, 'locating');
    else say(loc, precise ? 'accuracy' : 'location_imprecise', { n: Math.round(rp.fix.accuracy) });
    loc.classList.toggle('bad', lost || (!!rp.fix && !precise));
    $('#rpLocRetry').hidden = !lost;
    // "tap Allow" while the phone may be asking; the steps once something is blocked
    $('#rpPrimer').hidden = !(rp.cam === 'starting' || (!rp.fix && rp.loc === 'waiting')) || permPlatform() === 'inapp';
    renderPermHelp();
    renderNearby();
    renderReportTags();
    // why Submit is off
    const why = reportBlocker();
    say($('#rpWhy'), why);
    const send = $('#rpSend');
    send.disabled = !!why || rp.busy;
    send.setAttribute('aria-busy', String(rp.busy));
    send.textContent = t(rp.busy ? 'checking_photo' : 'submit');
  }

  // Which steps fit this phone and browser (perm_steps in i18n.js). Pages opened inside Facebook,
  // Messenger, Instagram and other apps (or an Android web view, "; wv)") get no camera or location.
  function permPlatform() {
    const ua = navigator.userAgent;
    if (/FBAN|FBAV|FB_IAB|Messenger|Instagram|Line\/|KAKAOTALK|Snapchat|TikTok|musical_ly|; wv\)/i.test(ua)) return 'inapp';
    if (/iPhone|iPod/.test(ua)) return /CriOS/.test(ua) ? 'ios_chrome' : /FxiOS|EdgiOS|OPiOS|YaBrowser/.test(ua) ? 'ios_other' : 'ios_safari';
    return /Chrome\//.test(ua) && !/SamsungBrowser|Firefox|OPR|EdgA|YaBrowser/.test(ua) ? 'android_chrome' : 'android_other';
  }

  // How to turn it on, step by step: open at once when the camera or the location is blocked (or the
  // page is inside another app); folded when the location is only not precise enough yet (that may
  // pass outdoors). Redrawn only when what it says changes, so a reader's folding it stays.
  function renderPermHelp() {
    const box = $('#rpHelp');
    const platform = permPlatform();
    const blocked = rp.cam === 'denied' || rp.cam === 'failed' || rp.loc === 'denied' || (rp.loc === 'failed' && !rp.fix);
    const rough = !!rp.fix && rp.fix.accuracy > WEB_ACCURACY_M;
    const kind = platform === 'inapp' ? 'inapp' : blocked ? platform : rough ? (platform.startsWith('ios') ? 'precise_ios' : 'precise_android') : '';
    box.hidden = !kind;
    if (!kind || box.dataset.key === `${kind} ${state.lang}`) return;
    const fresh = box.dataset.kind !== kind;
    box.dataset.kind = kind;
    box.dataset.key = `${kind} ${state.lang}`;
    const precise = kind.startsWith('precise_');
    const table = (d) => (precise ? own(d.perm_precise, kind.slice(8)) : own(d.perm_steps, kind));
    const steps = table(dict()) || table(window.I18N.en) || [];
    $('#rpHelpSummary').textContent = t(kind === 'inapp' ? 'perm_inapp_title' : precise ? 'perm_precise_title' : 'perm_help_title');
    $('#rpHelpSteps').innerHTML = steps.map((s) => `<li>${esc(s)}</li>`).join('');
    if (fresh) box.open = !precise;
  }

  // "Is this the same issue?": redrawn only when what it shows changes (positions come every second).
  function renderNearby() {
    const box = $('#rpNearby');
    const list = rp.decided ? [] : rp.nearby.slice(0, 5);
    const key = JSON.stringify([state.lang, rp.joinId, list.map((i) => [i.id, int(i.distance_m)])]);
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    if (rp.joinId != null) {
      box.hidden = false;
      box.innerHTML = `<p>${esc(t('joining', { id: int(rp.joinId) }))}</p>
        <button type="button" class="btn sm outline" data-near-undo>${esc(t('cancel'))}</button>`;
      return;
    }
    box.hidden = !list.length;
    box.innerHTML = list.length ? `<h3>${esc(t('nearby_title'))}</h3><p class="rp-note">${esc(t('nearby_body'))}</p>
      <ul class="rp-near-list">${list.map((i) => `
        <li class="rp-near-item">
          <img src="${esc(small(i))}" alt="" loading="lazy" decoding="async">
          <span>${esc((i.tags.length ? i.tags : ['other']).map(tagLabel).join(', '))}
            <small>${esc(t('meters_away', { n: int(i.distance_m) }))} · ${esc(t('n_reports', { n: int(i.report_count) }))}</small></span>
          <button type="button" class="btn sm" data-near-join="${int(i.id)}">${esc(t('same_issue'))}</button>
        </li>`).join('')}</ul>
      <button type="button" class="btn sm outline" data-near-new>${esc(t('new_issue'))}</button>` : '';
  }

  function renderReportTags() {
    const box = $('#rpTags');
    if (box.dataset.lang !== state.lang) {
      box.dataset.lang = state.lang;
      box.innerHTML = Object.keys(window.I18N.en.tag_label).map((tag) =>
        `<button type="button" class="chip" data-tag="${esc(tag)}" aria-pressed="false">${esc(tagLabel(tag))}</button>`).join('');
    }
    box.querySelectorAll('[data-tag]').forEach((b) => {
      const on = rp.tags.includes(b.dataset.tag);
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', String(on));
    });
  }

  async function sendReport() {
    if (rp.busy || reportBlocker()) return;
    const gen = state.gen, rgen = rp.gen;
    rp.busy = true;
    say($('#rpError'), '');
    renderReport();
    const body = {
      photo: rp.shot, lat: rp.fix.lat, lng: rp.fix.lng, accuracy: Math.round(rp.fix.accuracy * 10) / 10,
      description: $('#rpDesc').value.trim(), tags: rp.tags, device_id: state.deviceId,
      ...(rp.joinId != null ? { issue_id: rp.joinId } : {}),
    };
    try {
      const res = await authed('/api/reports', body);
      loadMeta();
      loadIssues();
      if (rgen !== rp.gen) { toast(t('thanks_new'), 3600); return; } // the window was closed meanwhile
      rp.done = { ...res, joined: body.issue_id != null };
      stopCamera();
      stopLocating();
    } catch (e) {
      if (rgen === rp.gen && gen === state.gen) reportFailed(e);
    } finally {
      if (rgen === rp.gen) {
        rp.busy = false;
        renderReport();
        if (rp.done) $('#rpFinish').focus();
      }
    }
  }

  function reportError(key, vars) {
    const el = $('#rpError');
    say(el, key, vars);
    if (key) el.focus();
  }

  function reportFailed(e) {
    if (e.status === 401 || e.code === 'csrf_failed') {
      // The session ended (expired, signed out in another tab, revoked): sign in again for it.
      $('#reportDlg').close();
      endSession();
      openAuth({ intent: 'report', notice: 'err_session_ended' });
    } else if (e.code === 'email_not_verified' || e.code === 'account_banned') {
      $('#reportDlg').close();
      if (state.user) setUser({ ...state.user, ...(e.code === 'account_banned' ? { banned: true } : { email_verified: false }) });
      toast(t(`err_${e.code}`), 4200);
      if (e.code === 'email_not_verified') openMenu({ focus: true });
    } else if (e.code === 'terms_required') {
      // The account hasn't agreed to the terms yet (the page didn't know): agree, then send.
      if (state.user) setUser({ ...state.user, terms_accepted: false });
      agreeToTerms().then((ok) => { if (ok && $('#reportDlg').open) sendReport(); });
    } else if (e.code === 'photo_rejected') {
      // Refused for what it shows: a new photo is needed (the server keeps nothing of this one).
      const key = `rej_${e.data?.reason}`;
      reportError(own(window.I18N.en, key) ? key : 'rejected_title');
      retakePhoto();
    } else if (rp.joinId != null && (e.status === 404 || e.code === 'too_far')) {
      // The issue it was joining is gone, or too far: Submit again sends it as a new issue.
      rp.joinId = null;
      rp.decided = true;
      reportError(e.status === 404 ? 'err_join_gone' : 'err_too_far');
    } else {
      reportError(...errorMsg(e));
    }
  }

  // ---------------------------------------------------------------- account
  // The session is the same HttpOnly cookie the moderator page uses (client "web"): no script can
  // read it. Its CSRF token is kept in memory only and sent as X-CSRF-Token on signed-in POSTs;
  // a reload restores both from GET /api/auth/me. No token ever goes into a URL,
  // localStorage or sessionStorage.
  const RESEND_REST_MS = 60000; // the server sends at most 3 confirmation emails an hour per address
  const AUTH_VIEWS = { signin: '#signInForm', signup: '#signUpForm', google: '#googleForm', check: '#authCheck', confirm: '#authConfirm' };
  // Where a like or a report that opened the sign-in window waits while the browser is at Google.
  const GOOGLE_INTENT_KEY = 'zasya_google_intent';
  const SIGNUP_FIELDS = { username: ['#suName', '#suNameNote'], email: ['#suEmail', '#suEmailNote'], repeat: ['#suPw2', '#suPw2Note'] };

  const auth = {
    view: 'signin',     // signin | signup | google | check | confirm
    googleEmail: null,  // back from Google as someone new: the address the account will have
    intent: null,       // 'like' / 'report': the window was opened by the Like / Report a problem button
    pendingLike: null,  // issue id to like once signed in with a confirmed email
    pendingReport: false, // open the report window once signed in with a confirmed email
    busy: false,
    pwShown: false,
    registered: null,   // { username, email } after a sign-up
    tried: false,       // the sign-up form was sent once: every problem now shows
    touched: {},        // sign-up fields left once: their problem shows
    serverErr: {},      // sign-up field -> error key the server gave (until that field changes)
    serverFailed: [],   // password rules the server refused for the password as typed
    resting: false,     // "Send the email again" rests for a minute after each send
    menuOpen: false,
    menuFrom: null,     // where focus was when the menu was opened for the reader (see openMenu)
    menuOpener: null,   // the button the menu hangs from: '#userBtn' (masthead) or '#avatarBtn' (phones)
    signingOut: false,
    deleting: false,    // "Delete account" is on its way
    unblocking: false,  // "Show blocked people again" is on its way
    bannedIdent: null,  // the username or email that just got "this account has been blocked"
    deleteBanned: null, // the delete window is for that blocked account (no session) rather than the signed-in one
    meAt: 0,            // when GET /api/auth/me last answered
  };

  // Signed-in POSTs. "csrf_failed" means the token in memory is stale (this browser signed in
  // again in another tab, say): fetch the current one once and retry, but only if the cookie
  // still belongs to the same account.
  async function authed(path, body, retried = false) {
    const gen = state.gen;
    try {
      return await api(path, { method: 'POST', body, csrf: true });
    } catch (e) {
      if (e.code !== 'csrf_failed' || retried) throw e;
      const me = await api('/api/auth/me').catch(() => null);
      if (gen !== state.gen) throw e;
      if (!me?.user || !state.user || int(me.user.id) !== int(state.user.id) || !me.csrf_token) {
        throw Object.assign(new Error('session'), { status: 401, code: 'auth_required' });
      }
      state.csrf = me.csrf_token;
      setUser(me.user);
      return authed(path, body, true);
    }
  }

  function setUser(user) {
    state.user = user && typeof user === 'object' && user.id != null ? user : null;
    renderAccount();
    showNotices();
  }

  // ---------------------------------------------------------------- moderator notices
  // A post of this account hidden or deleted by a moderator: what and why, once, until "Got it".
  const REMOVAL_REASONS = ['not_hazard', 'person', 'inappropriate', 'fake', 'duplicate', 'wrong_place', 'other'];
  const BAN_REASONS = ['spam', 'abuse', 'fake', 'other'];
  const NOTICE_KINDS = ['report_hidden', 'report_deleted', 'issue_deleted'];
  const noticesShown = new Set(); // ids shown on this page already
  function showNotices() {
    const list = (Array.isArray(state.user?.notices) ? state.user.notices : [])
      .filter((n) => NOTICE_KINDS.includes(n?.kind) && !noticesShown.has(int(n.id)));
    const dlg = $('#noticeDlg');
    if (!list.length || dlg.open || document.querySelector('dialog[open]')) return;
    list.forEach((n) => noticesShown.add(int(n.id)));
    $('#noticeList').innerHTML = list.map((n) => {
      const what = [n.issue_id != null ? `#${int(n.issue_id)}` : '', (n.tags || []).map(tagLabel).join(', ')]
        .filter(Boolean).join(' · ');
      const reason = REMOVAL_REASONS.includes(n.reason) ? t(`rm_reason_${n.reason}`) : '';
      return `<li>
        <strong>${esc(t(`notice_${n.kind}`))}</strong>
        <small>${esc([what, n.created_at ? fmtDate(n.created_at) : ''].filter(Boolean).join(' · '))}</small>
        ${n.description ? `<q>${esc(n.description)}</q>` : ''}
        ${reason ? `<p>${esc(t('notice_why', { reason }))}</p>` : ''}
        ${n.note ? `<p class="notice-note">${esc(n.note)}</p>` : ''}
      </li>`;
    }).join('');
    const ids = list.map((n) => int(n.id));
    const gen = state.gen;
    dlg.addEventListener('close', () => {
      if (gen !== state.gen || !state.user) return;
      api('/api/auth/notices/seen', { method: 'POST', body: { ids }, csrf: true }).catch(() => {
        ids.forEach((id) => noticesShown.delete(id)); // shown again next time
      });
    }, { once: true });
    dlg.showModal();
  }

  // Signed in: here, or restored from the cookie, or found signed in by another tab.
  function startSession(user, csrf) {
    state.gen++;
    state.csrf = typeof csrf === 'string' ? csrf : '';
    auth.meAt = Date.now();
    preview.cache.clear(); // lists are per account (blocked people's reports are left out)
    setUser(user);
    // An account that blocked someone gets a list without their reports (the server reads the cookie).
    if (int(state.user?.blocked_count) > 0) loadIssues();
  }

  // The session is over (signed out, expired, revoked): forget it here. The open issue is
  // fetched again, because its "liked" was this account's.
  function endSession() {
    const had = !!state.user;
    if (int(state.user?.blocked_count) > 0) setTimeout(loadIssues, 0); // everyone's list again (after the cookie went)
    state.gen++;
    state.user = null;
    state.csrf = '';
    preview.cache.clear();
    closeMenu();
    // An open "Delete account" form belonged to that session (its "done" step stays).
    if ($('#deleteDlg').open && !$('#deleteForm').hidden) $('#deleteDlg').close();
    renderAccount();
    if (had) reloadSelected();
  }

  async function restoreSession() {
    try {
      const me = await api('/api/auth/me');
      startSession(me.user, me.csrf_token);
    } catch { /* 401: signed out. Unreachable: the list says so. */ }
    state.authReady = true;
    renderAccount();
  }

  // Who is signed in now: the email may have been confirmed, or the session ended or changed
  // hands, in another tab. Returns { user, error }.
  async function refreshMe() {
    const gen = state.gen;
    let me;
    try {
      me = await api('/api/auth/me');
    } catch (e) {
      if (gen === state.gen && (e.status === 401 || e.status === 403)) endSession();
      return { user: state.user, error: e.status === 401 || e.status === 403 ? null : e };
    }
    auth.meAt = Date.now();
    if (gen !== state.gen || !me?.user) return { user: state.user };
    if (!state.user || int(me.user.id) !== int(state.user.id)) {
      startSession(me.user, me.csrf_token);
      reloadSelected();
    } else {
      if (typeof me.csrf_token === 'string') state.csrf = me.csrf_token;
      setUser(me.user);
    }
    return { user: state.user };
  }

  // Masthead: "Sign in", or the username (a menu). Phones: the round button in the search bar,
  // whose menu has a "Sign in" row while signed out. Usernames are user-provided: textContent only.
  function renderAccount() {
    const u = state.user;
    $('#signInBtn').hidden = !!u;
    $('#signInBtn').classList.toggle('acct-pending', !state.authReady && !u);
    $('#userBtn').hidden = !u;
    $('#umSignIn').hidden = !!u;
    for (const id of ['#umAccount', '#umSignOutRow', '#umDeleteRow']) $(id).hidden = !u;
    renderAvatar();
    if (!u) {
      for (const id of ['#umVerify', '#umAdmin', '#umUnblockRow']) $(id).hidden = true;
      if (auth.menuOpener === '#userBtn') closeMenu(); // the phone's menu stays: it has more than the account
      return;
    }
    const name = String(u.username ?? '');
    const unconfirmed = !u.email_verified;
    $('#userName').textContent = name;
    $('#userWarn').textContent = unconfirmed ? ` (${t('email_not_confirmed')})` : '';
    $('#userBtn').classList.toggle('warn', unconfirmed);
    $('#userBtn').title = t('signed_in_as', { name });
    withName($('#umWho'), 'signed_in_as', name);
    $('#umEmail').textContent = String(u.email ?? '');
    $('#umVerify').hidden = !unconfirmed;
    $('#umAdmin').hidden = u.role !== 'moderator' || !!u.banned;
    const blocked = int(u.blocked_count);
    $('#umUnblockRow').hidden = blocked <= 0;
    $('#umUnblock').textContent = t('unblock_all', { n: blocked });
    renderDeleteWho();
    renderResend();
  }

  // "Signed in as {name}" with the name in bold, built from text nodes (never markup).
  function withName(el, key, name) {
    const [before, after = ''] = t(key).split('{name}');
    const b = document.createElement('b');
    b.textContent = name;
    el.replaceChildren(before, b, after);
  }

  // The round account button (phones): a person while signed out, the username's initial once signed in.
  const AVATAR_SVG = $('#avatarFace').innerHTML;
  function renderAvatar() {
    const btn = $('#avatarBtn');
    const face = $('#avatarFace');
    const u = state.user;
    const name = u ? String(u.username ?? '') : '';
    const unconfirmed = !!u && !u.email_verified;
    btn.classList.toggle('signed', !!u);
    btn.classList.toggle('warn', unconfirmed);
    if (u) face.textContent = (Array.from(name)[0] || '?').toUpperCase();
    else if (!face.querySelector('svg')) face.innerHTML = AVATAR_SVG;
    btn.setAttribute('aria-label', t('menu') + (unconfirmed ? ` (${t('email_not_confirmed')})` : ''));
    btn.title = u ? t('signed_in_as', { name }) : t('menu');
  }

  // Where keyboard focus goes back to when there's nothing better: the account button in view.
  const accountButton = () => (isPhone() ? $('#avatarBtn') : $(state.user ? '#userBtn' : '#signInBtn'));

  // The menu sits at the end of the page, far from its buttons (so it can float over everything):
  // opening it moves keyboard focus in, or Tab would leave it behind (and the focus leaving closes
  // it). `focus`: it was opened for the reader (a Like that needs a confirmed email): focus goes
  // onto "Send the email again" (the menu itself while that rests), and Esc then goes back to where
  // the reader was. Otherwise onto its first control. `from`: the button it hangs from (the
  // masthead's name needs an account; the phone's doesn't).
  function openMenu({ focus = false, from = isPhone() ? '#avatarBtn' : '#userBtn' } = {}) {
    if (from === '#userBtn' && !state.user) return;
    closeSortMenu();
    auth.menuOpen = true;
    auth.menuOpener = from;
    auth.menuFrom = focus ? document.activeElement : null;
    $('#userMenu').hidden = false;
    $(from).setAttribute('aria-expanded', 'true');
    placeMenu();
    if (focus) {
      const resend = $('#umResend');
      (resend.disabled || resend.closest('[hidden]') ? $('#userMenu') : resend).focus();
    } else {
      (menuControls()[0] || $('#userMenu')).focus();
    }
  }

  // What Tab stops at in the menu, as it shows now (its rows depend on the account and the layout).
  const menuControls = () => [...$('#userMenu').querySelectorAll('a[href], button:not([disabled])')]
    .filter((el) => el.getClientRects().length);

  function closeMenu({ focus = false } = {}) {
    if (!auth.menuOpen) return;
    auth.menuOpen = false;
    // The element the menu was opened from may have been redrawn meanwhile (the Like button).
    const from = auth.menuFrom?.id ? document.getElementById(auth.menuFrom.id) : auth.menuFrom;
    const opener = auth.menuOpener ? $(auth.menuOpener) : null;
    auth.menuFrom = null;
    auth.menuOpener = null;
    $('#userMenu').hidden = true;
    $('#userBtn').setAttribute('aria-expanded', 'false');
    $('#avatarBtn').setAttribute('aria-expanded', 'false');
    if (!focus) return;
    // quietly: the Like button it may go back to is in the phone's sheet, which stays where it is
    if (from?.isConnected && from.getClientRects().length) quietFocus(from);
    else if (opener?.getClientRects().length) quietFocus(opener);
    else quietFocus(accountButton());
  }

  // Desktop: the menu hangs from the masthead's rule, under the name. Phones: under the search bar,
  // across the width, scrolling if the screen is short.
  function placeMenu() {
    const menu = $('#userMenu');
    if (isPhone()) {
      const top = Math.round($('#searchForm').getBoundingClientRect().bottom + 8);
      menu.style.top = `${top}px`;
      menu.style.left = 'max(12px, env(safe-area-inset-left, 0px))';
      menu.style.right = 'max(12px, env(safe-area-inset-right, 0px))';
      menu.style.maxHeight = `${Math.max(160, window.innerHeight - top - 12)}px`;
      return;
    }
    menu.style.maxHeight = '';
    const head = $('.masthead').getBoundingClientRect();
    const btn = $('#userBtn').getBoundingClientRect();
    menu.style.top = `${Math.round(head.bottom)}px`;
    if (window.innerWidth <= 560) {
      menu.style.left = '16px';
      menu.style.right = '16px';
    } else {
      menu.style.left = 'auto';
      menu.style.right = `${Math.max(16, Math.round(window.innerWidth - btn.right))}px`;
    }
  }

  // ---------------------------------------------------------------- sign-in window
  function openAuth({ intent = null, likeId = null, view = 'signin', notice = '' } = {}) {
    closeMenu();
    auth.intent = intent;
    auth.pendingLike = likeId;
    auth.pendingReport = intent === 'report';
    showAuthView(state.user && !state.user.email_verified ? 'confirm' : view);
    say($('#authNotice'), auth.view === 'signin' || auth.view === 'signup' ? notice : '');
    const dlg = $('#authDlg');
    if (!dlg.open) dlg.showModal();
    focusAuthView();
  }

  function showAuthView(view) {
    auth.view = view;
    for (const [v, sel] of Object.entries(AUTH_VIEWS)) $(sel).hidden = v !== view;
    const tabbed = view === 'signin' || view === 'signup';
    $('#authTabs').hidden = !tabbed;
    $('#googleBox').hidden = !(tabbed && googleOn());
    if (view === 'google') setGoogleNote('');
    $('#authWhy').hidden = !(tabbed && auth.intent === 'like');
    $('#authWhyReport').hidden = !(tabbed && auth.intent === 'report');
    if (!tabbed) say($('#authNotice'), '');
    document.querySelectorAll('[data-auth-tab]').forEach((b) => {
      const on = b.dataset.authTab === view;
      b.setAttribute('aria-selected', on);
      b.tabIndex = on ? 0 : -1;
    });
    renderAuthText();
  }

  function renderAuthText() {
    const v = auth.view;
    $('#authTitle').textContent = t(v === 'check' ? 'check_email_title' : v === 'confirm' ? 'confirm_email_title'
      : v === 'google' ? 'google_title' : 'account');
    $('#googleLead').textContent = auth.googleEmail ? t('google_lead', { email: auth.googleEmail }) : '';
    $('#checkMsg').textContent = auth.registered ? t('check_email', { email: auth.registered.email }) : '';
    $('#confirmMsg').textContent = state.user ? t('confirm_email_web', { email: String(state.user.email ?? '') }) : '';
  }

  function focusAuthView() {
    const v = auth.view;
    if (v === 'signin') ($('#siIdent').value ? $('#siPw') : $('#siIdent')).focus();
    else if (v === 'signup') $('#suName').focus();
    else if (v === 'google') $('#goName').focus();
    else if (v === 'check') $('#checkMsg').focus();
    else $('#confirmMsg').focus();
  }

  function selectAuthTab(view, { focusTab = false } = {}) {
    if (view !== auth.view) {
      // What was typed to sign in starts the sign-up: a name, or an email address.
      const ident = $('#siIdent').value.trim();
      if (view === 'signup' && ident) {
        const field = ident.includes('@') ? $('#suEmail') : $('#suName');
        if (!field.value) field.value = ident;
        renderSignUpNotes();
      }
      say($('#siError'), '');
      say($('#suError'), '');
      $('#siBanned').hidden = true;
      showAuthView(view);
    }
    if (focusTab) $(`[data-auth-tab="${view}"]`).focus();
    else focusAuthView();
  }

  // Show / hide the typed passwords. Always hidden again before a password is sent.
  function setPwShown(on) {
    auth.pwShown = on;
    document.querySelectorAll('[data-pw-toggle]').forEach((b) => {
      for (const id of b.dataset.pwToggle.split(' ')) {
        const input = document.getElementById(id);
        if (input) input.type = on ? 'text' : 'password';
      }
      b.textContent = t(on ? 'pw_hide' : 'pw_show');
      b.setAttribute('aria-label', t(on ? 'pw_hide_label' : 'pw_show_label'));
    });
  }

  function setBusy(on) {
    auth.busy = on;
    for (const id of ['#siBtn', '#suBtn', '#goBtn', '#confirmedBtn']) $(id).disabled = on;
    $('#authDlg .auth-wrap').setAttribute('aria-busy', on);
  }

  async function signIn() {
    if (auth.busy) return;
    const ident = $('#siIdent').value.trim();
    const password = $('#siPw').value;
    say($('#siError'), '');
    $('#siBanned').hidden = true;
    if (!ident || !password) {
      say($('#siError'), 'err_signin_missing');
      (ident ? $('#siPw') : $('#siIdent')).focus();
      return;
    }
    // Neither a possible username nor an email address: no account can match, so don't send it.
    const isEmail = ident.includes('@');
    if (isEmail ? !rules.validEmail(ident) : !rules.validUsername(ident)) {
      say($('#siError'), 'err_invalid_credentials');
      $('#siPw').select();
      return;
    }
    setPwShown(false);
    setBusy(true);
    const identifier = isEmail ? rules.normEmail(ident) : rules.normUsername(ident);
    try {
      const data = await api('/api/auth/login', {
        method: 'POST',
        body: { identifier, password, client: 'web' },
      });
      $('#siPw').value = '';
      say($('#authNotice'), '');
      startSession(data.user, data.csrf_token);
      signedIn();
    } catch (e) {
      say($('#siError'), ...errorMsg(e));
      // A blocked account can't sign in any more, but may still delete itself (with its password).
      if (e.code === 'account_banned') {
        auth.bannedIdent = identifier;
        $('#siBanned').hidden = false;
        const reason = BAN_REASONS.includes(e.data?.ban_reason) ? t('ban_why', { reason: t(`ban_reason_${e.data.ban_reason}`) }) : '';
        const note = typeof e.data?.ban_note === 'string' ? e.data.ban_note : '';
        $('#siBanWhy').textContent = reason && note ? `${reason}. ${note}` : reason || note;
        $('#siBanWhy').hidden = !reason && !note;
      }
      $('#siPw').select();
    } finally {
      setBusy(false);
    }
  }

  // After signing in here: a confirmed account goes straight on (with the like that opened the
  // window, if any); an unconfirmed one is shown how to confirm its address first.
  function signedIn() {
    const u = state.user;
    if (!u) return;
    if (!u.email_verified) {
      say($('#confirmError'), '');
      showAuthView('confirm');
      focusAuthView();
      reloadSelected();
      return;
    }
    const pending = auth.pendingLike;
    const report = auth.pendingReport;
    auth.pendingLike = null;
    auth.pendingReport = false;
    if ($('#authDlg').open) $('#authDlg').close();
    refocusAfterAuth(pending != null);
    toast(t('signed_in_as', { name: String(u.username ?? '') }));
    if (pending != null) likeIssue(pending, { ensure: true });
    else reloadSelected();
    if (report) startReport();
  }

  // A closed window gives focus back to the button that opened it. When that one is hidden or gone
  // ("Sign in" once signed in, a Like button redrawn meanwhile), focus would stay in the closed
  // window or drop to the top of the page: it goes to the one in its place instead.
  function refocusAfterAuth(forLike) {
    const f = document.activeElement;
    if (f && f !== document.body && !$('#authDlg').contains(f) && f.getClientRects().length) return;
    quietFocus((forLike && $('#likeBtn')) || accountButton()); // the phone's sheet stays where it is
  }

  // "I've confirmed": ask the server again.
  async function checkConfirmed() {
    if (auth.busy) return;
    setBusy(true);
    say($('#confirmError'), '');
    const { user, error } = await refreshMe();
    setBusy(false);
    if (!$('#authDlg').open || auth.view !== 'confirm') return;
    if (!user) {
      showAuthView('signin');
      say($('#authNotice'), 'err_session_ended');
      focusAuthView();
    } else if (error) {
      say($('#confirmError'), ...errorMsg(error));
    } else if (!user.email_verified) {
      say($('#confirmError'), 'not_confirmed_yet');
    } else {
      signedIn();
    }
  }

  // ---------------------------------------------------------------- sign in with Google
  // "Continue with Google" is a link to the server, which sends the browser to Google and Google
  // back to the map at /?google=<result> (server.py, google_callback). A known account comes back
  // signed in (the session cookie is set by then); someone new picks a username here first, with
  // the ticket the server keeps in a cookie of its own. A like or a report that opened the window
  // waits in sessionStorage meanwhile (no token, only what to do next).
  const googleOn = () => !!(state.meta?.sign_in?.google ?? window.ZASYA_CONFIG?.sign_in?.google);

  function rememberGoogleIntent() {
    try {
      sessionStorage.setItem(GOOGLE_INTENT_KEY, JSON.stringify({ like: auth.pendingLike, report: auth.pendingReport }));
    } catch { /* storage off: the like or report is simply not picked up again */ }
  }

  function takeGoogleIntent() {
    try {
      const intent = JSON.parse(sessionStorage.getItem(GOOGLE_INTENT_KEY) || '{}') || {};
      sessionStorage.removeItem(GOOGLE_INTENT_KEY);
      return intent;
    } catch {
      return {};
    }
  }

  function setGoogleNote(err) {
    const note = $('#goNameNote');
    say(note, err || note.dataset.hint || '');
    note.classList.toggle('bad', !!err);
    $('#goName').setAttribute('aria-invalid', err ? 'true' : 'false');
  }

  // Back from Google: the address loses its ?google= and the result is shown.
  async function googleReturn() {
    const params = new URLSearchParams(location.search);
    const result = params.get('google');
    if (!result) return;
    params.delete('google');
    const query = params.toString();
    history.replaceState(history.state, '', location.pathname + (query ? `?${query}` : '') + location.hash);
    const intent = takeGoogleIntent();
    const like = intent.like == null ? null : int(intent.like);
    const opts = { intent: intent.report ? 'report' : like != null ? 'like' : null, likeId: like };
    if (result === 'signed_in' && state.user) {
      auth.pendingLike = opts.likeId;
      auth.pendingReport = !!intent.report;
      signedIn();
    } else if (result === 'signup') {
      auth.googleEmail = null;
      openAuth({ ...opts, view: 'google' });
      setBusy(true);
      try {
        const data = await api('/api/auth/google/redeem', { method: 'POST', body: { client: 'web' } });
        auth.googleEmail = String(data.signup?.email ?? '');
        if (!$('#goName').value) $('#goName').value = String(data.signup?.username ?? '');
        renderAuthText();
        focusAuthView();
      } catch (e) {
        showAuthView('signin');
        say($('#authNotice'), ...(e.code === 'google_expired' ? ['err_google_expired'] : errorMsg(e)));
        focusAuthView();
      } finally {
        setBusy(false);
      }
    } else if (result === 'cancelled') {
      openAuth(opts);
    } else {
      const notice = { banned: 'err_account_banned', off: 'err_google_off' }[result] || 'err_google_failed';
      openAuth({ ...opts, notice });
    }
  }

  async function finishGoogle() {
    if (auth.busy) return;
    say($('#goError'), '');
    const name = $('#goName').value;
    if (!rules.validUsername(name)) {
      setGoogleNote('err_bad_username');
      $('#goName').focus();
      return;
    }
    if (!$('#goTerms').checked) {
      say($('#goError'), 'err_terms_required');
      $('#goTerms').focus();
      return;
    }
    setBusy(true);
    try {
      const data = await api('/api/auth/google/finish', {
        method: 'POST',
        body: { client: 'web', username: rules.normUsername(name), accept_terms: true },
      });
      $('#googleForm').reset();
      auth.googleEmail = null;
      startSession(data.user, data.csrf_token);
      signedIn();
    } catch (e) {
      if (e.code === 'bad_username' || e.code === 'username_taken') {
        setGoogleNote(`err_${e.code}`);
        $('#goName').focus();
      } else if (e.code === 'google_expired') {
        showAuthView('signin');
        say($('#authNotice'), 'err_google_expired');
        focusAuthView();
      } else {
        say($('#goError'), ...errorMsg(e));
      }
    } finally {
      setBusy(false);
    }
  }

  // ---------------------------------------------------------------- create account
  function signUpValues() {
    return { username: $('#suName').value, email: $('#suEmail').value, password: $('#suPw').value, repeat: $('#suPw2').value };
  }

  function signUpProblems() {
    const v = signUpValues();
    return {
      username: rules.validUsername(v.username) ? null : 'err_bad_username',
      email: rules.validEmail(v.email) ? null : 'err_bad_email',
      password: rules.passwordFailures(v.password).length ? 'err_weak_password' : null,
      repeat: v.repeat === v.password ? null : 'passwords_differ',
      terms: $('#suTerms').checked ? null : 'err_terms_required',
    };
  }

  // Under each field: its hint, or its problem once the field was left (or the form was sent).
  function renderSignUpNotes() {
    const p = signUpProblems();
    for (const [f, [inputSel, noteSel]] of Object.entries(SIGNUP_FIELDS)) {
      const err = auth.serverErr[f] || (auth.tried || auth.touched[f] ? p[f] : null);
      const note = $(noteSel);
      say(note, err || note.dataset.hint || '');
      note.classList.toggle('bad', !!err);
      $(inputSel).setAttribute('aria-invalid', err ? 'true' : 'false');
    }
    $('#suTerms').setAttribute('aria-invalid', auth.tried && p.terms ? 'true' : 'false');
    renderRules();
  }

  // "I agree to the Terms of use and the Privacy policy", with both names as links (new tab, so
  // the form keeps what was typed). Built from text nodes: the sentence's word order differs by
  // language, and the Mongolian one inflects the second name.
  function renderTermsLabel() {
    const link = (href, key) => {
      const a = document.createElement('a');
      a.href = href;
      a.target = '_blank';
      a.rel = 'noopener';
      a.textContent = t(key);
      return a;
    };
    const parts = t('accept_terms').split(/(\{terms\}|\{privacy\})/);
    for (const sel of ['#suTermsText', '#goTermsText']) {
      $(sel).replaceChildren(...parts.map((s) => (
        s === '{terms}' ? link('terms.html', 'accept_terms_terms') : s === '{privacy}' ? link('privacy.html', 'accept_terms_privacy') : s
      )));
    }
  }

  // Live checklist of the password rules. Unmet rules turn into errors after the first try, or when the server says so.
  function renderRules() {
    const v = signUpValues();
    const failed = new Set([...rules.passwordFailures(v.password), ...auth.serverFailed]);
    $('#suRules').innerHTML = rules.PASSWORD_RULES.map((code) => {
      const bad = failed.has(code);
      const cls = bad ? (auth.tried || auth.serverFailed.includes(code) ? 'bad' : '') : v.password ? 'ok' : '';
      const status = t(cls === 'ok' ? 'pw_rule_met' : 'pw_rule_unmet');
      return `<li class="${cls}">${esc(t(`pw_rule_${code}`))}<span class="sr-only"> (${esc(status)})</span></li>`;
    }).join('');
  }

  async function signUp() {
    if (auth.busy) return;
    auth.tried = true;
    auth.serverErr = {};
    say($('#suError'), '');
    renderSignUpNotes();
    const p = signUpProblems();
    const first = ['username', 'email', 'password', 'repeat', 'terms'].find((f) => p[f]);
    if (first) {
      if (first === 'password' || first === 'terms') say($('#suError'), p[first]);
      $({ username: '#suName', email: '#suEmail', password: '#suPw', repeat: '#suPw2', terms: '#suTerms' }[first]).focus();
      return;
    }
    const acct = { username: rules.normUsername($('#suName').value), email: rules.normEmail($('#suEmail').value) };
    setPwShown(false);
    setBusy(true);
    try {
      await api('/api/auth/register', { method: 'POST', body: { ...acct, password: $('#suPw').value, accept_terms: true } });
      // Same answer whether or not the address already had an account: check your email.
      auth.registered = acct;
      $('#signUpForm').reset();
      auth.tried = false;
      auth.touched = {};
      auth.serverFailed = [];
      renderSignUpNotes();
      $('#siIdent').value = acct.username;
      $('#siPw').value = '';
      say($('#checkResendMsg'), '');
      showAuthView('check');
      focusAuthView();
    } catch (e) {
      if (e.code === 'bad_username' || e.code === 'username_taken') {
        auth.serverErr.username = `err_${e.code}`;
        renderSignUpNotes();
        $('#suName').focus();
      } else if (e.code === 'bad_email') {
        auth.serverErr.email = 'err_bad_email';
        renderSignUpNotes();
        $('#suEmail').focus();
      } else if (e.code === 'weak_password') {
        const codes = Array.isArray(e.data?.failed) ? e.data.failed : [];
        auth.serverFailed = codes.filter((c) => rules.PASSWORD_RULES.includes(c));
        renderRules();
        say($('#suError'), 'err_weak_password');
        $('#suPw').focus();
      } else if (e.code === 'terms_required') {
        $('#suTerms').checked = false;
        renderSignUpNotes();
        say($('#suError'), 'err_terms_required');
        $('#suTerms').focus();
      } else {
        say($('#suError'), ...errorMsg(e));
      }
    } finally {
      setBusy(false);
    }
  }

  // "Send the email again" (after sign-up, in the confirm step, in the account menu). The answer
  // is the same whether or not the address has an unconfirmed account. Rests a minute after a send.
  async function resend(btn) {
    const email = btn.id === 'checkResend' ? auth.registered?.email : state.user?.email;
    const msg = $(`#${btn.id}Msg`);
    if (!email || auth.resting || btn.disabled) return;
    // A disabled button drops the keyboard's focus to the top of the page: hold it close by (the
    // menu, or the message leading the window's step) and give it back if the button comes back.
    const holder = document.activeElement === btn
      ? btn.closest('#userMenu') || btn.closest('.auth-form')?.querySelector('[tabindex="-1"]')
      : null;
    btn.disabled = true;
    holder?.focus();
    say(msg, '');
    try {
      await api('/api/auth/resend-verification', { method: 'POST', body: { email } });
      say(msg, 'email_sent');
      msg.classList.remove('bad');
      auth.resting = true;
      setTimeout(() => { auth.resting = false; renderResend(); }, RESEND_REST_MS);
    } catch (e) {
      say(msg, ...errorMsg(e));
      msg.classList.add('bad');
    } finally {
      btn.disabled = false;
      renderResend();
      if (holder && document.activeElement === holder && !btn.disabled) btn.focus();
    }
  }

  function renderResend() {
    document.querySelectorAll('[data-resend]').forEach((b) => { b.disabled = auth.resting; });
  }

  async function signOut() {
    if (auth.signingOut || !state.user) return;
    auth.signingOut = true;
    try {
      await endBrowserSession();
    } catch (e) {
      toast(t(...errorMsg(e)), 3600);
      return;
    } finally {
      auth.signingOut = false;
    }
    const wasFocused = auth.menuOpen || $('#authDlg').open;
    endSession();
    forgetAuthForms();
    if ($('#authDlg').open) $('#authDlg').close();
    if (wasFocused) accountButton().focus();
    toast(t('signed_out'));
  }

  // "Sign out" signs this browser out: whatever session its cookie holds ends. That may be a newer
  // one than this page knows (signed in again in another tab, maybe as another account): then this
  // page's CSRF token fails, and that session is ended with its own. A 401 from the server means no
  // session is left, so there is nothing to end.
  async function endBrowserSession() {
    const logout = (csrf) => api('/api/auth/logout', { method: 'POST', body: {}, csrf }).catch((e) => {
      if (e.status !== 401) throw e;
    });
    try {
      await logout(true);
      return;
    } catch (e) {
      if (e.code !== 'csrf_failed') throw e;
    }
    let me;
    try {
      me = await api('/api/auth/me');
    } catch (e) {
      if (e.status === 401) return;
      throw e;
    }
    await logout(typeof me.csrf_token === 'string' ? me.csrf_token : '');
  }

  // Signed out on purpose: nothing typed for that account stays in the sign-in window for the next
  // person at this computer.
  function forgetAuthForms() {
    $('#signInForm').reset();
    $('#signUpForm').reset();
    auth.registered = null;
    auth.tried = false;
    auth.touched = {};
    auth.serverErr = {};
    auth.serverFailed = [];
    auth.bannedIdent = null;
    $('#siBanned').hidden = true;
    for (const id of ['#siError', '#suError', '#confirmError', '#checkResendMsg', '#confirmResendMsg', '#umResendMsg']) say($(id), '');
    renderSignUpNotes();
    renderAuthText();
  }

  // "Show blocked people again" (account menu, while the account has blocked someone).
  async function unblockAll() {
    if (auth.unblocking || !state.user) return;
    const gen = state.gen;
    auth.unblocking = true;
    $('#umUnblock').disabled = true;
    try {
      await authed('/api/auth/unblock-all', {});
      preview.cache.clear();
      if (gen !== state.gen) return;
      if (state.user) setUser({ ...state.user, blocked_count: 0 });
      closeMenu({ focus: true }); // the row is gone: back to the account button
      toast(t('unblocked_done'), 3600);
      loadIssues();
      reloadSelected();
    } catch (e) {
      if (gen !== state.gen) return;
      if (e.status === 401 || e.code === 'csrf_failed') {
        endSession();
        openAuth({ notice: 'err_session_ended' });
      } else {
        toast(t(...errorMsg(e)), 3600);
      }
    } finally {
      auth.unblocking = false;
      $('#umUnblock').disabled = false;
    }
  }

  // ---------------------------------------------------------------- delete account
  // From the account menu. The account's password confirms it (and counts towards the same lock
  // as signing in). The server deletes the account with all of its reports, photos and likes,
  // and ends its sessions; this page then forgets it too and says it's done.
  // `banned`: from the sign-in window, for an account a moderator blocked (it can't sign in any
  // more): the username or email it was signed in with names the account instead of a session.
  function openDeleteAccount({ banned = null } = {}) {
    if (!state.user && !banned) return;
    auth.deleteBanned = banned;
    closeMenu();
    if (banned && $('#authDlg').open) $('#authDlg').close();
    $('#deleteForm').hidden = false;
    $('#deleteDone').hidden = true;
    $('#delPw').value = '';
    $('#delPwField').hidden = noPasswordToDelete();
    say($('#delError'), '');
    setPwShown(false);
    renderDeleteWho();
    if (!$('#deleteDlg').open) $('#deleteDlg').showModal();
    (noPasswordToDelete() ? $('#delBtn') : $('#delPw')).focus();
  }

  // An account made with Google has no password: the "Delete my account" button is the confirmation.
  function noPasswordToDelete() {
    return !auth.deleteBanned && state.user?.has_password === false;
  }

  function renderDeleteWho() {
    const name = auth.deleteBanned ?? state.user?.username;
    say($('#deleteWarn'), auth.deleteBanned ? 'delete_banned_body' : 'delete_account_body');
    if (name != null) withName($('#deleteWho'), noPasswordToDelete() ? 'delete_google_who' : 'delete_account_who', String(name));
  }

  async function deleteAccount() {
    const banned = auth.deleteBanned;
    if (auth.deleting || (!state.user && !banned)) return;
    const password = $('#delPw').value;
    const noPassword = noPasswordToDelete();
    say($('#delError'), '');
    if (!password && !noPassword) { say($('#delError'), 'err_password_missing'); $('#delPw').focus(); return; }
    setPwShown(false);
    auth.deleting = true;
    $('#delBtn').disabled = true;
    $('#deleteForm').setAttribute('aria-busy', 'true');
    try {
      if (banned) await api('/api/auth/delete-account', { method: 'POST', body: { identifier: banned, password } });
      else await authed('/api/auth/delete-account', noPassword ? { confirm: true } : { password });
      $('#delPw').value = '';
      $('#deleteForm').hidden = true;
      $('#deleteDone').hidden = false;
      $('#deleteDoneMsg').focus();
      if (!banned) endSession(); // the server has ended every session of the account and cleared the cookie
      auth.bannedIdent = null;
      forgetAuthForms();
      loadMeta();        // the account's reports are gone from the map and the counts
      loadIssues();
    } catch (e) {
      if (e.code === 'invalid_credentials') {
        $('#delPw').value = '';
        say($('#delError'), 'err_wrong_password');
        $('#delPw').focus();
      } else if (e.code === 'password_required' && noPassword) {
        // a password was added meanwhile (the "forgot password" email): it is asked for after all
        state.user = { ...state.user, has_password: true };
        $('#delPwField').hidden = false;
        renderDeleteWho();
        say($('#delError'), 'err_password_missing');
        $('#delPw').focus();
      } else if (!banned && (e.status === 401 || e.code === 'csrf_failed')) {
        // signed out meanwhile (expired, another tab): sign in again to delete it
        $('#deleteDlg').close();
        endSession();
        openAuth({ notice: 'err_session_ended' });
      } else {
        say($('#delError'), ...errorMsg(e));
        $('#delPw').focus();
      }
    } finally {
      auth.deleting = false;
      $('#delBtn').disabled = false;
      $('#deleteForm').setAttribute('aria-busy', 'false');
    }
  }

  function saveFilters() { store.set('zasya_filters', state.filters); }

  // A change that applies at once (the search, a quick chip, the sort menu): saved, the chips
  // redrawn, an open issue closed, the list loaded, and its new count read out.
  function setFilter(patch) {
    state.filters = { ...state.filters, ...patch, tags: [...(patch.tags || state.filters.tags)] };
    saveFilters();
    renderFilterState();
    if (state.selected) closeIssue();
    // the window doesn't edit the search: a search still being typed when it opened lands in it too
    if (draft && draft.q !== state.filters.q) { draft.q = state.filters.q; schedulePreview(); }
    return loadIssues().then((shown) => {
      if (shown) announceCount();
      return shown;
    });
  }

  function syncSearch() {
    $('#q').value = state.filters.q;
    $('#qClear').hidden = !state.filters.q;
  }

  // Filters set away from their defaults (search and sort don't count, and all the chosen types
  // count as one): the N of "Filters · N", and whether "Clear" has anything to clear.
  function activeFilterCount(f = state.filters) {
    return Number(f.status !== 'open') + Number(!!f.area) + Number(f.tags.length > 0) + Number(!!f.days) +
      Number(!!f.minReports) + Number(!isPhone() && !!f.inView);
  }

  function renderFilterState() {
    renderQuickChips();
  }

  // ---------------------------------------------------------------- quick chips and the sort menu
  // "Filters · N" (inked while N > 0), the sort, Open (open or fixed; off means all), the types.
  function renderQuickChips() {
    const f = state.filters;
    const n = activeFilterCount();
    $('#chipFiltersLabel').textContent = t('filters') + (n ? ` · ${n}` : '');
    const filtersChip = $('#chipFilters');
    filtersChip.classList.toggle('active', n > 0);
    filtersChip.setAttribute('aria-label', n ? `${t('filters')}, ${t('n_active', { n })}` : t('filters'));
    const name = t(`sort_${f.sort}`);
    $('#chipSortLabel').textContent = name;
    $('#chipSort').setAttribute('aria-label', t('sort_current', { name }));
    $('#chipOpenLabel').textContent = t(f.status === 'fixed' ? 'status_fixed' : 'status_open');
    $('#chipOpen').setAttribute('aria-pressed', String(f.status !== 'all'));
    const types = quickTypes();
    const box = $('#chipTypes');
    const key = `${state.lang}|${types.join(',')}`;
    if (key === typesKey) {
      box.querySelectorAll('[data-tag]').forEach((b) => b.setAttribute('aria-pressed', String(f.tags.includes(b.dataset.tag))));
      return;
    }
    typesKey = key;
    const had = box.contains(document.activeElement) ? document.activeElement.dataset.tag : null;
    box.innerHTML = types.map((tag) =>
      `<button type="button" class="qchip" data-tag="${esc(tag)}" aria-pressed="${f.tags.includes(tag)}">${esc(tagLabel(tag))}</button>`).join('');
    // the chip that had keyboard focus keeps it (or the last one, when it went)
    if (had != null) (box.querySelector(`[data-tag="${CSS.escape(had)}"]`) || box.lastElementChild || $('#chipOpen')).focus();
  }

  const TICK = '<svg class="tick" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z"/></svg>';
  function renderSortMenu() {
    const item = (s) => `<button type="button" class="pop-item" role="menuitemradio" data-sort="${s}" aria-checked="${s === state.filters.sort}" tabindex="-1">${TICK}<span>${esc(t(`sort_${s}`))}</span></button>`;
    $('#sortMenu').innerHTML = PRIMARY_SORTS.map(item).join('') + '<div class="pop-sep" role="separator"></div>' + EXTRA_SORTS.map(item).join('');
  }

  function openSortMenu() {
    closeMenu();
    renderSortMenu();
    sortMenuOpen = true;
    $('#sortMenu').hidden = false;
    $('#chipSort').setAttribute('aria-expanded', 'true');
    placeSortMenu();
    $('#sortMenu [aria-checked="true"]')?.focus();
  }

  // Under the sort chip, inside the window.
  function placeSortMenu() {
    const menu = $('#sortMenu');
    const r = $('#chipSort').getBoundingClientRect();
    const top = Math.round(r.bottom + 6);
    menu.style.top = `${top}px`;
    menu.style.maxHeight = `${Math.max(120, window.innerHeight - top - 12)}px`;
    menu.style.left = `${Math.round(Math.max(12, Math.min(r.left, window.innerWidth - menu.offsetWidth - 12)))}px`;
  }

  function closeSortMenu({ focus = false } = {}) {
    if (!sortMenuOpen) return;
    sortMenuOpen = false;
    $('#sortMenu').hidden = true;
    $('#chipSort').setAttribute('aria-expanded', 'false');
    if (focus) $('#chipSort').focus();
  }

  // ---------------------------------------------------------------- the Filters window
  // It edits a copy of the filters (the draft): "Show {n} issues" applies it; the X, the backdrop
  // and Esc drop it. The count on that button is the length of the list the draft would load.
  function openFilters() {
    closeSortMenu();
    closeMenu();
    draft = { ...state.filters, tags: [...state.filters.tags] };
    const order = typeOrder();
    tagsExpanded = draft.tags.some((x) => order.indexOf(x) < 0 || order.indexOf(x) >= DIALOG_TYPES);
    $('#moreOpts').open = EXTRA_SORTS.includes(draft.sort) || !!draft.days || !!draft.minReports || (!isPhone() && draft.inView);
    renderAreaSelect();
    renderTagChips();
    renderDraft();
    $('#filtersDlg').showModal();
    schedulePreview(0);
  }

  function setDraft(patch) {
    if (!draft) return;
    Object.assign(draft, patch);
    if (patch.tags) draft.tags = [...patch.tags];
    renderDraft();
    schedulePreview();
  }

  // Radio groups made of buttons (the window's sort and status): a click or the arrow keys pick
  // one, and Tab stops only on the chosen one.
  function bindRadioGroup(group, attr, values, get, pick) {
    group.addEventListener('click', (e) => {
      const b = e.target.closest(`[data-${attr}]`);
      if (b) pick(b.dataset[attr]);
    });
    group.addEventListener('keydown', (e) => {
      const i = values.indexOf(get());
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      let next;
      if (step) next = i < 0 ? (step > 0 ? 0 : values.length - 1) : (i + step + values.length) % values.length;
      else if (e.key === 'Home') next = 0;
      else if (e.key === 'End') next = values.length - 1;
      else return;
      e.preventDefault();
      pick(values[next]);
      group.querySelector(`[data-${attr}="${values[next]}"]`)?.focus();
    });
  }

  // Which one is chosen. A value the group doesn't have (one of the other sort orders): none is,
  // and Tab stops on the first.
  function renderRadioGroup(group, attr, value) {
    const btns = [...group.querySelectorAll(`[data-${attr}]`)];
    const any = btns.some((b) => b.dataset[attr] === value);
    btns.forEach((b, n) => {
      const on = b.dataset[attr] === value;
      b.classList.toggle('on', on);
      b.setAttribute('aria-checked', String(on));
      b.tabIndex = on || (!any && n === 0) ? 0 : -1;
    });
  }

  function renderDraft() {
    if (!draft) return;
    renderRadioGroup($('#fdSort'), 'sort', draft.sort);
    renderRadioGroup($('#status'), 'status', draft.status);
    $('#tagChips').querySelectorAll('.chip[data-tag]').forEach((b) => { // in place: focus stays
      const on = draft.tags.includes(b.dataset.tag);
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', String(on));
    });
    $('#area').value = draft.area;
    $('#days').value = draft.days;
    $('#minReports').value = draft.minReports;
    $('#inView').checked = draft.inView;
    document.querySelectorAll('#sortMore input').forEach((r) => { r.checked = r.value === draft.sort; });
    $('#csvBtn').href = `${API}/api/issues.csv?${queryParams(true, draft)}`;
    $('#filtersClear').disabled = activeFilterCount(draft) === 0;
  }

  // The draft's count: the list already loaded when the query is the same, else the server's
  // answer (300 ms after the last change; a newer one aborts it), kept 30 s by query (at most 6).
  function schedulePreview(delay = 300) {
    clearTimeout(preview.timer);
    preview.ctrl?.abort();
    preview.ctrl = null;
    if (!draft) return;
    const key = queryParams(false, draft);
    if (key === queryParams(false, state.filters) && !state.loading && !state.error) return showPreview(countFor(draft, state.issues));
    const hit = preview.cache.get(key);
    if (hit && Date.now() - hit.at < 30000) return showPreview(countFor(draft, hit.data.issues));
    renderApplyLabel(null, true);
    const ctrl = preview.ctrl = new AbortController();
    preview.timer = setTimeout(async () => {
      try {
        const data = await api('/api/issues?' + key, { cache: 'no-cache', signal: ctrl.signal });
        if (!draft || ctrl.signal.aborted) return;
        preview.cache.set(key, { at: Date.now(), data });
        while (preview.cache.size > 6) preview.cache.delete(preview.cache.keys().next().value);
        showPreview(countFor(draft, data.issues));
      } catch (e) {
        if (e.code !== 'aborted' && draft) renderApplyLabel(null, false); // "Show issues" still applies
      }
    }, delay);
  }

  // How many the list would show: "1000+" when the server's limit cut it short. Desktop with
  // "only what's visible on the map": those in the map's bounds, exactly.
  function countFor(f, list) {
    if (f.inView && !isPhone()) {
      const b = map.getBounds();
      return list.filter((i) => b.contains([i.lat, i.lng])).length;
    }
    return list.length >= LIST_LIMIT ? `${LIST_LIMIT}+` : list.length;
  }

  function showPreview(n) {
    preview.n = n;
    renderApplyLabel(n, false);
    clearTimeout(preview.sayTimer);
    preview.sayTimer = setTimeout(() => { // read out once the count settles
      const el = $('#fdStatus');
      el.textContent = '';
      requestAnimationFrame(() => { if (draft) el.textContent = $('#filtersApplyLabel').textContent; });
    }, 600);
  }

  // "Show {n} issues", or "Show issues" while the count isn't known. Never disabled.
  function renderApplyLabel(n, busy) {
    $('#filtersApplyLabel').textContent = n == null ? t('show_issues')
      : typeof n === 'number' ? tn('show_n_issues', n) : t('show_n_issues', { n });
    $('#filtersApply').setAttribute('aria-busy', String(busy));
  }

  // "Show {n} issues": the draft becomes the filters. The list the count came from is used (no
  // second request); a changed area zooms there once its list is in.
  async function applyDraft() {
    if (!draft) return;
    const next = { ...draft, q: state.filters.q, tags: [...draft.tags] };
    const key = queryParams(false, next);
    const oldKey = queryParams(false, state.filters);
    const hit = preview.cache.get(key);
    const areaChanged = next.area !== state.filters.area;
    $('#filtersDlg').close();
    if (key === oldKey && next.inView === state.filters.inView) return; // nothing changed
    state.filters = next;
    saveFilters();
    renderFilterState();
    if (state.selected) closeIssue();
    if (key === oldKey && !state.loading && !state.error) renderList(); // only "visible on the map" changed
    else if (!(await loadIssues({ data: hit && Date.now() - hit.at < 30000 ? hit.data : null }))) return;
    if (areaChanged) zoomToArea(next.area);
    else if (isPhone() && !visibleIssues().length && state.issues.length) showAllOnMap();
    announceCount();
  }

  // The chosen area's issues fill the map (Ulaanbaatar's districts at street level at most); no
  // area: back to Ulaanbaatar.
  function zoomToArea(value) {
    if (!value) { map.setView(UB, 12, { animate: motion() }); return; }
    const [prov, dist] = value.split('|');
    const pts = state.issues.filter((i) => i.province === prov && (!dist || i.district === dist)).map((i) => [i.lat, i.lng]);
    if (pts.length) map.fitBounds(L.latLngBounds(pts).pad(0.3), { ...fitPadding(), maxZoom: 15, animate: motion() });
  }

  // ---------------------------------------------------------------- the phone's bottom sheet
  // Heights in px of the sheet's three snaps. Peek: the grip and the header (the list's count and
  // line, or the open issue's head) plus the bottom safe area. Full: up to 8 px under the chips,
  // and the map's attribution (which rides on the sheet) under them. Half: about half the screen,
  // always between them.
  function sheetSizes() {
    const H = window.innerHeight;
    const safe = $('#safeProbe').offsetHeight;
    let peek;
    if (state.selected) {
      peek = 20 + ($('#detail .detail-head')?.offsetHeight || 56) + safe;
    } else {
      // measured with the line the peek shows (the hint), so the list's box doesn't move with the sheet
      if (sheet.snap === 'peek') sheet.peekList = $('#sheetHead').offsetHeight + safe;
      peek = sheet.peekList;
    }
    const attribution = $('#map .leaflet-control-attribution')?.offsetHeight || 0;
    const full = Math.max(peek + 2, Math.round(H - ($('#mapbar').getBoundingClientRect().bottom + 8 + attribution)));
    const half = Math.min(Math.max(Math.round(H * 0.5), peek + 120), full - 1);
    return { peek, half: Math.max(half, peek + 1), full };
  }

  // What rides on the sheet reads --sheet-h: the map's attribution and buttons (in .map-wrap) and
  // the toast. It is set on them alone: on :root, every frame of a drag would restyle the whole
  // page, every list row too.
  const sheetRiders = [$('.map-wrap'), $('#toast')];

  // `visible` px of the sheet show; `animate` false: at once (dragging, or a size that changed).
  function placeSheet(visible, full, animate) {
    const p = $('#panel');
    p.classList.toggle('dragging', !animate);
    $('#layout').classList.toggle('sheet-dragging', !animate);
    p.style.height = `${full}px`;
    p.style.transform = `translateY(${Math.round(full - visible)}px)`;
    sheet.h = visible;
    for (const el of sheetRiders) el.style.setProperty('--sheet-h', `${Math.round(visible)}px`);
  }

  function setSheet(snap, { animate = true } = {}) {
    if (!isPhone()) return;
    sheet.snap = snap;
    const p = $('#panel');
    for (const s of SNAPS) p.classList.toggle(`snap-${s}`, s === snap);
    if (snap !== 'peek') showListTail(); // up: all of the list
    renderSheetLine(); // the line depends on the snap, and the header's height on the line
    const s = sheetSizes();
    placeSheet(s[snap], s.full, animate && motion());
    const handle = $('#sheetHandle');
    handle.setAttribute('aria-label', `${t('issue_list')}, ${t(`sheet_${snap}`)}`);
    handle.setAttribute('aria-expanded', String(snap === 'full'));
    syncOverlayVars();
  }

  // Desktop: the panel is a column again.
  function resetSheet() {
    const p = $('#panel');
    p.style.removeProperty('height');
    p.style.removeProperty('transform');
    p.classList.remove('snap-peek', 'snap-half', 'snap-full', 'dragging', 'held');
    $('#layout').classList.remove('sheet-dragging');
    for (const el of sheetRiders) el.style.removeProperty('--sheet-h');
    sheet.drag = null;
  }

  // Phones: Leaflet's zoom buttons (a narrow window with a mouse) go under the search bar and chips.
  // Set on the map's box (only its controls read it), and only when it changed.
  function syncOverlayVars() {
    const h = isPhone() ? `${Math.round($('#mapbar').getBoundingClientRect().bottom + 8)}px` : '0px';
    const wrap = $('.map-wrap');
    if (wrap.style.getPropertyValue('--mapbar-h') !== h) wrap.style.setProperty('--mapbar-h', h);
  }

  // The snap nearest where a drag would coast to; a fast flick goes one snap on in its direction.
  function dragTarget(d) {
    const [t0, y0] = d.pts[0];
    const [t1, y1] = d.pts[d.pts.length - 1];
    const v = (y0 - y1) / Math.max(1, t1 - t0); // px per ms, up is positive
    if (Math.abs(v) > 0.45) {
      const i = SNAPS.indexOf(d.startSnap) + Math.sign(v);
      return SNAPS[Math.min(SNAPS.length - 1, Math.max(0, i))];
    }
    const to = sheet.h + v * 180;
    return SNAPS.reduce((a, b) => (Math.abs(d.sizes[b] - to) < Math.abs(d.sizes[a] - to) ? b : a));
  }

  // ---------------------------------------------------------------- my location
  // Only where the browser allows it (https, or localhost). The position stays in this page: it is
  // never sent to the server or stored.
  function initLocate() {
    $('#locateBtn').hidden = !(window.isSecureContext && 'geolocation' in navigator);
  }

  function locate() {
    const btn = $('#locateBtn');
    if (btn.getAttribute('aria-busy') === 'true') return;
    btn.setAttribute('aria-busy', 'true');
    navigator.geolocation.getCurrentPosition((pos) => {
      btn.setAttribute('aria-busy', 'false');
      const ll = L.latLng(pos.coords.latitude, pos.coords.longitude);
      showMe(ll, pos.coords.accuracy);
      panIntoView(ll, Math.max(map.getZoom(), 16));
    }, (err) => {
      btn.setAttribute('aria-busy', 'false');
      toast(t(err.code === 1 ? 'locate_denied' : 'locate_failed'), 3600);
    }, { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 });
  }

  // A small ink square (never a blue dot), and how sure the browser is as a faint circle.
  function showMe(ll, acc) {
    const radius = acc || 20;
    if (!here.marker) {
      here.circle = L.circle(ll, { radius, className: 'me-acc', interactive: false, weight: 1 }).addTo(map);
      here.marker = L.marker(ll, {
        icon: L.divIcon({ className: '', html: '<div class="me"></div>', iconSize: [20, 20] }),
        interactive: false,
        keyboard: false,
      }).addTo(map);
    } else {
      here.marker.setLatLng(ll);
      here.circle.setLatLng(ll).setRadius(radius);
    }
  }

  // ---------------------------------------------------------------- events
  // search: 300 ms after the last key, or at once with Enter (which also puts a phone's keyboard away)
  let qTimer;
  $('#q').addEventListener('input', (e) => {
    const q = e.target.value;
    $('#qClear').hidden = !q;
    clearTimeout(qTimer);
    qTimer = setTimeout(() => { if (q !== state.filters.q) setFilter({ q }); }, 300);
  });
  $('#searchForm').addEventListener('submit', (e) => {
    e.preventDefault();
    clearTimeout(qTimer);
    const q = $('#q').value;
    const loaded = q !== state.filters.q ? setFilter({ q }) : lastLoad;
    if (!isPhone()) return;
    $('#q').blur();
    if (sheet.snap === 'peek') setSheet('half');
    // nothing found in this part of the map, but elsewhere: show where
    loaded.then(() => { if (isPhone() && !visibleIssues().length && state.issues.length) showAllOnMap(); });
  });
  $('#qClear').addEventListener('click', () => {
    clearTimeout(qTimer);
    $('#q').value = '';
    $('#qClear').hidden = true;
    if (state.filters.q) setFilter({ q: '' });
    $('#q').focus();
  });

  // quick chips: each applies at once
  $('#chipFilters').addEventListener('click', () => openFilters());
  $('#chipSort').addEventListener('click', () => (sortMenuOpen ? closeSortMenu({ focus: true }) : openSortMenu()));
  $('#chipOpen').addEventListener('click', () => setFilter({ status: state.filters.status === 'all' ? 'open' : 'all' }));
  $('#chipTypes').addEventListener('click', (e) => {
    const chip = e.target.closest('[data-tag]');
    if (!chip) return;
    const tag = chip.dataset.tag;
    const tags = state.filters.tags;
    setFilter({ tags: tags.includes(tag) ? tags.filter((x) => x !== tag) : [...tags, tag] });
  });
  $('#quickChips').addEventListener('scroll', () => closeSortMenu(), { passive: true }); // the chip moved away

  // the sort menu
  $('#sortMenu').addEventListener('click', (e) => {
    const item = e.target.closest('[data-sort]');
    if (!item) return;
    if (item.dataset.sort !== state.filters.sort) setFilter({ sort: item.dataset.sort });
    closeSortMenu({ focus: true });
  });
  $('#sortMenu').addEventListener('keydown', (e) => {
    if (e.key === 'Tab') { closeSortMenu({ focus: true }); return; } // and Tab goes on from the chip
    const items = [...$('#sortMenu').querySelectorAll('.pop-item')];
    const i = items.indexOf(document.activeElement);
    let next;
    if (e.key === 'ArrowDown') next = i < 0 ? 0 : (i + 1) % items.length;
    else if (e.key === 'ArrowUp') next = i < 0 ? items.length - 1 : (i - 1 + items.length) % items.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = items.length - 1;
    else return;
    e.preventDefault();
    items[next].focus();
  });

  // the Filters window (all of it edits the draft)
  bindRadioGroup($('#fdSort'), 'sort', PRIMARY_SORTS, () => draft?.sort, (sort) => setDraft({ sort }));
  bindRadioGroup($('#status'), 'status', STATUSES, () => draft?.status, (status) => setDraft({ status }));
  $('#tagChips').addEventListener('click', (e) => {
    const chip = e.target.closest('.chip[data-tag]');
    if (!chip || !draft) return;
    const tag = chip.dataset.tag;
    setDraft({ tags: draft.tags.includes(tag) ? draft.tags.filter((x) => x !== tag) : [...draft.tags, tag] });
  });
  $('#tagMore').addEventListener('click', () => {
    tagsExpanded = !tagsExpanded;
    renderTagChips();
  });
  $('#area').addEventListener('change', (e) => setDraft({ area: e.target.value }));
  $('#sortMore').addEventListener('change', (e) => { if (e.target.checked) setDraft({ sort: e.target.value }); });
  $('#days').addEventListener('change', (e) => setDraft({ days: e.target.value }));
  $('#minReports').addEventListener('change', (e) => setDraft({ minReports: e.target.value }));
  $('#inView').addEventListener('change', (e) => setDraft({ inView: e.target.checked }));
  // The filters "Filters · N" counts go back to their defaults; the search and the sort stay, as in
  // the app. Clear then turns off, so keyboard focus moves on to "Show".
  $('#filtersClear').addEventListener('click', () => {
    if (!draft) return;
    const hadFocus = document.activeElement === $('#filtersClear');
    draft = { ...draft, status: 'open', area: '', tags: [], days: '', minReports: '', inView: false };
    tagsExpanded = false;
    renderTagChips();
    renderDraft();
    schedulePreview();
    if (hadFocus) $('#filtersApply').focus();
  });
  $('#filtersForm').addEventListener('submit', (e) => { e.preventDefault(); applyDraft(); });
  $('#filtersClose').addEventListener('click', () => $('#filtersDlg').close());
  // A press on the backdrop (around the window, or above it on a phone) closes it, like Esc. Both
  // the press and the release must be there: selecting text inside and letting go outside doesn't.
  const onBackdrop = (e) => {
    const dlg = $('#filtersDlg');
    if (e.target !== dlg) return false;
    const r = dlg.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  let downOnBackdrop = false;
  $('#filtersDlg').addEventListener('pointerdown', (e) => { downOnBackdrop = onBackdrop(e); });
  $('#filtersDlg').addEventListener('click', (e) => {
    if (downOnBackdrop && onBackdrop(e)) $('#filtersDlg').close();
    downOnBackdrop = false;
  });
  // Closed any way: the draft goes (after "Show", it has been applied), and so does a count on its way.
  $('#filtersDlg').addEventListener('close', () => {
    draft = null;
    clearTimeout(preview.timer);
    clearTimeout(preview.sayTimer);
    preview.ctrl?.abort();
    preview.ctrl = null;
    $('#fdStatus').textContent = '';
    if ($('#chipFilters').getClientRects().length) $('#chipFilters').focus();
  });

  // the list
  $('#list').addEventListener('click', (e) => {
    const item = e.target.closest('.item');
    if (item) openIssue(+item.dataset.id, { focus: true });
  });
  $('#list').addEventListener('keydown', (e) => {
    const item = e.target.closest('.item');
    if (item && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openIssue(+item.dataset.id, { focus: true }); }
  });
  $('#list').addEventListener('mouseover', (e) => {
    const item = e.target.closest('.item');
    const m = item && markers.get(+item.dataset.id);
    if (m?._icon) m._icon.classList.add('sel');
  });
  $('#list').addEventListener('mouseout', (e) => {
    const item = e.target.closest('.item');
    const m = item && markers.get(+item.dataset.id);
    if (m?._icon && state.selected?.id !== +item.dataset.id) m._icon.classList.remove('sel');
  });
  // "Show all (on the map)" and "Retry" in the phone sheet's line or its empty list
  $('#panel').addEventListener('click', (e) => {
    if (e.target.closest('[data-show-all]')) showAllOnMap();
    else if (e.target.closest('[data-retry]')) { loadMeta(); loadIssues(); }
  });

  // The phone sheet follows a finger (or a mouse), with Pointer Events. At peek and half the whole
  // sheet drags; at full only its head does, and the list scrolls. Nothing of this runs off phones,
  // so a mouse moving over the desktop's panel never moves it.
  const panel = $('#panel');
  panel.addEventListener('pointerdown', (e) => {
    if (!isPhone()) return;
    lastPointerAt = performance.now();
    if (!e.isPrimary || (e.pointerType === 'mouse' && e.button !== 0)) return;
    const head = e.target.closest('#sheetHead, #detail .detail-head');
    if (!head && sheet.snap === 'full') return;
    sheet.drag = {
      id: e.pointerId, y0: e.clientY, h0: sheet.h, h: sheet.h, moved: false,
      sizes: sheetSizes(), startSnap: sheet.snap, pts: [[e.timeStamp, e.clientY]],
    };
  });
  panel.addEventListener('pointermove', (e) => {
    const d = sheet.drag;
    if (!isPhone() || !d || e.pointerId !== d.id) return;
    if (!d.moved) {
      if (Math.abs(e.clientY - d.y0) < 6) return; // a tap stays a tap
      d.moved = true;
      panel.classList.add('held'); // no text gets selected on the way
      try { panel.setPointerCapture(e.pointerId); } catch { /* the pointer is already gone */ }
    }
    d.pts.push([e.timeStamp, e.clientY]);
    if (d.pts.length > 6) d.pts.shift();
    d.h = Math.min(d.sizes.full, Math.max(d.sizes.peek, d.h0 + (d.y0 - e.clientY)));
    if (!sheet.raf) {
      sheet.raf = requestAnimationFrame(() => {
        sheet.raf = 0;
        if (sheet.drag) placeSheet(sheet.drag.h, sheet.drag.sizes.full, false);
      });
    }
  });
  const endDrag = (e) => {
    const d = sheet.drag;
    if (!d || e.pointerId !== d.id) return;
    sheet.drag = null;
    cancelAnimationFrame(sheet.raf);
    sheet.raf = 0;
    panel.classList.remove('held');
    if (!isPhone()) { resetSheet(); return; }
    if (!d.moved) return;
    sheet.quietUntil = performance.now() + 400; // the click that ends a drag opens nothing
    setSheet(dragTarget(d));
  };
  panel.addEventListener('pointerup', endDrag);
  panel.addEventListener('pointercancel', endDrag);
  panel.addEventListener('click', (e) => {
    if (isPhone() && performance.now() < sheet.quietUntil) { e.preventDefault(); e.stopPropagation(); }
  }, true);
  panel.addEventListener('dragstart', (e) => { if (isPhone()) e.preventDefault(); }); // photos and links would end the drag
  // the grip: a press goes peek, half, full, peek; the arrow keys one snap up or down
  $('#sheetHandle').addEventListener('click', () => setSheet(SNAPS[(SNAPS.indexOf(sheet.snap) + 1) % SNAPS.length]));
  $('#sheetHandle').addEventListener('keydown', (e) => {
    const i = SNAPS.indexOf(sheet.snap);
    const next = { ArrowUp: Math.min(i + 1, SNAPS.length - 1), ArrowDown: Math.max(i - 1, 0), Home: 0, End: SNAPS.length - 1 }[e.key];
    if (next === undefined || !isPhone()) return;
    e.preventDefault();
    setSheet(SNAPS[next]);
  });
  // The keyboard (or a screen reader) moving into the sheet opens it all the way, so what has focus
  // can be seen. A touch doesn't: focus that follows a press is the pointer's. Nor does focus the
  // page puts back: its own (quietFocus), or the browser's when a window closes (it comes from there).
  panel.addEventListener('focusin', (e) => {
    if (!isPhone() || focusQuiet || sheet.snap === 'full' || e.target === $('#sheetHandle')) return;
    if (e.relatedTarget?.closest?.('dialog')) return;
    if (performance.now() - lastPointerAt > 600) setSheet('full');
  });
  document.addEventListener('pointerdown', () => {
    lastPointerAt = performance.now();
    menuDismissed = false; // closeMenusOutside (after this) says if this press puts a menu away
  }, true);

  // Phones: a tap on the map puts the keyboard away and closes an open issue (the sheet goes down);
  // with none open, a half-open sheet goes down. A tap that puts a menu away does only that.
  map.on('click', () => {
    if (!isPhone()) return;
    $('#q').blur();
    if (menuDismissed || sortMenuOpen || auth.menuOpen) {
      menuDismissed = false;
      closeSortMenu();
      closeMenu();
      return;
    }
    if (state.selected) { closeIssue(); setSheet('peek'); } else if (sheet.snap === 'half') setSheet('peek');
  });
  $('#locateBtn').addEventListener('click', () => locate());

  // the brand (desktop) and the mark in the search bar (phones): back to Ulaanbaatar
  const goHome = (e) => {
    e.preventDefault();
    closeIssue();
    map.setView(UB, 12, { animate: motion() });
    setSheet('peek');
  };
  $('#brand').addEventListener('click', goHome);
  $('#homeBtn').addEventListener('click', goHome);
  // The list's refresh button: the list and its counts again (new reports, likes and fixes since
  // the page opened), as pulling the list down does in the app.
  $('#refreshList').addEventListener('click', async () => {
    const btn = $('#refreshList');
    if (btn.getAttribute('aria-busy') === 'true') return;
    btn.setAttribute('aria-busy', 'true');
    try {
      await Promise.all([loadMeta(), loadIssues()]);
    } finally {
      btn.setAttribute('aria-busy', 'false');
    }
  });

  $('#themeBtn').addEventListener('click', () => setTheme(state.theme === 'dark' ? 'light' : 'dark'));
  document.querySelectorAll('[data-theme-set]').forEach((b) => b.addEventListener('click', () => setTheme(b.dataset.themeSet)));
  // the masthead's МН / EN, and the phone menu's
  document.querySelectorAll('button[data-lang]').forEach((b) => b.addEventListener('click', () => {
    state.lang = b.dataset.lang;
    store.set('zasya_lang', state.lang);
    applyStaticText();
    renderStats();
    renderAreaSelect();
    renderAbout();
    renderAppDialog();
    renderReport();
    renderList();
    renderSortMenu();
    if (draft) {
      renderTagChips();
      renderDraft();
      renderApplyLabel(preview.n, false);
    }
    if (state.selected) renderDetailKeepScroll();
    if (isPhone()) setSheet(sheet.snap, { animate: false }); // the header's text may wrap differently
  }));
  // "How it works": the masthead's button, and the phone menu's link
  document.querySelectorAll('[data-about]').forEach((b) => b.addEventListener('click', () => {
    closeMenu();
    $('#aboutDlg').showModal();
  }));
  // The map's "Report a problem": the report window on a phone, else the window that says to use one.
  $('#appBtn').addEventListener('click', () => startReport());
  // the report window
  $('#reportClose').addEventListener('click', () => $('#reportDlg').close());
  $('#reportDlg').addEventListener('close', () => {
    rp.gen++; // late answers for this window are dropped
    stopCamera();
    stopLocating();
    rp.busy = false;
  });
  $('#rpShutter').addEventListener('click', takePhoto);
  $('#rpRetake').addEventListener('click', retakePhoto);
  $('#rpCamRetry').addEventListener('click', startCamera);
  $('#rpLocRetry').addEventListener('click', () => { startLocating(); renderReport(); });
  $('#rpNearby').addEventListener('click', (e) => {
    const join = e.target.closest('[data-near-join]');
    if (join) { rp.joinId = int(join.dataset.nearJoin); rp.decided = true; }
    else if (e.target.closest('[data-near-new]')) { rp.joinId = null; rp.decided = true; }
    else if (e.target.closest('[data-near-undo]')) { rp.joinId = null; rp.decided = false; }
    else return;
    say($('#rpError'), '');
    renderReport();
    $('#rpNearby').querySelector('button')?.focus();
  });
  $('#rpTags').addEventListener('click', (e) => {
    const b = e.target.closest('[data-tag]');
    if (!b) return;
    const tag = b.dataset.tag;
    rp.tags = rp.tags.includes(tag) ? rp.tags.filter((x) => x !== tag) : [...rp.tags, tag];
    renderReport();
  });
  $('#rpSend').addEventListener('click', sendReport);
  $('#rpFinish').addEventListener('click', () => $('#reportDlg').close());
  $('#rpView').addEventListener('click', () => {
    const id = rp.done?.issue_id;
    $('#reportDlg').close();
    if (id != null) openIssue(int(id), { focus: true });
  });
  // A phone stops the camera while the page is hidden: let it go, and start it again on return.
  document.addEventListener('visibilitychange', () => {
    if (!$('#reportDlg').open || rp.done || rp.shot) return;
    if (document.visibilityState === 'hidden') stopCamera();
    else if (rp.cam === 'off') startCamera();
  });
  $('#aboutDlg').addEventListener('close', () => {
    // Opened from the phone menu, which is gone now: the browser can't give focus back to its link,
    // and it stays in the closed window (until it drops to the page). Back to the menu's button.
    const f = document.activeElement;
    if (f && f !== document.body && !$('#aboutDlg').contains(f) && f.getClientRects().length) return;
    const back = accountButton();
    if (back.getClientRects().length) back.focus();
  });

  // Esc: the account menu, the sort menu, a window (it closes itself), a photo's reason picker, the
  // post's, the open issue, and then the phone's sheet one snap down.
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (auth.menuOpen) { closeMenu({ focus: true }); return; }
    if (sortMenuOpen) { closeSortMenu({ focus: true }); return; }
    if (document.querySelector('dialog[open]')) return;
    if (state.selected) {
      if (state.flagOpen !== null) toggleFlagPicker(null, state.flagOpen);
      else if (state.postFlagOpen) togglePostFlag(false);
      else closeIssue({ focusRow: true });
      return;
    }
    if (isPhone() && sheet.snap !== 'peek' && panel.contains(document.activeElement)) {
      setSheet(sheet.snap === 'full' ? 'half' : 'peek');
      $('#sheetHandle').focus();
    }
  });

  // account menu
  $('#signInBtn').addEventListener('click', () => openAuth());
  $('#userBtn').addEventListener('click', () => (auth.menuOpen ? closeMenu() : openMenu({ from: '#userBtn' })));
  $('#avatarBtn').addEventListener('click', () => (auth.menuOpen ? closeMenu() : openMenu({ from: '#avatarBtn' })));
  // Tab past the menu's last control goes on from its button, as if the menu sat right after it;
  // Shift+Tab before the first goes back onto that button (or the Like that opened it). Either way
  // the menu closes.
  $('#userMenu').addEventListener('keydown', (e) => {
    if (e.key !== 'Tab') return;
    const controls = menuControls();
    const at = document.activeElement;
    if (e.shiftKey && (at === controls[0] || at === $('#userMenu'))) {
      e.preventDefault();
      closeMenu({ focus: true });
    } else if (!e.shiftKey && at === controls[controls.length - 1]) {
      closeMenu({ focus: true }); // not prevented: Tab then moves on from the button
    }
  });
  $('#umSignInBtn').addEventListener('click', () => { closeMenu(); openAuth(); });
  $('#umSignOut').addEventListener('click', () => signOut());
  $('#umDelete').addEventListener('click', () => openDeleteAccount());
  $('#umUnblock').addEventListener('click', () => unblockAll());
  $('#siDeleteBanned').addEventListener('click', () => { if (auth.bannedIdent) openDeleteAccount({ banned: auth.bannedIdent }); });

  // delete-account window
  $('#deleteForm').addEventListener('submit', (e) => { e.preventDefault(); deleteAccount(); });
  for (const id of ['#deleteClose', '#delCancel', '#deleteDoneClose']) $(id).addEventListener('click', () => $('#deleteDlg').close());
  // Closed: the typed password goes; focus returns to the account button (or "Sign in" once the
  // account is gone).
  $('#deleteDlg').addEventListener('close', () => {
    $('#delPw').value = '';
    say($('#delError'), '');
    setPwShown(false);
    auth.deleteBanned = null;
    if ($('#authDlg').open) return;
    const back = accountButton();
    if (back.getClientRects().length) back.focus();
  });
  // A press or focus anywhere else closes the menus. (Not "click": the Like button opens the menu
  // for an unconfirmed account, and that same click would close it again.)
  // A press on the map that puts a menu away does nothing more there (see map.on('click')).
  const closeMenusOutside = (e) => {
    let closed = false;
    if (auth.menuOpen && !e.target.closest?.('#userMenu, #userBtn, #avatarBtn')) { closeMenu(); closed = true; }
    if (sortMenuOpen && !e.target.closest?.('#sortMenu, #chipSort')) { closeSortMenu(); closed = true; }
    if (closed && e.type === 'pointerdown') menuDismissed = true;
  };
  document.addEventListener('pointerdown', closeMenusOutside);
  document.addEventListener('focusin', closeMenusOutside);
  window.addEventListener('resize', () => {
    if (auth.menuOpen) placeMenu();
    if (sortMenuOpen) placeSortMenu();
    if (isPhone() && !sheet.drag) {
      setSheet(sheet.snap, { animate: false });
      renderList({ fromMove: true }); // the map's free part changed
    }
    syncOverlayVars();
  });
  document.querySelectorAll('[data-resend]').forEach((b) => b.addEventListener('click', () => resend(b)));

  // sign-in window
  $('#authClose').addEventListener('click', () => $('#authDlg').close());
  // Closed (Esc, the close button, or signed in): typed passwords go, and so does a like that
  // was waiting for this sign-in. The event comes a moment after close(): if the window was
  // opened again meanwhile (an expired session right after signing in), it is not about that one.
  $('#authDlg').addEventListener('close', () => {
    if ($('#authDlg').open) return;
    refocusAfterAuth(auth.intent === 'like');
    auth.pendingLike = null;
    auth.pendingReport = false;
    auth.intent = null;
    for (const id of ['#siPw', '#suPw', '#suPw2']) $(id).value = '';
    auth.serverFailed = [];
    setPwShown(false);
    renderSignUpNotes();
  });
  $('#authTabs').addEventListener('click', (e) => {
    const tab = e.target.closest('[data-auth-tab]');
    if (tab) selectAuthTab(tab.dataset.authTab, { focusTab: true });
  });
  $('#authTabs').addEventListener('keydown', (e) => {
    const views = ['signin', 'signup'];
    const i = views.indexOf(auth.view);
    const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: views.length - 1 }[e.key];
    if (next === undefined || i < 0) return;
    e.preventDefault();
    selectAuthTab(views[(next + views.length) % views.length], { focusTab: true });
  });
  document.querySelectorAll('[data-auth-go]').forEach((b) => b.addEventListener('click', () => selectAuthTab(b.dataset.authGo)));
  document.querySelectorAll('[data-pw-toggle]').forEach((b) => b.addEventListener('click', () => setPwShown(!auth.pwShown)));
  $('#signInForm').addEventListener('submit', (e) => { e.preventDefault(); signIn(); });
  $('#signUpForm').addEventListener('submit', (e) => { e.preventDefault(); signUp(); });
  $('#googleForm').addEventListener('submit', (e) => { e.preventDefault(); finishGoogle(); });
  $('#goName').addEventListener('input', () => setGoogleNote(''));
  $('#goTerms').addEventListener('change', () => { if ($('#goTerms').checked) say($('#goError'), ''); });
  $('#googleBtn').addEventListener('click', rememberGoogleIntent);
  $('#signUpForm').addEventListener('input', (e) => {
    const field = Object.keys(SIGNUP_FIELDS).find((f) => $(SIGNUP_FIELDS[f][0]) === e.target);
    if (field) delete auth.serverErr[field];
    if (e.target === $('#suPw')) auth.serverFailed = []; // those were for the password as it was
    if ($('#suError').dataset.msg === 'err_weak_password' && !signUpProblems().password) say($('#suError'), '');
    if ($('#suError').dataset.msg === 'err_terms_required' && $('#suTerms').checked) say($('#suError'), '');
    renderSignUpNotes();
  });
  $('#signUpForm').addEventListener('focusout', (e) => {
    const field = Object.keys(SIGNUP_FIELDS).find((f) => $(SIGNUP_FIELDS[f][0]) === e.target);
    if (field && e.target.value) { auth.touched[field] = true; renderSignUpNotes(); }
  });
  $('#confirmedBtn').addEventListener('click', () => checkConfirmed());
  $('#confirmSignOut').addEventListener('click', () => signOut());

  // Back on this tab: the address may have been confirmed (account.html), or the session ended,
  // in another one.
  document.addEventListener('visibilitychange', async () => {
    if (document.visibilityState !== 'visible' || !state.user || Date.now() - auth.meAt < 15000) return;
    const { user } = await refreshMe();
    if (!$('#authDlg').open || auth.view !== 'confirm') return;
    if (!user) {
      showAuthView('signin');
      say($('#authNotice'), 'err_session_ended');
    } else if (user.email_verified) {
      signedIn(); // confirmed meanwhile: go on (with the waiting like, if any)
    }
  });

  // Between the phone layout and the desktop one (a window resized, a tablet turned): menus close,
  // the sheet takes its place or gives it up, and what depends on the layout is drawn again.
  function onLayoutChange() {
    document.body.classList.toggle('is-phone', isPhone());
    closeSortMenu();
    closeMenu();
    if (state.selected) renderDetailKeepScroll(); // its order differs
    if (isPhone()) setSheet(state.selected ? 'half' : 'peek', { animate: false });
    else resetSheet();
    syncOverlayVars();
    map.invalidateSize();
    renderFilterState();
    renderList();
    if (draft) { renderDraft(); schedulePreview(0); } // "visible on the map" counts on the desktop only
  }

  // ---------------------------------------------------------------- boot
  document.body.classList.toggle('is-phone', isPhone());
  applyStaticText();
  renderAbout(); // its text needs nothing from the server (the contact line comes with /api/meta)
  renderAppDialog();
  syncSearch();
  renderSortMenu();
  initLocate();
  if (isPhone()) setSheet('peek', { animate: false });
  syncOverlayVars();
  const restored = restoreSession();
  restored.then(googleReturn);
  loadMeta();
  loadIssues().then(syncFromUrl);
  PHONE_MQ.addEventListener('change', onLayoutChange);
  window.addEventListener('popstate', syncFromUrl);
  window.addEventListener('hashchange', syncFromUrl);
  // the web fonts change the sheet header's height a little once they are in
  document.fonts?.ready.then(() => {
    if (isPhone() && !sheet.drag) setSheet(sheet.snap, { animate: false });
    syncOverlayVars();
  });
})();
