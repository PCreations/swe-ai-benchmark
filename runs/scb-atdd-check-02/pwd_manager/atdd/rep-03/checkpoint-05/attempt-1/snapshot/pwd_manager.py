"""Interactive command-line password manager with an encrypted vault."""

import base64
import codecs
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

# readline is not used for terminal input (see _edit_line); the module is
# only loaded lazily by _setup_readline for the optional readline completer.
readline = None

try:
    import termios
except ImportError:  # pragma: no cover - non-POSIX platform
    termios = None

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
CLIPBOARD_TTL = 15
HIDE_DELAY = 5
SUGGESTION_LENGTH = 20
SUGGESTION_SYMBOLS = "!#$%&*+-=?@^_"
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
CATEGORY_COLUMNS = ("ID", "Name")


class QuitProgram(Exception):
    """Raised to leave the program cleanly (user quit or end of input)."""


class VaultLocked(Exception):
    """Raised when the inactivity timeout expires while waiting for input."""


# ---------------------------------------------------------------- inactivity


class Inactivity:
    """Tracks user activity while the vault is unlocked."""

    def __init__(self):
        self.active = False
        self.last = time.monotonic()

    def start(self) -> None:
        self.active = True
        self.last = time.monotonic()

    def stop(self) -> None:
        self.active = False

    def touch(self) -> None:
        self.last = time.monotonic()

    def deadline(self):
        """Monotonic time at which the vault locks, or None (no auto-lock)."""
        if not self.active:
            return None
        timeout = get_setting("auto_lock")
        if timeout <= 0:
            return None
        return self.last + timeout

    def expired(self) -> bool:
        deadline = self.deadline()
        return deadline is not None and time.monotonic() >= deadline


inactivity = Inactivity()


def _wait_readable(fd: int) -> None:
    """Block until fd is readable; raise VaultLocked if the deadline passes."""
    while True:
        deadline = inactivity.deadline()
        if deadline is None:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise VaultLocked()
        try:
            ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
        except (OSError, ValueError):
            return
        if ready:
            return


class _StdinReader:
    """Unbuffered line reader on fd 0 that supports the inactivity deadline."""

    def __init__(self):
        self.buf = b""
        self.eof = False

    def readline(self) -> str:
        """Return a line (with newline), '' at end of input."""
        fd = sys.stdin.fileno()
        while b"\n" not in self.buf and not self.eof:
            _wait_readable(fd)
            chunk = os.read(fd, 4096)
            if not chunk:
                self.eof = True
            self.buf += chunk
        if b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            line += b"\n"
        else:
            line, self.buf = self.buf, b""
        return line.decode("utf-8", "replace")


_stdin = _StdinReader()


# ---------------------------------------------------------------- paths


# Per-run overrides set from the -v / -c command-line flags.
_payload_override = None
_config_override = None


def vault_dir() -> Path:
    return Path.home() / ".vault"


def config_path() -> Path:
    return _config_override or (vault_dir() / "config.json")


def payload_path() -> Path:
    return _payload_override or (vault_dir() / "vault.dat")


def set_paths(vault_file=None, config_file=None) -> None:
    """Use custom vault payload / metadata paths for this run."""
    global _payload_override, _config_override
    _payload_override = Path(vault_file).expanduser() if vault_file else None
    _config_override = Path(config_file).expanduser() if config_file else None


# ---------------------------------------------------------------- settings

AUTO_LOCK = 900
SETTING_KEYS = ("clipboard_ttl", "hide_delay", "auto_lock")
SETTING_DEFAULTS = {"clipboard_ttl": CLIPBOARD_TTL, "hide_delay": HIDE_DELAY,
                    "auto_lock": AUTO_LOCK}
SETTING_ENV = {"clipboard_ttl": "VAULT_CLIPBOARD_TTL", "hide_delay": "VAULT_HIDE_DELAY",
               "auto_lock": "VAULT_AUTO_LOCK"}
# Values given on the command line for this run (also persisted to the config).
_cli_settings = {}


def get_setting(name: str) -> int:
    """Command-line flag, else persisted config value, else env, else default."""
    if name in _cli_settings:
        return _cli_settings[name]
    try:
        stored = load_config().get("settings", {})
    except (OSError, ValueError, AttributeError):
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    value = stored.get(name)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return _env_seconds(SETTING_ENV[name], SETTING_DEFAULTS[name])


def persist_settings() -> None:
    """Write the command-line settings into the config file, if it exists."""
    if not _cli_settings or not config_path().exists():
        return
    try:
        config = load_config()
    except (OSError, ValueError):
        return
    config.setdefault("settings", {}).update(_cli_settings)
    write_config(config)


# ---------------------------------------------------------------- input / output


_readline_ready = False


def _setup_readline() -> bool:
    """Configure readline for tab-completion; return False when unavailable."""
    global _readline_ready, readline
    if readline is None:
        try:
            import readline as _rl
        except ImportError:  # pragma: no cover - platform without readline
            return False
        readline = _rl
    if not _readline_ready:
        if "libedit" in (readline.__doc__ or ""):
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")
        # The whole line is one "word": names may contain spaces, @, #, ?...
        readline.set_completer_delims("")
        _readline_ready = True
    return True


def _make_completer(candidates):
    options = sorted({c for c in candidates if c})

    def complete(text, state):
        try:
            line = readline.get_line_buffer()[:readline.get_endidx()]
            begidx = readline.get_begidx()
        except Exception:
            line, begidx = text, 0
        matches = [c[begidx:] for c in options if c.startswith(line)]
        return matches[state] if state < len(matches) else None

    return complete


def complete_text(buffer: str, candidates):
    """Tab-completion on the whole line.

    Returns (new_buffer, matches): new_buffer extends buffer to the longest
    common prefix of the candidates starting with it. The whole line is one
    word, so names containing spaces, @, #, ? ... complete normally.
    """
    matches = sorted({c for c in candidates if c and c.startswith(buffer)})
    if not matches:
        return buffer, []
    common = os.path.commonprefix(matches)
    return (common if len(common) > len(buffer) else buffer), matches


def _edit_line(prompt: str, candidates) -> str:
    """Minimal terminal line editor with Tab completion (no readline needed).

    Independent of the readline backend (GNU readline / libedit), whose word
    delimiters and escaping differ and break names with special characters.
    """
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    new = termios.tcgetattr(fd)
    new[3] &= ~(termios.ICANON | termios.ECHO)  # keep ISIG: Ctrl-C still works
    new[6] = list(new[6])
    new[6][termios.VMIN] = 1
    new[6][termios.VTIME] = 0
    out = sys.stdout

    def write(text):
        out.write(text)
        out.flush()

    termios.tcsetattr(fd, termios.TCSANOW, new)
    try:
        write(prompt)
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buf = ""
        while True:
            _wait_readable(fd)
            byte = os.read(fd, 1)
            if not byte:
                if buf:
                    write("\n")
                    return buf
                raise EOFError
            code = byte[0]
            if code in (0x0D, 0x0A):  # Enter
                write("\n")
                return buf
            if code == 0x04:  # Ctrl-D
                if not buf:
                    raise EOFError
                continue
            if code in (0x7F, 0x08):  # Backspace
                if buf:
                    buf = buf[:-1]
                    write("\b \b")
                continue
            if code == 0x15:  # Ctrl-U: erase the line
                write("\b \b" * len(buf))
                buf = ""
                continue
            if code == 0x09:  # Tab
                completed, matches = complete_text(buf, candidates)
                if completed != buf:
                    write(completed[len(buf):])
                    buf = completed
                elif len(matches) > 1:
                    write("\n" + "  ".join(matches) + "\n" + prompt + buf)
                continue
            if code == 0x1B:  # escape sequence (arrows...): ignored
                nxt = os.read(fd, 1)
                if nxt in (b"[", b"O"):
                    while True:
                        b = os.read(fd, 1)
                        if not b or 0x40 <= b[0] <= 0x7E:
                            break
                continue
            if code < 0x20:
                continue
            text = decoder.decode(byte)
            if text:
                buf += text
                write(text)
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)


def read_line(prompt: str = "", completions=None) -> str:
    """Read one visible line; raise QuitProgram on end of input.

    On a terminal, line editing is enabled and ``completions`` (an iterable of
    strings) are offered with the Tab key.
    """
    if sys.stdin.isatty() and termios is not None:
        candidates = sorted({c for c in (completions or ()) if c})
        try:
            line = _edit_line(prompt, candidates)
        except EOFError:
            sys.stdout.write("\n")
            sys.stdout.flush()
            raise QuitProgram()
        except OSError:  # terminal went away (e.g. EIO on a closed pty)
            raise QuitProgram()
        except termios.error:
            line = None
        if line is not None:
            inactivity.touch()
            return line
    if prompt:
        sys.stdout.write(prompt)
        sys.stdout.flush()
    try:
        line = _stdin.readline()
    except VaultLocked:
        sys.stdout.write("\n")
        raise
    if not line:
        sys.stdout.write("\n")
        raise QuitProgram()
    inactivity.touch()
    return line.rstrip("\r\n")


def read_secret(prompt: str) -> str:
    """Read a hidden entry when attached to a terminal, else a plain line."""
    if sys.stdin.isatty():
        try:
            value = getpass.getpass(prompt)
        except EOFError:
            raise QuitProgram()
        if inactivity.expired():
            raise VaultLocked()
        inactivity.touch()
        return value
    return read_line(prompt)


def clear_screen() -> None:
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner() -> None:
    line = "=" * 40
    print(line)
    print(f"  {APP_NAME}".center(40).rstrip())
    print(line)


def compact_banner() -> None:
    print(f"--- {APP_NAME} ---")


# ---------------------------------------------------------------- crypto / storage


def derive_key(master: str, salt: bytes, iterations: int = KDF_ITERATIONS) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=iterations)
    return kdf.derive(master.encode("utf-8"))


class Vault:
    def __init__(self, key: bytes, data: dict):
        self.key = key
        self.data = data

    @property
    def items(self) -> list:
        return self.data["items"]

    @property
    def categories(self) -> list:
        return self.data.setdefault("categories", [])

    # -- categories

    def add_category(self, name: str, save: bool = True) -> dict:
        cat_id = self.data.get("next_cat_id", 1)
        self.data["next_cat_id"] = cat_id + 1
        category = {"id": cat_id, "name": name}
        self.categories.append(category)
        if save:
            self.save()
        return category

    def category_by_name(self, name: str):
        for category in self.sorted_categories():
            if category["name"] == name:
                return category
        return None

    def get_category(self, cat_id):
        for category in self.categories:
            if category["id"] == cat_id:
                return category
        return None

    def find_category(self, text: str):
        """Return the category whose ID is the given text, or None."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id) -> str:
        category = self.get_category(cat_id) if cat_id is not None else None
        return category["name"] if category else ""

    def category_usage(self, cat_id) -> int:
        return sum(1 for i in self.items if i.get("category") == cat_id)

    def rename_category(self, category: dict, name: str) -> None:
        category["name"] = name
        self.save()

    def delete_category(self, category: dict) -> None:
        self.categories.remove(category)
        self.save()

    def sorted_categories(self) -> list:
        return sorted(self.categories, key=lambda c: c["id"])

    # -- secrets

    def update(self, item: dict, field: str, value) -> None:
        item[field] = value
        self.save()

    def delete(self, item: dict) -> None:
        self.items.remove(item)
        self.save()

    def save(self) -> None:
        nonce = os.urandom(12)
        plaintext = json.dumps(self.data).encode("utf-8")
        ciphertext = AESGCM(self.key).encrypt(nonce, plaintext, b"vault-v1")
        blob = json.dumps({
            "version": CONFIG_VERSION,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        })
        path = payload_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(blob, encoding="utf-8")
        os.replace(tmp, payload_path())

    @classmethod
    def open(cls, key: bytes):
        """Return the decrypted vault, or None if the key is wrong."""
        blob = json.loads(payload_path().read_text(encoding="utf-8"))
        nonce = base64.b64decode(blob["nonce"])
        ciphertext = base64.b64decode(blob["ciphertext"])
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, b"vault-v1")
        except InvalidTag:
            return None
        return cls(key, json.loads(plaintext.decode("utf-8")))

    def add(self, name, url, login, password, notes, category=None,
            save: bool = True) -> dict:
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        item = {"id": item_id, "category": category, "name": name, "url": url,
                "login": login, "password": password, "notes": notes}
        self.items.append(item)
        if save:
            self.save()
        return item

    def get(self, item_id: int):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def sorted_items(self) -> list:
        return sorted(self.items, key=lambda i: i["id"])

    def search(self, query: str) -> list:
        return [i for i in self.sorted_items()
                if query in i["name"] or query in i["url"] or query in i["login"]]


def load_config() -> dict:
    return json.loads(config_path().read_text(encoding="utf-8"))


def write_config(config: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(config, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- setup / unlock


def run_setup() -> None:
    while True:
        banner()
        print("Welcome! No vault was found, let's create one.")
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

    salt = secrets.token_hex(16)
    config = {"version": CONFIG_VERSION, "kdf": "pbkdf2-sha256",
              "iterations": KDF_ITERATIONS, "salt": salt}
    try:
        previous = load_config().get("settings", {})
    except (OSError, ValueError, AttributeError):
        previous = {}
    settings = dict(previous) if isinstance(previous, dict) else {}
    settings.update(_cli_settings)
    if settings:
        config["settings"] = settings
    write_config(config)
    vault = Vault(derive_key(key, bytes.fromhex(salt)), {"next_id": 1, "items": [],
                                                      "next_cat_id": 1, "categories": []})
    vault.save()
    print("Your vault has been created.")
    print(f"Salt: {salt}")
    print("Please write down this salt and keep it somewhere safe.\n")


def unlock() -> Vault:
    inactivity.stop()
    config = load_config()
    salt = bytes.fromhex(config["salt"])
    iterations = config.get("iterations", KDF_ITERATIONS)
    banner()
    for _ in range(MAX_ATTEMPTS):
        master = read_secret("Master key: ")
        vault = Vault.open(derive_key(master, salt, iterations))
        if vault is not None:
            inactivity.start()
            return vault
        print("Error: wrong master key.")
    print("Too many failed attempts: the vault is locked. "
          "Restart the program and enter the correct master key.")
    sys.exit(1)


# ---------------------------------------------------------------- display


def print_rows(columns, rows) -> None:
    if not rows:
        print("Empty!")
        return
    widths = [max(len(c), *(len(r[n]) for r in rows)) for n, c in enumerate(columns)]

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(columns))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def print_table(items, vault: "Vault | None" = None) -> None:
    def category(item):
        return vault.category_name(item.get("category")) if vault else ""

    rows = [(str(i["id"]), category(i), i["name"], i["url"], i["login"])
            for i in items]
    print_rows(COLUMNS, rows)


def print_categories(vault: Vault) -> None:
    rows = [(str(c["id"]), c["name"]) for c in vault.sorted_categories()]
    print_rows(CATEGORY_COLUMNS, rows)


# ---------------------------------------------------------------- prompts


def ask_yes_no(question: str) -> bool:
    """Ask a yes/no question. Blank means No; other answers re-prompt."""
    while True:
        answer = read_line(f"{question} [y / n] ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes() -> str:
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with an empty line):")
    notes = []
    while True:
        line = read_line()
        if not line.strip():
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def choose_category(vault: Vault, prompt: str = "Category ID: "):
    """Show the category table and ask for an ID; return the category or None."""
    print_categories(vault)
    return vault.find_category(read_line(prompt))


# ---------------------------------------------------------------- categories


def add_category(vault: Vault) -> None:
    name = read_line("Category name: ").strip()
    if not name:
        print("The category name is empty.")
        return
    category = vault.add_category(name)
    print(f"Category '{category['name']}' added with ID {category['id']}.")


def rename_category(vault: Vault) -> None:
    category = choose_category(vault)
    if category is None:
        print("Unknown category ID.")
        return
    old = category["name"]
    name = read_line("New category name: ").strip()
    if not name:
        print("The category name is empty.")
        return
    vault.rename_category(category, name)
    print(f"Category '{old}' renamed to '{name}'.")


def delete_category(vault: Vault) -> None:
    category = choose_category(vault)
    if category is None:
        print("Unknown category ID.")
        return
    used = vault.category_usage(category["id"])
    if used:
        print(f"Cannot delete category '{category['name']}': "
              f"it is assigned to {used} secret(s).")
        return
    if ask_yes_no(f"Delete category '{category['name']}'?"):
        vault.delete_category(category)
        print(f"Category '{category['name']}' deleted.")
    else:
        print("Category kept.")


def categories_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print("Categories")
        print_categories(vault)
        choice = read_line("[a] add category, [r] rename category, "
                           "[d] delete category, [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            add_category(vault)
        elif choice == "r":
            rename_category(vault)
        elif choice == "d":
            delete_category(vault)


# ---------------------------------------------------------------- clipboard


class ClipboardError(Exception):
    """Raised when no clipboard mechanism is usable."""


def _env_seconds(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value >= 0 else default


def _clipboard_tools() -> list:
    """Candidate (copy, paste, clear) commands, most appropriate first."""
    mac = (["pbcopy"], ["pbpaste"], None)
    wayland = (["wl-copy"], ["wl-paste", "-n"], ["wl-copy", "--clear"])
    xclip = (["xclip", "-selection", "clipboard"],
             ["xclip", "-selection", "clipboard", "-o"], None)
    xsel = (["xsel", "--clipboard", "--input"],
            ["xsel", "--clipboard", "--output"], ["xsel", "--clipboard", "--clear"])
    tools = []
    if sys.platform == "darwin":
        tools.append(mac)
    if os.environ.get("WAYLAND_DISPLAY"):
        tools.append(wayland)
    if os.environ.get("DISPLAY"):
        tools += [xclip, xsel]
    if sys.platform != "darwin":
        tools.append(mac)
    return tools


class Clipboard:
    def __init__(self, copy_cmd, paste_cmd, clear_cmd=None):
        self.copy_cmd = copy_cmd
        self.paste_cmd = paste_cmd
        self.clear_cmd = clear_cmd

    @classmethod
    def detect(cls) -> "Clipboard":
        for copy_cmd, paste_cmd, clear_cmd in _clipboard_tools():
            if shutil.which(copy_cmd[0]) and shutil.which(paste_cmd[0]):
                return cls(copy_cmd, paste_cmd, clear_cmd)
        raise ClipboardError("no clipboard tool is available")

    @staticmethod
    def _run(cmd, text=None) -> str:
        try:
            proc = subprocess.run(cmd, input=text, capture_output=True, text=True,
                                  timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ClipboardError(str(exc)) from exc
        if proc.returncode != 0:
            raise ClipboardError(proc.stderr.strip() or f"{cmd[0]} failed")
        return proc.stdout

    def copy(self, text: str) -> None:
        self._run(self.copy_cmd, text)

    def paste(self) -> str:
        return self._run(self.paste_cmd)

    def clear_if_unchanged(self, value: str) -> bool:
        """Empty the clipboard if it still holds value; return True if cleared."""
        current = self.paste()
        if current != value and current.rstrip("\n") != value:
            return False
        if self.clear_cmd:
            self._run(self.clear_cmd)
        else:
            self.copy("")
        return True


def clipboard_countdown(clipboard: Clipboard, value: str, ttl: int) -> None:
    """Count down, then clear the clipboard; Ctrl-C clears immediately."""
    tty = sys.stdout.isatty()
    try:
        for remaining in range(ttl, 0, -1):
            msg = (f"Clipboard will be cleared in {remaining:>2}s "
                   "(Ctrl-C to clear now)")
            sys.stdout.write(("\r" + msg) if tty else (msg + "\n"))
            sys.stdout.flush()
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    if tty:
        sys.stdout.write("\n")
    try:
        if clipboard.clear_if_unchanged(value):
            print("Clipboard cleared.")
        else:
            print("Clipboard changed by another application: left untouched.")
    except ClipboardError as exc:
        print(f"Error: could not clear the clipboard ({exc}).")


def copy_field(item: dict, field: str, label: str) -> None:
    value = item.get(field) or ""
    if not value:
        print(f"Nothing to copy: the {label} is empty.")
        return
    try:
        clipboard = Clipboard.detect()
        clipboard.copy(value)
    except ClipboardError as exc:
        print(f"Error: clipboard not available ({exc}).")
        return
    print(f"{label.capitalize() if label != 'URL' else label} copied to clipboard.")
    clipboard_countdown(clipboard, value, get_setting("clipboard_ttl"))


# ---------------------------------------------------------------- password helpers


_last_suggestion = None


def generate_password(length: int = SUGGESTION_LENGTH) -> str:
    """Random password with lower, upper, digit and symbol characters."""
    alphabet = string.ascii_letters + string.digits + SUGGESTION_SYMBOLS
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw)
                and any(c in SUGGESTION_SYMBOLS for c in pw)):
            return pw


def suggest_password() -> str:
    """Print a fresh suggestion, never equal to the previous one."""
    global _last_suggestion
    pw = generate_password()
    while pw == _last_suggestion:
        pw = generate_password()
    _last_suggestion = pw
    print(f"Suggested password: {pw}")
    return pw


def read_password(prompt: str) -> str:
    suggest_password()
    return read_secret(prompt)


def show_password(password: str) -> None:
    """Show the password, then mask it after the hide delay (or Ctrl-C)."""
    line = f"Password: {password}"
    tty = sys.stdout.isatty()
    sys.stdout.write(line if tty else line + "\n")
    sys.stdout.flush()
    try:
        time.sleep(max(0, get_setting("hide_delay")))
    except KeyboardInterrupt:
        pass
    # Mask length is random and never equal to the real length.
    length = secrets.choice([n for n in range(8, 17) if n != len(password)])
    masked = "Password: " + "*" * length
    if tty:
        sys.stdout.write("\r" + " " * len(line) + "\r" + masked + "\n")
    else:
        sys.stdout.write(masked + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- secrets


def add_secret(vault: Vault) -> None:
    print("\nAdd a new secret")
    category_id = None
    if vault.categories:
        category = choose_category(vault, "Category ID (leave empty for none): ")
        category_id = category["id"] if category else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ", completions=[i["login"] for i in vault.items])
    password = read_password("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category_id)
    print(f"Secret '{name}' saved.")


EDIT_FIELDS = [
    ("1", "category", "Category"),
    ("2", "name", "Name"),
    ("3", "url", "URL"),
    ("4", "login", "Login"),
    ("5", "password", "Password"),
    ("6", "notes", "Notes"),
]


def edit_category(vault: Vault, item: dict) -> bool:
    current = vault.category_name(item.get("category"))
    print(f"Current category: {current or 'Empty!'}")
    if not vault.categories:
        print_categories(vault)
        return False
    category = choose_category(vault, "New category ID: ")
    if category is None:
        print("Unknown category ID: nothing changed.")
        return True
    vault.update(item, "category", category["id"])
    print(f"Category set to '{category['name']}'.")
    return True


def edit_secret(vault: Vault, item: dict) -> None:
    """Edit menu; returns once an edit is done or the user goes back."""
    menu = "  ".join(f"[{key}] {label}" for key, _, label in EDIT_FIELDS)
    while True:
        print(f"\nEdit: {menu}  [b] back")
        choice = read_line("> ").strip().lower()
        if choice == "b":
            return
        field = next((f for k, f, _ in EDIT_FIELDS if k == choice), None)
        if field is None:
            print("Unknown choice.")
            continue
        if field == "category":
            if edit_category(vault, item):
                return
            continue
        label = next(lbl for _, f, lbl in EDIT_FIELDS if f == field)
        if field == "password":
            print("Current password: " + "*" * 8)
            value = read_password("New password: ")
        elif field == "notes":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            value = read_notes()
        else:
            print(f"Current {label}: {item.get(field, '')}")
            value = read_line(f"New {label}: ")
        vault.update(item, field, value)
        print(f"{label} updated.")
        return


COPY_ACTIONS = (("l", "login", "login", "(l)ogin"),
                ("p", "password", "password", "(p)assword"),
                ("u", "url", "URL", "(u)rl"))


def item_actions(item: dict) -> list:
    lines = ["[s] new search, [b] back to menu, [e] edit, [d] delete"]
    copies = [text for _, field, _, text in COPY_ACTIONS if item.get(field)]
    show = "[o] show password" if item.get("password") else ""
    if copies:
        lines.append("Copy: " + ", ".join(copies) + ("  " + show if show else ""))
    elif show:
        lines.append(show)
    return lines


def item_view(vault: Vault, item: dict) -> None:
    redraw = True
    while True:
        if redraw:
            clear_screen()
            compact_banner()
            print_table([item], vault)
            if item.get("notes"):
                print("\nNotes:")
                print(item["notes"])
        redraw = False
        print()
        for line in item_actions(item):
            print(line)
        choice = read_line("> ").strip().lower()
        if choice == "s":
            return search(vault)
        copy = next((a for a in COPY_ACTIONS if a[0] == choice), None)
        if copy is not None:
            copy_field(item, copy[1], copy[2])
            continue
        if choice == "o":
            if item.get("password"):
                show_password(item["password"])
            else:
                print("No password to show.")
            continue
        if choice == "e":
            edit_secret(vault, item)
            redraw = True
            continue
        if choice == "d":
            if ask_yes_no(f"Delete secret '{item['name']}'?"):
                vault.delete(item)
                print(f"Secret '{item['name']}' deleted.")
                return
            print("Secret kept.")
            continue
        return


def search(vault: Vault) -> None:
    query = read_line("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ",
                      completions=[i["name"] for i in vault.items])
    shortcut = query.strip().lower()
    if len(shortcut) == 1 and shortcut in "sabq" and query.strip() == query:
        if shortcut == "s":
            return search(vault)
        if shortcut == "a":
            return add_secret(vault)
        if shortcut == "q":
            raise QuitProgram()
        return  # "b": back to the menu
    if query == "":
        print("The search query is empty.")
        return

    results = []
    if query.isdigit():
        found = vault.get(int(query))
        if found is not None:
            results = [found]
    if not results:
        results = vault.search(query)

    if not results:
        print("No results found.")
        return
    if len(results) == 1:
        return item_view(vault, results[0])

    print_table(results, vault)
    choice = read_line("Choose a result by Item ID: ").strip()
    for item in results:
        if choice == str(item["id"]):
            return item_view(vault, item)


def lock_vault(message: str) -> Vault:
    """Lock the vault and run the unlock flow again (exits after 3 failures)."""
    inactivity.stop()
    clear_screen()
    print(message)
    return unlock()


def main_menu(vault: Vault) -> None:
    inactivity.start()
    while True:
        try:
            clear_screen()
            compact_banner()
            print(f"{len(vault.items)} saved in the vault")
            print("[s] search  [all] show all  [a] add  [cat] categories  "
                  "[l] lock  [q] quit")
            choice = read_line("> ").strip().lower()
            if choice == "q":
                return
            if choice == "l":
                vault = lock_vault("The vault is locked.")
                continue
            if choice == "s":
                search(vault)
            elif choice == "all":
                print_table(vault.sorted_items(), vault)
                search(vault)
            elif choice == "a":
                add_secret(vault)
            elif choice == "cat":
                categories_menu(vault)
        except VaultLocked:
            vault = lock_vault(f"The vault was locked after "
                               f"{get_setting('auto_lock')} seconds of inactivity.")


# ---------------------------------------------------------------- import / export

SUPPORTED_FORMATS = ("json",)
RECORD_FIELDS = ("name", "url", "login", "password", "notes", "category")
IMPORT_COLUMNS = ("Name", "URL", "Login", "Category")


class ImportError_(Exception):
    """Raised when an import file cannot be used."""


def export_records(vault: Vault) -> list:
    return [{"name": i.get("name", ""), "url": i.get("url", ""),
             "login": i.get("login", ""), "password": i.get("password", ""),
             "notes": i.get("notes", ""),
             "category": vault.category_name(i.get("category"))}
            for i in vault.sorted_items()]


def export_vault(vault: Vault, path: Path) -> int:
    records = export_records(vault)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
    except OSError as exc:
        print(f"Error: cannot write the export file {path} ({exc.strerror or exc}).")
        return 1
    print(f"{len(records)} items have been exported to {path}.")
    return 0


def _text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def load_import_file(path: Path) -> list:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ImportError_(f"cannot open the file {path} ({exc.strerror or exc}).")
    except UnicodeDecodeError:
        raise ImportError_(f"the file {path} is not valid UTF-8 text.")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ImportError_(f"the file {path} is not valid JSON ({exc}).")
    if not isinstance(data, list):
        raise ImportError_(f"the file {path} must contain a JSON array of objects.")
    records = []
    for index, element in enumerate(data, 1):
        if not isinstance(element, dict):
            raise ImportError_(f"element #{index} of {path} is not a JSON object.")
        records.append({field: _text(element.get(field)) for field in RECORD_FIELDS})
    return records


def import_records(vault: Vault, records: list) -> int:
    for record in records:
        category_id = None
        name = record["category"].strip()
        if name:
            category = (vault.category_by_name(record["category"])
                        or vault.category_by_name(name)
                        or vault.add_category(name, save=False))
            category_id = category["id"]
        vault.add(record["name"], record["url"], record["login"],
                  record["password"], record["notes"], category_id, save=False)
    vault.save()
    return len(records)


def import_vault(vault: Vault, path: Path) -> int:
    try:
        records = load_import_file(path)
    except ImportError_ as exc:
        print(f"Error: {exc}")
        print("Nothing was imported.")
        return 1
    print(f"Items to import from {path}:")
    print_rows(IMPORT_COLUMNS, [(r["name"], r["url"], r["login"], r["category"])
                                for r in records])
    if not ask_yes_no(f"Import these {len(records)} items?"):
        print("Import cancelled: nothing was changed.")
        return 0
    count = import_records(vault, records)
    print(f"{count} items have been imported.")
    return 0


# ---------------------------------------------------------------- command line


def parse_args(argv):
    import argparse
    parser = argparse.ArgumentParser(prog="pwd_manager.py", description=APP_NAME)
    parser.add_argument("-t", type=int, metavar="N", dest="clipboard_ttl",
                        help=f"clipboard auto-clear seconds (default {CLIPBOARD_TTL})")
    parser.add_argument("-p", type=int, metavar="N", dest="hide_delay",
                        help=f"password hide delay in seconds (default {HIDE_DELAY})")
    parser.add_argument("-a", type=int, metavar="N", dest="auto_lock",
                        help=f"auto-lock seconds (default {AUTO_LOCK})")
    parser.add_argument("-v", metavar="PATH", dest="vault_path",
                        help="custom vault payload path")
    parser.add_argument("-c", metavar="PATH", dest="config_path",
                        help="custom metadata (config) path")
    parser.add_argument("-e", action="store_true", dest="erase",
                        help="erase the vault and its config file, then exit")
    parser.add_argument("-k", action="store_true", dest="change_key",
                        help="explain how to change the master key, then exit")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-i", metavar="FILE", dest="import_file", help="import from FILE")
    group.add_argument("-x", metavar="FILE", dest="export_file", help="export to FILE")
    parser.add_argument("-f", metavar="FORMAT", dest="format", default="json",
                        help="import/export file format (only 'json')")
    return parser.parse_args(argv)


SETTING_MESSAGES = {
    "clipboard_ttl": "Clipboard auto-clear set to {} seconds.",
    "hide_delay": "Password hide delay set to {} seconds.",
    "auto_lock": "Auto-lock set to {} seconds.",
}


def apply_args(args) -> None:
    set_paths(args.vault_path, args.config_path)
    for name in SETTING_KEYS:
        value = getattr(args, name)
        if value is not None:
            _cli_settings[name] = value
            print(SETTING_MESSAGES[name].format(value))
    persist_settings()


CHANGE_KEY_GUIDANCE = """\
The master key of an existing vault cannot be changed in place.
To use a new master key:
  1. Export the current vault to JSON:
       python pwd_manager.py -x backup.json
  2. Create a new vault with the desired master key (move or erase the
     current vault first, e.g. with -e, or use -v / -c for new paths).
  3. Import that JSON file into the new vault:
       python pwd_manager.py -i backup.json
Then delete the JSON file: it contains your secrets in clear text."""


def erase_vault() -> int:
    vault_file, config_file = payload_path(), config_path()
    print(f"This will permanently delete the vault ({vault_file}) "
          f"and its config file ({config_file}).")
    try:
        confirmed = ask_yes_no("Erase the vault?")
    except (QuitProgram, KeyboardInterrupt):
        confirmed = False
    if not confirmed:
        print("Erase cancelled: nothing was deleted.")
        return 0
    for path in (vault_file, config_file):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"Error: cannot delete {path} ({exc.strerror or exc}).")
            return 1
    print("The vault and its config file have been erased.")
    return 0


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.change_key:
        print(CHANGE_KEY_GUIDANCE)
        return 0
    if args.erase:
        set_paths(args.vault_path, args.config_path)
        return erase_vault()
    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and args.format.lower() != "json":
        print(f"Error: unsupported format '{args.format}'. "
              f"Supported formats: {', '.join(SUPPORTED_FORMATS)}.")
        return 2
    vault_dir().mkdir(parents=True, exist_ok=True)
    try:
        apply_args(args)
        if args.import_file is not None:
            print("Warning: please back up your vault before importing "
                  f"(vault file: {payload_path()}).")
        if not payload_path().exists():
            run_setup()
        elif not config_path().exists():
            print(f"Error: the vault exists but its config file ({config_path()}) "
                  "is missing. The config file is required to unlock the vault: "
                  "please restore it (e.g. from a backup).", file=sys.stderr)
            return 2
        vault = unlock()
        if args.export_file is not None:
            return export_vault(vault, Path(args.export_file).expanduser())
        if args.import_file is not None:
            return import_vault(vault, Path(args.import_file).expanduser())
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        if one_shot:
            print("Operation aborted.")
            return 1
    print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
