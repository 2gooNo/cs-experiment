"""Tests for "it's fixed" with a photo: an account sends a photo taken at the place (within 100 m);
the issue stays open, with a quiet "being checked" mark, until a moderator approves it (Fixed, with
the photo as the after photo) or rejects it (the photo is deleted). Also: the order of the checks
and the limits, the moderators' Fixes queue and actions (approve, confirm, reject, restore,
dismiss, reopen), a new report reopening a Fixed issue, issues the old anonymous votes closed, the
old vote endpoint (410), retired tags, and answers that are always strict JSON.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_fixes.py -v

Standard library only (it uses test_auth.py's fixtures), so it also runs with a plain python.exe.
All data goes to a temp directory; the AI comparison is covered in test_moderation.py.
"""

import csv
import io
import json
import os
import shutil
import unittest
from unittest import mock

import test_auth
from test_auth import UB, bearer, fix_body, report_body

auth, server = test_auth.auth, test_auth.server
TOO_FAR = "Go to the place to take the photo: you need to be within 100 m of the issue."


def setUpModule():
    # test_auth.py deletes its temp directory once its own tests are done; these use it as well.
    os.makedirs(test_auth.TMP, exist_ok=True)


def tearDownModule():
    shutil.rmtree(test_auth.TMP, ignore_errors=True)


def strict(payload):
    """JSON as browsers and the app read it: NaN and Infinity are not JSON."""
    def refuse(name):
        raise ValueError(f"not JSON: {name}")
    return json.loads(payload, parse_constant=refuse)


class FixCase(test_auth.AuthCase):
    def setUp(self):
        super().setUp()
        self.signup("Bat", "bat@example.mn")
        self.bat = bearer(self.app_token("Bat"))
        status, body, _ = self.upload(headers=self.bat)
        self.assertEqual(status, 201, body)
        self.issue = body["issue_id"]
        self.tuya_id = self.signup("Tuya", "tuya@example.mn")
        self.tuya = bearer(self.app_token("Tuya"))
        self.mod = self.moderator()

    # -- helpers
    def fix(self, headers=None, issue=None, ip=None, **body):
        return self.post(f"/api/issues/{issue or self.issue}/fix", fix_body(**body),
                         self.tuya if headers is None else headers, ip=ip)

    def detail(self, issue=None, headers=None, query=""):
        status, body, _ = self.get(f"/api/issues/{issue or self.issue}{query}", headers)
        self.assertEqual(status, 200, body)
        return body

    def claim(self, fix_id):
        return self.rows("SELECT * FROM fix_claims WHERE id = ?", fix_id)[0]

    def files_of(self, fix_id):
        claim = self.claim(fix_id)
        return [name for name in (claim["photo"], claim["thumb"]) if name]

    def on_disk(self, name):
        return os.path.exists(os.path.join(server.UPLOAD_DIR, name))

    def served(self, name):
        return self.get(f"/uploads/{name}")[0]

    def act(self, fix_id, action, body=None, headers=None):
        return self.post(f"/api/admin/fixes/{fix_id}/{action}", body or {}, headers or self.mod)

    def queue(self, kind="fixes"):
        status, body, _ = self.get(f"/api/admin/queue?kind={kind}", self.mod)
        self.assertEqual(status, 200, body)
        return body["items"]

    def new_issue(self, offset, headers=None, device="device-0002"):
        status, body, _ = self.upload(headers=headers or self.bat, device=device, lat=UB[0] + offset)
        self.assertEqual(status, 201, body)
        return body["issue_id"]

    def sent(self, headers=None, **kw):
        status, body, _ = self.fix(headers, **kw)
        self.assertEqual(status, 201, body)
        return body["fix_id"]

    def approved(self, **kw):
        fix_id = self.sent(**kw)
        self.assertEqual(self.act(fix_id, "approve")[0], 200)
        return fix_id


# ---------------------------------------------------------------- who may send one, and the checks

class FixGateTests(FixCase):
    def test_who_may_send_a_fix_photo(self):
        status, body, _ = self.fix(headers={})
        self.assertEqual((status, body["error"]), (401, "auth_required"))
        cookie, csrf = self.web_session("Tuya")
        self.assertEqual(self.fix(headers={"Cookie": cookie})[1]["error"], "csrf_failed")
        self.assertEqual(self.fix(headers={"Cookie": cookie, "X-CSRF-Token": "wrong"})[1]["error"], "csrf_failed")
        for column, value, error in (("banned", 1, "account_banned"), ("email_verified", 0, "email_not_verified"),
                                     ("terms_accepted_at", None, "terms_required")):
            with server.db() as conn:
                old = conn.execute(f"SELECT {column} FROM users WHERE id = ?", (self.tuya_id,)).fetchone()[0]
                conn.execute(f"UPDATE users SET {column} = ? WHERE id = ?", (value, self.tuya_id))
            status, body, _ = self.fix()
            self.assertEqual((status, body["error"]), (403, error), column)
            with server.db() as conn:
                conn.execute(f"UPDATE users SET {column} = ? WHERE id = ?", (old, self.tuya_id))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 0)
        # the website's sign-in works too (with its CSRF token), from a phone's browser
        status, body, _ = self.fix(headers={"Cookie": cookie, "X-CSRF-Token": csrf})
        self.assertEqual((status, body["error"]), (403, "report_needs_phone"))
        status, body, _ = self.fix(headers={"Cookie": cookie, "X-CSRF-Token": csrf, "User-Agent": test_auth.IPHONE})
        self.assertEqual((status, body["status"]), (201, "pending"))

    def test_the_order_of_the_checks(self):
        fixed = self.new_issue(0.01, device="device-0003")
        self.approved(issue=fixed, lat=UB[0] + 0.01)
        cases = [
            ({"lat": "north"}, 9999, (400, "bad_lat")),
            ({"lng": 500}, 9999, (400, "bad_lng")),
            ({"lat": 10 ** 400}, 9999, (400, "bad_lat")),  # an integer too big for a float: a 400, not a dropped connection
            ({"device_id": "x"}, 9999, (400, "bad_device")),
            ({}, 9999, (404, "not_found")),
            ({"lat": UB[0] + 0.01}, fixed, (409, "not_open")),
            ({"lat": UB[0] + 0.5, "photo": ""}, None, (422, "too_far")),
            ({"photo": ""}, None, (400, "no_photo")),
            ({"photo": "!!!not base64"}, None, (400, "bad_photo")),
            ({"photo": "R0lGODlhAQABAAAAACw="}, None, (415, "bad_photo_type")),
        ]
        for body, issue, expected in cases:
            status, out, _ = self.fix(issue=issue, **body)
            self.assertEqual((status, out["error"]), expected, body)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims WHERE status = 'pending'")[0][0], 0)
        # a hidden issue is not found
        with server.db() as conn:
            conn.execute("UPDATE reports SET hidden = 1 WHERE issue_id = ?", (self.issue,))
            server.refresh_counts(conn, self.issue)
        self.assertEqual(self.fix()[1]["error"], "not_found")

    def test_within_100_metres(self):
        status, body, _ = self.fix(lat=UB[0] + 0.001)  # about 111 m north
        self.assertEqual((status, body["error"], body["message"]), (422, "too_far", TOO_FAR))
        self.assertEqual((body["distance_m"], body["max_m"]), (111, 100))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 0)
        status, body, _ = self.fix(lat=UB[0] + 0.00085, accuracy=40)  # about 95 m: close enough (accuracy aside)
        self.assertEqual(status, 201, body)
        claim = self.claim(body["fix_id"])
        self.assertEqual((round(claim["distance_m"]), claim["accuracy"], claim["lat"]), (95, 40.0, UB[0] + 0.00085))

    def test_one_fix_photo_waits_at_a_time(self):
        self.sent()
        status, body, _ = self.fix(headers=self.bat)
        self.assertEqual((status, body["error"], body["message"]),
                         (409, "fix_pending", "A fix photo is already waiting to be checked."))
        self.assertEqual(self.fix()[1]["error"], "fix_pending")  # the claimant too
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 1)

    def test_daily_limit_per_account_is_kept_in_the_database(self):
        other = self.new_issue(0.01)
        with mock.patch.object(server, "FIXES_PER_USER_PER_DAY", 1):
            self.sent()
            for limit in server.RATE_LIMITS:  # a restart, as far as memory goes
                limit.hits.clear()
            status, body, _ = self.fix(issue=other, lat=UB[0] + 0.01, ip="10.7.7.7")
            self.assertEqual((status, body["error"], body["message"]),
                             (429, "rate_limited", "Too many fix photos from this account. Try again tomorrow."))
            self.assertEqual(self.fix(headers=self.bat, issue=other, lat=UB[0] + 0.01)[0], 201)  # others go on
        self.assertEqual(server.FIXES_PER_USER_PER_DAY, 10)

    def test_network_limit_and_what_uses_no_slot(self):
        self.assertEqual((server.FIX_LIMIT.limit, server.FIX_LIMIT.seconds), (20, 3600))
        others = [self.new_issue(0.01 * k, device=f"device-000{k}") for k in (1, 2)]
        with mock.patch.object(server, "FIX_LIMIT", server.RateLimit(1, 3600)):
            # refused before the photo is looked at: no slot used
            self.assertEqual(self.fix(lat=UB[0] + 0.5, ip="10.1.1.1")[1]["error"], "too_far")
            self.assertEqual(self.fix(issue=9999, ip="10.1.1.1")[1]["error"], "not_found")
            self.assertEqual(self.fix(ip="10.1.1.1")[0], 201)
            self.assertEqual(self.fix(ip="10.1.1.1")[1]["error"], "fix_pending")
            status, body, _ = self.fix(headers=self.bat, issue=others[0], lat=UB[0] + 0.01, ip="10.1.1.1")
            self.assertEqual((status, body["error"], body["message"]),
                             (429, "rate_limited", "Too many fix photos from this network. Try again later."))
            self.assertEqual(self.fix(headers=self.bat, issue=others[0], lat=UB[0] + 0.01, ip="10.2.2.2")[0], 201)

    def test_too_many_rejected_fix_photos_block_more(self):
        def rejected(reason, days_ago):
            with server.db() as conn:
                conn.execute("""INSERT INTO fix_claims (issue_id, user_id, lat, lng, status, reject_reason, reviewed_by,
                                                        reviewed_at, created_at)
                                VALUES (?, ?, 47.9, 106.9, 'rejected', ?, 'moderator', ?, ?)""",
                             (self.issue, self.tuya_id, reason, server.ago_iso(days=days_ago), server.ago_iso(days=days_ago)))

        for reason in ("not_fixed", "different_place", "unclear", "unclear", "unclear"):
            rejected(reason, 1)
        rejected("inappropriate", 31)  # too long ago to count
        self.assertFalse(self.rows("SELECT 1 FROM fix_claims WHERE status = 'pending'"))
        with server.db() as conn:
            self.assertFalse(server.fix_blocked(conn, self.tuya_id))
        rejected("inappropriate", 2)
        status, body, _ = self.fix()
        self.assertEqual((status, body["error"], body["message"]),
                         (403, "fix_blocked", "Too many of your fix photos were rejected. Try again later."))
        self.assertEqual(self.fix(issue=9999)[1]["error"], "fix_blocked")  # before anything about the issue
        self.assertEqual(self.fix(headers=self.bat)[0], 201)  # other accounts go on

    def test_rejected_uploads_block_fix_photos_too(self):
        with server.db() as conn:
            for n in range(server.REJECTIONS_TO_BLOCK):
                server.record_rejection(conn, {"lat": UB[0], "lng": UB[1], "device_id": f"old-phone-{n}",
                                               "user_id": self.tuya_id}, "unclear", f"10.8.8.{n}")
        status, body, _ = self.fix(lat=UB[0] + 0.5)
        self.assertEqual(body["error"], "too_far")  # the place first
        status, body, _ = self.fix(ip="10.9.9.9")
        self.assertEqual((status, body["error"]), (429, "too_many_rejections"))


# ---------------------------------------------------------------- while it waits

class PendingTests(FixCase):
    def test_the_issue_stays_open_and_says_it_is_being_checked(self):
        status, body, _ = self.fix()
        self.assertEqual((status, body["status"], body["faces_blurred"]), (201, "pending", 0))
        issue = body["issue"]
        self.assertEqual((issue["status"], issue["fix_pending"], issue["my_fix"], issue["after_photo"]),
                         ("open", True, "pending", None))
        fix_id = body["fix_id"]
        listed = {i["id"]: i for i in self.get("/api/issues")[1]["issues"]}
        self.assertTrue(listed[self.issue]["fix_pending"])
        self.assertTrue({i["id"]: i for i in self.get("/api/issues?status=all")[1]["issues"]}[self.issue]["fix_pending"])
        self.assertEqual(self.get("/api/issues?status=fixed")[1]["issues"], [])
        near = self.get(f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}")[1]["issues"]
        self.assertEqual([(i["id"], i["fix_pending"]) for i in near], [(self.issue, True)])
        # my_fix is the claimant's alone
        self.assertEqual(self.detail(headers=self.tuya)["my_fix"], "pending")
        for headers in (None, self.bat, {"Cookie": self.mod["Cookie"]}):
            detail = self.detail(headers=headers)
            self.assertEqual((detail["fix_pending"], detail["my_fix"]), (True, None), headers)
        # nobody learns who sent it or from where; its files are not served
        claim = self.claim(fix_id)
        for path in (f"/api/issues/{self.issue}", "/api/issues?status=all", "/api/issues.csv?status=all",
                     f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}", "/api/meta"):
            text = self.get(path, self.bat)[1]
            text = text.decode("utf-8-sig") if isinstance(text, bytes) else json.dumps(text)
            for secret in ("Tuya", "tuya@", "user_id", "username", "fixer-0001", str(claim["photo"]), "claimant"):
                self.assertNotIn(secret, text, path)
        for name in self.files_of(fix_id):
            self.assertEqual(self.served(name), 404)
        status, data, res = self.get(f"/api/admin/fixes/{fix_id}/photo", self.mod)
        self.assertEqual((status, res.getheader("Cache-Control")), (200, "private, no-store"))
        self.assertEqual(data[:4], b"\x89PNG" if claim["photo"].endswith(".png") else data[:4])
        self.assertEqual(self.get(f"/api/admin/fixes/{fix_id}/thumb", self.mod)[0], 200)
        self.assertEqual(self.get(f"/api/admin/fixes/{fix_id}/photo", self.tuya)[1]["error"], "not_moderator")
        self.assertEqual(self.get("/api/admin/fixes/9999/photo", self.mod)[1],
                         {"error": "not_found", "message": "Fix photo not found"})
        self.assertEqual(self.get("/api/meta")[1]["stats"]["fixed"], 0)
        self.assertNotIn("fixed_votes_needed", self.get("/api/meta")[1])

    def test_the_fixes_queue(self):
        dorj = self.signup("Dorj", "dorj@example.mn")
        dorj_h = bearer(self.app_token("Dorj"))
        # Tuya reports the issue three times more, Dorj once: the original stays first, Tuya's are left out
        reports = [self.upload(headers=self.tuya, device=f"tuya-phone-{k}", issue_id=self.issue)[1]["report_id"]
                   for k in range(3)]
        reports.append(self.upload(headers=dorj_h, device="dorj-phone", issue_id=self.issue)[1]["report_id"])
        with server.db() as conn:  # Tuya's history: one fix approved elsewhere, one rejected this month
            other = server.create_demo_report(conn, report_body("device-0009", lat=UB[0] + 0.05))["issue_id"]
            for status, reason in (("approved", None), ("rejected", "not_fixed")):
                conn.execute("""INSERT INTO fix_claims (issue_id, user_id, lat, lng, status, reject_reason, reviewed_by,
                                                        reviewed_at, created_at)
                                VALUES (?, ?, 47.9, 106.9, ?, ?, 'moderator', ?, ?)""",
                             (other, self.tuya_id, status, reason, server.now_iso(), server.now_iso()))
        fix_id = self.sent(lat=UB[0] + 0.0003, accuracy=12)
        first = self.rows("SELECT id, created_at FROM reports WHERE issue_id = ? ORDER BY id", self.issue)[0]
        (item,) = [i for i in self.queue() if i["fix_id"] == fix_id]
        self.assertEqual([b["report_id"] for b in item["before"]], [first["id"], reports[3]])
        self.assertEqual([(b["by_claimant"], b["after_claim"]) for b in item["before"]], [(False, False), (False, False)])
        self.assertEqual(item["before"][0], {"report_id": first["id"], "photo_url": f"/api/admin/reports/{first['id']}/photo",
                                             "thumb_url": f"/api/admin/reports/{first['id']}/thumb",
                                             "created_at": first["created_at"], "by_claimant": False,
                                             "after_claim": False})
        self.assertEqual({k: item[k] for k in ("fix_id", "issue_id", "status", "reviewed_by", "photo_url", "thumb_url",
                                               "distance_m", "accuracy", "lat", "lng", "faces_blurred", "reopened_at",
                                               "reports_after", "votes", "ai", "tags", "province", "issue_status",
                                               "issue_hidden", "is_demo")},
                         {"fix_id": fix_id, "issue_id": self.issue, "status": "pending", "reviewed_by": None,
                          "photo_url": f"/api/admin/fixes/{fix_id}/photo", "thumb_url": f"/api/admin/fixes/{fix_id}/thumb",
                          "distance_m": 33, "accuracy": 12.0, "lat": UB[0] + 0.0003, "lng": UB[1], "faces_blurred": 0,
                          "reopened_at": None, "reports_after": 0, "votes": 0, "ai": None, "tags": ["pothole"],
                          "province": "Ulaanbaatar", "issue_status": "open", "issue_hidden": False, "is_demo": False})
        self.assertEqual(item["claimant"], {"id": self.tuya_id, "username": "Tuya", "banned": False,
                                            "created_at": self.user("Tuya")["created_at"], "fixes_approved": 1,
                                            "fixes_rejected_30d": 1, "reports_on_issue": 3})
        self.assertIn("district", item)
        self.assertIn("created_at", item)
        # the claimant was the original reporter: that photo is still first, and marked
        with server.db() as conn:
            conn.execute("UPDATE fix_claims SET user_id = (SELECT user_id FROM reports WHERE id = ?) WHERE id = ?",
                         (first["id"], fix_id))
        (item,) = [i for i in self.queue() if i["fix_id"] == fix_id]
        self.assertEqual([(b["report_id"], b["by_claimant"]) for b in item["before"]],
                         [(first["id"], True), (reports[2], False), (reports[3], False)])
        # reports sent after the fix photo: counted (hidden ones aside) and marked
        with server.db() as conn:
            conn.execute("UPDATE fix_claims SET created_at = ? WHERE id = ?", (server.ago_iso(minutes=5), fix_id))
            conn.execute("UPDATE reports SET created_at = ? WHERE issue_id = ?", (server.ago_iso(minutes=10), self.issue))
        late = [self.upload(headers=dorj_h, device="dorj-phone", issue_id=self.issue)[1]["report_id"] for _ in range(2)]
        self.assertEqual(self.post(f"/api/admin/reports/{late[1]}/hide", {}, self.mod)[0], 200)
        (item,) = [i for i in self.queue() if i["fix_id"] == fix_id]
        self.assertEqual(item["reports_after"], 1)
        self.assertEqual(item["before"][-1]["report_id"], late[0])
        self.assertTrue(item["before"][-1]["after_claim"])
        self.assertEqual(self.detail()["status"], "open")  # a new report leaves a waiting fix photo waiting
        self.assertEqual(self.claim(fix_id)["status"], "pending")
        self.assertEqual(self.get("/api/admin/summary", self.mod)[1]["fixes"], 1)


# ---------------------------------------------------------------- the moderators decide

class DecisionTests(FixCase):
    def test_approve(self):
        meta = self.get("/api/meta")[1]["stats"]
        fix_id = self.sent()
        photo, *thumb = self.files_of(fix_id)
        status, body, _ = self.act(fix_id, "approve")
        self.assertEqual(body, {"ok": True, "fix_id": fix_id, "issue_id": self.issue, "status": "approved",
                                "reviewed_by": "moderator", "issue_status": "fixed"})
        detail = self.detail(headers=self.tuya)
        self.assertEqual((detail["status"], detail["fix_pending"], detail["my_fix"]), ("fixed", False, None))
        self.assertTrue(detail["fixed_at"])
        claim = self.claim(fix_id)
        self.assertEqual(detail["after_photo"], {"photo_url": f"/uploads/{photo}",
                                                 "thumb_url": f"/uploads/{claim['thumb'] or photo}",
                                                 "created_at": claim["created_at"]})
        for name in [photo] + thumb:
            status, _, res = self.get(f"/uploads/{name}")
            self.assertEqual((status, res.getheader("Cache-Control")), (200, "public, max-age=300"))
        self.assertEqual((claim["lat"], claim["lng"], claim["moderator_id"]),
                         (round(UB[0], 3), round(UB[1], 3), self.user("Moder")["id"]))
        after = self.get("/api/meta")[1]["stats"]
        self.assertEqual((after["fixed"], after["fixed_7d"], after["open"]),
                         (meta["fixed"] + 1, meta["fixed_7d"] + 1, meta["open"] - 1))
        self.assertEqual([i["id"] for i in self.get("/api/issues?status=fixed")[1]["issues"]], [self.issue])
        rows = list(csv.reader(io.StringIO(self.get("/api/issues.csv?status=all")[1].decode("utf-8-sig"))))
        self.assertEqual(rows[0][:3], ["id", "status", "priority_score"])
        self.assertEqual(rows[1][:2], [str(self.issue), "fixed"])
        self.assertEqual(self.queue(), [])
        self.assertEqual(self.act(fix_id, "approve")[1]["error"], "already_reviewed")
        self.assertEqual(self.fix()[1]["error"], "not_open")

    def test_a_moderator_never_approves_their_own(self):
        fix_id = self.sent(headers=bearer(self.app_token("Moder")))
        status, body, _ = self.act(fix_id, "approve")
        self.assertEqual((status, body["error"], body["message"]),
                         (409, "own_claim", "Another moderator has to check your own fix photo."))
        other = self.moderator("Moder2", "moder2@example.mn")
        self.assertEqual(self.act(fix_id, "approve", headers=other)[0], 200)

    def test_reject_for_each_reason(self):
        self.assertEqual(self.act(9999, "reject", {"reason": "nope"})[1]["error"], "bad_reason")  # checked first
        fix_id = self.sent()
        status, body, _ = self.act(fix_id, "reject", {"reason": "maybe"})
        self.assertEqual((status, body["error"], body["message"]),
                         (400, "bad_reason", "reason must be one of: not_fixed, different_place, unclear, inappropriate"))
        self.assertEqual(self.act(fix_id, "reject")[1]["error"], "bad_reason")
        self.assertEqual(self.act(9999, "reject", {"reason": "unclear"})[1]["error"], "not_found")
        for n, reason in enumerate(server.FIX_REJECT_REASONS):
            if n:
                fix_id = self.sent()  # a new one may be sent after a rejection
            self.assertEqual(self.claim(fix_id)["lat"], UB[0])  # exact while it waits
            files = self.files_of(fix_id)
            self.assertTrue(all(self.on_disk(f) for f in files))
            status, body, _ = self.act(fix_id, "reject", {"reason": reason})
            self.assertEqual(body, {"ok": True, "fix_id": fix_id, "issue_id": self.issue, "status": "rejected",
                                    "issue_status": "open"})
            self.assertFalse(any(self.on_disk(f) for f in files), reason)
            claim = self.claim(fix_id)
            self.assertEqual((claim["status"], claim["reject_reason"], claim["photo"], claim["thumb"]),
                             ("rejected", reason, "", None))
            self.assertEqual((claim["lat"], claim["lng"]), (round(UB[0], 3), round(UB[1], 3)))  # exact until decided
            detail = self.detail(headers=self.tuya)
            self.assertEqual((detail["status"], detail["fix_pending"], detail["my_fix"]), ("open", False, "rejected"))
            self.assertIsNone(self.detail(headers=self.bat)["my_fix"])
        # three of those are the sender's doing ('unclear' isn't): no more fix photos for a while
        self.assertEqual(self.fix()[1]["error"], "fix_blocked")
        self.assertEqual(self.act(fix_id, "reject", {"reason": "unclear"})[1]["error"], "already_reviewed")
        self.assertEqual(self.act(fix_id, "approve")[1]["error"], "already_reviewed")
        self.assertEqual(self.act(fix_id, "dismiss")[1]["error"], "already_reviewed")
        # "your fix photo wasn't accepted" for 7 days, and only while the issue is open
        with server.db() as conn:
            conn.execute("UPDATE fix_claims SET reviewed_at = ? WHERE id = ?", (server.ago_iso(days=8), fix_id))
        self.assertIsNone(self.detail(headers=self.tuya)["my_fix"])
        with server.db() as conn:
            conn.execute("UPDATE fix_claims SET reviewed_at = ? WHERE id = ?", (server.ago_iso(days=6), fix_id))
        self.assertEqual(self.detail(headers=self.tuya)["my_fix"], "rejected")
        self.approved(headers=self.bat)
        self.assertIsNone(self.detail(headers=self.tuya)["my_fix"])

    def test_only_posts_change_anything(self):
        fix_id = self.sent()
        for action in ("approve", "reject", "dismiss"):
            self.assertEqual(self.get(f"/api/admin/fixes/{fix_id}/{action}", self.mod)[0], 404)
        self.assertEqual(self.get(f"/api/admin/issues/{self.issue}/reopen", self.mod)[0], 404)
        self.assertEqual(self.claim(fix_id)["status"], "pending")
        self.assertEqual(self.act(fix_id, "dismiss")[1]["error"], "already_reviewed")  # only reopened ones
        self.assertEqual(self.act(fix_id, "photo")[0], 404)

    def test_reopen(self):
        status, body, _ = self.post(f"/api/admin/issues/{self.issue}/reopen", {}, self.mod)
        self.assertEqual((status, body["error"], body["message"]), (409, "not_fixed", "This issue is not marked fixed."))
        self.assertEqual(self.post("/api/admin/issues/9999/reopen", {}, self.mod)[1]["error"], "not_found")
        fix_id = self.approved()
        files = self.files_of(fix_id)
        after = self.detail()["after_photo"]["photo_url"]
        status, body, _ = self.post(f"/api/admin/issues/{self.issue}/reopen", {}, self.mod)
        self.assertEqual(body, {"ok": True, "issue_id": self.issue, "issue_status": "open"})
        detail = self.detail()
        self.assertEqual((detail["status"], detail["fixed_at"], detail["after_photo"]), ("open", None, None))
        self.assertFalse(any(self.on_disk(f) for f in files))
        self.assertEqual(self.get(after)[0], 404)
        claim = self.claim(fix_id)
        self.assertEqual((claim["status"], claim["photo"], claim["thumb"]), ("reopened", "", None))
        self.assertTrue(claim["reopened_at"])
        self.assertEqual(self.queue(), [])  # nothing left to restore
        self.assertEqual(self.sent(headers=self.bat) > fix_id, True)  # a new fix photo may come

    def test_a_new_report_reopens_and_a_moderator_may_restore(self):
        fix_id = self.approved()
        files = self.files_of(fix_id)
        self.assertEqual(self.upload(headers=self.bat, device="device-0007", issue_id=self.issue)[0], 201)
        detail = self.detail()
        self.assertEqual((detail["status"], detail["fixed_at"], detail["after_photo"]), ("open", None, None))
        claim = self.claim(fix_id)
        self.assertEqual(claim["status"], "reopened")
        self.assertTrue(all(self.on_disk(f) for f in files))  # kept for the moderators...
        self.assertTrue(all(self.served(f) == 404 for f in files))  # ...never shown
        (item,) = self.queue()
        self.assertEqual((item["fix_id"], item["status"], item["reopened_at"]), (fix_id, "reopened", claim["reopened_at"]))
        # not while another fix photo waits, nor once the issue is Fixed again
        waiting = self.sent(headers=self.bat)
        self.assertEqual(self.act(fix_id, "approve")[1]["error"], "fix_pending")
        self.assertEqual(self.act(waiting, "approve")[0], 200)
        self.assertEqual(self.act(fix_id, "approve")[1]["error"], "not_open")
        self.assertEqual(self.post(f"/api/admin/issues/{self.issue}/reopen", {}, self.mod)[0], 200)
        # restored: Fixed again, with its photo
        status, body, _ = self.act(fix_id, "approve")
        self.assertEqual((status, body["issue_status"]), (200, "fixed"))
        detail = self.detail()
        self.assertEqual((detail["status"], detail["after_photo"]["photo_url"]), ("fixed", f"/uploads/{files[0]}"))
        self.assertEqual(self.claim(fix_id)["reopened_at"], None)
        # another new report, then the moderator dismisses it: the photo goes (and any exact position)
        self.assertEqual(self.upload(headers=self.bat, device="device-0007", issue_id=self.issue)[0], 201)
        with server.db() as conn:
            conn.execute("UPDATE fix_claims SET lat = ?, lng = ? WHERE id = ?", (UB[0], UB[1] + 0.00031, fix_id))
        status, body, _ = self.act(fix_id, "dismiss")
        self.assertEqual(body, {"ok": True, "fix_id": fix_id, "issue_id": self.issue, "status": "reopened",
                                "issue_status": "open"})
        self.assertFalse(any(self.on_disk(f) for f in files))
        self.assertEqual((self.claim(fix_id)["lat"], self.claim(fix_id)["lng"]),
                         (round(UB[0], 3), round(UB[1] + 0.00031, 3)))
        self.assertEqual(self.queue(), [])
        self.assertEqual(self.act(fix_id, "approve")[1]["error"], "already_reviewed")

    def test_a_hidden_fixed_issue_shows_nothing(self):
        fix_id = self.approved()
        photo = self.files_of(fix_id)[0]
        self.assertEqual(self.served(photo), 200)
        with server.db() as conn:
            conn.execute("UPDATE reports SET hidden = 1, hidden_reason = 'moderator' WHERE issue_id = ?", (self.issue,))
            server.refresh_counts(conn, self.issue)
        self.assertEqual(self.served(photo), 404)
        self.assertEqual(self.get(f"/api/issues/{self.issue}")[0], 404)

    def test_issues_the_old_votes_closed(self):
        with server.db() as conn:
            conn.executemany("INSERT INTO fixed_votes (issue_id, device_id, created_at) VALUES (?, ?, 't')",
                             [(self.issue, f"voter-{k}") for k in range(3)])
            server.refresh_counts(conn, self.issue)
            conn.execute("UPDATE issues SET status = 'fixed', fixed_at = '2026-05-01T00:00:00Z' WHERE id = ?",
                         (self.issue,))
        other = self.new_issue(0.01)
        with server.db() as conn:
            conn.execute("UPDATE issues SET status = 'fixed', fixed_at = NULL WHERE id = ?", (other,))
        server.init_db()  # the next start queues them
        server.init_db()  # once
        items = self.queue()
        self.assertEqual([(i["issue_id"], i["status"], i["reviewed_by"], i["photo_url"], i["votes"], i["claimant"])
                          for i in items], [(self.issue, "approved", "votes", None, 3, None), (other, "approved", "votes",
                                                                                                 None, 0, None)])
        self.assertEqual(self.detail()["status"], "fixed")
        self.assertIsNone(self.detail()["after_photo"])
        # confirmed: Fixed for good (no photo to show); rejected: open again
        status, body, _ = self.act(items[0]["fix_id"], "approve")
        self.assertEqual((status, body["issue_status"]), (200, "fixed"))
        status, body, _ = self.act(items[1]["fix_id"], "reject", {"reason": "not_fixed"})
        self.assertEqual((status, body["issue_status"]), (200, "open"))
        self.assertEqual(self.detail(other)["fixed_at"], None)
        self.assertEqual(self.queue(), [])
        self.assertEqual(self.detail()["fixed_at"], "2026-05-01T00:00:00Z")
        server.init_db()  # confirmed is approved: nothing new
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 2)

    def test_the_old_vote_endpoint_is_gone(self):
        with server.db() as conn:
            conn.execute("INSERT INTO fixed_votes (issue_id, device_id, created_at) VALUES (?, 'voter-1', 't')",
                         (self.issue,))
            server.refresh_counts(conn, self.issue)
        for headers in (None, self.tuya):
            status, body, _ = self.post(f"/api/issues/{self.issue}/fixed", {"device_id": "voter-0002"}, headers)
            self.assertEqual((status, body["error"]), (410, "fix_needs_photo"))
            self.assertIn("Засъя аппаа шинэчилнэ үү", body["message"])
            self.assertIn("Please update the Zasya app.", body["message"])
            self.assertNotIn(chr(0x2014), body["message"])
        self.assertEqual(self.rows("SELECT device_id FROM fixed_votes")[0][0], "voter-1")
        detail = self.detail()
        self.assertEqual((detail["status"], detail["fixed_votes"], detail["fixed_votes_needed"], detail["voted_fixed"]),
                         ("open", 1, 3, False))  # kept for old app builds
        self.assertEqual(self.get(f"/api/issues/{self.issue}/fix")[0], 404)

    def test_deleting_the_issue_deletes_its_fix_photos(self):
        pending = self.sent()
        files = self.files_of(pending)
        self.assertEqual(self.post(f"/api/admin/issues/{self.issue}/delete", {}, self.mod)[1]["reports_deleted"], 1)
        self.assertFalse(any(self.on_disk(f) for f in files))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 0)

    def test_old_decisions_are_cleared_after_30_days(self):
        """Without a restart or a new fix photo: the next report (or sign-up) clears them."""
        rejected = self.sent()
        self.act(rejected, "reject", {"reason": "unclear"})
        kept = self.approved()
        self.assertEqual(self.upload(headers=self.bat, device="device-0007", issue_id=self.issue)[0], 201)  # reopened
        files = self.files_of(kept)
        recent = self.new_issue(0.01)
        with server.db() as conn:
            conn.execute("UPDATE fix_claims SET reviewed_at = ? WHERE id = ?", (server.ago_iso(days=31), rejected))
            conn.execute("UPDATE fix_claims SET reopened_at = ? WHERE id = ?", (server.ago_iso(days=31), kept))
            conn.execute("""INSERT INTO fix_claims (issue_id, lat, lng, status, reviewed_at, reopened_at, created_at)
                            VALUES (?, 47.9, 106.9, 'reopened', ?, ?, ?)""",
                         (recent, server.ago_iso(days=40), server.ago_iso(days=29), server.ago_iso(days=40)))
        self.assertTrue(all(self.on_disk(f) for f in files))
        self.new_issue(0.02, device="device-0009")  # a plain report elsewhere
        self.assertEqual([r[0] for r in self.rows("SELECT issue_id FROM fix_claims")], [recent])
        self.assertFalse(any(self.on_disk(f) for f in files))
        # and at a start
        with server.db() as conn:
            conn.execute("UPDATE fix_claims SET reopened_at = ?", (server.ago_iso(days=31),))
        server.init_db()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 0)


# ---------------------------------------------------------------- tags and strict JSON

class TagAndJsonTests(FixCase):
    def test_retire(self):
        self.assertEqual(server.retire(["flooding"]), ["other"])
        self.assertEqual(server.retire(["trash", "stray-dogs"]), ["trash", "other"])
        self.assertEqual(server.retire(["other", "flooding"]), ["other"])
        self.assertEqual(server.retire(["flooding", "pothole"]), ["other", "pothole"])
        self.assertEqual(server.retire(["pothole", "my-own-tag"]), ["pothole", "my-own-tag"])
        self.assertEqual(server.RETIRED_TAGS, ("flooding", "stray-dogs"))

    def test_old_app_builds_sending_retired_tags(self):
        status, body, _ = self.upload(headers=self.bat, device="device-0005", lat=UB[0] + 0.02,
                                      tags=["flooding", "pothole", "stray-dogs"])
        self.assertEqual(status, 201, body)
        self.assertEqual(self.rows("SELECT tags FROM reports WHERE id = ?", body["report_id"])[0][0], "other,pothole")
        self.assertEqual(body["issue"]["tags"], ["other", "pothole"])
        tags = {t["tag"] for t in self.get("/api/meta")[1]["tags"]}
        self.assertFalse(tags & set(server.RETIRED_TAGS))
        self.assertEqual(self.get("/api/issues?tag=flooding")[1]["issues"], [])

    def test_answers_are_always_strict_json(self):
        raw = json.dumps(report_body("device-0006", lat=UB[0] + 0.03)).replace('"accuracy": 5', '"accuracy": 1e999')
        self.assertIn("1e999", raw)
        status, body, _ = self.post("/api/reports", headers=self.bat, raw=raw.encode())
        self.assertEqual(status, 201, body)
        self.assertIsNone(self.rows("SELECT accuracy FROM reports WHERE id = ?", body["report_id"])[0][0])
        raw = json.dumps(fix_body()).replace('"accuracy": 6', '"accuracy": 1e999')
        status, body, _ = self.post(f"/api/issues/{self.issue}/fix", headers=self.tuya, raw=raw.encode())
        self.assertEqual(status, 201, body)
        self.assertIsNone(self.claim(body["fix_id"])["accuracy"])
        for value, stored in ((-1, None), (100001, None), (True, None), ("12", None), (12, 12.0), (0, 0.0)):
            self.assertEqual(server.clean_accuracy(value), stored, value)
        with server.db() as conn:  # whatever an older version stored is never sent as it was
            conn.execute("UPDATE reports SET accuracy = ?", (float("inf"),))
        server.init_db()
        for path in (f"/api/issues/{self.issue}", "/api/issues?status=all", f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}",
                     "/api/meta", "/api/admin/queue?kind=fixes"):
            self.assertEqual(self.get(path, self.mod)[0], 200, path)
        checked = 0
        for status, headers, payload in self.http.seen:
            if dict(headers).get("Content-Type", "").startswith("application/json") and payload:
                strict(payload)
                checked += 1
        self.assertGreater(checked, 10)


if __name__ == "__main__":
    unittest.main()
