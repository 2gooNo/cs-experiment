// The list filters: defaults, choices and the small rules shared by the home screen, the quick
// chips and the Filters sheet (same model as the website, see web/app.js). No React here.
import { TAGS } from './i18n';

export { LIST_CAP, fmtCount } from './i18n';

// One object, shared: App.js uses it for useState AND the launch prefetch (identity check).
export const DEFAULT_FILTERS = { q: '', sort: 'priority', status: 'open', area: '', tags: [], days: '', minReports: '' };
export const PRIMARY_SORTS = ['priority', 'likes', 'newest'];
export const EXTRA_SORTS = ['reports', 'oldest', 'updated'];
export const SORTS = [...PRIMARY_SORTS, ...EXTRA_SORTS];
export const RANKED_SORTS = ['priority', 'reports', 'likes'];
export const STATUSES = ['open', 'fixed', 'all'];
export const DAYS = ['', '7', '30', '90'];
export const MIN_REPORTS = ['', '2', '5', '10'];
export const QUICK_TYPES = 4;  // type chips in the quick row
export const DIALOG_TYPES = 6; // type chips shown before "N more" in the Filters sheet

// How many filters narrow the list ("Filters · N"). All selected types count as one; search and
// sort never count.
export const activeCount = (f) =>
  Number(f.status !== 'open') + Number(!!f.area) + Number(f.tags.length > 0) + Number(!!f.days) + Number(!!f.minReports);
// Rank numerals only make sense for an order of importance, and not for a list of fixed issues.
export const isRanked = (f) => RANKED_SORTS.includes(f.sort) && f.status !== 'fixed';
// Clear keeps search and sort (as on the website).
export const clearSheet = (d) => ({ ...d, status: 'open', area: '', tags: [], days: '', minReports: '' });
// "More options" starts open when it holds a value.
export const hasMoreValues = (f) => EXTRA_SORTS.includes(f.sort) || !!f.days || !!f.minReports;
export const tagCounts = (meta) => Object.fromEntries((meta?.tags || []).map((x) => [x.tag, x.count]));

// Types with open issues first (in the server's order, most first), then the other known types,
// 'other' last. Custom tags appear only when they have open issues.
export function typeOrder(meta) {
  const ranked = (meta?.tags || []).filter((x) => x.count > 0 && x.tag !== 'other').map((x) => x.tag);
  return [...ranked, ...TAGS.filter((k) => k !== 'other' && !ranked.includes(k)), 'other'];
}

// The quick row: the most common known types, then any other selected type so it can be undone there.
export function quickTypes(meta, selected) {
  const base = typeOrder(meta).filter((x) => x !== 'other' && TAGS.includes(x)).slice(0, QUICK_TYPES);
  return [...base, ...selected.filter((x) => !base.includes(x))];
}

export function areaLabel(t, area) {
  if (!area) return t('all_areas');
  const [prov, dist] = area.split('|');
  return dist ? t.area({ province: prov, district: dist }) : t.place(prov);
}

// Boxes are [south, west, north, east], as the map page sends them.
export const inBox = (i, b) => i.lat >= b[0] && i.lat <= b[2] && i.lng >= b[1] && i.lng <= b[3];

export function boundsOf(list) {
  if (!list?.length) return null;
  let s = Infinity, w = Infinity, n = -Infinity, e = -Infinity;
  for (const i of list) {
    if (i.lat < s) s = i.lat;
    if (i.lat > n) n = i.lat;
    if (i.lng < w) w = i.lng;
    if (i.lng > e) e = i.lng;
  }
  return [s, w, n, e];
}

export const sameBox = (a, b) => !!a && !!b && a.every((v, k) => Math.abs(v - b[k]) < 1e-5);
