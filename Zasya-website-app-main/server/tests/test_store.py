"""Tests for what the App Store asks of the app and its server: deleting one's account in the app
(with its reports, photos, fix photos, likes and sessions), agreeing to the terms at sign-up, a
public contact address, App Review's reviewer account (it may report from outside Mongolia: demo
issues, deleted after 7 days; its fix photos only for those), deleting one's own reports, reporting
a whole post from the website, and the map tile settings the pages get.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_store.py -v

Standard library only (it uses test_auth.py's fixtures), so it also runs with a plain python.exe.
All data goes to a temp directory; no email is sent.
"""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import unittest
import urllib.parse
from unittest import mock

import test_auth
from test_auth import PW, UB, bearer, cookie_parts, fix_body, report_body

auth, server = test_auth.auth, test_auth.server
CUPERTINO = (37.3349, -122.0090)  # where App Review's devices usually say they are


def setUpModule():
    # test_auth.py deletes its temp directory once its own tests are done; these use it as well.
    os.makedirs(test_auth.TMP, exist_ok=True)


def tearDownModule():
    shutil.rmtree(test_auth.TMP, ignore_errors=True)


class StoreCase(test_auth.AuthCase):
    def files(self):
        return sorted(os.listdir(server.UPLOAD_DIR))

    def count(self, sql, *args):
        return self.rows(sql, *args)[0][0]

    def detail(self, issue, headers=None):
        return self.get(f"/api/issues/{issue}", headers)

    def site(self, identifier="Bat", password=PW):
        """Headers of a website sign-in: the cookie and its CSRF token."""
        cookie, csrf = self.web_session(identifier, password)
        return {"Cookie": cookie, "X-CSRF-Token": csrf}


# ---------------------------------------------------------------- deleting one's account

class DeleteAccountTests(StoreCase):
    def delete_account(self, headers, password=PW, ip=None):
        return self.post("/api/auth/delete-account", {"password": password} if password is not None else {},
                         headers, ip=ip)

    def test_everything_of_the_account_goes(self):
        bat_id = self.signup()
        self.signup("Tuya", "tuya@example.mn")
        bat, tuya = bearer(self.app_token()), bearer(self.app_token("Tuya"))
        site = self.site()
        # Bat's own issue, an issue Bat shares with Tuya (Tuya's photo first), an issue Bat only likes
        own = self.upload(headers=bat, device="phone-bat-1", description="BAT-SECRET-TEXT")[1]["issue_id"]
        shared = self.upload(headers=tuya, device="phone-tuya", lat=UB[0] + 0.01)[1]["issue_id"]
        self.assertEqual(self.upload(headers=bat, device="phone-bat-1", lat=UB[0] + 0.01, issue_id=shared)[0], 201)
        liked = self.upload(headers=tuya, device="phone-tuya", lat=UB[0] + 0.02)[1]["issue_id"]
        self.post(f"/api/issues/{liked}/like", {}, bat)
        self.post(f"/api/issues/{shared}/like", {}, bat)
        self.assertEqual(self.detail(shared)[1]["report_count"], 2)
        self.post("/api/auth/password-reset/request", {"email": "bat@example.mn"})  # an email link
        with server.db() as conn:
            server.record_rejection(conn, {"lat": UB[0], "lng": UB[1], "device_id": "phone-bat-1", "user_id": bat_id},
                                    "unclear", "10.1.1.1")
        before = self.files()
        tuya_photos = {r[0] for r in self.rows("SELECT photo FROM reports WHERE user_id != ?", bat_id)}

        status, body, res = self.delete_account(bat)
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertIsNone(res.getheader("Set-Cookie"))  # an app request carries no cookie
        self.assertIsNone(self.user("Bat"))
        for table in ("reports", "account_likes", "sessions", "auth_tokens", "fix_claims"):
            self.assertEqual(self.count(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", bat_id), 0, table)
        self.assertEqual(self.count("SELECT COUNT(*) FROM rejections WHERE user_id IS NOT NULL"), 0)
        self.assertEqual(self.count("SELECT COUNT(*) FROM rejections"), 1)  # the record stays, without the account
        # Bat's own issue is gone; the shared one is Tuya's alone; the liked one lost a like
        self.assertEqual(self.detail(own)[0], 404)
        self.assertEqual(self.count("SELECT COUNT(*) FROM issues WHERE id = ?", own), 0)
        shared_now = self.detail(shared)[1]
        self.assertEqual((shared_now["report_count"], shared_now["photo_count"], shared_now["like_count"]), (1, 1, 0))
        self.assertEqual(self.detail(liked)[1]["like_count"], 0)
        listed = {i["id"]: i for i in self.get("/api/issues")[1]["issues"]}
        self.assertEqual(set(listed), {shared, liked})
        self.assertIn(listed[shared]["photo_url"].rsplit("/", 1)[1], tuya_photos)
        # photos (and thumbnails) went too; Tuya's stayed
        self.assertTrue(set(self.files()) < set(before))
        self.assertEqual({f for f in self.files() if not f.endswith("_t.jpg")}, tuya_photos)
        # signed out everywhere, can't sign in; the name and the address are free again
        self.assertEqual(self.get("/api/auth/me", bat)[0], 401)
        self.assertEqual(self.get("/api/auth/me", {"Cookie": site["Cookie"]})[0], 401)
        self.assertEqual(self.login()[1]["error"], "invalid_credentials")
        self.signup()
        # the deleted text is not left in the database file
        data = b""
        for suffix in ("", "-wal"):
            if os.path.exists(server.DB_PATH + suffix):
                with open(server.DB_PATH + suffix, "rb") as f:
                    data += f.read()
        self.assertNotIn(b"BAT-SECRET-TEXT", data)

    def test_fix_photos_of_a_deleted_account(self):
        """A waiting or rejected fix photo goes with the account; one only the AI approved reopens its
        issue and goes; one a moderator approved stays without the account and the photo, so the
        issue stays Fixed (without an after photo). A deleted moderator's decisions stay, nameless."""
        bat_id = self.signup()
        self.signup("Tuya", "tuya@example.mn")
        bat, tuya = bearer(self.app_token()), bearer(self.app_token("Tuya"))
        mod = self.moderator()
        issues = [self.upload(headers=tuya, device="phone-tuya", lat=UB[0] + 0.01 * k)[1]["issue_id"] for k in range(4)]
        fixes = []
        for k, issue in enumerate(issues):
            status, body, _ = self.post(f"/api/issues/{issue}/fix", fix_body("phone-bat-1", lat=UB[0] + 0.01 * k), bat)
            self.assertEqual(status, 201, body)
            fixes.append(body["fix_id"])
        by_mod, by_ai, waiting, turned_down = fixes
        self.assertEqual(self.post(f"/api/admin/fixes/{by_mod}/approve", {}, mod)[0], 200)
        self.assertEqual(self.post(f"/api/admin/fixes/{turned_down}/reject", {"reason": "unclear"}, mod)[0], 200)
        with server.DB_LOCK, server.db() as conn:
            server.approve_fix_rows(conn, conn.execute("SELECT * FROM fix_claims WHERE id = ?", (by_ai,)).fetchone(),
                                    "ai", None)
        claim_files = {name for r in self.rows("SELECT photo, thumb FROM fix_claims") for name in r if name}
        self.assertTrue(claim_files)
        self.assertEqual([self.detail(i)[1]["status"] for i in issues], ["fixed", "fixed", "open", "open"])
        self.assertTrue(self.detail(issues[0])[1]["after_photo"])

        self.assertEqual(self.post("/api/auth/delete-account", {"password": PW}, bat)[0], 200)
        self.assertEqual(self.count("SELECT COUNT(*) FROM fix_claims WHERE user_id = ?", bat_id), 0)
        rows = [tuple(r) for r in self.rows("SELECT id, user_id, photo, thumb, status, reviewed_by FROM fix_claims")]
        self.assertEqual(rows, [(by_mod, None, "", None, "approved", "moderator")])
        self.assertEqual(claim_files & set(self.files()), set())  # every fix photo file is gone
        details = [self.detail(i)[1] for i in issues]
        self.assertEqual([d["status"] for d in details], ["fixed", "open", "open", "open"])
        self.assertEqual([d["fix_pending"] for d in details], [False] * 4)
        self.assertIsNone(details[0]["after_photo"])  # still Fixed, without the deleted account's photo
        self.assertIsNone(details[1]["fixed_at"])
        # a moderator's own account goes, the decisions stay without the name
        self.assertEqual(self.count("SELECT COUNT(*) FROM fix_claims WHERE moderator_id IS NOT NULL"), 1)
        self.assertEqual(self.post("/api/auth/delete-account", {"password": PW}, mod)[0], 200)
        self.assertEqual(self.count("SELECT COUNT(*) FROM fix_claims WHERE moderator_id IS NOT NULL"), 0)
        self.assertEqual(self.detail(issues[0])[1]["status"], "fixed")

    def test_an_issue_left_with_hidden_photos_only_is_hidden(self):
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        bat, tuya = bearer(self.app_token()), bearer(self.app_token("Tuya"))
        issue = self.upload(headers=bat, device="phone-bat-1")[1]["issue_id"]
        self.upload(headers=tuya, device="phone-tuya", issue_id=issue)
        with server.db() as conn:
            conn.execute("UPDATE reports SET hidden = 1, hidden_reason = 'moderator' WHERE user_id != ?",
                         (self.user("Bat")["id"],))
            server.refresh_counts(conn, issue)
        self.assertEqual(self.delete_account(bat)[0], 200)
        self.assertEqual(self.detail(issue)[0], 404)
        self.assertEqual(self.count("SELECT hidden FROM issues WHERE id = ?", issue), 1)  # kept for the moderators
        self.assertEqual(self.count("SELECT COUNT(*) FROM reports"), 1)

    def test_password_and_lockout(self):
        self.signup()
        h = bearer(self.app_token())
        self.assertEqual(self.post("/api/auth/delete-account", {})[1]["error"], "auth_required")
        for body in ({}, {"password": ""}, {"password": None}, {"password": 5}):
            status, out, _ = self.post("/api/auth/delete-account", body, h)
            self.assertEqual((status, out["error"]), (400, "password_required"), body)
        for n in range(4):
            status, out, _ = self.delete_account(h, "Wrong-pass-1")
            self.assertEqual((status, out["error"]), (401, "invalid_credentials"))
        status, out, _ = self.delete_account(h, "Wrong-pass-1")  # the fifth: locked, like a sign-in
        self.assertEqual((status, out["error"]), (423, "account_locked"))
        self.assertEqual(self.delete_account(h)[0], 423)  # not even the right one while locked
        self.assertEqual(self.login()[0], 423)  # the same lock as sign-ins
        self.assertIsNotNone(self.user("Bat"))
        self.clock.advance(hours=1, seconds=1)
        self.assertEqual(self.delete_account(h)[0], 200)
        self.assertIsNone(self.user("Bat"))

    def test_website_needs_the_csrf_token_and_clears_the_cookie(self):
        self.signup()
        site = self.site()
        status, out, _ = self.delete_account({"Cookie": site["Cookie"]})
        self.assertEqual((status, out["error"]), (403, "csrf_failed"))
        self.assertIsNotNone(self.user("Bat"))
        status, out, res = self.delete_account(site)
        self.assertEqual(status, 200)
        name, value, flags = cookie_parts(res.getheader("Set-Cookie"))
        self.assertEqual((name, value, flags["max-age"]), ("zasya_session", "", "0"))
        self.assertEqual(res.getheader("Cache-Control"), "no-store")
        self.assertIsNone(self.user("Bat"))

    def test_a_moderator_can_delete_their_own_account(self):
        mod = self.moderator()
        self.assertEqual(self.post("/api/auth/delete-account", {"password": PW}, mod)[0], 200)
        self.assertIsNone(self.user("Moder"))
        self.assertEqual(self.get("/api/admin/summary", mod)[0], 401)

    def test_a_banned_account_can_still_delete_itself(self):
        """A ban signs the account out and sign-in answers account_banned: without a session, the
        username (or email) and the password name the account instead."""
        self.signup()
        mod = self.moderator()
        self.upload(headers=bearer(self.app_token()), device="phone-bat-1")
        self.assertTrue(self.files())
        self.post(f"/api/admin/users/{self.user('Bat')['id']}/ban", {}, mod)
        self.assertEqual(self.login()[1]["error"], "account_banned")
        for body, expected in (({"password": PW}, (401, "auth_required")),
                               ({"identifier": "Bat"}, (400, "password_required")),
                               ({"identifier": "Bat", "password": "Wrong-pass-1"}, (401, "invalid_credentials")),
                               ({"identifier": "Nobody", "password": PW}, (401, "invalid_credentials"))):
            status, out, _ = self.post("/api/auth/delete-account", body)
            self.assertEqual((status, out["error"]), expected, body)
        self.assertIsNotNone(self.user("Bat"))
        status, out, _ = self.post("/api/auth/delete-account", {"identifier": "bat@example.mn", "password": PW})
        self.assertEqual((status, out), (200, {"ok": True}))
        self.assertIsNone(self.user("Bat"))
        self.assertEqual((self.count("SELECT COUNT(*) FROM reports"), self.files()), (0, []))

    def test_signed_out_deleting_has_the_sign_in_lockout(self):
        self.signup()
        site = self.site()
        # a website cookie without its CSRF token is refused, not taken for "signed out"
        status, out, _ = self.post("/api/auth/delete-account", {"identifier": "Bat", "password": PW},
                                   {"Cookie": site["Cookie"]})
        self.assertEqual((status, out["error"]), (403, "csrf_failed"))
        for n in range(4):
            body = {"identifier": "Bat", "password": "Wrong-pass-1"}
            self.assertEqual(self.post("/api/auth/delete-account", body)[0], 401)
        self.assertEqual(self.post("/api/auth/delete-account", {"identifier": "Bat", "password": "Wrong-pass-1"})[0], 423)
        self.assertEqual(self.post("/api/auth/delete-account", {"identifier": "Bat", "password": PW})[0], 423)
        self.assertEqual(self.login()[0], 423)  # the same lock as sign-ins
        self.assertIsNotNone(self.user("Bat"))


# ---------------------------------------------------------------- terms, contact, tiles

class TermsTests(StoreCase):
    def test_sign_up_needs_the_terms(self):
        for value in (None, False, "true", 1, "yes", [True]):
            status, body, _ = self.register(accept_terms=value)
            self.assertEqual((status, body["error"]), (400, "terms_required"), value)
        self.assertEqual(self.count("SELECT COUNT(*) FROM users"), 0)
        self.assertEqual(self.mails, [])
        status, body, _ = self.register()
        self.assertEqual(status, 201, body)
        self.assertEqual(self.user("Bat")["terms_accepted_at"], auth.iso(self.clock.now))
        # field errors still come first, so the form shows them
        self.assertEqual(self.register("ab", accept_terms=None)[1]["error"], "bad_username")
        # accounts from before the terms, and those made on the command line, have no date
        with server.db() as conn:
            auth.create_user(conn, "Old", "old@example.mn", "x")
        self.assertIsNone(self.user("Old")["terms_accepted_at"])

    def test_contact_email_in_meta_and_config_js(self):
        self.assertEqual(self.get("/api/meta")[1]["contact_email"], "")
        with mock.patch.dict(os.environ, {"ZASYA_CONTACT_EMAIL": " help@zasya.mn "}):
            self.assertEqual(self.get("/api/meta")[1]["contact_email"], "help@zasya.mn")
            status, js, res = self.get("/config.js")
        self.assertEqual(status, 200)
        self.assertEqual(res.getheader("Content-Type"), "application/javascript; charset=utf-8")
        self.assertEqual(res.getheader("Cache-Control"), "no-cache")
        text = js.decode()
        self.assertIn("window.ZASYA_CONFIG = ", text)
        data = json.loads(text.split("window.ZASYA_CONFIG = ", 1)[1].rstrip().rstrip(";"))
        self.assertEqual(data["contact_email"], "help@zasya.mn")
        self.assertEqual(data["tile_url"], server.DEFAULT_TILE_URL)
        with mock.patch.dict(os.environ, {"ZASYA_CONTACT_EMAIL": "not an address"}):
            self.assertEqual(self.get("/api/meta")[1]["contact_email"], "")
            # unchanged: a 304 for the copy the browser has
            etag = self.get("/config.js")[2].getheader("ETag")
            status, body, _ = self.get("/config.js", {"If-None-Match": etag})
            self.assertEqual((status, body), (304, b""))

    def test_app_links_in_meta_and_config_js(self):
        """Where to get the app, for the website's "Report with the app" window: '' until set, and
        only https:// addresses (anything else would be a link the page shouldn't offer)."""
        self.assertEqual(self.get("/api/meta")[1]["app_links"], {"ios": "", "android": ""})
        ios = "https://apps.apple.com/app/id1234567890"
        play = "https://play.google.com/store/apps/details?id=mn.zasya.app"
        with mock.patch.dict(os.environ, {"ZASYA_APP_STORE_URL": f" {ios} ", "ZASYA_PLAY_STORE_URL": play}):
            self.assertEqual(self.get("/api/meta")[1]["app_links"], {"ios": ios, "android": play})
            text = self.get("/config.js")[1].decode()
            self.assertEqual(json.loads(text.split("window.ZASYA_CONFIG = ", 1)[1].rstrip().rstrip(";"))["app_links"],
                             {"ios": ios, "android": play})
        for bad in ("http://apps.apple.com/app/id1", "javascript:alert(1)", "apps.apple.com/app/id1",
                    "https://", 'https://x.mn/"><script>', "https://x.mn/a b", "https://x.mn/" + "a" * 500,
                    "https://[apps.apple.com/app/id1"):  # urlparse raises on that one: only the link goes
            with mock.patch.dict(os.environ, {"ZASYA_APP_STORE_URL": bad}):
                status, meta, _ = self.get("/api/meta")
                self.assertEqual((status, meta["app_links"]["ios"]), (200, ""), bad)
                self.assertEqual(self.get("/config.js")[0], 200, bad)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    server.store_report()
                self.assertIn("WARNING: ZASYA_APP_STORE_URL=", out.getvalue(), bad)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            server.store_report()
        self.assertIn("App links       OFF  not set", out.getvalue())
        self.assertNotIn("ZASYA_APP_STORE_URL=", out.getvalue())
        with mock.patch.dict(os.environ, {"ZASYA_APP_STORE_URL": ios}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                server.store_report()
            self.assertIn("App links       on   App Store (", out.getvalue())
        # the website's button and window
        with open(os.path.join(test_auth.WEB_DIR, "index.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn('id="appBtn"', page)
        self.assertIn('id="appDlg"', page)

    def test_company_details_in_meta(self):
        """company.txt (the company that runs the service: the privacy, terms and support pages show
        it) reaches /api/meta and /config.js; a missing file or field is ''. Only whole lines
        starting with # are comments, quotes and control characters go, values are cut to 200."""
        empty = dict.fromkeys(("name_mn", "name_en", "register", "address_mn", "address_en", "phone"), "")
        path = os.path.join(test_auth.TMP, "company.txt")
        with mock.patch.object(server, "COMPANY_PATH", path + ".missing"):
            self.assertEqual(self.get("/api/meta")[1]["company"], empty)
        with open(path, "w", encoding="utf-8-sig") as f:  # with a BOM, as Notepad writes it
            f.write("# Company\nCOMPANY_NAME_MN=Жишээ ХХК\nCOMPANY_NAME_EN = \"Jishee LLC\"\n"
                    "COMPANY_REGISTER=1234567\nCOMPANY_ADDRESS_EN=Building #5,  Peace\x07 Avenue 1\n"
                    "COMPANY_PHONE=+976 9911 2233\nNOT_A_FIELD=x\n# COMPANY_ADDRESS_MN=commented out\n")
        with mock.patch.object(server, "COMPANY_PATH", path):
            self.assertEqual(self.get("/api/meta")[1]["company"], {
                "name_mn": "Жишээ ХХК", "name_en": "Jishee LLC", "register": "1234567", "address_mn": "",
                "address_en": "Building #5, Peace Avenue 1", "phone": "+976 9911 2233"})
            text = self.get("/config.js")[1].decode()
            data = json.loads(text.split("window.ZASYA_CONFIG = ", 1)[1].rstrip().rstrip(";"))
            self.assertEqual(data["company"]["name_en"], "Jishee LLC")
            with open(path, "a", encoding="utf-8") as f:  # changed: read again, no restart needed
                f.write("COMPANY_ADDRESS_MN=" + "А" * 300 + "\n")
            self.assertEqual(self.get("/api/meta")[1]["company"]["address_mn"], "А" * 200)
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": "https://zasya.mn"}), \
                    contextlib.redirect_stdout(out):
                server.store_report()
            self.assertIn("Jishee LLC", out.getvalue())
            self.assertNotIn("company.txt is not filled in", out.getvalue())
        out = io.StringIO()
        with mock.patch.object(server, "COMPANY_PATH", path + ".missing"), \
                mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": "https://zasya.mn"}), contextlib.redirect_stdout(out):
            server.store_report()
        self.assertIn("WARNING: company.txt is not filled in", out.getvalue())
        self.assertIn(".missing not found", out.getvalue())
        # the phone is optional: a company without one is filled in (no warning; the pages leave the row out)
        with open(path, "w", encoding="utf-8") as f:
            f.write("COMPANY_NAME_MN=Жишээ ХХК\nCOMPANY_NAME_EN=Jishee LLC\nCOMPANY_REGISTER=1234567\n"
                    "COMPANY_ADDRESS_MN=Улаанбаатар\nCOMPANY_ADDRESS_EN=Ulaanbaatar\nCOMPANY_PHONE=\n")
        out = io.StringIO()
        with mock.patch.object(server, "COMPANY_PATH", path), \
                mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": "https://zasya.mn"}), contextlib.redirect_stdout(out):
            server.store_report()
        self.assertIn("Company         on   Jishee LLC", out.getvalue())
        self.assertNotIn("company.txt", out.getvalue())
        # pasted from Word or a web page: tabs and no-break spaces become spaces, words don't run together;
        # a filled line is never erased by an empty one further down (the example block, uncommented)
        co = server.parse_company("COMPANY_NAME_EN=Jishee\tLLC\nCOMPANY_ADDRESS_EN=Peace Avenue 1\n"
                                  "COMPANY_PHONE=+976 9911 2233\n\nCOMPANY_PHONE=\n")
        self.assertEqual((co["name_en"], co["address_en"], co["phone"]), ("Jishee LLC", "Peace Avenue 1", "+976 9911 2233"))
        # saved as UTF-16 ("Unicode" in Notepad): the startup log says so instead of blaming empty fields
        with open(path, "w", encoding="utf-16") as f:
            f.write("COMPANY_NAME_EN=Jishee LLC\n")
        out = io.StringIO()
        with mock.patch.object(server, "COMPANY_PATH", path), contextlib.redirect_stdout(out):
            self.assertEqual(server.company()["name_en"], "")
            server.store_report()
        self.assertIn("company.txt is not UTF-8 text", out.getvalue())

    def test_legal_and_support_pages_name_the_company(self):
        """The privacy policy, the terms and the support page (the App Store's Support URL) show the
        company and the contact address in both languages, link to each other, and say nothing like
        "whoever runs this server" any more; the privacy policy names its providers and that they
        protect data as well as it does (App Review 5.1.1(i)); the support page has the emergency
        numbers and how to delete an account."""
        pages = {}
        for name in ("privacy.html", "terms.html", "support.html"):
            status, raw, res = self.get("/" + name)
            self.assertEqual(status, 200, name)
            self.assertEqual(res.getheader("Content-Security-Policy"), server.csp(), name)
            html = pages[name] = raw.decode()
            for field in ("name", "register", "address", "phone"):
                self.assertEqual(html.count(f'data-co="{field}"'), 2, (name, field))  # Mongolian and English
            self.assertGreaterEqual(html.count("data-contact"), 2, name)
            for vague in ("Whoever runs", "ажиллуулж буй этгээд", "TEMPLATE", "YOUR-DOMAIN"):
                self.assertNotIn(vague, html, name)
            for other in {"privacy.html", "terms.html", "support.html"} - {name}:
                self.assertIn(f'href="{other}"', html, name)
        for text in ("Railway", "Resend", "Cloudflare", "Singapore", "Сингапур",
                     "at least as well as this policy does", "доошгүй түвшинд хамгаалах"):
            self.assertIn(text, pages["privacy.html"])
        for text in ("101", "102", "103", "24 hours", "24 цагийн", "Delete account", "Бүртгэл устгах"):
            self.assertIn(text, pages["support.html"])

    def test_tile_settings(self):
        meta = self.get("/api/meta")[1]
        self.assertEqual(meta["tile_url"], "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png")
        self.assertIn("openstreetmap.org/copyright", meta["tile_attribution"])
        cases = [
            ("https://tiles.stadiamaps.com/tiles/alidade_smooth/{z}/{x}/{y}{r}.png?api_key=abc",
             "https://tiles.stadiamaps.com", None),
            ("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png", "https://*.basemaps.cartocdn.com", None),
            ("http://localhost:8080/{z}/{x}/{y}.png", "http://localhost:8080", None),
            ("http://127.0.0.1:8080/{z}/{x}/{y}.png", "http://127.0.0.1:8080", None),
            # https pages and the iOS app (no plain-HTTP loads) can't show http tiles: a blank map
            ("http://tiles.example.com/{z}/{x}/{y}.png", "https://*.tile.openstreetmap.org", "uses http://"),
            ("http://192.168.1.5/{z}/{x}/{y}.png", "https://*.tile.openstreetmap.org", "uses http://"),
            ("https://evil.example; script-src *", "https://*.tile.openstreetmap.org", "not a tile address"),
            ("https://x.example/tiles.png", "https://*.tile.openstreetmap.org", "not a tile address"),
            ("javascript:alert(1)//{z}{x}{y}", "https://*.tile.openstreetmap.org", "not a tile address"),
            ("https://a b.example/{z}/{x}/{y}.png", "https://*.tile.openstreetmap.org", "not a tile address"),
        ]
        for url, source, problem in cases:
            with mock.patch.dict(os.environ, {"ZASYA_TILE_URL": url}):
                got_url, _, got_source, got_problem = server.tile_settings()
                self.assertEqual(got_source, source, url)
                self.assertEqual(got_url, url if problem is None else server.DEFAULT_TILE_URL, url)
                self.assertEqual(problem is None, got_problem is None, url)
                if problem:
                    self.assertIn(problem, got_problem)
                status, _, res = self.get("/")
                if status == 200:
                    self.assertIn(f"img-src 'self' data: blob: {source};", res.getheader("Content-Security-Policy"))
        attribution = ('Tiles &copy; <a href="https://stadiamaps.com/">Stadia</a> <img src=x onerror=alert(1)> '
                       '<a href="javascript:alert(1)">x</a>')
        with mock.patch.dict(os.environ, {"ZASYA_TILE_ATTRIBUTION": attribution}):
            shown = self.get("/api/meta")[1]["tile_attribution"]
        self.assertEqual(shown, 'Tiles &copy; <a href="https://stadiamaps.com/">Stadia</a> &lt;img src=x '
                                'onerror=alert(1)&gt; &lt;a href="javascript:alert(1)"&gt;x</a>')

    def test_startup_log_mentions_contact_and_tiles(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": "http://192.168.1.20:8000"}), \
                contextlib.redirect_stdout(out):
            server.store_report()
        self.assertIn("Contact email   OFF  not set", out.getvalue())
        self.assertIn("NOTE: map tiles come from openstreetmap.org", out.getvalue())
        self.assertNotIn("WARNING", out.getvalue())  # testing on the local network: a note is enough
        with contextlib.redirect_stdout(io.StringIO()) as out:  # live (https) without a contact: a warning
            server.store_report()
        self.assertIn("WARNING: ZASYA_CONTACT_EMAIL is not set", out.getvalue())
        env = {"ZASYA_CONTACT_EMAIL": "help@zasya.mn", "ZASYA_TILE_URL": "https://t.example/{z}/{x}/{y}.png"}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()) as out:
            server.store_report()
        self.assertIn("Contact email   on   help@zasya.mn", out.getvalue())
        self.assertIn("Map tiles       on   https://t.example/{z}/{x}/{y}.png", out.getvalue())
        self.assertNotIn("NOTE", out.getvalue())


class TermsGateTests(StoreCase):
    """Reporting and liking need the terms agreed to: accounts from before the terms (and those
    made on the command line, App Review's too) agree in the app or on the website first."""

    def test_accounts_without_the_terms_agree_first(self):
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        h = bearer(self.app_token())
        issue = self.upload(headers=bearer(self.app_token("Tuya")), device="phone-tuya")[1]["issue_id"]
        with server.db() as conn:  # Bat's account is from before the terms
            conn.execute("UPDATE users SET terms_accepted_at = NULL WHERE username = 'Bat'")
        self.assertFalse(self.get("/api/auth/me", h)[1]["user"]["terms_accepted"])
        status, body, _ = self.upload(headers=h, device="phone-bat-1")
        self.assertEqual((status, body["error"]), (403, "terms_required"))
        status, body, _ = self.post(f"/api/issues/{issue}/like", {}, h)
        self.assertEqual((status, body["error"]), (403, "terms_required"))
        status, body, _ = self.post(f"/api/issues/{issue}/fix", fix_body("phone-bat-1"), h)
        self.assertEqual((status, body["error"]), (403, "terms_required"))
        for value in (None, False, "true", 1):
            status, out, _ = self.post("/api/auth/accept-terms", {} if value is None else {"accept_terms": value}, h)
            self.assertEqual((status, out["error"]), (400, "terms_required"), value)
        self.assertEqual(self.post("/api/auth/accept-terms", {"accept_terms": True})[1]["error"], "auth_required")
        site = self.site()
        self.assertEqual(self.post("/api/auth/accept-terms", {"accept_terms": True},
                                   {"Cookie": site["Cookie"]})[1]["error"], "csrf_failed")
        status, out, res = self.post("/api/auth/accept-terms", {"accept_terms": True}, h)
        self.assertEqual((status, out["user"]["terms_accepted"], out["user"]["username"]), (200, True, "Bat"))
        self.assertEqual(res.getheader("Cache-Control"), "no-store")
        stamp = self.user("Bat")["terms_accepted_at"]
        self.assertEqual(stamp, auth.iso(self.clock.now))
        self.clock.advance(days=1)
        self.assertEqual(self.post("/api/auth/accept-terms", {"accept_terms": True}, site)[0], 200)
        self.assertEqual(self.user("Bat")["terms_accepted_at"], stamp)  # agreeing again keeps the first date
        self.assertEqual(self.upload(headers=h, device="phone-bat-1")[0], 201)
        self.assertTrue(self.post(f"/api/issues/{issue}/like", {}, h)[1]["liked"])
        self.assertEqual(self.post(f"/api/issues/{issue}/fix", fix_body("phone-bat-1"), h)[0], 201)
        self.assertTrue(self.login()[1]["user"]["terms_accepted"])


class BlockTests(StoreCase):
    """Blocking someone (guideline 1.2): the blocker no longer sees anything that person sent."""

    def setUp(self):
        super().setUp()
        for name in ("Bat", "Tuya", "Dorj"):
            self.signup(name, f"{name.lower()}@example.mn")
        self.bat, self.tuya, self.dorj = (bearer(self.app_token(n)) for n in ("Bat", "Tuya", "Dorj"))
        # A: Tuya's photo first, then Bat's. B (about 550 m away): Tuya's only. C (2 km): Bat's only.
        first = self.upload(headers=self.tuya, device="phone-tuya", description="TUYA-TEXT", tags=["pothole", "tuya-tag"])[1]
        self.a, self.tuya_report = first["issue_id"], first["report_id"]
        self.bat_report = self.upload(headers=self.bat, device="phone-bat-1", issue_id=self.a, description="BAT-TEXT",
                                      tags=["pothole"])[1]["report_id"]
        self.b = self.upload(headers=self.tuya, device="phone-tuya", lat=UB[0] + 0.005)[1]["issue_id"]
        self.c = self.upload(headers=self.bat, device="phone-bat-1", lat=UB[0] + 0.02)[1]["issue_id"]

    def block(self, report, headers, **body):
        return self.post(f"/api/reports/{report}/block", {"device_id": "phone-dorj", **body}, headers)

    def ids(self, headers=None, path="/api/issues"):
        return {i["id"] for i in self.get(path, headers)[1]["issues"]}

    def test_the_blocked_persons_reports_are_gone_for_the_blocker_only(self):
        status, body, _ = self.block(self.tuya_report, self.dorj, reason="inappropriate")
        self.assertEqual((status, body), (200, {"ok": True, "issue_hidden": False}))  # nothing about flags
        # B (Tuya's only) is gone for Dorj; A shows Bat's report alone, with Bat's photo and words
        self.assertEqual(self.ids(self.dorj), {self.a, self.c})
        listed = {i["id"]: i for i in self.get("/api/issues", self.dorj)[1]["issues"]}
        bat_photo = self.rows("SELECT photo FROM reports WHERE id = ?", self.bat_report)[0][0]
        self.assertEqual((listed[self.a]["description"], listed[self.a]["photo_url"], listed[self.a]["tags"]),
                         ("BAT-TEXT", f"/uploads/{bat_photo}", ["pothole"]))
        detail = self.detail(self.a, self.dorj)[1]
        self.assertEqual(([r["id"] for r in detail["reports"]], detail["description"], detail["tags"]),
                         ([self.bat_report], "BAT-TEXT", ["pothole"]))
        self.assertEqual(self.detail(self.b, self.dorj)[0], 404)
        nearby = f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}&radius=1000"
        self.assertEqual(self.ids(self.dorj, nearby), {self.a})
        self.assertNotIn("TUYA-TEXT", self.get("/api/issues.csv", self.dorj)[1].decode("utf-8-sig"))
        self.assertEqual(self.get("/api/issues", self.dorj)[2].getheader("Cache-Control"), "private, no-store")
        # everyone else still sees everything (and the shared, cached list isn't Dorj's)
        self.assertEqual(self.ids(), {self.a, self.b, self.c})
        self.assertEqual(self.ids(self.bat), {self.a, self.b, self.c})
        self.assertEqual(self.ids(None, nearby), {self.a, self.b})
        self.assertEqual(len(self.detail(self.a)[1]["reports"]), 2)
        self.assertEqual(self.detail(self.a)[1]["description"], "TUYA-TEXT")
        # the moderators hear of it: the photo is reported, with the reason given
        self.assertEqual(tuple(self.rows("SELECT report_id, device_id, reason FROM photo_flags")[0]),
                         (self.tuya_report, "phone-dorj", "inappropriate"))
        # the website (cookie) shows Dorj the same
        self.assertEqual(self.ids({"Cookie": self.site("Dorj")["Cookie"]}), {self.a, self.c})
        # and "Unblock all" brings everything back
        self.assertEqual(self.get("/api/auth/me", self.dorj)[1]["user"]["blocked_count"], 1)
        self.assertEqual(self.post("/api/auth/unblock-all", {}, self.dorj)[1], {"ok": True, "unblocked": 1})
        self.assertEqual(self.ids(self.dorj), {self.a, self.b, self.c})
        self.assertEqual(self.get("/api/auth/me", self.dorj)[1]["user"]["blocked_count"], 0)

    def test_an_issue_with_nothing_left_is_hidden_for_the_blocker(self):
        only = self.rows("SELECT id FROM reports WHERE issue_id = ?", self.b)[0][0]
        status, body, _ = self.block(only, self.dorj, reason="nonsense")
        self.assertEqual((status, body["issue_hidden"]), (200, True))
        self.assertEqual(self.rows("SELECT reason FROM photo_flags")[0][0], "other")  # unknown reason: "other"
        # without a device id the flag is the account's
        self.assertEqual(self.post(f"/api/reports/{self.bat_report}/block", {}, self.dorj)[0], 200)
        self.assertEqual(self.rows("SELECT device_id FROM photo_flags WHERE report_id = ?", self.bat_report)[0][0],
                         f"account:{self.user('Dorj')['id']}")
        self.assertEqual(self.ids(self.dorj), set())  # Tuya's and Bat's reports: nothing is left

    def test_nobody_can_ask_which_photos_an_account_reported(self):
        """A block sent without a device id flags the photo under the account, with a key no device
        id can be (device ids have no ':'): asking for the issue with ?device_id=account-N (or the
        key itself) can't show anyone which photos that account reported, or count its flags."""
        dorj = self.user("Dorj")["id"]
        self.assertEqual(self.post(f"/api/reports/{self.tuya_report}/block", {}, self.dorj)[0], 200)
        self.assertEqual(self.rows("SELECT device_id FROM photo_flags")[0][0], f"account:{dorj}")
        for device in (f"account-{dorj}", f"account:{dorj}", f"account-{dorj:08d}"):
            status, detail, _ = self.get(f"/api/issues/{self.a}?device_id={urllib.parse.quote(device)}")
            self.assertEqual(status, 200)
            self.assertEqual({r["id"]: r["flagged_by_me"] for r in detail["reports"]},
                             {self.tuya_report: False, self.bat_report: False}, device)
        # and no client can flag (or later read back) under an account's key
        status, body, _ = self.post(f"/api/reports/{self.bat_report}/flag",
                                    {"device_id": f"account:{dorj}", "reason": "person"})
        self.assertEqual((status, body["error"]), (400, "bad_device"))

    def test_nobody_can_ask_which_posts_someone_reported(self):
        """Post reports are anonymous like photo reports: only a well-formed device id (no ':') can
        send one or ask about its own, so no key that stands for an account can be used for either."""
        dorj = self.user("Dorj")["id"]
        status, body, _ = self.post(f"/api/issues/{self.a}/flag", {"device_id": f"account:{dorj}", "reason": "fake"})
        self.assertEqual((status, body["error"]), (400, "bad_device"))
        self.assertEqual(self.count("SELECT COUNT(*) FROM issue_flags"), 0)
        with server.db() as conn:  # even a row under such a key (none can be made) can't be asked about
            conn.execute("INSERT INTO issue_flags (issue_id, device_id, reason, created_at) VALUES (?, ?, 'fake', 't')",
                         (self.a, f"account:{dorj}"))
        for device in (f"account-{dorj}", f"account:{dorj}"):
            status, detail, _ = self.get(f"/api/issues/{self.a}?device_id={urllib.parse.quote(device)}")
            self.assertEqual((status, detail["flagged_by_me"]), (200, False), device)
        self.assertEqual(self.post(f"/api/issues/{self.a}/flag", {"device_id": "phone-dorj", "reason": "fake"},
                                   self.dorj)[1], {"flagged": True})
        self.assertTrue(self.get(f"/api/issues/{self.a}?device_id=phone-dorj")[1]["flagged_by_me"])
        self.assertFalse(self.get(f"/api/issues/{self.a}?device_id=phone-tuya")[1]["flagged_by_me"])

    def test_account_flags_of_older_versions_get_the_new_key(self):
        dorj = self.user("Dorj")["id"]
        with server.db() as conn:  # what an older server wrote for a block without a device id
            conn.executemany("INSERT INTO photo_flags (report_id, device_id, reason, created_at) VALUES (?, ?, 'other', 't')",
                             [(self.tuya_report, f"account-{dorj}"), (self.bat_report, "account-phone-01")])
        server.init_db()
        self.assertEqual(sorted(tuple(r) for r in self.rows("SELECT report_id, device_id FROM photo_flags")),
                         sorted([(self.tuya_report, f"account:{dorj}"), (self.bat_report, "account-phone-01")]))
        detail = self.get(f"/api/issues/{self.a}?device_id=account-{dorj}")[1]
        self.assertFalse(any(r["flagged_by_me"] for r in detail["reports"]))
        server.init_db()  # every start: nothing more changes
        self.assertEqual(self.count("SELECT COUNT(*) FROM photo_flags WHERE device_id = ?", f"account:{dorj}"), 1)

    def test_reports_from_before_accounts_are_blocked_by_device(self):
        with server.db() as conn:
            old = server.create_demo_report(conn, report_body("old-phone-1", lat=UB[0] + 0.03, description="OLD"))
        self.block(old["report_id"], self.dorj)
        self.assertEqual(self.rows("SELECT author FROM blocks")[0][0], "dold-phone-1")
        self.assertNotIn(old["issue_id"], self.ids(self.dorj))
        self.assertIn(old["issue_id"], self.ids())

    def test_rules(self):
        self.assertEqual(self.block(self.tuya_report, None)[1]["error"], "auth_required")
        status, body, _ = self.block(self.bat_report, self.bat)
        self.assertEqual((status, body["error"]), (400, "own_report"))
        self.assertEqual(self.block(99999, self.dorj)[0], 404)
        site = self.site("Dorj")
        self.assertEqual(self.block(self.tuya_report, {"Cookie": site["Cookie"]})[1]["error"], "csrf_failed")
        self.assertEqual(self.count("SELECT COUNT(*) FROM blocks"), 0)
        self.assertEqual(self.block(self.tuya_report, site)[0], 200)
        self.assertEqual(self.block(self.tuya_report, site)[0], 200)  # again: still one block, one flag
        self.assertEqual((self.count("SELECT COUNT(*) FROM blocks"), self.count("SELECT COUNT(*) FROM photo_flags")),
                         (1, 1))
        self.assertEqual((server.BLOCK_LIMIT.limit, server.BLOCK_LIMIT.seconds), (60, 3600))
        with mock.patch.object(server, "BLOCK_LIMIT", server.RateLimit(0, 3600)):
            self.assertEqual(self.block(self.bat_report, self.dorj)[1]["error"], "rate_limited")

    def test_deleting_an_account_takes_its_blocks_both_ways(self):
        self.block(self.tuya_report, self.dorj)
        self.post(f"/api/reports/{self.bat_report}/block", {}, self.tuya)
        self.assertEqual(self.count("SELECT COUNT(*) FROM blocks"), 2)
        self.assertEqual(self.post("/api/auth/delete-account", {"password": PW}, self.tuya)[0], 200)
        self.assertEqual(self.count("SELECT COUNT(*) FROM blocks"), 0)  # Tuya's own, and Dorj's of Tuya


class TextFilterTests(StoreCase):
    """Descriptions and tags are published: words that never are get refused before any photo work
    (the AI check, when on, judges the text too: test_moderation)."""

    def test_blocked_words(self):
        self.signup()
        h = bearer(self.app_token())
        for kw in ({"description": "Энэ fucking нүх"}, {"description": "ПИЗДА"}, {"tags": ["pothole", "сука"]},
                   {"description": "shit."}, {"tags": ["blyat-road"]}):
            status, body, _ = self.upload(headers=h, device="phone-bat-1", **kw)
            self.assertEqual((status, body["error"], body["reason"]), (422, "text_rejected", "inappropriate_text"), kw)
        self.assertEqual(self.files(), [])
        self.assertEqual(self.count("SELECT COUNT(*) FROM rejections"), 0)  # the photo was fine: nothing counted
        # ordinary words with one inside, and the common phrase for rubbish, are fine
        for n, text in enumerate(("Хог новш овоорсон", "Хуйвалдаан биш, жинхэнэ нүх", "Shitake? No, a pothole.",
                                  "Assessment of the class")):
            status, body, _ = self.upload(headers=h, device="phone-bat-1", description=text, lat=UB[0] + 0.001 * n)
            self.assertEqual(status, 201, (text, body))
        # the operator's own words (ZASYA_BLOCKED_WORDS; "*" = any ending)
        with mock.patch.dict(os.environ, {"ZASYA_BLOCKED_WORDS": "муухай, тэнэг*"}):
            for text in ("Тэнэгүүд", "МУУХАЙ"):
                self.assertEqual(self.upload(headers=h, device="phone-bat-1", description=text)[1]["error"],
                                 "text_rejected", text)
        self.assertEqual(self.upload(headers=h, device="phone-bat-1", description="Тэнэгүүд", lat=UB[0] + 0.01)[0], 201)


class HousekeepingTests(StoreCase):
    def test_deletes_never_wait_for_the_log_to_empty(self):
        """Emptying the WAL after a delete waits for every reader to finish. It runs in the
        background on its own connection, without DB_LOCK: the delete answers at once."""
        self.signup()
        h = bearer(self.app_token())
        reports = [self.upload(headers=h, device="phone-bat-1", lat=UB[0] + 0.01 * k)[1]["report_id"] for k in range(2)]
        seen = []
        real = server.checkpoint_wal

        def spy():
            seen.append((threading.current_thread() is threading.main_thread(), server.DB_LOCK.locked()))
            return real()

        reader = sqlite3.connect(server.DB_PATH)  # someone reading a long list meanwhile
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM reports").fetchone()
        try:
            with mock.patch.object(server, "checkpoint_wal", spy), mock.patch.object(server, "CHECKPOINT_TRIES", 2), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                started = time.monotonic()
                status, _, _ = self.http.request("POST", f"/api/reports/{reports[0]}/delete", {}, h)
                self.assertLess(time.monotonic() - started, 2.0)  # not the 10 s busy timeout
                self.assertEqual(status, 200)
                self.assertTrue(server.wait_background())
        finally:
            reader.close()
        self.assertEqual(seen, [(False, False)])  # a thread of its own, DB_LOCK free
        self.assertIn("could not be emptied", err.getvalue())  # the reader never let go
        # the next delete empties it
        self.assertEqual(self.post(f"/api/reports/{reports[1]}/delete", {}, h)[0], 200)
        wal = server.DB_PATH + "-wal"
        self.assertTrue(not os.path.exists(wal) or os.path.getsize(wal) == 0)

    def test_request_log_leaves_out_query_strings(self):
        line = server.log_line("10.1.1.1", '"GET /api/issues/7?device_id=phone-abcdef123456 HTTP/1.1" 200 -')
        self.assertEqual(line, '10.1.1.1 "GET /api/issues/7 HTTP/1.1" 200 -\n')
        self.assertEqual(server.log_line("::1", "code 400, message Bad request ('GET /?x=1')"),
                         "::1 code 400, message Bad request ('GET /')\n")


# ---------------------------------------------------------------- App Review's account

class ReviewerTests(StoreCase):
    def make_reviewer(self, name="Reviewer", email="review@example.mn"):
        self.signup(name, email)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(server.cli_make_reviewer(name), 0)
        return bearer(self.app_token(name))

    def abroad(self, headers, **extra):
        return self.upload(headers=headers, device="review-phone", lat=CUPERTINO[0], lng=CUPERTINO[1], **extra)

    def test_only_the_reviewer_may_report_from_abroad(self):
        self.signup()
        status, body, _ = self.abroad(bearer(self.app_token()))
        self.assertEqual((status, body["error"]), (422, "outside_mongolia"))
        h = self.make_reviewer()
        status, body, _ = self.abroad(h)
        self.assertEqual(status, 201, body)
        issue = body["issue"]
        self.assertEqual((issue["is_demo"], issue["province"], issue["district"]), (True, "Outside Mongolia", None))
        listed = {i["id"]: i for i in self.get("/api/issues")[1]["issues"]}
        self.assertTrue(listed[issue["id"]]["is_demo"])
        # a second photo from there joins it; inside Mongolia the reviewer reports like anyone else
        status, body, _ = self.abroad(h, issue_id=issue["id"])
        self.assertEqual((status, body["merged"]), (201, True))
        status, body, _ = self.upload(headers=h, device="review-phone")
        self.assertEqual((body["issue"]["is_demo"], body["issue"]["province"]), (False, "Ulaanbaatar"))
        # rejected uploads from abroad are recorded as such, not in some aimag
        with server.db() as conn:
            server.record_rejection(conn, {"lat": CUPERTINO[0], "lng": CUPERTINO[1], "device_id": "review-phone"},
                                    "unclear", "10.1.1.1")
        self.assertEqual(tuple(self.rows("SELECT province, district FROM rejections")[0]), ("Outside Mongolia", None))

    def test_clients_cannot_make_reviewers_or_demo_issues(self):
        status, _, _ = self.register(is_reviewer=1, role="moderator")
        self.assertEqual(status, 201)
        self.assertEqual(self.user("Bat")["is_reviewer"], 0)
        self.assertEqual(self.verify(self.link("verify"))[0], 200)
        h = bearer(self.app_token())
        status, body, _ = self.upload(headers=h, is_demo=True, province="Outside Mongolia", is_reviewer=True)
        self.assertEqual((status, body["issue"]["is_demo"], body["issue"]["province"]), (201, False, "Ulaanbaatar"))
        status, body, _ = self.upload(headers=h, lat=CUPERTINO[0], lng=CUPERTINO[1], is_reviewer=True, is_demo=True)
        self.assertEqual((status, body["error"]), (422, "outside_mongolia"))
        self.assertNotIn("is_reviewer", self.get("/api/auth/me", h)[1]["user"])

    def test_reports_from_abroad_are_deleted_after_7_days(self):
        h = self.make_reviewer()
        old = self.abroad(h)[1]["issue_id"]
        inside = self.upload(headers=h, device="review-phone")[1]["issue_id"]
        files = self.files()
        self.assertTrue(files)
        self.clock.advance(days=6, hours=23)
        server.init_db()  # a start: too early
        self.assertEqual(self.detail(old)[0], 200)
        self.clock.advance(hours=1, minutes=1)
        # the next report (anyone's, anywhere) clears it away first
        self.signup("Tuya", "tuya@example.mn")
        self.assertEqual(self.upload(headers=bearer(self.app_token("Tuya")), device="tuya-phone",
                                     lat=UB[0] + 0.05)[0], 201)
        self.assertEqual(self.detail(old)[0], 404)
        self.assertEqual(self.count("SELECT COUNT(*) FROM issues WHERE id = ?", old), 0)
        self.assertEqual(self.detail(inside)[0], 200)  # only the demo issues from abroad
        old_photos = {f for f in files if f not in self.files()}
        self.assertTrue(old_photos)
        # at a start too
        newer = self.abroad(h)[1]["issue_id"]
        self.clock.advance(days=7, minutes=1)
        server.init_db()
        self.assertEqual(self.detail(newer)[0], 404)
        # and a moderator can delete one earlier
        mod = self.moderator()
        early = self.abroad(h)[1]["issue_id"]
        self.assertEqual(self.post(f"/api/admin/issues/{early}/delete", {}, mod)[0], 200)

    def test_the_reviewer_sends_fix_photos_for_its_own_demo_issues_only(self):
        """App Review tries "It's fixed" where it is: on its own demo issue from abroad. A real issue
        is "not found" for it (it could close real problems from anywhere otherwise), the AI never
        approves its fix photos on its own, and they are deleted with the demo issue after 7 days."""
        h = self.make_reviewer()
        self.signup("Tuya", "tuya@example.mn")
        real = self.upload(headers=bearer(self.app_token("Tuya")), device="tuya-phone")[1]["issue_id"]
        demo = self.abroad(h)[1]["issue_id"]
        status, body, _ = self.post(f"/api/issues/{real}/fix", fix_body("review-phone"), h)
        self.assertEqual((status, body["error"]), (404, "not_found"))
        here = {"lat": CUPERTINO[0] + 0.0001, "lng": CUPERTINO[1]}  # ~11 m from its demo issue
        status, body, _ = self.post(f"/api/issues/{demo}/fix", fix_body("review-phone", **here), h)
        self.assertEqual((status, body["status"], body["issue"]["fix_pending"], body["issue"]["my_fix"]),
                         (201, "pending", True, "pending"))
        fix_id = body["fix_id"]
        files = {name for r in self.rows("SELECT photo, thumb FROM fix_claims") for name in r if name}
        self.assertTrue(files and files <= set(self.files()))
        # the AI's sure verdict never approves it (an old enough account otherwise would be)
        sure = server.moderation.FixCheck("fixed", 0.99)
        with server.db() as conn:
            conn.execute("UPDATE users SET created_at = '2020-01-01T00:00:00Z'")
            claim = conn.execute("SELECT * FROM fix_claims WHERE id = ?", (fix_id,)).fetchone()
            self.assertFalse(server.ai_may_approve(conn, claim, sure))
            conn.execute("UPDATE users SET is_reviewer = 0 WHERE username = 'Reviewer'")
            self.assertTrue(server.ai_may_approve(conn, claim, sure))  # the reviewer flag is what stops it
            conn.execute("UPDATE users SET is_reviewer = 1 WHERE username = 'Reviewer'")
        # deleted with its demo issue, photos included
        self.clock.advance(days=7, minutes=1)
        server.init_db()
        self.assertEqual(self.detail(demo)[0], 404)
        self.assertEqual(self.count("SELECT COUNT(*) FROM fix_claims"), 0)
        self.assertEqual(files & set(self.files()), set())

    def test_command_line(self):
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=["Apple.Review", "apple@example.mn"]), \
                mock.patch.object(server.getpass, "getpass", side_effect=["Test-Drive-2026!"] * 2), \
                contextlib.redirect_stdout(out):
            self.assertEqual(server.cli_create_reviewer(), 0)
        self.assertIn("Reviewer Apple.Review created", out.getvalue())
        self.assertNotIn("Test-Drive-2026!", out.getvalue())
        user = self.user("Apple.Review")
        self.assertEqual((user["role"], user["is_reviewer"], user["email_verified"]), ("user", 1, 1))
        self.assertIsNone(user["terms_accepted_at"])  # App Review agrees in the app, like everyone
        h = bearer(self.app_token("Apple.Review", "Test-Drive-2026!"))
        self.assertFalse(self.get("/api/auth/me", h)[1]["user"]["terms_accepted"])
        status, body, _ = self.upload(headers=h, device="review-phone", lat=CUPERTINO[0], lng=CUPERTINO[1])
        self.assertEqual((status, body["error"]), (403, "terms_required"))
        self.assertTrue(self.post("/api/auth/accept-terms", {"accept_terms": True}, h)[1]["user"]["terms_accepted"])
        self.assertEqual(self.upload(headers=h, device="review-phone", lat=CUPERTINO[0], lng=CUPERTINO[1])[0], 201)
        self.assertEqual(self.get("/api/admin/summary", h)[1]["error"], "not_moderator")  # no moderator powers
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(server.cli_make_moderator("Apple.Review"), 1)  # a reviewer is no moderator
            self.assertEqual(server.cli_remove_reviewer("Apple.Review"), 0)
            self.assertEqual(server.cli_remove_reviewer("Apple.Review"), 0)
            self.assertEqual(server.cli_make_reviewer("nobody"), 1)
        self.assertIn("no longer a reviewer", out.getvalue())
        self.assertEqual(self.user("Apple.Review")["is_reviewer"], 0)
        status, body, _ = self.upload(headers=h, device="review-phone", lat=CUPERTINO[0], lng=CUPERTINO[1])
        self.assertEqual(body["error"], "outside_mongolia")
        self.moderator()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(server.cli_make_reviewer("Moder"), 1)  # moderators can't be reviewers
        self.assertEqual(self.user("Moder")["is_reviewer"], 0)
        # through main(), without starting the server
        self.addCleanup(setattr, server, "SERVER_PORT", server.SERVER_PORT)
        with mock.patch.object(server, "Server", side_effect=AssertionError("server started")), \
                mock.patch.object(sys, "argv", ["server.py", "--make-reviewer", "Apple.Review"]), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as done:
                server.main()
        self.assertEqual(done.exception.code, 0)
        self.assertEqual(self.user("Apple.Review")["is_reviewer"], 1)


# ---------------------------------------------------------------- deleting one's own reports

class DeleteOwnReportTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        self.bat, self.tuya = bearer(self.app_token()), bearer(self.app_token("Tuya"))
        first = self.upload(headers=self.tuya, device="phone-tuya")[1]
        self.issue, self.tuya_report = first["issue_id"], first["report_id"]
        self.bat_report = self.upload(headers=self.bat, device="phone-bat-1", issue_id=self.issue)[1]["report_id"]

    def remove(self, report, headers):
        return self.post(f"/api/reports/{report}/delete", {}, headers)

    def test_mine_is_the_signed_in_accounts(self):
        def mine(headers=None):
            return {r["id"]: r["mine"] for r in self.detail(self.issue, headers)[1]["reports"]}

        self.assertEqual(mine(), {self.tuya_report: False, self.bat_report: False})
        self.assertEqual(mine(self.bat), {self.tuya_report: False, self.bat_report: True})
        self.assertEqual(mine({"Cookie": self.site()["Cookie"]}), {self.tuya_report: False, self.bat_report: True})
        self.assertEqual(mine(self.tuya), {self.tuya_report: True, self.bat_report: False})
        self.assertEqual(mine(bearer("x" * 43)), {self.tuya_report: False, self.bat_report: False})
        text = json.dumps(self.detail(self.issue, self.bat)[1])
        for secret in ("user_id", "Bat", "Tuya", '"email"'):
            self.assertNotIn(secret, text)
        self.assertEqual(self.detail(self.issue, self.bat)[2].getheader("Cache-Control"), "private, no-store")

    def test_a_post_report_from_the_website(self):
        """The website's "Report post" is anonymous (the browser's device id): it works with the
        session cookie, with or without its CSRF token, the answer says nothing about the account
        or a count, and the detail the page loads next still knows whose reports are "mine"."""
        site = self.site()
        post = f"/api/issues/{self.issue}/flag"
        for headers in (site, {"Cookie": site["Cookie"]}, {"Cookie": site["Cookie"], "X-CSRF-Token": "stale"}):
            status, body, _ = self.post(post, {"device_id": "web-bat-browser", "reason": "duplicate"}, headers)
            self.assertEqual((status, body), (200, {"flagged": True}), headers)
        self.assertEqual([tuple(r) for r in self.rows("SELECT issue_id, device_id, reason, kept FROM issue_flags")],
                         [(self.issue, "web-bat-browser", "duplicate", 0)])  # once per device
        status, detail, _ = self.get(f"/api/issues/{self.issue}?device_id=web-bat-browser", {"Cookie": site["Cookie"]})
        self.assertEqual((status, detail["flagged_by_me"]), (200, True))
        self.assertEqual({r["id"]: r["mine"] for r in detail["reports"]}, {self.tuya_report: False, self.bat_report: True})
        self.assertFalse(self.get(f"/api/issues/{self.issue}?device_id=web-tuya-browser")[1]["flagged_by_me"])

    def test_only_the_owner_deletes(self):
        self.assertEqual(self.remove(self.bat_report, None)[1]["error"], "auth_required")
        status, body, _ = self.remove(self.tuya_report, self.bat)
        self.assertEqual((status, body["error"]), (403, "not_owner"))
        self.assertEqual(self.remove(99999, self.bat)[:2], (404, {"error": "not_found", "message": "Photo not found"}))
        site = self.site()
        self.assertEqual(self.remove(self.bat_report, {"Cookie": site["Cookie"]})[1]["error"], "csrf_failed")
        self.assertEqual(self.count("SELECT COUNT(*) FROM reports"), 2)
        before = self.files()
        photo = self.rows("SELECT photo, thumb FROM reports WHERE id = ?", self.bat_report)[0]
        status, body, _ = self.remove(self.bat_report, site)
        self.assertEqual((status, body), (200, {"ok": True, "issue_deleted": False}))
        self.assertEqual(self.count("SELECT COUNT(*) FROM reports WHERE id = ?", self.bat_report), 0)
        gone = set(before) - set(self.files())
        self.assertEqual(gone, {name for name in photo if name})  # the photo and its thumbnail, if any
        self.assertEqual(self.remove(self.bat_report, self.bat)[0], 404)  # already gone
        detail = self.detail(self.issue)[1]
        self.assertEqual((detail["report_count"], detail["photo_count"]), (1, 1))

    def test_the_last_report_takes_the_issue_along(self):
        self.remove(self.bat_report, self.bat)
        status, body, _ = self.remove(self.tuya_report, self.tuya)
        self.assertEqual((status, body), (200, {"ok": True, "issue_deleted": True}))
        self.assertEqual(self.detail(self.issue)[0], 404)
        self.assertEqual(self.count("SELECT COUNT(*) FROM issues"), 0)
        self.assertEqual(self.files(), [])

    def test_hidden_reports_and_what_is_left(self):
        with server.db() as conn:  # Tuya's photo was hidden by others' flags (before only moderators hid)
            conn.execute("UPDATE reports SET hidden = 1, hidden_reason = 'flags' WHERE id = ?", (self.tuya_report,))
            server.refresh_counts(conn, self.issue)
        # someone else's hidden report is not found, as if it didn't exist
        self.assertEqual(self.remove(self.tuya_report, self.bat)[:2],
                         (404, {"error": "not_found", "message": "Photo not found"}))
        status, body, _ = self.remove(self.bat_report, self.bat)
        self.assertEqual((status, body["issue_deleted"]), (200, True))  # only a hidden photo is left
        self.assertEqual(self.detail(self.issue)[0], 404)
        self.assertEqual(self.count("SELECT hidden FROM issues WHERE id = ?", self.issue), 1)
        # but its owner can still delete it: hidden is not deleted, and a hide (by flags back then, or
        # by a moderator) must not keep a photo (with its place and time) stored against its sender's wish
        before = self.files()
        status, body, _ = self.remove(self.tuya_report, self.tuya)
        self.assertEqual((status, body), (200, {"ok": True, "issue_deleted": True}))
        self.assertEqual(self.count("SELECT COUNT(*) FROM issues"), 0)
        self.assertTrue(before and self.files() == [])

    def test_the_cover_and_the_list_follow(self):
        bat_issue = self.upload(headers=self.bat, device="phone-bat-1", lat=UB[0] + 0.01,
                                description="Bat's own")[1]["issue_id"]
        with server.db() as conn:
            conn.execute("UPDATE reports SET description = '' WHERE id = ?", (self.tuya_report,))
            server.refresh_counts(conn, self.issue)
        listed = {i["id"]: i for i in self.get("/api/issues?status=all")[1]["issues"]}
        self.assertEqual(listed[self.issue]["description"], "Том нүх")  # Bat's text (the first one left)
        self.remove(self.bat_report, self.bat)
        listed = {i["id"]: i for i in self.get("/api/issues?status=all")[1]["issues"]}
        tuya_photo = self.rows("SELECT photo FROM reports WHERE id = ?", self.tuya_report)[0][0]
        self.assertEqual((listed[self.issue]["description"], listed[self.issue]["photo_url"]),
                         ("", f"/uploads/{tuya_photo}"))
        self.assertIn(bat_issue, listed)

    def test_limited_per_account(self):
        self.assertEqual((server.REPORT_DELETE_LIMIT.limit, server.REPORT_DELETE_LIMIT.seconds), (60, 3600))
        with mock.patch.object(server, "REPORT_DELETE_LIMIT", server.RateLimit(1, 3600)):
            self.assertEqual(self.remove(99999, self.bat)[0], 404)
            status, body, _ = self.remove(self.bat_report, self.bat)
            self.assertEqual((status, body["error"]), (429, "rate_limited"))
            self.assertEqual(self.remove(self.tuya_report, self.tuya)[0], 200)  # other accounts go on


if __name__ == "__main__":
    unittest.main()
