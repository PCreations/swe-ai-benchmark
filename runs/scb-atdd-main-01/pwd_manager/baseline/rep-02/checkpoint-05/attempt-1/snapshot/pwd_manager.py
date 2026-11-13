#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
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

_PATH_OVERRIDES = {"vault": None, "config": None}
_SETTING_OVERRIDES = {}


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    if _PATH_OVERRIDES["config"]:
        return _PATH_OVERRIDES["config"]
    return os.path.join(vault_dir(), "config.json")


def vault_path():
    if _PATH_OVERRIDES["vault"]:
        return _PATH_OVERRIDES["vault"]
    return os.path.join(vault_dir(), "vault.enc")


class QuitProgram(Exception):
    pass


# --------------------------------------------------------------------------
# Input helpers
# --------------------------------------------------------------------------

class VaultLocked(Exception):
    """Raised when the vault must be locked (idle timeout or manual lock)."""

    def __init__(self, reason="idle"):
        Exception.__init__(self, reason)
        self.reason = reason


# Inactivity tracking. While SESSION["unlocked"] is True, every input read is
# bounded by the auto-lock timeout; reaching it raises VaultLocked.
SESSION = {"unlocked": False, "last_activity": time.monotonic()}


def touch_activity():
    SESSION["last_activity"] = time.monotonic()


def _lock_deadline():
    if not SESSION["unlocked"]:
        return None
    limit = auto_lock()
    if limit <= 0:
        return None
    return SESSION["last_activity"] + limit


_STDIN_BUF = [b""]


def _stdin_fd():
    try:
        return sys.stdin.fileno()
    except (AttributeError, ValueError, OSError):
        return None


def _wait_readable(fd, deadline):
    """Wait until fd is readable. Returns False if the deadline passed."""
    if deadline is None or fd is None or sys.platform.startswith("win"):
        return True
    import select
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            ready, _, _ = select.select([fd], [], [], remaining)
        except InterruptedError:
            continue
        except (OSError, ValueError):
            return True
        if ready:
            return True


def _check_idle_after_read():
    deadline = _lock_deadline()
    if deadline is not None and time.monotonic() > deadline:
        raise VaultLocked("idle")
    touch_activity()


def _raw_readline(deadline):
    fd = _stdin_fd()
    if fd is None or sys.platform.startswith("win"):
        return sys.stdin.readline()
    while True:
        buf = _STDIN_BUF[0]
        nl = buf.find(b"\n")
        if nl >= 0:
            _STDIN_BUF[0] = buf[nl + 1:]
            return buf[:nl + 1].decode("utf-8", "replace")
        if not _wait_readable(fd, deadline):
            raise VaultLocked("idle")
        try:
            chunk = os.read(fd, 4096)
        except InterruptedError:
            continue
        if not chunk:
            _STDIN_BUF[0] = b""
            return buf.decode("utf-8", "replace")
        _STDIN_BUF[0] = buf + chunk


def read_line(prompt=""):
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _raw_readline(_lock_deadline())
    if line == "":
        sys.stdout.write("\n")
        raise QuitProgram()
    _check_idle_after_read()
    return line.rstrip("\r\n")


def read_secret(prompt=""):
    if sys.stdin.isatty() and not _STDIN_BUF[0]:
        sys.stdout.write(prompt)
        sys.stdout.flush()
        if not _wait_readable(_stdin_fd(), _lock_deadline()):
            raise VaultLocked("idle")
        try:
            value = getpass.getpass("")
        except EOFError:
            raise QuitProgram()
        _check_idle_after_read()
        return value
    return read_line(prompt)


def _setup_readline():
    try:
        import readline
    except ImportError:
        return None
    try:
        readline.set_completer_delims("")
        if readline.__doc__ and "libedit" in readline.__doc__:
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")
    except Exception:
        pass
    return readline


_READLINE = None
_READLINE_LOADED = False


def get_readline():
    global _READLINE, _READLINE_LOADED
    if not _READLINE_LOADED:
        _READLINE_LOADED = True
        _READLINE = _setup_readline()
    return _READLINE


def make_completer(candidates):
    """Build a readline completer over the given candidate strings.

    The whole line is treated as one token (no delimiters), so names with
    spaces, '@', '#', '?', etc. complete correctly.
    """
    def completer(text, state):
        if state == 0:
            uniq = []
            for c in candidates:
                if c and c not in uniq:
                    uniq.append(c)
            matches = [c for c in uniq if c.startswith(text)]
            if not matches:
                low = text.lower()
                matches = [c for c in uniq if c.lower().startswith(low)]
            if not matches and text:
                matches = [c for c in uniq if text.lower() in c.lower()]
            completer.matches = sorted(matches)
        try:
            return completer.matches[state]
        except (IndexError, AttributeError):
            return None
    return completer


def read_line_complete(prompt, candidates):
    """Read a line with tab-completion over candidates when interactive."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or _STDIN_BUF[0]:
        return read_line(prompt)
    rl = get_readline()
    if rl is None:
        return read_line(prompt)
    old = rl.get_completer()
    rl.set_completer(make_completer(list(candidates)))
    try:
        sys.stdout.write(prompt)
        sys.stdout.flush()
        if not _wait_readable(_stdin_fd(), _lock_deadline()):
            raise VaultLocked("idle")
        value = input("")
    except EOFError:
        sys.stdout.write("\n")
        raise QuitProgram()
    finally:
        rl.set_completer(old)
    _check_idle_after_read()
    return value


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
    else:
        sys.stdout.write("\n")
    sys.stdout.flush()


def banner():
    print("=" * 44)
    print("          Vault Password Manager")
    print("=" * 44)


def compact_banner():
    print("--- Vault Password Manager ---")


# --------------------------------------------------------------------------
# Crypto / storage
# --------------------------------------------------------------------------

def derive_key(master, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    return cfg


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @property
    def categories(self):
        if "categories" not in self.data:
            self.data["categories"] = []
        return self.data["categories"]

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text):
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        if cat_id is None:
            return ""
        cat = self.get_category(cat_id)
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data.get("next_cat_id", 1)
        self.data["next_cat_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def category_in_use(self, cat_id):
        return any(i.get("category") == cat_id for i in self.items)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories
                                   if c["id"] != cat_id]
        self.save()

    def delete_item(self, item_id):
        self.data["items"] = [i for i in self.items if i["id"] != item_id]
        self.save()

    def save(self):
        payload = json.dumps(self.data).encode("utf-8")
        write_atomic(vault_path(), self.fernet.encrypt(payload))

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append({
            "id": item_id,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
            "category": category,
        })
        self.save()
        return item_id

    def sorted_items(self):
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [
            i for i in self.sorted_items()
            if query in i.get("name", "")
            or query in i.get("url", "")
            or query in i.get("login", "")
        ]


def open_vault(master, salt):
    fernet = Fernet(derive_key(master, salt))
    with open(vault_path(), "rb") as fh:
        token = fh.read()
    data = json.loads(fernet.decrypt(token).decode("utf-8"))
    return Vault(fernet, data)


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def render_table(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return "| " + " | ".join(c.ljust(widths[n]) for n, c in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(sep)
    print(fmt(columns))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


def print_table(items, vault=None):
    if not items:
        print("Empty!")
        return
    rows = [[str(i["id"]),
             vault.category_name(i.get("category")) if vault else "",
             i.get("name", ""), i.get("url", ""), i.get("login", "")]
            for i in sorted(items, key=lambda x: x["id"])]
    render_table(COLUMNS, rows)


def print_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        print("Empty!")
        return
    render_table(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt):
    while True:
        answer = read_line("%s [y / n]: " % prompt).strip().lower()
        if answer == "":
            return False
        if answer == "y":
            return True
        if answer == "n":
            return False


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

def _setting(env_name, cfg_key, default):
    if cfg_key in _SETTING_OVERRIDES:
        return _SETTING_OVERRIDES[cfg_key]
    value = os.environ.get(env_name)
    if value is None:
        try:
            value = load_config().get(cfg_key)
        except Exception:
            value = None
    if value is None:
        return default
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value


def auto_lock():
    return _setting("VAULT_AUTO_LOCK", "auto_lock", DEFAULT_AUTO_LOCK)


def clipboard_ttl():
    return _setting("VAULT_CLIPBOARD_TTL", "clipboard_ttl",
                    DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return _setting("VAULT_HIDE_DELAY", "hide_delay", DEFAULT_HIDE_DELAY)


# --------------------------------------------------------------------------
# Clipboard
# --------------------------------------------------------------------------

class ClipboardError(Exception):
    pass


def _native_backends():
    backends = []
    if sys.platform == "darwin":
        if shutil.which("pbcopy") and shutil.which("pbpaste"):
            backends.append((["pbcopy"], ["pbpaste"]))
    elif sys.platform.startswith("win"):
        backends.append((None, None))  # handled via pyperclip / ctypes
    else:
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy") \
                and shutil.which("wl-paste"):
            backends.append((["wl-copy"], ["wl-paste", "--no-newline"]))
        if os.environ.get("DISPLAY"):
            if shutil.which("xclip"):
                backends.append((["xclip", "-selection", "clipboard"],
                                 ["xclip", "-selection", "clipboard", "-o"]))
            if shutil.which("xsel"):
                backends.append((["xsel", "--clipboard", "--input"],
                                 ["xsel", "--clipboard", "--output"]))
    return [b for b in backends if b[0] is not None]


class Clipboard:
    def __init__(self):
        self.backend = None
        self.pyperclip = None

    def _run_copy(self, cmd, text):
        try:
            p = subprocess.run(cmd, input=text.encode("utf-8"),
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
        return p.returncode == 0

    def _run_paste(self, cmd):
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            raise ClipboardError("cannot read the clipboard")
        if p.returncode != 0:
            raise ClipboardError("cannot read the clipboard")
        return p.stdout.decode("utf-8", "replace")

    def copy(self, text):
        if self.backend is not None:
            if self._run_copy(self.backend[0], text):
                return
            raise ClipboardError("cannot write to the clipboard")
        if self.pyperclip is not None:
            self._pyperclip_copy(text)
            return
        for backend in _native_backends():
            if self._run_copy(backend[0], text):
                self.backend = backend
                return
        try:
            import pyperclip
        except Exception:
            pyperclip = None
        if pyperclip is not None:
            self.pyperclip = pyperclip
            try:
                self._pyperclip_copy(text)
                return
            except ClipboardError:
                self.pyperclip = None
        raise ClipboardError("no clipboard mechanism is available")

    def _pyperclip_copy(self, text):
        try:
            self.pyperclip.copy(text)
            ok = self.pyperclip.paste() == text
        except Exception:
            ok = False
        if not ok:
            raise ClipboardError("cannot write to the clipboard")

    def paste(self):
        if self.backend is not None:
            return self._run_paste(self.backend[1])
        if self.pyperclip is not None:
            try:
                return self.pyperclip.paste()
            except Exception:
                raise ClipboardError("cannot read the clipboard")
        raise ClipboardError("no clipboard mechanism is available")


CLIPBOARD = Clipboard()


def clear_clipboard(value):
    """Clear the clipboard unless its content changed since we set it."""
    try:
        current = CLIPBOARD.paste()
    except ClipboardError:
        current = None
    if current is not None and current.rstrip("\r\n") != value.rstrip("\r\n"):
        print("Clipboard was changed by another application; "
              "it was left untouched.")
        return
    try:
        CLIPBOARD.copy("")
    except ClipboardError as exc:
        print("Error: could not clear the clipboard (%s)." % exc)
        return
    print("Clipboard cleared.")


def _countdown(seconds, label):
    """Sleep for seconds, showing a countdown. Ctrl-C ends it early."""
    tty = sys.stdout.isatty()
    remaining = seconds
    try:
        while remaining > 0:
            shown = int(remaining) if remaining == int(remaining) \
                else int(remaining) + 1
            msg = "%s in %d second(s)... (Ctrl-C to do it now)" % (label, shown)
            if tty:
                sys.stdout.write("\r\033[K" + msg)
            else:
                sys.stdout.write(msg + "\n")
            sys.stdout.flush()
            step = min(1.0, remaining)
            time.sleep(step)
            remaining -= step
    except KeyboardInterrupt:
        pass
    if tty:
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()
    touch_activity()


def copy_to_clipboard(value, what):
    if not value:
        print("Nothing to copy: the %s is empty." % what)
        return
    try:
        CLIPBOARD.copy(value)
    except ClipboardError as exc:
        print("Error: could not copy the %s to the clipboard (%s)."
              % (what, exc))
        return
    ttl = clipboard_ttl()
    print("%s%s copied to the clipboard." % (what[0].upper(), what[1:]))
    try:
        _countdown(ttl, "Clearing the clipboard")
    finally:
        try:
            clear_clipboard(value)
        except KeyboardInterrupt:
            clear_clipboard(value)


def show_password(password):
    if not password:
        print("Nothing to show: the password is empty.")
        return
    tty = sys.stdout.isatty()
    print("Password: %s" % password)
    delay = hide_delay()
    try:
        _countdown(delay, "Hiding the password")
    except KeyboardInterrupt:
        pass
    mask_len = 12 if len(password) != 12 else 16
    if tty:
        # Move up to the password line and overwrite it.
        sys.stdout.write("\033[F\033[K")
    sys.stdout.write("Password: %s\n" % ("*" * mask_len))
    sys.stdout.write("Password hidden.\n")
    sys.stdout.flush()


# --------------------------------------------------------------------------
# Password suggestions
# --------------------------------------------------------------------------

_LAST_SUGGESTION = [None]
SUGGESTION_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*-_=+?"


def generate_password(length=SUGGESTION_LENGTH):
    while True:
        pwd = "".join(secrets.choice(SUGGESTION_ALPHABET)
                      for _ in range(length))
        if (any(c.islower() for c in pwd) and any(c.isupper() for c in pwd)
                and any(c.isdigit() for c in pwd)
                and any(not c.isalnum() for c in pwd)
                and pwd != _LAST_SUGGESTION[0]):
            _LAST_SUGGESTION[0] = pwd
            return pwd


def read_password_with_suggestion(prompt):
    print("Suggested password: %s" % generate_password())
    return read_secret(prompt)


# --------------------------------------------------------------------------
# Setup / unlock
# --------------------------------------------------------------------------

def run_setup():
    while True:
        banner()
        print("Hello and welcome! Let's set up your new vault.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key1 = read_secret("Master key: ")
        key2 = read_secret("Confirm master key: ")
        if len(key1) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long."
                  % MIN_KEY_LENGTH)
            print()
            continue
        if key1 != key2:
            print("Error: the master keys do not match.")
            print()
            continue
        break

    salt = secrets.token_bytes(16)
    salt_hex = salt.hex()
    try:
        cfg = load_config()
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}
    cfg.update({"version": CONFIG_VERSION, "kdf": "pbkdf2-sha256",
                "iterations": KDF_ITERATIONS, "salt": salt_hex})
    write_atomic(config_path(), json.dumps(cfg, indent=2).encode("utf-8"))
    vault = Vault(Fernet(derive_key(key1, salt)),
                  {"version": CONFIG_VERSION, "next_id": 1, "items": [],
                   "next_cat_id": 1, "categories": []})
    vault.save()
    print()
    print("Your vault has been created.")
    print("Salt: %s" % salt_hex)
    print("Please write down this salt and keep it somewhere safe.")
    print()


def unlock():
    try:
        cfg = load_config()
        salt = bytes.fromhex(cfg["salt"])
    except (OSError, ValueError, KeyError, TypeError):
        print("Error: config file %s is missing or invalid, but a vault "
              "exists. Cannot unlock the vault." % config_path())
        sys.exit(1)

    SESSION["unlocked"] = False
    banner()
    for attempt in range(MAX_ATTEMPTS):
        master = read_secret("Enter master key: ")
        try:
            vault = open_vault(master, salt)
        except (InvalidToken, ValueError):
            remaining = MAX_ATTEMPTS - attempt - 1
            print("Error: wrong master key. %d attempt(s) left." % remaining)
            continue
        touch_activity()
        return vault
    print("Too many failed attempts. The vault is locked; "
          "restart and enter the correct master key.")
    sys.exit(1)


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------

def read_notes():
    print("Notes (finish with a blank line):")
    notes = []
    while True:
        line = read_line("")
        if line.strip() == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def add_secret(vault):
    print()
    print("Add a new secret")
    category = None
    if vault.categories:
        print_category_table(vault)
        choice = read_line("Category ID (leave empty to skip): ")
        cat = vault.find_category(choice)
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    logins = sorted({i.get("login", "") for i in vault.items
                     if i.get("login")})
    login = read_line_complete("Login: ", logins)
    password = read_password_with_suggestion("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    print("Secret #%d saved successfully." % item_id)


FIELD_LABELS = [
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
]


def edit_category(vault, item):
    current = vault.category_name(item.get("category"))
    print("Current category: %s" % (current if current else "Empty!"))
    if not vault.categories:
        print("Empty!")
        return False
    print_category_table(vault)
    choice = read_line("New category ID: ")
    cat = vault.find_category(choice)
    if cat is None:
        print("Unknown category ID. The secret was not changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    print("Category updated to '%s'." % cat["name"])
    return True


def edit_flow(vault, item):
    """Edit menu. Returns after a successful edit or on 'back'."""
    menu = "  ".join("[%s] %s" % (k, label.lower())
                     for k, _, label in FIELD_LABELS)
    while True:
        print()
        choice = read_line("Edit: %s  [b] back: " % menu).strip().lower()
        if choice == "b":
            return
        field = None
        for key, fld, label in FIELD_LABELS:
            if choice == key:
                field = (fld, label)
        if field is None:
            continue
        fld, label = field
        if fld == "category":
            if edit_category(vault, item):
                return
            continue
        current = item.get(fld, "")
        if fld == "notes":
            print("Current notes:")
            print(current if current else "Empty!")
            item["notes"] = read_notes()
        else:
            print("Current %s: %s" % (label.lower(), current))
            if fld == "password":
                item[fld] = read_password_with_suggestion("New password: ")
            else:
                item[fld] = read_line("New %s: " % label.lower())
        vault.save()
        print("%s updated successfully." % label)
        return


def item_view(vault, item):
    """Returns 'search' or 'menu'."""
    redraw = True
    while True:
        if redraw:
            clear_screen()
        else:
            print()
        redraw = True
        print_table([item], vault)
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        print()
        copy_opts = []
        if item.get("login"):
            copy_opts.append("(l)ogin")
        if item.get("password"):
            copy_opts.append("(p)assword")
        if item.get("url"):
            copy_opts.append("(u)rl")
        if copy_opts:
            print("Copy: " + "  ".join(copy_opts))
        if item.get("password"):
            print("Display: (o) show password")
        choice = read_line("[s] new search  [b] back to menu  [e] edit  "
                           "[d] delete: ").strip().lower()
        if choice in ("l", "p", "u"):
            fld, what = {"l": ("login", "login"),
                         "p": ("password", "password"),
                         "u": ("url", "URL")}[choice]
            value = item.get(fld) or ""
            if not value:
                print("Nothing to copy: this secret has no %s." % what)
            else:
                copy_to_clipboard(value, what)
            redraw = False
            continue
        if choice == "o":
            if not item.get("password"):
                print("Nothing to show: this secret has no password.")
            else:
                show_password(item["password"])
            redraw = False
            continue
        if choice == "s":
            return "search"
        if choice == "e":
            edit_flow(vault, item)
            continue
        if choice == "d":
            if ask_yes_no("Delete secret #%d '%s'?" % (item["id"],
                                                       item.get("name", ""))):
                vault.delete_item(item["id"])
                print("Secret #%d deleted." % item["id"])
                return "menu"
            continue
        return "menu"


def category_menu(vault):
    while True:
        clear_screen()
        print("Categories")
        print_category_table(vault)
        print()
        choice = read_line("[a] add category  [r] rename category  "
                           "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            cat_id = vault.add_category(name)
            print("Category #%d '%s' added." % (cat_id, name))
        elif choice == "r":
            print_category_table(vault)
            cat = vault.find_category(read_line("Category ID to rename: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            print_category_table(vault)
            cat = vault.find_category(read_line("Category ID to delete: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: category '%s' is assigned to at least one "
                      "secret and cannot be deleted." % cat["name"])
                continue
            if ask_yes_no("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("Category not deleted.")


def search_flow(vault):
    """Search prompt loop. Returns when control should go back to the menu."""
    while True:
        query = read_line_complete(
            "Enter search query ([s] search, [a] add, [b] back, [q] quit): ",
            [i.get("name", "") for i in vault.sorted_items()])
        low = query.strip().lower()
        if len(query.strip()) == 1 and low in ("s", "a", "b", "q"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "b":
                return
            raise QuitProgram()
        if query.strip() == "":
            print("The search query cannot be empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = read_line("Choose a result by Item ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "search":
            continue
        return


def lock_vault(reason):
    """Lock the vault and run the unlock flow again. Returns the new vault."""
    SESSION["unlocked"] = False
    print()
    if reason == "manual":
        print("The vault has been locked.")
    else:
        print("The vault was locked after %s seconds of inactivity."
              % _fmt_seconds(auto_lock()))
    print("Please re-enter your master key to unlock it.")
    print()
    return unlock()


def main_menu(vault):
    touch_activity()
    while True:
        SESSION["unlocked"] = True
        try:
            clear_screen()
            compact_banner()
            print("%d saved in the vault" % len(vault.items))
            print()
            print("[s] search  [all] show all  [a] add  [cat] categories  "
                  "[l] lock  [q] quit")
            choice = read_line("> ").strip().lower()
            if choice == "q":
                raise QuitProgram()
            if choice == "l":
                raise VaultLocked("manual")
            if choice == "s":
                search_flow(vault)
            elif choice == "all":
                print_table(vault.sorted_items(), vault)
                search_flow(vault)
            elif choice == "a":
                add_secret(vault)
            elif choice == "cat":
                category_menu(vault)
        except VaultLocked as exc:
            vault = lock_vault(exc.reason)


# --------------------------------------------------------------------------
# Import / export
# --------------------------------------------------------------------------

EXPORT_FIELDS = ["name", "url", "login", "password", "notes", "category"]


def export_vault(vault, path):
    records = []
    for item in vault.sorted_items():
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
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: cannot write export file %s (%s)." % (path, exc))
        return 1
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    print("%d items have been exported to %s." % (len(records), path))
    return 0


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value)


def import_vault(vault, path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print("Error: cannot open import file %s (%s)." % (path, exc))
        return 1
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print("Error: import file %s is not valid JSON (%s). "
              "Nothing was imported." % (path, exc))
        return 1
    if not isinstance(data, list):
        print("Error: import file %s must contain a JSON array. "
              "Nothing was imported." % path)
        return 1
    for idx, rec in enumerate(data):
        if not isinstance(rec, dict):
            print("Error: element %d of import file %s is not a JSON object. "
                  "Nothing was imported." % (idx + 1, path))
            return 1
    records = []
    for rec in data:
        records.append({k: _text(rec.get(k)) for k in EXPORT_FIELDS})

    if not records:
        print("The import file %s contains no items." % path)
        print("0 items have been imported.")
        return 0
    render_table(["Name", "URL", "Login", "Category"],
                 [[r["name"], r["url"], r["login"], r["category"]]
                  for r in records])
    if not ask_yes_no("Import these %d items?" % len(records)):
        print("Import cancelled. Nothing was imported.")
        return 0

    by_name = {}
    for cat in vault.sorted_categories():
        by_name.setdefault(cat["name"], cat["id"])
    for rec in records:
        cat_name = rec["category"].strip()
        cat_id = None
        if cat_name:
            if cat_name not in by_name:
                new_id = vault.data.get("next_cat_id", 1)
                vault.data["next_cat_id"] = new_id + 1
                vault.categories.append({"id": new_id, "name": cat_name})
                by_name[cat_name] = new_id
            cat_id = by_name[cat_name]
        item_id = vault.data["next_id"]
        vault.data["next_id"] = item_id + 1
        vault.items.append({
            "id": item_id,
            "name": rec["name"],
            "url": rec["url"],
            "login": rec["login"],
            "password": rec["password"],
            "notes": rec["notes"],
            "category": cat_id,
        })
    vault.save()
    print("%d items have been imported." % len(records))
    return 0


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

class ArgError(Exception):
    pass


def _parse_number(flag, text):
    try:
        value = int(text)
    except ValueError:
        try:
            value = float(text)
        except ValueError:
            raise ArgError("Error: %s expects a number of seconds, got '%s'."
                           % (flag, text))
        if value != value or value in (float("inf"), float("-inf")):
            raise ArgError("Error: %s expects a number of seconds, got '%s'."
                           % (flag, text))
    return value


VALUE_FLAGS = {"-t": "ttl", "-p": "hide", "-a": "lock", "-v": "vault",
               "-c": "config", "-i": "import", "-x": "export", "-f": "format"}
BOOL_FLAGS = {"-e": "erase", "-k": "change_key"}


def parse_args(argv):
    opts = {}
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("-h", "--help"):
            opts["help"] = True
            idx += 1
            continue
        if arg in BOOL_FLAGS:
            opts[BOOL_FLAGS[arg]] = True
            idx += 1
            continue
        flag, value = arg, None
        if arg[:2] in VALUE_FLAGS and len(arg) > 2:
            flag, value = arg[:2], arg[2:]
        if flag not in VALUE_FLAGS:
            raise ArgError("Error: unknown option '%s'." % arg)
        if value is None:
            if idx + 1 >= len(argv):
                raise ArgError("Error: option %s requires a value." % flag)
            value = argv[idx + 1]
            idx += 2
        else:
            idx += 1
        key = VALUE_FLAGS[flag]
        if key in ("ttl", "hide", "lock"):
            value = _parse_number(flag, value)
        elif value == "":
            raise ArgError("Error: option %s requires a value." % flag)
        opts[key] = value
    return opts


USAGE = """usage: pwd_manager.py [-t N] [-p N] [-a N] [-v PATH] [-c PATH]
                      [-i FILE | -x FILE] [-f FORMAT] [-e] [-k]

  -t N        clipboard auto-clear delay in seconds (default 15)
  -p N        password hide delay in seconds (default 5)
  -a N        auto-lock delay in seconds (default 900)
  -v PATH     custom vault payload path
  -c PATH     custom metadata (config) path
  -i FILE     import secrets from FILE and exit
  -x FILE     export secrets to FILE and exit
  -f FORMAT   import/export file format (only 'json', the default)
  -e          erase the vault and config files, then exit
  -k          show how to change the master key, then exit

In the main menu, enter 'l' to lock the vault immediately."""


CHANGE_KEY_GUIDANCE = """Changing the master key
-----------------------
The master key cannot be changed in place. To use a new master key:

  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired master key, for example by using
     new paths (or by erasing the old vault with -e after exporting):
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG
  3. Import the JSON file into the new vault:
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG -i backup.json

Then delete the JSON export file: it contains your secrets in plain text.
No changes were made to your vault."""


def erase_vault():
    vpath, cpath = vault_path(), config_path()
    print("Erase mode: this will permanently delete")
    print("  vault file:  %s" % vpath)
    print("  config file: %s" % cpath)
    if not ask_yes_no("Do you really want to erase the vault? "
                      "This cannot be undone."):
        print("Erase cancelled. Nothing was deleted.")
        return 0
    failed = False
    for path in (vpath, cpath):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            print("Error: could not delete %s (%s)." % (path, exc))
            failed = True
    if failed:
        return 1
    print("The vault and config files have been deleted.")
    return 0


def _ensure_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)


def _fmt_seconds(value):
    if isinstance(value, float) and value == int(value):
        value = int(value)
    return str(value)


def apply_settings(opts):
    labels = [("ttl", "clipboard_ttl", "Clipboard auto-clear time"),
              ("hide", "hide_delay", "Password hide delay"),
              ("lock", "auto_lock", "Auto-lock time")]
    changes = [(cfg_key, opts[key], label) for key, cfg_key, label in labels
               if key in opts]
    if not changes:
        return
    try:
        cfg = load_config()
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}
    for cfg_key, value, label in changes:
        cfg[cfg_key] = value
        _SETTING_OVERRIDES[cfg_key] = value
        print("%s set to %s seconds." % (label, _fmt_seconds(value)))
    try:
        _ensure_parent(config_path())
        write_atomic(config_path(), json.dumps(cfg, indent=2).encode("utf-8"))
    except OSError as exc:
        print("Error: could not save settings to %s (%s)."
              % (config_path(), exc))


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        opts = parse_args(argv)
    except ArgError as exc:
        print(exc)
        print(USAGE)
        return 2
    if opts.get("help"):
        print(USAGE)
        return 0
    if "import" in opts and "export" in opts:
        print("Error: -i and -x cannot be used together.")
        return 2
    one_shot = "import" in opts or "export" in opts
    if one_shot:
        fmt = opts.get("format", "json")
        if fmt != "json":
            print("Error: unsupported format '%s'. Only 'json' is supported."
                  % fmt)
            return 1

    if "vault" in opts:
        _PATH_OVERRIDES["vault"] = os.path.expanduser(opts["vault"])
    if "config" in opts:
        _PATH_OVERRIDES["config"] = os.path.expanduser(opts["config"])

    if opts.get("change_key"):
        print(CHANGE_KEY_GUIDANCE)
        return 0

    if opts.get("erase"):
        try:
            return erase_vault()
        except (QuitProgram, KeyboardInterrupt):
            print("Erase cancelled. Nothing was deleted.")
            return 1

    if os.path.exists(vault_path()) and not os.path.exists(config_path()):
        print("Error: the vault file %s exists but the config file %s is "
              "missing." % (vault_path(), config_path()))
        print("The config file is required to unlock the vault. Please "
              "restore it from a backup (or pass its location with -c).")
        return 1

    try:
        if not ("vault" in opts and "config" in opts):
            os.makedirs(vault_dir(), exist_ok=True)
            try:
                os.chmod(vault_dir(), 0o700)
            except OSError:
                pass
        _ensure_parent(vault_path())
        _ensure_parent(config_path())
    except OSError as exc:
        print("Error: cannot create vault directory (%s)." % exc)
        return 1

    try:
        apply_settings(opts)
        if "import" in opts:
            print("Warning: importing will add secrets to your vault. "
                  "Please back up your vault (%s and %s) before continuing."
                  % (vault_path(), config_path()))
        if not os.path.exists(vault_path()):
            run_setup()
        vault = unlock()
        if "export" in opts:
            return export_vault(vault, opts["export"])
        if "import" in opts:
            return import_vault(vault, opts["import"])
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
        if one_shot:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
