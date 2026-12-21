// Account field rules: the same as server/auth.py and web/auth-rules.js (checked by
// server/tests/test_rules_parity.py). The server re-checks everything; these only give
// instant feedback while typing.

// Built from strings on purpose: Babel's regex transform can't parse \p{…} literals,
// but Hermes supports them at runtime. `null` (never expected) falls back to case mapping.
function unicodeRe(src) {
  try { return new RegExp(src, 'u'); } catch { return null; }
}
const USERNAME_RE = unicodeRe('^[\\p{L}\\p{N}][\\p{L}\\p{N}._-]{2,29}$');
const LETTER_RE = unicodeRe('\\p{L}');
const DIGIT_RE = unicodeRe('\\p{Nd}');
// Before the @: a "dot-atom" of letters, numbers and these characters (no quotes, spaces,
// commas, <> or (): mail software would read those as other recipients), at most 64.
const EMAIL_DOMAIN = '@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\\.)+[A-Za-z]{2,63}$';
const ATEXT = "[\\p{L}\\p{N}!#$%&'*+/=?^_`{|}~-]";
const EMAIL_RE = unicodeRe(`^(?=[^@]{1,64}@)${ATEXT}+(?:\\.${ATEXT}+)*${EMAIL_DOMAIN}`)
  || new RegExp(`^(?=[^@]{1,64}@)[A-Za-z0-9!#$%&'*+/=?^_\`{|}~-]+(?:\\.[A-Za-z0-9!#$%&'*+/=?^_\`{|}~-]+)*${EMAIL_DOMAIN}`);
// Control characters and lone surrogates, as the server; the fallback misses only the latter.
const CONTROL_RE = unicodeRe('[\\p{Cc}\\p{Cs}]') || /[\u0000-\u001f\u007f-\u009f]/; // eslint-disable-line no-control-regex
const BLANK_RE = /[ᅟᅠㅤﾠ]/; // Hangul fillers: letters that show as nothing
// Blocks whose letters look alike (Latin a / Cyrillic а / Greek α): a username uses one of them.
// The same code point ranges as LOOKALIKE_BLOCKS in server/auth.py.
const LOOKALIKE_BLOCKS = [
  ['latin', [[0x41, 0x5A], [0x61, 0x7A], [0xAA, 0xAA], [0xBA, 0xBA], [0xC0, 0x2AF], [0x1D00, 0x1DBF],
    [0x1E00, 0x1EFF], [0x2C60, 0x2C7F], [0xA720, 0xA7FF], [0xAB30, 0xAB6F], [0xFF21, 0xFF3A],
    [0xFF41, 0xFF5A], [0x10780, 0x107BF], [0x1DF00, 0x1DFFF]]],
  ['greek', [[0x370, 0x3FF], [0x1F00, 0x1FFF]]],
  ['cyrillic', [[0x400, 0x52F], [0x1C80, 0x1C8F], [0x2DE0, 0x2DFF], [0xA640, 0xA69F], [0x1E030, 0x1E08F]]],
];

function oneLookalikeBlock(s) {
  const seen = new Set();
  for (const ch of s) {
    const cp = ch.codePointAt(0);
    const block = LOOKALIKE_BLOCKS.find(([, ranges]) => ranges.some(([lo, hi]) => lo <= cp && cp <= hi));
    if (block) seen.add(block[0]);
  }
  return seen.size <= 1;
}

// Order matches the server's "failed" list and the checklist on screen.
export const PASSWORD_RULES = ['length', 'letter', 'number'];

const codePoints = (s) => [...s].length; // Python's len(); '.length' counts UTF-16 units

function nfkc(s) {
  try { return s.normalize('NFKC'); } catch { return s; }
}

export const normalizeUsername = (s) => nfkc(String(s ?? '')).trim();
export const normalizeEmail = (s) => String(s ?? '').trim();

export function validUsername(s) {
  const u = normalizeUsername(s);
  if (BLANK_RE.test(u) || !oneLookalikeBlock(u)) return false;
  if (USERNAME_RE) return USERNAME_RE.test(u);
  return codePoints(u) >= 3 && codePoints(u) <= 30 && !/[\s@]/.test(u);
}

export function validEmail(s) {
  const e = normalizeEmail(s);
  return codePoints(e) <= 254 && EMAIL_RE.test(e) && !CONTROL_RE.test(e) && !BLANK_RE.test(e);
}

const hasChar = (pw, re, fallback) => (re ? re.test(pw) : [...pw].some(fallback));

// Returns the rules `password` breaks, as the server's codes ([] = acceptable):
// 8-128 characters with at least one letter and one digit.
export function passwordFailures(password) {
  const pw = String(password ?? '');
  const failed = [];
  const n = codePoints(pw);
  if (n < 8 || n > 128) failed.push('length');
  if (!hasChar(pw, LETTER_RE, (c) => c.toLowerCase() !== c.toUpperCase())) failed.push('letter');
  if (!hasChar(pw, DIGIT_RE, (c) => c >= '0' && c <= '9')) failed.push('number');
  return failed;
}

// Hint for iOS's strong-password generator so its suggestions pass the rules above.
export const PASSWORD_RULES_IOS = 'minlength: 8; maxlength: 128; required: lower, upper; required: digit;';
