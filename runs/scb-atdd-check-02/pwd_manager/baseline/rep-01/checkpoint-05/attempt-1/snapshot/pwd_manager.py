#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import secrets as _secrets
import shutil
import signal
import string
import subprocess
import sys
import time

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

try:
    import pyperclip
except ImportError:  # pragma: no cover - optional dependency
    pyperclip = None

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
CLIPBOARD_TTL = 15
HIDE_DELAY = 5
AUTO_LOCK = 900
COLUMNS = ("Item", "Category", "Name", "URL", "Login")


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


_CUSTOM_PATHS = {"vault": None, "config": None}


def config_path():
    return _CUSTOM_PATHS["config"] or os.path.join(vault_dir(), "config.json")


def vault_path():
    return _CUSTOM_PATHS["vault"] or os.path.join(vault_dir(), "vault.enc")


def set_custom_paths(vault=None, config=None):
    if vault:
        _CUSTOM_PATHS["vault"] = os.path.abspath(os.path.expanduser(vault))
    if config:
        _CUSTOM_PATHS["config"] = os.path.abspath(os.path.expanduser(config))


def _ensure_parent(path, private=False):
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
        private = True
    if private:
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass


# --------------------------------------------------------------------------
# I/O helpers
# --------------------------------------------------------------------------

class QuitProgram(Exception):
    """Raised to leave the program cleanly (quit command or end of input)."""


def _stdin_is_tty():
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


try:
    import readline as _readline
except ImportError:  # pragma: no cover - platform without readline
    _readline = None

_READLINE_READY = False


def _setup_readline():
    global _READLINE_READY
    if _READLINE_READY or _readline is None:
        return
    _READLINE_READY = True
    try:
        # Complete on the whole line so names with spaces, '@', '#', '?' work.
        _readline.set_completer_delims("")
    except Exception:
        pass
    try:
        if "libedit" in (_readline.__doc__ or ""):
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
    except Exception:
        pass


def complete_candidates(text, candidates):
    """Return completion matches for `text` among `candidates`."""
    seen = []
    for c in candidates:
        if c and c not in seen:
            seen.append(c)
    matches = [c for c in seen if c.startswith(text)]
    if not matches:
        low = text.lower()
        matches = [c for c in seen if c.lower().startswith(low)]
    if not matches and text:
        low = text.lower()
        matches = [c for c in seen if low in c.lower()]
        if len(matches) > 1:
            # Readline would shrink the input to the common prefix; avoid that.
            matches = [c for c in matches if c.lower().startswith(low)] or []
    return sorted(matches)


def _make_completer(candidates):
    state_cache = {}

    def completer(text, state):
        if state == 0 or "matches" not in state_cache:
            try:
                line = _readline.get_line_buffer()
            except Exception:
                line = text
            # With empty delimiters text == whole line; be robust anyway.
            base = line if len(line) >= len(text) else text
            prefix = base[: len(base) - len(text)]
            state_cache["matches"] = [
                m[len(prefix):] for m in complete_candidates(base, candidates)
                if m.startswith(prefix)
            ] if prefix else complete_candidates(text, candidates)
        matches = state_cache["matches"]
        return matches[state] if state < len(matches) else None

    return completer


class AutoLocked(Exception):
    """Raised when the auto-lock idle period expires."""


class ManualLock(Exception):
    """Raised when the user locks the vault from the main menu."""


_ACTIVITY = {"armed": False, "last": 0.0}


def arm_auto_lock(armed=True):
    _ACTIVITY["armed"] = armed
    _ACTIVITY["last"] = time.monotonic()


def touch_activity():
    """Record a successful user interaction (resets the inactivity timer)."""
    _ACTIVITY["last"] = time.monotonic()


def _remaining_idle():
    """Seconds left before auto-lock, or None when auto-lock is inactive."""
    if not _ACTIVITY["armed"]:
        return None
    limit = auto_lock_seconds()
    if not limit or limit <= 0:
        return None
    return limit - (time.monotonic() - _ACTIVITY["last"])


def _check_auto_lock():
    remaining = _remaining_idle()
    _ACTIVITY["last"] = time.monotonic()
    if remaining is not None and remaining < 0:
        _ACTIVITY["armed"] = False
        raise AutoLocked()


def _alarm_handler(signum, frame):
    _ACTIVITY["armed"] = False
    raise AutoLocked()


def _timed_read(reader):
    """Run `reader()`; raise AutoLocked as soon as the idle timeout expires."""
    remaining = _remaining_idle()
    if remaining is not None and remaining <= 0:
        _ACTIVITY["armed"] = False
        raise AutoLocked()
    use_alarm = remaining is not None and hasattr(signal, "setitimer")
    old = None
    if use_alarm:
        try:
            old = signal.signal(signal.SIGALRM, _alarm_handler)
            signal.setitimer(signal.ITIMER_REAL, max(remaining, 0.001))
        except (ValueError, OSError):  # not in main thread, etc.
            use_alarm = False
    try:
        return reader()
    finally:
        if use_alarm:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old or signal.SIG_DFL)


def prompt(text, completions=None):
    """Read a visible line of input. Raises QuitProgram on EOF."""
    line = _timed_read(lambda: _prompt_raw(text, completions))
    _check_auto_lock()
    return line


def _prompt_raw(text, completions=None):
    if _readline is not None and _stdin_is_tty() and sys.stdout.isatty():
        _setup_readline()
        old = _readline.get_completer()
        _readline.set_completer(_make_completer(list(completions))
                                if completions else None)
        try:
            return input(text)
        except EOFError:
            sys.stdout.write("\n")
            raise QuitProgram()
        finally:
            _readline.set_completer(old)
    sys.stdout.write(text)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        sys.stdout.write("\n")
        raise QuitProgram()
    return line.rstrip("\r\n")


def prompt_hidden(text):
    """Read a hidden line of input when possible; fall back to plain input."""
    if _stdin_is_tty():
        def reader():
            try:
                return getpass.getpass(text)
            except EOFError:
                raise QuitProgram()
        line = _timed_read(reader)
        _check_auto_lock()
        return line
    return prompt(text)


def _env_seconds(names, default):
    for name in names:
        raw = os.environ.get(name)
        if raw is None or raw.strip() == "":
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if value >= 0:
            return value
    return default


# Runtime settings: command-line flags override persisted settings, which
# override environment variables, which override built-in defaults.
_RUNTIME_SETTINGS = {}
SETTING_KEYS = ("clipboard_ttl", "hide_delay", "auto_lock")


def _persisted_settings():
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        settings = data.get("settings", {})
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def _setting(key, env_names, default):
    if key in _RUNTIME_SETTINGS:
        return _RUNTIME_SETTINGS[key]
    value = _persisted_settings().get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return _env_seconds(env_names, default)


def save_settings(updates):
    """Apply settings now and persist them to the active config file."""
    _RUNTIME_SETTINGS.update(updates)
    path = config_path()
    if not os.path.exists(path):
        return True  # persisted by write_config() when the vault is created
    if True:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return False
        except (OSError, ValueError):
            return False  # never overwrite an unreadable config
    settings = data.get("settings")
    if not isinstance(settings, dict):
        settings = {}
    settings.update(updates)
    data["settings"] = settings
    try:
        _ensure_parent(path)
        _atomic_write(path, json.dumps(data, indent=2).encode("utf-8"))
    except OSError:
        return False
    return True


def clipboard_ttl():
    return _setting("clipboard_ttl", ("VAULT_CLIPBOARD_TTL",
                                      "PWD_MANAGER_CLIPBOARD_TTL",
                                      "CLIPBOARD_TTL"), CLIPBOARD_TTL)


def hide_delay():
    return _setting("hide_delay", ("VAULT_HIDE_DELAY", "PWD_MANAGER_HIDE_DELAY",
                                   "HIDE_DELAY", "PASSWORD_HIDE_DELAY"),
                    HIDE_DELAY)


def auto_lock_seconds():
    return _setting("auto_lock", ("VAULT_AUTO_LOCK", "PWD_MANAGER_AUTO_LOCK",
                                  "AUTO_LOCK"), AUTO_LOCK)


# --------------------------------------------------------------------------
# Clipboard
# --------------------------------------------------------------------------

class ClipboardError(Exception):
    pass


def _clipboard_commands():
    """(copy_cmd, paste_cmd) pairs available on this system."""
    cands = []
    if sys.platform == "darwin":
        cands.append((["pbcopy"], ["pbpaste"]))
    if sys.platform.startswith("win"):
        cands.append((["clip"], ["powershell", "-NoProfile", "-Command",
                                 "Get-Clipboard"]))
    if os.environ.get("WAYLAND_DISPLAY"):
        cands.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    cands.append((["xclip", "-selection", "clipboard"],
                   ["xclip", "-selection", "clipboard", "-o"]))
    cands.append((["xsel", "--clipboard", "--input"],
                   ["xsel", "--clipboard", "--output"]))
    if not os.environ.get("WAYLAND_DISPLAY"):
        cands.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    if sys.platform != "darwin":
        cands.append((["pbcopy"], ["pbpaste"]))
    return [c for c in cands if shutil.which(c[0][0]) and shutil.which(c[1][0])]


def _cmd_copy(text):
    errors = []
    for copy_cmd, _ in _clipboard_commands():
        try:
            subprocess.run(copy_cmd, input=text.encode("utf-8"), check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5)
            return
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(str(exc))
    raise ClipboardError("no clipboard mechanism is available")


def _cmd_paste():
    for _, paste_cmd in _clipboard_commands():
        try:
            out = subprocess.run(paste_cmd, check=True, capture_output=True,
                                 timeout=5).stdout
            return out.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            continue
    raise ClipboardError("no clipboard mechanism is available")


def clipboard_copy(text):
    if pyperclip is not None:
        try:
            pyperclip.copy(text)
            return
        except Exception:
            pass
    _cmd_copy(text)


def clipboard_paste():
    if pyperclip is not None:
        try:
            return pyperclip.paste()
        except Exception:
            pass
    return _cmd_paste()


def clear_clipboard_if_unchanged(value):
    """Clear the clipboard unless its content differs from `value`."""
    try:
        current = clipboard_paste()
    except Exception:
        current = None
    if current and current.rstrip("\r\n") != value.rstrip("\r\n"):
        print("Clipboard was changed by another application; left untouched.")
        return False
    try:
        clipboard_copy("")
    except Exception:
        print("Error: could not clear the clipboard.")
        return False
    print("Clipboard cleared.")
    return True


def _countdown(seconds, label):
    """Wait `seconds`, showing a countdown. KeyboardInterrupt propagates."""
    tty = sys.stdout.isatty()
    seconds = max(0, seconds)
    end = time.monotonic() + seconds
    if not tty:
        print("%s in %s seconds..." % (label, _fmt_secs(seconds)))
        sys.stdout.flush()
    while True:
        left = end - time.monotonic()
        if left <= 0:
            break
        if tty:
            sys.stdout.write("\r\033[K%s in %d seconds... (Ctrl-C to do it now)"
                             % (label, int(left + 0.999)))
            sys.stdout.flush()
        time.sleep(min(1.0, left) if tty else left)
    if tty:
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()


def _fmt_secs(value):
    return str(int(value)) if float(value).is_integer() else str(value)


def copy_to_clipboard(label, value):
    try:
        clipboard_copy(value)
    except Exception:
        print("Error: no clipboard mechanism is available; could not copy the %s."
              % label)
        return
    print("%s copied to the clipboard." % (label[0].upper() + label[1:]))
    try:
        _countdown(clipboard_ttl(), "Clearing the clipboard")
    except KeyboardInterrupt:
        if sys.stdout.isatty():
            sys.stdout.write("\r\033[K")
        else:
            print()
    clear_clipboard_if_unchanged(value)
    touch_activity()


# --------------------------------------------------------------------------
# Password reveal / suggestion
# --------------------------------------------------------------------------

def password_mask(password):
    length = len(password)
    choices = [n for n in range(10, 21) if n != length]
    return "*" * _secrets.choice(choices)


def show_password(password):
    tty = sys.stdout.isatty()
    line = "Password: %s" % password
    if tty:
        sys.stdout.write(line)
        sys.stdout.flush()
    else:
        print(line)
        print("Hiding the password in %s seconds..." % _fmt_secs(hide_delay()))
        sys.stdout.flush()
    try:
        time.sleep(max(0, hide_delay()))
    except KeyboardInterrupt:
        pass
    masked = "Password: %s" % password_mask(password)
    if tty:
        sys.stdout.write("\r\033[K%s\n" % masked)
    else:
        print(masked)
    print("Password hidden.")
    sys.stdout.flush()
    touch_activity()


_SUGGEST_ALPHABET = (string.ascii_letters + string.digits + "!@#$%^&*-_=+?")
_LAST_SUGGESTION = None


def generate_password(length=20):
    global _LAST_SUGGESTION
    while True:
        pwd = "".join(_secrets.choice(_SUGGEST_ALPHABET) for _ in range(length))
        if (any(c.islower() for c in pwd) and any(c.isupper() for c in pwd)
                and any(c.isdigit() for c in pwd)
                and any(not c.isalnum() for c in pwd)
                and pwd != _LAST_SUGGESTION):
            _LAST_SUGGESTION = pwd
            return pwd


def prompt_password(text):
    print("Suggested password (generated password): %s" % generate_password())
    return prompt_hidden(text)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def show_banner():
    line = "=" * 44
    print(line)
    print("          Vault Password Manager")
    print(line)


def show_compact_banner():
    print("== Vault Password Manager ==")


# --------------------------------------------------------------------------
# Crypto / storage
# --------------------------------------------------------------------------

def derive_key(master_key, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data


def write_config(salt):
    data = {"settings": dict(_persisted_settings(), **_RUNTIME_SETTINGS)}
    data.update({
        "version": CONFIG_VERSION,
        "format": "fernet-pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": salt.hex(),
    })
    if not data["settings"]:
        del data["settings"]
    _ensure_parent(config_path(), private=True)
    _atomic_write(config_path(), json.dumps(data, indent=2).encode("utf-8"))


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class Vault:
    def __init__(self, fernet, data):
        self._fernet = fernet
        self.data = data

    @classmethod
    def create(cls, master_key, salt):
        fernet = Fernet(derive_key(master_key, salt))
        vault = cls(fernet, {"version": CONFIG_VERSION, "next_id": 1, "secrets": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master_key, salt, iterations=KDF_ITERATIONS):
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                         iterations=iterations)
        key = base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))
        fernet = Fernet(key)
        with open(vault_path(), "rb") as fh:
            token = fh.read()
        try:
            plain = fernet.decrypt(token)
        except InvalidToken:
            return None
        return cls(fernet, json.loads(plain.decode("utf-8")))

    def save(self):
        payload = json.dumps(self.data).encode("utf-8")
        _ensure_parent(vault_path(), private=True)
        _atomic_write(vault_path(), self._fernet.encrypt(payload))

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def count(self):
        return len(self.data["secrets"])

    # ---- categories -----------------------------------------------------

    @property
    def categories(self):
        return sorted(self.data.setdefault("categories", []), key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.data.setdefault("categories", []):
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text):
        text = (text or "").strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        if cat_id is None:
            return ""
        cat = self.get_category(cat_id)
        return cat["name"] if cat else ""

    def add_category(self, name):
        new_id = self.data.get("next_category_id", 1)
        self.data.setdefault("categories", []).append({"id": new_id, "name": name})
        self.data["next_category_id"] = new_id + 1
        self.save()
        return new_id

    def rename_category(self, cat_id, name):
        cat = self.get_category(cat_id)
        cat["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.data["secrets"])

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.data.get("categories", [])
                                   if c["id"] != cat_id]
        self.save()

    # ---- secrets --------------------------------------------------------

    def delete(self, secret_id):
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != secret_id]
        self.save()

    def add(self, name, url, login, password, notes, category=None):
        new_id = self.data.get("next_id", 1)
        self.data["secrets"].append({
            "id": new_id,
            "category": category,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        })
        self.data["next_id"] = new_id + 1
        self.save()
        return new_id

    def get(self, secret_id):
        for item in self.data["secrets"]:
            if item["id"] == secret_id:
                return item
        return None

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [
            s for s in self.secrets
            if query in s.get("name", "")
            or query in s.get("url", "")
            or query in s.get("login", "")
        ]


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def _render(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(sep)
    print(fmt(columns))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


def print_table(items, vault=None):
    items = sorted(items, key=lambda s: s["id"])
    if not items:
        print("Empty!")
        return
    rows = [(str(s["id"]),
             vault.category_name(s.get("category")) if vault else "",
             s.get("name", ""), s.get("url", ""), s.get("login", ""))
            for s in items]
    _render(COLUMNS, rows)


def print_categories(vault):
    cats = vault.categories
    if not cats:
        print("Empty!")
        return
    _render(("ID", "Category"), [(str(c["id"]), c["name"]) for c in cats])


def confirm(text):
    """Yes/no prompt, default No. Returns True only for 'y'."""
    while True:
        answer = prompt("%s [y / n] " % text).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print("Notes (submit a blank line to finish, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        line = prompt("")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Flows
# --------------------------------------------------------------------------

def run_setup():
    while True:
        show_banner()
        print("Hello and welcome! No vault was found, let's set one up.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = prompt_hidden("Enter a master key: ")
        confirm = prompt_hidden("Confirm the master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long."
                  % MIN_KEY_LENGTH)
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break

    salt = _secrets.token_bytes(16)
    write_config(salt)
    Vault.create(key, salt)
    print("Your vault has been created.")
    print("Config salt: %s" % salt.hex())
    print("Please write down this salt and keep it somewhere safe.")


def unlock(config):
    salt = bytes.fromhex(config["salt"])
    iterations = int(config.get("iterations", KDF_ITERATIONS))
    show_banner()
    for _ in range(MAX_ATTEMPTS):
        key = prompt_hidden("Enter your master key: ")
        vault = Vault.open(key, salt, iterations)
        if vault is not None:
            return vault
        print("Error: incorrect master key.")
    print("Too many failed attempts. The vault is locked; "
          "you need the correct master key to unlock it.")
    return None


def add_secret(vault):
    print("Add a new secret")
    category = None
    if vault.categories:
        print_categories(vault)
        cat = vault.find_category(prompt("Category ID (leave empty to skip): "))
        if cat is not None:
            category = cat["id"]
    name = prompt("Name: ")
    url = prompt("URL: ")
    logins = [s.get("login", "") for s in vault.secrets]
    login = prompt("Login: ", completions=logins)
    password = prompt_password("Password: ")
    notes = read_notes()
    new_id = vault.add(name, url, login, password, notes, category)
    print("Secret saved (ID %d)." % new_id)


EDIT_FIELDS = (
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
)


def edit_secret(vault, item):
    """Edit menu for a secret. Returns after a successful edit or on back."""
    while True:
        print("Edit secret %d:" % item["id"])
        print("  ".join("[%s] %s" % (k, label.lower()) for k, _, label in EDIT_FIELDS)
              + "  [b] back")
        choice = prompt("Field to edit: ").strip().lower()
        if choice in ("b", ""):
            return
        if choice == "q":
            raise QuitProgram()
        field = next((f for f in EDIT_FIELDS if f[0] == choice), None)
        if field is None:
            print("Unknown option.")
            continue
        _, key, label = field
        if key == "category":
            current = vault.category_name(item.get("category"))
            print("Current category: %s" % (current if current else "Empty!"))
            print_categories(vault)
            if not vault.categories:
                continue
            cat = vault.find_category(prompt("New category ID: "))
            if cat is None:
                print("Unknown category ID; nothing changed.")
                continue
            item["category"] = cat["id"]
        elif key == "notes":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
        elif key == "password":
            print("Current password: %s" % item.get("password", ""))
            item["password"] = prompt_password("New password: ")
        else:
            print("Current %s: %s" % (label, item.get(key, "")))
            item[key] = prompt("New %s: " % label)
        vault.save()
        print("%s updated." % label)
        return


COPY_FIELDS = (
    ("l", "login", "login"),
    ("p", "password", "password"),
    ("u", "url", "URL"),
)


def item_menu_text(item):
    parts = []
    # Render as "(l)ogin", "(p)assword", "(u)rl".
    copies = []
    for k, key, _ in COPY_FIELDS:
        if item.get(key):
            copies.append("(%s)%s" % (k, key[1:]))
    if copies:
        parts.append("Copy: " + " ".join(copies))
    if item.get("password"):
        parts.append("[o] show password")
    parts.append("[s] new search  [e] edit  [d] delete  [b] back to menu")
    return "\n" + "\n".join(parts) + ": "


def item_view(vault, item):
    """Show a single item. Returns an action: 'search' or 'menu'."""
    while True:
        clear_screen()
        print_table([item], vault)
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        choice = prompt(item_menu_text(item)).strip().lower()
        if choice == "s":
            return "search"
        if choice == "q":
            raise QuitProgram()
        if choice in ("l", "p", "u"):
            _, key, label = next(f for f in COPY_FIELDS if f[0] == choice)
            value = item.get(key) or ""
            if not value:
                print("Nothing to copy: the %s is empty." % label)
                continue
            copy_to_clipboard(label, value)
            continue
        if choice == "o":
            if not item.get("password"):
                print("Nothing to show: the password is empty.")
                continue
            show_password(item["password"])
            continue
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if confirm("Delete secret '%s'?" % item.get("name", "")):
                vault.delete(item["id"])
                print("Secret deleted.")
                return "menu"
            print("Secret kept.")
            continue
        return "menu"


def category_menu(vault):
    while True:
        clear_screen()
        print("Categories")
        print_categories(vault)
        choice = prompt("[a] add category  [r] rename category  "
                        "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = prompt("Category name: ").strip()
            if not name:
                print("Error: the category name is empty.")
                continue
            new_id = vault.add_category(name)
            print("Category '%s' added (ID %d)." % (name, new_id))
        elif choice == "r":
            print_categories(vault)
            cat = vault.find_category(prompt("Category ID to rename: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = prompt("New name: ").strip()
            if not name:
                print("Error: the category name is empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat["id"], name)
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            print_categories(vault)
            cat = vault.find_category(prompt("Category ID to delete: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: category '%s' is assigned to at least one secret "
                      "and cannot be deleted." % cat["name"])
                continue
            if confirm("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("Category kept.")
        else:
            print("Unknown option.")


def search_flow(vault):
    """Run the search prompt. Returns when control should go back to the menu."""
    while True:
        query = prompt("Enter search query ([s] new search, [a] add, "
                       "[b] back, [q] quit): ",
                       completions=[x.get("name", "") for x in vault.secrets])
        if len(query) == 1:
            short = query.lower()
            if short == "s":
                continue
            if short == "a":
                add_secret(vault)
                return
            if short == "q":
                raise QuitProgram()
            if short == "b":
                return
        if query == "":
            print("The search query is empty.")
            return

        results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = prompt("Choose a result by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        show_compact_banner()
        print("%d saved in the vault" % vault.count())
        print("[s] search   [all] show all   [a] add   [cat] categories   "
              "[l] lock   [q] quit")
        choice = prompt("> ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.secrets, vault)
            search_flow(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)
        elif choice == "l":
            raise ManualLock()
        elif choice == "q":
            raise QuitProgram()
        else:
            print("Unknown option.")


# --------------------------------------------------------------------------
# Import / export
# --------------------------------------------------------------------------

EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return json.dumps(value)
    return json.dumps(value)


def export_vault(vault, path):
    records = []
    for item in vault.secrets:
        records.append({
            "name": item.get("name", "") or "",
            "url": item.get("url", "") or "",
            "login": item.get("login", "") or "",
            "password": item.get("password", "") or "",
            "notes": item.get("notes", "") or "",
            "category": vault.category_name(item.get("category")),
        })
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: could not write the export file %s: %s"
              % (path, exc.strerror or exc))
        return 1
    print("%d items have been exported to %s." % (len(records), path))
    return 0


def _read_import_file(path):
    """Return a list of normalized records, or None after printing an error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        print("Error: could not open the import file %s: %s" % (path, reason))
        return None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print("Error: the import file %s is not valid JSON: %s" % (path, exc))
        return None
    if not isinstance(data, list):
        print("Error: the import file %s must contain a JSON array of objects."
              % path)
        return None
    records = []
    for index, element in enumerate(data, 1):
        if not isinstance(element, dict):
            print("Error: element %d of the import file %s is not a JSON object; "
                  "nothing was imported." % (index, path))
            return None
        records.append({f: _as_text(element.get(f)) for f in EXPORT_FIELDS})
    return records


def import_vault(vault, path):
    records = _read_import_file(path)
    if records is None:
        return 1
    rows = [(r["name"], r["url"], r["login"], r["category"]) for r in records]
    if rows:
        _render(("Name", "URL", "Login", "Category"), rows)
    else:
        print("Empty!")
    if not confirm("Import these %d items?" % len(records)):
        print("Import cancelled; nothing was changed.")
        return 0
    by_name = {}
    for cat in vault.categories:
        by_name.setdefault(cat["name"], cat["id"])
    data = vault.data
    data.setdefault("categories", [])
    for rec in records:
        cat_name = rec["category"].strip()
        cat_id = None
        if cat_name:
            cat_id = by_name.get(cat_name)
            if cat_id is None:
                cat_id = data.get("next_category_id", 1)
                data["categories"].append({"id": cat_id, "name": cat_name})
                data["next_category_id"] = cat_id + 1
                by_name[cat_name] = cat_id
        new_id = data.get("next_id", 1)
        data["secrets"].append({
            "id": new_id,
            "category": cat_id,
            "name": rec["name"],
            "url": rec["url"],
            "login": rec["login"],
            "password": rec["password"],
            "notes": rec["notes"],
        })
        data["next_id"] = new_id + 1
    vault.save()  # single atomic write: all records or none
    print("%d items have been imported." % len(records))
    return 0


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

class ArgError(Exception):
    pass


def _number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ArgError("invalid number: %r" % text)
    if value != value or value in (float("inf"), float("-inf")):
        raise ArgError("invalid number: %r" % text)
    return int(value) if value.is_integer() else value


_FLAG_NAMES = {
    "-t": "clipboard_ttl", "-p": "hide_delay", "-a": "auto_lock",
    "-v": "vault", "-c": "config", "-i": "import", "-x": "export",
    "-f": "format",
}
_LONG_FLAGS = {
    "--clipboard-ttl": "-t", "--hide-delay": "-p", "--auto-lock": "-a",
    "--vault": "-v", "--config": "-c", "--import": "-i", "--export": "-x",
    "--format": "-f",
}
_BOOL_FLAGS = {"-e": "erase", "--erase": "erase",
               "-k": "change_key", "--change-key": "change_key"}
USAGE = ("usage: pwd_manager.py [-t SECONDS] [-p SECONDS] [-a SECONDS] "
         "[-v PATH] [-c PATH] [-i FILE | -x FILE | -e | -k] [-f json]")


def print_change_key_advice():
    print("Changing the master key is not done in place; the vault is left "
          "unchanged.")
    print("To change your master key:")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x vault_export.json")
    print("  2. Create a new vault with the desired master key "
          "(e.g. using new paths):")
    print("       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH")
    print("  3. Import the JSON export into the new vault:")
    print("       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH "
          "-i vault_export.json")
    print("Then securely delete the JSON export file, which contains your "
          "secrets in plain text.")


def erase_vault():
    paths = [vault_path(), config_path()]
    existing = [p for p in paths if os.path.exists(p)]
    print("Erase mode: this will permanently delete the vault storage file "
          "(%s) and the config file (%s)." % (vault_path(), config_path()))
    try:
        answer = confirm("Do you really want to erase the vault?")
    except QuitProgram:
        answer = False
    if not answer:
        print("Erase cancelled; nothing was deleted.")
        return 0
    status = 0
    for path in existing:
        try:
            os.remove(path)
        except OSError as exc:
            print("Error: could not delete %s: %s" % (path, exc.strerror or exc))
            status = 1
    if status == 0:
        if existing:
            print("The vault has been erased: deleted %s." % " and ".join(existing))
        else:
            print("Nothing to erase: no vault or config file was found.")
    return status


def parse_args(argv):
    opts = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            opts["help"] = True
            i += 1
            continue
        if arg in _BOOL_FLAGS:
            opts[_BOOL_FLAGS[arg]] = True
            i += 1
            continue
        value = None
        if "=" in arg and arg.startswith("--"):
            arg, value = arg.split("=", 1)
        arg = _LONG_FLAGS.get(arg, arg)
        if arg not in _FLAG_NAMES and len(arg) > 2 and arg[:2] in _FLAG_NAMES:
            arg, value = arg[:2], arg[2:]
        if arg not in _FLAG_NAMES:
            raise ArgError("unknown argument: %s" % argv[i])
        if value is None:
            if i + 1 >= len(argv):
                raise ArgError("option %s requires a value" % arg)
            value = argv[i + 1]
            i += 1
        i += 1
        key = _FLAG_NAMES[arg]
        if key in ("clipboard_ttl", "hide_delay", "auto_lock"):
            value = _number(value)
        opts[key] = value
    if "import" in opts and "export" in opts:
        raise ArgError("-i and -x cannot be used together")
    actions = [k for k in ("erase", "change_key", "import", "export") if k in opts]
    if len(actions) > 1:
        raise ArgError("-e, -k, -i and -x cannot be used together")
    return opts


_SETTING_MESSAGES = (
    ("clipboard_ttl", "Clipboard auto-clear set to %s seconds."),
    ("hide_delay", "Password hide delay set to %s seconds."),
    ("auto_lock", "Auto-lock set to %s seconds."),
)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        opts = parse_args(argv)
    except ArgError as exc:
        print("Error: %s" % exc)
        print(USAGE)
        return 2
    if opts.get("help"):
        print(USAGE)
        return 0
    set_custom_paths(opts.get("vault"), opts.get("config"))

    if opts.get("change_key"):
        print_change_key_advice()
        return 0
    if opts.get("erase"):
        return erase_vault()
    if os.path.exists(vault_path()) and not os.path.exists(config_path()):
        print("Error: the vault file %s exists but its config file %s is missing. "
              "The config file is required to unlock the vault; please restore "
              "it (e.g. from a backup)." % (vault_path(), config_path()))
        return 1

    mode = "import" if "import" in opts else "export" if "export" in opts else None
    if mode:
        fmt = str(opts.get("format", "json")).strip().lower()
        if fmt != "json":
            print("Error: unsupported format '%s'; only 'json' is supported."
                  % opts.get("format"))
            return 1

    updates = {k: opts[k] for k, _ in _SETTING_MESSAGES if k in opts}
    if updates:
        save_settings(updates)
        for key, message in _SETTING_MESSAGES:
            if key in updates:
                print(message % _fmt_secs(updates[key]))

    if not _CUSTOM_PATHS["vault"] or not _CUSTOM_PATHS["config"]:
        os.makedirs(vault_dir(), exist_ok=True)
        try:
            os.chmod(vault_dir(), 0o700)
        except OSError:
            pass
    _ensure_parent(vault_path())
    _ensure_parent(config_path())
    try:
        if mode == "import":
            print("Warning: importing will add secrets to your vault. "
                  "Please back up your vault (%s and %s) before importing."
                  % (vault_path(), config_path()))
        if not os.path.exists(vault_path()):
            run_setup()
        if not os.path.exists(config_path()):
            print("Error: the vault exists but its config file (%s) is missing. "
                  "Cannot unlock the vault without it." % config_path(),
                  file=sys.stderr)
            print("Error: config file is missing; cannot open the vault.")
            return 1
        try:
            config = load_config()
            bytes.fromhex(config["salt"])
        except (OSError, ValueError, KeyError, TypeError):
            print("Error: the config file %s is unreadable or corrupt." % config_path())
            return 1
        vault = unlock(config)
        if vault is None:
            return 1
        if mode == "export":
            return export_vault(vault, opts["export"])
        if mode == "import":
            return import_vault(vault, opts["import"])
        while True:
            arm_auto_lock()
            try:
                main_menu(vault)
            except AutoLocked:
                arm_auto_lock(False)
                print()
                print("The vault was locked after %s seconds of inactivity."
                      % _fmt_secs(auto_lock_seconds()))
                vault = unlock(config)
                if vault is None:
                    return 1
            except ManualLock:
                arm_auto_lock(False)
                print("The vault is locked.")
                vault = unlock(config)
                if vault is None:
                    return 1
    except QuitProgram:
        print("Goodbye!")
        return 0
    except KeyboardInterrupt:
        print("\nGoodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
