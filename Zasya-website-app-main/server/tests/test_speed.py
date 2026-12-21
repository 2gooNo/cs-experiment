"""Tests for speed: list thumbnails (made at upload from the stored, face-blurred photo, made at
startup for older photos, served and hidden exactly like their photo and deleted with it), the
issue list read from the issue rows alone (the same answers as the three queries per issue it
replaced, in one query), gzip for text answers, and ETag / Cache-Control for the website's files.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_speed.py -v

Standard library only (it uses test_auth.py's fixtures), so it also runs with a plain python.exe:
the thumbnail tests then check the fallback (lists show the photo itself) and skip the rest.
All data goes to a temp directory. If server\\data\\zasya.db exists (or ZASYA_TEST_REAL_DB names a
database), a copy of it is checked as well; the database itself is only copied, never opened.
"""

import base64
import contextlib
import gzip
import http.client
import io
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import test_auth
from test_auth import UB, bearer, report_body
from test_likes import REAL_DB_ENV, snapshot

auth, server = test_auth.auth, test_auth.server
imaging = server.imaging
REAL_DB = os.environ.get(REAL_DB_ENV) or os.path.join(test_auth.SERVER_DIR, "data", "zasya.db")
LIST_PARAMS = [{}, {"status": ["all"]}, {"status": ["fixed"]}, {"status": ["all"], "sort": ["likes"]},
               {"status": ["all"], "sort": ["newest"]}, {"status": ["all"], "sort": ["oldest"]},
               {"status": ["all"], "sort": ["reports"]}, {"status": ["all"], "sort": ["updated"]},
               {"status": ["all"], "tag": ["pothole,tree"]}, {"status": ["all"], "q": ["а"]},
               {"status": ["all"], "province": ["Ulaanbaatar"]}, {"status": ["all"], "limit": ["5"]}]


def setUpModule():
    # test_auth.py deletes its temp directory once its own tests are done; these use it as well.
    os.makedirs(test_auth.TMP, exist_ok=True)


def tearDownModule():
    shutil.rmtree(test_auth.TMP, ignore_errors=True)


def old_parts(conn, issue_id):
    """What the issue list showed before the summary columns, the way it was read then: three
    queries per issue (cover photo, first description, tags)."""
    cover = conn.execute("SELECT photo FROM reports WHERE issue_id = ? AND hidden = 0 ORDER BY id LIMIT 1",
                         (issue_id,)).fetchone()
    desc = conn.execute("SELECT description FROM reports WHERE issue_id = ? AND hidden = 0 AND description != '' "
                        "ORDER BY id LIMIT 1", (issue_id,)).fetchone()
    tags = [r[0] for r in conn.execute("SELECT tag FROM issue_tags WHERE issue_id = ? ORDER BY tag", (issue_id,))]
    return {"tags": tags, "description": desc[0] if desc else "",
            "photo_url": f"/uploads/{cover[0]}" if cover else None}


def parts(summary):
    return {k: summary[k] for k in ("tags", "description", "photo_url")}


class SpeedCase(test_auth.AuthCase):
    def files(self):
        return sorted(os.listdir(server.UPLOAD_DIR))

    def read(self, name):
        with open(os.path.join(server.UPLOAD_DIR, name), "rb") as f:
            return f.read()

    def raw(self, method, path, headers=None):
        """A request whose answer is not decoded (it may be gzipped): (status, bytes, response).
        Without an Accept-Encoding header, http.client sends 'identity'."""
        conn = http.client.HTTPConnection("127.0.0.1", self.http.port, timeout=60)
        try:
            conn.request(method, path, headers=headers or {})
            res = conn.getresponse()
            return res.status, res.read(), res
        finally:
            conn.close()

    def demo(self, device="device-0001", **extra):
        """A report stored the way the demo seed does it (no image processing, no thumbnail yet)."""
        with server.db() as conn:
            return server.create_demo_report(conn, report_body(device, **extra))

    def many_issues(self, n=25):
        for k in range(n):
            self.demo(f"device-{k:04d}", lat=UB[0] + 0.01 * k, description=f"Нүх номер {k} " + "x" * 40,
                      tags=["pothole", "tree"][: 1 + k % 2])


# ---------------------------------------------------------------- the list from the issue rows

class SummaryTests(SpeedCase):
    def history(self):
        """Issues with every kind of past: several reports, hidden ones (the first, a middle one),
        empty and blank descriptions, tags on some reports only, deleted reports, an issue whose
        photos are all hidden, likes and an approved fix photo."""
        ids = {}
        a = self.demo("device-a001", description="", tags=["pothole"])
        ids["a"] = a["issue_id"]
        self.demo("device-a002", description="Second, first text", tags=["tree"], issue_id=ids["a"])
        self.demo("device-a003", description="Third", tags=[], issue_id=ids["a"])
        b = self.demo("device-b001", lat=UB[0] + 0.01, description="B first", tags=["manhole"])
        ids["b"] = b["issue_id"]
        b2 = self.demo("device-b002", lat=UB[0] + 0.01, description="B second", tags=["light"], issue_id=ids["b"])
        c = self.demo("device-c001", lat=UB[0] + 0.02, description="   ", tags=[])
        ids["c"] = c["issue_id"]
        d = self.demo("device-d001", lat=UB[0] + 0.03, description="D only")
        ids["d"] = d["issue_id"]
        e = self.demo("device-e001", lat=UB[0] + 0.04, description="E gone first")
        ids["e"] = e["issue_id"]
        self.demo("device-e002", lat=UB[0] + 0.04, description="E stays", tags=["other"], issue_id=ids["e"])
        with server.DB_LOCK, server.db() as conn:
            server.admin_report_action(conn, b["report_id"], "hide")       # the cover goes: the next one shows
            server.admin_report_action(conn, b2["report_id"], "hide")
            server.admin_report_action(conn, b2["report_id"], "restore")
            server.admin_report_action(conn, d["report_id"], "hide")       # the whole issue is hidden
            server.admin_report_action(conn, e["report_id"], "delete")     # the first report is deleted
            fix_id = conn.execute(
                """INSERT INTO fix_claims (issue_id, photo, lat, lng, distance_m, status, created_at)
                   VALUES (?, '', ?, ?, 3, 'pending', ?)""", (ids["c"], UB[0] + 0.02, UB[1], server.now_iso())).lastrowid
            server.refresh_counts(conn, ids["c"])
            server.approve_fix_rows(conn, conn.execute("SELECT * FROM fix_claims WHERE id = ?", (fix_id,)).fetchone(),
                                    "moderator", None)
            conn.execute("INSERT INTO likes (issue_id, device_id, created_at) VALUES (?, 'old-liker-1', 't')",
                         (ids["a"],))
            server.refresh_counts(conn, ids["a"])
            # a blank text (uploads are stripped now; an older version's data may have one)
            conn.execute("UPDATE reports SET description = '   ' WHERE id = ?", (c["report_id"],))
            server.refresh_counts(conn, ids["c"])
        return ids

    def check_all(self, conn):
        rows = conn.execute("SELECT * FROM issues").fetchall()
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(parts(server.issue_summary(r)), old_parts(conn, r["id"]), r["id"])
        for params in LIST_PARAMS:
            for s in server.query_issues(conn, params):
                self.assertEqual(parts(s), old_parts(conn, s["id"]), params)

    def test_the_same_as_the_queries_it_replaced(self):
        ids = self.history()
        with server.db() as conn:
            self.check_all(conn)
            summary = {r["id"]: server.issue_summary(r) for r in conn.execute("SELECT * FROM issues")}
        self.assertEqual(summary[ids["a"]]["description"], "Second, first text")  # the first one with text
        self.assertEqual(summary[ids["a"]]["tags"], ["pothole", "tree"])
        self.assertEqual(summary[ids["b"]]["tags"], ["light"])  # the hidden photo's tag is gone
        self.assertEqual(summary[ids["c"]]["description"], "   ")  # as before: blank is not empty
        self.assertEqual(summary[ids["e"]]["description"], "E stays")
        self.assertIsNone(summary[ids["d"]]["photo_url"])  # all hidden: no cover
        listed = {i["id"] for i in self.get("/api/issues?status=all")[1]["issues"]}
        self.assertEqual(listed, {ids["a"], ids["b"], ids["c"], ids["e"]})

    def test_older_databases_are_filled_in_at_startup(self):
        self.history()
        with server.db() as conn:  # what adding the columns to an older database leaves
            conn.execute("UPDATE issues SET cover_photo = NULL, cover_thumb = NULL, summary_description = '', "
                         "tags_text = ''")
        server.init_db()
        with server.db() as conn:
            self.check_all(conn)
            self.assertEqual(server.backfill_summaries(conn), 0)  # nothing left to change
            # an older server version that kept running for a while: only that issue is rewritten
            conn.execute("UPDATE issues SET summary_description = 'stale' WHERE id = (SELECT MIN(id) FROM issues)")
            self.assertEqual(server.backfill_summaries(conn), 1)
            self.check_all(conn)

    def test_one_query_for_the_whole_list(self):
        self.many_issues(30)
        for call, expected in ((lambda c: server.query_issues(c, {"status": ["all"]}), 30),
                               (lambda c: server.nearby(c, UB[0], UB[1], 1000), 1)):
            statements = []
            with server.db() as conn:
                conn.set_trace_callback(statements.append)
                out = call(conn)
                conn.set_trace_callback(None)
            self.assertEqual(len(out), expected)
            self.assertEqual(len([s for s in statements if s.lstrip().upper().startswith("SELECT")]), 1, statements)


class ListCacheTests(SpeedCase):
    """GET /api/issues is built once per query and data version, then sent from memory."""

    def setUp(self):
        super().setUp()
        self.builds = []
        real = server.query_issues_now
        patcher = mock.patch.object(server, "query_issues_now",
                                    lambda params: self.builds.append(params) or real(params))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_built_once_until_the_data_changes(self):
        self.many_issues(3)
        status, first, res = self.raw("GET", "/api/issues")
        etag = res.getheader("ETag")
        self.assertEqual((status, res.getheader("Cache-Control")), (200, "no-cache"))
        self.assertRegex(etag, r'^W/"[0-9a-f]{32}"$')
        status, again, res = self.raw("GET", "/api/issues")
        self.assertEqual((again, res.getheader("ETag"), len(self.builds)), (first, etag, 1))
        status, body, res = self.raw("GET", "/api/issues", {"If-None-Match": etag})
        self.assertEqual((status, body, res.getheader("ETag")), (304, b"", etag))
        # gzipped from the same entry
        status, packed, res = self.raw("GET", "/api/issues", {"Accept-Encoding": "gzip"})
        self.assertEqual((res.getheader("Content-Encoding"), gzip.decompress(packed)), ("gzip", first))
        self.assertEqual(len(self.builds), 1)
        # another query is another list; the same one in another order of parameters is not
        self.raw("GET", "/api/issues?status=all&sort=newest")
        self.raw("GET", "/api/issues?sort=newest&status=all&_=123")
        self.assertEqual(len(self.builds), 2)
        # any write makes it current again
        self.demo("device-new1", lat=UB[0] + 0.5, description="Шинэ")
        status, body, res = self.raw("GET", "/api/issues", {"If-None-Match": etag})
        self.assertEqual(status, 200)
        self.assertNotEqual(res.getheader("ETag"), etag)
        self.assertEqual(len(json.loads(body)["issues"]), 4)
        self.assertEqual(len(self.builds), 3)

    def test_writes_from_elsewhere_show_within_the_ttl(self):
        self.many_issues(2)
        self.assertEqual(len(self.get("/api/issues")[1]["issues"]), 2)
        conn = sqlite3.connect(server.DB_PATH)  # e.g. the command line: data_version doesn't move
        try:
            with conn:
                conn.execute("UPDATE issues SET hidden = 1 WHERE id = (SELECT MIN(id) FROM issues)")
        finally:
            conn.close()
        self.assertEqual(len(self.get("/api/issues")[1]["issues"]), 2)  # still the cached list...
        with mock.patch.object(server.ListCache, "TTL", 0):
            self.assertEqual(len(self.get("/api/issues")[1]["issues"]), 1)  # ...until it runs out

    def test_errors_are_not_cached_and_old_entries_go(self):
        self.assertEqual(self.get("/api/issues?bbox=1,2")[1]["error"], "bad_bbox")
        self.assertEqual(self.get("/api/issues?bbox=1,2")[1]["error"], "bad_bbox")
        with mock.patch.object(server.ListCache, "MAX", 3):
            for n in range(6):
                self.get(f"/api/issues?limit={n + 1}")
            self.assertEqual(len(server.LIST_CACHE.entries), 3)


@unittest.skipUnless(os.path.isfile(REAL_DB), "no existing database to check a copy of")
class RealDatabaseSummaryTests(unittest.TestCase):
    """On a copy of the real database (copied only, never opened): after the upgrade, every issue's
    cover photo, description and tags in the list are exactly what the old per-issue queries gave,
    for every filter and sort, and refresh_counts() keeps them that way."""

    def test_copy_of_the_real_database(self):
        data = tempfile.mkdtemp(dir=test_auth.TMP)
        copy = os.path.join(data, "zasya.db")
        snapshot(REAL_DB, copy)
        conn = sqlite3.connect(copy)
        try:
            before = {i: old_parts(conn, i) for (i,) in conn.execute("SELECT id FROM issues").fetchall()}
        finally:
            conn.close()
        for part in before.values():  # retired tags become 'other' at the upgrade
            part["tags"] = sorted(server.retire(part["tags"]))
        test_auth.use_data_dir(data)
        with server.db() as conn:
            rows = conn.execute("SELECT * FROM issues").fetchall()
            self.assertEqual({r["id"]: parts(server.issue_summary(r)) for r in rows},
                             {r["id"]: before[r["id"]] for r in rows})
            for params in LIST_PARAMS:
                for s in server.query_issues(conn, params):
                    self.assertEqual(parts(s), before[s["id"]], params)
            for r in rows:
                server.refresh_counts(conn, r["id"])
            for r in conn.execute("SELECT * FROM issues"):
                self.assertEqual(parts(server.issue_summary(r)), old_parts(conn, r["id"]))
            self.assertEqual(server.backfill_summaries(conn), 0)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")


# ---------------------------------------------------------------- thumbnails

class ThumbnailFallbackTests(SpeedCase):
    def test_without_opencv_the_photo_is_its_own_thumbnail(self):
        self.signup()
        h = bearer(self.app_token())
        with mock.patch.object(imaging, "available", return_value=False):
            status, body, _ = self.upload(headers=h)
            self.assertEqual(server.backfill_thumbnails(), 0)
        self.assertEqual(status, 201, body)
        report = body["issue"]["reports"][0]
        self.assertEqual(report["thumb_url"], report["photo_url"])
        self.assertEqual(body["issue"]["thumb_url"], body["issue"]["photo_url"])
        self.assertEqual(self.files(), [report["photo_url"].rsplit("/", 1)[1]])
        self.assertIsNone(self.rows("SELECT thumb FROM reports")[0][0])  # made once OpenCV is there
        listed = self.get("/api/issues")[1]["issues"][0]
        self.assertEqual(listed["thumb_url"], listed["photo_url"])
        # the name a thumbnail would have is not served
        name = report["photo_url"].rsplit("/", 1)[1].rsplit(".", 1)[0] + "_t.jpg"
        self.assertEqual(self.get(f"/uploads/{name}")[0], 404)

    def test_names(self):
        self.assertEqual(server.thumb_name("0123456789abcdef0123456789abcdef.png"), "0123456789abcdef0123456789abcdef_t.jpg")
        self.assertEqual(server.upload_url("a.jpg"), "/uploads/a.jpg")
        self.assertEqual(server.upload_url("a.jpg", "a_t.jpg"), "/uploads/a_t.jpg")
        self.assertEqual(server.upload_url("a.jpg", ""), "/uploads/a.jpg")
        self.assertIsNone(server.upload_url(None, None))
        for name in ("0123456789abcdef0123456789abcdef_t.jpg", "0123456789abcdef0123456789abcdef.webp"):
            self.assertRegex(name, server.UPLOAD_NAME_RE)
        for name in ("0123456789abcdef0123456789abcdef_t.png", "x_t.jpg", "0123456789abcdef0123456789abcdef_t.jpg.bak"):
            self.assertNotRegex(name, server.UPLOAD_NAME_RE)


@unittest.skipUnless(imaging.available(), "needs OpenCV (server\\.venv): without it there are no thumbnails")
class ThumbnailTests(SpeedCase):
    def setUp(self):
        super().setUp()
        self.signup()
        self.h = bearer(self.app_token())

    def camera_photo(self, seed=1):
        """A detailed 480 x 360 JPEG (base64), like a phone photo: its thumbnail is much smaller."""
        cv2, np = imaging._cv2, imaging._np
        noise = np.random.default_rng(seed).integers(0, 256, (91, 121, 3), dtype=np.uint8)
        img = cv2.resize(noise, (480, 360), interpolation=cv2.INTER_CUBIC)
        return base64.b64encode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()).decode()

    def test_an_upload_gets_a_thumbnail(self):
        status, body, _ = self.upload(headers=self.h)
        self.assertEqual(status, 201, body)
        report = body["issue"]["reports"][0]
        photo, thumb = (report[k].rsplit("/", 1)[1] for k in ("photo_url", "thumb_url"))
        self.assertEqual(thumb, photo.rsplit(".", 1)[0] + "_t.jpg")
        self.assertEqual(self.files(), sorted([photo, thumb]))
        data = self.read(thumb)
        self.assertEqual(data[:3], b"\xff\xd8\xff")
        self.assertEqual(imaging.probe_dimensions(data), (360, 270))  # of a 480 x 360 photo
        self.assertLess(len(data), len(self.read(photo)))
        self.assertNotIn(b"Exif", data)
        # every list carries it; the big photo stays
        self.assertEqual(body["issue"]["thumb_url"], report["thumb_url"])
        listed = self.get("/api/issues")[1]["issues"][0]
        self.assertEqual((listed["photo_url"], listed["thumb_url"]), (report["photo_url"], report["thumb_url"]))
        near = self.get(f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}")[1]["issues"][0]
        self.assertEqual(near["thumb_url"], report["thumb_url"])
        self.assertEqual(self.rows("SELECT cover_thumb FROM issues")[0][0], thumb)
        # served like the photo: JPEG, short cache, never gzipped
        status, raw, res = self.raw("GET", report["thumb_url"], {"Accept-Encoding": "gzip"})
        self.assertEqual((status, raw), (200, data))
        self.assertEqual((res.getheader("Content-Type"), res.getheader("Cache-Control")),
                         ("image/jpeg", "public, max-age=300"))
        self.assertIsNone(res.getheader("Content-Encoding"))

    def test_a_small_photo_is_not_enlarged(self):
        cv2, np = imaging._cv2, imaging._np
        small = cv2.imencode(".png", np.full((150, 200, 3), 120, np.uint8))[1].tobytes()
        body = self.upload(headers=self.h, photo=base64.b64encode(small).decode())[1]
        thumb = body["issue"]["reports"][0]["thumb_url"].rsplit("/", 1)[1]
        self.assertEqual(imaging.probe_dimensions(self.read(thumb)), (200, 150))

    def test_hidden_and_deleted_with_its_photo(self):
        mod = self.moderator()
        first = self.upload(headers=self.h)[1]
        rid, issue = first["report_id"], first["issue_id"]
        urls = [first["issue"]["reports"][0][k] for k in ("photo_url", "thumb_url")]
        thumb = urls[1].rsplit("/", 1)[1]
        for url in urls:
            self.assertEqual(self.get(url)[0], 200)
        etag = self.get(urls[1])[2].getheader("ETag")
        self.assertEqual(self.post(f"/api/admin/reports/{rid}/hide", {}, mod)[0], 200)
        for url in urls:
            self.assertEqual(self.get(url)[0], 404, url)
            self.assertEqual(self.get(url, {"If-None-Match": etag})[0], 404, url)  # not a 304 either
        # the moderator page still sees both (its list uses the thumbnail)
        status, data, res = self.get(f"/api/admin/reports/{rid}/thumb", mod)
        self.assertEqual((status, data, res.getheader("Cache-Control")), (200, self.read(thumb), "private, no-store"))
        self.assertEqual(self.get(f"/api/admin/reports/{rid}/photo", mod)[1], self.read(urls[0].rsplit("/", 1)[1]))
        self.assertEqual(self.post(f"/api/admin/reports/{rid}/restore", {}, mod)[0], 200)
        self.assertEqual(self.get(urls[1])[0], 200)
        # deleted by its author (a second photo keeps the issue): both files go
        second = self.upload(headers=self.h, device="device-0002", issue_id=issue)[1]
        self.assertEqual(self.post(f"/api/reports/{rid}/delete", {}, self.h)[1], {"ok": True, "issue_deleted": False})
        for url in urls:
            self.assertEqual(self.get(url)[0], 404)
        self.assertEqual(len(self.files()), 2)  # the second photo and its thumbnail
        listed = self.get("/api/issues")[1]["issues"][0]
        self.assertEqual(listed["thumb_url"], second["issue"]["reports"][-1]["thumb_url"])  # the cover moved on
        # deleted by a moderator with the whole issue
        self.assertEqual(self.post(f"/api/admin/issues/{issue}/delete", {}, mod)[0], 200)
        self.assertEqual(self.files(), [])

    def test_older_photos_get_thumbnails_at_startup(self):
        a = self.demo("device-0001", photo=self.camera_photo(1))
        b = self.demo("device-0002", issue_id=a["issue_id"], photo=self.camera_photo(2))
        c = self.demo("device-0003", lat=UB[0] + 0.01, photo=self.camera_photo(3))
        before = self.get("/api/issues")[1]["issues"]
        self.assertTrue(all(i["thumb_url"] == i["photo_url"] for i in before))  # none yet: the photo serves
        # c's photo file is missing (a disk problem): no thumbnail, and it isn't tried again
        missing = self.rows("SELECT photo FROM reports WHERE id = ?", c["report_id"])[0][0]
        os.remove(os.path.join(server.UPLOAD_DIR, missing))
        with mock.patch.object(server, "make_thumb", wraps=server.make_thumb) as made, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            server.backfill_thumbnails_in_background().join(60)
        self.assertEqual(made.call_count, 2)
        self.assertIn("Made 2 thumbnail(s)", out.getvalue())
        thumbs = dict(self.rows("SELECT id, thumb FROM reports"))
        self.assertEqual(thumbs[c["report_id"]], "")
        for r in (a, b):
            photo = self.rows("SELECT photo FROM reports WHERE id = ?", r["report_id"])[0][0]
            self.assertEqual(thumbs[r["report_id"]], server.thumb_name(photo))
            self.assertEqual(imaging.probe_dimensions(self.read(thumbs[r["report_id"]])), (360, 270))
        listed = {i["id"]: i for i in self.get("/api/issues")[1]["issues"]}
        cover = self.rows("SELECT photo FROM reports WHERE id = ?", a["report_id"])[0][0]
        self.assertEqual((listed[a["issue_id"]]["photo_url"], listed[a["issue_id"]]["thumb_url"]),
                         (f"/uploads/{cover}", f"/uploads/{thumbs[a['report_id']]}"))  # the cover's
        self.assertEqual(listed[c["issue_id"]]["thumb_url"], listed[c["issue_id"]]["photo_url"])
        self.assertEqual([r["thumb_url"] for r in self.get(f"/api/issues/{a['issue_id']}")[1]["reports"]],
                         [f"/uploads/{thumbs[a['report_id']]}", f"/uploads/{thumbs[b['report_id']]}"])
        with server.db() as conn:
            self.assertEqual(server.backfill_summaries(conn), 0)  # the issue rows were kept in step
        self.assertEqual(server.backfill_thumbnails(), 0)  # nothing left, the missing one included

    def test_a_report_deleted_meanwhile_takes_its_new_thumbnail_along(self):
        r = self.demo(photo=self.camera_photo())
        real, made = server.make_thumb, []

        def make_then_delete(photo, data):
            made.append(real(photo, data))
            with server.DB_LOCK, server.db() as conn:  # a moderator deletes it right then
                _, files = server.admin_report_action(conn, r["report_id"], "delete")
            server.remove_files(*files)
            return made[-1]

        with mock.patch.object(server, "make_thumb", make_then_delete):
            self.assertEqual(server.backfill_thumbnails(), 0)
        self.assertTrue(made[0].endswith("_t.jpg"))
        self.assertEqual(self.files(), [])

    def test_no_thumbnail_when_the_photo_is_smaller(self):
        """The demo seed's placeholder PNGs (a few KB, flat colours) are smaller than a JPEG
        thumbnail would be: they stay their own thumbnail."""
        r = self.demo()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(server.backfill_thumbnails(), 0)
        self.assertEqual(self.rows("SELECT thumb FROM reports WHERE id = ?", r["report_id"])[0][0], "")
        self.assertEqual(len(self.files()), 1)
        listed = self.get("/api/issues")[1]["issues"][0]
        self.assertEqual(listed["thumb_url"], listed["photo_url"])
        self.assertEqual(server.backfill_thumbnails(), 0)  # decided once

    def test_a_failed_thumbnail_never_fails_the_upload(self):
        with mock.patch.object(imaging, "make_thumbnail", side_effect=RuntimeError("broken")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status, body, _ = self.upload(headers=self.h)
        self.assertEqual(status, 201, body)
        self.assertIn("WARNING: no thumbnail", err.getvalue())
        report = body["issue"]["reports"][0]
        self.assertEqual(report["thumb_url"], report["photo_url"])
        self.assertEqual(self.rows("SELECT thumb FROM reports")[0][0], "")  # not tried again
        self.assertEqual(server.backfill_thumbnails(), 0)

    def test_sweep_keeps_thumbnails_in_use(self):
        issue = self.upload(headers=self.h)[1]["issue_id"]
        kept = self.files()
        old = time.time() - 3600
        # fix photos and their thumbnails are in use too: waiting, approved, and reopened (kept for moderators)
        claims = {"pending": "a" * 32, "approved": "b" * 32, "reopened": "c" * 32}
        with server.db() as conn:
            for status, stem in claims.items():
                conn.execute("""INSERT INTO fix_claims (issue_id, photo, thumb, lat, lng, status, created_at)
                                VALUES (?, ?, ?, ?, ?, ?, 't')""",
                             (issue, stem + ".jpg", stem + "_t.jpg", UB[0], UB[1], status))
        claim_files = [stem + end for stem in claims.values() for end in (".jpg", "_t.jpg")]
        for name in ["0" * 32 + "_t.jpg", "1" * 32 + ".jpg", "notes.txt"] + claim_files:
            path = os.path.join(server.UPLOAD_DIR, name)
            with open(path, "wb") as f:
                f.write(b"x")
            os.utime(path, (old, old))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(server.sweep_uploads(), 2)
        self.assertEqual(self.files(), sorted(kept + claim_files + ["notes.txt"]))


# ---------------------------------------------------------------- gzip

class CompressionTests(SpeedCase):
    def test_accept_encoding(self):
        yes = ("gzip", "gzip, deflate, br", "br;q=1.0, gzip;q=0.8", "*", "x-gzip", "GZIP", "deflate, *;q=0.1")
        no = (None, "", "identity", "br", "gzip;q=0", "gzip;q=0.000", "*;q=0", "gzip;q=0, *", "gzip;q=bad")
        for header in yes:
            self.assertTrue(server.accepts_gzip(header), header)
        for header in no:
            self.assertFalse(server.accepts_gzip(header), header)

    def test_json_and_csv_are_gzipped_when_the_client_accepts_it(self):
        self.many_issues()
        for path, ctype in (("/api/issues?status=all", "application/json; charset=utf-8"),
                            ("/api/issues.csv?status=all", "text/csv; charset=utf-8")):
            status, plain, res = self.raw("GET", path)
            self.assertEqual((status, res.getheader("Content-Type")), (200, ctype), path)
            self.assertGreater(len(plain), server.GZIP_MIN, path)
            self.assertIsNone(res.getheader("Content-Encoding"), path)
            self.assertEqual(res.getheader("Vary"), "Accept-Encoding", path)
            status, packed, res = self.raw("GET", path, {"Accept-Encoding": "gzip, deflate, br"})
            self.assertEqual((status, res.getheader("Content-Encoding"), res.getheader("Vary")),
                             (200, "gzip", "Accept-Encoding"), path)
            self.assertEqual(int(res.getheader("Content-Length")), len(packed))
            self.assertEqual(gzip.decompress(packed), plain, path)
            self.assertLess(len(packed), len(plain) / 3, path)
            self.assertEqual(self.raw("GET", path, {"Accept-Encoding": "gzip;q=0"})[2].getheader("Content-Encoding"),
                             None, path)
        # HEAD: the same headers, no body
        status, body, res = self.raw("HEAD", "/api/issues?status=all", {"Accept-Encoding": "gzip"})
        packed = self.raw("GET", "/api/issues?status=all", {"Accept-Encoding": "gzip"})[1]
        self.assertEqual((status, body, res.getheader("Content-Encoding")), (200, b"", "gzip"))
        self.assertEqual(int(res.getheader("Content-Length")), len(packed))

    def test_what_is_never_gzipped(self):
        self.signup()
        self.many_issues(3)
        # small answers: not worth it
        status, body, res = self.raw("GET", "/api/issues/nearby?lat=47.0&lng=100.0", {"Accept-Encoding": "gzip"})
        self.assertEqual((json.loads(body), res.getheader("Content-Encoding"), res.getheader("Vary")),
                         ({"issues": []}, None, None))
        # photos are compressed already
        photo = self.get("/api/issues?status=all")[1]["issues"][0]["photo_url"]
        status, data, res = self.raw("GET", photo, {"Accept-Encoding": "gzip"})
        self.assertEqual((status, data[:4], res.getheader("Content-Encoding")), (200, b"\x89PNG", None))
        # the account API (tokens) never, whatever its size
        with mock.patch.object(server, "GZIP_MIN", 10):
            conn = http.client.HTTPConnection("127.0.0.1", self.http.port, timeout=60)
            conn.request("POST", "/api/auth/login", json.dumps({"identifier": "Bat", "password": test_auth.PW,
                                                                "client": "app"}),
                         {"Content-Type": "application/json", "Accept-Encoding": "gzip"})
            res = conn.getresponse()
            body = res.read()
            conn.close()
            self.assertEqual(res.status, 200)
            self.assertIsNone(res.getheader("Content-Encoding"))
            self.assertIn("token", json.loads(body))
            status, body, res = self.raw("GET", "/api/meta", {"Accept-Encoding": "gzip"})
            self.assertEqual(res.getheader("Content-Encoding"), "gzip")  # the public API does


# ---------------------------------------------------------------- the website's files

class StaticCacheTests(SpeedCase):
    """ETags and Cache-Control for web/ (on a stand-in folder, so the real pages don't matter)."""

    def setUp(self):
        super().setUp()
        self.web = tempfile.mkdtemp(dir=self.dir)
        patcher = mock.patch.object(server, "WEB_DIR", self.web)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.write("index.html", "<!doctype html><title>Zasya</title>" + "<p>Засъя</p>" * 200)
        self.write("app.js", "console.log('app');\n" * 200)
        self.write("fonts.css", "@font-face { font-family: Onest; src: url(fonts/onest-400.woff2); }")
        self.write("vendor/leaflet-1.9.4/leaflet.js", "/* Leaflet */ var L = {};\n" * 200)
        self.write("vendor/leaflet-1.9.4/images/marker-icon.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 2000)
        self.write("fonts/onest-cyrillic-400.woff2", b"wOF2" + b"\x01" * 3000)

    def write(self, rel, data, mtime=None):
        path = os.path.join(self.web, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def test_pages_scripts_and_styles_are_revalidated(self):
        for path, ctype in (("/", "text/html; charset=utf-8"), ("/app.js", "application/javascript; charset=utf-8"),
                            ("/fonts.css", "text/css; charset=utf-8")):
            status, body, res = self.raw("GET", path)
            etag = res.getheader("ETag")
            self.assertEqual((status, res.getheader("Content-Type"), res.getheader("Cache-Control")),
                             (200, ctype, "no-cache"), path)
            # size-mtime, and for a page the CSP's hash (a changed policy must reach cached pages)
            self.assertRegex(etag, r'^W/"[0-9a-f]+-[0-9a-f]+(-[0-9a-f]{8})?"$')
            self.assertEqual(etag.count("-"), 2 if path == "/" else 1)
            self.assertTrue(res.getheader("Last-Modified").endswith(" GMT"))
            status, body, res = self.raw("GET", path, {"If-None-Match": etag})
            self.assertEqual((status, body, res.getheader("ETag"), res.getheader("Cache-Control")),
                             (304, b"", etag, "no-cache"), path)
            self.assertEqual(self.raw("GET", path, {"If-None-Match": f'"other", {etag}'})[0], 304)
            self.assertEqual(self.raw("GET", path, {"If-None-Match": etag[2:]})[0], 304)  # weak comparison
            self.assertEqual(self.raw("GET", path, {"If-None-Match": '"other"'})[0], 200)
        # the HTML page keeps its security headers
        res = self.raw("GET", "/")[2]
        self.assertEqual(res.getheader("Content-Security-Policy"), server.csp())

    def test_if_modified_since(self):
        """Chromium revalidates an answer that came over HTTP/1.0 (as this server's do) only with
        If-Modified-Since: an ETag alone would mean the whole file every time."""
        past = time.time() - 3600
        self.write("app.js", "console.log('app');\n" * 200, mtime=past)
        self.write("index.html", "<!doctype html><title>Zasya</title>" + "<p>Засъя</p>" * 200, mtime=past)
        for path in ("/app.js", "/"):
            status, body, res = self.raw("GET", path)
            modified = res.getheader("Last-Modified")
            self.assertEqual(status, 200)
            status, body, res = self.raw("GET", path, {"If-Modified-Since": modified})
            self.assertEqual((status, body, res.getheader("Last-Modified")), (304, b"", modified), path)
            later = server.http_date(time.time() + 60)
            self.assertEqual(self.raw("GET", path, {"If-Modified-Since": later})[0], 304, path)
            earlier = server.http_date(past - 60)
            self.assertEqual(self.raw("GET", path, {"If-Modified-Since": earlier})[0], 200, path)
            self.assertEqual(self.raw("GET", path, {"If-Modified-Since": "yesterday"})[0], 200, path)
            # If-None-Match decides when both come (RFC 9110 13.1.3)
            self.assertEqual(self.raw("GET", path, {"If-Modified-Since": modified, "If-None-Match": '"other"'})[0],
                             200, path)
        # a page's 304 carries its security headers, as its 200 does
        res = self.raw("GET", "/", {"If-Modified-Since": server.http_date(time.time() + 60)})[2]
        self.assertEqual((res.status, res.getheader("Content-Security-Policy"), res.getheader("X-Frame-Options")),
                         (304, server.csp(), "DENY"))
        self.assertIsNone(self.raw("GET", "/app.js", {"If-Modified-Since": server.http_date(time.time() + 60)})[2]
                          .getheader("Content-Security-Policy"))

    def test_a_changed_csp_reaches_cached_pages(self):
        """The CSP lists the tile host. When ZASYA_TILE_URL changes (a restart), a browser or the
        app's map that has the page must not keep the old policy (tiles blocked: a blank map)."""
        self.write("index.html", "<!doctype html><title>Zasya</title>" + "<p>Засъя</p>" * 200,
                   mtime=time.time() - 3600)
        start = int(time.time())
        clock = server.ChangeClock()
        clock.now = lambda: start
        with mock.patch.object(server, "CHANGE_CLOCK", clock):
            res = self.raw("GET", "/")[2]
            etag, modified = res.getheader("ETag"), res.getheader("Last-Modified")
            self.assertEqual(modified, server.http_date(start))  # the policy is newer than the file
            self.assertIn("tile.openstreetmap.org", res.getheader("Content-Security-Policy"))
            self.assertEqual(self.raw("GET", "/", {"If-None-Match": etag})[0], 304)
            self.assertEqual(self.raw("GET", "/", {"If-Modified-Since": modified})[0], 304)
            clock.now = lambda: start + 100  # restarted later with another tile provider
            with mock.patch.dict(os.environ, {"ZASYA_TILE_URL": "https://tiles.example.com/{z}/{x}/{y}.png"}):
                for headers in ({"If-None-Match": etag}, {"If-Modified-Since": modified}):
                    status, body, res = self.raw("GET", "/", headers)
                    self.assertEqual(status, 200, headers)
                    self.assertIn("img-src 'self' data: blob: https://tiles.example.com;",
                                  res.getheader("Content-Security-Policy"))
                    self.assertNotEqual(res.getheader("ETag"), etag)
                self.assertEqual(self.raw("GET", "/", {"If-None-Match": res.getheader("ETag")})[0], 304)
        # scripts don't depend on the policy
        self.assertEqual(self.raw("GET", "/app.js", {"If-None-Match": self.raw("GET", "/app.js")[2]
                                                     .getheader("ETag")})[0], 304)

    def test_a_changed_file_is_sent_again(self):
        status, body, res = self.raw("GET", "/app.js", {"Accept-Encoding": "gzip"})
        etag = res.getheader("ETag")
        self.assertEqual(gzip.decompress(body), b"console.log('app');\n" * 200)
        self.write("app.js", "console.log('new version');\n" * 100, mtime=time.time() + 5)
        status, body, res = self.raw("GET", "/app.js", {"If-None-Match": etag, "Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertNotEqual(res.getheader("ETag"), etag)
        self.assertEqual(gzip.decompress(body), b"console.log('new version');\n" * 100)  # not the cached copy
        self.assertEqual(self.raw("GET", "/app.js")[1], b"console.log('new version');\n" * 100)

    def test_gzip_and_etag_together(self):
        plain = self.raw("GET", "/app.js")
        packed = self.raw("GET", "/app.js", {"Accept-Encoding": "gzip"})
        self.assertEqual(packed[2].getheader("Content-Encoding"), "gzip")
        self.assertEqual(packed[2].getheader("Vary"), "Accept-Encoding")
        self.assertEqual(gzip.decompress(packed[1]), plain[1])
        self.assertEqual(packed[2].getheader("ETag"), plain[2].getheader("ETag"))  # weak: same content
        status, body, res = self.raw("GET", "/app.js", {"If-None-Match": plain[2].getheader("ETag"),
                                                        "Accept-Encoding": "gzip"})
        self.assertEqual((status, body, res.getheader("Vary")), (304, b"", "Accept-Encoding"))
        self.assertEqual(self.raw("GET", "/fonts.css", {"Accept-Encoding": "gzip"})[2].getheader("Content-Encoding"),
                         None)  # under 1 KB

    def test_libraries_and_fonts_are_cached_for_a_year(self):
        for path, ctype, packed in (("/vendor/leaflet-1.9.4/leaflet.js", "application/javascript; charset=utf-8", True),
                                    ("/vendor/leaflet-1.9.4/images/marker-icon.png", "image/png", False),
                                    ("/fonts/onest-cyrillic-400.woff2", "font/woff2", False)):
            status, body, res = self.raw("GET", path, {"Accept-Encoding": "gzip"})
            self.assertEqual((status, res.getheader("Content-Type"), res.getheader("Cache-Control")),
                             (200, ctype, "public, max-age=31536000, immutable"), path)
            self.assertEqual(res.getheader("Content-Encoding"), "gzip" if packed else None, path)
            self.assertEqual(self.raw("GET", path, {"If-None-Match": res.getheader("ETag")})[0], 304, path)
        # only inside those folders: not a page that climbs out of one, nor fonts.css next to fonts/
        for path in ("/vendor/../index.html", "/vendor/leaflet-1.9.4/../../app.js", "/fonts.css"):
            status, _, res = self.raw("GET", path)
            self.assertEqual((status, res.getheader("Cache-Control")), (200, "no-cache"), path)
        for path in ("/vendor/../../server.py", "/fonts/%2e%2e/%2e%2e/server.py"):
            self.assertEqual(self.raw("GET", path)[0], 403, path)  # outside web/
        self.assertEqual(self.raw("GET", "/vendor/nothing.js")[0], 404)

    def test_the_real_libraries_and_fonts(self):
        """web/vendor and web/fonts as they are: every file there gets the year-long cache."""
        found = []
        for folder in ("vendor", "fonts"):
            for root, _, names in os.walk(os.path.join(test_auth.WEB_DIR, folder)):
                found += [os.path.relpath(os.path.join(root, n), test_auth.WEB_DIR).replace(os.sep, "/")
                          for n in names]
        if not found:
            self.skipTest("web/vendor and web/fonts are empty")
        with mock.patch.object(server, "WEB_DIR", test_auth.WEB_DIR):
            for rel in found:
                status, _, res = self.raw("HEAD", "/" + rel)
                self.assertEqual((status, res.getheader("Cache-Control")),
                                 (200, "public, max-age=31536000, immutable"), rel)
                if rel.endswith(".woff2"):
                    self.assertEqual(res.getheader("Content-Type"), "font/woff2")

    def test_photos_keep_a_short_cache(self):
        self.signup()
        mod = self.moderator()
        r = self.upload(headers=bearer(self.app_token()))[1]
        url = r["issue"]["reports"][0]["photo_url"]
        status, _, res = self.raw("GET", url)
        etag = res.getheader("ETag")
        self.assertEqual((status, res.getheader("Cache-Control")), (200, "public, max-age=300"))
        self.assertEqual(self.raw("GET", url, {"If-None-Match": etag})[0], 304)
        self.post(f"/api/admin/reports/{r['report_id']}/hide", {}, mod)
        self.assertEqual(self.raw("GET", url, {"If-None-Match": etag})[0], 404)  # hidden: gone, even for a copy


if __name__ == "__main__":
    unittest.main()
