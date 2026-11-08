#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
import shutil
import subprocess
import sys
import time

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
CONFIG_PATH = os.path.join(VAULT_DIR, "config.json")
VAULT_PATH = os.path.join(VAULT_DIR, "vault.enc")

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


class AutoLocked(Exception):
    """Raised when the vault was idle for longer than the auto-lock delay."""


class ManualLock(Exception):
    """Raised when the user explicitly locks the vault from the main menu."""


# Auto-lock is only armed while the vault is unlocked in the menu loop.
_autolock_armed = False


def _autolock_limit():
    if not _autolock_armed:
        return None
    try:
        limit = float(autolock_seconds())
    except Exception:
        return None
    return limit if limit > 0 else None


# ---------------------------------------------------------------- I/O helpers

def _is_tty():
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _wait_for_tty_input(limit):
    """Block until stdin is readable; raise AutoLocked after limit seconds."""
    try:
        import select
        ready, _, _ = select.select([sys.stdin], [], [], limit)
    except Exception:
        return
    if not ready:
        print()
        raise AutoLocked()


_pipe_buffer = bytearray()
_pipe_eof = False


def _read_pipe_line(limit):
    """Read one line from a non-tty stdin without Python-level buffering, so
    select() reliably reflects pending input. Returns None on EOF."""
    global _pipe_eof
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, ValueError, OSError):
        fd = None
    if fd is None:
        line = sys.stdin.readline()
        return None if line == "" else line
    deadline = None if limit is None else time.time() + limit
    while True:
        idx = _pipe_buffer.find(b"\n")
        if idx >= 0:
            raw = bytes(_pipe_buffer[:idx + 1])
            del _pipe_buffer[:idx + 1]
            return raw.decode("utf-8", "replace")
        if _pipe_eof:
            if _pipe_buffer:
                raw = bytes(_pipe_buffer)
                del _pipe_buffer[:]
                return raw.decode("utf-8", "replace")
            return None
        if deadline is not None:
            left = deadline - time.time()
            if left <= 0:
                print()
                raise AutoLocked()
            try:
                import select
                ready, _, _ = select.select([fd], [], [], left)
            except Exception:
                ready = [fd]
            if not ready:
                print()
                raise AutoLocked()
        chunk = os.read(fd, 4096)
        if not chunk:
            _pipe_eof = True
        else:
            _pipe_buffer.extend(chunk)


def read_line(prompt=""):
    """Read a visible line from stdin; raise QuitProgram on EOF."""
    limit = _autolock_limit()
    started = time.time()
    if _is_tty():
        try:
            if limit is not None:
                sys.stdout.write(prompt)
                sys.stdout.flush()
                _wait_for_tty_input(limit)
                prompt = ""
            line = input(prompt)
        except EOFError:
            print()
            raise QuitProgram()
    else:
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = _read_pipe_line(limit)
        if line is None:
            print()
            raise QuitProgram()
        line = line.rstrip("\r\n")
    if limit is not None and time.time() - started > limit:
        raise AutoLocked()
    return line


def read_secret(prompt=""):
    """Read a hidden line when interactive, otherwise read a plain line."""
    if _is_tty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            print()
            raise QuitProgram()
    return read_line(prompt)


# ----------------------------------------------------------- tab completion

try:
    import readline as _readline
except ImportError:  # pragma: no cover - platform without readline
    _readline = None

_completion_ready = False


def _setup_readline():
    global _completion_ready
    if _readline is None or _completion_ready:
        return
    _completion_ready = True
    try:
        # Treat the whole line as one token so names with spaces, '@', '#',
        # '?' and similar characters complete correctly.
        _readline.set_completer_delims("")
        if "libedit" in (_readline.__doc__ or ""):
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
    except Exception:
        pass


def make_completer(candidates):
    """Return a readline completer over the given candidate strings."""
    words = sorted({c for c in candidates if c})

    def matches_for(text):
        exact = [w for w in words if w.startswith(text)]
        if exact:
            return exact
        low = text.lower()
        folded = [w for w in words if w.lower().startswith(low)]
        if folded:
            return folded
        return [w for w in words if low in w.lower()]

    state_cache = {"text": None, "matches": []}

    def completer(text, state):
        prefix_len = 0
        full = text
        if _readline is not None:
            try:
                # Use the full line buffer, in case delimiters split the text.
                buf = _readline.get_line_buffer()
                begidx = _readline.get_begidx()
                endidx = _readline.get_endidx()
                if buf:
                    full = buf[:endidx]
                    prefix_len = begidx
            except Exception:
                pass
        if state == 0 or state_cache["text"] != full:
            state_cache["text"] = full
            found = matches_for(full)
            if prefix_len:
                head = full[:prefix_len]
                found = [m[prefix_len:] for m in found if m.startswith(head)]
            state_cache["matches"] = found
        matches = state_cache["matches"]
        return matches[state] if state < len(matches) else None

    return completer


def read_line_completing(prompt, candidates):
    """read_line with tab-completion over candidates when interactive."""
    if _readline is None or not _is_tty():
        return read_line(prompt)
    _setup_readline()
    old = _readline.get_completer()
    _readline.set_completer(make_completer(candidates))
    try:
        return read_line(prompt)
    finally:
        _readline.set_completer(old)


# ---------------------------------------------------------------- clipboard

DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5


DEFAULT_AUTOLOCK = 900
SETTINGS_PATH = os.path.join(VAULT_DIR, "settings.json")

# Values supplied on the command line for this run (take precedence).
_runtime_overrides = {}


def _env_number(names, default):
    for name in names:
        raw = os.environ.get(name)
        if raw is None or raw.strip() == "":
            continue
        try:
            return float(raw)
        except ValueError:
            continue
    return default


def _json_number(path, key):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            value = json.load(fh).get(key)
        if value is not None and not isinstance(value, bool):
            return float(value)
    except Exception:
        pass
    return None


def _config_number(key):
    value = _json_number(SETTINGS_PATH, key)
    if value is None:
        value = _json_number(CONFIG_PATH, key)
    return value


def _setting(key, env_names, default):
    if key in _runtime_overrides:
        return _runtime_overrides[key]
    cfg = _config_number(key)
    return _env_number(env_names, cfg if cfg is not None else default)


def clipboard_ttl():
    return _setting("clipboard_ttl", ("VAULT_CLIPBOARD_TTL",
                                      "PWD_MANAGER_CLIPBOARD_TTL",
                                      "CLIPBOARD_TTL"), DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return _setting("hide_delay", ("VAULT_HIDE_DELAY", "PWD_MANAGER_HIDE_DELAY",
                                   "HIDE_DELAY"), DEFAULT_HIDE_DELAY)


def autolock_seconds():
    return _setting("autolock", ("VAULT_AUTOLOCK", "PWD_MANAGER_AUTOLOCK"),
                    DEFAULT_AUTOLOCK)


def _update_json_file(path, updates):
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        pass
    data.update(updates)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def persist_setting(key, value):
    """Apply a setting immediately and save it for future runs."""
    _runtime_overrides[key] = value
    try:
        _update_json_file(SETTINGS_PATH, {key: value})
    except OSError as exc:
        print("Warning: could not save setting %s (%s)." % (key, exc))
    if os.path.exists(CONFIG_PATH):
        try:
            _update_json_file(CONFIG_PATH, {key: value})
        except OSError:
            pass


def _fmt_seconds(value):
    return str(int(value)) if float(value) == int(value) else str(value)


class ClipboardError(Exception):
    pass


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd) for the first available mechanism."""
    candidates = []
    if sys.platform == "darwin":
        candidates.append((["pbcopy"], ["pbpaste"]))
    if sys.platform.startswith("win"):
        candidates.append((["clip"], ["powershell", "-NoProfile", "-Command",
                                      "Get-Clipboard"]))
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    candidates.append((["xclip", "-selection", "clipboard"],
                       ["xclip", "-selection", "clipboard", "-o"]))
    candidates.append((["xsel", "--clipboard", "--input"],
                       ["xsel", "--clipboard", "--output"]))
    candidates.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    return [(c, p) for c, p in candidates
            if shutil.which(c[0]) and shutil.which(p[0])]


_working_clipboard = None


def clipboard_copy(text):
    global _working_clipboard
    order = _clipboard_commands()
    if _working_clipboard in order:
        order.remove(_working_clipboard)
        order.insert(0, _working_clipboard)
    for cmds in order:
        try:
            subprocess.run(cmds[0], input=text.encode("utf-8"), check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5)
            _working_clipboard = cmds
            return
        except Exception:
            continue
    try:
        import pyperclip  # optional
        pyperclip.copy(text)
        _working_clipboard = "pyperclip"
        return
    except Exception:
        pass
    raise ClipboardError("no working clipboard tool found")


def clipboard_paste():
    if _working_clipboard == "pyperclip":
        try:
            import pyperclip
            return pyperclip.paste()
        except Exception as exc:
            raise ClipboardError(str(exc))
    order = [_working_clipboard] if _working_clipboard else []
    order += [c for c in _clipboard_commands() if c != _working_clipboard]
    for cmds in order:
        try:
            out = subprocess.run(cmds[1], check=True, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=5).stdout
            return out.decode("utf-8", "replace")
        except Exception:
            continue
    raise ClipboardError("no working clipboard tool found")


def clear_clipboard_if_unchanged(value):
    """Clear the clipboard unless its contents differ from value."""
    try:
        current = clipboard_paste()
    except ClipboardError:
        print("Error: could not read the clipboard; it was not cleared.")
        return
    if current.rstrip("\r\n") != value.rstrip("\r\n"):
        print("Clipboard was changed by another application; left untouched.")
        return
    try:
        clipboard_copy("")
        print("Clipboard cleared.")
    except ClipboardError:
        print("Error: could not clear the clipboard.")


def _countdown(seconds, label):
    """Print a countdown; KeyboardInterrupt propagates to the caller."""
    tty = sys.stdout.isatty()
    remaining = seconds
    while remaining > 0:
        whole = int(remaining) if remaining == int(remaining) else int(remaining) + 1
        msg = "%s in %d second(s)... (Ctrl-C to do it now)" % (label, whole)
        if tty:
            sys.stdout.write("\r\033[K" + msg)
        else:
            sys.stdout.write(msg + "\n")
        sys.stdout.flush()
        step = min(1.0, remaining)
        time.sleep(step)
        remaining -= step
    if tty:
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()


def copy_field(label, value):
    try:
        clipboard_copy(value)
    except ClipboardError as exc:
        print("Error: no clipboard mechanism is available (%s)." % exc)
        return
    print("Copied %s to the clipboard." % label)
    try:
        _countdown(clipboard_ttl(), "Clearing clipboard")
    except KeyboardInterrupt:
        print()
    clear_clipboard_if_unchanged(value)


def mask_for(password):
    """A mask that does not reveal the password length."""
    n = 12
    if len(password) == n:
        n = 16
    return "*" * n


def show_password(password):
    tty = sys.stdout.isatty()
    line = "Password: %s" % password
    print(line)
    sys.stdout.flush()
    try:
        _sleep_quiet(hide_delay())
    except KeyboardInterrupt:
        pass
    masked = "Password: %s" % mask_for(password)
    if tty:
        sys.stdout.write("\033[1A\r\033[K" + masked + "\n")
        sys.stdout.flush()
    else:
        print(masked)
    print("Password hidden.")


def _sleep_quiet(seconds):
    end = time.time() + seconds
    while True:
        left = end - time.time()
        if left <= 0:
            return
        time.sleep(min(0.2, left))


# ------------------------------------------------------ password suggestions

SUGGEST_LENGTH = 20
SUGGEST_ALPHABET = ("abcdefghijkmnopqrstuvwxyz"
                    "ABCDEFGHJKLMNPQRSTUVWXYZ"
                    "23456789"
                    "!#$%&*+-=?@^_")
_last_suggestion = None


def generate_password(length=SUGGEST_LENGTH):
    global _last_suggestion
    groups = ("abcdefghijkmnopqrstuvwxyz", "ABCDEFGHJKLMNPQRSTUVWXYZ",
              "23456789", "!#$%&*+-=?@^_")
    while True:
        chars = [secrets.choice(g) for g in groups]
        chars += [secrets.choice(SUGGEST_ALPHABET)
                  for _ in range(length - len(chars))]
        # Fisher-Yates shuffle with a CSPRNG
        for i in range(len(chars) - 1, 0, -1):
            j = secrets.randbelow(i + 1)
            chars[i], chars[j] = chars[j], chars[i]
        pwd = "".join(chars)
        if pwd != _last_suggestion:
            _last_suggestion = pwd
            return pwd


def read_password_with_suggestion(prompt):
    print("Suggested password (generated password): %s" % generate_password())
    return read_secret(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner():
    line = "=" * 44
    print(line)
    print("          Vault Password Manager")
    print(line)


def compact_banner():
    print("--- Vault Password Manager ---")


# ------------------------------------------------------------------- crypto

def derive_key(master, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


# -------------------------------------------------------------------- vault

class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    def count(self):
        return len(self.items)

    def save(self):
        payload = json.dumps(self.data).encode("utf-8")
        token = self.fernet.encrypt(payload)
        tmp = VAULT_PATH + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(token)
        os.replace(tmp, VAULT_PATH)
        try:
            os.chmod(VAULT_PATH, 0o600)
        except OSError:
            pass

    @property
    def categories(self):
        return self.data["categories"]

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for c in self.categories:
            if c["id"] == cat_id:
                return c
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data["next_category_id"]
        self.data["next_category_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def category_in_use(self, cat_id):
        return any(it.get("category") == cat_id for it in self.items)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories
                                   if c["id"] != cat_id]
        self.save()

    def delete(self, item_id):
        self.data["items"] = [it for it in self.items if it["id"] != item_id]
        self.save()

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append({
            "id": item_id,
            "category": category,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        })
        self.save()
        return item_id

    def sorted_items(self):
        return sorted(self.items, key=lambda it: it["id"])

    def get(self, item_id):
        for it in self.items:
            if it["id"] == item_id:
                return it
        return None

    def search(self, query):
        return [
            it for it in self.sorted_items()
            if query in it.get("name", "")
            or query in it.get("url", "")
            or query in it.get("login", "")
        ]


def _ensure_categories(data):
    data.setdefault("categories", [])
    data.setdefault("next_category_id",
                    max([c["id"] for c in data["categories"]] or [0]) + 1)


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    salt = base64.b64decode(cfg["salt"])
    return cfg, salt


def write_config(salt):
    cfg = {
        "version": CONFIG_VERSION,
        "format": "fernet-pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    for key in ("clipboard_ttl", "hide_delay", "autolock"):
        if key in _runtime_overrides:
            cfg[key] = _runtime_overrides[key]
    parent = os.path.dirname(CONFIG_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    return cfg


def try_unlock(master, salt, iterations=KDF_ITERATIONS):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=iterations)
    key = base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))
    fernet = Fernet(key)
    with open(VAULT_PATH, "rb") as fh:
        token = fh.read()
    try:
        data = json.loads(fernet.decrypt(token).decode("utf-8"))
    except (InvalidToken, ValueError):
        return None
    data.setdefault("items", [])
    data.setdefault("next_id", max([it["id"] for it in data["items"]] or [0]) + 1)
    _ensure_categories(data)
    return Vault(fernet, data)


# -------------------------------------------------------------------- flows

def run_setup():
    while True:
        banner()
        print("Hello and welcome! No vault was found, so let's create one.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = read_secret("Enter a master key: ")
        confirm = read_secret("Confirm the master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long."
                  % MIN_KEY_LENGTH)
            print()
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            print()
            continue
        break

    salt = secrets.token_bytes(16)
    cfg = write_config(salt)
    vault = Vault(Fernet(derive_key(key, salt)), {"version": CONFIG_VERSION,
                                                  "next_id": 1, "items": [],
                                                  "categories": [],
                                                  "next_category_id": 1})
    vault.save()
    print("Your vault has been created.")
    print("Config salt: %s" % cfg["salt"])
    print("Please write down this salt value and keep it somewhere safe.")
    print()


def run_unlock():
    if not os.path.exists(CONFIG_PATH):
        config_missing_error()
        sys.exit(2)
    try:
        cfg, salt = load_config()
        iterations = int(cfg.get("iterations", KDF_ITERATIONS))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("Error: the config file %s is invalid (%s)." % (CONFIG_PATH, exc))
        sys.exit(2)

    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_secret("Enter your master key: ")
        vault = try_unlock(master, salt, iterations)
        if vault is not None:
            print("Vault unlocked.")
            return vault
        remaining = MAX_ATTEMPTS - attempt
        if remaining:
            print("Error: incorrect master key. %d attempt(s) left." % remaining)
    print("Too many failed attempts. The vault is locked; "
          "please restart and enter the correct master key.")
    sys.exit(1)


def print_table(items, vault=None):
    if not items:
        print("Empty!")
        return
    rows = [(str(it["id"]),
             vault.category_name(it.get("category")) if vault else "",
             it.get("name", ""), it.get("url", ""), it.get("login", ""))
            for it in sorted(items, key=lambda i: i["id"])]
    _print_grid(COLUMNS, rows)


def _print_grid(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    print(fmt(columns))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def print_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        print("Empty!")
        return
    _print_grid(("ID", "Category"), [(str(c["id"]), c["name"]) for c in cats])


def ask_yes_no(prompt):
    """Ask a yes/no question (default No). Returns True for yes."""
    while True:
        ans = read_line("%s [y / n]: " % prompt).strip().lower()
        if ans == "y":
            return True
        if ans in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def ask_category_id(vault, prompt="Category ID: "):
    """Show the category table and ask for an ID. Returns category or None."""
    print_category_table(vault)
    raw = read_line(prompt).strip()
    if raw.isdigit():
        return vault.get_category(int(raw))
    return None


def read_notes():
    print("Notes (finish with a blank line, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        line = read_line("")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def add_secret(vault):
    print()
    print("Add a new secret")
    category = None
    if vault.categories:
        cat = ask_category_id(
            vault, "Category ID (leave empty for no category): ")
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    logins = [it.get("login", "") for it in vault.items]
    login = read_line_completing("Login: ", logins)
    password = read_password_with_suggestion("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    print("Secret saved with ID %d." % item_id)


EDIT_FIELDS = (
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
)


def edit_category(vault, item):
    current = vault.category_name(item.get("category"))
    print("Current category: %s" % (current if current else "Empty!"))
    if not vault.categories:
        print("Empty!")
        return False
    cat = ask_category_id(vault, "New category ID: ")
    if cat is None:
        print("Unknown category ID; nothing changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    return True


def edit_secret(vault, item):
    """Edit menu. Returns after one successful edit or on back."""
    while True:
        print()
        print("Edit: [c] category  [n] name  [u] URL  [l] login  "
              "[p] password  [o] notes  [b] back")
        choice = read_line("Edit> ").strip().lower()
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
            if edit_category(vault, item):
                print("Category updated.")
                return
            continue
        if key == "password":
            print("Current password: %s" % item.get("password", ""))
            item["password"] = read_password_with_suggestion("New password: ")
        elif key == "notes":
            print("Current notes:")
            print(item.get("notes", "") or "Empty!")
            item["notes"] = read_notes()
        else:
            print("Current %s: %s" % (label, item.get(key, "")))
            item[key] = read_line("New %s: " % label)
        vault.save()
        print("%s updated." % label)
        return


def item_view(vault, item):
    """Show one secret. Returns 's' to search again, otherwise None."""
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
        redraw = True
        print()
        login = item.get("login", "") or ""
        password = item.get("password", "") or ""
        url = item.get("url", "") or ""
        copies = []
        if login:
            copies.append("(l)ogin")
        if password:
            copies.append("(p)assword")
        if url:
            copies.append("(u)rl")
        if copies:
            print("Copy: " + "  ".join(copies))
        if password:
            print("Display: (o) show password")
        choice = read_line(
            "(e)dit  (d)elete  (s)earch  (b)ack: ").strip().lower()
        if choice == "s":
            return "s"
        if choice == "q":
            raise QuitProgram()
        if choice in ("l", "p", "u"):
            label, value = {"l": ("login", login), "p": ("password", password),
                            "u": ("URL", url)}[choice]
            if not value:
                print("Nothing to copy: the %s is empty." % label)
            else:
                copy_field(label, value)
            redraw = False
            continue
        if choice == "o":
            if not password:
                print("Nothing to show: the password is empty.")
            else:
                show_password(password)
            redraw = False
            continue
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if ask_yes_no("Delete this secret permanently?"):
                vault.delete(item["id"])
                print("Secret deleted.")
                return None
            continue
        return None


def category_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print_category_table(vault)
        print()
        choice = read_line("[a] add category  [r] rename category  "
                           "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Category name cannot be empty.")
                continue
            cat_id = vault.add_category(name)
            print("Category '%s' added with ID %d." % (name, cat_id))
        elif choice == "r":
            cat = ask_category_id(vault)
            if cat is None:
                print("Unknown category ID.")
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("Category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = ask_category_id(vault)
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Cannot delete category '%s': it is still assigned to "
                      "at least one secret." % cat["name"])
                continue
            if ask_yes_no("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
        else:
            print("Unknown option.")


def search(vault):
    """Run the search prompt loop. Returns when control goes back to the menu."""
    while True:
        query = read_line_completing(
            "Enter search query ([s] new search, [a] add, [b] back, [q] quit): ",
            [it.get("name", "") for it in vault.items])
        low = query.lower()
        if len(query) == 1 and low in ("s", "a", "q", "b"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "q":
                raise QuitProgram()
            return
        if query.strip() == "":
            print("Search query cannot be empty.")
            return

        results = None
        stripped = query.strip()
        if stripped.isdigit():
            item = vault.get(int(stripped))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.search(query)

        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            if item_view(vault, results[0]) == "s":
                continue
            return
        print_table(results, vault)
        choice = read_line("Choose a result by ID: ").strip()
        ids = {str(it["id"]): it for it in results}
        if choice in ids:
            if item_view(vault, ids[choice]) == "s":
                continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % vault.count())
        print("[s] search   [all] show all   [a] add   [cat] categories   "
              "[l] lock   [q] quit")
        choice = read_line("> ").strip().lower()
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
        elif choice == "q":
            raise QuitProgram()
        else:
            print("Unknown option.")


# ------------------------------------------------------- import / export

SUPPORTED_FORMATS = ("json",)
EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")


def export_vault(vault, path):
    records = []
    for it in vault.sorted_items():
        records.append({
            "name": it.get("name", "") or "",
            "url": it.get("url", "") or "",
            "login": it.get("login", "") or "",
            "password": it.get("password", "") or "",
            "notes": it.get("notes", "") or "",
            "category": vault.category_name(it.get("category")),
        })
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: could not write export file %s (%s)." % (path, exc))
        return 1
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    print("%d items have been exported to %s." % (len(records), path))
    return 0


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return json.dumps(value)
    return json.dumps(value, ensure_ascii=False)


def load_import_file(path):
    """Return a list of normalized records, or None after printing an error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print("Error: could not open import file %s (%s)." % (path, exc))
        return None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print("Error: the import file %s is not valid JSON (%s)." % (path, exc))
        return None
    if not isinstance(data, list):
        print("Error: the import file %s must contain a JSON array." % path)
        return None
    records = []
    for idx, entry in enumerate(data, 1):
        if not isinstance(entry, dict):
            print("Error: element %d of the import file %s is not a JSON "
                  "object. Nothing was imported." % (idx, path))
            return None
        records.append({key: _as_text(entry.get(key))
                        for key in EXPORT_FIELDS})
    return records


def import_records(vault, records):
    by_name = {}
    for cat in vault.sorted_categories():
        by_name.setdefault(cat["name"], cat["id"])
    for rec in records:
        cat_name = rec["category"]
        cat_id = None
        if cat_name.strip() != "":
            cat_id = by_name.get(cat_name)
            if cat_id is None:
                cat_id = vault.data["next_category_id"]
                vault.data["next_category_id"] = cat_id + 1
                vault.categories.append({"id": cat_id, "name": cat_name})
                by_name[cat_name] = cat_id
        item_id = vault.data["next_id"]
        vault.data["next_id"] = item_id + 1
        vault.items.append({
            "id": item_id,
            "category": cat_id,
            "name": rec["name"],
            "url": rec["url"],
            "login": rec["login"],
            "password": rec["password"],
            "notes": rec["notes"],
        })
    vault.save()


def run_import(vault, path):
    records = load_import_file(path)
    if records is None:
        return 1
    print("The following items will be imported from %s:" % path)
    if records:
        _print_grid(("Name", "URL", "Login", "Category"),
                    [(r["name"], r["url"], r["login"], r["category"])
                     for r in records])
    else:
        print("Empty!")
    if not ask_yes_no("Import these items?"):
        print("Import cancelled. Nothing was changed.")
        return 0
    snapshot = json.loads(json.dumps(vault.data))
    try:
        import_records(vault, records)
    except Exception as exc:
        vault.data = snapshot
        print("Error: the import failed (%s). Nothing was changed." % exc)
        return 1
    print("%d items have been imported." % len(records))
    return 0


# ------------------------------------------------------------- arguments

def _parse_number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(text)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(text)
    return int(value) if value == int(value) else value


def build_parser():
    import argparse
    parser = argparse.ArgumentParser(
        prog="pwd_manager.py",
        description="Interactive command-line password manager.")
    parser.add_argument("-t", dest="clipboard_ttl", metavar="N",
                        help="clipboard auto-clear seconds (default 15)")
    parser.add_argument("-p", dest="hide_delay", metavar="N",
                        help="password hide delay seconds (default 5)")
    parser.add_argument("-a", dest="autolock", metavar="N",
                        help="auto-lock seconds (default 900)")
    parser.add_argument("-v", dest="vault_path", metavar="PATH",
                        help="custom vault payload path")
    parser.add_argument("-c", dest="config_path", metavar="PATH",
                        help="custom metadata (config) path")
    parser.add_argument("-i", dest="import_file", metavar="FILE",
                        help="import secrets from FILE and exit")
    parser.add_argument("-x", dest="export_file", metavar="FILE",
                        help="export secrets to FILE and exit")
    parser.add_argument("-f", dest="format", metavar="FORMAT", default="json",
                        help="file format for import/export (only json)")
    parser.add_argument("-e", dest="erase", action="store_true",
                        help="erase the vault and config files, then exit")
    parser.add_argument("-k", dest="change_key", action="store_true",
                        help="show how to change the master key, then exit")
    return parser


def print_change_key_advice():
    print("Changing the master key is not done in place. To change it:")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x backup.json")
    print("  2. Create a new vault with the desired master key "
          "(e.g. after moving the old vault away, or with -v/-c new paths):")
    print("       python pwd_manager.py -v new_vault.enc -c new_config.json")
    print("  3. Import the JSON file into the new vault:")
    print("       python pwd_manager.py -v new_vault.enc -c new_config.json "
          "-i backup.json")
    print("Then securely delete the exported JSON file, as it contains your "
          "secrets in plain text.")
    print("The vault was not modified.")


def run_erase():
    targets = [p for p in (VAULT_PATH, CONFIG_PATH) if os.path.exists(p)]
    if not targets:
        print("Nothing to erase: no vault file (%s) or config file (%s) "
              "was found." % (VAULT_PATH, CONFIG_PATH))
        return 0
    print("Warning: this will permanently delete the vault file %s and the "
          "config file %s." % (VAULT_PATH, CONFIG_PATH))
    if not ask_yes_no("Erase the vault and its config?"):
        print("Erase cancelled. Nothing was deleted.")
        return 0
    errors = 0
    for path in (VAULT_PATH, CONFIG_PATH):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError as exc:
            errors += 1
            print("Error: could not delete %s (%s)." % (path, exc))
    if errors:
        return 1
    print("The vault and config files have been erased.")
    return 0


def config_missing_error():
    print("Error: the vault file %s exists but the config file %s is missing. "
          "The config file is required to unlock the vault. Please restore "
          "the config file (e.g. from a backup) and try again."
          % (VAULT_PATH, CONFIG_PATH))


def _prepare_path(path):
    path = os.path.abspath(os.path.expanduser(path))
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path


def apply_args(args):
    """Apply flags. Returns an exit code on fatal error, else None."""
    global VAULT_PATH, CONFIG_PATH
    try:
        if args.vault_path:
            VAULT_PATH = _prepare_path(args.vault_path)
        if args.config_path:
            CONFIG_PATH = _prepare_path(args.config_path)
    except OSError as exc:
        print("Error: could not prepare the custom path (%s)." % exc)
        return 2

    ttl_flags = (
        ("clipboard_ttl", args.clipboard_ttl, "-t",
         "Clipboard auto-clear set to %s seconds."),
        ("hide_delay", args.hide_delay, "-p",
         "Password hide delay set to %s seconds."),
        ("autolock", args.autolock, "-a",
         "Auto-lock set to %s seconds."),
    )
    parsed = []
    for key, raw, flag, msg in ttl_flags:
        if raw is None:
            continue
        try:
            value = _parse_number(raw)
        except ValueError:
            print("Error: %s expects a number of seconds, got '%s'."
                  % (flag, raw))
            return 2
        parsed.append((key, value, msg))
    for key, value, msg in parsed:
        persist_setting(key, value)
        print(msg % _fmt_seconds(value))

    if args.import_file is not None or args.export_file is not None:
        fmt = (args.format or "").strip().lower()
        if fmt not in SUPPORTED_FORMATS:
            print("Error: unsupported format '%s'. Only 'json' is supported."
                  % args.format)
            return 2
    return None


def main(argv=None):
    global _autolock_armed
    args = build_parser().parse_args(argv)
    rc = apply_args(args)
    if rc is not None:
        return rc
    for d in {VAULT_DIR, os.path.dirname(VAULT_PATH),
              os.path.dirname(CONFIG_PATH)}:
        os.makedirs(d, exist_ok=True)
    try:
        os.chmod(VAULT_DIR, 0o700)
    except OSError:
        pass
    try:
        if args.change_key:
            print_change_key_advice()
            return 0
        if args.erase:
            return run_erase()
        if os.path.exists(VAULT_PATH) and not os.path.exists(CONFIG_PATH):
            config_missing_error()
            return 2
        if args.export_file is not None:
            if not os.path.exists(VAULT_PATH):
                run_setup()
            vault = run_unlock()
            return export_vault(vault, args.export_file)
        if args.import_file is not None:
            print("Warning: importing will add secrets to your vault. "
                  "Please back up your vault (%s and %s) before continuing."
                  % (VAULT_PATH, CONFIG_PATH))
            if not os.path.exists(VAULT_PATH):
                run_setup()
            vault = run_unlock()
            return run_import(vault, args.import_file)
        if not os.path.exists(VAULT_PATH):
            run_setup()
        while True:
            vault = run_unlock()
            _autolock_armed = True
            try:
                main_menu(vault)
            except AutoLocked:
                vault = None
                print("Vault locked after %s seconds of inactivity. "
                      "Please re-authenticate."
                      % _fmt_seconds(autolock_seconds()))
            except ManualLock:
                vault = None
                print("Vault locked. Please re-authenticate.")
            finally:
                _autolock_armed = False
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
