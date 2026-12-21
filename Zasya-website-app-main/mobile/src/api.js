import * as SecureStore from 'expo-secure-store';
import { API_URL } from './config';

export class ApiError extends Error {
  constructor(message, status, code, data = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.data = data; // full error body, e.g. { error: 'photo_rejected', reason: 'person_main_subject' }
  }
}

// ---- session
// The sign-in token lives only in memory and in the OS keystore (Keychain / Android
// Keystore via expo-secure-store): never in AsyncStorage, never in logs.
const SESSION_KEY = 'zasya_session';
// iOS: readable only while the phone is unlocked, and never restored onto another device from a backup.
const STORE_OPTS = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };
let session = null;
let onSessionLost = null;

// Reads the stored token at start-up. Returns whether one was found.
export async function restoreSession() {
  try {
    session = (await SecureStore.getItemAsync(SESSION_KEY, STORE_OPTS)) || null;
  } catch {
    session = null;
  }
  return !!session;
}

async function saveSession(token) {
  session = token;
  // If the keystore refuses, the session still works until the app is closed.
  await SecureStore.setItemAsync(SESSION_KEY, token, STORE_OPTS).catch(() => {});
}

async function dropSession() {
  session = null;
  await SecureStore.deleteItemAsync(SESSION_KEY, STORE_OPTS).catch(() => {});
}

export const hasSession = () => !!session;
// Called when the server says the session is over (expired, signed out elsewhere, password reset, ban).
export const setSessionLostHandler = (fn) => { onSessionLost = fn; };

// `auth: false` leaves the session token off (sign-in, sign-up and email-link requests).
// `signal` lets the caller cancel a request a newer one replaced: it then fails with code 'aborted'.
async function request(path, { method = 'GET', body, timeout = 20000, auth = true, signal } = {}) {
  const token = auth ? session : null;
  const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  if (signal) {
    if (signal.aborted) ctrl.abort();
    else signal.addEventListener('abort', () => ctrl.abort(), { once: true });
  }
  let res;
  try {
    res = await fetch(API_URL + path, {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'omit', // the app authenticates with the bearer token only, never cookies
      signal: ctrl.signal,
    });
  } catch (e) {
    if (signal?.aborted) throw new ApiError('aborted', 0, 'aborted');
    throw new ApiError('network', 0, 'network');
  } finally {
    clearTimeout(timer);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    // Only forget the token the server just refused, not one from a newer sign-in.
    if (res.status === 401 && data.error === 'auth_required' && token && token === session) {
      await dropSession();
      onSessionLost?.();
    }
    throw new ApiError(data.message || `HTTP ${res.status}`, res.status, data.error, data);
  }
  return data;
}

export const photoUrl = (path) => (path ? API_URL + path : null);
// The small JPEG (long edge 360 px) for lists and rows; the full photo if the server sent no thumbnail.
export const thumbUrl = (item) => photoUrl(item?.thumb_url || item?.photo_url);
export const shareUrl = (id) => `${API_URL}/#issue=${id}`;
export const mapUrl = () => `${API_URL}/embed.html`;
// page: 'privacy' | 'terms' | 'support'. Opens in the phone's browser, in the app's language.
export const legalUrl = (page, lang) => `${API_URL}/${page}.html?lang=${lang === 'en' ? 'en' : 'mn'}`;

// The list's query (see filters.js). `limit` is never sent: the server's default (LIST_CAP) applies.
export function listParams(filters) {
  const p = new URLSearchParams();
  p.set('sort', filters.sort);
  p.set('status', filters.status);
  if (filters.q?.trim()) p.set('q', filters.q.trim());
  if (filters.tags?.length) p.set('tag', filters.tags.join(','));
  if (filters.area) {
    const [prov, dist] = filters.area.split('|');
    p.set('province', prov);
    if (dist) p.set('district', dist);
  }
  if (filters.days) p.set('days', filters.days);
  if (filters.minReports) p.set('min_reports', filters.minReports);
  return p;
}

export const listIssues = (filters, { signal } = {}) =>
  request(`/api/issues?${listParams(filters)}`, { signal }).then((d) => d.issues);
// The same list as a spreadsheet, opened in the phone's browser (no sign-in there).
export const issuesCsvUrl = (filters) => `${API_URL}/api/issues.csv?${listParams(filters)}`;

export const getMeta = () => request('/api/meta');
// "liked" and "my_fix" are the signed-in account's (the bearer is optional here: an expired token just
// reads as signed out, never 401); "flagged_by_me" (the issue's and each photo's) is this phone's.
// The server still sends the deprecated fixed_votes / fixed_votes_needed / voted_fixed for old app
// builds: never read them.
export const getIssue = (id, deviceId) => request(`/api/issues/${id}?device_id=${encodeURIComponent(deviceId)}`);
export const nearbyIssues = (lat, lng, radius) =>
  request(`/api/issues/nearby?lat=${lat}&lng=${lng}&radius=${radius}`).then((d) => d.issues);
// Likes belong to the account (bearer): 401 auth_required / 403 email_not_verified / 403 account_banned /
// 429 rate_limited. device_id only keeps "flagged_by_me" (issue and photos) in the returned issue right for this phone.
export const toggleLike = (id, deviceId) => request(`/api/issues/${id}/like`, { method: 'POST', body: { device_id: deviceId } });
// Needs a signed-in account with a confirmed email (401 auth_required / 403 email_not_verified / 403 account_banned).
// The server checks the photo with AI and blurs faces before answering, so allow plenty of time.
export const submitReport = (report) => request('/api/reports', { method: 'POST', body: report, timeout: 90000 });
// "It's fixed": a photo taken at the place (within 100 m of the issue), which a moderator checks
// before the issue moves to Fixed. body { photo, lat, lng, accuracy, device_id }. Same account gates
// as a report, plus 403 fix_blocked, 404 not_found, 409 not_open / fix_pending, 422 too_far
// (data.distance_m), 429 rate_limited, and the photo answers of a report. 201 { fix_id, status:
// 'pending', faces_blurred, issue }: the issue stays open while the photo is checked.
export const submitFix = (issueId, body) => request(`/api/issues/${issueId}/fix`, { method: 'POST', body, timeout: 90000 });
// Reports the whole post to the moderators. reason: 'fake' | 'duplicate' | 'wrong_place' |
// 'inappropriate' | 'other'. Like a photo flag: no account (device id only), never hides anything,
// counts stay private. Answers { flagged: true } (also when this phone had reported it already).
// 404 not_found (hidden or deleted meanwhile), 429 rate_limited.
export const flagIssue = (issueId, deviceId, reason) =>
  request(`/api/issues/${issueId}/flag`, { method: 'POST', body: { device_id: deviceId, reason } });
// reason: 'person' | 'not_hazard' | 'inappropriate' | 'other'. Sends the photo to the moderators, who
// decide whether to hide it: flags never hide anything by themselves, and how many there are stays
// private. Answers { flagged: true } (also when this phone had flagged it already). 404 not_found
// (hidden or deleted meanwhile), 429 rate_limited.
export const flagReport = (reportId, deviceId, reason) =>
  request(`/api/reports/${reportId}/flag`, { method: 'POST', body: { device_id: deviceId, reason } });
// Deletes one of the signed-in account's own reports ("mine" in getIssue): row, photo and thumbnail.
// Answers { ok, issue_deleted }: true when no visible report was left, so the issue is gone too.
// Errors: 401 auth_required, 403 not_owner, 404 not_found, 429 rate_limited.
export const deleteReport = (reportId) => request(`/api/reports/${reportId}/delete`, { method: 'POST', body: {} });
// Blocks whoever sent this report: from then on the signed-in account sees nothing they sent (lists,
// map, issues, duplicate check), and the photo is reported to the moderators too. Answers
// { ok, issue_hidden }; issue_hidden: nothing of this issue is left for the account.
// Errors: 400 own_report, 401 auth_required, 404 not_found, 429 rate_limited.
export const blockAuthor = (reportId, deviceId) =>
  request(`/api/reports/${reportId}/block`, { method: 'POST', body: { device_id: deviceId } });

// ---- accounts (see README "Accounts")
// Always answers 201 for a new or already-registered email, so nobody can probe which addresses have accounts.
// The form sends it only once the Terms of use and Privacy policy were agreed to (else 400 terms_required).
export const register = ({ username, email, password }) =>
  request('/api/auth/register', { method: 'POST', body: { username, email, password, accept_terms: true }, auth: false });

// Returns the user. Errors: invalid_credentials, account_locked (data.retry_after), account_banned, rate_limited.
export async function login(identifier, password) {
  const d = await request('/api/auth/login', { method: 'POST', body: { identifier, password, client: 'app' }, auth: false });
  if (!d.token) throw new ApiError('bad response', 500, 'bad_response');
  await saveSession(d.token);
  return d.user;
}

// Ends the session on the server when reachable; the token is forgotten on the phone either way.
export async function logout() {
  try {
    if (session) await request('/api/auth/logout', { method: 'POST', body: {} });
  } catch {
    // offline or already expired: nothing more to do
  } finally {
    await dropSession();
  }
}

export const me = () => request('/api/auth/me').then((d) => d.user);
export const resendVerification = (email) =>
  request('/api/auth/resend-verification', { method: 'POST', body: { email }, auth: false });
export const requestPasswordReset = (email) =>
  request('/api/auth/password-reset/request', { method: 'POST', body: { email }, auth: false });
// Keeps this session; the account's other sessions are signed out.
export const changePassword = (currentPassword, newPassword) =>
  request('/api/auth/change-password', { method: 'POST', body: { current_password: currentPassword, new_password: newPassword } });

// Deletes the account for good, with its reports and their photos, likes and sessions; the phone
// forgets the token. Errors: invalid_credentials (counts toward the sign-in lockout), account_locked.
// An account made with Google has no password: `password` null sends { confirm: true } instead
// (error password_required if one was added meanwhile).
export async function deleteAccount(password) {
  await request('/api/auth/delete-account', { method: 'POST', body: password == null ? { confirm: true } : { password } });
  await dropSession();
}

// ---- sign in with Google (google.js runs the browser part)
// The page that sends the phone's browser to Google. `challenge`: the S256 PKCE challenge of the
// verifier that only this app knows, so the ticket Google's sign-in ends with works only here.
export const googleStartUrl = (challenge) =>
  `${API_URL}/api/auth/google/start?client=app&challenge=${encodeURIComponent(challenge)}`;

// The result of a finished Google sign-in: { user } (signed in now), or { signup: { email, username } }
// for someone new, who picks a username first (googleFinish). Errors: google_expired, account_banned.
export async function googleRedeem(ticket, verifier) {
  const d = await request('/api/auth/google/redeem', { method: 'POST', body: { client: 'app', ticket, verifier }, auth: false });
  if (d.signup) return { signup: d.signup };
  if (!d.token) throw new ApiError('bad response', 500, 'bad_response');
  await saveSession(d.token);
  return { user: d.user };
}

// Makes the account (email confirmed by Google, no password) and signs in. Returns the user.
// Errors: bad_username, username_taken, terms_required, google_expired, rate_limited.
export async function googleFinish(ticket, verifier, username) {
  const d = await request('/api/auth/google/finish', {
    method: 'POST', body: { client: 'app', ticket, verifier, username, accept_terms: true }, auth: false,
  });
  if (!d.token) throw new ApiError('bad response', 500, 'bad_response');
  await saveSession(d.token);
  return d.user;
}

// An account a moderator blocked can't sign in (account_banned), but can still delete itself: the
// username or email names it instead of a session. Same errors and lockout as signing in.
export const deleteBannedAccount = (identifier, password) =>
  request('/api/auth/delete-account', { method: 'POST', body: { identifier, password }, auth: false });

// Accounts from before the terms (and App Review's, made on the command line) agree to them once
// before reporting or liking (else 403 terms_required). Returns the updated user.
export const acceptTerms = () =>
  request('/api/auth/accept-terms', { method: 'POST', body: { accept_terms: true } }).then((d) => d.user);

// The account sees everyone's reports again (user.blocked_count goes back to 0).
export const unblockAll = () => request('/api/auth/unblock-all', { method: 'POST', body: {} });
// The moderator notices (the account's `notices`) were read.
export const noticesSeen = (ids) => request('/api/auth/notices/seen', { method: 'POST', body: { ids } });
