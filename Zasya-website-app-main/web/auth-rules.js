// Account input rules for the website (index.html, admin.html, account.html). The same rules run on the
// server (server/auth.py) and in the app (mobile/src): if you change one, change all three
// (server/tests/test_rules_parity.py checks that they agree).
// The server always checks again: these only give quick feedback before anything is sent.
window.ZasyaAuth = (() => {
  'use strict';

  const USERNAME_RE = /^[\p{L}\p{N}][\p{L}\p{N}._-]{2,29}$/u;
  // Before the @: a "dot-atom" of letters, numbers and these characters (no quotes, spaces,
  // commas, <> or (): mail software would read those as other recipients), at most 64.
  const ATEXT = "[\\p{L}\\p{N}!#$%&'*+/=?^_`{|}~-]";
  const EMAIL_RE = new RegExp(`^(?=[^@]{1,64}@)${ATEXT}+(?:\\.${ATEXT}+)*@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\\.)+[A-Za-z]{2,63}$`, 'u');
  const CONTROL_RE = /[\p{Cc}\p{Cs}]/u; // control characters, lone surrogates (as the server)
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
  // Order matches the server's "failed" list for {"error": "weak_password"}.
  const PASSWORD_RULES = ['length', 'letter', 'number'];

  const normUsername = (s) => String(s ?? '').normalize('NFKC').trim();
  const normEmail = (s) => String(s ?? '').trim();

  function oneLookalikeBlock(s) {
    const seen = new Set();
    for (const ch of s) {
      const cp = ch.codePointAt(0);
      const block = LOOKALIKE_BLOCKS.find(([, ranges]) => ranges.some(([lo, hi]) => lo <= cp && cp <= hi));
      if (block) seen.add(block[0]);
    }
    return seen.size <= 1;
  }

  function validUsername(s) {
    const u = normUsername(s);
    return USERNAME_RE.test(u) && !BLANK_RE.test(u) && oneLookalikeBlock(u);
  }
  function validEmail(s) {
    const v = normEmail(s);
    return [...v].length <= 254 && !CONTROL_RE.test(v) && !BLANK_RE.test(v) && EMAIL_RE.test(v); // code points, as the server
  }

  // Which password rules `pw` breaks, as server codes: 8-128 characters, a letter, a digit.
  function passwordFailures(pw) {
    const s = String(pw ?? '');
    const n = [...s].length; // code points, like Python's len()
    const failed = [];
    if (n < 8 || n > 128) failed.push('length');
    if (!/\p{L}/u.test(s)) failed.push('letter');
    if (!/\p{Nd}/u.test(s)) failed.push('number');
    return failed;
  }

  return Object.freeze({ PASSWORD_RULES, normUsername, normEmail, validUsername, validEmail, passwordFailures });
})();
