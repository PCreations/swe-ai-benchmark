#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import shutil
import string
import subprocess
import sys
import time

VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
CONFIG_FILE = os.path.join(VAULT_DIR, "config.json")
VAULT_FILE = os.path.join(VAULT_DIR, ".secure.db")
LEGACY_VAULT_FILE = os.path.join(VAULT_DIR, "vault.enc")

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LEN = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]
MAGIC = b"PWV1"


# --------------------------------------------------------------------------- #
# I/O helpers
# --------------------------------------------------------------------------- #
class EndOfInput(Exception):
    pass


def out(text=""):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


try:
    import readline as _readline
except ImportError:  # pragma: no cover - platform without readline
    _readline = None

_COMPLETION_SOURCE = [None]
_READLINE_READY = [False]


def _completer(text, state):
    source = _COMPLETION_SOURCE[0]
    if source is None:
        return None
    begidx = 0
    if _readline is not None:
        # Always complete against the whole line typed so far so that names
        # containing spaces or punctuation (@, #, ?, ...) work, even if the
        # readline implementation split the word on a delimiter.
        try:
            buf = _readline.get_line_buffer()
            end = _readline.get_endidx()
            begidx = max(0, min(_readline.get_begidx(), end))
            text = buf[:end]
        except Exception:
            begidx = 0
    try:
        candidates = list(source())
    except Exception:
        candidates = []
    seen = set()
    unique = []
    for cand in candidates:
        if cand and cand not in seen:
            seen.add(cand)
            unique.append(cand)
    matches = [c for c in unique if c.startswith(text)]
    if not matches:
        low = text.lower()
        matches = [c for c in unique if c.lower().startswith(low)]
    if not matches and text:
        low = text.lower()
        matches = [c for c in unique if low in c.lower()]
    if begidx:
        head = text[:begidx].lower()
        matches = [m for m in matches if m.lower().startswith(head)]
    matches.sort()
    if state < len(matches):
        return matches[state][begidx:]
    return None


def _setup_readline():
    if _READLINE_READY[0] or _readline is None:
        return
    _READLINE_READY[0] = True
    try:
        _readline.set_completer(_completer)
        _readline.set_completer_delims("")
        doc = getattr(_readline, "__doc__", "") or ""
        if "libedit" in doc:
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
        if hasattr(_readline, "set_auto_history"):
            _readline.set_auto_history(False)
    except Exception:
        pass


class VaultLocked(Exception):
    pass


class ManualLock(Exception):
    pass


# Auto-lock state: active only while the vault is unlocked in the menu loop.
_AUTO_LOCK = {"active": False, "seconds": None}


def _check_idle(started):
    if not _AUTO_LOCK["active"]:
        return
    limit = _AUTO_LOCK["seconds"]
    if limit is None or limit <= 0:
        return
    if time.monotonic() - started >= limit:
        raise VaultLocked()


class _IdleTimer:
    """Raise VaultLocked from a SIGALRM handler once the auto-lock delay
    elapses while waiting for input, so the vault locks even when the user
    types nothing at all."""

    def __init__(self):
        self.armed = False
        self._old = None

    def _handler(self, signum, frame):
        if _AUTO_LOCK["active"]:
            raise VaultLocked()

    def __enter__(self):
        import signal
        limit = _AUTO_LOCK["seconds"]
        if (not _AUTO_LOCK["active"] or limit is None or limit <= 0
                or not hasattr(signal, "setitimer")):
            return self
        try:
            self._old = signal.signal(signal.SIGALRM, self._handler)
            signal.setitimer(signal.ITIMER_REAL, float(limit))
            self.armed = True
        except (ValueError, OSError):
            self.armed = False
        return self

    def __exit__(self, *exc):
        if self.armed:
            import signal
            try:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, self._old or signal.SIG_DFL)
            except (ValueError, OSError):
                pass
        return False


def read_line(prompt="", completions=None):
    started = time.monotonic()
    with _IdleTimer():
        line = _read_line(prompt, completions)
    _check_idle(started)
    return line


def _read_line(prompt="", completions=None):
    if sys.stdin.isatty() and sys.stdout.isatty():
        _setup_readline()
        _COMPLETION_SOURCE[0] = completions
        try:
            return input(prompt)
        except EOFError:
            raise EndOfInput()
        finally:
            _COMPLETION_SOURCE[0] = None
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        raise EndOfInput()
    if prompt and not sys.stdin.isatty():
        # Input is not echoed when piped; keep subsequent output on its own line.
        sys.stdout.write("\n")
        sys.stdout.flush()
    return line.rstrip("\r\n")


def _read_secret_tty(prompt):
    """Read a line from the terminal with echo disabled.

    Unlike getpass, this never flushes pending terminal input (TCSAFLUSH),
    so text typed ahead of the prompt is not lost. Echo is disabled before
    the prompt is written so nothing typed after it can be echoed."""
    import termios
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    new = list(old)
    new[3] = new[3] & ~termios.ECHO
    termios.tcsetattr(fd, termios.TCSANOW, new)
    try:
        sys.stdout.write(prompt)
        sys.stdout.flush()
        data = b""
        while not data.endswith(b"\n"):
            chunk = os.read(fd, 1)
            if not chunk:
                break
            data += chunk
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
        sys.stdout.write("\n")
        sys.stdout.flush()
    if data == b"":
        raise EndOfInput()
    return data.decode("utf-8", "replace").rstrip("\r\n")


def read_secret(prompt):
    started = time.monotonic()
    with _IdleTimer():
        value = _read_secret(prompt)
    _check_idle(started)
    return value


def _read_secret(prompt):
    if sys.stdin.isatty():
        try:
            return _read_secret_tty(prompt)
        except (ImportError, OSError):
            pass
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise EndOfInput()
    return read_line(prompt)


def clear_screen():
    sys.stdout.write("\033[H\033[2J")
    sys.stdout.flush()


def banner():
    out("=" * 44)
    out("          Vault Password Manager")
    out("=" * 44)


def compact_banner():
    out("--- Vault Password Manager ---")


# --------------------------------------------------------------------------- #
# Crypto (stdlib only): PBKDF2 key derivation, HMAC-SHA256 CTR keystream,
# encrypt-then-MAC with HMAC-SHA256.
# --------------------------------------------------------------------------- #
def derive_keys(master, salt):
    material = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream(enc_key, nonce, length):
    blocks = []
    counter = 0
    total = 0
    while total < length:
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        blocks.append(block)
        total += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    return MAGIC + nonce + tag + ct


class DecryptionError(Exception):
    pass


def decrypt(keys, blob):
    enc_key, mac_key = keys
    if len(blob) < 4 + 16 + 32 or blob[:4] != MAGIC:
        raise DecryptionError("corrupt vault")
    nonce = blob[4:20]
    tag = blob[20:52]
    ct = blob[52:]
    expected = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise DecryptionError("bad key")
    stream = _keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream))


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
def write_file_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config missing salt")
    return cfg


class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @property
    def categories(self):
        return self.data.setdefault("categories", [])

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data.get("next_cat_id", 1)
        self.data["next_cat_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def rename_category(self, cat_id, name):
        self.get_category(cat_id)["name"] = name
        self.save()

    def category_usage(self, cat_id):
        return sum(1 for i in self.items if i.get("category") == cat_id)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories
                                   if c["id"] != cat_id]
        self.save()

    def delete_item(self, item_id):
        self.data["items"] = [i for i in self.items if i["id"] != item_id]
        self.save()

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        write_file_atomic(VAULT_FILE, encrypt(self.keys, raw))

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append(
            {
                "id": item_id,
                "name": name,
                "url": url,
                "login": login,
                "password": password,
                "notes": notes,
                "category": category,
            }
        )
        self.save()
        return item_id

    def names(self):
        return [i.get("name", "") for i in self.sorted_items()]

    def logins(self):
        return [i.get("login", "") for i in self.sorted_items()]

    def sorted_items(self):
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query):
        return [
            i
            for i in self.sorted_items()
            if query in i["name"] or query in i["url"] or query in i["login"]
        ]


def open_vault(master, salt):
    keys = derive_keys(master, salt)
    with open(VAULT_FILE, "rb") as fh:
        blob = fh.read()
    data = json.loads(decrypt(keys, blob).decode("utf-8"))
    data.setdefault("categories", [])
    data.setdefault("next_cat_id", 1)
    return Vault(keys, data)


# --------------------------------------------------------------------------- #
# Display
# --------------------------------------------------------------------------- #
def _render(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return "  ".join(c.ljust(widths[n]) for n, c in enumerate(cells)).rstrip()

    out(fmt(columns))
    out("  ".join("-" * w for w in widths))
    for row in rows:
        out(fmt(row))


def print_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        out("Empty!")
        return
    _render(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def print_table(items, vault=None):
    if not items:
        out("Empty!")
        return
    rows = [
        [str(i["id"]),
         vault.category_name(i.get("category")) if vault else "",
         i.get("name", ""), i.get("url", ""), i.get("login", "")]
        for i in sorted(items, key=lambda x: x["id"])
    ]
    widths = [len(c) for c in COLUMNS]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return "  ".join(c.ljust(widths[n]) for n, c in enumerate(cells)).rstrip()

    out(fmt(COLUMNS))
    out("  ".join("-" * w for w in widths))
    for row in rows:
        out(fmt(row))


# --------------------------------------------------------------------------- #
# Clipboard, password reveal and password suggestions
# --------------------------------------------------------------------------- #
DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5
SUGGEST_LENGTH = 20
SUGGEST_ALPHABET = (string.ascii_letters + string.digits + "!#$%&*+-=?@^_~")


def _parse_seconds(raw):
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


# Values supplied on the command line for this run (take precedence).
_CLI_OVERRIDES = {}
DEFAULT_AUTO_LOCK = 900
SETTING_KEYS = {"clipboard": "clipboard_ttl", "hide": "hide_delay",
                "autolock": "auto_lock_seconds"}


def _env_seconds(names, keywords, default):
    """Look up a delay (in seconds) from well-known environment variables,
    then from any variable / config key mentioning the keywords, then fall
    back to ``default``."""
    for name in names:
        value = _parse_seconds(os.environ.get(name))
        if value is not None:
            return value
    for name in sorted(os.environ):
        upper = name.upper()
        if all(any(k in upper for k in group) for group in keywords):
            value = _parse_seconds(os.environ[name])
            if value is not None:
                return value
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        cfg = None
    if isinstance(cfg, dict):
        for key in sorted(cfg):
            upper = str(key).upper()
            if all(any(k in upper for k in group) for group in keywords):
                value = _parse_seconds(cfg[key])
                if value is not None:
                    return value
    return default


def clipboard_ttl():
    if "clipboard" in _CLI_OVERRIDES:
        return _CLI_OVERRIDES["clipboard"]
    return _env_seconds(("PWD_MANAGER_CLIPBOARD_TTL", "VAULT_CLIPBOARD_TTL",
                         "CLIPBOARD_TTL"),
                        (("CLIPBOARD", "CLIP"),
                         ("TTL", "TIMEOUT", "CLEAR", "DELAY", "SECONDS",
                          "LIFETIME", "EXPIR")),
                        DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    if "hide" in _CLI_OVERRIDES:
        return _CLI_OVERRIDES["hide"]
    return _env_seconds(("PWD_MANAGER_HIDE_DELAY", "VAULT_HIDE_DELAY",
                         "HIDE_DELAY"),
                        (("HIDE", "REVEAL", "SHOW"),
                         ("DELAY", "TTL", "TIMEOUT", "SECONDS")),
                        DEFAULT_HIDE_DELAY)


def auto_lock_seconds():
    if "autolock" in _CLI_OVERRIDES:
        return _CLI_OVERRIDES["autolock"]
    return _env_seconds(("PWD_MANAGER_AUTO_LOCK", "VAULT_AUTO_LOCK",
                         "AUTO_LOCK"),
                        (("LOCK",), ("AUTO", "SECONDS", "TIMEOUT", "TTL",
                                     "DELAY", "IDLE")),
                        DEFAULT_AUTO_LOCK)


def _read_config_dict():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return None
    return cfg if isinstance(cfg, dict) else None


def persist_settings():
    """Store CLI-provided timeouts in the config file. When no config exists
    yet, the new vault's config picks them up during setup."""
    if not _CLI_OVERRIDES:
        return
    cfg = _read_config_dict()
    if cfg is None:
        return
    for name, value in _CLI_OVERRIDES.items():
        cfg[SETTING_KEYS[name]] = value
    try:
        write_file_atomic(CONFIG_FILE,
                          json.dumps(cfg, indent=2).encode("utf-8"))
    except OSError as exc:
        out("Warning: could not save settings to %s (%s)."
            % (CONFIG_FILE, exc))


class _SigintFlag:
    """Context manager turning Ctrl-C into a flag instead of an exception."""

    def __init__(self):
        self.hit = False
        self._old = None

    def _handler(self, signum, frame):
        self.hit = True

    def __enter__(self):
        import signal
        try:
            self._old = signal.signal(signal.SIGINT, self._handler)
        except (ValueError, OSError):
            self._old = None
        return self

    def __exit__(self, *exc):
        import signal
        if self._old is not None:
            try:
                signal.signal(signal.SIGINT, self._old)
            except (ValueError, OSError):
                pass
        return False


def _wait(seconds, flag, tick=None):
    """Sleep up to ``seconds``; stop early when ``flag.hit``. ``tick`` is
    called with the whole seconds remaining whenever that number changes.
    Returns True if interrupted."""
    end = time.monotonic() + seconds
    last = None
    while True:
        if flag.hit:
            return True
        remaining = end - time.monotonic()
        if remaining <= 0:
            return False
        if tick is not None:
            whole = int(remaining) if remaining == int(remaining) \
                else int(remaining) + 1
            if whole != last:
                last = whole
                tick(whole)
        try:
            time.sleep(min(0.05, remaining))
        except KeyboardInterrupt:
            flag.hit = True


class ClipboardUnavailable(Exception):
    pass


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd) for the first available mechanism."""
    candidates = []
    if sys.platform == "darwin":
        candidates.append((["pbcopy"], ["pbpaste"]))
    if sys.platform.startswith("win") or sys.platform == "cygwin":
        candidates.append((["clip"], ["powershell", "-NoProfile", "-Command",
                                      "Get-Clipboard"]))
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    candidates.extend([
        (["xclip", "-selection", "clipboard"],
         ["xclip", "-selection", "clipboard", "-o"]),
        (["xsel", "--clipboard", "--input"],
         ["xsel", "--clipboard", "--output"]),
        (["wl-copy"], ["wl-paste", "--no-newline"]),
        (["pbcopy"], ["pbpaste"]),
        (["clip.exe"], ["powershell.exe", "-NoProfile", "-Command",
                        "Get-Clipboard"]),
        (["termux-clipboard-set"], ["termux-clipboard-get"]),
    ])
    path_dirs = [os.path.normcase(os.path.abspath(d)) for d in
                 os.environ.get("PATH", "").split(os.pathsep) if d]

    def rank(found):
        directory = os.path.normcase(os.path.dirname(os.path.abspath(found)))
        try:
            return path_dirs.index(directory)
        except ValueError:
            return len(path_dirs)

    best = None
    for order, (copy_cmd, paste_cmd) in enumerate(candidates):
        found = shutil.which(copy_cmd[0])
        if not found:
            continue
        key = (rank(found), order)
        if best is None or key < best[0]:
            best = (key, copy_cmd, paste_cmd, found)
    if best is None:
        raise ClipboardUnavailable("no clipboard mechanism found")
    _, copy_cmd, paste_cmd, found = best
    # Prefer the paste tool living next to the copy tool.
    sibling = os.path.join(os.path.dirname(found), paste_cmd[0])
    if os.path.isfile(sibling) and os.access(sibling, os.X_OK):
        paste_cmd = [sibling] + paste_cmd[1:]
    elif not shutil.which(paste_cmd[0]):
        paste_cmd = None
    return [found] + copy_cmd[1:], paste_cmd


def clipboard_copy(text):
    copy_cmd, _ = _clipboard_commands()
    try:
        proc = subprocess.run(copy_cmd, input=text.encode("utf-8"),
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5,
                              start_new_session=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardUnavailable(str(exc))
    if proc.returncode != 0:
        raise ClipboardUnavailable("%s exited with status %d"
                                   % (copy_cmd[0], proc.returncode))


def clipboard_paste():
    """Return current clipboard text, or None when it cannot be read."""
    try:
        _, paste_cmd = _clipboard_commands()
    except ClipboardUnavailable:
        return None
    if not paste_cmd:
        return None
    try:
        proc = subprocess.run(paste_cmd, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=5,
                              start_new_session=True)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace")


def clear_clipboard_if_unchanged(value):
    current = clipboard_paste()
    if current is not None and current.rstrip("\r\n") != value.rstrip("\r\n"):
        out("Clipboard content was changed by another application; "
            "it was left untouched.")
        return False
    try:
        clipboard_copy("")
    except ClipboardUnavailable as exc:
        out("Error: could not clear the clipboard (%s)." % exc)
        return False
    out("Clipboard cleared.")
    return True


def copy_to_clipboard(label, value):
    if not value:
        out("Nothing to copy: the %s is empty." % label)
        return
    with _SigintFlag() as flag:
        try:
            clipboard_copy(value)
        except ClipboardUnavailable as exc:
            out("Error: could not copy %s: no clipboard mechanism is "
                "available (%s)." % (label, exc))
            return
        ttl = clipboard_ttl()
        out("Copied %s to clipboard." % label)
        out("The clipboard will be cleared in %g seconds (Ctrl-C to clear "
            "now)." % ttl)
        tty = sys.stdout.isatty()

        def tick(whole):
            msg = "Clearing clipboard in %d s..." % whole
            if tty:
                sys.stdout.write("\r\033[2K" + msg)
            else:
                sys.stdout.write(msg + "\n")
            sys.stdout.flush()

        interrupted = _wait(ttl, flag, tick)
        if tty:
            sys.stdout.write("\r\033[2K")
            sys.stdout.flush()
        if interrupted:
            out("Clearing the clipboard now.")
        clear_clipboard_if_unchanged(value)


def password_mask(password):
    length = secrets.choice(range(8, 21))
    while length == len(password):
        length = secrets.choice(range(8, 21))
    return "*" * length


def show_password(password):
    if not password:
        out("Nothing to show: the password is empty.")
        return
    tty = sys.stdout.isatty()
    with _SigintFlag() as flag:
        delay = hide_delay()
        out("Password: %s" % password)
        out("(hidden in %g seconds, Ctrl-C to hide now)" % delay)
        _wait(delay, flag)
        mask = password_mask(password)
        if tty:
            # Move up two lines, overwrite the cleartext password, restore.
            sys.stdout.write("\033[2A\r\033[2KPassword: %s\n\033[2K" % mask)
            sys.stdout.flush()
            out("Password hidden.")
        else:
            out("Password: %s" % mask)
            out("Password hidden.")


_LAST_SUGGESTION = [None]


def generate_password(length=SUGGEST_LENGTH):
    while True:
        pwd = "".join(secrets.choice(SUGGEST_ALPHABET) for _ in range(length))
        if (any(c.islower() for c in pwd) and any(c.isupper() for c in pwd)
                and any(c.isdigit() for c in pwd)
                and any(not c.isalnum() for c in pwd)
                and pwd != _LAST_SUGGESTION[0]):
            _LAST_SUGGESTION[0] = pwd
            return pwd


def read_password_with_suggestion(prompt):
    out("Suggested generated password -> %s" % generate_password())
    return read_secret(prompt)


# --------------------------------------------------------------------------- #
# Flows
# --------------------------------------------------------------------------- #
class QuitProgram(Exception):
    pass


def setup():
    while True:
        banner()
        out("Hello and welcome! Let's set up your new vault.")
        out("Choose a master key (at least %d characters)." % MIN_KEY_LEN)
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LEN:
            out("Error: the master key must be at least %d characters long."
                % MIN_KEY_LEN)
            continue
        if key != confirm:
            out("Error: the master keys do not match.")
            continue
        break

    salt = secrets.token_bytes(16)
    salt_text = base64.b64encode(salt).decode("ascii")
    cfg = {"version": CONFIG_VERSION, "format": "pwv1",
           "kdf": "pbkdf2-sha256", "iterations": KDF_ITERATIONS,
           "salt": salt_text}
    old = _read_config_dict() or {}
    for setting in SETTING_KEYS.values():
        if setting in old:
            cfg[setting] = old[setting]
    for name, value in _CLI_OVERRIDES.items():
        cfg[SETTING_KEYS[name]] = value
    write_file_atomic(CONFIG_FILE, json.dumps(cfg, indent=2).encode("utf-8"))
    vault = Vault(derive_keys(key, salt), {"next_id": 1, "items": [],
                               "categories": [], "next_cat_id": 1})
    vault.save()
    out("Your vault has been created.")
    out("Your salt is: %s" % salt_text)
    out("Please write down this salt and keep it somewhere safe.")


def unlock():
    try:
        cfg = load_config()
        salt = base64.b64decode(cfg["salt"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        out("Error: the vault config file %s is missing or unreadable (%s). "
            "Cannot unlock the vault without it." % (CONFIG_FILE, exc))
        sys.exit(2)
    banner()
    for _ in range(MAX_ATTEMPTS):
        key = read_secret("Enter master key: ")
        try:
            return open_vault(key, salt)
        except (DecryptionError, ValueError):
            out("Error: invalid master key.")
    out("Too many failed attempts. The vault is locked: master key rejected.")
    sys.exit(1)


def confirm(prompt, header=""):
    """Yes/no prompt with a default of No. Returns True only for 'y'."""
    while True:
        answer = read_line("%s%s [y / n]: " % (header, prompt)).strip().lower()
        header = ""
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        out("Please answer 'y' or 'n' (Enter means n).")


def read_notes():
    out("Enter notes (finish with a blank line, max %d lines):"
        % MAX_NOTE_LINES)
    lines = []
    while True:
        try:
            line = read_line("")
        except EndOfInput:
            break
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def choose_category_id(vault, prompt="Category ID: "):
    """Show the category table then ask for an ID. Returns the matching
    category or None (empty / unknown input)."""
    print_category_table(vault)
    answer = read_line(prompt).strip()
    if answer.isdigit():
        return vault.get_category(int(answer))
    return None


def add_secret(vault):
    out("Add a new secret")
    category = None
    if vault.categories:
        cat = choose_category_id(
            vault, "Category ID (leave empty for no category): ")
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ", completions=vault.logins)
    password = read_password_with_suggestion("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    out("Secret saved with ID %d." % item_id)


# --------------------------------------------------------------------------- #
# Categories
# --------------------------------------------------------------------------- #
def category_add(vault):
    name = read_line("Category name: ").strip()
    if not name:
        out("Error: the category name cannot be empty.")
        return
    cat_id = vault.add_category(name)
    out("Category '%s' added with ID %d." % (name, cat_id))


def category_rename(vault):
    cat = choose_category_id(vault, "Category ID to rename: ")
    if cat is None:
        out("Error: unknown category ID.")
        return
    name = read_line("New category name: ").strip()
    if not name:
        out("Error: the category name cannot be empty.")
        return
    old = cat["name"]
    vault.rename_category(cat["id"], name)
    out("Category '%s' renamed to '%s'." % (old, name))


def category_delete(vault):
    cat = choose_category_id(vault, "Category ID to delete: ")
    if cat is None:
        out("Error: unknown category ID.")
        return
    used = vault.category_usage(cat["id"])
    if used:
        out("Error: cannot delete category '%s': it is in use (still "
            "assigned to %d secret(s)). Nothing was changed."
            % (cat["name"], used))
        return
    if confirm("Delete category '%s'?" % cat["name"]):
        vault.delete_category(cat["id"])
        out("Category '%s' deleted." % cat["name"])
    else:
        out("Category not deleted.")


def category_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        out("Categories")
        print_category_table(vault)
        out()
        choice = read_line(
            "(a) add category  |  (r) rename category  |  "
            "(d) delete category  |  (b) back: ").strip().lower()
        if choice == "a":
            category_add(vault)
        elif choice == "r":
            category_rename(vault)
        elif choice == "d":
            category_delete(vault)
        elif choice == "b":
            return
        else:
            out("Unknown option.")


# --------------------------------------------------------------------------- #
# Editing
# --------------------------------------------------------------------------- #
EDIT_FIELDS = {
    "c": "category", "category": "category",
    "n": "name", "name": "name",
    "u": "url", "url": "url",
    "l": "login", "login": "login",
    "p": "password", "password": "password",
    "o": "notes", "t": "notes", "notes": "notes", "note": "notes",
    "1": "category", "2": "name", "3": "url", "4": "login",
    "5": "password", "6": "notes",
}
FIELD_LABELS = {"name": "Name", "url": "URL", "login": "Login",
                "password": "Password", "notes": "Notes"}


def edit_category(vault, item):
    current = vault.category_name(item.get("category"))
    out("Current category: %s" % (current if current else "Empty!"))
    if not vault.categories:
        print_category_table(vault)
        return False
    cat = choose_category_id(vault, "New category ID: ")
    if cat is None:
        out("Unknown category ID. Nothing changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    out("Category updated to '%s'." % cat["name"])
    return True


def edit_secret(vault, item):
    """Edit menu. Returns after a successful edit or when the user backs out."""
    while True:
        out()
        out("Edit menu:")
        out("(c)ategory  |  (n)ame  |  (u)rl  |  (l)ogin  |  (p)assword  |  "
            "n(o)tes  |  (b)ack")
        choice = read_line("Choose what you would like to edit: "
                           ).strip().lower()
        if choice in ("b", "back", "q", "0", ""):
            return
        field = EDIT_FIELDS.get(choice)
        if field is None:
            out("Unknown option.")
            continue
        if field == "category":
            if edit_category(vault, item):
                return
            continue
        label = FIELD_LABELS[field]
        if field == "password":
            out("Current password: %s" % item.get("password", ""))
            item["password"] = read_password_with_suggestion("New password: ")
        elif field == "notes":
            out("Current notes:")
            out(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
        else:
            out("Current %s: %s" % (field, item.get(field, "")))
            item[field] = read_line("New %s: " % field)
        vault.save()
        out("%s updated." % label)
        return


def delete_secret(vault, item):
    if confirm("Delete secret '%s'?" % item.get("name", "")):
        vault.delete_item(item["id"])
        out("Secret '%s' deleted." % item.get("name", ""))
        return True
    out("Secret not deleted.")
    return False


COPY_FIELDS = {"l": "login", "p": "password", "u": "url"}
COPY_LABELS = {"login": "login", "password": "password", "url": "URL"}


def item_view(vault, item):
    redraw = True
    while True:
        if redraw:
            clear_screen()
            compact_banner()
        else:
            out()
        redraw = True
        print_table([item], vault)
        out()
        notes = item.get("notes") or ""
        if notes:
            out("Notes:")
            out(notes)
        else:
            out("Notes: Empty!")
        out()
        copy_opts = []
        if item.get("login"):
            copy_opts.append("(l)ogin")
        if item.get("password"):
            copy_opts.append("(p)assword")
        if item.get("url"):
            copy_opts.append("(u)rl")
        parts = []
        if copy_opts:
            parts.append("copy: " + " ".join(copy_opts))
        if item.get("password"):
            parts.append("(o) show password")
        parts.append("(e)dit  |  (d)elete  |  (s)earch  |  (b)ack to vault")
        choice = read_line("  |  ".join(parts) + ": ").strip().lower()
        if choice in COPY_FIELDS:
            field = COPY_FIELDS[choice]
            if not item.get(field):
                # Action not offered for this item: treat it as unknown and
                # stay in the item view.
                out("Unknown option.")
                redraw = False
                continue
            copy_to_clipboard(COPY_LABELS[field], item.get(field) or "")
            redraw = False
            continue
        if choice == "o" and not item.get("password"):
            out("Unknown option.")
            redraw = False
            continue
        if choice == "o":
            show_password(item.get("password") or "")
            redraw = False
            continue
        if choice == "s":
            return "search"
        if choice == "q":
            raise QuitProgram()
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if delete_secret(vault, item):
                return None
            continue
        return None


def search(vault):
    """Run the search prompt. Returns None to go back to the menu."""
    while True:
        out("(s)earch  (a)dd  (b)ack  (q)uit")
        query = read_line("Enter search query: ", completions=vault.names)
        short = query.strip().lower()
        if len(query.strip()) == 1 and short in ("s", "a", "b", "q"):
            if short == "s":
                continue
            if short == "a":
                add_secret(vault)
                return None
            if short == "b":
                return None
            raise QuitProgram()
        if query.strip() == "":
            out("The search query is empty.")
            return None

        results = None
        if query.strip().isdigit():
            item = vault.get(int(query.strip()))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.search(query)

        if not results:
            out("No results found.")
            return None
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = read_line("Choose a result by Item ID: ").strip()
            selected = None
            if choice.isdigit():
                for r in results:
                    if r["id"] == int(choice):
                        selected = r
                        break
            if selected is None:
                return None
        if item_view(vault, selected) == "search":
            continue
        return None


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        out("%d saved in the vault" % len(vault.items))
        out("(s)earch  |  show (all)  |  (a)dd  |  (cat)egories  |  "
            "(l)ock  |  (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
        if choice == "l":
            raise ManualLock()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.sorted_items(), vault)
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)
        else:
            out("Unknown option.")


# --------------------------------------------------------------------------- #
# Import / export
# --------------------------------------------------------------------------- #
SUPPORTED_FORMATS = ("json",)
EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")


def export_vault(vault, path):
    records = []
    for item in vault.sorted_items():
        records.append({
            "name": item.get("name") or "",
            "url": item.get("url") or "",
            "login": item.get("login") or "",
            "password": item.get("password") or "",
            "notes": item.get("notes") or "",
            "category": vault.category_name(item.get("category")),
        })
    data = json.dumps(records, indent=2, ensure_ascii=False) + "\n"
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(data)
    except OSError as exc:
        out("Error: could not write export file %s (%s)." % (path, exc))
        return 1
    out("%d items have been exported to %s." % (len(records), path))
    return 0


def _field_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def import_vault(vault, path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        out("Error: could not open import file %s (%s)." % (path, exc))
        return 1
    try:
        records = json.loads(raw)
    except ValueError as exc:
        out("Error: invalid JSON in import file %s (%s). Nothing was "
            "imported." % (path, exc))
        return 1
    if not isinstance(records, list):
        out("Error: the import file %s must contain a JSON array. Nothing "
            "was imported." % path)
        return 1
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            out("Error: element %d of the import file %s is not a JSON "
                "object. Nothing was imported." % (idx + 1, path))
            return 1
    entries = []
    for rec in records:
        entries.append({k: _field_text(rec.get(k)) for k in EXPORT_FIELDS})

    out("The following items will be imported:")
    if entries:
        _render(["Name", "URL", "Login", "Category"],
                [[e["name"], e["url"], e["login"], e["category"]]
                 for e in entries])
    else:
        out("Empty!")
    if not confirm("Import these %d items?" % len(entries)):
        out("Import cancelled. Nothing was imported.")
        return 0

    by_name = {}
    for cat in vault.sorted_categories():
        by_name.setdefault(cat["name"], cat["id"])
    data = vault.data
    for e in entries:
        cat_id = None
        cat_name = e["category"].strip()
        if cat_name:
            if cat_name not in by_name:
                new_id = data.get("next_cat_id", 1)
                data["next_cat_id"] = new_id + 1
                vault.categories.append({"id": new_id, "name": cat_name})
                by_name[cat_name] = new_id
            cat_id = by_name[cat_name]
        item_id = data["next_id"]
        data["next_id"] = item_id + 1
        vault.items.append({
            "id": item_id, "name": e["name"], "url": e["url"],
            "login": e["login"], "password": e["password"],
            "notes": e["notes"], "category": cat_id,
        })
    vault.save()
    out("%d items have been imported." % len(entries))
    return 0


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
class ArgError(Exception):
    pass


def _number(flag, raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ArgError("option %s expects a number, got '%s'"
                           % (flag, raw))
        if value != value or value in (float("inf"), float("-inf")):
            raise ArgError("option %s expects a number, got '%s'"
                           % (flag, raw))
    return value


def parse_args(argv):
    opts = {"t": None, "p": None, "a": None, "v": None, "c": None,
            "i": None, "x": None, "f": "json"}
    opts_bool = {"e": False, "k": False}
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-h", "--help"):
            opts["help"] = True
            idx += 1
            continue
        if arg in ("-e", "--erase"):
            opts_bool["e"] = True
            idx += 1
            continue
        if arg in ("-k", "--change-key"):
            opts_bool["k"] = True
            idx += 1
            continue
        if (len(arg) > 2 and arg[0] == "-" and arg[1] != "-"
                and all(ch in opts_bool for ch in arg[1:])):
            for ch in arg[1:]:
                opts_bool[ch] = True
            idx += 1
            continue
        if len(arg) >= 2 and arg[0] == "-" and arg[1] in opts:
            flag = arg[1]
            if len(arg) > 2:
                value = arg[2:]
                if value.startswith("="):
                    value = value[1:]
                idx += 1
            else:
                if idx + 1 >= len(argv):
                    raise ArgError("option -%s requires a value" % flag)
                value = argv[idx + 1]
                idx += 2
            if flag in ("t", "p", "a"):
                value = _number("-" + flag, value)
            opts[flag] = value
            continue
        raise ArgError("unrecognized argument '%s'" % arg)
    opts.update(opts_bool)
    return opts


USAGE = """usage: pwd_manager.py [-t N] [-p N] [-a N] [-v PATH] [-c PATH]
                      [-i FILE | -x FILE] [-f FORMAT] [-e] [-k]

  -t N       clipboard auto-clear seconds (default 15)
  -p N       password hide delay in seconds (default 5)
  -a N       auto-lock seconds (default 900)
  -v PATH    custom vault payload path
  -c PATH    custom metadata (config) path
  -i FILE    import secrets from FILE and exit
  -x FILE    export secrets to FILE and exit
  -f FORMAT  import/export file format (only 'json', the default)
  -e         erase the vault and its config file, then exit
  -k         show how to change the master key, then exit"""


CHANGE_KEY_ADVICE = """Changing the master key
-----------------------
The master key of an existing vault cannot be changed in place.
To use a new master key:
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired key (for example with new paths,
     or after moving/erasing the old vault):
       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH
  3. Import that JSON into the new vault:
       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH -i backup.json
  4. Delete backup.json securely once you have checked the new vault: it
     contains your secrets in clear text.
Nothing was changed."""


def erase_vault():
    header = ("Vault file:  %s\nConfig file: %s\n"
              "Warning: erasing permanently deletes the vault and its config "
              "file. This cannot be undone.\n" % (VAULT_FILE, CONFIG_FILE))
    if not confirm("Erase the vault?", header):
        out("Erase cancelled. Nothing was deleted.")
        return 0
    targets = [p for p in (VAULT_FILE, CONFIG_FILE) if os.path.exists(p)]
    failed = False
    for path in targets:
        try:
            os.remove(path)
        except OSError as exc:
            out("Error: could not delete %s (%s)." % (path, exc))
            failed = True
    if failed:
        return 1
    out("The vault and config files have been erased.")
    return 0


def integrity_ok():
    if os.path.exists(VAULT_FILE) and not os.path.exists(CONFIG_FILE):
        out("Error: the vault file %s exists but the config file %s is "
            "missing. The config file is required to unlock the vault. "
            "Please restore the config file from a backup."
            % (VAULT_FILE, CONFIG_FILE))
        return False
    return True


def _apply_paths(opts):
    global VAULT_FILE, CONFIG_FILE
    if (not opts["v"] and not os.path.exists(VAULT_FILE)
            and os.path.exists(LEGACY_VAULT_FILE)):
        # Vaults created by older versions used a different payload name.
        try:
            os.replace(LEGACY_VAULT_FILE, VAULT_FILE)
        except OSError:
            VAULT_FILE = LEGACY_VAULT_FILE
    if opts["v"]:
        VAULT_FILE = os.path.abspath(os.path.expanduser(opts["v"]))
    if opts["c"]:
        CONFIG_FILE = os.path.abspath(os.path.expanduser(opts["c"]))
    for path in (VAULT_FILE, CONFIG_FILE):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)


def _apply_ttls(opts):
    if opts["t"] is not None:
        _CLI_OVERRIDES["clipboard"] = opts["t"]
        out("Clipboard auto-clear set to %s seconds." % opts["t"])
    if opts["p"] is not None:
        _CLI_OVERRIDES["hide"] = opts["p"]
        out("Password hide delay set to %s seconds." % opts["p"])
    if opts["a"] is not None:
        _CLI_OVERRIDES["autolock"] = opts["a"]
        out("Auto-lock set to %s seconds." % opts["a"])
    persist_settings()


def run_menu():
    vault = unlock()
    while True:
        _AUTO_LOCK["seconds"] = auto_lock_seconds()
        _AUTO_LOCK["active"] = True
        try:
            main_menu(vault)
        except VaultLocked:
            _AUTO_LOCK["active"] = False
            out()
            out("The vault was locked after %g seconds of inactivity."
                % _AUTO_LOCK["seconds"])
            vault = None
            vault = unlock()
        except ManualLock:
            _AUTO_LOCK["active"] = False
            out("The vault has been locked.")
            vault = None
            vault = unlock()
        finally:
            _AUTO_LOCK["active"] = False


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        opts = parse_args(argv)
    except ArgError as exc:
        out("Error: %s" % exc)
        out(USAGE)
        return 2
    if opts.get("help"):
        out(USAGE)
        return 0
    if opts["k"]:
        out(CHANGE_KEY_ADVICE)
        return 0
    if opts["i"] and opts["x"]:
        out("Error: import (-i) and export (-x) cannot be used together.")
        return 2
    one_shot = opts["i"] or opts["x"]
    if one_shot and str(opts["f"]).strip().lower() not in SUPPORTED_FORMATS:
        out("Error: unsupported file format '%s'. Only 'json' is supported."
            % opts["f"])
        return 2
    try:
        _apply_paths(opts)
    except OSError as exc:
        out("Error: could not create the vault directories (%s)." % exc)
        return 2
    if opts["e"]:
        try:
            return erase_vault()
        except (EndOfInput, KeyboardInterrupt):
            out()
            out("Erase cancelled. Nothing was deleted.")
            return 1
    if not integrity_ok():
        return 2
    try:
        _apply_ttls(opts)
        if opts["i"]:
            out("Warning: importing will add secrets to your vault. Please "
                "back up your vault before continuing.")
        if not os.path.exists(VAULT_FILE):
            setup()
        if opts["x"]:
            vault = unlock()
            return export_vault(vault, opts["x"])
        if opts["i"]:
            vault = unlock()
            return import_vault(vault, opts["i"])
        run_menu()
    except QuitProgram:
        out("Goodbye!")
    except (EndOfInput, KeyboardInterrupt):
        out()
        out("Goodbye!")
        if one_shot:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
