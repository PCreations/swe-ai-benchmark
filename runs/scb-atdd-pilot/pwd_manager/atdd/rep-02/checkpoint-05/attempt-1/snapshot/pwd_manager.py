#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Storage layout (under ``~/.vault/``):

* ``config.json`` – format marker, version, KDF parameters and the random
  salt generated once during setup.
* ``vault.dat``   – the encrypted payload (all secrets, serialized as JSON).

Cryptography uses only the Python standard library:

* key derivation: scrypt(master key, salt) -> 64 bytes, split into an
  encryption key and a MAC key;
* encryption: HMAC-SHA256 used as a PRF in counter mode with a random
  16-byte nonce per write (stream cipher);
* integrity: encrypt-then-MAC with HMAC-SHA256 over the header, nonce and
  ciphertext. A wrong master key fails MAC verification.
"""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import shutil
import signal
import string
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

APP_NAME = "Vault Password Manager"
FORMAT = "pwd-manager-vault"
VERSION = 1
MIN_KEY_LEN = 8
MAX_NOTE_LINES = 15
MAX_ATTEMPTS = 3
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
CATEGORY_COLUMNS = ("ID", "Category")

CONFIG_NAME = "config.json"
PAYLOAD_NAME = "vault.dat"
MAGIC = b"PWDV1"

SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1

CLIPBOARD_TTL = 15
SHOW_PASSWORD_DELAY = 5
PASSWORD_MASK = "********"
SUGGESTION_LENGTH = 20
SUGGESTION_ALPHABET = string.ascii_letters + string.digits + "!#$%&*+-=?@^_"


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


class CryptoError(Exception):
    """Raised when the payload cannot be authenticated/decrypted."""


# ---------------------------------------------------------------- paths


AUTO_LOCK = 900

# Runtime overrides set from the command line (None = default location).
_custom_config_path = None
_custom_payload_path = None

# Active runtime settings (seconds); persisted in the config file.
SETTINGS = {
    "clipboard_ttl": CLIPBOARD_TTL,
    "password_delay": SHOW_PASSWORD_DELAY,
    "auto_lock": AUTO_LOCK,
}


def vault_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".vault"


def config_path() -> Path:
    if _custom_config_path is not None:
        return _custom_config_path
    return vault_dir() / CONFIG_NAME


def payload_path() -> Path:
    if _custom_payload_path is not None:
        return _custom_payload_path
    return vault_dir() / PAYLOAD_NAME


def set_custom_paths(vault_file=None, config_file=None) -> None:
    global _custom_config_path, _custom_payload_path
    _custom_payload_path = (Path(os.path.expanduser(vault_file)).absolute()
                            if vault_file else None)
    _custom_config_path = (Path(os.path.expanduser(config_file)).absolute()
                           if config_file else None)


# ---------------------------------------------------------------- crypto


def derive_keys(master: str, salt: bytes, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P):
    material = hashlib.scrypt(
        master.encode("utf-8"), salt=salt, n=n, r=r, p=p,
        maxmem=128 * r * n * 2 + 1024 * 1024, dklen=64,
    )
    return material[:32], material[32:]


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt(keys, plaintext: bytes) -> bytes:
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    body = MAGIC + nonce + ciphertext
    tag = hmac.new(mac_key, body, hashlib.sha256).digest()
    return body + tag


def decrypt(keys, blob: bytes) -> bytes:
    enc_key, mac_key = keys
    if len(blob) < len(MAGIC) + 16 + 32 or not blob.startswith(MAGIC):
        raise CryptoError("corrupt vault payload")
    body, tag = blob[:-32], blob[-32:]
    expected = hmac.new(mac_key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise CryptoError("authentication failed")
    nonce = body[len(MAGIC):len(MAGIC) + 16]
    ciphertext = body[len(MAGIC) + 16:]
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


# ---------------------------------------------------------------- storage


def _atomic_write(path: Path, data: bytes) -> None:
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


def write_config(salt: bytes) -> dict:
    config = {
        "format": FORMAT,
        "version": VERSION,
        "kdf": {"name": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    save_config(config)
    return config


def save_config(config: dict) -> None:
    _atomic_write(config_path(), json.dumps(config, indent=2).encode("utf-8"))


def load_settings(config: dict) -> None:
    stored = config.get("settings")
    if not isinstance(stored, dict):
        return
    for key in SETTINGS:
        value = stored.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            SETTINGS[key] = value


def read_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        config = json.load(fh)
    if config.get("format") != FORMAT or "salt" not in config:
        raise ValueError("unrecognized config file format")
    return config


def keys_from_config(config: dict, master: str):
    kdf = config.get("kdf", {})
    salt = base64.b64decode(config["salt"])
    return derive_keys(
        master, salt,
        n=kdf.get("n", SCRYPT_N), r=kdf.get("r", SCRYPT_R), p=kdf.get("p", SCRYPT_P),
    )


def _text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


class Vault:
    def __init__(self, keys, data: dict):
        self.keys = keys
        self.next_id = data.get("next_id", 1)
        self.items = data.get("items", [])
        self.next_cat_id = data.get("next_cat_id", 1)
        self.categories = data.get("categories", [])

    @classmethod
    def create(cls, keys) -> "Vault":
        vault = cls(keys, {"next_id": 1, "items": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, keys) -> "Vault":
        blob = payload_path().read_bytes()
        data = json.loads(decrypt(keys, blob).decode("utf-8"))
        return cls(keys, data)

    def save(self) -> None:
        data = {
            "version": VERSION,
            "next_id": self.next_id,
            "items": self.items,
            "next_cat_id": self.next_cat_id,
            "categories": self.categories,
        }
        plaintext = json.dumps(data).encode("utf-8")
        _atomic_write(payload_path(), encrypt(self.keys, plaintext))

    def add(self, name, url, login, password, notes, category=None) -> dict:
        item = {
            "id": self.next_id,
            "category": category,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        }
        self.next_id += 1
        self.items.append(item)
        self.save()
        return item

    def import_records(self, records) -> int:
        """Add all `records` (export schema) and save once."""
        by_name = {c["name"]: c for c in self.categories}
        for rec in records:
            cat_name = str(rec.get("category") or "")
            cat_id = None
            if cat_name:
                cat = by_name.get(cat_name)
                if cat is None:
                    cat = {"id": self.next_cat_id, "name": cat_name}
                    self.next_cat_id += 1
                    self.categories.append(cat)
                    by_name[cat_name] = cat
                cat_id = cat["id"]
            self.items.append({
                "id": self.next_id,
                "category": cat_id,
                "name": _text(rec.get("name")),
                "url": _text(rec.get("url")),
                "login": _text(rec.get("login")),
                "password": _text(rec.get("password")),
                "notes": _text(rec.get("notes")),
            })
            self.next_id += 1
        self.save()
        return len(records)

    def export_records(self):
        return [
            {
                "name": i.get("name", ""),
                "url": i.get("url", ""),
                "login": i.get("login", ""),
                "password": i.get("password", ""),
                "notes": i.get("notes", ""),
                "category": self.category_name(i.get("category")),
            }
            for i in self.sorted_items()
        ]

    def sorted_items(self):
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id: int):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def delete(self, item: dict) -> None:
        self.items = [i for i in self.items if i["id"] != item["id"]]
        self.save()

    # categories

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text: str):
        """Resolve a user-entered category ID; None if blank/unknown."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id) -> str:
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name: str) -> dict:
        cat = {"id": self.next_cat_id, "name": name}
        self.next_cat_id += 1
        self.categories.append(cat)
        self.save()
        return cat

    def rename_category(self, cat: dict, name: str) -> None:
        cat["name"] = name
        self.save()

    def category_in_use(self, cat: dict) -> bool:
        return any(i.get("category") == cat["id"] for i in self.items)

    def delete_category(self, cat: dict) -> None:
        self.categories = [c for c in self.categories if c["id"] != cat["id"]]
        self.save()

    def search(self, query: str):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [
            i for i in self.sorted_items()
            if query in i["name"] or query in i["url"] or query in i["login"]
        ]


# ---------------------------------------------------------------- terminal I/O


def interactive() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


class VaultLocked(BaseException):
    """Raised (from a timer signal) when the inactivity timeout expires.

    Derives from BaseException so generic handlers never swallow it."""


# True while the vault is unlocked and the inactivity timer must run.
_idle_guard_enabled = False
HAVE_ALARM = hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM")


def set_idle_guard(enabled: bool) -> None:
    global _idle_guard_enabled
    _idle_guard_enabled = enabled


def _on_idle_alarm(signum, frame):
    raise VaultLocked


@contextmanager
def idle_guard():
    """Lock the vault if the user stays idle at this prompt too long.

    Every prompt starts a fresh timer, so any interaction resets it."""
    timeout = SETTINGS.get("auto_lock", 0)
    if not (_idle_guard_enabled and HAVE_ALARM and timeout > 0):
        yield
        return
    previous = signal.signal(signal.SIGALRM, _on_idle_alarm)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def read_line(prompt: str = "") -> str:
    with idle_guard():
        line = input(prompt)
    return line.rstrip("\r")


def read_secret(prompt: str) -> str:
    with idle_guard():
        if interactive():
            return getpass.getpass(prompt)
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = sys.stdin.readline()
    if not line:
        raise EOFError
    print()
    return line.rstrip("\r\n")


_readline = None
_readline_checked = False


def get_readline():
    """Return the readline module when line editing is usable, else None."""
    global _readline, _readline_checked
    if not _readline_checked:
        _readline_checked = True
        if interactive():
            try:
                import readline  # noqa: F401
                _readline = readline
                if "libedit" in (readline.__doc__ or ""):
                    readline.parse_and_bind("bind ^I rl_complete")
                else:
                    readline.parse_and_bind("tab: complete")
            except Exception:
                _readline = None
    return _readline


def make_completer(candidates):
    """Prefix-completer over whole-line candidates (spaces etc. allowed)."""
    options = sorted({c for c in candidates if c})
    rl = get_readline()

    def complete(text, state):
        line = text
        if rl is not None:
            try:
                line = rl.get_line_buffer()[:rl.get_endidx()]
            except Exception:
                line = text
        prefix_len = len(line) - len(text)
        matches = [c[prefix_len:] for c in options
                   if c.startswith(line) and len(c) > prefix_len]
        return matches[state] if state < len(matches) else None

    return complete


@contextmanager
def completion(candidates):
    """Enable tab-completion of whole-line `candidates` for the duration."""
    rl = get_readline()
    if rl is None:
        yield
        return
    old_completer = rl.get_completer()
    old_delims = rl.get_completer_delims()
    try:
        rl.set_completer(make_completer(candidates))
        rl.set_completer_delims("")
        yield
    finally:
        rl.set_completer(old_completer)
        rl.set_completer_delims(old_delims)


def read_completed(prompt: str, candidates) -> str:
    with completion(candidates):
        return read_line(prompt)


def clear_screen() -> None:
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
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
    print(f"== {APP_NAME} ==")


def _format_table(columns, rows) -> str:
    widths = [len(c) for c in columns]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    sep = "-+-".join("-" * w for w in widths)
    lines = [fmt(columns), sep] + [fmt(r) for r in rows]
    return "\n".join(lines)


def render_table(items, vault=None) -> str:
    if not items:
        return "Empty!"
    rows = [
        [str(i["id"]),
         vault.category_name(i.get("category")) if vault else "",
         i["name"], i["url"], i["login"]]
        for i in sorted(items, key=lambda x: x["id"])
    ]
    return _format_table(COLUMNS, rows)


def render_categories(vault) -> str:
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return _format_table(CATEGORY_COLUMNS,
                         [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt: str) -> bool:
    """Yes/no prompt, default No; re-prompts on anything else."""
    while True:
        answer = read_line(f"{prompt} [y / n]: ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes() -> str:
    print(f"Notes (blank line to finish, max {MAX_NOTE_LINES} lines):")
    notes = []
    while True:
        try:
            line = read_line()
        except EOFError:
            break
        if line == "":
            break
        if line.strip() and len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


# ---------------------------------------------------------------- clipboard


class ClipboardError(Exception):
    """No clipboard mechanism is available or it failed."""


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd, clear_cmd) for the first usable tool."""
    candidates = []
    if sys.platform == "darwin":
        candidates.append((["pbcopy"], ["pbpaste"], None))
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append((["wl-copy"], ["wl-paste", "--no-newline"],
                           ["wl-copy", "--clear"]))
    if os.environ.get("DISPLAY"):
        candidates.append((["xclip", "-selection", "clipboard"],
                           ["xclip", "-selection", "clipboard", "-o"], None))
        candidates.append((["xsel", "--clipboard", "--input"],
                           ["xsel", "--clipboard", "--output"],
                           ["xsel", "--clipboard", "--delete"]))
    if sys.platform != "darwin":
        candidates.append((["pbcopy"], ["pbpaste"], None))
    for copy_cmd, paste_cmd, clear_cmd in candidates:
        if shutil.which(copy_cmd[0]) and shutil.which(paste_cmd[0]):
            return copy_cmd, paste_cmd, clear_cmd
    raise ClipboardError("no clipboard mechanism is available")


def clipboard_copy(text: str) -> None:
    copy_cmd, _, _ = _clipboard_commands()
    try:
        proc = subprocess.run(copy_cmd, input=text.encode("utf-8"),
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(str(exc)) from exc
    if proc.returncode != 0:
        raise ClipboardError(f"{copy_cmd[0]} exited with {proc.returncode}")


def clipboard_paste() -> str:
    _, paste_cmd, _ = _clipboard_commands()
    try:
        proc = subprocess.run(paste_cmd, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(str(exc)) from exc
    return proc.stdout.decode("utf-8", "replace")


def clipboard_clear_if_unchanged(expected: str) -> bool:
    """Clear the clipboard if it still holds `expected`. True if cleared."""
    current = clipboard_paste()
    if current not in (expected, expected + "\n"):
        return False
    _, _, clear_cmd = _clipboard_commands()
    if clear_cmd:
        try:
            subprocess.run(clear_cmd, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5)
            return True
        except (OSError, subprocess.SubprocessError):
            pass
    clipboard_copy("")
    return True


def _status(text: str, final: bool = False) -> None:
    """Rewrite the current status line on a terminal, else print lines."""
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\r\033[K" + text + ("\n" if final else ""))
    else:
        sys.stdout.write(text + "\n")
    sys.stdout.flush()


def wait_interruptible(seconds: float, tick=None) -> bool:
    """Sleep `seconds`, calling tick(remaining) each second.

    Returns False if interrupted by Ctrl-C, True otherwise."""
    try:
        remaining = int(seconds)
        while remaining > 0:
            if tick:
                tick(remaining)
            time.sleep(1)
            remaining -= 1
        return True
    except KeyboardInterrupt:
        return False


COPY_FIELDS = {
    "l": ("login", "Login"),
    "p": ("password", "Password"),
    "u": ("url", "URL"),
}


def copy_action(item: dict, key: str, ttl=None) -> None:
    if ttl is None:
        ttl = SETTINGS["clipboard_ttl"]
    field, label = COPY_FIELDS[key]
    value = item.get(field) or ""
    if not value:
        print(f"Nothing to copy: the {label.lower()} is empty.")
        return
    try:
        clipboard_copy(value)
    except ClipboardError as exc:
        print(f"Error: clipboard not available ({exc}).")
        return
    print(f"{label} copied to the clipboard.")
    completed = wait_interruptible(
        ttl, lambda r: _status(f"Clipboard will be cleared in {r}s "
                               "(Ctrl-C to clear now)"))
    if not completed:
        _status("", final=False)
    try:
        cleared = clipboard_clear_if_unchanged(value)
    except ClipboardError as exc:
        _status(f"Error: could not clear the clipboard ({exc}).", final=True)
        return
    if cleared:
        _status("Clipboard cleared.", final=True)
    else:
        _status("Clipboard changed elsewhere: left untouched.", final=True)


def mask_for(password: str) -> str:
    mask = PASSWORD_MASK
    if len(password) == len(mask):
        mask += "**"
    return mask


def show_password(item: dict, delay=None) -> None:
    if delay is None:
        delay = SETTINGS["password_delay"]
    password = item.get("password") or ""
    if not password:
        print("There is no password to display.")
        return
    tty = sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb"
    if tty:
        sys.stdout.write(f"Password: {password}")
        sys.stdout.flush()
    else:
        print(f"Password: {password}")
    wait_interruptible(delay)
    if tty:
        sys.stdout.write(f"\r\033[KPassword: {mask_for(password)}\n")
        sys.stdout.flush()
    else:
        print(f"Password: {mask_for(password)}")


# ---------------------------------------------------------------- suggestions

_last_suggestion = None


def generate_password(length: int = SUGGESTION_LENGTH) -> str:
    global _last_suggestion
    while True:
        pw = "".join(secrets.choice(SUGGESTION_ALPHABET) for _ in range(length))
        if pw != _last_suggestion:
            _last_suggestion = pw
            return pw


def read_password_with_suggestion(prompt: str) -> str:
    if not interactive():
        print()  # piped input is not echoed: start on a fresh line
    print(f"Suggested password: {generate_password()}")
    return read_secret(prompt)


# ---------------------------------------------------------------- flows


def run_setup() -> None:
    while True:
        banner()
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LEN} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LEN:
            print(f"Error: the master key must be at least {MIN_KEY_LEN} characters long.")
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break

    salt = secrets.token_bytes(16)
    config = write_config(salt)
    Vault.create(keys_from_config(config, key))
    print("Vault created successfully.")
    print(f"Your config salt is: {config['salt']}")
    print("Please write it down and keep it somewhere safe.")


def unlock(config: dict) -> Vault:
    set_idle_guard(False)
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_secret("Enter master key: ")
        try:
            return Vault.open(keys_from_config(config, key))
        except (CryptoError, ValueError):
            remaining = MAX_ATTEMPTS - attempt
            if remaining:
                print(f"Error: invalid master key ({remaining} attempt(s) left).")
    print("Too many failed attempts: the vault is locked. "
          "Restart the program and enter the correct master key.")
    raise SystemExit(1)


def add_flow(vault: Vault) -> None:
    print("Add a new secret")
    category = None
    if vault.categories:
        print(render_categories(vault))
        cat = vault.find_category(read_line("Category ID (blank to skip): "))
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_completed("Login: ", [i["login"] for i in vault.items])
    password = read_password_with_suggestion("Password: ")
    notes = read_notes()
    item = vault.add(name, url, login, password, notes, category)
    print(f"Secret '{item['name']}' saved with ID {item['id']}.")


EDIT_FIELDS = {
    "n": ("name", "Name"),
    "u": ("url", "URL"),
    "l": ("login", "Login"),
}


def edit_category(vault: Vault, item: dict):
    """True if changed, False if unchanged, None to stay in the edit menu."""
    current = vault.category_name(item.get("category"))
    print(f"Current category: {current or 'Empty!'}")
    if not vault.categories:
        print("Empty!")
        return None
    print(render_categories(vault))
    cat = vault.find_category(read_line("New category ID: "))
    if cat is None:
        print("Unknown category ID: nothing changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    print(f"Category set to '{cat['name']}'.")
    return True


def edit_flow(vault: Vault, item: dict) -> None:
    while True:
        choice = read_line(
            "\nEdit: [c] category  [n] name  [u] URL  [l] login  "
            "[p] password  [o] notes  [b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "c":
            if edit_category(vault, item) is None:
                continue
            return
        if choice in EDIT_FIELDS:
            key, label = EDIT_FIELDS[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            print(f"{label} updated.")
            return
        if choice == "p":
            item["password"] = read_password_with_suggestion("New password: ")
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
        print("Please choose one of c, n, u, l, p, o or b.")


def item_view_prompt(item: dict) -> str:
    parts = []
    copy = [label for key, label in (("l", "(l)ogin"), ("p", "(p)assword"),
                                     ("u", "(u)rl"))
            if item.get(COPY_FIELDS[key][0])]
    if copy:
        parts.append("Copy: " + " ".join(copy))
    if item.get("password"):
        parts.append("[o] show password")
    parts.append("[e] edit  [d] delete  [s] new search  [b] back to menu")
    return "\n" + "  |  ".join(parts) + ": "


def item_view(vault: Vault, item: dict) -> str:
    """Show one secret. Returns 'search' or 'menu'."""
    while True:
        clear_screen()
        print(render_table([item], vault))
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        while True:
            choice = read_line(item_view_prompt(item)).strip().lower()
            if choice == "s":
                return "search"
            if choice == "b":
                return "menu"
            if choice == "e":
                edit_flow(vault, item)
                break
            if choice == "d":
                if confirm(f"Delete secret '{item['name']}'?"):
                    vault.delete(item)
                    print(f"Secret '{item['name']}' deleted.")
                    return "menu"
                print("Deletion cancelled.")
                continue
            if choice in COPY_FIELDS:
                copy_action(item, choice)
                continue
            if choice == "o":
                show_password(item)
                continue
            print("Please enter one of the listed actions.")


def select_category(vault: Vault):
    print(render_categories(vault))
    cat = vault.find_category(read_line("Category ID: "))
    if cat is None:
        print("Unknown category ID.")
    return cat


def categories_flow(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print("Categories")
        print(render_categories(vault))
        choice = read_line(
            "[a] add category  [r] rename category  [d] delete category  "
            "[b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name is empty.")
                continue
            cat = vault.add_category(name)
            print(f"Category '{cat['name']}' added with ID {cat['id']}.")
        elif choice == "r":
            cat = select_category(vault)
            if cat is None:
                continue
            new = read_line("New category name: ").strip()
            if not new:
                print("The category name is empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat, new)
            print(f"Category '{old}' renamed to '{new}'.")
        elif choice == "d":
            cat = select_category(vault)
            if cat is None:
                continue
            if vault.category_in_use(cat):
                print(f"Category '{cat['name']}' is assigned to at least one "
                      "secret and cannot be deleted.")
                continue
            if confirm(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat)
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Deletion cancelled.")
        else:
            print("Please enter 'a', 'r', 'd' or 'b'.")


def search_flow(vault: Vault) -> None:
    """Run the search prompt loop; returns when control goes back to the menu."""
    while True:
        query = read_completed(
            "Enter search query ([s] new search, [a] add, [b] back, [q] quit): ",
            [i["name"] for i in vault.items],
        )
        shortcut = query.strip().lower()
        if shortcut == "q":
            raise QuitProgram
        if shortcut == "b":
            return
        if shortcut == "s":
            continue
        if shortcut == "a":
            add_flow(vault)
            return
        if query.strip() == "":
            print("The search query is empty.")
            return

        results = vault.search(query)
        if not results:
            print(f"No results found for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results, vault))
            choice = read_line("Choose a result by ID: ").strip()
            ids = {str(i["id"]): i for i in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "search":
            continue
        return


IDLE_LOCK_MESSAGE = "The vault was locked after a period of inactivity."
MANUAL_LOCK_MESSAGE = "The vault is now locked."


def main_menu(vault: Vault, config=None) -> None:
    while True:
        if config is not None:
            set_idle_guard(True)
        try:
            main_menu_step(vault, config)
            continue
        except VaultLocked:
            print()
            print(IDLE_LOCK_MESSAGE)
        except ManualLock:
            print(MANUAL_LOCK_MESSAGE)
        finally:
            set_idle_guard(False)
        vault = unlock(config)


class ManualLock(Exception):
    """The user asked to lock the vault from the main menu."""


def main_menu_step(vault: Vault, config=None) -> None:
    clear_screen()
    compact_banner()
    print(f"{len(vault.items)} saved in the vault")
    print("[s] search  [all] show all  [a] add  [cat] categories  "
          "[l] lock  [q] quit")
    shown = time.monotonic()
    choice = read_line("> ").strip().lower()
    lock_after = SETTINGS["auto_lock"]
    if (config is not None and not HAVE_ALARM and lock_after > 0
            and time.monotonic() - shown > lock_after):
        # Fallback for platforms without timer signals: lock on next input.
        raise VaultLocked
    if choice == "q":
        raise QuitProgram
    if choice == "l" and config is not None:
        raise ManualLock
    if choice == "s":
        search_flow(vault)
    elif choice == "all":
        print(render_table(vault.sorted_items(), vault))
        search_flow(vault)
    elif choice == "a":
        add_flow(vault)
    elif choice == "cat":
        categories_flow(vault)


SUPPORTED_FORMATS = ("json",)
PREVIEW_COLUMNS = ("Name", "URL", "Login", "Category")
TTL_FLAGS = (
    ("clipboard_ttl", "Clipboard auto-clear set to {} seconds."),
    ("password_delay", "Password hide delay set to {} seconds."),
    ("auto_lock", "Auto-lock set to {} seconds."),
)


def parse_args(argv):
    import argparse
    parser = argparse.ArgumentParser(prog="pwd_manager.py",
                                     description=APP_NAME)
    parser.add_argument("-t", dest="clipboard_ttl", type=int, metavar="N",
                        help=f"clipboard auto-clear seconds "
                             f"(default {CLIPBOARD_TTL})")
    parser.add_argument("-p", dest="password_delay", type=int, metavar="N",
                        help=f"password hide delay seconds "
                             f"(default {SHOW_PASSWORD_DELAY})")
    parser.add_argument("-a", dest="auto_lock", type=int, metavar="N",
                        help=f"auto-lock seconds (default {AUTO_LOCK})")
    parser.add_argument("-v", dest="vault_path", metavar="PATH",
                        help="custom vault payload path")
    parser.add_argument("-c", dest="config_path", metavar="PATH",
                        help="custom metadata (config) path")
    parser.add_argument("-i", dest="import_file", metavar="FILE",
                        help="import secrets from FILE and exit")
    parser.add_argument("-x", dest="export_file", metavar="FILE",
                        help="export secrets to FILE and exit")
    parser.add_argument("-f", dest="format", default="json", metavar="FORMAT",
                        help="import/export file format (only 'json')")
    parser.add_argument("-e", dest="erase", action="store_true",
                        help="erase the vault and config files, then exit")
    parser.add_argument("-k", dest="change_key", action="store_true",
                        help="explain how to change the master key, then exit")
    return parser.parse_args(argv)


CHANGE_KEY_GUIDANCE = """\
The master key cannot be changed in place. To use a new key, follow these steps.
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired master key (e.g. at new paths)
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG
     (or erase the current vault with -e, then start the program again)
  3. Import that JSON into the new vault:
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG -i backup.json
  Then delete backup.json: it contains your secrets in plain text.
Nothing was changed."""


def change_key_advice() -> int:
    print(CHANGE_KEY_GUIDANCE)
    return 0


def erase_flow() -> int:
    targets = [payload_path(), config_path()]
    print("Erase mode: this permanently deletes the vault files:")
    for path in targets:
        print(f"  {path}")
    if not confirm("Delete the vault and config files?"):
        print("Erase cancelled: nothing was deleted.")
        return 0
    status = 0
    for path in targets:
        try:
            path.unlink()
            print(f"Deleted {path}.")
        except FileNotFoundError:
            print(f"Not found (nothing to delete): {path}.")
        except OSError as exc:
            print(f"Error: cannot delete {path}: {exc}")
            status = 1
    if status == 0:
        print("The vault has been erased.")
    return status


def apply_ttl_flags(args, config: dict) -> None:
    changed = False
    stored = config.get("settings")
    if not isinstance(stored, dict):
        stored = {}
    for key, message in TTL_FLAGS:
        value = getattr(args, key)
        if value is None:
            continue
        SETTINGS[key] = value
        stored[key] = value
        changed = True
        print(message.format(value))
    if changed:
        config["settings"] = stored
        save_config(config)


def export_flow(vault: Vault, path: str) -> int:
    target = Path(os.path.expanduser(path))
    data = json.dumps(vault.export_records(), indent=2, ensure_ascii=False)
    try:
        if target.parent and not target.parent.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(data + "\n")
    except OSError as exc:
        print(f"Error: cannot write export file {path}: {exc}")
        return 1
    print(f"{len(vault.items)} items have been exported to {path}.")
    return 0


def load_import_file(path: str):
    """Return the list of records, or None after printing an error."""
    try:
        with open(os.path.expanduser(path), "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Error: cannot open import file {path}: {exc}")
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        print(f"Error: the import file {path} is not valid JSON: {exc}")
        return None
    if not isinstance(data, list):
        print(f"Error: the import file {path} must contain a JSON array.")
        return None
    for index, element in enumerate(data):
        if not isinstance(element, dict):
            print(f"Error: element {index + 1} of {path} is not a JSON "
                  "object: nothing was imported.")
            return None
    return data


def import_flow(vault: Vault, path: str) -> int:
    records = load_import_file(path)
    if records is None:
        return 1
    rows = [[_text(r.get("name")), _text(r.get("url")), _text(r.get("login")),
             _text(r.get("category"))] for r in records]
    print(f"{len(records)} item(s) found in {path}:")
    print(_format_table(PREVIEW_COLUMNS, rows) if rows else "Empty!")
    if not confirm("Import these items?"):
        print("Import cancelled: nothing was changed.")
        return 0
    count = vault.import_records(records)
    print(f"{count} items have been imported.")
    return 0


def ensure_parent_dirs() -> None:
    for path in (payload_path(), config_path()):
        path.parent.mkdir(parents=True, exist_ok=True)


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and args.format.lower() not in SUPPORTED_FORMATS:
        print(f"Error: unsupported file format '{args.format}'. "
              f"Supported formats: {', '.join(SUPPORTED_FORMATS)}.")
        return 2
    if args.change_key:
        return change_key_advice()
    set_custom_paths(args.vault_path, args.config_path)
    try:
        if args.erase:
            return erase_flow()
        if payload_path().exists() and not config_path().exists():
            print(
                f"Error: vault file found at {payload_path()} but the config "
                f"file {config_path()} is missing. The config file is "
                "required to unlock the vault: please restore it from your "
                "backup.",
                file=sys.stderr,
            )
            return 2
        ensure_parent_dirs()
        if not payload_path().exists():
            run_setup()
        try:
            config = read_config()
        except (OSError, ValueError, KeyError) as exc:
            print(f"Error: cannot read config file {config_path()}: {exc}",
                  file=sys.stderr)
            return 2
        load_settings(config)
        apply_ttl_flags(args, config)
        if args.import_file is not None:
            print("Warning: importing adds secrets to your vault. "
                  "Please back up your vault files before continuing.")
            vault = unlock(config)
            return import_flow(vault, args.import_file)
        if args.export_file is not None:
            vault = unlock(config)
            return export_flow(vault, args.export_file)
        vault = unlock(config)
        main_menu(vault, config)
    except QuitProgram:
        print("Goodbye!")
        return 0
    except (EOFError, KeyboardInterrupt):
        print()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
