#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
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
MASK_LENGTH = 10


class QuitProgram(Exception):
    """Raised to exit the program cleanly."""


class VaultLocked(Exception):
    """Raised when the inactivity timeout expires while waiting for input."""


DEFAULT_AUTO_LOCK = 900

# Per-run overrides set from the command line.
_custom_payload_path = None
_custom_config_path = None
_runtime_settings = {}


def vault_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".vault"


def config_path() -> Path:
    if _custom_config_path is not None:
        return _custom_config_path
    return vault_dir() / "config.json"


def payload_path() -> Path:
    if _custom_payload_path is not None:
        return _custom_payload_path
    return vault_dir() / "vault.enc"


# --------------------------------------------------------------------------- I/O

def _interactive() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


try:
    import readline as _readline  # noqa: F401
except Exception:  # pragma: no cover - platform without readline
    _readline = None

_completion_candidates = []


def _completion_matches(text: str) -> list:
    """Return candidates completing ``text`` (whole-line, special chars allowed)."""
    cands = []
    for c in _completion_candidates:
        if c and c not in cands:
            cands.append(c)
    exact = [c for c in cands if c.startswith(text)]
    if exact:
        return exact
    low = text.lower()
    prefix = [c for c in cands if c.lower().startswith(low)]
    if prefix:
        return prefix
    return [c for c in cands if low in c.lower()]


def _completer(text, state):
    # Complete against the whole typed line; if the readline implementation
    # still split the line into words, only return the part after the split.
    try:
        line = _readline.get_line_buffer()[:_readline.get_endidx()]
        begidx = _readline.get_begidx()
    except Exception:
        line, begidx = text, 0
    if not line.endswith(text):
        line, begidx = text, 0
    head = line[:begidx]
    matches = [m[len(head):] for m in _completion_matches(line)
               if m.startswith(head)]
    if state < len(matches):
        return matches[state]
    return None


_readline_ready = False


def _setup_readline() -> None:
    global _readline_ready
    if _readline_ready or _readline is None:
        return
    _readline_ready = True
    try:
        # Whole line is the completion word, so spaces, @, # and ? are fine.
        _readline.set_completer_delims("")
        _readline.set_completer(_completer)
        doc = getattr(_readline, "__doc__", "") or ""
        if "libedit" in doc:
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
    except Exception:
        pass


_last_activity = time.monotonic()
_vault_unlocked = False


def touch_activity() -> None:
    global _last_activity
    _last_activity = time.monotonic()


def _on_lock_alarm(signum, frame):
    raise VaultLocked()


class _IdleAlarm:
    """Arm a SIGALRM that raises VaultLocked once the auto-lock timeout expires."""

    def __enter__(self):
        import signal
        self.armed = False
        if not _vault_unlocked or not hasattr(signal, "setitimer"):
            return self
        limit = auto_lock_seconds()
        if limit <= 0:
            return self
        remaining = limit - (time.monotonic() - _last_activity)
        if remaining <= 0:
            raise VaultLocked()
        try:
            self.old = signal.signal(signal.SIGALRM, _on_lock_alarm)
            signal.setitimer(signal.ITIMER_REAL, remaining)
            self.armed = True
        except (ValueError, OSError):  # not in main thread, etc.
            pass
        return self

    def __exit__(self, *exc):
        if self.armed:
            import signal
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, self.old)
        return False


def prompt(text: str, completions=None) -> str:
    with _IdleAlarm():
        value = _prompt(text, completions)
    touch_activity()
    return value


def _prompt(text: str, completions=None) -> str:
    global _completion_candidates
    if _interactive() and _readline is not None:
        _setup_readline()
        _completion_candidates = list(completions or [])
        try:
            return input(text).rstrip("\r\n")
        except EOFError:
            print()
            raise QuitProgram()
        finally:
            _completion_candidates = []
    sys.stdout.write(text)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        print()
        raise QuitProgram()
    return line.rstrip("\r\n")


# --------------------------------------------------------------------- clipboard

class ClipboardUnavailable(Exception):
    """No clipboard mechanism is available on this system."""


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd) for the first available mechanism."""
    import shutil
    candidates = []
    if sys.platform == "darwin":
        candidates.append((["pbcopy"], ["pbpaste"]))
    elif sys.platform.startswith("win"):
        candidates.append((["clip"], ["powershell", "-NoProfile", "-Command",
                                      "Get-Clipboard -Raw"]))
    wayland = [(["wl-copy"], ["wl-paste", "--no-newline"])]
    x11 = [(["xclip", "-selection", "clipboard"], ["xclip", "-selection", "clipboard", "-o"]),
           (["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--output"])]
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates += wayland + x11
    else:
        candidates += x11 + wayland
    for copy_cmd, paste_cmd in candidates:
        if shutil.which(copy_cmd[0]) and shutil.which(paste_cmd[0]):
            return copy_cmd, paste_cmd
    raise ClipboardUnavailable()


def clipboard_copy(text: str) -> None:
    import subprocess
    copy_cmd, _ = _clipboard_commands()
    try:
        subprocess.run(copy_cmd, input=text.encode("utf-8"), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise ClipboardUnavailable()


def clipboard_paste() -> str:
    import subprocess
    _, paste_cmd = _clipboard_commands()
    try:
        res = subprocess.run(paste_cmd, check=True, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise ClipboardUnavailable()
    out = res.stdout.decode("utf-8", errors="replace")
    if sys.platform.startswith("win"):
        out = out.rstrip("\r\n")
    return out


def _setting(env_name: str, cfg_key: str, default: float) -> float:
    if cfg_key in _runtime_settings:
        return _runtime_settings[cfg_key]
    raw = os.environ.get(env_name)
    if raw is None:
        try:
            raw = load_config().get(cfg_key)
        except Exception:
            raw = None
    try:
        return float(raw)
    except (TypeError, ValueError):
        pass
    return default


def auto_lock_seconds() -> float:
    return _setting("VAULT_AUTO_LOCK", "auto_lock", DEFAULT_AUTO_LOCK)


def clipboard_ttl() -> float:
    return _setting("VAULT_CLIPBOARD_TTL", "clipboard_ttl", DEFAULT_CLIPBOARD_TTL)


def hide_delay() -> float:
    return _setting("VAULT_HIDE_DELAY", "hide_delay", DEFAULT_HIDE_DELAY)


def _countdown(seconds: float, label: str) -> None:
    """Sleep for ``seconds`` showing a countdown; KeyboardInterrupt propagates."""
    tty = sys.stdout.isatty()
    remaining = seconds
    while remaining > 0:
        if tty:
            sys.stdout.write(f"\r{label} {int(remaining + 0.999)}s... ")
            sys.stdout.flush()
        step = min(1.0, remaining)
        time.sleep(step)
        remaining -= step
    if tty:
        sys.stdout.write("\r\033[2K")
        sys.stdout.flush()


def _clear_clipboard(copied: str) -> None:
    try:
        current = clipboard_paste()
        if current != copied:
            print("Clipboard content changed by another application; left untouched.")
            return
        clipboard_copy("")
        print("Clipboard cleared.")
    except ClipboardUnavailable:
        print("Error: clipboard could not be cleared (no clipboard mechanism available).")


def copy_to_clipboard(value: str, label: str) -> None:
    try:
        clipboard_copy(value)
    except ClipboardUnavailable:
        print("Error: no clipboard mechanism available; nothing was copied.")
        return
    ttl = clipboard_ttl()
    print(f"{label} copied to clipboard. Clipboard will be cleared in "
          f"{ttl:g} seconds (Ctrl-C to clear now).")
    try:
        _countdown(ttl, "Clearing clipboard in")
    except KeyboardInterrupt:
        if sys.stdout.isatty():
            sys.stdout.write("\r\033[2K")
        print()
    _clear_clipboard(value)


def mask_for(password: str) -> str:
    mask = "*" * MASK_LENGTH
    if len(mask) == len(password):
        mask += "**"
    return mask


def reveal_password(password: str) -> None:
    tty = sys.stdout.isatty()
    delay = hide_delay()
    print(f"Password: {password}")
    print(f"(hidden in {delay:g} seconds, Ctrl-C to hide now)")
    try:
        time.sleep(max(0.0, delay))
    except KeyboardInterrupt:
        pass
    if tty:
        # Move up over the two lines and overwrite the cleartext password.
        sys.stdout.write("\033[2A\r\033[2K")
        sys.stdout.write(f"Password: {mask_for(password)}\n\033[2K")
        sys.stdout.flush()
    else:
        print(f"Password: {mask_for(password)}")
    print("Password hidden.")


# ------------------------------------------------------------------ suggestions

SUGGEST_ALPHABET = ("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
                    "0123456789!@#$%^&*-_=+?")
_last_suggestion = None


def generate_password(length: int = 20) -> str:
    groups = ("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
              "0123456789", "!@#$%^&*-_=+?")
    while True:
        chars = [secrets.choice(g) for g in groups]
        chars += [secrets.choice(SUGGEST_ALPHABET) for _ in range(length - len(chars))]
        secrets.SystemRandom().shuffle(chars)
        pw = "".join(chars)
        if pw != _last_suggestion:
            return pw


def suggest_password() -> None:
    global _last_suggestion
    pw = generate_password()
    _last_suggestion = pw
    print(f"Suggested password (randomly generated password): {pw}")


def prompt_hidden(text: str) -> str:
    if _interactive():
        try:
            with _IdleAlarm():
                value = getpass.getpass(text)
        except EOFError:
            raise QuitProgram()
        touch_activity()
        return value
    return prompt(text)


def clear_screen() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner() -> None:
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner() -> None:
    print("--- Vault Password Manager ---")


# ------------------------------------------------------------------------ crypto

def derive_key(master: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


class Vault:
    def __init__(self, fernet: Fernet, data: dict):
        self.fernet = fernet
        self.data = data
        self.data.setdefault("items", [])
        self.data.setdefault("next_id", 1)
        self.data.setdefault("categories", [])
        self.data.setdefault("next_cat_id", 1)

    @property
    def items(self) -> list:
        return self.data["items"]

    @property
    def categories(self) -> list:
        return self.data["categories"]

    def sorted_categories(self) -> list:
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_name(self, cat_id) -> str:
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name: str) -> dict:
        cat = {"id": self.data["next_cat_id"], "name": name}
        self.data["next_cat_id"] += 1
        self.categories.append(cat)
        self.save()
        return cat

    def category_in_use(self, cat_id) -> bool:
        return any(i.get("category") == cat_id for i in self.items)

    def delete_category(self, cat_id) -> None:
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete(self, item_id) -> None:
        self.data["items"] = [i for i in self.items if i["id"] != item_id]
        self.save()

    def save(self) -> None:
        blob = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        path = payload_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, path)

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
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id: int):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def search(self, term: str) -> list:
        return [i for i in self.sorted_items()
                if term in i["name"] or term in i["url"] or term in i["login"]]


def load_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config missing salt")
    return cfg


# ------------------------------------------------------------------------- setup

def run_setup() -> None:
    while True:
        banner()
        print("Hello and welcome! Let's set up your new vault.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = prompt_hidden("Master key: ")
        confirm = prompt_hidden("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if key != confirm:
            print("Error: master keys do not match.")
            continue
        break

    salt_hex = secrets.token_hex(16)
    cfg = {"version": CONFIG_VERSION, "salt": salt_hex, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS, "clipboard_ttl": DEFAULT_CLIPBOARD_TTL,
           "hide_delay": DEFAULT_HIDE_DELAY, "auto_lock": DEFAULT_AUTO_LOCK}
    cfg.update(_runtime_settings)
    with open(config_path(), "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    fernet = Fernet(derive_key(key, bytes.fromhex(salt_hex)))
    Vault(fernet, {"version": CONFIG_VERSION, "next_id": 1, "items": [],
                   "categories": [], "next_cat_id": 1}).save()
    print("Vault created successfully!")
    print(f"Your salt is: {salt_hex}")
    print("Please write down your salt and keep it somewhere safe.")


def unlock() -> Vault:
    global _vault_unlocked
    _vault_unlocked = False
    try:
        cfg = load_config()
        salt = bytes.fromhex(cfg["salt"])
        iterations = int(cfg.get("iterations", KDF_ITERATIONS))
    except FileNotFoundError:
        print(f"Error: vault config file not found at {config_path()}. "
              "The vault cannot be opened without its config (salt).", file=sys.stderr)
        sys.exit(2)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        print(f"Error: vault config file at {config_path()} is invalid or corrupted.",
              file=sys.stderr)
        sys.exit(2)

    banner()
    blob = payload_path().read_bytes()
    for _ in range(MAX_ATTEMPTS):
        key = prompt_hidden("Enter master key: ")
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                         iterations=iterations)
        fernet = Fernet(base64.urlsafe_b64encode(kdf.derive(key.encode("utf-8"))))
        try:
            data = json.loads(fernet.decrypt(blob).decode("utf-8"))
        except InvalidToken:
            print("Error: invalid master key.")
            continue
        _vault_unlocked = True
        touch_activity()
        return Vault(fernet, data)
    print("Too many failed attempts. The vault is locked; wrong master key entered 3 times.")
    sys.exit(1)


# ------------------------------------------------------------------------- views

def _render(columns, rows) -> None:
    widths = [max(len(columns[c]), *(len(r[c]) for r in rows)) for c in range(len(columns))]

    def fmt(cells):
        return "| " + " | ".join(cell.ljust(widths[n]) for n, cell in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(sep)
    print(fmt(columns))
    print(sep)
    for r in rows:
        print(fmt(r))
    print(sep)


def print_table(items: list, vault: "Vault" = None) -> None:
    if not items:
        print("Empty!")
        return
    rows = [[str(i["id"]),
             vault.category_name(i.get("category")) if vault else "",
             i["name"], i["url"], i["login"]]
            for i in sorted(items, key=lambda x: x["id"])]
    _render(COLUMNS, rows)


def print_categories(vault: Vault) -> None:
    cats = vault.sorted_categories()
    if not cats:
        print("Empty!")
        return
    _render(("ID", "Category"), [[str(c["id"]), c["name"]] for c in cats])


def confirm(text: str) -> bool:
    """Yes/no prompt, default No; re-prompts until y, n, or blank."""
    while True:
        answer = prompt(f"{text} [y / n]: ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer y or n.")


def select_category(vault: Vault, text: str = "Category ID: "):
    """Show the category table, ask for an ID; return the category or None."""
    print_categories(vault)
    choice = prompt(text).strip()
    if not choice.isdigit():
        return None
    return vault.get_category(int(choice))


def read_notes() -> str:
    print(f"Notes (finish with an empty line, max {MAX_NOTE_LINES} lines):")
    lines = []
    while True:
        try:
            line = prompt("")
        except QuitProgram:
            break
        if not line.strip():
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def categories_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print("Categories")
        print_categories(vault)
        choice = prompt("[a] add category, [r] rename category, [d] delete category, "
                        "[b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = prompt("Category name: ").strip()
            if not name:
                print("Error: category name cannot be empty.")
                continue
            cat = vault.add_category(name)
            print(f"Category '{cat['name']}' added (ID {cat['id']}).")
        elif choice == "r":
            cat = select_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = prompt("New category name: ").strip()
            if not name:
                print("Error: category name cannot be empty.")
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
            if vault.category_in_use(cat["id"]):
                print(f"Error: category '{cat['name']}' is assigned to at least one "
                      "secret and cannot be deleted.")
                continue
            if confirm(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Category not deleted.")


def add_secret(vault: Vault) -> None:
    print("Add a new secret")
    category = None
    if vault.categories:
        cat = select_category(vault, "Category ID (leave empty for none): ")
        category = cat["id"] if cat else None
    name = prompt("Name: ")
    url = prompt("URL: ")
    logins = sorted({i.get("login", "") for i in vault.items if i.get("login")})
    login = prompt("Login: ", completions=logins)
    suggest_password()
    password = prompt_hidden("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category)
    print("Secret saved to the vault.")


EDIT_FIELDS = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}


def edit_item(vault: Vault, item: dict) -> None:
    """Edit menu; returns after a successful edit or when the user goes back."""
    while True:
        choice = prompt("Edit: [c] category, [n] name, [u] url, [l] login, "
                        "[p] password, [o] notes, [b] back: ").strip().lower()
        if choice in ("b", ""):
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "c":
            current = vault.category_name(item.get("category"))
            print(f"Current category: {current or 'Empty!'}")
            if not vault.categories:
                print("Empty!")
                continue
            cat = select_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID; secret unchanged.")
                continue
            item["category"] = cat["id"]
            vault.save()
            print(f"Category updated to '{cat['name']}'.")
            return
        if choice in EDIT_FIELDS:
            key, label = EDIT_FIELDS[choice]
            print(f"Current {label}: {item.get(key, '')}")
            item[key] = prompt(f"New {label}: ")
            vault.save()
            print(f"{label} updated.")
            return
        if choice == "p":
            print(f"Current password: {item.get('password', '')}")
            suggest_password()
            item["password"] = prompt_hidden("New password: ")
            vault.save()
            print("Password updated.")
            return
        if choice == "o":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            print("Notes updated.")
            return
        print("Unknown option.")


COPY_FIELDS = {"l": ("login", "Login"), "p": ("password", "Password"), "u": ("url", "URL")}


def item_menu_text(item: dict) -> str:
    parts = ["[s] search again, [b] back to menu, [e] edit, [d] delete"]
    copies = [f"({k}){label[1:].lower() if k != 'u' else 'rl'}"
              for k, (key, label) in COPY_FIELDS.items() if item.get(key)]
    if copies:
        parts.append("Copy: " + ", ".join(copies))
    if item.get("password"):
        parts.append("[o] show password")
    return "\n".join(parts)


def pause() -> None:
    """Brief pause so messages stay visible before the screen is redrawn."""
    if sys.stdout.isatty():
        time.sleep(1.5)


def item_view(vault: Vault, item: dict) -> str:
    """Show one item. Returns 's' for a new search or 'b' to go back."""
    while True:
        clear_screen()
        compact_banner()
        print_table([item], vault)
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        print(item_menu_text(item))
        choice = prompt("> ").strip().lower()
        if choice in COPY_FIELDS:
            key, label = COPY_FIELDS[choice]
            value = item.get(key) or ""
            if not value:
                print(f"Nothing to copy: {label.lower()} is empty.")
                pause()
                continue
            copy_to_clipboard(value, label)
            continue
        if choice == "o":
            if not item.get("password"):
                print("Nothing to show: password is empty.")
                pause()
                continue
            reveal_password(item["password"])
            continue
        if choice == "q":
            raise QuitProgram()
        if choice == "e":
            edit_item(vault, item)
            continue
        if choice == "d":
            if confirm(f"Delete secret '{item['name']}'?"):
                vault.delete(item["id"])
                print("Secret deleted.")
                return "b"
            print("Secret not deleted.")
            continue
        return "s" if choice == "s" else "b"


def search_flow(vault: Vault) -> None:
    while True:
        names = [i["name"] for i in vault.sorted_items()]
        query = prompt("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ",
                       completions=names)
        low = query.lower()
        if len(query) == 1 and low in ("s", "a", "q", "b"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "q":
                raise QuitProgram()
            return  # 'b'
        if not query.strip():
            print("Search query cannot be empty.")
            return

        results = None
        if query.strip().isdigit():
            item = vault.get(int(query.strip()))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.search(query)

        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = prompt("Select an item by ID: ").strip()
            ids = {str(i["id"]): i for i in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "s":
            continue
        return


def _lock_expired(since: float) -> bool:
    limit = auto_lock_seconds()
    return limit > 0 and time.monotonic() - since >= limit


def lock_vault(message: str) -> Vault:
    """Lock the vault and run the regular unlock flow again."""
    global _vault_unlocked
    _vault_unlocked = False
    print()
    print(message)
    return unlock()


def _idle_message() -> str:
    return (f"Vault locked after {auto_lock_seconds():g} seconds of inactivity. "
            "Please re-enter your master key.")


def main_menu(vault: Vault) -> None:
    while True:
        try:
            if _lock_expired(_last_activity):
                raise VaultLocked()
            clear_screen()
            compact_banner()
            print(f"{len(vault.items)} saved in the vault")
            print("[s] search  [all] show all  [a] add  [cat] categories  "
                  "[l] lock  [q] quit")
            idle_since = _last_activity
            choice = prompt("> ").strip().lower()
            if _lock_expired(idle_since):
                raise VaultLocked()
            if choice == "s":
                search_flow(vault)
            elif choice == "all":
                print_table(vault.sorted_items(), vault)
                search_flow(vault)
            elif choice == "a":
                add_secret(vault)
            elif choice == "cat":
                categories_menu(vault)
            elif choice == "l":
                vault = lock_vault("Vault locked.")
            elif choice == "q":
                raise QuitProgram()
        except VaultLocked:
            vault = lock_vault(_idle_message())


# ----------------------------------------------------------------- import/export

EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")
SUPPORTED_FORMATS = ("json",)


def export_vault(vault: Vault, path: Path) -> int:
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
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print(f"Error: could not write export file {path}: {exc.strerror or exc}")
        return 1
    print(f"{len(records)} items have been exported to {path}.")
    return 0


def _field(record: dict, key: str) -> str:
    value = record.get(key, "")
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def load_import_file(path: Path):
    """Return a list of normalized records, or None after printing an error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        print(f"Error: could not open import file {path}: {reason}")
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"Error: import file {path} is not valid JSON: {exc}")
        return None
    if not isinstance(data, list):
        print(f"Error: import file {path} must contain a JSON array of objects.")
        return None
    records = []
    for n, entry in enumerate(data, start=1):
        if not isinstance(entry, dict):
            print(f"Error: element {n} of import file {path} is not a JSON object; "
                  "nothing was imported.")
            return None
        records.append({key: _field(entry, key) for key in EXPORT_FIELDS})
    return records


def import_records(vault: Vault, records: list) -> int:
    by_name = {}
    for cat in vault.sorted_categories():
        by_name.setdefault(cat["name"], cat)
    for rec in records:
        cat_name = rec["category"].strip()
        cat_id = None
        if cat_name:
            cat = by_name.get(cat_name)
            if cat is None:
                cat = {"id": vault.data["next_cat_id"], "name": cat_name}
                vault.data["next_cat_id"] += 1
                vault.categories.append(cat)
                by_name[cat_name] = cat
            cat_id = cat["id"]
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
    return len(records)


def import_vault(vault: Vault, path: Path) -> int:
    records = load_import_file(path)
    if records is None:
        return 1
    if not records:
        print("Empty!")
    else:
        _render(("Name", "URL", "Login", "Category"),
                [[r["name"], r["url"], r["login"], r["category"]] for r in records])
    if not confirm(f"Import {len(records)} items into the vault?"):
        print("Import cancelled. Nothing was imported.")
        return 0
    count = import_records(vault, records)
    print(f"{count} items have been imported.")
    return 0


# ------------------------------------------------------------------- arguments

def _parse_args(argv):
    import argparse

    parser = argparse.ArgumentParser(prog="pwd_manager.py",
                                     description="Vault Password Manager")
    parser.add_argument("-t", type=int, metavar="N", dest="clipboard_ttl",
                        help=f"clipboard auto-clear seconds (default {DEFAULT_CLIPBOARD_TTL})")
    parser.add_argument("-p", type=int, metavar="N", dest="hide_delay",
                        help=f"password hide delay seconds (default {DEFAULT_HIDE_DELAY})")
    parser.add_argument("-a", type=int, metavar="N", dest="auto_lock",
                        help=f"auto-lock seconds (default {DEFAULT_AUTO_LOCK})")
    parser.add_argument("-v", metavar="PATH", dest="vault_path",
                        help="custom vault payload path")
    parser.add_argument("-c", metavar="PATH", dest="config_path",
                        help="custom metadata (config) path")
    parser.add_argument("-i", metavar="FILE", dest="import_file", help="import from FILE")
    parser.add_argument("-x", metavar="FILE", dest="export_file", help="export to FILE")
    parser.add_argument("-f", metavar="FORMAT", dest="format", default="json",
                        help="file format for import/export (only json; default json)")
    parser.add_argument("-e", action="store_true", dest="erase",
                        help="erase the vault and its config file, then exit")
    parser.add_argument("-k", action="store_true", dest="change_key",
                        help="show how to change the master key, then exit")
    return parser.parse_args(argv)


TTL_LABELS = {
    "clipboard_ttl": "Clipboard auto-clear time",
    "hide_delay": "Password hide delay",
    "auto_lock": "Auto-lock time",
}


def _persist_settings() -> None:
    """Write runtime TTL overrides into the config file if it exists."""
    if not _runtime_settings:
        return
    path = config_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        if not isinstance(cfg, dict):
            return
    except (OSError, ValueError):
        return  # no usable config yet; run_setup() will store the values
    cfg.update(_runtime_settings)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    os.replace(tmp, path)


def _resolve(path_str: str) -> Path:
    return Path(os.path.abspath(os.path.expanduser(path_str)))


def print_change_key_advice() -> None:
    print("Changing the master key")
    print("The master key of an existing vault cannot be changed in place. "
          "Nothing has been modified. To change it:")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x backup.json")
    print("  2. Create a new vault with the desired master key (use new paths "
          "with -v/-c, or move the old vault away first):")
    print("       python pwd_manager.py -v new_vault.enc -c new_config.json")
    print("  3. Import the JSON file into the new vault:")
    print("       python pwd_manager.py -v new_vault.enc -c new_config.json -i backup.json")
    print("Afterwards, securely delete the exported JSON file: it contains your "
          "passwords in plain text.")


def erase_vault() -> int:
    vp, cp = payload_path(), config_path()
    print("Erase mode: this will permanently delete")
    print(f"  vault:  {vp}")
    print(f"  config: {cp}")
    if not confirm("Are you sure you want to erase the vault?"):
        print("Erase cancelled. Nothing was deleted.")
        return 0
    for path in (vp, cp):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"Error: could not delete {path}: {exc.strerror or exc}")
            return 1
    print("Vault erased: the vault file and config file have been deleted.")
    return 0


def main(argv=None) -> int:
    global _custom_payload_path, _custom_config_path
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.vault_path:
        _custom_payload_path = _resolve(args.vault_path)
    if args.config_path:
        _custom_config_path = _resolve(args.config_path)

    if args.change_key:
        print_change_key_advice()
        return 0
    if args.erase:
        try:
            return erase_vault()
        except (QuitProgram, KeyboardInterrupt):
            print("Erase cancelled. Nothing was deleted.")
            return 0

    if payload_path().exists() and not config_path().exists():
        print(f"Error: vault file {payload_path()} exists but its config file "
              f"{config_path()} is missing. The config file is required to unlock "
              "the vault; please restore it from a backup.", file=sys.stderr)
        return 2

    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot:
        fmt = (args.format or "").strip().lower()
        if fmt not in SUPPORTED_FORMATS:
            print(f"Error: unsupported format '{args.format}'. "
                  f"Supported formats: {', '.join(SUPPORTED_FORMATS)}.")
            return 1
        if args.import_file is not None and args.export_file is not None:
            print("Error: -i and -x cannot be used together.")
            return 1

    for key in ("clipboard_ttl", "hide_delay", "auto_lock"):
        value = getattr(args, key)
        if value is not None:
            _runtime_settings[key] = value
            print(f"{TTL_LABELS[key]} set to {value} seconds.")

    try:
        try:
            vault_dir().mkdir(parents=True, exist_ok=True)
            payload_path().parent.mkdir(parents=True, exist_ok=True)
            config_path().parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"Error: could not create vault directory: {exc}")
            return 1
        _persist_settings()

        if args.import_file is not None:
            print("Warning: importing modifies your vault. Please back up your vault "
                  f"({payload_path()}) and config ({config_path()}) before importing.")
        if not payload_path().exists():
            run_setup()
        vault = unlock()
        if args.export_file is not None:
            return export_vault(vault, _resolve(args.export_file))
        if args.import_file is not None:
            return import_vault(vault, _resolve(args.import_file))
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
