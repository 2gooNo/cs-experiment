"""Settings from server/config.env.

The file holds KEY=VALUE lines (# starts a comment, values may be quoted). Values
are copied into os.environ, but a variable that is already set in the real
environment always wins, so `set ZASYA_AI_CHECK=off` still works for one run.
See config.env.example for the available keys.
"""

import os

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("ZASYA_CONFIG", os.path.join(ROOT, "config.env"))


def parse(text):
    """KEY=VALUE lines -> dict. Ignores blank lines, comments and an 'export ' prefix."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()  # trailing comment
        if key:
            out[key] = value
    return out


def load(path=None):
    """Read config.env (if it exists) into os.environ. Returns the keys it set."""
    path = path or CONFIG_PATH
    try:
        with open(path, encoding="utf-8-sig") as f:  # -sig: tolerate a BOM from Notepad
            values = parse(f.read())
    except FileNotFoundError:
        return []
    applied = []
    for key, value in values.items():
        if key not in os.environ:
            os.environ[key] = value
            applied.append(key)
    return applied


def get(name, default=""):
    return os.environ.get(name, default).strip()


def switch(name, default=True):
    """on/off, yes/no, true/false, 1/0 -> bool."""
    value = get(name).lower()
    if value in ("on", "yes", "true", "1"):
        return True
    if value in ("off", "no", "false", "0"):
        return False
    return default


def integer(name, default, minimum=1):
    try:
        return max(minimum, int(get(name)))
    except ValueError:
        return default


def fraction(name, default):
    """A number from 0 to 1 (e.g. 0.08); out-of-range values are clamped."""
    try:
        return min(1.0, max(0.0, float(get(name))))
    except ValueError:
        return default
