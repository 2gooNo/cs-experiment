"""Tests for likes with accounts: only a signed-in account with a confirmed email that isn't
banned can like (the website's cookie with its CSRF token, or the app's bearer token), once per
account and at most 120 times an hour; "liked" in the public issue detail is the signed-in
account's, and a bad or expired token there just reads as anonymous; the anonymous per-device
likes from before accounts still count, so rankings stay as they were; photo and post reports
stay anonymous. On request, also migrates a copy of a real database.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_likes.py -v

Standard library only (it uses test_auth.py's fixtures), so it also runs with a plain python.exe.
All data goes to a temp directory. The migration of a real database's copy runs only with
ZASYA_TEST_REAL_DB set (see RealDatabaseTests); that database is only ever copied, never opened.
"""

import contextlib
import csv
import io
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_auth
from test_auth import UB, bearer, report_body

auth, server = test_auth.auth, test_auth.server
REAL_DB_ENV = "ZASYA_TEST_REAL_DB"  # e.g. server\data\zasya.db: RealDatabaseTests migrates a copy
DETAIL_KEYS = {"id", "lat", "lng", "province", "district", "status", "report_count", "like_count", "fixed_votes",
               "score", "tags", "description", "photo_url", "thumb_url", "is_demo", "created_at", "updated_at",
               "fixed_at", "fix_pending", "reports", "photo_count", "fixed_votes_needed", "liked", "voted_fixed",
               "flagged_by_me", "my_fix", "after_photo"}


def setUpModule():
    # test_auth.py deletes its temp directory once its own tests are done; these use it as well.
    os.makedirs(test_auth.TMP, exist_ok=True)


def tearDownModule():
    shutil.rmtree(test_auth.TMP, ignore_errors=True)


class LikeCase(test_auth.AuthCase):
    def setUp(self):
        super().setUp()
        with server.db() as conn:
            self.issue = server.create_demo_report(conn, report_body())["issue_id"]

    def like(self, issue=None, headers=None, body=None, ip=None):
        return self.post(f"/api/issues/{issue or self.issue}/like", {} if body is None else body, headers, ip)

    def detail(self, issue=None, headers=None, query=""):
        status, body, _ = self.get(f"/api/issues/{issue or self.issue}{query}", headers)
        self.assertEqual(status, 200, body)
        return body

    def count(self, table):
        return self.rows(f"SELECT COUNT(*) FROM {table}")[0][0]

    def new_issue(self, device, lat_offset, reporters=1, legacy_likes=0):
        """A demo issue away from the others, with `legacy_likes` anonymous likes from before accounts."""
        with server.db() as conn:
            issue = server.create_demo_report(conn, report_body(device, lat=UB[0] + lat_offset))["issue_id"]
            for n in range(1, reporters):
                server.create_demo_report(conn, report_body(f"{device}-{n}", lat=UB[0] + lat_offset, issue_id=issue))
            conn.executemany("INSERT INTO likes (issue_id, device_id, created_at) VALUES (?, ?, ?)",
                             [(issue, f"old-liker-{issue}-{k}", "2026-01-01T00:00:00Z") for k in range(legacy_likes)])
            server.refresh_counts(conn, issue)
        return issue


# ---------------------------------------------------------------- who may like

class LikeAccessTests(LikeCase):
    def test_who_may_like(self):
        for headers in (None, bearer("not-a-real-token-0123456789abcdef"), {"Cookie": "zasya_session=" + "x" * 43}):
            status, body, _ = self.like(headers=headers, body={"device_id": "liker-0001"})
            self.assertEqual((status, body["error"]), (401, "auth_required"), headers)
        user_id = self.signup(verify=False)  # unconfirmed accounts can sign in, not like
        token = self.app_token()
        cookie, csrf = self.web_session()
        for headers in (bearer(token), {"Cookie": cookie, "X-CSRF-Token": csrf}):
            status, body, _ = self.like(headers=headers)
            self.assertEqual((status, body["error"]), (403, "email_not_verified"))
        with server.db() as conn:
            conn.execute("UPDATE users SET email_verified = 1, banned = 1 WHERE id = ?", (user_id,))
        status, body, _ = self.like(headers=bearer(token))
        self.assertEqual((status, body["error"]), (403, "account_banned"))
        self.assertEqual((self.count("account_likes"), self.count("likes"), self.detail()["like_count"]), (0, 0, 0))
        with server.db() as conn:
            conn.execute("UPDATE users SET banned = 0 WHERE id = ?", (user_id,))
        # unknown and hidden issues: 404, but only for someone signed in
        self.assertEqual(self.like(9999, bearer(token))[:2], (404, {"error": "not_found", "message": "Issue not found"}))
        self.assertEqual(self.like(9999)[1]["error"], "auth_required")
        with server.db() as conn:
            conn.execute("UPDATE reports SET hidden = 1, hidden_reason = 'moderator'")
            server.refresh_counts(conn, self.issue)
        status, body, _ = self.like(headers=bearer(token))
        self.assertEqual((status, body["error"]), (404, "not_found"))
        self.assertEqual(self.count("account_likes"), 0)

    def test_expired_session_must_sign_in_again(self):
        self.signup()
        token = self.app_token()
        cookie, csrf = self.web_session()
        self.clock.advance(days=30, seconds=1)  # the website's session ends after 30 days, 14 unused
        status, body, _ = self.like(headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual((status, body["error"]), (401, "auth_required"))
        self.assertEqual(self.like(headers=bearer(token))[0], 401)  # the app's after 30 days unused
        self.assertEqual(self.like(headers=bearer(self.app_token()))[0], 200)

    def test_cookie_likes_need_the_csrf_token(self):
        self.signup()
        cookie, csrf = self.web_session()
        for extra in ({}, {"X-CSRF-Token": "wrong"}, {"X-CSRF-Token": ""}):
            status, body, _ = self.like(headers={"Cookie": cookie, **extra})
            self.assertEqual((status, body["error"]), (403, "csrf_failed"), extra)
        self.assertEqual(self.count("account_likes"), 0)
        status, body, _ = self.like(headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual((status, body["liked"], body["like_count"]), (200, True, 1))
        # a moderator's website session (scope 'moderator') likes the same way
        self.assertEqual(self.like(headers=self.moderator())[1]["like_count"], 2)
        # another session's CSRF token doesn't fit
        other, other_csrf = self.web_session()
        self.assertEqual(self.like(headers={"Cookie": other, "X-CSRF-Token": csrf})[1]["error"], "csrf_failed")
        self.assertEqual(self.like(headers={"Cookie": other, "X-CSRF-Token": other_csrf})[1]["like_count"], 1)

    def test_likes_limited_per_account(self):
        self.assertEqual((server.LIKE_LIMIT.limit, server.LIKE_LIMIT.seconds), (120, 3600))
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        h = bearer(self.app_token())
        for n in range(120):
            self.assertEqual(self.like(headers=h)[0], 200, n)
        for ip in (None, "198.51.100.44"):  # per account, whatever the network
            status, body, _ = self.like(headers=h, ip=ip)
            self.assertEqual((status, body["error"]), (429, "rate_limited"))
        self.assertEqual((self.count("account_likes"), self.detail()["like_count"]), (0, 0))  # 120 toggles: off
        body = self.like(headers=bearer(self.app_token("Tuya")))[1]  # other accounts go on
        self.assertEqual((body["liked"], body["like_count"]), (True, 1))


# ---------------------------------------------------------------- liking

class LikeTests(LikeCase):
    def test_toggle_on_and_off(self):
        user_id = self.signup()
        h = bearer(self.app_token())
        status, body, _ = self.like(headers=h)
        self.assertEqual(status, 200)
        self.assertEqual((body["id"], body["liked"], body["like_count"], body["score"]), (self.issue, True, 1, 3 + 1))
        self.assertEqual(set(body), DETAIL_KEYS)  # the issue detail, as GET gives it: nobody's name in it
        self.assertEqual(body, self.detail(headers=h))
        self.assertEqual([tuple(r) for r in self.rows("SELECT issue_id, user_id FROM account_likes")],
                         [(self.issue, user_id)])
        status, body, _ = self.like(headers=h)
        self.assertEqual((status, body["liked"], body["like_count"], body["score"]), (200, False, 0, 3))
        self.assertEqual(self.count("account_likes"), 0)
        self.assertEqual(self.like(headers=h)[1]["liked"], True)  # and on again
        self.assertEqual(self.count("likes"), 0)  # nothing anonymous is added any more
        listed = self.get("/api/issues")[1]["issues"][0]
        self.assertEqual((listed["like_count"], listed["score"]), (1, 4))
        self.assertNotIn("liked", listed)

    def test_one_like_per_account(self):
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        phone, other_phone = bearer(self.app_token()), bearer(self.app_token())
        cookie, csrf = self.web_session()
        site = {"Cookie": cookie, "X-CSRF-Token": csrf}
        self.assertEqual(self.like(headers=phone)[1]["like_count"], 1)
        # the same account on another phone and on the website: liked already; one more tap takes it back
        self.assertTrue(self.detail(headers=other_phone)["liked"])
        self.assertTrue(self.detail(headers={"Cookie": cookie})["liked"])
        status, body, _ = self.like(headers=site)
        self.assertEqual((status, body["liked"], body["like_count"]), (200, False, 0))
        self.assertTrue(self.like(headers=other_phone)[1]["liked"])
        body = self.like(headers=bearer(self.app_token("Tuya")))[1]
        self.assertEqual((body["liked"], body["like_count"]), (True, 2))
        # nine taps at once from one account: one after another, never two likes
        answers = []

        def tap():
            answers.append(self.http.request("POST", f"/api/issues/{self.issue}/like", {}, phone)[1]["liked"])

        threads = [threading.Thread(target=tap) for _ in range(9)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(answers), [False] * 5 + [True] * 4)
        self.assertEqual((self.count("account_likes"), self.detail()["like_count"]), (1, 1))

    def test_liked_is_the_signed_in_accounts(self):
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        token = self.app_token()
        cookie, _ = self.web_session()
        self.like(headers=bearer(token))
        self.assertTrue(self.detail(headers=bearer(token))["liked"])
        self.assertTrue(self.detail(headers={"Cookie": cookie})["liked"])  # GETs need no CSRF token
        for headers in (None, bearer(self.app_token("Tuya"))):
            self.assertFalse(self.detail(headers=headers)["liked"])
        # the device id is about reports of the post and its photos only: a phone's old anonymous like
        # isn't "liked"
        with server.db() as conn:
            conn.execute("INSERT INTO likes (issue_id, device_id, created_at) VALUES (?, 'old-phone-01', 't')",
                         (self.issue,))
            server.refresh_counts(conn, self.issue)
        self.post(f"/api/issues/{self.issue}/flag", {"device_id": "old-phone-01", "reason": "duplicate"})
        detail = self.detail(query="?device_id=old-phone-01")
        self.assertEqual((detail["liked"], detail["flagged_by_me"], detail["like_count"]), (False, True, 2))
        detail = self.detail(headers=bearer(token), query="?device_id=old-phone-01")
        self.assertEqual((detail["liked"], detail["flagged_by_me"]), (True, True))
        detail = self.detail(headers=bearer(token), query="?device_id=other-phone-02")
        self.assertEqual((detail["liked"], detail["flagged_by_me"], detail["voted_fixed"]), (True, False, False))
        # an answer about someone is never kept by a cache; the anonymous one is as before
        self.assertEqual(self.get(f"/api/issues/{self.issue}", bearer(token))[2].getheader("Cache-Control"),
                         "private, no-store")
        self.assertIsNone(self.get(f"/api/issues/{self.issue}")[2].getheader("Cache-Control"))

    def test_a_bad_token_on_public_reads_is_just_anonymous(self):
        self.signup()
        token = self.app_token()
        cookie, _ = self.web_session()
        self.like(headers=bearer(token))
        self.clock.advance(days=91)  # both sessions have expired
        for headers in (bearer(token), {"Cookie": cookie}, bearer("x" * 43), bearer("../../etc/passwd"),
                        {"Authorization": "Bearer"}, {"Authorization": "Basic abc"}, {"Cookie": "zasya_session="},
                        {"Cookie": f"{cookie}; {cookie}"}, {**bearer("y" * 43), "Cookie": cookie}):
            status, body, res = self.get(f"/api/issues/{self.issue}", headers)
            self.assertEqual((status, body["liked"], body["like_count"]), (200, False, 1), headers)
            self.assertIsNone(res.getheader("Set-Cookie"), headers)  # a public read never touches the cookie
            for path in ("/api/issues", "/api/meta", "/api/issues.csv"):
                self.assertEqual(self.get(path, headers)[0], 200, (path, headers))

    def test_device_id_is_not_needed_for_likes(self):
        self.signup()
        h = bearer(self.app_token())
        self.post(f"/api/issues/{self.issue}/flag", {"device_id": "phone-0001", "reason": "wrong_place"})
        report_id = self.rows("SELECT id FROM reports")[0][0]
        self.post(f"/api/reports/{report_id}/flag", {"device_id": "phone-0001", "reason": "other"})
        for body in ({}, {"device_id": None}, {"device_id": "bad id!"}, {"device_id": ["x"]}, {"device_id": "phone-0001"}):
            status, out, _ = self.like(headers=h, body=body)
            self.assertEqual(status, 200, body)
        # it only keeps "flagged_by_me" right, the post's and the photo's
        self.assertEqual((out["liked"], out["flagged_by_me"], out["reports"][0]["flagged_by_me"]), (True, True, True))
        out = self.like(headers=h)[1]
        self.assertEqual((out["flagged_by_me"], out["reports"][0]["flagged_by_me"], out["voted_fixed"]),
                         (False, False, False))
        self.assertEqual(self.count("likes"), 0)

    def test_photo_and_post_reports_stay_anonymous(self):
        """The website sends its cookie with every request: reporting a photo or a whole post works
        with it as without it, CSRF token or not, and never stores who sent it (only the device id).
        The old anonymous "it's fixed" vote is gone: it answers 410 and changes nothing."""
        self.signup()
        cookie, csrf = self.web_session()
        self.like(headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        post = f"/api/issues/{self.issue}/flag"
        report_id = self.rows("SELECT id FROM reports")[0][0]
        photo = f"/api/reports/{report_id}/flag"
        for n, headers in enumerate(({"Cookie": cookie}, {"Cookie": cookie, "X-CSRF-Token": csrf},
                                     {"Cookie": cookie, "X-CSRF-Token": "wrong"}, None)):
            status, body, _ = self.post(post, {"device_id": f"flag-000{n}", "reason": "fake"}, headers)
            self.assertEqual((status, body), (200, {"flagged": True}), headers)  # no count: only moderators see that
            status, body, _ = self.post(photo, {"device_id": f"flag-000{n}", "reason": "other"}, headers)
            self.assertEqual((status, body), (200, {"flagged": True}), headers)
        self.assertEqual(self.post(post, {"reason": "fake"})[1]["error"], "bad_device")  # still per device
        devices = ["flag-0000", "flag-0001", "flag-0002", "flag-0003"]
        self.assertEqual(sorted(r[0] for r in self.rows("SELECT device_id FROM issue_flags")), devices)
        self.assertEqual(sorted(r[0] for r in self.rows("SELECT device_id FROM photo_flags")), devices)
        # nothing ties a report to an account or a network
        self.assertEqual({r["name"] for r in self.rows("PRAGMA table_info(issue_flags)")},
                         {"issue_id", "device_id", "reason", "created_at", "kept"})
        self.assertEqual(self.count("photo_flags WHERE ip IS NOT NULL"), 0)
        fixed = f"/api/issues/{self.issue}/fixed"
        status, body, _ = self.post(fixed, {"device_id": "fixer-0001"}, {"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual((status, body["error"]), (410, "fix_needs_photo"))
        self.assertEqual((self.count("fixed_votes"), self.detail()["status"]), (0, "open"))

    def test_deleting_an_issue_deletes_its_likes(self):
        mod = self.moderator()
        self.signup()
        h = bearer(self.app_token())
        other = self.new_issue("device-0002", 0.01, legacy_likes=1)
        self.like(headers=h)
        self.like(other, h)
        with server.db() as conn:
            conn.execute("INSERT INTO likes (issue_id, device_id, created_at) VALUES (?, 'old-phone-01', 't')",
                         (self.issue,))
        self.assertEqual(self.post(f"/api/admin/issues/{self.issue}/delete", {}, mod)[0], 200)
        self.assertEqual([tuple(r) for r in self.rows("SELECT issue_id FROM account_likes")], [(other,)])
        self.assertEqual([tuple(r) for r in self.rows("SELECT issue_id FROM likes")], [(other,)])
        self.assertEqual(self.detail(other)["like_count"], 2)
        # deleting an issue's last photo deletes the issue, likes included
        report = self.rows("SELECT id FROM reports WHERE issue_id = ?", other)[0][0]
        self.assertTrue(self.post(f"/api/admin/reports/{report}/delete", {}, mod)[1]["issue_deleted"])
        self.assertEqual((self.count("account_likes"), self.count("likes")), (0, 0))

    def test_a_deleted_account_takes_its_likes_along(self):
        """Only never-confirmed accounts are ever deleted (after 7 days), and they can't like; should
        one have a like all the same (e.g. an edit in the database), the issue's count follows."""
        user_id = self.signup(verify=False)
        with server.db() as conn:
            conn.execute("INSERT INTO account_likes (issue_id, user_id, created_at) VALUES (?, ?, 't')",
                         (self.issue, user_id))
            conn.execute("INSERT INTO likes (issue_id, device_id, created_at) VALUES (?, 'old-phone-01', 't')",
                         (self.issue,))
            server.refresh_counts(conn, self.issue)
        self.assertEqual(self.detail()["like_count"], 2)
        self.clock.advance(days=7, seconds=1)
        self.signup("Tuya", "tuya@example.mn")  # every sign-up clears away stale unconfirmed accounts
        self.assertIsNone(self.user("Bat"))
        self.assertEqual((self.count("account_likes"), self.count("likes"), self.detail()["like_count"]), (0, 1, 1))


# ---------------------------------------------------------------- likes from before accounts

class LegacyLikeTests(LikeCase):
    def ids(self, sort):
        return [i["id"] for i in self.get(f"/api/issues?status=all&sort={sort}")[1]["issues"]]

    def counts(self):
        return {r["id"]: (r["like_count"], r["report_count"]) for r in self.rows("SELECT * FROM issues")}

    def test_old_likes_still_count_and_rankings_stay(self):
        """A database from before account likes (no account_likes table) upgrades with the same
        like counts and the same order by likes and by priority; account likes add to the old ones."""
        a = self.new_issue("device-a", 0.01, legacy_likes=5)                # priority 3 + 5 = 8
        b = self.new_issue("device-b", 0.02, reporters=2)                   # 6 + 0 = 6
        c = self.new_issue("device-c", 0.03, legacy_likes=2)                # 3 + 2 = 5
        with server.db() as conn:
            conn.execute("DELETE FROM reports WHERE issue_id = ?", (self.issue,))
            conn.execute("DELETE FROM issues WHERE id = ?", (self.issue,))
            conn.execute("DROP TABLE account_likes")  # as the database was before
        before = (self.counts(), self.ids("likes"), self.ids("priority"))
        self.assertEqual(before[1:], ([a, c, b], [a, b, c]))
        server.init_db()  # the upgrade at the next start
        with server.db() as conn:
            for issue in (a, b, c):
                server.refresh_counts(conn, issue)
        self.assertEqual((self.counts(), self.ids("likes"), self.ids("priority")), before)
        rows = list(csv.reader(io.StringIO(self.get("/api/issues.csv?status=all&sort=likes")[1].decode("utf-8-sig"))))
        self.assertEqual(rows[0][4], "likes")
        self.assertEqual([r[4] for r in rows[1:]], ["5", "2", "0"])
        # accounts' likes come on top of the old ones
        self.signup()
        self.signup("Tuya", "tuya@example.mn")
        bat, tuya = bearer(self.app_token()), bearer(self.app_token("Tuya"))
        body = self.like(a, bat)[1]
        self.assertEqual((body["liked"], body["like_count"], body["score"]), (True, 6, 9))
        self.assertEqual(self.like(a, bat)[1]["like_count"], 5)  # taking it back leaves the old ones
        self.like(c, bat)
        self.like(c, tuya)
        self.assertEqual(self.detail(c)["like_count"], 4)
        self.assertEqual((self.ids("likes"), self.ids("priority")), ([a, c, b], [a, c, b]))  # C: 3 + 4 = 7 > 6
        self.assertEqual(self.count("likes"), 7)  # the old likes, untouched


class RealDatabaseTests(unittest.TestCase):
    """Opt-in, since tests use temp data only: set ZASYA_TEST_REAL_DB to a database (for example
    server\\data\\zasya.db) and a copy of it is upgraded the way the next start would. Its likes
    from before accounts, any account likes it has already, and every issue's like count and place
    in the rankings must come through unchanged. The database itself is only ever copied, never
    opened, so a running server can go on using it."""

    def test_copy_of_the_real_database_keeps_its_likes(self):
        real = os.environ.get(REAL_DB_ENV, "")
        if not real:
            self.skipTest(f"set {REAL_DB_ENV} to a database to migrate a copy of")
        self.assertTrue(os.path.isfile(real), f"{REAL_DB_ENV}={real}: no such file")
        data = tempfile.mkdtemp(dir=test_auth.TMP)
        copy = os.path.join(data, "zasya.db")
        snapshot(real, copy)
        conn = sqlite3.connect(copy)
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok", "the copy is damaged")
            counts = dict(conn.execute("SELECT id, like_count FROM issues").fetchall())
            old_likes = sorted(conn.execute("SELECT issue_id, device_id, created_at FROM likes").fetchall())
            account_likes = account_like_rows(conn)  # none before the upgrade; some once in use
        finally:
            conn.close()
        test_auth.use_data_dir(data)
        server.init_db()  # twice: nothing more happens
        with server.db() as conn:
            self.assertEqual(sorted(tuple(r) for r in conn.execute("SELECT issue_id, device_id, created_at FROM likes")),
                             old_likes)
            self.assertEqual(account_like_rows(conn), account_likes)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions WHERE scope IS NULL").fetchone()[0], 0)
            orders = [[i["id"] for i in server.query_issues(conn, {"status": ["all"], "sort": [s]})]
                      for s in ("likes", "priority")]
            for issue_id in counts:
                server.refresh_counts(conn, issue_id)
            self.assertEqual(dict(conn.execute("SELECT id, like_count FROM issues").fetchall()), counts)
            self.assertEqual([[i["id"] for i in server.query_issues(conn, {"status": ["all"], "sort": [s]})]
                              for s in ("likes", "priority")], orders)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")


def account_like_rows(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'account_likes'").fetchone():
        return []
    return sorted(tuple(r) for r in conn.execute("SELECT issue_id, user_id, created_at FROM account_likes"))


def snapshot(real, copy, tries=50):
    """Copy the database file and its -wal (file copies only: the database is never opened). A
    running server may write meanwhile, and a copy taken during a write doesn't fit together, so
    copy again until the files stay the same from start to end."""
    def files():
        found = {}
        for s in ("", "-wal"):
            with contextlib.suppress(FileNotFoundError):
                st = os.stat(real + s)
                found[s] = (st.st_size, st.st_mtime_ns)
        return found

    for _ in range(tries):
        before = files()
        try:
            for s in ("", "-wal"):
                if s in before:
                    shutil.copyfile(real + s, copy + s)
                elif os.path.exists(copy + s):
                    os.remove(copy + s)
        except FileNotFoundError:  # the -wal went away (the server stopped): copy again
            continue
        if files() == before:
            return
        time.sleep(0.05)
    raise AssertionError(f"{real} changed during every one of {tries} copies: try again when the server is quieter")


class RealDatabaseTestTests(LikeCase):
    def test_on_a_database_in_use(self):
        """RealDatabaseTests on a stand-in for a live database: already upgraded, with account likes
        next to the old ones, and a server writing to it while the first copies are taken."""
        self.signup()
        h = bearer(self.app_token())
        other = self.new_issue("device-0002", 0.01, legacy_likes=2)
        self.like(headers=h)
        self.like(other, h)
        live = os.path.join(self.dir, "zasya.db")
        copies, writes = [], []
        real_copy = shutil.copyfile

        def copy_while_the_server_writes(src, dst):
            copies.append(src)
            out = real_copy(src, dst)
            if len(writes) < 3:
                with contextlib.closing(sqlite3.connect(live, timeout=10)) as conn, conn:
                    conn.execute("UPDATE sessions SET last_seen_at = ?", (f"2026-09-30T00:00:0{len(writes)}Z",))
                writes.append(src)
            return out

        result = unittest.TestResult()
        with mock.patch.dict(os.environ, {REAL_DB_ENV: live}), \
                mock.patch.object(shutil, "copyfile", copy_while_the_server_writes):
            RealDatabaseTests("test_copy_of_the_real_database_keeps_its_likes").run(result)
        test_auth.use_data_dir(self.dir)
        self.assertEqual((result.testsRun, result.failures, result.errors, result.skipped), (1, [], [], []))
        self.assertEqual(len(writes), 3)
        self.assertGreater(len(copies), 3)  # copied again after each write
        self.assertEqual(self.count("account_likes"), 2)  # the live database is as it was
        self.assertEqual(self.detail(other)["like_count"], 3)

    def test_skipped_unless_asked_for(self):
        result = unittest.TestResult()
        with mock.patch.dict(os.environ, {REAL_DB_ENV: ""}):
            RealDatabaseTests("test_copy_of_the_real_database_keeps_its_likes").run(result)
        self.assertEqual((result.testsRun, len(result.skipped), result.failures), (1, 1, []))


if __name__ == "__main__":
    unittest.main()
