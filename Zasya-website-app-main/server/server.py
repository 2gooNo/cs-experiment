"""Zasya: public issue reporting for Mongolia.

An HTTP server that runs on the Python standard library alone (3.9+):
  * JSON API used by both the website and the mobile app
  * stores photos on disk and data in SQLite
  * serves the website from ../web

Optional packages (requirements.txt, installed by setup.ps1) add photo
moderation: an AI check with Claude, resizing + metadata stripping, and face
blurring. Without them those protections switch off with a startup warning.
Accounts (reporting, likes, moderators; see auth.py and mailer.py) need nothing extra.
Settings live in server/config.env (see config.env.example).

Run:  python server.py [--port 8000] [--seed-demo] [--reset]
      python server.py --create-moderator | --make-moderator NAME | --remove-moderator NAME | --list-moderators
      python server.py --create-reviewer | --make-reviewer NAME | --remove-reviewer NAME   (App Store review)
      python server.py --backup DIR      (a copy of the database, also while the server runs)
      python server.py --restore FILE    (put such a copy back; restart the server afterwards)
Hosting in a container (Dockerfile, docs/DEPLOY-RAILWAY.md): the PORT variable sets the port, settings
come from environment variables, ZASYA_DATA is the volume (with ZASYA_REQUIRE_VOLUME=1, which the
Dockerfile sets, the server refuses to start when it isn't one).
"""

import argparse
import base64
import csv
import email.utils
import functools
import getpass
import gzip
import hashlib
import hmac
import io
import ipaddress
import json
import math
import mimetypes
import os
import re
import shlex
import signal
import socket
import sqlite3
import sys
import threading
import time
import traceback
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import config

config.load()  # server/config.env -> os.environ, before any setting is read

import areas
import auth
import google_auth
import imaging
import mailer
import moderation

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("ZASYA_DATA", os.path.join(ROOT, "data"))
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
DB_PATH = os.path.join(DATA_DIR, "zasya.db")
WEB_DIR = os.path.abspath(os.path.join(ROOT, "..", "web"))

MAX_BODY = 12 * 1024 * 1024          # body limit of a photo upload (base64 photo + JSON)
MAX_SMALL_BODY = 64 * 1024           # body limit of every other request (no photo in them)
# Photo uploads whose body is read at once (Handler.photo_post): each takes up to ~25 MB while its
# JSON is read and parsed, before PHOTO_SLOTS limits the decoding.
UPLOAD_SLOTS = threading.BoundedSemaphore(4)
# A photo sent with a website sign-in (a cookie session; the app's bearer token is not affected) comes
# only from a phone's browser (web/app.js PHONE_UA), with the phone's position accurate to this.
WEB_MAX_ACCURACY_M = 100
PHONE_UA_RE = re.compile(r"iPhone|iPod|Android.*Mobile|Mobile.*Firefox|Windows Phone|IEMobile|Opera Mini", re.I)
MAX_LIST_DAYS = 36500                # the issue list's days= filter: at most 100 years back
MAX_LIST_COUNT = 1_000_000_000       # ... and its min_reports=
MAX_PHOTO = 8 * 1024 * 1024          # decoded photo limit
MAX_DESC = 1000
MAX_TAGS = 8
# Tags no longer offered: an old app build that still sends one has it stored as 'other'.
RETIRED_TAGS = ("flooding", "stray-dogs")
MAX_ACCURACY_M = 100000              # a GPS accuracy beyond this (or not a number) is not stored
# The anonymous "it's fixed" votes are gone (a fix needs a photo, checked by a moderator). Old app
# builds still read this number from the issue detail.
LEGACY_FIXED_VOTES_NEEDED = 3
MERGE_MAX_DISTANCE_M = 200           # how far a report may be from the issue it joins
# "It's fixed": a photo taken at the place, checked by a moderator (optionally compared by the AI).
FIX_MAX_DISTANCE_M = 100             # how close to the issue the fix photo must be taken
FIXES_PER_USER_PER_DAY = 10          # fix photos per account in 24 h (counted in the database)
FIXES_PER_IP_PER_HOUR = 20           # fix photos per network in an hour (in memory)
FIX_REJECT_REASONS = ("not_fixed", "different_place", "unclear", "inappropriate")
FIX_BLOCK_REASONS = ("not_fixed", "different_place", "inappropriate")  # 'unclear' is no one's fault
FIX_BLOCK_REJECTIONS = 3             # this many rejected fix photos in FIX_BLOCK_DAYS stop fix photos
FIX_BLOCK_DAYS = 30
ISSUE_FLAG_REASONS = ("fake", "duplicate", "wrong_place", "inappropriate", "other")  # "Report post"
AI_FIX_MIN_CONFIDENCE = 0.9          # the AI's auto-approve (ZASYA_AI_FIX_AUTO) needs at least this
AI_FIX_MAX_DISTANCE_M = 50           # ... and a photo taken this close to the issue
AI_FIX_BEFORE_PHOTOS = 3             # earlier photos the AI compares the fix photo with
AI_FIX_MIN_ACCOUNT_DAYS = 7          # ... from an account at least this old
AI_FIX_AUTO_PER_DAY = 3              # ... with fewer than this many AI approvals in 24 h
MY_FIX_REJECTED_DAYS = 7             # how long the claimant sees "your fix photo wasn't accepted"
REPORTS_PER_IP_PER_HOUR = 30
# A face at least this share of the photo's shorter side means someone right in front of the
# camera (selfie, friend posing): about 2.5 m or closer with a phone. 0 turns the rule off.
CLOSE_FACE_RATIO = config.fraction("ZASYA_CLOSE_FACE_RATIO", 0.08)
FLAG_REASONS = ("person", "not_hazard", "inappropriate", "other")
FLAGS_PER_IP_PER_HOUR = 60
LIKES_PER_USER_PER_HOUR = 120        # like / unlike toggles per account
REJECTIONS_TO_BLOCK = 5              # rejected photos per device or IP in 24 h before uploads stop
REJECTIONS_KEEP_DAYS = 30            # rejected uploads are forgotten after this; device and IP after 24 h
FIX_KEEP_DAYS = REJECTIONS_KEEP_DAYS  # rejected and reopened fix claims are deleted after this
AI_MAX_RAW = 3_750_000               # without OpenCV, larger photos are too big to send to the AI check
# Photos decoded at once (ZASYA_PHOTO_SLOTS, default 3): a 40 MP photo needs ~120 MB while it is
# decoded, a phone photo shrunk by the app (2400 px) ~20 MB. Fewer slots keep a small server's
# memory down; uploads beyond them wait (PHOTO_WAIT), then get "busy".
PHOTO_SLOT_COUNT = config.integer("ZASYA_PHOTO_SLOTS", 3)
PHOTO_SLOTS = threading.BoundedSemaphore(PHOTO_SLOT_COUNT)
PHOTO_WAIT = 30                      # seconds an upload waits for a free slot before "busy"
# Daily copies of the database in DATA_DIR/backups (ZASYA_BACKUP_KEEP = how many; 0 = none).
BACKUP_KEEP = config.integer("ZASYA_BACKUP_KEEP", 0, minimum=0)
BACKUP_CHECK = 3600                  # seconds between checks whether today's copy is made
BACKUP_RE = re.compile(r"^zasya-(\d{8})\.db$")  # the daily copies; --backup's names never match
QUEUE_LIMIT = 200                    # rows per moderator queue
# Why a moderator removed a post (said to its author) or banned an account (said at sign-in).
REMOVAL_REASONS = ("not_hazard", "person", "inappropriate", "fake", "duplicate", "wrong_place", "other")
BAN_REASONS = ("spam", "abuse", "fake", "other")
NOTE_MAX = 300                       # characters of a moderator's note to the person
DRAFT_MAX_DAYS = 7                   # a draft from the app is sent within this many days of its photo
TAKEN_AT_RE = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d{1,6})?Z")
USERS_LIMIT = 50                     # rows per moderator user search
REPORTS_PER_USER_PER_HOUR = 30
REPORT_DELETES_PER_USER_PER_HOUR = 60  # people deleting their own reports
BLOCKS_PER_USER_PER_HOUR = 60        # people blocking the authors of reports
REVIEWER_REPORT_DAYS = 7             # App Review's reports from outside Mongolia are deleted after this
# App Review photographs whatever is at hand (a desk, a screen), which the AI check refuses as "no
# hazard". For the reviewer account only, these refusals become "unchecked" (moderators see them);
# people, inappropriate content and abusive text are refused for it like for everyone.
REVIEWER_LENIENT = ("not_a_hazard", "unclear", "screenshot_or_meme")
SESSION_COOKIE = "zasya_session"
SERVER_PORT = 8000                   # set by main(); the email links' fallback address uses it

# Types the server knows by extension. Set here, not from the system: Windows can map .js or .css
# to text/plain in its registry, which browsers then refuse to run (nosniff).
for _ext, _type in ((".js", "application/javascript"), (".css", "text/css"), (".html", "text/html"),
                    (".svg", "image/svg+xml"), (".webp", "image/webp"), (".woff2", "font/woff2"),
                    (".woff", "font/woff"), (".json", "application/json"), (".txt", "text/plain")):
    mimetypes.add_type(_type, _ext)

# ---------------------------------------------------------------- map tiles, CSP

DEFAULT_TILE_URL = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
DEFAULT_TILE_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
# scheme :// host (optionally "{s}." first: Leaflet's a/b/c subdomains) [:port] / path with {z} {x} {y}
TILE_URL_RE = re.compile(r"(https?)://((?:\{s\}\.)?[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
                         r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*)(:\d{1,5})?(/[^\s\"'<>\\`]*)")
ATTRIBUTION_LINK_RE = re.compile(r"(<a href=\"https?://[^\"<>\s]*\">|</a>)")


LOCAL_HOSTS = ("localhost", "127.0.0.1")


@functools.lru_cache(maxsize=8)
def _tile_settings(url, attribution):
    problem = None
    m = TILE_URL_RE.fullmatch(url) if url else None
    if url and not (m and all(k in m.group(4) for k in ("{z}", "{x}", "{y}"))):
        problem = (f"ZASYA_TILE_URL={url!r} is not a tile address like https://tiles.example.com/{{z}}/{{x}}/{{y}}.png; "
                   "using OpenStreetMap's tiles instead")
        url, m = "", None
    elif m and m.group(1) == "http" and m.group(2) not in LOCAL_HOSTS:
        # An https page (and the iOS app, which allows no plain-HTTP loads) can't show http tiles:
        # the map would stay blank. Plain http only for a tile server on this machine (testing).
        problem = (f"ZASYA_TILE_URL={url!r} uses http://; the website over HTTPS and the iOS app can only load "
                   "https:// tiles, so OpenStreetMap's tiles are used instead")
        url, m = "", None
    if not url:
        url = DEFAULT_TILE_URL
        m = TILE_URL_RE.fullmatch(url)
    scheme, host, port = m.group(1), m.group(2), m.group(3) or ""
    source = f"{scheme}://{host.replace('{s}.', '*.')}{port}"  # what the CSP allows images from
    # The attribution is shown as HTML by Leaflet: only text and <a href="http(s)://..."> links,
    # anything else is shown as text.
    text = attribution or DEFAULT_TILE_ATTRIBUTION
    attribution = "".join(part if ATTRIBUTION_LINK_RE.fullmatch(part) else
                          part.replace("<", "&lt;").replace(">", "&gt;")
                          for part in ATTRIBUTION_LINK_RE.split(text))
    return url, attribution, source, problem


def tile_settings():
    """(tile URL template, attribution HTML, CSP source of the tile host, problem or None), from
    ZASYA_TILE_URL and ZASYA_TILE_ATTRIBUTION; OpenStreetMap when unset or not a tile address."""
    return _tile_settings(config.get("ZASYA_TILE_URL"), config.get("ZASYA_TILE_ATTRIBUTION"))


def build_csp(tile_source):
    """Every HTML page: scripts, styles and fonts only from files on this server (Leaflet and the
    fonts are served from web/vendor and web/fonts, no CDN), no inline scripts or event handlers,
    images only from here and the map tile host, no framing (clickjacking), no plugins, forms and
    fetches only to this server."""
    return ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
            f"img-src 'self' data: blob: {tile_source}; connect-src 'self'; object-src 'none'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def csp():
    return build_csp(tile_settings()[2])


def contact_email():
    """ZASYA_CONTACT_EMAIL (shown on the privacy and terms pages and in the apps), or '' when it
    is unset or not an email address."""
    return auth.clean_email(config.get("ZASYA_CONTACT_EMAIL")) or ""


# The company that runs this service, from company.txt in the repository root (public: the privacy,
# terms and support pages show it). App Review checks that it matches the App Store seller.
COMPANY_PATH = os.environ.get("ZASYA_COMPANY", os.path.join(os.path.dirname(ROOT), "company.txt"))
COMPANY_FIELDS = {  # key in company.txt: key in /api/meta's "company"
    "COMPANY_NAME_MN": "name_mn", "COMPANY_NAME_EN": "name_en", "COMPANY_REGISTER": "register",
    "COMPANY_ADDRESS_MN": "address_mn", "COMPANY_ADDRESS_EN": "address_en", "COMPANY_PHONE": "phone",
}
COMPANY_OPTIONAL = {"COMPANY_PHONE"}  # empty: the pages leave the row out instead of "not filled in"
COMPANY_MAX = 200  # characters per value
_company_cache = {"key": None, "value": None, "problem": ""}


def parse_company(text):
    """KEY=VALUE lines -> the /api/meta "company" dict (every field, '' when missing). Only whole
    lines starting with # are comments, so an address may contain '#'; matching quotes around a
    value are dropped, tabs and other spaces become one space, control characters go and each value
    is cut to COMPANY_MAX. An empty line never erases a value given earlier in the file."""
    out = dict.fromkeys(COMPANY_FIELDS.values(), "")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key not in COMPANY_FIELDS:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1].strip()
        value = " ".join("".join(" " if ch.isspace() else ch for ch in value
                                 if ch.isprintable() or ch.isspace()).split())
        if value or not out[COMPANY_FIELDS[key]]:
            out[COMPANY_FIELDS[key]] = value[:COMPANY_MAX]
    return out


def company():
    """company.txt as the /api/meta "company" dict; re-read when the file changes. No file, or one
    that isn't UTF-8 text: every field '' (company_problem() says why)."""
    try:
        stat = os.stat(COMPANY_PATH)
        key = (COMPANY_PATH, stat.st_mtime_ns, stat.st_size)
    except OSError:
        _company_cache.update(key=None, value=None, problem=f"{COMPANY_PATH} not found")
        return parse_company("")
    if _company_cache["key"] != key:
        problem = ""
        try:
            with open(COMPANY_PATH, encoding="utf-8-sig") as f:  # -sig: a BOM from Notepad
                value = parse_company(f.read())
        except UnicodeDecodeError:
            value, problem = parse_company(""), ("company.txt is not UTF-8 text: save it as UTF-8 "
                                                 "(Notepad: Save as, Encoding: UTF-8)")
        except OSError as e:
            value, problem = parse_company(""), f"company.txt can't be read: {e.strerror or e}"
        _company_cache.update(key=key, value=value, problem=problem)
    return dict(_company_cache["value"])


def company_problem():
    """Why company() came out empty although the operator may have filled the file in: missing,
    unreadable or not UTF-8 ('' when it was read)."""
    company()
    return _company_cache["problem"]


DB_LOCK = threading.Lock()


ANY_PEER = "*"  # in ZASYA_TRUSTED_PROXIES: whatever connects is the platform's proxy (see trusted_peer)


def parse_networks(text):
    """'127.0.0.1, 10.0.0.0/8' -> [ip_network, ...]; '*' stays '*' (ANY_PEER). Invalid entries are
    reported and skipped."""
    out = []
    for part in text.split(","):
        part = part.strip()
        if part == ANY_PEER:
            out.append(ANY_PEER)
        elif part:
            try:
                out.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                print(f"WARNING: ZASYA_TRUSTED_PROXIES: {part!r} is not an IP address", file=sys.stderr)
    return out


# Reverse proxies whose X-Forwarded-For header is believed. Nobody else's is: a client can put
# anything in that header, which would let it dodge every per-IP limit.
TRUSTED_PROXIES = parse_networks(config.get("ZASYA_TRUSTED_PROXIES"))

HEADER_NAME_RE = re.compile(r"[A-Za-z0-9-]{1,64}")


def parse_header_name(text):
    """ZASYA_CLIENT_IP_HEADER: the name of a header in which a trusted proxy puts the client's
    address, e.g. X-Real-IP (Railway's documented one). '' when unset or not a header name."""
    text = text.strip()
    if text and not HEADER_NAME_RE.fullmatch(text):
        print(f"WARNING: ZASYA_CLIENT_IP_HEADER: {text!r} is not a header name; ignored", file=sys.stderr)
        return ""
    return text


# A header that a trusted proxy always sets to the client's address (overwriting what a client
# sent), read before X-Forwarded-For. For a platform whose proxy chain adds hops of its own to
# X-Forwarded-For (Railway: [client, internal or CDN hop]), where the right-most address isn't
# the client.
CLIENT_IP_HEADER = parse_header_name(config.get("ZASYA_CLIENT_IP_HEADER"))


def trusted_peer(addr):
    """The connection comes from a reverse proxy we trust: one listed in ZASYA_TRUSTED_PROXIES, or
    any address at all with '*' (a hosting platform such as Railway, whose edge proxy is the only
    way to reach the server, from addresses that aren't published)."""
    return addr is not None and any(net == ANY_PEER or addr in net for net in TRUSTED_PROXIES)


def trusted_hop(addr):
    """An address in X-Forwarded-For (or ZASYA_CLIENT_IP_HEADER) that is one of our listed proxies,
    so the client is further left. '*' never counts here: it trusts the connection's own peer only.
    A platform that adds hops of its own after the client (Railway: 100.64.0.0/10) needs them
    listed too, or ZASYA_CLIENT_IP_HEADER."""
    return any(net != ANY_PEER and addr in net for net in TRUSTED_PROXIES)


def parse_ip(text):
    try:
        return ipaddress.ip_address(text.strip())
    except ValueError:
        return None


def network_key(addr):
    """What per-IP limits count: the IPv4 address, or for IPv6 the /64 it is in (a phone or
    home gets a whole /64 and can switch addresses inside it at will)."""
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.version == 4 or addr.is_loopback:
        return str(addr)
    return str(ipaddress.ip_network(f"{addr}/64", strict=False))


class RateLimit:
    """Sliding-window counter per key (a client network). Thread-safe."""

    MAX_KEYS = 10000

    def __init__(self, limit, seconds):
        self.limit, self.seconds = limit, seconds
        self.hits = {}  # key -> [timestamps], ordered by last use
        self.lock = threading.Lock()

    def _recent(self, key, now):
        hits = [t for t in self.hits.pop(key, ()) if t > now - self.seconds]
        if hits:
            self.hits[key] = hits  # re-inserted at the end: most recently used
        return hits

    def _tidy(self, now):
        """Forget keys idle for a whole window (they are at the front), and the least recently
        used ones beyond MAX_KEYS, so the table can't grow without bound."""
        while self.hits:
            key = next(iter(self.hits))
            hits = self.hits[key]
            if hits and hits[-1] > now - self.seconds and len(self.hits) <= self.MAX_KEYS:
                return
            del self.hits[key]

    def exceeded(self, key):
        with self.lock:
            return len(self._recent(key, time.time())) >= self.limit

    def add(self, key):
        with self.lock:
            now = time.time()
            self.hits[key] = self._recent(key, now) + [now]
            self._tidy(now)

    def take(self, key):
        """Count one hit unless the limit is reached. False = over the limit."""
        with self.lock:
            now = time.time()
            hits = self._recent(key, now)
            if len(hits) >= self.limit:
                return False
            self.hits[key] = hits + [now]
            self._tidy(now)
            return True

    def give_back(self, key):
        """Undo one take(), for an attempt that turned out not to count (a right password).
        A key left without hits is removed: _tidy() reads each key's last hit."""
        with self.lock:
            hits = self.hits.get(key)
            if hits:
                hits.pop()
            if not hits:
                self.hits.pop(key, None)


REPORT_LIMIT = RateLimit(REPORTS_PER_IP_PER_HOUR, 3600)
USER_REPORT_LIMIT = RateLimit(REPORTS_PER_USER_PER_HOUR, 3600)  # per account, on top of the network limit
FLAG_LIMIT = RateLimit(FLAGS_PER_IP_PER_HOUR, 3600)
LIKE_LIMIT = RateLimit(LIKES_PER_USER_PER_HOUR, 3600)  # per account
REPORT_DELETE_LIMIT = RateLimit(REPORT_DELETES_PER_USER_PER_HOUR, 3600)  # own reports deleted, per account
BLOCK_LIMIT = RateLimit(BLOCKS_PER_USER_PER_HOUR, 3600)  # authors blocked, per account
# Accounts, per network unless noted. The per-account lockout (auth.py) is separate.
LOGIN_FAILS = RateLimit(20, 600)          # wrong passwords (logins, password changes)
REGISTER_LIMIT = RateLimit(10, 3600)      # sign-ups
EMAIL_REQUEST_LIMIT = RateLimit(5, 3600)  # "send the confirmation again" + "forgot password"
# Emails to one address (beyond these: silently not sent). Each kind has its own budget, so that
# sign-ups or confirmation requests with someone's address can't use up the password-reset emails
# that person needs, e.g. to get into an account someone locked on purpose.
VERIFY_PER_ADDRESS = RateLimit(3, 3600)   # confirmation links (sign-up, "send it again")
RESET_PER_ADDRESS = RateLimit(3, 3600)    # password-reset links
NOTICE_PER_ADDRESS = RateLimit(1, 86400)  # "someone tried to sign up with your address"
TOKEN_LIMIT = RateLimit(20, 600)          # email links opened (right or wrong)
GOOGLE_LIMIT = RateLimit(30, 600)         # Google sign-ins started, and their tickets collected
# Fix photos per network (taken only once every other check passed); per account: FIXES_PER_USER_PER_DAY.
FIX_LIMIT = RateLimit(FIXES_PER_IP_PER_HOUR, 3600)
RATE_LIMITS = (REPORT_LIMIT, USER_REPORT_LIMIT, FLAG_LIMIT, LIKE_LIMIT, REPORT_DELETE_LIMIT, BLOCK_LIMIT,
               LOGIN_FAILS, REGISTER_LIMIT, EMAIL_REQUEST_LIMIT, VERIFY_PER_ADDRESS, RESET_PER_ADDRESS,
               NOTICE_PER_ADDRESS, TOKEN_LIMIT, GOOGLE_LIMIT, FIX_LIMIT)
# AI comparisons of fix photos running at once (in the background); more are left for moderators.
AI_FIX_SLOTS = threading.BoundedSemaphore(2)


def ai_fix_auto():
    """ZASYA_AI_FIX_AUTO (default off; read at use time): with the AI check on, a fix photo the AI
    is sure about may be approved without waiting for a moderator (ai_may_approve lists the
    guards); a moderator still confirms it before the after photo is shown."""
    return config.switch("ZASYA_AI_FIX_AUTO", False)


# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    username            TEXT NOT NULL,
    username_key        TEXT NOT NULL UNIQUE,
    email               TEXT NOT NULL,
    email_key           TEXT NOT NULL UNIQUE,
    password_hash       TEXT NOT NULL,
    role                TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'moderator')),
    email_verified      INTEGER NOT NULL DEFAULT 0,
    banned              INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    last_login_at       TEXT,
    password_changed_at TEXT NOT NULL,
    terms_accepted_at   TEXT,
    is_reviewer         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    id           INTEGER PRIMARY KEY,
    token_hash   TEXT NOT NULL UNIQUE,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('web', 'app')),
    scope        TEXT CHECK (scope IN ('app', 'user', 'moderator')),
    csrf_token   TEXT,
    created_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_tokens (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose    TEXT NOT NULL CHECK (purpose IN ('verify_email', 'reset_password')),
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at    TEXT
);
CREATE TABLE IF NOT EXISTS login_failures (
    key             TEXT PRIMARY KEY,
    failures        INTEGER NOT NULL,
    first_failed_at TEXT NOT NULL,
    locked_until    TEXT
);
CREATE TABLE IF NOT EXISTS username_reservations (
    username_key TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL
);
-- Accounts at Google linked to accounts here (auth.identity_user). subject: Google's 'sub'.
-- What a moderator did to someone's posts (a photo hidden or deleted, a whole issue deleted), with
-- the reason and an optional note: shown to that person the next time they open Zasya (in
-- /api/auth/me), until they say they've seen it (POST /api/auth/notices/seen).
CREATE TABLE IF NOT EXISTS notices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('report_hidden', 'report_deleted', 'issue_deleted')),
    reason      TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    issue_id    INTEGER,
    report_id   INTEGER,
    description TEXT NOT NULL DEFAULT '',
    tags        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    seen_at     TEXT
);
CREATE INDEX IF NOT EXISTS notices_user ON notices(user_id, seen_at);
CREATE TABLE IF NOT EXISTS user_identities (
    provider   TEXT NOT NULL CHECK (provider IN ('google')),
    subject    TEXT NOT NULL,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (provider, subject)
);
-- A sign-in with Google on its way (GET /api/auth/google/start, until the callback): what the
-- callback must check. Kept GOOGLE_FLOW_TTL; only the state's SHA-256 is stored.
CREATE TABLE IF NOT EXISTS oauth_flows (
    id            INTEGER PRIMARY KEY,
    state_hash    TEXT NOT NULL UNIQUE,
    client        TEXT NOT NULL CHECK (client IN ('web', 'app')),
    nonce         TEXT NOT NULL,
    verifier      TEXT NOT NULL,   -- PKCE verifier for Google's token endpoint
    app_challenge TEXT,            -- the app's own PKCE challenge, for its ticket
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL
);
-- A finished Google sign-in waiting for its page or app to collect it (POST /api/auth/google/redeem):
-- an account to sign in to (user_id), or none yet (a new person, who picks a username first).
CREATE TABLE IF NOT EXISTS oauth_tickets (
    id            INTEGER PRIMARY KEY,
    ticket_hash   TEXT NOT NULL UNIQUE,
    client        TEXT NOT NULL CHECK (client IN ('web', 'app')),
    app_challenge TEXT,
    user_id       INTEGER REFERENCES users(id) ON DELETE CASCADE,
    subject       TEXT NOT NULL,
    email         TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS issues (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    lat          REAL NOT NULL,
    lng          REAL NOT NULL,
    province     TEXT NOT NULL,
    district     TEXT,
    status       TEXT NOT NULL DEFAULT 'open',
    report_count INTEGER NOT NULL DEFAULT 0,
    like_count   INTEGER NOT NULL DEFAULT 0,
    fixed_votes  INTEGER NOT NULL DEFAULT 0,
    is_demo      INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    fixed_at     TEXT,
    hidden       INTEGER NOT NULL DEFAULT 0,
    cover_photo  TEXT,
    cover_thumb  TEXT,
    summary_description TEXT NOT NULL DEFAULT '',
    tags_text    TEXT NOT NULL DEFAULT '',
    fix_pending  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reports (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id      INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    photo         TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    lat           REAL NOT NULL,
    lng           REAL NOT NULL,
    accuracy      REAL,
    device_id     TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    tags          TEXT NOT NULL DEFAULT '',
    hidden        INTEGER NOT NULL DEFAULT 0,
    hidden_reason TEXT,
    moderation    TEXT NOT NULL DEFAULT 'skipped',
    faces_blurred INTEGER NOT NULL DEFAULT 0,
    reviewed      INTEGER NOT NULL DEFAULT 0,
    user_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
    thumb         TEXT
);
CREATE TABLE IF NOT EXISTS issue_tags (
    issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    tag      TEXT NOT NULL,
    PRIMARY KEY (issue_id, tag)
);
CREATE TABLE IF NOT EXISTS likes (
    issue_id   INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    device_id  TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (issue_id, device_id)
);
CREATE TABLE IF NOT EXISTS account_likes (
    issue_id   INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (issue_id, user_id)
);
CREATE TABLE IF NOT EXISTS fixed_votes (  -- the anonymous "it's fixed" votes of older versions: kept, unused
    issue_id   INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    device_id  TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (issue_id, device_id)
);
-- "It's fixed": a photo taken at the place (within FIX_MAX_DISTANCE_M), checked by a moderator.
CREATE TABLE IF NOT EXISTS fix_claims (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id       INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    user_id        INTEGER REFERENCES users(id) ON DELETE SET NULL,  -- NULL: demo seed, 'votes', deleted account
    photo          TEXT NOT NULL DEFAULT '',  -- '' = no file (a 'votes' claim, or its files were deleted)
    thumb          TEXT,                      -- as reports.thumb: NULL none made, '' the photo serves
    lat            REAL NOT NULL,             -- the claimant's position: exact while pending, then ~100 m
    lng            REAL NOT NULL,
    accuracy       REAL,
    distance_m     REAL NOT NULL DEFAULT 0,
    faces_blurred  INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'approved', 'rejected', 'reopened')),
    reject_reason  TEXT,                      -- not_fixed | different_place | unclear | inappropriate
    reviewed_by    TEXT CHECK (reviewed_by IS NULL OR reviewed_by IN ('moderator', 'ai', 'votes')),
    moderator_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at    TEXT,
    ai_approved_at TEXT,                      -- when the AI approved it (kept after a moderator confirms)
    reopened_at    TEXT,
    ai_verdict     TEXT,
    ai_confidence  REAL,
    ai_reason_mn   TEXT,
    ai_reason_en   TEXT,
    created_at     TEXT NOT NULL
);
-- "Report post": someone says a whole issue is fake, a duplicate, in the wrong place or offensive.
CREATE TABLE IF NOT EXISTS issue_flags (
    issue_id   INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    device_id  TEXT NOT NULL,
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    kept       INTEGER NOT NULL DEFAULT 0,  -- 1: a moderator saw it and kept the post
    PRIMARY KEY (issue_id, device_id)
);
CREATE TABLE IF NOT EXISTS photo_flags (
    report_id  INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    device_id  TEXT NOT NULL,  -- the flagger's device id, or account_flag_key() ('account:<id>')
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    ip         TEXT,           -- no longer stored (always NULL; migrate() empties old values)
    PRIMARY KEY (report_id, device_id)
);
CREATE TABLE IF NOT EXISTS rejections (
    id         INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    reason     TEXT NOT NULL,
    lat        REAL,
    lng        REAL,
    province   TEXT,
    district   TEXT,
    device_id  TEXT NOT NULL,
    ip         TEXT NOT NULL,
    user_id    INTEGER
);
CREATE TABLE IF NOT EXISTS blocks (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,  -- who blocked
    author     TEXT NOT NULL,  -- whom (AUTHOR_SQL): 'u' + account id, 'd' + device id before accounts
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, author)
);
CREATE INDEX IF NOT EXISTS idx_reports_issue ON reports(issue_id);
CREATE INDEX IF NOT EXISTS idx_reports_photo ON reports(photo);
CREATE INDEX IF NOT EXISTS idx_issues_latlng ON issues(lat, lng);
CREATE INDEX IF NOT EXISTS idx_tags_tag ON issue_tags(tag);
CREATE INDEX IF NOT EXISTS idx_rejections_time ON rejections(created_at);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_account_likes_user ON account_likes(user_id);
CREATE INDEX IF NOT EXISTS idx_auth_tokens_user ON auth_tokens(user_id, purpose);
CREATE INDEX IF NOT EXISTS idx_users_unconfirmed ON users(email_verified, created_at);
CREATE INDEX IF NOT EXISTS idx_blocks_author ON blocks(author);
CREATE INDEX IF NOT EXISTS idx_user_identities_user ON user_identities(user_id);
CREATE INDEX IF NOT EXISTS idx_fix_claims_issue ON fix_claims(issue_id, status);
CREATE INDEX IF NOT EXISTS idx_fix_claims_user ON fix_claims(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_fix_claims_photo ON fix_claims(photo);
CREATE INDEX IF NOT EXISTS idx_fix_claims_thumb ON fix_claims(thumb);
CREATE UNIQUE INDEX IF NOT EXISTS idx_fix_claims_one_pending ON fix_claims(issue_id) WHERE status = 'pending';
"""

# Columns added after the first release: (table, column, declaration).
MIGRATIONS = [
    ("reports", "tags", "TEXT NOT NULL DEFAULT ''"),
    ("reports", "hidden", "INTEGER NOT NULL DEFAULT 0"),
    ("reports", "hidden_reason", "TEXT"),
    ("reports", "moderation", "TEXT NOT NULL DEFAULT 'skipped'"),
    ("reports", "faces_blurred", "INTEGER NOT NULL DEFAULT 0"),
    ("reports", "reviewed", "INTEGER NOT NULL DEFAULT 0"),
    ("issues", "hidden", "INTEGER NOT NULL DEFAULT 0"),
    ("photo_flags", "ip", "TEXT"),
    ("reports", "user_id", "INTEGER REFERENCES users(id) ON DELETE SET NULL"),  # NULL: from before accounts
    ("rejections", "user_id", "INTEGER"),
    ("sessions", "scope", "TEXT CHECK (scope IN ('app', 'user', 'moderator'))"),
    ("users", "terms_accepted_at", "TEXT"),                      # NULL: signed up before the terms
    ("users", "is_reviewer", "INTEGER NOT NULL DEFAULT 0"),      # App Review's account (CLI only)
    # A list summary straight from the issue row (kept by refresh_counts): no queries per issue.
    ("issues", "cover_photo", "TEXT"),
    ("issues", "cover_thumb", "TEXT"),
    ("issues", "summary_description", "TEXT NOT NULL DEFAULT ''"),
    ("issues", "tags_text", "TEXT NOT NULL DEFAULT ''"),
    # The photo's small copy for lists: NULL = none made yet, '' = none (the photo serves).
    ("reports", "thumb", "TEXT"),
    # When the photo was taken, for a report finished later from a draft in the app (NULL: sent
    # at once, created_at is that time).
    ("reports", "taken_at", "TEXT"),
    # Why a moderator banned the account (BAN_REASONS) and their note, said at sign-in.
    ("users", "ban_reason", "TEXT"),
    ("users", "ban_note", "TEXT"),
    # 1 while a fix photo waits to be checked (kept by refresh_counts).
    ("issues", "fix_pending", "INTEGER NOT NULL DEFAULT 0"),
]


_data_version = 0
_data_version_lock = threading.Lock()


def data_version():
    """A number that changes after every committed write of this process (see db()): what the
    issue-list cache (LIST_CACHE) is valid for."""
    return _data_version


def data_changed():
    global _data_version
    with _data_version_lock:
        _data_version += 1


def fold(text):
    """zfold(text) in SQL: the text with case removed in every script (Python's casefold), for
    searches that ignore case. SQLite's own LIKE and lower() fold only ASCII, so 'нүх' would not
    find 'Нүх'. Then NFC, so a letter sent in two parts (й as и + a breve, ё as е + a diaeresis,
    as some keyboards and pastes do) is the same as the one-part letter; ё stays apart from е.
    Report text is stored as sent. NULL stays NULL."""
    return unicodedata.normalize("NFC", text.casefold()) if isinstance(text, str) else text


def connect(path, **kwargs):
    """sqlite3.connect() with zfold() (see fold) on the connection. Every connection the server opens
    is made here, so any query may use it."""
    conn = sqlite3.connect(path, **kwargs)
    conn.create_function("zfold", 1, fold, deterministic=True)
    return conn


@contextmanager
def db():
    """Open a connection; commit on success, roll back on error, always close. A commit that
    changed rows moves data_version() on (after the commit, so a cached answer can't be newer than
    the version it is filed under)."""
    conn = connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA secure_delete = ON")  # deleted text (descriptions, device ids) is overwritten
    try:
        with conn:
            yield conn
        if conn.total_changes:
            data_changed()
    finally:
        conn.close()


def init_db():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    LIST_CACHE.clear()
    with db() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        migrate(conn)
        purge_rejections(conn)
        purge_unconfirmed(conn)
        files = purge_reviewer_reports(conn)
        files += purge_fix_claims(conn)
    for name in files:  # only after the delete has been committed
        remove_upload(name)


def migrate(conn):
    """Add missing columns to a database made by an older version. Safe to run every start."""
    for table, column, decl in MIGRATIONS:
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column in have:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        if (table, column) == ("reports", "tags"):
            # Tags used to be kept per issue only: give every old report its issue's tags.
            by_issue = {}
            for r in conn.execute("SELECT issue_id, tag FROM issue_tags ORDER BY issue_id, tag"):
                by_issue.setdefault(r["issue_id"], []).append(r["tag"])
            conn.executemany("UPDATE reports SET tags = ? WHERE issue_id = ?",
                             [(",".join(tags), issue_id) for issue_id, tags in by_issue.items()])
    # Indexes on migrated columns: only once the column exists.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_user ON reports(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_thumb ON reports(thumb)")
    # Photo flags kept their network only so that flags from 3 networks could hide a photo. Flags
    # hide nothing now (moderators decide), so the network isn't stored and old ones are wiped.
    conn.execute("UPDATE photo_flags SET ip = NULL WHERE ip IS NOT NULL")
    # Older versions keyed an account's flag (a block without a device id) 'account-<id>', which
    # anyone could ask about as a device id (?device_id=): give those the key no device id can be.
    conn.execute("""UPDATE OR IGNORE photo_flags SET device_id = 'account:' || substr(device_id, 9)
                    WHERE device_id GLOB 'account-[0-9]*' AND substr(device_id, 9) NOT GLOB '*[^0-9]*'""")
    # Tags that are no longer offered become 'other' (reports, and their issues' tags).
    retire_tags(conn)
    # An accuracy that isn't a sensible number (older versions stored any float, infinity too,
    # which no JSON answer can carry) is forgotten.
    conn.execute("UPDATE reports SET accuracy = NULL WHERE accuracy IS NOT NULL "
                 "AND NOT (accuracy >= 0 AND accuracy <= ?)", (MAX_ACCURACY_M,))
    # Issues closed by the old anonymous "it's fixed" votes stay Fixed, and wait in the moderators'
    # Fixes queue (as 'votes' claims) until one of them confirms or reopens them.
    queue_legacy_fixed(conn)
    conn.execute("""UPDATE issues SET fix_pending = EXISTS (SELECT 1 FROM fix_claims c
                                                           WHERE c.issue_id = issues.id AND c.status = 'pending')
                    WHERE fix_pending != EXISTS (SELECT 1 FROM fix_claims c
                                                 WHERE c.issue_id = issues.id AND c.status = 'pending')""")
    backfill_summaries(conn)
    relocate_issues(conn)
    # Sessions from before scopes (every start, in case an older server version still wrote some):
    # the app's are 'app'; a browser's keeps moderator powers only if its account is a moderator.
    # Their expiry stays as it was: at most 12 hours after the sign-in.
    conn.execute("""UPDATE sessions SET scope = CASE
                      WHEN kind = 'app' THEN 'app'
                      WHEN (SELECT role FROM users WHERE id = sessions.user_id) = 'moderator' THEN 'moderator'
                      ELSE 'user' END
                    WHERE scope IS NULL""")


def backfill_summaries(conn):
    """Set issues.cover_photo, cover_thumb, summary_description and tags_text as refresh_counts()
    keeps them, from the same data the list used to query per issue (the first visible report, the
    first visible description, issue_tags), wherever they differ: a database from before these
    columns, or one an older server version wrote to. Runs at every start; only differing rows are
    written."""
    tags = {}
    for r in conn.execute("SELECT issue_id, tag FROM issue_tags ORDER BY issue_id, tag"):
        tags.setdefault(r["issue_id"], []).append(r["tag"])
    changes = []
    for r in conn.execute(
            """SELECT i.id, i.cover_photo, i.cover_thumb, i.summary_description, i.tags_text, c.photo, c.thumb,
                      COALESCE((SELECT description FROM reports d WHERE d.issue_id = i.id AND d.hidden = 0
                                AND d.description != '' ORDER BY d.id LIMIT 1), '') AS description
               FROM issues i LEFT JOIN reports c ON c.id = (SELECT MIN(id) FROM reports WHERE issue_id = i.id AND hidden = 0)"""):
        want = (r["photo"], r["thumb"], r["description"], ",".join(tags.get(r["id"], [])))
        if want != (r["cover_photo"], r["cover_thumb"], r["summary_description"], r["tags_text"]):
            changes.append(want + (r["id"],))
    conn.executemany("""UPDATE issues SET cover_photo = ?, cover_thumb = ?, summary_description = ?, tags_text = ?
                        WHERE id = ?""", changes)
    return len(changes)


def relocate_issues(conn):
    """Give every issue the province and district its place is in (place()), wherever they differ:
    issues placed by an older version (the nearest district or aimag centre, often wrong near a
    district border) or by older boundaries (areas.json). Runs at every start; only differing rows
    are written. Returns their number. Rejected uploads keep theirs: only a rounded place (~100 m)
    is kept for them, and they go after REJECTIONS_KEEP_DAYS."""
    changes = []
    for r in conn.execute("SELECT id, lat, lng, province, district FROM issues"):
        want = place(r["lat"], r["lng"])
        if want != (r["province"], r["district"]):
            changes.append(want + (r["id"],))
    conn.executemany("UPDATE issues SET province = ?, district = ? WHERE id = ?", changes)
    return len(changes)


def retire_tags(conn):
    """Reports tagged with a RETIRED_TAGS tag get 'other' instead (retire()), and their issues'
    tags are refreshed. Nothing is deleted. Runs at every start; a second run finds nothing.
    Returns the number of issues refreshed."""
    like = " OR ".join(["(',' || tags || ',') LIKE ?"] * len(RETIRED_TAGS))
    rows = conn.execute(f"SELECT id, issue_id, tags FROM reports WHERE {like}",
                        [f"%,{t},%" for t in RETIRED_TAGS]).fetchall()
    conn.executemany("UPDATE reports SET tags = ? WHERE id = ?",
                     [(",".join(retire(tag_list(r["tags"]))), r["id"]) for r in rows])
    affected = {r["issue_id"] for r in rows}
    marks = ",".join("?" * len(RETIRED_TAGS))
    affected.update(r[0] for r in conn.execute(
        f"SELECT DISTINCT issue_id FROM issue_tags WHERE tag IN ({marks})", RETIRED_TAGS))
    for issue_id in sorted(affected):
        refresh_counts(conn, issue_id)
    return len(affected)


def queue_legacy_fixed(conn):
    """An issue closed by the old anonymous votes (Fixed, not a demo, and no approved fix claim)
    gets an approved claim from 'votes', without a photo: it stays Fixed and waits in the
    moderators' Fixes queue to be confirmed or reopened. Every start; returns how many were added."""
    rows = conn.execute(
        """SELECT id, lat, lng, COALESCE(fixed_at, updated_at) AS at FROM issues i
           WHERE i.status = 'fixed' AND i.is_demo = 0
             AND NOT EXISTS (SELECT 1 FROM fix_claims c WHERE c.issue_id = i.id AND c.status = 'approved')""").fetchall()
    conn.executemany(
        """INSERT INTO fix_claims (issue_id, user_id, photo, thumb, lat, lng, distance_m, status, reviewed_by,
                                   reviewed_at, created_at)
           VALUES (?, NULL, '', NULL, ?, ?, 0, 'approved', 'votes', ?, ?)""",
        [(r["id"], round(r["lat"], 3), round(r["lng"], 3), r["at"], r["at"]) for r in rows])
    return len(rows)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ago_iso(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- helpers

class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


TAG_RE = re.compile(r"[^\w\-]+", re.UNICODE)
MEDIA_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def clean_tags(raw):
    if isinstance(raw, str):
        raw = raw.split(",")
    if not isinstance(raw, list):
        return []
    out = []
    for t in raw:
        if not isinstance(t, str):
            continue
        t = TAG_RE.sub("-", t.strip().lower()).strip("-_")[:30]
        if t and t not in out:
            out.append(t)
    return out[:MAX_TAGS]


def tag_list(text):
    """reports.tags ('a,b') -> ['a', 'b']."""
    return [t for t in (text or "").split(",") if t]


def retire(tags):
    """Tags with every RETIRED_TAGS tag replaced by 'other', duplicates dropped (first one kept):
    ['trash', 'stray-dogs'] -> ['trash', 'other']; ['other', 'flooding'] -> ['other']."""
    out = []
    for t in tags:
        t = "other" if t in RETIRED_TAGS else t
        if t not in out:
            out.append(t)
    return out


def clean_accuracy(value):
    """The GPS accuracy a client sent, in metres: a finite number from 0 to MAX_ACCURACY_M, else
    None (not stored)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            value = float(value)
        except OverflowError:  # an integer too big for a float
            return None
        if math.isfinite(value) and 0 <= value <= MAX_ACCURACY_M:
            return value
    return None


def clean_device(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_\-]{8,64}", raw):
        raise ApiError(400, "bad_device", "device_id must be 8-64 letters, digits, '-' or '_'")
    return raw


def parse_coord(value, name, lo, hi):
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):  # OverflowError: a JSON integer too big for a float
        raise ApiError(400, "bad_" + name, f"{name} must be a number")
    if not (lo <= v <= hi):
        raise ApiError(400, "bad_" + name, f"{name} out of range")
    return v


def read_photo(data):
    """base64 (or a data: URL) -> (bytes, extension). Checks size and file type."""
    if not isinstance(data, str) or not data:
        raise ApiError(400, "no_photo", "A photo is required")
    if data.startswith("data:"):
        data = data.split(",", 1)[-1]
    try:
        raw = base64.b64decode(data, validate=False)
    except Exception:
        raise ApiError(400, "bad_photo", "Photo is not valid base64")
    if len(raw) > MAX_PHOTO:
        raise ApiError(413, "photo_too_large", "Photo is larger than 8 MB")
    if raw[:3] == b"\xff\xd8\xff":
        return raw, "jpg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return raw, "png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return raw, "webp"
    raise ApiError(415, "bad_photo_type", "Photo must be JPEG, PNG or WebP")


def write_upload(data, ext):
    name = f"{uuid.uuid4().hex}.{ext}"
    with open(os.path.join(UPLOAD_DIR, name), "wb") as f:
        f.write(data)
    return name


def thumb_name(photo):
    """'<uuid>.jpg' -> '<uuid>_t.jpg': the thumbnail lives next to its photo."""
    return photo.rsplit(".", 1)[0] + "_t.jpg"


def write_thumb(photo, data):
    name = thumb_name(photo)
    with open(os.path.join(UPLOAD_DIR, name), "wb") as f:
        f.write(data)
    return name


def make_thumb(photo, data):
    """Write the thumbnail of a stored photo (`data` = its bytes). Returns its name, or '' when
    the photo can't be shrunk or its thumbnail would be no smaller (a small, simple picture such as
    the demo seed's PNGs): the photo itself then serves as the thumbnail."""
    try:
        small = imaging.make_thumbnail(data)
    except Exception as e:  # never fail an upload or the start over a thumbnail
        print(f"WARNING: no thumbnail for {photo}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        small = None
    return write_thumb(photo, small) if small and len(small) < len(data) else ""


def write_photo(data, ext):
    """Store a photo that is ready to publish and, with OpenCV, its thumbnail for lists (made from
    the stored photo, so its faces are blurred too). Returns (photo, thumb): thumb is None without
    OpenCV (the photo serves as its own thumbnail until a start with OpenCV makes one)."""
    photo = write_upload(data, ext)
    if not imaging.available():
        return photo, None
    try:
        return photo, make_thumb(photo, data)
    except Exception:
        remove_upload(photo)
        raise


def remove_files(*names):
    """Delete stored photos / thumbnails (None and '' are skipped)."""
    for name in names:
        if name:
            remove_upload(name)


def remove_upload(name):
    """Delete a stored photo. On Windows a file that is open elsewhere for a moment (being
    served, or scanned by antivirus) can't be deleted, so retry briefly; if it still fails,
    say so. The file is no longer served, and sweep_uploads() removes it at the next start."""
    path = os.path.join(UPLOAD_DIR, os.path.basename(name))
    for attempt in range(5):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError as e:
            if attempt == 4:
                print(f"WARNING: could not delete {path} ({e}); it will be deleted at the next start",
                      file=sys.stderr, flush=True)
                return False
            time.sleep(0.2 * (attempt + 1))


UPLOAD_NAME_RE = re.compile(r"^[0-9a-f]{32}(\.jpg|\.png|\.webp|_t\.jpg)$")


def sweep_uploads(min_age=600):
    """Delete stored photos and thumbnails that no report or fix claim refers to any more (a delete
    that failed earlier). Files younger than min_age seconds are left alone: they may belong to an
    upload in progress."""
    with db() as conn:
        used = set()
        for r in conn.execute("SELECT photo, thumb FROM reports UNION ALL SELECT photo, thumb FROM fix_claims"):
            used.update(name for name in (r["photo"], r["thumb"]) if name)
    removed = 0
    for name in os.listdir(UPLOAD_DIR):
        path = os.path.join(UPLOAD_DIR, name)
        if UPLOAD_NAME_RE.match(name) and name not in used:
            try:
                if time.time() - os.path.getmtime(path) >= min_age and remove_upload(name):
                    removed += 1
            except OSError:
                pass
    if removed:
        print(f"Deleted {removed} photo file(s) left over from earlier deletes.", flush=True)
    return removed


def backfill_thumbnails(batch=50):
    """Make the thumbnails that are missing (photos from before thumbnails, or stored while OpenCV
    wasn't installed). Nothing without OpenCV. Runs in the background at startup; a report deleted
    meanwhile takes its new thumbnail along. Returns the number made."""
    if not imaging.available():
        return 0
    made, last = 0, 0
    while True:
        with db() as conn:
            rows = conn.execute("SELECT id, issue_id, photo FROM reports WHERE thumb IS NULL AND id > ? "
                                "ORDER BY id LIMIT ?", (last, batch)).fetchall()
        if not rows:
            return made
        last = rows[-1]["id"]
        done = []
        for r in rows:
            try:
                with open(os.path.join(UPLOAD_DIR, os.path.basename(r["photo"])), "rb") as f:
                    data = f.read()
            except OSError:
                data = None  # file gone: the report is broken anyway; don't try again
            done.append((r, make_thumb(r["photo"], data) if data else ""))
        with DB_LOCK, db() as conn:
            stale = []
            for r, thumb in done:
                if conn.execute("UPDATE reports SET thumb = ? WHERE id = ? AND thumb IS NULL",
                                (thumb, r["id"])).rowcount:
                    conn.execute("UPDATE issues SET cover_thumb = ? WHERE id = ? AND cover_photo = ?",
                                 (thumb, r["issue_id"], r["photo"]))
                    made += bool(thumb)
                elif not conn.execute("SELECT 1 FROM reports WHERE id = ?", (r["id"],)).fetchone():
                    stale.append(thumb)  # the report was deleted meanwhile
        remove_files(*stale)


def backfill_thumbnails_in_background():
    """backfill_thumbnails() without delaying the start: until a photo has its thumbnail, lists
    show the photo itself."""
    def run():
        try:
            made = backfill_thumbnails()
        except Exception as e:
            print(f"WARNING: making thumbnails stopped: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            return
        if made:
            print(f"Made {made} thumbnail(s) for photos from before thumbnails.", flush=True)

    thread = threading.Thread(target=run, name="zasya-thumbnails", daemon=True)
    thread.start()
    return thread


def decode_photo(raw, size):
    """Decode, shrink and find faces. Decoding is what needs memory (up to ~120 MB for a
    40 MP photo), so only PHOTO_SLOTS photos are decoded at once; the full-size picture is
    dropped before the (slow) AI check. Returns (image <= 1600 px, face boxes in it)."""
    if not PHOTO_SLOTS.acquire(timeout=PHOTO_WAIT):
        raise ApiError(503, "busy", "The server is busy. Please try again in a minute.")
    try:
        try:
            full = imaging.decode(raw, size)
        except Exception:
            full = None
        if full is None:
            raise ApiError(400, "bad_photo", "Photo could not be read")
        img = imaging.shrink(full)
        height, width = img.shape[:2]
        return img, imaging.clamp_boxes(imaging.detect_faces(img, full), width, height)
    finally:
        PHOTO_SLOTS.release()


def lenient(verdict, reasons):
    """A rejection for one of `reasons` turned into "unchecked" (stored, and in the moderators'
    Unchecked queue); any other verdict as it is."""
    if verdict.moderation == "rejected" and verdict.reason in reasons:
        return moderation.Verdict("unchecked", faces=verdict.faces, request_id=verdict.request_id)
    return verdict


def process_photo(raw, ext, text="", lenient_reasons=(), hazard_check=True):
    """check_photo_upload(), then the memory the photo needed goes back to the system."""
    try:
        return check_photo_upload(raw, ext, text, lenient_reasons, hazard_check)
    finally:
        imaging.trim_memory()


def check_photo_upload(raw, ext, text="", lenient_reasons=(), hazard_check=True):
    """Check, clean and blur an uploaded photo. This is the slow part (AI call,
    image work), so it runs outside DB_LOCK. `text` (the description and tags) is
    judged by the AI check along with the photo; rejections for `lenient_reasons`
    are let through as "unchecked" (App Review's account). hazard_check=False (fix
    photos: a repaired road shows no hazard) skips the AI photo check; the size
    limits, the metadata strip, the selfie rule and face blurring still apply (where
    face blurring relies on the AI check, it is asked for the faces only).
    Returns (bytes, ext, verdict, faces_blurred); bytes is None when the photo was
    refused (the AI check, or the selfie rule)."""
    size = imaging.probe_dimensions(raw)
    if size is None:
        raise ApiError(400, "bad_photo", "Photo could not be read")
    if imaging.too_large(*size):  # decompression-bomb guard, before anything decodes it
        raise ApiError(413, "photo_too_large",
                       f"Photo is too large (max {imaging.MAX_SIDE} px per side, 40 megapixels)")

    if not imaging.available():
        # No OpenCV: the photo can't be re-encoded, so it is stored as uploaded minus its metadata
        # (EXIF with the GPS position, XMP, comments; the JPEG orientation stays so it shows
        # upright). A file whose structure isn't understood can't be cleaned and is refused.
        # The AI check runs on a copy without any metadata, if that is small enough to send.
        stored = imaging.strip_metadata(raw, keep_orientation=True)
        if stored is None:
            raise ApiError(400, "bad_photo", "Photo could not be read")
        verdict = moderation.Verdict("skipped")
        if hazard_check and moderation.enabled():
            bare = imaging.strip_metadata(raw)
            if bare is None or len(bare) > AI_MAX_RAW:
                moderation.log("AI check skipped: the photo can't be sent without OpenCV "
                               f"({'unknown file structure' if bare is None else f'{len(bare)} bytes'}); "
                               "photo accepted as unchecked")
                verdict = moderation.Verdict("unchecked")
            else:
                verdict = lenient(moderation.check_photo(bare, size[0], size[1], media_type=MEDIA_TYPES[ext],
                                                         text=text), lenient_reasons)
        return (None if verdict.moderation == "rejected" else stored), ext, verdict, 0

    img, found = decode_photo(raw, size)
    height, width = img.shape[:2]
    if imaging.close_faces(img, CLOSE_FACE_RATIO):
        # Free selfie / "friend posing" check. It runs first, so such photos never cost an AI call.
        return None, "jpg", moderation.Verdict("rejected", "person_main_subject"), 0
    clean = imaging.encode_jpeg(img)  # no EXIF/GPS; this is also what the AI check sees
    if hazard_check:
        verdict = lenient(moderation.check_photo(clean, width, height, text=text), lenient_reasons)
    elif not imaging.status()[1] and moderation.enabled():
        # No face detector (its model file is missing): as for report photos, the AI check finds the
        # faces to blur, and its person_main_subject stands in for the selfie rule. Its hazard verdict
        # doesn't apply to a mended road, so nothing else it says refuses the photo.
        ai = moderation.check_photo(clean, width, height)
        if ai.moderation == "rejected" and ai.reason == "person_main_subject":
            verdict = ai
        else:
            verdict = moderation.Verdict("skipped", faces=ai.faces, request_id=ai.request_id)
    else:
        verdict = moderation.Verdict("skipped")
    if verdict.moderation == "rejected":
        return None, "jpg", verdict, 0
    extra = imaging.clamp_boxes(verdict.faces, width, height)
    if found or extra:
        clean = imaging.encode_jpeg(imaging.blur_regions(img, found + extra))
    return clean, "jpg", verdict, imaging.count_faces(found, extra)


def refresh_counts(conn, issue_id):
    """Recompute denormalised data for one issue from its visible reports:
    counters, tags, and whether the issue is hidden (no visible report left).
    Reporters are counted per account; reports from before accounts per device. Likes are the
    accounts' likes plus the anonymous per-device likes given before liking needed an account
    (that table is only read now, so no issue loses its ranking).
    The list summary is kept on the issue row too (cover photo and its thumbnail = the first
    visible report's, the first visible description, the tags, whether a fix photo waits to be
    checked), so listing issues needs no query per issue. fixed_votes still counts the old
    anonymous votes (nothing adds to them any more)."""
    tags, cover, description = set(), None, ""
    for r in conn.execute("SELECT photo, thumb, description, tags FROM reports WHERE issue_id = ? AND hidden = 0 "
                          "ORDER BY id", (issue_id,)):
        tags.update(tag_list(r["tags"]))
        cover = cover or r
        description = description or r["description"]
    tags = sorted(tags)
    conn.execute("DELETE FROM issue_tags WHERE issue_id = ?", (issue_id,))
    conn.executemany("INSERT INTO issue_tags (issue_id, tag) VALUES (?, ?)", [(issue_id, t) for t in tags])
    conn.execute(
        """UPDATE issues SET
             report_count = (SELECT COUNT(DISTINCT COALESCE('u' || user_id, 'd' || device_id))
                             FROM reports WHERE issue_id = :id AND hidden = 0),
             like_count   = (SELECT COUNT(*) FROM likes WHERE issue_id = :id)
                            + (SELECT COUNT(*) FROM account_likes WHERE issue_id = :id),
             fixed_votes  = (SELECT COUNT(*) FROM fixed_votes WHERE issue_id = :id),
             hidden       = NOT EXISTS (SELECT 1 FROM reports WHERE issue_id = :id AND hidden = 0),
             fix_pending  = EXISTS (SELECT 1 FROM fix_claims WHERE issue_id = :id AND status = 'pending'),
             cover_photo  = :photo,
             cover_thumb  = :thumb,
             summary_description = :description,
             tags_text    = :tags
           WHERE id = :id""",
        {"id": issue_id, "photo": cover["photo"] if cover else None, "thumb": cover["thumb"] if cover else None,
         "description": description, "tags": ",".join(tags)},
    )


def score(row):
    # Independent reporters matter most; likes are a lighter signal.
    return row["report_count"] * 3 + row["like_count"]


def upload_url(photo, thumb=None):
    """The public address of a photo, or of its thumbnail when it has one."""
    return f"/uploads/{thumb or photo}" if photo else None


def issue_summary(row):
    """An issue for lists and the map, from its row alone (refresh_counts keeps the cover photo,
    the first description, the tags and fix_pending there). thumb_url is the cover's small copy for
    lists (the photo itself while it has none). fix_pending: a fix photo waits to be checked (the
    issue stays open meanwhile). fixed_votes is deprecated: old app builds read it."""
    return {
        "id": row["id"],
        "lat": row["lat"],
        "lng": row["lng"],
        "province": row["province"],
        "district": row["district"],
        "status": row["status"],
        "report_count": row["report_count"],
        "like_count": row["like_count"],
        "fixed_votes": row["fixed_votes"],
        "score": score(row),
        "tags": tag_list(row["tags_text"]),
        "description": row["summary_description"],
        "photo_url": upload_url(row["cover_photo"]),
        "thumb_url": upload_url(row["cover_photo"], row["cover_thumb"]),
        "is_demo": bool(row["is_demo"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "fixed_at": row["fixed_at"],
        "fix_pending": bool(row["fix_pending"]),
    }


SORTS = {
    "priority": "(report_count * 3 + like_count) DESC, updated_at DESC",
    "reports": "report_count DESC, like_count DESC, updated_at DESC",
    "likes": "like_count DESC, report_count DESC, updated_at DESC",
    "newest": "created_at DESC, id DESC",
    "oldest": "created_at ASC, id ASC",
    "updated": "updated_at DESC, id DESC",
}


def whole_number(text, most):
    """A query parameter written in ASCII digits as an int, at most `most`; None when it is empty
    or anything else. Capped, because days=99999999999 overflows the date arithmetic and
    min_reports beyond 2^63 SQLite's integers; ASCII only, because str.isdigit() also passes '²',
    which int() can't read."""
    if not (text.isascii() and text.isdigit()):
        return None
    text = text.lstrip("0") or "0"
    return most if len(text) > len(str(most)) else min(int(text), most)


def query_issues(conn, params, user_id=None):
    """The issue summaries for the list parameters. `user_id`: an account that blocked someone
    (see without_blocked, which the caller still applies): q then searches only the reports it may
    see, so a blocked author's words never bring up an issue."""
    def p(name, default=""):
        return (params.get(name) or [default])[0].strip()

    where, args = ["i.hidden = 0"], []
    status = p("status", "open")
    if status in ("open", "fixed"):
        where.append("i.status = ?")
        args.append(status)
    if p("province"):
        where.append("i.province = ?")
        args.append(p("province"))
    if p("district"):
        where.append("i.district = ?")
        args.append(p("district"))
    tags = clean_tags(p("tag"))  # comma-separated; matches issues having ANY of them
    if tags:
        marks = ",".join("?" * len(tags))
        where.append(f"EXISTS (SELECT 1 FROM issue_tags t WHERE t.issue_id = i.id AND t.tag IN ({marks}))")
        args += tags
    q = fold(p("q"))  # in any case, in any script; instr(), not LIKE, so % and _ match only themselves
    if q:
        seen = f" AND {NOT_BLOCKED_SQL.format(r='r')}" if user_id is not None else ""
        where.append("EXISTS (SELECT 1 FROM reports r WHERE r.issue_id = i.id AND r.hidden = 0 "
                     f"AND instr(zfold(r.description), ?) > 0{seen})")
        args += [q, user_id] if user_id is not None else [q]
    days = whole_number(p("days"), MAX_LIST_DAYS)
    if days is not None:
        where.append("i.created_at >= ?")
        args.append(ago_iso(days=days))
    min_reports = whole_number(p("min_reports"), MAX_LIST_COUNT)
    if min_reports is not None:
        where.append("i.report_count >= ?")
        args.append(min_reports)
    bbox = p("bbox")  # min_lat,min_lng,max_lat,max_lng
    if bbox:
        try:
            a, b, c, d = (float(x) for x in bbox.split(","))
            where.append("i.lat BETWEEN ? AND ? AND i.lng BETWEEN ? AND ?")
            args += [a, c, b, d]
        except ValueError:
            raise ApiError(400, "bad_bbox", "bbox must be min_lat,min_lng,max_lat,max_lng")

    order = SORTS.get(p("sort", "priority"), SORTS["priority"])
    limit = whole_number(p("limit"), 5000)
    limit = 1000 if limit is None else limit
    sql = "SELECT i.* FROM issues i WHERE " + " AND ".join(where)
    sql += f" ORDER BY {order} LIMIT {limit}"
    return [issue_summary(r) for r in conn.execute(sql, args)]


# What query_issues() reads from the query string: the cache key of a list.
LIST_PARAMS = ("status", "province", "district", "tag", "q", "days", "min_reports", "bbox", "sort", "limit")


class ListCache:
    """GET /api/issues is the first request of every app start and website visit, and the same few
    lists are asked for over and over. Each list is kept ready to send (JSON, gzipped JSON, ETag)
    while data_version() is unchanged, and for at most TTL seconds (writes from another process,
    e.g. the command line, don't move data_version; nor does time, which the days= filter reads)."""

    TTL, MAX = 30, 64

    def __init__(self):
        self.entries = {}
        self.lock = threading.Lock()

    def get(self, params, build):
        """(body, gzipped body or None, ETag) of the list for `params`, from build(params) if
        there is no current one."""
        key = (DB_PATH,) + tuple((params.get(name) or [""])[0].strip() for name in LIST_PARAMS)
        version, now = data_version(), time.monotonic()  # read first: see db()
        with self.lock:
            hit = self.entries.get(key)
        if hit and hit[0] == version and now - hit[1] < self.TTL:
            return hit[2]
        body = json.dumps({"issues": build(params)}, ensure_ascii=False, allow_nan=False).encode("utf-8")
        value = (body, gzip.compress(body, GZIP_LEVEL, mtime=0) if len(body) > GZIP_MIN else None,
                 f'W/"{hashlib.sha256(body).hexdigest()[:32]}"')
        with self.lock:
            self.entries.pop(key, None)
            if len(self.entries) >= self.MAX:
                self.entries.pop(next(iter(self.entries)))  # the oldest
            self.entries[key] = (version, now, value)
        return value

    def clear(self):
        with self.lock:
            self.entries.clear()


LIST_CACHE = ListCache()


def query_issues_now(params):
    """query_issues() on a connection of its own (for LIST_CACHE)."""
    with db() as conn:
        return query_issues(conn, params)


# ---------------------------------------------------------------- blocked authors
# Someone who blocks the author of a report no longer sees anything that author sent: their reports
# are left out of the issues, lists, map and duplicate check shown to that account, and an issue
# only they reported is not shown at all. An author is an account, or for reports from before
# accounts the device that sent them (as report_count counts them).
AUTHOR_SQL = "COALESCE('u' || {r}.user_id, 'd' || {r}.device_id)"
NOT_BLOCKED_SQL = f"{AUTHOR_SQL} NOT IN (SELECT author FROM blocks WHERE user_id = ?)"


def author_key(report):
    return f"u{report['user_id']}" if report["user_id"] is not None else f"d{report['device_id']}"


def blocks_anyone(conn, user_id):
    return user_id is not None and conn.execute("SELECT 1 FROM blocks WHERE user_id = ? LIMIT 1",
                                                (user_id,)).fetchone() is not None


def summary_of(reports):
    """The list fields of an issue from the visible reports a person may see (oldest first), as
    refresh_counts() keeps them for everyone: cover photo, first description, the tags."""
    cover = reports[0]
    return {
        "tags": sorted({t for r in reports for t in tag_list(r["tags"])}),
        "description": next((r["description"] for r in reports if r["description"]), ""),
        "photo_url": upload_url(cover["photo"]),
        "thumb_url": upload_url(cover["photo"], cover["thumb"]),
    }


def without_blocked(conn, issues, user_id):
    """Issue summaries as `user_id` sees them when it blocked someone: issues with no report left
    are dropped, the others get summary_of() the reports left. Unchanged for everyone else."""
    if not issues or not blocks_anyone(conn, user_id):
        return issues
    touched = {r[0] for r in conn.execute(
        f"""SELECT DISTINCT r.issue_id FROM reports r WHERE r.hidden = 0
            AND {AUTHOR_SQL.format(r='r')} IN (SELECT author FROM blocks WHERE user_id = ?)""", (user_id,))}
    ids = [i["id"] for i in issues if i["id"] in touched]
    left = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for r in conn.execute(
                f"""SELECT r.issue_id, r.photo, r.thumb, r.description, r.tags FROM reports r
                    WHERE r.hidden = 0 AND r.issue_id IN ({",".join("?" * len(chunk))})
                      AND {NOT_BLOCKED_SQL.format(r='r')} ORDER BY r.id""", chunk + [user_id]):
            left.setdefault(r["issue_id"], []).append(r)
    out = []
    for issue in issues:
        if issue["id"] in touched:
            if issue["id"] not in left:
                continue
            issue = {**issue, **summary_of(left[issue["id"]])}
        out.append(issue)
    return out


def issue_detail(conn, issue_id, device_id=None, user_id=None):
    """One visible issue with its photos. The personal parts: "liked" is the signed-in account's
    (`user_id`; anonymous: False), and so are "mine" on each report (that account wrote it: it may
    delete it) and "my_fix" (that account's own fix photo: 'pending' while it waits to be checked,
    'rejected' for MY_FIX_REJECTED_DAYS after a moderator turned it down while the issue is open,
    else None); "flagged_by_me" (on the issue: this device reported the post; on each report: this
    device reported the photo) is the device's. "after_photo" is the fix photo a moderator approved,
    while the issue is Fixed. No account id, name or the claimant's position is ever in it.
    fixed_votes_needed and voted_fixed are constants for old app builds. Reports by authors the
    account blocked are left out (404 when none is left)."""
    row = conn.execute("SELECT * FROM issues WHERE id = ? AND hidden = 0", (issue_id,)).fetchone()
    if not row:
        raise ApiError(404, "not_found", "Issue not found")
    out = issue_summary(row)
    flagged = set()
    if device_id:
        flagged = {r[0] for r in conn.execute(
            """SELECT f.report_id FROM photo_flags f JOIN reports r ON r.id = f.report_id
               WHERE r.issue_id = ? AND f.device_id = ?""", (issue_id, device_id))}
    reports = conn.execute("SELECT * FROM reports WHERE issue_id = ? AND hidden = 0 ORDER BY id", (issue_id,)).fetchall()
    if blocks_anyone(conn, user_id):
        blocked = {r[0] for r in conn.execute("SELECT author FROM blocks WHERE user_id = ?", (user_id,))}
        shown = [r for r in reports if author_key(r) not in blocked]
        if not shown:
            raise ApiError(404, "not_found", "Issue not found")
        if len(shown) < len(reports):
            out.update(summary_of(shown))
        reports = shown
    out["reports"] = [
        {
            "id": r["id"],
            "photo_url": upload_url(r["photo"]),
            "thumb_url": upload_url(r["photo"], r["thumb"]),
            "description": r["description"],
            "lat": r["lat"],
            "lng": r["lng"],
            "accuracy": r["accuracy"],
            "created_at": r["created_at"],
            "taken_at": r["taken_at"],  # a report finished later from a draft: when its photo was taken
            "faces_blurred": r["faces_blurred"],
            "flagged_by_me": r["id"] in flagged,
            "mine": user_id is not None and r["user_id"] == user_id,
        }
        for r in reports
    ]
    out["photo_count"] = len(out["reports"])
    out["fixed_votes_needed"] = LEGACY_FIXED_VOTES_NEEDED  # deprecated: old app builds
    liked, my_fix = False, None
    if user_id is not None:
        liked = conn.execute("SELECT 1 FROM account_likes WHERE issue_id=? AND user_id=?",
                             (issue_id, user_id)).fetchone() is not None
        claim = conn.execute("SELECT status, reviewed_at FROM fix_claims WHERE issue_id = ? AND user_id = ? "
                             "ORDER BY id DESC LIMIT 1", (issue_id, user_id)).fetchone()
        if claim and claim["status"] == "pending":
            my_fix = "pending"
        elif (claim and claim["status"] == "rejected" and row["status"] == "open"
              and (claim["reviewed_at"] or "") >= ago_iso(days=MY_FIX_REJECTED_DAYS)):
            my_fix = "rejected"
    out["liked"] = liked
    out["voted_fixed"] = False  # deprecated: old app builds
    out["flagged_by_me"] = bool(device_id) and conn.execute(
        "SELECT 1 FROM issue_flags WHERE issue_id = ? AND device_id = ?", (issue_id, device_id)).fetchone() is not None
    out["my_fix"] = my_fix
    after = None
    if row["status"] == "fixed":
        after = conn.execute(
            """SELECT photo, thumb, created_at FROM fix_claims WHERE issue_id = ? AND status = 'approved'
               AND reviewed_by = 'moderator' AND photo != '' ORDER BY id DESC LIMIT 1""", (issue_id,)).fetchone()
    out["after_photo"] = ({"photo_url": upload_url(after["photo"]), "thumb_url": upload_url(after["photo"], after["thumb"]),
                           "created_at": after["created_at"]} if after else None)
    return out


def nearby(conn, lat, lng, radius, user_id=None):
    # Cheap bounding-box prefilter, then exact distance.
    dlat = radius / 111000.0
    dlng = radius / (111000.0 * max(0.2, abs(math.cos(math.radians(lat)))))
    rows = conn.execute(
        "SELECT * FROM issues WHERE hidden = 0 AND lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?",
        (lat - dlat, lat + dlat, lng - dlng, lng + dlng),
    ).fetchall()
    out = []
    for r in rows:
        d = areas.distance_m(lat, lng, r["lat"], r["lng"])
        if d <= radius:
            s = issue_summary(r)
            s["distance_m"] = round(d)
            out.append(s)
    out.sort(key=lambda s: s["distance_m"])
    return without_blocked(conn, out, user_id)[:10]


# ---------------------------------------------------------------- reports

def clean_description(raw):
    """The report text as stored: without control characters (line breaks and tabs stay) and
    without lone surrogates. JSON can carry "\\ud800" (e.g. an emoji cut in half by a client's
    length limit), which SQLite can't store: left in, the upload would fail only after the photo
    work, AI check included."""
    text = str(raw or "")
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs"))
    return text.strip()[:MAX_DESC]


def validate_report(body, allow_outside=False):
    """Check the non-photo fields of POST /api/reports. Places outside Mongolia are refused,
    except with allow_outside (App Review's reviewer account): "outside" is then True."""
    lat = parse_coord(body.get("lat"), "lat", -90, 90)
    lng = parse_coord(body.get("lng"), "lng", -180, 180)
    outside = not areas.in_mongolia(lat, lng)
    if outside and not allow_outside:
        raise ApiError(422, "outside_mongolia", "This location is outside Mongolia")
    issue_id = body.get("issue_id")
    if issue_id in (None, ""):
        issue_id = None
    else:
        try:
            issue_id = int(issue_id)
        except (TypeError, ValueError):
            raise ApiError(400, "bad_issue_id", "issue_id must be an integer")
    return {
        "lat": lat,
        "lng": lng,
        "accuracy": clean_accuracy(body.get("accuracy")),
        "device_id": clean_device(body.get("device_id")),
        "description": clean_description(body.get("description")),
        "tags": retire(clean_tags(body.get("tags") or [])),
        "issue_id": issue_id,
        "outside": outside,
        "taken_at": clean_taken_at(body.get("taken_at")),
    }


def clean_taken_at(raw):
    """When the photo of a report finished later from a draft was taken (ISO 8601 UTC), or None (sent at
    once). At most DRAFT_MAX_DAYS old and not in the future (5 minutes for the phone's clock)."""
    if raw in (None, ""):
        return None
    m = TAKEN_AT_RE.fullmatch(raw) if isinstance(raw, str) else None  # JavaScript's toISOString()
    try:
        when = auth.parse_iso(m.group(1) + "Z") if m else None
    except ValueError:  # a day or an hour out of range
        when = None
    if when is None:
        raise ApiError(400, "bad_taken_at", "taken_at must be a date and time like 2026-11-23T08:30:00Z")
    now = auth.utcnow()
    if when > now + timedelta(minutes=5):
        raise ApiError(400, "bad_taken_at", "taken_at is in the future")
    if when < now - timedelta(days=DRAFT_MAX_DAYS):
        raise ApiError(422, "draft_too_old", f"This photo is more than {DRAFT_MAX_DAYS} days old. Take a new one.")
    return auth.iso(when)


def place(lat, lng):
    """(province, district) of a point: the area of Mongolia it is in (areas.locate), or areas.OUTSIDE."""
    return areas.locate(lat, lng) if areas.in_mongolia(lat, lng) else (areas.OUTSIDE, None)


def join_target(conn, fields):
    """The visible issue a report wants to join (distance checked), or None for a new issue."""
    if fields["issue_id"] is None:
        return None
    issue = conn.execute("SELECT * FROM issues WHERE id = ? AND hidden = 0", (fields["issue_id"],)).fetchone()
    if not issue:
        raise ApiError(404, "not_found", "Issue to join was not found")
    if areas.distance_m(fields["lat"], fields["lng"], issue["lat"], issue["lng"]) > MERGE_MAX_DISTANCE_M:
        raise ApiError(422, "too_far", "You are too far from this issue to confirm it")
    return issue


def rejection_blocked(conn, device_id, ip, user_id=None):
    """True if this device, network or account had REJECTIONS_TO_BLOCK photos rejected in the last 24 h."""
    row = conn.execute(
        """SELECT COALESCE(SUM(device_id = ?), 0) AS by_device, COALESCE(SUM(ip = ?), 0) AS by_ip,
                  COALESCE(SUM(user_id = ?), 0) AS by_user
           FROM rejections WHERE created_at >= ?""",
        (device_id, ip, user_id, ago_iso(hours=24)),
    ).fetchone()
    return max(row["by_device"], row["by_ip"], row["by_user"]) >= REJECTIONS_TO_BLOCK


def record_rejection(conn, fields, reason, ip):
    """Remember a rejected upload. The photo itself is never stored, and the place only
    roughly (~100 m): enough for moderators to spot false rejections."""
    province, district = place(fields["lat"], fields["lng"])
    conn.execute(
        """INSERT INTO rejections (created_at, reason, lat, lng, province, district, device_id, ip, user_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (now_iso(), reason, round(fields["lat"], 3), round(fields["lng"], 3), province, district,
         fields["device_id"], ip, fields.get("user_id")),
    )
    purge_rejections(conn)


def purge_rejections(conn):
    """Device, network and account of a rejected upload are only needed for the 24 h block, so
    they are blanked after that; the rest of the row goes after REJECTIONS_KEEP_DAYS."""
    conn.execute("DELETE FROM rejections WHERE created_at < ?", (ago_iso(days=REJECTIONS_KEEP_DAYS),))
    conn.execute("""UPDATE rejections SET device_id = '', ip = '', user_id = NULL
                    WHERE created_at < ? AND (device_id != '' OR ip != '' OR user_id IS NOT NULL)""",
                 (ago_iso(hours=24),))


def reopen_issue_rows(conn, issue_id, delete_files):
    """A Fixed issue is open again: its approved fix claims become 'reopened' (position rounded to
    ~100 m). With delete_files their photos go (returned, to remove after commit; a moderator's
    reopen); without, they are kept for moderators (FIX_KEEP_DAYS; a new report). The caller runs
    refresh_counts."""
    ts, files = now_iso(), []
    approved = conn.execute("SELECT * FROM fix_claims WHERE issue_id = ? AND status = 'approved'", (issue_id,)).fetchall()
    for claim in approved:
        settle_position(conn, claim)
        if delete_files:
            files += fix_files(claim)
    conn.execute(
        f"""UPDATE fix_claims SET status = 'reopened', reopened_at = ?{", photo = '', thumb = NULL" if delete_files else ""}
            WHERE issue_id = ? AND status = 'approved'""", (ts, issue_id))
    conn.execute("UPDATE issues SET status = 'open', fixed_at = NULL WHERE id = ?", (issue_id,))
    return files


def insert_report(conn, fields, photo, moderation_state="skipped", faces_blurred=0, demo=False, thumb=None):
    """Store a report whose photo (and thumbnail) is already on disk: join an issue or create one.
    A new issue outside Mongolia (only App Review's reviewer account gets this far) is a demo issue
    in areas.OUTSIDE, deleted after REVIEWER_REPORT_DAYS (purge_reviewer_reports)."""
    ts = now_iso()
    issue = join_target(conn, fields)
    if issue:
        issue_id = issue["id"]
        if issue["status"] == "fixed":
            # A fresh report of a "fixed" problem reopens it. The approved fix photo is kept (never
            # shown) for FIX_KEEP_DAYS, so a moderator can restore Fixed if the report was wrong.
            reopen_issue_rows(conn, issue_id, delete_files=False)
        conn.execute("UPDATE issues SET updated_at = ? WHERE id = ?", (ts, issue_id))
    else:
        province, district = place(fields["lat"], fields["lng"])
        demo = demo or province == areas.OUTSIDE
        cur = conn.execute(
            """INSERT INTO issues (lat, lng, province, district, created_at, updated_at, is_demo)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (fields["lat"], fields["lng"], province, district, ts, ts, 1 if demo else 0),
        )
        issue_id = cur.lastrowid
    cur = conn.execute(
        """INSERT INTO reports (issue_id, photo, description, lat, lng, accuracy, device_id, created_at,
                                tags, moderation, faces_blurred, user_id, thumb, taken_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (issue_id, photo, fields["description"], fields["lat"], fields["lng"], fields["accuracy"],
         fields["device_id"], ts, ",".join(fields["tags"]), moderation_state, faces_blurred,
         fields.get("user_id"), thumb, fields.get("taken_at")),
    )
    report_id = cur.lastrowid
    refresh_counts(conn, issue_id)
    return {"issue_id": issue_id, "report_id": report_id, "merged": issue is not None}


def account_may_post(user):
    """Reporting and liking need an account that isn't banned, has confirmed its email and has
    agreed to the terms of use and the privacy policy (accounts from before the terms, and those
    made on the command line such as App Review's, agree in the app: POST /api/auth/accept-terms)."""
    if user["banned"]:
        raise ApiError(403, "account_banned", "This account has been blocked by a moderator.")
    if not user["email_verified"]:
        raise ApiError(403, "email_not_verified", "Confirm your email address first: check your inbox.")
    if not user["terms_accepted_at"]:
        raise ApiError(403, "terms_required", "Agree to the Terms of use and the Privacy policy first.")


def text_rejected():
    return ApiError(422, "text_rejected", moderation.REASON_MESSAGES["inappropriate_text"],
                    reason="inappropriate_text")


def submit_report(body, ip, user):
    """POST /api/reports by a signed-in `user` (the session dict). Cheap checks first, then the
    photo work outside DB_LOCK, then store."""
    account_may_post(user)
    if not USER_REPORT_LIMIT.take(user["id"]):
        raise ApiError(429, "rate_limited", "Too many reports from this account. Try again later.")
    if not REPORT_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many reports from this network. Try again later.")
    reviewer = bool(user["is_reviewer"])
    # Only the reviewer flag (set on the command line, never by a client) allows places abroad.
    fields = validate_report(body, allow_outside=reviewer)
    fields["user_id"] = user["id"]
    # Words that are never published: refused before any photo work. The photo is fine, so the
    # app keeps it and the person changes the text.
    if moderation.text_problem(fields["description"], *fields["tags"]):
        raise text_rejected()
    purge_expired()  # cheap, and keeps the 7 and 30 day promises without a timer
    with db() as conn:
        # App Review shares Apple's networks and photographs whatever is at hand: never blocked.
        if not reviewer and rejection_blocked(conn, fields["device_id"], ip, user["id"]):
            raise ApiError(429, "too_many_rejections", "Too many photos were rejected. Try again in 24 hours.")
        join_target(conn, fields)  # fail fast; checked again when storing
    raw, ext = read_photo(body.get("photo"))

    data, ext, verdict, faces = process_photo(raw, ext, moderation.citizen_text(fields["description"], fields["tags"]),
                                              REVIEWER_LENIENT if reviewer else ())
    if data is None:
        with DB_LOCK, db() as conn:
            record_rejection(conn, fields, verdict.reason, ip)
        if verdict.reason == "inappropriate_text":
            raise text_rejected()
        raise ApiError(422, "photo_rejected",
                       moderation.REASON_MESSAGES.get(verdict.reason, "This photo can't be published."),
                       reason=verdict.reason)

    photo, thumb = write_photo(data, ext)
    try:
        with DB_LOCK, db() as conn:
            result = insert_report(conn, fields, photo, verdict.moderation, faces, thumb=thumb)
            result["issue"] = issue_detail(conn, result["issue_id"], fields["device_id"], user["id"])
            purge_rejections(conn)  # cheap, and keeps the 24 h / 30 day promises without a timer
    except Exception:
        remove_files(photo, thumb)
        raise
    result["moderation"] = verdict.moderation
    result["faces_blurred"] = faces
    return result


def create_demo_report(conn, body):
    """Demo seed: store a generated placeholder PNG as-is (no AI check, no image processing; the
    next start's backfill_thumbnails() finds these few-KB pictures smaller than any thumbnail)."""
    fields = validate_report(body)
    raw, ext = read_photo(body.get("photo"))
    photo = write_upload(raw, ext)
    try:
        return insert_report(conn, fields, photo, demo=True)
    except Exception:
        remove_upload(photo)
        raise


# ---------------------------------------------------------------- "it's fixed": a photo, checked

def fix_target(conn, issue_id, fields, reviewer):
    """The issue a fix photo is for, and how far from it the photo was taken: a visible, open issue
    without a fix photo waiting, within FIX_MAX_DISTANCE_M of the sender (raw GPS distance, no
    allowance for its accuracy). App Review's account only for its own demo issues."""
    sql = "SELECT * FROM issues WHERE id = ? AND hidden = 0" + (" AND is_demo = 1" if reviewer else "")
    issue = conn.execute(sql, (issue_id,)).fetchone()
    if not issue:
        raise ApiError(404, "not_found", "Issue not found")
    if issue["status"] != "open":
        raise ApiError(409, "not_open", "This issue is already marked fixed.")
    if conn.execute("SELECT 1 FROM fix_claims WHERE issue_id = ? AND status = 'pending'", (issue_id,)).fetchone():
        raise ApiError(409, "fix_pending", "A fix photo is already waiting to be checked.")
    distance = areas.distance_m(fields["lat"], fields["lng"], issue["lat"], issue["lng"])
    if distance > FIX_MAX_DISTANCE_M:
        raise ApiError(422, "too_far", "Go to the place to take the photo: you need to be within 100 m of the issue.",
                       distance_m=round(distance), max_m=FIX_MAX_DISTANCE_M)
    return issue, distance


def fix_blocked(conn, user_id):
    """True when FIX_BLOCK_REJECTIONS of the account's fix photos were rejected in the last
    FIX_BLOCK_DAYS for a reason that is the sender's doing (not 'unclear')."""
    marks = ",".join("?" * len(FIX_BLOCK_REASONS))
    n = conn.execute(
        f"""SELECT COUNT(*) FROM fix_claims WHERE user_id = ? AND status = 'rejected'
            AND reject_reason IN ({marks}) AND reviewed_at >= ?""",
        (user_id, *FIX_BLOCK_REASONS, ago_iso(days=FIX_BLOCK_DAYS))).fetchone()[0]
    return n >= FIX_BLOCK_REJECTIONS


def fixes_today(conn, user_id):
    """Fix photos the account sent in the last 24 h that are still stored (any status)."""
    return conn.execute("SELECT COUNT(*) FROM fix_claims WHERE user_id = ? AND created_at >= ?",
                        (user_id, ago_iso(hours=24))).fetchone()[0]


def submit_fix(issue_id, body, ip, user):
    """POST /api/issues/{id}/fix by a signed-in `user`: a photo taken at the place (within
    FIX_MAX_DISTANCE_M) showing that the problem is gone. It waits for a moderator (the issue stays
    open meanwhile); with ZASYA_AI_CHECK the AI compares it with the earlier photos in the
    background (check_fix_claim). Cheap checks first, then the photo work outside DB_LOCK (size
    limits, metadata strip, the selfie rule, face blurring; no hazard check), then store."""
    account_may_post(user)
    fields = {
        "lat": parse_coord(body.get("lat"), "lat", -90, 90),
        "lng": parse_coord(body.get("lng"), "lng", -180, 180),
        "accuracy": clean_accuracy(body.get("accuracy")),
        "device_id": clean_device(body.get("device_id")),
        "user_id": user["id"],
    }
    reviewer = bool(user["is_reviewer"])
    with db() as conn:
        if fix_blocked(conn, user["id"]):
            raise ApiError(403, "fix_blocked", "Too many of your fix photos were rejected. Try again later.")
        fix_target(conn, issue_id, fields, reviewer)
        # App Review shares Apple's networks and photographs whatever is at hand: never blocked.
        if not reviewer and rejection_blocked(conn, fields["device_id"], ip, user["id"]):
            raise ApiError(429, "too_many_rejections", "Too many photos were rejected. Try again in 24 hours.")
        if fixes_today(conn, user["id"]) >= FIXES_PER_USER_PER_DAY:
            raise ApiError(429, "rate_limited", "Too many fix photos from this account. Try again tomorrow.")
    if not FIX_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many fix photos from this network. Try again later.")
    raw, ext = read_photo(body.get("photo"))
    data, ext, verdict, faces = process_photo(raw, ext, hazard_check=False)
    if data is None:  # the selfie rule
        with DB_LOCK, db() as conn:
            record_rejection(conn, fields, verdict.reason, ip)
        raise ApiError(422, "photo_rejected",
                       moderation.REASON_MESSAGES.get(verdict.reason, "This photo can't be published."),
                       reason=verdict.reason)
    photo, thumb = write_photo(data, ext)
    try:
        with DB_LOCK, db() as conn:
            _, distance = fix_target(conn, issue_id, fields, reviewer)  # again: things may have changed
            if fixes_today(conn, user["id"]) >= FIXES_PER_USER_PER_DAY:
                raise ApiError(429, "rate_limited", "Too many fix photos from this account. Try again tomorrow.")
            try:
                fix_id = conn.execute(
                    """INSERT INTO fix_claims (issue_id, user_id, photo, thumb, lat, lng, accuracy, distance_m,
                                               faces_blurred, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
                    (issue_id, user["id"], photo, thumb, fields["lat"], fields["lng"], fields["accuracy"], distance,
                     faces, now_iso())).lastrowid
            except sqlite3.IntegrityError:  # another claim got in first (one pending claim per issue)
                raise ApiError(409, "fix_pending", "A fix photo is already waiting to be checked.")
            refresh_counts(conn, issue_id)
            out = {"fix_id": fix_id, "status": "pending", "faces_blurred": faces,
                   "issue": issue_detail(conn, issue_id, fields["device_id"], user["id"])}
            purge_rejections(conn)  # cheap, and keeps the 24 h / 30 day promises without a timer
            files = purge_fix_claims(conn)
    except Exception:
        remove_files(photo, thumb)
        raise
    remove_files(*files)  # only after the delete has been committed
    if moderation.enabled():
        later(check_fix_claim, fix_id)
    return out


def flag_issue(conn, issue_id, device_id, reason):
    """Someone reports a whole post (an issue) as fake, a duplicate, in the wrong place, offensive or
    other: once per device (again changes nothing, not even the reason). It goes to the moderators'
    Reported posts queue and stays up until one of them decides: nothing is ever hidden by these
    reports, and nobody but the moderators learns how many there are."""
    if not conn.execute("SELECT 1 FROM issues WHERE id = ? AND hidden = 0", (issue_id,)).fetchone():
        raise ApiError(404, "not_found", "Issue not found")
    conn.execute("""INSERT OR IGNORE INTO issue_flags (issue_id, device_id, reason, created_at)
                    VALUES (?, ?, ?, ?)""", (issue_id, device_id, reason, now_iso()))
    return {"flagged": True}


def before_reports(conn, issue_id, claimant_id):
    """The earlier photos a fix photo is compared with (moderators and the AI): the issue's oldest
    visible report (the original), then the newest of the others not sent by the claimant (up to
    AI_FIX_BEFORE_PHOTOS in all; all others when the claimant is unknown), oldest first."""
    rows = conn.execute("SELECT * FROM reports WHERE issue_id = ? AND hidden = 0 ORDER BY id", (issue_id,)).fetchall()
    if not rows:
        return []
    rest = [r for r in rows[1:] if claimant_id is None or r["user_id"] != claimant_id]
    return [rows[0]] + rest[-(AI_FIX_BEFORE_PHOTOS - 1):]


def approve_fix_rows(conn, claim, reviewed_by, moderator_id):
    """Approve a fix claim (a pending one, an AI or votes approval a moderator confirms, or a
    reopened one restored): the issue, if open, becomes Fixed now. The claimant's position is
    rounded to ~100 m once decided."""
    ts = now_iso()
    settle_position(conn, claim)
    conn.execute(
        """UPDATE fix_claims SET status = 'approved', reviewed_by = ?, moderator_id = ?, reviewed_at = ?,
                                 reopened_at = NULL, ai_approved_at = CASE WHEN ? = 'ai' THEN ? ELSE ai_approved_at END
           WHERE id = ?""", (reviewed_by, moderator_id, ts, reviewed_by, ts, claim["id"]))
    conn.execute("UPDATE issues SET status = 'fixed', fixed_at = ?, updated_at = ? WHERE id = ? AND status = 'open'",
                 (ts, ts, claim["issue_id"]))
    refresh_counts(conn, claim["issue_id"])


def ai_may_approve(conn, claim, result):
    """With ZASYA_AI_FIX_AUTO on: may the AI's verdict `result` approve `claim` (re-read under
    DB_LOCK) without a moderator? Only when the AI is sure (fixed, confidence AI_FIX_MIN_CONFIDENCE),
    the photo was taken within AI_FIX_MAX_DISTANCE_M even allowing for the phone's GPS accuracy
    (which must be known) and not at a position copied from the public data (the issue's or one of
    its reports' exact coordinates), the claim still waits and its issue is open and visible, the
    claimant is an ordinary account in good standing (not banned, not App Review's,
    AI_FIX_MIN_ACCOUNT_DAYS old, no fix photo rejected in FIX_BLOCK_DAYS, fewer than
    AI_FIX_AUTO_PER_DAY AI approvals in 24 h), and nobody reported the problem again since. Anything
    else is left for the moderators, who see the distance and the accuracy."""
    confidence, accuracy = result.confidence, claim["accuracy"]
    if not (result.verdict == "fixed" and isinstance(confidence, float) and math.isfinite(confidence)
            and confidence >= AI_FIX_MIN_CONFIDENCE and accuracy is not None
            and claim["distance_m"] + accuracy <= AI_FIX_MAX_DISTANCE_M
            and claim["status"] == "pending" and claim["user_id"] is not None):
        return False
    issue = conn.execute("SELECT status, hidden FROM issues WHERE id = ?", (claim["issue_id"],)).fetchone()
    if not issue or issue["status"] != "open" or issue["hidden"]:
        return False
    if conn.execute("""SELECT 1 FROM issues WHERE id = :issue AND lat = :lat AND lng = :lng
                       UNION ALL SELECT 1 FROM reports WHERE issue_id = :issue AND lat = :lat AND lng = :lng""",
                    {"issue": claim["issue_id"], "lat": claim["lat"], "lng": claim["lng"]}).fetchone():
        return False  # a fresh GPS reading next to never repeats published coordinates exactly
    user = conn.execute("SELECT * FROM users WHERE id = ?", (claim["user_id"],)).fetchone()
    if (not user or user["banned"] or user["is_reviewer"]
            or user["created_at"] > auth.iso(auth.utcnow() - timedelta(days=AI_FIX_MIN_ACCOUNT_DAYS))):
        return False
    if conn.execute("SELECT 1 FROM reports WHERE issue_id = ? AND hidden = 0 AND created_at > ?",
                    (claim["issue_id"], claim["created_at"])).fetchone():
        return False
    if conn.execute("SELECT 1 FROM fix_claims WHERE user_id = ? AND status = 'rejected' AND reviewed_at >= ?",
                    (claim["user_id"], ago_iso(days=FIX_BLOCK_DAYS))).fetchone():
        return False
    approvals = conn.execute("SELECT COUNT(*) FROM fix_claims WHERE user_id = ? AND ai_approved_at >= ?",
                             (claim["user_id"], ago_iso(hours=24))).fetchone()[0]
    return approvals < AI_FIX_AUTO_PER_DAY


def ai_image(photo, thumb):
    """(bytes, media type) of a stored photo for the AI: the photo itself when it is small enough
    to send (AI_MAX_RAW), else its thumbnail; None when neither can be read."""
    for name in (photo, thumb):
        if not name:
            continue
        path = os.path.join(UPLOAD_DIR, os.path.basename(name))
        try:
            if os.path.getsize(path) > AI_MAX_RAW:
                continue
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            continue
        ext = "jpg" if name.endswith("_t.jpg") else name.rsplit(".", 1)[-1]
        return data, MEDIA_TYPES.get(ext, "image/jpeg")
    return None


def check_fix_claim(fix_id):
    """In the background after a fix photo is stored (ZASYA_AI_CHECK on): the AI compares it with
    the earlier photos (before_reports) and its verdict is kept for the moderators. With
    ZASYA_AI_FIX_AUTO on, a sure verdict may approve the claim (ai_may_approve); a moderator still
    confirms it before the after photo is shown. Any failure leaves the claim to the moderators. At
    most AI_FIX_SLOTS comparisons run at once; more are skipped (moderators decide those)."""
    if not AI_FIX_SLOTS.acquire(blocking=False):
        moderation.log("AI fix check skipped (busy), left for moderators")
        return
    try:
        with db() as conn:
            claim = conn.execute("SELECT * FROM fix_claims WHERE id = ?", (fix_id,)).fetchone()
            if not claim or claim["status"] != "pending":
                return
            befores = before_reports(conn, claim["issue_id"], claim["user_id"])
        before = [img for img in (ai_image(r["photo"], r["thumb"]) for r in befores) if img]
        after = ai_image(claim["photo"], claim["thumb"])
        if not before or after is None:
            moderation.log(f"AI fix check skipped for fix {fix_id}: "
                           f"{'no earlier photo' if not before else 'the fix photo'} could not be read; "
                           "left for moderators")
            return
        with db() as conn:  # a moderator may have decided meanwhile: never send a decided photo
            row = conn.execute("SELECT status FROM fix_claims WHERE id = ?", (fix_id,)).fetchone()
        if not row or row["status"] != "pending":
            return
        result = moderation.compare_fix(before, after, claim["distance_m"])
        if result.verdict is None:
            return
        with DB_LOCK, db() as conn:
            conn.execute("""UPDATE fix_claims SET ai_verdict = ?, ai_confidence = ?, ai_reason_mn = ?, ai_reason_en = ?
                            WHERE id = ?""",
                         (result.verdict, result.confidence, result.reason_mn, result.reason_en, fix_id))
            if ai_fix_auto():
                claim = conn.execute("SELECT * FROM fix_claims WHERE id = ?", (fix_id,)).fetchone()
                if claim and ai_may_approve(conn, claim, result):
                    approve_fix_rows(conn, claim, "ai", None)
                    moderation.log(f"AI fix check: fix {fix_id} approved by the AI; a moderator confirms it")
    finally:
        AI_FIX_SLOTS.release()


def toggle_like(conn, issue_id, user_id):
    """An account likes a visible issue, or takes its like back. True = it likes it now. The
    anonymous per-device likes from before accounts are only counted: nothing adds to them any more."""
    if not conn.execute("SELECT 1 FROM issues WHERE id = ? AND hidden = 0", (issue_id,)).fetchone():
        raise ApiError(404, "not_found", "Issue not found")
    removed = conn.execute("DELETE FROM account_likes WHERE issue_id = ? AND user_id = ?",
                           (issue_id, user_id)).rowcount
    if not removed:
        conn.execute("INSERT INTO account_likes (issue_id, user_id, created_at) VALUES (?, ?, ?)",
                     (issue_id, user_id, now_iso()))
    refresh_counts(conn, issue_id)
    return not removed


def like(session, issue_id, body):
    """POST /api/issues/{id}/like by the signed-in account `session`. Returns the issue detail;
    body.device_id (optional, never required) only keeps "flagged_by_me" (the post's and each
    photo's) right for that device."""
    account_may_post(session)
    if not LIKE_LIMIT.take(session["id"]):
        raise ApiError(429, "rate_limited", "Too many likes from this account. Try again later.")
    device = optional_device(body.get("device_id"))
    with DB_LOCK, db() as conn:
        toggle_like(conn, issue_id, session["id"])
        return issue_detail(conn, issue_id, device, session["id"])


def optional_device(raw):
    """A device id that only personalises an answer (flagged_by_me, of the post and of each photo):
    None when it is missing or malformed, never an error."""
    try:
        return clean_device(raw)
    except ApiError:
        return None


def flag_report(conn, report_id, device_id, reason):
    """Someone reports a photo (once per device or account; again only changes nothing). It goes
    to the moderators' Flagged queue and stays published until a moderator decides: no number of
    flags hides anything, so nobody can take a photo down by reporting it. The answer tells
    nobody how often the photo was flagged; only moderators see that (admin_queue). The network
    only counts towards FLAG_LIMIT (in memory); it is not stored with the flag."""
    if not conn.execute(
            """SELECT 1 FROM reports r JOIN issues i ON i.id = r.issue_id
               WHERE r.id = ? AND r.hidden = 0 AND i.hidden = 0""", (report_id,)).fetchone():
        raise ApiError(404, "not_found", "Photo not found")
    conn.execute("""INSERT OR IGNORE INTO photo_flags (report_id, device_id, reason, created_at)
                    VALUES (?, ?, ?, ?)""", (report_id, device_id, reason, now_iso()))
    return {"flagged": True}


def account_flag_key(user_id):
    """photo_flags.device_id of a flag an account sent without a device id (a block from an API
    client). ':' is never in a device id (clean_device), so no client can ask for this key's
    flagged_by_me (?device_id=...) or flag under it."""
    return f"account:{user_id}"


def block_author(session, report_id, body, network):
    """POST /api/reports/{id}/block {device_id?, reason?}: the signed-in account blocks whoever
    sent this visible report. From now on it sees nothing that person sent (see without_blocked),
    and the photo is reported to the moderators as by POST .../flag (reason: one of FLAG_REASONS,
    else "other"; this device's flag, or the account's without one). issue_hidden: nothing of this
    issue is left for the account (the app and website close it and reload the list)."""
    if not BLOCK_LIMIT.take(session["id"]):
        raise ApiError(429, "rate_limited", "Too many blocks from this account. Try again later.")
    reason = body.get("reason") if body.get("reason") in FLAG_REASONS else "other"
    device = optional_device(body.get("device_id")) or account_flag_key(session["id"])
    with DB_LOCK, db() as conn:
        report = conn.execute(
            """SELECT r.* FROM reports r JOIN issues i ON i.id = r.issue_id
               WHERE r.id = ? AND r.hidden = 0 AND i.hidden = 0""", (report_id,)).fetchone()
        if not report:
            raise ApiError(404, "not_found", "Photo not found")
        if report["user_id"] == session["id"]:
            raise ApiError(400, "own_report", "This is your own report.")
        conn.execute("INSERT OR IGNORE INTO blocks (user_id, author, created_at) VALUES (?, ?, ?)",
                     (session["id"], author_key(report), now_iso()))
        if FLAG_LIMIT.take(network):
            flag_report(conn, report_id, device, reason)
        left = conn.execute(
            f"""SELECT 1 FROM reports r JOIN issues i ON i.id = r.issue_id
                WHERE r.issue_id = ? AND r.hidden = 0 AND i.hidden = 0 AND {NOT_BLOCKED_SQL.format(r='r')}
                LIMIT 1""", (report["issue_id"], session["id"])).fetchone()
    return {"ok": True, "issue_hidden": left is None}


def unblock_all(session):
    """POST /api/auth/unblock-all: the account sees everyone's reports again."""
    with DB_LOCK, db() as conn:
        n = conn.execute("DELETE FROM blocks WHERE user_id = ?", (session["id"],)).rowcount
    return {"ok": True, "unblocked": n}


def blocked_count(conn, user_id):
    return conn.execute("SELECT COUNT(*) FROM blocks WHERE user_id = ?", (user_id,)).fetchone()[0]


def accept_terms(session, body):
    """POST /api/auth/accept-terms {accept_terms: true}: an account without a date in
    users.terms_accepted_at (from before the terms, or made on the command line) agrees to them
    now; reporting and liking need it (account_may_post)."""
    if body.get("accept_terms") is not True:
        raise ApiError(400, "terms_required", "Agree to the Terms of use and the Privacy policy to go on.")
    with DB_LOCK, db() as conn:
        now = auth.iso(auth.utcnow())  # the accounts' clock, as at sign-up
        conn.execute("UPDATE users SET terms_accepted_at = COALESCE(terms_accepted_at, ?), updated_at = ? WHERE id = ?",
                     (now, now, session["id"]))
        return {"user": account_json(conn, auth.get_user(conn, session["id"]))}


def account_json(conn, user):
    """The signed-in account for the apps (auth.user_json) with how many authors it blocked, and the
    moderator notices it hasn't seen yet (newest first)."""
    return {**auth.user_json(user), "blocked_count": blocked_count(conn, user["id"]),
            "google": auth.has_identity(conn, user["id"], "google"),
            "notices": unseen_notices(conn, user["id"])}


def unseen_notices(conn, user_id):
    rows = conn.execute("SELECT * FROM notices WHERE user_id = ? AND seen_at IS NULL ORDER BY id DESC LIMIT 20",
                        (user_id,)).fetchall()
    return [{"id": r["id"], "kind": r["kind"], "reason": r["reason"], "note": r["note"], "issue_id": r["issue_id"],
             "description": r["description"], "tags": tag_list(r["tags"]), "created_at": r["created_at"]}
            for r in rows]


def notices_seen(session, body):
    """POST /api/auth/notices/seen {ids: [...]}: the person has read these moderator notices."""
    ids = body.get("ids")
    if (not isinstance(ids, list) or not ids or len(ids) > 50
            or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
        raise ApiError(400, "bad_ids", "ids must be a list of notice numbers")
    with DB_LOCK, db() as conn:
        conn.execute(f"""UPDATE notices SET seen_at = ? WHERE user_id = ? AND seen_at IS NULL
                         AND id IN ({",".join("?" * len(ids))})""", (now_iso(), session["id"], *ids))
        return {"ok": True, "notices": unseen_notices(conn, session["id"])}


def protections():
    """Which photo protections are active, for /api/meta and the startup log."""
    ai_on, ai_why = moderation.status()
    img_on, detector_on, img_why = imaging.status()
    if not (img_on and detector_on):
        close_why = img_why if not img_on else "needs the face detector"
    elif CLOSE_FACE_RATIO <= 0:
        close_why = "turned off with ZASYA_CLOSE_FACE_RATIO=0"
    else:
        close_why = f"photos with a face over {CLOSE_FACE_RATIO:.0%} of the picture's shorter side are refused"
    return {
        "ai_check": (ai_on, ai_why),
        "imaging": (img_on, img_why),
        "face_blur": (img_on and (detector_on or ai_on), detector_on, img_why),
        "close_faces": (img_on and detector_on and CLOSE_FACE_RATIO > 0, close_why),
    }


def meta(conn):
    week_ago = ago_iso(days=7)
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    prot = protections()
    return {
        "areas": areas.all_areas(),
        "tags": [
            {"tag": r["tag"], "count": r["n"]}
            for r in conn.execute(
                """SELECT t.tag, COUNT(*) n FROM issue_tags t JOIN issues i ON i.id = t.issue_id
                   WHERE i.status = 'open' AND i.hidden = 0 GROUP BY t.tag ORDER BY n DESC, t.tag""")
        ],
        "stats": {
            "open": one("SELECT COUNT(*) FROM issues WHERE status='open' AND hidden = 0"),
            "fixed": one("SELECT COUNT(*) FROM issues WHERE status='fixed' AND hidden = 0"),
            "reports": one("SELECT COUNT(*) FROM reports WHERE hidden = 0"),
            "reports_7d": one("SELECT COUNT(*) FROM reports WHERE hidden = 0 AND created_at >= ?", week_ago),
            "fixed_7d": one("SELECT COUNT(*) FROM issues WHERE hidden = 0 AND fixed_at >= ?", week_ago),
        },
        "moderation": {"ai_check": prot["ai_check"][0], "face_blur": prot["face_blur"][0],
                       "close_faces": prot["close_faces"][0]},
        **client_config(),
    }


def app_links():
    """Where to get the app, for the window the website's "Report a problem" opens on a computer or
    tablet: ZASYA_APP_STORE_URL
    (ios) and ZASYA_PLAY_STORE_URL (android), each '' while unset or not an https:// address
    (the window then says the app is coming soon)."""
    def link(key):
        url = (config.get(key) or "").strip()
        try:
            parts = urlparse(url)
        except ValueError:  # e.g. an unbalanced [ in the host: a typo only loses the link
            return ""
        ok = parts.scheme == "https" and parts.netloc and len(url) <= 500 and not re.search(r"[\s\"'<>\\]", url)
        return url if ok else ""
    return {"ios": link("ZASYA_APP_STORE_URL"), "android": link("ZASYA_PLAY_STORE_URL")}


def client_config():
    """Settings the pages and the app need: the contact address and the company that runs the
    service for the privacy, terms and support pages ('' = not set), where to get the app
    (app_links()), and the map tiles (URL template for Leaflet, attribution HTML)."""
    tile_url, attribution, _, _ = tile_settings()
    return {"contact_email": contact_email(), "company": company(), "app_links": app_links(),
            "tile_url": tile_url, "tile_attribution": attribution,
            "sign_in": {"google": google_auth.enabled()}}


def client_config_js():
    """GET /config.js: client_config() for pages that need it before anything else loads (the map
    can start on the right tiles without waiting for /api/meta)."""
    data = json.dumps(client_config(), ensure_ascii=True).replace("<", "\\u003c")
    return f"// Settings from server/config.env, made by the server.\nwindow.ZASYA_CONFIG = {data};\n"


def csv_text(value):
    """Text a spreadsheet shows as text: Excel runs a cell starting with = + - @ as a formula."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def issues_csv(rows, base_url):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "status", "priority_score", "reports", "likes", "province", "district",
                "tags", "description", "lat", "lng", "created_at", "updated_at", "link", "map"])
    for r in rows:
        w.writerow([r["id"], r["status"], r["score"], r["report_count"], r["like_count"],
                    r["province"], r["district"] or "", " ".join(r["tags"]), csv_text(r["description"]),
                    r["lat"], r["lng"], r["created_at"], r["updated_at"],
                    f"{base_url}/#issue={r['id']}",
                    f"https://www.openstreetmap.org/?mlat={r['lat']}&mlon={r['lng']}#map=18/{r['lat']}/{r['lng']}"])
    return "﻿" + buf.getvalue()  # BOM so Excel opens Cyrillic correctly


# ---------------------------------------------------------------- accounts

_jobs = set()
_jobs_lock = threading.Lock()


def later(fn, *args):
    """Run fn(*args) in a background thread. Used for everything that sends email, so a
    response takes as long whether or not the address has an account (and SMTP is never waited
    for). Errors are logged."""
    def run():
        try:
            fn(*args)
        except Exception as e:
            print(f"WARNING: {fn.__name__} failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        finally:
            with _jobs_lock:
                _jobs.discard(thread)

    thread = threading.Thread(target=run, name=f"zasya-{fn.__name__}", daemon=True)
    with _jobs_lock:
        _jobs.add(thread)
    thread.start()


def wait_background(timeout=30):
    """Wait until the background jobs started so far are done (tests, shutdown). True if they are."""
    deadline = time.monotonic() + timeout
    while True:
        with _jobs_lock:
            pending = list(_jobs)
        if not pending:
            return True
        for t in pending:
            t.join(max(0.0, deadline - time.monotonic()))
        if time.monotonic() >= deadline:
            with _jobs_lock:
                return not _jobs


CHECKPOINT_TRIES = 8                 # attempts at emptying the WAL after a delete (backing off)
CHECKPOINT_BUSY_MS = 200             # how long one attempt waits for readers to finish
_checkpoint_lock = threading.Lock()
_checkpoint_pending = False


def checkpoint_soon():
    """After deleting someone's data: move the database's write-ahead log into the database file and
    empty it (TRUNCATE), so that deleted text (zeroed by secure_delete) doesn't linger in the -wal
    file. In the background, on a connection of its own and without DB_LOCK: emptying the log waits
    for every reader to finish, and no request should wait for that. Deletes made while one is
    waiting to start share it."""
    global _checkpoint_pending
    with _checkpoint_lock:
        if _checkpoint_pending:
            return
        _checkpoint_pending = True
    later(checkpoint_wal)


def checkpoint_wal():
    """The checkpoint of checkpoint_soon(). Tries again (backing off) while readers keep the log
    busy; if it never gets a quiet moment, the next delete's checkpoint or the last connection
    closing (at shutdown) empties the log instead. True when done."""
    global _checkpoint_pending
    with _checkpoint_lock:
        _checkpoint_pending = False  # a delete committed from here on asks for one more
    for attempt in range(CHECKPOINT_TRIES):
        conn = connect(DB_PATH, timeout=CHECKPOINT_BUSY_MS / 1000)
        try:
            busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        except sqlite3.OperationalError:  # locked
            busy = 1
        finally:
            conn.close()
        if not busy:
            return True
        if attempt + 1 < CHECKPOINT_TRIES:
            time.sleep(min(5.0, 0.1 * 2 ** attempt))
    print("NOTE: the database log (zasya.db-wal) could not be emptied after a delete (busy); the next "
          "delete tries again, and it is emptied when the server stops.", file=sys.stderr, flush=True)
    return False


# ---------------------------------------------------------------- backups

def backup_dir():
    """Where the daily copies go: DATA_DIR/backups. Never served: the website comes from web/ and
    /uploads/ only serves photos a report names."""
    return os.path.join(DATA_DIR, "backups")


def backup_database(dest, source=None):
    """Copy the database into the file `dest` with SQLite's online backup API: a consistent copy,
    taken in one read transaction, while the server keeps reading and writing (WAL: a reader never
    blocks a writer; DB_LOCK is not taken). The copy is checked and written under a temporary name
    first, so `dest` is never half a database; it is one self-contained file (no -wal beside it).
    Returns its size in bytes."""
    source = source or DB_PATH
    if not os.path.isfile(source):
        raise FileNotFoundError(f"no database at {source}")
    tmp = dest + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)  # left over from a copy that was cut short (the server stopped meanwhile)
    src = connect(source, timeout=30)
    try:
        dst = connect(tmp)
        try:
            src.backup(dst)  # all pages in one step: one snapshot
            dst.execute("PRAGMA journal_mode = DELETE")
            check = dst.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            dst.close()
    finally:
        src.close()
    if check != "ok":
        os.remove(tmp)
        raise RuntimeError(f"the copy failed SQLite's check ({check}); nothing was saved")
    if os.name != "nt":
        os.chmod(tmp, 0o600)  # email addresses and password hashes: for the server's user only
    os.replace(tmp, dest)
    return os.path.getsize(dest)


def prune_backups(folder, keep):
    """Delete the oldest daily copies (zasya-YYYYMMDD.db) in `folder` beyond the newest `keep`.
    Other files there (e.g. --backup's zasya-YYYYMMDD-HHMMSS.db) are never touched. Returns the
    names deleted."""
    names = sorted(n for n in os.listdir(folder) if BACKUP_RE.match(n))
    old = names[:-keep] if keep > 0 else []
    for name in old:
        os.remove(os.path.join(folder, name))
    return old


def daily_backup(keep=None, folder=None, today=None):
    """Today's copy (zasya-YYYYMMDD.db, server time) unless it exists, then only the newest `keep`
    (ZASYA_BACKUP_KEEP) are kept. Nothing when keep is 0. Returns the new file's path, or None."""
    keep = BACKUP_KEEP if keep is None else keep
    if keep <= 0:
        return None
    folder = folder or backup_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"zasya-{(today or datetime.now()):%Y%m%d}.db")
    made = None
    if not os.path.exists(path):
        backup_database(path)
        made = path
    prune_backups(folder, keep)
    return made


_backups_stop = threading.Event()


def backups_in_background():
    """With ZASYA_BACKUP_KEEP set: daily_backup() now and then every BACKUP_CHECK seconds, in a
    thread of its own, so a copy never delays a request. A failed copy is logged and tried again at
    the next check. Returns the thread (None when backups are off)."""
    if BACKUP_KEEP <= 0:
        return None

    def run():
        while True:
            try:
                made = daily_backup()
                if made:
                    print(f"Backup: {made} ({os.path.getsize(made) // 1024} KB); the newest {BACKUP_KEEP} are kept.",
                          flush=True)
            except Exception as e:
                print(f"WARNING: the daily backup failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            if _backups_stop.wait(BACKUP_CHECK):
                return

    thread = threading.Thread(target=run, name="zasya-backups", daemon=True)
    thread.start()
    return thread


def cli_backup(folder):
    """--backup DIR: one consistent copy of the database into DIR (made if missing), named
    zasya-YYYYMMDD-HHMMSS.db; works while the server runs. Returns the exit code."""
    folder = os.path.abspath(folder)
    path = os.path.join(folder, f"zasya-{datetime.now():%Y%m%d-%H%M%S}.db")
    try:
        os.makedirs(folder, exist_ok=True)
        size = backup_database(path)
    except (OSError, sqlite3.Error, RuntimeError) as e:
        print(f"Backup failed: {e}")
        return 1
    print(f"Database copied to {path} ({size // 1024} KB). Photos are files in {UPLOAD_DIR}: copy that "
          "folder as well.")
    return 0


def cli_restore(path):
    """--restore FILE: put a copy made by the daily backups or --backup in place of the database,
    with SQLite's backup API (safe while the server runs: it waits for a moment without writes). The
    database as it is now is copied to backups/zasya-before-restore-<time>.db first. The server must
    be restarted afterwards (it keeps lists in memory). Returns the exit code."""
    import pathlib
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        print(f"No such file: {path}")
        return 1
    try:
        src = connect(pathlib.Path(path).as_uri() + "?mode=ro", uri=True)
        try:
            tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            check = src.execute("PRAGMA quick_check").fetchone()[0]
            if not {"users", "issues", "reports"} <= tables or check != "ok":
                print(f"{path} is not a Zasya database (or is damaged: {check}); nothing was changed.")
                return 1
            if os.path.isfile(DB_PATH):
                folder = backup_dir()
                os.makedirs(folder, exist_ok=True)
                before = os.path.join(folder, f"zasya-before-restore-{datetime.now():%Y%m%d-%H%M%S}.db")
                backup_database(before)
                print(f"The database as it was is saved in {before}.")
            os.makedirs(DATA_DIR, exist_ok=True)
            dst = connect(DB_PATH, timeout=30)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except (OSError, sqlite3.Error, RuntimeError) as e:
        print(f"Restore failed: {e}")
        return 1
    print(f"Restored {DB_PATH} from {path}. Restart the server now. Photos uploaded after that copy was made "
          "are deleted at the start (no report refers to them any more).")
    return 0


PUBLIC_URL_RE = re.compile(r"https?://[^\s/?#@]+(/[^\s?#]*)?")


def public_url():
    """The site's address in email links: ZASYA_PUBLIC_URL. Never the request's Host header:
    anyone can send 'Host: evil.example', and a reset link mailed to a victim would then lead
    to the attacker's site, token included."""
    url = config.get("ZASYA_PUBLIC_URL").rstrip("/")
    return url if PUBLIC_URL_RE.fullmatch(url) else f"http://localhost:{SERVER_PORT}"


def email_link(kind, token):
    # In the #fragment: browsers don't send it to any server or in a Referer header.
    return f"{public_url()}/account.html#{kind}={token}"


def send_mail(to, message):
    """Send message = (subject, body) to `to`. None: send nothing (the background job still runs,
    so both sign-up paths start the same work)."""
    if to:
        subject, body = message
        mailer.deliver(to, subject, body)


def purge_unconfirmed(conn, now=None):
    """Delete accounts that didn't confirm their email within auth.UNCONFIRMED_TTL (7 days), with
    their sessions, links and lockout counts, and username reservations that ran out: a sign-up
    that is never confirmed can't hold a username or an email address for good. Accounts with a
    confirmed email, moderators, banned accounts (a moderator's decision) and accounts that have
    reports are never deleted. Runs at startup and at every sign-up, under DB_LOCK: no timer."""
    now = now or auth.utcnow()
    ids = [r[0] for r in conn.execute(
        """SELECT u.id FROM users u
           WHERE u.email_verified = 0 AND u.role = 'user' AND u.banned = 0 AND u.created_at <= ?
             AND NOT EXISTS (SELECT 1 FROM reports r WHERE r.user_id = u.id)
             AND NOT EXISTS (SELECT 1 FROM fix_claims c WHERE c.user_id = u.id)""",
        (auth.iso(now - auth.UNCONFIRMED_TTL),))]
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM sessions WHERE user_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM auth_tokens WHERE user_id IN ({marks})", chunk)
        conn.execute(f"UPDATE rejections SET user_id = NULL WHERE user_id IN ({marks})", chunk)
        conn.executemany("DELETE FROM login_failures WHERE key = ?", [(f"user:{i}",) for i in chunk])
        # Unconfirmed accounts can't like, so normally there is nothing here; if there is, the
        # likes go with the account (ON DELETE CASCADE) and the issues' like counts follow.
        liked = [r[0] for r in conn.execute(
            f"SELECT DISTINCT issue_id FROM account_likes WHERE user_id IN ({marks})", chunk)]
        conn.execute(f"DELETE FROM users WHERE id IN ({marks})", chunk)
        for issue_id in liked:
            refresh_counts(conn, issue_id)
    conn.execute("DELETE FROM username_reservations WHERE expires_at <= ?", (auth.iso(now),))
    return len(ids)


def purge_reviewer_reports(conn, now=None):
    """Delete the issues App Review's reviewer account reported from outside Mongolia (demo issues
    in areas.OUTSIDE; nobody else can report there) REVIEWER_REPORT_DAYS after they were created,
    with their photos. Returns the files to remove after commit. Runs at startup, at every report
    and every sign-up: no timer. Moderators can delete them earlier."""
    now = now or auth.utcnow()
    files = []
    for (issue_id,) in conn.execute(
            "SELECT id FROM issues WHERE is_demo = 1 AND province = ? AND created_at <= ?",
            (areas.OUTSIDE, auth.iso(now - timedelta(days=REVIEWER_REPORT_DAYS)))).fetchall():
        files += delete_issue_rows(conn, issue_id)
    return files


def purge_fix_claims(conn):
    """Rejected fix claims (their photos went at once) are deleted FIX_KEEP_DAYS after the decision;
    reopened ones FIX_KEEP_DAYS after they were reopened, with their photos if still kept. Returns
    the files to remove after commit. Runs at startup and at every report, sign-up and fix photo: no
    timer."""
    cutoff = ago_iso(days=FIX_KEEP_DAYS)
    rows = conn.execute(
        """SELECT * FROM fix_claims WHERE (status = 'rejected' AND reviewed_at < ?)
             OR (status = 'reopened' AND COALESCE(reopened_at, reviewed_at) < ?)""", (cutoff, cutoff)).fetchall()
    files = [name for r in rows for name in fix_files(r)]
    conn.executemany("DELETE FROM fix_claims WHERE id = ?", [(r["id"],) for r in rows])
    return files


def purge_expired():
    """Deletions that are due, in a transaction of their own (files removed after commit): App
    Review's old demo issues (purge_reviewer_reports) and decided fix photos past FIX_KEEP_DAYS
    (purge_fix_claims). Runs at every report and sign-up, as at startup: no timer needed."""
    with DB_LOCK, db() as conn:
        files = purge_reviewer_reports(conn) + purge_fix_claims(conn)
    remove_files(*files)


def settle_issue(conn, issue_id):
    """After reports of an issue were deleted: an issue without reports is deleted (as when a
    moderator deletes its last photo); otherwise its counts are refreshed, which hides it when
    only hidden photos are left. Returns ('deleted' | 'hidden' | 'visible', files to remove)."""
    if not conn.execute("SELECT 1 FROM reports WHERE issue_id = ?", (issue_id,)).fetchone():
        return "deleted", delete_issue_rows(conn, issue_id)
    refresh_counts(conn, issue_id)
    hidden = conn.execute("SELECT hidden FROM issues WHERE id = ?", (issue_id,)).fetchone()[0]
    return ("hidden" if hidden else "visible"), []


def delete_user_rows(conn, user_id):
    """Delete an account with everything it made: its reports (rows; photos and thumbnails are
    returned, to remove after commit), likes, sessions, email links and lockout count; rejection
    records forget it. Its fix photos: waiting, rejected and reopened ones are deleted; one the AI
    approved (no moderator confirmed it yet) reopens its issue and is deleted; one a moderator
    approved stays, without the account or the photo, so the issue stays Fixed. Every issue it
    reported, liked or sent a fix photo for is settled (settle_issue)."""
    reports = conn.execute("SELECT issue_id, photo, thumb FROM reports WHERE user_id = ?", (user_id,)).fetchall()
    files = [name for r in reports for name in (r["photo"], r["thumb"]) if name]
    issues = {r["issue_id"] for r in reports}
    issues.update(r[0] for r in conn.execute("SELECT issue_id FROM account_likes WHERE user_id = ?", (user_id,)))
    for claim in conn.execute("SELECT * FROM fix_claims WHERE user_id = ?", (user_id,)).fetchall():
        issues.add(claim["issue_id"])
        files += fix_files(claim)
        if claim["status"] == "approved" and claim["reviewed_by"] == "moderator":
            conn.execute("UPDATE fix_claims SET user_id = NULL, photo = '', thumb = NULL WHERE id = ?", (claim["id"],))
            continue
        if claim["status"] == "approved":  # by the AI, not confirmed: the issue is open again
            files += reopen_issue_rows(conn, claim["issue_id"], delete_files=True)
        conn.execute("DELETE FROM fix_claims WHERE id = ?", (claim["id"],))
    conn.execute("UPDATE fix_claims SET moderator_id = NULL WHERE moderator_id = ?", (user_id,))
    conn.execute("DELETE FROM photo_flags WHERE report_id IN (SELECT id FROM reports WHERE user_id = ?)", (user_id,))
    for table in ("reports", "account_likes", "sessions", "auth_tokens", "blocks", "user_identities",
                  "oauth_tickets", "notices"):
        conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM blocks WHERE author = ?", (f"u{user_id}",))  # others' blocks of it
    conn.execute("UPDATE rejections SET user_id = NULL WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM login_failures WHERE key = ?", (f"user:{user_id}",))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    for issue_id in sorted(issues):
        files += settle_issue(conn, issue_id)[1]
    return files


def delete_account(session, body, ip):
    """POST /api/auth/delete-account {password}: the signed-in account (`session`) deletes itself,
    with its reports and photos, for good (Apple requires this in the app). Without a session,
    {identifier, password} names the account instead: a banned account can't sign in any more
    (login answers account_banned), and must still be able to delete itself. The password is
    checked under the same lockout rules as a sign-in: a wrong one is counted (401, 423 when
    locked), and an unknown name looks the same as a wrong password."""
    if session is None and not isinstance(body.get("identifier"), str):
        raise ApiError(401, "auth_required", "Please sign in.")
    if session is not None and not auth.has_password(session):
        return delete_passwordless(session, body)
    password = body.get("password")
    if not isinstance(password, str) or not password:
        raise ApiError(400, "password_required", "Enter your password to delete the account.")
    if LOGIN_FAILS.exceeded(ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts from this network. Try again in 10 minutes.")
    if session is None:
        with db() as conn:
            user = auth.find_user(conn, body["identifier"])
        key = auth.lock_key(user, body["identifier"])
    else:
        user, key = session, auth.lock_key(session, None)
    with auth.one_at_a_time(key):
        if user is not None:
            with db() as conn:
                user = auth.get_user(conn, user["id"])  # current hash, after waiting our turn
            if user is None and session is not None:
                raise ApiError(401, "auth_required", "Please sign in.")
        check_password(key, ip, user, password)  # no account (user None): 401 like a wrong password
        with DB_LOCK, db() as conn:
            current = auth.get_user(conn, user["id"])
            if current is None or current["password_hash"] != user["password_hash"]:  # changed meanwhile
                raise ApiError(401, "invalid_credentials", "Wrong username/email or password.")
            files = delete_user_rows(conn, user["id"])
    checkpoint_soon()  # the zeroed pages into the database file, the WAL emptied
    remove_files(*files)  # only after the delete has been committed
    return {"ok": True}


def delete_passwordless(session, body):
    """delete_account for a signed-in account made with Google (no password to type): the app or
    page asks "are you sure?" and sends {confirm: true}. If a password was added meanwhile (the
    "forgot password" email), it is asked for after all."""
    if body.get("confirm") is not True:
        raise ApiError(400, "confirm_required", "Confirm that you want to delete the account.")
    with DB_LOCK, db() as conn:
        current = auth.get_user(conn, session["id"])
        if current is None:
            raise ApiError(401, "auth_required", "Please sign in.")
        if auth.has_password(current):
            raise ApiError(400, "password_required", "Enter your password to delete the account.")
        files = delete_user_rows(conn, current["id"])
    checkpoint_soon()
    remove_files(*files)
    return {"ok": True}


def delete_own_report(session, report_id):
    """POST /api/reports/{id}/delete: the signed-in account deletes a report it wrote, with its
    photo and thumbnail, also one that is hidden (by a moderator, or by others' flags back when
    flags could hide a photo: it is still stored). issue_deleted: the issue is gone from the map
    and lists with it (it had no other report, or only hidden ones, or was hidden already). Someone else's hidden report answers 404
    like an unknown one, a visible one 403."""
    if not REPORT_DELETE_LIMIT.take(session["id"]):
        raise ApiError(429, "rate_limited", "Too many deletions from this account. Try again later.")
    with DB_LOCK, db() as conn:
        report = conn.execute(
            """SELECT r.*, i.hidden AS issue_hidden FROM reports r JOIN issues i ON i.id = r.issue_id
               WHERE r.id = ?""", (report_id,)).fetchone()
        if not report or (report["user_id"] != session["id"] and (report["hidden"] or report["issue_hidden"])):
            raise ApiError(404, "not_found", "Photo not found")
        if report["user_id"] != session["id"]:
            raise ApiError(403, "not_owner", "Only the person who sent this photo can delete it.")
        conn.execute("DELETE FROM photo_flags WHERE report_id = ?", (report_id,))
        conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
        state, files = settle_issue(conn, report["issue_id"])
    checkpoint_soon()  # the deleted text is overwritten in the database file too
    remove_files(report["photo"], report["thumb"], *files)
    return {"ok": True, "issue_deleted": state != "visible"}


def weak_password(failed):
    return ApiError(400, "weak_password", "The password must be 8-128 characters with at least one "
                    "letter and one number.", failed=failed)


def account_locked(seconds):
    minutes = max(1, math.ceil(seconds / 60))
    return ApiError(423, "account_locked", f"Too many failed attempts. Try again in {minutes} minutes "
                    "or reset your password.", retry_after=seconds)


def register(body, ip):
    """POST /api/auth/register. An email that already has an account gets the same answer as a
    new one, and leaves the username taken for just as long: a new address gets an unconfirmed
    account, an address that has an account gets the username reserved for as long as an
    unconfirmed account keeps it (auth.UNCONFIRMED_TTL). So a later sign-up with that username
    gets 409 either way. The owner of the address is emailed (a confirmation link, or a notice at
    most once a day). What still differs is that only a new account can be signed in to at once
    (README, Known limitations). Usernames are public, so a taken one is simply refused.
    The person must agree to the terms of use and the privacy policy ("accept_terms": true); a new
    account stores when (users.terms_accepted_at)."""
    username = auth.clean_username(body.get("username"))
    if username is None:
        raise ApiError(400, "bad_username", "Usernames are 3-30 characters, start with a letter or number, "
                                            "and use only letters, numbers and . _ -")
    email = auth.clean_email(body.get("email"))
    if email is None:
        raise ApiError(400, "bad_email", "Enter a valid email address.")
    password = body.get("password")
    failed = auth.password_problems(password)
    if failed:
        raise weak_password(failed)
    if body.get("accept_terms") is not True:
        raise ApiError(400, "terms_required", "Agree to the Terms of use and the Privacy policy to create an account.")
    if not REGISTER_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many sign-ups from this network. Try again later.")
    purge_expired()
    taken = ApiError(409, "username_taken", "This username is taken.")
    with DB_LOCK, db() as conn:  # a quick answer before the slow hash (stale sign-ups cleared first)
        purge_unconfirmed(conn)
        if auth.username_taken(conn, username):
            raise taken
    password_hash = auth.hash_password(password)  # slow: outside DB_LOCK, and done for known emails too
    key = auth.email_key(email)
    with DB_LOCK, db() as conn:
        now = auth.utcnow()
        purge_unconfirmed(conn, now)
        if auth.username_taken(conn, username, now):  # taken meanwhile, e.g. by the CLI
            raise taken
        existing = auth.find_by_email(conn, email)
        if existing is None:
            try:
                user_id = auth.create_user(conn, username, email, password_hash, terms_accepted=True)
            except sqlite3.IntegrityError:  # another process (the CLI) was quicker by a moment
                raise ApiError(409, "conflict", "Please try again.")
            token = auth.issue_token(conn, user_id, "verify_email")
        else:
            # About the same database work as the other branch: a reservation instead of the
            # account, and the clean-up that issuing a link does.
            auth.reserve_username(conn, username, now)
            conn.execute("DELETE FROM auth_tokens WHERE expires_at <= ?", (auth.iso(now),))
    if existing is None:
        VERIFY_PER_ADDRESS.add(key)
        later(send_mail, email, mailer.verification_email(email_link("verify", token)))
    else:
        later(send_mail, existing["email"] if NOTICE_PER_ADDRESS.take(key) else None,
              mailer.account_exists_email(f"{public_url()}/account.html"))
    return {"ok": True, "message": "Check your email"}


def verify_email(body, ip):
    """POST /api/auth/verify-email {token}: the link from the confirmation email confirms the
    address by itself (no password, so signing up takes one click). The page the link opens
    posts the token: mail scanners that only open links don't confirm anything. If someone
    signed up with another person's address and that person clicks anyway, the owner of the
    address can take the account over with "Forgot password" (which signs everyone else out)."""
    if not TOKEN_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many attempts from this network. Try again in 10 minutes.")
    with DB_LOCK, db() as conn:
        user_id = auth.use_token(conn, body.get("token"), "verify_email")
        if user_id is None:
            raise ApiError(400, "token_invalid", "This link has expired or was already used.")
        conn.execute("UPDATE users SET email_verified = 1, updated_at = ? WHERE id = ?",
                     (auth.iso(auth.utcnow()), user_id))
    return {"ok": True}


def email_request(body, ip, job, budget):
    """Resend-confirmation and forgot-password requests: always the same answer. The work
    (looking the address up, making a link, sending it) happens in the background. `budget` is
    the per-address limit of that kind of email."""
    email = auth.clean_email(body.get("email"))
    if email is None:
        raise ApiError(400, "bad_email", "Enter a valid email address.")
    if not EMAIL_REQUEST_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many requests from this network. Try again later.")
    if budget.take(auth.email_key(email)):  # beyond it: silently nothing, same answer
        later(job, email)
    return {"ok": True}


def send_verification_again(email):
    with DB_LOCK, db() as conn:
        user = auth.find_by_email(conn, email)
        if user is None or user["email_verified"] or user["banned"]:
            return
        token = auth.issue_token(conn, user["id"], "verify_email")
    send_mail(user["email"], mailer.verification_email(email_link("verify", token)))


def send_reset_link(email):
    with DB_LOCK, db() as conn:
        user = auth.find_by_email(conn, email)
        if user is None or user["banned"]:
            return
        token = auth.issue_token(conn, user["id"], "reset_password")
    send_mail(user["email"], mailer.reset_email(email_link("reset", token)))


def confirm_password_reset(body, ip):
    """POST /api/auth/password-reset/confirm {token, password}. Signs the account out
    everywhere, lifts a login lock and confirms the email (the link proved the mailbox)."""
    if not TOKEN_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many attempts from this network. Try again in 10 minutes.")
    token, password = body.get("token"), body.get("password")
    invalid = ApiError(400, "token_invalid", "This link has expired or was already used.")
    with db() as conn:
        user = auth.token_user(conn, token, "reset_password")
    if user is None:
        raise invalid
    failed = auth.password_problems(password)
    if failed:
        raise weak_password(failed)  # the link stays valid for a better password
    password_hash = auth.hash_password(password)
    # In turn with sign-ins and password changes of this account (they hold the same lock while
    # they check a password): a sign-in that checked the old password finishes first, and its
    # session is then signed out with the others. login() also re-checks the hash itself.
    key = auth.lock_key(user, None)
    with auth.one_at_a_time(key), DB_LOCK, db() as conn:
        if auth.use_token(conn, token, "reset_password") != user["id"]:
            raise invalid
        auth.set_password(conn, user["id"], password_hash, verified=True)
        auth.revoke_sessions(conn, user["id"])
        auth.clear_failures(conn, key)
    return {"ok": True}


def check_password(key, ip, user, password):
    """Compare a password under the lockout rules of `key` (inside auth.one_at_a_time(key)):
    refused unchecked while locked (423); a wrong one is counted (401, or 423 when it was the
    fifth). `user` None: a name without an account, checked against nothing for equal timing."""
    with db() as conn:
        wait = auth.locked_for(conn, key)
    if wait:
        raise account_locked(wait)
    # The per-network limit counts the attempt before the (slow) check and gives it back if the
    # password is right: counted only afterwards, a burst of parallel guesses at many different
    # names would all get past the limit before the first failure was written down.
    if not LOGIN_FAILS.take(ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts from this network. Try again in 10 minutes.")
    password = password[:1024]  # stored passwords are at most 128 characters
    try:
        right = user is not None and auth.verify_password(password, user["password_hash"])
        if user is None:
            auth.dummy_verify(password)
    except BaseException:  # e.g. auth.Busy: the password wasn't checked
        LOGIN_FAILS.give_back(ip)
        raise
    if right:
        LOGIN_FAILS.give_back(ip)
        return
    with DB_LOCK, db() as conn:
        wait = auth.record_failure(conn, key)
    if wait:
        raise account_locked(wait)
    raise ApiError(401, "invalid_credentials", "Wrong username/email or password.")


def banned_error(user):
    """403 account_banned, with the moderator's reason and note when the ban has them."""
    return ApiError(403, "account_banned", "This account has been blocked by a moderator.",
                    ban_reason=user["ban_reason"], ban_note=user["ban_note"] or "")


def login(body, ip, kind):
    """POST /api/auth/login. Returns (user row, token, csrf token or None, expires_at)."""
    identifier, password = body.get("identifier"), body.get("password")
    if not isinstance(identifier, str) or not isinstance(password, str):
        raise ApiError(400, "bad_request", "identifier and password are required")
    if LOGIN_FAILS.exceeded(ip):
        raise ApiError(429, "rate_limited", "Too many failed sign-ins from this network. Try again in 10 minutes.")
    with db() as conn:
        user = auth.find_user(conn, identifier)
    key = auth.lock_key(user, identifier)
    with auth.one_at_a_time(key):
        if user is not None:
            with db() as conn:
                user = auth.get_user(conn, user["id"])  # current hash, after waiting our turn
        check_password(key, ip, user, password)
        with DB_LOCK, db() as conn:
            auth.clear_failures(conn, key)
        if user["banned"]:  # said only to someone who knows the password
            raise banned_error(user)
        new_hash = auth.hash_password(password) if auth.needs_rehash(user["password_hash"]) else None
        with DB_LOCK, db() as conn:
            # The password was checked outside DB_LOCK. A reset, a ban or a clean-up may have
            # happened since: they all write under DB_LOCK, so checking again here makes the check
            # and the new session one step, and no session outlives the change.
            current = auth.get_user(conn, user["id"])
            if current is None or current["password_hash"] != user["password_hash"]:
                raise ApiError(401, "invalid_credentials", "Wrong username/email or password.")
            if current["banned"]:
                raise banned_error(current)
            if new_hash:  # stored with fewer iterations than today's setting
                conn.execute("UPDATE users SET password_hash = ? WHERE id = ? AND password_hash = ?",
                             (new_hash, user["id"], user["password_hash"]))
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (auth.iso(auth.utcnow()), user["id"]))
            token, csrf, expires = auth.create_session(conn, user["id"], kind)
            user = auth.get_user(conn, user["id"])
    return user, token, csrf, expires


def change_password(session, body, ip):
    """POST /api/auth/change-password. Other sessions of the account are signed out. An account
    made with Google has no password to change: it adds one with the "forgot password" email."""
    if not auth.has_password(session):
        raise ApiError(400, "no_password", "This account signs in with Google. To add a password, use "
                                           "\"Forgot password\" with your email address.")
    current, new = body.get("current_password"), body.get("new_password")
    if not isinstance(current, str):
        current = ""
    if LOGIN_FAILS.exceeded(ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts from this network. Try again in 10 minutes.")
    failed = auth.password_problems(new)
    if failed:
        raise weak_password(failed)
    key = auth.lock_key(session, None)
    with auth.one_at_a_time(key):
        with db() as conn:
            user = auth.get_user(conn, session["id"])
        check_password(key, ip, user, current)
        password_hash = auth.hash_password(new)
        with DB_LOCK, db() as conn:
            auth.set_password(conn, user["id"], password_hash)
            auth.clear_failures(conn, key)
            auth.revoke_sessions(conn, user["id"], keep=session["session_id"])
            conn.execute("DELETE FROM auth_tokens WHERE user_id = ? AND purpose = 'reset_password'", (user["id"],))
    return {"ok": True}


# ---------------------------------------------------------------- Google sign-in
# "Continue with Google" on the website or in the app opens GET /api/auth/google/start, which sends
# the person to Google; Google sends them back to GET /api/auth/google/callback (google_auth.py has
# the protocol). Then:
#  - an account linked to that Google account, or one with the same email address, is signed in
#    (google_account links it);
#  - a new person gets a ticket, and picks a username and agrees to the terms first
#    (POST /api/auth/google/finish), which makes an account with a confirmed email and no password.
# The website's sign-in ends in the callback (session cookie, then back to the map at
# /?google=<result>); its flow is tied to the browser by a cookie holding the state. The app's
# browser window closes at APP_RETURN?ticket=..., and the app collects its sign-in with
# POST /api/auth/google/redeem {ticket, verifier}: the ticket works only with the PKCE verifier
# whose challenge the app sent to /start, so another app that catches the zasya:// link can't use it.

GOOGLE_FLOW_TTL = timedelta(minutes=10)    # from "Continue with Google" to coming back from Google
GOOGLE_TICKET_TTL = timedelta(minutes=15)  # to collect the sign-in (and to choose a username)
APP_RETURN = "zasya://google"              # the app's link (mobile/app.json "scheme")
CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
GOOGLE_STATE_COOKIE = "zasya_google"
GOOGLE_TICKET_COOKIE = "zasya_google_ticket"
GOOGLE_RESULTS = ("signed_in", "signup", "cancelled", "failed", "banned", "off")


def google_redirect_uri():
    """The callback address registered with Google: from ZASYA_PUBLIC_URL, never the request."""
    return public_url() + google_auth.CALLBACK_PATH


def google_start(client, challenge, ip):
    """A new Google sign-in. Returns (Google's address to redirect to, the state)."""
    if not GOOGLE_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many sign-ins from this network. Try again later.")
    state, nonce, verifier = google_auth.new_secret(), google_auth.new_secret(), google_auth.new_secret()
    now = auth.utcnow()
    with DB_LOCK, db() as conn:
        conn.execute("DELETE FROM oauth_flows WHERE expires_at <= ?", (auth.iso(now),))
        conn.execute(
            """INSERT INTO oauth_flows (state_hash, client, nonce, verifier, app_challenge, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (auth.token_hash(state), client, nonce, verifier, challenge, auth.iso(now),
             auth.iso(now + GOOGLE_FLOW_TTL)))
    return google_auth.authorization_url(google_redirect_uri(), state, nonce, verifier), state


def take_google_flow(state):
    """The flow of `state`, used up (a callback can't be replayed), or None."""
    if not auth.token_format_ok(state):
        return None
    with DB_LOCK, db() as conn:
        row = conn.execute("SELECT * FROM oauth_flows WHERE state_hash = ? AND expires_at > ?",
                           (auth.token_hash(state), auth.iso(auth.utcnow()))).fetchone()
        if row is not None:
            conn.execute("DELETE FROM oauth_flows WHERE id = ?", (row["id"],))
    return row


def google_account(conn, sub, email):
    """The account for a checked Google sign-in (inside DB_LOCK), or None for a new person.
    An account already linked to this Google account comes first. Otherwise an account with the
    same email address is linked: Google has shown that this person reads that mailbox, which is
    also all a password reset asks. If that account never confirmed its address, someone else may
    have signed up with it: the address now counts as confirmed, and the password chosen at that
    sign-up stops working, with its sessions (the owner can set a new one with "forgot password")."""
    user = auth.identity_user(conn, "google", sub)
    if user is not None:
        return user
    existing = auth.find_by_email(conn, email)
    if existing is None:
        return None
    if not existing["email_verified"]:
        now = auth.iso(auth.utcnow())
        conn.execute("""UPDATE users SET email_verified = 1, password_hash = ?, password_changed_at = ?,
                                         updated_at = ? WHERE id = ?""", (auth.NO_PASSWORD, now, now, existing["id"]))
        auth.revoke_sessions(conn, existing["id"])
        conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (existing["id"],))
    auth.link_identity(conn, existing["id"], "google", sub, existing["email"])
    return auth.get_user(conn, existing["id"])


def google_sign_in(conn, user_id, kind):
    """A new session for an account found through Google (inside DB_LOCK)."""
    conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (auth.iso(auth.utcnow()), user_id))
    token, csrf, expires = auth.create_session(conn, user_id, kind)
    return auth.get_user(conn, user_id), token, csrf, expires


def issue_google_ticket(conn, flow, claims, email, user_id):
    now = auth.utcnow()
    ticket = auth.new_token()
    conn.execute("DELETE FROM oauth_tickets WHERE expires_at <= ?", (auth.iso(now),))
    conn.execute(
        """INSERT INTO oauth_tickets (ticket_hash, client, app_challenge, user_id, subject, email, name,
                                      created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (auth.token_hash(ticket), flow["client"], flow["app_challenge"], user_id, claims["sub"], email,
         claims["name"][:100], auth.iso(now), auth.iso(now + GOOGLE_TICKET_TTL)))
    return ticket


def google_callback(flow, params):
    """Finish the flow with Google's answer. Returns (result, user row or None, ticket or None),
    result one of GOOGLE_RESULTS. For the website an account to sign in to comes back as the user
    (no ticket); for the app always as a ticket."""
    error = (params.get("error") or [""])[0]
    code = (params.get("code") or [""])[0]
    if error or not code:
        return ("cancelled" if error == "access_denied" else "failed"), None, None
    try:
        token = google_auth.exchange_code(code[:2048], google_redirect_uri(), flow["verifier"])
        claims = google_auth.read_id_token(token, flow["nonce"])
        email = auth.clean_email(claims["email"])
        if email is None:
            raise google_auth.GoogleError("failed", "the Google account's email address is not one Zasya accepts")
    except google_auth.GoogleError as e:
        print(f"WARNING: a sign-in with Google failed: {e}", file=sys.stderr, flush=True)
        return "failed", None, None
    with DB_LOCK, db() as conn:
        user = google_account(conn, claims["sub"], email)
        if user is not None and user["banned"]:
            return "banned", None, None
        if user is not None and flow["client"] == "web":
            return "signed_in", user, None
        ticket = issue_google_ticket(conn, flow, claims, email, user["id"] if user is not None else None)
    return ("signed_in" if user is not None else "signup"), None, ticket


def google_ticket(conn, ticket, kind, verifier):
    """The ticket's row, if it is live, for this kind of client and (the app) its verifier; else 400."""
    row = None
    if auth.token_format_ok(ticket):
        row = conn.execute("SELECT * FROM oauth_tickets WHERE ticket_hash = ? AND expires_at > ? AND client = ?",
                           (auth.token_hash(ticket), auth.iso(auth.utcnow()), kind)).fetchone()
    if row is not None and kind == "app":
        ok = (auth.token_format_ok(verifier) and row["app_challenge"]
              and hmac.compare_digest(google_auth.pkce_challenge(verifier), row["app_challenge"]))
        row = row if ok else None
    if row is None:
        raise ApiError(400, "google_expired", "This sign-in with Google has expired. Please try again.")
    return row


def google_redeem(ticket, kind, verifier):
    """POST /api/auth/google/redeem: what a finished Google sign-in gave. An account: signed in now,
    returns (user, token, csrf, expires). A new person: returns {"signup": {email, username}} (the
    username a suggestion) and the ticket stays for POST /api/auth/google/finish."""
    with DB_LOCK, db() as conn:
        row = google_ticket(conn, ticket, kind, verifier)
        if row["user_id"] is None:
            return {"signup": {"email": row["email"],
                               "username": auth.suggest_username(conn, row["email"], row["name"])}}
        conn.execute("DELETE FROM oauth_tickets WHERE id = ?", (row["id"],))
        user = auth.get_user(conn, row["user_id"])
        if user is None:
            raise ApiError(400, "google_expired", "This sign-in with Google has expired. Please try again.")
        if user["banned"]:
            raise banned_error(user)
        return google_sign_in(conn, user["id"], kind)


def google_finish(body, ticket, kind, verifier, ip):
    """POST /api/auth/google/finish {username, accept_terms: true}: a new person's account, made from
    their Google sign-in: the email confirmed (Google checked it), no password. Signed in at once.
    Returns (user, token, csrf, expires)."""
    username = auth.clean_username(body.get("username"))
    if username is None:
        raise ApiError(400, "bad_username", "Usernames are 3-30 characters, start with a letter or number, "
                                            "and use only letters, numbers and . _ -")
    if body.get("accept_terms") is not True:
        raise ApiError(400, "terms_required", "Agree to the Terms of use and the Privacy policy to create an account.")
    with DB_LOCK, db() as conn:
        google_ticket(conn, ticket, kind, verifier)  # an expired ticket is said before the limit is used
    if not REGISTER_LIMIT.take(ip):
        raise ApiError(429, "rate_limited", "Too many sign-ups from this network. Try again later.")
    with DB_LOCK, db() as conn:
        row = google_ticket(conn, ticket, kind, verifier)
        purge_unconfirmed(conn)
        # Linked meanwhile (the same person in another tab), or an account with this address made
        # meanwhile: that account is signed in instead.
        user = google_account(conn, row["subject"], row["email"])
        if user is None:
            if auth.username_taken(conn, username):
                raise ApiError(409, "username_taken", "This username is taken.")
            try:
                user_id = auth.create_user(conn, username, row["email"], auth.NO_PASSWORD, verified=True,
                                           terms_accepted=True)
            except sqlite3.IntegrityError:  # the command line was quicker by a moment
                raise ApiError(409, "conflict", "Please try again.")
            auth.link_identity(conn, user_id, "google", row["subject"], row["email"])
            user = auth.get_user(conn, user_id)
        elif user["banned"]:
            raise banned_error(user)
        conn.execute("DELETE FROM oauth_tickets WHERE id = ?", (row["id"],))
        return google_sign_in(conn, user["id"], kind)


# ---------------------------------------------------------------- moderators

ADMIN_REPORTS_SQL = """
SELECT r.*, i.province, i.district, i.is_demo, u.username AS reporter_username, u.banned AS reporter_banned,
       (SELECT COUNT(*) FROM photo_flags f WHERE f.report_id = r.id) AS flag_count,
       (SELECT COUNT(*) FROM reports x WHERE x.issue_id = r.issue_id) AS issue_report_count
FROM reports r JOIN issues i ON i.id = r.issue_id LEFT JOIN users u ON u.id = r.user_id"""

# queue -> (condition on reports r, order). Approve and restore delete a photo's flags, so any
# flag left on a visible photo is one no moderator has seen yet. Flags never hide a photo, so
# the Flagged queue is where reported photos wait for a moderator: most-flagged first, then newest.
# "hidden" also holds photos hidden by flags before flags stopped hiding (hidden_reason 'flags').
QUEUES = {
    "flagged": ("r.hidden = 0 AND EXISTS (SELECT 1 FROM photo_flags f WHERE f.report_id = r.id)",
                "flag_count DESC, r.created_at DESC, r.id DESC"),
    "hidden": ("r.hidden = 1", "r.id DESC"),
    "unchecked": ("r.hidden = 0 AND r.reviewed = 0 AND r.moderation = 'unchecked'", "r.id DESC"),
    # every post (each report, with its photo), visible or hidden, newest first: a page of
    # QUEUE_LIMIT at a time (admin_queue's `before`)
    "all": ("1 = 1", "r.id DESC"),
}


# Fix claims a moderator still has to look at: waiting ones, approvals by the AI or by the old votes
# (to confirm or reject), and approved ones reopened by a new report whose photo is still kept
# (to restore Fixed, or dismiss).
FIXES_SQL = ("(c.status = 'pending' OR (c.status = 'approved' AND c.reviewed_by IN ('ai', 'votes')) "
             "OR (c.status = 'reopened' AND c.photo != ''))")


def admin_summary(conn):
    out = {kind: conn.execute(f"SELECT COUNT(*) FROM reports r WHERE {where}").fetchone()[0]
           for kind, (where, _) in QUEUES.items()}
    out["rejections"] = conn.execute("SELECT COUNT(*) FROM rejections").fetchone()[0]
    out["fixes"] = conn.execute(f"SELECT COUNT(*) FROM fix_claims c WHERE {FIXES_SQL}").fetchone()[0]
    out["reported"] = conn.execute(
        """SELECT COUNT(DISTINCT f.issue_id) FROM issue_flags f JOIN issues i ON i.id = f.issue_id
           WHERE i.hidden = 0 AND f.kept = 0""").fetchone()[0]
    return out


def admin_fixes(conn):
    """The Fixes queue: unconfirmed approvals (by the AI or the old votes) first, then waiting fix
    photos, then reopened ones; oldest first within each. Each with the earlier photos to compare
    (before_reports), the AI's verdict if any, and who sent it."""
    rows = conn.execute(
        f"""SELECT c.*, i.status AS issue_status, i.hidden AS issue_hidden, i.province, i.district, i.tags_text,
                   i.is_demo, i.fixed_votes AS votes, u.username, u.banned, u.created_at AS user_created,
                   (SELECT COUNT(*) FROM reports r WHERE r.issue_id = c.issue_id AND r.hidden = 0
                    AND r.created_at > c.created_at) AS reports_after
            FROM fix_claims c JOIN issues i ON i.id = c.issue_id LEFT JOIN users u ON u.id = c.user_id
            WHERE {FIXES_SQL}
            ORDER BY CASE WHEN c.status = 'approved' THEN 0 WHEN c.status = 'pending' THEN 1 ELSE 2 END, c.id ASC
            LIMIT {QUEUE_LIMIT}""").fetchall()
    month_ago = ago_iso(days=FIX_BLOCK_DAYS)
    out = []
    for c in rows:
        before = [{"report_id": r["id"], "photo_url": f"/api/admin/reports/{r['id']}/photo",
                   "thumb_url": f"/api/admin/reports/{r['id']}/thumb", "created_at": r["created_at"],
                   "by_claimant": c["user_id"] is not None and r["user_id"] == c["user_id"],
                   "after_claim": r["created_at"] > c["created_at"]}
                  for r in before_reports(conn, c["issue_id"], c["user_id"])]
        claimant = None
        if c["user_id"] is not None and c["username"] is not None:
            stats = conn.execute(
                """SELECT (SELECT COUNT(*) FROM fix_claims WHERE user_id = :u AND status = 'approved') AS approved,
                          (SELECT COUNT(*) FROM fix_claims WHERE user_id = :u AND status = 'rejected'
                           AND reviewed_at >= :month) AS rejected,
                          (SELECT COUNT(*) FROM reports WHERE user_id = :u AND issue_id = :i) AS reports""",
                {"u": c["user_id"], "month": month_ago, "i": c["issue_id"]}).fetchone()
            claimant = {"id": c["user_id"], "username": c["username"], "banned": bool(c["banned"]),
                        "created_at": c["user_created"], "fixes_approved": stats["approved"],
                        "fixes_rejected_30d": stats["rejected"], "reports_on_issue": stats["reports"]}
        has_photo = bool(c["photo"])
        out.append({
            "fix_id": c["id"],
            "issue_id": c["issue_id"],
            "status": c["status"],
            "reviewed_by": c["reviewed_by"],
            "photo_url": f"/api/admin/fixes/{c['id']}/photo" if has_photo else None,
            "thumb_url": f"/api/admin/fixes/{c['id']}/thumb" if has_photo else None,
            "before": before,
            "distance_m": round(c["distance_m"]),
            "accuracy": c["accuracy"],
            "lat": c["lat"],
            "lng": c["lng"],
            "faces_blurred": c["faces_blurred"],
            "created_at": c["created_at"],
            "reopened_at": c["reopened_at"],
            "reports_after": c["reports_after"],
            "votes": c["votes"],
            "claimant": claimant,
            "ai": ({"verdict": c["ai_verdict"], "confidence": c["ai_confidence"], "reason_mn": c["ai_reason_mn"],
                    "reason_en": c["ai_reason_en"]} if c["ai_verdict"] is not None else None),
            "tags": tag_list(c["tags_text"]),
            "province": c["province"],
            "district": c["district"],
            "issue_status": c["issue_status"],
            "issue_hidden": bool(c["issue_hidden"]),
            "is_demo": bool(c["is_demo"]),
        })
    return out


def admin_reported(conn):
    """The Reported posts queue: visible issues with post reports no moderator has kept yet, most
    reported first (then the latest report), with the reasons."""
    rows = conn.execute(
        f"""SELECT i.*, COUNT(*) AS flag_count, MAX(f.created_at) AS last_flagged_at,
                   (SELECT MIN(r.id) FROM reports r WHERE r.issue_id = i.id AND r.hidden = 0) AS cover_report_id
            FROM issue_flags f JOIN issues i ON i.id = f.issue_id
            WHERE i.hidden = 0 AND f.kept = 0
            GROUP BY i.id ORDER BY flag_count DESC, last_flagged_at DESC, i.id DESC LIMIT {QUEUE_LIMIT}""").fetchall()
    reasons = {}
    if rows:
        ids = [r["id"] for r in rows]
        for f in conn.execute(
                f"""SELECT issue_id, reason, COUNT(*) n FROM issue_flags
                    WHERE kept = 0 AND issue_id IN ({",".join("?" * len(ids))}) GROUP BY issue_id, reason""", ids):
            reasons.setdefault(f["issue_id"], {})[f["reason"]] = f["n"]
    out = []
    for r in rows:
        cover = r["cover_report_id"]
        out.append({
            "issue_id": r["id"],
            "flag_count": r["flag_count"],
            "flag_reasons": {k: reasons.get(r["id"], {}).get(k, 0) for k in ISSUE_FLAG_REASONS},
            "last_flagged_at": r["last_flagged_at"],
            "status": r["status"],
            "fix_pending": bool(r["fix_pending"]),
            "report_count": r["report_count"],
            "like_count": r["like_count"],
            "tags": tag_list(r["tags_text"]),
            "description": r["summary_description"],
            "province": r["province"],
            "district": r["district"],
            "lat": r["lat"],
            "lng": r["lng"],
            "created_at": r["created_at"],
            "is_demo": bool(r["is_demo"]),
            "cover_report_id": cover,
            "photo_url": f"/api/admin/reports/{cover}/photo" if cover is not None else None,
            "thumb_url": f"/api/admin/reports/{cover}/thumb" if cover is not None else None,
        })
    return out


def admin_queue(conn, kind, before=None):
    """The rows of a moderator tab. `before` (the All posts tab only): the next page, the reports
    older than that report id."""
    if kind == "rejections":
        return [
            {k: r[k] for k in ("id", "created_at", "reason", "lat", "lng", "province", "district")}
            for r in conn.execute("SELECT * FROM rejections ORDER BY id DESC LIMIT ?", (QUEUE_LIMIT,))
        ]
    if kind == "fixes":
        return admin_fixes(conn)
    if kind == "reported":
        return admin_reported(conn)
    if kind not in QUEUES:
        raise ApiError(400, "bad_kind", "kind must be fixes, reported, flagged, hidden, unchecked, rejections or all")
    where, order = QUEUES[kind]
    args = []
    if kind == "all" and before is not None:
        where += " AND r.id < ?"
        args.append(before)
    rows = conn.execute(f"{ADMIN_REPORTS_SQL} WHERE {where} ORDER BY {order} LIMIT {QUEUE_LIMIT}", args).fetchall()
    reasons = {}
    if rows:
        ids = [r["id"] for r in rows]
        for f in conn.execute(
                f"""SELECT report_id, reason, COUNT(*) n FROM photo_flags
                    WHERE report_id IN ({",".join("?" * len(ids))}) GROUP BY report_id, reason""", ids):
            reasons.setdefault(f["report_id"], {})[f["reason"]] = f["n"]
    return [
        {
            "report_id": r["id"],
            "issue_id": r["issue_id"],
            "photo_url": f"/api/admin/reports/{r['id']}/photo",
            "thumb_url": f"/api/admin/reports/{r['id']}/thumb",
            "description": r["description"],
            "tags": tag_list(r["tags"]),
            "created_at": r["created_at"],
            "lat": r["lat"],
            "lng": r["lng"],
            "province": r["province"],
            "district": r["district"],
            "hidden": bool(r["hidden"]),
            "hidden_reason": r["hidden_reason"],
            "flag_count": r["flag_count"],
            "flag_reasons": {k: reasons.get(r["id"], {}).get(k, 0) for k in FLAG_REASONS},
            "moderation": r["moderation"],
            "faces_blurred": r["faces_blurred"],
            "reviewed": bool(r["reviewed"]),
            "issue_report_count": r["issue_report_count"],
            "is_demo": bool(r["is_demo"]),
            "reporter": ({"id": r["user_id"], "username": r["reporter_username"],
                          "banned": bool(r["reporter_banned"])}
                         if r["reporter_username"] is not None else None),  # None: from before accounts
        }
        for r in rows
    ]


def like_pattern(text):
    """'%text%' for LIKE ... ESCAPE '\\', with the user's % and _ taken literally."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def admin_users(conn, q):
    """Accounts whose username or email contains q (any case), newest first."""
    q = (q or "").strip()[:100]
    rows = conn.execute(
        """SELECT u.*, (SELECT COUNT(*) FROM reports r WHERE r.user_id = u.id) AS report_count
           FROM users u WHERE u.username_key LIKE ? ESCAPE '\\' OR u.email_key LIKE ? ESCAPE '\\'
           ORDER BY u.id DESC LIMIT ?""",
        (like_pattern(auth.username_key(q)), like_pattern(q.lower()), USERS_LIMIT)).fetchall()
    return [{**auth.user_json(r), "report_count": r["report_count"], "ban_reason": r["ban_reason"],
             "ban_note": r["ban_note"] or ""} for r in rows]


def moderator_reason(body, reasons):
    """(reason, note) from a moderator's request: a reason from `reasons` and an optional note to
    the person (at most NOTE_MAX characters), or (None, '') when the request names no reason."""
    reason = (body or {}).get("reason")
    note = (body or {}).get("note")
    if reason in (None, ""):
        return None, ""
    if reason not in reasons:
        raise ApiError(400, "bad_reason", "reason must be one of " + ", ".join(reasons))
    if note is None:
        note = ""
    if not isinstance(note, str):
        raise ApiError(400, "bad_note", "note must be text")
    note = " ".join(unicodedata.normalize("NFC", note).split())
    if len(note) > NOTE_MAX:
        raise ApiError(400, "bad_note", f"The note can be at most {NOTE_MAX} characters.")
    return reason, note


def add_notice(conn, user_id, kind, reason, note, issue_id, report_id=None, description="", tags=""):
    """Tell an author what a moderator did to their post (shown the next time they open Zasya)."""
    if user_id is None or reason is None:
        return
    conn.execute(
        """INSERT INTO notices (user_id, kind, reason, note, issue_id, report_id, description, tags, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (user_id, kind, reason, note, issue_id, report_id, (description or "")[:200], tags or "", now_iso()))


def admin_set_banned(conn, user_id, banned, body=None):
    """Ban or unban an account. A ban signs it out everywhere; moderators can't be banned. A ban
    may say why ({reason: BAN_REASONS, note}): the person is told when they try to sign in."""
    user = auth.get_user(conn, user_id)
    if not user:
        raise ApiError(404, "not_found", "User not found")
    if banned and user["role"] == "moderator":
        raise ApiError(403, "cannot_ban_moderator", "Moderators can't be banned. Remove the role first "
                                                    "(start-server.cmd --remove-moderator NAME).")
    reason, note = moderator_reason(body, BAN_REASONS) if banned else (None, "")
    conn.execute("UPDATE users SET banned = ?, ban_reason = ?, ban_note = ?, updated_at = ? WHERE id = ?",
                 (1 if banned else 0, reason, note or None, now_iso(), user_id))
    if banned:
        auth.revoke_sessions(conn, user_id)
    row = auth.get_user(conn, user_id)
    return {"ok": True, "user": {**auth.user_json(row), "ban_reason": row["ban_reason"], "ban_note": row["ban_note"] or ""}}


def delete_issue_rows(conn, issue_id):
    """Delete an issue and everything attached to it (fix photos and post reports too). Returns the
    file names of its photos, fix photos and their thumbnails."""
    files = [name for r in conn.execute("SELECT photo, thumb FROM reports WHERE issue_id = ?", (issue_id,))
             for name in (r["photo"], r["thumb"]) if name]
    files += [name for r in conn.execute("SELECT photo, thumb FROM fix_claims WHERE issue_id = ?", (issue_id,))
              for name in (r["photo"], r["thumb"]) if name]
    conn.execute("DELETE FROM photo_flags WHERE report_id IN (SELECT id FROM reports WHERE issue_id = ?)", (issue_id,))
    for table in ("reports", "issue_tags", "likes", "account_likes", "fixed_votes", "issue_flags", "fix_claims"):
        conn.execute(f"DELETE FROM {table} WHERE issue_id = ?", (issue_id,))
    conn.execute("DELETE FROM issues WHERE id = ?", (issue_id,))
    return files


def fix_files(claim):
    """The files of a fix claim (photo and thumbnail) that exist."""
    return [name for name in (claim["photo"], claim["thumb"]) if name]


def settle_position(conn, claim):
    """Once a fix claim is decided, the claimant's position is kept only roughly (~100 m), as for
    rejected uploads: exact only while a moderator may need it."""
    conn.execute("UPDATE fix_claims SET lat = ?, lng = ? WHERE id = ?",
                 (round(claim["lat"], 3), round(claim["lng"], 3), claim["id"]))


def admin_fix_action(conn, fix_id, action, body, moderator_id):
    """approve / reject / dismiss one fix claim (the Fixes tab). Returns (answer, files to remove
    after commit).
    approve: a waiting fix photo (the issue becomes Fixed), an AI or votes approval (confirmed: the
      after photo is shown from now on), or a reopened one whose photo is kept (Fixed restored; the
      issue must be open with no other fix photo waiting). Never the moderator's own fix photo.
    reject {reason}: a waiting one (the issue stays as it is) or an AI or votes approval (the issue
      reopens); its photo is deleted.
    dismiss: a reopened one is left reopened, its photo deleted (it leaves the queue)."""
    reason = None
    if action == "reject":
        reason = body.get("reason")
        if reason not in FIX_REJECT_REASONS:
            raise ApiError(400, "bad_reason", "reason must be one of: " + ", ".join(FIX_REJECT_REASONS))
    claim = conn.execute("SELECT * FROM fix_claims WHERE id = ?", (fix_id,)).fetchone()
    if not claim:
        raise ApiError(404, "not_found", "Fix photo not found")
    issue_id, status, files = claim["issue_id"], claim["status"], []
    pending = status == "pending"
    unconfirmed = status == "approved" and claim["reviewed_by"] in ("ai", "votes")
    restorable = status == "reopened" and bool(claim["photo"])
    done = ApiError(409, "already_reviewed", "This fix photo was already reviewed.")
    if action == "approve":
        if (pending or unconfirmed or status == "reopened") and claim["user_id"] is not None \
                and claim["user_id"] == moderator_id:
            raise ApiError(409, "own_claim", "Another moderator has to check your own fix photo.")
        if not (pending or unconfirmed or restorable):
            raise done
        if restorable:
            issue = conn.execute("SELECT status FROM issues WHERE id = ?", (issue_id,)).fetchone()
            if issue["status"] != "open":
                raise ApiError(409, "not_open", "This issue is already marked fixed.")
            if conn.execute("SELECT 1 FROM fix_claims WHERE issue_id = ? AND status = 'pending'", (issue_id,)).fetchone():
                raise ApiError(409, "fix_pending", "A fix photo is already waiting to be checked.")
        approve_fix_rows(conn, claim, "moderator", moderator_id)
        answer = {"status": "approved", "reviewed_by": "moderator"}
    elif action == "reject":
        if not (pending or unconfirmed):
            raise done
        files = fix_files(claim)
        settle_position(conn, claim)
        conn.execute(
            """UPDATE fix_claims SET status = 'rejected', reject_reason = ?, reviewed_by = 'moderator', moderator_id = ?,
                                     reviewed_at = ?, photo = '', thumb = NULL
               WHERE id = ?""", (reason, moderator_id, now_iso(), fix_id))
        if unconfirmed:
            conn.execute("UPDATE issues SET status = 'open', fixed_at = NULL WHERE id = ? AND status = 'fixed'",
                         (issue_id,))
        answer = {"status": "rejected"}
    else:  # dismiss
        if not restorable:
            raise done
        files = fix_files(claim)
        settle_position(conn, claim)
        conn.execute("UPDATE fix_claims SET photo = '', thumb = NULL WHERE id = ?", (fix_id,))
        answer = {"status": "reopened"}
    refresh_counts(conn, issue_id)
    issue_status = conn.execute("SELECT status FROM issues WHERE id = ?", (issue_id,)).fetchone()[0]
    return {"ok": True, "fix_id": fix_id, "issue_id": issue_id, **answer, "issue_status": issue_status}, files


def admin_issue_action(conn, issue_id, action):
    """reopen (a Fixed issue is open again; its fix photos are deleted) or keep (the post reports
    no moderator has seen are dealt with: the post leaves the Reported posts queue; the same devices
    can't put it back, other people can). Returns (answer, files to remove after commit)."""
    issue = conn.execute("SELECT status FROM issues WHERE id = ?", (issue_id,)).fetchone()
    if not issue:
        raise ApiError(404, "not_found", "Issue not found")
    if action == "reopen":
        if issue["status"] != "fixed":
            raise ApiError(409, "not_fixed", "This issue is not marked fixed.")
        files = reopen_issue_rows(conn, issue_id, delete_files=True)
        refresh_counts(conn, issue_id)
        return {"ok": True, "issue_id": issue_id, "issue_status": "open"}, files
    n = conn.execute("UPDATE issue_flags SET kept = 1 WHERE issue_id = ? AND kept = 0", (issue_id,)).rowcount
    return {"ok": True, "issue_id": issue_id, "flags_cleared": n}, []


def admin_report_action(conn, report_id, action, body=None):
    """hide / restore / approve / delete one photo. Returns (response, files to remove after commit).
    Hide and delete may say why ({reason: REMOVAL_REASONS, note}): its author gets a notice."""
    report = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    if not report:
        raise ApiError(404, "not_found", "Report not found")
    issue_id, files = report["issue_id"], []
    reason, note = moderator_reason(body, REMOVAL_REASONS) if action in ("hide", "delete") else (None, "")
    if action in ("hide", "delete", "restore"):
        # an unread "hidden" notice is out of date now: replaced by the new one, or taken back
        conn.execute("DELETE FROM notices WHERE report_id = ? AND kind = 'report_hidden' AND seen_at IS NULL",
                     (report_id,))
    if reason:
        add_notice(conn, report["user_id"], "report_hidden" if action == "hide" else "report_deleted", reason, note,
                   issue_id, report_id, report["description"], report["tags"])
    if action == "hide":
        conn.execute("UPDATE reports SET hidden = 1, hidden_reason = 'moderator' WHERE id = ?", (report_id,))
    elif action == "restore":
        conn.execute("UPDATE reports SET hidden = 0, hidden_reason = NULL, reviewed = 1 WHERE id = ?", (report_id,))
        conn.execute("DELETE FROM photo_flags WHERE report_id = ?", (report_id,))
    elif action == "approve":  # keep it; its flags are dealt with (later flags re-queue it)
        conn.execute("UPDATE reports SET reviewed = 1 WHERE id = ?", (report_id,))
        conn.execute("DELETE FROM photo_flags WHERE report_id = ?", (report_id,))
    elif action == "delete":
        conn.execute("DELETE FROM photo_flags WHERE report_id = ?", (report_id,))
        conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
        files += [name for name in (report["photo"], report["thumb"]) if name]
        if not conn.execute("SELECT 1 FROM reports WHERE issue_id = ?", (issue_id,)).fetchone():
            files += delete_issue_rows(conn, issue_id)
            return {"ok": True, "report_id": report_id, "issue_id": issue_id,
                    "issue_deleted": True, "issue_hidden": False}, files
    refresh_counts(conn, issue_id)
    issue_hidden = bool(conn.execute("SELECT hidden FROM issues WHERE id = ?", (issue_id,)).fetchone()[0])
    return {"ok": True, "report_id": report_id, "issue_id": issue_id,
            "issue_deleted": False, "issue_hidden": issue_hidden}, files


def admin_delete_issue(conn, issue_id, body=None):
    """Delete a whole issue. With a reason ({reason: REMOVAL_REASONS, note}) everyone who sent a
    photo of it gets a notice."""
    issue = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
    if not issue:
        raise ApiError(404, "not_found", "Issue not found")
    reason, note = moderator_reason(body, REMOVAL_REASONS)
    if reason:
        authors = [r["user_id"] for r in conn.execute(
            "SELECT DISTINCT user_id FROM reports WHERE issue_id = ? AND user_id IS NOT NULL", (issue_id,))]
        for user_id in authors:
            add_notice(conn, user_id, "issue_deleted", reason, note, issue_id, None,
                       issue["summary_description"], issue["tags_text"])
    count = conn.execute("SELECT COUNT(*) FROM reports WHERE issue_id = ?", (issue_id,)).fetchone()[0]
    files = delete_issue_rows(conn, issue_id)
    return {"ok": True, "issue_id": issue_id, "reports_deleted": count}, files


# ---------------------------------------------------------------- HTTP

ISSUE_RE = re.compile(r"^/api/issues/(\d+)(/like|/fixed|/fix|/flag)?$")
FLAG_RE = re.compile(r"^/api/reports/(\d+)/flag$")
REPORT_DELETE_RE = re.compile(r"^/api/reports/(\d+)/delete$")
REPORT_BLOCK_RE = re.compile(r"^/api/reports/(\d+)/block$")
ADMIN_REPORT_RE = re.compile(r"^/api/admin/reports/(\d+)/(photo|thumb|hide|restore|approve|delete)$")
ADMIN_ISSUE_RE = re.compile(r"^/api/admin/issues/(\d+)/(delete|reopen|keep)$")
ADMIN_FIX_RE = re.compile(r"^/api/admin/fixes/(\d+)/(photo|thumb|approve|reject|dismiss)$")
ADMIN_USER_RE = re.compile(r"^/api/admin/users/(\d+)/(ban|unban)$")
PRIVATE_PATHS = ("/api/auth/", "/api/admin/")  # never cached, never readable by other websites


def phone_browser(user_agent, mobile_hint=None):
    """The request comes from a phone's browser: its User-Agent says so (web/app.js PHONE_UA), or
    Chromium's Sec-CH-UA-Mobile hint does. Tablets and computers don't. A browser can be made to say
    anything, so this keeps out the ordinary computer, not a determined person."""
    return mobile_hint == "?1" or bool(PHONE_UA_RE.search(user_agent or ""))


def photo_upload(path):
    """The two requests that carry a photo, whose body may be up to MAX_BODY: a report and a fix
    photo. Every other body is at most MAX_SMALL_BODY."""
    m = ISSUE_RE.match(path)
    return path == "/api/reports" or bool(m and m.group(2) == "/fix")


def read_cookies(header, name):
    """Every value of cookie `name` in a Cookie header, in order ([] if none)."""
    values = []
    for part in (header or "").split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key == name:
            values.append(value.strip().strip('"'))
    return values


# ---------------------------------------------------------------- compression and caching

# Text answers over GZIP_MIN bytes are sent gzipped to clients that accept it (browsers and the
# app all do). Photos are JPEG/PNG/WebP, compressed already: never.
COMPRESSIBLE = {"application/json", "text/html", "text/css", "application/javascript", "text/javascript",
                "text/csv", "image/svg+xml"}
GZIP_MIN = 1024
GZIP_LEVEL = 6
# Files in these folders of web/ never change under the same name (a new version gets a new
# folder, e.g. vendor/leaflet-1.9.5/), so browsers may keep them a year without asking again.
IMMUTABLE_DIRS = ("vendor", "fonts")
IMMUTABLE = "public, max-age=31536000, immutable"


def compressible(ctype):
    return ctype.split(";")[0].strip().lower() in COMPRESSIBLE


def accepts_gzip(header):
    """True if an Accept-Encoding header allows gzip ('gzip;q=0' refuses it, '*' allows it)."""
    weights = {}
    for part in (header or "").split(","):
        name, *params = [p.strip() for p in part.split(";")]
        q = 1.0
        for p in params:
            key, _, value = p.partition("=")
            if key.strip().lower() == "q":
                try:
                    q = float(value)
                except ValueError:
                    q = 0.0
        if name:
            weights[name.lower()] = q
    for name in ("gzip", "x-gzip", "*"):
        if name in weights:
            return weights[name] > 0
    return False


def etag_matches(header, etag):
    """If-None-Match against our (weak) ETag: '*' or any listed tag, W/ prefixes ignored."""
    if not header:
        return False
    tags = [t.strip() for t in header.split(",")]
    bare = etag[2:] if etag.startswith("W/") else etag
    return "*" in tags or any((t[2:] if t.startswith("W/") else t) == bare for t in tags)


class StaticCache:
    """The website's text files in memory, plain and gzipped, keyed by path and checked against
    the file's size and modification time on every request (a changed file is read again)."""

    MAX_FILES, MAX_SIZE = 256, 2 * 1024 * 1024

    def __init__(self):
        self.files = {}
        self.lock = threading.Lock()

    def get(self, path, stat):
        """(bytes, gzipped bytes or None) of a text file."""
        key = (stat.st_size, stat.st_mtime_ns)
        with self.lock:
            hit = self.files.get(path)
        if hit and hit[0] == key:
            return hit[1], hit[2]
        with open(path, "rb") as f:
            data = f.read()
        gz = gzip.compress(data, GZIP_LEVEL, mtime=0) if len(data) > GZIP_MIN else None
        if len(data) <= self.MAX_SIZE:
            with self.lock:
                if len(self.files) >= self.MAX_FILES:
                    self.files.pop(next(iter(self.files)))
                self.files[path] = (key, data, gz)
        return data, gz


STATIC_CACHE = StaticCache()
LOG_QUERY_RE = re.compile(r"\?[^\s\"']*")


def log_line(address, message):
    """A line of the request log, without query strings: they carry the app's device id
    (?device_id=...), which next to the IP address would tie a device to a network and to the
    issues it opened."""
    return "%s %s\n" % (address, LOG_QUERY_RE.sub("", message))


def http_date(seconds):
    return email.utils.formatdate(seconds, usegmt=True)


def modified_since(header, modified):
    """If-Modified-Since: True when the client's copy (of that date) is still current, i.e. the
    resource last changed (`modified`, epoch seconds) no later than it. An unreadable date never
    matches."""
    try:
        since = email.utils.parsedate_to_datetime(header).timestamp()
    except (TypeError, ValueError, IndexError, OverflowError):
        return False
    return int(modified) <= since


class ChangeClock:
    """When a generated value (the pages' Content-Security-Policy, config.js) last changed in this
    process: its Last-Modified. The first value is dated from when it was first asked for, so after
    a restart (which is when settings change) clients load it once again."""

    def __init__(self):
        self.seen = {}
        self.lock = threading.Lock()

    def now(self):
        return int(time.time())

    def since(self, name, value):
        with self.lock:
            last = self.seen.get(name)
            if last is None or last[0] != value:
                last = self.seen[name] = (value, self.now())
            return last[1]


CHANGE_CLOCK = ChangeClock()

# Strict-Transport-Security on HTTPS answers: one year. Without includeSubDomains, so another
# name under the same domain that has no HTTPS yet keeps working.
HSTS = "max-age=31536000"

_warned_forwarded = False


class Handler(BaseHTTPRequestHandler):
    server_version = "Zasya/1.0"
    timeout = 60  # seconds a client may stall mid-request before its connection is dropped
    _html = False
    _answered = False  # this request's status line was sent (see unexpected)

    def log_message(self, fmt, *args):
        sys.stderr.write(log_line(self.address_string(), fmt % args))

    # -- responses
    def send_header(self, keyword, value):
        if keyword.lower() == "content-type":
            self._html = value.lower().startswith("text/html")
        super().send_header(keyword, value)

    def end_headers(self):
        # On every response, including http.server's own error pages.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.is_https():
            # The browser keeps to HTTPS for this site for a year, even when a link or a typed
            # address says http://. Only over HTTPS: there it can't be forged (browsers ignore it
            # over plain HTTP anyway), and a local server on http://localhost stays reachable.
            self.send_header("Strict-Transport-Security", HSTS)
        if self._html:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", csp())
        self._html = False
        super().end_headers()

    def private(self):
        return unquote(urlparse(self.path).path).startswith(PRIVATE_PATHS)

    def may_gzip(self, ctype, size):
        """A text answer big enough to be worth compressing. Never the account API's answers
        (tokens; and they are small)."""
        return (compressible(ctype) and size > GZIP_MIN
                and not unquote(urlparse(self.path).path).startswith("/api/auth/"))

    def send(self, status, body, ctype="application/json; charset=utf-8", extra=None, gzipped=None):
        """Send an answer: gzipped when it is text over GZIP_MIN bytes and the client accepts gzip
        (`gzipped`: the body already compressed, e.g. from STATIC_CACHE)."""
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        extra = dict(extra or {})
        if self.may_gzip(ctype, len(body)):
            extra.setdefault("Vary", "Accept-Encoding")  # caches keep both versions apart
            if accepts_gzip(self.headers.get("Accept-Encoding")):
                body = gzipped if gzipped is not None else gzip.compress(body, GZIP_LEVEL)
                extra["Content-Encoding"] = "gzip"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if self.private():
            extra.setdefault("Cache-Control", "no-store")
        for k, v in extra.items():
            for one in (v if isinstance(v, list) else [v]):  # a list: the header several times (Set-Cookie)
                self.send_header(k, one)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def not_modified(self, extra, html=False):
        """304: the client's copy (same ETag or date) is still current. For a page, the security
        headers come along: a cache takes the headers of a 304 over the ones it stored, so a
        changed CSP (another tile host) reaches a page that is otherwise unchanged."""
        self.send_response(304)
        self._html = html
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()

    def unchanged(self, etag, modified):
        """The client's copy is current: If-None-Match lists our ETag, or, when it sends none,
        If-Modified-Since is no earlier than `modified`. Both matter: Chromium sends only
        If-Modified-Since for an answer that came over HTTP/1.0, which this server speaks."""
        if self.command not in ("GET", "HEAD"):
            return False
        inm = self.headers.get("If-None-Match")
        if inm is not None:
            return etag_matches(inm, etag)
        ims = self.headers.get("If-Modified-Since")
        return ims is not None and modified_since(ims, modified)

    def send_revalidated(self, body, ctype, cache="no-cache"):
        """A small generated file (config.js) with an ETag and a Last-Modified (when its content
        last changed), so a client that has it gets a 304."""
        body = body.encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()[:32]
        modified = CHANGE_CLOCK.since(urlparse(self.path).path, digest)
        extra = {"Cache-Control": cache, "ETag": f'"{digest}"', "Last-Modified": http_date(modified)}
        if self.unchanged(extra["ETag"], modified):
            return self.not_modified(extra)
        return self.send(200, body, ctype, extra)

    def error(self, e):
        self.send(e.status, {"error": e.code, **e.extra, "message": e.message})

    def client_ip(self):
        """The client's network for per-IP limits (see network_key). Forwarded addresses count only
        when the connection comes from a trusted proxy. Then ZASYA_CLIENT_IP_HEADER (e.g. X-Real-IP)
        names the client, if set and readable and not one of our listed proxies; otherwise the
        client is the right-most X-Forwarded-For address that isn't one of our proxies, because
        everything to the left of it the client can forge. Several lines of a header count as one
        list, in order (a client's own line comes first), so the right-most value is used."""
        global _warned_forwarded
        addr = parse_ip(self.client_address[0])
        if CLIENT_IP_HEADER and trusted_peer(addr):
            named = ",".join(self.headers.get_all(CLIENT_IP_HEADER) or []).split(",")[-1]
            named = parse_ip(named)
            if named is not None and not trusted_hop(named):
                return network_key(named)
        fwd = ",".join(self.headers.get_all("X-Forwarded-For") or [])
        if fwd and trusted_peer(addr):
            for hop in reversed(fwd.split(",")):
                hop = parse_ip(hop)
                if hop is None:
                    break
                addr = hop
                if not trusted_hop(hop):
                    break
        elif fwd and not _warned_forwarded:
            _warned_forwarded = True
            print(f"NOTE: ignoring X-Forwarded-For from {self.client_address[0]}. If Zasya runs behind a "
                  f"reverse proxy, set ZASYA_TRUSTED_PROXIES={self.client_address[0]} in server/config.env.",
                  file=sys.stderr, flush=True)
        return network_key(addr) if addr else self.client_address[0]

    def is_https(self):
        """The browser used HTTPS: only a trusted reverse proxy (which does the TLS) can say so."""
        if not trusted_peer(parse_ip(self.client_address[0])):
            return False
        return self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower() == "https"

    def address_string(self):
        """The address in the request log: behind a trusted proxy the client's network (client_ip),
        so that the log shows who sent a request, not the proxy; otherwise the connecting address."""
        try:
            if getattr(self, "headers", None) is not None and trusted_peer(parse_ip(self.client_address[0])):
                return self.client_ip()
        except Exception:  # a request too broken to have headers: never fail the log line over it
            pass
        return self.client_address[0]

    def read_json(self, limit=MAX_SMALL_BODY):
        return self.parse_json(self.body_length(limit))

    def body_length(self, limit):
        """The body's Content-Length, checked from the headers before any of the body is read: a
        number, at most `limit`, and the body JSON."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad_length", "Content-Length must be a number")
        if length < 0:
            raise ApiError(400, "bad_length", "Content-Length must not be negative")
        if length > limit:
            raise ApiError(413, "too_large", "Request body too large")
        # Only JSON bodies: a plain HTML form or a "simple" cross-site request can't send that
        # content type, so other websites can't make their visitors' browsers post here.
        if length and not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            raise ApiError(415, "bad_content_type", "The body must be JSON (Content-Type: application/json)")
        return length

    def parse_json(self, length):
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, RecursionError):  # bad JSON or UTF-8, or absurdly deep nesting
            raise ApiError(400, "bad_json", "Body must be JSON")
        if not isinstance(body, dict):
            raise ApiError(400, "bad_json", "Body must be a JSON object")
        return body

    # -- sessions
    def cookie_secure(self):
        """The session cookie is HTTPS-only: ZASYA_COOKIE_SECURE on / off, else (auto) when the
        browser came over HTTPS through a trusted proxy."""
        secure = config.switch("ZASYA_COOKIE_SECURE", None)  # on / off; anything else = auto
        return self.is_https() if secure is None else secure

    def cookie_name(self):
        """'__Host-zasya_session' when the cookie is Secure: browsers then accept that cookie only
        from this very host over HTTPS, with Path=/ and no Domain, so another subdomain or a
        plain-HTTP page can't plant a session of its own (cookie tossing). 'zasya_session' else."""
        return ("__Host-" + SESSION_COOKIE) if self.cookie_secure() else SESSION_COOKIE

    def session_cookies(self):
        """The values of the session cookie in this request. Normally 0 or 1: two or more mean
        someone planted a second one (e.g. with a more specific Path, which the browser sends
        first), so session_token() then trusts none of them."""
        return read_cookies(self.headers.get("Cookie"), self.cookie_name())

    def bearer_token(self):
        header = self.headers.get("Authorization", "")
        if header[:7].lower() == "bearer " and header[7:].strip():
            return header[7:].strip()
        return None

    def session_token(self):
        """(token, 'app') from 'Authorization: Bearer' (the app), else (token, 'web') from the
        session cookie (the website and the moderator page), else (None, None). A request carrying
        both is judged by the bearer token alone."""
        bearer = self.bearer_token()
        if bearer:
            return bearer, "app"
        cookies = self.session_cookies()
        return (cookies[0], "web") if len(cookies) == 1 and cookies[0] else (None, None)

    def check_csrf(self, session):
        """A cookie session must send its CSRF token with every POST: a cookie is attached by the
        browser whoever made the page that sends the request."""
        if session["session_kind"] == "web" and self.command == "POST":
            sent = self.headers.get("X-CSRF-Token", "").encode("utf-8")
            expected = (session["csrf_token"] or "").encode("utf-8")
            if not (sent and expected and hmac.compare_digest(sent, expected)):
                raise ApiError(403, "csrf_failed", "Missing or wrong X-CSRF-Token header. Reload the page.")

    def current_user(self, required=True):
        """The signed-in account (auth.load_session dict: user columns + session_id, session_kind,
        session_scope, csrf_token), or None. Cookie sessions are checked for their CSRF token on POST."""
        token, kind = self.session_token()
        session = None
        if token:
            with DB_LOCK, db() as conn:
                session = auth.load_session(conn, token, kind)
        if session is None:
            if required:
                raise ApiError(401, "auth_required", "Please sign in.")
            return None
        self.check_csrf(session)
        return session

    def optional_user(self):
        """The signed-in account for the personal part of a public answer ("liked", "mine",
        "my_fix"), or None. Never an error: a missing, expired or unknown token, or a cookie without
        a valid session, is simply anonymous."""
        try:
            return self.current_user(required=False)
        except ApiError:
            return None

    def require_moderator(self):
        """A moderator with a moderator-scope cookie session: signed in on the website (moderator
        page or public site) while the account had the role. The app's sign-in (a bearer token that
        lasts up to 90 days and needs no CSRF token) never gets moderator powers, even for a
        moderator's account, nor does a long 'user' session from before the account became a
        moderator: they stay with the short moderator session (2 h idle, 12 h)."""
        session = self.current_user()
        if session["role"] != "moderator" or session["banned"]:
            raise ApiError(403, "not_moderator", "This account is not a moderator.")
        if session["session_kind"] != "web":
            raise ApiError(403, "not_moderator", "Moderator actions work only on the moderator page "
                                                 "(admin.html), not with an app sign-in.")
        if session["session_scope"] != "moderator":
            raise ApiError(403, "not_moderator", "This sign-in has no moderator powers. Sign out and sign in "
                                                 "again on the moderator page (admin.html).")
        return session

    def session_cookie(self, token, max_age):
        """Set-Cookie for a website session (public site and moderator page): invisible to scripts
        (HttpOnly), never sent with requests from other sites (SameSite=Strict), HTTPS-only (and
        __Host-) on HTTPS. Max-Age is the session's absolute lifetime (12 h or 30 days)."""
        cookie = f"{self.cookie_name()}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max(0, int(max_age))}"
        return cookie + ("; Secure" if self.cookie_secure() else "")

    def auth_post(self, path, body):
        ip = self.client_ip()
        if path == "/api/auth/register":
            return self.send(201, register(body, ip))
        if path == "/api/auth/verify-email":
            return self.send(200, verify_email(body, ip))
        if path == "/api/auth/resend-verification":
            return self.send(200, email_request(body, ip, send_verification_again, VERIFY_PER_ADDRESS))
        if path == "/api/auth/password-reset/request":
            return self.send(200, email_request(body, ip, send_reset_link, RESET_PER_ADDRESS))
        if path == "/api/auth/password-reset/confirm":
            return self.send(200, confirm_password_reset(body, ip))
        if path == "/api/auth/login":
            kind = body.get("client")
            if kind not in ("web", "app"):
                raise ApiError(400, "bad_client", 'client must be "web" or "app"')
            user, token, csrf, expires = login(body, ip, kind)
            with db() as conn:
                user = account_json(conn, user)
            if kind == "app":
                return self.send(200, {"user": user, "token": token, "expires_at": auth.iso(expires)})
            old, old_kind = self.session_token()
            if old and old_kind == "web":  # the browser's previous session ends here
                with DB_LOCK, db() as conn:
                    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (auth.token_hash(old),))
            max_age = (expires - auth.utcnow()).total_seconds()
            return self.send(200, {"user": user, "csrf_token": csrf},
                             extra={"Set-Cookie": self.session_cookie(token, max_age)})
        if path == "/api/auth/logout":
            return self.logout()
        if path == "/api/auth/change-password":
            return self.send(200, change_password(self.current_user(), body, ip))
        if path == "/api/auth/delete-account":
            # Signed in, or (a banned account, which can't sign in) {identifier, password}. A
            # cookie without its CSRF token is refused either way (current_user raises).
            out = delete_account(self.current_user(required=False), body, ip)
            # The website's cookie goes with the account (not a duplicated one: see logout).
            cookie = len(self.session_cookies()) == 1
            return self.send(200, out, extra={"Set-Cookie": self.session_cookie("", 0)} if cookie else None)
        if path in ("/api/auth/google/redeem", "/api/auth/google/finish"):
            return self.google_post(path, body, ip)
        if path == "/api/auth/accept-terms":
            return self.send(200, accept_terms(self.current_user(), body))
        if path == "/api/auth/notices/seen":
            return self.send(200, notices_seen(self.current_user(), body))
        if path == "/api/auth/unblock-all":
            return self.send(200, unblock_all(self.current_user()))
        raise ApiError(404, "not_found", "Unknown endpoint")

    def logout(self):
        """POST /api/auth/logout: ends the session of the bearer token and the session of the
        cookie, whichever the request carries (both, if both), so a browser whose cookie is cleared
        is really signed out on the server too. A live cookie session needs its CSRF token, checked
        before anything is deleted. The cookie is cleared only when it was the only one (see
        session_cookies: clearing ours would leave a planted duplicate in charge)."""
        bearer, cookies = self.bearer_token(), self.session_cookies()
        cookie = cookies[0] if len(cookies) == 1 and cookies[0] else None
        with DB_LOCK, db() as conn:
            sessions = [auth.load_session(conn, bearer, "app") if bearer else None,
                        auth.load_session(conn, cookie, "web") if cookie else None]
            if sessions[1]:
                self.check_csrf(sessions[1])  # raises: rolled back, nothing deleted
            for session in sessions:
                if session:
                    auth.delete_session(conn, session["session_id"])
        return self.send(200, {"ok": True}, extra={"Set-Cookie": self.session_cookie("", 0)} if len(cookies) == 1 else None)

    # -- Google sign-in (see google_callback)
    def side_cookie_name(self, name):
        return ("__Host-" + name) if self.cookie_secure() else name

    def side_cookie(self, name, value, max_age, same_site):
        """A short-lived cookie of a Google sign-in on the website, made like the session cookie.
        The state cookie is SameSite=Lax: it must come along when Google sends the browser back."""
        cookie = (f"{self.side_cookie_name(name)}={value}; HttpOnly; SameSite={same_site}; Path=/; "
                  f"Max-Age={max(0, int(max_age))}")
        return cookie + ("; Secure" if self.cookie_secure() else "")

    def side_cookie_value(self, name):
        values = read_cookies(self.headers.get("Cookie"), self.side_cookie_name(name))
        return values[0] if len(values) == 1 else None

    def end_web_session(self, conn):
        """The browser's previous session ends when it signs in again (as at /api/auth/login)."""
        old = self.session_cookies()
        if len(old) == 1 and old[0]:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (auth.token_hash(old[0]),))

    def redirect(self, location, cookies=()):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def google_done(self, client, result, cookies=(), ticket=None):
        """Back to where the sign-in started: the map (/?google=<result>), or the app's link."""
        if client == "app":
            query = f"ticket={ticket}" if ticket else f"error={result}"
            return self.redirect(f"{APP_RETURN}?{query}", cookies)
        return self.redirect(f"/?google={result}", cookies)

    def google_start(self, params):
        """GET /api/auth/google/start?client=web, or ?client=app&challenge=<S256 of the app's verifier>."""
        client = (params.get("client") or [""])[0]
        challenge = (params.get("challenge") or [""])[0]
        if client not in ("web", "app"):
            raise ApiError(400, "bad_client", 'client must be "web" or "app"')
        if client == "app" and not CHALLENGE_RE.fullmatch(challenge):
            raise ApiError(400, "bad_challenge", "challenge must be the S256 PKCE challenge of the app's verifier")
        if not google_auth.enabled():
            return self.google_done(client, "off")
        try:
            url, state = google_start(client, challenge if client == "app" else None, self.client_ip())
        except ApiError as e:
            if e.code != "rate_limited":
                raise
            return self.google_done(client, "failed")
        cookies = ([self.side_cookie(GOOGLE_STATE_COOKIE, state, GOOGLE_FLOW_TTL.total_seconds(), "Lax")]
                   if client == "web" else [])
        return self.redirect(url, cookies)

    def google_callback(self, params):
        """GET /api/auth/google/callback: Google sends the browser back here."""
        flow = take_google_flow((params.get("state") or [""])[0])
        clear_state = [self.side_cookie(GOOGLE_STATE_COOKIE, "", 0, "Lax")]
        if flow is None:  # unknown, used or expired: a reload, or a link from somewhere else
            return self.google_done("web", "failed", clear_state)
        if flow["client"] == "web":
            state = self.side_cookie_value(GOOGLE_STATE_COOKIE)
            if not (auth.token_format_ok(state) and hmac.compare_digest(auth.token_hash(state), flow["state_hash"])):
                return self.google_done("web", "failed", clear_state)  # not the browser that started it
        result, user, ticket = google_callback(flow, params)
        if flow["client"] == "app":
            return self.google_done("app", result, ticket=ticket)
        cookies = clear_state
        if user is not None:
            with DB_LOCK, db() as conn:
                self.end_web_session(conn)
                _, token, _, expires = google_sign_in(conn, user["id"], "web")
            cookies.append(self.session_cookie(token, (expires - auth.utcnow()).total_seconds()))
        elif ticket is not None:
            cookies.append(self.side_cookie(GOOGLE_TICKET_COOKIE, ticket, GOOGLE_TICKET_TTL.total_seconds(),
                                            "Strict"))
        return self.google_done("web", result, cookies)

    def google_post(self, path, body, ip):
        """POST /api/auth/google/redeem and /finish. The app sends {client: "app", ticket, verifier};
        the website {client: "web"}, its ticket being in a cookie."""
        kind = body.get("client")
        if kind not in ("web", "app"):
            raise ApiError(400, "bad_client", 'client must be "web" or "app"')
        if kind == "app":
            ticket, verifier = body.get("ticket"), body.get("verifier")
        else:
            ticket, verifier = self.side_cookie_value(GOOGLE_TICKET_COOKIE), None
        if path.endswith("/redeem"):
            out = google_redeem(ticket, kind, verifier)
            if isinstance(out, dict):
                return self.send(200, out)
        else:
            out = google_finish(body, ticket, kind, verifier, ip)
        user, token, csrf, expires = out
        with db() as conn:
            user = account_json(conn, user)
        if kind == "app":
            return self.send(200, {"user": user, "token": token, "expires_at": auth.iso(expires)})
        with DB_LOCK, db() as conn:
            self.end_web_session(conn)
        cookies = [self.side_cookie(GOOGLE_TICKET_COOKIE, "", 0, "Strict"),
                   self.session_cookie(token, (expires - auth.utcnow()).total_seconds())]
        return self.send(200, {"user": user, "csrf_token": csrf}, extra={"Set-Cookie": cookies})

    def auth_me(self):
        """GET /api/auth/me: who is signed in; for a website session also its CSRF token (kept
        only in memory by the pages, so it is fetched again after a reload)."""
        try:
            session = self.current_user()
        except ApiError as e:  # a stale cookie is removed (not a duplicated one: see logout)
            stale = len(self.session_cookies()) == 1 and not self.bearer_token()
            return self.send(e.status, {"error": e.code, "message": e.message},
                             extra={"Set-Cookie": self.session_cookie("", 0)} if stale else None)
        with db() as conn:
            out = {"user": account_json(conn, session)}
        if session["session_kind"] == "web":
            out["csrf_token"] = session["csrf_token"]
        return self.send(200, out)

    # -- verbs
    def do_OPTIONS(self):
        # CORS preflight. The website and the admin page are served from this server (same
        # origin, no preflight) and the app is not a browser, so no other site is allowed to
        # send JSON or moderator requests here. No answer carries Access-Control-Allow-Origin
        # either, so other sites' scripts can't read anything from this server.
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self._answered = False
        url = urlparse(self.path)
        path, params = unquote(url.path), parse_qs(url.query)
        try:
            if path == "/api/issues":
                return self.issue_list(params)
            if path == "/api/issues.csv":
                user = self.blocker()
                with db() as conn:
                    rows = without_blocked(conn, query_issues(conn, params, user), user)
                stamp = datetime.now().strftime("%Y%m%d")
                # Links from ZASYA_PUBLIC_URL, never from the request's Host / X-Forwarded-Proto
                # headers, which anyone can set (and a cache in front could keep that file).
                return self.send(200, issues_csv(rows, public_url()), "text/csv; charset=utf-8",
                                 {"Content-Disposition": f'attachment; filename="zasya-issues-{stamp}.csv"',
                                  **({"Cache-Control": "private, no-store"} if user else {})})
            if path == "/api/issues/nearby":
                lat = parse_coord((params.get("lat") or [None])[0], "lat", -90, 90)
                lng = parse_coord((params.get("lng") or [None])[0], "lng", -180, 180)
                radius = min(parse_coord((params.get("radius") or ["50"])[0], "radius", 1, 1000), 1000)
                user = self.blocker()
                with db() as conn:
                    return self.send(200, {"issues": nearby(conn, lat, lng, radius, user)},
                                     extra={"Cache-Control": "private, no-store"} if user else None)
            m = ISSUE_RE.match(path)
            if m and not m.group(2):
                # only a well-formed device id personalises the answer (never an account's flag key)
                device = optional_device((params.get("device_id") or [None])[0])
                user = self.optional_user()
                with db() as conn:
                    out = issue_detail(conn, int(m.group(1)), device, user and user["id"])
                # "liked" belongs to whoever is signed in: no cache may hand this answer to others.
                return self.send(200, out, extra={"Cache-Control": "private, no-store"} if user else None)
            if path == "/healthz":
                return self.health()
            if path == "/api/meta":
                with db() as conn:
                    return self.send(200, meta(conn))
            if path == "/config.js":
                return self.send_revalidated(client_config_js(), "application/javascript; charset=utf-8")
            if path == "/api/auth/me":
                return self.auth_me()
            if path == "/api/auth/google/start":
                return self.google_start(params)
            if path == google_auth.CALLBACK_PATH:
                return self.google_callback(params)
            if path.startswith("/api/admin/"):
                return self.admin_get(path, params)
            if path.startswith("/uploads/"):
                name = path[len("/uploads/"):]
                column = "thumb" if name.endswith("_t.jpg") else "photo"
                with db() as conn:  # photos of hidden reports are not served, nor their thumbnails
                    visible = conn.execute(f"SELECT 1 FROM reports WHERE {column} = ? AND hidden = 0",
                                           (name,)).fetchone()
                    # a fix photo only once a moderator approved it, while its issue is Fixed and shown
                    visible = visible or conn.execute(
                        f"""SELECT 1 FROM fix_claims c JOIN issues i ON i.id = c.issue_id
                            WHERE c.{column} = ? AND c.status = 'approved' AND c.reviewed_by = 'moderator'
                              AND i.status = 'fixed' AND i.hidden = 0""", (name,)).fetchone()
                if not visible:
                    raise ApiError(404, "not_found", "Not found")
                # Short cache: a photo can be hidden later. After that the browser asks again and
                # gets a 304 (ETag) while it is still visible.
                return self.static(UPLOAD_DIR, name, cache="public, max-age=300")
            if path.startswith("/api/"):
                raise ApiError(404, "not_found", "Unknown endpoint")
            return self.static(WEB_DIR, path.lstrip("/") or "index.html", immutable_dirs=IMMUTABLE_DIRS)
        except ApiError as e:
            self.error(e)
        except (ConnectionError, socket.timeout):
            self.close_connection = True  # the client went away or stalled: nobody to answer
        except Exception:
            self.unexpected()

    def health(self):
        """GET /healthz, for a hosting platform's health check (Railway asks it before it sends traffic
        to a new deploy): 200 {"ok": true} when the database answers, else 503. One tiny query."""
        try:
            with db() as conn:
                conn.execute("SELECT 1").fetchone()
        except sqlite3.Error as e:
            print(f"WARNING: health check: the database did not answer: {e}", file=sys.stderr, flush=True)
            return self.send(503, {"ok": False}, extra={"Cache-Control": "no-store"})
        return self.send(200, {"ok": True}, extra={"Cache-Control": "no-store"})

    def blocker(self):
        """The signed-in account's id when it has blocked someone (its lists leave their reports
        out, see without_blocked), else None: the list is everyone's."""
        user = self.optional_user()
        if user is None:
            return None
        with db() as conn:
            return user["id"] if blocks_anyone(conn, user["id"]) else None

    def issue_list(self, params):
        """GET /api/issues. Everyone's list comes from LIST_CACHE, with an ETag (no-cache: always
        asked for again, 304 while unchanged); the list of someone who blocked an author is made
        for them alone and never cached."""
        user = self.blocker()
        if user is not None:
            with db() as conn:
                issues = without_blocked(conn, query_issues(conn, params, user), user)
            return self.send(200, {"issues": issues}, extra={"Cache-Control": "private, no-store"})
        body, gz, etag = LIST_CACHE.get(params, query_issues_now)
        extra = {"Cache-Control": "no-cache", "ETag": etag}
        if len(body) > GZIP_MIN:
            extra["Vary"] = "Accept-Encoding"
        if etag_matches(self.headers.get("If-None-Match"), etag):
            return self.not_modified(extra)
        return self.send(200, body, extra=extra, gzipped=gz)

    def do_POST(self):
        self._answered = False
        path = unquote(urlparse(self.path).path)
        try:
            try:
                if photo_upload(path):
                    return self.photo_post(path)
                return self.post(path, self.read_json())
            except auth.Busy:
                raise ApiError(503, "busy", "The server is busy. Please try again in a minute.")
        except ApiError as e:
            self.error(e)
        except (ConnectionError, socket.timeout):
            self.close_connection = True  # the client went away or stalled: nobody to answer
        except Exception:
            self.unexpected()

    def send_response(self, code, message=None):
        self._answered = True
        super().send_response(code, message)

    def unexpected(self):
        """A request that failed in a way no check expected (a bug): the traceback goes to the log
        and the client gets 500, instead of a connection closed without an answer. Nothing is sent
        when part of an answer already was (a second one would garble it)."""
        print(f"ERROR: {self.command} {urlparse(self.path).path} failed:", file=sys.stderr)
        traceback.print_exc()
        sys.stderr.flush()
        self.close_connection = True
        if not self._answered:
            try:
                self.send(500, {"error": "server_error", "message": "Something went wrong on the server. Please try again."})
            except OSError:
                pass

    def discard(self, length):
        """Read and drop a body that won't be used (a photo upload refused before its body was
        read), a chunk at a time, so no memory holds it. Closing a connection whose data wasn't
        read makes the system reset it, and the client could lose the answer (e.g. "sign in
        again") with it."""
        try:
            while length > 0:
                chunk = self.rfile.read(min(length, 65536))
                if not chunk:
                    break
                length -= len(chunk)
        except OSError:
            pass
        self.close_connection = True

    def photo_post(self, path):
        """POST /api/reports and /api/issues/{id}/fix, the only bodies allowed up to MAX_BODY. The
        account is checked before the body is read, and only UPLOAD_SLOTS bodies are read at once:
        anyone can send 12 MB to the server, and many such bodies at a time would otherwise fill
        its memory before a single check had run. (Cookie sessions: current_user checks the CSRF
        token too.) A photo sent with a website sign-in comes only from a phone's browser, with the
        phone's precise position (WEB_MAX_ACCURACY_M), as the website sends it; the app's are not
        affected."""
        length = self.body_length(MAX_BODY)
        try:
            user = self.current_user()
            account_may_post(user)
            web = user["session_kind"] == "web"
            if web and not phone_browser(self.headers.get("User-Agent"), self.headers.get("Sec-CH-UA-Mobile")):
                raise ApiError(403, "report_needs_phone", "From the website, reports can be sent only from a phone.")
            if not UPLOAD_SLOTS.acquire(timeout=PHOTO_WAIT):
                raise ApiError(503, "busy", "The server is busy. Please try again in a minute.")
        except Exception:
            self.discard(length)
            raise
        try:
            body = self.parse_json(length)
        finally:
            UPLOAD_SLOTS.release()
        if web:
            accuracy = clean_accuracy(body.get("accuracy"))
            if accuracy is None or accuracy > WEB_MAX_ACCURACY_M:
                raise ApiError(422, "location_imprecise",
                               f"From the website, the location must be accurate to {WEB_MAX_ACCURACY_M} m or better.")
        if path == "/api/reports":
            return self.send(201, submit_report(body, self.client_ip(), user))
        return self.send(201, submit_fix(int(ISSUE_RE.match(path).group(1)), body, self.client_ip(), user))

    def post(self, path, body):
        if path.startswith("/api/auth/"):
            return self.auth_post(path, body)
        if path.startswith("/api/admin/"):
            return self.admin_post(path, body)
        m = ISSUE_RE.match(path)
        if m and m.group(2) == "/like":  # likes need an account (cookie + X-CSRF-Token, or bearer)
            return self.send(200, like(self.current_user(), int(m.group(1)), body))
        if m and m.group(2) == "/fixed":  # the anonymous "it's fixed" votes of older app builds
            raise ApiError(410, "fix_needs_photo",
                           "Засагдсаныг мэдэгдэхэд одоо газар дээр нь авсан зураг хэрэгтэй. Засъя аппаа шинэчилнэ үү. / "
                           "Saying an issue is fixed now needs a photo taken at the place. Please update the Zasya app.")
        m = REPORT_DELETE_RE.match(path)
        if m:  # one's own report (cookie + X-CSRF-Token, or bearer)
            return self.send(200, delete_own_report(self.current_user(), int(m.group(1))))
        m = REPORT_BLOCK_RE.match(path)
        if m:  # blocking the report's author belongs to an account (cookie + X-CSRF-Token, or bearer)
            return self.send(200, block_author(self.current_user(), int(m.group(1)), body, self.client_ip()))
        # Photo and post reports stay anonymous: they use the app's device id (the session is not read).
        m = FLAG_RE.match(path)
        if m:
            device, reason = clean_device(body.get("device_id")), body.get("reason")
            if reason not in FLAG_REASONS:
                raise ApiError(400, "bad_reason", "reason must be one of: " + ", ".join(FLAG_REASONS))
            network = self.client_ip()
            if not FLAG_LIMIT.take(network):
                raise ApiError(429, "rate_limited", "Too many photo reports from this network. Try again later.")
            with DB_LOCK, db() as conn:
                return self.send(200, flag_report(conn, int(m.group(1)), device, reason))
        m = ISSUE_RE.match(path)
        if m and m.group(2) == "/flag":  # "Report post": shares the hourly budget of photo reports
            device, reason = clean_device(body.get("device_id")), body.get("reason")
            if reason not in ISSUE_FLAG_REASONS:
                raise ApiError(400, "bad_reason", "reason must be one of: " + ", ".join(ISSUE_FLAG_REASONS))
            if not FLAG_LIMIT.take(self.client_ip()):
                raise ApiError(429, "rate_limited", "Too many reports from this network. Try again later.")
            with DB_LOCK, db() as conn:
                return self.send(200, flag_issue(conn, int(m.group(1)), device, reason))
        raise ApiError(404, "not_found", "Unknown endpoint")

    def admin_get(self, path, params):
        """Moderator API: a signed-in account with the moderator role (see require_moderator)."""
        self.require_moderator()
        if path == "/api/admin/summary":
            with db() as conn:
                return self.send(200, admin_summary(conn))
        if path == "/api/admin/queue":
            kind = (params.get("kind") or ["flagged"])[0]
            raw = (params.get("before") or [""])[0]
            if raw and not (raw.isascii() and raw.isdigit() and len(raw) <= 12):
                raise ApiError(400, "bad_before", "before must be a report number")
            with db() as conn:
                items = admin_queue(conn, kind, int(raw) if raw else None)
            # All posts: a full page means there may be older ones
            return self.send(200, {"kind": kind, "items": items, "more": kind == "all" and len(items) == QUEUE_LIMIT})
        if path == "/api/admin/users":
            with db() as conn:
                return self.send(200, {"items": admin_users(conn, (params.get("q") or [""])[0])})
        m = ADMIN_REPORT_RE.match(path)
        if m and m.group(2) in ("photo", "thumb"):  # also when hidden; the thumbnail, or the photo
            with db() as conn:
                row = conn.execute("SELECT photo, thumb FROM reports WHERE id = ?", (int(m.group(1)),)).fetchone()
            if not row:
                raise ApiError(404, "not_found", "Report not found")
            name = row["thumb"] or row["photo"] if m.group(2) == "thumb" else row["photo"]
            return self.static(UPLOAD_DIR, name, cache="private, no-store")
        f = ADMIN_FIX_RE.match(path)
        if f and f.group(2) in ("photo", "thumb"):  # whatever its state; the thumbnail, or the photo
            with db() as conn:
                row = conn.execute("SELECT photo, thumb FROM fix_claims WHERE id = ?", (int(f.group(1)),)).fetchone()
            if not row or not row["photo"]:
                raise ApiError(404, "not_found", "Fix photo not found")
            name = row["thumb"] or row["photo"] if f.group(2) == "thumb" else row["photo"]
            return self.static(UPLOAD_DIR, name, cache="private, no-store")
        raise ApiError(404, "not_found", "Unknown endpoint")

    def admin_post(self, path, body):
        session = self.require_moderator()  # with a cookie session this also checks the CSRF token
        m, n, u = ADMIN_REPORT_RE.match(path), ADMIN_ISSUE_RE.match(path), ADMIN_USER_RE.match(path)
        f = ADMIN_FIX_RE.match(path)
        if u:
            with DB_LOCK, db() as conn:
                return self.send(200, admin_set_banned(conn, int(u.group(1)), u.group(2) == "ban", body))
        if f and f.group(2) not in ("photo", "thumb"):
            with DB_LOCK, db() as conn:
                result, files = admin_fix_action(conn, int(f.group(1)), f.group(2), body, session["id"])
            remove_files(*files)  # only after the decision has been committed
            return self.send(200, result)
        if not n and not (m and m.group(2) not in ("photo", "thumb")):
            raise ApiError(404, "not_found", "Unknown endpoint")
        with DB_LOCK, db() as conn:
            if n and n.group(2) == "delete":
                result, files = admin_delete_issue(conn, int(n.group(1)), body)
            elif n:
                result, files = admin_issue_action(conn, int(n.group(1)), n.group(2))
            else:
                result, files = admin_report_action(conn, int(m.group(1)), m.group(2), body)
        if (n and n.group(2) == "delete") or (m and m.group(2) == "delete"):
            checkpoint_soon()  # the zeroed pages into the database file, the WAL emptied
        for name in files:  # only after the delete has been committed
            remove_upload(name)
        return self.send(200, result)

    def static(self, base, rel, cache="no-cache", immutable_dirs=()):
        """A file under `base`. Every file gets an ETag (size + modification time) and a
        Last-Modified, so a client asking again with If-None-Match or If-Modified-Since gets 304
        instead of the file; `cache` = "no-cache" (the default, for the pages and their scripts and
        styles) means it always asks. A page's CSP depends on the settings (the tile host), so it
        is part of the page's validators: after a change the page is sent again. Files inside
        `immutable_dirs` of base are cached for a year without asking (IMMUTABLE). Text files are
        kept in memory, gzipped as well (STATIC_CACHE)."""
        base = os.path.normcase(os.path.abspath(base))
        full = os.path.normcase(os.path.abspath(os.path.join(base, rel)))
        if not full.startswith(base + os.sep) and full != base:
            raise ApiError(403, "forbidden", "Forbidden")
        if os.path.isdir(full):
            full = os.path.join(full, "index.html")
        if not os.path.isfile(full):
            raise ApiError(404, "not_found", "Not found")
        if any(full.startswith(os.path.join(base, d) + os.sep) for d in immutable_dirs):
            cache = IMMUTABLE
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        stat = os.stat(full)
        html = ctype.startswith("text/html")
        etag, modified = f"{stat.st_size:x}-{stat.st_mtime_ns:x}", int(stat.st_mtime)
        if html:
            policy = csp()
            etag += "-" + hashlib.sha256(policy.encode("utf-8")).hexdigest()[:8]
            modified = max(modified, CHANGE_CLOCK.since("csp", policy))
        extra = {"Cache-Control": cache, "ETag": f'W/"{etag}"', "Last-Modified": http_date(modified)}
        if self.may_gzip(ctype, stat.st_size):
            extra["Vary"] = "Accept-Encoding"
        if self.unchanged(extra["ETag"], modified):
            return self.not_modified(extra, html=html)
        if compressible(ctype):
            data, gz = STATIC_CACHE.get(full, stat)
        else:
            with open(full, "rb") as f:
                data, gz = f.read(), None
        self.send(200, data, ctype, extra, gzipped=gz)


def startup_report(port):
    """Print which photo protections are active, and why not when they are off."""
    prot = protections()
    ai_on, ai_why = prot["ai_check"]
    img_on, img_why = prot["imaging"]
    blur_on, detector_on, _ = prot["face_blur"]
    if not img_on:
        blur = "needs OpenCV; run server\\setup.ps1"
    elif detector_on:
        blur = "YuNet face detector" + (" + faces found by the AI check" if ai_on else "")
    elif ai_on:
        blur = f"only faces found by the AI check ({img_why})"
    else:
        blur = img_why
    close_on, close_why = prot["close_faces"]
    if ai_on:
        fix_why = "compares fix photos with earlier photos; auto-approve " + (
            "on (fixed, 90% sure, within 50 m; moderators confirm)" if ai_fix_auto() else "off: moderators decide")
    else:
        fix_why = "off: moderators review every fix photo"
    rows = [
        ("AI photo check", ai_on, ai_why),
        ("AI fix check", ai_on, fix_why),
        ("Selfie rule", close_on, close_why),
        ("Face blurring", blur_on, blur),
        ("Photo cleanup", img_on, "resized to max 1600 px, EXIF/GPS metadata removed" if img_on else img_why),
    ]
    print("Photo protections:")
    for name, on, why in rows:
        print(f"  {name:<15} {'on ' if on else 'OFF'}  {why}")
    account_report(port)
    hosting_report()
    proxies = ", ".join(map(str, TRUSTED_PROXIES))
    if ANY_PEER in TRUSTED_PROXIES:
        named = f"the {CLIENT_IP_HEADER} header names the client" if CLIENT_IP_HEADER else \
            "the right-most X-Forwarded-For address counts as the client's"
        print("NOTE: ZASYA_TRUSTED_PROXIES=* trusts whatever connects to this server as a reverse proxy: "
              f"{named}, X-Forwarded-Proto says whether it used HTTPS. Safe only when nothing can reach the "
              "server except the hosting platform's proxy (Railway, Fly, Render...); never when phones or "
              "browsers connect to it directly.")
    if TRUSTED_PROXIES and CLIENT_IP_HEADER:
        print(f"Client IPs taken from {CLIENT_IP_HEADER} (else X-Forwarded-For) set by {proxies}")
    elif TRUSTED_PROXIES:
        print(f"Client IPs taken from X-Forwarded-For set by {proxies}")
    elif CLIENT_IP_HEADER:
        print(f"WARNING: ZASYA_CLIENT_IP_HEADER={CLIENT_IP_HEADER} is ignored: it counts only for a proxy "
              "listed in ZASYA_TRUSTED_PROXIES.")
    if not ai_on:
        caught = "selfies and close-up photos of people are still refused" if close_on else \
            "selfies are not rejected either"
        print(f"NOTE: no AI check, so memes and other non-hazard photos are published ({caught}); "
              "community reports and the moderator page handle the rest. See README, 'Photo moderation'.")
    if not img_on:
        print("WARNING: photos are stored as uploaded, including any GPS/EXIF data, and faces are not blurred.")
    if config.get("ZASYA_FLAGS_TO_HIDE"):
        print("NOTE: ZASYA_FLAGS_TO_HIDE is no longer used: reported photos stay up until a moderator decides "
              "(moderator page, Flagged). Delete that line from server/config.env.")
    store_report()
    sys.stdout.flush()


def hosting_report():
    """Print the backups and the photo slots (what a small hosted server cares about)."""
    rows = [
        ("Backups", BACKUP_KEEP > 0,
         f"a daily copy of the database in {backup_dir()}, the newest {BACKUP_KEEP} kept" if BACKUP_KEEP > 0 else
         "off; ZASYA_BACKUP_KEEP=7 keeps a daily copy of the database for a week"),
        ("Photo slots", True, f"{PHOTO_SLOT_COUNT} photo{'s' if PHOTO_SLOT_COUNT > 1 else ''} decoded at once "
                              "(ZASYA_PHOTO_SLOTS)"),
    ]
    volume = None
    if config.get("ZASYA_REQUIRE_VOLUME"):  # in the container (Dockerfile): is the data on a volume?
        volume = is_mount_point(DATA_DIR)
        rows.insert(0, ("Volume", volume, f"{DATA_DIR} is a mounted volume (kept across deploys)" if volume else
                        f"{DATA_DIR} is not a volume (ZASYA_REQUIRE_VOLUME=0)"))
    print("Data:")
    for name, on, why in rows:
        print(f"  {name:<15} {'on ' if on else 'OFF'}  {why}")
    if volume is False:
        print(f"WARNING: {DATA_DIR} is not on a volume: accounts, reports and photos are lost when the container "
              "is replaced (every deploy). Only for a throwaway test.")


def store_report():
    """Print what the public pages and the app show besides issues: the contact address, the
    company and the map tiles (all matter for the App Store: support contact, the seller, and a
    tile provider that allows an app's traffic), and where the website sends people to get the app."""
    tile_url, _, source, problem = tile_settings()
    email = contact_email()
    firm = company()
    missing = [k for k, v in COMPANY_FIELDS.items() if not firm[v] and k not in COMPANY_OPTIONAL]
    unread = company_problem()
    rows = [
        ("Contact email", bool(email), email or "not set: the privacy and terms pages show a placeholder "
                                                "(set ZASYA_CONTACT_EMAIL)"),
        ("Company", not missing, firm["name_en"] or firm["name_mn"] if not missing else
         f"{unread}: the privacy, terms and support pages show 'not filled in yet'" if unread else
         f"company.txt is missing {', '.join(missing)}: the privacy, terms and support pages show "
         "'not filled in yet'"),
        ("Map tiles", True, tile_url if config.get("ZASYA_TILE_URL") and not problem else
         f"{tile_url} (OpenStreetMap; light use only)"),
    ]
    links = app_links()
    stores = [name for key, name in (("ios", "App Store"), ("android", "Google Play")) if links[key]]
    rows.append(("App links", bool(stores), ", ".join(stores) + " (the website's window for computers and tablets)" if stores
                 else "not set: the website's window for computers and tablets says the app is coming soon "
                      "(set ZASYA_APP_STORE_URL once the app is published)"))
    print("Public pages and app:")
    for name, on, why in rows:
        print(f"  {name:<15} {'on ' if on else 'OFF'}  {why}")
    if problem:
        print(f"WARNING: {problem}.")
    for key, setting in (("ios", "ZASYA_APP_STORE_URL"), ("android", "ZASYA_PLAY_STORE_URL")):
        if config.get(setting) and not links[key]:
            print(f"WARNING: {setting}={config.get(setting)!r} is not an https:// address, so the website doesn't "
                  "link to it.")
    if config.get("ZASYA_CONTACT_EMAIL") and not email:
        print(f"WARNING: ZASYA_CONTACT_EMAIL={config.get('ZASYA_CONTACT_EMAIL')!r} is not an email address.")
    elif not email and public_url().startswith("https://"):
        # Live (an https address): App Review wants a contact, and the pages would show a placeholder.
        print("WARNING: ZASYA_CONTACT_EMAIL is not set, so the privacy and terms pages and the app show no "
              "contact address; App Review requires one (README, App Store).")
    if missing and public_url().startswith("https://"):
        print("WARNING: company.txt is not filled in, so the privacy, terms and support pages don't name the "
              "company that runs Zasya; App Review requires it (README, App Store).")
    if source == "https://*.tile.openstreetmap.org":
        print("NOTE: map tiles come from openstreetmap.org, whose tile policy doesn't allow heavy use such as a "
              "published app. Set ZASYA_TILE_URL to a tile provider before going live (README, Map tiles).")


def account_report(port):
    """Print how accounts are set up: email, the address in email links, moderators."""
    email_on, email_why = mailer.status()
    url = config.get("ZASYA_PUBLIC_URL").rstrip("/")
    url_ok = bool(PUBLIC_URL_RE.fullmatch(url))
    with db() as conn:
        moderators = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'moderator' AND banned = 0").fetchone()[0]
    if moderators:
        site = url if url_ok else f"http://localhost:{port}"
        admin = f"{site}/admin.html ({moderators} moderator account{'s' if moderators > 1 else ''})"
    else:
        admin = f"no moderator account yet: create one with  {START_COMMAND} --create-moderator"
    rows = [
        ("Email", email_on, email_why),
        ("Public URL", url_ok, f"{url} (the address in email links)" if url_ok else
         f"not set: email links point to {public_url()}"),
        ("Moderator page", moderators > 0, admin),
    ]
    print("Accounts:")
    for name, on, why in rows:
        print(f"  {name:<15} {'on ' if on else 'OFF'}  {why}")
    smtp_problem = mailer.problem()
    if smtp_problem:
        print(f"WARNING: {smtp_problem}. No confirmation or password-reset email can be sent until the email "
              "settings (ZASYA_SMTP_* or ZASYA_RESEND_*) are fixed (see README, Email).")
    if not url_ok:
        print("WARNING: set ZASYA_PUBLIC_URL in server/config.env to the address phones and browsers use to reach "
              "this server (e.g. http://192.168.1.20:8000 or https://zasya.mn); links in confirmation and "
              "password-reset emails use it.")
    if config.get("ZASYA_ADMIN_TOKEN"):
        print("NOTE: ZASYA_ADMIN_TOKEN is no longer used: moderators sign in with their own accounts "
              f"({START_COMMAND} --create-moderator). Delete that line from server/config.env.")


# ---------------------------------------------------------------- command line

PASSWORD_RULE_TEXT = {
    "length": "8-128 characters", "letter": "a letter", "number": "a number",
}


def cli_create_moderator():
    """--create-moderator: asks for a username, an email and the password (twice, not shown)
    and creates a moderator whose email counts as confirmed. Returns the exit code."""
    return cli_create_account("moderator")


def cli_create_reviewer():
    """--create-reviewer: the same questions; creates App Review's account: an ordinary account
    (no moderator powers) with a confirmed email that may also report from outside Mongolia
    (submit_report). Returns the exit code."""
    return cli_create_account("reviewer")


def cli_create_account(kind):
    """kind: 'moderator' or 'reviewer'."""
    print(f"Create a {kind} account in {DB_PATH} (Ctrl+C cancels).")
    try:
        while True:
            username = auth.clean_username(input("Username: "))
            if username is None:
                print("  3-30 characters: a letter or number first, then letters, numbers, . _ -")
                continue
            with db() as conn:
                if auth.find_by_username(conn, username):
                    print("  This username is taken.")
                    continue
            break
        while True:
            email = auth.clean_email(input("Email: "))
            if email is None:
                print("  That is not an email address.")
                continue
            with db() as conn:
                if auth.find_by_email(conn, email):
                    print(f"  An account with this email exists. To make it a {kind}, use --make-{kind} USERNAME.")
                    continue
            break
        while True:
            password = getpass.getpass("Password (not shown): ")
            failed = auth.password_problems(password)
            if failed:
                print("  The password needs: " + "; ".join(PASSWORD_RULE_TEXT[f] for f in failed))
                continue
            if getpass.getpass("Repeat the password: ") != password:
                print("  The passwords don't match.")
                continue
            break
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled; nothing was created.")
        return 1
    password_hash = auth.hash_password(password)
    with DB_LOCK, db() as conn:
        try:
            auth.create_user(conn, username, email, password_hash, verified=True,
                             role="moderator" if kind == "moderator" else "user", reviewer=kind == "reviewer")
        except sqlite3.IntegrityError:
            print("The username or email was taken in the meantime; nothing was created.")
            return 1
    if kind == "moderator":
        print(f"Moderator {username} created. Sign in at {public_url()}/admin.html")
    else:
        print(f"Reviewer {username} created (email confirmed). Put this username and the password in the "
              f"App Review notes; its reports from outside Mongolia are demo issues, deleted after "
              f"{REVIEWER_REPORT_DAYS} days. Remove it after the review with --remove-reviewer {username}.")
    return 0


def cli_find(conn, username):
    user = auth.find_by_username(conn, username)
    if user is None:
        print(f"No account with the username {username!r}.")
    return user


def cli_make_moderator(username):
    with DB_LOCK, db() as conn:
        user = cli_find(conn, username)
        if user is None:
            return 1
        if user["banned"]:
            print(f"{user['username']} is banned. Unban the account on the moderator page first.")
            return 1
        if user["is_reviewer"]:
            print(f"{user['username']} is App Review's reviewer account. Remove that first: "
                  f"--remove-reviewer {user['username']}")
            return 1
        conn.execute("UPDATE users SET role = 'moderator', updated_at = ? WHERE id = ?", (now_iso(), user["id"]))
        # Sessions from before (the website's last 30 days) must not carry the role: moderator powers
        # come only with a new, short moderator sign-in.
        auth.revoke_sessions(conn, user["id"])
    print(f"{user['username']} is now a moderator. The account was signed out everywhere; "
          f"sign in again at {public_url()}/admin.html")
    if not user["email_verified"]:
        print("Note: this account has not confirmed its email address.")
    return 0


def cli_remove_moderator(username):
    with DB_LOCK, db() as conn:
        user = cli_find(conn, username)
        if user is None:
            return 1
        if user["role"] != "moderator":
            print(f"{user['username']} is not a moderator.")
            return 0
        conn.execute("UPDATE users SET role = 'user', updated_at = ? WHERE id = ?", (now_iso(), user["id"]))
        auth.revoke_sessions(conn, user["id"])  # a moderator page left open stops working now
    print(f"{user['username']} is no longer a moderator and has been signed out everywhere.")
    return 0


def cli_make_reviewer(username):
    """--make-reviewer NAME: an existing ordinary account becomes App Review's account."""
    with DB_LOCK, db() as conn:
        user = cli_find(conn, username)
        if user is None:
            return 1
        if user["role"] == "moderator":
            print(f"{user['username']} is a moderator. A reviewer account must be an ordinary account.")
            return 1
        if user["banned"]:
            print(f"{user['username']} is banned. Unban the account on the moderator page first.")
            return 1
        conn.execute("UPDATE users SET is_reviewer = 1, updated_at = ? WHERE id = ?", (now_iso(), user["id"]))
    print(f"{user['username']} is now a reviewer account: it may also report from outside Mongolia "
          f"(demo issues, deleted after {REVIEWER_REPORT_DAYS} days).")
    if not user["email_verified"]:
        print("Note: this account has not confirmed its email address, so it can't report yet.")
    return 0


def cli_remove_reviewer(username):
    with DB_LOCK, db() as conn:
        user = cli_find(conn, username)
        if user is None:
            return 1
        if not user["is_reviewer"]:
            print(f"{user['username']} is not a reviewer account.")
            return 0
        conn.execute("UPDATE users SET is_reviewer = 0, updated_at = ? WHERE id = ?", (now_iso(), user["id"]))
    print(f"{user['username']} is no longer a reviewer account (its demo issues are still deleted on time).")
    return 0


def cli_list_moderators():
    with db() as conn:
        rows = conn.execute("SELECT * FROM users WHERE role = 'moderator' ORDER BY id").fetchall()
    if not rows:
        print(f"No moderator accounts yet. Create one with:  {START_COMMAND} --create-moderator")
        return 0
    print(f"{'username':<31} {'email':<40} last sign-in")
    for r in rows:
        flags = (" (banned)" if r["banned"] else "") + ("" if r["email_verified"] else " (email not confirmed)")
        print(f"{r['username']:<31} {r['email']:<40} {r['last_login_at'] or 'never'}{flags}")
    return 0


def is_mount_point(path, mountinfo="/proc/self/mountinfo"):
    """True when `path` is where a file system (a hosting platform's volume, a Docker volume) is
    mounted: Railway's RAILWAY_VOLUME_MOUNT_PATH names it, os.path.ismount sees it, or it is a mount
    point in the kernel's mount table (bind mounts on the same device included)."""
    norm = lambda p: os.path.normcase(os.path.abspath(p))  # noqa: E731
    path = norm(path)
    same = lambda other: norm(other) == path  # noqa: E731
    railway = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if railway and same(railway):
        return True
    if os.path.ismount(path):
        return True
    try:
        with open(mountinfo, encoding="utf-8", errors="replace") as f:
            for line in f:
                fields = line.split()
                # field 5 is the mount point, with spaces etc. written as octal escapes (\040)
                if len(fields) > 4 and same(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])):
                    return True
    except OSError:  # not Linux
        pass
    return False


def volume_problem():
    """With ZASYA_REQUIRE_VOLUME=1 (set by the Dockerfile): why the data folder isn't on a volume, or
    None when it is (or when not required). Without a volume the database, the photos and the daily
    copies would live in the container itself and vanish at the next deploy, while everything seemed
    to work."""
    if not config.switch("ZASYA_REQUIRE_VOLUME", False) or is_mount_point(DATA_DIR):
        return None
    railway = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if railway:
        return (f"the volume is mounted at {railway}, but Zasya keeps its data in {DATA_DIR}: change the volume's "
                f"mount path to {DATA_DIR}")
    return (f"{DATA_DIR} is not a volume, so the database and photos would be lost at the next deploy. Attach a "
            f"volume mounted at {DATA_DIR} (docs/DEPLOY-RAILWAY.md, step 5; docker run: -v zasya-data:{DATA_DIR}), "
            "or set ZASYA_REQUIRE_VOLUME=0 for a throwaway test")


def run_as(name):
    """ZASYA_RUN_AS (set by the Dockerfile): when started as root, give the data folder to user
    `name` and go on as that user, before any request or command touches the data. A hosting
    platform's volume is mounted owned by root (Railway's is), so a container that started as the
    unprivileged user couldn't write to it; with this, only the first moment runs as root. Files
    made by root (e.g. a shell on the server) get the user's ownership again at the next start. Does
    nothing when not root (or on Windows). Returns True when it switched user."""
    if not name or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return False
    import pwd
    try:
        user = pwd.getpwnam(name)
    except KeyError:
        sys.exit(f"ZASYA_RUN_AS={name!r}: there is no such user")
    uid, gid = user.pw_uid, user.pw_gid
    os.makedirs(DATA_DIR, exist_ok=True)
    for folder, _, files in os.walk(DATA_DIR):
        for path in [folder] + [os.path.join(folder, f) for f in files]:
            st = os.lstat(path)
            if (st.st_uid, st.st_gid) != (uid, gid):
                os.lchown(path, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    os.environ["HOME"] = user.pw_dir
    return True


def stop_on_sigterm():
    """SIGTERM (a platform stopping the container for a new deploy, `docker stop`) ends the server
    as Ctrl+C does. Python running as a container's first process would otherwise ignore it and be
    killed seconds later instead."""
    def stop(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)


# The command that starts the server, in hints printed by the server. Elsewhere than Windows with
# the full path (python /app/server/server.py in the container), so the hint works from any folder,
# e.g. in a `railway ssh` shell.
START_COMMAND = "start-server.cmd" if os.name == "nt" else f"python {shlex.quote(os.path.abspath(__file__))}"


class Server(ThreadingHTTPServer):
    if os.name == "nt":
        # Python's HTTP servers set SO_REUSEADDR, which on Windows lets a second server take a
        # port another one is still listening on: an old and a new version would silently share
        # the traffic. Bind exclusively instead, so a second start fails with "in use".
        allow_reuse_address = False

        def server_bind(self):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()


def safe_output():
    """Never crash on a character the output can't show. Written to a pipe or a file, Windows
    Python uses the ANSI code page (cp1252), which has no Cyrillic: a username like 'Өлзий' in
    --list-moderators, or a Cyrillic folder name in the startup log, would end the program with a
    traceback. Such characters are written as \\u04e8 instead."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure:
        reconfigure(errors="backslashreplace")


def main():
    ap = argparse.ArgumentParser(description="Zasya server")
    ap.add_argument("--host", default="0.0.0.0", help="bind address (0.0.0.0 = reachable from phones on your Wi-Fi)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    ap.add_argument("--seed-demo", action="store_true", help="add demo issues if the database is empty")
    ap.add_argument("--reset", action="store_true", help="delete ALL data (database and photos) first")
    ap.add_argument("--create-moderator", action="store_true",
                    help="create a moderator account (asks for the details and password), then exit")
    ap.add_argument("--make-moderator", metavar="USERNAME", help="give an existing account the moderator role, then exit")
    ap.add_argument("--remove-moderator", metavar="USERNAME", help="take the moderator role away, then exit")
    ap.add_argument("--list-moderators", action="store_true", help="list the moderator accounts, then exit")
    ap.add_argument("--create-reviewer", action="store_true",
                    help="create the App Store reviewer account (asks for the details and password), then exit")
    ap.add_argument("--make-reviewer", metavar="USERNAME", help="make an existing account the reviewer account, then exit")
    ap.add_argument("--remove-reviewer", metavar="USERNAME", help="make a reviewer account ordinary again, then exit")
    ap.add_argument("--backup", metavar="DIR",
                    help="copy the database into DIR (a consistent copy, also while the server runs), then exit")
    ap.add_argument("--restore", metavar="FILE",
                    help="replace the database with a copy made by --backup or the daily backups (the current one "
                         "is saved first), then exit; restart the server afterwards")
    args = ap.parse_args()
    global SERVER_PORT
    SERVER_PORT = args.port
    safe_output()
    problem = volume_problem()  # in the container: never keep data where the next deploy deletes it
    if problem:
        sys.exit(f"ERROR: {problem}.")
    run_as(config.get("ZASYA_RUN_AS"))  # in the container: off root before anything touches the data

    if args.backup:  # reads the database only; works while the server runs
        sys.exit(cli_backup(args.backup))
    if args.restore:
        sys.exit(cli_restore(args.restore))

    # Account commands work while a server is running: they don't take the port.
    commands = (args.create_moderator, args.make_moderator, args.remove_moderator, args.list_moderators,
                args.create_reviewer, args.make_reviewer, args.remove_reviewer)
    if any(commands):
        init_db()
        if args.create_moderator:
            sys.exit(cli_create_moderator())
        if args.make_moderator:
            sys.exit(cli_make_moderator(args.make_moderator))
        if args.remove_moderator:
            sys.exit(cli_remove_moderator(args.remove_moderator))
        if args.create_reviewer:
            sys.exit(cli_create_reviewer())
        if args.make_reviewer:
            sys.exit(cli_make_reviewer(args.make_reviewer))
        if args.remove_reviewer:
            sys.exit(cli_remove_reviewer(args.remove_reviewer))
        sys.exit(cli_list_moderators())

    # Take the port first, so a second copy stops before it touches the data of a running one.
    try:
        httpd = Server((args.host, args.port), Handler)
    except OSError as e:
        sys.exit(f"Can't listen on port {args.port}: {e.strerror or e}. Is Zasya already running? "
                 f"Stop it first (Ctrl+C in its window), or start this one with --port <another port>.")
    if args.reset and os.path.isdir(DATA_DIR):
        import shutil
        shutil.rmtree(DATA_DIR)
    init_db()
    sweep_uploads()
    if args.seed_demo:
        import seed
        seed.run(DB_PATH)

    print(f"Zasya running on http://localhost:{args.port}  (data: {DATA_DIR})")
    startup_report(args.port)
    backfill_thumbnails_in_background()  # photos from before thumbnails (and the demo seed's)
    backups_in_background()  # with ZASYA_BACKUP_KEEP: today's copy now if missing, then daily
    stop_on_sigterm()
    # One idle connection stays open while the server runs. Otherwise every request, being the last
    # connection to close, would have SQLite fold the -wal file into the database and delete it and
    # the -shm file, to make them again for the next request: about 3 ms per request on Windows.
    keeper = connect(DB_PATH)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("Stopping...", flush=True)
        _backups_stop.set()
        wait_background(10)  # let emails that are being sent go out
    finally:
        keeper.close()


if __name__ == "__main__":
    main()
