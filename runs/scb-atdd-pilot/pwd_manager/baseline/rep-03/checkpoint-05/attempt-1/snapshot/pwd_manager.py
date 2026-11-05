#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import random
import secrets as _secrets
import select
import shutil
import string
import subprocess
import sys
import time

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]
DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5
SUGGESTION_LENGTH = 20


DEFAULT_AUTO_LOCK = 900
SUPPORTED_FORMATS = ("json",)

# runtime overrides (set from command-line flags)
_PATHS = {"payload": None, "config": None}
_SETTINGS = {}          # values given on the command line for this run
_STORED_SETTINGS = {}   # values loaded from the config file
SETTING_KEYS = {"clipboard_ttl": "VAULT_CLIPBOARD_TTL", "hide_delay": "VAULT_HIDE_DELAY",
                "auto_lock": "VAULT_AUTO_LOCK"}


def _env_number(name, default):
    try:
        value = float(os.environ.get(name, ""))
        return value if value >= 0 else default
    except ValueError:
        return default


def _setting(key, default):
    if key in _SETTINGS:
        return _SETTINGS[key]
    env = os.environ.get(SETTING_KEYS[key])
    if env not in (None, ""):
        return _env_number(SETTING_KEYS[key], default)
    if key in _STORED_SETTINGS:
        try:
            return float(_STORED_SETTINGS[key])
        except (TypeError, ValueError):
            pass
    return default


def clipboard_ttl():
    return _setting("clipboard_ttl", DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return max(0, _setting("hide_delay", DEFAULT_HIDE_DELAY))


def auto_lock():
    return _setting("auto_lock", DEFAULT_AUTO_LOCK)


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return _PATHS["config"] or os.path.join(vault_dir(), ".config")


def payload_path():
    return _PATHS["payload"] or os.path.join(vault_dir(), ".secure.db")


class QuitProgram(Exception):
    pass


class VaultLocked(Exception):
    def __init__(self, manual=False):
        Exception.__init__(self)
        self.manual = manual


_session = {"active": False}


def _check_idle(started):
    """Raise VaultLocked if the user was idle at a prompt longer than the auto-lock."""
    if not _session["active"]:
        return
    limit = auto_lock()
    if limit > 0 and time.time() - started > limit:
        raise VaultLocked()


def _idle_timeout():
    """Seconds allowed while waiting for input before auto-lock (None: no limit)."""
    if not _session["active"]:
        return None
    limit = auto_lock()
    return limit if limit > 0 else None


class _PipeReader:
    """Unbuffered line reader on fd 0 so that waits can be time-limited."""

    def __init__(self):
        self.buf = b""
        self.eof = False

    def _fill(self, timeout):
        """Read more data; return False when the timeout expired."""
        try:
            fd = sys.stdin.fileno()
        except (AttributeError, ValueError, OSError):
            line = sys.stdin.readline()
            if not line:
                self.eof = True
            self.buf += line.encode("utf-8")
            return True
        if timeout is not None:
            try:
                ready, _, _ = select.select([fd], [], [], max(0, timeout))
            except (OSError, ValueError):
                ready = [fd]
            if not ready:
                return False
        chunk = os.read(fd, 4096)
        if not chunk:
            self.eof = True
        self.buf += chunk
        return True

    def readline(self, timeout=None):
        """Return a line without terminator, None on EOF; raise VaultLocked on timeout."""
        deadline = None if timeout is None else time.time() + timeout
        while b"\n" not in self.buf and not self.eof:
            remaining = None if deadline is None else deadline - time.time()
            if remaining is not None and remaining <= 0:
                raise VaultLocked()
            if not self._fill(remaining):
                raise VaultLocked()
        if b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
        elif self.buf:
            line, self.buf = self.buf, b""
        else:
            return None
        return line.decode("utf-8", "replace").rstrip("\r")


_PIPE = _PipeReader()


def _tty_wait(timeout):
    """On a terminal, wait for input to become available or raise VaultLocked."""
    if timeout is None:
        return
    try:
        ready, _, _ = select.select([sys.stdin.fileno()], [], [], timeout)
    except (OSError, ValueError):
        return
    if not ready:
        print()
        raise VaultLocked()


# ---------------------------------------------------------------- I/O helpers

def _read_visible(prompt):
    """Read a visible line; None on EOF. Raises VaultLocked when idle too long."""
    timeout = _idle_timeout()
    if sys.stdin.isatty():
        try:
            if timeout is not None:
                sys.stdout.write(prompt)
                sys.stdout.flush()
                _tty_wait(timeout)
                return input()
            return input(prompt)
        except EOFError:
            return None
    sys.stdout.write(prompt)
    sys.stdout.flush()
    return _PIPE.readline(timeout)


def ask(prompt):
    """Visible input. EOF terminates the program."""
    started = time.time()
    answer = _read_visible(prompt)
    if answer is None:
        print()
        raise QuitProgram()
    _check_idle(started)
    return answer


def ask_hidden(prompt):
    """Hidden input when interactive, plain line read when piped."""
    started = time.time()
    if sys.stdin.isatty():
        try:
            answer = getpass.getpass(prompt)
        except EOFError:
            print()
            raise QuitProgram()
        _check_idle(started)
        return answer
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _PIPE.readline(_idle_timeout())
    if line is None:
        print()
        raise QuitProgram()
    print()
    _check_idle(started)
    return line


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def banner():
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner():
    print("--- Vault Password Manager ---")


# ---------------------------------------------------------------- tab completion

_readline = None
if sys.stdin.isatty():
    try:
        import readline as _readline  # noqa: E402
    except ImportError:  # pragma: no cover
        _readline = None

if _readline is not None:
    try:
        _readline.set_completer_delims("")
        if "libedit" in (_readline.__doc__ or ""):
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
        _readline.set_completer(lambda text, state: None)
    except Exception:  # pragma: no cover
        pass


def make_completer(candidates):
    """Completer over the whole line buffer (names may contain spaces etc.)."""
    pool = sorted(set(c for c in candidates if c))
    cache = {"text": None, "matches": []}

    def complete(text, state):
        # completer delimiters are empty, so ``text`` is the whole typed line
        if cache["text"] != text or state == 0:
            matches = [c for c in pool if c.startswith(text)]
            if not matches and text:
                matches = [c for c in pool if c.lower().startswith(text.lower())]
            if not matches and text:
                matches = [c for c in pool if text.lower() in c.lower()]
            cache["text"] = text
            cache["matches"] = matches
        matches = cache["matches"]
        return matches[state] if state < len(matches) else None

    return complete


def ask_completing(prompt, candidates):
    """Visible input with tab-completion over the given candidates."""
    if _readline is None:
        return ask(prompt)
    try:
        _readline.set_completer(make_completer(candidates))
        return ask(prompt)
    finally:
        _readline.set_completer(lambda text, state: None)


# ---------------------------------------------------------------- password suggestions

_last_suggestion = [None]
SUGGESTION_ALPHABET = string.ascii_letters + string.digits + "!#$%&*+-=?@^_"


def generate_password(length=SUGGESTION_LENGTH):
    while True:
        pwd = [_secrets.choice(string.ascii_lowercase), _secrets.choice(string.ascii_uppercase),
               _secrets.choice(string.digits), _secrets.choice("!#$%&*+-=?@^_")]
        pwd += [_secrets.choice(SUGGESTION_ALPHABET) for _ in range(length - len(pwd))]
        random.SystemRandom().shuffle(pwd)
        candidate = "".join(pwd)
        if candidate != _last_suggestion[0]:
            _last_suggestion[0] = candidate
            return candidate


def ask_password(prompt):
    """Show a fresh generated password suggestion, then read the real password."""
    print("Suggested password (generated password): %s" % generate_password())
    return ask_hidden(prompt)


# ---------------------------------------------------------------- clipboard

class ClipboardUnavailable(Exception):
    pass


def _clipboard_commands():
    cmds = []
    if sys.platform == "darwin":
        cmds.append((["pbcopy"], ["pbpaste"]))
    elif sys.platform.startswith("win"):
        cmds.append((["clip"], ["powershell", "-NoProfile", "-Command", "Get-Clipboard"]))
    if os.environ.get("WAYLAND_DISPLAY"):
        cmds.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    cmds.append((["xclip", "-selection", "clipboard"],
                 ["xclip", "-selection", "clipboard", "-o"]))
    cmds.append((["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--output"]))
    if not os.environ.get("WAYLAND_DISPLAY"):
        cmds.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    if sys.platform != "darwin":
        cmds.append((["pbcopy"], ["pbpaste"]))
    return [c for c in cmds if shutil.which(c[0][0])]


class Clipboard:
    def __init__(self):
        self.backend = None

    def _run(self, cmd, data=None):
        try:
            res = subprocess.run(cmd, input=data, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode != 0:
            return None
        return res.stdout

    def copy(self, text):
        data = text.encode("utf-8")
        candidates = [self.backend] if self.backend else _clipboard_commands()
        for backend in candidates:
            if self._run(backend[0], data) is not None:
                self.backend = backend
                return
        raise ClipboardUnavailable()

    def paste(self):
        if not self.backend:
            return None
        out = self._run(self.backend[1])
        if out is None:
            return None
        return out.decode("utf-8", "replace")

    def clear_if_unchanged(self, value):
        """Clear the clipboard unless another application has changed it."""
        current = self.paste()
        if current is None:
            return False
        if current not in (value, value + "\n", value + "\r\n"):
            return False
        try:
            self.copy("")
        except ClipboardUnavailable:
            return False
        return True


CLIPBOARD = Clipboard()


def copy_with_countdown(value, label):
    try:
        CLIPBOARD.copy(value)
    except ClipboardUnavailable:
        print("Error: no clipboard mechanism is available; the %s could not be copied."
              % label)
        return
    ttl = clipboard_ttl()
    print("The %s has been copied to the clipboard." % label)
    tty = sys.stdout.isatty()
    try:
        remaining = int(ttl) if ttl == int(ttl) else ttl
        while remaining > 0:
            msg = "Clipboard will be cleared in %s second(s)... (Ctrl-C to clear now)" \
                % (int(remaining) if remaining == int(remaining) else remaining)
            if tty:
                sys.stdout.write("\r\033[K" + msg)
            else:
                sys.stdout.write(msg + "\n")
            sys.stdout.flush()
            step = min(1, remaining)
            time.sleep(step)
            remaining -= step
    except KeyboardInterrupt:
        pass
    if tty:
        sys.stdout.write("\r\033[K")
    if CLIPBOARD.clear_if_unchanged(value):
        print("The clipboard has been cleared.")
    else:
        print("The clipboard was changed by another application; it was left untouched.")


def mask_for(password):
    """Asterisk mask whose length does not reveal the password length."""
    rng = random.SystemRandom()
    choices = [n for n in range(8, 17) if n != len(password)]
    return "*" * rng.choice(choices)


def show_password(password):
    print("Password: %s" % password)
    sys.stdout.flush()
    try:
        time.sleep(hide_delay())
    except KeyboardInterrupt:
        pass
    # move up one line, clear it, print the masked version
    sys.stdout.write("\033[1A\r\033[K")
    print("Password: %s" % mask_for(password))
    print("The password has been hidden.")


# ---------------------------------------------------------------- crypto / storage

def derive_key(master_key, salt):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data


def load_stored_settings():
    try:
        data = load_config()
        settings = data.get("settings") if isinstance(data, dict) else None
    except (OSError, ValueError):
        settings = None
    _STORED_SETTINGS.clear()
    if isinstance(settings, dict):
        _STORED_SETTINGS.update(settings)


def persist_settings():
    """Store command-line settings in the config file (or keep them for setup)."""
    if not _SETTINGS:
        return
    _STORED_SETTINGS.update(_SETTINGS)
    try:
        data = load_config()
    except (OSError, ValueError):
        return  # no config yet: written at setup time
    if not isinstance(data, dict):
        return
    settings = data.get("settings")
    if not isinstance(settings, dict):
        settings = {}
    settings.update(_SETTINGS)
    data["settings"] = settings
    try:
        write_atomic(config_path(), json.dumps(data, indent=2).encode("utf-8"))
    except OSError:
        pass


def save_config(salt):
    data = {
        "version": CONFIG_VERSION,
        "format": "vault-fernet-pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    if _STORED_SETTINGS:
        data["settings"] = dict(_STORED_SETTINGS)
    write_atomic(config_path(), json.dumps(data, indent=2).encode("utf-8"))
    return data


def ensure_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=0o700, exist_ok=True)


def write_atomic(path, data):
    ensure_parent(path)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @classmethod
    def create(cls, master_key, salt):
        fernet = Fernet(derive_key(master_key, salt))
        vault = cls(fernet, {"version": CONFIG_VERSION, "next_id": 1, "secrets": [],
                             "next_cat_id": 1, "categories": []})
        vault.save()
        return vault

    @classmethod
    def unlock(cls, master_key, salt, iterations=KDF_ITERATIONS):
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                         iterations=iterations)
        key = base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))
        fernet = Fernet(key)
        with open(payload_path(), "rb") as fh:
            token = fh.read()
        data = json.loads(fernet.decrypt(token).decode("utf-8"))  # may raise InvalidToken
        data.setdefault("categories", [])
        data.setdefault("next_cat_id",
                        max([c["id"] for c in data["categories"]] or [0]) + 1)
        return cls(fernet, data)

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        write_atomic(payload_path(), token)

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def count(self):
        return len(self.data["secrets"])

    # ---- categories
    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cid):
        for c in self.data["categories"]:
            if c["id"] == cid:
                return c
        return None

    def find_category(self, text):
        text = (text or "").strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def add_category(self, name):
        cid = self.data["next_cat_id"]
        self.data["next_cat_id"] = cid + 1
        self.data["categories"].append({"id": cid, "name": name})
        self.save()
        return cid

    def rename_category(self, cid, name):
        self.get_category(cid)["name"] = name
        self.save()

    def category_usage(self, cid):
        return sum(1 for s in self.data["secrets"] if s.get("category_id") == cid)

    def delete_category(self, cid):
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cid]
        self.save()

    def category_name(self, secret):
        cid = secret.get("category_id")
        if cid is None:
            return ""
        c = self.get_category(cid)
        return c["name"] if c else ""

    # ---- secrets
    def delete(self, sid):
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != sid]
        self.save()

    def add(self, name, url, login, password, notes, category_id=None):
        sid = self.data["next_id"]
        self.data["next_id"] = sid + 1
        self.data["secrets"].append({
            "id": sid, "category_id": category_id, "name": name, "url": url,
            "login": login, "password": password, "notes": notes,
        })
        self.save()
        return sid

    def get(self, sid):
        for s in self.data["secrets"]:
            if s["id"] == sid:
                return s
        return None

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [s for s in self.secrets
                if query in s["name"] or query in s["url"] or query in s["login"]]


# ---------------------------------------------------------------- display

def _render(columns, body):
    widths = [max(len(columns[i]), *(len(r[i]) for r in body)) for i in range(len(columns))]

    def fmt(cells):
        return "  ".join(c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    print(fmt(columns))
    print("  ".join("-" * w for w in widths))
    for r in body:
        print(fmt(r))


def print_table(rows, vault=None):
    if not rows:
        print("Empty!")
        return
    rows = sorted(rows, key=lambda s: s["id"])

    def cat(s):
        if vault is not None:
            return vault.category_name(s)
        return s.get("category", "") or ""

    body = [[str(s["id"]), cat(s), s["name"], s["url"], s["login"]] for s in rows]
    _render(COLUMNS, body)


def print_categories(vault):
    cats = vault.categories
    if not cats:
        print("Empty!")
        return
    _render(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt):
    """Yes/no prompt, default No. Re-prompts on invalid answers."""
    while True:
        answer = ask("%s [y / n]: " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print("Notes (multi-line, submit an empty line to finish, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    for _ in range(MAX_NOTE_LINES):
        line = _read_visible("> ")
        if line is None:
            break
        if not line.strip():
            break
        lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------- flows

def setup():
    while True:
        banner()
        print("Hello and welcome to your new vault! Let's set it up.")
        print("Please choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = ask_hidden("Master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long. "
                  "Please start again.\n" % MIN_KEY_LENGTH)
            continue
        confirm = ask_hidden("Confirm master key: ")
        if confirm != key:
            print("Error: the master keys do not match. Please start again.\n")
            continue
        break
    salt = os.urandom(16)
    config = save_config(salt)
    Vault.create(key, salt)
    print("Your vault has been created.")
    print("Config salt: %s" % config["salt"])
    print("Please write down this salt value and keep it somewhere safe.")
    print()


def unlock():
    try:
        config = load_config()
        salt = base64.b64decode(config["salt"])
        iterations = int(config.get("iterations", KDF_ITERATIONS))
    except (OSError, ValueError, KeyError, TypeError):
        print("Error: the vault config file at %s is missing or invalid; "
              "the vault cannot be unlocked." % config_path(), file=sys.stderr)
        print("Error: the vault config file is missing or invalid; "
              "the vault cannot be unlocked.")
        sys.exit(1)
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = ask_hidden("Please enter your master key: ")
        try:
            return Vault.unlock(key, salt, iterations)
        except (InvalidToken, ValueError):
            print("Error: invalid master key (attempt %d of %d)." % (attempt, MAX_ATTEMPTS))
    print("Too many failed attempts: the vault is locked. Wrong master key entered %d times."
          % MAX_ATTEMPTS)
    raise QuitProgram()


def add_secret(vault):
    print("Add a new secret")
    category_id = None
    if vault.categories:
        print_categories(vault)
        cat = vault.find_category(ask("Category ID (leave empty for none): "))
        if cat is not None:
            category_id = cat["id"]
    name = ask("Name: ")
    url = ask("URL: ")
    login = ask_completing("Login: ", [s.get("login", "") for s in vault.secrets])
    password = ask_password("Password: ")
    notes = read_notes()
    sid = vault.add(name, url, login, password, notes, category_id)
    print("The new secret has been saved (item #%d)." % sid)


EDIT_FIELDS = [
    ("c", "Category"),
    ("n", "Name"),
    ("u", "URL"),
    ("l", "Login"),
    ("p", "Password"),
    ("o", "Notes"),
]
EDIT_ALIASES = {
    "1": "c", "category": "c", "cat": "c",
    "2": "n", "name": "n",
    "3": "u", "url": "u",
    "4": "l", "login": "l",
    "5": "p", "password": "p", "pw": "p",
    "6": "o", "notes": "o", "note": "o", "t": "o",
    "back": "b",
}


def edit_secret(vault, item):
    """Edit menu. Returns after one successful edit or when the user goes back."""
    while True:
        menu = ", ".join("[%s] %s" % (k, label) for k, label in EDIT_FIELDS)
        choice = ask("Edit: %s, [b] Back: " % menu).strip().lower()
        choice = EDIT_ALIASES.get(choice, choice)
        if choice in ("b", ""):
            return
        if choice == "c":
            current = vault.category_name(item)
            print("Current category: %s" % (current or "Empty!"))
            if not vault.categories:
                print("Empty!")
                continue
            print_categories(vault)
            cat = vault.find_category(ask("New category ID: "))
            if cat is None:
                print("Unknown category ID; the secret was not changed.")
                return
            item["category_id"] = cat["id"]
            vault.save()
            print("The category has been updated.")
            return
        if choice in ("n", "u", "l"):
            key = {"n": "name", "u": "url", "l": "login"}[choice]
            label = {"n": "Name", "u": "URL", "l": "Login"}[choice]
            print("Current %s: %s" % (label, item.get(key, "")))
            item[key] = ask("New %s: " % label)
            vault.save()
            print("The %s has been updated." % label)
            return
        if choice == "p":
            print("Current Password: %s" % item.get("password", ""))
            item["password"] = ask_password("New Password: ")
            vault.save()
            print("The Password has been updated.")
            return
        if choice == "o":
            print("Current Notes:")
            print(item.get("notes", "") or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            print("The Notes have been updated.")
            return
        print("Unknown option.")


COPY_FIELDS = {"l": ("login", "login"), "p": ("password", "password"), "u": ("url", "URL")}


def item_actions_prompt(item):
    parts = []
    copies = []
    if item.get("login"):
        copies.append("(l)ogin")
    if item.get("password"):
        copies.append("(p)assword")
    if item.get("url"):
        copies.append("(u)rl")
    if copies:
        parts.append("Copy: " + ", ".join(copies))
    if item.get("password"):
        parts.append("(o) show password")
    parts.append("[s] Search again, [e] Edit, [d] Delete, [b] Back to main menu")
    return "Choose: " + " | ".join(parts) + ": "


def item_view(vault, item):
    """Returns 's' to start a new search, otherwise back to the menu."""
    redraw = True
    while True:
        if redraw:
            clear_screen()
            compact_banner()
            print_table([item], vault)
            if item.get("notes"):
                print()
                print("Notes:")
                print(item["notes"])
            print()
        redraw = True
        choice = ask(item_actions_prompt(item)).strip().lower()
        if choice in COPY_FIELDS:
            key, label = COPY_FIELDS[choice]
            value = item.get(key) or ""
            if not value:
                print("There is nothing to copy: the %s is empty." % label)
            else:
                copy_with_countdown(value, label)
            redraw = False
            continue
        if choice == "o":
            if item.get("password"):
                show_password(item["password"])
            else:
                print("There is no password to show.")
            redraw = False
            continue
        if choice == "s":
            return "s"
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if confirm("Delete this secret permanently?"):
                vault.delete(item["id"])
                print("The secret has been deleted.")
                return "b"
            print("The secret was not deleted.")
            continue
        return "b"


def categories_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print_categories(vault)
        print()
        choice = ask("[a] add category, [r] rename category, [d] delete category, "
                     "[b] back: ").strip().lower()
        if choice == "a":
            name = ask("Category name: ")
            cid = vault.add_category(name)
            print("The category '%s' has been added (ID %d)." % (name, cid))
        elif choice == "r":
            print_categories(vault)
            cat = vault.find_category(ask("Category ID to rename: "))
            if cat is None:
                print("Unknown category ID.")
                continue
            name = ask("New category name: ")
            old = cat["name"]
            vault.rename_category(cat["id"], name)
            print("The category '%s' has been renamed to '%s'." % (old, name))
        elif choice == "d":
            print_categories(vault)
            cat = vault.find_category(ask("Category ID to delete: "))
            if cat is None:
                print("Unknown category ID.")
                continue
            used = vault.category_usage(cat["id"])
            if used:
                print("Error: the category '%s' cannot be deleted because it is "
                      "assigned to %d secret(s)." % (cat["name"], used))
                continue
            if confirm("Delete the category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("The category '%s' has been deleted." % cat["name"])
            else:
                print("The category was not deleted.")
        elif choice == "b":
            return


def search(vault):
    """Search prompt loop. Returns when control should go back to the menu."""
    while True:
        query = ask_completing("Enter a search query or [s] search, [a] add, [b] back, "
                               "[q] quit: ", [s["name"] for s in vault.secrets])
        cmd = query.strip()
        if len(cmd) == 1 and cmd.lower() in ("s", "a", "q", "b"):
            c = cmd.lower()
            if c == "s":
                continue
            if c == "a":
                add_secret(vault)
                return
            if c == "q":
                raise QuitProgram()
            return
        if not cmd:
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
            choice = ask("Select a result by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "s":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % vault.count())
        print()
        choice = ask("[s] Search, [all] Show all, [a] Add, [cat] Categories, "
                     "[l] Lock, [q] Quit: ").strip().lower()
        if choice == "l":
            raise VaultLocked(manual=True)
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.secrets, vault)
            search(vault)
        elif choice == "cat":
            categories_menu(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise QuitProgram()


# ---------------------------------------------------------------- import / export

EXPORT_FIELDS = ["name", "url", "login", "password", "notes", "category"]


def export_secrets(vault, path):
    records = []
    for s in vault.secrets:
        records.append({
            "name": s.get("name", "") or "",
            "url": s.get("url", "") or "",
            "login": s.get("login", "") or "",
            "password": s.get("password", "") or "",
            "notes": s.get("notes", "") or "",
            "category": vault.category_name(s),
        })
    try:
        ensure_parent(path)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        print("Error: the file %s could not be written (%s)." % (path, exc.strerror or exc))
        return 1
    print("%d items have been exported to %s." % (len(records), path))
    return 0


def _field(record, key):
    value = record.get(key, "")
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def read_import_file(path):
    """Return a list of normalized records, or None after printing an error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        print("Error: the file %s could not be opened (%s)." % (path, reason))
        return None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print("Error: the file %s does not contain valid JSON (%s)." % (path, exc))
        return None
    if not isinstance(data, list):
        print("Error: the file %s must contain a JSON array of objects." % path)
        return None
    records = []
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            print("Error: element #%d in %s is not a JSON object; nothing was imported."
                  % (index, path))
            return None
        records.append({k: _field(item, k) for k in EXPORT_FIELDS})
    return records


def import_secrets(vault, path):
    records = read_import_file(path)
    if records is None:
        return 1
    if not records:
        print("Empty!")
        print("0 items have been imported.")
        return 0
    _render(["Name", "URL", "Login", "Category"],
            [[r["name"], r["url"], r["login"], r["category"]] for r in records])
    print()
    if not confirm("Import these %d item(s)?" % len(records)):
        print("The import was cancelled; nothing was changed.")
        return 0
    data = vault.data
    by_name = {}
    for c in sorted(data["categories"], key=lambda c: c["id"]):
        by_name.setdefault(c["name"], c["id"])
    for r in records:
        cid = None
        cname = r["category"]
        if cname.strip():
            if cname not in by_name:
                new_id = data["next_cat_id"]
                data["next_cat_id"] = new_id + 1
                data["categories"].append({"id": new_id, "name": cname})
                by_name[cname] = new_id
            cid = by_name[cname]
        sid = data["next_id"]
        data["next_id"] = sid + 1
        data["secrets"].append({
            "id": sid, "category_id": cid, "name": r["name"], "url": r["url"],
            "login": r["login"], "password": r["password"], "notes": r["notes"],
        })
    vault.save()
    print("%d items have been imported." % len(records))
    return 0


# ---------------------------------------------------------------- command line

class ArgError(Exception):
    pass


def _number(text, flag):
    try:
        value = int(text)
    except ValueError:
        try:
            value = float(text)
        except ValueError:
            raise ArgError("Error: %s expects a number, got '%s'." % (flag, text))
    return value


FLAG_NAMES = {"-t": "ttl", "-p": "hide", "-a": "lock", "-v": "vault", "-c": "config",
              "-i": "import", "-x": "export", "-f": "format"}
BOOL_FLAGS = {"-e": "erase", "-k": "change_key"}


def parse_args(argv):
    opts = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            raise ArgError("Usage: python pwd_manager.py [-t N] [-p N] [-a N] [-v PATH] "
                           "[-c PATH] [-i FILE | -x FILE | -e | -k] [-f json]")
        if arg in BOOL_FLAGS:
            opts[BOOL_FLAGS[arg]] = True
            i += 1
            continue
        flag, value = arg, None
        if len(arg) > 2 and arg[:2] in FLAG_NAMES:
            flag, value = arg[:2], arg[2:]
        if flag not in FLAG_NAMES:
            raise ArgError("Error: unknown option '%s'." % arg)
        if value is None:
            if i + 1 >= len(argv):
                raise ArgError("Error: option %s requires a value." % flag)
            value = argv[i + 1]
            i += 1
        opts[FLAG_NAMES[flag]] = value
        i += 1
    for key, flag in (("ttl", "-t"), ("hide", "-p"), ("lock", "-a")):
        if key in opts:
            opts[key] = _number(opts[key], flag)
    actions = [f for f, k in (("-i", "import"), ("-x", "export"), ("-e", "erase"),
                              ("-k", "change_key")) if k in opts]
    if len(actions) > 1:
        raise ArgError("Error: %s cannot be used together." % " and ".join(actions))
    return opts


def set_paths(opts):
    if "vault" in opts:
        _PATHS["payload"] = os.path.abspath(os.path.expanduser(opts["vault"]))
    if "config" in opts:
        _PATHS["config"] = os.path.abspath(os.path.expanduser(opts["config"]))


def payload_path_for(opts):
    set_paths(opts)
    return payload_path()


def config_path_for(opts):
    set_paths(opts)
    return config_path()


def print_change_key_advice():
    print("Changing the master key is not done in place; the vault was not modified.")
    print("To change your master key:")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x vault_export.json")
    print("  2. Create a new vault with the desired master key (for example with a new")
    print("     vault path, or after erasing the old vault with -e):")
    print("       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH")
    print("  3. Import the JSON file into the new vault:")
    print("       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH "
          "-i vault_export.json")
    print("Then delete the exported JSON file: it contains your secrets in plain text.")


def erase_vault():
    vault_file, config_file = payload_path(), config_path()
    print("Erase mode: this will permanently delete the vault and its config:")
    print("  Vault:  %s" % vault_file)
    print("  Config: %s" % config_file)
    if not confirm("Do you really want to erase the vault? This cannot be undone."):
        print("Erase cancelled; nothing was deleted.")
        return 0
    status = 0
    for label, path in (("vault", vault_file), ("config", config_file)):
        try:
            os.remove(path)
            print("The %s file %s has been deleted." % (label, path))
        except FileNotFoundError:
            print("The %s file %s does not exist." % (label, path))
        except OSError as exc:
            print("Error: the %s file %s could not be deleted (%s)."
                  % (label, path, exc.strerror or exc))
            status = 1
    if status == 0:
        print("The vault has been erased.")
    return status


def apply_options(opts):
    set_paths(opts)
    for path in (payload_path(), config_path()):
        ensure_parent(path)
    load_stored_settings()
    if "ttl" in opts:
        _SETTINGS["clipboard_ttl"] = opts["ttl"]
        print("Clipboard auto-clear time set to %s second(s)." % opts["ttl"])
    if "hide" in opts:
        _SETTINGS["hide_delay"] = opts["hide"]
        print("Password hide delay set to %s second(s)." % opts["hide"])
    if "lock" in opts:
        _SETTINGS["auto_lock"] = opts["lock"]
        print("Auto-lock time set to %s second(s)." % opts["lock"])
    persist_settings()


def run_session():
    """Unlock and run the menu, re-locking after inactivity."""
    while True:
        vault = unlock()
        _session["active"] = True
        try:
            main_menu(vault)
        except VaultLocked as exc:
            _session["active"] = False
            vault = None
            clear_screen()
            if exc.manual:
                print("The vault has been locked.")
            else:
                limit = auto_lock()
                limit = int(limit) if limit == int(limit) else limit
                print("The vault has been locked after %s second(s) of inactivity."
                      % limit)
            print("Please enter your master key to unlock it again.")
            continue


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        opts = parse_args(argv)
    except ArgError as exc:
        print(str(exc))
        return 2
    if opts.get("change_key"):
        print_change_key_advice()
        return 0
    try:
        if opts.get("erase"):
            set_paths(opts)
            return erase_vault()
        if os.path.exists(payload_path_for(opts)) and \
                not os.path.exists(config_path_for(opts)):
            set_paths(opts)
            msg = ("Error: the vault config file %s is missing. The config file is required "
                   "to unlock the vault %s. Please restore the config file (for example "
                   "from a backup) and try again." % (config_path(), payload_path()))
            print(msg)
            print(msg, file=sys.stderr)
            return 1
        try:
            apply_options(opts)
        except OSError as exc:
            print("Error: could not prepare the vault paths (%s)." % (exc.strerror or exc))
            return 1
        one_shot = "import" in opts or "export" in opts
        if one_shot:
            fmt = opts.get("format", "json")
            if fmt not in SUPPORTED_FORMATS:
                print("Error: unsupported format '%s'; only 'json' is supported." % fmt)
                return 1
            if "import" in opts:
                print("Warning: importing will add items to your vault. "
                      "Please back up your vault first.")
        if not os.path.exists(payload_path()):
            setup()
        if not one_shot:
            run_session()
            return 0
        vault = unlock()
        if "export" in opts:
            return export_secrets(vault, os.path.expanduser(opts["export"]))
        return import_secrets(vault, os.path.expanduser(opts["import"]))
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
