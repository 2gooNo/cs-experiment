"""Tests for reporting a whole post (an issue: "Report post"), next to reporting one photo: anyone
may report a post once per device, with a reason (fake, duplicate, wrong place, offensive, other),
within the hourly budget of photo reports. Nothing is ever hidden by these reports and no count is
public: the post waits in the moderators' Reported posts queue (most reported first) until one of
them keeps it (the reports are dealt with) or deletes it.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_post_reports.py -v

Standard library only (it uses test_auth.py's fixtures), so it also runs with a plain python.exe.
All data goes to a temp directory.
"""

import json
import os
import shutil
import unittest
from unittest import mock

import test_auth
from test_auth import UB, bearer, report_body

auth, server = test_auth.auth, test_auth.server
REASONS = ("fake", "duplicate", "wrong_place", "inappropriate", "other")


def setUpModule():
    # test_auth.py deletes its temp directory once its own tests are done; these use it as well.
    os.makedirs(test_auth.TMP, exist_ok=True)


def tearDownModule():
    shutil.rmtree(test_auth.TMP, ignore_errors=True)


def keys_in(value):
    """Every key of a JSON answer, at any depth."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys_in(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys_in(v)}
    return set()


class PostReportCase(test_auth.AuthCase):
    def setUp(self):
        super().setUp()
        self.nets = {}
        with server.db() as conn:
            self.issues = [server.create_demo_report(conn, report_body(f"device-000{k}", lat=UB[0] + 0.01 * k,
                                                                       is_demo=False))["issue_id"]
                           for k in range(3)]
            conn.execute("UPDATE issues SET is_demo = 0")
        self.issue = self.issues[0]

    def flag(self, issue, device, reason="fake", net=None, headers=None):
        """Report a post from network `net`; by default every device has a network of its own."""
        net = net or self.nets.setdefault(device, f"198.51.100.{len(self.nets) + 1}")
        return self.post(f"/api/issues/{issue}/flag", {"device_id": device, "reason": reason}, headers, ip=net)

    def public_view(self, issue):
        return {
            "detail": self.get(f"/api/issues/{issue}")[1],
            "list": self.get("/api/issues?status=all")[1],
            "nearby": self.get(f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}&radius=1000")[1],
            "csv": self.get("/api/issues.csv?status=all")[1].decode("utf-8-sig"),
            "meta": self.get("/api/meta")[1],
        }

    def queue(self, mod):
        status, body, _ = self.get("/api/admin/queue?kind=reported", mod)
        self.assertEqual(status, 200, body)
        return body["items"]


class PostReportTests(PostReportCase):
    def test_reported_once_per_device(self):
        status, body, _ = self.flag(self.issue, "flagger-01", "duplicate")
        self.assertEqual((status, body), (200, {"flagged": True}))
        status, body, _ = self.flag(self.issue, "flagger-01", "fake")  # again: the same answer, nothing changes
        self.assertEqual((status, body), (200, {"flagged": True}))
        self.assertEqual([tuple(r) for r in self.rows("SELECT issue_id, device_id, reason, kept FROM issue_flags")],
                         [(self.issue, "flagger-01", "duplicate", 0)])
        self.assertTrue(self.get(f"/api/issues/{self.issue}?device_id=flagger-01")[1]["flagged_by_me"])
        for query in ("?device_id=flagger-02", "", "?device_id=bad%20id", "?device_id=account%3A1"):
            self.assertFalse(self.get(f"/api/issues/{self.issue}{query}")[1]["flagged_by_me"], query)
        self.assertFalse(self.get(f"/api/issues/{self.issues[1]}?device_id=flagger-01")[1]["flagged_by_me"])

    def test_validation(self):
        for reason in REASONS:
            self.assertEqual(self.flag(self.issues[1], f"flagger-{reason}", reason)[0], 200, reason)
        status, body, _ = self.flag(self.issue, "flagger-01", "ugly")
        self.assertEqual((status, body["error"], body["message"]),
                         (400, "bad_reason", "reason must be one of: fake, duplicate, wrong_place, inappropriate, other"))
        self.assertEqual(self.flag(self.issue, "flagger-01", None)[1]["error"], "bad_reason")
        for device in ("x", "account:1", "", None, "a" * 65, "bad id!"):
            self.assertEqual(self.flag(self.issue, device)[1]["error"], "bad_device", device)
        self.assertEqual(self.flag(9999, "flagger-01")[:2], (404, {"error": "not_found", "message": "Issue not found"}))
        with server.db() as conn:  # an issue the moderators hid: nothing to report
            conn.execute("UPDATE reports SET hidden = 1, hidden_reason = 'moderator' WHERE issue_id = ?", (self.issue,))
            server.refresh_counts(conn, self.issue)
        self.assertEqual(self.flag(self.issue, "flagger-01")[0], 404)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM issue_flags WHERE issue_id = ?", self.issue)[0][0], 0)
        self.assertEqual(self.get(f"/api/issues/{self.issue}/flag")[0], 404)  # GET does nothing

    def test_shares_the_hourly_budget_of_photo_reports(self):
        self.assertEqual((server.FLAG_LIMIT.limit, server.FLAG_LIMIT.seconds), (60, 3600))
        report = self.rows("SELECT id FROM reports WHERE issue_id = ?", self.issue)[0][0]
        with mock.patch.object(server, "FLAG_LIMIT", server.RateLimit(1, 3600)):
            self.assertEqual(self.post(f"/api/reports/{report}/flag", {"device_id": "flagger-01", "reason": "other"},
                                       ip="10.9.9.8")[0], 200)
            status, body, _ = self.flag(self.issue, "flagger-02", net="10.9.9.8")
            self.assertEqual((status, body["error"], body["message"]),
                             (429, "rate_limited", "Too many reports from this network. Try again later."))
            self.assertEqual(self.flag(self.issue, "flagger-02", net="10.9.9.9")[0], 200)
            status, body, _ = self.post(f"/api/reports/{report}/flag", {"device_id": "flagger-03", "reason": "other"},
                                        ip="10.9.9.9")
            self.assertEqual((status, body["error"]), (429, "rate_limited"))
            # invalid requests use none of it
            self.assertEqual(self.flag(self.issue, "x", net="10.9.9.7")[1]["error"], "bad_device")
            self.assertEqual(self.flag(self.issue, "flagger-04", "ugly", net="10.9.9.7")[1]["error"], "bad_reason")
            self.assertEqual(self.flag(self.issue, "flagger-04", net="10.9.9.7")[0], 200)

    def test_no_number_of_reports_changes_anything_public(self):
        before = self.public_view(self.issue)
        for n in range(40):
            net = f"198.51.100.{n + 1}" if n % 2 else f"2001:db8:{n}::1"
            status, body, _ = self.flag(self.issue, f"flagger-{n:02d}", REASONS[n % 5], net=net)
            self.assertEqual((status, body), (200, {"flagged": True}))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM issue_flags")[0][0], 40)
        self.assertEqual(self.public_view(self.issue), before)
        self.assertEqual(self.rows("SELECT hidden FROM issues WHERE id = ?", self.issue)[0][0], 0)
        # nobody but the moderators learns how often: no key with "flag" or "hid" beyond "did I"
        answers = dict(before, flag=self.flag(self.issue, "flagger-99")[1],
                       mine=self.get(f"/api/issues/{self.issue}?device_id=flagger-00")[1])
        for name, answer in answers.items():
            if isinstance(answer, str):
                self.assertNotIn("flag", answer.lower(), name)
                continue
            leaks = {k for k in keys_in(answer) if "flag" in k or "hid" in k} - {"flagged", "flagged_by_me"}
            self.assertEqual(leaks, set(), name)
        self.assertTrue(answers["mine"]["flagged_by_me"])
        self.assertNotIn("40", json.dumps(answers["mine"]["flagged_by_me"]))
        # the post still takes likes, photos and fix photos
        self.signup()
        h = bearer(self.app_token())
        self.assertEqual(self.post(f"/api/issues/{self.issue}/like", {}, h)[1]["like_count"], 1)
        self.assertEqual(self.upload(headers=h, device="phone-bat-1", issue_id=self.issue)[0], 201)

    def test_the_website_cookie_with_or_without_its_token(self):
        self.signup()
        cookie, csrf = self.web_session()
        for n, headers in enumerate(({"Cookie": cookie}, {"Cookie": cookie, "X-CSRF-Token": csrf},
                                     {"Cookie": cookie, "X-CSRF-Token": "wrong"}, bearer("not-a-token-0123456789abcdef"))):
            self.assertEqual(self.flag(self.issue, f"browser-0{n}", headers=headers)[:2], (200, {"flagged": True}), headers)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM issue_flags")[0][0], 4)


class ReportedQueueTests(PostReportCase):
    def setUp(self):
        super().setUp()
        self.mod = self.moderator()

    def test_most_reported_first_with_reasons(self):
        a, b, c = self.issues
        self.flag(a, "flagger-01", "fake")
        for n, reason in enumerate(("duplicate", "duplicate", "wrong_place")):
            self.flag(b, f"flagger-1{n}", reason)
        for n, reason in enumerate(("inappropriate", "other", "fake")):
            self.flag(c, f"flagger-2{n}", reason)
        with server.db() as conn:  # c's reports came later than b's
            conn.execute("UPDATE issue_flags SET created_at = '2026-01-01T00:00:00Z' WHERE issue_id = ?", (b,))
        items = self.queue(self.mod)
        self.assertEqual([(i["issue_id"], i["flag_count"]) for i in items], [(c, 3), (b, 3), (a, 1)])
        self.assertEqual(items[1]["flag_reasons"], {"fake": 0, "duplicate": 2, "wrong_place": 1, "inappropriate": 0,
                                                    "other": 0})
        self.assertEqual(items[2]["flag_reasons"], {"fake": 1, "duplicate": 0, "wrong_place": 0, "inappropriate": 0,
                                                    "other": 0})
        self.assertEqual(items[1]["last_flagged_at"], "2026-01-01T00:00:00Z")
        cover = self.rows("SELECT MIN(id) FROM reports WHERE issue_id = ?", c)[0][0]
        item = items[0]
        self.assertEqual({k: item[k] for k in ("status", "fix_pending", "report_count", "like_count", "tags",
                                               "description", "province", "is_demo", "cover_report_id", "photo_url",
                                               "thumb_url")},
                         {"status": "open", "fix_pending": False, "report_count": 1, "like_count": 0, "tags": ["pothole"],
                          "description": "Том нүх", "province": "Ulaanbaatar", "is_demo": False, "cover_report_id": cover,
                          "photo_url": f"/api/admin/reports/{cover}/photo", "thumb_url": f"/api/admin/reports/{cover}/thumb"})
        for key in ("district", "lat", "lng", "created_at", "last_flagged_at"):
            self.assertIn(key, item)
        self.assertEqual(self.get(item["photo_url"], self.mod)[0], 200)
        self.assertEqual(self.get("/api/admin/summary", self.mod)[1]["reported"], 3)
        # one more report puts a first
        for n in range(3):
            self.flag(a, f"flagger-3{n}", "other")
        self.assertEqual([(i["issue_id"], i["flag_count"]) for i in self.queue(self.mod)], [(a, 4), (c, 3), (b, 3)])
        # only moderators
        self.signup()
        for headers in (None, bearer(self.app_token())):
            self.assertIn(self.get("/api/admin/queue?kind=reported", headers)[0], (401, 403))

    def test_keep_takes_it_out_until_someone_new_reports_it(self):
        a, b, _ = self.issues
        self.flag(a, "flagger-01", "fake")
        self.flag(a, "flagger-02", "duplicate")
        self.flag(b, "flagger-03", "other")
        status, body, _ = self.post(f"/api/admin/issues/{a}/keep", {}, self.mod)
        self.assertEqual(body, {"ok": True, "issue_id": a, "flags_cleared": 2})
        self.assertEqual([i["issue_id"] for i in self.queue(self.mod)], [b])
        self.assertEqual(self.get("/api/admin/summary", self.mod)[1]["reported"], 1)
        self.assertEqual(self.get(f"/api/issues/{a}")[0], 200)  # kept: still up
        # the same device again: still dealt with ("you reported this" stays)
        self.assertEqual(self.flag(a, "flagger-01", "inappropriate")[1], {"flagged": True})
        self.assertEqual([i["issue_id"] for i in self.queue(self.mod)], [b])
        self.assertTrue(self.get(f"/api/issues/{a}?device_id=flagger-01")[1]["flagged_by_me"])
        # someone new: back in the queue, counting only the new report
        self.flag(a, "flagger-04", "wrong_place")
        items = {i["issue_id"]: i for i in self.queue(self.mod)}
        self.assertEqual((items[a]["flag_count"], items[a]["flag_reasons"]["wrong_place"], items[a]["flag_reasons"]["fake"]),
                         (1, 1, 0))
        self.assertEqual(self.post(f"/api/admin/issues/{a}/keep", {}, self.mod)[1]["flags_cleared"], 1)
        self.assertEqual(self.post(f"/api/admin/issues/{a}/keep", {}, self.mod)[1]["flags_cleared"], 0)
        self.assertEqual(self.post("/api/admin/issues/9999/keep", {}, self.mod)[1]["error"], "not_found")
        status, body, _ = self.post(f"/api/admin/issues/{a}/keep", {}, {"Cookie": self.mod["Cookie"]})
        self.assertEqual((status, body["error"]), (403, "csrf_failed"))

    def test_hidden_and_deleted_posts_leave_the_queue(self):
        a, b, _ = self.issues
        self.flag(a, "flagger-01")
        self.flag(b, "flagger-02")
        with server.db() as conn:
            conn.execute("UPDATE reports SET hidden = 1, hidden_reason = 'moderator' WHERE issue_id = ?", (a,))
            server.refresh_counts(conn, a)
        self.assertEqual([i["issue_id"] for i in self.queue(self.mod)], [b])
        self.assertEqual(self.get("/api/admin/summary", self.mod)[1]["reported"], 1)
        status, body, _ = self.post(f"/api/admin/issues/{b}/delete", {}, self.mod)
        self.assertEqual((status, body), (200, {"ok": True, "issue_id": b, "reports_deleted": 1}))
        self.assertEqual(self.rows("SELECT issue_id FROM issue_flags")[0][0], a)  # b's went with it
        self.assertEqual(self.queue(self.mod), [])
        self.assertEqual(self.get("/api/admin/summary", self.mod)[1]["reported"], 0)


if __name__ == "__main__":
    unittest.main()
