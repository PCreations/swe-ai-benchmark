#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import hashlib
import json
import os
import secrets as _secrets
import sys

from cryptography.fernet import Fernet, InvalidToken

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]


_CUSTOM_PAYLOAD = None
_CUSTOM_CONFIG = None


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    if _CUSTOM_CONFIG:
        return _CUSTOM_CONFIG
    return os.path.join(vault_dir(), "config.json")


def payload_path():
    if _CUSTOM_PAYLOAD:
        return _CUSTOM_PAYLOAD
    return os.path.join(vault_dir(), "vault.enc")


def settings_path():
    return os.path.join(vault_dir(), "settings.json")


def load_settings():
    try:
        with open(settings_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(updates):
    data = load_settings()
    data.update(updates)
    os.makedirs(vault_dir(), exist_ok=True)
    tmp = settings_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, settings_path())


def _stored_number(key):
    value = load_settings().get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


# ---------------------------------------------------------------- I/O helpers

class Quit(Exception):
    """Raised to leave the program cleanly."""


def _interactive():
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
        return _readline is not None
    try:
        # Treat the whole line as a single completion token so names containing
        # spaces, '@', '#', '?' etc. complete correctly.
        _readline.set_completer_delims("")
        if "libedit" in (_readline.__doc__ or ""):
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
    except Exception:
        pass
    _READLINE_READY = True
    return True


def make_completer(candidates):
    """Return a readline completer over the given candidate strings."""
    values = []
    for c in candidates:
        if c and c not in values:
            values.append(c)

    def complete(text, state):
        if state == 0:
            full = text
            matches = [v for v in values if v.startswith(full)]
            if not matches:
                low = full.lower()
                matches = [v for v in values if v.lower().startswith(low)]
            if not matches and full:
                low = full.lower()
                matches = [v for v in values if low in v.lower()]
            complete.matches = sorted(matches)
        matches = getattr(complete, "matches", [])
        return matches[state] if state < len(matches) else None

    return complete


class Relocked(Exception):
    """Raised after the vault was re-unlocked following a lock."""


class _IdleTimeout(Exception):
    """Raised internally when an unlocked prompt stays idle past the auto-lock limit."""


_AUTOLOCK_HOOK = None
_LAST_ACTIVITY = None
_STDIN_BUF = b""


def _now():
    import time
    return time.monotonic()


def _idle_deadline():
    """Absolute monotonic deadline for the current prompt, or None."""
    if _AUTOLOCK_HOOK is None or _LAST_ACTIVITY is None:
        return None
    limit = autolock_seconds()
    if not limit or limit <= 0:
        return None
    return _LAST_ACTIVITY + limit


def prompt(text="", completions=None):
    global _LAST_ACTIVITY
    deadline = _idle_deadline()
    hook = _AUTOLOCK_HOOK
    try:
        line = _raw_prompt(text, completions, deadline)
    except _IdleTimeout:
        sys.stdout.write("\n")
        sys.stdout.flush()
        if hook is not None:
            hook()
        raise Quit()
    now = _now()
    last, _LAST_ACTIVITY = _LAST_ACTIVITY, now
    if hook is not None and last is not None and _AUTOLOCK_HOOK is hook:
        limit = autolock_seconds()
        if limit > 0 and now - last > limit:
            hook()
    return line


def _tty_input(text, deadline):
    if deadline is None:
        return input(text)
    import signal
    remaining = deadline - _now()
    if remaining <= 0:
        raise _IdleTimeout()
    if not hasattr(signal, "setitimer"):
        return input(text)

    def on_alarm(signum, frame):
        raise _IdleTimeout()

    previous = signal.signal(signal.SIGALRM, on_alarm)
    signal.setitimer(signal.ITIMER_REAL, remaining)
    try:
        return input(text)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _read_line_fd(deadline):
    """Read one line from fd 0 with an optional deadline. Returns None on EOF."""
    global _STDIN_BUF
    import select
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, ValueError, OSError):
        fd = None
    if fd is None:
        line = sys.stdin.readline()
        return line if line != "" else None
    while b"\n" not in _STDIN_BUF:
        if deadline is not None:
            remaining = deadline - _now()
            if remaining <= 0:
                raise _IdleTimeout()
            try:
                ready, _, _ = select.select([fd], [], [], remaining)
            except (OSError, ValueError):
                ready = [fd]
            if not ready:
                raise _IdleTimeout()
        chunk = os.read(fd, 4096)
        if not chunk:
            if _STDIN_BUF:
                data, _STDIN_BUF = _STDIN_BUF, b""
                return data.decode("utf-8", errors="replace")
            return None
        _STDIN_BUF += chunk
    idx = _STDIN_BUF.index(b"\n")
    data, _STDIN_BUF = _STDIN_BUF[:idx + 1], _STDIN_BUF[idx + 1:]
    return data.decode("utf-8", errors="replace")


def _raw_prompt(text="", completions=None, deadline=None):
    if _interactive() and _setup_readline():
        try:
            _readline.set_completer(make_completer(completions) if completions else None)
        except Exception:
            pass
        try:
            return _tty_input(text, deadline)
        except EOFError:
            sys.stdout.write("\n")
            raise Quit()
        finally:
            try:
                _readline.set_completer(None)
            except Exception:
                pass
    sys.stdout.write(text)
    sys.stdout.flush()
    line = _read_line_fd(deadline)
    if line is None:
        sys.stdout.write("\n")
        raise Quit()
    return line.rstrip("\r\n")


def prompt_hidden(text=""):
    if _interactive():
        try:
            return getpass.getpass(text)
        except EOFError:
            raise Quit()
    return _raw_prompt(text)


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def banner():
    print("=" * 44)
    print("          Vault Password Manager")
    print("=" * 44)


def compact_banner():
    print("--- Vault Password Manager ---")


# ---------------------------------------------------------------- clipboard etc.

DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5
SUGGEST_LENGTH = 20
SUGGEST_ALPHABET = ("abcdefghijklmnopqrstuvwxyz" "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                    "0123456789" "!#$%&*+-=?@^_")


def _env_number(names, default):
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


DEFAULT_AUTOLOCK = 900


def clipboard_ttl():
    stored = _stored_number("clipboard_ttl")
    if stored is not None:
        return stored
    return _env_number(("VAULT_CLIPBOARD_TTL", "CLIPBOARD_TTL", "PWD_MANAGER_CLIPBOARD_TTL"),
                       DEFAULT_CLIPBOARD_TTL)


def autolock_seconds():
    stored = _stored_number("autolock")
    if stored is not None:
        return stored
    return _env_number(("VAULT_AUTOLOCK",), DEFAULT_AUTOLOCK)


def hide_delay():
    stored = _stored_number("hide_delay")
    if stored is not None:
        return stored
    return _env_number(("VAULT_HIDE_DELAY", "HIDE_DELAY", "PWD_MANAGER_HIDE_DELAY"),
                       DEFAULT_HIDE_DELAY)


class ClipboardError(Exception):
    pass


_CLIPBOARD_TOOLS = [
    (["pbcopy"], ["pbpaste"]),
    (["wl-copy"], ["wl-paste", "--no-newline"]),
    (["xclip", "-selection", "clipboard"], ["xclip", "-selection", "clipboard", "-o"]),
    (["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--output"]),
]


def _clipboard_tools():
    import shutil
    tools = []
    for copy_cmd, paste_cmd in _CLIPBOARD_TOOLS:
        if shutil.which(copy_cmd[0]) and shutil.which(paste_cmd[0]):
            tools.append((copy_cmd, paste_cmd))
    return tools


def _run_tool(cmd, data=None):
    import subprocess
    try:
        proc = subprocess.run(cmd, input=(data.encode("utf-8") if data is not None else None),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=(None if data is not None else subprocess.DEVNULL),
                              timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def _pyperclip():
    try:
        import pyperclip
    except Exception:
        return None
    return pyperclip


def clipboard_copy(text):
    for copy_cmd, _ in _clipboard_tools():
        if _run_tool(copy_cmd, text) is not None:
            return
    pc = _pyperclip()
    if pc is not None:
        try:
            pc.copy(text)
            if pc.paste() == text:
                return
        except Exception:
            pass
    raise ClipboardError("no clipboard mechanism is available")


def clipboard_paste():
    for _, paste_cmd in _clipboard_tools():
        out = _run_tool(paste_cmd)
        if out is not None:
            return out
    pc = _pyperclip()
    if pc is not None:
        try:
            return pc.paste()
        except Exception:
            pass
    raise ClipboardError("no clipboard mechanism is available")


def clear_clipboard_if_unchanged(value):
    """Clear the clipboard unless its content no longer matches what we put there."""
    try:
        current = clipboard_paste()
    except ClipboardError as exc:
        print(f"Error: could not read the clipboard: {exc}")
        return False
    if current != value:
        print("Clipboard content was changed by another application; leaving it untouched.")
        return False
    try:
        clipboard_copy("")
    except ClipboardError as exc:
        print(f"Error: could not clear the clipboard: {exc}")
        return False
    print("Clipboard cleared.")
    return True


def _sleep(seconds):
    import time
    time.sleep(seconds)


def copy_with_countdown(value, label):
    try:
        clipboard_copy(value)
    except ClipboardError as exc:
        print(f"Error: could not copy to the clipboard: {exc}")
        return
    ttl = clipboard_ttl()
    print(f"{label} copied to clipboard.")
    try:
        remaining = ttl
        while remaining > 0:
            secs = int(remaining) if remaining == int(remaining) else int(remaining) + 1
            sys.stdout.write(f"\rClipboard will be cleared in {secs} seconds "
                             "(Ctrl-C to clear now)... ")
            sys.stdout.flush()
            step = min(1, remaining)
            _sleep(step)
            remaining -= step
        sys.stdout.write("\n")
    except KeyboardInterrupt:
        sys.stdout.write("\n")
    clear_clipboard_if_unchanged(value)


def mask_for(password):
    length = 12 if len(password) != 12 else 16
    return "*" * length


def reveal_password(password):
    sys.stdout.write(f"Password: {password}")
    sys.stdout.flush()
    try:
        delay = hide_delay()
        if delay > 0:
            _sleep(delay)
    except KeyboardInterrupt:
        pass
    sys.stdout.write("\r\033[2K" + f"Password: {mask_for(password)}\n")
    sys.stdout.flush()


_LAST_SUGGESTION = None


def generate_password(length=SUGGEST_LENGTH):
    global _LAST_SUGGESTION
    while True:
        pw = "".join(_secrets.choice(SUGGEST_ALPHABET) for _ in range(length))
        if pw != _LAST_SUGGESTION:
            _LAST_SUGGESTION = pw
            return pw


def prompt_password(text="Password: "):
    print(f"Suggested password (generated password): {generate_password()}")
    return prompt_hidden(text)


# ---------------------------------------------------------------- crypto/store

def derive_key(master, salt):
    raw = hashlib.pbkdf2_hmac("sha256", master.encode("utf-8"), salt, KDF_ITERATIONS)
    return base64.urlsafe_b64encode(raw)


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data


def write_config(salt_hex):
    data = {"version": CONFIG_VERSION, "format": "fernet-pbkdf2-sha256",
            "iterations": KDF_ITERATIONS, "salt": salt_hex}
    tmp = config_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, config_path())
    return data


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["secrets"]

    @property
    def categories(self):
        return self.data.setdefault("categories", [])

    # categories
    def add_category(self, name):
        new_id = int(self.data.get("next_category_id", 1))
        self.categories.append({"id": new_id, "name": name})
        self.data["next_category_id"] = new_id + 1
        self.save()
        return new_id

    def get_category(self, cat_id):
        for c in self.categories:
            if c["id"] == cat_id:
                return c
        return None

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def category_name(self, cat_id):
        c = self.get_category(cat_id) if cat_id is not None else None
        return c["name"] if c else ""

    def category_usage(self, cat_id):
        return sum(1 for s in self.items if s.get("category") == cat_id)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete(self, item_id):
        self.data["secrets"] = [s for s in self.items if s["id"] != item_id]
        self.save()

    @classmethod
    def create(cls, master, config):
        fernet = Fernet(derive_key(master, bytes.fromhex(config["salt"])))
        vault = cls(fernet, {"version": CONFIG_VERSION, "next_id": 1, "secrets": [],
                             "next_category_id": 1, "categories": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master, config):
        iterations = int(config.get("iterations", KDF_ITERATIONS))
        raw = hashlib.pbkdf2_hmac("sha256", master.encode("utf-8"),
                                  bytes.fromhex(config["salt"]), iterations)
        fernet = Fernet(base64.urlsafe_b64encode(raw))
        with open(payload_path(), "rb") as fh:
            token = fh.read().strip()
        try:
            plain = fernet.decrypt(token)
        except InvalidToken:
            return None
        return cls(fernet, json.loads(plain.decode("utf-8")))

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        tmp = payload_path() + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(token)
        os.replace(tmp, payload_path())
        try:
            os.chmod(payload_path(), 0o600)
        except OSError:
            pass

    def add(self, name, url, login, password, notes, category=None):
        new_id = int(self.data.get("next_id", 1))
        self.items.append({"id": new_id, "name": name, "url": url, "login": login,
                           "password": password, "notes": notes, "category": category})
        self.data["next_id"] = new_id + 1
        self.save()
        return new_id

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def sorted_items(self):
        return sorted(self.items, key=lambda s: s["id"])

    def search(self, query):
        return [s for s in self.sorted_items()
                if query in s.get("name", "") or query in s.get("url", "")
                or query in s.get("login", "")]


# ---------------------------------------------------------------- display

def _render(columns, rows):
    widths = [max(len(columns[i]), *(len(r[i]) for r in rows)) for i in range(len(columns))]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(cells):
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    print(sep)
    print(fmt(columns))
    print(sep)
    for r in rows:
        print(fmt(r))
    print(sep)


def print_table(items, vault=None):
    items = sorted(items, key=lambda s: s["id"])
    if not items:
        print("Empty!")
        return
    rows = [[str(s["id"]),
             vault.category_name(s.get("category")) if vault is not None else "",
             s.get("name", ""), s.get("url", ""), s.get("login", "")]
            for s in items]
    _render(COLUMNS, rows)


def print_categories(vault):
    cats = vault.sorted_categories()
    if not cats:
        print("Empty!")
        return
    _render(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(text):
    """Ask a yes/no question, default No. Returns True only for 'y'."""
    while True:
        answer = prompt(f"{text} [y / n]: ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print(f"Notes (up to {MAX_NOTE_LINES} lines, submit a blank line to finish):")
    lines = []
    while True:
        try:
            line = prompt("")
        except Quit:
            break
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def select_category(vault, text="Category ID: "):
    """Show the category table and ask for an ID. Returns the category or None."""
    print_categories(vault)
    choice = prompt(text).strip()
    if choice.isdigit():
        return vault.get_category(int(choice))
    return None


# ---------------------------------------------------------------- flows

def run_setup():
    while True:
        banner()
        print("Welcome! It looks like this is your first time here (welcome).")
        print("Let's create your vault. Choose a master key of at least "
              f"{MIN_KEY_LENGTH} characters.")
        key = prompt_hidden("Choose a master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        confirm = prompt_hidden("Confirm master key: ")
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        config = None
        if os.path.exists(config_path()):
            # Never clobber metadata that another vault may still depend on.
            try:
                config = load_config()
                bytes.fromhex(config["salt"])
            except (OSError, ValueError, KeyError, TypeError):
                config = None
        if config is None:
            config = write_config(_secrets.token_hex(16))
        salt_hex = config["salt"]
        Vault.create(key, config)
        print("Your vault has been created.")
        print(f"Your salt is: {salt_hex}")
        print("Please write down this salt and keep it in a safe place.")
        return


def unlock(config):
    banner()
    for _ in range(MAX_ATTEMPTS):
        key = prompt_hidden("Enter master key: ")
        vault = Vault.open(key, config)
        if vault is not None:
            print("Vault unlocked.")
            return vault
        print("Error: invalid master key.")
    print("Too many failed attempts. The vault is locked; "
          "restart with the correct master key.")
    raise SystemExit(1)


def add_flow(vault):
    print("Add a new secret")
    category = None
    if vault.categories:
        cat = select_category(vault, "Category ID (leave empty for none): ")
        category = cat["id"] if cat else None
    name = prompt("Name: ")
    url = prompt("URL: ")
    logins = sorted({s.get("login", "") for s in vault.items if s.get("login")})
    login = prompt("Login: ", completions=logins)
    password = prompt_password("Password: ")
    notes = read_notes()
    new_id = vault.add(name, url, login, password, notes, category)
    print(f"Secret saved with ID {new_id}.")


EDIT_FIELDS = {
    "c": "category", "category": "category", "1": "category",
    "n": "name", "name": "name", "2": "name",
    "u": "url", "url": "url", "3": "url",
    "l": "login", "login": "login", "4": "login",
    "p": "password", "password": "password", "5": "password",
    "o": "notes", "t": "notes", "notes": "notes", "6": "notes",
}
FIELD_LABELS = {"name": "Name", "url": "URL", "login": "Login",
                "password": "Password", "notes": "Notes"}


def edit_flow(vault, item):
    """Edit menu. Returns after a successful edit or when the user goes back."""
    while True:
        choice = prompt("Edit: [c] category  [n] name  [u] URL  [l] login  "
                        "[p] password  [o] notes  [b] back: ").strip().lower()
        if choice in ("b", "back", "0", ""):
            return
        field = EDIT_FIELDS.get(choice)
        if field is None:
            print("Unknown option.")
            continue
        if field == "category":
            current = vault.category_name(item.get("category"))
            print(f"Current category: {current or 'Empty!'}")
            if not vault.categories:
                print_categories(vault)
                continue
            cat = select_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID; the secret was not changed.")
                continue
            item["category"] = cat["id"]
            vault.save()
            print(f"Category updated to '{cat['name']}'.")
            return
        label = FIELD_LABELS[field]
        current = item.get(field, "")
        if field == "notes":
            print("Current notes:")
            print(current if current else "Empty!")
            item["notes"] = read_notes()
        else:
            print(f"Current {label}: {current}")
            if field == "password":
                item[field] = prompt_password(f"New {label}: ")
            else:
                item[field] = prompt(f"New {label}: ")
        vault.save()
        print(f"{label} updated.")
        return


COPY_FIELDS = {"l": ("login", "Login"), "p": ("password", "Password"), "u": ("url", "URL")}


def item_menu_text(item):
    parts = ["[e] edit", "[d] delete", "[s] search", "[b] back to menu"]
    copies = [f"({k}){FIELD[1:]}" for k, FIELD in
              (("l", "login"), ("p", "password"), ("u", "url"))
              if item.get(COPY_FIELDS[k][0])]
    text = "  ".join(parts)
    if copies:
        text += "  copy: " + " ".join(copies)
    if item.get("password"):
        text += "  [o] show password"
    return text + ": "


def item_view(vault, item):
    keep_screen = False
    while True:
        if not keep_screen:
            clear_screen()
        keep_screen = False
        compact_banner()
        print_table([item], vault)
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        choice = prompt(item_menu_text(item)).strip().lower()
        if choice in COPY_FIELDS:
            field, label = COPY_FIELDS[choice]
            value = item.get(field) or ""
            if not value:
                print(f"Nothing to copy: this secret has no {label.lower()}.")
            else:
                copy_with_countdown(value, label)
            keep_screen = True
            continue
        if choice == "o":
            password = item.get("password") or ""
            if not password:
                print("Nothing to show: this secret has no password.")
            else:
                reveal_password(password)
            keep_screen = True
            continue
        if choice == "s":
            return "search"
        if choice == "e":
            edit_flow(vault, item)
            continue
        if choice == "d":
            if ask_yes_no(f"Delete secret '{item.get('name', '')}'?"):
                vault.delete(item["id"])
                print("Secret deleted.")
                return "menu"
            print("Secret kept.")
            continue
        return "menu"


def category_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("Categories")
        print_categories(vault)
        choice = prompt("[a] add category  [r] rename category  [d] delete category  "
                        "[b] back: ").strip().lower()
        if choice == "a":
            name = prompt("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            new_id = vault.add_category(name)
            print(f"Category '{name}' added with ID {new_id}.")
        elif choice == "r":
            cat = select_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = prompt("New category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print(f"Category '{old}' renamed to '{name}'.")
        elif choice == "d":
            cat = select_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Error: unknown category ID.")
                continue
            used = vault.category_usage(cat["id"])
            if used:
                print(f"Error: category '{cat['name']}' is in use by {used} secret(s) "
                      "and cannot be deleted.")
                continue
            if ask_yes_no(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Category kept.")
        elif choice in ("b", "back"):
            return
        elif choice == "q":
            raise Quit()


def search_flow(vault):
    """Run the search prompt loop. Returns when control goes back to the menu."""
    while True:
        names = [s.get("name", "") for s in vault.sorted_items()]
        query = prompt("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ",
                       completions=names)
        if len(query) == 1 and query.lower() in "sabq":
            c = query.lower()
            if c == "s":
                continue
            if c == "a":
                add_flow(vault)
                return
            if c == "q":
                raise Quit()
            return  # b
        if query.strip() == "":
            print("The search query cannot be empty.")
            return

        results = []
        if query.strip().isdigit():
            found = vault.get(int(query.strip()))
            if found is not None:
                results = [found]
        if not results:
            results = vault.search(query)

        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = prompt("Select an item by ID: ").strip()
            selected = None
            if choice.isdigit():
                for r in results:
                    if r["id"] == int(choice):
                        selected = r
                        break
            if selected is None:
                return
        if item_view(vault, selected) == "search":
            continue
        return


_LOCK_CONFIG = None


def lock_vault(message):
    """Lock the vault, require re-authentication, then go back to the main menu."""
    global _AUTOLOCK_HOOK, _LAST_ACTIVITY
    hook = _AUTOLOCK_HOOK
    _AUTOLOCK_HOOK = None
    try:
        print(message)
        unlock(_LOCK_CONFIG)
    finally:
        _AUTOLOCK_HOOK = hook
        _LAST_ACTIVITY = _now()
    raise Relocked()


def install_autolock(config):
    global _AUTOLOCK_HOOK, _LAST_ACTIVITY, _LOCK_CONFIG
    _LOCK_CONFIG = config

    def relock():
        lock_vault("Vault locked due to inactivity.")

    _LAST_ACTIVITY = _now()
    _AUTOLOCK_HOOK = relock


def main_menu(vault):
    while True:
        try:
            _main_menu(vault)
        except Relocked:
            continue


def _main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [cat] categories  [l] lock  [q] quit")
        choice = prompt("> ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.sorted_items(), vault)
            search_flow(vault)
        elif choice == "a":
            add_flow(vault)
        elif choice == "cat":
            category_menu(vault)
        elif choice == "l":
            lock_vault("Vault locked.")
        elif choice == "q":
            raise Quit()


def parse_args(argv):
    import argparse

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            print(f"Error: {message}")
            raise SystemExit(2)

    parser = Parser(prog="pwd_manager.py", description="Vault password manager")
    parser.add_argument("-t", dest="clipboard_ttl", type=int, metavar="N",
                        help="clipboard auto-clear seconds (default 15)")
    parser.add_argument("-p", dest="hide_delay", type=int, metavar="N",
                        help="password hide delay seconds (default 5)")
    parser.add_argument("-a", dest="autolock", type=int, metavar="N",
                        help="auto-lock seconds (default 900)")
    parser.add_argument("-v", dest="vault_path", metavar="PATH", help="vault payload path")
    parser.add_argument("-c", dest="config_path", metavar="PATH", help="metadata path")
    parser.add_argument("-i", dest="import_file", metavar="FILE", help="import from FILE")
    parser.add_argument("-x", dest="export_file", metavar="FILE", help="export to FILE")
    parser.add_argument("-f", dest="format", metavar="FORMAT", default="json",
                        help="file format (only json is supported)")
    parser.add_argument("-e", dest="erase", action="store_true",
                        help="erase the vault and its config file")
    parser.add_argument("-k", dest="change_key", action="store_true",
                        help="show how to change the master key")
    return parser.parse_args(argv)


def print_change_key_advice():
    print("Changing the master key is not done in place; the vault was not modified.")
    print("To change your master key:")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x backup.json")
    print("  2. Create a new vault with the desired key (use new -v/-c paths, or erase")
    print("     the old vault with -e after exporting), choosing the new master key:")
    print("       python pwd_manager.py -v new_vault.enc -c new_config.json")
    print("  3. Import that JSON into the new vault:")
    print("       python pwd_manager.py -v new_vault.enc -c new_config.json -i backup.json")
    print("Then securely delete the exported JSON file, which contains plaintext secrets.")
    return 0


def erase_vault():
    vault_file, cfg_file = payload_path(), config_path()
    print("Erase mode: this permanently deletes the vault and its config file:")
    print(f"  Vault:  {vault_file}")
    print(f"  Config: {cfg_file}")
    try:
        confirmed = ask_yes_no("Are you sure you want to erase the vault?")
    except Quit:
        confirmed = False
    if not confirmed:
        print("Erase cancelled; nothing was deleted.")
        return 0
    errors = 0
    for path in (vault_file, cfg_file):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"Error: could not delete {path}: {exc}")
            errors += 1
    if errors:
        return 1
    print("The vault and config file have been deleted.")
    return 0


def apply_ttl_flags(args):
    updates = {}
    if args.clipboard_ttl is not None:
        updates["clipboard_ttl"] = args.clipboard_ttl
        print(f"Clipboard auto-clear set to {args.clipboard_ttl} seconds.")
    if args.hide_delay is not None:
        updates["hide_delay"] = args.hide_delay
        print(f"Password hide delay set to {args.hide_delay} seconds.")
    if args.autolock is not None:
        updates["autolock"] = args.autolock
        print(f"Auto-lock set to {args.autolock} seconds.")
    if updates:
        try:
            save_settings(updates)
        except OSError as exc:
            print(f"Error: could not save settings: {exc}")


def export_secrets(vault, path):
    records = []
    for s in vault.sorted_items():
        records.append({
            "name": s.get("name", "") or "",
            "url": s.get("url", "") or "",
            "login": s.get("login", "") or "",
            "password": s.get("password", "") or "",
            "notes": s.get("notes", "") or "",
            "category": vault.category_name(s.get("category")),
        })
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print(f"Error: could not write export file {path}: {exc}")
        return 1
    print(f"{len(records)} items have been exported to {path}")
    return 0


def _field(record, key):
    value = record.get(key, "")
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def import_secrets(vault, path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Error: could not open import file {path}: {exc}")
        return 1
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print(f"Error: invalid JSON in import file {path}: {exc}")
        return 1
    if not isinstance(data, list):
        print(f"Error: import file {path} must contain a JSON array.")
        return 1
    for index, element in enumerate(data):
        if not isinstance(element, dict):
            print(f"Error: element {index + 1} of import file {path} is not a JSON object; "
                  "nothing was imported.")
            return 1
    records = [{k: _field(e, k) for k in
                ("name", "url", "login", "password", "notes", "category")} for e in data]
    if not records:
        print("Empty!")
        print("0 items have been imported.")
        return 0
    _render(["Name", "URL", "Login", "Category"],
            [[r["name"], r["url"], r["login"], r["category"]] for r in records])
    if not ask_yes_no(f"Import these {len(records)} items?"):
        print("Import cancelled; nothing was changed.")
        return 0
    by_name = {}
    for c in vault.sorted_categories():
        by_name.setdefault(c["name"], c["id"])
    for r in records:
        cat_id = None
        cat_name = r["category"]
        if cat_name.strip():
            if cat_name not in by_name:
                new_id = int(vault.data.get("next_category_id", 1))
                vault.categories.append({"id": new_id, "name": cat_name})
                vault.data["next_category_id"] = new_id + 1
                by_name[cat_name] = new_id
            cat_id = by_name[cat_name]
        new_id = int(vault.data.get("next_id", 1))
        vault.items.append({"id": new_id, "name": r["name"], "url": r["url"],
                            "login": r["login"], "password": r["password"],
                            "notes": r["notes"], "category": cat_id})
        vault.data["next_id"] = new_id + 1
    vault.save()
    print(f"{len(records)} items have been imported.")
    return 0


def main(argv=None):
    global _CUSTOM_PAYLOAD, _CUSTOM_CONFIG
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.vault_path:
        _CUSTOM_PAYLOAD = os.path.abspath(os.path.expanduser(args.vault_path))
    if args.config_path:
        _CUSTOM_CONFIG = os.path.abspath(os.path.expanduser(args.config_path))
    if args.change_key:
        return print_change_key_advice()
    if args.erase:
        return erase_vault()
    apply_ttl_flags(args)
    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and (args.format or "").lower() != "json":
        print(f"Error: unsupported format '{args.format}'. Only 'json' is supported.")
        return 1
    try:
        for d in {vault_dir(), os.path.dirname(payload_path()),
                  os.path.dirname(config_path())}:
            os.makedirs(d, exist_ok=True)
    except OSError as exc:
        print(f"Error: could not create vault directory: {exc}")
        return 1
    try:
        if not os.path.exists(payload_path()):
            run_setup()
        if not os.path.exists(config_path()):
            msg = (f"Error: the vault file {payload_path()} exists but the config file "
                   f"{config_path()} is missing. The config file is required to unlock "
                   "the vault. Please restore the config file from a backup and try again.")
            print(msg, file=sys.stderr)
            print(msg)
            return 1
        try:
            config = load_config()
            bytes.fromhex(config["salt"])
        except (OSError, ValueError, KeyError, TypeError):
            print("Error: config file is corrupt or unreadable.")
            return 1
        if args.import_file is not None:
            print("Warning: importing will add records to your vault. "
                  "Please back up your vault before importing.")
        vault = unlock(config)
        if args.export_file is not None:
            return export_secrets(vault, args.export_file)
        if args.import_file is not None:
            return import_secrets(vault, args.import_file)
        install_autolock(config)
        main_menu(vault)
    except (Quit, KeyboardInterrupt):
        print("Goodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
