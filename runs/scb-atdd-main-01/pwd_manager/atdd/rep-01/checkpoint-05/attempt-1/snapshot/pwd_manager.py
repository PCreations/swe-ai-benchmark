#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import json
import os
import re
import secrets as _secrets
import shutil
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
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5
DEFAULT_AUTO_LOCK = 900
SUGGESTION_LENGTH = 20
MASK = "*" * 10

BANNER = r"""
==============================================
         Vault Password Manager
==============================================
"""
COMPACT_BANNER = "=== Vault Password Manager ==="


def vault_dir() -> Path:
    return Path.home() / ".vault"


_CUSTOM_CONFIG_PATH = None
_CUSTOM_PAYLOAD_PATH = None


def config_path() -> Path:
    return _CUSTOM_CONFIG_PATH or vault_dir() / "config.json"


def payload_path() -> Path:
    return _CUSTOM_PAYLOAD_PATH or vault_dir() / "vault.dat"


# ------------------------------------------------------------------ settings

# Runtime settings (persisted in the config file), keyed by config name.
SETTINGS = {
    "clipboard_ttl": DEFAULT_CLIPBOARD_TTL,
    "hide_delay": DEFAULT_HIDE_DELAY,
    "auto_lock": DEFAULT_AUTO_LOCK,
}
SETTING_ENV = {
    "clipboard_ttl": "VAULT_CLIPBOARD_TTL",
    "hide_delay": "VAULT_HIDE_DELAY",
    "auto_lock": "VAULT_AUTO_LOCK",
}


def setting(name: str) -> float:
    """Effective value: environment override, else persisted/flag value."""
    raw = os.environ.get(SETTING_ENV[name], "")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return SETTINGS[name]


def load_settings(cfg: dict) -> None:
    stored = cfg.get("settings")
    if not isinstance(stored, dict):
        return
    for name in SETTINGS:
        value = stored.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            SETTINGS[name] = value


def save_settings(updates: dict) -> None:
    """Persist updated settings into the config (metadata) file."""
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    stored = cfg.get("settings") if isinstance(cfg.get("settings"), dict) else {}
    stored.update(updates)
    cfg["settings"] = stored
    atomic_write(config_path(), json.dumps(cfg, indent=2).encode("utf-8"))


# ------------------------------------------------------------------ I/O

_last_activity = time.monotonic()
_lock_callback = None


class LockTimeout(Exception):
    """Raised by a timed read when the inactivity timeout expires."""


class ReturnToMenu(Exception):
    """Unwinds to the main menu after a lock / re-authentication cycle."""


class _PipeReader:
    """Line reader on the raw stdin descriptor (non-terminal input).

    Reading the descriptor directly keeps buffered data visible to select(),
    so a read can wait with a timeout without losing input.
    """

    def __init__(self, fd: int):
        self.fd = fd
        self.buf = b""
        self.eof = False

    def _has_line(self) -> bool:
        return b"\n" in self.buf

    def readline(self, timeout=None):
        """Return a line (without newline), None on EOF; raise LockTimeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._has_line() and not self.eof:
            if deadline is not None:
                import select
                left = deadline - time.monotonic()
                if left <= 0:
                    raise LockTimeout()
                ready, _, _ = select.select([self.fd], [], [], left)
                if not ready:
                    raise LockTimeout()
            chunk = os.read(self.fd, 4096)
            if not chunk:
                self.eof = True
            else:
                self.buf += chunk
        if self._has_line():
            line, self.buf = self.buf.split(b"\n", 1)
        elif self.buf:
            line, self.buf = self.buf, b""
        else:
            return None
        return line.decode("utf-8", "replace").rstrip("\r")


_PIPE = None


def _pipe_reader():
    global _PIPE
    if _PIPE is None:
        _PIPE = _PipeReader(sys.stdin.fileno())
    return _PIPE


def _can_select() -> bool:
    if os.name == "nt":
        return False
    try:
        sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return False
    return True


def _raw_read(prompt: str, timeout=None) -> str:
    """Read one line; EOF exits. With a timeout, raise LockTimeout on expiry."""
    if not _can_select():
        try:
            return input(prompt)
        except EOFError:
            print()
            sys.exit(0)
    if not sys.stdin.isatty():
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = _pipe_reader().readline(timeout)
        if line is None:
            print()
            sys.exit(0)
        return line
    if timeout is not None:
        import select
        sys.stdout.write(prompt)
        sys.stdout.flush()
        ready, _, _ = select.select([sys.stdin], [], [], max(timeout, 0))
        if not ready:
            raise LockTimeout()
        prompt = ""
    try:
        return input(prompt)
    except EOFError:
        print()
        sys.exit(0)


def touch_activity() -> None:
    global _last_activity
    _last_activity = time.monotonic()


def read_line(prompt: str = "", timed: bool = False) -> str:
    """Read a line of user input.

    With ``timed`` (used at the main menu) the read gives up when the
    inactivity timeout expires and the vault is locked right away. Otherwise
    an expired timeout is detected once the input arrives.
    """
    global _last_activity
    limit = setting("auto_lock")
    armed = _lock_callback is not None and limit > 0
    if armed and timed:
        left = _last_activity + limit - time.monotonic()
        try:
            value = _raw_read(prompt, max(left, 0))
        except LockTimeout:
            print()
            _lock_callback("The vault was locked after a period of inactivity.")
            raise ReturnToMenu()
    else:
        value = _raw_read(prompt)
    now = time.monotonic()
    idle = now - _last_activity
    _last_activity = now
    if armed and idle > limit:
        _lock_callback("The vault was locked after a period of inactivity.")
        raise ReturnToMenu()
    return value


class Completion:
    """Tab-completion through readline (only active on an interactive terminal)."""

    def __init__(self):
        self.readline = None
        self.candidates = []
        self._matches = []
        if not sys.stdin.isatty():
            return
        try:
            import readline
        except ImportError:
            return
        self.readline = readline
        try:
            # Complete the whole line, so names with spaces or symbols work.
            readline.set_completer_delims("")
            if "libedit" in (readline.__doc__ or ""):
                readline.parse_and_bind("bind ^I rl_complete")
            else:
                readline.parse_and_bind("tab: complete")
            readline.set_completer(self._complete)
        except Exception:
            self.readline = None

    def _complete(self, text, state):
        if state == 0:
            line = text
            if self.readline is not None:
                try:
                    buf = self.readline.get_line_buffer()
                    end = self.readline.get_endidx()
                    line = buf[:end]
                except Exception:
                    pass
            if not line.endswith(text):
                line = text
            # readline may hand us only the last "word" of the line; match on
            # the whole line and return only the part replacing that word.
            cut = len(line) - len(text)
            seen = []
            for c in self.candidates:
                if c and c.startswith(line) and c[cut:] not in seen:
                    seen.append(c[cut:])
            self._matches = seen
        return self._matches[state] if state < len(self._matches) else None

    def read(self, prompt: str, candidates) -> str:
        self.candidates = list(candidates)
        try:
            return read_line(prompt)
        finally:
            self.candidates = []


_COMPLETION = None


def completion() -> Completion:
    global _COMPLETION
    if _COMPLETION is None:
        _COMPLETION = Completion()
    return _COMPLETION


def resolve_completed(value: str, candidates) -> str:
    """Undo artifacts of line editing after a completion.

    Some readline implementations append a space after a unique completion or
    backslash-escape special characters; map such input back to the candidate.
    """
    if value in candidates:
        return value
    unescaped = re.sub(r"\\(.)", r"\1", value)
    for variant in (value.rstrip(), unescaped, unescaped.rstrip()):
        if variant in candidates:
            return variant
    return value


# ------------------------------------------------------------------ clipboard


class ClipboardError(Exception):
    pass


def _clipboard_backend():
    """Return (copy_cmd, paste_cmd, clear_cmd_or_None) for an available tool."""
    def have(*tools):
        return all(shutil.which(t) for t in tools)

    if have("pbcopy", "pbpaste"):
        return ["pbcopy"], ["pbpaste"], None
    if os.environ.get("WAYLAND_DISPLAY") and have("wl-copy", "wl-paste"):
        return ["wl-copy"], ["wl-paste", "--no-newline"], ["wl-copy", "--clear"]
    if os.environ.get("DISPLAY"):
        if have("xclip"):
            return (
                ["xclip", "-selection", "clipboard"],
                ["xclip", "-selection", "clipboard", "-o"],
                None,
            )
        if have("xsel"):
            return (
                ["xsel", "--clipboard", "--input"],
                ["xsel", "--clipboard", "--output"],
                ["xsel", "--clipboard", "--clear"],
            )
    if have("clip.exe", "powershell.exe"):
        return (
            ["clip.exe"],
            ["powershell.exe", "-NoProfile", "-Command", "Get-Clipboard"],
            None,
        )
    raise ClipboardError("no clipboard mechanism is available on this system")


def _run_clip(cmd, data=None) -> str:
    try:
        proc = subprocess.run(
            cmd,
            input=data.encode("utf-8") if data is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=None if data is not None else subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(f"clipboard command failed ({exc.__class__.__name__})")
    if proc.returncode != 0:
        raise ClipboardError(f"clipboard command exited with status {proc.returncode}")
    return proc.stdout.decode("utf-8", "replace")


def clipboard_copy(value: str) -> None:
    copy_cmd, _, _ = _clipboard_backend()
    _run_clip(copy_cmd, value)


def clipboard_clear_if_unchanged(value: str) -> bool:
    """Clear the clipboard unless someone else replaced our value. True if cleared."""
    copy_cmd, paste_cmd, clear_cmd = _clipboard_backend()
    current = _run_clip(paste_cmd)
    if current != value and current.rstrip("\r\n") != value:
        return False
    if clear_cmd:
        _run_clip(clear_cmd)
    else:
        _run_clip(copy_cmd, "")
    return True


# ------------------------------------------------------------------ passwords

_last_suggestion = None


def generate_password(length: int = SUGGESTION_LENGTH) -> str:
    alphabet = string.ascii_letters + string.digits + "!#$%&*+-=?@^_"
    groups = (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!#$%&*+-=?@^_")
    while True:
        pw = "".join(_secrets.choice(alphabet) for _ in range(length))
        if all(any(ch in g for ch in pw) for g in groups):
            return pw


def suggest_password() -> str:
    global _last_suggestion
    while True:
        pw = generate_password()
        if pw != _last_suggestion:
            _last_suggestion = pw
            return pw


def read_password(prompt: str) -> str:
    print(f"Suggested password (type it or choose your own): {suggest_password()}")
    return read_secret(prompt)


def read_secret(prompt: str) -> str:
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            print()
            sys.exit(0)
    return read_line(prompt)


def clear_screen() -> None:
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


def atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ------------------------------------------------------------------ crypto


def derive_key(master: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


class Vault:
    def __init__(self, fernet: Fernet, data: dict):
        self.fernet = fernet
        self.data = data
        data.setdefault("secrets", [])
        data.setdefault("next_id", 1)
        data.setdefault("categories", [])
        data.setdefault("next_category_id", 1)
        for s in data["secrets"]:
            s.setdefault("category", None)

    @property
    def secrets(self) -> list:
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    @property
    def categories(self) -> list:
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def save(self) -> None:
        raw = json.dumps(self.data).encode("utf-8")
        atomic_write(payload_path(), self.fernet.encrypt(raw))

    def add(self, name, url, login, password, notes, category=None, save=True) -> dict:
        secret = {
            "id": self.data["next_id"],
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
            "category": category,
        }
        self.data["next_id"] += 1
        self.data["secrets"].append(secret)
        if save:
            self.save()
        return secret

    def get(self, secret_id: int):
        for s in self.data["secrets"]:
            if s["id"] == secret_id:
                return s
        return None

    def delete(self, secret_id: int) -> None:
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != secret_id]
        self.save()

    # categories
    def get_category(self, cat_id):
        for c in self.data["categories"]:
            if c["id"] == cat_id:
                return c
        return None

    def category_name(self, cat_id) -> str:
        c = self.get_category(cat_id) if cat_id is not None else None
        return c["name"] if c else ""

    def add_category(self, name: str, save=True) -> dict:
        cat = {"id": self.data["next_category_id"], "name": name}
        self.data["next_category_id"] += 1
        self.data["categories"].append(cat)
        if save:
            self.save()
        return cat

    def category_in_use(self, cat_id: int) -> bool:
        return any(s.get("category") == cat_id for s in self.data["secrets"])

    def delete_category(self, cat_id: int) -> None:
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cat_id]
        self.save()


def load_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg["salt_bytes"] = base64.b64decode(cfg["salt"])
    load_settings(cfg)
    return cfg


def try_unlock(master: str, cfg: dict):
    key = derive_key(master, cfg["salt_bytes"], cfg.get("iterations", KDF_ITERATIONS))
    fernet = Fernet(key)
    try:
        raw = fernet.decrypt(payload_path().read_bytes())
    except InvalidToken:
        return None
    return Vault(fernet, json.loads(raw.decode("utf-8")))


# ------------------------------------------------------------------ setup / unlock


def run_setup() -> None:
    print(BANNER)
    while True:
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.\n")
            continue
        if key != confirm:
            print("Error: the master keys do not match.\n")
            continue
        break

    salt = os.urandom(16)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    cfg = {
        "format": "vault-password-manager",
        "version": CONFIG_VERSION,
        "kdf": "pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": salt_b64,
    }
    atomic_write(config_path(), json.dumps(cfg, indent=2).encode("utf-8"))
    fernet = Fernet(derive_key(key, salt, KDF_ITERATIONS))
    Vault(
        fernet,
        {
            "version": CONFIG_VERSION,
            "next_id": 1,
            "secrets": [],
            "categories": [],
            "next_category_id": 1,
        },
    ).save()
    print("\nYour vault has been created.")
    print(f"Config salt: {salt_b64}")
    print("Please write it down and keep it somewhere safe.\n")


def run_unlock() -> Vault:
    try:
        cfg = load_config()
    except (OSError, ValueError, KeyError):
        config_missing_error()
    print(BANNER)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_secret("Enter master key: ")
        vault = try_unlock(master, cfg)
        if vault is not None:
            return vault
        remaining = MAX_ATTEMPTS - attempt
        print(f"Error: wrong master key. {remaining} attempt(s) left.")
    print("Too many failed attempts: the vault is locked. Wrong master key entered 3 times.")
    sys.exit(1)


# ------------------------------------------------------------------ display


def _render(columns, rows) -> None:
    widths = [len(c) for c in columns]
    for row in rows:
        widths = [max(w, len(cell)) for w, cell in zip(widths, row)]

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(columns))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def print_table(secrets: list, vault=None) -> None:
    if not secrets:
        print("Empty!")
        return
    rows = [
        (
            str(s["id"]),
            vault.category_name(s.get("category")) if vault else "",
            s["name"],
            s["url"],
            s["login"],
        )
        for s in sorted(secrets, key=lambda s: s["id"])
    ]
    _render(COLUMNS, rows)


def print_categories(categories: list) -> None:
    if not categories:
        print("Empty!")
        return
    _render(("ID", "Category"), [(str(c["id"]), c["name"]) for c in categories])


def ask_yes_no(question: str) -> bool:
    """Yes/no prompt, default No. Re-prompts on anything else."""
    while True:
        answer = read_line(f"{question} [y / n] (default n): ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes() -> str:
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = read_line()
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def parse_id(text: str):
    text = text.strip()
    return int(text) if text.isdigit() else None


# ------------------------------------------------------------------ actions


class App:
    def __init__(self, vault: Vault):
        self.vault = vault

    def menu_loop(self) -> None:
        while True:
            try:
                self.menu_once()
            except ReturnToMenu:
                continue

    def menu_once(self) -> None:
        clear_screen()
        print(COMPACT_BANNER)
        print(f"{len(self.vault.secrets)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [cat] categories  [l] lock  [q] quit")
        choice = read_line("> ", timed=True).strip().lower()
        if choice == "l":
            lock_vault("The vault is locked.")
        elif choice == "s":
            self.search()
        elif choice == "all":
            print_table(self.vault.secrets, self.vault)
            self.search()
        elif choice == "a":
            self.add()
        elif choice == "cat":
            self.categories_menu()
        elif choice == "q":
            self.quit()

    def quit(self) -> None:
        print("Goodbye!")
        sys.exit(0)

    # -------------------------------------------------------------- categories

    def choose_category(self, prompt: str = "Category ID: "):
        """Show the category table, then ask for an ID. Returns category or None."""
        print_categories(self.vault.categories)
        cat_id = parse_id(read_line(prompt))
        return self.vault.get_category(cat_id) if cat_id is not None else None

    def categories_menu(self) -> None:
        while True:
            clear_screen()
            print("Categories")
            print_categories(self.vault.categories)
            choice = read_line(
                "[a] add category  [r] rename category  [d] delete category  [b] back: "
            ).strip().lower()
            if choice == "a":
                name = read_line("Category name: ")
                cat = self.vault.add_category(name)
                print(f"Category '{cat['name']}' added with ID {cat['id']}.")
            elif choice == "r":
                print("Rename a category")
                cat = self.choose_category()
                if cat is None:
                    print("Unknown category ID.")
                    continue
                new_name = read_line("New name: ")
                old = cat["name"]
                cat["name"] = new_name
                self.vault.save()
                print(f"Category '{old}' renamed to '{new_name}'.")
            elif choice == "d":
                print("Delete a category")
                cat = self.choose_category()
                if cat is None:
                    print("Unknown category ID.")
                    continue
                if self.vault.category_in_use(cat["id"]):
                    print(
                        f"Cannot delete category '{cat['name']}': "
                        "it is still assigned to at least one secret."
                    )
                    continue
                if ask_yes_no(f"Delete category '{cat['name']}'?"):
                    self.vault.delete_category(cat["id"])
                    print(f"Category '{cat['name']}' deleted.")
                else:
                    print("Category kept.")
            elif choice == "b":
                return

    # -------------------------------------------------------------- secrets

    def add(self) -> None:
        print("Add a new secret")
        category = None
        if self.vault.categories:
            cat = self.choose_category("Category ID (leave empty for none): ")
            category = cat["id"] if cat else None
        name = read_line("Name: ")
        url = read_line("URL: ")
        logins = sorted({s["login"] for s in self.vault.secrets if s.get("login")})
        login = resolve_completed(completion().read("Login: ", logins), logins)
        password = read_password("Password: ")
        notes = read_notes()
        secret = self.vault.add(name, url, login, password, notes, category)
        print(f"Secret '{secret['name']}' saved with ID {secret['id']}.")

    def find(self, query: str) -> list:
        if query.isdigit():
            found = self.vault.get(int(query))
            if found is not None:
                return [found]
        return [
            s
            for s in self.vault.secrets
            if query in s["name"] or query in s["url"] or query in s["login"]
        ]

    def search(self) -> None:
        while True:
            names = [s["name"] for s in self.vault.secrets]
            query = completion().read(
                "Enter search query ([s] new search, [a] add, [b] back, [q] quit): ", names
            )
            query = resolve_completed(query, names)
            short = query.strip().lower()
            if short == "s":
                continue
            if short == "a":
                self.add()
                return
            if short == "q":
                self.quit()
            if short == "b":
                return
            break

        if query.strip() == "":
            print("The search query is empty.")
            return
        results = self.find(query)
        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            self.item_view(results[0])
            return
        print_table(results, self.vault)
        choice = read_line("Choose a result by ID: ").strip()
        for s in results:
            if choice == str(s["id"]):
                self.item_view(s)
                return

    def item_view(self, secret: dict) -> None:
        while True:
            clear_screen()
            print_table([secret], self.vault)
            if secret.get("notes"):
                print("\nNotes:")
                print(secret["notes"])
            choice = read_line("\n" + self.item_prompt(secret)).strip().lower()
            if choice in ("l", "p", "u"):
                self.copy_field(secret, choice)
                continue
            if choice == "o":
                self.show_password(secret)
                continue
            if choice == "s":
                self.search()
                return
            if choice == "e":
                self.edit(secret)
                continue
            if choice == "d":
                if ask_yes_no(f"Delete secret '{secret['name']}' permanently?"):
                    self.vault.delete(secret["id"])
                    print(f"Secret '{secret['name']}' deleted.")
                    return
                print("Secret kept.")
                continue
            return

    COPY_FIELDS = {"l": ("login", "(l)ogin", "Login"),
                   "p": ("password", "(p)assword", "Password"),
                   "u": ("url", "(u)rl", "URL")}

    def item_prompt(self, secret: dict) -> str:
        parts = []
        copyable = [label for key, label, _ in self.COPY_FIELDS.values() if secret.get(key)]
        if copyable:
            parts.append("Copy: " + " ".join(copyable))
        if secret.get("password"):
            parts.append("[o] show password")
        parts.append("[s] new search  [e] edit  [d] delete  [b] back: ")
        return "  |  ".join(parts)

    def copy_field(self, secret: dict, choice: str) -> None:
        key, _, label = self.COPY_FIELDS[choice]
        value = secret.get(key) or ""
        if not value:
            print(f"Nothing to copy: the {label} is empty.")
            return
        try:
            clipboard_copy(value)
        except ClipboardError as exc:
            print(f"Error: cannot copy to the clipboard: {exc}.")
            return
        ttl = setting("clipboard_ttl")
        print(f"{label} copied to the clipboard.")
        print(f"The clipboard will be cleared in {ttl:g} seconds (Ctrl-C to clear now).")
        interrupted = False
        try:
            end = time.monotonic() + ttl
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    break
                if sys.stdout.isatty():
                    sys.stdout.write(f"\rClearing in {int(left + 0.999):3d}s ")
                    sys.stdout.flush()
                time.sleep(min(1.0, left))
        except KeyboardInterrupt:
            interrupted = True
        if sys.stdout.isatty():
            sys.stdout.write("\r" + " " * 20 + "\r")
        try:
            cleared = clipboard_clear_if_unchanged(value)
        except ClipboardError as exc:
            print(f"Error: cannot clear the clipboard: {exc}.")
            return
        except KeyboardInterrupt:
            return
        prefix = "Countdown interrupted. " if interrupted else ""
        if cleared:
            print(prefix + "Clipboard cleared.")
        else:
            print(prefix + "The clipboard was changed by another application: left untouched.")

    def show_password(self, secret: dict) -> None:
        pw = secret.get("password") or ""
        if not pw:
            print("No password to show.")
            return
        delay = setting("hide_delay")
        mask = MASK if len(MASK) != len(pw) else MASK + "**"
        tty = sys.stdout.isatty()
        sys.stdout.write(f"Password: {pw}" + ("" if tty else "\n"))
        sys.stdout.flush()
        try:
            if delay > 0:
                time.sleep(delay)
        except KeyboardInterrupt:
            pass
        if tty:
            sys.stdout.write("\r\033[K" if os.environ.get("TERM", "") != "dumb"
                             else "\r" + " " * (len(pw) + 12) + "\r")
        print(f"Password: {mask} (hidden)")

    def edit(self, secret: dict) -> None:
        while True:
            choice = read_line(
                "Edit: [c] category  [n] name  [u] url  [l] login  [p] password  "
                "[o] notes  [b] back: "
            ).strip().lower()
            if choice == "b":
                return
            if choice == "c":
                current = self.vault.category_name(secret.get("category"))
                print(f"Current category: {current or 'Empty!'}")
                if not self.vault.categories:
                    print_categories([])
                    continue
                cat = self.choose_category("New category ID: ")
                if cat is None:
                    print("Unknown category ID: nothing changed.")
                    return
                secret["category"] = cat["id"]
                self.vault.save()
                print(f"Category changed to '{cat['name']}'.")
                return
            fields = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}
            if choice in fields:
                key, label = fields[choice]
                print(f"Current {label}: {secret[key]}")
                secret[key] = read_line(f"New {label}: ")
                self.vault.save()
                print(f"{label} updated.")
                return
            if choice == "p":
                print("Current password: " + "*" * 8)
                secret["password"] = read_password("New password: ")
                self.vault.save()
                print("Password updated.")
                return
            if choice == "o":
                print("Current notes:")
                print(secret.get("notes") or "Empty!")
                secret["notes"] = read_notes()
                self.vault.save()
                print("Notes updated.")
                return
            print("Unknown choice.")


# ------------------------------------------------------------------ import / export

SUPPORTED_FORMATS = ("json",)
RECORD_FIELDS = ("name", "url", "login", "password", "notes", "category")


def _text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def export_vault(vault: Vault, path: Path) -> None:
    records = [
        {
            "name": s["name"],
            "url": s["url"],
            "login": s["login"],
            "password": s["password"],
            "notes": s.get("notes") or "",
            "category": vault.category_name(s.get("category")),
        }
        for s in vault.secrets
    ]
    try:
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(records, indent=2, ensure_ascii=False).encode("utf-8"))
    except OSError as exc:
        print(f"Error: cannot write the export file {path} ({exc.__class__.__name__}).")
        sys.exit(1)
    print(f"{len(records)} items have been exported to {path}.")


def read_import_file(path: Path) -> list:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Error: cannot open the import file {path} ({exc.__class__.__name__}).")
        sys.exit(1)
    try:
        data = json.loads(text)
    except ValueError as exc:
        print(f"Error: the import file {path} is not valid JSON ({exc}). Nothing was imported.")
        sys.exit(1)
    if not isinstance(data, list):
        print(f"Error: the import file {path} must contain a JSON array. Nothing was imported.")
        sys.exit(1)
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            print(
                f"Error: element {index} of {path} is not a JSON object. Nothing was imported."
            )
            sys.exit(1)
    return [{key: _text(item.get(key)) for key in RECORD_FIELDS} for item in data]


def import_vault(vault: Vault, path: Path) -> None:
    records = read_import_file(path)
    if not records:
        print("The import file contains no items.")
        print("0 items have been imported.")
        return
    print(f"The following {len(records)} items will be imported:")
    _render(
        ("Name", "URL", "Login", "Category"),
        [(r["name"], r["url"], r["login"], r["category"]) for r in records],
    )
    if not ask_yes_no(f"Import these {len(records)} items?"):
        print("Import cancelled: nothing was changed.")
        return
    by_name = {}
    for c in vault.categories:
        by_name.setdefault(c["name"], c["id"])
    for r in records:
        cat_id = None
        if r["category"] != "":
            if r["category"] not in by_name:
                by_name[r["category"]] = vault.add_category(r["category"], save=False)["id"]
            cat_id = by_name[r["category"]]
        vault.add(r["name"], r["url"], r["login"], r["password"], r["notes"], cat_id, save=False)
    vault.save()
    print(f"{len(records)} items have been imported.")


# ------------------------------------------------------------------ command line


def parse_args(argv):
    import argparse

    parser = argparse.ArgumentParser(
        prog="pwd_manager.py", description="Interactive password manager."
    )
    parser.add_argument("-t", type=float, metavar="N", dest="clipboard_ttl",
                        help=f"clipboard auto-clear seconds (default {DEFAULT_CLIPBOARD_TTL})")
    parser.add_argument("-p", type=float, metavar="N", dest="hide_delay",
                        help=f"password hide delay seconds (default {DEFAULT_HIDE_DELAY})")
    parser.add_argument("-a", type=float, metavar="N", dest="auto_lock",
                        help=f"auto-lock seconds (default {DEFAULT_AUTO_LOCK})")
    parser.add_argument("-v", metavar="PATH", dest="vault_path", help="vault payload path")
    parser.add_argument("-c", metavar="PATH", dest="config_path", help="metadata path")
    parser.add_argument("-i", metavar="FILE", dest="import_file", help="import from FILE")
    parser.add_argument("-x", metavar="FILE", dest="export_file", help="export to FILE")
    parser.add_argument("-e", action="store_true", dest="erase",
                        help="erase the vault and config files")
    parser.add_argument("-k", action="store_true", dest="change_key",
                        help="show how to change the master key")
    parser.add_argument("-f", metavar="FORMAT", dest="format", default="json",
                        help="import/export file format (only json)")
    return parser.parse_args(argv)


def _number(value: float):
    return int(value) if float(value).is_integer() else value


SETTING_LABELS = {
    "clipboard_ttl": "Clipboard auto-clear",
    "hide_delay": "Password hide delay",
    "auto_lock": "Auto-lock",
}


def apply_setting_flags(args) -> None:
    updates = {}
    for name in SETTINGS:
        value = getattr(args, name)
        if value is not None:
            updates[name] = _number(value)
    if not updates:
        return
    SETTINGS.update(updates)
    try:
        save_settings(updates)
    except (OSError, ValueError) as exc:
        print(f"Error: cannot save the settings to {config_path()} ({exc.__class__.__name__}).")
    for name, value in updates.items():
        print(f"{SETTING_LABELS[name]} set to {value:g} seconds.")


def lock_vault(message: str) -> None:
    """Lock the vault and run the unlock flow again (three attempts)."""
    global _lock_callback
    callback, _lock_callback = _lock_callback, None  # no nested locking
    try:
        clear_screen()
        print(message)
        try:
            cfg = load_config()
        except (OSError, ValueError, KeyError):
            config_missing_error()
        print(BANNER)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            master = read_secret("Enter master key: ")
            if try_unlock(master, cfg) is not None:
                touch_activity()
                return
            print(f"Error: wrong master key. {MAX_ATTEMPTS - attempt} attempt(s) left.")
        print("Too many failed attempts: the vault is locked. "
              "Wrong master key entered 3 times.")
        sys.exit(1)
    finally:
        _lock_callback = callback


def config_missing_error() -> None:
    print(
        f"Error: the vault file {payload_path()} exists but the config file "
        f"{config_path()} is missing or unreadable. The config file is required "
        "to unlock the vault: please restore it from your backup."
    )
    sys.exit(2)


def erase_mode() -> None:
    targets = [payload_path(), config_path()]
    existing = [p for p in targets if p.exists()]
    if not existing:
        print("Nothing to erase: no vault or config file was found.")
        sys.exit(0)
    print("Erase mode: the following files will be deleted permanently:")
    for p in existing:
        print(f"  {p}")
    if not ask_yes_no("Erase the vault and its config file?"):
        print("Erase cancelled: nothing was deleted.")
        sys.exit(0)
    for p in existing:
        try:
            p.unlink()
        except OSError as exc:
            print(f"Error: cannot delete {p} ({exc.__class__.__name__}).")
            sys.exit(1)
    print("The vault and its config file have been deleted.")
    sys.exit(0)


CHANGE_KEY_GUIDANCE = """\
Changing the master key is not done in place. To change it:
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired master key (for example by moving
     the old vault files away, or with -v/-c pointing to new paths).
  3. Import the JSON file into the new vault:
       python pwd_manager.py -i backup.json
  4. Securely delete the JSON file: it contains your secrets in clear text."""


def main(argv=None) -> None:
    global _CUSTOM_PAYLOAD_PATH, _CUSTOM_CONFIG_PATH, _lock_callback, _last_activity
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.change_key:
        print(CHANGE_KEY_GUIDANCE)
        sys.exit(0)
    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and args.format.lower() not in SUPPORTED_FORMATS:
        print(
            f"Error: unsupported file format '{args.format}'. "
            f"Supported formats: {', '.join(SUPPORTED_FORMATS)}."
        )
        sys.exit(2)
    if args.vault_path:
        _CUSTOM_PAYLOAD_PATH = Path(args.vault_path).expanduser()
    if args.config_path:
        _CUSTOM_CONFIG_PATH = Path(args.config_path).expanduser()
    if args.erase:
        erase_mode()
    if payload_path().is_file() and not config_path().is_file():
        config_missing_error()

    for directory in {payload_path().parent, config_path().parent}:
        directory.mkdir(parents=True, exist_ok=True)
        if directory == vault_dir():
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass
    if not payload_path().is_file():
        run_setup()
        # Setup never leaves the vault open: unlock once more.
    if args.import_file is not None:
        print("Warning: please back up your vault before importing data.")
    vault = run_unlock()
    apply_setting_flags(args)
    if one_shot:
        if args.import_file is not None:
            import_vault(vault, Path(args.import_file).expanduser())
        if args.export_file is not None:
            export_vault(vault, Path(args.export_file).expanduser())
        sys.exit(0)
    _last_activity = time.monotonic()
    _lock_callback = lock_vault
    App(vault).menu_loop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
        sys.exit(130)
