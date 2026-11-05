#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Uses only the Python standard library:
  * key derivation: PBKDF2-HMAC-SHA256 with a per-vault random salt
  * encryption: SHA-256 counter-mode keystream with a random nonce
  * integrity / key check: HMAC-SHA256 (encrypt-then-MAC)
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import shutil

try:
    import select
except ImportError:  # pragma: no cover
    select = None
import string
import subprocess
import sys
import time
from pathlib import Path

VERSION = 1
FORMAT = "vault-pbkdf2-sha256-ctr-hmac"
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
CLIPBOARD_TTL = 15      # seconds before a copied value is cleared
HIDE_DELAY = 5          # seconds a revealed password stays visible
AUTO_LOCK = 900         # idle seconds in the menu before the vault locks
SUPPORTED_FORMATS = ("json",)
EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")
PREVIEW_HEADERS = ["Name", "URL", "Login", "Category"]
SUGGEST_LENGTH = 20
SUGGEST_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*-_=+?"
HEADERS = ["Item", "Category", "Name", "URL", "Login"]
CAT_HEADERS = ["ID", "Category"]


class Quit(Exception):
    """Raised to leave the program cleanly (user quit or end of input)."""


# ------------------------------------------------------------------ paths

def vault_dir() -> Path:
    return Path.home() / ".vault"


_custom_config = None
_custom_payload = None


def set_paths(payload=None, config=None):
    """Override the vault payload and/or metadata paths for this run."""
    global _custom_config, _custom_payload
    _custom_payload = Path(payload).expanduser().absolute() if payload else None
    _custom_config = Path(config).expanduser().absolute() if config else None


def config_path() -> Path:
    return _custom_config or vault_dir() / "config.json"


def payload_path() -> Path:
    return _custom_payload or vault_dir() / "vault.dat"


# ------------------------------------------------------------------ crypto

def derive_keys(master: str, salt: bytes):
    material = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray()
    counter = 0
    for i in range(0, len(data), 32):
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        chunk = data[i:i + 32]
        out.extend(b ^ k for b, k in zip(chunk, block))
        counter += 1
    return bytes(out)


def encrypt(keys, plaintext: bytes) -> bytes:
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    ct = _keystream_xor(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return nonce + tag + ct


def decrypt(keys, blob: bytes):
    """Return plaintext, or None when the key is wrong / data tampered."""
    enc_key, mac_key = keys
    if len(blob) < 48:
        return None
    nonce, tag, ct = blob[:16], blob[16:48], blob[48:]
    expected = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return None
    return _keystream_xor(enc_key, nonce, ct)


# ------------------------------------------------------------------ storage

class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data  # {"next_id", "items", "next_cat_id", "categories"}
        data.setdefault("next_id", 1)
        data.setdefault("items", [])
        data.setdefault("next_cat_id", 1)
        data.setdefault("categories", [])
        for item in data["items"]:
            item.setdefault("category", None)

    @property
    def items(self):
        return sorted(self.data["items"], key=lambda i: i["id"])

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        blob = base64.b64encode(encrypt(self.keys, raw))
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.data["items"].append({
            "id": item_id, "name": name, "url": url, "login": login,
            "password": password, "notes": notes, "category": category,
        })
        self.save()
        return item_id

    def delete(self, item_id):
        self.data["items"] = [i for i in self.data["items"] if i["id"] != item_id]
        self.save()

    # categories
    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.data["categories"]:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data["next_cat_id"]
        self.data["next_cat_id"] = cat_id + 1
        self.data["categories"].append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def rename_category(self, cat_id, name):
        self.get_category(cat_id)["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(i.get("category") == cat_id for i in self.data["items"])

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cat_id]
        self.save()

    def import_records(self, records):
        """Add validated records in one save; returns the number imported."""
        by_name = {c["name"]: c["id"] for c in self.categories}
        for rec in records:
            cat_name = rec["category"]
            cat_id = None
            if cat_name:
                cat_id = by_name.get(cat_name)
                if cat_id is None:
                    cat_id = self.data["next_cat_id"]
                    self.data["next_cat_id"] = cat_id + 1
                    self.data["categories"].append({"id": cat_id, "name": cat_name})
                    by_name[cat_name] = cat_id
            item_id = self.data["next_id"]
            self.data["next_id"] = item_id + 1
            self.data["items"].append({
                "id": item_id, "name": rec["name"], "url": rec["url"],
                "login": rec["login"], "password": rec["password"],
                "notes": rec["notes"], "category": cat_id,
            })
        self.save()
        return len(records)

    def export_records(self):
        return [{"name": i["name"], "url": i["url"], "login": i["login"],
                 "password": i["password"], "notes": i.get("notes") or "",
                 "category": self.category_name(i.get("category"))}
                for i in self.items]

    def get(self, item_id):
        for item in self.data["items"]:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query):
        return [i for i in self.items
                if query in i["name"] or query in i["url"] or query in i["login"]]


def read_config():
    return json.loads(config_path().read_text(encoding="utf-8"))


def write_config(data):
    path = config_path()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_config():
    return bytes.fromhex(read_config()["salt"])


def try_unlock(master: str, salt: bytes):
    keys = derive_keys(master, salt)
    try:
        blob = base64.b64decode(payload_path().read_bytes())
    except (OSError, ValueError):
        return None
    raw = decrypt(keys, blob)
    if raw is None:
        return None
    return Vault(keys, json.loads(raw.decode("utf-8")))


# ------------------------------------------------------------------ I/O

class Locked(Exception):
    """Raised when the inactivity timeout expires while the vault is unlocked."""


_deadline = None     # monotonic time at which the vault auto-locks (None: off)
_in_buf = b""        # bytes read from stdin but not consumed yet
_in_eof = False


def arm_auto_lock():
    """(Re)start the inactivity timer; called on every successful interaction."""
    global _deadline
    _deadline = time.monotonic() + AUTO_LOCK if AUTO_LOCK > 0 else None


def disarm_auto_lock():
    global _deadline
    _deadline = None


def touch():
    """Record user activity: reset the timer if it is running."""
    if _deadline is not None:
        arm_auto_lock()


def _stdin_fd():
    try:
        return sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return None


def _can_select():
    return select is not None and not sys.platform.startswith("win")


def _wait_readable(fd):
    """Wait until ``fd`` has input; raise Locked if the auto-lock deadline passes."""
    if _deadline is None:
        return
    remaining = _deadline - time.monotonic()
    if remaining <= 0:
        raise Locked()
    if not _can_select():
        return
    sys.stdout.flush()
    try:
        ready, _, _ = select.select([fd], [], [], remaining)
    except (OSError, ValueError):
        return
    if not ready:
        raise Locked()


def _raw_readline():
    """Return one line (without EOL) or None at end of input."""
    global _in_buf, _in_eof
    fd = _stdin_fd()
    if fd is None:  # stdin replaced by an in-memory stream
        line = sys.stdin.readline()
        return line.rstrip("\r\n") if line else None
    while b"\n" not in _in_buf and not _in_eof:
        try:
            _wait_readable(fd)
        except Locked:
            _in_buf = b""  # drop a half-typed line
            raise
        chunk = os.read(fd, 4096)
        if not chunk:
            _in_eof = True
        _in_buf += chunk
    if not _in_buf:
        return None
    if b"\n" in _in_buf:
        raw, _in_buf = _in_buf.split(b"\n", 1)
    else:
        raw, _in_buf = _in_buf, b""
    return raw.decode("utf-8", errors="replace").rstrip("\r")


def _wait_tty_input():
    """Before handing a tty prompt to input()/getpass, honour the auto-lock."""
    fd = _stdin_fd()
    if fd is not None and not _in_buf:
        _wait_readable(fd)


def read_line(prompt: str = "") -> str:
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _raw_readline()
    if line is None:
        print()
        raise Quit()
    touch()
    return line


# --- tab completion (readline, only when attached to a terminal)

try:
    import readline as _readline
except ImportError:  # pragma: no cover - platform without readline
    _readline = None

_readline_ready = False


def _setup_readline():
    global _readline_ready
    if _readline_ready or _readline is None:
        return _readline is not None
    # The whole line is the completion word: names may contain spaces,
    # '@', '#', '?' and other characters readline treats as delimiters.
    _readline.set_completer_delims("")
    if "libedit" in (_readline.__doc__ or ""):
        _readline.parse_and_bind("bind ^I rl_complete")
    else:
        _readline.parse_and_bind("tab: complete")
    _readline_ready = True
    return True


def make_completer(options, rl):
    """Build a readline completer over ``options``.

    Matches against the whole line typed so far and returns only the part
    readline replaces (from begidx), so it works whatever characters
    readline/libedit consider as word delimiters (spaces, '@', '#', '?'...).
    """
    def completer(text, state):
        try:
            buffer = rl.get_line_buffer()
            begidx, endidx = rl.get_begidx(), rl.get_endidx()
        except Exception:  # pragma: no cover - defensive
            buffer, begidx, endidx = text, 0, len(text)
        typed = buffer[:endidx]
        matches = [c[begidx:] for c in options if c.startswith(typed)]
        return matches[state] if state < len(matches) else None
    return completer


def read_completed(prompt: str, candidates) -> str:
    """Read a line offering tab-completion over ``candidates`` (on a tty)."""
    if _in_buf or not (sys.stdin.isatty() and sys.stdout.isatty() and _setup_readline()):
        return read_line(prompt)
    options = sorted({c for c in candidates if c})

    completer = make_completer(options, _readline)

    sys.stdout.write(prompt)
    sys.stdout.flush()
    _wait_tty_input()
    previous = _readline.get_completer()
    _readline.set_completer(completer)
    try:
        line = input()
    except EOFError:
        print()
        raise Quit()
    finally:
        _readline.set_completer(previous)
        # keep the vault content out of the readline history
        n = _readline.get_current_history_length()
        if n:
            try:
                _readline.remove_history_item(n - 1)
            except (ValueError, OSError):
                pass
    # Some readline implementations append a space after a unique completion.
    if line not in options and line.rstrip() in options:
        line = line.rstrip()
    touch()
    return line


def read_secret(prompt: str) -> str:
    if sys.stdin.isatty() and not _in_buf:
        sys.stdout.flush()
        _wait_tty_input()
        try:
            secret = getpass.getpass(prompt)
        except EOFError:
            raise Quit()
        touch()
        return secret
    return read_line(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner():
    print("=" * 44)
    print("          Vault Password Manager")
    print("=" * 44)


def compact_banner():
    print("--- Vault Password Manager ---")


def _print_rows(headers, rows):
    if not rows:
        print("Empty!")
        return
    widths = [max(len(h), *(len(r[c]) for r in rows)) for c, h in enumerate(headers)]

    def fmt(cells):
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(headers))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))


def print_table(vault, items):
    rows = [[str(i["id"]), vault.category_name(i.get("category")),
             i["name"], i["url"], i["login"]] for i in items]
    _print_rows(HEADERS, rows)


def print_categories(vault):
    _print_rows(CAT_HEADERS, [[str(c["id"]), c["name"]] for c in vault.categories])


def confirm(question: str) -> bool:
    """Yes/no prompt, default No; re-prompts on anything else."""
    while True:
        answer = read_line(f"{question} [y / n]: ").strip().lower()
        if answer in ("", "n"):
            return False
        if answer == "y":
            return True


def choose_category(vault, prompt):
    """Show the category table, ask for an ID; return the category or None."""
    print_categories(vault)
    answer = read_line(prompt).strip()
    if not answer.isdigit():
        return None
    return vault.get_category(int(answer))


def suggest_password(length: int = SUGGEST_LENGTH) -> str:
    """Random password with at least one lowercase, uppercase, digit and symbol."""
    while True:
        pw = "".join(secrets.choice(SUGGEST_ALPHABET) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw)
                and any(not c.isalnum() for c in pw)):
            return pw


_last_suggestion = None


def read_password(prompt: str) -> str:
    """Show a fresh generated suggestion, then read the real password."""
    global _last_suggestion
    suggestion = suggest_password()
    while suggestion == _last_suggestion:
        suggestion = suggest_password()
    _last_suggestion = suggestion
    print(f"Suggested password: {suggestion}")
    return read_secret(prompt)


# ------------------------------------------------------------------ clipboard

class ClipboardError(Exception):
    pass


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd, clear_cmd or None) for this system."""
    candidates = []
    if sys.platform == "darwin":
        candidates.append((["pbcopy"], ["pbpaste"], None))
    if sys.platform.startswith("win") or sys.platform == "cygwin":
        candidates.append((["clip"],
                           ["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
                           None))
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append((["wl-copy"], ["wl-paste", "--no-newline"], ["wl-copy", "--clear"]))
    if os.environ.get("DISPLAY"):
        candidates.append((["xclip", "-selection", "clipboard", "-in"],
                           ["xclip", "-selection", "clipboard", "-out"], None))
        candidates.append((["xsel", "--clipboard", "--input"],
                           ["xsel", "--clipboard", "--output"],
                           ["xsel", "--clipboard", "--clear"]))
    for copy_cmd, paste_cmd, clear_cmd in candidates:
        if shutil.which(copy_cmd[0]) and shutil.which(paste_cmd[0]):
            return copy_cmd, paste_cmd, clear_cmd
    return None


def _run_clip(cmd, data=None):
    try:
        proc = subprocess.run(cmd, input=(data or "").encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(str(exc))
    if proc.returncode != 0:
        raise ClipboardError(f"{cmd[0]} exited with status {proc.returncode}")
    return proc.stdout.decode("utf-8", errors="replace")


class Clipboard:
    def __init__(self):
        cmds = _clipboard_commands()
        if cmds is None:
            raise ClipboardError("no clipboard mechanism is available")
        self.copy_cmd, self.paste_cmd, self.clear_cmd = cmds

    def copy(self, text):
        _run_clip(self.copy_cmd, text)

    def paste(self):
        return _run_clip(self.paste_cmd)

    def clear_if_unchanged(self, value):
        """Clear the clipboard unless another application replaced ``value``."""
        try:
            current = self.paste()
        except ClipboardError:
            return False
        if current not in (value, value + "\n"):
            return False
        if self.clear_cmd:
            _run_clip(self.clear_cmd)
        else:
            _run_clip(self.copy_cmd, "")
        return True


def copy_with_ttl(value, label, ttl=None):
    if ttl is None:
        ttl = CLIPBOARD_TTL
    try:
        clip = Clipboard()
        clip.copy(value)
    except ClipboardError as exc:
        print(f"Error: could not copy to the clipboard ({exc}).")
        return
    print(f"{label} copied to the clipboard.")
    tty = sys.stdout.isatty()
    interrupted = False
    try:
        if tty:
            for remaining in range(ttl, 0, -1):
                sys.stdout.write(f"\rClipboard will be cleared in {remaining:2d}s "
                                 "(Ctrl-C to clear now) ")
                sys.stdout.flush()
                time.sleep(1)
            sys.stdout.write("\r\033[K")
        else:
            print(f"Clipboard will be cleared in {ttl} seconds (Ctrl-C to clear now).")
            end = time.monotonic() + ttl
            while (left := end - time.monotonic()) > 0:
                time.sleep(min(left, 0.5))
    except KeyboardInterrupt:
        interrupted = True
        if tty:
            sys.stdout.write("\r\033[K")
    try:
        cleared = clip.clear_if_unchanged(value)
    except (ClipboardError, KeyboardInterrupt):
        cleared = False
    if cleared:
        print("Clipboard cleared." if not interrupted else "Clipboard cleared (interrupted).")
    else:
        print("Clipboard was changed by another application: left untouched.")
    touch()


def reveal_password(password, delay=None):
    if delay is None:
        delay = HIDE_DELAY
    label = "Password: "
    tty = sys.stdout.isatty()
    sys.stdout.write(label + password + ("" if tty else "\n"))
    sys.stdout.flush()
    try:
        time.sleep(max(0, delay))
    except KeyboardInterrupt:
        pass
    # Fixed-length-independent mask: never the real length.
    lengths = [n for n in range(10, 21) if n != len(password)]
    mask = "*" * secrets.choice(lengths)
    if tty:
        sys.stdout.write("\r\033[K" + label + mask + "\n")
    else:
        sys.stdout.write(label + mask + " (hidden)\n")
    sys.stdout.flush()
    touch()


def read_notes():
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = read_line("> ")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


# ------------------------------------------------------------------ flows

def setup():
    while True:
        banner()
        print("Welcome! No vault was found, let's create one.")
        master = read_secret("Choose a master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(master) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if master != confirm:
            print("Error: the master keys do not match.")
            continue
        break

    salt = secrets.token_bytes(16)
    config = {"version": VERSION, "format": FORMAT,
              "kdf_iterations": KDF_ITERATIONS, "salt": salt.hex()}
    config_path().write_text(json.dumps(config, indent=2), encoding="utf-8")
    vault = Vault(derive_keys(master, salt), {"next_id": 1, "items": []})
    vault.save()
    print("Your vault has been created.")
    print(f"Your salt is: {salt.hex()}")
    print("Please write it down and keep it somewhere safe.")


def unlock(salt: bytes) -> Vault:
    disarm_auto_lock()
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_secret("Enter your master key: ")
        vault = try_unlock(master, salt)
        if vault is not None:
            return vault
        print("Error: invalid master key.")
    print("Too many failed attempts: the vault is locked. "
          "Restart the program and enter the correct master key.")
    raise Quit()


def add_secret(vault: Vault):
    print("Add a new secret")
    category = None
    name = None
    if vault.categories:
        print_categories(vault)
        answer = read_line("Category ID (leave empty for none): ").strip()
        if answer.isdigit():
            cat = vault.get_category(int(answer))
            category = cat["id"] if cat else None
        elif answer:
            # Not an ID at all: the user skipped the category and typed the name.
            name = answer
    if name is None:
        name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_completed("Login: ", (i["login"] for i in vault.items))
    password = read_password("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    print(f"Secret saved (ID {item_id}).")


EDIT_PROMPT = ("Edit: [c] category  [n] name  [u] url  [l] login  "
               "[p] password  [o] notes  [b] back: ")
TEXT_FIELDS = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}


def edit_item(vault: Vault, item):
    """Run the edit menu; return a confirmation message, or None if nothing changed."""
    while True:
        choice = read_line(EDIT_PROMPT).strip().lower()
        if choice == "b":
            return None
        if choice == "c":
            current = vault.category_name(item.get("category"))
            print(f"Current category: {current or 'Empty!'}")
            if not vault.categories:
                print_categories(vault)
                continue
            cat = choose_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID: nothing changed.")
                continue
            item["category"] = cat["id"]
            vault.save()
            return f"Category updated: {current or 'none'} -> {cat['name']}."
        if choice in TEXT_FIELDS:
            key, label = TEXT_FIELDS[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            return f"{label} updated."
        if choice == "p":
            print("Current password: ********")
            item["password"] = read_password("New password: ")
            vault.save()
            return "Password updated."
        if choice == "o":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            return "Notes updated."


def show_item(vault: Vault, item):
    clear_screen()
    print_table(vault, [item])
    if item.get("notes"):
        print()
        print("Notes:")
        print(item["notes"])
    print()


COPY_FIELDS = {"l": ("login", "Login", "(l)ogin"),
               "p": ("password", "Password", "(p)assword"),
               "u": ("url", "URL", "(u)rl")}


def item_view_prompt(item):
    offered = [tag for key, (field, _, tag) in COPY_FIELDS.items() if item.get(field)]
    head = ""
    if offered:
        head = "Copy: " + "  ".join(offered)
        if item.get("password"):
            head += "  |  (o) show password"
        head += "\n"
    return head + "[s] new search  [e] edit  [d] delete  [b] back to menu: "


def item_view(vault: Vault, item):
    """Return the next action: 'search' or 'menu'."""
    show_item(vault, item)
    while True:
        choice = read_line(item_view_prompt(item)).strip().lower()
        if choice in COPY_FIELDS:
            field, label, _ = COPY_FIELDS[choice]
            value = item.get(field) or ""
            if not value:
                print(f"Nothing to copy: the {label} is empty.")
            else:
                copy_with_ttl(value, label)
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
            message = edit_item(vault, item)
            if message:
                # Re-render the updated item, then confirm the change.
                show_item(vault, item)
                print(message)
            continue
        if choice == "d":
            if confirm(f"Delete secret '{item['name']}'?"):
                vault.delete(item["id"])
                print(f"Secret '{item['name']}' deleted.")
                return "menu"
            continue
        return "menu"


def category_menu(vault: Vault):
    while True:
        clear_screen()
        print("Categories")
        print_categories(vault)
        choice = read_line("[a] add category  [r] rename category  "
                           "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ")
            cat_id = vault.add_category(name)
            print(f"Category '{name}' added (ID {cat_id}).")
        elif choice == "r":
            cat = choose_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            old = cat["name"]
            name = read_line("New category name: ")
            vault.rename_category(cat["id"], name)
            print(f"Category '{old}' renamed to '{name}'.")
        elif choice == "d":
            cat = choose_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print(f"Category '{cat['name']}' is assigned to secrets "
                      "and cannot be deleted.")
                continue
            if confirm(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")


def search(vault: Vault):
    """Run the search prompt loop; returns when control goes back to the menu."""
    while True:
        query = read_completed("Enter a search query ([s]earch, [a]dd, [b]ack, [q]uit): ",
                               (i["name"] for i in vault.items))
        short = query.lower()
        if short == "q":
            raise Quit()
        if short == "b":
            return
        if short == "s":
            continue
        if short == "a":
            add_secret(vault)
            return
        if query.strip() == "":
            print("The search query is empty.")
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
            print_table(vault, results)
            choice = read_line("Choose an item by ID: ").strip()
            by_id = {str(r["id"]): r for r in results}
            selected = by_id.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) != "search":
            return


def lock(salt: bytes, message: str) -> Vault:
    """Lock the vault, then run the normal unlock flow; returns the new Vault."""
    disarm_auto_lock()
    print()
    print(message)
    vault = unlock(salt)
    return vault


def main_menu(vault: Vault, salt: bytes = None):
    if salt is not None:
        arm_auto_lock()
    while True:
        try:
            clear_screen()
            compact_banner()
            print(f"{len(vault.items)} saved in the vault")
            print("[s] search  [all] show all  [a] add  [cat] categories  "
                  "[l] lock  [q] quit")
            choice = read_line("> ").strip().lower()
            if choice == "q":
                raise Quit()
            if choice == "l" and salt is not None:
                vault = lock(salt, "The vault is locked.")
                arm_auto_lock()
            elif choice == "s":
                search(vault)
            elif choice == "all":
                print_table(vault, vault.items)
                search(vault)
            elif choice == "a":
                add_secret(vault)
            elif choice == "cat":
                category_menu(vault)
        except Locked:
            vault = lock(salt, f"The vault was locked after {AUTO_LOCK} "
                               "seconds of inactivity.")
            arm_auto_lock()


# ------------------------------------------------------------------ settings / CLI

SETTINGS = {  # flag dest -> (config key, global name, label)
    "clipboard_ttl": ("clipboard_ttl", "CLIPBOARD_TTL", "Clipboard auto-clear delay"),
    "hide_delay": ("hide_delay", "HIDE_DELAY", "Password hide delay"),
    "auto_lock": ("auto_lock", "AUTO_LOCK", "Auto-lock delay"),
}


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="pwd_manager.py",
                                     description="Vault password manager")
    parser.add_argument("-t", dest="clipboard_ttl", type=int, metavar="N",
                        help=f"clipboard auto-clear seconds (default {CLIPBOARD_TTL})")
    parser.add_argument("-p", dest="hide_delay", type=int, metavar="N",
                        help=f"password hide delay seconds (default {HIDE_DELAY})")
    parser.add_argument("-a", dest="auto_lock", type=int, metavar="N",
                        help=f"auto-lock seconds (default {AUTO_LOCK})")
    parser.add_argument("-v", dest="vault", metavar="PATH", help="vault payload path")
    parser.add_argument("-c", dest="config", metavar="PATH", help="vault metadata path")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-i", dest="import_file", metavar="FILE", help="import secrets")
    group.add_argument("-x", dest="export_file", metavar="FILE", help="export secrets")
    group.add_argument("-e", dest="erase", action="store_true",
                       help="erase the vault and its config file, then exit")
    group.add_argument("-k", dest="change_key", action="store_true",
                       help="explain how to change the master key, then exit")
    parser.add_argument("-f", dest="format", default="json", metavar="FORMAT",
                        help="import/export file format (only: json)")
    return parser.parse_args(argv)


def apply_settings(config, args):
    """Load persisted settings, apply flag overrides; persist when changed."""
    stored = config.get("settings") or {}
    changed = False
    for dest, (key, name, label) in SETTINGS.items():
        value = getattr(args, dest)
        if value is not None:
            stored[key] = value
            changed = True
            print(f"{label} set to {value} seconds.")
        if isinstance(stored.get(key), int):
            globals()[name] = stored[key]
    if changed:
        config["settings"] = stored
        write_config(config)


def do_export(vault, path):
    path = Path(path)
    try:
        if path.parent:
            path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(vault.export_records(), indent=2, ensure_ascii=False),
                        encoding="utf-8")
    except OSError as exc:
        print(f"Error: could not write the export file {path}: {exc}")
        return 1
    print(f"{len(vault.items)} items have been exported to {path}.")
    return 0


def load_import_file(path):
    """Return validated records, or None after printing an error."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Error: could not open the import file {path}: {exc}")
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        print(f"Error: the import file {path} is not valid JSON: {exc}")
        return None
    if not isinstance(data, list):
        print(f"Error: the import file {path} must contain a JSON array.")
        return None
    records = []
    for index, obj in enumerate(data, 1):
        if not isinstance(obj, dict):
            print(f"Error: element {index} of {path} is not a JSON object: "
                  "nothing was imported.")
            return None
        rec = {}
        for field in EXPORT_FIELDS:
            value = obj.get(field)
            rec[field] = "" if value is None else str(value)
        records.append(rec)
    return records


def do_import(vault, path):
    records = load_import_file(path)
    if records is None:
        return 1
    print(f"Items to import from {path}:")
    _print_rows(PREVIEW_HEADERS,
                [[r["name"], r["url"], r["login"], r["category"]] for r in records])
    if not confirm(f"Import these {len(records)} items?"):
        print("Import cancelled: nothing was changed.")
        return 0
    count = vault.import_records(records)
    print(f"{count} items have been imported.")
    return 0


CHANGE_KEY_GUIDANCE = """\
Changing the master key is not done in place. To change it:
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault protected by the desired master key, e.g. at new paths:
       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH
     (or erase the current vault with -e first, then start the program again)
  3. Import the JSON file into the new vault:
       python pwd_manager.py [-v NEW_VAULT_PATH -c NEW_CONFIG_PATH] -i backup.json
  4. Delete backup.json securely: it contains your secrets in clear text."""


def do_erase():
    files = [p for p in (payload_path(), config_path()) if p.exists()]
    if not files:
        print("There is no vault to erase.")
        return 0
    print("This will permanently delete:")
    for p in files:
        print(f"  {p}")
    if not confirm("Erase the vault and its config file?"):
        print("Erase cancelled: nothing was deleted.")
        return 0
    try:
        for p in files:
            p.unlink()
    except OSError as exc:
        print(f"Error: could not delete {exc.filename}: {exc.strerror}")
        return 1
    print("The vault and its config file have been deleted.")
    return 0


def missing_config_error():
    print(f"Error: the vault config file is missing ({config_path()}). "
          "The config file is required to unlock the vault "
          f"({payload_path()}). Please restore the config file from a backup "
          "and try again.")
    return 1


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.change_key:
        print(CHANGE_KEY_GUIDANCE)
        return 0
    one_shot = args.import_file is not None or args.export_file is not None
    try:
        if one_shot and args.format.lower() not in SUPPORTED_FORMATS:
            print(f"Error: unsupported format '{args.format}'. "
                  f"Supported formats: {', '.join(SUPPORTED_FORMATS)}.")
            return 1
        set_paths(args.vault, args.config)
        if args.erase:
            return do_erase()
        if payload_path().exists() and not config_path().exists():
            return missing_config_error()
        for path in {payload_path().parent, config_path().parent}:
            path.mkdir(parents=True, exist_ok=True)
        if args.import_file is not None:
            print("Warning: importing will add items to your vault. "
                  "Please back up your vault files before importing.")
        if not payload_path().exists():
            setup()
        if not config_path().exists():
            return missing_config_error()
        try:
            config = read_config()
            salt = bytes.fromhex(config["salt"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"Error: the vault config file is invalid: {exc}")
            return 1
        apply_settings(config, args)
        vault = unlock(salt)
        if args.export_file is not None:
            return do_export(vault, args.export_file)
        if args.import_file is not None:
            return do_import(vault, args.import_file)
        main_menu(vault, salt)
    except (Quit, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
