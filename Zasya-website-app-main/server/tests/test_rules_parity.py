"""The username, email and password rules must give the same answer in the server
(server/auth.py), the website (web/auth-rules.js) and the app (mobile/src/validation.js).
This runs both JavaScript copies with Node (tests/rules_parity.mjs) on the same inputs as the
server and compares: a list of tricky cases, and every assigned Unicode character in the places
where one character decides the answer.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_rules_parity.py -v

Standard library only. Skipped when Node.js isn't installed (ZASYA_NODE may point to node.exe).
Characters that one side's Unicode version doesn't know yet, or files under another general
category, are left out of the comparison.
"""

import json
import os
import shutil
import subprocess
import sys
import unicodedata
import unittest

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPER = os.path.join(SERVER_DIR, "tests", "rules_parity.mjs")
sys.path.insert(0, SERVER_DIR)

import auth  # noqa: E402

BOM, FS, NEL, NBSP, IDEO_SPACE = chr(0xFEFF), chr(0x1C), chr(0x85), chr(0xA0), chr(0x3000)
EMOJI = chr(0x1F642)
# 253 code points but 313 UTF-16 units: length counts code points everywhere
LONG_ASTRAL = EMOJI * 60 + "@" + "a" * 63 + "." + "b" * 63 + "." + "c" * 61 + ".mn"


def case(kind, value, username="", email=""):
    return {"kind": kind, "value": value, "username": username, "email": email}


USERNAMES = (
    "Bat", "  Bat  ", BOM + "Bat", "Bat" + BOM, FS + "Bat", NEL + "Bat", NBSP + "Bat", IDEO_SPACE + "Bat",
    "Ｂａｔ", "Бат_эрдэнэ", "Tuya.99", "1user", "٣ab", "Ⅻab", "ⓐbc", "ﬁx", "a" + chr(0x301) + "bc",
    "ab", "a" * 30, "a" * 31, "Ө" * 30, "_bat", ".bat", "bat name", "bat@x", "bat" + chr(0x200B),
    "bat" + EMOJI, "<script>", "<b>x</b>", "x' OR '1'='1", "a'; DROP TABLE users;--", "bat" + chr(0), "",
    # invisible (Hangul fillers, also after NFKC) and Latin / Greek / Cyrillic look-alikes mixed
    chr(0x3164) * 3, "admin" + chr(0x3164), chr(0x115F) + "ab", "ab" + chr(0xFFA0) + "c", chr(0x430) + "dmin",
    "Bat_Бат", "Батаа99", "ab" + chr(0x3B1), chr(0x3B1) * 3 + "1", "Ｂａｔ" + chr(0x430), "𝐀dmin", "Ꭺdmin",
)
EMAILS = (
    "bat@example.mn", "  bat@example.mn ", BOM + "bat@example.mn", "bat@example.mn" + BOM,
    "a" + BOM + "b@example.mn", FS + "bat@example.mn", "a" + NEL + "b@x.mn", "a" + IDEO_SPACE + "b@x.mn",
    NBSP + "bat@example.mn", LONG_ASTRAL, "x" * 64 + "@x.mn", "x" * 65 + "@x.mn", "x@" + "a" * 250 + ".mn",
    "Бат@example.mn", EMOJI + "@x.mn", "o'hara--@example.mn", '"<script>alert(1)</script>"@evil.mn',
    "<img src=x onerror=alert(1)>@x.mn", "bat@ex_ample.mn", "bat@x.m", "a@b@c.mn", "bat@x.mn" + chr(0xB) + ".mn",
    chr(0xD800) + "@x.mn", "b" + chr(0) + "at@x.mn", "b" + chr(0x7F) + "at@x.mn", "bat", "",
    # list syntax, quotes, dots and invisible characters before the @
    "x<y>z@example.com", "root,victim2@example.com", "(c)ceo,a@example.com", "a;b@x.mn", 'a"b"@x.mn',
    '"a b"@x.mn', "a:b@x.mn", "a[b]@x.mn", "a\\b@x.mn", "a..b@x.mn", ".ab@x.mn", "ab.@x.mn", "a.b.c@x.mn",
    "vic" + chr(0x200B) + "tim@x.mn", chr(0x202E) + "moc.elgoog@evil.com", "a" + chr(0x3164) + "b@x.mn",
    "a" + chr(0xFF20) + "b.mn", "!#$%&'*+/=?^_`{|}~-@x.mn", "o.hara+zasya@x.mn",
)
PASSWORDS = (
    "Aa1!aaaa", "Ⓐbcdefg1!", "Ⅻbcdefg1!", "ABCDEFGª1!", "ABCDEFGʰ1!", "Abcdefg1" + FS, "Abcdefg1" + BOM,
    "Abcdefg1" + NEL, "Abcdefg1" + IDEO_SPACE, "Засъя-2026", "засъя2026", "ногоон байшин", "ногоон байшин 7",
    "Aaaaaaa!٣", "Aaaaaaa!²", "Aaaaaaa1" + EMOJI, "Aa1!" + EMOJI * 4, "Aa1!" + "a" * 124, "Aa1!" + "a" * 125,
    "Aa1!" + EMOJI * 125, "", "password1", "12345678", "abcdefgh", "1234-5678!", "Ⓐ1234567", "ⓐ12345678",
    "ab1", "a" + "1" * 127, "a" + "1" * 128, EMOJI * 8, "٣٣٣٣٣٣٣٣", "a٣٣٣٣٣٣٣", "１２３４５６７８ａ",
)
CASES = ([case("username", v) for v in USERNAMES] + [case("email", v) for v in EMAILS]
         + [case("password", p) for p in PASSWORDS])

# The same predicates as PREDICATES in rules_parity.mjs.
PREDICATES = {
    "username_first": lambda c: auth.clean_username(c + "ab") is not None,
    "username_inner": lambda c: auth.clean_username("ab" + c + "c") is not None,
    "email_inner": lambda c: auth.clean_email("a" + c + "b@example.mn") is not None,
    "email_edge": lambda c: auth.clean_email(c + "ab@example.mn") is not None,
    "letter": lambda c: "letter" not in auth.password_problems("1234567" + c),
    "number": lambda c: "number" not in auth.password_problems("abcdefg" + c),
}


def server_answer(k):
    if k["kind"] == "username":
        return auth.clean_username(k["value"]) is not None
    if k["kind"] == "email":
        return auth.clean_email(k["value"]) is not None
    return auth.password_problems(k["value"])


def find_node():
    for candidate in (os.environ.get("ZASYA_NODE"), shutil.which("node"),
                      os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "nodejs", "node.exe")):
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def expand(ranges):
    return {cp for first, last in ranges for cp in range(first, last + 1)}


def describe(cps):
    return ", ".join(f"U+{cp:04X} {unicodedata.name(chr(cp), '?')}" for cp in sorted(cps)[:8])


class RulesParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = find_node()
        if node is None:
            raise unittest.SkipTest("Node.js not found (set ZASYA_NODE to node.exe)")
        run = subprocess.run([node, HELPER], input=json.dumps({"cases": CASES}), capture_output=True,
                             text=True, encoding="utf-8", timeout=600)
        if run.returncode != 0:
            raise AssertionError(f"rules_parity.mjs failed:\n{run.stderr}")
        cls.out = json.loads(run.stdout)

    def test_tricky_cases(self):
        self.assertEqual(len(self.out["cases"]), len(CASES))
        for k, answers in zip(CASES, self.out["cases"]):
            expected = server_answer(k)
            for side in ("web", "mobile"):
                self.assertEqual(answers[side], expected, f"{side} disagrees with the server on {k!r}")

    def test_every_character(self):
        known_here = {cp for cp in range(0x110000) if unicodedata.category(chr(cp)) not in ("Cn", "Co", "Cs")}
        both = known_here & expand(self.out["scan"]["assigned"])
        node_category = {cp: cat for cat, ranges in self.out["scan"]["category"].items() for cp in expand(ranges)}
        moved = {cp for cp in both if node_category.get(cp) != unicodedata.category(chr(cp))}
        if self.out["unicode"] == unicodedata.unidata_version:
            self.assertFalse(moved, describe(moved))
        self.assertLess(len(moved), 100)  # a handful between Unicode versions, not a broken helper
        both -= moved
        self.assertGreater(len(both), 140_000)
        for name, predicate in PREDICATES.items():
            server_says = {cp for cp in both if predicate(chr(cp))}
            for side in ("web", "mobile"):
                client_says = expand(self.out["scan"][name][side]) & both
                self.assertFalse(server_says - client_says,
                                 f"{name}: server yes, {side} no: {describe(server_says - client_says)}")
                self.assertFalse(client_says - server_says,
                                 f"{name}: {side} yes, server no: {describe(client_says - server_says)}")

    def test_js_space_is_javascripts_whitespace(self):
        """auth.JS_SPACE lists JavaScript's \\s: the Zs spaces plus tab, line breaks and U+FEFF."""
        zs = {chr(cp) for cp in range(0x110000) if unicodedata.category(chr(cp)) == "Zs"}
        self.assertEqual(set(auth.JS_SPACE), zs | set("\t\n\v\f\r") | {chr(0x2028), chr(0x2029), BOM})
        self.assertEqual(len(auth.JS_SPACE), len(set(auth.JS_SPACE)))


if __name__ == "__main__":
    unittest.main()
