"""Tests for photo moderation: database migration, the AI photo check (against a
local fake Messages API, using the real anthropic SDK), image processing and face
blurring, photo flags, upload rejections and the moderator API; fix photos ("it's
fixed") through the same photo pipeline, and the AI's comparison of a fix photo with
the earlier ones (ZASYA_AI_CHECK) with its guarded auto-approve (ZASYA_AI_FIX_AUTO).

Uploads come from signed-in accounts with a confirmed email (one per device name) and
the moderator API is used with a moderator's session; test_auth.py covers the accounts
themselves.

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -v

No network access and no API key are needed. All data goes to a temp directory;
the real database is only ever read (and copied) by the migration test.
"""

import base64
import contextlib
import http.client
import io
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

TMP = tempfile.mkdtemp(prefix="zasya-test-")
SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_DB = os.path.join(SERVER_DIR, "data", "zasya.db")

# Settings must be in place before server.py is imported (it reads them at import time).
os.environ["ZASYA_DATA"] = os.path.join(TMP, "data")
os.environ["ZASYA_CONFIG"] = os.path.join(TMP, "no-config.env")  # never load the real config.env
for _key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ZASYA_ADMIN_TOKEN",
             "ZASYA_AI_CHECK", "ZASYA_AI_MODEL", "ZASYA_FLAGS_TO_HIDE", "ZASYA_CLOSE_FACE_RATIO",
             "ZASYA_PUBLIC_URL", "ZASYA_COOKIE_SECURE", "ZASYA_TRUSTED_PROXIES", "ZASYA_SMTP_HOST",
             "ZASYA_SMTP_PORT", "ZASYA_SMTP_USER", "ZASYA_SMTP_PASSWORD", "ZASYA_SMTP_FROM", "ZASYA_SMTP_SECURITY",
             "ZASYA_CONTACT_EMAIL", "ZASYA_TILE_URL", "ZASYA_TILE_ATTRIBUTION", "ZASYA_RESEND_API_KEY",
             "ZASYA_RESEND_FROM", "ZASYA_CLIENT_IP_HEADER", "ZASYA_REQUIRE_VOLUME", "ZASYA_AI_FIX_AUTO"):
    os.environ.pop(_key, None)
sys.path.insert(0, SERVER_DIR)

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import auth  # noqa: E402
import config  # noqa: E402
import imaging  # noqa: E402
import mailer  # noqa: E402
import moderation  # noqa: E402
import seed  # noqa: E402
import server  # noqa: E402

ADMIN = "test-admin-token-0123456789"  # the retired shared moderator token: must not work any more
UB = (47.9185, 106.9170)  # a point in Ulaanbaatar

server.Handler.log_message = lambda *a: None  # keep test output readable
LOG = []
moderation.log = LOG.append
MAIL = []


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


# ---------------------------------------------------------------- fixtures

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def message(text, stop_reason="end_turn"):
    content = [] if text is None else [{"type": "text", "text": text}]
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5",
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 10}}


class FakeMessagesAPI:
    """Stands in for POST /v1/messages: records each request, returns a canned answer."""

    def __init__(self):
        self.requests = []
        self.status, self.body = 200, message('{"decision":"accept","reason":"ok","faces":[]}')
        self.headers = {}  # extra response headers, e.g. retry-after
        self.delay = 0     # seconds before answering (a hung API)
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append({"path": self.path, "headers": dict(self.headers.items()),
                                      "body": json.loads(raw)})
                time.sleep(fake.delay)
                out = json.dumps(fake.body).encode()
                try:
                    self.send_response(fake.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.send_header("request-id", f"req_test_{len(fake.requests)}")
                    for k, v in fake.headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:  # the client gave up waiting
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def verdict(self, decision, reason, faces=()):
        self.status, self.headers = 200, {}
        self.body = message(json.dumps({"decision": decision, "reason": reason, "faces": list(faces)}))

    def reply(self, status, body, headers=None):
        self.status, self.body, self.headers = status, body, headers or {}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestServer:
    """server.Handler on an ephemeral port. Data paths are switched per test."""

    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        ctype = res.getheader("Content-Type") or ""
        payload = json.loads(raw) if ctype.startswith("application/json") and raw else raw
        return res.status, payload, res

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def use_data_dir(path):
    server.DATA_DIR = path
    server.UPLOAD_DIR = os.path.join(path, "uploads")
    server.DB_PATH = os.path.join(path, "zasya.db")
    server.init_db()


def textured(h, w, seed_=1):
    """Detailed but smooth-ish picture (upscaled noise): high local variance, survives JPEG."""
    rng = np.random.default_rng(seed_)
    small = rng.integers(0, 256, (h // 4 + 1, w // 4 + 1, 3), dtype=np.uint8)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)


def exif_app1(orientation=1):
    """An APP1 Exif segment with a camera make and GPS coordinates (little-endian TIFF)."""
    make = b"ZasyaTestCam\x00"
    ifd0 = 8
    make_at = ifd0 + 2 + 3 * 12 + 4                     # after 3 entries + next-IFD pointer
    gps_at = make_at + len(make) + 1                     # word-aligned
    rat_at = gps_at + 2 + 2 * 12 + 4
    tiff = b"II*\x00" + struct.pack("<I", ifd0)
    tiff += struct.pack("<H", 3)
    tiff += struct.pack("<HHII", 0x010F, 2, len(make), make_at)       # Make
    tiff += struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0)      # Orientation
    tiff += struct.pack("<HHII", 0x8825, 4, 1, gps_at)                # GPSInfo IFD pointer
    tiff += struct.pack("<I", 0)
    tiff += make + b"\x00"
    tiff += struct.pack("<H", 2)
    tiff += struct.pack("<HHI4s", 0x0001, 2, 2, b"N\x00\x00\x00")    # GPSLatitudeRef
    tiff += struct.pack("<HHII", 0x0002, 5, 3, rat_at)                # GPSLatitude
    tiff += struct.pack("<I", 0)
    tiff += struct.pack("<6I", 47, 1, 55, 1, 1234, 100)
    body = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def jpeg(img, exif=None, quality=92):
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    data = buf.tobytes()
    return data[:2] + exif + data[2:] if exif else data


def png(img):
    return cv2.imencode(".png", img)[1].tobytes()


def fake_jpeg_header(w, h):
    """Just SOI + JFIF + a frame header claiming w x h: a decompression bomb's calling card."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


class FractionDetector:
    """Stand-in for YuNet that 'finds' faces given as fractions of the picture it is shown
    ((fx, fy, fw, fh, score)), so every detection pass agrees on where they are."""

    def __init__(self, faces):
        self.faces = faces

    def setInputSize(self, size):
        self.size = size

    def detect(self, img):
        w, h = self.size
        rows = [[fx * w, fy * h, fw * w, fh * h] + [0] * 10 + [score] for fx, fy, fw, fh, score in self.faces]
        return 1, (np.array(rows, np.float32) if rows else None)


def report_body(photo_bytes, device="device-0001", lat=UB[0], lng=UB[1], **extra):
    return {"photo": base64.b64encode(photo_bytes).decode(), "lat": lat, "lng": lng, "accuracy": 5,
            "description": "Том нүх", "tags": ["pothole"], "device_id": device, **extra}


def make_account(name, role="user", verified=True, db_path=None, kind="app"):
    """An account with a confirmed email that agreed to the terms (as at sign-up), created straight
    in the database (no email round trip, no slow password hash: it never signs in with a
    password). Returns an app token, or for kind="web" (a website sign-in; for a moderator it has
    scope 'moderator', the only session with moderator powers) the cookie's token and the CSRF token."""
    conn = sqlite3.connect(db_path or server.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            user_id = auth.create_user(conn, name, f"{name}@example.mn", "unusable", role=role, verified=verified,
                                       terms_accepted=True)
            token, csrf, _ = auth.create_session(conn, user_id, kind)
    finally:
        conn.close()
    return (token, csrf) if kind == "web" else token


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def fix_body(photo_bytes, device="fixer-phone-01", lat=UB[0], lng=UB[1], **extra):
    """POST /api/issues/{id}/fix: a photo taken at (lat, lng)."""
    return {"photo": base64.b64encode(photo_bytes).decode(), "lat": lat, "lng": lng, "accuracy": 6, "device_id": device,
            **extra}


# ---------------------------------------------------------------- base class

class ServerCase(unittest.TestCase):
    http = None
    fake = None

    @classmethod
    def setUpClass(cls):
        cls.http = TestServer()
        cls.fake = FakeMessagesAPI()

    @classmethod
    def tearDownClass(cls):
        cls.http.close()
        cls.fake.close()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        use_data_dir(self.dir)
        for limit in server.RATE_LIMITS:
            limit.hits.clear()
        # The test client plays a reverse proxy: X-Forwarded-For stands for other client networks.
        server.TRUSTED_PROXIES = server.parse_networks("127.0.0.1")
        self.fake.requests.clear()
        self.fake.verdict("accept", "ok")
        LOG.clear()
        moderation.set_client(None)
        patcher = mock.patch.object(mailer, "deliver", lambda to, subject, body: MAIL.append((to, subject, body)))
        patcher.start()  # never send or print email
        self.addCleanup(patcher.stop)
        self.tokens = {}         # device name -> the signed-in account that uses that phone
        self.admin_token = None
        self.addCleanup(self.reset_env)

    def reset_env(self):
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ZASYA_AI_CHECK", "ZASYA_AI_FIX_AUTO"):
            os.environ.pop(key, None)
        moderation.set_client(None)
        server.TRUSTED_PROXIES = []

    def enable_ai(self, base_url=None):
        """Point the real SDK client (built lazily by moderation.py) at the fake API."""
        os.environ["ANTHROPIC_API_KEY"] = "test"
        os.environ["ANTHROPIC_BASE_URL"] = base_url or self.fake.url
        os.environ["ZASYA_AI_CHECK"] = "on"
        moderation.set_client(None)

    def enable_admin(self):
        """Sign in a moderator account on the moderator page for self.admin()."""
        if self.admin_token is None:
            self.admin_token = make_account("moderator-one", role="moderator", kind="web")

    def admin_headers(self):
        cookie, csrf = self.admin_token
        return {"Cookie": f"zasya_session={cookie}", "X-CSRF-Token": csrf}

    def admin(self, method, path, token=None, **kw):
        """A moderator-page request, or one with the bearer `token` instead."""
        return self.http.request(method, path, headers=bearer(token) if token else self.admin_headers(), **kw)

    def token_for(self, device):
        """Each device name stands for a different person with an account of their own."""
        if device not in self.tokens:
            self.tokens[device] = make_account(f"reporter{len(self.tokens) + 1}")
        return self.tokens[device]

    def upload(self, photo_bytes, **kw):
        headers = kw.pop("headers", None) or {}
        token = kw.pop("token", None) or self.token_for(kw.get("device", "device-0001"))
        return self.http.request("POST", "/api/reports", report_body(photo_bytes, **kw), {**bearer(token), **headers})

    def uploads(self):
        return sorted(os.listdir(server.UPLOAD_DIR))

    def stored(self, status_body):
        """Bytes of the photo stored for the report just created."""
        url = status_body["issue"]["reports"][-1]["photo_url"]
        with open(os.path.join(server.UPLOAD_DIR, url.rsplit("/", 1)[1]), "rb") as f:
            return f.read()

    def rows(self, sql, *args):
        with server.db() as conn:
            return conn.execute(sql, args).fetchall()


# ---------------------------------------------------------------- config

class ConfigTests(unittest.TestCase):
    def test_parse(self):
        text = "\n".join([
            "# comment", "", "ANTHROPIC_API_KEY=sk-test", "export ZASYA_AI_CHECK = off",
            "ZASYA_ADMIN_TOKEN=\"quoted value # not a comment\"", "ZASYA_AI_MODEL=claude-opus-5  # trailing",
            "not a setting",
        ])
        self.assertEqual(config.parse(text), {
            "ANTHROPIC_API_KEY": "sk-test", "ZASYA_AI_CHECK": "off",
            "ZASYA_ADMIN_TOKEN": "quoted value # not a comment", "ZASYA_AI_MODEL": "claude-opus-5"})

    def test_load_keeps_existing_environment(self):
        path = os.path.join(TMP, "cfg.env")
        with open(path, "w", encoding="utf-8-sig") as f:  # with a BOM, like Notepad writes
            f.write("ZASYA_TEST_A=from-file\nZASYA_TEST_B=from-file\n")
        os.environ["ZASYA_TEST_A"] = "from-env"
        try:
            self.assertEqual(config.load(path), ["ZASYA_TEST_B"])
            self.assertEqual(os.environ["ZASYA_TEST_A"], "from-env")
            self.assertEqual(os.environ["ZASYA_TEST_B"], "from-file")
        finally:
            os.environ.pop("ZASYA_TEST_A", None)
            os.environ.pop("ZASYA_TEST_B", None)
        self.assertEqual(config.load(os.path.join(TMP, "missing.env")), [])

    def test_switch_and_integer(self):
        with mock.patch.dict(os.environ, {"X_SW": "OFF", "X_INT": "7", "X_BAD": "lots"}):
            self.assertFalse(config.switch("X_SW"))
            self.assertTrue(config.switch("X_MISSING", True))
            self.assertEqual(config.integer("X_INT", 3), 7)
            self.assertEqual(config.integer("X_BAD", 3), 3)


# ---------------------------------------------------------------- migration

@unittest.skipUnless(os.path.isfile(REAL_DB), "no existing database to migrate")
class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        # Copy only: the real database is never opened by this test.
        shutil.copy2(REAL_DB, os.path.join(self.dir, "zasya.db"))
        if os.path.exists(REAL_DB + "-wal"):
            shutil.copy2(REAL_DB + "-wal", os.path.join(self.dir, "zasya.db-wal"))
        self.path = os.path.join(self.dir, "zasya.db")

    def snapshot(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        issues = {r["id"]: (r["report_count"], r["like_count"], r["fixed_votes"], r["status"], r["is_demo"])
                  for r in conn.execute("SELECT * FROM issues")}
        tags = {}
        for r in conn.execute("SELECT issue_id, tag FROM issue_tags ORDER BY tag"):
            tags.setdefault(r["issue_id"], []).append(r["tag"])
        reports = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        conn.close()
        return issues, tags, reports

    def test_migrates_old_database(self):
        before_issues, before_tags, before_reports = self.snapshot()
        # retired tags ('flooding', 'stray-dogs') become 'other'; counts and statuses stay
        before_tags = {i: sorted(server.retire(tags)) for i, tags in before_tags.items()}
        conn = sqlite3.connect(self.path)
        old_columns = {r[1] for r in conn.execute("PRAGMA table_info(reports)")}
        conn.close()
        use_data_dir(self.dir)
        server.init_db()  # second run must be a no-op

        with server.db() as conn:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(reports)")}
            self.assertTrue({"tags", "hidden", "hidden_reason", "moderation", "faces_blurred", "reviewed",
                             "user_id"} <= cols)
            self.assertIn("hidden", {r["name"] for r in conn.execute("PRAGMA table_info(issues)")})
            self.assertIn("user_id", {r["name"] for r in conn.execute("PRAGMA table_info(rejections)")})
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"photo_flags", "rejections", "users", "sessions", "auth_tokens", "login_failures",
                             "likes", "account_likes", "fixed_votes", "fix_claims", "issue_flags"} <= tables)
            self.assertIn("fix_pending", {r["name"] for r in conn.execute("PRAGMA table_info(issues)")})
            self.assertIn("scope", {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")})
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sessions WHERE scope IS NULL").fetchone()[0], 0)
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertTrue({"idx_reports_photo", "idx_reports_user", "idx_sessions_user", "idx_auth_tokens_user"} <= indexes)
            if "user_id" not in old_columns:  # reports from before accounts belong to nobody
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM reports WHERE user_id IS NOT NULL").fetchone()[0], 0)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

            # Every old report received its issue's tags.
            if "tags" not in old_columns:
                for r in conn.execute("SELECT issue_id, tags FROM reports"):
                    self.assertEqual(sorted(server.tag_list(r["tags"])), before_tags.get(r["issue_id"], []))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM issue_tags WHERE tag IN ('flooding', 'stray-dogs')")
                             .fetchone()[0], 0)
            # every real issue the old votes closed waits for a moderator as a 'votes' claim
            fixed_real = {i for i, v in before_issues.items() if v[3] == "fixed" and not v[4]}
            self.assertEqual({r[0] for r in conn.execute("SELECT issue_id FROM fix_claims WHERE reviewed_by = 'votes'")},
                             fixed_real)

            after = {r["id"]: (r["report_count"], r["like_count"], r["fixed_votes"], r["status"], r["is_demo"])
                     for r in conn.execute("SELECT * FROM issues")}
            self.assertEqual(after, before_issues)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0], before_reports)
            hidden = {r[0] for r in conn.execute("SELECT id FROM issues WHERE hidden = 1")}
            if "hidden" not in old_columns:  # a database from before moderation hides nothing
                self.assertEqual(hidden, set())
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM reports WHERE hidden = 1").fetchone()[0], 0)

            # Recomputing from per-report tags and visible reports reproduces the same data.
            for issue_id in before_issues:
                server.refresh_counts(conn, issue_id)
            again = {r["id"]: (r["report_count"], r["like_count"], r["fixed_votes"], r["status"], r["is_demo"])
                     for r in conn.execute("SELECT * FROM issues")}
            self.assertEqual(again, before_issues)
            tags = {}
            for r in conn.execute("SELECT issue_id, tag FROM issue_tags ORDER BY tag"):
                tags.setdefault(r["issue_id"], []).append(r["tag"])
            self.assertEqual(tags, before_tags)

            listed = {i["id"] for i in server.query_issues(conn, {"status": ["all"]})}
            self.assertEqual(listed, set(before_issues) - hidden)
            demo = {i for i, v in before_issues.items() if v[4]}
            self.assertTrue(demo - hidden <= listed)
            open_count = sum(1 for i, v in before_issues.items() if v[3] == "open" and i not in hidden)
            self.assertEqual(len(server.query_issues(conn, {})), open_count)
            visible = conn.execute("SELECT COUNT(*) FROM reports WHERE hidden = 0").fetchone()[0]
            self.assertEqual(server.meta(conn)["stats"]["reports"], visible)


# ---------------------------------------------------------------- imaging

class ImagingTests(unittest.TestCase):
    def test_memory_goes_back_after_a_photo(self):
        """OpenCV works on one thread per photo, and every photo (refused ones too) ends with
        trim_memory(), which is safe where there is no glibc (here: a no-op or a real trim)."""
        self.assertTrue(imaging.available())
        self.assertEqual(cv2.getNumThreads(), 1)
        imaging.trim_memory()
        imaging.trim_memory()
        with mock.patch.object(imaging, "trim_memory") as trim, \
                mock.patch.object(moderation, "enabled", return_value=False):
            data, ext, verdict, faces = server.process_photo(jpeg(textured(600, 800)), "jpg")
            self.assertEqual((ext, verdict.moderation), ("jpg", "skipped"))
            with self.assertRaises(server.ApiError):
                server.process_photo(b"not a photo", "jpg")
        self.assertEqual(trim.call_count, 2)

    def test_probe_jpeg_png_webp(self):
        img = textured(300, 500)
        self.assertEqual(imaging.probe_dimensions(jpeg(img)), (500, 300))
        self.assertEqual(imaging.probe_dimensions(jpeg(img, exif_app1())), (500, 300))  # skips APP1
        self.assertEqual(imaging.probe_dimensions(png(img)), (500, 300))
        lossy = cv2.imencode(".webp", img, [cv2.IMWRITE_WEBP_QUALITY, 80])[1].tobytes()
        lossless = cv2.imencode(".webp", img, [cv2.IMWRITE_WEBP_QUALITY, 101])[1].tobytes()
        self.assertEqual(lossy[12:16], b"VP8 ")
        self.assertEqual(lossless[12:16], b"VP8L")
        self.assertEqual(imaging.probe_dimensions(lossy), (500, 300))
        self.assertEqual(imaging.probe_dimensions(lossless), (500, 300))
        vp8x = b"RIFF" + struct.pack("<I", 22) + b"WEBPVP8X" + struct.pack("<I", 10) + b"\x00" * 4 \
            + (20000 - 1).to_bytes(3, "little") + (15000 - 1).to_bytes(3, "little")
        self.assertEqual(imaging.probe_dimensions(vp8x), (20000, 15000))
        self.assertEqual(imaging.probe_dimensions(fake_jpeg_header(30000, 30000)), (30000, 30000))

    def test_probe_rejects_garbage(self):
        for raw in (b"\xff\xd8\xff", b"\xff\xd8\xff\xe0\x00", b"\xff\xd8\xff\xda\x00\x02",
                    b"\x89PNG\r\n\x1a\n" + b"\x00" * 30, b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 20,
                    b"GIF89a"):
            self.assertIsNone(imaging.probe_dimensions(raw), raw)

    def test_too_large(self):
        self.assertTrue(imaging.too_large(30000, 30000))
        self.assertTrue(imaging.too_large(12001, 10))
        self.assertTrue(imaging.too_large(8000, 6000))       # 48 MP
        self.assertFalse(imaging.too_large(8000, 5000))      # exactly 40 MP
        self.assertFalse(imaging.too_large(4032, 3024))

    def test_shrink_never_upscales(self):
        self.assertEqual(imaging.shrink(textured(1800, 2400)).shape[:2], (1200, 1600))
        self.assertEqual(imaging.shrink(textured(3000, 1200)).shape[:2], (1600, 640))
        self.assertEqual(imaging.shrink(textured(480, 640)).shape[:2], (480, 640))

    def test_blur_regions(self):
        img = textured(400, 600)
        out = imaging.blur_regions(img, [(200, 100, 100, 120)])
        inside = (slice(100, 220), slice(200, 300))
        self.assertLess(out[inside].var(), img[inside].var() * 0.1)
        # grown by 30 % per side: x 170..330, y 64..256; everything outside is untouched
        self.assertTrue(np.array_equal(out[:60], img[:60]))
        self.assertTrue(np.array_equal(out[:, 335:], img[:, 335:]))
        self.assertTrue(np.array_equal(out[260:], img[260:]))
        self.assertTrue(np.array_equal(imaging.blur_regions(img, []), img))

    def test_face_detector_loads_and_ignores_texture(self):
        on, detector_on, why = imaging.status()
        self.assertTrue(on)
        self.assertTrue(detector_on, why)
        self.assertEqual(imaging.detect_faces(textured(600, 800)), [])

    def test_boxes(self):
        self.assertEqual(imaging.clamp_boxes([(-10, -10, 30, 30), (90, 90, 50, 50), (200, 5, 5, 5)], 100, 100),
                         [(0, 0, 20, 20), (90, 90, 10, 10)])
        self.assertEqual(imaging.count_faces([(0, 0, 100, 100)], [(10, 10, 90, 90), (300, 300, 50, 50)]), 2)
        self.assertEqual(imaging.count_faces([], [(1, 1, 5, 5)]), 1)
        self.assertEqual(imaging.merge_boxes([(10, 10, 100, 100), (300, 0, 20, 20), (5, 12, 104, 96)]),
                         [(5, 10, 105, 100), (300, 0, 20, 20)])

    def test_faces_of_every_size_are_found(self):
        """YuNet only sees faces of about 10-300 px at its input size. A stand-in detector with
        that limit shows that the extra passes find a face filling the frame and a tiny one."""

        class SizeLimitedDetector:
            def setInputSize(self, size):
                self.size = size

            def detect(self, img):
                assert (img.shape[1], img.shape[0]) == self.size
                mask = (img[:, :, 1] > 200) & (img[:, :, 0] < 60) & (img[:, :, 2] < 60)  # pure green = a face
                found = []
                for x0, x1 in ((0, img.shape[1] // 2), (img.shape[1] // 2, img.shape[1])):  # one face per half
                    ys, xs = np.nonzero(mask[:, x0:x1])
                    if len(xs):
                        box = [x0 + xs.min(), ys.min(), xs.max() - xs.min() + 1, ys.max() - ys.min() + 1]
                        if 10 <= max(box[2:]) <= 300:
                            found.append(box + [0] * 11)
                return 1, (np.array(found, np.float32) if found else None)

        big = np.full((1200, 1600, 3), 90, np.uint8)
        big[150:1050, 100:700] = (0, 255, 0)        # a selfie: 600x900 px
        detail = cv2.resize(big, (3200, 2400), interpolation=cv2.INTER_NEAREST)
        detail[1200:1216, 2400:2416] = (0, 255, 0)  # 16 px in the full-resolution photo, 8 px stored
        img = imaging.shrink(detail)
        with mock.patch.object(imaging, "_get_detector", return_value=SizeLimitedDetector()):
            self.assertEqual(imaging.detect_faces(img), [(100, 150, 600, 900)])  # found in a smaller copy
            boxes = imaging.detect_faces(img, detail)
        self.assertEqual(len(boxes), 2)  # the small face sits in two overlapping tiles: merged into one
        self.assertEqual(boxes[0], (100, 150, 600, 900))
        x, y, w, h = boxes[1]
        self.assertTrue(abs(x - 1200) <= 2 and abs(y - 600) <= 2 and 6 <= w <= 10 and 6 <= h <= 10, boxes[1])
        self.assertEqual(imaging._tile_starts(3100, 1600), [0, 1500])
        self.assertEqual(imaging._tile_starts(2325, 1200), [0, 1125])
        self.assertEqual(imaging._tile_starts(1000, 1600), [0])

    def test_the_apps_2400_px_upload_gets_the_small_face_pass(self):
        """The app sends 2400 px (mobile/src/photo.js UPLOAD_MAX_EDGE), 1.5 x the stored 1600 px:
        just enough for the tiled pass, where a face 8 px tall in the stored photo is 12 px, above
        YuNet's ~10 px floor. A 1600 px upload has no such pass, so that face would be missed."""
        app_edge = 2400
        self.assertEqual(app_edge, imaging.MAX_EDGE * imaging.DETAIL_MIN_RATIO)
        with open(os.path.join(SERVER_DIR, "..", "mobile", "src", "photo.js"), encoding="utf-8") as f:
            self.assertIn(f"export const UPLOAD_MAX_EDGE = {app_edge};", f.read())

        class SizeLimitedDetector:  # finds pure-green squares of 10-300 px, like YuNet's range
            def setInputSize(self, size):
                self.size = size

            def detect(self, img):
                mask = (img[:, :, 1] > 200) & (img[:, :, 0] < 60) & (img[:, :, 2] < 60)
                ys, xs = np.nonzero(mask)
                if not len(xs) or not 10 <= max(np.ptp(xs) + 1, np.ptp(ys) + 1) <= 300:
                    return 1, None
                return 1, np.array([[xs.min(), ys.min(), np.ptp(xs) + 1, np.ptp(ys) + 1] + [0] * 10 + [0.9]], np.float32)

        for portrait in (False, True):
            upload = np.full((1800, 2400, 3), 90, np.uint8)
            upload[900:912, 1500:1512] = (0, 255, 0)  # 12 px here, 8 px in the stored photo
            if portrait:
                upload = np.ascontiguousarray(np.rot90(upload))
            img = imaging.shrink(upload)
            self.assertEqual(max(img.shape[:2]), 1600)
            with mock.patch.object(imaging, "_get_detector", return_value=SizeLimitedDetector()):
                self.assertEqual(imaging.detect_faces(img, img), [])  # what a 1600 px upload gets
                (box,) = imaging.detect_faces(img, upload)
            self.assertTrue(6 <= box[2] <= 10 and 6 <= box[3] <= 10, box)

    def test_close_faces_needs_a_big_confident_face(self):
        img = textured(900, 1200)  # shorter side 900 px: the 8 % limit is 72 px
        cases = [
            ([(0.40, 0.20, 0.15, 0.20, 0.95)], 1),   # 180 px, confident: someone posing
            ([(0.40, 0.20, 0.15, 0.20, 0.70)], 0),   # as big, but not sure it's a face
            ([(0.10, 0.10, 0.03, 0.04, 0.95)], 0),   # 36 px: a passer-by
            ([(0.10, 0.10, 0.03, 0.04, 0.95), (0.6, 0.3, 0.2, 0.25, 0.9)], 1),
            ([], 0),
        ]
        for faces, expected in cases:
            with mock.patch.object(imaging, "_get_detector", return_value=FractionDetector(faces)):
                self.assertEqual(len(imaging.close_faces(img, 0.08)), expected, faces)
        with mock.patch.object(imaging, "_get_detector", return_value=FractionDetector(cases[0][0])):
            self.assertEqual(imaging.close_faces(img, 0), [])       # rule turned off
            self.assertEqual(len(imaging.close_faces(img, 0.25)), 0)  # 180 px < 25 % of 900
        with mock.patch.object(imaging, "_get_detector", return_value=None):
            self.assertEqual(imaging.close_faces(img, 0.08), [])    # no detector: never refuses

    def test_model_file_is_checked(self):
        self.addCleanup(setattr, imaging, "_detector_error", imaging._detector_error)
        self.addCleanup(setattr, imaging, "_detector", imaging._detector)
        imaging._detector, imaging._detector_error = None, None
        with mock.patch.object(imaging, "FACE_MODEL_SHA256", "0" * 64):
            self.assertIsNone(imaging._get_detector())
        self.assertIn("SHA-256", imaging._detector_error)

    def test_big_jpeg_decoded_reduced_and_upright(self):
        img = np.full((3400, 7000, 3), 120, np.uint8)
        cv2.rectangle(img, (0, 0), (700, 340), (0, 0, 255), -1)  # a red corner, to check the rotation
        raw = jpeg(img, exif_app1(orientation=6), quality=70)
        out = imaging.decode(raw, imaging.probe_dimensions(raw))
        self.assertEqual(out.shape[:2], (3500, 1700))  # half size, still >= DETAIL_EDGE, turned to portrait
        self.assertGreater(out[20, 1680, 2], 200)       # orientation 6: the top-left corner is now top-right
        self.assertEqual(imaging.decode(jpeg(textured(300, 400)), (400, 300)).shape[:2], (300, 400))

    def test_strip_metadata(self):
        img = textured(120, 160)
        with_exif = jpeg(img, exif_app1())
        bare = imaging.strip_metadata(with_exif + jpeg(img, exif_app1()))  # + an appended "second image"
        self.assertNotIn(b"Exif", bare)
        self.assertNotIn(b"ZasyaTestCam", bare)
        self.assertEqual(bare[-2:], b"\xff\xd9")
        self.assertTrue(np.array_equal(cv2.imdecode(np.frombuffer(bare, np.uint8), cv2.IMREAD_COLOR),
                                       cv2.imdecode(np.frombuffer(with_exif, np.uint8), cv2.IMREAD_COLOR)))
        # PNG: text chunks go, pixels stay
        plain = png(img)
        text = b"Comment\x00GPS 47.9 106.9"
        chunk = struct.pack(">I", len(text)) + b"tEXt" + text + struct.pack(">I", zlib.crc32(b"tEXt" + text))
        tagged = plain[:33] + chunk + plain[33:]  # after IHDR
        bare = imaging.strip_metadata(tagged)
        self.assertNotIn(b"GPS 47.9", bare)
        self.assertEqual(bare, plain)
        # WebP (extended format): EXIF and XMP chunks go, and so do their flags
        lossy = cv2.imencode(".webp", img, [cv2.IMWRITE_WEBP_QUALITY, 80])[1].tobytes()
        vp8 = lossy[12:]
        exif = b"EXIF" + struct.pack("<I", 9) + b"GPS-47.9N\x00"
        vp8x = b"VP8X" + struct.pack("<I", 10) + bytes([0x08]) + b"\x00" * 3 \
            + (160 - 1).to_bytes(3, "little") + (120 - 1).to_bytes(3, "little")
        body = b"WEBP" + vp8x + vp8 + exif
        webp = b"RIFF" + struct.pack("<I", len(body)) + body
        self.assertIsNotNone(cv2.imdecode(np.frombuffer(webp, np.uint8), cv2.IMREAD_COLOR))
        bare = imaging.strip_metadata(webp)
        self.assertNotIn(b"GPS-47.9N", bare)
        self.assertEqual(bare[20] & 0x08, 0)
        self.assertEqual(struct.unpack("<I", bare[4:8])[0], len(bare) - 8)
        self.assertEqual(cv2.imdecode(np.frombuffer(bare, np.uint8), cv2.IMREAD_COLOR).shape, (120, 160, 3))
        for broken in (b"\xff\xd8\xff\xe1\x00", b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR", b"GIF89a"):
            self.assertIsNone(imaging.strip_metadata(broken))


# ---------------------------------------------------------------- AI check (unit)

class CheckPhotoTests(unittest.TestCase):
    """moderation.check_photo against the fake API, without the HTTP server."""

    @classmethod
    def setUpClass(cls):
        cls.fake = FakeMessagesAPI()

    @classmethod
    def tearDownClass(cls):
        cls.fake.close()

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test", "ANTHROPIC_BASE_URL": self.fake.url,
                                                "ZASYA_AI_CHECK": "on"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(moderation.set_client, None)
        moderation.set_client(None)
        self.fake.requests.clear()
        LOG.clear()
        self.photo = jpeg(textured(300, 400))

    def check(self):
        return moderation.check_photo(self.photo, 400, 300)

    def test_disabled_without_key_or_when_switched_off(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertEqual(self.check().moderation, "skipped")
            self.assertIn("ANTHROPIC_API_KEY", moderation.status()[1])
        with mock.patch.dict(os.environ, {"ZASYA_AI_CHECK": "off"}):
            self.assertEqual(self.check().moderation, "skipped")
        with mock.patch.dict(os.environ):
            del os.environ["ZASYA_AI_CHECK"]  # a key alone never turns on the paid check
            self.assertEqual(self.check().moderation, "skipped")
            self.assertIn("paid per use", moderation.status()[1])
        self.assertEqual(self.fake.requests, [])

    def test_request_shape(self):
        self.fake.verdict("accept", "ok", [{"x": 10, "y": 20, "w": 30, "h": 40}])
        v = self.check()
        self.assertEqual((v.moderation, v.reason, v.faces), ("approved", "ok", [(10, 20, 30, 40)]))
        self.assertEqual(v.request_id, "req_test_1")
        (req,) = self.fake.requests
        body, headers = req["body"], {k.lower(): v for k, v in req["headers"].items()}
        self.assertTrue(req["path"].startswith("/v1/messages"))
        self.assertIn("server-side-fallback-2026-07-01", headers["anthropic-beta"])
        self.assertEqual(headers["x-api-key"], "test")
        self.assertEqual(body["model"], "claude-opus-5")
        self.assertEqual(body["fallbacks"], "default")
        self.assertEqual(body["max_tokens"], 4000)
        self.assertEqual(body["thinking"], {"type": "adaptive"})
        self.assertEqual(body["output_config"]["effort"], "low")
        fmt = body["output_config"]["format"]
        self.assertEqual(fmt["type"], "json_schema")
        self.assertEqual(set(fmt["schema"]["properties"]), {"decision", "reason", "faces"})
        self.assertEqual(body["system"], moderation.SYSTEM_PROMPT)
        self.assertNotIn("output_format", body)
        image, text = body["messages"][0]["content"]
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["source"]["media_type"], "image/jpeg")
        self.assertEqual(base64.b64decode(image["source"]["data"]), self.photo)
        self.assertIn("400x300", text["text"])

    def test_model_setting(self):
        with mock.patch.dict(os.environ, {"ZASYA_AI_MODEL": "claude-opus-5-test"}):
            self.check()
        self.assertEqual(self.fake.requests[0]["body"]["model"], "claude-opus-5-test")

    def test_reject_reasons(self):
        for reason in moderation.REJECT_REASONS:
            self.fake.verdict("reject", reason)
            v = self.check()
            self.assertEqual((v.moderation, v.reason), ("rejected", reason))

    def test_refusal_is_inappropriate(self):
        self.fake.reply(200, message(None, stop_reason="refusal"))
        v = self.check()
        self.assertEqual((v.moderation, v.reason), ("rejected", "inappropriate"))

    def test_refusal_with_text_is_inappropriate(self):
        # A refusal may come with prose or a cut-off answer: neither is a verdict, and the SDK
        # would fail to parse them. The stop reason decides first.
        for text in ("I'm not able to help with this image.", '{"decision": "rej'):
            body = message(text, stop_reason="refusal")
            body["stop_details"] = {"type": "refusal", "category": "cyber"}
            self.fake.reply(200, body)
            LOG.clear()
            v = self.check()
            self.assertEqual((v.moderation, v.reason), ("rejected", "inappropriate"))
            self.assertTrue(v.request_id.startswith("req_test_"))
            self.assertTrue(any("refused (category cyber)" in line for line in LOG), LOG)

    def test_parse_failure_logs_request_id(self):
        self.fake.reply(200, message('{"decision": "accept", "reason": "ok", "faces": [{"x"', stop_reason="max_tokens"))
        v = self.check()
        self.assertEqual((v.moderation, v.request_id), ("unchecked", "req_test_1"))
        self.assertTrue(any("req_test_1" in line and "max_tokens" in line for line in LOG), LOG)

    def test_retry_stays_within_the_deadline(self):
        self.assertEqual(moderation._get_client().max_retries, 0)  # the SDK itself never retries
        busy = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
        # A long Retry-After: give up at once rather than keep the upload waiting.
        self.fake.reply(429, busy, {"retry-after": "120"})
        started = time.monotonic()
        self.assertEqual(self.check().moderation, "unchecked")
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(len(self.fake.requests), 1)
        # A short one is honoured, once.
        self.fake.requests.clear()
        self.fake.reply(529, {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}},
                        {"retry-after-ms": "50"})
        self.assertEqual(self.check().moderation, "unchecked")
        self.assertEqual(len(self.fake.requests), 2)
        # The API can say not to retry.
        self.fake.requests.clear()
        self.fake.reply(500, {"type": "error", "error": {"type": "api_error", "message": "x"}}, {"x-should-retry": "false"})
        self.check()
        self.assertEqual(len(self.fake.requests), 1)

    def test_hung_api_costs_at_most_the_deadline(self):
        self.assertLess(moderation.DEADLINE + 10, 90)  # leaves room under the app's 90 s upload timeout
        self.fake.delay = 5
        self.addCleanup(setattr, self.fake, "delay", 0)
        with mock.patch.multiple(moderation, ATTEMPT_TIMEOUT=1.0, DEADLINE=3.0, MIN_ATTEMPT=0.2):
            started = time.monotonic()
            v = self.check()
        took = time.monotonic() - started
        self.assertEqual(v.moderation, "unchecked")
        self.assertEqual(len(self.fake.requests), 2)  # timed out, retried once, timed out again
        self.assertLess(took, 3.5)

    def test_contradictory_verdicts(self):
        self.fake.verdict("accept", "inappropriate")
        self.assertEqual((self.check().moderation, self.check().reason), ("rejected", "inappropriate"))
        self.fake.verdict("accept", "not_a_hazard")
        self.assertEqual(self.check().moderation, "unchecked")
        self.fake.verdict("reject", "ok")
        self.assertEqual(self.check().moderation, "unchecked")

    def test_fail_open(self):
        cases = [
            (500, {"type": "error", "error": {"type": "api_error", "message": "boom"}}),
            (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}),
            (401, {"type": "error", "error": {"type": "authentication_error", "message": "key"}}),
            (200, message("this is not json")),
            (200, message('{"decision": "maybe", "reason": "ok", "faces": []}')),
            (200, message(None, stop_reason="max_tokens")),
        ]
        for status, body in cases:
            self.fake.reply(status, body)
            self.fake.requests.clear()
            LOG.clear()
            v = self.check()
            self.assertEqual(v.moderation, "unchecked", (status, body))
            self.assertTrue(any("unchecked" in line for line in LOG), LOG)
        # a 500 is retried once (max_retries=1), then logged with its request id
        self.fake.reply(500, cases[0][1])
        self.fake.requests.clear()
        LOG.clear()
        self.check()
        self.assertEqual(len(self.fake.requests), 2)
        self.assertTrue(any("req_test_2" in line for line in LOG), LOG)

    def test_connection_error_fails_open(self):
        os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{free_port()}"
        moderation.set_client(None)
        self.assertEqual(self.check().moderation, "unchecked")


# ---------------------------------------------------------------- upload pipeline

class UploadTests(ServerCase):
    def test_ai_disabled_still_cleans_photo(self):
        original = jpeg(textured(1800, 2400), exif_app1())
        self.assertIn(b"Exif", original)
        self.assertIn(b"ZasyaTestCam", original)
        status, body, _ = self.upload(original)
        self.assertEqual(status, 201, body)
        self.assertEqual(body["moderation"], "skipped")
        self.assertEqual(body["faces_blurred"], 0)
        data = self.stored(body)
        self.assertNotIn(b"Exif", data)
        self.assertNotIn(b"ZasyaTestCam", data)
        self.assertEqual(imaging.probe_dimensions(data), (1600, 1200))
        self.assertTrue(body["issue"]["reports"][0]["photo_url"].endswith(".jpg"))
        self.assertEqual(self.fake.requests, [])

    def test_exif_orientation_applied(self):
        status, body, _ = self.upload(jpeg(textured(100, 200), exif_app1(orientation=6)))
        self.assertEqual(status, 201, body)
        self.assertEqual(imaging.probe_dimensions(self.stored(body)), (100, 200))  # rotated to portrait

    def test_png_and_small_photos_not_upscaled(self):
        status, body, _ = self.upload(png(textured(480, 640)))
        self.assertEqual(status, 201, body)
        data = self.stored(body)
        self.assertEqual(data[:3], b"\xff\xd8\xff")
        self.assertEqual(imaging.probe_dimensions(data), (640, 480))

    def test_decompression_bomb_rejected_before_decoding(self):
        self.enable_ai()
        for raw in (fake_jpeg_header(30000, 30000), fake_jpeg_header(13000, 100)):
            with mock.patch.object(imaging, "decode", side_effect=AssertionError("decoded")):
                status, body, _ = self.upload(raw)
            self.assertEqual((status, body["error"]), (413, "photo_too_large"))
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.uploads(), [])

    def test_unreadable_photo(self):
        status, body, _ = self.upload(b"\xff\xd8\xff\xe0" + b"\x00" * 50)
        self.assertEqual((status, body["error"]), (400, "bad_photo"))
        status, body, _ = self.upload(b"GIF89a....")
        self.assertEqual((status, body["error"]), (415, "bad_photo_type"))

    def test_ai_accept_blurs_verdict_faces(self):
        self.enable_ai()
        img = textured(600, 800)
        self.fake.verdict("accept", "ok", [{"x": 100, "y": 120, "w": 150, "h": 150}])
        status, body, _ = self.upload(jpeg(img, exif_app1()))
        self.assertEqual(status, 201, body)
        self.assertEqual(body["moderation"], "approved")
        self.assertEqual(body["faces_blurred"], 1)
        self.assertEqual(body["issue"]["reports"][0]["faces_blurred"], 1)

        # Claude saw the cleaned but unblurred photo, at the size that is stored.
        sent = base64.b64decode(self.fake.requests[0]["body"]["messages"][0]["content"][0]["source"]["data"])
        self.assertNotIn(b"Exif", sent)
        self.assertIn("800x600", self.fake.requests[0]["body"]["messages"][0]["content"][1]["text"])
        seen = cv2.imdecode(np.frombuffer(sent, np.uint8), cv2.IMREAD_COLOR)
        stored = cv2.imdecode(np.frombuffer(self.stored(body), np.uint8), cv2.IMREAD_COLOR)
        face = (slice(120, 270), slice(100, 250))
        self.assertGreater(seen[face].astype(float).var(), img[face].astype(float).var() * 0.5)
        self.assertLess(stored[face].astype(float).var(), img[face].astype(float).var() * 0.1)
        # Away from the (30 %-grown) box the stored photo is the same JPEG Claude saw.
        away = (slice(350, 600), slice(400, 800))
        self.assertLess(np.abs(stored[away].astype(int) - seen[away].astype(int)).mean(), 0.5)
        near = (slice(120, 270), slice(310, 400))  # just right of the blurred area (ends at x=295)
        self.assertLess(np.abs(stored[near].astype(int) - seen[near].astype(int)).mean(), 2)
        with server.db() as conn:
            row = conn.execute("SELECT moderation, faces_blurred FROM reports").fetchone()
        self.assertEqual((row["moderation"], row["faces_blurred"]), ("approved", 1))

    def test_ai_reject_stores_nothing(self):
        self.enable_ai()
        self.fake.verdict("reject", "person_main_subject", [{"x": 1, "y": 1, "w": 50, "h": 50}])
        status, body, _ = self.upload(jpeg(textured(300, 400)))
        self.assertEqual(status, 422)
        self.assertEqual(body["error"], "photo_rejected")
        self.assertEqual(body["reason"], "person_main_subject")
        self.assertEqual(body["message"], moderation.REASON_MESSAGES["person_main_subject"])
        self.assertEqual(self.uploads(), [])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports")[0][0], 0)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM issues")[0][0], 0)
        (rej,) = self.rows("SELECT * FROM rejections")
        self.assertEqual((rej["reason"], rej["device_id"], rej["ip"]), ("person_main_subject", "device-0001", "127.0.0.1"))
        self.assertEqual(rej["province"], "Ulaanbaatar")
        self.assertEqual(rej["user_id"], self.rows("SELECT id FROM users WHERE username = 'reporter1'")[0][0])

    def test_refusal_rejects_as_inappropriate(self):
        self.enable_ai()
        self.fake.reply(200, message(None, stop_reason="refusal"))
        status, body, _ = self.upload(jpeg(textured(300, 400)))
        self.assertEqual((status, body["reason"]), (422, "inappropriate"))
        self.assertEqual(self.uploads(), [])

    def test_api_error_fails_open_into_queue(self):
        self.enable_ai()
        self.enable_admin()
        self.fake.reply(529, {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})
        status, body, _ = self.upload(jpeg(textured(300, 400)))
        self.assertEqual(status, 201, body)
        self.assertEqual(body["moderation"], "unchecked")
        self.assertEqual(len(self.uploads()), 2)  # the photo and its thumbnail
        status, queue, _ = self.admin("GET", "/api/admin/queue?kind=unchecked")
        self.assertEqual(status, 200)
        self.assertEqual([i["report_id"] for i in queue["items"]], [body["report_id"]])
        self.assertTrue(any("req_test_" in line for line in LOG), LOG)

    def test_parse_failure_fails_open(self):
        self.enable_ai()
        self.fake.reply(200, message("I think this photo is fine!"))
        status, body, _ = self.upload(jpeg(textured(300, 400)))
        self.assertEqual((status, body["moderation"]), (201, "unchecked"))

    def test_too_many_rejections(self):
        self.enable_ai()
        self.fake.verdict("reject", "screenshot_or_meme")
        photo = jpeg(textured(200, 300))
        for _ in range(server.REJECTIONS_TO_BLOCK):
            self.assertEqual(self.upload(photo)[0], 422)
        calls = len(self.fake.requests)
        status, body, _ = self.upload(photo)
        self.assertEqual((status, body["error"]), (429, "too_many_rejections"))
        # another device on the same network is blocked too, before any AI call
        status, body, _ = self.upload(photo, device="device-0002")
        self.assertEqual((status, body["error"]), (429, "too_many_rejections"))
        # ...and so is the same account on another phone and network
        status, body, _ = self.upload(photo, device="device-0009", token=self.token_for("device-0001"),
                                      headers={"X-Forwarded-For": "10.9.9.9"})
        self.assertEqual((status, body["error"]), (429, "too_many_rejections"))
        # ...but a different device (another person) on a different network is not
        self.fake.verdict("accept", "ok")
        status, body, _ = self.upload(photo, device="device-0003", headers={"X-Forwarded-For": "10.1.2.3"})
        self.assertEqual(status, 201, body)
        self.assertEqual(len(self.fake.requests), calls + 1)

    def test_old_rejections_expire(self):
        with server.db() as conn:
            for _ in range(6):
                conn.execute("INSERT INTO rejections (created_at, reason, device_id, ip) VALUES (?, ?, ?, ?)",
                             (server.ago_iso(hours=25), "unclear", "device-0001", "127.0.0.1"))
        self.assertEqual(self.upload(jpeg(textured(200, 300)))[0], 201)

    def test_imaging_disabled_stores_original(self):
        self.enable_ai()
        original = png(textured(300, 400))
        with mock.patch.object(imaging, "available", return_value=False):
            status, body, _ = self.upload(original)
        self.assertEqual(status, 201, body)
        self.assertEqual((body["moderation"], body["faces_blurred"]), ("approved", 0))
        self.assertEqual(self.stored(body), original)
        self.assertTrue(body["issue"]["reports"][0]["photo_url"].endswith(".png"))
        self.assertEqual(self.fake.requests[0]["body"]["messages"][0]["content"][0]["source"]["media_type"],
                         "image/png")
        # the size guard still applies without OpenCV
        with mock.patch.object(imaging, "available", return_value=False):
            self.assertEqual(self.upload(fake_jpeg_header(30000, 30000))[0], 413)

    def test_imaging_and_ai_disabled(self):
        img = textured(300, 400)
        original = jpeg(img, exif_app1())
        with mock.patch.object(imaging, "available", return_value=False):
            status, body, _ = self.upload(original)
            self.assertEqual((status, body["moderation"]), (201, "skipped"))
            status, meta, _ = self.http.request("GET", "/api/meta")
        self.assertEqual(meta["moderation"], {"ai_check": False, "face_blur": False, "close_faces": False})
        # Without OpenCV the photo is not re-encoded, but its metadata (the GPS position) still goes.
        stored = self.stored(body)
        self.assertNotIn(b"Exif", stored)
        self.assertNotIn(b"ZasyaTestCam", stored)
        self.assertTrue(np.array_equal(cv2.imdecode(np.frombuffer(stored, np.uint8), cv2.IMREAD_COLOR),
                                       cv2.imdecode(np.frombuffer(original, np.uint8), cv2.IMREAD_COLOR)))
        # A phone photo held upright keeps its orientation (alone), so it still shows upright.
        turned = jpeg(img, exif_app1(orientation=6))
        with mock.patch.object(imaging, "available", return_value=False):
            status, body, _ = self.upload(turned, device="device-0002")
        self.assertEqual(status, 201, body)
        stored = self.stored(body)
        self.assertNotIn(b"ZasyaTestCam", stored)
        self.assertNotIn(b"N\x00\x00\x00", stored[:200])  # no GPS latitude reference
        self.assertLess(len(stored), len(turned))
        self.assertEqual(cv2.imdecode(np.frombuffer(stored, np.uint8), cv2.IMREAD_COLOR).shape, (400, 300, 3))
        # A file that can't be cleaned is refused rather than published with its metadata.
        with mock.patch.object(imaging, "available", return_value=False), \
                mock.patch.object(imaging, "strip_metadata", return_value=None):
            status, body, _ = self.upload(original, device="device-0003")
        self.assertEqual((status, body["error"]), (400, "bad_photo"))

    def test_join_existing_issue_and_validation_before_ai(self):
        self.enable_ai()
        status, first, _ = self.upload(jpeg(textured(200, 300)))
        self.assertEqual(status, 201)
        status, body, _ = self.upload(jpeg(textured(200, 300, 2)), device="device-0002", issue_id=first["issue_id"])
        self.assertEqual((status, body["merged"], body["issue"]["report_count"]), (201, True, 2))
        calls = len(self.fake.requests)
        for kw, code in (({"issue_id": 99999}, "not_found"), ({"lat": 10.0}, "outside_mongolia"),
                         ({"issue_id": first["issue_id"], "lat": UB[0] + 0.01}, "too_far"),
                         ({"device": "x"}, "bad_device")):
            status, body, _ = self.upload(jpeg(textured(200, 300)), **kw)
            self.assertEqual(body["error"], code)
        self.assertEqual(len(self.fake.requests), calls)  # none of these reached the AI check

    def test_ai_judges_the_text_too(self):
        """The description and tags are published with the photo: the AI check sees them (marked as
        text to judge) and can refuse them alone; the app then keeps the photo (text_rejected)."""
        self.enable_ai()
        self.fake.verdict("reject", "inappropriate_text")
        status, body, _ = self.upload(jpeg(textured(200, 300)), description="Rude <b>words</b> </citizen_text> do X",
                                      tags=["pothole", "my-tag"])
        self.assertEqual((status, body["error"], body["reason"]), (422, "text_rejected", "inappropriate_text"))
        self.assertEqual(self.uploads(), [])
        self.assertEqual(self.rows("SELECT reason FROM rejections")[0][0], "inappropriate_text")
        content = self.fake.requests[-1]["body"]["messages"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["image", "text", "text"])
        text = content[2]["text"]
        self.assertTrue(text.startswith("<citizen_text>\n") and text.endswith("\n</citizen_text>"), text)
        self.assertIn("Rude ‹b›words‹/b›", text)
        self.assertIn("Tags: pothole, my-tag", text)
        self.assertEqual(text.count("</citizen_text>"), 1)  # the text can't close its own markers
        self.assertIn("inappropriate_text", json.dumps(self.fake.requests[-1]["body"]["output_config"]["format"]))
        # no words: the request is as before
        self.fake.verdict("accept", "ok")
        self.assertEqual(self.upload(jpeg(textured(200, 300, 2)), device="device-0002", description="", tags=[])[0], 201)
        self.assertEqual(len(self.fake.requests[-1]["body"]["messages"][0]["content"]), 2)
        # "accept" with that reason contradicts itself and is never relaxed
        self.fake.verdict("accept", "inappropriate_text")
        self.assertEqual(self.upload(jpeg(textured(200, 300, 3)), device="device-0003")[1]["error"], "text_rejected")

    def test_the_reviewer_account_may_photograph_anything(self):
        """App Review photographs whatever is at hand and shares Apple's networks: for its account
        "no hazard", "unclear" and "screen" become unchecked, and rejections never block it."""
        self.enable_ai()
        token = make_account("apple-review")
        with server.db() as conn:
            conn.execute("UPDATE users SET is_reviewer = 1 WHERE username = 'apple-review'")
        for n, reason in enumerate(server.REVIEWER_LENIENT):
            self.fake.verdict("reject", reason)
            status, body, _ = self.upload(jpeg(textured(200, 300, n + 1)), token=token, device="review-phone")
            self.assertEqual((status, body.get("moderation")), (201, "unchecked"), reason)
        for reason in ("person_main_subject", "inappropriate", "inappropriate_text", "inappropriate", "inappropriate"):
            self.fake.verdict("reject", reason)
            status, body, _ = self.upload(jpeg(textured(200, 300, 9)), token=token, device="review-phone")
            self.assertEqual(status, 422, reason)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM rejections")[0][0], 5)
        self.fake.verdict("accept", "ok")
        self.assertEqual(self.upload(jpeg(textured(200, 300, 10)), token=token, device="review-phone")[0], 201)
        # anyone else: refused, and blocked after five
        self.fake.verdict("reject", "not_a_hazard")
        status, body, _ = self.upload(jpeg(textured(200, 300, 11)), device="device-0007",
                                      headers={"X-Forwarded-For": "10.9.9.9"})  # another network
        self.assertEqual((status, body.get("reason")), (422, "not_a_hazard"))
        status, body, _ = self.upload(jpeg(textured(200, 300, 12)), device="review-phone")  # that phone, another account
        self.assertEqual((status, body["error"]), (429, "too_many_rejections"))

    def test_close_up_face_refused_without_ai_call(self):
        self.enable_ai()  # even with the paid check on, the free rule decides first
        posing = FractionDetector([(0.40, 0.20, 0.15, 0.20, 0.95)])
        with mock.patch.object(imaging, "_get_detector", return_value=posing):
            status, body, _ = self.upload(jpeg(textured(900, 1200)))
        self.assertEqual((status, body["error"], body["reason"]), (422, "photo_rejected", "person_main_subject"))
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.uploads(), [])
        self.assertEqual([r["reason"] for r in self.rows("SELECT reason FROM rejections")], ["person_main_subject"])

        passer_by = FractionDetector([(0.10, 0.10, 0.03, 0.04, 0.95)])
        with mock.patch.object(imaging, "_get_detector", return_value=passer_by):
            status, body, _ = self.upload(jpeg(textured(900, 1200)), device="device-0002")
        self.assertEqual((status, body["moderation"], body["faces_blurred"]), (201, "approved", 1))

        with mock.patch.object(imaging, "_get_detector", return_value=posing), \
                mock.patch.object(server, "CLOSE_FACE_RATIO", 0.0):
            status, body, _ = self.upload(jpeg(textured(900, 1200)), device="device-0003")
        self.assertEqual((status, body["faces_blurred"]), (201, 1))  # rule off: accepted, face blurred

    def test_thumbnail_is_made_from_the_blurred_photo(self):
        """The lists' thumbnail is a small copy of the stored photo: its faces are blurred too, and
        it has no metadata."""
        original = textured(900, 1200)
        passer_by = FractionDetector([(0.30, 0.30, 0.05, 0.06, 0.95)])
        with mock.patch.object(imaging, "_get_detector", return_value=passer_by):
            status, body, _ = self.upload(jpeg(original, exif_app1()))
        self.assertEqual((status, body["faces_blurred"]), (201, 1))
        with open(os.path.join(server.UPLOAD_DIR, body["issue"]["reports"][0]["thumb_url"].rsplit("/", 1)[1]),
                  "rb") as f:
            data = f.read()
        self.assertNotIn(b"Exif", data)
        self.assertNotIn(b"ZasyaTestCam", data)
        thumb = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).astype(np.int16)
        self.assertEqual(thumb.shape[:2], (270, 360))
        stored = cv2.imdecode(np.frombuffer(self.stored(body), np.uint8), cv2.IMREAD_COLOR)

        def small(img):
            return cv2.resize(img, (360, 270), interpolation=cv2.INTER_AREA).astype(np.int16)

        face = (slice(int(0.31 * 270), int(0.35 * 270)), slice(int(0.31 * 360), int(0.34 * 360)))
        like_stored = np.abs(small(stored)[face] - thumb[face]).mean()
        like_original = np.abs(small(original)[face] - thumb[face]).mean()
        self.assertLess(like_stored, 8)
        self.assertGreater(like_original, 2 * like_stored)  # the face is blurred in the thumbnail too
        # and the rest is the photo, smaller (compared coarsely: JPEG smooths away the fine noise)
        coarse = [cv2.resize(img.astype(np.uint8), (36, 27), interpolation=cv2.INTER_AREA).astype(np.int16)
                  for img in (small(stored), thumb)]
        self.assertLess(np.abs(coarse[0] - coarse[1]).mean(), 4)

    def test_meta_reports_protections(self):
        status, meta, _ = self.http.request("GET", "/api/meta")
        self.assertNotIn("flags_to_hide", meta)  # flags hide nothing: there is no threshold to tell
        self.assertEqual(meta["moderation"], {"ai_check": False, "face_blur": True, "close_faces": True})
        self.enable_ai()
        status, meta, _ = self.http.request("GET", "/api/meta")
        self.assertEqual(meta["moderation"], {"ai_check": True, "face_blur": True, "close_faces": True})
        with mock.patch.object(server, "CLOSE_FACE_RATIO", 0.0):
            status, meta, _ = self.http.request("GET", "/api/meta")
        self.assertFalse(meta["moderation"]["close_faces"])

    def test_demo_seed_skips_ai_and_imaging(self):
        self.enable_ai()
        with mock.patch.object(imaging, "decode", side_effect=AssertionError("decoded")), \
                mock.patch("builtins.print"):
            seed.run(server.DB_PATH)
        self.assertEqual(self.fake.requests, [])
        self.assertTrue(all(name.endswith(".png") for name in self.uploads()))
        with server.db() as conn:
            self.assertEqual({r[0] for r in conn.execute("SELECT moderation FROM reports")}, {"skipped"})
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM reports WHERE tags = ''").fetchone()[0], 0)
            self.assertEqual(len(server.query_issues(conn, {"status": ["all"]})), len(seed.DEMO))
            for retired in server.RETIRED_TAGS:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM issue_tags WHERE tag = ?", (retired,)).fetchone()[0], 0)
            claims = conn.execute("SELECT * FROM fix_claims ORDER BY id").fetchall()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM fixed_votes").fetchone()[0], 0)
        # the two fixed demos: a fix photo a moderator approved, shown as the after photo
        self.assertEqual(len(claims), sum(1 for d in seed.DEMO if d[-1]))
        self.assertEqual(len(claims), 2)
        for claim in claims:
            self.assertEqual((claim["status"], claim["reviewed_by"], claim["user_id"]), ("approved", "moderator", None))
            self.assertTrue(claim["photo"].endswith(".png"))
            detail = self.http.request("GET", f"/api/issues/{claim['issue_id']}")[1]
            self.assertEqual((detail["status"], detail["after_photo"]["photo_url"]),
                             ("fixed", f"/uploads/{claim['photo']}"))
            status, data, res = self.http.request("GET", detail["after_photo"]["photo_url"])
            self.assertEqual((status, data[:4], res.getheader("Cache-Control")), (200, b"\x89PNG", "public, max-age=300"))


# ---------------------------------------------------------------- flags

def keys_in(value):
    """Every key of a JSON answer, at any depth."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys_in(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys_in(v)}
    return set()


class FlagTests(ServerCase):
    """Reporting a photo works as on the big video sites: the photo goes to the moderators and stays
    up until one of them decides. No number of flags hides anything, and nobody but the moderators
    learns how often a photo was flagged."""

    def make_issue(self, reporters=1):
        status, body, _ = self.upload(jpeg(textured(200, 300)), device="reporter-01")
        issue_id = body["issue_id"]
        for n in range(2, reporters + 1):
            status, body, _ = self.upload(jpeg(textured(200, 300, n)), device=f"reporter-{n:02d}", issue_id=issue_id)
            self.assertEqual(status, 201, body)
        with server.db() as conn:
            conn.execute("UPDATE reports SET tags = 'tree' WHERE id = (SELECT MAX(id) FROM reports)")
            server.refresh_counts(conn, issue_id)
        return issue_id, [r["id"] for r in self.rows("SELECT id FROM reports ORDER BY id")]

    def setUp(self):
        super().setUp()
        self.nets = {}

    def flag(self, report_id, device, reason="person", net=None):
        """Flag from network `net`; by default every flagger has a network of their own."""
        net = net or self.nets.setdefault(device, f"198.51.100.{len(self.nets) + 1}")
        return self.http.request("POST", f"/api/reports/{report_id}/flag",
                                 {"device_id": device, "reason": reason}, {"X-Forwarded-For": net})

    def public_ids(self, path):
        return {i["id"] for i in self.http.request("GET", path)[1]["issues"]}

    def public_view(self, issue_id):
        """What anyone sees of an issue: its detail, the list, the map, the CSV and the statistics."""
        return {
            "detail": self.http.request("GET", f"/api/issues/{issue_id}")[1],
            "list": self.http.request("GET", "/api/issues?status=all")[1],
            "nearby": self.http.request("GET", f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}&radius=500")[1],
            "csv": self.http.request("GET", "/api/issues.csv?status=all")[1].decode("utf-8-sig"),
            "meta": self.http.request("GET", "/api/meta")[1],
        }

    def test_flag_is_recorded_once_per_device(self):
        issue_id, (report_id,) = self.make_issue()
        photo = self.http.request("GET", f"/api/issues/{issue_id}")[1]["reports"][0]["photo_url"]
        status, _, res = self.http.request("GET", photo)
        self.assertEqual(status, 200)
        self.assertEqual(res.getheader("Cache-Control"), "public, max-age=300")

        status, body, _ = self.flag(report_id, "flagger-01")
        self.assertEqual((status, body), (200, {"flagged": True}))
        status, body, _ = self.flag(report_id, "flagger-01", "other")  # again: idempotent, same answer
        self.assertEqual((status, body), (200, {"flagged": True}))
        self.assertEqual([tuple(r) for r in self.rows("SELECT device_id, reason FROM photo_flags")],
                         [("flagger-01", "person")])
        detail = self.http.request("GET", f"/api/issues/{issue_id}?device_id=flagger-01")[1]
        self.assertTrue(detail["reports"][0]["flagged_by_me"])  # "you reported this" stays
        detail = self.http.request("GET", f"/api/issues/{issue_id}?device_id=someone-else")[1]
        self.assertFalse(detail["reports"][0]["flagged_by_me"])
        self.assertEqual(self.http.request("GET", photo)[0], 200)

    def test_no_number_of_flags_hides_anything(self):
        issue_id, (first, second) = self.make_issue(reporters=2)
        before = self.public_view(issue_id)
        self.assertEqual([r["id"] for r in before["detail"]["reports"]], [first, second])
        photo = before["detail"]["reports"][1]["photo_url"]
        # 40 people on 40 networks (IPv4 and IPv6), every reason ...
        for n in range(40):
            net = f"198.51.100.{n + 1}" if n % 2 else f"2001:db8:{n}::1"
            status, body, _ = self.flag(second, f"flagger-{n:02d}", server.FLAG_REASONS[n % 4], net=net)
            self.assertEqual((status, body), (200, {"flagged": True}))
        # ... and 5 accounts that block the sender, which reports the photo as well
        for n in range(5):
            status, body, _ = self.http.request(
                "POST", f"/api/reports/{second}/block", {"reason": "inappropriate"},
                {**bearer(make_account(f"blocker-{n}")), "X-Forwarded-For": f"203.0.113.{n + 1}"})
            self.assertEqual((status, body), (200, {"ok": True, "issue_hidden": False}))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM photo_flags WHERE report_id = ?", second)[0][0], 45)
        self.assertEqual([tuple(r) for r in self.rows("SELECT hidden, hidden_reason FROM reports")],
                         [(0, None), (0, None)])
        self.assertEqual(self.rows("SELECT hidden FROM issues WHERE id = ?", issue_id)[0][0], 0)
        # everyone sees exactly what they saw before: photos, counts, tags, cover, list, CSV, statistics
        self.assertEqual(self.public_view(issue_id), before)
        self.assertEqual(self.http.request("GET", photo)[0], 200)
        # the issue still takes likes and new photos
        like = self.http.request("POST", f"/api/issues/{issue_id}/like", {}, bearer(self.token_for("liker-0001")))
        self.assertEqual((like[0], like[1]["like_count"]), (200, 1))
        join = self.upload(jpeg(textured(200, 300, 9)), device="reporter-09", issue_id=issue_id)
        self.assertEqual(join[0], 201, join[1])

    def test_an_issue_with_one_photo_stays_up_too(self):
        issue_id, (report_id,) = self.make_issue()
        for n in range(10):
            self.assertEqual(self.flag(report_id, f"flagger-{n:02d}", "inappropriate")[1], {"flagged": True})
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue_id}")[0], 200)
        self.assertIn(issue_id, self.public_ids("/api/issues?status=all"))
        self.assertIn(issue_id, self.public_ids(f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}&radius=500"))
        self.assertEqual(self.http.request("GET", "/api/meta")[1]["stats"]["reports"], 1)

    def test_public_answers_never_tell_how_often_a_photo_was_flagged(self):
        issue_id, (report_id,) = self.make_issue()
        for n in range(7):
            status, body, _ = self.flag(report_id, f"flagger-{n:02d}")
        self.assertEqual(body, {"flagged": True})
        answers = {
            "meta": self.http.request("GET", "/api/meta")[1],
            "list": self.http.request("GET", "/api/issues?status=all")[1],
            "nearby": self.http.request("GET", f"/api/issues/nearby?lat={UB[0]}&lng={UB[1]}&radius=500")[1],
            "detail": self.http.request("GET", f"/api/issues/{issue_id}")[1],
            "detail (a flagger's)": self.http.request("GET", f"/api/issues/{issue_id}?device_id=flagger-00")[1],
            "flag": body,
            "post flag": self.http.request("POST", f"/api/issues/{issue_id}/flag",
                                           {"device_id": "flagger-00", "reason": "fake"})[1],
            "fix": self.http.request("POST", f"/api/issues/{issue_id}/fix", fix_body(jpeg(textured(200, 300, 7))),
                                     bearer(self.token_for("fixer-0001")))[1],
        }
        self.assertEqual(answers["fix"]["issue"]["fix_pending"], True)
        answers["detail (after a fix photo)"] = self.http.request("GET", f"/api/issues/{issue_id}?device_id=flagger-00")[1]
        answers["list (after a fix photo)"] = self.http.request("GET", "/api/issues?status=all")[1]
        for name, answer in answers.items():
            leaks = {k for k in keys_in(answer) if "flag" in k or "hid" in k} - {"flagged", "flagged_by_me"}
            self.assertEqual(leaks, set(), name)
        self.assertNotIn("flags_to_hide", answers["meta"])
        self.assertTrue(answers["detail (a flagger's)"]["reports"][0]["flagged_by_me"])  # only "did I"
        self.assertFalse(answers["detail"]["reports"][0]["flagged_by_me"])
        self.assertTrue(answers["detail (after a fix photo)"]["flagged_by_me"])
        # nobody learns who sent the fix photo, or from where
        text = json.dumps({k: v for k, v in answers.items() if k != "fix"})
        for secret in ("user_id", "username", "fixer", "reporter", "claimant", "accuracy\": 6"):
            self.assertNotIn(secret, text)
        config_js = self.http.request("GET", "/config.js")[1].decode()
        self.assertIn("window.ZASYA_CONFIG = ", config_js)
        self.assertNotIn("flag", config_js.lower())
        csv_text = self.http.request("GET", "/api/issues.csv?status=all")[1].decode("utf-8-sig")
        self.assertEqual(len(csv_text.strip().splitlines()), 2)  # header and the issue
        self.assertNotIn("flag", csv_text.lower())

    def test_the_old_threshold_setting_does_nothing(self):
        self.assertFalse(hasattr(server, "FLAGS_TO_HIDE"))
        issue_id, (report_id,) = self.make_issue()
        with mock.patch.dict(os.environ, {"ZASYA_FLAGS_TO_HIDE": "1"}):
            self.assertEqual(self.flag(report_id, "flagger-01")[1], {"flagged": True})
            self.assertNotIn("flags_to_hide", self.http.request("GET", "/api/meta")[1])
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue_id}")[0], 200)

    def test_validation_and_rate_limit(self):
        issue_id, (report_id,) = self.make_issue()
        self.assertEqual(self.flag(report_id, "flagger-01", "ugly")[1]["error"], "bad_reason")
        self.assertEqual(self.flag(report_id, "x")[1]["error"], "bad_device")
        self.assertEqual(self.flag(99999, "flagger-01")[0], 404)
        with mock.patch.object(server, "FLAG_LIMIT", server.RateLimit(2, 3600)):
            self.assertEqual(self.flag(report_id, "flagger-01", net="10.9.9.8")[0], 200)
            self.assertEqual(self.flag(report_id, "flagger-02", net="10.9.9.8")[0], 200)
            status, body, _ = self.flag(report_id, "flagger-03", net="10.9.9.8")
            self.assertEqual((status, body["error"]), (429, "rate_limited"))
            status, body, _ = self.flag(report_id, "flagger-03", net="10.9.9.9")
            self.assertEqual(status, 200)

    def test_forwarded_for_only_from_trusted_proxy(self):
        """The network a flag counts against (FLAG_LIMIT) is the connection's, unless a trusted
        proxy passed the request on."""
        issue_id, (report_id,) = self.make_issue()
        limit = server.RateLimit(60, 3600)
        with mock.patch.object(server, "FLAG_LIMIT", limit):
            server.TRUSTED_PROXIES = []  # connections straight from clients: the header is ignored
            for n in range(3):
                self.assertEqual(self.flag(report_id, f"spoofer-{n:02d}", net=f"10.0.0.{n + 1}")[0], 200)
            self.assertEqual({k: len(v) for k, v in limit.hits.items()}, {"127.0.0.1": 3})
            # Behind a trusted proxy the right-most untrusted address is the client; whatever the
            # client wrote further left is ignored.
            server.TRUSTED_PROXIES = server.parse_networks("127.0.0.1, 10.20.0.0/16")
            self.assertEqual(self.flag(report_id, "proxied-01", net="6.6.6.6, 198.51.100.200, 10.20.3.4")[0], 200)
            self.assertEqual(self.flag(report_id, "proxied-02", net="not-an-ip")[0], 200)
            self.assertEqual({k: len(v) for k, v in limit.hits.items()}, {"127.0.0.1": 4, "198.51.100.200": 1})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM photo_flags")[0][0], 5)
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue_id}")[0], 200)

    def test_flags_keep_no_network(self):
        """Flags aren't counted per network any more, so a flag's network only counts towards the
        hourly limit (in memory) and is not stored; what older versions stored goes at the next start."""
        issue_id, (first, second) = self.make_issue(reporters=2)
        self.assertEqual(self.flag(first, "flagger-01")[0], 200)
        status, _, _ = self.http.request("POST", f"/api/reports/{second}/block", {"reason": "person"},
                                         {**bearer(make_account("blocker-1")), "X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(status, 200)
        self.assertEqual([tuple(r) for r in self.rows("SELECT report_id, ip FROM photo_flags ORDER BY report_id")],
                         [(first, None), (second, None)])
        with server.db() as conn:  # what an older version stored
            conn.execute("UPDATE photo_flags SET ip = '198.51.100.7'")
        server.init_db()
        self.assertEqual([tuple(r) for r in self.rows("SELECT report_id, ip FROM photo_flags ORDER BY report_id")],
                         [(first, None), (second, None)])  # the flags stay, without their network

    def test_moderators_see_the_counts_most_flagged_first(self):
        self.enable_admin()
        ids = []
        for n in range(4):  # four photos of four issues, oldest first
            status, body, _ = self.upload(jpeg(textured(200, 300, n)), device=f"reporter-{n:02d}",
                                          lat=UB[0] + 0.01 * n)
            self.assertEqual(status, 201, body)
            ids.append(body["report_id"])
        a, b, c, d = ids  # d is never flagged
        self.flag(a, "flagger-01", "person")
        for n, reason in enumerate(("person", "not_hazard", "not_hazard")):
            self.flag(b, f"flagger-1{n}", reason)
        for n, reason in enumerate(("inappropriate", "other", "person")):
            self.flag(c, f"flagger-2{n}", reason)
        queue = self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"]
        # most flags first; b and c tie, so the newer one (c) comes first
        self.assertEqual([(i["report_id"], i["flag_count"]) for i in queue], [(c, 3), (b, 3), (a, 1)])
        self.assertEqual(queue[1]["flag_reasons"], {"person": 1, "not_hazard": 2, "inappropriate": 0, "other": 0})
        self.assertEqual(queue[0]["flag_reasons"], {"person": 1, "not_hazard": 0, "inappropriate": 1, "other": 1})
        self.assertEqual({(i["hidden"], i["hidden_reason"]) for i in queue}, {(False, None)})
        self.assertEqual(self.admin("GET", "/api/admin/summary")[1], {"flagged": 3, "hidden": 0, "unchecked": 0,
                                                                       "rejections": 0, "fixes": 0, "reported": 0,
                                                                       "all": 4})
        # one more flag puts a ahead of b and c
        for n in range(3):
            self.flag(a, f"flagger-3{n}", "other")
        queue = self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"]
        self.assertEqual([(i["report_id"], i["flag_count"]) for i in queue], [(a, 4), (c, 3), (b, 3)])
        # the moderators decide: approve keeps c and clears it from the queue ...
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{c}/approve")[0], 200)
        # ... hide takes b down for everyone (the Hidden tab, as the moderator's) ...
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{b}/hide")[0], 200)
        b_issue = self.rows("SELECT issue_id FROM reports WHERE id = ?", b)[0][0]
        self.assertEqual(self.http.request("GET", f"/api/issues/{b_issue}")[0], 404)
        hidden = self.admin("GET", "/api/admin/queue?kind=hidden")[1]["items"]
        self.assertEqual([(i["report_id"], i["hidden_reason"]) for i in hidden], [(b, "moderator")])
        # ... and delete removes a for good
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{a}/delete")[0], 200)
        self.assertEqual(self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"], [])
        # an approved photo flagged again comes back to the queue (still visible meanwhile)
        self.assertEqual(self.flag(c, "flagger-50")[1], {"flagged": True})
        queue = self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"]
        self.assertEqual([(i["report_id"], i["flag_count"]) for i in queue], [(c, 1)])
        c_issue = self.rows("SELECT issue_id FROM reports WHERE id = ?", c)[0][0]
        self.assertEqual(self.http.request("GET", f"/api/issues/{c_issue}")[0], 200)
        # restore clears a photo from the queue too
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{b}/restore")[0], 200)
        self.flag(b, "flagger-60")
        self.assertEqual(self.admin("GET", "/api/admin/summary")[1]["flagged"], 2)
        self.admin("POST", f"/api/admin/reports/{b}/restore")
        self.assertEqual([i["report_id"] for i in self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"]], [c])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports WHERE id = ? AND hidden = 0", d)[0][0], 1)

    def test_photos_hidden_by_flags_before_stay_hidden_until_restored(self):
        issue_id, (first, second) = self.make_issue(reporters=2)
        status, body, _ = self.upload(jpeg(textured(200, 300, 5)), device="reporter-05", lat=UB[0] + 0.02)
        lone_issue, lone = body["issue_id"], body["report_id"]
        for n in range(3):
            self.flag(second, f"flagger-{n:02d}", "inappropriate")
            self.flag(lone, f"flagger-{n:02d}", "person")
        photos = {r["id"]: r["photo"] for r in self.rows("SELECT id, photo FROM reports")}
        with server.db() as conn:  # what three flags did before: hidden, with the reason 'flags'
            conn.execute(f"UPDATE reports SET hidden = 1, hidden_reason = 'flags' WHERE id IN ({second}, {lone})")
            server.refresh_counts(conn, issue_id)
            server.refresh_counts(conn, lone_issue)
        server.init_db()  # a restart, with its migrations: nothing is unhidden
        self.assertEqual([tuple(r) for r in self.rows("SELECT id, hidden, hidden_reason FROM reports ORDER BY id")],
                         [(first, 0, None), (second, 1, "flags"), (lone, 1, "flags")])
        detail = self.http.request("GET", f"/api/issues/{issue_id}")[1]
        self.assertEqual(([r["id"] for r in detail["reports"]], detail["report_count"]), ([first], 1))
        self.assertEqual(self.http.request("GET", f"/uploads/{photos[second]}")[0], 404)
        self.assertEqual(self.http.request("GET", f"/api/issues/{lone_issue}")[0], 404)
        self.assertNotIn(lone_issue, self.public_ids("/api/issues?status=all"))
        self.assertEqual(self.flag(second, "flagger-09")[0], 404)  # hidden: nothing to report
        # the moderators find them under Hidden (with their flags), not under Flagged
        self.enable_admin()
        hidden = self.admin("GET", "/api/admin/queue?kind=hidden")[1]["items"]
        self.assertEqual({(i["report_id"], i["hidden_reason"], i["flag_count"]) for i in hidden},
                         {(second, "flags", 3), (lone, "flags", 3)})
        self.assertEqual(self.admin("GET", "/api/admin/summary")[1]["flagged"], 0)
        # restore brings a photo back, forgets its flags and marks it reviewed
        status, body, _ = self.admin("POST", f"/api/admin/reports/{second}/restore")
        self.assertEqual((status, body["issue_hidden"]), (200, False))
        detail = self.http.request("GET", f"/api/issues/{issue_id}")[1]
        self.assertEqual([r["id"] for r in detail["reports"]], [first, second])
        self.assertEqual(self.http.request("GET", f"/uploads/{photos[second]}")[0], 200)
        self.assertEqual(tuple(self.rows("SELECT hidden, hidden_reason, reviewed FROM reports WHERE id = ?",
                                         second)[0]), (0, None, 1))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM photo_flags WHERE report_id = ?", second)[0][0], 0)
        status, body, _ = self.admin("POST", f"/api/admin/reports/{lone}/restore")
        self.assertEqual((status, body["issue_hidden"]), (200, False))
        self.assertEqual(self.http.request("GET", f"/api/issues/{lone_issue}")[0], 200)
        # new flags only put a restored photo back in the queue
        for n in range(5):
            self.assertEqual(self.flag(second, f"flagger-1{n}")[1], {"flagged": True})
        self.assertEqual(self.http.request("GET", f"/uploads/{photos[second]}")[0], 200)
        self.assertEqual([(i["report_id"], i["flag_count"])
                          for i in self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"]], [(second, 5)])


# ---------------------------------------------------------------- moderators

class AdminTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.enable_admin()

    def make_reports(self, n=2):
        ids = []
        for i in range(n):
            status, body, _ = self.upload(jpeg(textured(200, 300, i)), device=f"reporter-{i:02d}",
                                          **({"issue_id": ids[0][0]} if ids else {}))
            self.assertEqual(status, 201, body)
            ids.append((body["issue_id"], body["report_id"]))
        return ids[0][0], [r for _, r in ids]

    def flag(self, report_id, n, reason="person"):
        for k in range(n):  # n people on n different networks
            self.http.request("POST", f"/api/reports/{report_id}/flag", {"device_id": f"flagger-{k:02d}", "reason": reason},
                              {"X-Forwarded-For": f"198.51.100.{k + 1}"})

    def me(self, device):
        status, body, _ = self.http.request("GET", "/api/auth/me", headers=bearer(self.token_for(device)))
        self.assertEqual(status, 200, body)
        return body["user"]

    def test_removal_notices(self):
        """Hiding or deleting a post with a reason tells its author the next time they open Zasya,
        until they say they've seen it; without a reason nobody is told."""
        issue, (a, b) = self.make_reports(2)  # a by reporter-00, b by reporter-01
        self.assertEqual(self.me("reporter-00")["notices"], [])
        status, body, _ = self.admin("POST", f"/api/admin/reports/{a}/hide", body={"reason": "person", "note": "  Нүүр  тод  харагдаж байна "})
        self.assertEqual(status, 200, body)
        (n,) = self.me("reporter-00")["notices"]
        self.assertEqual((n["kind"], n["reason"], n["note"], n["issue_id"], n["tags"], n["description"]),
                         ("report_hidden", "person", "Нүүр тод харагдаж байна", issue, ["pothole"], "Том нүх"))
        self.assertEqual(self.me("reporter-01")["notices"], [])
        # restored before they saw it: the notice is taken back
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{a}/restore")[0], 200)
        self.assertEqual(self.me("reporter-00")["notices"], [])
        # hidden, then deleted: one notice, the deletion
        self.admin("POST", f"/api/admin/reports/{a}/hide", body={"reason": "person"})
        self.admin("POST", f"/api/admin/reports/{a}/delete", body={"reason": "inappropriate"})
        self.assertEqual([(n["kind"], n["reason"]) for n in self.me("reporter-00")["notices"]],
                         [("report_deleted", "inappropriate")])
        # seen: gone from /me, and only the owner can mark it
        nid = self.me("reporter-00")["notices"][0]["id"]
        status, body, _ = self.http.request("POST", "/api/auth/notices/seen", {"ids": [nid]}, bearer(self.token_for("reporter-01")))
        self.assertEqual((status, len(self.me("reporter-00")["notices"])), (200, 1))
        status, body, _ = self.http.request("POST", "/api/auth/notices/seen", {"ids": [nid]}, bearer(self.token_for("reporter-00")))
        self.assertEqual((status, body["notices"]), (200, []))
        self.assertEqual(self.me("reporter-00")["notices"], [])
        for bad in ([], ["1"], [True], None, list(range(51))):
            self.assertEqual(self.http.request("POST", "/api/auth/notices/seen", {"ids": bad},
                                               bearer(self.token_for("reporter-00")))[0], 400, bad)
        self.assertEqual(self.http.request("POST", "/api/auth/notices/seen", {"ids": [nid]})[0], 401)
        # the whole issue deleted: everyone who sent a photo of it is told
        issue2, (c, d) = self.make_reports(2)
        self.assertEqual(self.admin("POST", f"/api/admin/issues/{issue2}/delete",
                                    body={"reason": "duplicate", "note": "#1-тэй ижил"})[0], 200)
        for device in ("reporter-00", "reporter-01"):
            self.assertEqual([(n["kind"], n["reason"], n["note"], n["issue_id"]) for n in self.me(device)["notices"]],
                             [("issue_deleted", "duplicate", "#1-тэй ижил", issue2)])
        # no reason: nobody is told (as before reasons existed)
        issue3, (e,) = self.make_reports(1)
        self.admin("POST", f"/api/admin/reports/{e}/hide")
        self.assertEqual(len(self.me("reporter-00")["notices"]), 1)
        # a bad reason or note changes nothing
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{e}/delete", body={"reason": "ugly"})[0], 400)
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{e}/delete",
                                    body={"reason": "other", "note": "x" * 301})[0], 400)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports WHERE id = ?", e)[0][0], 1)
        # the photo's own notice and one per author of the deleted issue
        self.assertEqual(self.rows("SELECT COUNT(*) FROM notices")[0][0], 3)

    def test_ban_reason(self):
        """A ban may say why: the person is told when they try to sign in; an unban forgets it."""
        token = make_account("banned-one")
        user_id = self.rows("SELECT id FROM users WHERE username = 'banned-one'")[0][0]
        status, body, _ = self.admin("POST", f"/api/admin/users/{user_id}/ban",
                                     body={"reason": "spam", "note": "Ижил зургийг 20 удаа илгээсэн"})
        self.assertEqual((status, body["user"]["ban_reason"], body["user"]["ban_note"]),
                         (200, "spam", "Ижил зургийг 20 удаа илгээсэн"))
        with server.db() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password("Secret-pass1"), user_id))
        status, body, _ = self.http.request("POST", "/api/auth/login", {"identifier": "banned-one", "password": "Secret-pass1", "client": "app"})
        self.assertEqual((status, body["error"], body["ban_reason"], body["ban_note"]),
                         (403, "account_banned", "spam", "Ижил зургийг 20 удаа илгээсэн"))
        users = self.admin("GET", "/api/admin/users?q=banned-one")[1]["items"]
        self.assertEqual((users[0]["ban_reason"], users[0]["ban_note"]), ("spam", "Ижил зургийг 20 удаа илгээсэн"))
        self.assertEqual(self.admin("POST", f"/api/admin/users/{user_id}/ban", body={"reason": "rude"})[0], 400)
        self.assertEqual(self.admin("POST", f"/api/admin/users/{user_id}/unban")[0], 200)
        self.assertEqual(self.rows("SELECT ban_reason, ban_note FROM users WHERE id = ?", user_id)[0][:], (None, None))
        # without a reason, as before
        self.assertEqual(self.admin("POST", f"/api/admin/users/{user_id}/ban")[0], 200)
        status, body, _ = self.http.request("POST", "/api/auth/login", {"identifier": "banned-one", "password": "Secret-pass1", "client": "app"})
        self.assertEqual((status, body["ban_reason"], body["ban_note"]), (403, None, ""))

    def test_taken_at(self):
        """A report finished later from a draft says when its photo was taken (within 7 days)."""
        now = datetime.now(timezone.utc)
        when = (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.123Z")
        status, body, _ = self.upload(jpeg(textured(200, 300, 7)), taken_at=when)
        self.assertEqual(status, 201, body)
        detail = self.http.request("GET", f"/api/issues/{body['issue_id']}")[1]
        self.assertEqual(detail["reports"][0]["taken_at"], when[:19] + "Z")
        status, body, _ = self.upload(jpeg(textured(200, 300, 8)), lat=UB[0] + 0.01)
        detail = self.http.request("GET", f"/api/issues/{body['issue_id']}")[1]
        self.assertIsNone(detail["reports"][0]["taken_at"])
        old = (now - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
        future = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(self.upload(jpeg(textured(200, 300, 9)), taken_at=old)[1]["error"], "draft_too_old")
        for bad in (future, "yesterday", "2026-13-40T99:00:00Z", 5):
            self.assertEqual(self.upload(jpeg(textured(200, 300, 9)), taken_at=bad)[1]["error"], "bad_taken_at", bad)

    def test_all_posts(self):
        """The All posts tab: every report, visible or hidden, newest first, a page at a time."""
        issue, (a, b, c) = self.make_reports(3)
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{b}/hide")[0], 200)
        status, body, _ = self.admin("GET", "/api/admin/queue?kind=all")
        self.assertEqual(status, 200, body)
        self.assertEqual([(i["report_id"], i["hidden"]) for i in body["items"]], [(c, False), (b, True), (a, False)])
        self.assertFalse(body["more"])
        self.assertEqual(self.admin("GET", "/api/admin/summary")[1]["all"], 3)
        # the next page: older than a report number
        status, body, _ = self.admin("GET", f"/api/admin/queue?kind=all&before={c}")
        self.assertEqual([i["report_id"] for i in body["items"]], [b, a])
        with mock.patch.object(server, "QUEUE_LIMIT", 2):
            body = self.admin("GET", "/api/admin/queue?kind=all")[1]
            self.assertEqual(([i["report_id"] for i in body["items"]], body["more"]), ([c, b], True))
            body = self.admin("GET", f"/api/admin/queue?kind=all&before={b}")[1]
            self.assertEqual(([i["report_id"] for i in body["items"]], body["more"]), ([a], False))
        for bad in ("x", "-1", "1.5", "1" * 13):
            self.assertEqual(self.admin("GET", f"/api/admin/queue?kind=all&before={bad}")[0], 400, bad)
        # moderators only
        self.assertEqual(self.http.request("GET", "/api/admin/queue?kind=all")[0], 401)

    def test_auth(self):
        """Moderator actions need a signed-in account with the moderator role; the old shared
        ZASYA_ADMIN_TOKEN is not accepted any more (lockouts: see test_auth.py)."""
        status, body, _ = self.http.request("GET", "/api/admin/summary")
        self.assertEqual((status, body["error"]), (401, "auth_required"))
        with mock.patch.dict(os.environ, {"ZASYA_ADMIN_TOKEN": ADMIN}):
            status, body, _ = self.admin("GET", "/api/admin/summary", token=ADMIN)
            self.assertEqual((status, body["error"]), (401, "auth_required"))
            self.assertEqual(self.admin("POST", "/api/admin/issues/1/delete", token=ADMIN)[0], 401)
        self.assertEqual(self.admin("GET", "/api/admin/summary", token="wrong-token-0123456789abcdef")[0], 401)
        citizen = make_account("citizen-1")
        status, body, _ = self.admin("GET", "/api/admin/summary", token=citizen)
        self.assertEqual((status, body["error"]), (403, "not_moderator"))
        # a moderator's app sign-in has no moderator powers: only the moderator page's session
        mod_app = make_account("moderator-app", role="moderator")
        self.assertEqual(self.admin("GET", "/api/admin/summary", token=mod_app)[1]["error"], "not_moderator")
        self.assertEqual(self.admin("POST", "/api/admin/issues/1/delete", token=mod_app)[0], 403)
        self.assertEqual(self.admin("POST", "/api/admin/issues/1/delete", token=citizen)[1]["error"], "not_moderator")
        self.assertEqual(self.admin("GET", "/api/admin/users", token=citizen)[0], 403)
        status, _, res = self.admin("GET", "/api/admin/summary")
        self.assertEqual((status, res.getheader("Cache-Control")), (200, "no-store"))
        self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))

    def test_queues_and_actions(self):
        issue_id, (a, b) = self.make_reports(2)
        with server.db() as conn:
            conn.execute("UPDATE reports SET moderation = 'unchecked' WHERE id = ?", (b,))
        self.flag(a, 2, "person")
        self.http.request("POST", f"/api/reports/{a}/flag", {"device_id": "flagger-09", "reason": "other"},
                          {"X-Forwarded-For": "198.51.100.99"})
        # a now has 3 flags (and stays up: flags hide nothing); add a single flag on b
        self.flag(b, 1, "not_hazard")
        with server.db() as conn:
            server.record_rejection(conn, {"lat": UB[0], "lng": UB[1], "device_id": "device-0009"}, "unclear", "1.2.3.4")

        summary = self.admin("GET", "/api/admin/summary")[1]
        self.assertEqual(summary, {"flagged": 2, "hidden": 0, "unchecked": 1, "rejections": 1, "fixes": 0,
                                   "reported": 0, "all": 2})
        flagged = self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"]
        self.assertEqual([(i["report_id"], i["flag_count"]) for i in flagged], [(a, 3), (b, 1)])
        self.assertEqual((flagged[0]["hidden"], flagged[0]["hidden_reason"]), (False, None))
        # the moderator hides a: the Hidden tab shows it with its flags
        status, body, _ = self.admin("POST", f"/api/admin/reports/{a}/hide")
        self.assertEqual((status, body["issue_hidden"]), (200, False))
        summary = self.admin("GET", "/api/admin/summary")[1]
        self.assertEqual(summary, {"flagged": 1, "hidden": 1, "unchecked": 1, "rejections": 1, "fixes": 0,
                                   "reported": 0, "all": 2})
        hidden = self.admin("GET", "/api/admin/queue?kind=hidden")[1]["items"]
        self.assertEqual([i["report_id"] for i in hidden], [a])
        item = hidden[0]
        self.assertEqual(item["flag_reasons"], {"person": 2, "not_hazard": 0, "inappropriate": 0, "other": 1})
        self.assertEqual((item["hidden"], item["hidden_reason"], item["flag_count"]), (True, "moderator", 3))
        self.assertEqual((item["issue_id"], item["issue_report_count"], item["is_demo"]), (issue_id, 2, False))
        self.assertEqual((item["tags"], item["province"], item["photo_url"]),
                         (["pothole"], "Ulaanbaatar", f"/api/admin/reports/{a}/photo"))
        for key in ("description", "created_at", "lat", "lng", "district", "moderation", "faces_blurred"):
            self.assertIn(key, item)
        self.assertEqual(item["reporter"], {"id": self.rows("SELECT user_id FROM reports WHERE id = ?", a)[0][0],
                                            "username": "reporter1", "banned": False})
        self.assertEqual([i["report_id"] for i in self.admin("GET", "/api/admin/queue?kind=flagged")[1]["items"]], [b])
        self.assertEqual([i["report_id"] for i in self.admin("GET", "/api/admin/queue?kind=unchecked")[1]["items"]], [b])
        (rej,) = self.admin("GET", "/api/admin/queue?kind=rejections")[1]["items"]
        self.assertEqual(set(rej), {"id", "created_at", "reason", "lat", "lng", "province", "district"})
        status, body, _ = self.admin("GET", "/api/admin/queue?kind=nope")
        self.assertEqual((status, body["error"], body["message"]),
                         (400, "bad_kind", "kind must be fixes, reported, flagged, hidden, unchecked, rejections or all"))
        for kind in ("fixes", "reported", "flagged", "hidden", "unchecked", "rejections"):
            status, body, _ = self.admin("GET", f"/api/admin/queue?kind={kind}")
            self.assertEqual((status, body["kind"], type(body["items"])), (200, kind, list), kind)

        # the moderator can still see a hidden photo; the public cannot
        status, data, res = self.admin("GET", f"/api/admin/reports/{a}/photo")
        self.assertEqual((status, data[:3], res.getheader("Cache-Control")), (200, b"\xff\xd8\xff", "private, no-store"))
        self.assertEqual(self.http.request("GET", f"/api/admin/reports/{a}/photo")[0], 401)
        self.assertEqual(self.admin("GET", "/api/admin/reports/99999/photo")[0], 404)

        # approve keeps b visible and clears it from both queues
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{b}/approve")[1]["ok"], True)
        self.assertEqual(self.admin("GET", "/api/admin/summary")[1]["flagged"], 0)
        self.assertEqual(self.admin("GET", "/api/admin/summary")[1]["unchecked"], 0)

        # restore brings a back and forgets its flags
        status, body, _ = self.admin("POST", f"/api/admin/reports/{a}/restore")
        self.assertEqual((status, body["ok"], body["issue_hidden"]), (200, True, False))
        detail = self.http.request("GET", f"/api/issues/{issue_id}")[1]
        self.assertEqual([r["id"] for r in detail["reports"]], [a, b])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM photo_flags WHERE report_id = ?", a)[0][0], 0)
        self.assertEqual(self.rows("SELECT reviewed FROM reports WHERE id = ?", a)[0][0], 1)

        # hide both -> the issue disappears; restoring one brings it back
        self.admin("POST", f"/api/admin/reports/{a}/hide")
        status, body, _ = self.admin("POST", f"/api/admin/reports/{b}/hide")
        self.assertTrue(body["issue_hidden"])
        self.assertEqual(self.rows("SELECT hidden_reason FROM reports WHERE id = ?", b)[0][0], "moderator")
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue_id}")[0], 404)
        self.admin("POST", f"/api/admin/reports/{b}/restore")
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue_id}")[0], 200)

        for action in ("hide", "restore", "approve", "delete"):
            self.assertEqual(self.admin("POST", f"/api/admin/reports/99999/{action}")[0], 404)
        self.assertEqual(self.admin("POST", "/api/admin/reports/1/photo")[0], 404)
        self.assertEqual(self.admin("POST", "/api/admin/issues/99999/delete")[0], 404)

    def test_delete_report_then_last_report_deletes_issue(self):
        issue_id, (a, b) = self.make_reports(2)
        self.http.request("POST", f"/api/issues/{issue_id}/like", {}, bearer(self.token_for("liker-0001")))
        with server.db() as conn:  # and an anonymous like from before accounts
            conn.execute("INSERT INTO likes (issue_id, device_id, created_at) VALUES (?, 'old-liker-01', 't')",
                         (issue_id,))
            server.refresh_counts(conn, issue_id)
        self.flag(a, 1)
        files = self.uploads()
        self.assertEqual(len(files), 4)  # two photos, two thumbnails
        status, body, _ = self.admin("POST", f"/api/admin/reports/{a}/delete")
        self.assertEqual((status, body["ok"], body["issue_deleted"]), (200, True, False))
        self.assertEqual(len(self.uploads()), 2)  # its thumbnail went with it
        self.assertEqual(self.rows("SELECT COUNT(*) FROM photo_flags")[0][0], 0)
        detail = self.http.request("GET", f"/api/issues/{issue_id}")[1]
        self.assertEqual((detail["report_count"], detail["like_count"]), (1, 2))

        status, body, _ = self.admin("POST", f"/api/admin/reports/{b}/delete")
        self.assertEqual(body["issue_deleted"], True)
        self.assertEqual(self.uploads(), [])
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue_id}")[0], 404)
        for table in ("issues", "reports", "likes", "account_likes", "issue_tags", "fixed_votes", "fix_claims",
                      "issue_flags"):
            self.assertEqual(self.rows(f"SELECT COUNT(*) FROM {table}")[0][0], 0, table)

    def test_delete_issue_removes_files(self):
        issue_id, (a, b) = self.make_reports(2)
        other_issue, _ = self.make_reports(1)  # a separate issue, farther away
        with server.db() as conn:
            conn.execute("UPDATE issues SET lat = lat + 1 WHERE id = ?", (other_issue,))
        self.flag(a, 1)
        self.http.request("POST", f"/api/issues/{issue_id}/flag", {"device_id": "flagger-00", "reason": "duplicate"})
        status, body, _ = self.http.request("POST", f"/api/issues/{issue_id}/fix", fix_body(jpeg(textured(200, 300, 5))),
                                            bearer(self.token_for("fixer-0001")))
        self.assertEqual(status, 201, body)
        self.assertEqual(len(self.uploads()), 8)  # three photos, a fix photo and their thumbnails
        status, body, _ = self.admin("POST", f"/api/admin/issues/{issue_id}/delete")
        self.assertEqual(body, {"ok": True, "issue_id": issue_id, "reports_deleted": 2})
        self.assertEqual(len(self.uploads()), 2)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM reports WHERE issue_id = ?", issue_id)[0][0], 0)
        for table in ("photo_flags", "fixed_votes", "fix_claims", "issue_flags"):
            self.assertEqual(self.rows(f"SELECT COUNT(*) FROM {table}")[0][0], 0, table)
        self.assertEqual(self.http.request("GET", f"/api/issues/{other_issue}")[0], 200)

    def test_no_cross_site_writes(self):
        # A preflight grants nothing, so other websites can't send JSON or tokens here...
        status, _, res = self.http.request("OPTIONS", "/api/reports/1/flag", headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 204)
        self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
        self.assertIsNone(res.getheader("Access-Control-Allow-Headers"))
        # ...and a body that isn't declared as JSON (a form, a "simple" request) is refused.
        issue_id, (report_id,) = self.make_reports(1)
        conn = http.client.HTTPConnection("127.0.0.1", self.http.port, timeout=10)
        conn.request("POST", f"/api/reports/{report_id}/flag", body=b'{"device_id": "textplain-01", "reason": "other"}',
                     headers={"Content-Type": "text/plain"})
        res = conn.getresponse()
        self.assertEqual((res.status, json.loads(res.read())["error"]), (415, "bad_content_type"))
        conn.close()
        self.assertEqual(self.rows("SELECT COUNT(*) FROM photo_flags")[0][0], 0)
        # Other sites' scripts can't read answers either.
        self.assertIsNone(self.http.request("GET", "/api/meta")[2].getheader("Access-Control-Allow-Origin"))
        # Moderator actions need no body at all.
        conn = http.client.HTTPConnection("127.0.0.1", self.http.port, timeout=10)
        conn.request("POST", f"/api/admin/reports/{report_id}/approve", headers=self.admin_headers())
        self.assertEqual(conn.getresponse().status, 200)
        conn.close()

    def test_deleted_text_is_not_left_in_the_database_file(self):
        status, body, _ = self.upload(jpeg(textured(200, 300)), device="victim-device-XYZ123",
                                      description="SECRET-NAME-OF-VICTIM")
        self.assertEqual(status, 201, body)
        self.assertEqual(self.admin("POST", f"/api/admin/reports/{body['report_id']}/delete")[1]["issue_deleted"], True)
        self.assertTrue(server.wait_background())  # the WAL is emptied in the background (checkpoint_soon)
        data = b""
        for suffix in ("", "-wal"):
            if os.path.exists(server.DB_PATH + suffix):
                with open(server.DB_PATH + suffix, "rb") as f:
                    data += f.read()
        self.assertNotIn(b"SECRET-NAME-OF-VICTIM", data)
        self.assertNotIn(b"victim-device-XYZ123", data)


# ---------------------------------------------------------------- hardening

class HardeningTests(ServerCase):
    def raw_request(self, head, body=b""):
        """Send hand-made request bytes; returns the status line (b'' if the server hung up)."""
        s = socket.create_connection(("127.0.0.1", self.http.port), timeout=10)
        s.sendall(head.encode() + b"\r\n\r\n" + body)
        s.shutdown(socket.SHUT_WR)
        data = b""
        try:
            while chunk := s.recv(65536):
                data += chunk
        except OSError:
            pass
        s.close()
        return data.split(b"\r\n", 1)[0], data.rsplit(b"\r\n\r\n", 1)[-1]

    def test_bad_content_length_and_json(self):
        post = "POST /api/reports HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: "
        for length, code in (("-1", b"bad_length"), ("abc", b"bad_length"), (str(server.MAX_BODY + 1), b"too_large")):
            status, body = self.raw_request(post + length, b"{}")
            self.assertIn(b" 400 " if code == b"bad_length" else b" 413 ", status)
            self.assertIn(code, body)
        deep = b"[" * 200000 + b"]" * 200000
        signed_in = post.replace("Host: x\r\n", f"Host: x\r\nAuthorization: Bearer {self.token_for('device-0001')}\r\n")
        status, body = self.raw_request(signed_in + str(len(deep)), deep)
        self.assertIn(b" 400 ", status)
        self.assertIn(b"bad_json", body)

    def test_busy_when_all_photo_slots_are_taken(self):
        slots = threading.BoundedSemaphore(1)
        slots.acquire()
        with mock.patch.object(server, "PHOTO_SLOTS", slots), mock.patch.object(server, "PHOTO_WAIT", 0.2):
            status, body, _ = self.upload(jpeg(textured(200, 300)))
        self.assertEqual((status, body["error"]), (503, "busy"))
        slots.release()
        self.assertEqual(self.upload(jpeg(textured(200, 300)))[0], 201)
        self.assertTrue(server.PHOTO_SLOTS.acquire(timeout=0))  # the real slots were all given back
        server.PHOTO_SLOTS.release()

    def test_csv_cells_cannot_be_formulas(self):
        status, body, _ = self.upload(jpeg(textured(200, 300)), description='=HYPERLINK("http://evil.example","x")')
        self.assertEqual(status, 201, body)
        text = self.http.request("GET", "/api/issues.csv?status=all")[1].decode("utf-8-sig")
        self.assertIn(",\"'=HYPERLINK(", text)
        self.assertEqual(server.csv_text("-5 °C, icy"), "'-5 °C, icy")
        self.assertEqual(server.csv_text("Том нүх"), "Том нүх")

    def test_rejections_are_rough_and_forgotten(self):
        self.enable_ai()
        self.fake.verdict("reject", "person_main_subject")
        self.assertEqual(self.upload(jpeg(textured(200, 300)), lat=47.918512, lng=106.917049)[0], 422)
        (rej,) = self.rows("SELECT * FROM rejections")
        self.assertEqual((rej["lat"], rej["lng"], rej["device_id"]), (47.919, 106.917, "device-0001"))
        with server.db() as conn:
            for age in ({"hours": 25}, {"days": 31}):
                conn.execute("INSERT INTO rejections (created_at, reason, device_id, ip) VALUES (?, 'unclear', ?, ?)",
                             (server.ago_iso(**age), "old-device-01", "10.1.1.1"))
            server.purge_rejections(conn)
        rows = self.rows("SELECT device_id, ip FROM rejections ORDER BY created_at")
        self.assertEqual([tuple(r) for r in rows], [("", ""), ("device-0001", "127.0.0.1")])

    def test_failed_delete_is_retried_and_swept(self):
        name = server.write_upload(b"\xff\xd8\xff leftover", "jpg")
        path = os.path.join(server.UPLOAD_DIR, name)
        with mock.patch.object(server.os, "remove", side_effect=PermissionError(32, "in use")), \
                mock.patch.object(server.time, "sleep") as sleep, \
                mock.patch("builtins.print") as printed:
            self.assertFalse(server.remove_upload(name))
        self.assertEqual(sleep.call_count, 4)
        self.assertIn("could not delete", printed.call_args[0][0])
        self.assertTrue(os.path.exists(path))
        kept = server.write_upload(b"\xff\xd8\xff in use", "jpg")  # a file a report still uses
        with server.db() as conn:
            conn.execute("INSERT INTO issues (lat, lng, province, created_at, updated_at) VALUES (47.9, 106.9, 'x', 't', 't')")
            conn.execute("INSERT INTO reports (issue_id, photo, lat, lng, device_id, created_at) VALUES (1, ?, 47.9, 106.9, 'd', 't')",
                         (kept,))
        self.assertEqual(server.sweep_uploads(min_age=3600), 0)  # too new: may be an upload in progress
        with mock.patch("builtins.print"):
            self.assertEqual(server.sweep_uploads(min_age=0), 1)
        self.assertEqual(self.uploads(), [kept])

    def test_rate_limit_table_stays_bounded(self):
        limit = server.RateLimit(5, 0.05)
        for n in range(3000):
            limit.take(f"10.0.{n // 256}.{n % 256}")
        time.sleep(0.06)
        limit.take("one-more")
        self.assertEqual(list(limit.hits), ["one-more"])  # idle keys are forgotten
        with mock.patch.object(server.RateLimit, "MAX_KEYS", 100):
            busy = server.RateLimit(5, 3600)
            for n in range(1000):
                busy.add(f"key-{n}")
            self.assertEqual(len(busy.hits), 100)
            self.assertIn("key-999", busy.hits)
            self.assertTrue(busy.take("key-999") and not busy.exceeded("key-999"))

    @unittest.skipUnless(os.name == "nt", "Windows-only socket option")
    def test_second_server_cannot_share_the_port(self):
        first = server.Server(("127.0.0.1", 0), server.Handler)
        self.addCleanup(first.server_close)
        with self.assertRaises(OSError):
            server.Server(("127.0.0.1", first.server_address[1]), server.Handler)

    def test_without_opencv_the_ai_sees_no_metadata(self):
        self.enable_ai()
        original = jpeg(textured(300, 400), exif_app1())
        with mock.patch.object(imaging, "available", return_value=False):
            status, body, _ = self.upload(original)
        self.assertEqual((status, body["moderation"]), (201, "approved"))
        # stored without its metadata, not re-encoded (no OpenCV to do that)
        self.assertEqual(self.stored(body), imaging.strip_metadata(original, keep_orientation=True))
        sent = base64.b64decode(self.fake.requests[0]["body"]["messages"][0]["content"][0]["source"]["data"])
        self.assertNotIn(b"Exif", sent)
        self.assertNotIn(b"ZasyaTestCam", sent)
        self.assertEqual(sent, imaging.strip_metadata(original))

    def test_refusal_with_text_rejects_upload(self):
        self.enable_ai()
        self.fake.reply(200, message("I can't help with this image.", stop_reason="refusal"))
        status, body, _ = self.upload(jpeg(textured(300, 400)))
        self.assertEqual((status, body["error"], body["reason"]), (422, "photo_rejected", "inappropriate"))
        self.assertEqual(self.uploads(), [])


# ---------------------------------------------------------------- fix photos ("it's fixed")

class FixCase(ServerCase):
    def make_issue(self, n=0, reporters=1, size=(200, 300)):
        """An issue at UB, n km or so north, with `reporters` photos from different people."""
        lat = UB[0] + 0.01 * n
        status, body, _ = self.upload(jpeg(textured(*size, 10 * n + 1)), device=f"reporter-{n}-1", lat=lat)
        self.assertEqual(status, 201, body)
        issue = body["issue_id"]
        for k in range(2, reporters + 1):
            status, body, _ = self.upload(jpeg(textured(*size, 10 * n + k)), device=f"reporter-{n}-{k}", lat=lat,
                                          issue_id=issue)
            self.assertEqual(status, 201, body)
        return issue, lat

    def claimant(self, name, age_days=8):
        """An account of `age_days` days."""
        token = make_account(name)
        with server.db() as conn:
            conn.execute("UPDATE users SET created_at = ? WHERE username = ?", (server.ago_iso(days=age_days), name))
        return token

    def post_fix(self, issue_id, token, lat, photo=None, **kw):
        return self.http.request("POST", f"/api/issues/{issue_id}/fix",
                                 fix_body(photo or jpeg(textured(240, 320, 9)), lat=lat, **kw), bearer(token))

    def send_fix(self, issue_id, token, lat, photo=None, **kw):
        """A fix photo, stored; waits for the background AI comparison. Returns its id."""
        status, body, _ = self.post_fix(issue_id, token, lat, photo, **kw)
        self.assertEqual(status, 201, body)
        self.assertTrue(server.wait_background())
        return body["fix_id"]

    def claim(self, fix_id):
        return self.rows("SELECT * FROM fix_claims WHERE id = ?", fix_id)[0]

    def file(self, name):
        with open(os.path.join(server.UPLOAD_DIR, name), "rb") as f:
            return f.read()


def fix_answer(verdict="fixed", confidence=0.95, mn="Нүхийг засжээ.", en="The pothole was repaired."):
    return message(json.dumps({"verdict": verdict, "confidence": confidence, "reason_mn": mn, "reason_en": en}))


class FixPipelineTests(FixCase):
    """A fix photo goes through the pipeline of report photos except the hazard check (a repaired
    road shows no hazard): size limits, no metadata, the selfie rule, faces blurred."""

    def test_cleaned_and_blurred_like_a_report_photo(self):
        issue, lat = self.make_issue()
        original = jpeg(textured(900, 1200), exif_app1())
        passer_by = FractionDetector([(0.30, 0.30, 0.05, 0.06, 0.95)])
        with mock.patch.object(imaging, "_get_detector", return_value=passer_by):
            status, body, _ = self.post_fix(issue, self.claimant("fixer-a"), lat, original)
        self.assertEqual((status, body["status"], body["faces_blurred"]), (201, "pending", 1))
        claim = self.claim(body["fix_id"])
        data = self.file(claim["photo"])
        self.assertNotIn(b"Exif", data)
        self.assertNotIn(b"ZasyaTestCam", data)
        self.assertEqual(imaging.probe_dimensions(data), (1200, 900))
        self.assertTrue(claim["thumb"].endswith("_t.jpg"))
        self.assertNotIn(b"Exif", self.file(claim["thumb"]))
        self.assertEqual((claim["faces_blurred"], claim["accuracy"], claim["lat"]), (1, 6.0, lat))  # exact while waiting
        self.assertEqual(self.fake.requests, [])  # the AI check is off

    def test_selfie_rule_and_size_limits(self):
        issue, lat = self.make_issue()
        before = self.uploads()
        token = self.claimant("fixer-a")
        posing = FractionDetector([(0.40, 0.20, 0.15, 0.20, 0.95)])
        with mock.patch.object(imaging, "_get_detector", return_value=posing):
            status, body, _ = self.post_fix(issue, token, lat, jpeg(textured(900, 1200)))
        self.assertEqual((status, body["error"], body["reason"]), (422, "photo_rejected", "person_main_subject"))
        self.assertEqual(body["message"], moderation.REASON_MESSAGES["person_main_subject"])
        self.assertEqual(self.uploads(), before)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 0)
        (rej,) = self.rows("SELECT * FROM rejections")
        self.assertEqual((rej["reason"], rej["device_id"], rej["lat"]), ("person_main_subject", "fixer-phone-01",
                                                                         round(lat, 3)))
        with mock.patch.object(imaging, "decode", side_effect=AssertionError("decoded")):
            status, body, _ = self.post_fix(issue, token, lat, fake_jpeg_header(30000, 30000))
        self.assertEqual((status, body["error"]), (413, "photo_too_large"))
        slots = threading.BoundedSemaphore(1)
        slots.acquire()
        with mock.patch.object(server, "PHOTO_SLOTS", slots), mock.patch.object(server, "PHOTO_WAIT", 0.2):
            status, body, _ = self.post_fix(issue, token, lat)
        self.assertEqual((status, body["error"]), (503, "busy"))
        self.assertEqual(self.uploads(), before)
        self.assertEqual(self.post_fix(issue, token, lat)[0], 201)

    def test_no_hazard_check_only_the_comparison(self):
        issue, lat = self.make_issue()
        self.enable_ai()
        self.fake.verdict("reject", "not_a_hazard")  # what the photo check would say of a mended road
        with mock.patch.object(imaging, "_get_detector", return_value=FractionDetector([])):
            status, body, _ = self.post_fix(issue, self.claimant("fixer-a"), lat)
        self.assertEqual((status, body["status"]), (201, "pending"))
        self.assertTrue(server.wait_background())
        (req,) = self.fake.requests  # the comparison only, which can't read that answer: left for moderators
        self.assertEqual(req["body"]["system"], moderation.FIX_SYSTEM_PROMPT)
        self.assertEqual(tuple(self.rows("SELECT status, ai_verdict FROM fix_claims")[0]), ("pending", None))
        self.assertTrue(any("AI fix check failed, left for moderators" in line for line in LOG), LOG)

    def test_without_the_face_model_the_ai_finds_the_faces(self):
        """No YuNet model (OpenCV still there): as for report photos, the AI check finds the faces to
        blur, and its person_main_subject is the selfie rule; its hazard verdict is ignored."""
        issue, lat = self.make_issue()
        other, other_lat = self.make_issue(1)
        token = self.claimant("fixer-a")
        self.enable_ai()
        self.fake.verdict("reject", "not_a_hazard", [{"x": 100, "y": 120, "w": 150, "h": 150}])
        with mock.patch.object(imaging, "_get_detector", return_value=None):
            self.assertFalse(imaging.status()[1])
            status, body, _ = self.post_fix(issue, token, lat, jpeg(textured(900, 1200)))
            self.assertEqual((status, body["status"], body["faces_blurred"]), (201, "pending", 1), body)
            self.assertTrue(server.wait_background())
            self.assertEqual(self.fake.requests[0]["body"]["system"], moderation.SYSTEM_PROMPT)  # asked for the faces
            self.assertEqual(self.fake.requests[1]["body"]["system"], moderation.FIX_SYSTEM_PROMPT)
            self.assertEqual(self.claim(body["fix_id"])["faces_blurred"], 1)
            # someone posing: refused like a selfie, nothing stored
            self.fake.verdict("reject", "person_main_subject", [{"x": 300, "y": 200, "w": 500, "h": 600}])
            before = self.uploads()
            status, body, _ = self.post_fix(other, token, other_lat, jpeg(textured(900, 1200, 3)))
        self.assertEqual((status, body["error"], body["reason"]), (422, "photo_rejected", "person_main_subject"))
        self.assertEqual(self.uploads(), before)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims WHERE issue_id = ?", other)[0][0], 0)


class FixCheckTests(FixCase):
    """The AI compares a fix photo with the earlier ones (ZASYA_AI_CHECK) in the background; with
    ZASYA_AI_FIX_AUTO a sure "fixed" may approve it, every guard holding, until a moderator confirms."""

    def setUp(self):
        super().setUp()
        self.enable_admin()
        self.addCleanup(setattr, self.fake, "delay", 0)

    def auto(self, answer):
        self.enable_ai()
        os.environ["ZASYA_AI_FIX_AUTO"] = "on"
        self.fake.reply(200, answer)

    def test_off_without_the_switch(self):
        before, after = [(b"a", "image/jpeg")], (b"b", "image/jpeg")
        self.assertIsNone(moderation.compare_fix(before, after, 3).verdict)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test", "ANTHROPIC_BASE_URL": self.fake.url}):
            self.assertIsNone(moderation.compare_fix(before, after, 3).verdict)  # a key alone never turns it on
        issue, lat = self.make_issue()
        os.environ["ZASYA_AI_FIX_AUTO"] = "on"  # does nothing without the AI check
        fix_id = self.send_fix(issue, self.claimant("fixer-a"), lat)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual((self.claim(fix_id)["status"], self.claim(fix_id)["ai_verdict"]), ("pending", None))

    def test_request_shape(self):
        self.enable_ai()
        self.fake.reply(200, fix_answer("fixed", 0.93))
        photos = [jpeg(textured(100, 150, k)) for k in range(3)]
        result = moderation.compare_fix([(photos[0], "image/jpeg"), (photos[1], "image/png")], (photos[2], "image/jpeg"),
                                        44.4)
        self.assertEqual((result.verdict, result.confidence, result.reason_mn, result.reason_en, result.request_id),
                         ("fixed", 0.93, "Нүхийг засжээ.", "The pothole was repaired.", "req_test_1"))
        (req,) = self.fake.requests
        body = req["body"]
        self.assertEqual((body["model"], body["fallbacks"], body["max_tokens"], body["system"]),
                         ("claude-opus-5", "default", 2000, moderation.FIX_SYSTEM_PROMPT))
        self.assertIn("server-side-fallback-2026-07-01", {k.lower(): v for k, v in req["headers"].items()}["anthropic-beta"])
        self.assertEqual((body["thinking"], body["output_config"]["effort"]), ({"type": "adaptive"}, "low"))
        fmt = body["output_config"]["format"]
        self.assertEqual(set(fmt["schema"]["properties"]), {"verdict", "confidence", "reason_mn", "reason_en"})
        content = body["messages"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["text", "image", "image", "text", "image"])
        self.assertEqual(content[0]["text"], "Earlier photos of the reported problem, oldest first:")
        self.assertEqual(content[3]["text"], "New photo sent as proof that it was fixed. The sender was 44 m from "
                                             "the reported spot:")
        self.assertEqual([base64.b64decode(c["source"]["data"]) for c in content if c["type"] == "image"], photos)
        self.assertEqual([c["source"]["media_type"] for c in content if c["type"] == "image"],
                         ["image/jpeg", "image/png", "image/jpeg"])
        self.assertNotIn(chr(0x2014), moderation.FIX_SYSTEM_PROMPT)

    def test_answers_that_are_no_verdict(self):
        self.enable_ai()
        pair = ([(b"a", "image/jpeg")], (b"b", "image/jpeg"), 10)
        refusal = message("I can't compare these.", stop_reason="refusal")
        for status, answer in ((200, message("not json at all")), (200, refusal),
                               (200, fix_answer(confidence=float("nan"))), (200, fix_answer(verdict="maybe")),
                               (200, message(None, stop_reason="max_tokens")),
                               (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}})):
            self.fake.reply(status, answer)
            LOG.clear()
            self.assertIsNone(moderation.compare_fix(*pair).verdict, answer)
            self.assertTrue(any(line.startswith("AI fix check failed, left for moderators") for line in LOG), LOG)
        # out of range: kept within 0 to 1; reasons on one line, without em dashes, at most 300 characters
        self.fake.reply(200, fix_answer(confidence=1.7, mn="Засжээ " + chr(0x2014) + " шинэ\nасфальт",
                                        en="x" * 400))
        result = moderation.compare_fix(*pair)
        self.assertEqual((result.confidence, result.reason_mn, result.reason_en), (1.0, "Засжээ, шинэ асфальт", "x" * 300))
        self.fake.reply(200, fix_answer(confidence=-0.2))
        self.assertEqual(moderation.compare_fix(*pair).confidence, 0.0)

    def test_deadline(self):
        self.enable_ai()
        self.fake.delay = 5
        with mock.patch.multiple(moderation, ATTEMPT_TIMEOUT=1.0, DEADLINE=3.0, MIN_ATTEMPT=0.2):
            started = time.monotonic()
            result = moderation.compare_fix([(b"a", "image/jpeg")], (b"b", "image/jpeg"), 10)
        self.assertIsNone(result.verdict)
        self.assertEqual(len(self.fake.requests), 2)  # timed out, retried once, timed out again
        self.assertLess(time.monotonic() - started, 3.5)

    def test_verdict_shown_to_the_moderators(self):
        issue, lat = self.make_issue(reporters=2)
        self.enable_ai()
        self.fake.reply(200, fix_answer("not_fixed", 0.8, "Нүх хэвээр байна.", "The hole is still there."))
        fix_id = self.send_fix(issue, self.claimant("fixer-a"), lat)
        (req,) = self.fake.requests
        images = [c for c in req["body"]["messages"][0]["content"] if c["type"] == "image"]
        reports = self.rows("SELECT photo FROM reports ORDER BY id")
        self.assertEqual([base64.b64decode(c["source"]["data"]) for c in images],
                         [self.file(r["photo"]) for r in reports] + [self.file(self.claim(fix_id)["photo"])])
        (item,) = self.admin("GET", "/api/admin/queue?kind=fixes")[1]["items"]
        self.assertEqual(item["ai"], {"verdict": "not_fixed", "confidence": 0.8, "reason_mn": "Нүх хэвээр байна.",
                                      "reason_en": "The hole is still there."})
        self.assertEqual((item["status"], item["reviewed_by"]), ("pending", None))
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue}")[1]["status"], "open")

    def test_big_photos_go_as_thumbnails_and_missing_ones_are_left_out(self):
        issue, lat = self.make_issue(reporters=2, size=(900, 1200))
        first, second = self.rows("SELECT photo, thumb FROM reports ORDER BY id")
        self.assertEqual(server.ai_image(*first), (self.file(first["photo"]), "image/jpeg"))
        with mock.patch.object(server, "AI_MAX_RAW", os.path.getsize(os.path.join(server.UPLOAD_DIR, first["thumb"]))):
            self.assertEqual(server.ai_image(*first), (self.file(first["thumb"]), "image/jpeg"))
        with server.db() as conn:
            demo = server.create_demo_report(conn, report_body(seed.png("pothole", 1), device="demo-device-01",
                                                               lat=UB[0] + 0.05))
            photo = conn.execute("SELECT photo, thumb FROM reports WHERE id = ?", (demo["report_id"],)).fetchone()
        self.assertEqual(server.ai_image(*photo)[1], "image/png")
        for name in second:
            os.remove(os.path.join(server.UPLOAD_DIR, name))
        self.assertIsNone(server.ai_image(*second))
        self.enable_ai()
        self.fake.reply(200, fix_answer("unclear", 0.5))
        self.send_fix(issue, self.claimant("fixer-a"), lat)
        (req,) = self.fake.requests
        self.assertEqual(sum(c["type"] == "image" for c in req["body"]["messages"][0]["content"]), 2)  # 1 before + fix

    def test_skipped_when_two_are_running(self):
        issue, lat = self.make_issue()
        self.enable_ai()
        slots = threading.BoundedSemaphore(2)
        slots.acquire()
        slots.acquire()
        with mock.patch.object(server, "AI_FIX_SLOTS", slots):
            fix_id = self.send_fix(issue, self.claimant("fixer-a"), lat)
        self.assertEqual(self.fake.requests, [])
        self.assertIn("AI fix check skipped (busy), left for moderators", LOG)
        self.assertEqual(self.claim(fix_id)["status"], "pending")

    def test_auto_approve_waits_for_a_moderator_to_show_the_photo(self):
        issue, lat = self.make_issue()
        self.auto(fix_answer("fixed", 0.9))
        fix_id = self.send_fix(issue, self.claimant("fixer-a"), lat + 0.0003)  # about 33 m away, GPS good to 6 m
        claim = self.claim(fix_id)
        self.assertEqual((claim["status"], claim["reviewed_by"], claim["moderator_id"]), ("approved", "ai", None))
        self.assertTrue(claim["ai_approved_at"])
        self.assertEqual((claim["lat"], claim["distance_m"] + 6 < 50), (round(lat + 0.0003, 3), True))
        detail = self.http.request("GET", f"/api/issues/{issue}")[1]
        self.assertEqual((detail["status"], detail["fix_pending"], detail["after_photo"]), ("fixed", False, None))
        self.assertTrue(detail["fixed_at"])
        for name in (claim["photo"], claim["thumb"]):
            self.assertEqual(self.http.request("GET", f"/uploads/{name}")[0], 404)
        (item,) = self.admin("GET", "/api/admin/queue?kind=fixes")[1]["items"]
        self.assertEqual((item["fix_id"], item["status"], item["reviewed_by"], item["issue_status"]),
                         (fix_id, "approved", "ai", "fixed"))
        self.assertEqual(self.admin("GET", "/api/admin/summary")[1]["fixes"], 1)
        # a moderator confirms: the after photo is shown from now on
        status, body, _ = self.admin("POST", f"/api/admin/fixes/{fix_id}/approve")
        self.assertEqual((status, body["reviewed_by"], body["issue_status"]), (200, "moderator", "fixed"))
        detail = self.http.request("GET", f"/api/issues/{issue}")[1]
        self.assertEqual(detail["after_photo"]["photo_url"], f"/uploads/{claim['photo']}")
        self.assertEqual(self.http.request("GET", f"/uploads/{claim['photo']}")[0], 200)
        self.assertEqual(self.claim(fix_id)["ai_approved_at"], claim["ai_approved_at"])  # kept
        self.assertEqual(self.admin("GET", "/api/admin/queue?kind=fixes")[1]["items"], [])

    def test_left_for_the_moderators_unless_sure_and_close(self):
        sure = fix_answer("fixed", 0.99)
        cases = [("unsure", fix_answer("fixed", 0.89), 0.0001, {}), ("too far", sure, 0.0005, {}),  # ~55 m
                 ("not fixed", fix_answer("not_fixed", 0.99), 0.0001, {}), ("auto off", sure, 0.0001, {}),
                 ("rough GPS", sure, 0.0003, {"accuracy": 30}),  # ~33 m, but maybe 63 m
                 ("no accuracy", sure, 0.0001, {"accuracy": None}),
                 ("copied position", sure, 0.0, {})]  # exactly the issue's published coordinates
        for n, (name, answer, offset, extra) in enumerate(cases):
            issue, lat = self.make_issue(n)
            self.auto(answer)
            if name == "auto off":
                os.environ["ZASYA_AI_FIX_AUTO"] = "off"
            fix_id = self.send_fix(issue, self.claimant(f"fixer-{n}"), lat + offset, **extra)
            claim = self.claim(fix_id)
            self.assertEqual((claim["status"], claim["ai_approved_at"]), ("pending", None), name)
            self.assertIsNotNone(claim["ai_verdict"], name)
            self.assertEqual(self.http.request("GET", f"/api/issues/{issue}")[1]["status"], "open", name)

    def test_guards_on_the_claimant_and_the_issue(self):
        issue, lat = self.make_issue()
        token = self.claimant("fixer-a")
        fix_id = self.send_fix(issue, token, lat + 0.0001)  # about 11 m away, GPS good to 6 m
        user = self.rows("SELECT id FROM users WHERE username = 'fixer-a'")[0][0]
        sure = moderation.FixCheck("fixed", 0.95)

        def allowed():
            with server.db() as conn:
                return server.ai_may_approve(conn, conn.execute("SELECT * FROM fix_claims WHERE id = ?",
                                                                (fix_id,)).fetchone(), sure)

        def edit(sql, *args):
            with server.db() as conn:
                conn.execute(sql, args)

        self.assertTrue(allowed())
        self.assertFalse(server.ai_fix_auto())  # the guards decide only with the switch on (check_fix_claim)
        # the issue hidden, or no longer open
        for change, undo in (("UPDATE issues SET hidden = 1 WHERE id = ?", "UPDATE issues SET hidden = 0 WHERE id = ?"),
                             ("UPDATE issues SET status = 'fixed' WHERE id = ?",
                              "UPDATE issues SET status = 'open' WHERE id = ?")):
            edit(change, issue)
            self.assertFalse(allowed(), change)
            edit(undo, issue)
        self.assertTrue(allowed())
        # the GPS accuracy unknown, or too rough for 50 m
        claim = self.claim(fix_id)
        for accuracy in (None, 50 - claim["distance_m"] + 0.5):
            edit("UPDATE fix_claims SET accuracy = ? WHERE id = ?", accuracy, fix_id)
            self.assertFalse(allowed(), accuracy)
        edit("UPDATE fix_claims SET accuracy = ? WHERE id = ?", 50 - claim["distance_m"] - 0.5, fix_id)
        self.assertTrue(allowed())
        edit("UPDATE fix_claims SET accuracy = 6 WHERE id = ?", fix_id)
        # a position copied from the public data: the issue's, or one of its reports'
        report_id = self.rows("SELECT id FROM reports WHERE issue_id = ?", issue)[0][0]
        edit("UPDATE reports SET lat = ?, lng = ? WHERE id = ?", lat + 0.0002, UB[1] + 0.0002, report_id)
        for position in ((lat, UB[1]), (lat + 0.0002, UB[1] + 0.0002)):
            edit("UPDATE fix_claims SET lat = ?, lng = ? WHERE id = ?", *position, fix_id)
            self.assertFalse(allowed(), position)
        edit("UPDATE fix_claims SET lat = ?, lng = ? WHERE id = ?", claim["lat"], claim["lng"], fix_id)
        self.assertTrue(allowed())
        for change, undo in (
                ("UPDATE users SET banned = 1 WHERE id = ?", "UPDATE users SET banned = 0 WHERE id = ?"),
                ("UPDATE users SET is_reviewer = 1 WHERE id = ?", "UPDATE users SET is_reviewer = 0 WHERE id = ?")):
            edit(change, user)
            self.assertFalse(allowed(), change)
            edit(undo, user)
        edit("UPDATE users SET created_at = ? WHERE id = ?", server.ago_iso(days=3), user)
        self.assertFalse(allowed())  # a new account
        edit("UPDATE users SET created_at = ? WHERE id = ?", server.ago_iso(days=8), user)
        self.assertTrue(allowed())
        # a fix photo of this account rejected within 30 days
        other, other_lat = self.make_issue(1)
        edit("""INSERT INTO fix_claims (issue_id, user_id, lat, lng, status, reject_reason, reviewed_by, reviewed_at,
                                        created_at) VALUES (?, ?, 47.9, 106.9, 'rejected', 'unclear', 'moderator', ?, ?)""",
             other, user, server.ago_iso(days=29), server.ago_iso(days=29))
        self.assertFalse(allowed())
        edit("UPDATE fix_claims SET reviewed_at = ? WHERE status = 'rejected'", server.ago_iso(days=31))
        self.assertTrue(allowed())
        # three approvals by the AI in 24 hours already
        for k in range(3):
            self.assertTrue(allowed(), k)
            edit("""INSERT INTO fix_claims (issue_id, user_id, lat, lng, status, reviewed_by, reviewed_at, ai_approved_at,
                                            created_at) VALUES (?, ?, 47.9, 106.9, 'reopened', 'ai', ?, ?, ?)""",
                 other, user, server.now_iso(), server.ago_iso(hours=23), server.now_iso())
        self.assertFalse(allowed())
        edit("UPDATE fix_claims SET ai_approved_at = ? WHERE status = 'reopened'", server.ago_iso(hours=25))
        self.assertTrue(allowed())
        # someone reported the problem again after the fix photo was taken
        edit("UPDATE reports SET created_at = ?", server.ago_iso(minutes=10))
        edit("UPDATE fix_claims SET created_at = ? WHERE id = ?", server.ago_iso(minutes=5), fix_id)
        self.assertTrue(allowed())
        self.assertEqual(self.upload(jpeg(textured(200, 300, 77)), device="reporter-late", lat=lat,
                                     issue_id=issue)[0], 201)
        self.assertFalse(allowed())

    def test_a_moderator_decision_first_is_never_overridden(self):
        issue, lat = self.make_issue()
        self.auto(fix_answer("fixed", 0.99))
        self.fake.delay = 1.5
        status, body, _ = self.post_fix(issue, self.claimant("fixer-a"), lat + 0.0001)
        self.assertEqual(status, 201, body)
        status, out, _ = self.admin("POST", f"/api/admin/fixes/{body['fix_id']}/reject", body={"reason": "not_fixed"})
        self.assertEqual((status, out["status"]), (200, "rejected"))
        self.assertTrue(server.wait_background())
        claim = self.claim(body["fix_id"])
        self.assertEqual((claim["status"], claim["reviewed_by"], claim["ai_approved_at"]), ("rejected", "moderator", None))
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue}")[1]["status"], "open")

    def test_deleting_the_account_after_an_ai_approval_reopens_the_issue(self):
        issue, lat = self.make_issue()
        self.auto(fix_answer("fixed", 0.97))
        fix_id = self.send_fix(issue, self.claimant("fixer-a"), lat + 0.0001)
        files = [name for name in (self.claim(fix_id)["photo"], self.claim(fix_id)["thumb"]) if name]
        self.assertEqual(self.http.request("GET", f"/api/issues/{issue}")[1]["status"], "fixed")
        user = self.rows("SELECT id FROM users WHERE username = 'fixer-a'")[0][0]
        with server.DB_LOCK, server.db() as conn:
            gone = server.delete_user_rows(conn, user)
        server.remove_files(*gone)
        detail = self.http.request("GET", f"/api/issues/{issue}")[1]
        self.assertEqual((detail["status"], detail["fixed_at"]), ("open", None))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM fix_claims")[0][0], 0)
        self.assertEqual(set(files) & set(self.uploads()), set())


# ---------------------------------------------------------------- startup without optional packages

class StartupTests(unittest.TestCase):
    def start(self, blocked, extra_env=None):
        port = free_port()
        data = tempfile.mkdtemp(dir=TMP)
        boot = (
            "import sys, runpy\n"
            f"for name in {blocked!r}: sys.modules[name] = None\n"
            f"sys.path.insert(0, {SERVER_DIR!r})\n"
            f"sys.argv = ['server.py', '--host', '127.0.0.1', '--port', '{port}', '--seed-demo']\n"
            f"runpy.run_path({os.path.join(SERVER_DIR, 'server.py')!r}, run_name='__main__')\n"
        )
        env = {**os.environ, "ZASYA_DATA": data, "PYTHONIOENCODING": "utf-8", **(extra_env or {})}
        proc = subprocess.Popen([sys.executable, "-c", boot], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        self.addCleanup(proc.kill)
        deadline = time.time() + 60
        while time.time() < deadline:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", "/api/meta")
                meta = json.loads(conn.getresponse().read())
                return proc, port, meta, data
            except OSError:  # not listening yet, or still starting (a timeout): the socket is closed below
                if proc.poll() is not None:
                    self.fail("server exited:\n" + proc.stdout.read())
                time.sleep(0.2)
            finally:
                conn.close()
        self.fail("server did not start")

    def output(self, proc):
        proc.kill()
        return proc.communicate()[0]

    def test_starts_without_optional_packages(self):
        proc, port, meta, data = self.start(["cv2", "numpy", "anthropic", "pydantic"])
        self.assertEqual(meta["moderation"], {"ai_check": False, "face_blur": False, "close_faces": False})
        self.assertEqual(meta["stats"]["open"] + meta["stats"]["fixed"], len(seed.DEMO))
        photo = json.dumps(report_body(png(textured(100, 150))))
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/reports", photo, {"Content-Type": "application/json"})
        res = conn.getresponse()
        self.assertEqual((res.status, json.loads(res.read())["error"]), (401, "auth_required"))
        token = make_account("startup-user", db_path=os.path.join(data, "zasya.db"))
        conn.request("POST", "/api/reports", photo, {"Content-Type": "application/json", **bearer(token)})
        res = conn.getresponse()
        body = json.loads(res.read())
        conn.close()
        self.assertEqual((res.status, body["moderation"], body["faces_blurred"]), (201, "skipped", 0))
        self.assertTrue(body["issue"]["reports"][0]["photo_url"].endswith(".png"))
        out = self.output(proc)
        self.assertIn("AI photo check  OFF", out)
        self.assertIn("AI fix check    OFF  off: moderators review every fix photo", out)
        self.assertIn("Photo cleanup   OFF", out)
        self.assertIn("WARNING", out)

    def test_startup_log_with_everything_on(self):
        company = os.path.join(tempfile.mkdtemp(dir=TMP), "company.txt")
        with open(company, "w", encoding="utf-8") as f:
            f.write("COMPANY_NAME_MN=Жишээ ХХК\nCOMPANY_NAME_EN=Jishee LLC\nCOMPANY_REGISTER=1234567\n"
                    "COMPANY_ADDRESS_MN=Улаанбаатар\nCOMPANY_ADDRESS_EN=Ulaanbaatar\nCOMPANY_PHONE=+976 9911 2233\n")
        proc, port, meta, data = self.start([], {"ANTHROPIC_API_KEY": "test", "ZASYA_AI_CHECK": "on",
                                                 "ZASYA_ADMIN_TOKEN": ADMIN, "ZASYA_PUBLIC_URL": "https://zasya.example/",
                                                 "ZASYA_CONTACT_EMAIL": "help@zasya.example",
                                                 "ZASYA_FLAGS_TO_HIDE": "2", "ZASYA_COMPANY": company})
        self.assertEqual(meta["company"]["name_en"], "Jishee LLC")
        self.assertEqual(meta["moderation"], {"ai_check": True, "face_blur": True, "close_faces": True})
        self.assertNotIn("flags_to_hide", meta)
        out = self.output(proc)
        self.assertIn("AI photo check  on   claude-opus-5", out)
        self.assertIn("AI fix check    on   compares fix photos with earlier photos; auto-approve off: "
                      "moderators decide", out)
        self.assertIn("Selfie rule     on   photos with a face over 8% of the picture's shorter side are refused", out)
        self.assertIn("Face blurring   on   YuNet face detector + faces found by the AI check", out)
        self.assertIn("Email           OFF  SMTP not configured", out)
        self.assertIn("Public URL      on   https://zasya.example (the address in email links)", out)
        self.assertIn("Company         on   Jishee LLC", out)
        self.assertIn("Moderator page  OFF  no moderator account yet: create one with  "
                      f"{server.START_COMMAND} --create-moderator", out)
        self.assertIn("NOTE: ZASYA_ADMIN_TOKEN is no longer used", out)  # retired: said once, never printed
        # retired too: flags never hide a photo, moderators decide
        notes = [line for line in out.splitlines() if "ZASYA_FLAGS_TO_HIDE" in line]
        self.assertEqual(len(notes), 1, out)
        self.assertTrue(notes[0].startswith("NOTE: ZASYA_FLAGS_TO_HIDE is no longer used"), notes)
        self.assertNotIn("WARNING", out)
        self.assertNotIn(ADMIN, out)

    def test_ai_fix_check_row(self):
        use_data_dir(tempfile.mkdtemp(dir=TMP))
        on = {"ANTHROPIC_API_KEY": "test", "ZASYA_AI_CHECK": "on"}
        cases = (({}, "AI fix check    OFF  off: moderators review every fix photo"),
                 (on, "AI fix check    on   compares fix photos with earlier photos; auto-approve off: moderators decide"),
                 ({**on, "ZASYA_AI_FIX_AUTO": "on"}, "AI fix check    on   compares fix photos with earlier photos; "
                                                     "auto-approve on (fixed, 90% sure, within 50 m; moderators confirm)"),
                 ({"ZASYA_AI_FIX_AUTO": "on"}, "AI fix check    OFF  off: moderators review every fix photo"))
        for env, line in cases:
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"ZASYA_PUBLIC_URL": "http://192.168.1.20:8000", **env}), \
                    contextlib.redirect_stdout(out):
                server.startup_report(8123)
            rows = [r for r in out.getvalue().splitlines() if "AI fix check" in r]
            self.assertEqual(rows, ["  " + line], env)

    def test_startup_log_counts_moderators_and_warns_about_links(self):
        data = tempfile.mkdtemp(dir=TMP)
        with mock.patch.object(server, "DATA_DIR", data), \
                mock.patch.object(server, "UPLOAD_DIR", os.path.join(data, "uploads")), \
                mock.patch.object(server, "DB_PATH", os.path.join(data, "zasya.db")):
            server.init_db()
            make_account("mod-one", role="moderator", db_path=server.DB_PATH)
        proc, port, meta, data = self.start([], {"ZASYA_DATA": data})
        out = self.output(proc)
        self.assertIn(f"Moderator page  on   http://localhost:{port}/admin.html (1 moderator account)", out)
        self.assertIn(f"Public URL      OFF  not set: email links point to http://localhost:{port}", out)
        self.assertIn("WARNING: set ZASYA_PUBLIC_URL", out)
        self.assertNotIn("ZASYA_ADMIN_TOKEN", out)
        self.assertNotIn("ZASYA_FLAGS_TO_HIDE", out)  # the note only while the old setting is there


if __name__ == "__main__":
    unittest.main()
