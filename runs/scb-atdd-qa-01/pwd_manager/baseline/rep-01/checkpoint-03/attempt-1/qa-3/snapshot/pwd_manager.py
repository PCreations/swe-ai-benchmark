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
VAULT_FILE = os.path.join(VAULT_DIR, "vault.enc")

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


def read_line(prompt="", completions=None):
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
    if value != value or value < 0:
        return None
    return value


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
    return _env_seconds(("PWD_MANAGER_CLIPBOARD_TTL", "VAULT_CLIPBOARD_TTL",
                         "CLIPBOARD_TTL"),
                        (("CLIPBOARD", "CLIP"),
                         ("TTL", "TIMEOUT", "CLEAR", "DELAY", "SECONDS",
                          "LIFETIME", "EXPIR")),
                        DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return _env_seconds(("PWD_MANAGER_HIDE_DELAY", "VAULT_HIDE_DELAY",
                         "HIDE_DELAY"),
                        (("HIDE", "REVEAL", "SHOW"),
                         ("DELAY", "TTL", "TIMEOUT", "SECONDS")),
                        DEFAULT_HIDE_DELAY)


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
        out("Choose a master key for your new vault.")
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


def confirm(prompt):
    """Yes/no prompt with a default of No. Returns True only for 'y'."""
    while True:
        answer = read_line("%s [y / n]: " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        out("Please answer 'y' or 'n'.")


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
            copy_to_clipboard(COPY_LABELS[field], item.get(field) or "")
            redraw = False
            continue
        if choice == "o":
            show_password(item.get("password") or "")
            redraw = False
            continue
        if choice == "s":
            return "search"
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
        out("(s)earch  |  show (all)  |  (a)dd  |  (cat)egories  |  (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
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


def main():
    os.makedirs(VAULT_DIR, exist_ok=True)
    try:
        if not os.path.exists(VAULT_FILE):
            setup()
        vault = unlock()
        main_menu(vault)
    except QuitProgram:
        out("Goodbye!")
    except (EndOfInput, KeyboardInterrupt):
        out()
        out("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
