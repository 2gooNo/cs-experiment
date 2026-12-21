"""Tests for sign-in with Google: the website's flow (state cookie, session cookie, choosing a
username), the app's flow (ticket and PKCE verifier), linking to existing accounts, banned
accounts, the ID token checks, and accounts without a password (deleting, changing the password).
Google itself is never contacted: its token endpoint is replaced by a fake.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_google.py -v
"""

import base64
import http.client
import io
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs, urlparse
from unittest import mock

TMP = tempfile.mkdtemp(prefix="zasya-google-test-")
SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

os.environ["ZASYA_DATA"] = os.path.join(TMP, "data")
os.environ["ZASYA_CONFIG"] = os.path.join(TMP, "no-config.env")  # never load the real config.env
for _key in ("ANTHROPIC_API_KEY", "ZASYA_AI_CHECK", "ZASYA_PUBLIC_URL", "ZASYA_COOKIE_SECURE",
             "ZASYA_TRUSTED_PROXIES", "ZASYA_SMTP_HOST", "ZASYA_RESEND_API_KEY", "ZASYA_CLIENT_IP_HEADER",
             "ZASYA_GOOGLE_CLIENT_ID", "ZASYA_GOOGLE_CLIENT_SECRET"):
    os.environ.pop(_key, None)
sys.path.insert(0, SERVER_DIR)

import auth  # noqa: E402
import google_auth  # noqa: E402
import mailer  # noqa: E402
import server  # noqa: E402

PW = "Zasya-Test-2026!"
PUBLIC = "https://zasya.example"
CLIENT_ID = "1234-test.apps.googleusercontent.com"


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def id_token(**claims):
    """An unsigned JWT as Google's token endpoint would hand it over (its signature isn't checked)."""
    return ".".join((b64url(b'{"alg":"RS256"}'), b64url(json.dumps(claims).encode()), b64url(b"sig")))


class FakeGoogle:
    """Stands in for google_auth.exchange_code. `person` is the Google account that signs in; the
    nonce comes from the address the server sent the browser to (as at Google)."""

    def __init__(self):
        self.person = {"sub": "1001", "email": "bat@gmail.com", "email_verified": True, "name": "Bat Dorj"}
        self.codes = {}   # code -> (nonce, PKCE challenge)
        self.claims = {}  # extra or changed claims for the next token
        self.calls = 0

    def authorize(self, location):
        """What Google does at its address: the person picks their account, a code comes back."""
        q = parse_qs(urlparse(location).query)
        code = secrets.token_urlsafe(16)
        self.codes[code] = (q["nonce"][0], q["code_challenge"][0])
        return code, q["state"][0]

    def __call__(self, code, redirect_uri, verifier):
        self.calls += 1
        if redirect_uri != PUBLIC + "/api/auth/google/callback":
            raise google_auth.GoogleError("failed", "redirect_uri_mismatch")
        if code not in self.codes:
            raise google_auth.GoogleError("failed", "invalid_grant")
        nonce, challenge = self.codes.pop(code)
        if google_auth.pkce_challenge(verifier) != challenge:
            raise google_auth.GoogleError("failed", "invalid_grant (PKCE)")
        return id_token(**{"iss": "https://accounts.google.com", "aud": CLIENT_ID, "exp": time.time() + 3600,
                           "nonce": nonce, **self.person, **self.claims})


class TestServer:
    def __init__(self):
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
        res = conn.getresponse()
        payload = res.read()
        conn.close()
        ctype = res.getheader("Content-Type") or ""
        return res.status, (json.loads(payload) if ctype.startswith("application/json") and payload else payload), res


class Browser:
    """Keeps cookies like a browser does (enough for these tests: name=value, Max-Age=0 removes)."""

    def __init__(self, http):
        self.http, self.cookies, self.csrf = http, {}, ""

    def keep(self, res):
        for header, value in res.getheaders():
            if header.lower() == "set-cookie":
                name, _, rest = value.partition("=")
                val = rest.split(";")[0]
                if "Max-Age=0" in value:
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = val

    def headers(self, extra=None):
        h = dict(extra or {})
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if self.csrf:
            h["X-CSRF-Token"] = self.csrf
        return h

    def get(self, path):
        status, body, res = self.http.request("GET", path, headers=self.headers())
        self.keep(res)
        return status, body, res

    def post(self, path, body):
        status, out, res = self.http.request("POST", path, body, headers=self.headers())
        self.keep(res)
        if isinstance(out, dict) and out.get("csrf_token"):
            self.csrf = out["csrf_token"]
        return status, out, res


class GoogleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = TestServer()

    @classmethod
    def tearDownClass(cls):
        cls.http.httpd.shutdown()
        cls.http.httpd.server_close()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        server.DATA_DIR = self.dir
        server.UPLOAD_DIR = os.path.join(self.dir, "uploads")
        server.DB_PATH = os.path.join(self.dir, "zasya.db")
        server.init_db()
        for limit in server.RATE_LIMITS:
            limit.hits.clear()
        self.google = FakeGoogle()
        self.mails = []
        for patcher in (
            mock.patch.object(auth, "PBKDF2_ITERATIONS", 1000),
            mock.patch.object(google_auth, "exchange_code", self.google),
            mock.patch.object(mailer, "deliver", lambda to, subject, body: self.mails.append(to)),
            mock.patch.object(server.Handler, "log_message", lambda h, fmt, *a: None),
            mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": PUBLIC, "ZASYA_GOOGLE_CLIENT_ID": CLIENT_ID,
                                         "ZASYA_GOOGLE_CLIENT_SECRET": "test-secret"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        quiet = mock.patch("sys.stderr", new=io.StringIO())  # the "sign-in failed" warnings
        quiet.start()
        self.addCleanup(quiet.stop)

    # -- helpers
    def rows(self, sql, *args):
        with server.db() as conn:
            return conn.execute(sql, args).fetchall()

    def make_user(self, username="Bat", email="bat@gmail.com", verified=True, banned=False):
        with server.db() as conn:
            user_id = auth.create_user(conn, username, email, auth.hash_password(PW), verified=verified,
                                       terms_accepted=True)
            if banned:
                conn.execute("UPDATE users SET banned = 1 WHERE id = ?", (user_id,))
        return user_id

    def web_flow(self, browser=None, **params):
        """The website's sign-in up to its return to the map. Returns (browser, result, response)."""
        browser = browser or Browser(self.http)
        status, _, res = browser.get("/api/auth/google/start?client=web")
        self.assertEqual(status, 302)
        location = res.getheader("Location")
        self.assertTrue(location.startswith(google_auth.AUTH_URL + "?"), location)
        code, state = self.google.authorize(location)
        query = params.get("query") or f"code={code}&state={state}"
        status, _, res = browser.get(f"/api/auth/google/callback?{query}")
        self.assertEqual(status, 302)
        back = res.getheader("Location")
        self.assertTrue(back.startswith("/?google="), back)
        return browser, back[len("/?google="):], res

    def password_login(self, identifier="Bat", password=PW):
        return self.http.request("POST", "/api/auth/login",
                                 {"identifier": identifier, "password": password, "client": "app"})[0]

    # -- website
    def test_off_without_settings(self):
        with mock.patch.dict(os.environ, {"ZASYA_GOOGLE_CLIENT_SECRET": ""}):
            status, _, res = self.http.request("GET", "/api/auth/google/start?client=web")
            self.assertEqual((status, res.getheader("Location")), (302, "/?google=off"))
            self.assertEqual(self.http.request("GET", "/api/meta")[1]["sign_in"], {"google": False})
        self.assertEqual(self.http.request("GET", "/api/meta")[1]["sign_in"], {"google": True})

    def test_start_sends_to_google(self):
        browser = Browser(self.http)
        status, _, res = browser.get("/api/auth/google/start?client=web")
        q = parse_qs(urlparse(res.getheader("Location")).query)
        self.assertEqual(q["client_id"], [CLIENT_ID])
        self.assertEqual(q["redirect_uri"], [PUBLIC + "/api/auth/google/callback"])
        self.assertEqual(q["scope"], ["openid email profile"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        cookie = res.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertEqual(browser.cookies["zasya_google"], q["state"][0])
        # only the state's hash is stored
        self.assertEqual(self.rows("SELECT state_hash FROM oauth_flows")[0][0], auth.token_hash(q["state"][0]))
        self.assertEqual(self.http.request("GET", "/api/auth/google/start?client=phone")[0], 400)

    def test_new_person_picks_username(self):
        browser, result, res = self.web_flow()
        self.assertEqual(result, "signup")
        self.assertIn("zasya_google_ticket", browser.cookies)
        self.assertNotIn("zasya_google", browser.cookies)  # the state cookie is cleared
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 0)
        status, out, _ = browser.post("/api/auth/google/redeem", {"client": "web"})
        self.assertEqual(status, 200)
        self.assertEqual(out["signup"], {"email": "bat@gmail.com", "username": "bat"})
        self.assertEqual(browser.post("/api/auth/google/finish", {"client": "web", "username": "b",
                                                                  "accept_terms": True})[1]["error"], "bad_username")
        self.assertEqual(browser.post("/api/auth/google/finish", {"client": "web", "username": "Bat"})[1]["error"],
                         "terms_required")
        status, out, _ = browser.post("/api/auth/google/finish", {"client": "web", "username": "Bat",
                                                                  "accept_terms": True})
        self.assertEqual(status, 200, out)
        user = out["user"]
        self.assertEqual((user["username"], user["email"]), ("Bat", "bat@gmail.com"))
        self.assertTrue(user["email_verified"] and user["terms_accepted"] and user["google"])
        self.assertFalse(user["has_password"])
        self.assertNotIn("zasya_google_ticket", browser.cookies)
        status, me, _ = browser.get("/api/auth/me")
        self.assertEqual((status, me["user"]["username"]), (200, "Bat"))
        self.assertEqual(self.mails, [])  # no confirmation email: Google checked the address
        # The ticket is used up.
        browser.cookies["zasya_google_ticket"] = "x" * 43
        self.assertEqual(browser.post("/api/auth/google/redeem", {"client": "web"})[1]["error"], "google_expired")
        # No password matches an account without one.
        self.assertEqual(self.password_login("Bat", "!"), 401)

    def test_taken_username_and_suggestion(self):
        self.make_user("bat", "other@example.mn")
        browser, result, _ = self.web_flow()
        self.assertEqual(result, "signup")
        self.assertEqual(browser.post("/api/auth/google/redeem", {"client": "web"})[1]["signup"]["username"], "bat2")
        status, out, _ = browser.post("/api/auth/google/finish", {"client": "web", "username": "BAT",
                                                                  "accept_terms": True})
        self.assertEqual((status, out["error"]), (409, "username_taken"))

    def test_signs_in_again_to_same_account(self):
        browser, _, _ = self.web_flow()
        browser.post("/api/auth/google/finish", {"client": "web", "username": "Bat", "accept_terms": True})
        self.google.person["email"] = "new-address@gmail.com"  # Google's sub stays, the email may change
        other, result, _ = self.web_flow()
        self.assertEqual(result, "signed_in")
        status, me, _ = other.get("/api/auth/me")
        self.assertEqual((status, me["user"]["username"]), (200, "Bat"))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 1)

    def test_links_confirmed_account_with_same_email(self):
        user_id = self.make_user(email="Bat@Gmail.com")
        browser, result, _ = self.web_flow()
        self.assertEqual(result, "signed_in")
        status, me, _ = browser.get("/api/auth/me")
        self.assertEqual(me["user"]["id"], user_id)
        self.assertTrue(me["user"]["google"] and me["user"]["has_password"])
        self.assertEqual(self.password_login(), 200)  # the password still works

    def test_unconfirmed_account_with_same_email_loses_its_password(self):
        user_id = self.make_user(verified=False)
        status, out, _ = self.http.request("POST", "/api/auth/login",
                                           {"identifier": "Bat", "password": PW, "client": "app"})
        token = out["token"]
        browser, result, _ = self.web_flow()
        self.assertEqual(result, "signed_in")
        me = browser.get("/api/auth/me")[1]["user"]
        self.assertEqual(me["id"], user_id)
        self.assertTrue(me["email_verified"])
        self.assertFalse(me["has_password"])
        self.assertEqual(self.password_login(), 401)
        # the stranger's session ended too
        self.assertEqual(self.http.request("GET", "/api/auth/me", headers={"Authorization": f"Bearer {token}"})[0], 401)

    def test_banned_account(self):
        self.make_user(banned=True)
        browser, result, _ = self.web_flow()
        self.assertEqual(result, "banned")
        self.assertEqual(browser.get("/api/auth/me")[0], 401)

    def test_callback_from_another_browser_fails(self):
        browser = Browser(self.http)
        _, _, res = browser.get("/api/auth/google/start?client=web")
        code, state = self.google.authorize(res.getheader("Location"))
        stranger = Browser(self.http)  # login CSRF: someone else's callback link opened here
        status, _, res = stranger.get(f"/api/auth/google/callback?code={code}&state={state}")
        self.assertEqual(res.getheader("Location"), "/?google=failed")
        self.assertEqual(self.google.calls, 0)
        # and the state is used up: the real browser can't use it afterwards either
        status, _, res = browser.get(f"/api/auth/google/callback?code={code}&state={state}")
        self.assertEqual(res.getheader("Location"), "/?google=failed")

    def test_cancelled_and_replayed(self):
        browser = Browser(self.http)
        _, _, res = browser.get("/api/auth/google/start?client=web")
        _, state = self.google.authorize(res.getheader("Location"))
        _, _, res = browser.get(f"/api/auth/google/callback?error=access_denied&state={state}")
        self.assertEqual(res.getheader("Location"), "/?google=cancelled")
        browser, result, _ = self.web_flow()
        self.assertEqual(result, "signup")
        self.assertEqual(self.http.request("GET", "/api/auth/google/callback?code=x&state=nonsense")[2]
                         .getheader("Location"), "/?google=failed")

    def test_bad_id_tokens(self):
        for claims in ({"aud": "someone-else"}, {"iss": "https://evil.example"}, {"exp": time.time() - 3600},
                       {"nonce": "wrong"}, {"email_verified": False}, {"sub": ""}):
            with self.subTest(claims=claims):
                self.google.claims = claims
                _, result, _ = self.web_flow()
                self.assertEqual(result, "failed")
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 0)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM oauth_tickets")[0][0], 0)

    def test_read_id_token_unit(self):
        good = {"iss": "accounts.google.com", "aud": CLIENT_ID, "exp": 2_000_000_000, "nonce": "n",
                "sub": "42", "email": "a@b.mn", "email_verified": "true"}
        self.assertEqual(google_auth.read_id_token(id_token(**good), "n", now=1_900_000_000),
                         {"sub": "42", "email": "a@b.mn", "name": ""})
        for bad in ("", "a.b", "a.!!!.c", id_token(**{**good, "aud": [CLIENT_ID + "x"]})):
            with self.assertRaises(google_auth.GoogleError):
                google_auth.read_id_token(bad, "n", now=1_900_000_000)

    # -- app
    def app_flow(self, verifier):
        challenge = google_auth.pkce_challenge(verifier)
        status, _, res = self.http.request("GET", f"/api/auth/google/start?client=app&challenge={challenge}")
        self.assertEqual(status, 302)
        self.assertIsNone(res.getheader("Set-Cookie"))
        code, state = self.google.authorize(res.getheader("Location"))
        _, _, res = self.http.request("GET", f"/api/auth/google/callback?code={code}&state={state}")
        back = urlparse(res.getheader("Location"))
        self.assertEqual(f"{back.scheme}://{back.netloc}", "zasya://google")
        return parse_qs(back.query)

    def test_app_flow(self):
        self.assertEqual(self.http.request("GET", "/api/auth/google/start?client=app")[0], 400)  # no challenge
        verifier = google_auth.new_secret()
        ticket = self.app_flow(verifier)["ticket"][0]
        status, out, _ = self.http.request("POST", "/api/auth/google/redeem",
                                           {"client": "app", "ticket": ticket, "verifier": google_auth.new_secret()})
        self.assertEqual((status, out["error"]), (400, "google_expired"))  # someone who caught the link
        self.assertEqual(self.http.request("POST", "/api/auth/google/redeem",
                                           {"client": "web", "ticket": ticket})[0], 400)
        status, out, _ = self.http.request("POST", "/api/auth/google/redeem",
                                           {"client": "app", "ticket": ticket, "verifier": verifier})
        self.assertEqual(out["signup"]["email"], "bat@gmail.com")
        status, out, _ = self.http.request("POST", "/api/auth/google/finish",
                                           {"client": "app", "ticket": ticket, "verifier": verifier,
                                            "username": "Bat", "accept_terms": True})
        self.assertEqual(status, 200, out)
        token = out["token"]
        status, me, _ = self.http.request("GET", "/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(me["user"]["username"], "Bat")
        # Next time the ticket signs in at once.
        verifier = google_auth.new_secret()
        ticket = self.app_flow(verifier)["ticket"][0]
        status, out, _ = self.http.request("POST", "/api/auth/google/redeem",
                                           {"client": "app", "ticket": ticket, "verifier": verifier})
        self.assertEqual((status, out["user"]["username"]), (200, "Bat"))
        self.assertIn("token", out)
        self.assertEqual(self.http.request("POST", "/api/auth/google/redeem",
                                           {"client": "app", "ticket": ticket, "verifier": verifier})[0], 400)

    def test_app_errors(self):
        self.make_user(banned=True)
        self.assertEqual(self.app_flow(google_auth.new_secret()), {"error": ["banned"]})

    # -- accounts without a password
    def google_account(self):
        browser, _, _ = self.web_flow()
        browser.post("/api/auth/google/finish", {"client": "web", "username": "Bat", "accept_terms": True})
        return browser

    def test_change_password_needs_reset_email(self):
        browser = self.google_account()
        status, out, _ = browser.post("/api/auth/change-password", {"current_password": "", "new_password": PW})
        self.assertEqual((status, out["error"]), (400, "no_password"))

    def test_delete_without_password(self):
        browser = self.google_account()
        self.assertEqual(browser.post("/api/auth/delete-account", {})[1]["error"], "confirm_required")
        status, out, _ = browser.post("/api/auth/delete-account", {"confirm": True})
        self.assertEqual(status, 200, out)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM users")[0][0], 0)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM user_identities")[0][0], 0)
        # The same Google account is a new person again.
        _, result, _ = self.web_flow()
        self.assertEqual(result, "signup")


if __name__ == "__main__":
    unittest.main()
