// Same palette and type as the website (web/styles.css): white + charcoal, one blue accent, ruled
// lines, one sans (Onest); corners from one scale shared with styles.css (--r-sm 6 / --r-md 10 /
// --r-lg 16), circles only for the avatar, indicators under 12 px keep 2 px. Light is the default.

// Severity: one blue hue. On white darker = more urgent; on dark backgrounds brighter = more urgent.
const SEV_LIGHT = ['#8fb0f5', '#5584ec', '#2a5fdb', '#173a99'];
const SEV_INK_LIGHT = ['#1c2127', '#1c2127', '#ffffff', '#ffffff'];
const SEV_DARK = ['#3a5ea8', '#4f7ee6', '#7ea3ff', '#b9cdff'];
const SEV_INK_DARK = ['#ffffff', '#12161b', '#12161b', '#12161b'];

// bg and panel are both white in light: two white surfaces are told apart by a rule, never a tint.
// fill: the quiet secondary surface (pressed rows, photo placeholders, section bands, the map
// before it loads). accent fills and outlines; accentText is the accent as text and icons (the
// wordmark, selected rows, tags): the same blue in light, a lighter one on dark. ruleStrong: the
// edge of inputs. danger: errors and deleting for good, never the accent.
export const LIGHT = {
  dark: false,
  bg: '#ffffff',
  panel: '#ffffff',
  fill: '#f3f5f8',
  ink: '#1c2127',
  ink2: '#4a525c',
  muted: '#5d6670',
  rule: '#d9dee6',
  ruleStrong: '#c3cad5',
  accent: '#1d4ed8',
  accentInk: '#ffffff',
  accentWash: '#e8effd',
  accentText: '#1d4ed8',
  danger: '#b42318',
  dangerWash: '#fef3f2',
  sev: SEV_LIGHT,
  sevInk: SEV_INK_LIGHT,
  done: '#69717c',
  doneInk: '#ffffff',
  photoBg: '#1c2127',
};

export const DARK = {
  dark: true,
  bg: '#12161b',
  panel: '#1a1f26',
  fill: '#12161b',
  ink: '#e8ebef',
  ink2: '#b8bec7',
  muted: '#949ba4',
  rule: '#2a3038',
  ruleStrong: '#3a424d',
  accent: '#6b9cff',
  accentInk: '#0b1220',
  accentWash: '#1b2a45',
  accentText: '#8db3ff',
  danger: '#f97066',
  dangerWash: '#3a1d1b',
  sev: SEV_DARK,
  sevInk: SEV_INK_DARK,
  done: '#5d656e',
  doneInk: '#ffffff',
  photoBg: '#000000',
};

// Font family names as registered by @expo-google-fonts/onest (see App.js). Onest covers
// Mongolian Cyrillic (Ө, Ү). Headings are Onest 600, the wordmark Onest 700.
export const F = {
  body: 'Onest_400Regular',
  medium: 'Onest_500Medium',
  semi: 'Onest_600SemiBold',
  bold: 'Onest_700Bold',
};

// sm: tags, pills, inputs, thumbnails · md: buttons, chips, the search bar, floating buttons,
// segmented controls, cards · lg: the top corners of bottom sheets.
export const radius = { sm: 6, md: 10, lg: 16 };
export const R = radius.sm; // legacy alias: only ReportScreen.js (hosting job's file) still imports R, for its inputs

export const type = {
  body: { fontFamily: F.body, fontSize: 16, lineHeight: 25.6 },
  small: { fontFamily: F.body, fontSize: 13, lineHeight: 19 },
  eyebrow: { fontFamily: F.semi, fontSize: 11, lineHeight: 15, letterSpacing: 1, textTransform: 'uppercase' },
  h1: { fontFamily: F.semi, fontSize: 32, lineHeight: 36, letterSpacing: -0.5 },
  h2: { fontFamily: F.semi, fontSize: 26, lineHeight: 31, letterSpacing: -0.5 },
  h3: { fontFamily: F.semi, fontSize: 21, lineHeight: 26, letterSpacing: -0.3 },
};

// 0–3 by how many people reported it, or -1 once fixed.
export function level(issue) {
  if (issue.status === 'fixed') return -1;
  const n = issue.report_count;
  return n >= 10 ? 3 : n >= 5 ? 2 : n >= 2 ? 1 : 0;
}
export const sevColor = (issue, C) => (level(issue) < 0 ? C.done : C.sev[level(issue)]);
export const sevInk = (issue, C) => (level(issue) < 0 ? C.doneInk : C.sevInk[level(issue)]);
