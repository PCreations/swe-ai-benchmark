#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Cryptography uses only the standard library:
  * key derivation: PBKDF2-HMAC-SHA256 with a random per-vault salt
  * encryption: HMAC-SHA256 in counter mode as a keystream (random nonce)
  * integrity / key check: encrypt-then-MAC with HMAC-SHA256
"""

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
from pathlib import Path

FORMAT_VERSION = 1
KDF_ITERATIONS = 200_000
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
MIN_KEY_LENGTH = 8
CLIPBOARD_TTL = 15
HIDE_DELAY = 5
AUTO_LOCK = 900
SUGGEST_LENGTH = 20
MASK = "*" * 12

CLEAR = "\033[2J\033[H"
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]

BANNER = r"""
+------------------------------------------+
|          Vault Password Manager          |
+------------------------------------------+
"""
COMPACT_BANNER = "== Vault Password Manager =="


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


class VaultError(Exception):
    """Raised for unrecoverable vault problems."""


class LockRequested(Exception):
    """Raised to lock the vault (manual lock or inactivity timeout)."""

    def __init__(self, auto=False):
        super().__init__("auto" if auto else "manual")
        self.auto = auto


# True while the vault is unlocked and the auto-lock timer is armed.
_lock_armed = False


def _lock_timeout():
    """Seconds a single prompt may stay idle, or None when no auto-lock applies."""
    if _lock_armed and AUTO_LOCK > 0:
        return AUTO_LOCK
    return None


# --------------------------------------------------------------------- paths


_custom_config = None
_custom_payload = None


def vault_dir():
    return Path.home() / ".vault"


def config_path():
    return _custom_config or vault_dir() / "config.json"


def payload_path():
    return _custom_payload or vault_dir() / "vault.dat"


def set_paths(payload=None, config=None):
    """Override the vault payload and/or config paths for this run."""
    global _custom_payload, _custom_config
    _custom_payload = Path(payload).expanduser() if payload else None
    _custom_config = Path(config).expanduser() if config else None


# ------------------------------------------------------------------ settings

SETTING_NAMES = {"clipboard_ttl": "CLIPBOARD_TTL", "hide_delay": "HIDE_DELAY",
                 "auto_lock": "AUTO_LOCK"}


def current_settings():
    g = globals()
    return {key: g[name] for key, name in SETTING_NAMES.items()}


def apply_settings(values):
    g = globals()
    for key, name in SETTING_NAMES.items():
        val = values.get(key) if isinstance(values, dict) else None
        if isinstance(val, int) and not isinstance(val, bool):
            g[name] = val


def load_saved_settings():
    """Apply settings persisted in the config file, ignoring any problem."""
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(cfg, dict):
        apply_settings(cfg.get("settings"))


def persist_settings():
    """Store the current settings in the config file, if it exists."""
    path = config_path()
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(cfg, dict):
        return
    cfg["settings"] = current_settings()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# -------------------------------------------------------------------- crypto


def derive_keys(master, salt, iterations=KDF_ITERATIONS):
    material = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, iterations, dklen=64
    )
    return material[:32], material[32:]


def _keystream(key, nonce, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    cipher = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    return nonce + tag + cipher


def decrypt(keys, blob):
    """Return plaintext, or None if the key is wrong / data tampered."""
    enc_key, mac_key = keys
    if len(blob) < 48:
        return None
    nonce, tag, cipher = blob[:16], blob[16:48], blob[48:]
    expected = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return None
    stream = _keystream(enc_key, nonce, len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream))


# --------------------------------------------------------------------- vault


class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @property
    def secrets(self):
        return self.data["secrets"]

    @property
    def categories(self):
        self.data.setdefault("next_category_id", 1)
        return self.data.setdefault("categories", [])

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def category_by_id(self, cat_id):
        for c in self.categories:
            if c["id"] == cat_id:
                return c
        return None

    def resolve_category(self, text):
        """Return the category matching a user-typed ID, or None."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.category_by_id(int(text))

    def category_name(self, cat_id):
        cat = self.category_by_id(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cats = self.categories
        new_id = self.data["next_category_id"]
        self.data["next_category_id"] = new_id + 1
        cats.append({"id": new_id, "name": name})
        self.save()
        return new_id

    def rename_category(self, cat, name):
        cat["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.secrets)

    def delete_category(self, cat):
        self.categories.remove(cat)
        self.save()

    def delete_secret(self, item):
        self.secrets.remove(item)
        self.save()

    def count(self):
        return len(self.secrets)

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        blob = base64.b64encode(encrypt(self.keys, raw))
        path = payload_path()
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, path)

    def add(self, name, url, login, password, notes, category=None):
        new_id = self.data["next_id"]
        self.data["next_id"] = new_id + 1
        self.secrets.append(
            {
                "id": new_id,
                "name": name,
                "url": url,
                "login": login,
                "password": password,
                "notes": notes,
                "category": category,
            }
        )
        self.save()
        return new_id

    def sorted_secrets(self):
        return sorted(self.secrets, key=lambda s: s["id"])

    def by_id(self, item_id):
        for s in self.secrets:
            if s["id"] == item_id:
                return s
        return None

    def search(self, query):
        if query.isdigit():
            found = self.by_id(int(query))
            if found is not None:
                return [found]
        return [
            s
            for s in self.sorted_secrets()
            if query in s["name"] or query in s["url"] or query in s["login"]
        ]


def load_config():
    path = config_path()
    if not path.is_file():
        raise VaultError(
            f"Error: vault data found but config file {path} is missing. "
            "The config file is required to unlock the vault; please "
            "restore it from your backup."
        )
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        salt = bytes.fromhex(cfg["salt"])
    except (ValueError, KeyError, TypeError) as exc:
        raise VaultError(f"Error: config file {path} is corrupted ({exc}).")
    return cfg, salt


def try_unlock(master, salt, known=None, iterations=KDF_ITERATIONS):
    """`known` is an optional (master, keys) pair already derived this run."""
    if known is not None and hmac.compare_digest(
            known[0].encode("utf-8"), master.encode("utf-8")):
        keys = known[1]
    else:
        keys = derive_keys(master, salt, iterations)
    try:
        blob = base64.b64decode(payload_path().read_bytes())
    except (ValueError, OSError):
        raise VaultError("Error: vault payload is unreadable.")
    raw = decrypt(keys, blob)
    if raw is None:
        return None
    return Vault(keys, json.loads(raw.decode("utf-8")))


# ------------------------------------------------------------------------ io


def read_line(prompt="", completions=None):
    """Read one line. On a terminal, Tab completes against `completions`."""
    if _is_tty():
        return _tty_read_line(prompt, completions)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _pipe_read_line(_lock_timeout())
    if line is None:
        print()
        raise QuitProgram()
    return line


_pipe_buffer = bytearray()
_pipe_eof = False


def _pipe_read_line(timeout):
    """Read one line from a non-terminal stdin, honouring the auto-lock timeout.

    Reads the raw file descriptor (with our own buffer) so that `select` sees
    exactly the data still pending. Returns None at end of input.
    """
    global _pipe_eof
    try:
        fd = sys.stdin.fileno()
    except (ValueError, AttributeError, OSError):
        fd = None
    if fd is None:  # pragma: no cover - unusual stdin replacement
        line = sys.stdin.readline()
        return line.rstrip("\r\n") if line else None
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        nl = _pipe_buffer.find(b"\n")
        if nl >= 0:
            raw = bytes(_pipe_buffer[:nl])
            del _pipe_buffer[:nl + 1]
            return raw.decode("utf-8", "replace").rstrip("\r")
        if _pipe_eof:
            if _pipe_buffer:
                raw = bytes(_pipe_buffer)
                _pipe_buffer.clear()
                return raw.decode("utf-8", "replace").rstrip("\r")
            return None
        if deadline is not None:
            import select
            remaining = deadline - time.monotonic()
            ready = []
            if remaining > 0:
                try:
                    ready, _w, _x = select.select([fd], [], [], remaining)
                except (OSError, ValueError):
                    ready = [fd]
            if not ready:
                raise LockRequested(auto=True)
        chunk = os.read(fd, 4096)
        if not chunk:
            _pipe_eof = True
        else:
            _pipe_buffer.extend(chunk)


def _is_tty():
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (ValueError, AttributeError):
        return False


def _has_termios():
    try:
        import termios  # noqa: F401
    except ImportError:
        return False
    return True


def _common_prefix(words):
    return os.path.commonprefix(list(words)) if words else ""


def _tty_read_line(prompt, completions, echo=True):
    """Minimal line editor (raw-ish terminal mode) with Tab completion.

    Completion matches the whole typed text as a prefix of each candidate, so
    names with spaces or characters like '@', '#' and '?' complete correctly.
    """
    try:
        import termios
    except ImportError:  # pragma: no cover - non-POSIX fallback
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = sys.stdin.readline()
        if not line:
            raise QuitProgram()
        return line.rstrip("\r\n")
    import codecs

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    new = termios.tcgetattr(fd)
    new[3] &= ~(termios.ICANON | termios.ECHO)
    new[6][termios.VMIN] = 1
    new[6][termios.VTIME] = 0
    last_line = prompt.rsplit("\n", 1)[-1]
    out = sys.stdout
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buf = []
    last_was_tab = False

    def redraw():
        if not echo:
            return
        out.write("\r\033[K" + last_line + "".join(buf))
        out.flush()

    timeout = _lock_timeout()

    def read_byte():
        if timeout is not None:
            import select
            ready, _w, _x = select.select([fd], [], [], timeout)
            if not ready:
                out.write("\n")
                out.flush()
                raise LockRequested(auto=True)
        data = os.read(fd, 1)
        if not data:
            raise QuitProgram()
        return data

    termios.tcsetattr(fd, termios.TCSANOW, new)
    try:
        out.write(prompt)
        out.flush()
        while True:
            b = read_byte()
            ch = decoder.decode(b)
            if not ch:
                continue
            if ch in ("\r", "\n"):
                out.write("\n")
                out.flush()
                return "".join(buf)
            if ch == "\x04":  # Ctrl-D
                if not buf:
                    out.write("\n")
                    out.flush()
                    raise QuitProgram()
                continue
            if ch == "\t":
                if completions and echo:
                    text = "".join(buf)
                    cands = sorted({c for c in completions() if c and c.startswith(text)})
                    if not cands:
                        low = text.lower()
                        cands = sorted({c for c in completions()
                                        if c and c.lower().startswith(low)})
                    if len(cands) == 1:
                        buf = list(cands[0])
                        redraw()
                    elif cands:
                        prefix = _common_prefix(cands)
                        if len(prefix) > len(text) and prefix.startswith(text):
                            buf = list(prefix)
                            redraw()
                        elif last_was_tab:
                            out.write("\n" + "  ".join(cands) + "\n")
                            redraw()
                last_was_tab = True
                continue
            last_was_tab = False
            if ch in ("\x7f", "\x08"):
                if buf:
                    buf.pop()
                    redraw()
                continue
            if ch == "\x15":  # Ctrl-U
                buf = []
                redraw()
                continue
            if ch == "\x1b":  # escape sequence (arrows...): ignore
                nxt = read_byte()
                if nxt in (b"[", b"O"):
                    while True:
                        c = read_byte()
                        if 0x40 <= c[0] <= 0x7E:
                            break
                continue
            if ch.isprintable():
                buf.append(ch)
                if echo:
                    out.write(ch)
                    out.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)


def read_secret(prompt):
    if _is_tty() and _has_termios():
        # Own no-echo editor: unlike getpass it never flushes typed-ahead input.
        return _tty_read_line(prompt, None, echo=False)
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise QuitProgram()
    return read_line(prompt)


def clear_screen():
    sys.stdout.write(CLEAR)
    sys.stdout.flush()


def _grid(columns, rows):
    widths = [
        max(len(columns[i]), *(len(r[i]) for r in rows)) for i in range(len(columns))
    ]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    lines = [sep, fmt(columns), sep]
    lines += [fmt(r) for r in rows]
    lines.append(sep)
    return "\n".join(lines)


def render_table(items, vault=None):
    if not items:
        return "Empty!"
    rows = [
        [str(s["id"]), vault.category_name(s.get("category")) if vault else "",
         s["name"], s["url"], s["login"]]
        for s in items
    ]
    return _grid(COLUMNS, rows)


def render_categories(vault):
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return _grid(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt):
    """Yes/no question with a default of No; re-prompts on invalid input."""
    while True:
        answer = read_line(f"{prompt} [y / n] (default: n): ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with an empty line):")
    notes = []
    while True:
        line = read_line("> ")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


# ----------------------------------------------------------------- clipboard


class ClipboardError(Exception):
    """Raised when no clipboard mechanism is usable."""


def _clipboard_tools():
    """Return (copy_cmd, paste_cmd, clear_cmd or None) for an available tool."""
    def has(*names):
        return all(shutil.which(n) for n in names)

    if has("pbcopy", "pbpaste"):
        return ["pbcopy"], ["pbpaste"], None
    if os.environ.get("WAYLAND_DISPLAY") and has("wl-copy", "wl-paste"):
        return ["wl-copy"], ["wl-paste", "-n"], ["wl-copy", "--clear"]
    if os.environ.get("DISPLAY"):
        if has("xclip"):
            return (["xclip", "-selection", "clipboard"],
                    ["xclip", "-selection", "clipboard", "-o"], None)
        if has("xsel"):
            return (["xsel", "--clipboard", "--input"],
                    ["xsel", "--clipboard", "--output"],
                    ["xsel", "--clipboard", "--clear"])
    raise ClipboardError("no clipboard tool available")


def _run_tool(cmd, data=None):
    try:
        proc = subprocess.run(
            cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(str(exc))
    if proc.returncode != 0:
        raise ClipboardError(f"{cmd[0]} exited with status {proc.returncode}")
    return proc.stdout


def clipboard_copy(text):
    copy_cmd, _paste, _clear = _clipboard_tools()
    _run_tool(copy_cmd, text.encode("utf-8"))


def clipboard_paste():
    _copy, paste_cmd, _clear = _clipboard_tools()
    return _run_tool(paste_cmd).decode("utf-8", "replace")


def clipboard_clear_if_unchanged(value):
    """Clear the clipboard only if it still holds `value`. Returns True if cleared."""
    try:
        if clipboard_paste() != value:
            return False
        copy_cmd, _paste, clear_cmd = _clipboard_tools()
        if clear_cmd:
            _run_tool(clear_cmd)
        else:
            _run_tool(copy_cmd, b"")
        return True
    except ClipboardError:
        return False


def _sleep_countdown(seconds, label):
    """Count down on one line; KeyboardInterrupt propagates to the caller."""
    for remaining in range(seconds, 0, -1):
        sys.stdout.write(f"\r{label} in {remaining:2d}s (Ctrl-C to clear now) ")
        sys.stdout.flush()
        time.sleep(1)
    sys.stdout.write("\n")
    sys.stdout.flush()


def copy_to_clipboard(label, value):
    if not value:
        print(f"Nothing to copy: {label.lower()} is empty.")
        return
    try:
        clipboard_copy(value)
    except ClipboardError as exc:
        print(f"Error: cannot copy to the clipboard ({exc}).")
        return
    print(f"{label} copied to the clipboard.")
    try:
        _sleep_countdown(CLIPBOARD_TTL, "Clearing clipboard")
    except KeyboardInterrupt:
        sys.stdout.write("\n")
    try:
        cleared = clipboard_clear_if_unchanged(value)
    except KeyboardInterrupt:
        cleared = clipboard_clear_if_unchanged(value)
    if cleared:
        print("Clipboard cleared.")
    else:
        print("Clipboard content changed elsewhere: left untouched.")


def show_password(password):
    if not password:
        print("No password to show.")
        return
    print(f"Password: {password}")
    try:
        time.sleep(max(0, HIDE_DELAY))
    except KeyboardInterrupt:
        pass
    mask = MASK if len(MASK) != len(password) else MASK + "****"
    sys.stdout.write(f"\033[1A\r\033[2KPassword: {mask}\n")
    sys.stdout.flush()


_last_suggestion = None


def suggest_password():
    """Return a fresh random password, never equal to the previous suggestion."""
    global _last_suggestion
    alphabet = string.ascii_letters + string.digits + "!#$%&*+-=?@^_"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(SUGGEST_LENGTH))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw) and pw != _last_suggestion):
            break
    _last_suggestion = pw
    return pw


def read_password(prompt):
    print(f"Suggested password: {suggest_password()}")
    return read_secret(prompt)


# --------------------------------------------------------------------- flows


def run_setup():
    while True:
        print(BANNER)
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters.\n")
            continue
        if key != confirm:
            print("Error: the master keys do not match.\n")
            continue
        break

    salt = secrets.token_bytes(16)
    cfg = {"version": FORMAT_VERSION, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS, "salt": salt.hex(),
           "settings": current_settings()}
    config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    vault = Vault(derive_keys(key, salt), {"version": FORMAT_VERSION,
                                           "next_id": 1, "secrets": [],
                                           "next_category_id": 1,
                                           "categories": []})
    vault.save()
    print("Vault created successfully.")
    print(f"Your salt is: {salt.hex()}")
    print("Please write it down and keep it somewhere safe.\n")
    return key, vault.keys


def run_unlock(known=None):
    cfg, salt = load_config()
    iterations = cfg.get("iterations", KDF_ITERATIONS)
    if not isinstance(iterations, int) or iterations < 1:
        raise VaultError(f"Error: config file {config_path()} is corrupted "
                         "(invalid iteration count).")
    print(BANNER)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_secret("Enter master key: ")
        vault = try_unlock(key, salt, known, iterations)
        if vault is not None:
            return vault
        remaining = MAX_ATTEMPTS - attempt
        if remaining:
            print(f"Error: wrong master key ({remaining} attempt(s) left).")
    print("Too many failed attempts: vault locked. Wrong master key, exiting.")
    return None


def add_flow(vault):
    print("\nAdd a new secret")
    category = None
    if vault.categories:
        print(render_categories(vault))
        cat = vault.resolve_category(
            read_line("Category ID (leave empty for no category): "))
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ", completions=lambda: [x["login"] for x in vault.secrets])
    password = read_password("Password: ")
    notes = read_notes()
    new_id = vault.add(name, url, login, password, notes, category)
    print(f"Secret '{name}' saved with ID {new_id}.")


EDIT_MENU = ("[c] category  [n] name  [u] url  [l] login  [p] password  "
             "[o] notes  [b] back")
TEXT_FIELDS = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}


def edit_category(vault, item):
    """Returns True when the edit flow should go back to the item view."""
    current = vault.category_name(item.get("category"))
    print(f"Current category: {current or 'Empty!'}")
    print(render_categories(vault))
    if not vault.categories:
        return False
    cat = vault.resolve_category(read_line("New category ID: "))
    if cat is None:
        print("Unknown category ID: nothing changed.")
        return True
    item["category"] = cat["id"]
    vault.save()
    print(f"Category set to '{cat['name']}'.")
    return True


def edit_flow(vault, item):
    """Edit menu for one secret; returns to the item view when done."""
    while True:
        print("\nEdit secret:")
        choice = read_line(EDIT_MENU + "\n> ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "c":
            if edit_category(vault, item):
                return
            continue
        if choice in TEXT_FIELDS:
            key, label = TEXT_FIELDS[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            print(f"{label} updated.")
            return
        if choice == "p":
            print("Current password: ********")
            item["password"] = read_password("New password: ")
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


COPY_FIELDS = {"l": ("login", "Login"), "p": ("password", "Password"),
               "u": ("url", "URL")}


def item_menu(item):
    lines = ["", "[s] new search  [e] edit  [d] delete  [b] back to menu"]
    copy = []
    if item.get("login"):
        copy.append("(l)ogin")
    if item.get("password"):
        copy.append("(p)assword")
    if item.get("url"):
        copy.append("(u)rl")
    if copy:
        lines.append("Copy to clipboard: " + "  ".join(copy))
    if item.get("password"):
        lines.append("[o] show password")
    return "\n".join(lines) + "\n> "


def item_view(vault, item):
    """Show one secret. Returns an action: 'search' or 'menu'."""
    while True:
        clear_screen()
        print(render_table([item], vault))
        if item.get("notes"):
            print("\nNotes:")
            print(item["notes"])
        while True:
            choice = read_line(item_menu(item)).strip().lower()
            if choice == "s":
                return "search"
            if choice == "b":
                return "menu"
            if choice == "q":
                raise QuitProgram()
            if choice == "e":
                edit_flow(vault, item)
                break
            if choice in COPY_FIELDS:
                key, label = COPY_FIELDS[choice]
                copy_to_clipboard(label, item.get(key) or "")
                continue
            if choice == "o":
                show_password(item.get("password") or "")
                continue
            if choice == "d":
                if ask_yes_no(f"Delete secret '{item['name']}'?"):
                    vault.delete_secret(item)
                    print(f"Secret '{item['name']}' deleted.")
                    return "menu"
                print("Deletion cancelled.")
                continue
            print("Unknown option.")


def category_menu(vault):
    while True:
        clear_screen()
        print("Categories\n")
        print(render_categories(vault))
        choice = read_line(
            "\n[a] add category  [r] rename category  [d] delete category  "
            "[b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            new_id = vault.add_category(name)
            print(f"Category '{name}' added with ID {new_id}.")
        elif choice in ("r", "d"):
            print(render_categories(vault))
            if not vault.categories:
                continue
            cat = vault.resolve_category(read_line("Category ID: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if choice == "r":
                name = read_line(f"New name for '{cat['name']}': ").strip()
                if not name:
                    print("Error: the category name cannot be empty.")
                    continue
                old = cat["name"]
                vault.rename_category(cat, name)
                print(f"Category '{old}' renamed to '{name}'.")
            else:
                if vault.category_in_use(cat["id"]):
                    print(f"Error: category '{cat['name']}' is assigned to at "
                          "least one secret and cannot be deleted.")
                    continue
                if ask_yes_no(f"Delete category '{cat['name']}'?"):
                    vault.delete_category(cat)
                    print(f"Category '{cat['name']}' deleted.")
                else:
                    print("Deletion cancelled.")
        else:
            print("Unknown option.")


def search_flow(vault):
    """Search prompt loop. Returns when control should go back to the menu."""
    while True:
        query = read_line(
            "\nEnter search query ([s] search, [a] add, [b] back, [q] quit): ",
            completions=lambda: [x["name"] for x in vault.secrets])
        shortcut = query.lower()
        if shortcut == "q":
            raise QuitProgram()
        if shortcut == "b":
            return
        if shortcut == "s":
            continue
        if shortcut == "a":
            add_flow(vault)
            return
        if query == "":
            print("Error: the search query cannot be empty.")
            return

        results = vault.search(query)
        if not results:
            print(f"No results found for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results, vault))
            choice = read_line("Choose an item by ID: ").strip()
            ids = {str(s["id"]): s for s in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "search":
            continue
        return


MAIN_MENU = ("[s] search   [all] show all   [a] add   [cat] categories   "
             "[l] lock   [q] quit")


def main_menu(vault):
    """Main menu loop. Raises LockRequested when the vault must be locked.

    The full command legend is shown on the first screen after each unlock;
    later redraws show a short hint and `h` prints the legend again.
    """
    global _lock_armed
    first = True
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        if first:
            print(MAIN_MENU)
        print(f"{vault.count()} saved in the vault\n")
        if not first:
            print("[h] help (list commands)")
        first = False
        _lock_armed = True
        try:
            choice = read_line("> ").strip().lower()
            if choice == "l":
                raise LockRequested()
            _main_action(vault, choice)
        finally:
            _lock_armed = False


def _main_action(vault, choice):
    if choice == "q":
        raise QuitProgram()
    if choice in ("h", "help", "?"):
        print(MAIN_MENU)
        read_line("Press Enter to continue...")
    elif choice == "s":
        search_flow(vault)
    elif choice == "all":
        print(render_table(vault.sorted_secrets(), vault))
        search_flow(vault)
    elif choice == "a":
        add_flow(vault)
    elif choice == "cat":
        category_menu(vault)
    else:
        print("Unknown option.")


SUPPORTED_FORMATS = ("json",)
EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")


def parse_args(argv):
    import argparse

    parser = argparse.ArgumentParser(
        prog="pwd_manager.py", description="Vault password manager.")
    parser.add_argument("-t", dest="clipboard_ttl", type=int, metavar="N",
                        help="clipboard auto-clear delay in seconds (default 15)")
    parser.add_argument("-p", dest="hide_delay", type=int, metavar="N",
                        help="password hide delay in seconds (default 5)")
    parser.add_argument("-a", dest="auto_lock", type=int, metavar="N",
                        help="auto-lock delay in seconds (default 900)")
    parser.add_argument("-v", dest="vault_path", metavar="PATH",
                        help="custom vault payload path")
    parser.add_argument("-c", dest="config_path", metavar="PATH",
                        help="custom metadata (config) path")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-i", dest="import_file", metavar="FILE",
                       help="import secrets from FILE and exit")
    group.add_argument("-x", dest="export_file", metavar="FILE",
                       help="export secrets to FILE and exit")
    group.add_argument("-e", dest="erase", action="store_true",
                       help="erase the vault and its config file, then exit")
    group.add_argument("-k", dest="change_key", action="store_true",
                       help="explain how to change the master key, then exit")
    parser.add_argument("-f", dest="format", default="json", metavar="FORMAT",
                        help="import/export file format (only 'json')")
    return parser.parse_args(argv)


TTL_LABELS = {
    "clipboard_ttl": "Clipboard auto-clear delay",
    "hide_delay": "Password hide delay",
    "auto_lock": "Auto-lock delay",
}


def export_flow(vault, target):
    records = []
    for s in vault.sorted_secrets():
        records.append({
            "name": s.get("name", ""),
            "url": s.get("url", ""),
            "login": s.get("login", ""),
            "password": s.get("password", ""),
            "notes": s.get("notes", ""),
            "category": vault.category_name(s.get("category")),
        })
    path = Path(target).expanduser()
    try:
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(records, indent=2, ensure_ascii=False),
                        encoding="utf-8")
    except OSError as exc:
        print(f"Error: cannot write export file {target} ({exc.strerror or exc}).")
        return 1
    print(f"{len(records)} items have been exported to {target}.")
    return 0


def _load_import_file(source):
    """Return a list of normalised records, or None after printing an error."""
    try:
        text = Path(source).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        print(f"Error: cannot open import file {source} ({reason}).")
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        print(f"Error: import file {source} is not valid JSON ({exc}).")
        return None
    if not isinstance(data, list):
        print(f"Error: import file {source} must contain a JSON array.")
        return None
    records = []
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict):
            print(f"Error: element {index} of {source} is not a JSON object; "
                  "nothing was imported.")
            return None
        rec = {}
        for key in EXPORT_FIELDS:
            val = item.get(key)
            rec[key] = "" if val is None else str(val)
        rec["category"] = rec["category"].strip()
        records.append(rec)
    return records


def import_flow(vault, source):
    records = _load_import_file(source)
    if records is None:
        return 1
    rows = [[r["name"], r["url"], r["login"], r["category"]] for r in records]
    print(_grid(["Name", "URL", "Login", "Category"], rows) if rows else "Empty!")
    if not ask_yes_no(f"Import these {len(records)} items?"):
        print("Import cancelled: nothing was changed.")
        return 0
    by_name = {}
    for c in vault.sorted_categories():
        by_name.setdefault(c["name"], c["id"])
    vault.categories  # ensure category structures exist
    for rec in records:
        cat_id = None
        if rec["category"]:
            cat_id = by_name.get(rec["category"])
            if cat_id is None:
                cat_id = vault.data["next_category_id"]
                vault.data["next_category_id"] = cat_id + 1
                vault.categories.append({"id": cat_id, "name": rec["category"]})
                by_name[rec["category"]] = cat_id
        new_id = vault.data["next_id"]
        vault.data["next_id"] = new_id + 1
        vault.secrets.append({
            "id": new_id, "name": rec["name"], "url": rec["url"],
            "login": rec["login"], "password": rec["password"],
            "notes": rec["notes"], "category": cat_id,
        })
    vault.save()
    print(f"{len(records)} items have been imported.")
    return 0


CHANGE_KEY_ADVICE = """\
Changing the master key is not done in place. To move your secrets to a vault
protected by a new master key:
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired master key, for example at new paths:
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG
     (or move the current vault and config files away first and run
     python pwd_manager.py to create a new vault at the default location).
  3. Import the JSON export into the new vault:
       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG -i backup.json
Then delete backup.json securely: it contains your secrets in clear text."""


def erase_flow():
    vault_file, cfg_file = payload_path(), config_path()
    existing = [p for p in (vault_file, cfg_file) if p.exists()]
    if not existing:
        print(f"Nothing to erase: no vault ({vault_file}) or config ({cfg_file}) found.")
        return 0
    print("This will permanently delete:")
    for p in existing:
        print(f"  {p}")
    if not ask_yes_no("Erase the vault and its config file?"):
        print("Erase cancelled: nothing was deleted.")
        return 0
    for p in existing:
        p.unlink()
    print("Vault and config file deleted.")
    return 0


def check_integrity():
    if payload_path().is_file() and not config_path().is_file():
        raise VaultError(
            f"Error: the vault file {payload_path()} exists but its config file "
            f"{config_path()} is missing. The config file is required to unlock "
            "the vault; please restore it from your backup.")


def run_session(vault):
    """Main menu with locking. Returns an exit status."""
    while True:
        try:
            main_menu(vault)
            return 0
        except LockRequested as req:
            if req.auto:
                print("\nVault locked after inactivity.")
            else:
                print("Vault locked.")
            vault = run_unlock()
            if vault is None:
                return 1


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        set_paths(args.vault_path, args.config_path)
        if args.change_key:
            print(CHANGE_KEY_ADVICE)
            return 0
        if args.erase:
            return erase_flow()
        load_saved_settings()
        ttl_changed = False
        for key, label in TTL_LABELS.items():
            value = getattr(args, key)
            if value is not None:
                apply_settings({key: value})
                ttl_changed = True
                print(f"{label} set to {value} seconds.")
        if ttl_changed:
            persist_settings()
        one_shot = args.import_file is not None or args.export_file is not None
        if one_shot and args.format.lower() not in SUPPORTED_FORMATS:
            print(f"Error: unsupported format '{args.format}' "
                  f"(supported: {', '.join(SUPPORTED_FORMATS)}).")
            return 2
        check_integrity()
        if args.import_file is not None:
            print("Warning: importing modifies your vault. Please back up your "
                  f"vault ({payload_path()}) and config ({config_path()}) first.")
        for path in (payload_path(), config_path()):
            path.parent.mkdir(parents=True, exist_ok=True)
        known = None
        if not payload_path().is_file():
            known = run_setup()
        vault = run_unlock(known)
        if vault is None:
            return 1
        if args.export_file is not None:
            return export_flow(vault, args.export_file)
        if args.import_file is not None:
            return import_flow(vault, args.import_file)
        return run_session(vault)
    except QuitProgram:
        print("Goodbye!")
        return 0
    except VaultError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nGoodbye!")
        return 0


if __name__ == "__main__":
    sys.exit(main())
