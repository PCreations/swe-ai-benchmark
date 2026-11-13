#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import argparse
import base64
import getpass
import json
import os
import secrets
import select
import shutil
import string
import subprocess
import sys
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
CATEGORY_COLUMNS = ("ID", "Category")
CLIPBOARD_TTL = 15
HIDE_DELAY = 5
AUTO_LOCK = 900
SUPPORTED_FORMATS = ("json",)
IMPORT_COLUMNS = ("Name", "URL", "Login", "Category")
EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")
PASSWORD_MASK = "*" * 10
SUGGEST_LENGTH = 20
SUGGEST_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&-_=+?"


class QuitProgram(Exception):
    """Raised to exit the program cleanly (user quit or end of input)."""


class VaultLocked(Exception):
    """Raised when the vault must be locked (inactivity or manual lock)."""


# --------------------------------------------------------------------------
# Inactivity tracking
# --------------------------------------------------------------------------

_activity = {"unlocked": False, "last": 0.0}


def mark_unlocked() -> None:
    _activity["unlocked"] = True
    _activity["last"] = time.monotonic()


def mark_locked() -> None:
    _activity["unlocked"] = False


def touch_activity() -> None:
    _activity["last"] = time.monotonic()


def idle_deadline():
    """Monotonic time at which the vault auto-locks, or None if not applicable."""
    if not _activity["unlocked"]:
        return None
    timeout = settings.get("auto_lock", AUTO_LOCK)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        return None
    return _activity["last"] + timeout


def check_idle() -> None:
    """Raise VaultLocked when the inactivity timeout has already expired."""
    deadline = idle_deadline()
    if deadline is not None and time.monotonic() >= deadline:
        raise VaultLocked()


def wait_for_input(fd: int) -> None:
    """Block until ``fd`` is readable; raise VaultLocked if the timer expires."""
    deadline = idle_deadline()
    if deadline is None:
        return
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VaultLocked()
        try:
            ready, _, _ = select.select([fd], [], [], remaining)
        except InterruptedError:
            continue
        except (OSError, ValueError):
            return  # select unsupported for this stream: no idle detection
        if ready:
            return


class _StdinReader:
    """Line reader working directly on fd 0, so select() stays accurate."""

    def __init__(self):
        self.buf = b""
        self.eof = False

    def readline(self):
        """Return the next line without its terminator, or None at EOF."""
        fd = sys.stdin.fileno()
        while b"\n" not in self.buf and not self.eof:
            wait_for_input(fd)
            try:
                data = os.read(fd, 4096)
            except InterruptedError:
                continue
            if not data:
                self.eof = True
            else:
                self.buf += data
        if b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
        elif self.buf:
            line, self.buf = self.buf, b""
        else:
            return None
        return line.decode("utf-8", "replace").rstrip("\r")


_stdin_reader = _StdinReader()


def _plain_readline():
    """Read a line from stdin (None at EOF), honouring the idle timeout."""
    if sys.stdin.isatty():
        try:
            fd = sys.stdin.fileno()
        except (AttributeError, ValueError, OSError):
            fd = None
        if fd is not None:
            wait_for_input(fd)
        line = sys.stdin.readline()
        if not line:
            return None
        return line.rstrip("\r\n")
    return _stdin_reader.readline()


def _after_input() -> None:
    """Record a successful interaction (locking first if the timer expired)."""
    check_idle()
    touch_activity()


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

DEFAULT_SETTINGS = {"clipboard_ttl": CLIPBOARD_TTL, "hide_delay": HIDE_DELAY,
                    "auto_lock": AUTO_LOCK}

# Active runtime state (overridable from the command line).
_custom_paths = {"config": None, "payload": None}
settings = dict(DEFAULT_SETTINGS)


def vault_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".vault"


def config_path() -> Path:
    return _custom_paths["config"] or vault_dir() / "config.json"


def payload_path() -> Path:
    return _custom_paths["payload"] or vault_dir() / "vault.dat"


# --------------------------------------------------------------------------
# Input / output helpers
# --------------------------------------------------------------------------

def common_prefix(values) -> str:
    return os.path.commonprefix(list(values)) if values else ""


def complete_line(buffer: str, candidates) -> tuple:
    """Complete ``buffer`` (the whole typed line) against ``candidates``.

    Returns (new_buffer, matches). Matching is a plain prefix match on the
    full line, so spaces and characters such as '@', '#' or '?' are treated
    like any other character.
    """
    matches = sorted(set(c for c in candidates if c and c.startswith(buffer)))
    if not matches:
        return buffer, []
    prefix = common_prefix(matches)
    return (prefix if len(prefix) > len(buffer) else buffer), matches


def _edit_line_tty(prompt: str, candidates) -> str:
    """Minimal terminal line editor with TAB completion (POSIX terminals)."""
    import codecs
    import termios

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    new = termios.tcgetattr(fd)
    new[3] &= ~(termios.ICANON | termios.ECHO)
    new[6][termios.VMIN] = 1
    new[6][termios.VTIME] = 0
    out = sys.stdout
    out.write(prompt)
    out.flush()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = ""
    last_tab = False
    termios.tcsetattr(fd, termios.TCSADRAIN, new)
    try:
        while True:
            data = os.read(fd, 1024)
            if not data:
                if buf:
                    break
                out.write("\n")
                raise QuitProgram()
            text = decoder.decode(data)
            i = 0
            while i < len(text):
                ch = text[i]
                i += 1
                if ch in ("\r", "\n"):
                    out.write("\n")
                    out.flush()
                    return buf
                if ch == "\t":
                    completed, matches = complete_line(buf, candidates)
                    if completed != buf:
                        out.write(completed[len(buf):])
                        buf = completed
                        last_tab = False
                    elif len(matches) > 1 and last_tab:
                        out.write("\n" + "  ".join(matches) + "\n" + prompt + buf)
                        last_tab = False
                    else:
                        if not matches:
                            out.write("\a")
                        last_tab = True
                    out.flush()
                    continue
                last_tab = False
                if ch in ("\x7f", "\x08"):
                    if buf:
                        buf = buf[:-1]
                        out.write("\b \b")
                elif ch == "\x04":
                    if not buf:
                        out.write("\n")
                        raise QuitProgram()
                elif ch == "\x15":
                    out.write("\b \b" * len(buf))
                    buf = ""
                elif ch == "\x1b":
                    # Skip simple escape sequences (arrow keys etc.).
                    if i < len(text) and text[i] in "[O":
                        i += 1
                        while i < len(text) and not ("@" <= text[i] <= "~"):
                            i += 1
                        i += 1
                elif ch >= " ":
                    buf += ch
                    out.write(ch)
                out.flush()
        out.write("\n")
        return buf
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        out.flush()


def _tty_editor_available() -> bool:
    try:
        import termios  # noqa: F401
    except ImportError:
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def read_line(prompt: str = "", completions=None) -> str:
    """Read a visible line; raise QuitProgram on end of input.

    When ``completions`` is given and stdin is a terminal, TAB completes the
    typed line against those values.
    """
    if completions is not None and _tty_editor_available():
        try:
            line = _edit_line_tty(prompt, list(completions))
        except QuitProgram:
            raise
        except OSError:
            pass  # fall back to a plain prompt
        else:
            _after_input()
            return line
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _plain_readline()
    if line is None:
        print()
        raise QuitProgram()
    _after_input()
    return line


def read_secret(prompt: str) -> str:
    """Read a hidden line when a terminal is available, else a plain line."""
    if sys.stdin.isatty():
        try:
            line = getpass.getpass(prompt)
        except EOFError:
            print()
            raise QuitProgram()
        _after_input()
        return line
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _plain_readline()
    if line is None:
        print()
        raise QuitProgram()
    print()
    _after_input()
    return line


def clear_screen() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


def banner() -> None:
    line = "=" * 40
    print(line)
    print(f"{APP_NAME:^40}")
    print(line)


def compact_banner() -> None:
    print(f"--- {APP_NAME} ---")


# --------------------------------------------------------------------------
# Crypto and storage
# --------------------------------------------------------------------------

def derive_key(master: str, salt_hex: str, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes.fromhex(salt_hex),
        iterations=iterations,
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


def load_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_config(salt_hex: str) -> None:
    data = {
        "version": CONFIG_VERSION,
        "format": "pwd_manager-fernet-pbkdf2",
        "kdf_iterations": KDF_ITERATIONS,
        "salt": salt_hex,
        "settings": dict(settings),
    }
    save_config(data)


def save_config(data: dict) -> None:
    path = config_path()
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


def apply_stored_settings(config: dict, overrides: dict) -> None:
    """Load remembered settings, apply command-line overrides and persist them."""
    stored = config.get("settings")
    if not isinstance(stored, dict):
        stored = {}
    for key in DEFAULT_SETTINGS:
        value = stored.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            settings[key] = value
    if overrides:
        settings.update(overrides)
        stored.update(overrides)
        config["settings"] = stored
        try:
            save_config(config)
        except OSError as exc:
            print(f"Warning: the settings could not be saved: {exc}")


class Vault:
    def __init__(self, fernet: Fernet, data: dict):
        self.fernet = fernet
        self.data = data

    @property
    def items(self) -> list:
        return self.data["items"]

    @property
    def categories(self) -> list:
        self.data.setdefault("next_category_id", 1)
        return self.data.setdefault("categories", [])

    def add_category(self, name: str) -> dict:
        cats = self.categories
        cat = {"id": self.data["next_category_id"], "name": name}
        self.data["next_category_id"] += 1
        cats.append(cat)
        self.save()
        return cat

    def category_by_id(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_lookup(self, text: str):
        text = text.strip()
        if not text.isdigit():
            return None
        return self.category_by_id(int(text))

    def category_name(self, cat_id) -> str:
        if cat_id is None:
            return ""
        cat = self.category_by_id(cat_id)
        return cat["name"] if cat else ""

    def category_in_use(self, cat_id) -> bool:
        return any(it.get("category") == cat_id for it in self.items)

    def delete_category(self, cat_id) -> None:
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete_item(self, item: dict) -> None:
        self.data["items"] = [it for it in self.items if it["id"] != item["id"]]
        self.save()

    def save(self) -> None:
        raw = json.dumps(self.data).encode("utf-8")
        token = self.fernet.encrypt(raw)
        tmp = payload_path().with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            fh.write(token)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes, category=None) -> dict:
        item = {
            "id": self.data["next_id"],
            "category": category,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        }
        self.data["next_id"] += 1
        self.items.append(item)
        self.save()
        return item

    def sorted_items(self) -> list:
        return sorted(self.items, key=lambda it: it["id"])

    def by_id(self, item_id: int):
        for it in self.items:
            if it["id"] == item_id:
                return it
        return None

    def search(self, query: str) -> list:
        if query.isdigit():
            hit = self.by_id(int(query))
            if hit is not None:
                return [hit]
        return [
            it for it in self.sorted_items()
            if query in it["name"] or query in it["url"] or query in it["login"]
        ]


def create_vault(master: str, salt_hex: str) -> None:
    fernet = Fernet(derive_key(master, salt_hex, KDF_ITERATIONS))
    Vault(fernet, {"version": CONFIG_VERSION, "next_id": 1, "items": [],
                    "next_category_id": 1, "categories": []}).save()


def open_vault(master: str, config: dict):
    iterations = int(config.get("kdf_iterations", KDF_ITERATIONS))
    fernet = Fernet(derive_key(master, config["salt"], iterations))
    with open(payload_path(), "rb") as fh:
        token = fh.read()
    try:
        raw = fernet.decrypt(token)
    except InvalidToken:
        return None
    return Vault(fernet, json.loads(raw.decode("utf-8")))


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def print_table(items: list, vault=None) -> None:
    if not items:
        print("Empty!")
        return
    rows = [
        [str(it["id"]),
         vault.category_name(it.get("category")) if vault is not None else "",
         it["name"], it["url"], it["login"]]
        for it in sorted(items, key=lambda it: it["id"])
    ]
    render_table(COLUMNS, rows)


def print_categories(vault) -> None:
    cats = sorted(vault.categories, key=lambda c: c["id"])
    if not cats:
        print("Empty!")
        return
    render_table(CATEGORY_COLUMNS, [[str(c["id"]), c["name"]] for c in cats])


def render_table(columns, rows) -> None:
    widths = [len(c) for c in columns]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    print(sep)
    print(fmt(columns))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


# --------------------------------------------------------------------------
# Clipboard, reveal and password suggestions
# --------------------------------------------------------------------------

class ClipboardError(Exception):
    """Raised when no clipboard mechanism is available or it fails."""


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd) for the first available tool, or None."""
    candidates = []
    if sys.platform == "darwin":
        candidates.append((["pbcopy"], ["pbpaste"]))
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    if os.environ.get("DISPLAY"):
        candidates.append((["xclip", "-selection", "clipboard"],
                           ["xclip", "-selection", "clipboard", "-o"]))
        candidates.append((["xsel", "--clipboard", "--input"],
                           ["xsel", "--clipboard", "--output"]))
    if sys.platform != "darwin":
        candidates.append((["pbcopy"], ["pbpaste"]))
    for copy_cmd, paste_cmd in candidates:
        copy_path = shutil.which(copy_cmd[0])
        paste_path = shutil.which(paste_cmd[0])
        if copy_path and paste_path:
            return [copy_path] + copy_cmd[1:], [paste_path] + paste_cmd[1:]
    return None


def clipboard_set(text: str) -> None:
    cmds = _clipboard_commands()
    if cmds is None:
        raise ClipboardError("no clipboard mechanism is available")
    try:
        subprocess.run(cmds[0], input=text.encode("utf-8"), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(f"the clipboard could not be written ({exc})")


def clipboard_get() -> str:
    cmds = _clipboard_commands()
    if cmds is None:
        raise ClipboardError("no clipboard mechanism is available")
    try:
        res = subprocess.run(cmds[1], check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(f"the clipboard could not be read ({exc})")
    return res.stdout.decode("utf-8", "replace")


def clear_clipboard_if_unchanged(value: str) -> None:
    """Clear the clipboard unless another application changed it."""
    try:
        current = clipboard_get()
        if current == value or current.rstrip("\r\n") == value:
            clipboard_set("")
            print("Clipboard cleared.")
        else:
            print("The clipboard was changed by another application; left untouched.")
    except ClipboardError as exc:
        print(f"Error: {exc}.")


def copy_to_clipboard(label: str, value: str, ttl=None) -> None:
    if ttl is None:
        ttl = settings["clipboard_ttl"]
    if not value:
        print(f"Nothing to copy: the {label} is empty.")
        return
    try:
        clipboard_set(value)
    except ClipboardError as exc:
        print(f"Error: {exc}; the {label} was not copied.")
        return
    print(f"The {label} was copied to the clipboard.")
    try:
        for remaining in range(ttl, 0, -1):
            print(f"Clearing the clipboard in {remaining} s (Ctrl-C to clear now)...")
            time.sleep(1)
    except KeyboardInterrupt:
        print()
    clear_clipboard_if_unchanged(value)


def reveal_password(password: str, delay=None) -> None:
    if delay is None:
        delay = settings["hide_delay"]
    delay = max(0, delay)
    tty = sys.stdout.isatty()
    sys.stdout.write(f"Password: {password}")
    if not tty:
        sys.stdout.write("\n")
    sys.stdout.flush()
    try:
        time.sleep(delay)
    except KeyboardInterrupt:
        pass
    if tty:
        # Overwrite the revealed line in place.
        sys.stdout.write("\r\033[2K")
    sys.stdout.write(f"Password: {PASSWORD_MASK}\n")
    sys.stdout.flush()


_last_suggestion = None


def generate_password(length: int = SUGGEST_LENGTH) -> str:
    """Generate a random password with mixed character classes."""
    while True:
        pw = "".join(secrets.choice(SUGGEST_ALPHABET) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw)
                and any(not c.isalnum() for c in pw)):
            return pw


def suggest_password() -> None:
    global _last_suggestion
    pw = generate_password()
    while pw == _last_suggestion:
        pw = generate_password()
    _last_suggestion = pw
    print(f"Suggested password: {pw}")


# --------------------------------------------------------------------------
# Flows
# --------------------------------------------------------------------------

def run_setup() -> None:
    while True:
        banner()
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break
    salt_hex = secrets.token_hex(16)
    write_config(salt_hex)
    create_vault(key, salt_hex)
    print("Vault created successfully.")
    print(f"Your salt is: {salt_hex}")
    print("Please write down this salt and keep it somewhere safe.")
    print("Unlock the vault with your master key to continue.")


def unlock(config: dict) -> Vault:
    mark_locked()
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_secret("Master key: ")
        vault = open_vault(key, config)
        if vault is not None:
            mark_unlocked()
            return vault
        print("Error: invalid master key.")
    print("Too many failed attempts. The vault is locked: master key rejected.")
    sys.exit(1)


def read_notes() -> str:
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = _plain_readline()
        if line is None:
            break
        _after_input()
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def ask_yes_no(question: str) -> bool:
    """Ask a yes/no question with a default of No; re-prompt on other input."""
    while True:
        answer = read_line(f"{question} [y / n] (default: n): ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def choose_category(vault: Vault, prompt: str):
    """Show the category table, then ask for an ID. Returns category or None."""
    print_categories(vault)
    return vault.category_lookup(read_line(prompt))


def add_secret(vault: Vault) -> None:
    print("Add a new secret")
    category = None
    if vault.categories:
        cat = choose_category(vault, "Category ID (leave empty for none): ")
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ", completions=[it["login"] for it in vault.items])
    suggest_password()
    password = read_secret("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category)
    print(f"Secret '{name}' saved.")


def category_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print("Categories")
        print_categories(vault)
        choice = read_line(
            "[a] add category  [r] rename category  [d] delete category  [b] back: "
        ).strip().lower()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            cat = vault.add_category(name)
            print(f"Category '{cat['name']}' added with ID {cat['id']}.")
        elif choice == "r":
            cat = choose_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = read_line(f"New name for '{cat['name']}': ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print(f"Category '{old}' renamed to '{name}'.")
        elif choice == "d":
            cat = choose_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print(f"Error: category '{cat['name']}' is assigned to at least "
                      "one secret and cannot be deleted.")
                continue
            if ask_yes_no(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Category kept.")
        elif choice == "b":
            return


def edit_item(vault: Vault, item: dict) -> None:
    """Edit menu. Returns after a successful edit or on 'b'."""
    fields = {"2": ("name", "name"), "3": ("url", "URL"), "4": ("login", "login")}
    while True:
        choice = read_line(
            "Edit: [1] category  [2] name  [3] URL  [4] login  [5] password  "
            "[6] notes  [b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "1":
            current = vault.category_name(item.get("category"))
            print(f"Current category: {current or 'Empty!'}")
            if not vault.categories:
                print_categories(vault)
                continue
            cat = choose_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID; nothing changed.")
                continue
            item["category"] = cat["id"]
            vault.save()
            print(f"Category changed to '{cat['name']}'.")
            return
        if choice in fields:
            key, label = fields[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            print(f"The {label} was updated.")
            return
        if choice == "5":
            print("Current password: " + ("*" * 8 if item["password"] else "Empty!"))
            suggest_password()
            item["password"] = read_secret("New password: ")
            vault.save()
            print("The password was updated.")
            return
        if choice == "6":
            print("Current notes:")
            print(item["notes"] or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            print("The notes were updated.")
            return
        print("Unknown choice.")


def item_view(vault: Vault, item: dict) -> str:
    """Show one item. Returns 'search' or 'menu'."""
    fresh = True
    while True:
        if fresh:
            clear_screen()
        else:
            print()
        fresh = False
        compact_banner()
        print_table([item], vault)
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        offers = []
        if item.get("login"):
            offers.append("(l)ogin")
        if item.get("password"):
            offers.append("(p)assword")
        if item.get("url"):
            offers.append("(u)rl")
        if offers:
            print("Copy: " + "  ".join(offers))
        if item.get("password"):
            print("[o] show password")
        choice = read_line(
            "[s] new search, [e] edit, [d] delete, [b] back to menu: "
        ).strip().lower()
        copy_fields = {"l": ("login", "login"), "p": ("password", "password"),
                       "u": ("url", "URL")}
        if choice in copy_fields:
            key, label = copy_fields[choice]
            copy_to_clipboard(label, item.get(key) or "")
            continue
        if choice == "o":
            if item.get("password"):
                reveal_password(item["password"])
            else:
                print("There is no password to show.")
            continue
        if choice == "s":
            return "search"
        if choice == "e":
            edit_item(vault, item)
            continue
        if choice == "d":
            if ask_yes_no(f"Delete secret '{item['name']}' permanently?"):
                vault.delete_item(item)
                print(f"Secret '{item['name']}' deleted.")
                return "delete"
            print("Secret kept.")
            continue
        return "menu"


def search_flow(vault: Vault) -> None:
    while True:
        query = read_line("Enter search query ([s] search, [a] add, [b] back, [q] quit): ",
                          completions=[it["name"] for it in vault.items])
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
            print("The search query is empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = read_line("Choose an item by ID: ").strip()
            ids = {str(it["id"]): it for it in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [cat] categories  "
              "[l] lock  [q] quit")
        choice = read_line("> ").strip().lower()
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
        elif choice == "q":
            raise QuitProgram()


def run_session(vault: Vault, config: dict) -> None:
    """Run the main menu, routing through the lock flow whenever it locks."""
    while True:
        try:
            main_menu(vault)
            return
        except VaultLocked as exc:
            mark_locked()
            print()
            if exc.args and exc.args[0] == "manual":
                print("The vault has been locked.")
            else:
                print(f"The vault was locked after {settings['auto_lock']} seconds "
                      "of inactivity.")
            print("Enter your master key to unlock it again.")
            vault = unlock(config)


# --------------------------------------------------------------------------
# Import / export
# --------------------------------------------------------------------------

def export_vault(vault: Vault, path: str) -> int:
    records = [
        {
            "name": it.get("name", ""),
            "url": it.get("url", ""),
            "login": it.get("login", ""),
            "password": it.get("password", ""),
            "notes": it.get("notes", ""),
            "category": vault.category_name(it.get("category")),
        }
        for it in vault.sorted_items()
    ]
    out = Path(path)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print(f"Error: could not write the export file {path}: {exc}")
        return 1
    print(f"{len(records)} items have been exported to {path}.")
    return 0


def _text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def import_vault(vault: Vault, path: str) -> int:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Error: could not open the import file {path}: {exc}")
        return 1
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print(f"Error: the import file {path} is not valid JSON: {exc}")
        return 1
    if not isinstance(data, list):
        print(f"Error: the import file {path} must contain a JSON array of objects.")
        return 1
    if any(not isinstance(el, dict) for el in data):
        print(f"Error: every element of the import file {path} must be a JSON "
              "object; nothing was imported.")
        return 1
    records = [{k: _text(el.get(k)) for k in EXPORT_FIELDS} for el in data]
    print("Items to import:")
    if records:
        render_table(IMPORT_COLUMNS, [[r["name"], r["url"], r["login"], r["category"]]
                                      for r in records])
    else:
        print("Empty!")
    if not ask_yes_no(f"Import these {len(records)} items?"):
        print("Import cancelled; nothing was changed.")
        return 0
    by_name = {}
    for cat in sorted(vault.categories, key=lambda c: c["id"]):
        by_name.setdefault(cat["name"], cat["id"])
    for rec in records:
        cat_name = rec["category"].strip()
        cat_id = None
        if cat_name:
            if cat_name not in by_name:
                cat = {"id": vault.data["next_category_id"], "name": cat_name}
                vault.data["next_category_id"] += 1
                vault.categories.append(cat)
                by_name[cat_name] = cat["id"]
            cat_id = by_name[cat_name]
        vault.items.append({
            "id": vault.data["next_id"],
            "category": cat_id,
            "name": rec["name"],
            "url": rec["url"],
            "login": rec["login"],
            "password": rec["password"],
            "notes": rec["notes"],
        })
        vault.data["next_id"] += 1
    vault.save()
    print(f"{len(records)} items have been imported.")
    return 0


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

class ArgError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgError(message)


def parse_args(argv):
    parser = _Parser(prog="pwd_manager.py", description=APP_NAME)
    parser.add_argument("-t", type=int, dest="clipboard_ttl", metavar="N",
                        help=f"clipboard auto-clear seconds (default {CLIPBOARD_TTL})")
    parser.add_argument("-p", type=int, dest="hide_delay", metavar="N",
                        help=f"password hide delay in seconds (default {HIDE_DELAY})")
    parser.add_argument("-a", type=int, dest="auto_lock", metavar="N",
                        help=f"auto-lock seconds (default {AUTO_LOCK})")
    parser.add_argument("-v", dest="vault_path", metavar="PATH", help="vault payload path")
    parser.add_argument("-c", dest="config_path", metavar="PATH", help="metadata path")
    parser.add_argument("-i", dest="import_file", metavar="FILE", help="import from FILE")
    parser.add_argument("-x", dest="export_file", metavar="FILE", help="export to FILE")
    parser.add_argument("-e", dest="erase", action="store_true",
                        help="erase the vault and its config file, then exit")
    parser.add_argument("-k", dest="change_key", action="store_true",
                        help="show how to change the master key, then exit")
    parser.add_argument("-f", dest="format", metavar="FORMAT", default="json",
                        help="file format (only 'json' is supported)")
    return parser.parse_args(argv)


SETTING_LABELS = {"clipboard_ttl": "Clipboard auto-clear",
                  "hide_delay": "Password hide delay",
                  "auto_lock": "Auto-lock"}


def print_missing_config() -> None:
    print(
        f"Error: the vault exists at {payload_path()} but its config file "
        f"{config_path()} is missing. The config file is required to unlock "
        "the vault. Please restore the config file from a backup and try again.",
        file=sys.stderr,
    )


def print_change_key_advice() -> None:
    print("Changing the master key is not done in place. To change it:")
    print("  1. Export the current vault to JSON:  python pwd_manager.py -x vault.json")
    print("  2. Create a new vault with the desired master key, using new paths")
    print("     (e.g. -v new.dat -c new.json) or after erasing the old vault (-e).")
    print("  3. Import that JSON into the new vault:")
    print("     python pwd_manager.py -v new.dat -c new.json -i vault.json")
    print("Then delete the JSON file: it contains your secrets in clear text.")


def erase_vault() -> int:
    files = [p for p in (payload_path(), config_path()) if p.exists()]
    if not files:
        print("Nothing to erase: no vault or config file was found at "
              f"{payload_path()} / {config_path()}.")
        return 0
    print("This will permanently delete:")
    for p in files:
        print(f"  {p}")
    if not ask_yes_no("Erase the vault and its config file?"):
        print("Erase cancelled; nothing was deleted.")
        return 0
    for p in files:
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"Error: could not delete {p}: {exc}", file=sys.stderr)
            return 1
    print("The vault and its config file have been deleted.")
    return 0


def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    try:
        args = parse_args(argv)
    except ArgError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.import_file is not None and args.export_file is not None:
        print("Error: -i and -x cannot be used together.")
        return 2
    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and args.format not in SUPPORTED_FORMATS:
        print(f"Error: unsupported format '{args.format}'. Supported formats: "
              + ", ".join(SUPPORTED_FORMATS) + ".")
        return 2
    if args.vault_path:
        _custom_paths["payload"] = Path(os.path.expanduser(args.vault_path)).absolute()
    if args.config_path:
        _custom_paths["config"] = Path(os.path.expanduser(args.config_path)).absolute()
    overrides = {}
    for key, label in SETTING_LABELS.items():
        value = getattr(args, key)
        if value is not None:
            overrides[key] = value
            settings[key] = value
            print(f"{label} set to {value} seconds.")
    try:
        payload_path().parent.mkdir(parents=True, exist_ok=True)
        config_path().parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"Error: could not create the vault directories: {exc}", file=sys.stderr)
        return 2
    if args.change_key:
        print_change_key_advice()
        return 0
    try:
        if args.erase:
            return erase_vault()
        if payload_path().exists() and not config_path().exists():
            print_missing_config()
            return 2
        if not payload_path().exists():
            run_setup()
        if not config_path().exists():
            print_missing_config()
            return 2
        try:
            config = load_config()
            config["salt"]
        except (OSError, ValueError, KeyError) as exc:
            print(f"Error: the config file is unreadable: {exc}", file=sys.stderr)
            return 2
        apply_stored_settings(config, overrides)
        if args.import_file is not None:
            print("Warning: please back up your vault before importing "
                  f"({payload_path()} and {config_path()}).")
        vault = unlock(config)
        if args.export_file is not None:
            return export_vault(vault, args.export_file)
        if args.import_file is not None:
            return import_vault(vault, args.import_file)
        run_session(vault, config)
    except QuitProgram:
        return 0
    except KeyboardInterrupt:
        print()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
