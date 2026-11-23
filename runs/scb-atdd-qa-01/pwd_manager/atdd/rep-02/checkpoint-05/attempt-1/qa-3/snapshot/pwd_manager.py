"""Interactive command-line password manager with an encrypted vault."""

import argparse
import base64
import getpass
import json
import os
import secrets
import shutil
import string
import subprocess
import sys
import time

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
CONFIG_PATH = os.path.join(VAULT_DIR, "config.json")
VAULT_PATH = os.path.join(VAULT_DIR, ".secure.db")

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
CATEGORY_COLUMNS = ("ID", "Name")
CLIPBOARD_TTL = 15
HIDE_DELAY = 5
AUTO_LOCK = 900
SETTING_KEYS = {"clipboard_ttl": "CLIPBOARD_TTL", "hide_delay": "HIDE_DELAY",
                "auto_lock": "AUTO_LOCK"}
PAYLOAD_MIN_SIZE = 1024
SUGGEST_LENGTH = 20
SUGGEST_ALPHABET = string.ascii_letters + string.digits + "!#$%&*+-=?@^_"


class QuitProgram(Exception):
    """Raised to exit the program cleanly."""


class VaultLocked(Exception):
    """Raised when the vault must be locked (inactivity or lock command)."""


# Inactivity tracking: only enforced while an unlocked session is active.
_session_active = False
_last_activity = 0.0


def touch_activity():
    global _last_activity
    _last_activity = time.monotonic()


def idle_left():
    """Seconds left before auto-lock, or None when auto-lock does not apply."""
    if not _session_active or AUTO_LOCK <= 0:
        return None
    return AUTO_LOCK - (time.monotonic() - _last_activity)


def check_activity():
    """Called after each input: lock if the timeout passed, else reset it."""
    left = idle_left()
    if left is not None and left <= 0:
        raise VaultLocked()
    touch_activity()


# --------------------------------------------------------------------------
# Input / output helpers
# --------------------------------------------------------------------------

def _complete(line, candidates):
    """Completion of the whole typed ``line``; returns the new line or None."""
    cands = sorted({c for c in candidates if c})
    matches = [c for c in cands if c.startswith(line)]
    if not matches and line:
        # No candidate starts with the term: use the candidates containing
        # it (the search itself is a substring match).
        matches = [c for c in cands if line in c] \
            or [c for c in cands if line.lower() in c.lower()]
        if len(matches) == 1:
            return matches[0]
        return None
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    common = os.path.commonprefix(matches)
    return common if len(common) > len(line) else None


TIMED_OUT = object()


def _edit_line(prompt, completions=None, timeout=None):
    """Read one line from a terminal with a minimal line editor.

    Every byte is read straight from the stdin descriptor, one at a time, so
    input typed ahead is never buffered away from the other prompts (hidden
    entries and menu choices read the descriptor the same way). Supports
    Backspace, Ctrl-U and Tab completion. Returns None on end of input.
    """
    fd = sys.stdin.fileno()
    out = sys.stdout
    try:
        import termios
        old = termios.tcgetattr(fd)
    except Exception:  # no termios (Windows) or not a real terminal
        out.write(prompt)
        out.flush()
        if timeout is not None and not _wait_input(_menu_timeout()):
            out.write("\n")
            out.flush()
            return TIMED_OUT
        line = _read_fd_line()
        return line.rstrip("\r\n") if line else None
    new = list(old)
    new[3] &= ~(termios.ICANON | termios.ECHO)
    new[6] = list(old[6])
    new[6][termios.VMIN] = 1
    new[6][termios.VTIME] = 0
    chars = []          # decoded characters of the line
    pending = b""       # incomplete UTF-8 sequence
    last_tab = False
    try:
        # TCSANOW (not TCSAFLUSH) keeps input typed ahead and never waits
        # for the reader of the terminal to drain pending output.
        termios.tcsetattr(fd, termios.TCSANOW, new)
        out.write(prompt)
        out.flush()
        if timeout is not None and not _wait_input(_menu_timeout()):
            out.write("\n")
            out.flush()
            return TIMED_OUT
        while True:
            try:
                b = os.read(fd, 1)
            except InterruptedError:
                continue
            if not b:
                if chars:
                    break
                return None
            if pending or b[0] >= 0x80:
                pending += b
                try:
                    ch = pending.decode("utf-8")
                except UnicodeDecodeError:
                    if len(pending) < 4:
                        continue
                    ch = pending.decode("utf-8", "replace")
                pending = b""
                chars.append(ch)
                out.write(ch)
                out.flush()
                last_tab = False
                continue
            c = b[0]
            if c in (0x0A, 0x0D):
                break
            if c == 0x04:  # Ctrl-D
                if not chars:
                    return None
                continue
            if c in (0x7F, 0x08):
                if chars:
                    chars.pop()
                    out.write("\b \b")
                    out.flush()
                last_tab = False
                continue
            if c == 0x15:  # Ctrl-U
                out.write("\b \b" * len(chars))
                out.flush()
                chars = []
                continue
            if c == 0x09:
                if completions is not None:
                    line = "".join(chars)
                    done = _complete(line, completions)
                    if done is not None and done != line:
                        if done.startswith(line):
                            out.write(done[len(line):])
                        else:
                            out.write("\b \b" * len(chars) + done)
                        chars = list(done)
                    elif last_tab:
                        listing = sorted({c2 for c2 in completions
                                          if c2 and c2.startswith(line)})
                        if len(listing) > 1:
                            out.write("\n" + "  ".join(listing) + "\n" + prompt + line)
                    out.flush()
                last_tab = True
                continue
            last_tab = False
            if c < 0x20:
                continue
            chars.append(chr(c))
            out.write(chr(c))
            out.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
    out.write("\n")
    out.flush()
    return "".join(chars)


def _read_fd_line():
    """Read one line straight from the stdin descriptor (unbuffered).

    Reading byte by byte never consumes input beyond the current line, so
    ``select`` on the descriptor reliably tells whether more input is pending.
    Returns "" on end of input.
    """
    fd = sys.stdin.fileno()
    raw = bytearray()
    while True:
        try:
            ch = os.read(fd, 1)
        except InterruptedError:
            continue
        if not ch:
            break
        raw += ch
        if ch == b"\n":
            break
    return raw.decode("utf-8", "replace")


def _wait_input(timeout):
    """Wait until stdin has input; False if ``timeout`` seconds pass first."""
    if timeout is None:
        return True
    import select
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        try:
            ready, _, _ = select.select([sys.stdin.fileno()], [], [], left)
        except InterruptedError:
            continue
        except (OSError, ValueError):
            return True
        if ready:
            return True


def start_wait():
    """A prompt is shown: inactivity is measured from now."""
    if _session_active:
        touch_activity()


def _menu_timeout():
    """The menu prompt is displayed: idle time is measured from now on."""
    start_wait()
    left = idle_left()
    return None if left is None else max(left, 0)


def read_menu_line(prompt, timeout):
    """Read a menu choice; return None if nothing is entered within ``timeout``."""
    if sys.stdin.isatty():
        line = _edit_line(prompt, None, timeout)
        if line is TIMED_OUT:
            return None
        if line is None:
            print()
            raise QuitProgram()
        check_activity()
        return line
    sys.stdout.write(prompt)
    sys.stdout.flush()
    if timeout is not None and not _wait_input(_menu_timeout()):
        sys.stdout.write("\n")
        sys.stdout.flush()
        return None
    line = _read_fd_line()
    if not line:
        print()
        raise QuitProgram()
    if not sys.stdin.isatty():
        sys.stdout.write("\n")
        sys.stdout.flush()
    check_activity()
    return line.rstrip("\r\n")


def read_line(prompt="", completions=None):
    """Read a visible line from stdin; raise QuitProgram on EOF.

    ``completions`` is an optional list of values offered by tab-completion
    when reading from a terminal.
    """
    start_wait()
    if sys.stdin.isatty():
        line = _edit_line(prompt, completions)
        if line is None:
            print()
            raise QuitProgram()
        check_activity()
        return line
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _read_fd_line()
    if not line:
        print()
        raise QuitProgram()
    if prompt:
        # Mimic the newline a terminal echoes when Enter is pressed, so
        # following output starts on its own line.
        sys.stdout.write("\n")
        sys.stdout.flush()
    check_activity()
    return line.rstrip("\r\n")


def read_secret(prompt):
    """Read a hidden entry when interactive; fall back to stdin when piped."""
    start_wait()
    if sys.stdin.isatty():
        try:
            import termios
            fd = sys.stdin.fileno()
            old = termios.tcgetattr(fd)
        except (ImportError, OSError, ValueError, AttributeError):
            termios = None
        if termios is None:
            try:
                value = getpass.getpass(prompt)
            except EOFError:
                print()
                raise QuitProgram()
            check_activity()
            return value
        new = list(old)
        new[3] &= ~termios.ECHO
        try:
            # TCSANOW (unlike getpass's TCSAFLUSH) keeps type-ahead input.
            termios.tcsetattr(fd, termios.TCSANOW, new)
            sys.stdout.write(prompt)
            sys.stdout.flush()
            # Read byte by byte straight from the descriptor: a buffered
            # sys.stdin.readline() may swallow type-ahead lines that the
            # readline-based prompts (input()) would then never see.
            raw = bytearray()
            while True:
                ch = os.read(fd, 1)
                if not ch:
                    break
                if ch in (b"\n", b"\r"):
                    raw += b"\n"
                    break
                raw += ch
            line = raw.decode("utf-8", "replace")
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, old)
            sys.stdout.write("\n")
            sys.stdout.flush()
        if not line:
            raise QuitProgram()
        check_activity()
        return line.rstrip("\r\n")
    return read_line(prompt)


def suggest_password():
    return "".join(secrets.choice(SUGGEST_ALPHABET) for _ in range(SUGGEST_LENGTH))


_last_suggestion = None


def print_suggestion():
    """Print a fresh random password suggestion (never the same twice in a row)."""
    global _last_suggestion
    suggestion = suggest_password()
    while suggestion == _last_suggestion:
        suggestion = suggest_password()
    _last_suggestion = suggestion
    print("Suggested password: %s" % suggestion)


# --------------------------------------------------------------------------
# Clipboard
# --------------------------------------------------------------------------

class ClipboardError(Exception):
    pass


def _clipboard_commands():
    """Return (copy_cmd, clear_cmd, paste_cmd) for the available mechanism."""
    candidates = [
        (["pbcopy"], ["pbcopy"], ["pbpaste"], None),
        (["wl-copy"], ["wl-copy", "--clear"], ["wl-paste", "--no-newline"], "WAYLAND_DISPLAY"),
        (["xclip", "-selection", "clipboard"], ["xclip", "-selection", "clipboard"],
         ["xclip", "-selection", "clipboard", "-o"], "DISPLAY"),
        (["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--clear"],
         ["xsel", "--clipboard", "--output"], "DISPLAY"),
    ]
    # Prefer a tool whose display variable is set; otherwise use any tool
    # found on PATH (the display may be reachable without the variable, and a
    # failing tool is reported as an error).
    for need_env in (True, False):
        for copy_cmd, clear_cmd, paste_cmd, env_var in candidates:
            if need_env and env_var and not os.environ.get(env_var):
                continue
            if shutil.which(copy_cmd[0]) and shutil.which(paste_cmd[0]):
                return copy_cmd, clear_cmd, paste_cmd
    if sys.platform.startswith("win") and shutil.which("clip"):
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if ps:
            return (["clip"], [ps, "-NoProfile", "-Command", "Set-Clipboard -Value $null"],
                    [ps, "-NoProfile", "-Command", "Get-Clipboard -Raw"])
    raise ClipboardError("no clipboard mechanism is available")


def _run_clip(cmd, data=None, capture=False):
    """Run a clipboard command.

    Copy/clear commands (``capture=False``) get their output discarded: tools
    such as xclip fork a daemon owning the selection which keeps inherited
    descriptors open, so their output must never be waited for. They also run
    in their own session so that Ctrl-C on the terminal does not reach them.
    """
    try:
        cp = subprocess.run(cmd, input=data if data is not None else b"",
                            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=10,
                            start_new_session=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError(str(exc))
    if cp.returncode != 0:
        raise ClipboardError("%s exited with status %d" % (cmd[0], cp.returncode))
    return cp.stdout


def clipboard_copy(text):
    copy_cmd, _, _ = _clipboard_commands()
    _run_clip(copy_cmd, text.encode("utf-8"))


def clipboard_paste():
    _, _, paste_cmd = _clipboard_commands()
    return _run_clip(paste_cmd, capture=True).decode("utf-8", "replace")


def clipboard_clear_if_unchanged(value):
    """Clear the clipboard unless its content is no longer ``value``."""
    try:
        current = clipboard_paste()
        if current.rstrip("\r\n") != value.rstrip("\r\n"):
            return False
        _, clear_cmd, _ = _clipboard_commands()
        _run_clip(clear_cmd, b"")
        return True
    except ClipboardError:
        return False


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def banner():
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner():
    print("--- Vault Password Manager ---")


# --------------------------------------------------------------------------
# Crypto / storage
# --------------------------------------------------------------------------

def derive_fernet(master_key, salt_hex, iterations):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes.fromhex(salt_hex),
        iterations=iterations,
    )
    return Fernet(base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8"))))


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def current_settings():
    g = globals()
    return {key: g[name] for key, name in SETTING_KEYS.items()}


def apply_settings(settings):
    if not isinstance(settings, dict):
        return
    g = globals()
    for key, name in SETTING_KEYS.items():
        value = settings.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            g[name] = value


def persist_settings(updates):
    """Apply ``updates`` now and store them in the config for future runs."""
    apply_settings(updates)
    if not os.path.exists(CONFIG_PATH):
        return  # written together with the config when the vault is created
    try:
        config = load_config()
        if not isinstance(config, dict):
            return
    except (OSError, ValueError):
        return
    settings = config.get("settings")
    if not isinstance(settings, dict):
        settings = {}
    settings.update(updates)
    config["settings"] = settings
    write_atomic(CONFIG_PATH, json.dumps(config, indent=2).encode("utf-8"))


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @property
    def categories(self):
        self.data.setdefault("next_cat_id", 1)
        return self.data.setdefault("categories", [])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name, save=True):
        self.categories  # ensure keys exist
        cat = {"id": self.data["next_cat_id"], "name": name}
        self.data["next_cat_id"] += 1
        self.categories.append(cat)
        if save:
            self.save()
        return cat

    def find_category(self, name):
        for cat in self.categories:
            if cat["name"] == name:
                return cat
        return None

    def category_in_use(self, cat_id):
        return any(i.get("category") == cat_id for i in self.items)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete(self, item):
        self.data["items"] = [i for i in self.items if i["id"] != item["id"]]
        self.save()

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        # Pad with trailing whitespace (ignored by the JSON parser) so the
        # encrypted payload is always clearly larger than the small
        # metadata file, even for an empty vault.
        raw = raw.ljust(PAYLOAD_MIN_SIZE)
        write_atomic(VAULT_PATH, self.fernet.encrypt(raw))

    def add(self, name, url, login, password, notes, category=None, save=True):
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
        if save:
            self.save()
        return item

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def keyword(self, query):
        return sorted(
            (i for i in self.items
             if query in i["name"] or query in i["url"] or query in i["login"]),
            key=lambda i: i["id"],
        )


def try_unlock(master_key, config):
    fernet = derive_fernet(master_key, config["salt"], config.get("iterations", KDF_ITERATIONS))
    with open(VAULT_PATH, "rb") as fh:
        token = fh.read()
    try:
        data = json.loads(fernet.decrypt(token).decode("utf-8"))
    except (InvalidToken, ValueError):
        return None
    return Vault(fernet, data)


# --------------------------------------------------------------------------
# Setup and unlock
# --------------------------------------------------------------------------

def run_setup():
    while True:
        banner()
        print("Hello and welcome! Let's create your vault.")
        # Prompts are written only once echo is disabled, so nothing typed
        # in response can be echoed.
        # The intro line is written together with the prompt, once echo is
        # disabled, so a key typed as soon as it appears is never echoed.
        key = read_secret("Please choose a master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key is too short (minimum %d).\n" % MIN_KEY_LENGTH)
            continue
        if key != confirm:
            print("Error: the master keys do not match.\n")
            continue
        break

    salt = secrets.token_hex(16)
    config = {"version": CONFIG_VERSION, "salt": salt, "iterations": KDF_ITERATIONS,
              "settings": current_settings()}
    write_atomic(CONFIG_PATH, json.dumps(config, indent=2).encode("utf-8"))
    vault = Vault(derive_fernet(key, salt, KDF_ITERATIONS), {"next_id": 1, "items": []})
    vault.save()
    print("Your vault has been created.")
    print("Config salt: %s" % salt)
    print("Please write down this salt and keep it somewhere safe.\n")


def config_missing_error():
    print("Error: the vault file (%s) exists but its config file (%s) is missing. "
          "The config file is required to unlock the vault. Please restore it "
          "from your backup." % (VAULT_PATH, CONFIG_PATH), file=sys.stderr)
    sys.exit(2)


def run_unlock():
    if not os.path.exists(CONFIG_PATH):
        config_missing_error()
    try:
        config = load_config()
        config["salt"]
    except (OSError, ValueError, KeyError, TypeError):
        print("Error: the config file (%s) is unreadable or corrupted." % CONFIG_PATH,
              file=sys.stderr)
        sys.exit(2)
    apply_settings(config.get("settings"))

    banner()
    for attempt in range(MAX_ATTEMPTS):
        key = read_secret("Master key: ")
        vault = try_unlock(key, config)
        if vault is not None:
            return vault
        remaining = MAX_ATTEMPTS - attempt - 1
        print("Error: wrong master key. %d attempt(s) left." % remaining)
    print("Too many failed attempts: the vault is locked. Invalid master key.")
    sys.exit(1)


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def _print_rows(columns, rows):
    widths = [max(len(columns[c]), *(len(r[c]) for r in rows)) for c in range(len(columns))]

    def fmt(row):
        cells = [row[0].rjust(widths[0])]
        cells += [cell.ljust(w) for cell, w in zip(row[1:], widths[1:])]
        return (" " + "  ".join(cells)).rstrip()

    print(fmt(columns))
    print(" " + "  ".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def print_table(items, vault):
    if not items:
        print("Empty!")
        return
    rows = [
        (str(i["id"]), vault.category_name(i.get("category")), i["name"], i["url"], i["login"])
        for i in sorted(items, key=lambda i: i["id"])
    ]
    _print_rows(COLUMNS, rows)


def print_item(item, vault):
    """Single-item table: the URL / Login columns only when they have a value."""
    cols = [0, 1, 2] + [c for c, key in ((3, "url"), (4, "login")) if item[key]]
    row = (str(item["id"]), vault.category_name(item.get("category")), item["name"],
           item["url"], item["login"])
    _print_rows(tuple(COLUMNS[c] for c in cols), [tuple(row[c] for c in cols)])


def print_categories(categories):
    if not categories:
        print("Empty!")
        return
    rows = [(str(c["id"]), c["name"]) for c in sorted(categories, key=lambda c: c["id"])]
    _print_rows(CATEGORY_COLUMNS, rows)


def read_notes():
    print("Notes (finish with an empty line):")
    notes = []
    while True:
        line = read_line()
        if line == "":
            break
        if line.strip() and len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def confirm(question):
    """Yes/no prompt defaulting to No; re-prompts on anything else."""
    while True:
        answer = read_line("%s [y / n]: " % question).strip().lower()
        if answer == "y":
            return True
        if answer in ("", "n"):
            return False
        print("Please answer y or n.")


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------

class App:
    def __init__(self, vault):
        self.vault = vault

    # -- helpers -----------------------------------------------------------

    def choose_category(self, prompt="Category ID: "):
        """Show the category table and ask for an ID; return the category or None."""
        print_categories(self.vault.categories)
        answer = read_line(prompt).strip()
        if answer.isdigit():
            return self.vault.get_category(int(answer))
        return None

    # -- categories --------------------------------------------------------

    def categories_menu(self):
        while True:
            clear_screen()
            compact_banner()
            print("Categories")
            print_categories(self.vault.categories)
            choice = read_line("[a] add category   [r] rename category   "
                               "[d] delete category   [b] back: ").strip().lower()
            if choice == "a":
                name = read_line("Category name: ").strip()
                if not name:
                    print("The category name is empty.")
                    continue
                cat = self.vault.add_category(name)
                print("Category '%s' added (ID %d)." % (cat["name"], cat["id"]))
            elif choice == "r":
                cat = self.choose_category()
                if cat is None:
                    print("Unknown category.")
                    continue
                name = read_line("New name for '%s': " % cat["name"]).strip()
                if not name:
                    print("The category name is empty. Nothing changed.")
                    continue
                cat["name"] = name
                self.vault.save()
                print("Category renamed to '%s'." % name)
            elif choice == "d":
                cat = self.choose_category()
                if cat is None:
                    print("Unknown category.")
                    continue
                if self.vault.category_in_use(cat["id"]):
                    print("Cannot delete category '%s': it is still assigned to "
                          "at least one secret." % cat["name"])
                    continue
                if confirm("Delete category '%s'?" % cat["name"]):
                    self.vault.delete_category(cat["id"])
                    print("Category '%s' deleted." % cat["name"])
            elif choice == "b":
                return

    def lock(self, message):
        """Lock the vault and require re-authentication (same unlock flow)."""
        global _session_active
        _session_active = False
        self.vault = None
        print(message)
        self.vault = run_unlock()
        _session_active = True
        touch_activity()

    def menu_loop(self):
        global _session_active
        _session_active = True
        touch_activity()
        while True:
            try:
                self.menu_step()
            except VaultLocked:
                self.lock("The vault was locked after %d seconds of inactivity."
                          % AUTO_LOCK)

    def menu_step(self):
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % len(self.vault.items))
        print("Main menu: search, browse, add or lock your secrets")
        print("(s)earch   (all) show all   (a)dd   (cat) categories   "
              "lock vault: type lock   (q)uit")
        left = idle_left()
        line = read_menu_line("> ", max(left, 0) if left is not None else None)
        if line is None:
            raise VaultLocked()
        choice = line.strip().lower()
        if choice in ("l", "lock"):
            self.lock("The vault is locked.")
        elif choice == "s":
            self.search()
        elif choice == "all":
            print_table(self.vault.items, self.vault)
            self.search()
        elif choice == "cat":
            self.categories_menu()
        elif choice == "a":
            self.add()
        elif choice == "q":
            raise QuitProgram()

    def add(self):
        print("Add a new secret")
        category = None
        if self.vault.categories:
            cat = self.choose_category("Category ID (empty to skip): ")
            category = cat["id"] if cat else None
        name = read_line("Name: ")
        url = read_line("URL: ")
        login = read_line("Login: ", completions=self.logins())
        print_suggestion()
        password = read_secret("Password: ")
        notes = read_notes()
        self.vault.add(name, url, login, password, notes, category)
        print("Secret saved!")

    def logins(self):
        return sorted({i["login"] for i in self.vault.items if i["login"]})

    def names(self):
        return sorted({i["name"] for i in self.vault.items if i["name"]})

    def search(self):
        query = read_line("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ",
                          completions=self.names())
        if len(query) == 1 and query.lower() in "sabq":
            cmd = query.lower()
            if cmd == "s":
                return self.search()
            if cmd == "a":
                return self.add()
            if cmd == "q":
                raise QuitProgram()
            return None
        if query == "":
            print("The search query is empty.")
            return None

        results = []
        if query.isdigit():
            item = self.vault.get(int(query))
            if item is not None:
                results = [item]
        if not results:
            results = self.vault.keyword(query)

        if not results:
            print("No results found.")
            return None
        if len(results) == 1:
            return self.item_view(results[0])

        print_table(results, self.vault)
        choice = read_line("Choose an item by ID: ").strip()
        for item in results:
            if choice == str(item["id"]):
                return self.item_view(item)
        return None

    COPY_FIELDS = {"l": ("login", "Login"), "p": ("password", "Password"), "u": ("url", "URL")}

    def item_view(self, item):
        message = None
        while True:
            clear_screen()
            if message:
                print(message)
            print_item(item, self.vault)
            if item["notes"]:
                print()
                print("Notes:")
                print(item["notes"])
            print()
            actions = []
            copy = []
            if item["login"]:
                copy.append("(l)ogin")
            if item["password"]:
                copy.append("(p)assword")
            if item["url"]:
                copy.append("(u)rl")
            if copy:
                actions.append("Copy: " + "  ".join(copy))
            if item["password"]:
                actions.append("(o) show password")
            actions.append("(e)dit  (d)elete  (s)earch  (b)ack to vault")
            choice = read_line("   |   ".join(actions) + ": ").strip().lower()
            message = None
            if choice == "s":
                return self.search()
            if choice == "e":
                message = self.edit(item)
                continue
            if choice == "d":
                if confirm("Delete secret '%s'?" % item["name"]):
                    self.vault.delete(item)
                    print("Secret '%s' deleted." % item["name"])
                    return None
                continue
            if choice in self.COPY_FIELDS:
                message = self.copy_field(item, *self.COPY_FIELDS[choice])
                continue
            if choice == "o":
                message = self.show_password(item)
                continue
            if choice == "q":
                raise QuitProgram()
            return None

    def copy_field(self, item, key, label):
        value = item.get(key) or ""
        if not value:
            print("Nothing to copy: the %s is empty." % label)
            return "Nothing to copy: the %s is empty." % label
        field = label if label == "URL" else label.lower()
        try:
            try:
                clipboard_copy(value)
            except KeyboardInterrupt:
                # Interrupted while copying: clear it now (unless changed).
                sys.stdout.write("\r\033[K")
                cleared = clipboard_clear_if_unchanged(value)
                msg = ("Clipboard cleared." if cleared else
                       "Clipboard changed by another application: left untouched.")
                print(msg)
                return msg
        except ClipboardError as exc:
            msg = "Error: could not copy %s to clipboard (%s)." % (field, exc)
            print(msg)
            return msg
        try:
            # Some clipboard tools hand the selection to a background
            # process: wait (briefly) until the copy is visible.
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                try:
                    current = clipboard_paste().rstrip("\r\n")
                except ClipboardError:
                    break
                if current == value.rstrip("\r\n"):
                    break
                time.sleep(0.05)
            print("Copied %s to clipboard." % field)
            print("It will be cleared in %d seconds (Ctrl-C to clear now)." % CLIPBOARD_TTL)
            for remaining in range(CLIPBOARD_TTL, 0, -1):
                sys.stdout.write("\rClearing clipboard in %2d s " % remaining)
                sys.stdout.flush()
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()
        try:
            cleared = clipboard_clear_if_unchanged(value)
        except KeyboardInterrupt:
            cleared = clipboard_clear_if_unchanged(value)
        if cleared:
            msg = "Clipboard cleared."
        else:
            msg = "Clipboard changed by another application: left untouched."
        print(msg)
        return msg

    def show_password(self, item):
        password = item.get("password") or ""
        if not password:
            print("Nothing to show: the password is empty.")
            return "Nothing to show: the password is empty."
        sys.stdout.write("Password: %s" % password)
        sys.stdout.flush()
        try:
            time.sleep(HIDE_DELAY)
        except KeyboardInterrupt:
            pass
        # The mask length never matches the real password length.
        mask_len = secrets.choice([n for n in range(8, 17) if n != len(password)])
        sys.stdout.write("\r\033[KPassword: %s\n" % ("*" * mask_len))
        sys.stdout.flush()
        return None

    def edit(self, item):
        """Edit menu; returns a confirmation message or None if nothing changed."""
        fields = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}
        while True:
            choice = read_line("Choose what you would like to edit: (c)ategory  (n)ame  (u)rl  "
                               "(l)ogin  (p)assword  n(o)tes  (b)ack: ").strip().lower()
            if choice == "b":
                return None
            if choice == "c":
                current = self.vault.category_name(item.get("category"))
                print("Current category: %s" % (current or "Empty!"))
                if not self.vault.categories:
                    print("Empty!")
                    continue
                cat = self.choose_category("New category ID: ")
                if cat is None:
                    print("Unknown category. Nothing changed.")
                    continue
                item["category"] = cat["id"]
                self.vault.save()
                print("Category updated.")
                return "Category updated."
            if choice in fields:
                key, label = fields[choice]
                print("Current %s: %s" % (label, item[key]))
                item[key] = read_line("New %s: " % label)
            elif choice == "p":
                print("Current password: %s" % item["password"])
                print_suggestion()
                item["password"] = read_secret("New password: ")
                label = "Password"
            elif choice == "o":
                print("Current notes:")
                print(item["notes"] or "Empty!")
                item["notes"] = read_notes()
                label = "Notes"
            else:
                print("Unknown choice.")
                continue
            self.vault.save()
            message = "%s updated." % label
            print(message)
            return message


# --------------------------------------------------------------------------
# Import / export
# --------------------------------------------------------------------------

EXPORT_FIELDS = ("name", "url", "login", "password", "notes", "category")


def _text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def run_export(vault, path):
    records = []
    for item in sorted(vault.items, key=lambda i: i["id"]):
        records.append({
            "name": item.get("name", ""),
            "url": item.get("url", ""),
            "login": item.get("login", ""),
            "password": item.get("password", ""),
            "notes": item.get("notes", ""),
            "category": vault.category_name(item.get("category")),
        })
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: could not write the export file %s (%s)." % (path, exc.strerror or exc))
        return 1
    print("%d items have been exported to %s" % (len(records), path))
    return 0


def run_import(vault, path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print("Error: could not open the import file %s (%s)." % (path, getattr(exc, "strerror", None) or exc))
        return 1
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print("Error: the import file %s is not valid JSON (%s). Nothing was imported." % (path, exc))
        return 1
    if not isinstance(data, list):
        print("Error: the import file %s must contain a JSON array. Nothing was imported." % path)
        return 1
    for index, record in enumerate(data, 1):
        if not isinstance(record, dict):
            print("Error: element %d of %s is not a JSON object. Nothing was imported."
                  % (index, path))
            return 1
    records = [{key: _text(record.get(key)) for key in EXPORT_FIELDS} for record in data]

    print("The following %d items will be imported:" % len(records))
    if records:
        rows = [(r["name"], r["url"], r["login"], r["category"]) for r in records]
        cols = ("Name", "URL", "Login", "Category")
        widths = [max(len(cols[c]), *(len(r[c]) for r in rows)) for c in range(4)]
        fmt = lambda row: (" " + "  ".join(c.ljust(w) for c, w in zip(row, widths))).rstrip()
        print(fmt(cols))
        print(" " + "  ".join("-" * w for w in widths))
        for row in rows:
            print(fmt(row))
    else:
        print("Empty!")
    if not confirm("Import these items?"):
        print("Import cancelled. Nothing was changed.")
        return 0

    for r in records:
        category = None
        name = r["category"].strip()
        if name:
            cat = vault.find_category(name) or vault.add_category(name, save=False)
            category = cat["id"]
        vault.add(r["name"], r["url"], r["login"], r["password"], r["notes"], category,
                  save=False)
    vault.save()
    print("%d items have been imported." % len(records))
    return 0


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def parse_args(argv):
    parser = argparse.ArgumentParser(prog="pwd_manager.py",
                                     description="Interactive password manager.")
    parser.add_argument("-t", type=int, metavar="N", dest="clipboard_ttl",
                        help="clipboard auto-clear seconds (default 15)")
    parser.add_argument("-p", type=int, metavar="N", dest="hide_delay",
                        help="password hide delay in seconds (default 5)")
    parser.add_argument("-a", type=int, metavar="N", dest="auto_lock",
                        help="auto-lock seconds (default 900)")
    parser.add_argument("-v", metavar="PATH", dest="vault_path", help="vault payload path")
    parser.add_argument("-c", metavar="PATH", dest="config_path", help="metadata path")
    parser.add_argument("-i", metavar="FILE", dest="import_file", help="import a file")
    parser.add_argument("-x", metavar="FILE", dest="export_file", help="export to a file")
    parser.add_argument("-e", action="store_true", dest="erase",
                        help="erase the vault and its config file")
    parser.add_argument("-k", action="store_true", dest="change_key",
                        help="explain how to change the master key")
    parser.add_argument("-f", metavar="FORMAT", dest="format", default="json",
                        help="import/export file format (only json)")
    return parser.parse_args(argv)


def print_change_key_guidance():
    print("Changing the master key")
    print("The master key of an existing vault cannot be changed in place. "
          "To use a new master key, follow these steps.")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x backup.json")
    print("  2. Create a new vault with the desired master key (for example with "
          "new -v / -c paths, or after erasing the old vault with -e).")
    print("  3. Import that JSON file into the new vault:")
    print("       python pwd_manager.py -i backup.json")
    print("Then delete the exported JSON file: it contains your secrets in clear text.")


def run_erase():
    print("Vault file: %s" % VAULT_PATH)
    print("Config file: %s" % CONFIG_PATH)
    if not confirm("Erase the vault and its config file? This cannot be undone."):
        print("Erase cancelled. Nothing was deleted.")
        return 0
    removed = []
    for path in (VAULT_PATH, CONFIG_PATH):
        if os.path.exists(path):
            os.remove(path)
            removed.append(path)
    if removed:
        print("The vault and its config file have been deleted.")
    else:
        print("Nothing to delete: no vault or config file found.")
    return 0


def main(argv=None):
    global VAULT_PATH, CONFIG_PATH
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.vault_path:
        VAULT_PATH = os.path.abspath(os.path.expanduser(args.vault_path))
    if args.config_path:
        CONFIG_PATH = os.path.abspath(os.path.expanduser(args.config_path))
    if args.change_key:
        print_change_key_guidance()
        return 0
    if args.erase:
        try:
            return run_erase()
        except (QuitProgram, KeyboardInterrupt):
            print("Erase cancelled. Nothing was deleted.")
            return 1
    if os.path.exists(VAULT_PATH) and not os.path.exists(CONFIG_PATH):
        config_missing_error()
    for path in (VAULT_PATH, CONFIG_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)

    updates = {}
    labels = (("clipboard_ttl", "Clipboard auto-clear"), ("hide_delay", "Password hide delay"),
              ("auto_lock", "Auto-lock"))
    for key, label in labels:
        value = getattr(args, key)
        if value is not None:
            updates[key] = value
            print("%s set to %d seconds." % (label, value))
    if updates:
        persist_settings(updates)

    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot and args.format.lower() != "json":
        print("Error: unsupported format '%s'. Only 'json' is supported." % args.format)
        return 2

    try:
        if args.import_file is not None:
            print("Warning: importing modifies your vault. "
                  "Please back up your vault files before importing.")
        if not os.path.exists(VAULT_PATH):
            run_setup()
        vault = run_unlock()
        if args.export_file is not None:
            return run_export(vault, args.export_file)
        if args.import_file is not None:
            return run_import(vault, args.import_file)
        App(vault).menu_loop()
    except (QuitProgram, KeyboardInterrupt):
        if one_shot:
            print()
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
