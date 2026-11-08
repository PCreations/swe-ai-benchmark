#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Only the Python standard library is used:
- key derivation: scrypt (hashlib.scrypt) with a per-vault random salt
- encryption: HMAC-SHA256 counter-mode keystream with a random nonce,
  authenticated with HMAC-SHA256 (encrypt-then-MAC).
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
from pathlib import Path

FORMAT_VERSION = 1
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")

BANNER = """\
==========================================
          Vault Password Manager
=========================================="""
COMPACT_BANNER = "--- Vault Password Manager ---"


class Quit(Exception):
    """Raised to leave the program cleanly."""


class Locked(Exception):
    """Raised when the vault must be locked (inactivity or lock command)."""


# ---------------------------------------------------------------- paths


_CUSTOM_PATHS = {"config": None, "payload": None}


def vault_dir() -> Path:
    return Path.home() / ".vault"


def config_path() -> Path:
    return _CUSTOM_PATHS["config"] or vault_dir() / "config.json"


def payload_path() -> Path:
    return _CUSTOM_PATHS["payload"] or vault_dir() / "vault.dat"


def settings_path() -> Path:
    return vault_dir() / "settings.json"


# ---------------------------------------------------------------- settings

DEFAULT_SETTINGS = {"clipboard_ttl": 15, "hide_delay": 5, "auto_lock": 900}


def load_settings() -> dict:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(updates: dict):
    data = load_settings()
    data.update(updates)
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


_SETTINGS_OVERRIDE = {}


def _setting(name: str, env_name=None) -> float:
    value = _SETTINGS_OVERRIDE.get(name, load_settings().get(name))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if env_name:
        return _env_seconds(env_name, DEFAULT_SETTINGS[name])
    return float(DEFAULT_SETTINGS[name])


# ---------------------------------------------------------------- crypto


class DecryptionError(Exception):
    pass


def derive_keys(master: str, salt: bytes):
    material = hashlib.scrypt(
        master.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=64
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
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return nonce + tag + ciphertext


def decrypt(keys, blob: bytes) -> bytes:
    enc_key, mac_key = keys
    if len(blob) < 48:
        raise DecryptionError("payload too short")
    nonce, tag, ciphertext = blob[:16], blob[16:48], blob[48:]
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise DecryptionError("invalid key or corrupted payload")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


# ---------------------------------------------------------------- storage


class VaultStore:
    def __init__(self, keys, data=None):
        self.keys = keys
        self.data = data or {"next_id": 1, "secrets": []}
        self.data.setdefault("next_id", 1)
        self.data.setdefault("secrets", [])
        self.data.setdefault("next_cat_id", 1)
        self.data.setdefault("categories", [])

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        payload_path().parent.mkdir(parents=True, exist_ok=True)
        tmp = payload_path().with_name(payload_path().name + ".tmp")
        tmp.write_bytes(encrypt(self.keys, raw))
        os.replace(tmp, payload_path())

    @classmethod
    def load(cls, keys):
        raw = decrypt(keys, payload_path().read_bytes())
        return cls(keys, json.loads(raw.decode("utf-8")))

    def add(self, name, url, login, password, notes, category=None):
        secret = {
            "id": self.data["next_id"],
            "category": category,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        }
        self.data["next_id"] += 1
        self.data["secrets"].append(secret)
        self.save()
        return secret

    def get(self, secret_id):
        for s in self.data["secrets"]:
            if s["id"] == secret_id:
                return s
        return None

    def delete(self, secret_id):
        self.data["secrets"] = [
            s for s in self.data["secrets"] if s["id"] != secret_id
        ]
        self.save()

    def update(self, secret, field, value):
        secret[field] = value
        self.save()

    # -- categories

    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cat_id):
        for c in self.data["categories"]:
            if c["id"] == cat_id:
                return c
        return None

    def find_category(self, text):
        """Category matching a user-typed ID, or None."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat = {"id": self.data["next_cat_id"], "name": name}
        self.data["next_cat_id"] += 1
        self.data["categories"].append(cat)
        self.save()
        return cat

    def rename_category(self, cat, name):
        cat["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.data["secrets"])

    def delete_category(self, cat_id):
        self.data["categories"] = [
            c for c in self.data["categories"] if c["id"] != cat_id
        ]
        self.save()

    def category_by_name(self, name):
        for c in self.categories:
            if c["name"] == name:
                return c
        return None

    def import_records(self, records):
        """Add every record (export schema) and save once."""
        for r in records:
            cat_name = r["category"]
            cat_id = None
            if cat_name:
                cat = self.category_by_name(cat_name)
                if cat is None:
                    cat = {"id": self.data["next_cat_id"], "name": cat_name}
                    self.data["next_cat_id"] += 1
                    self.data["categories"].append(cat)
                cat_id = cat["id"]
            self.data["secrets"].append({
                "id": self.data["next_id"],
                "category": cat_id,
                "name": r["name"],
                "url": r["url"],
                "login": r["login"],
                "password": r["password"],
                "notes": r["notes"],
            })
            self.data["next_id"] += 1
        self.save()

    def export_records(self):
        return [
            {
                "name": s.get("name") or "",
                "url": s.get("url") or "",
                "login": s.get("login") or "",
                "password": s.get("password") or "",
                "notes": s.get("notes") or "",
                "category": self.category_name(s.get("category")),
            }
            for s in self.secrets
        ]

    def search(self, query):
        if query.isdigit():
            found = self.get(int(query))
            if found is not None:
                return [found]
        return [
            s
            for s in self.secrets
            if query in s["name"] or query in s["url"] or query in s["login"]
        ]


def load_config():
    data = json.loads(config_path().read_text(encoding="utf-8"))
    return base64.b64decode(data["salt"])


def write_config(salt: bytes):
    config = {
        "version": FORMAT_VERSION,
        "kdf": "scrypt",
        "cipher": "hmac-sha256-ctr+hmac-sha256",
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(config, indent=2), encoding="utf-8")
    return config


# ---------------------------------------------------------------- terminal I/O


# Auto-lock state: while `enabled`, every prompt is bounded by the
# inactivity deadline and raises Locked once it is reached.
_AUTOLOCK = {"enabled": False, "last": 0.0}
_STDIN_BUF = bytearray()


def autolock_reset():
    _AUTOLOCK["last"] = time.monotonic()


def autolock_deadline():
    """Monotonic deadline for the current prompt, or None (no auto-lock)."""
    if not _AUTOLOCK["enabled"]:
        return None
    seconds = auto_lock_seconds()
    if seconds <= 0:
        return None
    return _AUTOLOCK["last"] + seconds


def _after_input():
    """Called after each answered prompt: lock if it came too late."""
    deadline = autolock_deadline()
    if deadline is not None and time.monotonic() > deadline:
        raise Locked()
    autolock_reset()


def _wait_readable(fd, deadline) -> bool:
    """Wait until `fd` is readable; False when the deadline passed first."""
    if deadline is None:
        return True
    import select

    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        try:
            ready, _, _ = select.select([fd], [], [], left)
        except (OSError, ValueError):
            return True
        if ready:
            return True


def _raw_readline(deadline):
    """One line from stdin ('' at end of input); raises Locked on timeout."""
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        fd = None
    if fd is None or os.name == "nt":
        return sys.stdin.readline()
    while True:
        nl = _STDIN_BUF.find(b"\n")
        if nl >= 0:
            line = bytes(_STDIN_BUF[: nl + 1])
            del _STDIN_BUF[: nl + 1]
            return line.decode("utf-8", "replace")
        if not _wait_readable(fd, deadline):
            raise Locked()
        data = os.read(fd, 4096)
        if not data:
            line = bytes(_STDIN_BUF)
            _STDIN_BUF.clear()
            return line.decode("utf-8", "replace")
        _STDIN_BUF.extend(data)


def read_line(prompt: str = "") -> str:
    sys.stdout.write(prompt)
    sys.stdout.flush()
    try:
        line = _raw_readline(autolock_deadline())
    except Locked:
        print()
        raise
    if line == "":
        print()
        raise Quit()
    _after_input()
    return line.rstrip("\r\n")


def read_hidden(prompt: str) -> str:
    """Read a line without echo on a terminal (bounded by the auto-lock)."""
    if not sys.stdin.isatty() or _STDIN_BUF or os.name == "nt":
        return read_line(prompt)
    try:
        import termios

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
    except (ImportError, OSError, ValueError, AttributeError):
        try:
            value = getpass.getpass(prompt)
        except EOFError:
            raise Quit()
        _after_input()
        return value
    new = termios.tcgetattr(fd)
    new[3] &= ~termios.ECHO
    # TCSANOW (not TCSAFLUSH): never discard keys typed ahead of the prompt.
    termios.tcsetattr(fd, termios.TCSANOW, new)
    try:
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = _raw_readline(autolock_deadline())
    except Locked:
        print()
        raise
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
    print()
    if line == "":
        raise Quit()
    _after_input()
    return line.rstrip("\r\n")


def _common_prefix(words):
    prefix = words[0]
    for w in words[1:]:
        i = 0
        while i < min(len(prefix), len(w)) and prefix[i] == w[i]:
            i += 1
        prefix = prefix[:i]
    return prefix


def complete_candidates(text: str, candidates):
    """Candidates starting with `text` (exact case first, then case-insensitive)."""
    pool = sorted({c for c in candidates if c})
    found = [c for c in pool if c.startswith(text)]
    if not found:
        low = text.lower()
        found = [c for c in pool if c.lower().startswith(low)]
    return found


class LineEditor:
    """Minimal line editor with whole-line Tab completion.

    `feed(ch)` processes one character and returns the text to echo; `done`
    becomes True on Enter.  The whole line is the completion word, so values
    containing spaces or characters such as '@', '#' and '?' complete.
    """

    def __init__(self, prompt: str, candidates):
        self.prompt = prompt
        self.candidates = list(candidates)
        self.buf = ""
        self.done = False

    def feed(self, ch: str) -> str:
        if ch in ("\r", "\n"):
            self.done = True
            return "\n"
        if ch in ("\x7f", "\x08"):
            if not self.buf:
                return ""
            self.buf = self.buf[:-1]
            return "\b \b"
        if ch == "\x15":  # Ctrl-U
            out = "\b \b" * len(self.buf)
            self.buf = ""
            return out
        if ch == "\t":
            return self.complete()
        if ch.isprintable():
            self.buf += ch
            return ch
        return ""

    def complete(self) -> str:
        matches = complete_candidates(self.buf, self.candidates)
        if not matches:
            return ""
        new_buf = matches[0] if len(matches) == 1 else _common_prefix(matches)
        if len(matches) > 1 and len(new_buf) <= len(self.buf):
            return "\n" + "\n".join(matches) + "\n" + self.prompt + self.buf
        if new_buf.startswith(self.buf):
            out = new_buf[len(self.buf):]
        else:  # case-insensitive match: retype the line
            out = "\b \b" * len(self.buf) + new_buf
        self.buf = new_buf
        return out


def read_line_complete(prompt: str, candidates) -> str:
    """Read a line; on a terminal, Tab completes against `candidates`."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or _STDIN_BUF:
        return read_line(prompt)
    try:
        import termios
    except ImportError:
        return read_line(prompt)
    import codecs

    fd = sys.stdin.fileno()
    try:
        old = termios.tcgetattr(fd)
    except termios.error:
        return read_line(prompt)
    new = termios.tcgetattr(fd)
    new[3] &= ~(termios.ECHO | termios.ICANON)
    new[6][termios.VMIN] = 1
    new[6][termios.VTIME] = 0
    out = sys.stdout
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    editor = LineEditor(prompt, candidates)
    try:
        termios.tcsetattr(fd, termios.TCSANOW, new)
    except termios.error:
        return read_line(prompt)
    deadline = autolock_deadline()
    try:
        out.write(prompt)
        out.flush()
        while not editor.done:
            if not _wait_readable(fd, deadline):
                out.write("\n")
                out.flush()
                raise Locked()
            data = os.read(fd, 1)
            ch = decoder.decode(data) if data else "\x04"
            if not ch:
                continue
            if ch == "\x04":  # Ctrl-D / end of input
                if editor.buf and data:
                    continue
                out.write("\n")
                out.flush()
                raise Quit()
            if ch == "\x1b":  # swallow escape sequences (arrow keys...)
                seq = os.read(fd, 1)
                if seq in (b"[", b"O"):
                    while True:
                        b = os.read(fd, 1)
                        if not b or 0x40 <= b[0] <= 0x7E:
                            break
                continue
            out.write(editor.feed(ch))
            out.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
    _after_input()
    return editor.buf


# ---------------------------------------------------------------- suggestions

SUGGEST_LENGTH = 20
SUGGEST_SYMBOLS = "!#$%&*+-=?@^_"
_last_suggestion = None


def generate_password(length: int = SUGGEST_LENGTH) -> str:
    alphabet = string.ascii_letters + string.digits + SUGGEST_SYMBOLS
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c.islower() for c in pw)
            and any(c.isupper() for c in pw)
            and any(c.isdigit() for c in pw)
            and any(c in SUGGEST_SYMBOLS for c in pw)
        ):
            return pw


def suggest_password() -> str:
    """Print a fresh suggestion, always different from the previous one."""
    global _last_suggestion
    pw = generate_password()
    while pw == _last_suggestion:
        pw = generate_password()
    _last_suggestion = pw
    print(f"Suggestion (randomly generated): {pw}")
    return pw


# ---------------------------------------------------------------- clipboard


def _env_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
        return value if value >= 0 else default
    except ValueError:
        return default


def clipboard_ttl() -> float:
    return _setting("clipboard_ttl", "VAULT_CLIPBOARD_TTL")


def hide_delay() -> float:
    return _setting("hide_delay", "VAULT_HIDE_DELAY")


def auto_lock_seconds() -> float:
    return _setting("auto_lock", "VAULT_AUTO_LOCK")


class ClipboardError(Exception):
    pass


def _clipboard_tools():
    """(copy argv, paste argv, clear argv or None) for the available tool."""
    options = []
    mac = ("pbcopy", ["pbcopy"], ["pbpaste"], None)
    wayland = ("wl-copy", ["wl-copy"], ["wl-paste", "--no-newline"], ["wl-copy", "--clear"])
    xclip = ("xclip", ["xclip", "-selection", "clipboard", "-in"],
             ["xclip", "-selection", "clipboard", "-out"], None)
    xsel = ("xsel", ["xsel", "--clipboard", "--input"],
            ["xsel", "--clipboard", "--output"], None)
    if sys.platform == "darwin":
        options.append(mac)
    if os.environ.get("WAYLAND_DISPLAY"):
        options.append(wayland)
    if os.environ.get("DISPLAY"):
        options += [xclip, xsel]
    if mac not in options:
        options.append(mac)
    for tool, copy_cmd, paste_cmd, clear_cmd in options:
        if shutil.which(tool) and shutil.which(paste_cmd[0]):
            return copy_cmd, paste_cmd, clear_cmd
    return None


def clipboard_copy(text: str):
    tools = _clipboard_tools()
    if tools is None:
        raise ClipboardError("no clipboard mechanism is available")
    try:
        subprocess.run(
            tools[0], input=text.encode("utf-8"), check=True, timeout=5,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(f"the clipboard tool failed ({exc})")


def clipboard_paste():
    tools = _clipboard_tools()
    if tools is None:
        return None
    try:
        proc = subprocess.run(
            tools[1], stdin=subprocess.DEVNULL, capture_output=True, check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.decode("utf-8", "replace")


def clipboard_clear_if_unchanged(value: str) -> bool:
    """Clear the clipboard unless another application replaced `value`."""
    current = clipboard_paste()
    if current is None or current.rstrip("\r\n") != value.rstrip("\r\n"):
        return False
    tools = _clipboard_tools()
    try:
        if tools[2]:
            subprocess.run(tools[2], stdin=subprocess.DEVNULL, check=True, timeout=5,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(tools[0], input=b"", check=True, timeout=5,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _interactive_tty() -> bool:
    return sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb"


def wait_interruptible(seconds: float, label: str = "") -> bool:
    """Sleep for `seconds`; return False if interrupted by Ctrl-C."""
    end = time.monotonic() + seconds
    live = bool(label) and _interactive_tty()
    try:
        while True:
            left = end - time.monotonic()
            if left <= 0:
                break
            if live:
                sys.stdout.write(f"\r\033[K{label} {int(left + 0.999)}s (Ctrl-C to skip)")
                sys.stdout.flush()
            time.sleep(min(left, 0.2 if live else 1.0))
        return True
    except KeyboardInterrupt:
        return False
    finally:
        if live:
            sys.stdout.write("\r\033[K")
            sys.stdout.flush()


def copy_field(secret, field: str, label: str):
    value = secret.get(field) or ""
    if not value:
        print(f"Nothing to copy: the {label.lower()} is empty.")
        return
    try:
        clipboard_copy(value)
    except ClipboardError as exc:
        print(f"Error: cannot copy to the clipboard: {exc}.")
        return
    ttl = clipboard_ttl()
    print(f"{label} copied to the clipboard.")
    print(f"The clipboard will be cleared in {ttl:g} seconds (Ctrl-C to clear now).")
    sys.stdout.flush()
    completed = wait_interruptible(ttl, "Clearing clipboard in")
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        cleared = clipboard_clear_if_unchanged(value)
    finally:
        signal.signal(signal.SIGINT, previous)
    if not completed:
        print()
    if cleared:
        print("Clipboard cleared.")
    else:
        print("The clipboard was changed by another application: left untouched.")


def password_mask(password: str) -> str:
    """Fixed-width mask that never matches the real password length."""
    return "*" * (12 if len(password) != 12 else 16)


def show_password(secret):
    password = secret.get("password") or ""
    if not password:
        print("No password to show.")
        return
    delay = hide_delay()
    live = _interactive_tty()
    sys.stdout.write(f"Password: {password}")
    if not live:
        sys.stdout.write(f"\n(hidden again in {delay:g} seconds, Ctrl-C to hide now)\n")
    sys.stdout.flush()
    previous = signal.getsignal(signal.SIGINT)
    try:
        try:
            end = time.monotonic() + delay
            while (left := end - time.monotonic()) > 0:
                time.sleep(min(left, 0.2))
        except KeyboardInterrupt:
            pass
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if live:
            sys.stdout.write(f"\r\033[KPassword: {password_mask(password)}\n")
        else:
            sys.stdout.write(f"Password: {password_mask(password)}\n")
        sys.stdout.flush()
    finally:
        signal.signal(signal.SIGINT, previous)


def clear_screen():
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def ask_yes_no(prompt: str) -> bool:
    """Yes/no question, default No; re-prompts on anything but y, n or blank."""
    while True:
        answer = read_line(f"{prompt} [y / n] (default: n): ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def render_categories(store):
    cats = store.categories
    if not cats:
        return "Empty!"
    return _format_table(("ID", "Category"), [[str(c["id"]), c["name"]] for c in cats])


def render_table(rows, store=None):
    if not rows:
        return "Empty!"
    data = [
        [
            str(s["id"]),
            store.category_name(s.get("category")) if store else "",
            s["name"],
            s["url"],
            s["login"],
        ]
        for s in rows
    ]
    return _format_table(COLUMNS, data)


def _format_table(columns, data):
    widths = [
        max(len(col), *(len(r[i]) for r in data)) for i, col in enumerate(columns)
    ]

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    sep = "-+-".join("-" * w for w in widths)
    return "\n".join([fmt(columns), sep] + [fmt(r) for r in data])


# ---------------------------------------------------------------- flows


def run_setup():
    while True:
        print(BANNER)
        print("Hello and welcome! Let's create your new vault.")
        key = read_hidden("Choose a master key: ")
        confirm = read_hidden("Confirm the master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break
    salt = secrets.token_bytes(16)
    config = write_config(salt)
    VaultStore(derive_keys(key, salt)).save()
    print("Vault created successfully.")
    print(f"Your config salt is: {config['salt']}")
    print("Please write this salt down and keep it somewhere safe.")


def unlock():
    print(BANNER)
    salt = load_config()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_hidden("Master key: ")
        keys = derive_keys(key, salt)
        try:
            return VaultStore.load(keys)
        except (DecryptionError, ValueError):
            remaining = MAX_ATTEMPTS - attempt
            print(f"Error: wrong master key ({remaining} attempt(s) left).")
    print("Too many failed attempts: the vault is locked. Check your master key and try again.")
    return None


def add_secret(store: VaultStore):
    print("Add a new secret")
    category = None
    if store.categories:
        print(render_categories(store))
        cat = store.find_category(
            read_line("Category ID (leave empty for no category): ")
        )
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line_complete("Login: ", [s.get("login", "") for s in store.secrets])
    suggest_password()
    password = read_hidden("Password: ")
    notes = read_notes()
    secret = store.add(name, url, login, password, notes, category)
    print(f"Secret '{secret['name']}' saved with ID {secret['id']}.")


# ---------------------------------------------------------------- categories


def category_menu(store: VaultStore):
    while True:
        clear_screen()
        print("Categories")
        print(render_categories(store))
        choice = read_line(
            "[a] add category, [r] rename category, [d] delete category, "
            "[b] back to menu: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise Quit()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            cat = store.add_category(name)
            print(f"Category '{cat['name']}' added with ID {cat['id']}.")
        elif choice == "r":
            cat = choose_category(store)
            if cat is None:
                continue
            name = read_line(f"New name for '{cat['name']}': ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            old = cat["name"]
            store.rename_category(cat, name)
            print(f"Category '{old}' renamed to '{name}'.")
        elif choice == "d":
            cat = choose_category(store)
            if cat is None:
                continue
            if store.category_in_use(cat["id"]):
                print(
                    f"Error: category '{cat['name']}' is assigned to at least one "
                    "secret and cannot be deleted."
                )
                continue
            if ask_yes_no(f"Delete category '{cat['name']}'?"):
                store.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Deletion cancelled.")
        else:
            print(f"Unknown command: {choice!r}")


def choose_category(store: VaultStore):
    """Show the category table, ask for an ID; return the category or None."""
    print(render_categories(store))
    if not store.categories:
        return None
    cat = store.find_category(read_line("Category ID: "))
    if cat is None:
        print("Error: unknown category ID.")
    return cat


# ---------------------------------------------------------------- item view


EDIT_PROMPT = (
    "Edit: [c] category, [n] name, [u] url, [l] login, [p] password, "
    "[o] notes, [b] back: "
)


def edit_secret(store: VaultStore, secret):
    """Edit menu; returns the edited field after a successful edit, or None
    on back."""
    while True:
        choice = read_line(EDIT_PROMPT).strip().lower()
        if choice == "b":
            return None
        if choice == "q":
            raise Quit()
        if choice == "c":
            current = store.category_name(secret.get("category")) or "Empty!"
            print(f"Current category: {current}")
            print(render_categories(store))
            if not store.categories:
                continue
            cat = store.find_category(
                read_line("New category ID: ")
            )
            if cat is None:
                print("Unknown category ID: nothing changed.")
                continue
            store.update(secret, "category", cat["id"])
            print(f"Category updated to '{cat['name']}'.")
            return "category"
        if choice in ("n", "u", "l"):
            field, label = {
                "n": ("name", "Name"),
                "u": ("url", "URL"),
                "l": ("login", "Login"),
            }[choice]
            print(f"Current {label}: {secret.get(field, '')}")
            value = read_line(f"New {label}: ")
            store.update(secret, field, value)
            print(f"{label} updated.")
            return field
        if choice == "p":
            print("Current password: " + "*" * 8)
            suggest_password()
            value = read_hidden("New password: ")
            store.update(secret, "password", value)
            print("Password updated.")
            return "password"
        if choice == "o":
            print("Current notes:")
            print(secret.get("notes") or "Empty!")
            store.update(secret, "notes", read_notes())
            print("Notes updated.")
            return "notes"
        print(f"Unknown command: {choice!r}")


COPY_FIELDS = {
    "l": ("login", "Login"),
    "p": ("password", "Password"),
    "u": ("url", "URL"),
}


def item_prompt(secret) -> str:
    parts = []
    copy = [f"({k}){label[1:].lower()}" for k, (field, label) in
            (("l", COPY_FIELDS["l"]), ("p", COPY_FIELDS["p"]), ("u", COPY_FIELDS["u"]))
            if secret.get(field)]
    if copy:
        parts.append("Copy: " + ", ".join(copy))
    if secret.get("password"):
        parts.append("(o) show password")
    parts.append("[e] edit, [d] delete, [s] new search, [b] back to menu: ")
    return " | ".join(parts)


def item_view(store: VaultStore, secret):
    """Return the next action: 'search', 'menu', or raise Quit."""
    redraw = True
    while True:
        if redraw:
            clear_screen()
            print(render_table([secret], store))
            if secret.get("notes"):
                print()
                print("Notes:")
                print(secret["notes"])
            print()
        # in-view actions (copy, reveal...) only re-prompt; the view is
        # redrawn when a displayed value changes
        redraw = False
        choice = read_line(item_prompt(secret)).strip().lower()
        if choice in COPY_FIELDS:
            field, label = COPY_FIELDS[choice]
            copy_field(secret, field, label)
            continue
        if choice == "o":
            show_password(secret)
            continue
        if choice == "s":
            return "search"
        if choice == "q":
            raise Quit()
        if choice == "e":
            changed = edit_secret(store, secret)
            redraw = changed is not None and changed != "password"
            continue
        if choice == "d":
            if ask_yes_no(f"Delete secret '{secret['name']}'?"):
                store.delete(secret["id"])
                print(f"Secret '{secret['name']}' deleted.")
                return "menu"
            print("Deletion cancelled.")
            continue
        return "menu"


def search_flow(store: VaultStore):
    while True:
        query = read_line_complete(
            "Enter a search query ([s] search, [a] add, [b] back, [q] quit): ",
            [s["name"] for s in store.secrets],
        )
        if len(query) == 1 and query.lower() in "sabq":
            cmd = query.lower()
            if cmd == "s":
                continue
            if cmd == "a":
                add_secret(store)
                return
            if cmd == "q":
                raise Quit()
            return  # 'b'
        if query.strip() == "":
            print("The search query is empty.")
            return
        results = store.search(query)
        if not results:
            print(f"No results found for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results, store))
            choice = read_line("Choose a result by ID: ").strip()
            by_id = {str(s["id"]): s for s in results}
            selected = by_id.get(choice)
            if selected is None:
                return
        if item_view(store, selected) == "search":
            continue
        return


LOCK_MESSAGE = "The vault is locked."


def relock(reason: str):
    """Lock the vault and run the unlock flow again; the new store or None."""
    _AUTOLOCK["enabled"] = False
    clear_screen()
    print(f"{LOCK_MESSAGE} {reason}")
    print("Please re-authenticate to unlock it.")
    return unlock()


def main_menu(store: VaultStore):
    autolock_reset()
    _AUTOLOCK["enabled"] = True
    try:
        while True:
            try:
                if menu_loop(store) == "lock":
                    reason = "(locked on request)"
                else:
                    return
            except Locked:
                reason = "(locked after inactivity)"
            store = relock(reason)
            if store is None:
                return False
            autolock_reset()
            _AUTOLOCK["enabled"] = True
    finally:
        _AUTOLOCK["enabled"] = False


def menu_loop(store: VaultStore):
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        print(f"{len(store.data['secrets'])} saved in the vault")
        print("[s] search  [all] show all  [a] add  [cat] categories  "
              "[l] lock  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            return "quit"
        if choice == "l":
            return "lock"
        if choice == "s":
            search_flow(store)
        elif choice == "all":
            print(render_table(store.secrets, store))
            search_flow(store)
        elif choice == "cat":
            category_menu(store)
        elif choice == "a":
            add_secret(store)
        else:
            print(f"Unknown command: {choice!r}")


# ---------------------------------------------------------------- import / export

SUPPORTED_FORMATS = ("json",)
IMPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")


def export_vault(store: VaultStore, path: str) -> int:
    target = Path(path)
    data = json.dumps(store.export_records(), indent=2, ensure_ascii=False)
    try:
        if target.parent:
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(data + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"Error: cannot write the export file {path}: {exc.strerror or exc}.")
        return 1
    print(f"{len(store.data['secrets'])} items have been exported to {path}.")
    return 0


def _field_text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def read_import_file(path: str):
    """Parsed, normalised records, or None after printing an error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        print(f"Error: cannot open the import file {path}: {reason}.")
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        print(f"Error: the import file {path} is not valid JSON ({exc}).")
        return None
    if not isinstance(data, list):
        print(f"Error: the import file {path} must contain a JSON array.")
        return None
    records = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            print(
                f"Error: element {index} of the import file {path} is not a "
                "JSON object. Nothing was imported."
            )
            return None
        records.append({f: _field_text(item.get(f)) for f in IMPORT_FIELDS})
    return records


def import_vault(store: VaultStore, path: str) -> int:
    records = read_import_file(path)
    if records is None:
        return 1
    if not records:
        print("The import file contains no items.")
        print("0 items have been imported.")
        return 0
    print(_format_table(
        ("Name", "URL", "Login", "Category"),
        [[r["name"], r["url"], r["login"], r["category"]] for r in records],
    ))
    if not ask_yes_no(f"Import these {len(records)} items?"):
        print("Import cancelled: nothing was changed.")
        return 0
    store.import_records(records)
    print(f"{len(records)} items have been imported.")
    return 0


# ---------------------------------------------------------------- command line


def _seconds(text: str) -> float:
    import argparse

    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number of seconds: {text!r}")
    if value != value or value in (float("inf"), float("-inf")):
        raise argparse.ArgumentTypeError(f"invalid number of seconds: {text!r}")
    return int(value) if value.is_integer() else value


def parse_args(argv):
    import argparse

    parser = argparse.ArgumentParser(
        prog="pwd_manager.py", description="Interactive password manager."
    )
    parser.add_argument("-t", type=_seconds, metavar="N", dest="clipboard_ttl",
                        help="clipboard auto-clear delay in seconds (default 15)")
    parser.add_argument("-p", type=_seconds, metavar="N", dest="hide_delay",
                        help="password hide delay in seconds (default 5)")
    parser.add_argument("-a", type=_seconds, metavar="N", dest="auto_lock",
                        help="auto-lock delay in seconds (default 900)")
    parser.add_argument("-v", metavar="PATH", dest="vault_path",
                        help="custom vault payload path")
    parser.add_argument("-c", metavar="PATH", dest="config_path",
                        help="custom metadata (config) path")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-i", metavar="FILE", dest="import_file",
                       help="import secrets from FILE and exit")
    group.add_argument("-x", metavar="FILE", dest="export_file",
                       help="export secrets to FILE and exit")
    group.add_argument("-e", action="store_true", dest="erase",
                       help="erase the vault and its config file, then exit")
    group.add_argument("-k", action="store_true", dest="change_key",
                       help="explain how to change the master key, then exit")
    parser.add_argument("-f", metavar="FORMAT", dest="format", default="json",
                        help="import/export file format (only 'json')")
    return parser.parse_args(argv)


TTL_LABELS = {
    "clipboard_ttl": "Clipboard auto-clear delay",
    "hide_delay": "Password hide delay",
    "auto_lock": "Auto-lock delay",
}


def apply_args(args):
    if args.vault_path:
        _CUSTOM_PATHS["payload"] = Path(args.vault_path).expanduser()
    if args.config_path:
        _CUSTOM_PATHS["config"] = Path(args.config_path).expanduser()
    updates = {}
    for name in ("clipboard_ttl", "hide_delay", "auto_lock"):
        value = getattr(args, name)
        if value is not None:
            updates[name] = value
    if updates:
        try:
            save_settings(updates)
        except OSError as exc:
            print(f"Warning: cannot save the settings ({exc}); "
                  "they apply to this run only.")
            _SETTINGS_OVERRIDE.update(updates)
        for name, value in updates.items():
            print(f"{TTL_LABELS[name]} set to {value:g} seconds.")


CHANGE_KEY_GUIDANCE = """\
Changing the master key
-----------------------
The master key of an existing vault cannot be changed in place.
Steps to switch to a different key:
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired key, e.g. at a new location:
       python pwd_manager.py -v new_vault.dat -c new_config.json
     (or erase the current vault with -e and run the program again)
  3. Import the JSON file into the new vault:
       python pwd_manager.py -v new_vault.dat -c new_config.json -i backup.json
Then delete backup.json: it contains your secrets in plain text."""


def erase_vault() -> int:
    targets = [p for p in (payload_path(), config_path()) if p.exists()]
    print("Erase mode: this permanently deletes the vault and its config file:")
    print(f"  vault:  {payload_path()}")
    print(f"  config: {config_path()}")
    if not ask_yes_no("Do you really want to erase the vault?"):
        print("Erase cancelled: nothing was deleted.")
        return 0
    try:
        for path in targets:
            path.unlink()
    except OSError as exc:
        print(f"Error: cannot delete {exc.filename}: {exc.strerror or exc}.")
        return 1
    if targets:
        print("The vault and its config file have been deleted.")
    else:
        print("Nothing to delete: no vault or config file was found.")
    return 0


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.change_key:
        print(CHANGE_KEY_GUIDANCE)
        return 0
    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and args.format != "json":
        print(
            f"Error: unsupported file format {args.format!r} "
            f"(supported: {', '.join(SUPPORTED_FORMATS)})."
        )
        return 1
    try:
        apply_args(args)
    except OSError as exc:
        print(f"Error: {exc}")
        return 1
    # Ctrl-C must work (clipboard clearing, password hiding) even when the
    # program was started with SIGINT ignored, e.g. from a background job.
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    except (ValueError, OSError):
        pass
    if args.erase:
        try:
            return erase_vault()
        except (Quit, KeyboardInterrupt):
            print("Erase cancelled: nothing was deleted.")
            return 0
    try:
        for path in (payload_path(), config_path()):
            path.parent.mkdir(parents=True, exist_ok=True)
        if args.import_file is not None:
            print("Warning: please back up your vault before importing items.")
        if not payload_path().exists():
            if one_shot:
                print(f"Error: no vault found at {payload_path()}. "
                      "Run the program without -i/-x to create one first.")
                return 1
            run_setup()
            return 0
        if not config_path().exists():
            print(
                f"Error: the vault file {payload_path()} exists but the config file "
                f"{config_path()} is missing. The config file is required to unlock "
                "the vault: please restore it from a backup.",
                file=sys.stderr,
            )
            return 1
        try:
            store = unlock()
        except (KeyError, ValueError) as exc:
            print(f"Error: the config file is invalid ({exc}).", file=sys.stderr)
            return 1
        if store is None:
            return 1
        if args.export_file is not None:
            return export_vault(store, args.export_file)
        if args.import_file is not None:
            return import_vault(store, args.import_file)
        if main_menu(store) is False:
            return 1
        print("Goodbye!")
        return 0
    except (Quit, KeyboardInterrupt):
        return 0


if __name__ == "__main__":
    sys.exit(main())
