#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
import shutil
import signal
import string
import subprocess
import sys
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_NOTE_LINES = 15
MAX_ATTEMPTS = 3
CLIPBOARD_TTL = 15
HIDE_DELAY = 5
AUTO_LOCK = 900
EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")
PREVIEW_COLUMNS = ("Name", "URL", "Login", "Category")
SUGGESTION_LENGTH = 20
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
CATEGORY_COLUMNS = ("ID", "Category")

BANNER = r"""
==============================================
           Vault Password Manager
==============================================
"""
COMPACT_BANNER = "=== Vault Password Manager ==="


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


class VaultLocked(Exception):
    """Raised when the vault locks itself after a period of inactivity."""


class ManualLock(Exception):
    """Raised when the user asks to lock the vault."""


# ---------------------------------------------------------------- inactivity timer

_lock_state = {"armed": False}
_HAS_ALARM = hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM")


def _on_alarm(signum, frame):
    raise VaultLocked()


def set_lock_timer(active):
    """Enable/disable inactivity locking (only while the vault is unlocked)."""
    _lock_state["armed"] = bool(active)


class _idle_guard:
    """Arm the inactivity alarm while waiting for one piece of user input.

    Each prompt starts a fresh period, so any interaction resets the timer.
    Where SIGALRM is unavailable the timeout is checked after the input.
    """

    def __enter__(self):
        self.limit = settings["auto_lock"] if _lock_state["armed"] else 0
        self.started = time.monotonic()
        if self.limit > 0 and _HAS_ALARM:
            self.previous = signal.signal(signal.SIGALRM, _on_alarm)
            signal.setitimer(signal.ITIMER_REAL, self.limit)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.limit > 0 and _HAS_ALARM:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, self.previous)
        if (exc_type is None and self.limit > 0
                and time.monotonic() - self.started > self.limit):
            raise VaultLocked()
        return False


# ---------------------------------------------------------------- paths


_custom_paths = {"config": None, "payload": None}


def vault_dir():
    return Path.home() / ".vault"


def config_path():
    return _custom_paths["config"] or vault_dir() / "config.json"


def payload_path():
    return _custom_paths["payload"] or vault_dir() / "vault.enc"


def set_custom_paths(payload=None, config=None):
    """Override the vault payload and/or config locations for this run."""
    if payload is not None:
        _custom_paths["payload"] = Path(payload).expanduser().absolute()
    if config is not None:
        _custom_paths["config"] = Path(config).expanduser().absolute()


# ---------------------------------------------------------------- settings

DEFAULT_SETTINGS = {"clipboard_ttl": CLIPBOARD_TTL, "hide_delay": HIDE_DELAY,
                    "auto_lock": AUTO_LOCK}
settings = dict(DEFAULT_SETTINGS)


def load_settings():
    """Read persisted settings from the config file, if any."""
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            stored = json.load(fh).get("settings", {})
    except (OSError, ValueError, AttributeError):
        return
    if not isinstance(stored, dict):
        return
    for key in DEFAULT_SETTINGS:
        value = stored.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            settings[key] = value


def persist_settings():
    """Store current settings in the config file when it already exists.

    When it does not exist yet, write_config() includes them at setup time.
    """
    path = config_path()
    if not path.exists():
        return
    try:
        with open(path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        if not isinstance(cfg, dict):
            return
        cfg["settings"] = dict(settings)
        _write_json_atomic(path, cfg)
    except (OSError, ValueError):
        pass


def _write_json_atomic(path, data):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------- I/O


_readline = None


def _get_readline():
    """Import readline lazily, only when talking to a terminal."""
    global _readline
    if _readline is None:
        _readline = False
        if sys.stdin.isatty() and sys.stdout.isatty():
            try:
                import readline as rl
            except ImportError:
                return None
            if "libedit" in (rl.__doc__ or ""):
                rl.parse_and_bind("bind ^I rl_complete")
            else:
                rl.parse_and_bind("tab: complete")
            rl.set_completer_delims("")
            _readline = rl
    return _readline or None


def _line_before_cursor(rl, text):
    if rl is None:
        return text
    buf = rl.get_line_buffer()
    try:
        end = rl.get_endidx()
    except Exception:
        end = len(buf)
    if not 0 <= end <= len(buf) or not buf[:end].endswith(text):
        end = len(buf)
    return buf[:end]


def complete_suffixes(candidates, line, text):
    """Matches for the whole `line`, trimmed to replace only the word `text`.

    Readline implementations (GNU or libedit) may split the line into words
    on spaces or symbols such as '@', '#' or '?'; whatever word they pass in
    `text`, the candidate is matched against the full line and the part that
    replaces `text` is returned.
    """
    start = len(line) - len(text) if line.endswith(text) else 0
    found = sorted({c for c in candidates if c and c.startswith(line)})
    return [c[start:] for c in found]


def make_completer(candidates):
    """Complete the whole line buffer against `candidates` (exact prefix)."""
    rl = _get_readline()
    matches = []

    def complete(text, state):
        if state == 0:
            matches[:] = complete_suffixes(candidates, _line_before_cursor(rl, text), text)
        return matches[state] if state < len(matches) else None

    return complete


def read_line(prompt="", completions=None):
    rl = _get_readline() if completions is not None else None
    if rl is not None:
        rl.set_completer(make_completer(completions))
    try:
        with _idle_guard():
            return input(prompt)
    except EOFError:
        print()
        raise QuitProgram()
    finally:
        if rl is not None:
            rl.set_completer(None)


def read_hidden(prompt=""):
    if sys.stdin.isatty():
        try:
            with _idle_guard():
                return getpass.getpass(prompt)
        except EOFError:
            print()
            raise QuitProgram()
    sys.stdout.write(prompt)
    sys.stdout.flush()
    with _idle_guard():
        line = sys.stdin.readline()
    if not line:
        print()
        raise QuitProgram()
    return line.rstrip("\r\n")


_last_suggestion = None


def generate_password(length=SUGGESTION_LENGTH):
    """Random password with at least one lower, upper, digit and symbol."""
    symbols = "!@#$%^&*-_=+?"
    alphabet = string.ascii_letters + string.digits + symbols
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw) and any(c in symbols for c in pw)):
            return pw


def read_password(prompt):
    """Show a fresh random suggestion, then read the real password."""
    global _last_suggestion
    suggestion = generate_password()
    while suggestion == _last_suggestion:
        suggestion = generate_password()
    _last_suggestion = suggestion
    if not sys.stdin.isatty():
        print()  # the previous prompt line was not terminated by an echoed Enter
    print("Suggested password: %s" % suggestion)
    return read_hidden(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


# ---------------------------------------------------------------- crypto / storage


def derive_key(master, salt):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    return cfg


def write_config(salt):
    cfg = {"version": CONFIG_VERSION, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS, "salt": salt.hex(),
           "settings": dict(settings)}
    config_path().parent.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(config_path(), cfg)
    return cfg


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @classmethod
    def create(cls, master, cfg):
        key = derive_key(master, bytes.fromhex(cfg["salt"]))
        vault = cls(Fernet(key), {"next_id": 1, "items": [],
                                  "next_category_id": 1, "categories": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master, cfg):
        key = derive_key(master, bytes.fromhex(cfg["salt"]))
        fernet = Fernet(key)
        token = payload_path().read_bytes()
        try:
            data = json.loads(fernet.decrypt(token).decode("utf-8"))
        except InvalidToken:
            return None
        data.setdefault("categories", [])
        data.setdefault("next_category_id", 1)
        return cls(fernet, data)

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        path = payload_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(token)
        os.replace(tmp, path)

    def add(self, name, url, login, password, notes, category=None, save=True):
        item = {"id": self.data["next_id"], "name": name, "url": url,
                "login": login, "password": password, "notes": notes,
                "category": category}
        self.data["next_id"] += 1
        self.items.append(item)
        if save:
            self.save()
        return item

    def sorted_items(self):
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def delete(self, item_id):
        self.data["items"] = [i for i in self.items if i["id"] != item_id]
        self.save()

    def update(self, item, field, value):
        item[field] = value
        self.save()

    # -- categories

    @property
    def categories(self):
        return self.data["categories"]

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text):
        """Look up a category by its ID typed as text; None if unknown."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name, save=True):
        cat = {"id": self.data["next_category_id"], "name": name}
        self.data["next_category_id"] += 1
        self.categories.append(cat)
        if save:
            self.save()
        return cat

    def category_by_name(self, name):
        for cat in self.sorted_categories():
            if cat["name"] == name:
                return cat
        return None

    def export_records(self):
        return [{"name": i.get("name", ""), "url": i.get("url", ""),
                 "login": i.get("login", ""), "password": i.get("password", ""),
                 "notes": i.get("notes", ""),
                 "category": self.category_name(i.get("category"))}
                for i in self.sorted_items()]

    def import_records(self, records):
        """Add all records in one save; creates missing categories by name.

        A record identical (all exported fields) to a secret already in the
        vault is not duplicated, so re-importing an export is idempotent.
        """
        existing = {tuple(r[f] for f in EXPORT_FIELDS) for r in self.export_records()}
        for rec in records:
            if tuple(rec[f] for f in EXPORT_FIELDS) in existing:
                continue
            cat_name = rec["category"]
            cat_id = None
            if cat_name:
                cat = self.category_by_name(cat_name) or self.add_category(cat_name, save=False)
                cat_id = cat["id"]
            self.add(rec["name"], rec["url"], rec["login"], rec["password"],
                     rec["notes"], cat_id, save=False)
        self.save()
        return len(records)

    def rename_category(self, cat, name):
        cat["name"] = name
        self.save()

    def category_usage(self, cat_id):
        return sum(1 for i in self.items if i.get("category") == cat_id)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [i for i in self.sorted_items()
                if query in i["name"] or query in i["url"] or query in i["login"]]


# ---------------------------------------------------------------- display


def format_grid(columns, rows):
    widths = [max(len(columns[c]), *(len(r[c]) for r in rows)) for c in range(len(columns))]

    def fmt(cells):
        return "| " + " | ".join(cell.ljust(w) for cell, w in zip(cells, widths)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = [sep, fmt(columns), sep] + [fmt(r) for r in rows] + [sep]
    return "\n".join(lines)


def render_table(items, vault=None):
    if not items:
        return "Empty!"

    def cat_name(item):
        return vault.category_name(item.get("category")) if vault else ""

    rows = [[str(i["id"]), cat_name(i), i["name"], i["url"], i["login"]]
            for i in sorted(items, key=lambda i: i["id"])]
    return format_grid(COLUMNS, rows)


def render_categories(vault):
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return format_grid(CATEGORY_COLUMNS, [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt):
    """Ask a yes/no question; default is No. Re-prompts on anything else."""
    while True:
        answer = read_line("%s [y / n]: " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False


def read_notes():
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


# ---------------------------------------------------------------- flows


def setup():
    print(BANNER)
    print("Welcome! No vault was found, so let's create one.")
    while True:
        key = read_hidden("Choose a master key: ")
        confirm = read_hidden("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long." % MIN_KEY_LENGTH)
            print()
            print("Welcome! Let's try creating your vault again.")
            continue
        if key != confirm:
            print("Error: the keys do not match.")
            print()
            print("Welcome! Let's try creating your vault again.")
            continue
        break
    salt = secrets.token_bytes(16)
    cfg = write_config(salt)
    Vault.create(key, cfg)
    print("Vault created successfully.")
    print("Your salt is: %s" % cfg["salt"])
    print("Please write it down and keep it somewhere safe.")
    print()


def check_config_present():
    """Integrity guard: an existing vault cannot be unlocked without its config."""
    if payload_path().exists() and not config_path().exists():
        print("Error: vault data found at %s but the config file %s is missing. "
              "The config file is required to unlock the vault; please restore it "
              "from a backup." % (payload_path(), config_path()))
        sys.exit(2)


def unlock():
    set_lock_timer(False)
    check_config_present()
    try:
        cfg = load_config()
        bytes.fromhex(cfg["salt"])
    except (ValueError, KeyError, TypeError, OSError):
        print("Error: the config file %s is invalid." % config_path(), file=sys.stderr)
        sys.exit(2)
    print(BANNER)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_hidden("Enter master key: ")
        vault = Vault.open(master, cfg)
        if vault is not None:
            set_lock_timer(True)
            return vault
        print("Error: incorrect master key (attempt %d of %d)." % (attempt, MAX_ATTEMPTS))
    print("Too many failed attempts. The vault is locked; master key not accepted.")
    sys.exit(1)


def add_secret(vault):
    print()
    print("Add a new secret")
    category = None
    if vault.categories:
        print(render_categories(vault))
        cat = vault.find_category(read_line("Category ID (leave empty to skip): "))
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    logins = {i["login"] for i in vault.items if i.get("login")}
    login = read_line("Login: ", completions=logins)
    password = read_password("Password: ")
    print("Notes (finish with a blank line, max %d lines):" % MAX_NOTE_LINES)
    notes = read_notes()
    item = vault.add(name, url, login, password, notes, category)
    print("Secret '%s' saved with ID %d." % (item["name"], item["id"]))


EDIT_FIELDS = (("c", "category"), ("n", "name"), ("u", "url"), ("l", "login"),
               ("p", "password"), ("o", "notes"))
EDIT_PROMPT = "  ".join("[%s] %s" % kv for kv in EDIT_FIELDS) + "  [b] back: "


def edit_category(vault, item):
    """Returns True when the category was changed."""
    current = vault.category_name(item.get("category"))
    print("Current category: %s" % (current or "Empty!"))
    print(render_categories(vault))
    if not vault.categories:
        return False
    cat = vault.find_category(read_line("New category ID: "))
    if cat is None:
        print("Unknown category ID; the category was not changed.")
        return False
    vault.update(item, "category", cat["id"])
    print("Category changed to '%s'." % cat["name"])
    return True


def edit_field(vault, item, field):
    if field == "password":
        print("Current password: %s" % ("*" * 8 if item.get("password") else "Empty!"))
        value = read_password("New password: ")
    elif field == "notes":
        print("Current notes:")
        print(item.get("notes") or "Empty!")
        print("New notes (finish with a blank line, max %d lines):" % MAX_NOTE_LINES)
        value = read_notes()
    else:
        print("Current %s: %s" % (field, item.get(field, "")))
        value = read_line("New %s: " % field)
    vault.update(item, field, value)
    print("The %s was updated." % field)


def edit_item(vault, item):
    keys = dict(EDIT_FIELDS)
    while True:
        print("Edit secret")
        choice = read_line(EDIT_PROMPT).strip().lower()
        if choice == "b":
            return
        field = keys.get(choice)
        if field is None:
            continue
        if field == "category":
            if edit_category(vault, item):
                return
            continue
        edit_field(vault, item, field)
        return


def show_item(vault, item):
    clear_screen()
    print(COMPACT_BANNER)
    print(render_table([item], vault))
    if item.get("notes"):
        print("Notes:")
        print(item["notes"])


COPY_FIELDS = (("l", "login"), ("p", "password"), ("u", "url"))


class ClipboardError(Exception):
    """No usable clipboard mechanism."""


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd, clear_cmd_or_None) for this system."""
    if shutil.which("pbcopy") and shutil.which("pbpaste"):
        return ["pbcopy"], ["pbpaste"], None
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy") and shutil.which("wl-paste"):
        return ["wl-copy"], ["wl-paste", "--no-newline"], ["wl-copy", "--clear"]
    if shutil.which("xclip"):
        return (["xclip", "-selection", "clipboard"],
                ["xclip", "-selection", "clipboard", "-o"], None)
    if shutil.which("xsel"):
        return (["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--output"],
                ["xsel", "--clipboard", "--clear"])
    if shutil.which("wl-copy") and shutil.which("wl-paste"):
        return ["wl-copy"], ["wl-paste", "--no-newline"], ["wl-copy", "--clear"]
    raise ClipboardError("no clipboard tool (pbcopy, wl-copy, xclip or xsel) was found")


def _run_clip(cmd, data=None):
    try:
        proc = subprocess.run(cmd, input=(data or "").encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(str(exc))
    if proc.returncode != 0:
        raise ClipboardError("%s exited with status %d" % (cmd[0], proc.returncode))
    return proc.stdout.decode("utf-8", "replace")


def clipboard_copy(text):
    copy_cmd, _, _ = _clipboard_commands()
    _run_clip(copy_cmd, text)


def clipboard_clear_if_unchanged(text):
    """Clear the clipboard only if it still holds `text`. Returns True if cleared."""
    copy_cmd, paste_cmd, clear_cmd = _clipboard_commands()
    if _run_clip(paste_cmd) != text:
        return False
    if clear_cmd:
        _run_clip(clear_cmd)
    else:
        _run_clip(copy_cmd, "")
    return True


def _countdown_line(text):
    if sys.stdout.isatty():
        sys.stdout.write("\r\033[K" + text)
    else:
        sys.stdout.write(text + "\n")
    sys.stdout.flush()


def copy_field(item, field, ttl=None):
    if ttl is None:
        ttl = settings["clipboard_ttl"]
    ttl = max(0, ttl)
    value = item.get(field) or ""
    if not value:
        print("Nothing to copy: the %s is empty." % field)
        return
    try:
        clipboard_copy(value)
    except ClipboardError as exc:
        print("Error: the clipboard is not available (%s)." % exc)
        return
    print("The %s was copied to the clipboard. It will be cleared in %d seconds "
          "(Ctrl-C to clear now)." % (field, ttl))
    try:
        for remaining in range(ttl, 0, -1):
            _countdown_line("Clearing clipboard in %2d s..." % remaining)
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    if sys.stdout.isatty():
        sys.stdout.write("\n")
    try:
        if clipboard_clear_if_unchanged(value):
            print("Clipboard cleared.")
        else:
            print("The clipboard was changed by another application; left untouched.")
    except ClipboardError as exc:
        print("Error: could not clear the clipboard (%s)." % exc)


def reveal_password(item, delay=None):
    if delay is None:
        delay = settings["hide_delay"]
    delay = max(0, delay)
    pw = item.get("password") or ""
    if not pw:
        print("Nothing to show: the password is empty.")
        return
    tty = sys.stdout.isatty()
    sys.stdout.write("Password: %s" % pw + ("" if tty else "\n"))
    sys.stdout.flush()
    try:
        time.sleep(delay)
    except KeyboardInterrupt:
        pass
    mask_len = secrets.choice([n for n in range(8, 17) if n != len(pw)])
    masked = "Password: %s" % ("*" * mask_len)
    if tty:
        sys.stdout.write("\r\033[K" + masked + "\n")
    else:
        sys.stdout.write(masked + "\n")
    sys.stdout.flush()


def item_prompt(item):
    parts = ["[s] new search, [b] back to menu, [e] edit, [d] delete"]
    copies = ["(%s)%s" % (key, field[1:]) for key, field in COPY_FIELDS if item.get(field)]
    if copies:
        parts.append("copy: " + " ".join(copies))
    if item.get("password"):
        parts.append("(o) show password")
    return " | ".join(parts) + ": "


def item_view(vault, item):
    """Show a single item. Returns 's' for a new search or 'b' for the menu."""
    show_item(vault, item)
    copy_keys = dict(COPY_FIELDS)
    while True:
        choice = read_line(item_prompt(item)).strip().lower()
        if choice in ("s", "b"):
            return choice
        if choice in copy_keys:
            copy_field(item, copy_keys[choice])
        elif choice == "o":
            reveal_password(item)
        elif choice == "e":
            edit_item(vault, item)
            show_item(vault, item)
        elif choice == "d":
            if confirm("Delete secret '%s' permanently?" % item["name"]):
                vault.delete(item["id"])
                print("Secret '%s' deleted." % item["name"])
                return "b"
            print("The secret was kept.")


def pick_category(vault):
    print(render_categories(vault))
    if not vault.categories:
        return None
    cat = vault.find_category(read_line("Category ID: "))
    if cat is None:
        print("Unknown category ID.")
    return cat


def categories_menu(vault):
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        print("Categories")
        print(render_categories(vault))
        choice = read_line("[a] add category  [r] rename category  [d] delete category"
                           "  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            cat = vault.add_category(name)
            print("Category '%s' added with ID %d." % (cat["name"], cat["id"]))
        elif choice == "r":
            cat = pick_category(vault)
            if cat is None:
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat, name)
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = pick_category(vault)
            if cat is None:
                continue
            used = vault.category_usage(cat["id"])
            if used:
                print("Cannot delete category '%s': it is assigned to %d secret(s)."
                      % (cat["name"], used))
                continue
            if confirm("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("The category was kept.")


def search(vault):
    while True:
        query = read_line("Enter search query ([s] search, [a] add, [b] back, [q] quit): ",
                          completions={i["name"] for i in vault.items})
        if len(query) == 1 and query.lower() in "sabq":
            cmd = query.lower()
            if cmd == "s":
                continue
            if cmd == "a":
                add_secret(vault)
                return
            if cmd == "q":
                raise QuitProgram()
            return  # 'b'
        if query == "":
            print("The search query cannot be empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results, vault))
            choice = read_line("Select a result by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "s":
            continue
        return


def lock(reason):
    """Lock the vault and run the unlock flow again; returns the reopened vault."""
    set_lock_timer(False)
    print()
    print(reason)
    return unlock()


def main_menu(vault):
    while True:
        try:
            menu_step(vault)
        except VaultLocked:
            vault = lock("The vault was locked after %d seconds of inactivity. "
                         "Please re-authenticate." % settings["auto_lock"])
        except ManualLock:
            vault = lock("The vault is locked. Please re-authenticate.")


def menu_step(vault):
    """Show the main menu once and run the chosen command."""
    clear_screen()
    print(COMPACT_BANNER)
    print("%d saved in the vault" % len(vault.items))
    print("[s] search  [all] show all  [a] add  [cat] categories  [l] lock  [q] quit")
    choice = read_line("> ").strip().lower()
    if choice == "l":
        raise ManualLock()
    if choice == "s":
        search(vault)
    elif choice == "all":
        print(render_table(vault.sorted_items(), vault))
        search(vault)
    elif choice == "a":
        add_secret(vault)
    elif choice == "cat":
        categories_menu(vault)
    elif choice == "q":
        raise QuitProgram()


# ---------------------------------------------------------------- import / export

SUPPORTED_FORMATS = ("json",)


class ImportFileError(Exception):
    """The import file cannot be used."""


def _text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def read_import_file(path):
    """Parse and validate an import file; returns normalized records."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        raise ImportFileError("cannot open the file %s (%s)." % (path, reason))
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ImportFileError("the file %s does not contain valid JSON (%s)." % (path, exc))
    if not isinstance(data, list):
        raise ImportFileError("the file %s must contain a JSON array of objects." % path)
    records = []
    for index, element in enumerate(data, 1):
        if not isinstance(element, dict):
            raise ImportFileError("element %d of %s is not a JSON object; nothing was imported."
                                  % (index, path))
        records.append({field: _text(element.get(field)) for field in EXPORT_FIELDS})
    return records


def export_vault(vault, path):
    path = Path(path).expanduser()
    try:
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(vault.export_records(), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: cannot write the export file %s (%s)." % (path, exc.strerror or exc))
        return 1
    print("%d items have been exported to %s." % (len(vault.items), path))
    return 0


def import_vault(vault, path):
    try:
        records = read_import_file(path)
    except ImportFileError as exc:
        print("Error: %s" % exc)
        return 1
    if not records:
        print("The file %s contains no items; nothing was imported." % path)
        return 0
    rows = [[r["name"], r["url"], r["login"], r["category"]] for r in records]
    print(format_grid(PREVIEW_COLUMNS, rows))
    if not confirm("Import these %d items?" % len(records)):
        print("Import cancelled; nothing was changed.")
        return 0
    count = vault.import_records(records)
    print("%d items have been imported." % count)
    return 0


# ---------------------------------------------------------------- entry point


def parse_args(argv):
    import argparse
    parser = argparse.ArgumentParser(prog="pwd_manager.py",
                                     description="Encrypted command-line password manager.")
    parser.add_argument("-t", type=int, dest="clipboard_ttl", metavar="N",
                        help="clipboard auto-clear seconds (default %d)" % CLIPBOARD_TTL)
    parser.add_argument("-p", type=int, dest="hide_delay", metavar="N",
                        help="password hide delay in seconds (default %d)" % HIDE_DELAY)
    parser.add_argument("-a", type=int, dest="auto_lock", metavar="N",
                        help="auto-lock seconds (default %d)" % AUTO_LOCK)
    parser.add_argument("-v", dest="vault_path", metavar="PATH", help="vault payload path")
    parser.add_argument("-c", dest="config_path", metavar="PATH", help="metadata path")
    parser.add_argument("-i", dest="import_file", metavar="FILE", help="import secrets from FILE")
    parser.add_argument("-x", dest="export_file", metavar="FILE", help="export secrets to FILE")
    parser.add_argument("-e", dest="erase", action="store_true",
                        help="erase the vault and config files, then exit")
    parser.add_argument("-k", dest="change_key", action="store_true",
                        help="show how to change the master key, then exit")
    parser.add_argument("-f", dest="format", metavar="FORMAT", default="json",
                        help="file format for import/export (only 'json')")
    return parser.parse_args(argv)


TTL_MESSAGES = (("clipboard_ttl", "Clipboard auto-clear set to %d seconds."),
                ("hide_delay", "Password hide delay set to %d seconds."),
                ("auto_lock", "Auto-lock set to %d seconds."))


CHANGE_KEY_GUIDANCE = """\
Changing the master key is not done in place. To use a new master key:
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired key (use new paths with -v/-c, or
     erase the old vault with -e once the export has been verified):
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG
  3. Import that JSON into the new vault:
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG -i backup.json
Afterwards, delete the JSON export securely: it holds your secrets in clear text."""


def erase_vault():
    targets = (payload_path(), config_path())
    try:
        confirmed = confirm("Erase the vault %s and the config %s permanently?" % targets)
    except QuitProgram:
        confirmed = False
    if not confirmed:
        print("Erase cancelled; nothing was deleted.")
        return 0
    for path in targets:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            print("Error: cannot delete %s (%s)." % (path, exc.strerror or exc))
            return 1
    print("The vault and its config file have been deleted.")
    return 0


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    set_custom_paths(args.vault_path, args.config_path)
    if args.change_key:
        print(CHANGE_KEY_GUIDANCE)
        return 0
    if args.erase:
        return erase_vault()
    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and args.format.lower() not in SUPPORTED_FORMATS:
        print("Error: unsupported format '%s'. Supported formats: %s."
              % (args.format, ", ".join(SUPPORTED_FORMATS)))
        return 2

    load_settings()
    changed = False
    for key, message in TTL_MESSAGES:
        value = getattr(args, key)
        if value is not None:
            settings[key] = value
            print(message % value)
            changed = True
    if changed:
        persist_settings()

    for path in (payload_path(), config_path()):
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if args.import_file is not None:
            print("Warning: importing adds items to your vault. Please back up your vault "
                  "(%s and %s) before continuing." % (payload_path(), config_path()))
        check_config_present()
        if not payload_path().exists():
            setup()
        vault = unlock()
        if args.export_file is not None:
            return export_vault(vault, args.export_file)
        if args.import_file is not None:
            return import_vault(vault, args.import_file)
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
