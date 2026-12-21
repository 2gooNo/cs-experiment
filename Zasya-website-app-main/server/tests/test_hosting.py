"""Tests for running Zasya on a hosting platform such as Railway: ZASYA_TRUSTED_PROXIES=* behind the
platform's proxy and ZASYA_CLIENT_IP_HEADER=X-Real-IP (client networks, sign-in limits and lockout, the
Secure __Host- cookie, the request log), GET /healthz, the daily database backups (ZASYA_BACKUP_KEEP)
and --backup, email through Resend's HTTPS API (Railway's Hobby plan blocks SMTP), ZASYA_PHOTO_SLOTS,
the container's switch from root to its own user (ZASYA_RUN_AS), its refusal to run without a volume
(ZASYA_REQUIRE_VOLUME), SIGTERM, and a start the way the container starts (environment variables only,
PORT, an empty data folder).

Run from the project root:
    server\\.venv\\Scripts\\python.exe -m unittest discover -s server\\tests -p test_hosting.py -v

Standard library only, so it also runs with a plain python.exe. All data goes to a temp directory;
the real config.env is never read.
"""

import contextlib
import http.client
import io
import json
import os
import re
import shlex
import shutil
import signal
import smtplib
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

TMP = tempfile.mkdtemp(prefix="zasya-hosting-test-")
SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NO_CONFIG = os.path.join(TMP, "no-config.env")  # never load the real config.env

# Settings must be in place before server.py is imported (it reads some at import time).
os.environ["ZASYA_DATA"] = os.path.join(TMP, "data")
os.environ["ZASYA_CONFIG"] = NO_CONFIG
for _key in ("ANTHROPIC_API_KEY", "ZASYA_AI_CHECK", "ZASYA_ADMIN_TOKEN", "ZASYA_PUBLIC_URL", "ZASYA_COOKIE_SECURE",
             "ZASYA_TRUSTED_PROXIES", "ZASYA_SMTP_HOST", "ZASYA_SMTP_PORT", "ZASYA_SMTP_USER",
             "ZASYA_SMTP_PASSWORD", "ZASYA_SMTP_FROM", "ZASYA_SMTP_SECURITY", "ZASYA_CONTACT_EMAIL",
             "ZASYA_TILE_URL", "ZASYA_TILE_ATTRIBUTION", "ZASYA_BACKUP_KEEP", "ZASYA_PHOTO_SLOTS",
             "ZASYA_RUN_AS", "ZASYA_RESEND_API_KEY", "ZASYA_RESEND_FROM", "ZASYA_CLIENT_IP_HEADER",
             "ZASYA_REQUIRE_VOLUME", "RAILWAY_VOLUME_MOUNT_PATH", "PORT", "ZASYA_AI_FIX_AUTO"):
    os.environ.pop(_key, None)
sys.path.insert(0, SERVER_DIR)

import auth  # noqa: E402
import mailer  # noqa: E402
import server  # noqa: E402

PW = "Zasya-Test-2026!"
SQLITE_MAGIC = b"SQLite format 3\x00"


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


def use_data_dir(path):
    server.DATA_DIR = path
    server.UPLOAD_DIR = os.path.join(path, "uploads")
    server.DB_PATH = os.path.join(path, "zasya.db")
    server.init_db()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def query(path, sql, *args):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql, args).fetchall()


class TestServer:
    """server.Handler on an ephemeral port."""

    def __init__(self):
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def request(self, method, path, body=None, headers=None):
        """-> (status, JSON or raw body, response). `headers` may be a list of (name, value) pairs,
        to send the same header twice."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            data = json.dumps(body).encode() if body is not None else b""
            conn.putrequest(method, path, skip_accept_encoding=True)
            pairs = list(headers.items()) if isinstance(headers, dict) else list(headers or [])
            for name, value in [("Content-Type", "application/json"), ("Content-Length", str(len(data)))] + pairs:
                conn.putheader(name, value)
            conn.endheaders(data or None)
            res = conn.getresponse()
            payload = res.read()
        finally:
            conn.close()
        ctype = res.getheader("Content-Type") or ""
        return res.status, (json.loads(payload) if ctype.startswith("application/json") and payload else payload), res

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class HostingCase(unittest.TestCase):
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
        self.addCleanup(setattr, server, "TRUSTED_PROXIES", [])
        self.mails, self.log = [], []
        for patcher in (
            mock.patch.object(auth, "PBKDF2_ITERATIONS", 1000),  # the real 600,000 is slow on purpose
            mock.patch.object(mailer, "deliver", lambda to, subject, body: self.mails.append(to)),
            # the request log: (address, line), and nothing printed
            mock.patch.object(server.Handler, "log_message",
                              lambda handler, fmt, *a: self.log.append((handler.address_string(), fmt % a))),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def post(self, path, body, headers=None):
        out = self.http.request("POST", path, body, headers)
        server.wait_background()  # emails go out in the background
        return out

    def account(self, username="Bat"):
        with server.DB_LOCK, server.db() as conn:
            auth.create_user(conn, username, f"{username.lower()}@example.mn", auth.hash_password(PW),
                             verified=True, terms_accepted=True)

    def login(self, identifier="Bat", password=PW, headers=None, client="app"):
        return self.post("/api/auth/login", {"identifier": identifier, "password": password, "client": client},
                         headers)


# ---------------------------------------------------------------- ZASYA_TRUSTED_PROXIES=*

class TrustAnyPeerTests(HostingCase):
    """Behind Railway's edge proxy, whose addresses aren't published: '*' trusts the connecting peer
    as the proxy, and only it, so the right-most X-Forwarded-For address is the client."""

    def setUp(self):
        super().setUp()
        server.TRUSTED_PROXIES = server.parse_networks("*")

    def reset_request(self, forwarded):
        headers = [("X-Forwarded-For", value) for value in forwarded]
        return self.post("/api/auth/password-reset/request", {"email": "someone@example.mn"}, headers)[0]

    def counted(self, limit):
        return {key: len(hits) for key, hits in limit.hits.items()}

    def test_star_is_read_from_the_setting(self):
        self.assertEqual(server.parse_networks("*"), [server.ANY_PEER])
        self.assertEqual(server.parse_networks(" * , 10.20.0.0/16 "),
                         [server.ANY_PEER, server.ipaddress.ip_network("10.20.0.0/16")])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(server.parse_networks("**, 10.0.0.300"), [])
        self.assertEqual(err.getvalue().count("WARNING: ZASYA_TRUSTED_PROXIES"), 2)
        # '*' trusts any connection as the proxy, but never an address inside X-Forwarded-For
        addr = server.parse_ip("198.51.100.1")
        self.assertTrue(server.trusted_peer(addr))
        self.assertFalse(server.trusted_hop(addr))
        self.assertFalse(server.trusted_peer(None))

    def test_the_right_most_forwarded_address_is_the_client(self):
        """What a client writes into X-Forwarded-For lands to the left of the address the proxy
        adds: changing it gains nothing."""
        for n in range(5):
            self.assertEqual(self.reset_request([f"198.51.100.{n}, 203.0.113.7"]), 200)
        self.assertEqual(self.reset_request(["6.6.6.6, 203.0.113.7"]), 429)  # 5 per hour and network
        self.assertEqual(self.reset_request(["203.0.113.8"]), 200)          # another network
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"203.0.113.7": 5, "203.0.113.8": 1})

    def test_a_header_line_of_the_clients_own_comes_first(self):
        """A proxy that adds its own X-Forwarded-For line instead of extending the client's: the
        lines count as one list, so the client's line can't take the place of the proxy's."""
        for n in range(5):
            self.assertEqual(self.reset_request([f"10.9.9.{n}", "203.0.113.9"]), 200)
        self.assertEqual(self.reset_request(["10.9.9.99", "203.0.113.9"]), 429)
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"203.0.113.9": 5})

    def test_unreadable_or_missing_header_counts_the_proxy(self):
        self.assertEqual(self.reset_request(["not-an-ip"]), 200)
        self.assertEqual(self.reset_request([]), 200)
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"127.0.0.1": 2})

    def test_listed_proxies_are_still_skipped(self):
        """'*' with a listed network (a proxy chain): listed hops are skipped, the next one is the client."""
        server.TRUSTED_PROXIES = server.parse_networks("*, 10.20.0.0/16")
        self.assertEqual(self.reset_request(["6.6.6.6, 198.51.100.200, 10.20.3.4"]), 200)
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"198.51.100.200": 1})

    def test_ipv6_clients_count_per_64(self):
        self.assertEqual(self.reset_request(["2001:db8:1:2::5"]), 200)
        self.assertEqual(self.reset_request(["2001:db8:1:2:ffff::9"]), 200)
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"2001:db8:1:2::/64": 2})

    def test_failed_sign_ins_are_limited_per_client_network(self):
        self.account()
        for n in range(20):  # 20 names guessed from one network, with a different forged prefix each time
            status = self.login(f"name{n}", "Wrong-pass-1", {"X-Forwarded-For": f"10.0.{n}.1, 203.0.113.20"})[0]
            self.assertEqual(status, 401)
        status, body, _ = self.login(headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.20"})
        self.assertEqual((status, body["error"]), (429, "rate_limited"))  # even the right password, from there
        self.assertEqual(self.login(headers={"X-Forwarded-For": "203.0.113.21"})[0], 200)  # another network

    def test_account_lockout_through_the_proxy(self):
        """The lockout is per account: changing networks doesn't help a guesser."""
        self.account()
        statuses = [self.login("Bat", f"Wrong-{n}", {"X-Forwarded-For": f"203.0.113.{30 + n}"})[0] for n in range(5)]
        self.assertEqual(statuses, [401] * 4 + [423])
        self.assertEqual(self.login(headers={"X-Forwarded-For": "203.0.113.99"})[0], 423)

    def test_secure_host_cookie_over_https_through_the_proxy(self):
        self.account()
        https = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.40"}
        status, body, res = self.login(headers=https, client="web")
        self.assertEqual(status, 200)
        self.assertEqual(res.getheader("Strict-Transport-Security"), "max-age=31536000")
        cookie = res.getheader("Set-Cookie")
        name, _, rest = cookie.partition("=")
        self.assertEqual(name, "__Host-zasya_session")
        token = rest.split(";")[0]
        self.assertIn("; Secure", cookie)
        self.assertIn("; Path=/", cookie)
        self.assertNotIn("Domain", cookie)
        sent = {"Cookie": f"__Host-zasya_session={token}"}
        status, me, _ = self.http.request("GET", "/api/auth/me", headers={**sent, **https})
        self.assertEqual((status, me["user"]["username"], me["csrf_token"]), (200, "Bat", body["csrf_token"]))
        # The same cookie on a plain-HTTP request doesn't count (the platform always says https)
        self.assertEqual(self.http.request("GET", "/api/auth/me", headers=sent)[0], 401)
        # Plain HTTP through the proxy: an ordinary cookie
        res = self.login(headers={"X-Forwarded-For": "203.0.113.41"}, client="web")[2]
        self.assertTrue(res.getheader("Set-Cookie").startswith("zasya_session="))
        self.assertNotIn("Secure", res.getheader("Set-Cookie"))
        self.assertIsNone(res.getheader("Strict-Transport-Security"))

    def test_without_a_trusted_proxy_the_headers_are_ignored(self):
        server.TRUSTED_PROXIES = []
        self.account()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            res = self.login(headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.50"}, client="web")[2]
            self.assertEqual(self.reset_request(["203.0.113.51"]), 200)
        self.assertTrue(res.getheader("Set-Cookie").startswith("zasya_session="))
        self.assertIsNone(res.getheader("Strict-Transport-Security"))  # anyone can write that header
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"127.0.0.1": 1})

    def test_request_log_shows_the_client_not_the_proxy(self):
        self.http.request("GET", "/healthz", headers={"X-Forwarded-For": "198.51.100.5, 203.0.113.77"})
        server.TRUSTED_PROXIES = []
        self.http.request("GET", "/healthz", headers={"X-Forwarded-For": "203.0.113.78"})
        self.assertEqual([address for address, line in self.log if "/healthz" in line], ["203.0.113.77", "127.0.0.1"])

    def test_startup_log_warns_about_star(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            server.startup_report(8000)
        self.assertIn("NOTE: ZASYA_TRUSTED_PROXIES=* trusts whatever connects to this server as a reverse proxy",
                      out.getvalue())
        self.assertIn("Client IPs taken from X-Forwarded-For set by *", out.getvalue())
        server.TRUSTED_PROXIES = server.parse_networks("127.0.0.1")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            server.startup_report(8000)
        self.assertNotIn("ZASYA_TRUSTED_PROXIES=*", out.getvalue())

    def test_platform_hops_after_the_client_are_counted_without_help(self):
        """What Railway was seen to send: X-Forwarded-For = [client, a hop of its own] (an internal
        100.64.x.x address, or a CDN's public one). '*' alone takes the right-most address, the hop,
        so different visitors share one key; listing the internal network skips that hop (a public
        CDN hop needs ZASYA_CLIENT_IP_HEADER, ClientIpHeaderTests)."""
        self.assertEqual(self.reset_request(["203.0.113.5, 100.64.0.7"]), 200)
        self.assertEqual(self.reset_request(["198.51.100.9, 100.64.0.7"]), 200)
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"100.64.0.7": 2})
        server.EMAIL_REQUEST_LIMIT.hits.clear()
        server.TRUSTED_PROXIES = server.parse_networks("*, 100.64.0.0/10")
        self.assertEqual(self.reset_request(["203.0.113.5, 100.64.0.7"]), 200)
        self.assertEqual(self.reset_request(["198.51.100.9, 100.64.0.8"]), 200)
        self.assertEqual(self.counted(server.EMAIL_REQUEST_LIMIT), {"203.0.113.5": 1, "198.51.100.9": 1})


class ClientIpHeaderTests(HostingCase):
    """ZASYA_CLIENT_IP_HEADER=X-Real-IP (Railway's documented client-IP header, set by its edge):
    the client even when X-Forwarded-For ends with a hop of the platform's own."""

    def setUp(self):
        super().setUp()
        server.TRUSTED_PROXIES = server.parse_networks("*, 100.64.0.0/10")
        patcher = mock.patch.object(server, "CLIENT_IP_HEADER", "X-Real-IP")
        patcher.start()
        self.addCleanup(patcher.stop)

    def reset_request(self, real_ip=(), forwarded=()):
        headers = [("X-Real-IP", value) for value in real_ip] + [("X-Forwarded-For", value) for value in forwarded]
        return self.post("/api/auth/password-reset/request", {"email": "someone@example.mn"}, headers)[0]

    def counted(self):
        return {key: len(hits) for key, hits in server.EMAIL_REQUEST_LIMIT.hits.items()}

    def test_every_railway_shape_counts_the_visitor(self):
        for real, fwd in (("203.0.113.5", "203.0.113.5, 100.64.0.7"),       # an internal hop
                          ("203.0.113.5", "203.0.113.5, 167.82.231.36"),    # a CDN hop
                          ("198.51.100.9", "198.51.100.9, 167.82.231.36"),  # another visitor, same hop
                          ("198.51.100.9", "198.51.100.9")):
            self.assertEqual(self.reset_request([real], [fwd]), 200)
        self.assertEqual(self.counted(), {"203.0.113.5": 2, "198.51.100.9": 2})

    def test_one_visitor_reaches_the_limit_alone(self):
        for n in range(5):  # whatever else the forwarded chain says
            self.assertEqual(self.reset_request(["203.0.113.5"], [f"10.0.0.{n}, 167.82.231.36"]), 200)
        self.assertEqual(self.reset_request(["203.0.113.5"], ["6.6.6.6"]), 429)
        self.assertEqual(self.reset_request(["198.51.100.9"], ["203.0.113.5, 167.82.231.36"]), 200)  # others go on

    def test_a_clients_own_line_comes_first(self):
        """Should a client's own X-Real-IP line get through next to the proxy's, the proxy's (the
        last) counts: the client can't pick its address."""
        for n in range(5):
            self.assertEqual(self.reset_request([f"10.9.9.{n}", "203.0.113.9"]), 200)
        self.assertEqual(self.reset_request(["10.9.9.99", "203.0.113.9"]), 429)
        self.assertEqual(self.counted(), {"203.0.113.9": 5})

    def test_missing_unreadable_or_internal_header_falls_back_to_x_forwarded_for(self):
        self.assertEqual(self.reset_request([], ["203.0.113.21, 100.64.0.7"]), 200)
        self.assertEqual(self.reset_request(["unknown"], ["203.0.113.22, 100.64.0.7"]), 200)
        self.assertEqual(self.reset_request(["100.64.3.3"], ["203.0.113.23, 100.64.0.7"]), 200)
        self.assertEqual(self.reset_request([""], []), 200)  # nothing at all: the proxy itself
        self.assertEqual(self.counted(), {"203.0.113.21": 1, "203.0.113.22": 1, "203.0.113.23": 1, "127.0.0.1": 1})

    def test_ipv6_visitor_counts_per_64(self):
        self.assertEqual(self.reset_request(["2001:db8:5:6::1"], ["2001:db8:5:6::1, 100.64.0.7"]), 200)
        self.assertEqual(self.reset_request(["2001:db8:5:6:ffff::2"]), 200)
        self.assertEqual(self.counted(), {"2001:db8:5:6::/64": 2})

    def test_failed_sign_ins_are_limited_per_visitor(self):
        self.account()
        for n in range(20):
            self.assertEqual(self.login(f"name{n}", "Wrong-pass-1",
                                        [("X-Real-IP", "203.0.113.20"), ("X-Forwarded-For", f"10.0.{n}.1")])[0], 401)
        status, body, _ = self.login(headers={"X-Real-IP": "203.0.113.20"})
        self.assertEqual((status, body["error"]), (429, "rate_limited"))
        self.assertEqual(self.login(headers={"X-Real-IP": "203.0.113.21",
                                             "X-Forwarded-For": "203.0.113.21, 100.64.0.7"})[0], 200)

    def test_ignored_without_a_trusted_proxy(self):
        server.TRUSTED_PROXIES = []
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.reset_request(["203.0.113.5"], ["203.0.113.6"]), 200)
        self.assertEqual(self.counted(), {"127.0.0.1": 1})

    def test_request_log_shows_the_visitor(self):
        self.http.request("GET", "/healthz", headers={"X-Real-IP": "203.0.113.77",
                                                      "X-Forwarded-For": "203.0.113.77, 167.82.231.36"})
        self.assertEqual([address for address, line in self.log if "/healthz" in line], ["203.0.113.77"])

    def test_setting_and_startup_log(self):
        self.assertEqual(server.parse_header_name(" X-Real-IP "), "X-Real-IP")
        self.assertEqual(server.parse_header_name(""), "")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(server.parse_header_name("X-Real-IP: 1.2.3.4"), "")
        self.assertIn("WARNING: ZASYA_CLIENT_IP_HEADER", err.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            server.startup_report(8000)
        self.assertIn("as a reverse proxy: the X-Real-IP header names the client, X-Forwarded-Proto", out.getvalue())
        self.assertIn("Client IPs taken from X-Real-IP (else X-Forwarded-For) set by *, 100.64.0.0/10", out.getvalue())
        server.TRUSTED_PROXIES = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            server.startup_report(8000)
        self.assertIn("WARNING: ZASYA_CLIENT_IP_HEADER=X-Real-IP is ignored", out.getvalue())


# ---------------------------------------------------------------- health check

class HealthTests(HostingCase):
    def test_healthz(self):
        status, body, res = self.http.request("GET", "/healthz")
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertEqual(res.getheader("Cache-Control"), "no-store")
        status, body, _ = self.http.request("HEAD", "/healthz")
        self.assertEqual((status, body), (200, b""))

    def test_healthz_says_so_when_the_database_is_missing(self):
        err = io.StringIO()
        with mock.patch.object(server, "DB_PATH", os.path.join(self.dir, "no-such-folder", "zasya.db")), \
                contextlib.redirect_stderr(err):
            status, body, _ = self.http.request("GET", "/healthz")
        self.assertEqual((status, body), (503, {"ok": False}))
        self.assertIn("health check", err.getvalue())


# ---------------------------------------------------------------- backups

class BackupTests(HostingCase):
    def add_issue(self, description):
        with server.DB_LOCK, server.db() as conn:
            now = server.now_iso()
            conn.execute("INSERT INTO issues (lat, lng, province, created_at, updated_at, summary_description) "
                         "VALUES (47.9, 106.9, 'Улаанбаатар', ?, ?, ?)", (now, now, description))

    def descriptions(self, path):
        return sorted(r[0] for r in query(path, "SELECT summary_description FROM issues"))

    def test_copy_is_consistent_and_never_waits_for_writers(self):
        """A request in the middle of a write (DB_LOCK held, a transaction open) doesn't hold the
        copy up, and the copy has what was committed, not the unfinished write."""
        self.add_issue("committed")
        dest = os.path.join(self.dir, "copy.db")
        writer = sqlite3.connect(server.DB_PATH, isolation_level=None)
        self.addCleanup(writer.close)
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE issues SET summary_description = 'unfinished'")
        result = []
        with server.DB_LOCK:
            thread = threading.Thread(target=lambda: result.append(server.backup_database(dest)))
            thread.start()
            thread.join(20)
            self.assertFalse(thread.is_alive(), "the copy waited for the writer")
        writer.execute("COMMIT")  # and the writer was never blocked either
        self.assertEqual(result, [os.path.getsize(dest)])
        self.assertEqual(self.descriptions(dest), ["committed"])
        self.assertEqual(self.descriptions(server.DB_PATH), ["unfinished"])
        with open(dest, "rb") as f:
            self.assertEqual(f.read(16), SQLITE_MAGIC)
        # one self-contained file: rollback journal, checked, nothing left beside it
        self.assertEqual(query(dest, "PRAGMA journal_mode")[0][0], "delete")
        self.assertEqual(query(dest, "PRAGMA integrity_check")[0][0], "ok")
        self.assertEqual(sorted(n for n in os.listdir(self.dir) if n.startswith("copy")), ["copy.db"])

    def test_no_database_no_copy(self):
        with self.assertRaises(FileNotFoundError):
            server.backup_database(os.path.join(self.dir, "copy.db"), os.path.join(self.dir, "missing.db"))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "missing.db")))  # not created by trying

    def test_daily_copy_and_retention(self):
        self.add_issue("pothole")
        folder = os.path.join(self.dir, "backups")
        os.makedirs(folder)
        old = [f"zasya-202601{d:02d}.db" for d in range(1, 6)]
        others = ["zasya-20260101-120000.db", "notes.txt", "zasya-latest.db"]  # --backup's and anyone else's
        for name in old + others:
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b"x")
        made = server.daily_backup(keep=3, folder=folder, today=datetime(2026, 10, 16, 3, 0))
        self.assertEqual(made, os.path.join(folder, "zasya-20261016.db"))
        self.assertEqual(self.descriptions(made), ["pothole"])
        self.assertEqual(sorted(os.listdir(folder)),
                         sorted(others + ["zasya-20260104.db", "zasya-20260105.db", "zasya-20261016.db"]))
        # once a day: today's copy exists, nothing new
        self.add_issue("later")
        self.assertIsNone(server.daily_backup(keep=3, folder=folder, today=datetime(2026, 10, 16, 23, 0)))
        self.assertEqual(self.descriptions(made), ["pothole"])
        # the next day: a new copy, the oldest goes
        server.daily_backup(keep=3, folder=folder, today=datetime(2026, 10, 17))
        self.assertEqual(sorted(n for n in os.listdir(folder) if server.BACKUP_RE.match(n)),
                         ["zasya-20260105.db", "zasya-20261016.db", "zasya-20261017.db"])
        self.assertEqual(self.descriptions(os.path.join(folder, "zasya-20261017.db")), ["later", "pothole"])

    def test_nothing_when_off(self):
        """ZASYA_BACKUP_KEEP=0, the default (SettingsTests): no copies, no timer."""
        with mock.patch.object(server, "BACKUP_KEEP", 0):
            self.assertIsNone(server.daily_backup())
            self.assertIsNone(server.backups_in_background())
        self.assertFalse(os.path.exists(server.backup_dir()))

    def test_background_copies_never_block_requests(self):
        """The timer makes today's copy at once (in its own thread, while a request holds DB_LOCK),
        then checks again every BACKUP_CHECK seconds; a failed copy is logged and tried again."""
        self.add_issue("pothole")
        real = server.backup_database
        calls = []

        def flaky(dest, source=None):
            calls.append(dest)
            if len(calls) == 1:
                raise OSError("disk full")
            return real(dest, source)

        def made():
            folder = server.backup_dir()
            return os.path.isdir(folder) and any(server.BACKUP_RE.match(n) for n in os.listdir(folder))

        out, err = io.StringIO(), io.StringIO()
        self.addCleanup(server._backups_stop.clear)
        with mock.patch.object(server, "BACKUP_KEEP", 2), mock.patch.object(server, "BACKUP_CHECK", 0.05), \
                mock.patch.object(server, "backup_database", flaky), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with server.DB_LOCK:  # a request in the middle of a write
                thread = server.backups_in_background()
                deadline = time.time() + 20
                while not made() and time.time() < deadline:
                    time.sleep(0.05)
            server._backups_stop.set()
            thread.join(10)  # inside the redirect: its last message is printed before it ends
        self.assertFalse(thread.is_alive())
        names = [n for n in os.listdir(server.backup_dir()) if server.BACKUP_RE.match(n)]
        self.assertEqual(len(names), 1, os.listdir(server.backup_dir()))
        self.assertEqual(self.descriptions(os.path.join(server.backup_dir(), names[0])), ["pothole"])
        self.assertIn("WARNING: the daily backup failed: OSError: disk full", err.getvalue())
        self.assertIn(f"Backup: {os.path.join(server.backup_dir(), names[0])}", out.getvalue())
        self.assertGreaterEqual(len(calls), 2)

    def test_backups_are_never_served(self):
        self.add_issue("pothole")
        made = server.daily_backup(keep=1)
        name = os.path.basename(made)
        for path in (f"/backups/{name}", f"/data/backups/{name}", f"/uploads/../backups/{name}",
                     f"/uploads/%2e%2e/backups/{name}", f"/uploads/..%2fbackups%2f{name}", f"/../backups/{name}",
                     f"/%2e%2e/backups/{name}", "/uploads/../zasya.db", "/zasya.db", f"/api/../backups/{name}"):
            status, body, _ = self.http.request("GET", path)
            self.assertIn(status, (403, 404), path)
            self.assertNotIn(SQLITE_MAGIC, body if isinstance(body, bytes) else json.dumps(body).encode(), path)

    def run_cli(self, *args, data=None):
        env = {**os.environ, "ZASYA_DATA": data or self.dir, "ZASYA_CONFIG": NO_CONFIG, "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.run([sys.executable, os.path.join(SERVER_DIR, "server.py"), *args], env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        return proc.returncode, proc.stdout + proc.stderr

    def test_backup_command_while_the_server_runs(self):
        self.add_issue("pothole")
        self.assertEqual(self.http.request("GET", "/api/meta")[0], 200)  # the server has the database open
        folder = os.path.join(self.dir, "one-off")
        code, out = self.run_cli("--backup", folder)
        self.assertEqual(code, 0, out)
        names = os.listdir(folder)
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^zasya-\d{8}-\d{6}\.db$")
        self.assertIsNone(server.BACKUP_RE.match(names[0]))  # the daily retention never deletes it
        self.assertIn(f"Database copied to {os.path.join(folder, names[0])}", out)
        self.assertEqual(self.descriptions(os.path.join(folder, names[0])), ["pothole"])

    def test_restore_command_while_the_server_runs(self):
        self.add_issue("before")
        copy = os.path.join(self.dir, "copy.db")
        server.backup_database(copy)
        self.add_issue("after")
        keeper = sqlite3.connect(server.DB_PATH)  # as the running server keeps one open
        self.addCleanup(keeper.close)
        keeper.execute("SELECT COUNT(*) FROM issues").fetchone()
        code, out = self.run_cli("--restore", copy)
        self.assertEqual(code, 0, out)
        self.assertIn(f"Restored {server.DB_PATH} from {copy}. Restart the server now.", out)
        self.assertEqual(self.descriptions(server.DB_PATH), ["before"])
        self.assertEqual(keeper.execute("SELECT COUNT(*) FROM issues").fetchone()[0], 1)  # open connections see it
        self.assertEqual(query(server.DB_PATH, "PRAGMA journal_mode")[0][0], "wal")
        # the database as it was is kept, and the daily retention never deletes that copy
        (saved,) = os.listdir(server.backup_dir())
        self.assertRegex(saved, r"^zasya-before-restore-\d{8}-\d{6}\.db$")
        self.assertIn(f"The database as it was is saved in {os.path.join(server.backup_dir(), saved)}.", out)
        self.assertEqual(self.descriptions(os.path.join(server.backup_dir(), saved)), ["after", "before"])
        self.assertEqual(server.prune_backups(server.backup_dir(), 1), [])
        server.init_db()  # the next start
        self.assertEqual(self.http.request("GET", "/api/meta")[0], 200)

    def test_restore_refuses_what_is_not_a_zasya_database(self):
        self.add_issue("live")
        text = os.path.join(self.dir, "notes.db")
        with open(text, "w") as f:
            f.write("not a database " * 100)
        other = os.path.join(self.dir, "other.db")
        with contextlib.closing(sqlite3.connect(other)) as conn:
            conn.execute("CREATE TABLE t (x)")
            conn.commit()
        for path, says in ((os.path.join(self.dir, "missing.db"), "No such file"),
                           (text, "Restore failed: file is not a database"),
                           (other, "is not a Zasya database")):
            code, out = self.run_cli("--restore", path)
            self.assertEqual(code, 1, out)
            self.assertIn(says, out)
        self.assertEqual(self.descriptions(server.DB_PATH), ["live"])
        self.assertFalse(os.path.exists(server.backup_dir()))

    def test_backup_command_without_a_database(self):
        empty = tempfile.mkdtemp(dir=TMP)
        code, out = self.run_cli("--backup", os.path.join(empty, "out"), data=empty)
        self.assertEqual(code, 1)
        self.assertIn("Backup failed: no database at", out)
        self.assertFalse(os.path.exists(os.path.join(empty, "zasya.db")))


# ---------------------------------------------------------------- email over HTTPS (Resend)

class FakeResend:
    """A stand-in for api.resend.com on a local port: records each request, answers as told."""

    def __init__(self):
        self.requests, self.answer = [], (200, {"id": "49a3999c-0ce1-4ea6-ab68-afcd6dc2e794"})
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append((self.path, dict(self.headers), json.loads(body)))
                status, payload = fake.answer
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/emails"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ResendTests(unittest.TestCase):
    """Railway's Hobby plan blocks outgoing SMTP, so email can also go through Resend's HTTPS API."""
    ENV = {"ZASYA_RESEND_API_KEY": "re_test_SECRETKEY", "ZASYA_RESEND_FROM": "Zasya <no-reply@zasya.example>"}

    def setUp(self):
        self.fake = FakeResend()
        self.addCleanup(self.fake.close)
        self.lines = []
        for patcher in (mock.patch.object(mailer, "log", self.lines.append),
                        mock.patch.object(mailer, "RESEND_URL", self.fake.url)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_sends_through_the_api(self):
        subject, body = mailer.verification_email("https://zasya.example/account.html#verify=abc")
        with mock.patch.dict(os.environ, self.ENV):
            self.assertEqual(mailer.status(), (True, "Resend (HTTPS API), from Zasya <no-reply@zasya.example>"))
            self.assertTrue(mailer.deliver("bat@example.mn", subject, body))
        ((path, headers, sent),) = self.fake.requests
        self.assertEqual(path, "/emails")
        self.assertEqual(headers["Authorization"], "Bearer re_test_SECRETKEY")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(sent, {"from": "Zasya <no-reply@zasya.example>", "to": ["bat@example.mn"],
                                "subject": subject, "text": body})
        self.assertEqual(self.lines, [])

    def test_the_real_address_with_certificate_checks(self):
        seen = []

        def urlopen(request, timeout=None, context=None):
            seen.append((request.full_url, request.get_method(), timeout, context))
            raise urllib.error.URLError("no network in tests")

        with mock.patch.object(mailer, "RESEND_URL", "https://api.resend.com/emails"), \
                mock.patch.object(urllib.request, "urlopen", urlopen), mock.patch.dict(os.environ, self.ENV):
            self.assertFalse(mailer.deliver("bat@example.mn", "s", "b"))
        ((url, method, timeout, context),) = seen
        self.assertEqual((url, method, timeout), ("https://api.resend.com/emails", "POST", mailer.TIMEOUT))
        self.assertEqual((context.verify_mode, context.check_hostname), (ssl.CERT_REQUIRED, True))
        self.assertIn("could not be sent via Resend: URLError", self.lines[0])

    def test_a_refusal_is_logged_without_the_key_or_addresses(self):
        self.fake.answer = (403, {"statusCode": 403, "name": "validation_error",
                                  "message": "You can only send testing emails to your own email address "
                                             "(owner@example.com) with key re_test_SECRETKEY. To send to "
                                             "batbayar.private@example.com, verify a domain"})
        with mock.patch.dict(os.environ, self.ENV):
            self.assertFalse(mailer.deliver("batbayar.private@example.com", "s", "open #reset=SECRET-TOKEN"))
        (line,) = self.lines
        self.assertIn("could not be sent via Resend: HTTP 403", line)
        self.assertIn("verify a domain", line)
        self.assertIn("b***@example.com", line)
        self.assertIn("o***@example.com", line)
        for secret in ("batbayar", "owner@", "re_test_SECRETKEY", "SECRET-TOKEN"):
            self.assertNotIn(secret, line)

    def test_unreachable_api_is_logged(self):
        with mock.patch.object(mailer, "RESEND_URL", f"http://127.0.0.1:{free_port()}/emails"), \
                mock.patch.dict(os.environ, self.ENV):
            self.assertFalse(mailer.deliver("bat@example.mn", "s", "b"))
        (line,) = self.lines
        self.assertIn("Email to b***@example.mn could not be sent via Resend: URLError", line)

    def test_a_mistake_sends_nothing_and_prints_nothing(self):
        cases = (({"ZASYA_RESEND_FROM": ""}, "ZASYA_RESEND_FROM is not set"),
                 ({"ZASYA_SMTP_HOST": "smtp.example.mn"},
                  "both ZASYA_SMTP_HOST and ZASYA_RESEND_API_KEY are set; keep only one of them"))
        for change, reason in cases:
            self.lines.clear()
            out = io.StringIO()
            with mock.patch.dict(os.environ, {**self.ENV, **change}), mock.patch.object(smtplib, "SMTP") as smtp, \
                    contextlib.redirect_stdout(out):
                on, why = mailer.status()
                self.assertFalse(mailer.deliver("victim@example.mn", "s", "open #reset=SECRET-TOKEN-123"))
                use_data_dir(tempfile.mkdtemp(dir=TMP))
                server.account_report(8123)
            self.assertEqual((on, why), (False, f"{reason}: NO email is sent (nor printed) until the setting is fixed"))
            (line,) = self.lines
            self.assertIn(reason, line)
            self.assertNotIn("SECRET-TOKEN-123", line + out.getvalue())
            self.assertIn(f"WARNING: {reason}.", out.getvalue())
            self.assertEqual(self.fake.requests, [])
            smtp.assert_not_called()

    def test_startup_log(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.ENV), contextlib.redirect_stdout(out):
            use_data_dir(tempfile.mkdtemp(dir=TMP))
            server.account_report(8123)
        self.assertIn("Email           on   Resend (HTTPS API), from Zasya <no-reply@zasya.example>", out.getvalue())
        self.assertNotIn("SECRETKEY", out.getvalue())
        # neither way set: DEV mode, as before
        self.assertTrue(mailer.dev_mode())
        self.assertIn("(or ZASYA_RESEND_API_KEY)", mailer.status()[1])


# ---------------------------------------------------------------- settings read at import

class SettingsTests(unittest.TestCase):
    def read(self, **env):
        """ZASYA_PHOTO_SLOTS and ZASYA_BACKUP_KEEP as a fresh server process reads them: (slots,
        how many photos the semaphore really lets in at once, backups kept)."""
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import server\n"
                  "n = 0\n"
                  "while server.PHOTO_SLOTS.acquire(blocking=False): n += 1\n"
                  "print(server.PHOTO_SLOT_COUNT, n, server.BACKUP_KEEP)\n")
        base = {k: v for k, v in os.environ.items() if k not in ("ZASYA_PHOTO_SLOTS", "ZASYA_BACKUP_KEEP")}
        proc = subprocess.run([sys.executable, "-c", script, SERVER_DIR], capture_output=True, text=True, timeout=60,
                              env={**base, "ZASYA_CONFIG": NO_CONFIG, "ZASYA_DATA": os.path.join(TMP, "unused"), **env})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return tuple(int(x) for x in proc.stdout.split())

    def test_photo_slots_and_backup_count(self):
        self.assertEqual(self.read(), (3, 3, 0))
        self.assertEqual(self.read(ZASYA_PHOTO_SLOTS="2", ZASYA_BACKUP_KEEP="7"), (2, 2, 7))
        self.assertEqual(self.read(ZASYA_PHOTO_SLOTS="0", ZASYA_BACKUP_KEEP="-3"), (1, 1, 0))
        self.assertEqual(self.read(ZASYA_PHOTO_SLOTS="lots", ZASYA_BACKUP_KEEP="a week"), (3, 3, 0))


# ---------------------------------------------------------------- the container's start

class RunAsTests(unittest.TestCase):
    """ZASYA_RUN_AS: as root, give the data folder to the user, then become that user. Simulated:
    every call that needs root is replaced, so this runs anywhere (also on Windows, and as root)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        os.makedirs(os.path.join(self.dir, "uploads"))
        os.makedirs(os.path.join(self.dir, "backups"))
        for name in ("zasya.db", os.path.join("uploads", "a.jpg"), os.path.join("backups", "zasya-20261016.db")):
            with open(os.path.join(self.dir, name), "wb") as f:
                f.write(b"x")
        patcher = mock.patch.object(server, "DATA_DIR", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []
        self.owned = set()  # paths that already belong to the user

    def simulate(self, euid=0, users=None):
        users = {"zasya": types.SimpleNamespace(pw_uid=10001, pw_gid=10001, pw_dir="/nonexistent")} \
            if users is None else users
        real_lstat = os.lstat

        def lstat(path):
            real_lstat(path)  # the file must exist, as for the real call
            uid = 10001 if os.path.normpath(path) in self.owned else 0  # else made by root
            return types.SimpleNamespace(st_uid=uid, st_gid=uid)

        def getpwnam(name):
            return users[name]

        record = lambda name: (lambda *a: self.calls.append((name,) + a))  # noqa: E731
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.dict(sys.modules, {"pwd": types.SimpleNamespace(getpwnam=getpwnam)}))
        stack.enter_context(mock.patch.dict(os.environ))
        stack.enter_context(mock.patch.object(os, "geteuid", lambda: euid, create=True))
        stack.enter_context(mock.patch.object(os, "lstat", lstat))
        for name in ("lchown", "setgroups", "setgid", "setuid"):
            stack.enter_context(mock.patch.object(os, name, record(name), create=True))
        return stack

    def test_gives_the_data_to_the_user_then_drops_root(self):
        self.owned.add(os.path.normpath(os.path.join(self.dir, "uploads", "a.jpg")))
        with self.simulate():
            self.assertTrue(server.run_as("zasya"))
            self.assertEqual(os.environ["HOME"], "/nonexistent")
        chowned = {os.path.relpath(c[1], self.dir) for c in self.calls if c[0] == "lchown"}
        self.assertEqual(chowned, {".", "uploads", "backups", "zasya.db", os.path.join("backups", "zasya-20261016.db")})
        self.assertTrue(all(c[2:] == (10001, 10001) for c in self.calls if c[0] == "lchown"))
        # root is given up last, group before user (after setuid, setgid would no longer be allowed)
        self.assertEqual(self.calls[-3:], [("setgroups", []), ("setgid", 10001), ("setuid", 10001)])

    def test_makes_a_missing_data_folder(self):
        shutil.rmtree(self.dir)
        with self.simulate():
            self.assertTrue(server.run_as("zasya"))
        self.assertTrue(os.path.isdir(self.dir))
        self.assertEqual([c for c in self.calls if c[0] == "lchown"], [("lchown", self.dir, 10001, 10001)])

    def test_nothing_without_root_or_setting(self):
        with self.simulate(euid=1000):
            self.assertFalse(server.run_as("zasya"))
        with self.simulate():
            self.assertFalse(server.run_as(""))
        self.assertEqual(self.calls, [])

    def test_unknown_user_stops_the_start(self):
        with self.simulate(users={}), self.assertRaises(SystemExit) as stop:
            server.run_as("nobody-here")
        self.assertIn("ZASYA_RUN_AS='nobody-here'", str(stop.exception))
        self.assertEqual(self.calls, [])


class VolumeTests(unittest.TestCase):
    """ZASYA_REQUIRE_VOLUME=1 (set by the Dockerfile): no start unless the data folder is a mounted
    volume. Without one, the data would sit in the container and vanish at the next deploy while
    everything seemed fine (the health check included)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        for patcher in (mock.patch.object(server, "DATA_DIR", self.dir),
                        mock.patch.dict(os.environ, {"ZASYA_REQUIRE_VOLUME": "1"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("RAILWAY_VOLUME_MOUNT_PATH", None)

    def mountinfo(self, *mount_points):
        path = os.path.join(self.dir, "mountinfo")
        with open(path, "w", encoding="utf-8") as f:
            for n, point in enumerate(mount_points):
                f.write(f"{30 + n} 1 0:{50 + n} / {point} rw,relatime - ext4 /dev/vdb{n} rw\n")
        return path

    def test_mount_points(self):
        missing = os.path.join(self.dir, "no-mountinfo")
        self.assertFalse(server.is_mount_point(self.dir, missing))
        # Railway names its volume's mount path
        with mock.patch.dict(os.environ, {"RAILWAY_VOLUME_MOUNT_PATH": self.dir + os.sep}):
            self.assertTrue(server.is_mount_point(self.dir, missing))
        with mock.patch.dict(os.environ, {"RAILWAY_VOLUME_MOUNT_PATH": "/elsewhere"}):
            self.assertFalse(server.is_mount_point(self.dir, missing))
        # the kernel's mount table (Docker volumes, bind mounts), spaces written as \040
        table = self.mountinfo("/", "/srv/zasya\\040data", "/proc")
        self.assertTrue(server.is_mount_point("/srv/zasya data", table))
        self.assertFalse(server.is_mount_point("/srv/zasya", table))
        self.assertFalse(server.is_mount_point("/srv/zasya data/uploads", table))
        with mock.patch.object(os.path, "ismount", lambda p: True):
            self.assertTrue(server.is_mount_point(self.dir, missing))

    def test_problem_only_when_required_and_not_a_volume(self):
        missing = os.path.join(self.dir, "no-mountinfo")
        real = server.is_mount_point
        with mock.patch.object(server, "is_mount_point", lambda p: real(p, missing)):
            problem = server.volume_problem()
            self.assertIn(f"{self.dir} is not a volume, so the database and photos would be lost", problem)
            with mock.patch.dict(os.environ, {"RAILWAY_VOLUME_MOUNT_PATH": "/app/data"}):
                self.assertEqual(server.volume_problem(), f"the volume is mounted at /app/data, but Zasya keeps its "
                                                          f"data in {self.dir}: change the volume's mount path to {self.dir}")
            with mock.patch.dict(os.environ, {"RAILWAY_VOLUME_MOUNT_PATH": self.dir}):
                self.assertIsNone(server.volume_problem())
            for value in ("0", "", "off"):
                with mock.patch.dict(os.environ, {"ZASYA_REQUIRE_VOLUME": value}):
                    self.assertIsNone(server.volume_problem(), value)

    def run_server(self, *args, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith(("ZASYA_", "RAILWAY_"))}
        proc = subprocess.run([sys.executable, os.path.join(SERVER_DIR, "server.py"), "--host", "127.0.0.1", *args],
                              env={**base, "ZASYA_DATA": os.path.join(self.dir, "data"), "ZASYA_CONFIG": NO_CONFIG,
                                   "PYTHONIOENCODING": "utf-8", "PORT": str(free_port()), **env},
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        return proc.returncode, proc.stdout + proc.stderr

    def test_the_server_and_its_commands_refuse_to_start(self):
        data = os.path.join(self.dir, "data")
        for args in ((), ("--list-moderators",), ("--backup", os.path.join(self.dir, "out"))):
            code, out = self.run_server(*args, ZASYA_REQUIRE_VOLUME="1")
            self.assertEqual(code, 1, out)
            self.assertIn(f"ERROR: {data} is not a volume, so the database and photos would be lost at the next "
                          "deploy. Attach a volume", out)
            self.assertFalse(os.path.exists(data), out)  # nothing was made
        code, out = self.run_server(ZASYA_REQUIRE_VOLUME="1", RAILWAY_VOLUME_MOUNT_PATH="/data")
        self.assertEqual(code, 1, out)
        self.assertIn(f"ERROR: the volume is mounted at /data, but Zasya keeps its data in {data}", out)

    def test_startup_log(self):
        def report(**env):
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
                server.hosting_report()
            return out.getvalue()

        out = report(RAILWAY_VOLUME_MOUNT_PATH=self.dir)
        self.assertIn(f"  Volume          on   {self.dir} is a mounted volume (kept across deploys)", out)
        self.assertNotIn("WARNING", out)
        with mock.patch.object(server, "is_mount_point", lambda p: False):
            out = report(ZASYA_REQUIRE_VOLUME="0")
        self.assertIn(f"  Volume          OFF  {self.dir} is not a volume (ZASYA_REQUIRE_VOLUME=0)", out)
        self.assertIn(f"WARNING: {self.dir} is not on a volume: accounts, reports and photos are lost", out)
        os.environ.pop("ZASYA_REQUIRE_VOLUME")
        self.assertNotIn("Volume", report())  # not in a container: no such line


class StartCommandTests(unittest.TestCase):
    def test_hint_works_from_any_folder(self):
        """The hint printed by the server (create a moderator...) works in a `railway ssh` shell,
        whatever its folder: the full path, in the container python /app/server/server.py."""
        if os.name == "nt":
            self.assertEqual(server.START_COMMAND, "start-server.cmd")
        else:
            self.assertEqual(server.START_COMMAND, f"python {shlex.quote(os.path.join(SERVER_DIR, 'server.py'))}")
            self.assertTrue(os.path.isabs(shlex.split(server.START_COMMAND)[1]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            use_data_dir(tempfile.mkdtemp(dir=TMP))
            server.account_report(8123)
        self.assertIn(f"create one with  {server.START_COMMAND} --create-moderator", out.getvalue())


class SigtermTests(unittest.TestCase):
    def test_sigterm_stops_the_server_like_ctrl_c(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        server.stop_on_sigterm()
        with self.assertRaises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGTERM)


class ContainerStartTests(unittest.TestCase):
    """The server started as the container starts it: settings only from environment variables (no
    config.env), the port from PORT, an empty data folder (a new volume)."""

    def test_start_like_the_container(self):
        port = free_port()
        self.assertNotEqual(port, 8000)
        data = os.path.join(tempfile.mkdtemp(dir=TMP), "volume")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ZASYA_", "RAILWAY_"))}
        env.update({"PORT": str(port), "ZASYA_DATA": data, "ZASYA_CONFIG": NO_CONFIG, "PYTHONIOENCODING": "utf-8",
                    "ZASYA_PUBLIC_URL": "https://zasya-test.up.railway.app",
                    "ZASYA_TRUSTED_PROXIES": "*, 100.64.0.0/10", "ZASYA_CLIENT_IP_HEADER": "X-Real-IP",
                    "ZASYA_COOKIE_SECURE": "auto", "ZASYA_BACKUP_KEEP": "7", "ZASYA_PHOTO_SLOTS": "2",
                    "ZASYA_AI_CHECK": "off", "RAILWAY_DEPLOYMENT_DRAINING_SECONDS": "15",
                    # as the Dockerfile sets them (not root here: run_as does nothing)
                    "ZASYA_RUN_AS": "zasya", "ZASYA_REQUIRE_VOLUME": "1",
                    "RAILWAY_VOLUME_MOUNT_PATH": data})  # as Railway sets it for a volume at ZASYA_DATA
        proc = subprocess.Popen([sys.executable, os.path.join(SERVER_DIR, "server.py"), "--host", "127.0.0.1"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")

        def stop():
            if proc.poll() is None:
                proc.kill()
            return proc.communicate(timeout=30)[0]

        try:
            deadline, status = time.time() + 60, None
            while time.time() < deadline and status != 200:
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", "/healthz", headers={"X-Real-IP": "203.0.113.5",
                                                                 "X-Forwarded-For": "203.0.113.5, 167.82.231.36",
                                                                 "X-Forwarded-Proto": "https"})
                        res = conn.getresponse()
                        status, body = res.status, res.read()
                    finally:
                        conn.close()
                except OSError:
                    if proc.poll() is not None:
                        self.fail("server exited:\n" + stop())
                    time.sleep(0.2)
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
            backups = os.path.join(data, "backups")

            def daily():
                return [n for n in os.listdir(backups) if server.BACKUP_RE.match(n)] if os.path.isdir(backups) else []

            deadline = time.time() + 20
            while not daily() and time.time() < deadline:
                time.sleep(0.1)
            time.sleep(0.5)  # the copy is in place; its log line follows at once
            names = os.listdir(backups)
        finally:
            out = stop()
        self.assertTrue(os.path.isfile(os.path.join(data, "zasya.db")), out)
        self.assertTrue(os.path.isdir(os.path.join(data, "uploads")), out)
        self.assertEqual(len(names), 1, out)
        self.assertRegex(names[0], r"^zasya-\d{8}\.db$")
        self.assertIn(f"Zasya running on http://localhost:{port}  (data: {data})", out)
        self.assertIn(f"Volume          on   {data} is a mounted volume (kept across deploys)", out)
        self.assertIn("Client IPs taken from X-Real-IP (else X-Forwarded-For) set by *, 100.64.0.0/10", out)
        self.assertIn("Public URL      on   https://zasya-test.up.railway.app (the address in email links)", out)
        self.assertIn(f"Backups         on   a daily copy of the database in {backups}, the newest 7 kept", out)
        self.assertIn("Photo slots     on   2 photos decoded at once (ZASYA_PHOTO_SLOTS)", out)
        self.assertIn("NOTE: ZASYA_TRUSTED_PROXIES=* trusts whatever connects", out)
        self.assertIn(f"Backup: {os.path.join(backups, names[0])}", out)
        self.assertRegex(out, r"(?m)^203\.0\.113\.5 .*GET /healthz")  # the log shows the client, not the proxy
        self.assertIsNone(re.search(r"Traceback", out), out)


if __name__ == "__main__":
    unittest.main()
