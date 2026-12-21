"""Tests for user accounts: input rules, password hashing, registration and email
confirmation, sign-in (app token and moderator-page cookie), the login lockout and per-network
limits, sessions with their scopes and expiry, CSRF, password reset and change, who may upload and
moderate, banning, security headers, the moderator command line and the mailer. Likes: test_likes.py.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_auth.py -v

Standard library only (no OpenCV, no anthropic): accounts must work on a bare Python, so this
file also runs with a plain python.exe. No email is sent: a fake mailer captures it. All data
goes to a temp directory; the real config.env is never read.
"""

import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import smtplib
import socket
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from urllib.parse import quote
from unittest import mock

TMP = tempfile.mkdtemp(prefix="zasya-auth-test-")
SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(os.path.dirname(SERVER_DIR), "web")

# Settings must be in place before server.py is imported (it reads some at import time).
os.environ["ZASYA_DATA"] = os.path.join(TMP, "data")
os.environ["ZASYA_CONFIG"] = os.path.join(TMP, "no-config.env")  # never load the real config.env
for _key in ("ANTHROPIC_API_KEY", "ZASYA_AI_CHECK", "ZASYA_ADMIN_TOKEN", "ZASYA_PUBLIC_URL", "ZASYA_COOKIE_SECURE",
             "ZASYA_TRUSTED_PROXIES", "ZASYA_SMTP_HOST", "ZASYA_SMTP_PORT", "ZASYA_SMTP_USER",
             "ZASYA_SMTP_PASSWORD", "ZASYA_SMTP_FROM", "ZASYA_SMTP_SECURITY", "ZASYA_CONTACT_EMAIL",
             "ZASYA_TILE_URL", "ZASYA_TILE_ATTRIBUTION", "ZASYA_RESEND_API_KEY", "ZASYA_RESEND_FROM",
             "ZASYA_CLIENT_IP_HEADER", "ZASYA_REQUIRE_VOLUME", "ZASYA_AI_FIX_AUTO", "ZASYA_APP_STORE_URL",
             "ZASYA_PLAY_STORE_URL"):
    os.environ.pop(_key, None)
sys.path.insert(0, SERVER_DIR)

import auth  # noqa: E402
import mailer  # noqa: E402
import seed  # noqa: E402
import server  # noqa: E402

PW = "Zasya-Test-2026!"
PW2 = "Шинэ-Нууц-Үг-7"   # Cyrillic upper and lower case
PUBLIC = "https://zasya.example"
UB = (47.9185, 106.9170)
PHOTO = seed.png("pothole", 1)  # a small generated PNG (no image libraries needed)
LINK_RE = re.compile(r"/account\.html#(verify|reset)=([A-Za-z0-9_-]+)")
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/18.1 Mobile/15E148 Safari/604.1")


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


# ---------------------------------------------------------------- fixtures

class TestServer:
    """server.Handler on an ephemeral port."""

    def __init__(self):
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]
        self.seen = []  # (status, headers, raw body) of every response, for the secrets test

    def request(self, method, path, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
        res = conn.getresponse()
        payload = res.read()
        conn.close()
        self.seen.append((res.status, res.getheaders(), payload))
        ctype = res.getheader("Content-Type") or ""
        return res.status, (json.loads(payload) if ctype.startswith("application/json") and payload else payload), res

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Clock:
    """Stands in for auth.utcnow: time only moves when a test says so."""

    def __init__(self):
        self.now = auth.utcnow()

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


def use_data_dir(path):
    server.DATA_DIR = path
    server.UPLOAD_DIR = os.path.join(path, "uploads")
    server.DB_PATH = os.path.join(path, "zasya.db")
    server.init_db()


def report_body(device="device-0001", **extra):
    import base64
    return {"photo": base64.b64encode(PHOTO).decode(), "lat": UB[0], "lng": UB[1], "accuracy": 5,
            "description": "Том нүх", "tags": ["pothole"], "device_id": device, **extra}


def fix_body(device="fixer-0001", **extra):
    """POST /api/issues/{id}/fix: a photo "taken" right at UB (the issues of report_body() are there)."""
    import base64
    return {"photo": base64.b64encode(PHOTO).decode(), "lat": UB[0], "lng": UB[1], "accuracy": 6,
            "device_id": device, **extra}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def cookie_parts(set_cookie):
    """'a=b; HttpOnly; Max-Age=5' -> ('a', 'b', {'httponly': True, 'max-age': '5'})."""
    first, *attrs = [p.strip() for p in set_cookie.split(";")]
    name, _, value = first.partition("=")
    flags = {}
    for a in attrs:
        k, sep, v = a.partition("=")
        flags[k.lower()] = v if sep else True
    return name, value, flags


class AuthCase(unittest.TestCase):
    http = None

    @classmethod
    def setUpClass(cls):
        cls.http = TestServer()

    @classmethod
    def tearDownClass(cls):
        cls.http.close()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        use_data_dir(self.dir)
        for limit in server.RATE_LIMITS:
            limit.hits.clear()
        # The test client plays a reverse proxy: X-Forwarded-For stands for other client networks.
        server.TRUSTED_PROXIES = server.parse_networks("127.0.0.1")
        self.addCleanup(setattr, server, "TRUSTED_PROXIES", [])
        self.clock = Clock()
        self.mails = []
        self.log = []
        for patcher in (
            mock.patch.object(auth, "PBKDF2_ITERATIONS", 1000),  # the real 600,000: see HashTests
            mock.patch.object(auth, "utcnow", self.clock),
            mock.patch.object(mailer, "deliver", lambda to, subject, body: self.mails.append((to, subject, body))),
            mock.patch.object(server.Handler, "log_message", lambda h, fmt, *a: self.log.append(fmt % a)),
            mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": PUBLIC}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.http.seen.clear()

    # -- requests
    def post(self, path, body=None, headers=None, ip=None, **kw):
        headers = {**(headers or {}), **({"X-Forwarded-For": ip} if ip else {})}
        out = self.http.request("POST", path, {} if body is None else body, headers, **kw)
        server.wait_background()  # emails are sent in the background
        return out

    def get(self, path, headers=None):
        return self.http.request("GET", path, headers=headers)

    def rows(self, sql, *args):
        with server.db() as conn:
            return conn.execute(sql, args).fetchall()

    def user(self, username):
        with server.db() as conn:
            return auth.find_by_username(conn, username)

    # -- accounts
    def register(self, username="Bat", email="bat@example.mn", password=PW, **extra):
        """A sign-up that agrees to the terms (accept_terms=False / None to test without)."""
        body = {"username": username, "email": email, "password": password, "accept_terms": True, **extra}
        return self.post("/api/auth/register", {k: v for k, v in body.items() if v is not None})

    def link(self, kind, to=None):
        """The token of the newest emailed link of `kind` ('verify' / 'reset')."""
        for mail_to, _, body in reversed(self.mails):
            m = LINK_RE.search(body)
            if m and m.group(1) == kind and (to is None or mail_to == to):
                return m.group(2)
        self.fail(f"no {kind} link in {self.mails}")

    def verify(self, token, ip=None):
        return self.post("/api/auth/verify-email", {"token": token}, ip=ip)

    def signup(self, username="Bat", email="bat@example.mn", password=PW, verify=True):
        status, body, _ = self.register(username, email, password)
        self.assertEqual(status, 201, body)
        if verify:
            self.assertEqual(self.verify(self.link("verify", email))[0], 200)
        return self.user(username)["id"]

    def login(self, identifier="Bat", password=PW, client="app", ip=None, headers=None):
        return self.post("/api/auth/login", {"identifier": identifier, "password": password, "client": client},
                         headers=headers, ip=ip)

    def app_token(self, identifier="Bat", password=PW):
        status, body, _ = self.login(identifier, password)
        self.assertEqual(status, 200, body)
        return body["token"]

    def web_session(self, identifier="Bat", password=PW, headers=None):
        """-> (Cookie header value, csrf token)."""
        status, body, res = self.login(identifier, password, client="web", headers=headers)
        self.assertEqual(status, 200, body)
        name, value, _ = cookie_parts(res.getheader("Set-Cookie"))
        return f"{name}={value}", body["csrf_token"]

    def moderator(self, username="Moder", email="moder@example.mn"):
        """A moderator signed in on the moderator page: headers for GETs and POSTs (cookie and
        CSRF token). Moderator powers come only with that session, never with an app token."""
        self.signup(username, email)
        with server.db() as conn:
            conn.execute("UPDATE users SET role = 'moderator' WHERE username = ?", (username,))
        cookie, csrf = self.web_session(username)
        return {"Cookie": cookie, "X-CSRF-Token": csrf}

    def upload(self, token=None, headers=None, **kw):
        return self.post("/api/reports", report_body(**kw), {**(bearer(token) if token else {}), **(headers or {})})


# ---------------------------------------------------------------- rules (no server)

class HashTests(unittest.TestCase):
    def test_format_and_verify(self):
        self.assertEqual(auth.PBKDF2_ITERATIONS, 600_000)
        stored = auth.hash_password(PW)
        algorithm, iterations, salt, key = stored.split("$")
        self.assertEqual((algorithm, iterations), ("pbkdf2_sha256", "600000"))
        import base64
        self.assertEqual((len(base64.b64decode(salt)), len(base64.b64decode(key))), (16, 32))
        self.assertEqual(base64.b64decode(key),
                         hashlib.pbkdf2_hmac("sha256", PW.encode(), base64.b64decode(salt), 600_000, 32))
        self.assertNotIn(PW, stored)
        self.assertTrue(auth.verify_password(PW, stored))
        self.assertFalse(auth.verify_password(PW.lower(), stored))
        self.assertFalse(auth.verify_password(PW + " ", stored))
        self.assertNotEqual(auth.hash_password(PW, iterations=1000), auth.hash_password(PW, iterations=1000))  # salted
        self.assertFalse(auth.needs_rehash(stored))

    def test_rehash_and_damaged_hashes(self):
        old = auth.hash_password(PW, iterations=1000)
        self.assertTrue(auth.needs_rehash(old))
        self.assertTrue(auth.verify_password(PW, old))
        with mock.patch.object(auth, "PBKDF2_ITERATIONS", 1000):
            self.assertFalse(auth.needs_rehash(old))
            for damaged in ("", "plain-text-password", "md5$1000$AAAA$AAAA", "pbkdf2_sha256$abc$AAAA$AAAA",
                            "pbkdf2_sha256$99999999999$AAAA$AAAA", "pbkdf2_sha256$1000$!!$AAAA", None):
                self.assertFalse(auth.verify_password(PW, damaged), damaged)
                self.assertTrue(auth.needs_rehash(damaged))
        self.assertFalse(auth.verify_password(None, old))
        self.assertFalse(auth.verify_password("\ud800 lone surrogate", old))  # from JSON: no crash

    def test_unknown_user_costs_the_same_hash(self):
        calls = []
        real = hashlib.pbkdf2_hmac

        def spy(name, password, salt, iterations, dklen=None):
            calls.append((name, iterations, dklen))
            return real(name, password, salt, iterations, dklen)

        with mock.patch.object(auth.hashlib, "pbkdf2_hmac", spy):
            self.assertFalse(auth.dummy_verify("guess"))
            auth.verify_password("guess", auth.hash_password(PW))
        self.assertEqual(calls, [("sha256", 600_000, 32)] * 3)  # dummy check, hash, real check

    def test_compare_is_constant_time(self):
        stored = auth.hash_password(PW, iterations=1000)
        with mock.patch.object(auth.hmac, "compare_digest", wraps=auth.hmac.compare_digest) as cmp:
            auth.verify_password(PW, stored)
        self.assertEqual(cmp.call_count, 1)


class RuleTests(unittest.TestCase):
    def test_password_rules(self):
        p = auth.password_problems
        # 8+ characters with a letter (any alphabet) and a digit; nothing else needed
        for good in ("Aa1!aaaa", "password1", "12345678a", "bat12345", "ногоон байшин 7", "Засъя2026",
                     "abcdefg1", "Bat-Erdene1!", "Ⅻbcdefg1", "aaaaaaa!٣", "a" + "1" * 127):
            self.assertEqual(p(good), [], good)
        self.assertEqual(p(""), ["length", "letter", "number"])
        self.assertEqual(p(None), ["length", "letter", "number"])
        self.assertEqual(p("ab1"), ["length"])
        self.assertEqual(p("a" + "1" * 128), ["length"])       # 129
        self.assertEqual(p("abcdefgh"), ["number"])
        self.assertEqual(p("ногоон байшин"), ["number"])
        self.assertEqual(p("12345678"), ["letter"])
        self.assertEqual(p("1234-5678!"), ["letter"])
        self.assertEqual(p("aaaaaaa²"), ["number"])            # superscript two: a number, not a digit
        self.assertEqual(p("Ⓐ1234567"), ["letter"])            # a circled letter is a symbol (So), as in JS
        self.assertEqual(p("short"), ["length", "number"])

    def test_username_rules(self):
        c = auth.clean_username
        for good in ("Bat", "бат_эрдэнэ", "Tuya.99", "1user", "ab-c", "Ө" * 30, "Батаа", "Батаа_99", "αβγ", "Bat.Ölzii"):
            self.assertEqual(c(good), good)
        self.assertEqual(c("  Bat  "), "Bat")
        self.assertEqual(c("Ｂａｔ"), "Bat")  # NFKC: full-width letters
        self.assertEqual(c(chr(0xFEFF) + "Bat" + chr(0x3000)), "Bat")  # trimmed like JS trim()
        self.assertIsNone(c(chr(0x1C) + "Bat"))                         # ...which keeps U+001C
        self.assertIsNone(c(chr(0x85) + "Bat"))
        for bad in ("ab", "a" * 31, "_bat", ".bat", "-bat", "bat!", "bat name", "bat@x", "<script>", "<b>x</b>",
                    "a'; DROP TABLE users;--", "x' OR '1'='1", "bat\x00", "bat​", "", None, 123, ["bat"]):
            self.assertIsNone(c(bad), bad)
        self.assertEqual(auth.username_key("БАТ"), auth.username_key("бат"))
        self.assertEqual(auth.username_key("Ｂａｔ"), "bat")
        # Nothing invisible, no Latin / Greek / Cyrillic look-alikes mixed ('аdmin' with a Cyrillic а)
        for bad in (chr(0x3164) * 3, "admin" + chr(0x3164), chr(0xFFA0) + "bat", "ba" + chr(0x115F) + "t",
                    chr(0x430) + "dmin", "Bat_Бат", "p" + chr(0x3BF) + "st", "Ｂａｔ" + chr(0x430)):
            self.assertIsNone(c(bad), repr(bad))

    def test_email_rules(self):
        c = auth.clean_email
        self.assertEqual(c("bat@example.mn"), "bat@example.mn")
        self.assertEqual(c("  Bat.Erdene+zasya@Mail.Example.com "), "Bat.Erdene+zasya@Mail.Example.com")
        self.assertEqual(auth.email_key("Bat.Erdene@Mail.Example.COM"), "bat.erdene@mail.example.com")
        self.assertEqual(c("o'hara--@example.mn"), "o'hara--@example.mn")  # legal; stored with parameters
        self.assertEqual(c("!#$%&'*+/=?^_`{|}~-@example.mn"), "!#$%&'*+/=?^_`{|}~-@example.mn")
        self.assertEqual(c("бат.эрдэнэ@example.mn"), "бат.эрдэнэ@example.mn")  # letters of any script
        self.assertEqual(c(chr(0xFEFF) + "bat@example.mn" + chr(0xFEFF)), "bat@example.mn")  # JS trim()
        self.assertIsNone(c("a" + chr(0xFEFF) + "b@example.mn"))  # JS \s: no U+FEFF inside
        self.assertIsNone(c(chr(0x1C) + "bat@example.mn"))
        for bad in ("bat", "bat@", "@example.mn", "bat@example", "bat@-x.mn", "bat@x.m", "a b@x.mn",
                    "bat@ex_ample.mn", "b\x00at@x.mn", "b\x7fat@x.mn", "bat@x.mn\x0b.mn", "a@b@c.mn",
                    "x" * 65 + "@x.mn", "x@" + "a" * 250 + ".mn", "<img src=x onerror=alert(1)>@x.mn",
                    "\ud800@x.mn", None, 7,
                    # what mail software reads as other recipients than the stored address
                    '"<script>alert(1)</script>"@evil.mn', "x<y>z@example.com", "root,victim2@example.com",
                    "(c)ceo,a@example.com", "a;b@x.mn", "a:b@x.mn", '"a b"@x.mn', "a\\b@x.mn", "a[b]@x.mn",
                    # dots only between characters; nothing invisible or look-alike
                    "a..b@x.mn", ".ab@x.mn", "ab.@x.mn", "vic​tim@example.com", "‮moc.elgoog@evil.com",
                    "a" + chr(0x3164) + "b@x.mn", "victim" + chr(0xFF20) + "evil.com"):
            self.assertIsNone(c(bad), bad)


# ---------------------------------------------------------------- registration and email confirmation

class RegisterTests(AuthCase):
    def test_register_confirm_and_report(self):
        status, body, res = self.register()
        self.assertEqual((status, body), (201, {"ok": True, "message": "Check your email"}))
        (to, subject, text), = self.mails
        self.assertEqual(to, "bat@example.mn")
        self.assertIn("Confirm your email", subject)
        self.assertLess(text.index("баталгаажуулах"), text.index("confirm your email address"))  # Mongolian first
        self.assertRegex(text, r"https://zasya\.example/account\.html#verify=[A-Za-z0-9_-]{43}")
        user = self.user("Bat")
        self.assertEqual((user["role"], user["email_verified"], user["banned"]), ("user", 0, 0))
        self.assertTrue(user["password_hash"].startswith("pbkdf2_sha256$"))
        self.assertTrue(auth.verify_password(PW, user["password_hash"]))

        token = self.app_token()  # unconfirmed accounts can sign in...
        me = self.get("/api/auth/me", bearer(token))[1]
        self.assertEqual(set(me), {"user"})
        self.assertEqual(set(me["user"]), {"id", "username", "email", "email_verified", "role", "banned", "created_at",
                                           "terms_accepted", "blocked_count", "has_password", "google", "notices"})
        self.assertFalse(me["user"]["email_verified"])
        self.assertEqual((me["user"]["terms_accepted"], me["user"]["blocked_count"]), (True, 0))
        status, body, _ = self.upload(token)  # ...but can't report yet
        self.assertEqual((status, body["error"]), (403, "email_not_verified"))

        self.assertEqual(self.verify(self.link("verify"))[1], {"ok": True})
        self.assertTrue(self.get("/api/auth/me", bearer(token))[1]["user"]["email_verified"])
        status, body, _ = self.upload(token)
        self.assertEqual(status, 201, body)
        self.assertEqual(self.rows("SELECT user_id FROM reports")[0][0], user["id"])

    def test_existing_email_gets_the_same_answer(self):
        self.signup()
        self.mails.clear()
        status, body, _ = self.register("Other", "BAT@Example.MN", "Different-Pass-9")
        self.assertEqual((status, body), (201, {"ok": True, "message": "Check your email"}))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 1)  # no second account
        (to, subject, text), = self.mails  # the owner is told instead
        self.assertEqual(to, "bat@example.mn")
        self.assertIn("Sign-up attempt", subject)
        self.assertIn(f"{PUBLIC}/account.html\n", text)
        self.assertIsNone(LINK_RE.search(text))  # no token in it
        # ...at most once a day, however often someone tries
        for n in range(3):
            self.assertEqual(self.register(f"Other{n}", "bat@example.mn", "Different-Pass-9")[0], 201)
        self.assertEqual(len(self.mails), 1)
        # ...and the username is reserved as a new sign-up's would be
        self.assertEqual(self.register("Other", "other@example.mn")[1]["error"], "username_taken")

    def test_existing_and_new_email_look_the_same(self):
        """Signing up with an email that has an account and with one that hasn't: the same answer,
        and the username stays taken just as long, so a second sign-up with it can't tell them
        apart (known issue: formerly 'Other' stayed free only when the email already had an
        account). Checked right after, just before and just after auth.UNCONFIRMED_TTL."""
        self.signup("Owner", "owner@example.mn")
        answers = {}
        for probe, email in (("ProbeOld", "owner@example.mn"), ("ProbeNew", "fresh@example.mn")):
            answers[probe] = [self.register(probe, email)[:2]]
        self.assertEqual(answers["ProbeOld"], answers["ProbeNew"])
        self.assertEqual(answers["ProbeOld"][0], (201, {"ok": True, "message": "Check your email"}))

        def second_try(probe, n):
            status, body, _ = self.register(probe, f"x{n}-{probe.lower()}@example.mn")
            return status, body

        steps = ((None, 0), ({"days": 6, "hours": 23, "minutes": 59}, 1), ({"minutes": 1}, 2))
        for advance, n in steps:
            if advance:
                self.clock.advance(**advance)
            old, new = second_try("ProbeOld", n), second_try("ProbeNew", n)
            self.assertEqual(old, new, advance)
            if n < 2:
                self.assertEqual(old[0], 409, advance)
                self.assertEqual(old[1]["error"], "username_taken")
            else:
                self.assertEqual(old[0], 201)  # both released after 7 days (and taken again now)
        # After 7 days the reservation and the never-confirmed account were both cleared away,
        # so the second tries got the usernames.
        self.assertEqual(self.rows("SELECT COUNT(*) FROM username_reservations")[0][0], 0)
        self.assertEqual(self.user("ProbeOld")["email"], "x2-probeold@example.mn")
        self.assertEqual(self.user("ProbeNew")["email"], "x2-probenew@example.mn")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users WHERE email = 'fresh@example.mn'")[0][0], 0)

    def test_existing_email_path_does_the_same_work(self):
        """Both paths hash the password once, write the username down (as a reservation or as an
        account), clear expired links and start one background email job."""
        self.signup("Owner", "owner@example.mn")
        calls = {}
        real_later = server.later
        real_hash = auth.hash_password

        def count(name, fn):
            def wrapper(*args, **kwargs):
                calls[name] = calls.get(name, 0) + 1
                return fn(*args, **kwargs)
            return wrapper

        for probe, email in (("PathOld", "owner@example.mn"), ("PathNew", "fresh@example.mn")):
            calls.clear()
            with mock.patch.object(server, "later", count("later", real_later)), \
                    mock.patch.object(auth, "hash_password", count("hash", real_hash)):
                self.assertEqual(self.register(probe, email)[0], 201)
            self.assertEqual(calls, {"later": 1, "hash": 1}, probe)
        with server.db() as conn:
            self.assertTrue(auth.username_taken(conn, "pathold"))
            self.assertTrue(auth.username_taken(conn, "PATHNEW"))

    def test_username_taken(self):
        self.signup()
        for name in ("Bat", "BAT", "bat", "Ｂａｔ"):
            status, body, _ = self.register(name, f"x{len(name)}@example.mn")
            self.assertEqual((status, body["error"]), (409, "username_taken"), name)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 1)

    def test_privileged_fields_are_ignored(self):
        status, _, _ = self.register(role="moderator", email_verified=True, banned=1, id=99, created_at="2000",
                                     password_hash="x")
        self.assertEqual(status, 201)
        user = self.user("Bat")
        self.assertEqual((user["id"], user["role"], user["email_verified"], user["banned"]), (1, "user", 0, 0))

    def test_invalid_input(self):
        cases = [
            ({"username": "ab"}, "bad_username"), ({"username": None}, "bad_username"),
            ({"username": "<script>"}, "bad_username"), ({"email": "nope"}, "bad_email"),
            ({"email": "a b@x.mn"}, "bad_email"), ({"password": "short"}, "weak_password"),
        ]
        for change, code in cases:
            body = {"username": "Bat", "email": "bat@example.mn", "password": PW, **change}
            status, out, _ = self.post("/api/auth/register", body)
            self.assertEqual((status, out["error"]), (400, code), change)
        status, out, _ = self.register(password="abcdefgh")
        self.assertEqual((out["error"], out["failed"]), ("weak_password", ["number"]))
        status, out, _ = self.register(password="12345678")
        self.assertEqual(out["failed"], ["letter"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 0)
        self.assertEqual(self.mails, [])

    def test_injection_looking_input_is_harmless(self):
        for name in ("Robert'); DROP TABLE users;--", "x' OR '1'='1", "a\"b", "<img src=x>"):
            self.assertEqual(self.register(name, "r@example.mn")[1]["error"], "bad_username")
        # Legal but odd addresses are stored exactly as text (all SQL uses parameters)...
        for n, email in enumerate(("o'hara--@example.mn", "'-alert`1`-'&{x}@evil.mn")):
            self.signup(f"Odd{n}", email)
            status, me, res = self.get("/api/auth/me", bearer(self.app_token(email)))
            self.assertEqual(me["user"]["email"], email)
            # ...and only ever sent as JSON, which browsers won't run as a page
            self.assertTrue(res.getheader("Content-Type").startswith("application/json"))
            self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
        for ident in ("' OR 1=1 --", "admin'--", "x@x.mn' OR '1'='1"):
            self.assertEqual(self.login(ident, "' OR ''='")[1]["error"], "invalid_credentials")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 2)

    def test_register_limit_per_network(self):
        for n in range(10):
            self.assertEqual(self.post("/api/auth/register", {"username": f"user{n}", "email": f"u{n}@example.mn",
                                                              "password": PW, "accept_terms": True},
                                       ip="203.0.113.1")[0], 201)
        status, body, _ = self.post("/api/auth/register", {"username": "user10", "email": "u10@example.mn",
                                                           "password": PW, "accept_terms": True}, ip="203.0.113.1")
        self.assertEqual((status, body["error"]), (429, "rate_limited"))
        self.assertEqual(self.post("/api/auth/register", {"username": "user10", "email": "u10@example.mn",
                                                          "password": PW, "accept_terms": True},
                                   ip="203.0.113.2")[0], 201)


class UnconfirmedCleanupTests(AuthCase):
    """Accounts that never confirm their email are deleted after 7 days (auth.UNCONFIRMED_TTL),
    so nobody can hold usernames or email addresses by signing up without a working mailbox."""

    def make_keepers(self):
        """Accounts that must survive: confirmed, an unconfirmed moderator, an unconfirmed banned
        account, and an unconfirmed account that has a report."""
        self.signup("Kept", "kept@example.mn")
        for name in ("ModerX", "BannedX", "Reporter"):
            self.register(name, f"{name.lower()}@example.mn")
        with server.db() as conn:
            conn.execute("UPDATE users SET role = 'moderator' WHERE username = 'ModerX'")
            conn.execute("UPDATE users SET banned = 1 WHERE username = 'BannedX'")
            fields = server.validate_report(report_body(device="device-0009"))
            fields["user_id"] = self.user("Reporter")["id"]
            server.insert_report(conn, fields, "0" * 32 + ".png")

    def test_unconfirmed_accounts_go_after_7_days(self):
        self.register("Squat", "squat@example.mn")
        squat_id = self.user("Squat")["id"]
        token = self.app_token("Squat")                                           # a session,
        self.post("/api/auth/password-reset/request", {"email": "squat@example.mn"})  # a link,
        self.login("Squat", "Wrong-pass-1")                                       # a lockout count
        self.make_keepers()
        self.clock.advance(days=6, hours=23, minutes=59)
        self.assertEqual(self.register("SQUAT", "x@example.mn")[1]["error"], "username_taken")
        self.assertEqual(self.get("/api/auth/me", bearer(token))[0], 200)
        self.clock.advance(minutes=1)
        # 7 days: the next sign-up clears it away first, and the name and the email are free again
        self.assertEqual(self.register("SQUAT", "squat@example.mn")[0], 201)
        self.assertNotEqual(self.user("Squat")["id"], squat_id)
        self.assertEqual(self.get("/api/auth/me", bearer(token))[0], 401)
        for table, column in (("sessions", "user_id"), ("auth_tokens", "user_id")):
            self.assertEqual(self.rows(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", squat_id)[0][0], 0, table)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM login_failures WHERE key = ?", f"user:{squat_id}")[0][0], 0)
        names = {r[0] for r in self.rows("SELECT username FROM users")}
        self.assertEqual(names, {"SQUAT", "Kept", "ModerX", "BannedX", "Reporter"})

    def test_cleared_at_startup(self):
        self.register("Squat", "squat@example.mn")
        self.make_keepers()
        self.clock.advance(days=8)
        server.init_db()  # what the server does when it starts
        names = {r[0] for r in self.rows("SELECT username FROM users")}
        self.assertEqual(names, {"Kept", "ModerX", "BannedX", "Reporter"})

    def test_confirmed_in_time_stays(self):
        self.register("Late", "late@example.mn")
        self.clock.advance(days=6)
        self.post("/api/auth/resend-verification", {"email": "late@example.mn"})
        self.assertEqual(self.verify(self.link("verify"))[0], 200)
        self.clock.advance(days=365)
        server.init_db()
        self.assertEqual(self.register("Late", "other@example.mn")[1]["error"], "username_taken")
        self.assertEqual(self.login("Late")[0], 200)


class VerifyTests(AuthCase):
    def test_single_use_wrong_and_malformed_tokens(self):
        self.register()
        token = self.link("verify")
        self.assertEqual(self.verify(token)[0], 200)
        status, body, _ = self.verify(token)
        self.assertEqual((status, body["error"]), (400, "token_invalid"))
        for bad in (auth.new_token(), "short", "x" * 500, None, 12, ["a"], "../../etc"):
            status, body, _ = self.verify(bad)
            self.assertEqual((status, body["error"]), (400, "token_invalid"), bad)
        # the database keeps only the SHA-256 of a link token
        self.assertEqual(self.rows("SELECT token_hash FROM auth_tokens")[0][0], hashlib.sha256(token.encode()).hexdigest())

    def test_links_expire_after_48_hours(self):
        self.register()
        self.register("Tuya", "tuya@example.mn")
        self.clock.advance(hours=47, minutes=59)
        self.assertEqual(self.verify(self.link("verify", "tuya@example.mn"))[0], 200)
        self.clock.advance(minutes=2)
        status, body, _ = self.verify(self.link("verify", "bat@example.mn"))
        self.assertEqual((status, body["error"]), (400, "token_invalid"))
        self.assertEqual(self.user("Bat")["email_verified"], 0)

    def test_one_click(self):
        """The link alone confirms the address: no password, and a password sent along is ignored."""
        self.register()
        self.register("Tuya", "tuya@example.mn")
        self.assertEqual(self.post("/api/auth/verify-email", {"token": self.link("verify", "bat@example.mn")})[:2],
                         (200, {"ok": True}))
        self.assertEqual(self.user("Bat")["email_verified"], 1)
        body = {"token": self.link("verify", "tuya@example.mn"), "password": "Not-the-password-1"}
        self.assertEqual(self.post("/api/auth/verify-email", body)[0], 200)
        self.assertEqual(self.user("Tuya")["email_verified"], 1)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM login_failures")[0][0], 0)

    def test_owner_of_the_address_takes_a_squatted_account_over(self):
        """Someone signs up with another person's address and a password of their own. If the
        owner of the address clicks the link anyway, "Forgot password" gives them the account:
        the squatter is signed out and their password stops working."""
        self.register("Squatter", "victim@example.mn")
        squatter = self.app_token("Squatter")
        self.assertEqual(self.verify(self.link("verify"))[0], 200)
        self.post("/api/auth/password-reset/request", {"email": "victim@example.mn"})
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": self.link("reset"), "password": PW2})[0], 200)
        self.assertEqual(self.get("/api/auth/me", bearer(squatter))[0], 401)
        self.assertEqual(self.login("Squatter")[0], 401)
        self.assertEqual(self.login("Squatter", PW2)[0], 200)

    def test_resend(self):
        self.register()
        first = self.link("verify")
        status, body, _ = self.post("/api/auth/resend-verification", {"email": "BAT@example.mn"})
        self.assertEqual((status, body), (200, {"ok": True}))
        second = self.link("verify")
        self.assertNotEqual(first, second)
        self.assertEqual(self.verify(first)[0], 400)  # replaced by the new one
        self.assertEqual(self.verify(second)[0], 200)
        sent = len(self.mails)
        for email in ("bat@example.mn", "nobody@example.mn"):  # confirmed / no account: same answer, no email
            self.assertEqual(self.post("/api/auth/resend-verification", {"email": email})[:2], (200, {"ok": True}))
        self.assertEqual(len(self.mails), sent)
        self.assertEqual(self.post("/api/auth/resend-verification", {"email": "nope"})[1]["error"], "bad_email")

    def test_email_limits(self):
        self.register("Tuya", "tuya@example.mn")  # the confirmation email counts too: 1 of 3 per hour
        for _ in range(4):
            self.assertEqual(self.post("/api/auth/resend-verification", {"email": "tuya@example.mn"})[:2],
                             (200, {"ok": True}))
        self.assertEqual(len(self.mails), 3)  # above 3 an hour: same answer, nothing sent
        # per network: 5 requests an hour (4 used above)
        self.assertEqual(self.post("/api/auth/resend-verification", {"email": "other@example.mn"})[0], 200)
        status, body, _ = self.post("/api/auth/resend-verification", {"email": "other@example.mn"})
        self.assertEqual((status, body["error"]), (429, "rate_limited"))
        self.assertEqual(self.post("/api/auth/resend-verification", {"email": "other@example.mn"},
                                   ip="198.51.100.4")[0], 200)

    def test_token_attempts_limited_per_network(self):
        for _ in range(20):
            self.assertEqual(self.post("/api/auth/verify-email", {"token": auth.new_token()})[0], 400)
        self.assertEqual(self.post("/api/auth/verify-email", {"token": auth.new_token()})[1]["error"], "rate_limited")
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": auth.new_token(), "password": PW})[0], 429)
        self.assertEqual(self.post("/api/auth/verify-email", {"token": auth.new_token()}, ip="10.1.1.1")[0], 400)


# ---------------------------------------------------------------- sign-in

class LoginTests(AuthCase):
    def test_app_login(self):
        user_id = self.signup()
        for ident in ("Bat", "bat", "BAT@EXAMPLE.MN", " bat@example.mn "):
            status, body, res = self.login(ident)
            self.assertEqual(status, 200, ident)
            self.assertEqual(set(body), {"user", "token", "expires_at"})
            self.assertEqual(body["user"]["id"], user_id)
            self.assertIsNone(res.getheader("Set-Cookie"))
        self.assertEqual(body["expires_at"], auth.iso(self.clock.now + timedelta(days=90)))
        self.assertRegex(body["token"], r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(self.user("Bat")["last_login_at"], auth.iso(self.clock.now))
        # stored as a hash only; every login made a session of its own
        hashes = [r[0] for r in self.rows("SELECT token_hash FROM sessions WHERE kind = 'app'")]
        self.assertEqual(len(set(hashes)), 4)
        self.assertIn(hashlib.sha256(body["token"].encode()).hexdigest(), hashes)

    def test_web_login_cookie(self):
        self.signup()
        status, body, res = self.login(client="web")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"user", "csrf_token"})
        name, value, flags = cookie_parts(res.getheader("Set-Cookie"))
        self.assertEqual(name, "zasya_session")
        self.assertRegex(value, r"^[A-Za-z0-9_-]{43}$")
        # Max-Age is the session's absolute lifetime: 30 days on the public website...
        self.assertEqual(flags, {"httponly": True, "samesite": "Strict", "path": "/", "max-age": str(30 * 86400)})
        self.assertEqual(res.getheader("Cache-Control"), "no-store")
        self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
        # ...12 hours for a moderator (the same cookie, the same sign-in)
        self.moderator()
        self.assertEqual(cookie_parts(self.login("Moder", client="web")[2].getheader("Set-Cookie"))[2]["max-age"],
                         str(12 * 3600))

        def cookie(headers=None, env=None):
            """-> (cookie name, Secure?) of a web sign-in."""
            with mock.patch.dict(os.environ, env or {}):
                res = self.login(client="web", headers=headers)[2]
            name, _, flags = cookie_parts(res.getheader("Set-Cookie"))
            self.assertEqual(flags["path"], "/")
            self.assertNotIn("domain", flags)  # what the __Host- prefix requires
            return name, flags.get("secure", False)

        # Secure cookies are named __Host-...: browsers then take them only from this host over HTTPS
        https = {"X-Forwarded-Proto": "https"}
        self.assertEqual(cookie(https), ("__Host-zasya_session", True))                 # HTTPS at a trusted proxy
        self.assertEqual(cookie(), ("zasya_session", False))                            # plain HTTP
        self.assertEqual(cookie(env={"ZASYA_COOKIE_SECURE": "on"}), ("__Host-zasya_session", True))  # forced
        self.assertEqual(cookie(https, env={"ZASYA_COOKIE_SECURE": "off"}), ("zasya_session", False))
        server.TRUSTED_PROXIES = []
        self.assertEqual(cookie(https), ("zasya_session", False))  # anyone can write that header: only a trusted proxy counts

    def test_right_password_then_a_wrong_one_from_another_network(self):
        """A right password gives its per-network hit back. That used to leave an empty entry in
        the limiter, and the next failed sign-in from any other network crashed on it (no answer
        at all) for as long as the entry stayed the oldest."""
        self.signup()
        self.assertEqual(self.login(ip="203.0.113.20")[0], 200)
        for n in range(3):
            self.assertEqual(self.login("Bat", "Wrong-pass-1", ip=f"203.0.113.{21 + n}")[0], 401)
        limit = server.RateLimit(5, 60)
        self.assertTrue(limit.take("a"))
        limit.give_back("a")
        self.assertNotIn("a", limit.hits)
        limit.hits = {"stale": [], **limit.hits}  # even an empty entry at the front is tidied away
        self.assertTrue(limit.take("b"))
        self.assertEqual(list(limit.hits), ["b"])

    def test_wrong_password_and_unknown_user_look_the_same(self):
        self.signup()
        calls = []
        real = hashlib.pbkdf2_hmac

        def spy(name, password, salt, iterations, dklen=None):
            calls.append(iterations)
            return real(name, password, salt, iterations, dklen)

        with mock.patch.object(auth.hashlib, "pbkdf2_hmac", spy):
            wrong = self.login("Bat", "Wrong-pass-1")
            unknown = self.login("Nobody", PW)
            unknown_email = self.login("nobody@example.mn", PW)
        self.assertEqual([r[0] for r in (wrong, unknown, unknown_email)], [401] * 3)
        self.assertEqual(wrong[1], unknown[1])
        self.assertEqual(unknown[1], {"error": "invalid_credentials", "message": "Wrong username/email or password."})
        self.assertEqual(calls, [1000, 1000, 1000])  # one hash each: no shortcut for unknown names

    def test_bad_requests(self):
        self.assertEqual(self.post("/api/auth/login", {"identifier": "Bat", "password": PW, "client": "tv"})[1]["error"],
                         "bad_client")
        self.assertEqual(self.post("/api/auth/login", {"identifier": "Bat", "client": "app"})[0], 400)
        self.assertEqual(self.post("/api/auth/login", {"identifier": ["Bat"], "password": PW, "client": "app"})[0], 400)
        status, body, _ = self.post("/api/auth/login", raw=b"identifier=Bat&password=x",
                                    headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual((status, body["error"]), (415, "bad_content_type"))  # forms can't post here
        self.assertEqual(self.login("Bat", "x" * 60000)[1]["error"], "invalid_credentials")  # cut to 1024, then checked

    def test_new_session_every_time_and_web_login_replaces_the_old_cookie(self):
        self.signup()
        a, b = self.app_token(), self.app_token()
        self.assertNotEqual(a, b)
        self.assertEqual(self.get("/api/auth/me", bearer(a))[0], 200)
        cookie, _ = self.web_session()
        self.web_session(headers={"Cookie": cookie})
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)

    def test_banned_account(self):
        user_id = self.signup()
        with server.db() as conn:
            conn.execute("UPDATE users SET banned = 1 WHERE id = ?", (user_id,))
        self.assertEqual(self.login("Bat", "Wrong-pass-1")[1]["error"], "invalid_credentials")  # ban stays unsaid
        status, body, _ = self.login()
        self.assertEqual((status, body["error"]), (403, "account_banned"))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions")[0][0], 0)

    def test_old_hash_is_upgraded_at_login(self):
        user_id = self.signup()
        with server.db() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(PW, iterations=500), user_id))
        self.assertEqual(self.login()[0], 200)
        stored = self.user("Bat")["password_hash"]
        self.assertTrue(stored.startswith("pbkdf2_sha256$1000$"))
        self.assertTrue(auth.verify_password(PW, stored))


# ---------------------------------------------------------------- lockout and limits

class LockoutTests(AuthCase):
    def test_five_failures_lock_for_an_hour(self):
        self.signup()
        for _ in range(4):
            self.assertEqual(self.login("Bat", "Wrong-pass-1")[1]["error"], "invalid_credentials")
        status, body, _ = self.login("Bat", "Wrong-pass-1")
        self.assertEqual((status, body["error"], body["retry_after"]), (423, "account_locked", 3600))
        self.assertIn("60 minutes", body["message"])
        until = self.rows("SELECT locked_until FROM login_failures")[0][0]
        with mock.patch.object(auth, "verify_password", side_effect=AssertionError("checked while locked")):
            self.clock.advance(minutes=10)
            for ident in ("Bat", "bat@example.mn"):  # the account is locked, whichever name is used
                status, body, _ = self.login(ident, PW)
                self.assertEqual((status, body["error"], body["retry_after"]), (423, "account_locked", 3000))
        self.assertEqual(self.rows("SELECT locked_until FROM login_failures")[0][0], until)  # not extended
        self.clock.advance(minutes=49, seconds=59)
        self.assertEqual(self.login()[1]["retry_after"], 1)
        self.clock.advance(seconds=1)
        self.assertEqual(self.login()[0], 200)  # lifted after 1 hour
        self.assertEqual(self.rows("SELECT COUNT(*) FROM login_failures")[0][0], 0)  # success clears it

    def test_only_consecutive_failures_within_15_minutes_count(self):
        self.signup()
        for _ in range(4):
            self.login("Bat", "Wrong-pass-1")
        self.assertEqual(self.login()[0], 200)  # a success starts over
        for _ in range(4):
            self.assertEqual(self.login("Bat", "Wrong-pass-1")[0], 401)
        self.clock.advance(minutes=15)
        for _ in range(4):
            self.assertEqual(self.login("Bat", "Wrong-pass-1")[0], 401)  # the old four are forgotten
        self.assertEqual(self.login("Bat", "Wrong-pass-1")[0], 423)

    def test_unknown_names_lock_the_same_way(self):
        for ident in ("ghost", "ghost@example.mn"):
            answers = [self.login(ident, PW)[:2] for _ in range(6)]
            self.assertEqual([a[0] for a in answers], [401] * 4 + [423] * 2)
            self.assertEqual(set(answers[4][1]), {"error", "retry_after", "message"})
        keys = [r[0] for r in self.rows("SELECT key FROM login_failures")]
        self.assertEqual(len(keys), 2)
        self.assertTrue(all(k.startswith("ident:") and "ghost" not in k for k in keys))  # stored as a hash

    def test_server_machine_is_not_exempt(self):
        self.signup()
        server.TRUSTED_PROXIES = []  # requests straight from 127.0.0.1
        for _ in range(5):
            self.login("Bat", "Wrong-pass-1")
        self.assertEqual(self.login()[0], 423)

    def test_parallel_guesses_cannot_overrun_the_limit(self):
        self.signup()
        results = []

        def guess(n):
            results.append(self.http.request("POST", "/api/auth/login", {
                "identifier": "Bat", "password": f"Wrong-{n}", "client": "app"}, {"X-Forwarded-For": f"10.0.0.{n}"})[0])

        threads = [threading.Thread(target=guess, args=(n,)) for n in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [401] * 4 + [423] * 8)

    def test_failed_logins_limited_per_network(self):
        self.signup()
        for n in range(20):  # 20 different names from one network, one try each
            self.assertEqual(self.login(f"name{n}", "Wrong-pass-1", ip="203.0.113.7")[0], 401)
        status, body, _ = self.login(ip="203.0.113.7")  # even the right password is refused now
        self.assertEqual((status, body["error"]), (429, "rate_limited"))
        self.assertEqual(self.login(ip="203.0.113.8")[0], 200)
        # Without a trusted proxy, X-Forwarded-For is ignored: rotating it gains nothing.
        server.TRUSTED_PROXIES = []
        server.LOGIN_FAILS.hits.clear()
        statuses = [self.login(f"other{n}", "Wrong-pass-1", ip=f"1.2.3.{n}")[0] for n in range(21)]
        self.assertEqual(statuses, [401] * 20 + [429])

    def test_parallel_guesses_at_many_names_cannot_overrun_the_network_limit(self):
        """A burst of guesses at 40 different names from one network: only 20 passwords are
        checked, even though each check takes a while (the real hash takes ~0.3 s)."""
        self.signup()
        real = auth._derive

        def slow(*args):
            time.sleep(0.2)
            return real(*args)

        results = []

        def guess(n):
            results.append(self.login(f"name{n}", "Wrong-pass-1", ip="203.0.113.9")[0])

        with mock.patch.object(auth, "_derive", slow):
            threads = [threading.Thread(target=guess, args=(n,)) for n in range(40)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(sorted(results), [401] * 20 + [429] * 20)
        # A right password is given back: signing in doesn't use up the network's allowance.
        server.LOGIN_FAILS.hits.clear()
        for _ in range(25):
            self.assertEqual(self.login(ip="203.0.113.10")[0], 200)
        self.assertEqual(self.login("name0", "Wrong-pass-1", ip="203.0.113.10")[0], 401)


# ---------------------------------------------------------------- sessions and CSRF

class SessionTests(AuthCase):
    def test_logout(self):
        self.signup()
        token = self.app_token()
        self.assertEqual(self.post("/api/auth/logout", headers=bearer(token))[:2], (200, {"ok": True}))
        status, body, _ = self.get("/api/auth/me", bearer(token))
        self.assertEqual((status, body["error"]), (401, "auth_required"))
        cookie, csrf = self.web_session()
        status, _, res = self.post("/api/auth/logout", headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(status, 200)
        self.assertEqual(cookie_parts(res.getheader("Set-Cookie"))[1:], ("", {"httponly": True, "samesite": "Strict",
                                                                            "path": "/", "max-age": "0"}))
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions")[0][0], 0)
        self.assertEqual(self.post("/api/auth/logout")[0], 200)  # signed out already: fine

    def test_app_session_expiry(self):
        self.signup()
        token = self.app_token()
        for _ in range(3):  # used every 29 days: still signed in...
            self.clock.advance(days=29, hours=23)
            self.assertEqual(self.get("/api/auth/me", bearer(token))[0], 200)
        self.clock.advance(hours=3)  # ...until 90 days after sign-in
        self.assertEqual(self.get("/api/auth/me", bearer(token))[0], 401)
        token = self.app_token()
        self.clock.advance(days=30)  # 30 days unused
        self.assertEqual(self.get("/api/auth/me", bearer(token))[0], 401)

    def test_web_session_expiry(self):
        """The public website's session (scope 'user'): 14 days unused or 30 days in any case."""
        self.signup()
        cookie, _ = self.web_session()
        self.assertEqual(tuple(self.rows("SELECT kind, scope FROM sessions")[0]), ("web", "user"))
        for _ in range(2):  # used every 13 days 23 hours: still signed in...
            self.clock.advance(days=13, hours=23)
            self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 200)
        self.clock.advance(days=2, hours=2)  # ...until 30 days after sign-in
        status, _, res = self.get("/api/auth/me", {"Cookie": cookie})
        self.assertEqual(status, 401)
        self.assertEqual(cookie_parts(res.getheader("Set-Cookie"))[2]["max-age"], "0")  # the stale cookie is removed
        cookie, _ = self.web_session()
        self.clock.advance(days=13, hours=23, minutes=59)
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 200)
        self.clock.advance(days=14)  # 14 days idle
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)

    def test_moderator_session_expiry(self):
        """A moderator's website session (scope 'moderator', the same cookie on the public site and
        the moderator page): 2 hours unused or 12 hours in any case."""
        mod = self.moderator()
        self.assertEqual(tuple(self.rows("SELECT kind, scope FROM sessions")[0]), ("web", "moderator"))
        for _ in range(11):
            self.clock.advance(hours=1, minutes=5)
            self.assertEqual(self.get("/api/admin/summary", mod)[0], 200)
        self.clock.advance(minutes=45)  # 12 hours after sign-in, however busy
        status, _, res = self.get("/api/auth/me", mod)
        self.assertEqual(status, 401)
        self.assertEqual(cookie_parts(res.getheader("Set-Cookie"))[2]["max-age"], "0")
        cookie, _ = self.web_session("Moder")
        self.clock.advance(hours=1, minutes=59)
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 200)
        self.clock.advance(hours=2)  # 2 hours idle
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)

    def test_scope_is_fixed_at_sign_in(self):
        """The scope comes from the role at sign-in and never changes. A 'user' session of an
        account that is made a moderator without being signed out (e.g. an edit in the database)
        gets no moderator powers: only a new sign-in, which is short, does."""
        user_id = self.signup()
        app = self.app_token()
        cookie, csrf = self.web_session()
        page = {"Cookie": cookie, "X-CSRF-Token": csrf}
        with server.db() as conn:
            conn.execute("UPDATE users SET role = 'moderator' WHERE id = ?", (user_id,))
        for method, path in (("GET", "/api/admin/summary"), ("GET", "/api/admin/users"),
                             ("POST", f"/api/admin/users/{user_id}/unban")):
            status, body, _ = self.http.request(method, path, {} if method == "POST" else None, page)
            self.assertEqual((status, body["error"]), (403, "not_moderator"), path)
            self.assertIn("sign in", body["message"])
        self.assertEqual(self.get("/api/auth/me", page)[1]["user"]["role"], "moderator")  # still signed in
        self.assertEqual(self.get("/api/admin/summary", bearer(app))[1]["error"], "not_moderator")
        cookie, _ = self.web_session()
        self.assertEqual(self.get("/api/admin/summary", {"Cookie": cookie})[0], 200)
        self.assertEqual(sorted(tuple(r) for r in self.rows("SELECT kind, scope FROM sessions")),
                         [("app", "app"), ("web", "moderator"), ("web", "user")])
        # the scope is checked with the kind: a session can't be used as another kind
        with server.db() as conn:
            conn.execute("UPDATE sessions SET scope = 'app' WHERE scope = 'moderator'")
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)

    def test_session_without_a_scope_is_refused(self):
        """Every session gets a scope (older ones from the database upgrade); one without is never
        accepted and is cleared away."""
        self.signup()
        token = self.app_token()
        cookie, _ = self.web_session()
        with server.db() as conn:
            conn.execute("UPDATE sessions SET scope = NULL")
        self.assertEqual(self.get("/api/auth/me", bearer(token))[0], 401)
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)
        self.app_token()  # a sign-in clears them
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions WHERE scope IS NULL")[0][0], 0)

    def test_last_seen_written_at_most_once_a_minute(self):
        self.signup()
        token = self.app_token()
        first = self.rows("SELECT last_seen_at FROM sessions")[0][0]
        self.clock.advance(seconds=59)
        self.get("/api/auth/me", bearer(token))
        self.assertEqual(self.rows("SELECT last_seen_at FROM sessions")[0][0], first)
        self.clock.advance(seconds=2)
        self.get("/api/auth/me", bearer(token))
        self.assertEqual(self.rows("SELECT last_seen_at FROM sessions")[0][0], auth.iso(self.clock.now))

    def test_tokens_only_work_the_way_they_were_issued(self):
        self.signup()
        app = self.app_token()
        cookie, csrf = self.web_session()
        web = cookie.split("=", 1)[1]
        self.assertEqual(self.get("/api/auth/me", {"Cookie": f"zasya_session={app}"})[0], 401)
        self.assertEqual(self.get("/api/auth/me", bearer(web))[0], 401)
        # both present: only the bearer token counts
        self.assertEqual(self.get("/api/auth/me", {**bearer("x" * 43), "Cookie": cookie})[0], 401)
        me = self.get("/api/auth/me", {**bearer(app), "Cookie": cookie})[1]
        self.assertNotIn("csrf_token", me)
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[1]["csrf_token"], csrf)
        for header in ({"Cookie": "zasya_session="}, {"Cookie": "other=1; zasya_session=../x"},
                       {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}):
            self.assertEqual(self.get("/api/auth/me", header)[0], 401, header)

    def test_logout_ends_the_bearer_and_the_cookie_session(self):
        """A request with a bearer token and the cookie: both sessions end. Before, only the
        bearer's did, yet the cookie was cleared, so the browser looked signed out while its
        session stayed valid on the server (a website session: up to 30 days)."""
        self.signup()
        app = self.app_token()
        cookie, csrf = self.web_session()
        status, _, res = self.post("/api/auth/logout", headers={**bearer(app), "Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(status, 200)
        self.assertEqual(cookie_parts(res.getheader("Set-Cookie"))[2]["max-age"], "0")
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)
        self.assertEqual(self.get("/api/auth/me", bearer(app))[0], 401)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions")[0][0], 0)
        # a made-up bearer token doesn't shield the cookie session either
        cookie, csrf = self.web_session()
        self.post("/api/auth/logout", headers={**bearer("Z" * 43), "Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)
        # without the cookie's CSRF token nothing ends, and the cookie is kept
        app = self.app_token()
        cookie, csrf = self.web_session()
        status, body, res = self.post("/api/auth/logout", headers={**bearer(app), "Cookie": cookie, "X-CSRF-Token": "x"})
        self.assertEqual((status, body["error"], res.getheader("Set-Cookie")), (403, "csrf_failed", None))
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 200)
        self.assertEqual(self.get("/api/auth/me", bearer(app))[0], 200)
        # a stale cookie is cleared, whatever else came with it
        self.assertEqual(self.post("/api/auth/logout", headers={"Cookie": cookie, "X-CSRF-Token": csrf})[0], 200)
        status, _, res = self.post("/api/auth/logout", headers={"Cookie": cookie})
        self.assertEqual((status, cookie_parts(res.getheader("Set-Cookie"))[2]["max-age"]), (200, "0"))

    def test_a_second_session_cookie_is_trusted_by_nobody(self):
        """Cookie tossing: another host that can set cookies for the domain adds its own
        zasya_session with a more specific Path, which the browser sends first. The page would
        then work in the other person's session. Two session cookies count as none (and ours is
        not cleared, which would leave the planted one alone); on HTTPS the cookie is
        __Host-zasya_session, which other hosts and plain-HTTP pages can't set at all."""
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        mine, _ = self.web_session()
        planted, _ = self.web_session("Tuya")
        both = {"Cookie": f"{planted}; {mine}"}
        status, _, res = self.get("/api/auth/me", both)
        self.assertEqual((status, res.getheader("Set-Cookie")), (401, None))
        status, _, res = self.post("/api/auth/logout", headers=both)
        self.assertEqual((status, res.getheader("Set-Cookie")), (200, None))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions")[0][0], 2)  # neither was touched
        self.assertEqual(self.get("/api/auth/me", {"Cookie": mine})[1]["user"]["username"], "Bat")
        # HTTPS: only the __Host- cookie counts
        https = {"X-Forwarded-Proto": "https"}
        secure, _ = self.web_session(headers=https)
        name, value = secure.split("=", 1)
        self.assertEqual(name, "__Host-zasya_session")
        self.assertEqual(self.get("/api/auth/me", {**https, "Cookie": secure})[0], 200)
        self.assertEqual(self.get("/api/auth/me", {**https, "Cookie": f"zasya_session={value}"})[0], 401)
        self.assertEqual(self.get("/api/auth/me", {**https, "Cookie": f"{secure}; {secure}"})[0], 401)
        self.assertEqual(self.get("/api/auth/me", {"Cookie": secure})[0], 401)  # plain HTTP reads zasya_session


class CsrfTests(AuthCase):
    def setUp(self):
        super().setUp()
        self.signup()
        with server.db() as conn:
            conn.execute("UPDATE users SET role = 'moderator'")
        self.cookie, self.csrf = self.web_session()

    def test_cookie_posts_need_the_token(self):
        paths = ["/api/reports", "/api/auth/change-password", "/api/admin/reports/1/approve",
                 "/api/admin/users/1/ban", "/api/admin/issues/1/delete", "/api/auth/logout",
                 "/api/issues/1/fix", "/api/admin/fixes/1/approve", "/api/admin/fixes/1/reject",
                 "/api/admin/fixes/1/dismiss", "/api/admin/issues/1/reopen", "/api/admin/issues/1/keep"]
        for path in paths:
            for extra in ({}, {"X-CSRF-Token": "wrong"}, {"X-CSRF-Token": ""}):
                status, body, _ = self.post(path, report_body() if path == "/api/reports" else {},
                                            {"Cookie": self.cookie, **extra})
                self.assertEqual((status, body["error"]), (403, "csrf_failed"), (path, extra))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports")[0][0], 0)
        ok = {"Cookie": self.cookie, "X-CSRF-Token": self.csrf}
        self.assertEqual(self.post("/api/reports", report_body(), {**ok, "User-Agent": IPHONE})[0], 201)
        for extra in ({}, {"X-CSRF-Token": "wrong"}):
            status, body, _ = self.post("/api/issues/1/like", {}, {"Cookie": self.cookie, **extra})
            self.assertEqual((status, body["error"]), (403, "csrf_failed"))
        self.assertEqual(self.post("/api/issues/1/like", {}, ok)[1]["liked"], True)
        self.assertEqual(self.post("/api/admin/reports/1/approve", {}, ok)[0], 200)
        self.assertEqual(self.post("/api/auth/change-password", {"current_password": PW, "new_password": PW2}, ok)[0], 200)
        self.assertEqual(self.post("/api/auth/logout", {}, ok)[0], 200)

    def test_gets_and_bearer_requests_need_none(self):
        self.assertEqual(self.get("/api/admin/summary", {"Cookie": self.cookie})[0], 200)
        token = self.app_token()
        self.assertEqual(self.upload(token)[0], 201)
        self.assertEqual(self.post("/api/auth/change-password", {"current_password": PW, "new_password": PW2},
                                   bearer(token))[0], 200)

    def test_moderator_powers_only_on_the_moderator_page(self):
        """A moderator's app sign-in (bearer token: up to 90 days, 30 days idle, no CSRF token)
        can't moderate: a lost phone or a leaked app token must not be a long-lived moderator
        credential. A moderator's website cookie session (scope 'moderator': 2 h idle, 12 h) can."""
        self.assertEqual(self.upload(self.app_token())[0], 201)
        self.signup("Tuya", "tuya@example.mn")
        tuya = self.user("Tuya")["id"]
        app = self.app_token()  # the same moderator account, signed in as the app does
        for method, path in (("GET", "/api/admin/summary"), ("GET", "/api/admin/users"), ("GET", "/api/admin/queue"),
                             ("GET", "/api/admin/queue?kind=fixes"), ("GET", "/api/admin/queue?kind=reported"),
                             ("GET", "/api/admin/reports/1/photo"), ("GET", "/api/admin/fixes/1/photo"),
                             ("POST", f"/api/admin/users/{tuya}/ban"), ("POST", "/api/admin/reports/1/delete"),
                             ("POST", "/api/admin/issues/1/delete"), ("POST", "/api/admin/fixes/1/approve"),
                             ("POST", "/api/admin/fixes/1/reject"), ("POST", "/api/admin/fixes/1/dismiss"),
                             ("POST", "/api/admin/issues/1/reopen"), ("POST", "/api/admin/issues/1/keep")):
            status, body, _ = self.http.request(method, path, {} if method == "POST" else None, bearer(app))
            self.assertEqual((status, body["error"]), (403, "not_moderator"), path)
        self.assertEqual((self.user("Tuya")["banned"], self.rows("SELECT COUNT(*) FROM reports")[0][0]), (0, 1))
        self.assertEqual(self.get("/api/auth/me", bearer(app))[0], 200)  # the app sign-in itself is fine
        page = {"Cookie": self.cookie, "X-CSRF-Token": self.csrf}
        self.assertEqual(self.post(f"/api/admin/users/{tuya}/ban", {}, page)[0], 200)
        self.clock.advance(hours=2)  # the page's session ends after 2 hours unused; the app's doesn't
        self.assertEqual(self.get("/api/admin/summary", {"Cookie": self.cookie})[0], 401)
        self.assertEqual(self.get("/api/auth/me", bearer(app))[0], 200)

    def test_other_websites_get_no_preflight(self):
        status, _, res = self.http.request("OPTIONS", "/api/auth/login", headers={
            "Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
        self.assertEqual(status, 204)
        self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
        self.assertIsNone(res.getheader("Access-Control-Allow-Credentials"))


# ---------------------------------------------------------------- reports and moderators

class ReportAccessTests(AuthCase):
    def test_who_may_report(self):
        status, body, _ = self.upload()
        self.assertEqual((status, body["error"]), (401, "auth_required"))
        self.assertEqual(self.upload("not-a-real-token-0123456789abcdef")[0], 401)
        user_id = self.signup(verify=False)
        token = self.app_token()
        self.assertEqual(self.upload(token)[1]["error"], "email_not_verified")
        with server.db() as conn:
            conn.execute("UPDATE users SET email_verified = 1, banned = 1 WHERE id = ?", (user_id,))
        self.assertEqual(self.upload(token)[1]["error"], "account_banned")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports")[0][0], 0)
        self.assertEqual(os.listdir(server.UPLOAD_DIR), [])

    def test_accounts_stay_private_and_count_once(self):
        self.signup("Zorigoo", "zorigoo@example.mn")
        self.signup("Saraa9", "saraa9@example.mn")
        bat, tuya = self.app_token("Zorigoo"), self.app_token("Saraa9")
        status, first, _ = self.upload(bat, device="phone-0001")
        self.assertEqual(status, 201)
        issue = first["issue_id"]
        self.upload(bat, device="phone-0002", issue_id=issue)  # the same person on a second phone
        self.assertEqual(self.get(f"/api/issues/{issue}")[1]["report_count"], 1)
        self.upload(tuya, device="phone-0003", issue_id=issue)
        detail = self.get(f"/api/issues/{issue}")[1]
        self.assertEqual((detail["report_count"], detail["photo_count"]), (2, 3))
        # likes need an account, and nobody sees whose
        self.assertEqual(self.post(f"/api/issues/{issue}/like", {"device_id": "liker-0001"})[1]["error"], "auth_required")
        self.assertEqual(self.post(f"/api/issues/{issue}/like", {}, bearer(tuya))[1]["like_count"], 1)
        for path in (f"/api/issues/{issue}", "/api/issues", "/api/issues.csv?status=all", "/api/meta",
                     f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}"):
            text = self.get(path)[1]
            text = text.decode("utf-8-sig") if isinstance(text, bytes) else json.dumps(text, ensure_ascii=False)
            # (/api/meta's "contact_email" is the operator's public support address, not an account's)
            for secret in ("Zorigoo", "Saraa9", "zorigoo@", "saraa9@", "user_id", "username", '"email"'):
                self.assertNotIn(secret, text, path)
        # the anonymous "it's fixed" votes are gone (a fix needs a photo and an account); photo flags stay anonymous
        status, body, _ = self.post(f"/api/issues/{issue}/fixed", {"device_id": "fixer-0001"})
        self.assertEqual((status, body["error"]), (410, "fix_needs_photo"))
        report_id = detail["reports"][0]["id"]
        self.assertEqual(self.post(f"/api/reports/{report_id}/flag", {"device_id": "flag-0001", "reason": "other"})[0], 200)

    def test_description_loses_control_characters_and_lone_surrogates(self):
        """JSON can carry a lone surrogate ("\\ud800", e.g. an emoji cut in half by a length
        limit), which SQLite can't store: the upload used to fail after all the photo work (the
        paid AI check included) with no answer at all. Control characters go too; line breaks
        and tabs stay."""
        self.signup()
        token = self.app_token()
        with mock.patch.object(server, "process_photo", wraps=server.process_photo) as photo_work:
            status, body, _ = self.upload(token, description="Том\ud800 нүх\x00\x07\r\n2-р давхар\t!\ud83d")
        self.assertEqual(status, 201, body)
        self.assertEqual(photo_work.call_count, 1)
        self.assertEqual(self.rows("SELECT description FROM reports")[0][0], "Том нүх\n2-р давхар\t!")
        self.assertEqual(server.clean_description("x" * 2000 + "\ud800"), "x" * server.MAX_DESC)

    def test_reports_limited_per_account(self):
        self.signup()
        token = self.app_token()
        with mock.patch.object(server, "USER_REPORT_LIMIT", server.RateLimit(2, 3600)):
            self.assertEqual(self.upload(token)[0], 201)
            self.assertEqual(self.upload(token, headers={"X-Forwarded-For": "10.2.2.2"})[0], 201)
            status, body, _ = self.upload(token, headers={"X-Forwarded-For": "10.3.3.3"})
        self.assertEqual((status, body["error"]), (429, "rate_limited"))

    def test_rejections_counted_per_account(self):
        self.signup()
        token = self.app_token()
        user_id = self.user("Bat")["id"]
        with server.db() as conn:
            for n in range(server.REJECTIONS_TO_BLOCK):
                server.record_rejection(conn, {"lat": UB[0], "lng": UB[1], "device_id": f"old-phone-{n}",
                                               "user_id": user_id}, "unclear", f"10.8.8.{n}")
        status, body, _ = self.upload(token, device="new-phone-01", headers={"X-Forwarded-For": "10.9.9.9"})
        self.assertEqual((status, body["error"]), (429, "too_many_rejections"))


class RequestBodyTests(AuthCase):
    """Only the photo uploads may send a big body, and theirs is read only for an account that may
    post, a few at a time: anyone can send 12 MB to the server, and many at once used to fill its
    memory before any check had run."""

    def parsed(self):
        """A spy on Handler.parse_json (where a body is read into memory): the lengths it read."""
        lengths, real = [], server.Handler.parse_json

        def spy(handler, length):
            lengths.append(length)
            return real(handler, length)
        patcher = mock.patch.object(server.Handler, "parse_json", spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return lengths

    def test_other_requests_take_small_bodies_only(self):
        pad = "x" * server.MAX_SMALL_BODY
        for path in ("/api/auth/login", "/api/auth/register", "/api/issues/1/like", "/api/reports/1/flag", "/nowhere"):
            status, body, _ = self.post(path, {"identifier": "Bat", "password": PW, "pad": pad})
            self.assertEqual((status, body["error"]), (413, "too_large"), path)
        self.signup()
        self.assertEqual(self.post("/api/auth/login", {"identifier": "Bat", "password": PW, "client": "app",
                                                       "pad": "x" * 60000})[0], 200)

    def test_an_upload_is_read_only_for_an_account_that_may_post(self):
        lengths = self.parsed()
        big = report_body(photo="A" * 4_000_000)  # more than the socket buffers hold: read, or the answer is lost
        status, body, _ = self.post("/api/reports", big)
        self.assertEqual((status, body["error"]), (401, "auth_required"))
        self.assertEqual(self.post("/api/issues/1/fix", big)[1]["error"], "auth_required")
        self.signup(verify=False)
        status, body, _ = self.post("/api/reports", big, bearer(self.app_token()))
        self.assertEqual((status, body["error"]), (403, "email_not_verified"))
        self.assertEqual(len(lengths), 2, lengths)  # the sign-up's and the sign-in's bodies only
        self.assertTrue(all(n < server.MAX_SMALL_BODY for n in lengths), lengths)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports")[0][0], 0)

    def test_uploads_read_a_few_at_a_time(self):
        self.signup()
        token = self.app_token()
        slots = threading.BoundedSemaphore(1)
        slots.acquire()
        with mock.patch.object(server, "UPLOAD_SLOTS", slots), mock.patch.object(server, "PHOTO_WAIT", 0.2):
            status, body, _ = self.upload(token)
            self.assertEqual((status, body["error"]), (503, "busy"))
            slots.release()
            self.assertEqual(self.upload(token)[0], 201)
        self.assertTrue(slots.acquire(timeout=0))  # given back after the body was read
        for _ in range(4):
            self.assertTrue(server.UPLOAD_SLOTS.acquire(timeout=0))  # the real slots are all free
        for _ in range(4):
            server.UPLOAD_SLOTS.release()

    def test_an_unexpected_error_is_answered(self):
        """A bug used to close the connection without an answer; now 500, with the traceback in the log."""
        log = io.StringIO()
        with mock.patch.object(server, "meta", side_effect=RuntimeError("boom")), contextlib.redirect_stderr(log):
            status, body, _ = self.get("/api/meta")
        self.assertEqual((status, body["error"]), (500, "server_error"))
        self.assertIn("RuntimeError: boom", log.getvalue())
        self.assertIn("ERROR: GET /api/meta failed", log.getvalue())
        with mock.patch.object(server, "register", side_effect=KeyError("x")), contextlib.redirect_stderr(io.StringIO()):
            status, body, _ = self.register()
        self.assertEqual((status, body["error"]), (500, "server_error"))
        self.assertEqual(self.get("/healthz")[0], 200)  # the server carries on


class WebReportTests(AuthCase):
    """The website takes reports only from a phone's browser, with the phone's precise position (its
    report window takes the photo with the camera there and then). The app is not affected."""
    ANDROID = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/130.0.0.0 Mobile Safari/537.36")
    DESKTOP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    IPAD = "Mozilla/5.0 (iPad; CPU OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
    TABLET = "Mozilla/5.0 (Linux; Android 14; SM-X710) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"

    def setUp(self):
        super().setUp()
        self.signup()
        cookie, csrf = self.web_session()
        self.web = {"Cookie": cookie, "X-CSRF-Token": csrf}

    def test_only_from_a_phone(self):
        for ua in (self.DESKTOP, self.IPAD, self.TABLET, ""):
            status, body, _ = self.post("/api/reports", report_body(), {**self.web, "User-Agent": ua})
            self.assertEqual((status, body["error"]), (403, "report_needs_phone"), ua)
        status, body, _ = self.post("/api/issues/1/fix", fix_body(), {**self.web, "User-Agent": self.DESKTOP})
        self.assertEqual((status, body["error"]), (403, "report_needs_phone"))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports")[0][0], 0)
        for headers in ({"User-Agent": IPHONE}, {"User-Agent": self.ANDROID},
                        {"User-Agent": self.DESKTOP, "Sec-CH-UA-Mobile": "?1"}):
            self.assertEqual(self.post("/api/reports", report_body(), {**self.web, **headers})[0], 201, headers)

    def test_only_with_a_precise_position(self):
        phone = {**self.web, "User-Agent": IPHONE}
        for accuracy in (None, "", 250, server.WEB_MAX_ACCURACY_M + 0.5, float("nan")):
            body = report_body(accuracy=accuracy) if accuracy is not None else {**report_body(), "accuracy": None}
            status, out, _ = self.post("/api/reports", body, phone)
            self.assertEqual((status, out["error"]), (422, "location_imprecise"), accuracy)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports")[0][0], 0)
        self.assertEqual(self.post("/api/reports", report_body(accuracy=server.WEB_MAX_ACCURACY_M), phone)[0], 201)

    def test_the_app_is_not_affected(self):
        token = self.app_token()
        rough = {**report_body(), "accuracy": None}
        self.assertEqual(self.upload(token, headers={"User-Agent": self.DESKTOP}, accuracy=5000)[0], 201)
        self.assertEqual(self.post("/api/reports", rough, {**bearer(token), "User-Agent": "okhttp/4.12"})[0], 201)

    def test_phone_browser(self):
        self.assertTrue(server.phone_browser(IPHONE))
        self.assertTrue(server.phone_browser(self.ANDROID))
        self.assertTrue(server.phone_browser("Mozilla/5.0 (Android 14; Mobile; rv:132.0) Gecko/132.0 Firefox/132.0"))
        self.assertTrue(server.phone_browser(None, "?1"))
        for ua in (self.DESKTOP, self.IPAD, self.TABLET, "", None):
            self.assertFalse(server.phone_browser(ua, "?0"), ua)


class AdminAccountTests(AuthCase):
    def setUp(self):
        super().setUp()
        self.mod = self.moderator()
        self.signup()
        self.bat = self.app_token()

    def admin(self, method, path, headers=None):
        """A request from the moderator page (cookie + CSRF token), or with `headers` instead."""
        return self.http.request(method, path, headers=headers or self.mod)

    def test_moderator_role_required(self):
        self.assertEqual(self.admin("GET", "/api/admin/summary")[0], 200)
        user_page = dict(zip(("Cookie", "X-CSRF-Token"), self.web_session()))
        for headers in (bearer(self.bat), user_page):
            for method, path in (("GET", "/api/admin/summary"), ("GET", "/api/admin/users"),
                                 ("POST", "/api/admin/users/1/ban"), ("GET", "/api/admin/queue"),
                                 ("GET", "/api/admin/queue?kind=fixes"), ("GET", "/api/admin/queue?kind=reported"),
                                 ("GET", "/api/admin/fixes/1/photo"), ("POST", "/api/admin/fixes/1/approve"),
                                 ("POST", "/api/admin/fixes/1/reject"), ("POST", "/api/admin/fixes/1/dismiss"),
                                 ("POST", "/api/admin/issues/1/reopen"), ("POST", "/api/admin/issues/1/keep")):
                status, body, _ = self.admin(method, path, headers)
                self.assertEqual((status, body["error"]), (403, "not_moderator"), path)
        with mock.patch.dict(os.environ, {"ZASYA_ADMIN_TOKEN": "retired-shared-token-123456"}):
            self.assertEqual(self.admin("GET", "/api/admin/summary", bearer("retired-shared-token-123456"))[1]["error"],
                             "auth_required")

    def test_user_search(self):
        self.signup("Батаа", "bataa@Mail.example.mn")
        self.signup("under_score", "us@example.mn")
        self.assertEqual(self.upload(self.bat)[0], 201)

        def names(q):
            status, body, _ = self.admin("GET", "/api/admin/users?q=" + quote(q, safe="%"))
            self.assertEqual(status, 200)
            return [u["username"] for u in body["items"]]

        self.assertEqual(names(""), ["under_score", "Батаа", "Bat", "Moder"])  # newest first
        self.assertEqual(names("БАТ"), ["Батаа"])                               # any case, Cyrillic too
        self.assertEqual(sorted(names("bat")), ["Bat", "Батаа"])                # username or email
        self.assertEqual(names("MAIL.EXAMPLE"), ["Батаа"])
        self.assertEqual(names("_"), ["under_score"])                           # _ and % are literal
        self.assertEqual(names("%25"), [])
        self.assertEqual(names("%27%20OR%201%3D1--"), [])
        item = self.admin("GET", "/api/admin/users?q=Bat%40")[1]["items"][0]
        self.assertEqual(item, {**item, "username": "Bat", "email": "bat@example.mn", "role": "user",
                                "email_verified": True, "banned": False, "report_count": 1})
        self.assertNotIn("password_hash", item)
        with server.db() as conn:
            for n in range(60):
                auth.create_user(conn, f"many{n}", f"many{n}@example.mn", "x")
        self.assertEqual(len(names("many")), 50)

    def test_ban_and_unban(self):
        bat_id = self.user("Bat")["id"]
        status, body, _ = self.upload(self.bat)
        cookie, _ = self.web_session()
        status, body, _ = self.admin("POST", f"/api/admin/users/{bat_id}/ban")
        self.assertEqual((status, body["ok"], body["user"]["banned"]), (200, True, True))
        self.assertEqual(self.get("/api/auth/me", bearer(self.bat))[0], 401)   # signed out everywhere
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)
        self.assertEqual(self.login()[1]["error"], "account_banned")
        item = self.admin_queue_item()
        self.assertEqual(item["reporter"], {"id": bat_id, "username": "Bat", "banned": True})
        status, body, _ = self.admin("POST", f"/api/admin/users/{bat_id}/unban")
        self.assertEqual((status, body["user"]["banned"]), (200, False))
        self.assertEqual(self.upload(self.app_token())[0], 201)

    def admin_queue_item(self):
        with server.db() as conn:
            conn.execute("UPDATE reports SET moderation = 'unchecked'")
        return self.admin("GET", "/api/admin/queue?kind=unchecked")[1]["items"][0]

    def test_moderators_cannot_be_banned(self):
        mod_id = self.user("Moder")["id"]
        status, body, _ = self.admin("POST", f"/api/admin/users/{mod_id}/ban")
        self.assertEqual((status, body["error"]), (403, "cannot_ban_moderator"))
        self.assertEqual(self.admin("POST", "/api/admin/users/9999/ban")[1]["error"], "not_found")
        self.assertEqual(self.admin("POST", "/api/admin/users/9999/unban")[0], 404)
        self.assertEqual(self.get("/api/auth/me", self.mod)[0], 200)

    def test_moderator_page_with_cookie(self):
        cookie, csrf = self.web_session("Moder")
        self.assertEqual(self.upload(self.bat)[0], 201)
        with server.db() as conn:
            conn.execute("UPDATE reports SET moderation = 'unchecked'")
        status, body, res = self.get("/api/admin/queue?kind=unchecked", {"Cookie": cookie})
        self.assertEqual((status, res.getheader("Cache-Control")), (200, "no-store"))
        report_id = body["items"][0]["report_id"]
        status, photo, _ = self.get(f"/api/admin/reports/{report_id}/photo", {"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertEqual(self.post(f"/api/admin/reports/{report_id}/approve", {},
                                   {"Cookie": cookie, "X-CSRF-Token": csrf})[0], 200)
        # losing the role signs the moderator out
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(server.cli_remove_moderator("Moder"), 0)
        self.assertEqual(self.get("/api/admin/summary", {"Cookie": cookie})[0], 401)


# ---------------------------------------------------------------- password reset and change

class PasswordResetTests(AuthCase):
    def test_request_is_generic(self):
        self.signup()
        self.mails.clear()
        answers = [self.post("/api/auth/password-reset/request", {"email": e})[:2]
                   for e in ("nobody@example.mn", "BAT@example.mn")]
        self.assertEqual(answers, [(200, {"ok": True})] * 2)
        (to, subject, text), = self.mails  # only the real account gets an email
        self.assertEqual(to, "bat@example.mn")
        self.assertIn("Reset your password", subject)
        self.assertRegex(text, r"https://zasya\.example/account\.html#reset=[A-Za-z0-9_-]{43}\n")

    def test_link_uses_public_url_not_the_host_header(self):
        self.signup()
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"},
                  {"Host": "evil.example", "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"})
        text = self.mails[-1][2]
        self.assertIn(f"{PUBLIC}/account.html#reset=", text)
        self.assertNotIn("evil", text)
        with mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": ""}):
            self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"}, {"Host": "evil.example"})
        self.assertIn(f"http://localhost:{server.SERVER_PORT}/account.html#reset=", self.mails[-1][2])
        with mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": "javascript:alert(1)//"}):
            self.assertEqual(server.public_url(), f"http://localhost:{server.SERVER_PORT}")

    def test_sending_never_slows_the_answer(self):
        self.signup()
        release = threading.Event()
        started = threading.Event()

        def slow_smtp(to, subject, body):
            started.set()
            release.wait(10)

        with mock.patch.object(mailer, "deliver", slow_smtp):
            t0 = time.monotonic()
            status = self.http.request("POST", "/api/auth/password-reset/request", {"email": "bat@example.mn"})[0]
            took = time.monotonic() - t0
            self.assertTrue(started.wait(5))
            release.set()
            server.wait_background()
        self.assertEqual(status, 200)
        self.assertLess(took, 2)

    def test_confirm(self):
        user_id = self.signup(verify=False)  # a reset link also confirms the email
        app = self.app_token()
        cookie, _ = self.web_session()
        for _ in range(5):
            self.login("Bat", "Wrong-pass-1")
        self.assertEqual(self.login()[0], 423)
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})
        token = self.link("reset")
        status, body, _ = self.post("/api/auth/password-reset/confirm", {"token": token, "password": "weak"})
        self.assertEqual((status, body["error"]), (400, "weak_password"))
        status, body, _ = self.post("/api/auth/password-reset/confirm", {"token": token, "password": "no-digits-here"})
        self.assertEqual(body["failed"], ["number"])
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": token, "password": PW2})[:2],
                         (200, {"ok": True}))
        self.assertEqual(self.get("/api/auth/me", bearer(app))[0], 401)          # all sessions ended
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)
        self.assertEqual(self.login()[1]["error"], "invalid_credentials")        # lock lifted, old password gone
        status, body, _ = self.login("Bat", PW2)
        self.assertEqual((status, body["user"]["email_verified"]), (200, True))
        self.assertEqual(self.user("Bat")["id"], user_id)
        status, body, _ = self.post("/api/auth/password-reset/confirm", {"token": token, "password": PW})
        self.assertEqual((status, body["error"]), (400, "token_invalid"))         # single use

    def test_reset_links_expire_and_replace_each_other(self):
        self.signup()
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})
        old = self.link("reset")
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})
        new = self.link("reset")
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": old, "password": PW2})[0], 400)
        self.clock.advance(hours=1)
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": new, "password": PW2})[1]["error"],
                         "token_invalid")
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": auth.new_token(), "password": PW2})[0],
                         400)
        self.assertEqual(self.login()[0], 200)  # nothing changed

    def test_request_limits(self):
        self.signup()
        self.mails.clear()
        for _ in range(4):
            self.assertEqual(self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})[0], 200)
        self.assertEqual(len(self.mails), 3)  # 3 reset emails an hour to one address (confirmations apart)
        self.assertEqual(self.post("/api/auth/password-reset/request", {"email": "a@example.mn"})[0], 200)
        self.assertEqual(self.post("/api/auth/password-reset/request", {"email": "a@example.mn"})[1]["error"],
                         "rate_limited")

    def test_sign_ups_with_the_address_cannot_use_up_the_reset_emails(self):
        """Someone signs up 3 times with Bat's address and locks Bat's account with 5 wrong
        passwords. The lockout's way out, "Forgot password", must still reach Bat: sign-up
        notices and confirmation requests have budgets of their own."""
        self.signup()
        self.mails.clear()
        for n in range(3):
            self.post("/api/auth/register", {"username": f"Noise{n}", "email": "bat@example.mn", "password": PW,
                                             "accept_terms": True}, ip="203.0.113.50")
            self.post("/api/auth/resend-verification", {"email": "bat@example.mn"}, ip="203.0.113.51")
        for _ in range(5):
            self.login("Bat", "Wrong-pass-1", ip="203.0.113.50")
        self.assertEqual(self.login()[0], 423)
        self.assertEqual(len(self.mails), 1)  # one "someone tried to sign up" notice a day
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"}, ip="198.51.100.7")
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": self.link("reset"), "password": PW2})[0], 200)
        self.assertEqual(self.login("Bat", PW2)[0], 200)


class ChangePasswordTests(AuthCase):
    def test_change(self):
        self.signup()
        token, other = self.app_token(), self.app_token()
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})
        reset = self.link("reset")
        h = bearer(token)
        status, body, _ = self.post("/api/auth/change-password", {"current_password": PW, "new_password": "abcdefghij"}, h)
        self.assertEqual((status, body["error"], body["failed"]), (400, "weak_password", ["number"]))
        status, body, _ = self.post("/api/auth/change-password", {"current_password": "Wrong-1!x", "new_password": PW2}, h)
        self.assertEqual((status, body["error"]), (401, "invalid_credentials"))
        self.assertEqual(self.post("/api/auth/change-password", {"current_password": PW, "new_password": PW2}, h)[:2],
                         (200, {"ok": True}))
        self.assertEqual(self.get("/api/auth/me", h)[0], 200)                     # this session stays
        self.assertEqual(self.get("/api/auth/me", bearer(other))[0], 401)         # the others end
        self.assertEqual(self.login()[0], 401)
        self.assertEqual(self.login("Bat", PW2)[0], 200)
        self.assertEqual(self.post("/api/auth/password-reset/confirm", {"token": reset, "password": PW})[0], 400)
        self.assertEqual(self.post("/api/auth/change-password", {"current_password": PW2, "new_password": PW})[1]["error"],
                         "auth_required")

    def test_wrong_current_password_counts_towards_the_lock(self):
        self.signup()
        h = bearer(self.app_token())
        answers = [self.post("/api/auth/change-password", {"current_password": "Wrong-1!x", "new_password": PW2}, h)[0]
                   for _ in range(6)]
        self.assertEqual(answers, [401] * 4 + [423] * 2)
        self.assertEqual(self.login()[0], 423)
        self.assertEqual(self.get("/api/auth/me", h)[0], 200)  # a lock doesn't end the session


class RaceTests(AuthCase):
    """A sign-in checks the password outside DB_LOCK (the real hash takes ~0.3 s). A password
    reset or a ban that lands in that moment must not leave the sign-in with a session: the
    reset is the documented way to lock someone out of an account."""

    def login_while(self, meanwhile, identifier="Bat"):
        real = server.check_password

        def check(key, ip, user, password):
            real(key, ip, user, password)
            if user is not None:
                meanwhile(user)  # between the password check and the new session

        with mock.patch.object(server, "check_password", check):
            return self.login(identifier)

    def test_password_reset_during_sign_in(self):
        self.signup()

        def reset(user):  # what a reset writes (without waiting for the account's turn)
            with server.DB_LOCK, server.db() as conn:
                auth.set_password(conn, user["id"], auth.hash_password(PW2), verified=True)
                auth.revoke_sessions(conn, user["id"])

        status, body, _ = self.login_while(reset)
        self.assertEqual((status, body["error"]), (401, "invalid_credentials"))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions")[0][0], 0)
        self.assertEqual(self.login("Bat", PW2)[0], 200)

    def test_ban_during_sign_in(self):
        self.signup()

        def ban(user):
            with server.DB_LOCK, server.db() as conn:
                server.admin_set_banned(conn, user["id"], True)

        status, body, _ = self.login_while(ban)
        self.assertEqual((status, body["error"]), (403, "account_banned"))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions")[0][0], 0)

    def test_reset_waits_for_a_sign_in_in_progress(self):
        """A reset takes the account's turn, as sign-in and password change do: a sign-in that
        already checked the old password finishes first, and the reset then signs it out."""
        self.signup()
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})
        token, user, done = self.link("reset"), self.user("Bat"), []

        def reset():
            done.append(self.http.request("POST", "/api/auth/password-reset/confirm", {"token": token, "password": PW2})[0])

        with auth.one_at_a_time(auth.lock_key(user, None)):  # a sign-in holding the account's turn
            thread = threading.Thread(target=reset)
            thread.start()
            thread.join(1.5)
            self.assertEqual(done, [])  # the reset waits
            with server.DB_LOCK, server.db() as conn:
                auth.create_session(conn, user["id"], "app")  # the sign-in's session
        thread.join(30)
        self.assertEqual(done, [200])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM sessions")[0][0], 0)  # ended by the reset

    def test_real_sign_ins_racing_a_reset(self):
        """End to end, with a slow hash: sign-ins in a loop with the old password while the owner
        resets it. No session made with the old password survives."""
        self.signup()
        real = auth._derive

        def slow(*args):
            time.sleep(0.05)
            return real(*args)

        stop, tokens = threading.Event(), []

        def attacker():
            while not stop.is_set():
                status, body, _ = self.http.request("POST", "/api/auth/login", {
                    "identifier": "Bat", "password": PW, "client": "app"}, {"X-Forwarded-For": "10.7.7.7"})
                if status == 200:
                    tokens.append(body["token"])

        with mock.patch.object(auth, "_derive", slow):
            threads = [threading.Thread(target=attacker) for _ in range(3)]
            for t in threads:
                t.start()
            deadline = time.monotonic() + 10
            while len(tokens) < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})
            self.assertEqual(self.post("/api/auth/password-reset/confirm",
                                       {"token": self.link("reset"), "password": PW2})[0], 200)
            stop.set()
            for t in threads:
                t.join(30)
        self.assertTrue(tokens)  # the loop did sign in before the reset
        alive = [t for t in tokens if self.get("/api/auth/me", bearer(t))[0] == 200]
        self.assertEqual(alive, [])


# ---------------------------------------------------------------- headers, secrets

class HeaderTests(AuthCase):
    def test_csv_links_use_the_public_url(self):
        """The CSV's links come from ZASYA_PUBLIC_URL, never from the Host / X-Forwarded-Proto
        headers anyone can send (a cache in front could hand such a file to others)."""
        with server.db() as conn:
            server.create_demo_report(conn, report_body())
        status, raw, _ = self.get("/api/issues.csv?status=all", {"Host": "evil.example",
                                                                 "X-Forwarded-Proto": "javascript:alert(1)//"})
        text = raw.decode("utf-8-sig")
        self.assertEqual(status, 200)
        self.assertIn(f",{PUBLIC}/#issue=1,", text)
        self.assertNotIn("evil", text)
        self.assertNotIn("javascript", text)

    def test_html_pages(self):
        for path in ("/", "/admin.html", "/account.html", "/embed.html"):
            if not os.path.isfile(os.path.join(WEB_DIR, path.strip("/") or "index.html")):
                continue
            status, _, res = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(res.getheader("Content-Security-Policy"), server.csp())
            self.assertEqual(res.getheader("X-Frame-Options"), "DENY")
            self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(res.getheader("Referrer-Policy"), "no-referrer")
        policy = server.csp()
        self.assertEqual(policy, "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                 "font-src 'self'; img-src 'self' data: blob: https://*.tile.openstreetmap.org; "
                                 "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
                                 "frame-ancestors 'none'")
        for host in ("cdnjs", "googleapis", "gstatic", "https://*;", "* "):
            self.assertNotIn(host, policy)

    def test_pages_load_nothing_from_other_hosts(self):
        """Leaflet, its marker clusters and the fonts are served from web/vendor and web/fonts (the
        CSP allows scripts, styles and fonts from this server only): no page, script or style sheet
        refers to a CDN or Google Fonts, and every script and style sheet a page loads exists."""
        vendor = os.path.join(WEB_DIR, "vendor")
        for folder, _, names in os.walk(WEB_DIR):
            if folder.startswith(vendor):
                continue  # the libraries' own code: comments may name any website
            for name in names:
                if not name.endswith((".html", ".js", ".css")):
                    continue
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                for host in ("fonts.googleapis.com", "fonts.gstatic.com", "cdnjs.cloudflare.com", "unpkg.com",
                             "jsdelivr"):
                    self.assertNotIn(host, text, path)
        for name in os.listdir(WEB_DIR):
            if not name.endswith(".html"):
                continue
            with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
                html = f.read()
            refs = re.findall(r"<script\b[^>]*\bsrc=\"([^\"]+)\"", html)
            refs += re.findall(r"<link\b[^>]*\bhref=\"([^\"]+)\"", html)
            for ref in refs:
                self.assertNotRegex(ref, r"^(https?:)?//", f"{name}: {ref}")
                local = ref.split("?")[0].split("#")[0].lstrip("/")
                if local == "config.js":  # made by the server (client_config_js)
                    continue
                self.assertTrue(os.path.isfile(os.path.join(WEB_DIR, local)), f"{name}: {ref} is missing")

    def test_pages_have_no_inline_scripts(self):
        """The CSP blocks inline scripts and on...= handlers, so the pages must not use any."""
        for name in os.listdir(WEB_DIR):
            if name.endswith(".html"):
                with open(os.path.join(WEB_DIR, name), encoding="utf-8") as f:
                    html = f.read()
                self.assertEqual(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html), [], name)
                self.assertEqual(re.findall(r"<[^>]+\son[a-z]+\s*=", html, re.I), [], name)
                self.assertNotIn("javascript:", html, name)

    def test_api_headers(self):
        status, _, res = self.get("/api/meta")
        self.assertEqual((res.getheader("X-Content-Type-Options"), res.getheader("Referrer-Policy")),
                         ("nosniff", "no-referrer"))
        self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))  # other sites' scripts can't read it
        self.assertIsNone(res.getheader("Strict-Transport-Security"))  # plain HTTP, no proxy: no HSTS
        self.assertIsNone(res.getheader("Content-Security-Policy"))
        for method, path in (("GET", "/api/auth/me"), ("POST", "/api/auth/login"), ("GET", "/api/admin/summary"),
                             ("GET", "/api/auth/nothing"), ("GET", "/api/%61dmin/summary")):
            status, _, res = self.http.request(method, path, {} if method == "POST" else None)
            self.assertIn(status, (400, 401, 404), path)
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"), path)
            self.assertEqual(res.getheader("Cache-Control"), "no-store", path)
            self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff", path)

    def test_error_pages_of_http_server(self):
        s = socket.create_connection(("127.0.0.1", self.http.port), timeout=10)
        s.sendall(b"BREW / HTTP/1.1\r\nHost: x\r\n\r\n")
        data = b""
        while chunk := s.recv(65536):
            data += chunk
        s.close()
        head = data.split(b"\r\n\r\n")[0].decode("latin-1")
        self.assertIn(" 501 ", head.splitlines()[0])
        self.assertIn("X-Content-Type-Options: nosniff", head)
        self.assertIn("Content-Security-Policy: default-src 'self'", head)


class SecretsTests(AuthCase):
    def test_no_password_hash_or_token_leaks(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            mod = self.moderator()
            self.signup()
            self.login("Bat", "Wrong-pass-1")
            self.login("ghost", "Ghost-pass-1")
            status, body, _ = self.login()
            app = body["token"]
            status, body, web_res = self.login(client="web")
            web = cookie_parts(web_res.getheader("Set-Cookie"))[1]
            csrf = body["csrf_token"]
            self.get("/api/auth/me", bearer(app))
            self.get("/api/auth/me", {"Cookie": f"zasya_session={web}"})
            self.post("/api/auth/change-password", {"current_password": PW, "new_password": PW2}, bearer(app))
            self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})
            self.post("/api/auth/password-reset/confirm", {"token": self.link("reset"), "password": PW})
            self.assertEqual(self.get("/api/admin/users", mod)[0], 200)
            self.get("/api/admin/users?q=bat", mod)
            self.post("/api/auth/register", {"username": "Bat", "email": "bat@example.mn", "password": PW,
                                             "accept_terms": True})
        email_tokens = [m.group(2) for _, _, text in self.mails for m in [LINK_RE.search(text)] if m]
        self.assertGreaterEqual(len(email_tokens), 3)
        hashes = [r[0] for r in self.rows("SELECT password_hash FROM users")]
        stored = [r[0] for r in self.rows("SELECT token_hash FROM sessions UNION SELECT token_hash FROM auth_tokens")]
        logs = "\n".join(self.log) + out.getvalue() + err.getvalue()

        for status, headers, raw in self.http.seen:
            text = raw.decode("utf-8", "replace") + "\n" + "\n".join(f"{k}: {v}" for k, v in headers)
            for secret in [PW, PW2, "Wrong-pass-1", "Ghost-pass-1"] + hashes + stored + email_tokens:
                self.assertNotIn(secret, text)
            if app in text:  # the app token only in its own login answer
                self.assertEqual(json.loads(raw).get("token"), app)
            if web in text:  # the web token only ever in a Set-Cookie header
                self.assertNotIn(web, raw.decode("utf-8", "replace"))
        self.assertNotIn("password_hash", json.dumps([r[2].decode("utf-8", "replace") for r in self.http.seen]))
        for secret in [PW, PW2, "Wrong-pass-1", "Ghost-pass-1", app, web, csrf] + hashes + stored + email_tokens:
            self.assertNotIn(secret, logs)
        # the database file itself holds no plain password or token
        with server.db() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        with open(server.DB_PATH, "rb") as f:
            data = f.read()
        for secret in [PW, PW2, app, web] + email_tokens:
            self.assertNotIn(secret.encode(), data)


# ---------------------------------------------------------------- command line

class CliTests(AuthCase):
    def run_cli(self, fn, *args, inputs=(), passwords=()):
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=list(inputs)), \
                mock.patch.object(server.getpass, "getpass", side_effect=list(passwords)), \
                contextlib.redirect_stdout(out):
            code = fn(*args)
        return code, out.getvalue()

    def test_create_moderator(self):
        self.signup("Taken", "taken@example.mn")
        code, out = self.run_cli(
            server.cli_create_moderator,
            inputs=["x", "taken", "Moder.One", "not-an-email", "TAKEN@example.mn", "mod@example.mn"],
            passwords=["!!!", "Moder-no-digits", "Str0ng!Passw0rd", "Different-1!", "Str0ng!Passw0rd", "Str0ng!Passw0rd"])
        self.assertEqual(code, 0, out)
        self.assertIn("This username is taken.", out)
        self.assertIn("An account with this email exists", out)
        self.assertIn("The password needs: 8-128 characters; a letter; a number", out)
        self.assertIn("The password needs: a number", out)
        self.assertIn("The passwords don't match.", out)
        self.assertIn(f"Moderator Moder.One created. Sign in at {PUBLIC}/admin.html", out)
        self.assertNotIn("Str0ng!Passw0rd", out)
        user = self.user("Moder.One")
        self.assertEqual((user["role"], user["email_verified"], user["email"]), ("moderator", 1, "mod@example.mn"))
        cookie, csrf = self.web_session("mod@example.mn", "Str0ng!Passw0rd")
        self.assertEqual(self.get("/api/admin/summary", {"Cookie": cookie})[0], 200)

    def test_create_moderator_can_be_cancelled(self):
        code, out = self.run_cli(server.cli_create_moderator, inputs=["Moder", EOFError()])
        self.assertEqual(code, 1)
        self.assertIn("Cancelled", out)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 0)

    def test_make_remove_and_list(self):
        self.signup()
        self.signup("Tuya", "tuya@example.mn", verify=False)
        self.assertEqual(self.run_cli(server.cli_list_moderators)[1].count("No moderator accounts yet"), 1)
        before_app, (before_web, _) = self.app_token(), self.web_session()
        code, out = self.run_cli(server.cli_make_moderator, "BAT")
        self.assertEqual((code, self.user("Bat")["role"]), (0, "moderator"))
        # the sessions from before (the website's 'user' one lasts 30 days) end with the new role
        self.assertIn(f"Bat is now a moderator. The account was signed out everywhere; sign in again at "
                      f"{PUBLIC}/admin.html", out)
        self.assertEqual(self.get("/api/auth/me", bearer(before_app))[0], 401)
        self.assertEqual(self.get("/api/auth/me", {"Cookie": before_web})[0], 401)
        code, out = self.run_cli(server.cli_make_moderator, "Tuya")
        self.assertIn("has not confirmed its email", out)
        self.assertEqual(self.run_cli(server.cli_make_moderator, "nobody")[0], 1)
        code, out = self.run_cli(server.cli_list_moderators)
        self.assertIn("Bat", out)
        self.assertIn("tuya@example.mn", out)
        self.assertIn("(email not confirmed)", out)
        self.assertNotIn("pbkdf2", out)
        token = self.app_token()
        cookie, _ = self.web_session()
        self.assertEqual(self.get("/api/admin/summary", {"Cookie": cookie})[0], 200)
        code, out = self.run_cli(server.cli_remove_moderator, "Bat")
        self.assertEqual((code, self.user("Bat")["role"]), (0, "user"))
        self.assertEqual(self.get("/api/auth/me", bearer(token))[0], 401)  # signed out everywhere
        self.assertEqual(self.get("/api/auth/me", {"Cookie": cookie})[0], 401)
        self.assertEqual(self.run_cli(server.cli_remove_moderator, "Bat")[0], 0)
        with server.db() as conn:
            conn.execute("UPDATE users SET banned = 1 WHERE username = 'Bat'")
        self.assertEqual(self.run_cli(server.cli_make_moderator, "Bat")[0], 1)

    def test_main_runs_commands_without_starting_the_server(self):
        self.addCleanup(setattr, server, "SERVER_PORT", server.SERVER_PORT)
        with mock.patch.object(server, "Server", side_effect=AssertionError("server started")), \
                mock.patch.object(sys, "argv", ["server.py", "--list-moderators", "--port", "8123"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(SystemExit) as done:
                server.main()
        self.assertEqual(done.exception.code, 0)
        self.assertIn("No moderator accounts yet", out.getvalue())
        with mock.patch.object(sys, "argv", ["server.py", "--create-moderator", "--password", "x"]), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as done:
                server.main()  # passwords are never command-line arguments
        self.assertEqual(done.exception.code, 2)

    def test_cyrillic_names_when_output_is_redirected(self):
        """Piped or redirected, Python on Windows writes cp1252, which has no Cyrillic. The
        commands must still finish normally instead of ending in a traceback after the change."""
        self.signup("Өлзий", "ulzii@example.mn")
        self.addCleanup(setattr, server, "SERVER_PORT", server.SERVER_PORT)
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        for argv in (["--make-moderator", "Өлзий"], ["--list-moderators"], ["--remove-moderator", "Өлзий"]):
            with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "argv", ["server.py", *argv]):
                with self.assertRaises(SystemExit) as done:
                    server.main()
            self.assertEqual(done.exception.code, 0, argv)
        out.flush()
        text = raw.getvalue().decode("cp1252")
        escaped = "Өлзий".encode("ascii", "backslashreplace").decode()
        self.assertIn(f"{escaped} is now a moderator.", text)
        self.assertIn(f"{escaped} is no longer a moderator", text)
        self.assertEqual(text.count("ulzii@example.mn"), 1)  # listed
        self.assertEqual(self.user("Өлзий")["role"], "user")


# ---------------------------------------------------------------- mailer

class MailerTests(unittest.TestCase):
    SMTP_ENV = {"ZASYA_SMTP_HOST": "smtp.example.mn", "ZASYA_SMTP_USER": "zasya@example.mn",
                "ZASYA_SMTP_PASSWORD": "app-password-123", "ZASYA_SMTP_FROM": "Zasya <no-reply@example.mn>"}

    def test_dev_mode_prints_the_email(self):
        self.assertFalse(mailer.enabled())
        self.assertIn("DEV mode", mailer.status()[1])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertTrue(mailer.deliver("bat@example.mn", *mailer.verification_email("http://x/account.html#verify=abc")))
        text = out.getvalue()
        self.assertIn("[DEV EMAIL: SMTP not configured]", text)
        self.assertIn("To:      bat@example.mn", text)
        self.assertIn("http://x/account.html#verify=abc", text)

    def test_texts_are_bilingual(self):
        for subject, body in (mailer.verification_email("L"), mailer.reset_email("L"), mailer.account_exists_email("L")):
            mn, en = body.split("\n--\n")
            self.assertRegex(mn, "[а-яөү]")
            self.assertNotRegex(en, "[а-яөү]")
            self.assertIn("L", mn)
            self.assertIn("L", en)
            self.assertIn(" / ", subject)

    def test_starttls_with_certificate_checks(self):
        smtp = mock.MagicMock()
        with mock.patch.dict(os.environ, self.SMTP_ENV), mock.patch.object(smtplib, "SMTP", return_value=smtp) as cls:
            self.assertEqual(mailer.status(), (True, "smtp.example.mn:587 (STARTTLS), from Zasya <no-reply@example.mn>"))
            self.assertTrue(mailer.deliver("bat@example.mn", *mailer.reset_email("https://z/account.html#reset=t")))
        self.assertEqual(cls.call_args[0], ("smtp.example.mn", 587))
        context = smtp.starttls.call_args.kwargs["context"]
        self.assertIsInstance(context, ssl.SSLContext)
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_REQUIRED, True))
        smtp.login.assert_called_once_with("zasya@example.mn", "app-password-123")
        msg = smtp.send_message.call_args[0][0]
        self.assertEqual((msg["To"], msg["From"]), ("bat@example.mn", "Zasya <no-reply@example.mn>"))
        self.assertIn("https://z/account.html#reset=t", msg.get_content())
        # the envelope recipient is exactly the stored address, not whatever the To header parses as
        self.assertEqual(smtp.send_message.call_args.kwargs["to_addrs"], ["bat@example.mn"])

    def test_smtp_settings_with_a_mistake_send_nothing_and_print_nothing(self):
        """DEV mode (emails printed) only without ZASYA_SMTP_HOST. A host with a typo elsewhere
        used to switch to DEV mode too, and a live server wrote working reset links into its
        window / log while telling people to check their email."""
        wrong_settings = (
            ({"ZASYA_SMTP_SECURITY": "tls"}, "must be starttls or ssl, not 'tls'"),
            ({"ZASYA_SMTP_SECURITY": "none"}, "must be starttls or ssl, not 'none'"),
            ({"ZASYA_SMTP_USER": "", "ZASYA_SMTP_FROM": ""}, "ZASYA_SMTP_FROM (or ZASYA_SMTP_USER) is not set"),
        )
        for change, reason in wrong_settings:
            lines, out = [], io.StringIO()
            with mock.patch.dict(os.environ, {**self.SMTP_ENV, **change}), \
                    mock.patch.object(smtplib, "SMTP") as plain, mock.patch.object(smtplib, "SMTP_SSL") as tls, \
                    mock.patch.object(mailer, "log", lines.append), contextlib.redirect_stdout(out):
                on, why = mailer.status()
                self.assertFalse(mailer.deliver("victim@example.mn", "s", "open #reset=SECRET-TOKEN-123"))
                data = tempfile.mkdtemp(dir=TMP)
                use_data_dir(data)
                server.account_report(8123)  # the startup log says so
            self.assertFalse(on)
            self.assertIn(reason, why)
            self.assertIn("NO email is sent", why)
            self.assertNotIn("DEV", why)
            (line,) = lines
            self.assertIn(reason, line)
            self.assertIn("v***@example.mn", line)
            for secret in ("SECRET-TOKEN-123", "victim@"):
                self.assertNotIn(secret, line)
                self.assertNotIn(secret, out.getvalue())
            self.assertIn(f"WARNING: ZASYA_SMTP", out.getvalue())
            plain.assert_not_called()
            tls.assert_not_called()

    def test_refused_recipient_is_logged_masked(self):
        lines = []
        smtp = mock.MagicMock()
        smtp.send_message.side_effect = smtplib.SMTPRecipientsRefused(
            {"batbayar.private@example.com": (550, b"5.1.1 <batbayar.private@example.com>: no such user")})
        with mock.patch.dict(os.environ, self.SMTP_ENV), mock.patch.object(smtplib, "SMTP", return_value=smtp), \
                mock.patch.object(mailer, "log", lines.append):
            self.assertFalse(mailer.deliver("batbayar.private@example.com", "s", "b"))
        (line,) = lines
        self.assertIn("SMTPRecipientsRefused", line)
        self.assertIn("b***@example.com", line)
        self.assertNotIn("batbayar", line)
        self.assertEqual(mailer.mask_addresses("from <x.y@a.mn>, 'o'hara@b.mn' and c@d.mn", "o'hara@b.mn"),
                         "from <x***@a.mn>, 'o***@b.mn' and c***@d.mn")

    def test_ssl_mode(self):
        smtp = mock.MagicMock()
        env = {**self.SMTP_ENV, "ZASYA_SMTP_SECURITY": "ssl"}
        with mock.patch.dict(os.environ, env), mock.patch.object(smtplib, "SMTP_SSL", return_value=smtp) as cls:
            self.assertTrue(mailer.deliver("bat@example.mn", "s", "b"))
        self.assertEqual(cls.call_args[0], ("smtp.example.mn", 465))
        self.assertIsInstance(cls.call_args.kwargs["context"], ssl.SSLContext)
        smtp.starttls.assert_not_called()

    def test_failures_are_logged_without_the_password(self):
        lines = []
        smtp = mock.MagicMock()
        smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected app-password-123")
        with mock.patch.dict(os.environ, self.SMTP_ENV), mock.patch.object(smtplib, "SMTP", return_value=smtp), \
                mock.patch.object(mailer, "log", lines.append):
            self.assertFalse(mailer.deliver("bat@example.mn", "s", "b"))
        (line,) = lines
        self.assertIn("SMTPAuthenticationError", line)
        self.assertIn("b***@example.mn", line)
        self.assertNotIn("app-password-123", line)
        self.assertNotIn("bat@example.mn", line)
        # a server without STARTTLS gets nothing
        smtp = mock.MagicMock()
        smtp.starttls.side_effect = smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")
        with mock.patch.dict(os.environ, self.SMTP_ENV), mock.patch.object(smtplib, "SMTP", return_value=smtp), \
                mock.patch.object(mailer, "log", lines.append):
            self.assertFalse(mailer.deliver("bat@example.mn", "s", "b"))
        smtp.send_message.assert_not_called()
        smtp.login.assert_not_called()


# ---------------------------------------------------------------- database

class SchemaTests(unittest.TestCase):
    def test_old_database_gains_accounts(self):
        """A database from before accounts (no users table, no user_id columns) migrates in
        place and keeps its reports and counts."""
        data = tempfile.mkdtemp(dir=TMP)
        path = os.path.join(data, "zasya.db")
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE issues (id INTEGER PRIMARY KEY AUTOINCREMENT, lat REAL NOT NULL, lng REAL NOT NULL,
                province TEXT NOT NULL, district TEXT, status TEXT NOT NULL DEFAULT 'open',
                report_count INTEGER NOT NULL DEFAULT 0, like_count INTEGER NOT NULL DEFAULT 0,
                fixed_votes INTEGER NOT NULL DEFAULT 0, is_demo INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, fixed_at TEXT, hidden INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT,
                issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE, photo TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', lat REAL NOT NULL, lng REAL NOT NULL, accuracy REAL,
                device_id TEXT NOT NULL, created_at TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '',
                hidden INTEGER NOT NULL DEFAULT 0, hidden_reason TEXT, moderation TEXT NOT NULL DEFAULT 'skipped',
                faces_blurred INTEGER NOT NULL DEFAULT 0, reviewed INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE rejections (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, reason TEXT NOT NULL,
                lat REAL, lng REAL, province TEXT, district TEXT, device_id TEXT NOT NULL, ip TEXT NOT NULL);
            INSERT INTO issues (lat, lng, province, report_count, created_at, updated_at)
                VALUES (47.9, 106.9, 'Ulaanbaatar', 2, 't', 't');
            INSERT INTO reports (issue_id, photo, lat, lng, device_id, created_at) VALUES
                (1, 'a.jpg', 47.9, 106.9, 'phone-a', 't'), (1, 'b.jpg', 47.9, 106.9, 'phone-b', 't'),
                (1, 'c.jpg', 47.9, 106.9, 'phone-a', 't');
            INSERT INTO rejections (created_at, reason, device_id, ip) VALUES ('t', 'unclear', 'd', 'i');
        """)
        conn.close()
        use_data_dir(data)
        server.init_db()  # twice: nothing more happens
        with server.db() as conn:
            self.assertIn("user_id", {r["name"] for r in conn.execute("PRAGMA table_info(reports)")})
            self.assertIn("user_id", {r["name"] for r in conn.execute("PRAGMA table_info(rejections)")})
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertTrue({"users", "sessions", "auth_tokens", "login_failures", "username_reservations"} <= tables)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reports WHERE user_id IS NULL").fetchone()[0], 3)
            server.refresh_counts(conn, 1)  # old reports still count per device
            self.assertEqual(conn.execute("SELECT report_count FROM issues").fetchone()[0], 2)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(users)")}
            self.assertEqual(set(cols), {"id", "username", "username_key", "email", "email_key", "password_hash",
                                         "role", "email_verified", "banned", "created_at", "updated_at",
                                         "last_login_at", "password_changed_at", "terms_accepted_at", "is_reviewer",
                                 "ban_reason", "ban_note"})
            with self.assertRaises(sqlite3.IntegrityError):  # the role is checked by the database too
                conn.execute("""INSERT INTO users (username, username_key, email, email_key, password_hash, role,
                                created_at, updated_at, password_changed_at) VALUES ('a','a','a','a','x','admin','t','t','t')""")

    def test_retired_tags_old_fixed_issues_and_bad_accuracy(self):
        """A database from before the fix photos and before two tags were retired: reports tagged
        'flooding' or 'stray-dogs' get 'other' (issue tags follow, counts don't change), an issue the
        old votes closed stays Fixed with one 'votes' claim for the moderators (a demo one gets none),
        the new tables and column appear, and an accuracy no JSON can carry is forgotten."""
        data = tempfile.mkdtemp(dir=TMP)
        conn = sqlite3.connect(os.path.join(data, "zasya.db"))
        conn.executescript("""
            CREATE TABLE issues (id INTEGER PRIMARY KEY AUTOINCREMENT, lat REAL NOT NULL, lng REAL NOT NULL,
                province TEXT NOT NULL, district TEXT, status TEXT NOT NULL DEFAULT 'open',
                report_count INTEGER NOT NULL DEFAULT 0, like_count INTEGER NOT NULL DEFAULT 0,
                fixed_votes INTEGER NOT NULL DEFAULT 0, is_demo INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, fixed_at TEXT, hidden INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT,
                issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE, photo TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', lat REAL NOT NULL, lng REAL NOT NULL, accuracy REAL,
                device_id TEXT NOT NULL, created_at TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '');
            CREATE TABLE issue_tags (issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
                tag TEXT NOT NULL, PRIMARY KEY (issue_id, tag));
            CREATE TABLE fixed_votes (issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
                device_id TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (issue_id, device_id));
            INSERT INTO issues (lat, lng, province, report_count, created_at, updated_at)
                VALUES (47.91851, 106.91702, 'Ulaanbaatar', 3, 't1', 't1');
            INSERT INTO issues (lat, lng, province, status, report_count, fixed_votes, created_at, updated_at, fixed_at)
                VALUES (47.93456, 106.95678, 'Ulaanbaatar', 'fixed', 1, 3, 't2', 't3', '2026-05-01T10:00:00Z');
            INSERT INTO issues (lat, lng, province, status, report_count, fixed_votes, is_demo, created_at, updated_at,
                                fixed_at) VALUES (47.95, 106.99, 'Ulaanbaatar', 'fixed', 1, 3, 1, 't4', 't5', 't6');
            INSERT INTO reports (issue_id, photo, lat, lng, accuracy, device_id, created_at, tags) VALUES
                (1, 'a.jpg', 47.9, 106.9, 5, 'phone-a', 't', 'flooding,pothole'),
                (1, 'b.jpg', 47.9, 106.9, 1e999, 'phone-b', 't', 'stray-dogs,other'),
                (1, 'c.jpg', 47.9, 106.9, -3, 'phone-c', 't', 'flooding'),
                (2, 'd.jpg', 47.9, 106.9, 7, 'phone-d', 't', 'trash'),
                (3, 'e.jpg', 47.9, 106.9, 7, 'phone-e', 't', 'ice');
            INSERT INTO issue_tags VALUES (1, 'flooding'), (1, 'other'), (1, 'pothole'), (1, 'stray-dogs'),
                                          (2, 'trash'), (3, 'ice');
            INSERT INTO fixed_votes VALUES (2, 'v1', 't'), (2, 'v2', 't'), (2, 'v3', 't'),
                                           (3, 'v1', 't'), (3, 'v2', 't'), (3, 'v3', 't');
        """)
        before = conn.execute("SELECT id, report_count, like_count, fixed_votes, status, fixed_at FROM issues").fetchall()
        conn.close()
        use_data_dir(data)
        server.init_db()  # twice: nothing more happens
        with server.db() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT tags FROM reports ORDER BY id")],
                             ["other,pothole", "other", "other", "trash", "ice"])
            self.assertEqual([tuple(r) for r in conn.execute("SELECT issue_id, tag FROM issue_tags ORDER BY issue_id, tag")],
                             [(1, "other"), (1, "pothole"), (2, "trash"), (3, "ice")])
            self.assertEqual(conn.execute("SELECT tags_text FROM issues WHERE id = 1").fetchone()[0], "other,pothole")
            self.assertEqual([tuple(r) for r in conn.execute(
                "SELECT id, report_count, like_count, fixed_votes, status, fixed_at FROM issues")],
                [tuple(r) for r in before])
            self.assertEqual({t["tag"] for t in server.meta(conn)["tags"]}, {"other", "pothole"})
            self.assertEqual([r[0] for r in conn.execute("SELECT accuracy FROM reports ORDER BY id")],
                             [5.0, None, None, 7.0, 7.0])
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertTrue({"fix_claims", "issue_flags", "fixed_votes"} <= tables)
            self.assertIn("fix_pending", {r["name"] for r in conn.execute("PRAGMA table_info(issues)")})
            claims = [dict(r) for r in conn.execute("SELECT * FROM fix_claims")]
            self.assertEqual(len(claims), 1)  # the real issue the votes closed; the demo one needs none
            self.assertEqual({k: claims[0][k] for k in ("issue_id", "user_id", "photo", "thumb", "lat", "lng", "status",
                                                        "reviewed_by", "reviewed_at", "created_at")},
                             {"issue_id": 2, "user_id": None, "photo": "", "thumb": None, "lat": 47.935, "lng": 106.957,
                              "status": "approved", "reviewed_by": "votes", "reviewed_at": "2026-05-01T10:00:00Z",
                              "created_at": "2026-05-01T10:00:00Z"})
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM fixed_votes").fetchone()[0], 6)  # kept, unused
            self.assertEqual(conn.execute("SELECT SUM(fix_pending) FROM issues").fetchone()[0], 0)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            # fix_pending follows the waiting claims at every start, both ways (an older version or a
            # hand edit may have left it wrong)
            conn.execute("""INSERT INTO fix_claims (issue_id, lat, lng, status, created_at)
                            VALUES (1, 47.9, 106.9, 'pending', 't')""")
            conn.execute("UPDATE issues SET fix_pending = CASE id WHEN 1 THEN 0 WHEN 3 THEN 1 ELSE 0 END")
        server.init_db()
        with server.db() as conn:
            self.assertEqual([tuple(r) for r in conn.execute("SELECT id, fix_pending FROM issues ORDER BY id")],
                             [(1, 1), (2, 0), (3, 0)])

    def test_sessions_from_before_scopes(self):
        """A database from before session scopes and account likes: every session gets a scope
        (app -> 'app'; a browser's -> 'moderator' only for a moderator's account, else 'user'), keeps
        its expiry, and goes on working as before; the likes table gains its account twin."""
        data = tempfile.mkdtemp(dir=TMP)
        conn = sqlite3.connect(os.path.join(data, "zasya.db"))
        conn.executescript("""
            CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL,
                username_key TEXT NOT NULL UNIQUE, email TEXT NOT NULL, email_key TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'moderator')),
                email_verified INTEGER NOT NULL DEFAULT 0, banned INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, last_login_at TEXT, password_changed_at TEXT NOT NULL);
            CREATE TABLE sessions (id INTEGER PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('web', 'app')), csrf_token TEXT, created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL, expires_at TEXT NOT NULL);
            INSERT INTO users (username, username_key, email, email_key, password_hash, role, email_verified,
                created_at, updated_at, password_changed_at) VALUES
                ('Moder', 'moder', 'm@example.mn', 'm@example.mn', 'x', 'moderator', 1, 't', 't', 't'),
                ('Bat', 'bat', 'b@example.mn', 'b@example.mn', 'x', 'user', 1, 't', 't', 't');
        """)
        now = auth.utcnow()
        tokens = {name: auth.new_token() for name in ("mod-web", "bat-web", "bat-app")}
        for name, user_id, kind, hours in (("mod-web", 1, "web", 12), ("bat-web", 2, "web", 12),
                                           ("bat-app", 2, "app", 90 * 24)):
            conn.execute("""INSERT INTO sessions (token_hash, user_id, kind, csrf_token, created_at, last_seen_at,
                            expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                         (auth.token_hash(tokens[name]), user_id, kind, "c" * 43 if kind == "web" else None,
                          auth.iso(now), auth.iso(now), auth.iso(now + timedelta(hours=hours))))
        conn.commit()
        conn.close()
        use_data_dir(data)
        server.init_db()  # twice: nothing more happens
        with server.db() as conn:
            scopes = {r["user_id"] * 10 + (r["kind"] == "app"): (r["scope"], r["expires_at"])
                      for r in conn.execute("SELECT * FROM sessions")}
            self.assertEqual(scopes, {10: ("moderator", auth.iso(now + timedelta(hours=12))),
                                      20: ("user", auth.iso(now + timedelta(hours=12))),
                                      21: ("app", auth.iso(now + timedelta(days=90)))})
            for name, kind, scope in (("mod-web", "web", "moderator"), ("bat-web", "web", "user"),
                                      ("bat-app", "app", "app")):
                self.assertEqual(auth.load_session(conn, tokens[name], kind)["session_scope"], scope)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertTrue({"likes", "account_likes"} <= tables)
            with self.assertRaises(sqlite3.IntegrityError):  # the scope is checked by the database too
                conn.execute("UPDATE sessions SET scope = 'admin'")


if __name__ == "__main__":
    unittest.main()
