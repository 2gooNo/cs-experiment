"""User accounts: the input rules, password hashing, sessions, one-time email links and the
login lockout. Standard library only; server.py does the HTTP side and holds DB_LOCK.

The username / email / password rules are the same in the website (web/auth-rules.js) and the
app (mobile/src): if you change one, change all three (tests/test_rules_parity.py compares
them character by character). The server always checks again.

Nothing here logs or returns a password, a password hash or a token's stored hash. Tokens are
random (secrets.token_urlsafe) and the database keeps only their SHA-256, so a copy of the
database can't be used to sign in or to open an email link.
"""

import base64
import hashlib
import hmac
import re
import secrets
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------- input rules

USERNAME_MIN, USERNAME_MAX = 3, 30
EMAIL_MAX = 254
PASSWORD_MIN, PASSWORD_MAX = 8, 128
PASSWORD_RULES = ("length", "letter", "number")  # order of the "failed" list
IDENTIFIER_MAX = 320        # longer "username or email" can't match an account

# Whitespace as JavaScript's \s and trim() see it (tab, line breaks, the Zs spaces, U+FEFF), so
# that the server and the clients agree on every character. Python's own strip(), isspace() and
# \s differ: they also take U+001C-U+001F and U+0085, and not U+FEFF.
JS_SPACE = ("\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
            "\u2028\u2029\u202f\u205f\u3000\ufeff")
# An email's part before the @ is a "dot-atom": letters, numbers and these characters, in runs
# separated by single dots. No quotes, spaces, commas, <>, () or other specials: mail software
# reads 'a,b@x.mn' or 'x<y>z@x.mn' as a list of other recipients than the address stored.
EMAIL_SPECIALS = "!#$%&'*+/=?^_`{|}~-"
EMAIL_RE = re.compile(r"([^@.]+(?:\.[^@.]+)*)@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")
EMAIL_LOCAL_MAX = 64
# Letters (Lo) that show as nothing: the Hangul fillers. Refused in usernames and emails.
BLANK_LETTERS = "\u115f\u1160\u3164\uffa0"
# Blocks whose letters look alike (Latin a / Cyrillic \u0430 / Greek \u03b1, o / \u043e / \u03bf, p / \u0440 / \u03c1...). A
# username takes its letters from at most one of them, so '\u0430dmin' (Cyrillic \u0430) can't pass for
# 'admin'. Plain code point ranges, identical in the clients, checked after NFKC (which already
# turns full-width and mathematical letters into ordinary ones).
LOOKALIKE_BLOCKS = (
    ("latin", ((0x41, 0x5A), (0x61, 0x7A), (0xAA, 0xAA), (0xBA, 0xBA), (0xC0, 0x2AF), (0x1D00, 0x1DBF),
               (0x1E00, 0x1EFF), (0x2C60, 0x2C7F), (0xA720, 0xA7FF), (0xAB30, 0xAB6F), (0xFF21, 0xFF3A),
               (0xFF41, 0xFF5A), (0x10780, 0x107BF), (0x1DF00, 0x1DFFF))),
    ("greek", ((0x370, 0x3FF), (0x1F00, 0x1FFF))),
    ("cyrillic", ((0x400, 0x52F), (0x1C80, 0x1C8F), (0x2DE0, 0x2DFF), (0xA640, 0xA69F), (0x1E030, 0x1E08F))),
)


def trim(text):
    """JavaScript's String.prototype.trim()."""
    return text.strip(JS_SPACE)


def _plain(text):
    """No control characters and no lone surrogates (JSON allows "\\ud800"; SQLite can't store it)."""
    return not any(unicodedata.category(c) in ("Cc", "Cs") for c in text)


def _letter_or_number(c):
    return unicodedata.category(c)[0] in "LN"  # JS: [\p{L}\p{N}]


def _visible_letter_or_number(c):
    """A letter or number that shows as something: for usernames and emails (not passwords)."""
    return _letter_or_number(c) and c not in BLANK_LETTERS


def lookalike_block(c):
    """'latin', 'greek', 'cyrillic' or None: which LOOKALIKE_BLOCKS range the character is in."""
    cp = ord(c)
    for name, ranges in LOOKALIKE_BLOCKS:
        if any(lo <= cp <= hi for lo, hi in ranges):
            return name
    return None


def clean_username(raw):
    """The username as stored (NFKC-normalised, trimmed), or None if it breaks the rules:
    3-30 characters, a letter or number first, then letters, numbers, '.', '_' or '-'; no
    invisible letters, and no mixing of Latin, Greek and Cyrillic letters."""
    if not isinstance(raw, str):
        return None
    name = trim(unicodedata.normalize("NFKC", raw))
    if not USERNAME_MIN <= len(name) <= USERNAME_MAX or not _visible_letter_or_number(name[0]):
        return None
    if not all(_visible_letter_or_number(c) or c in "._-" for c in name[1:]):
        return None
    if len({lookalike_block(c) for c in name} - {None}) > 1:
        return None
    return name


def username_key(name):
    """What makes two usernames the same: 'Бат' and 'бат' can't both exist."""
    return trim(unicodedata.normalize("NFKC", name)).casefold()


def clean_email(raw):
    """The trimmed address, or None if it doesn't look like one: <= 254 characters, a dot-atom
    of letters, numbers and EMAIL_SPECIALS (<= 64 characters) before the @, a domain after it."""
    if not isinstance(raw, str):
        return None
    email = trim(raw)
    m = EMAIL_RE.fullmatch(email) if len(email) <= EMAIL_MAX and _plain(email) else None
    if m is None or len(m.group(1)) > EMAIL_LOCAL_MAX:
        return None
    if not all(c == "." or _visible_letter_or_number(c) or c in EMAIL_SPECIALS for c in m.group(1)):
        return None
    return email


def email_key(email):
    return trim(email).lower()


def password_problems(password):
    """The rules a new password breaks, as codes the apps translate (PASSWORD_RULES order).
    [] = fine: 8-128 characters with at least one letter (any alphabet, JS \\p{L}) and one
    digit (JS \\p{Nd}). Anything else (spaces, symbols) is allowed but not needed."""
    if not isinstance(password, str):
        return list(PASSWORD_RULES)
    failed = []
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        failed.append("length")
    categories = {unicodedata.category(c) for c in password[:1024]}  # a 12 MB "password" fails its length
    if not any(cat[0] == "L" for cat in categories):
        failed.append("letter")
    if "Nd" not in categories:
        failed.append("number")
    return failed


# ---------------------------------------------------------------- password hashing

PBKDF2_ITERATIONS = 600_000         # OWASP 2023 figure for PBKDF2-HMAC-SHA256; ~0.2-0.5 s per hash
MAX_ITERATIONS = 10_000_000         # a damaged hash can't make one login take minutes
SALT_BYTES, KEY_BYTES = 16, 32
HASH_ALGORITHM = "pbkdf2_sha256"
HASH_SLOTS = threading.BoundedSemaphore(4)  # hashes computed at once: a login flood can't take every CPU
HASH_WAIT = 30                      # seconds a login waits for a slot before "busy"


class Busy(Exception):
    """All hashing slots stayed taken for HASH_WAIT seconds (server.py answers 503 busy)."""


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _derive(password, salt, iterations):
    if not HASH_SLOTS.acquire(timeout=HASH_WAIT):
        raise Busy()
    try:
        # surrogatepass: a lone surrogate from JSON must not crash the login (it just won't match)
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8", "surrogatepass"), salt, iterations, KEY_BYTES)
    finally:
        HASH_SLOTS.release()


def hash_password(password, iterations=None):
    """'pbkdf2_sha256$<iterations>$<base64 salt>$<base64 key>' with a fresh 16-byte salt."""
    iterations = iterations or PBKDF2_ITERATIONS
    salt = secrets.token_bytes(SALT_BYTES)
    return "$".join((HASH_ALGORITHM, str(iterations), _b64(salt), _b64(_derive(password, salt, iterations))))


def _parse_hash(stored):
    try:
        algorithm, iterations, salt, key = stored.split("$")
        iterations = int(iterations)
        if algorithm != HASH_ALGORITHM or not 1 <= iterations <= MAX_ITERATIONS:
            return None
        return iterations, base64.b64decode(salt, validate=True), base64.b64decode(key, validate=True)
    except (AttributeError, ValueError):  # binascii.Error is a ValueError
        return None


def verify_password(password, stored):
    """Constant-time comparison of the derived key. A damaged hash never matches."""
    parsed = _parse_hash(stored)
    if parsed is None or not isinstance(password, str):
        return dummy_verify(password)
    iterations, salt, key = parsed
    return hmac.compare_digest(_derive(password, salt, iterations), key)


_DUMMY_SALT, _DUMMY_KEY = secrets.token_bytes(SALT_BYTES), secrets.token_bytes(KEY_BYTES)


def dummy_verify(password):
    """Do the work of checking a password against nothing, so that a login for a name without
    an account takes as long as one with a wrong password. Always False."""
    text = password if isinstance(password, str) else ""
    hmac.compare_digest(_derive(text, _DUMMY_SALT, PBKDF2_ITERATIONS), _DUMMY_KEY)
    return False


def needs_rehash(stored):
    """True when the hash is older than the current settings (fewer iterations): the server
    then re-hashes the password at the next successful login."""
    parsed = _parse_hash(stored)
    return parsed is None or parsed[0] < PBKDF2_ITERATIONS


# ---------------------------------------------------------------- time and tokens

def utcnow():
    """The clock for sessions, links and the lockout (tests replace it)."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,128}")


def new_token():
    return secrets.token_urlsafe(32)  # 256 random bits


def token_hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def token_format_ok(token):
    return isinstance(token, str) and TOKEN_RE.fullmatch(token) is not None


# ---------------------------------------------------------------- users

def user_json(row):
    """The account as the apps see it (never the password hash). terms_accepted: it agreed to the
    terms of use and the privacy policy (at sign-up, or later for accounts from before them);
    without that it can't report or like."""
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "email_verified": bool(row["email_verified"]),
        "role": row["role"],
        "banned": bool(row["banned"]),
        "created_at": row["created_at"],
        "terms_accepted": bool(row["terms_accepted_at"]),
        "has_password": has_password(row),
    }


# An account made with Google has no password: this stored value is never a valid hash, so no
# password matches it (verify_password checks it against nothing). A password can be added with
# the "forgot password" email, as for any account.
NO_PASSWORD = "!"


def has_password(row):
    return row["password_hash"] != NO_PASSWORD


def create_user(conn, username, email, password_hash, role="user", verified=False, terms_accepted=False,
                reviewer=False):
    """Insert an account (username and email already cleaned). terms_accepted: the person agreed to
    the terms and privacy policy now (sign-up); reviewer: App Review's account (command line only).
    Raises sqlite3.IntegrityError when the username or email is taken."""
    now = iso(utcnow())
    cur = conn.execute(
        """INSERT INTO users (username, username_key, email, email_key, password_hash, role, email_verified,
                              banned, created_at, updated_at, password_changed_at, terms_accepted_at, is_reviewer)
           VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)""",
        (username, username_key(username), email, email_key(email), password_hash, role,
         1 if verified else 0, now, now, now, now if terms_accepted else None, 1 if reviewer else 0),
    )
    return cur.lastrowid


def get_user(conn, user_id):
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def find_by_username(conn, username):
    return conn.execute("SELECT * FROM users WHERE username_key = ?", (username_key(username),)).fetchone()


def find_by_email(conn, email):
    return conn.execute("SELECT * FROM users WHERE email_key = ?", (email_key(email),)).fetchone()


# An account whose email is never confirmed is deleted after this (server.purge_unconfirmed), and
# a sign-up with an email that already has an account reserves its username for exactly as long:
# either way the username is taken for the same time, so it can't tell the two apart.
UNCONFIRMED_TTL = timedelta(days=7)


def username_taken(conn, username, now=None):
    """True if an account has this username, or a recent sign-up reserved it."""
    key = username_key(username)
    if conn.execute("SELECT 1 FROM users WHERE username_key = ?", (key,)).fetchone():
        return True
    return conn.execute("SELECT 1 FROM username_reservations WHERE username_key = ? AND expires_at > ?",
                        (key, iso(now or utcnow()))).fetchone() is not None


def reserve_username(conn, username, now=None):
    """Hold a username for UNCONFIRMED_TTL, as a new unconfirmed account would."""
    now = now or utcnow()
    conn.execute(
        """INSERT INTO username_reservations (username_key, created_at, expires_at) VALUES (?, ?, ?)
           ON CONFLICT(username_key) DO UPDATE SET created_at = excluded.created_at, expires_at = excluded.expires_at""",
        (username_key(username), iso(now), iso(now + UNCONFIRMED_TTL)))


def find_user(conn, identifier):
    """The account for a login 'username or email' (anything with an @ is an email), or None."""
    if not isinstance(identifier, str) or len(identifier) > IDENTIFIER_MAX or not _plain(identifier):
        return None
    if "@" in identifier:
        return find_by_email(conn, identifier)
    return find_by_username(conn, identifier) if trim(identifier) else None


def set_password(conn, user_id, password_hash, verified=False):
    """Store a new password hash. verified=True also confirms the email: a reset link proves
    the person reads that mailbox."""
    now = iso(utcnow())
    conn.execute(
        """UPDATE users SET password_hash = ?, password_changed_at = ?, updated_at = ?,
                            email_verified = MAX(email_verified, ?) WHERE id = ?""",
        (password_hash, now, now, 1 if verified else 0, user_id))


# ---------------------------------------------------------------- Google and other sign-in providers

def identity_user(conn, provider, subject):
    """The account linked to this provider account (Google's 'sub': fixed for life, unlike the
    email), or None."""
    return conn.execute(
        """SELECT u.* FROM user_identities i JOIN users u ON u.id = i.user_id
           WHERE i.provider = ? AND i.subject = ?""", (provider, subject)).fetchone()


def link_identity(conn, user_id, provider, subject, email):
    conn.execute(
        """INSERT INTO user_identities (provider, subject, user_id, email, created_at) VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(provider, subject) DO UPDATE SET email = excluded.email""",
        (provider, subject, user_id, email, iso(utcnow())))


def has_identity(conn, user_id, provider):
    return conn.execute("SELECT 1 FROM user_identities WHERE user_id = ? AND provider = ?",
                        (user_id, provider)).fetchone() is not None


def suggest_username(conn, email, name=""):
    """A free username from a Google account's name or email (the person may change it before the
    account is made), or '' when none comes out of them."""
    for raw in (email.split("@")[0], name):
        base = "".join(c if _visible_letter_or_number(c) or c in "._-" else "" for c in
                       unicodedata.normalize("NFKC", raw or ""))
        base = base.lstrip("._-")[:USERNAME_MAX - 4]
        if len(base) < USERNAME_MIN or clean_username(base) is None:
            continue
        for n in range(50):
            candidate = base if n == 0 else f"{base}{n + 1}"
            if clean_username(candidate) and not username_taken(conn, candidate):
                return candidate
    return ""


# ---------------------------------------------------------------- sessions

# scope -> (idle timeout, absolute lifetime). A session's kind is how its token travels: 'web' a
# cookie (the website and the moderator page, same origin, same cookie), 'app' the phone app's
# bearer token. Its scope is fixed at sign-in: 'app' for the app; for a browser 'moderator' when
# the account is a moderator (the only scope with moderator powers, so it stays short), else 'user'
# (the public website: likes).
SESSION_RULES = {
    "moderator": (timedelta(hours=2), timedelta(hours=12)),
    "user": (timedelta(days=14), timedelta(days=30)),
    "app": (timedelta(days=30), timedelta(days=90)),
}
KIND_SCOPES = {"web": ("user", "moderator"), "app": ("app",)}
TOUCH_EVERY = timedelta(minutes=1)  # last_seen_at is written at most this often


def session_scope(conn, user_id, kind):
    """The scope a new session of this kind gets: the account's role at this moment decides."""
    if kind == "app":
        return "app"
    row = conn.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
    return "moderator" if row is not None and row[0] == "moderator" else "user"


def create_session(conn, user_id, kind):
    """A new session with a new random token (never reused: no session fixation).
    Returns (token, csrf_token or None, expires_at). Only the token's SHA-256 is stored."""
    now = utcnow()
    token = new_token()
    csrf = new_token() if kind == "web" else None  # only cookies need a CSRF token
    scope = session_scope(conn, user_id, kind)
    expires = now + SESSION_RULES[scope][1]
    conn.execute(
        """INSERT INTO sessions (token_hash, user_id, kind, scope, csrf_token, created_at, last_seen_at, expires_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (token_hash(token), user_id, kind, scope, csrf, iso(now), iso(now), iso(expires)))
    purge_sessions(conn, now)
    return token, csrf, expires


def purge_sessions(conn, now=None):
    """Delete sessions past their absolute or idle expiry, and any without a scope (the database
    upgrade gives every older session one, so none should exist)."""
    now = now or utcnow()
    conn.execute("DELETE FROM sessions WHERE expires_at <= ? OR scope IS NULL", (iso(now),))
    for scope, (idle, _) in SESSION_RULES.items():
        conn.execute("DELETE FROM sessions WHERE scope = ? AND last_seen_at <= ?", (scope, iso(now - idle)))


def load_session(conn, token, kind):
    """The live session of `token` joined with its user, as a dict, or None. `kind` is how the
    token arrived ('web' = cookie, 'app' = bearer); a token only works the way it was issued.
    An expired session is deleted; last_seen_at is refreshed at most once a minute."""
    if not token_format_ok(token):
        return None
    row = conn.execute(
        """SELECT u.*, s.id AS session_id, s.kind AS session_kind, s.scope AS session_scope, s.csrf_token,
                  s.last_seen_at, s.expires_at
           FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?""",
        (token_hash(token),)).fetchone()
    if row is None or row["session_kind"] != kind or row["session_scope"] not in KIND_SCOPES[kind]:
        return None
    now = utcnow()
    last_seen = parse_iso(row["last_seen_at"])
    if parse_iso(row["expires_at"]) <= now or last_seen + SESSION_RULES[row["session_scope"]][0] <= now:
        conn.execute("DELETE FROM sessions WHERE id = ?", (row["session_id"],))
        return None
    if now - last_seen >= TOUCH_EVERY:
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (iso(now), row["session_id"]))
    return {k: row[k] for k in row.keys()}


def delete_session(conn, session_id):
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def revoke_sessions(conn, user_id, keep=None):
    """Sign the user out everywhere, except the session `keep` (the one changing the password)."""
    conn.execute("DELETE FROM sessions WHERE user_id = ? AND id IS NOT ?", (user_id, keep))


# ---------------------------------------------------------------- email links

TOKEN_TTL = {"verify_email": timedelta(hours=48), "reset_password": timedelta(hours=1)}


def issue_token(conn, user_id, purpose):
    """A new single-use link token. Older unused tokens of the same purpose stop working."""
    now = utcnow()
    token = new_token()
    conn.execute("DELETE FROM auth_tokens WHERE expires_at <= ?", (iso(now),))
    conn.execute("DELETE FROM auth_tokens WHERE user_id = ? AND purpose = ? AND used_at IS NULL", (user_id, purpose))
    conn.execute(
        "INSERT INTO auth_tokens (user_id, purpose, token_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
        (user_id, purpose, token_hash(token), iso(now), iso(now + TOKEN_TTL[purpose])))
    return token


def token_user(conn, token, purpose):
    """The user a valid (unused, unexpired) token belongs to, without using it up; else None."""
    if not token_format_ok(token):
        return None
    return conn.execute(
        """SELECT u.* FROM auth_tokens t JOIN users u ON u.id = t.user_id
           WHERE t.token_hash = ? AND t.purpose = ? AND t.used_at IS NULL AND t.expires_at > ?""",
        (token_hash(token), purpose, iso(utcnow()))).fetchone()


def use_token(conn, token, purpose):
    """Use a token up. Returns its user id, or None if it is unknown, used or expired."""
    user = token_user(conn, token, purpose)
    if user is None:
        return None
    cur = conn.execute("UPDATE auth_tokens SET used_at = ? WHERE token_hash = ? AND used_at IS NULL",
                       (iso(utcnow()), token_hash(token)))
    return user["id"] if cur.rowcount == 1 else None


# ---------------------------------------------------------------- login lockout

LOCK_AFTER = 5                        # consecutive failed logins...
FAIL_WINDOW = timedelta(minutes=15)   # ...within this time...
LOCK_FOR = timedelta(hours=1)         # ...lock the account (or unknown name) this long


def lock_key(user, identifier):
    """What the lockout counts: the account, or for a name without an account the name itself
    (so it locks the same way and doesn't reveal that no account exists). Unknown names are
    stored only as a hash: they are often someone's mistyped email address."""
    if user is not None:
        return f"user:{user['id']}"
    text = trim(identifier) if isinstance(identifier, str) else ""
    text = text.lower() if "@" in text else username_key(text)
    return "ident:" + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def locked_for(conn, key):
    """Seconds left on a lock (0 = not locked)."""
    row = conn.execute("SELECT locked_until FROM login_failures WHERE key = ?", (key,)).fetchone()
    if row is None or not row["locked_until"]:
        return 0
    left = (parse_iso(row["locked_until"]) - utcnow()).total_seconds()
    return max(0, int(left + 0.999))


def record_failure(conn, key):
    """Count a failed password. Returns the seconds of the lock this failure started (0 = none).
    Failures older than FAIL_WINDOW, or from before an expired lock, start a new count."""
    now = utcnow()
    row = conn.execute("SELECT * FROM login_failures WHERE key = ?", (key,)).fetchone()
    fresh = (row is None or parse_iso(row["first_failed_at"]) <= now - FAIL_WINDOW
             or (row["locked_until"] and parse_iso(row["locked_until"]) <= now))
    failures, first = (1, now) if fresh else (row["failures"] + 1, parse_iso(row["first_failed_at"]))
    locked_until = now + LOCK_FOR if failures >= LOCK_AFTER else None
    conn.execute(
        """INSERT INTO login_failures (key, failures, first_failed_at, locked_until) VALUES (?, ?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET failures = excluded.failures,
             first_failed_at = excluded.first_failed_at, locked_until = excluded.locked_until""",
        (key, failures, iso(first), iso(locked_until) if locked_until else None))
    # Forget counts that can no longer lock anything, so unknown names don't pile up.
    conn.execute("""DELETE FROM login_failures WHERE (locked_until IS NULL AND first_failed_at <= ?)
                      OR locked_until <= ?""", (iso(now - FAIL_WINDOW), iso(now)))
    return int(LOCK_FOR.total_seconds()) if locked_until else 0


def clear_failures(conn, key):
    conn.execute("DELETE FROM login_failures WHERE key = ?", (key,))


_key_locks = {}
_key_locks_guard = threading.Lock()


@contextmanager
def one_at_a_time(key):
    """Password checks for one account run one after another, so parallel guesses can't slip
    past the 5-failure limit before it is written down."""
    with _key_locks_guard:
        entry = _key_locks.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _key_locks_guard:
            entry[1] -= 1
            if not entry[1]:
                del _key_locks[key]
