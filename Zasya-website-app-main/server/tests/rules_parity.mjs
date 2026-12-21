// Helper for test_rules_parity.py: runs the website's (web/auth-rules.js) and the app's
// (mobile/src/validation.js) account input rules and prints what they say, as JSON.
//
// stdin: {"cases": [{"kind": "username" | "email" | "password", "value", "username", "email"}]}
// stdout: {"unicode", "cases": [{"web", "mobile"}], "scan": {"assigned": ranges, <predicate>: {"web", "mobile"}}}
// The scan tries every assigned code point (no private use, no surrogates) in the few places a
// single character decides the answer; ranges are [first, last] pairs of code points.
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const root = new URL('../../', import.meta.url);
const source = (path) => readFileSync(new URL(path, root), 'utf8');

const sandbox = { window: {} };
vm.runInNewContext(source('web/auth-rules.js'), sandbox);
const W = sandbox.window.ZasyaAuth;
const M = await import('data:text/javascript;base64,' + Buffer.from(source('mobile/src/validation.js')).toString('base64'));

const sides = {
  web: {
    username: (v) => W.validUsername(v),
    email: (v) => W.validEmail(v),
    password: (v) => [...W.passwordFailures(v)],
  },
  mobile: {
    username: (v) => M.validUsername(v),
    email: (v) => M.validEmail(v),
    password: (v) => M.passwordFailures(v),
  },
};

// predicate name -> (rules, character) -> true / false. Mirrored in test_rules_parity.py.
const PREDICATES = {
  username_first: (r, c) => r.username(c + 'ab'),
  username_inner: (r, c) => r.username('ab' + c + 'c'),
  email_inner: (r, c) => r.email('a' + c + 'b@example.mn'),
  email_edge: (r, c) => r.email(c + 'ab@example.mn'),
  letter: (r, c) => !r.password('1234567' + c).includes('letter'),
  number: (r, c) => !r.password('abcdefg' + c).includes('number'),
};

function ranges(codePoints) {
  const out = [];
  for (const cp of codePoints) {
    const last = out[out.length - 1];
    if (last && last[1] === cp - 1) last[1] = cp;
    else out.push([cp, cp]);
  }
  return out;
}

const input = JSON.parse(readFileSync(0, 'utf8'));
const cases = input.cases.map((k) => Object.fromEntries(Object.entries(sides).map(([name, r]) =>
  [name, r[k.kind](k.value, k.username ?? '', k.email ?? '')])));

const UNASSIGNED = /[\p{Cn}\p{Co}\p{Cs}]/u;
const assigned = [];
for (let cp = 0; cp <= 0x10ffff; cp++) {
  if (!UNASSIGNED.test(String.fromCodePoint(cp))) assigned.push(cp);
}
// Each character's general category, so the test can leave out the few that a newer Unicode
// version moved to another category (e.g. U+0295 from Ll to Lo in Unicode 17).
const CATEGORIES = ['Lu', 'Ll', 'Lt', 'Lm', 'Lo', 'Mn', 'Mc', 'Me', 'Nd', 'Nl', 'No', 'Pc', 'Pd', 'Ps', 'Pe',
  'Pi', 'Pf', 'Po', 'Sm', 'Sc', 'Sk', 'So', 'Zs', 'Zl', 'Zp', 'Cc', 'Cf'];
const CATEGORY_RE = new RegExp(CATEGORIES.map((c) => `(\\p{${c}})`).join('|'), 'u');
const byCategory = Object.fromEntries(CATEGORIES.map((c) => [c, []]));
for (const cp of assigned) {
  const m = CATEGORY_RE.exec(String.fromCodePoint(cp));
  byCategory[CATEGORIES[m.findIndex((g, i) => i > 0 && g !== undefined) - 1]].push(cp);
}
const scan = { assigned: ranges(assigned), category: {} };
for (const c of CATEGORIES) scan.category[c] = ranges(byCategory[c]);
for (const [pred, fn] of Object.entries(PREDICATES)) {
  scan[pred] = {};
  for (const [name, r] of Object.entries(sides)) {
    scan[pred][name] = ranges(assigned.filter((cp) => fn(r, String.fromCodePoint(cp))));
  }
}
process.stdout.write(JSON.stringify({ unicode: process.versions.unicode, cases, scan }));
