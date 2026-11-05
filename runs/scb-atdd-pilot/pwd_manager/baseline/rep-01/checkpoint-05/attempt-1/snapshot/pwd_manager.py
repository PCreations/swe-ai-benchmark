#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Encryption uses only the Python standard library:
  * PBKDF2-HMAC-SHA256 key derivation from the master key + config salt
  * HMAC-SHA256 in counter mode as a keystream cipher
  * HMAC-SHA256 encrypt-then-MAC authentication (also verifies the master key)
"""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import time

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
PAYLOAD_FORMAT = "vault-hmac-ctr-v1"
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_NOTE_LINES = 15
MAX_UNLOCK_ATTEMPTS = 3
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]


DEFAULT_AUTO_LOCK = 900

# Per-run overrides set from command-line flags.
_paths = {"vault": None, "config": None}
_settings = {}


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    if _paths["config"]:
        return _paths["config"]
    return os.path.join(vault_dir(), "config.json")


def payload_path():
    if _paths["vault"]:
        return _paths["vault"]
    return os.path.join(vault_dir(), "vault.dat")


# --------------------------------------------------------------------------
# Input / output helpers
# --------------------------------------------------------------------------

class EndOfInput(Exception):
    pass


class AutoLocked(Exception):
    pass


# Inactivity tracking for auto-lock.
_activity = {"active": False, "last": 0.0}


def _lock_deadline():
    """Absolute time at which the vault auto-locks, or None."""
    if not _activity["active"]:
        return None
    limit = auto_lock_seconds()
    if limit is None or limit <= 0:
        return None
    return _activity["last"] + limit


def _expire():
    _activity["active"] = False
    raise AutoLocked()


def _check_auto_lock():
    now = time.time()
    deadline = _lock_deadline()
    if deadline is not None and now >= deadline:
        _expire()
    _activity["last"] = now


_stdin_buf = bytearray()


def _raw_readline(prompt):
    """Read one line from a non-tty stdin, honouring the auto-lock deadline.

    stdin is read directly from its file descriptor (with our own buffer) so
    that select() reliably reports whether input is pending.
    """
    import select
    if prompt:
        sys.stdout.write(prompt)
    sys.stdout.flush()
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, ValueError, OSError):
        fd = None
    if fd is None:
        line = sys.stdin.readline()
        if not line:
            raise EndOfInput()
        return line.rstrip("\n").rstrip("\r")
    while b"\n" not in _stdin_buf:
        deadline = _lock_deadline()
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 0:
                _expire()
            try:
                ready, _, _ = select.select([fd], [], [], remaining)
            except (OSError, ValueError):
                ready = [fd]
            if not ready:
                _expire()
        chunk = os.read(fd, 4096)
        if not chunk:
            if _stdin_buf:
                break
            raise EndOfInput()
        _stdin_buf.extend(chunk)
    idx = _stdin_buf.find(b"\n")
    if idx < 0:
        data = bytes(_stdin_buf)
        del _stdin_buf[:]
    else:
        data = bytes(_stdin_buf[:idx])
        del _stdin_buf[:idx + 1]
    return data.decode("utf-8", "replace").rstrip("\r")


def _wait_tty_input():
    """On a terminal, wait for a complete line or the auto-lock deadline."""
    deadline = _lock_deadline()
    if deadline is None:
        return
    import select
    remaining = deadline - time.time()
    if remaining <= 0:
        _expire()
    try:
        ready, _, _ = select.select([sys.stdin], [], [], remaining)
    except (OSError, ValueError):
        return
    if not ready:
        print()
        _expire()


def read_line(prompt=""):
    if sys.stdin.isatty():
        if prompt:
            sys.stdout.write(prompt)
            sys.stdout.flush()
        _wait_tty_input()
        try:
            value = input("")
        except EOFError:
            raise EndOfInput()
    else:
        value = _raw_readline(prompt)
    _check_auto_lock()
    return value


def read_secret(prompt):
    if sys.stdin.isatty():
        sys.stdout.write(prompt)
        sys.stdout.flush()
        _wait_tty_input()
        try:
            value = getpass.getpass("")
        except EOFError:
            raise EndOfInput()
        _check_auto_lock()
        return value
    return read_line(prompt)


# --------------------------------------------------------------------------
# Tab completion (readline)
# --------------------------------------------------------------------------

try:
    import readline as _readline
except ImportError:  # pragma: no cover - platform without readline
    _readline = None

_completion_candidates = []
_completion_matches = []


def _completer(text, state):
    if state == 0:
        # Delimiters are disabled, so the whole line is the word to complete.
        prefix = text
        seen = []
        for cand in _completion_candidates:
            if cand and cand.startswith(prefix) and cand not in seen:
                seen.append(cand)
        if not seen and prefix:
            low = prefix.lower()
            for cand in _completion_candidates:
                if cand and cand.lower().startswith(low) and cand not in seen:
                    seen.append(cand)
            if not seen:
                for cand in _completion_candidates:
                    if cand and low in cand.lower() and cand not in seen:
                        seen.append(cand)
        _completion_matches[:] = seen
    if state < len(_completion_matches):
        return _completion_matches[state]
    return None


_readline_ready = False


def _setup_readline():
    global _readline_ready
    if _readline is None or _readline_ready:
        return _readline is not None
    try:
        _readline.set_completer(_completer)
        # No word delimiters: names with spaces, @, #, ? complete as a whole.
        _readline.set_completer_delims("")
        doc = getattr(_readline, "__doc__", "") or ""
        if "libedit" in doc:
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
    except Exception:
        return False
    _readline_ready = True
    return True


def read_line_completing(prompt, candidates):
    """Read a line with tab-completion over the given candidates."""
    if not (sys.stdin.isatty() and _setup_readline()):
        return read_line(prompt)
    _completion_candidates[:] = sorted(set(c for c in candidates if c))
    try:
        return read_line(prompt)
    finally:
        _completion_candidates[:] = []


# --------------------------------------------------------------------------
# Clipboard
# --------------------------------------------------------------------------

DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5


def _env_seconds(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


_flag_settings = {}


def _setting(key, env, default):
    """Precedence: command-line flag > environment > config file > default."""
    if key in _flag_settings:
        return _flag_settings[key]
    if os.environ.get(env) is not None:
        return _env_seconds(env, default)
    if key in _settings:
        return _settings[key]
    return default


def clipboard_ttl():
    return _setting("clipboard_ttl", "VAULT_CLIPBOARD_TTL",
                    DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return _setting("hide_delay", "VAULT_HIDE_DELAY", DEFAULT_HIDE_DELAY)


def auto_lock_seconds():
    return _setting("auto_lock", "VAULT_AUTO_LOCK", DEFAULT_AUTO_LOCK)


class ClipboardUnavailable(Exception):
    pass


def _which(cmd):
    import shutil
    return shutil.which(cmd)


def _clipboard_commands():
    """Return (copy_cmd, paste_cmd) lists, or None."""
    if sys.platform == "darwin" and _which("pbcopy") and _which("pbpaste"):
        return ["pbcopy"], ["pbpaste"]
    if sys.platform.startswith("win"):
        return None
    if os.environ.get("WAYLAND_DISPLAY") and _which("wl-copy") \
            and _which("wl-paste"):
        return ["wl-copy"], ["wl-paste", "--no-newline"]
    if os.environ.get("DISPLAY"):
        if _which("xclip"):
            return (["xclip", "-selection", "clipboard"],
                    ["xclip", "-selection", "clipboard", "-o"])
        if _which("xsel"):
            return (["xsel", "--clipboard", "--input"],
                    ["xsel", "--clipboard", "--output"])
    return None


def _pyperclip():
    try:
        import pyperclip
        return pyperclip
    except Exception:
        return None


def clipboard_copy(text):
    import subprocess
    cmds = _clipboard_commands()
    if cmds is not None:
        try:
            subprocess.run(cmds[0], input=text.encode("utf-8"), check=True,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5)
            return
        except (OSError, subprocess.SubprocessError) as exc:
            raise ClipboardUnavailable(str(exc))
    pc = _pyperclip()
    if pc is not None:
        try:
            pc.copy(text)
            return
        except Exception as exc:
            raise ClipboardUnavailable(str(exc))
    raise ClipboardUnavailable("no clipboard mechanism is available")


def clipboard_paste():
    import subprocess
    cmds = _clipboard_commands()
    if cmds is not None:
        try:
            p = subprocess.run(cmds[1], check=True, capture_output=True,
                               timeout=5)
            return p.stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError) as exc:
            raise ClipboardUnavailable(str(exc))
    pc = _pyperclip()
    if pc is not None:
        try:
            return pc.paste()
        except Exception as exc:
            raise ClipboardUnavailable(str(exc))
    raise ClipboardUnavailable("no clipboard mechanism is available")


def clear_clipboard_if_unchanged(copied):
    try:
        current = clipboard_paste()
    except ClipboardUnavailable as exc:
        print("Error: could not read the clipboard (%s); it was not cleared."
              % exc)
        return
    if current != copied:
        print("The clipboard was changed by another application; "
              "it was left untouched.")
        return
    try:
        clipboard_copy("")
    except ClipboardUnavailable as exc:
        print("Error: could not clear the clipboard: %s" % exc)
        return
    print("Clipboard cleared.")


def copy_with_countdown(label, value):
    try:
        clipboard_copy(value)
    except ClipboardUnavailable as exc:
        print("Error: cannot copy to the clipboard: %s" % exc)
        return
    ttl = clipboard_ttl()
    print("%s copied to the clipboard." % label)
    tty = sys.stdout.isatty()
    try:
        remaining = ttl
        print("The clipboard will be cleared in %d seconds "
              "(press Ctrl-C to clear it now)." % int(round(ttl)))
        sys.stdout.flush()
        while remaining > 0:
            if tty:
                sys.stdout.write("\rClearing clipboard in %2d s... "
                                 % int(-(-remaining // 1)))
                sys.stdout.flush()
            step = min(1.0, remaining)
            time.sleep(step)
            remaining -= step
        if tty:
            sys.stdout.write("\r" + " " * 32 + "\r")
            sys.stdout.flush()
    except KeyboardInterrupt:
        print()
    clear_clipboard_if_unchanged(value)


def password_mask(password):
    """A fixed-size mask that does not reveal the password length."""
    n = 12
    if len(password) == n:
        n = 16
    return "*" * n


def reveal_password(password):
    tty = sys.stdout.isatty()
    shown = "Password: %s" % password
    mask = "Password: %s" % password_mask(password)
    if tty:
        sys.stdout.write(shown)
    else:
        sys.stdout.write(shown + "\n")
    sys.stdout.write("" if tty else
                     "(hidden again in %d seconds, Ctrl-C to hide now)\n"
                     % int(round(hide_delay())))
    sys.stdout.flush()
    try:
        time.sleep(max(0, hide_delay()))
    except KeyboardInterrupt:
        pass
    if tty:
        pad = max(0, len(shown) - len(mask))
        sys.stdout.write("\r" + mask + " " * pad + "\n")
    else:
        sys.stdout.write(mask + "\n")
    sys.stdout.flush()


# --------------------------------------------------------------------------
# Password suggestions
# --------------------------------------------------------------------------

SUGGEST_ALPHABET = (
    "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%^&*-_=+")
SUGGEST_LENGTH = 20
_last_suggestion = [None]


def generate_password(length=SUGGEST_LENGTH):
    while True:
        pw = "".join(secrets.choice(SUGGEST_ALPHABET) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw)
                and any(not c.isalnum() for c in pw)
                and pw != _last_suggestion[0]):
            _last_suggestion[0] = pw
            return pw


def read_password_with_suggestion(prompt):
    print("Suggested password (randomly generated): %s" % generate_password())
    return read_secret(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


def print_banner():
    line = "=" * 44
    print(line)
    print("  " + APP_NAME)
    print("  Secure storage for your secrets")
    print(line)


def print_compact_banner():
    print("--- " + APP_NAME + " ---")


# --------------------------------------------------------------------------
# Crypto
# --------------------------------------------------------------------------

def derive_keys(master_key, salt):
    material = hashlib.pbkdf2_hmac(
        "sha256", master_key.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream_xor(enc_key, nonce, data):
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        chunk = data[pos:pos + len(block)]
        for i, b in enumerate(chunk):
            out[pos + i] = b ^ block[i]
        pos += len(block)
        counter += 1
    return bytes(out)


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    ciphertext = _keystream_xor(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return {
        "format": PAYLOAD_FORMAT,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
    }


def decrypt(keys, blob):
    """Return plaintext bytes, or None when the key is wrong / data tampered."""
    enc_key, mac_key = keys
    try:
        nonce = base64.b64decode(blob["nonce"])
        ciphertext = base64.b64decode(blob["ciphertext"])
        tag = base64.b64decode(blob["tag"])
    except (KeyError, TypeError, ValueError):
        return None
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, tag):
        return None
    return _keystream_xor(enc_key, nonce, ciphertext)


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------

def ensure_parent_dir(path):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)


def write_file_atomic(path, text):
    ensure_parent_dir(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config file has no salt")
    return cfg


class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @property
    def secrets(self):
        return self.data["secrets"]

    def find_category_by_name(self, name):
        for c in self.sorted_categories():
            if c["name"] == name:
                return c
        return None

    def save(self):
        plaintext = json.dumps(self.data).encode("utf-8")
        blob = encrypt(self.keys, plaintext)
        write_file_atomic(payload_path(), json.dumps(blob))

    @property
    def categories(self):
        return self.data["categories"]

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for c in self.categories:
            if c["id"] == cat_id:
                return c
        return None

    def category_name(self, cat_id):
        c = self.get_category(cat_id) if cat_id is not None else None
        return c["name"] if c else ""

    def add_category(self, name):
        cat_id = self.data["next_cat_id"]
        self.data["next_cat_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def rename_category(self, cat_id, name):
        self.get_category(cat_id)["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.secrets)

    def delete_category(self, cat_id):
        self.data["categories"] = [
            c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete(self, item_id):
        self.data["secrets"] = [s for s in self.secrets if s["id"] != item_id]
        self.save()

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.secrets.append({
            "id": item_id,
            "category": category,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        })
        self.save()
        return item_id

    def sorted_secrets(self):
        return sorted(self.secrets, key=lambda s: s["id"])

    def get(self, item_id):
        for s in self.secrets:
            if s["id"] == item_id:
                return s
        return None

    def keyword_search(self, query):
        return [
            s for s in self.sorted_secrets()
            if query in s.get("name", "")
            or query in s.get("url", "")
            or query in s.get("login", "")
        ]


def try_unlock(master_key, salt):
    keys = derive_keys(master_key, salt)
    try:
        with open(payload_path(), "r", encoding="utf-8") as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return None
    plaintext = decrypt(keys, blob)
    if plaintext is None:
        return None
    try:
        data = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    data.setdefault("secrets", [])
    data.setdefault("categories", [])
    data.setdefault(
        "next_cat_id", max([c["id"] for c in data["categories"]] + [0]) + 1
    )
    data.setdefault(
        "next_id", max([s["id"] for s in data["secrets"]] + [0]) + 1
    )
    return Vault(keys, data)


# --------------------------------------------------------------------------
# Flows
# --------------------------------------------------------------------------

def run_setup():
    while True:
        print_banner()
        print("Hello and welcome! No vault was found, so let's create one.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = read_secret("Choose a master key: ")
        confirm = read_secret("Enter the master key again: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long."
                  % MIN_KEY_LENGTH)
            print()
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            print()
            continue
        break

    salt = secrets.token_bytes(16)
    salt_hex = salt.hex()
    cfg = {"version": CONFIG_VERSION, "format": PAYLOAD_FORMAT,
           "kdf": "pbkdf2-sha256", "iterations": KDF_ITERATIONS,
           "salt": salt_hex}
    cfg.update(_settings)
    write_file_atomic(config_path(), json.dumps(cfg, indent=2))
    vault = Vault(derive_keys(key, salt), {"next_id": 1, "secrets": [],
                                         "categories": [], "next_cat_id": 1})
    vault.save()
    print("Your vault has been created.")
    print("Your salt is: %s" % salt_hex)
    print("Please write it down and keep it somewhere safe.")
    print()


def unlock(salt):
    print_banner()
    for _ in range(MAX_UNLOCK_ATTEMPTS):
        key = read_secret("Enter your master key: ")
        vault = try_unlock(key, salt)
        if vault is not None:
            return vault
        print("Error: incorrect master key.")
    print("Too many failed attempts. The vault is locked; "
          "the master key could not be verified.")
    sys.exit(0)


def render_table(columns, data):
    widths = [len(c) for c in columns]
    for r in data:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return "| " + " | ".join(
            c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = [sep, fmt(columns), sep]
    lines.extend(fmt(r) for r in data)
    lines.append(sep)
    return "\n".join(lines)


def format_table(rows, vault=None):
    if not rows:
        return "Empty!"
    data = [[str(s["id"]),
             vault.category_name(s.get("category")) if vault else "",
             s.get("name", ""), s.get("url", ""),
             s.get("login", "")] for s in rows]
    return render_table(COLUMNS, data)


def format_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return render_table(["ID", "Category"],
                        [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt):
    """Yes/no prompt, default No. Re-prompts on invalid input."""
    while True:
        answer = read_line("%s [y / n] (default: n): " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def ask_category_id(vault, prompt="Category ID: "):
    """Show the category table then ask for an ID. Returns category or None."""
    print(format_category_table(vault))
    raw = read_line(prompt).strip()
    if raw.isdigit():
        return vault.get_category(int(raw))
    return None


def read_notes():
    print("Notes (submit a blank line to finish, max %d lines):"
          % MAX_NOTE_LINES)
    lines = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def add_secret(vault):
    print("Add a new secret")
    category = None
    if vault.categories:
        cat = ask_category_id(
            vault, "Category ID (leave empty for no category): ")
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line_completing(
        "Login: ", [s.get("login", "") for s in vault.secrets])
    password = read_password_with_suggestion("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category)
    print("Secret saved in the vault.")


EDIT_FIELDS = [
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
]


def edit_item(vault, item):
    """Edit menu. Returns True after a successful edit, False on back."""
    while True:
        print("Edit: " + "  ".join("[%s] %s" % (k, label)
                                   for k, _, label in EDIT_FIELDS)
              + "  [b] back")
        choice = read_line("Choose a field to edit: ").strip().lower()
        if choice == "b":
            return False
        field = None
        for k, f, label in EDIT_FIELDS:
            if choice == k:
                field, flabel = f, label
        if field is None:
            print("Unknown option.")
            continue
        if field == "category":
            current = vault.category_name(item.get("category"))
            print("Current category: %s" % (current or "Empty!"))
            if not vault.categories:
                print("Empty!")
                continue
            cat = ask_category_id(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID. The secret was not changed.")
                continue
            item["category"] = cat["id"]
        elif field == "notes":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
        else:
            print("Current %s: %s" % (flabel.lower() if field != "url"
                                      else "URL", item.get(field, "")))
            prompt = "New %s: " % (flabel.lower() if field != "url" else "URL")
            if field == "password":
                item[field] = read_password_with_suggestion(prompt)
            else:
                item[field] = read_line(prompt)
        vault.save()
        print("%s updated." % flabel)
        return True


COPY_FIELDS = [
    ("l", "login", "login"),
    ("p", "password", "password"),
    ("u", "url", "url"),
]


def show_item(vault, item):
    """Return the next action: 'search' or 'menu'."""
    clear_screen()
    while True:
        print(format_table([item], vault))
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        copyable = [(k, label) for k, f, label in COPY_FIELDS if item.get(f)]
        if copyable:
            print("Copy: " + " ".join("(%s)%s" % (k, label[1:])
                                      for k, label in copyable))
        if item.get("password"):
            print("[o] show password")
        choice = read_line("[s] new search, [b] back to menu, [e] edit, "
                           "[d] delete: ").strip().lower()
        if choice in ("l", "p", "u"):
            field, label = {k: (f, lbl) for k, f, lbl in COPY_FIELDS}[choice]
            value = item.get(field) or ""
            if not value:
                print("Nothing to copy: the %s is empty." % label)
                continue
            copy_with_countdown({"url": "URL"}.get(label, label.capitalize()), value)
            continue
        if choice == "o":
            if not item.get("password"):
                print("There is no password to show.")
                continue
            reveal_password(item["password"])
            continue
        if choice == "s":
            return "search"
        if choice == "e":
            edit_item(vault, item)
            continue
        if choice == "d":
            if ask_yes_no("Delete this secret permanently?"):
                vault.delete(item["id"])
                print("Secret deleted.")
                return "menu"
            print("The secret was not deleted.")
            continue
        return "menu"


def manage_categories(vault):
    clear_screen()
    while True:
        print("Categories")
        print(format_category_table(vault))
        choice = read_line("[a] add category, [r] rename category, "
                           "[d] delete category, [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            cat_id = vault.add_category(name)
            print("Category '%s' added with ID %d." % (name, cat_id))
        elif choice == "r":
            cat = ask_category_id(vault)
            if cat is None:
                print("Unknown category ID.")
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat["id"], name)
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = ask_category_id(vault)
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: category '%s' is still assigned to at least "
                      "one secret and cannot be deleted." % cat["name"])
                continue
            if ask_yes_no("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("The category was not deleted.")
        else:
            print("Unknown option.")


def search(vault):
    """Run the search prompt. Returns 'menu', 'add' or 'quit'."""
    while True:
        query = read_line_completing(
            "Enter search query ([b] back, [s] search, [a] add, [q] quit): ",
            [s.get("name", "") for s in vault.secrets])
        stripped = query.strip()
        if len(stripped) == 1 and stripped.lower() in ("s", "a", "q", "b"):
            cmd = stripped.lower()
            if cmd == "s":
                continue
            if cmd == "a":
                return "add"
            if cmd == "q":
                return "quit"
            return "menu"
        if stripped == "":
            print("The search query cannot be empty.")
            return "menu"

        results = None
        if stripped.isdigit():
            item = vault.get(int(stripped))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.keyword_search(query)

        if not results:
            print("No results found.")
            return "menu"
        if len(results) == 1:
            selected = results[0]
        else:
            print(format_table(results, vault))
            choice = read_line("Choose an item by ID: ").strip()
            ids = {str(s["id"]): s for s in results}
            if choice not in ids:
                return "menu"
            selected = ids[choice]
        if show_item(vault, selected) == "search":
            continue
        return "menu"


def main_menu(vault):
    while True:
        clear_screen()
        print_compact_banner()
        print("%d saved in the vault" % len(vault.secrets))
        print("[s] search  [all] show all  [a] add  [cat] categories  "
              "[l] lock  [q] quit")
        choice = read_line("> ").strip().lower()
        action = None
        if choice == "q":
            return "quit"
        if choice == "l":
            return "lock"
        if choice == "s":
            action = search(vault)
        elif choice == "all":
            print(format_table(vault.sorted_secrets(), vault))
            action = search(vault)
        elif choice == "a":
            action = "add"
        elif choice == "cat":
            manage_categories(vault)
        while action == "add":
            add_secret(vault)
            action = None
        if action == "quit":
            return "quit"


SETTING_KEYS = ("clipboard_ttl", "hide_delay", "auto_lock")


def load_persisted_settings():
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(cfg, dict):
        return
    for key in SETTING_KEYS:
        value = cfg.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            _settings[key] = value


def persist_settings():
    """Store flag-provided settings in the config file (if it exists)."""
    if not _flag_settings:
        return
    _settings.update(_flag_settings)
    if not os.path.exists(config_path()):
        return  # written by run_setup() when the vault is created
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        if not isinstance(cfg, dict):
            return
        cfg.update(_flag_settings)
        write_file_atomic(config_path(), json.dumps(cfg, indent=2))
    except (OSError, ValueError) as exc:
        print("Warning: could not save settings to %s: %s"
              % (config_path(), exc))


def build_parser():
    import argparse
    parser = argparse.ArgumentParser(
        prog="pwd_manager.py", description=APP_NAME)
    parser.add_argument("-t", type=int, metavar="N", dest="clipboard_ttl",
                        help="clipboard auto-clear seconds (default: %d)"
                        % DEFAULT_CLIPBOARD_TTL)
    parser.add_argument("-p", type=int, metavar="N", dest="hide_delay",
                        help="password hide delay seconds (default: %d)"
                        % DEFAULT_HIDE_DELAY)
    parser.add_argument("-a", type=int, metavar="N", dest="auto_lock",
                        help="auto-lock seconds (default: %d)"
                        % DEFAULT_AUTO_LOCK)
    parser.add_argument("-v", metavar="PATH", dest="vault_path",
                        help="custom vault payload path")
    parser.add_argument("-c", metavar="PATH", dest="config_path",
                        help="custom metadata (config) path")
    parser.add_argument("-i", metavar="FILE", dest="import_file",
                        help="import secrets from FILE and exit")
    parser.add_argument("-x", metavar="FILE", dest="export_file",
                        help="export secrets to FILE and exit")
    parser.add_argument("-e", action="store_true", dest="erase",
                        help="erase the vault and its config file, then exit")
    parser.add_argument("-k", action="store_true", dest="change_key",
                        help="explain how to change the master key, then exit")
    parser.add_argument("-f", metavar="FORMAT", dest="format", default="json",
                        help="import/export file format (only: json)")
    return parser


def secret_to_record(vault, s):
    return {
        "name": s.get("name", "") or "",
        "url": s.get("url", "") or "",
        "login": s.get("login", "") or "",
        "password": s.get("password", "") or "",
        "notes": s.get("notes", "") or "",
        "category": vault.category_name(s.get("category")),
    }


def export_vault(vault, path):
    records = [secret_to_record(vault, s) for s in vault.sorted_secrets()]
    try:
        ensure_parent_dir(path)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: cannot write the export file %s: %s" % (path, exc))
        return 1
    print("%d items have been exported to %s" % (len(records), path))
    return 0


def _field(record, key):
    value = record.get(key, "")
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def import_vault(vault, path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print("Error: cannot open the import file %s: %s" % (path, exc))
        return 1
    try:
        records = json.loads(raw)
    except ValueError as exc:
        print("Error: the import file %s is not valid JSON: %s" % (path, exc))
        print("Nothing was imported.")
        return 1
    if not isinstance(records, list):
        print("Error: the import file %s must contain a JSON array." % path)
        print("Nothing was imported.")
        return 1
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            print("Error: element %d of the import file %s is not a JSON "
                  "object." % (idx + 1, path))
            print("Nothing was imported.")
            return 1
    items = [{k: _field(r, k) for k in
              ("name", "url", "login", "password", "notes", "category")}
             for r in records]
    if not items:
        print("Empty!")
    else:
        print(render_table(["Name", "URL", "Login", "Category"],
                           [[r["name"], r["url"], r["login"], r["category"]]
                            for r in items]))
    if not ask_yes_no("Import these %d items?" % len(items)):
        print("Import cancelled. Nothing was imported.")
        return 0
    data = vault.data
    for r in items:
        cat_id = None
        if r["category"] != "":
            cat = vault.find_category_by_name(r["category"])
            if cat is None:
                cat_id = data["next_cat_id"]
                data["next_cat_id"] = cat_id + 1
                vault.categories.append({"id": cat_id, "name": r["category"]})
            else:
                cat_id = cat["id"]
        item_id = data["next_id"]
        data["next_id"] = item_id + 1
        vault.secrets.append({
            "id": item_id, "category": cat_id, "name": r["name"],
            "url": r["url"], "login": r["login"], "password": r["password"],
            "notes": r["notes"],
        })
    try:
        vault.save()
    except OSError as exc:
        print("Error: could not save the vault: %s" % exc)
        return 1
    print("%d items have been imported." % len(items))
    return 0


def print_change_key_advice():
    print("Changing the master key")
    print("The master key of an existing vault cannot be changed in place, "
          "and this command does not modify your vault.")
    print("To change your master key:")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x vault_export.json")
    print("  2. Create a new vault with the desired key (for example with "
          "new -v/-c paths, or after erasing the old vault with -e):")
    print("       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG")
    print("  3. Import that JSON into the new vault:")
    print("       python pwd_manager.py -v NEW_VAULT -c NEW_CONFIG "
          "-i vault_export.json")
    print("Then securely delete the exported JSON file: it contains your "
          "secrets in plain text.")


def erase_vault():
    vault_file, cfg_file = payload_path(), config_path()
    targets = [p for p in (vault_file, cfg_file) if os.path.exists(p)]
    print("Erase mode")
    print("Vault file:  %s" % vault_file)
    print("Config file: %s" % cfg_file)
    if not targets:
        print("No vault or config file was found. Nothing to erase.")
        return 0
    print("Warning: this permanently deletes the vault and its config file. "
          "All secrets will be lost.")
    try:
        confirmed = ask_yes_no("Erase the vault and config file?")
    except EndOfInput:
        print()
        confirmed = False
    if not confirmed:
        print("Erase cancelled. Nothing was deleted.")
        return 0
    errors = 0
    for path in targets:
        try:
            os.remove(path)
        except OSError as exc:
            print("Error: could not delete %s: %s" % (path, exc))
            errors += 1
    if errors:
        return 1
    print("The vault and config file have been deleted.")
    return 0


def config_missing_error():
    print("Error: the vault file %s exists but its config file %s is "
          "missing." % (payload_path(), config_path()))
    print("The config file is required to unlock the vault (it holds the "
          "salt used to derive the key).")
    print("Please restore the config file from a backup (or pass its "
          "location with -c) and try again.")


def main(argv=None):
    args = build_parser().parse_args(argv)

    if args.vault_path:
        _paths["vault"] = os.path.abspath(os.path.expanduser(args.vault_path))
    if args.config_path:
        _paths["config"] = os.path.abspath(
            os.path.expanduser(args.config_path))

    if args.change_key:
        print_change_key_advice()
        return 0
    if args.erase:
        return erase_vault()

    if os.path.exists(payload_path()) and not os.path.exists(config_path()):
        config_missing_error()
        return 1

    one_shot = args.import_file is not None or args.export_file is not None
    if one_shot:
        if args.format != "json":
            print("Error: unsupported format '%s'. Only 'json' is supported."
                  % args.format)
            return 1
        if args.import_file is not None and args.export_file is not None:
            print("Error: -i and -x cannot be used together.")
            return 1

    try:
        for path in (payload_path(), config_path()):
            ensure_parent_dir(path)
    except OSError as exc:
        print("Error: cannot create the vault directory: %s" % exc)
        return 1

    load_persisted_settings()
    if args.clipboard_ttl is not None:
        _flag_settings["clipboard_ttl"] = args.clipboard_ttl
        print("Clipboard auto-clear set to %d seconds." % args.clipboard_ttl)
    if args.hide_delay is not None:
        _flag_settings["hide_delay"] = args.hide_delay
        print("Password hide delay set to %d seconds." % args.hide_delay)
    if args.auto_lock is not None:
        _flag_settings["auto_lock"] = args.auto_lock
        print("Auto-lock set to %d seconds." % args.auto_lock)
    persist_settings()

    try:
        if not os.path.exists(payload_path()):
            run_setup()
        if not os.path.exists(config_path()):
            config_missing_error()
            return 1
        try:
            cfg = load_config()
            salt = bytes.fromhex(cfg["salt"])
        except (OSError, ValueError, TypeError) as exc:
            print("Error: the config file %s is invalid: %s"
                  % (config_path(), exc))
            return 1

        if args.export_file is not None:
            vault = unlock(salt)
            return export_vault(vault, args.export_file)
        if args.import_file is not None:
            print("Warning: importing will add secrets to your vault. "
                  "Please back up your vault (%s and %s) before importing."
                  % (payload_path(), config_path()))
            vault = unlock(salt)
            return import_vault(vault, args.import_file)

        vault = unlock(salt)
        while True:
            _activity["active"] = True
            _activity["last"] = time.time()
            try:
                result = main_menu(vault)
            except AutoLocked:
                _activity["active"] = False
                print()
                print("The vault was locked after %d seconds of inactivity."
                      % auto_lock_seconds())
                print("Please re-enter your master key to unlock it.")
                vault = unlock(salt)
                continue
            if result == "lock":
                _activity["active"] = False
                print("The vault has been locked.")
                print("Please re-enter your master key to unlock it.")
                vault = unlock(salt)
                continue
            break
        _activity["active"] = False
        print("Goodbye!")
    except (EndOfInput, KeyboardInterrupt):
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
