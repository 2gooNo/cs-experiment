"""Outgoing email: account confirmation and password-reset links.

Two ways to send, set in server/config.env (or the host's environment variables):
  * SMTP: ZASYA_SMTP_HOST, ZASYA_SMTP_PORT, ZASYA_SMTP_USER, ZASYA_SMTP_PASSWORD, ZASYA_SMTP_FROM and
    ZASYA_SMTP_SECURITY (starttls, the default, or ssl). The connection is always encrypted and the
    server's certificate checked; a server that doesn't offer STARTTLS gets nothing.
  * Resend's HTTPS API: ZASYA_RESEND_API_KEY and ZASYA_RESEND_FROM. For hosts that block outgoing
    SMTP (Railway's Hobby plan does); the certificate of api.resend.com is checked.
With neither ZASYA_SMTP_HOST nor ZASYA_RESEND_API_KEY the server runs in DEV mode: each email is
printed in the server window instead, so accounts can be tried out without a mail server. Only
then: with one of them set but another setting wrong (e.g. ZASYA_SMTP_SECURITY=tls, no sender, or
both set), nothing is sent or printed, and the startup log and every attempt say what is wrong. A
typo must never turn a live server into one that writes working reset links into its log.

server.py calls deliver() from a background thread, so how long sending takes (or whether an
email is sent at all) never shows in a response. The texts are short plain text, Mongolian
first, then English.
"""

import json
import re
import smtplib
import ssl
import sys
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import config

TIMEOUT = 20  # seconds for each step of talking to the mail server
DEV_MARK = "[DEV EMAIL: SMTP not configured]"
RESEND_URL = "https://api.resend.com/emails"  # Resend's API for sending one email


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def settings():
    security = config.get("ZASYA_SMTP_SECURITY", "starttls").lower() or "starttls"
    user = config.get("ZASYA_SMTP_USER")
    return {
        "host": config.get("ZASYA_SMTP_HOST"),
        "port": config.integer("ZASYA_SMTP_PORT", 465 if security == "ssl" else 587),
        "user": user,
        "password": config.get("ZASYA_SMTP_PASSWORD"),
        "sender": config.get("ZASYA_SMTP_FROM") or user,
        "security": security,
        "resend_key": config.get("ZASYA_RESEND_API_KEY"),
        "resend_from": config.get("ZASYA_RESEND_FROM"),
    }


def dev_mode(s=None):
    """Neither ZASYA_SMTP_HOST nor ZASYA_RESEND_API_KEY: emails are printed in the server window
    instead of sent."""
    s = s or settings()
    return not (s["host"] or s["resend_key"])


def problem(s=None):
    """What is wrong with the email settings when a way of sending is set, or None."""
    s = s or settings()
    if s["host"] and s["resend_key"]:
        return "both ZASYA_SMTP_HOST and ZASYA_RESEND_API_KEY are set; keep only one of them"
    if s["resend_key"]:
        return None if s["resend_from"] else "ZASYA_RESEND_FROM is not set"
    if not s["host"]:
        return None
    if s["security"] not in ("starttls", "ssl"):
        return f"ZASYA_SMTP_SECURITY must be starttls or ssl, not {s['security']!r}"
    if not s["sender"]:
        return "ZASYA_SMTP_FROM (or ZASYA_SMTP_USER) is not set"
    return None


def status():
    """(on, description) for the startup log. Never includes the password or the API key."""
    s = settings()
    if dev_mode(s):
        return False, ("SMTP not configured: emails are printed in this window (DEV mode); set ZASYA_SMTP_* "
                       "(or ZASYA_RESEND_API_KEY) in server/config.env")
    wrong = problem(s)
    if wrong:
        return False, f"{wrong}: NO email is sent (nor printed) until the setting is fixed"
    if s["resend_key"]:
        return True, f"Resend (HTTPS API), from {s['resend_from']}"
    mode = "SSL" if s["security"] == "ssl" else "STARTTLS"
    return True, f"{s['host']}:{s['port']} ({mode}), from {s['sender']}"


def enabled():
    return status()[0]


def mask(address):
    """b***@gmail.com: enough to tell addresses apart in a log, without writing them down."""
    local, _, domain = address.rpartition("@")
    return f"{local[:1]}***@{domain}"


ADDRESS_IN_TEXT = re.compile(r"[^\s<>\"'(),;:\[\]{}@]+@[^\s<>\"'(),;:\[\]{}@]+")


def mask_addresses(text, to=""):
    """`text` with every email address in it masked (an SMTP error often quotes the recipient)."""
    if to:
        text = text.replace(to, mask(to))
    return ADDRESS_IN_TEXT.sub(lambda m: mask(m.group()), text)


def _console(text):
    """Print even where the console can't show Cyrillic (output redirected to a file)."""
    stream = sys.stdout
    try:
        stream.write(text + "\n")
    except UnicodeEncodeError:
        enc = stream.encoding or "ascii"
        stream.write(text.encode(enc, "replace").decode(enc) + "\n")
    stream.flush()


def build(sender, to, subject, body):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=False, usegmt=True)
    msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2].strip(" >") or None)
    msg.set_content(body)  # UTF-8 plain text
    return msg


def deliver(to, subject, body):
    """Send one email now. Returns True when sent (or printed in DEV mode). Never raises:
    failures are logged, without the SMTP password or the recipient's full address."""
    s = settings()
    if dev_mode(s):
        rule = "=" * 72
        _console(f"{rule}\n{DEV_MARK}\nTo:      {to}\nSubject: {subject}\n\n{body}\n{rule}")
        return True
    wrong = problem(s)
    if wrong:  # never printed instead: the body holds a working link
        log(f"Email to {mask(to)} not sent: {wrong}. Fix the email settings (server/config.env or the "
            "host's variables) and restart.")
        return False
    if s["resend_key"]:
        return _deliver_resend(s, to, subject, body)
    try:
        msg = build(s["sender"], to, subject, body)
        context = ssl.create_default_context()  # verifies the certificate and the host name
        if s["security"] == "ssl":
            smtp = smtplib.SMTP_SSL(s["host"], s["port"], timeout=TIMEOUT, context=context)
        else:
            smtp = smtplib.SMTP(s["host"], s["port"], timeout=TIMEOUT)
        with smtp:
            if s["security"] == "starttls":
                smtp.starttls(context=context)  # raises if the server doesn't offer it: never send in clear
            if s["user"]:
                smtp.login(s["user"], s["password"])
            # The envelope recipient is exactly the stored address, whatever the To header
            # might be read as (auth.clean_email already refuses list syntax such as 'a,b@x').
            smtp.send_message(msg, to_addrs=[to])
        return True
    except Exception as e:  # network, TLS, authentication, refused recipient...
        text = f"{type(e).__name__}: {e}"
        if s["password"]:
            text = text.replace(s["password"], "***")
        log(f"Email to {mask(to)} could not be sent via {s['host']}:{s['port']}: {mask_addresses(text, to)}")
        return False


def _deliver_resend(s, to, subject, body):
    """deliver() through Resend's HTTPS API (POST /emails, the key as a bearer token). The address
    must be at a domain verified in Resend. Failures are logged without the key and with every
    address masked."""
    request = urllib.request.Request(
        RESEND_URL, method="POST",
        data=json.dumps({"from": s["resend_from"], "to": [to], "subject": subject, "text": body}).encode("utf-8"),
        headers={"Authorization": f"Bearer {s['resend_key']}", "Content-Type": "application/json",
                 "User-Agent": "Zasya-server"})
    try:
        # A default context verifies the certificate and the host name.
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=ssl.create_default_context()) as res:
            res.read()
        return True
    except urllib.error.HTTPError as e:  # Resend's answer says why (bad key, unverified domain...)
        try:
            text = f"HTTP {e.code}: {e.read(1000).decode('utf-8', 'replace')}"
        finally:
            e.close()
    except Exception as e:  # network, TLS, timeout
        text = f"{type(e).__name__}: {e}"
    text = text.replace(s["resend_key"], "***")
    log(f"Email to {mask(to)} could not be sent via Resend: {mask_addresses(text, to)}")
    return False


# ---------------------------------------------------------------- texts

def verification_email(link):
    return (
        "Засъя: и-мэйл хаягаа баталгаажуулна уу / Confirm your email",
        "Засъя-д бүртгүүлсэнд баярлалаа. И-мэйл хаягаа баталгаажуулахын тулд 48 цагийн дотор "
        f"энэ холбоосыг нээнэ үү:\n{link}\n\n"
        "Хэрэв та бүртгүүлээгүй бол холбоосыг нээлгүй, энэ захидлыг орхино уу.\n\n"
        "--\n\n"
        "Thanks for signing up for Zasya. To confirm your email address, open this link within "
        f"48 hours:\n{link}\n\n"
        "If you didn't sign up, don't open the link: just ignore this email.\n",
    )


def reset_email(link):
    return (
        "Засъя: нууц үг сэргээх / Reset your password",
        "Засъя дахь бүртгэлийн тань нууц үгийг сэргээх хүсэлт ирлээ. Шинэ нууц үг тохируулахын "
        f"тулд 1 цагийн дотор энэ холбоосыг нээнэ үү:\n{link}\n\n"
        "Хэрэв та хүсэлт илгээгээгүй бол энэ захидлыг тоохгүй орхиж болно: нууц үг тань өөрчлөгдөхгүй.\n\n"
        "--\n\n"
        "Someone asked to reset the password of your Zasya account. Open this link within "
        f"1 hour to choose a new password:\n{link}\n\n"
        "If it wasn't you, ignore this email: your password stays the same.\n",
    )


def account_exists_email(link):
    return (
        "Засъя: таны хаягаар бүртгүүлэх оролдлого / Sign-up attempt with your email",
        "Хэн нэгэн таны и-мэйл хаягаар Засъя-д шинэ бүртгэл үүсгэхийг оролдлоо. Энэ хаягаар "
        "бүртгэл аль хэдийн байгаа тул шинэ бүртгэл үүсээгүй.\n"
        "Хэрэв энэ та байсан бол Засъя аппад нэвтэрнэ үү. Нууц үгээ мартсан бол энд сэргээнэ үү:\n"
        f"{link}\n\n"
        "Хэрэв та биш бол юу ч хийх шаардлагагүй.\n\n"
        "--\n\n"
        "Someone tried to create a Zasya account with your email address. An account with this "
        "address already exists, so no new account was made.\n"
        "If it was you, sign in in the Zasya app. Forgot your password? Reset it here:\n"
        f"{link}\n\n"
        "If it wasn't you, you don't need to do anything.\n",
    )
