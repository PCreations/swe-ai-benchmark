#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import math
import secrets
import shutil
import signal
import string
import subprocess
import sys
import time

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]
CATEGORY_COLUMNS = ["ID", "Category"]
DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5
DEFAULT_AUTO_LOCK = 900
IMPORT_COLUMNS = ["Name", "URL", "Login", "Category"]

# Per-run overrides for file locations (set from command-line flags).
_CUSTOM_PAYLOAD = None
_CUSTOM_CONFIG = None


class Quit(Exception):
    """Raised to exit the program cleanly."""


class LockTimeout(Exception):
    """Raised when the vault stays idle longer than the auto-lock delay."""


# Auto-lock state: when set (seconds > 0), interactive reads time out.
_AUTO_LOCK_SECONDS = 0


def _alarm_handler(signum, frame):
    raise LockTimeout()


def _arm_lock_timer():
    if _AUTO_LOCK_SECONDS and _AUTO_LOCK_SECONDS > 0 and hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, _alarm_handler)
        signal.setitimer(signal.ITIMER_REAL, float(_AUTO_LOCK_SECONDS))
        return True
    return False


def _disarm_lock_timer(armed):
    if armed:
        signal.setitimer(signal.ITIMER_REAL, 0)


# ---------------------------------------------------------------- paths


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    if _CUSTOM_CONFIG:
        return _CUSTOM_CONFIG
    return os.path.join(vault_dir(), "config.json")


def payload_path():
    if _CUSTOM_PAYLOAD:
        return _CUSTOM_PAYLOAD
    return os.path.join(vault_dir(), "vault.enc")


def settings_path():
    return os.path.join(vault_dir(), "settings.json")


def load_settings():
    try:
        with open(settings_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(updates):
    data = load_settings()
    data.update(updates)
    try:
        os.makedirs(vault_dir(), exist_ok=True)
        with open(settings_path(), "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    except OSError as exc:
        print("Warning: the settings could not be saved: %s" % exc)


# ---------------------------------------------------------------- I/O


_readline = None
_READLINE_READY = False


def _setup_readline():
    """Imports readline lazily (interactive use only) and configures completion."""
    global _READLINE_READY, _readline
    if _READLINE_READY:
        return
    _READLINE_READY = True
    try:
        import readline as _rl
        _readline = _rl
    except ImportError:  # pragma: no cover - platform without readline
        return
    try:
        # Complete against the whole line so names with spaces, @, #, ? work.
        _readline.set_completer_delims("")
        if "libedit" in (_readline.__doc__ or ""):
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
    except Exception:
        pass


def _make_completer(candidates):
    options = sorted(set(c for c in candidates if c))
    state_cache = {"text": None, "matches": []}

    def completer(text, state):
        try:
            prefix, cut = text, 0
            if _readline is not None:
                # Match against the whole line up to the cursor, even if the
                # readline library split the line on word delimiters.
                buf = _readline.get_line_buffer()
                beg, end = _readline.get_begidx(), _readline.get_endidx()
                if 0 <= beg <= end <= len(buf) and buf[beg:end] == text:
                    prefix, cut = buf[:end], beg
            if state == 0 or state_cache["text"] != text:
                state_cache["text"] = text
                matches = [o for o in options if o.startswith(prefix)]
                if not matches:
                    low = prefix.lower()
                    matches = [o for o in options if o.lower().startswith(low)]
                # Readline replaces only `text`; strip what precedes it.
                matches = [m[cut:] for m in matches]
                state_cache["matches"] = matches
            matches = state_cache["matches"]
            return matches[state] if state < len(matches) else None
        except Exception:
            return None

    return completer


def read_line(prompt="", completions=None):
    armed = _arm_lock_timer()
    try:
        return _read_line(prompt, completions)
    finally:
        _disarm_lock_timer(armed)


def _read_line(prompt="", completions=None):
    if sys.stdin.isatty() and sys.stdout.isatty():
        _setup_readline()
        if _readline is not None:
            _readline.set_completer(_make_completer(completions) if completions else None)
        try:
            line = input(prompt)
        except EOFError:
            sys.stdout.write("\n")
            raise Quit()
        finally:
            if _readline is not None:
                _readline.set_completer(None)
                try:
                    _readline.clear_history()
                except Exception:
                    pass
        return line.rstrip("\r\n")
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        sys.stdout.write("\n")
        raise Quit()
    return line.rstrip("\r\n")


# ---------------------------------------------------------------- clipboard


class ClipboardUnavailable(Exception):
    pass


def _clip_commands():
    """Returns (copy_cmd, paste_cmd) lists or None."""
    which = shutil.which
    if which("pbcopy"):
        return ["pbcopy"], (["pbpaste"] if which("pbpaste") else None)
    if os.environ.get("WAYLAND_DISPLAY") and which("wl-copy"):
        return ["wl-copy"], (["wl-paste", "-n"] if which("wl-paste") else None)
    if which("xclip"):
        return (["xclip", "-selection", "clipboard"],
                ["xclip", "-selection", "clipboard", "-o"])
    if which("xsel"):
        return ["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--output"]
    if which("wl-copy"):
        return ["wl-copy"], (["wl-paste", "-n"] if which("wl-paste") else None)
    if which("clip.exe"):
        return ["clip.exe"], None
    return None


def clipboard_copy(text):
    cmds = _clip_commands()
    if cmds is not None:
        try:
            proc = subprocess.run(cmds[0], input=text.encode("utf-8"),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=5)
            if proc.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        import pyperclip
        pyperclip.copy(text)
        return
    except Exception:
        pass
    raise ClipboardUnavailable()


def clipboard_paste():
    """Returns current clipboard text, or None if it cannot be read."""
    cmds = _clip_commands()
    if cmds is not None and cmds[1] is not None:
        try:
            proc = subprocess.run(cmds[1], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=5)
            if proc.returncode == 0:
                return proc.stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        import pyperclip
        return pyperclip.paste()
    except Exception:
        return None


def _env_seconds(names, default):
    for n in names:
        v = os.environ.get(n)
        if v:
            try:
                f = float(v)
                if f >= 0:
                    return f
            except ValueError:
                pass
    return default


def _setting(key, env_names, default):
    value = load_settings().get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return _env_seconds(env_names, default)


def clipboard_ttl():
    return _setting("clipboard_ttl", ("VAULT_CLIPBOARD_TTL", "CLIPBOARD_TTL"),
                    DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return _setting("hide_delay", ("VAULT_HIDE_DELAY", "PASSWORD_HIDE_DELAY"),
                    DEFAULT_HIDE_DELAY)


def auto_lock_delay():
    return _setting("auto_lock", ("VAULT_AUTO_LOCK",), DEFAULT_AUTO_LOCK)


def clear_clipboard_if_unchanged(copied):
    current = clipboard_paste()
    if current is not None and current.rstrip("\r\n") != copied.rstrip("\r\n"):
        print("The clipboard was changed by another application: it was left untouched.")
        return
    try:
        clipboard_copy("")
        print("The clipboard has been cleared.")
    except ClipboardUnavailable:
        print("Error: the clipboard could not be cleared.")


def copy_with_countdown(label, value):
    try:
        clipboard_copy(value)
    except ClipboardUnavailable:
        print("Error: no clipboard mechanism is available; the %s was not copied." % label)
        return
    ttl = clipboard_ttl()
    print("The %s has been copied to the clipboard." % label)
    tty = sys.stdout.isatty()
    try:
        remaining = ttl
        if tty:
            while remaining > 0:
                sys.stdout.write("\rThe clipboard will be cleared in %d seconds "
                                 "(Ctrl-C to clear now)... " % int(math.ceil(remaining)))
                sys.stdout.flush()
                step = min(1.0, remaining)
                time.sleep(step)
                remaining -= step
            sys.stdout.write("\n")
        else:
            print("The clipboard will be cleared in %d seconds (Ctrl-C to clear now)..."
                  % max(0, int(math.ceil(ttl))))
            sys.stdout.flush()
            if ttl > 0:
                time.sleep(ttl)
    except KeyboardInterrupt:
        sys.stdout.write("\n")
    clear_clipboard_if_unchanged(value)


def mask_for(password):
    n = 10
    if len(password) == n:
        n = 14
    return "*" * n


def show_password(password):
    tty = sys.stdout.isatty()
    print("Password: %s" % password)
    sys.stdout.flush()
    try:
        time.sleep(max(0, hide_delay()))
    except KeyboardInterrupt:
        pass
    if tty:
        sys.stdout.write("\033[1A\r\033[2K")
    print("Password: %s" % mask_for(password))
    print("The password has been hidden.")


def generate_password(length=20):
    alphabet = string.ascii_letters + string.digits + "!#$%&*+-=?@^_"
    while True:
        pwd = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pwd) and any(c.isupper() for c in pwd)
                and any(c.isdigit() for c in pwd) and any(not c.isalnum() for c in pwd)):
            return pwd


_LAST_SUGGESTION = None


def suggest_password():
    global _LAST_SUGGESTION
    while True:
        pwd = generate_password()
        if pwd != _LAST_SUGGESTION:
            break
    _LAST_SUGGESTION = pwd
    print("Suggested password (randomly generated password): %s" % pwd)
    return pwd


def read_hidden(prompt):
    if sys.stdin.isatty():
        armed = _arm_lock_timer()
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise Quit()
        finally:
            _disarm_lock_timer(armed)
    return read_line(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner():
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner():
    print("--- Vault Password Manager ---")


# ---------------------------------------------------------------- crypto


def derive_key(master_key, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt.encode("utf-8"),
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data
        data.setdefault("next_id", 1)
        data.setdefault("secrets", [])
        data.setdefault("categories", [])
        data.setdefault("next_cat_id", 1)

    @classmethod
    def create(cls, master_key, salt):
        vault = cls(Fernet(derive_key(master_key, salt)),
                    {"next_id": 1, "secrets": [], "next_cat_id": 1, "categories": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master_key, salt):
        fernet = Fernet(derive_key(master_key, salt))
        with open(payload_path(), "rb") as fh:
            token = fh.read()
        try:
            data = json.loads(fernet.decrypt(token).decode("utf-8"))
        except (InvalidToken, ValueError):
            return None
        return cls(fernet, data)

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        tmp = payload_path() + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(token)
        os.replace(tmp, payload_path())
        try:
            os.chmod(payload_path(), 0o600)
        except OSError:
            pass

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def add(self, name, url, login, password, notes, category_id=None):
        sid = self.data["next_id"]
        self.data["next_id"] = sid + 1
        self.data["secrets"].append(
            {"id": sid, "name": name, "url": url, "login": login,
             "password": password, "notes": notes, "category_id": category_id}
        )
        self.save()
        return sid

    def delete(self, sid):
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != sid]
        self.save()

    # categories
    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cid):
        for c in self.data["categories"]:
            if c["id"] == cid:
                return c
        return None

    def category_name(self, cid):
        c = self.get_category(cid) if cid is not None else None
        return c["name"] if c else ""

    def add_category(self, name):
        cid = self.data["next_cat_id"]
        self.data["next_cat_id"] = cid + 1
        self.data["categories"].append({"id": cid, "name": name})
        self.save()
        return cid

    def category_in_use(self, cid):
        return any(s.get("category_id") == cid for s in self.data["secrets"])

    def delete_category(self, cid):
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cid]
        self.save()

    def get(self, sid):
        for s in self.data["secrets"]:
            if s["id"] == sid:
                return s
        return None

    def search(self, query):
        return [s for s in self.secrets
                if query in s["name"] or query in s["url"] or query in s["login"]]


# ---------------------------------------------------------------- config


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if not isinstance(cfg, dict) or not cfg.get("salt"):
        raise ValueError("config missing salt")
    return cfg


def write_config(salt):
    with open(config_path(), "w", encoding="utf-8") as fh:
        json.dump({"version": CONFIG_VERSION, "format": "fernet-pbkdf2-sha256",
                   "iterations": KDF_ITERATIONS, "salt": salt}, fh, indent=2)
    try:
        os.chmod(config_path(), 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------- display


def _render(columns, data):
    widths = [max(len(columns[i]), *(len(r[i]) for r in data)) for i in range(len(columns))]

    def fmt(cells):
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(columns))
    print("  ".join("-" * w for w in widths))
    for r in data:
        print(fmt(r))


def print_table(rows, vault=None):
    if not rows:
        print("Empty!")
        return
    data = [[str(s["id"]),
             vault.category_name(s.get("category_id")) if vault is not None else "",
             s["name"], s["url"], s["login"]] for s in rows]
    _render(COLUMNS, data)


def print_category_table(vault):
    cats = vault.categories
    if not cats:
        print("Empty!")
        return
    _render(CATEGORY_COLUMNS, [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt):
    """Yes/no prompt with default No; re-prompts on invalid input."""
    while True:
        ans = read_line("%s [y / n]: " % prompt).strip().lower()
        if ans == "y":
            return True
        if ans in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print("Notes (submit a blank line to finish, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        line = read_line("> ")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def pick_category(vault, prompt):
    """Shows the category table right before asking for an ID. Returns category or None."""
    print_category_table(vault)
    raw = read_line(prompt).strip()
    if raw.isdigit():
        return vault.get_category(int(raw))
    return None


# ---------------------------------------------------------------- flows


def setup():
    banner()
    print("Hello and welcome to Vault, your password manager!")
    while True:
        print("Please choose a master key. It must be at least %d characters long." % MIN_KEY_LENGTH)
        key = read_hidden("Master key: ")
        confirm = read_hidden("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long. Please try again."
                  % MIN_KEY_LENGTH)
            continue
        if key != confirm:
            print("Error: the master keys do not match. Please try again.")
            continue
        break
    salt = secrets.token_hex(16)
    write_config(salt)
    Vault.create(key, salt)
    print("Your vault has been created.")
    print("Your config salt is: %s" % salt)
    print("Please write it down and keep it in a safe place: "
          "you will need it to recover your vault.")


def unlock(salt):
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_hidden("Please enter your master key: ")
        vault = Vault.open(key, salt)
        if vault is not None:
            return vault
        print("Error: invalid master key (attempt %d of %d)." % (attempt, MAX_ATTEMPTS))
    print("Too many failed attempts: your vault is locked. "
          "The master key could not be verified.")
    raise Quit()


def add_secret(vault):
    print("Add a new secret")
    category_id = None
    if vault.categories:
        cat = pick_category(vault, "Category ID (leave empty for none): ")
        if cat is not None:
            category_id = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    logins = [x.get("login", "") for x in vault.data["secrets"]]
    login = read_line("Login: ", completions=logins)
    suggest_password()
    password = read_hidden("Password: ")
    notes = read_notes()
    sid = vault.add(name, url, login, password, notes, category_id)
    print("The secret has been saved (item #%d)." % sid)


EDIT_FIELDS = {
    "c": "category", "category": "category",
    "n": "name", "name": "name",
    "u": "url", "url": "url",
    "l": "login", "login": "login",
    "p": "password", "password": "password",
    "o": "notes", "notes": "notes",
}


def edit_secret(vault, secret):
    """Edit menu. Returns after a successful edit or when the user goes back."""
    while True:
        print()
        choice = read_line("Edit: (c)ategory, (n)ame, (u)rl, (l)ogin, (p)assword, "
                           "n(o)tes, (b)ack: ").strip().lower()
        if choice in ("b", "back", ""):
            return
        if choice == "q":
            raise Quit()
        field = EDIT_FIELDS.get(choice)
        if field is None:
            print("Unknown option.")
            continue
        if field == "category":
            current = vault.category_name(secret.get("category_id"))
            print("Current category: %s" % (current if current else "Empty!"))
            if not vault.categories:
                print_category_table(vault)
                continue
            cat = pick_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID: the secret was not changed.")
                return
            secret["category_id"] = cat["id"]
        elif field == "password":
            print("Current password: %s" % secret.get("password", ""))
            suggest_password()
            secret["password"] = read_hidden("New password: ")
        elif field == "notes":
            print("Current notes:")
            print(secret.get("notes") or "Empty!")
            secret["notes"] = read_notes()
        else:
            label = {"name": "Name", "url": "URL", "login": "Login"}[field]
            print("Current %s: %s" % (label, secret.get(field, "")))
            secret[field] = read_line("New %s: " % label)
        vault.save()
        print("The %s has been updated." % field)
        return


COPY_FIELDS = {"l": ("login", "login"), "p": ("password", "password"), "u": ("url", "URL")}


def item_prompt(secret):
    prompt = "Choose: (s)earch again, (b)ack to menu, (e)dit, (d)elete"
    copies = []
    if secret.get("login"):
        copies.append("(l)ogin")
    if secret.get("password"):
        copies.append("(p)assword")
    if secret.get("url"):
        copies.append("(u)rl")
    if copies:
        prompt += " | Copy: " + ", ".join(copies)
    if secret.get("password"):
        prompt += " | (o) show password"
    return prompt + ": "


def pause():
    """On a terminal, keep messages visible before the item view redraws."""
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            time.sleep(1)
        except KeyboardInterrupt:
            pass


def item_view(vault, secret):
    """Returns 'search' or 'menu'."""
    while True:
        clear_screen()
        print_table([secret], vault)
        if secret.get("notes"):
            print()
            print("Notes:")
            print(secret["notes"])
        print()
        choice = read_line(item_prompt(secret)).strip().lower()
        if choice == "s":
            return "search"
        if choice == "q":
            raise Quit()
        if choice == "e":
            edit_secret(vault, secret)
            continue
        if choice == "d":
            if confirm("Are you sure you want to delete this secret?"):
                vault.delete(secret["id"])
                print("The secret has been deleted.")
                return "menu"
            print("The secret was not deleted.")
            continue
        if choice in COPY_FIELDS:
            field, label = COPY_FIELDS[choice]
            value = secret.get(field) or ""
            if not value:
                print("There is nothing to copy: the %s is empty." % label)
                pause()
                continue
            copy_with_countdown(label, value)
            pause()
            continue
        if choice == "o":
            pwd = secret.get("password") or ""
            if not pwd:
                print("There is no password to show.")
                pause()
                continue
            show_password(pwd)
            continue
        return "menu"


def category_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print_category_table(vault)
        print()
        choice = read_line("Choose: (a) add category, (r) rename category, "
                           "(d) delete category, (b) back: ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise Quit()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            cid = vault.add_category(name)
            print("The category '%s' has been added (ID %d)." % (name, cid))
        elif choice == "r":
            cat = pick_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print("The category '%s' has been renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = pick_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: the category '%s' is still assigned to at least one secret "
                      "and cannot be deleted." % cat["name"])
                continue
            if confirm("Are you sure you want to delete the category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("The category '%s' has been deleted." % cat["name"])
            else:
                print("The category was not deleted.")


def search(vault):
    """Runs the search prompt; loops while the user requests new searches."""
    while True:
        names = [x.get("name", "") for x in vault.data["secrets"]]
        query = read_line("Enter a search query (or s/a/b/q): ", completions=names)
        q = query.strip()
        low = q.lower()
        if len(q) == 1 and low in ("s", "a", "q", "b"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "q":
                raise Quit()
            return  # b
        if q == "":
            print("The search query cannot be empty.")
            return
        results = None
        if q.isdigit():
            found = vault.get(int(q))
            if found is not None:
                results = [found]
        if results is None:
            results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            pick = read_line("Select a result by ID: ").strip()
            selected = None
            for s in results:
                if pick == str(s["id"]):
                    selected = s
                    break
            if selected is None:
                return
        if item_view(vault, selected) == "search":
            continue
        return


def lock_vault(salt):
    """Locks the vault and runs the unlock flow again; returns the reopened vault."""
    global _AUTO_LOCK_SECONDS
    saved = _AUTO_LOCK_SECONDS
    _AUTO_LOCK_SECONDS = 0  # no auto-lock while the vault is locked
    try:
        return unlock(salt)
    finally:
        _AUTO_LOCK_SECONDS = saved


def main_menu(vault, salt=None):
    global _AUTO_LOCK_SECONDS
    if salt is None:
        salt = load_config()["salt"]
    while True:
        lock_after = auto_lock_delay()
        _AUTO_LOCK_SECONDS = lock_after if lock_after > 0 else 0
        try:
            clear_screen()
            compact_banner()
            print("%d saved in the vault" % len(vault.data["secrets"]))
            print("Commands: (s)earch, (all) show all, (a)dd, (cat) categories, "
                  "(l)ock, (q)uit")
            choice = read_line("> ").strip().lower()
            if choice == "s":
                search(vault)
            elif choice == "cat":
                category_menu(vault)
            elif choice == "all":
                print_table(vault.secrets, vault)
                search(vault)
            elif choice == "a":
                add_secret(vault)
            elif choice == "l":
                print()
                print("The vault has been locked.")
                vault = lock_vault(salt)
            elif choice == "q":
                raise Quit()
        except LockTimeout:
            print()
            print("The vault has been locked after %d seconds of inactivity. "
                  "Please re-authenticate." % int(lock_after))
            sys.stdout.flush()
            vault = lock_vault(salt)


def _str_field(record, key):
    value = record.get(key, "")
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def export_vault(vault, path):
    records = [{
        "name": s.get("name", ""),
        "url": s.get("url", ""),
        "login": s.get("login", ""),
        "password": s.get("password", ""),
        "notes": s.get("notes", ""),
        "category": vault.category_name(s.get("category_id")),
    } for s in vault.secrets]
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: could not write the export file %s: %s" % (path, exc))
        return 1
    print("%d items have been exported to %s." % (len(records), path))
    return 0


def import_vault(vault, path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        print("Error: could not open the import file %s: %s" % (path, exc))
        return 1
    try:
        records = json.loads(raw)
    except ValueError as exc:
        print("Error: the import file %s is not valid JSON: %s" % (path, exc))
        return 1
    if not isinstance(records, list):
        print("Error: the import file %s must contain a JSON array." % path)
        return 1
    for idx, rec in enumerate(records, 1):
        if not isinstance(rec, dict):
            print("Error: element #%d of the import file %s is not a JSON object. "
                  "Nothing was imported." % (idx, path))
            return 1
    items = [{k: _str_field(rec, k)
              for k in ("name", "url", "login", "password", "notes", "category")}
             for rec in records]
    if items:
        _render(IMPORT_COLUMNS,
                [[i["name"], i["url"], i["login"], i["category"]] for i in items])
    else:
        print("Empty!")
    if not confirm("Do you want to import these %d items?" % len(items)):
        print("The import was cancelled: nothing has been imported.")
        return 0
    data = vault.data
    by_name = {}
    for c in sorted(data["categories"], key=lambda c: c["id"]):
        by_name.setdefault(c["name"], c["id"])
    for item in items:
        cat_name = item["category"]
        cid = None
        if cat_name.strip():
            cid = by_name.get(cat_name)
            if cid is None:
                cid = data["next_cat_id"]
                data["next_cat_id"] = cid + 1
                data["categories"].append({"id": cid, "name": cat_name})
                by_name[cat_name] = cid
        sid = data["next_id"]
        data["next_id"] = sid + 1
        data["secrets"].append({"id": sid, "name": item["name"], "url": item["url"],
                                "login": item["login"], "password": item["password"],
                                "notes": item["notes"], "category_id": cid})
    vault.save()
    print("%d items have been imported." % len(items))
    return 0


def _ensure_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)


def run(opts=None):
    opts = opts or {}
    os.makedirs(vault_dir(), exist_ok=True)
    try:
        os.chmod(vault_dir(), 0o700)
    except OSError:
        pass
    _ensure_parent(payload_path())
    _ensure_parent(config_path())
    if os.path.exists(payload_path()) and not os.path.exists(config_path()):
        print_missing_config()
        return 1
    if opts.get("import"):
        print("Warning: please back up your vault before importing data.")
    if not os.path.exists(payload_path()):
        setup()
    if not os.path.exists(config_path()):
        print_missing_config()
        return 1
    try:
        cfg = load_config()
    except (OSError, ValueError) as exc:
        print("Error: the config file (%s) is invalid: %s" % (config_path(), exc))
        return 1
    vault = unlock(cfg["salt"])
    if opts.get("export"):
        return export_vault(vault, opts["export"])
    if opts.get("import"):
        return import_vault(vault, opts["import"])
    main_menu(vault, cfg["salt"])
    return 0


def print_missing_config():
    print("Error: the vault file (%s) exists but the config file (%s) is missing. "
          "The config file is required to unlock the vault. "
          "Please restore the config file (for example from a backup) and try again."
          % (payload_path(), config_path()))


def erase_vault():
    vault_file, cfg_file = payload_path(), config_path()
    print("Erase mode: this will permanently delete the vault file (%s) "
          "and the config file (%s)." % (vault_file, cfg_file))
    if not confirm("Are you sure you want to erase the vault?"):
        print("The vault was not erased.")
        return 0
    errors = 0
    for path in (vault_file, cfg_file):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            print("Error: could not delete %s: %s" % (path, exc))
            errors += 1
    if errors:
        return 1
    print("The vault and its config file have been erased.")
    return 0


def print_change_key_advice():
    print("Changing the master key is not supported directly.")
    print("To change your master key:")
    print("  1. Export the current vault to JSON:  python pwd_manager.py -x backup.json")
    print("  2. Create a new vault with the desired master key "
          "(for example with -v NEW_VAULT -c NEW_CONFIG, or after erasing the old one with -e).")
    print("  3. Import that JSON into the new vault:  python pwd_manager.py -i backup.json")
    print("Then delete the exported JSON file: it contains your passwords in clear text.")
    return 0


class ArgError(Exception):
    pass


_INT_FLAGS = {"-t": "clipboard_ttl", "-p": "hide_delay", "-a": "auto_lock"}
_PATH_FLAGS = {"-v": "vault", "-c": "config", "-i": "import", "-x": "export",
               "-f": "format"}
_LONG_ALIASES = {"--clipboard-ttl": "-t", "--hide-delay": "-p", "--auto-lock": "-a",
                 "--vault": "-v", "--config": "-c", "--import": "-i",
                 "--export": "-x", "--format": "-f"}


_BOOL_FLAGS = {"-e": "erase", "-k": "change_key"}
_BOOL_ALIASES = {"--erase": "-e", "--change-key": "-k"}


def parse_args(argv):
    opts = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        value = None
        if _BOOL_ALIASES.get(arg, arg) in _BOOL_FLAGS:
            opts[_BOOL_FLAGS[_BOOL_ALIASES.get(arg, arg)]] = True
            i += 1
            continue
        if arg.startswith("--") and "=" in arg:
            arg, value = arg.split("=", 1)
        arg = _LONG_ALIASES.get(arg, arg)
        if arg not in _INT_FLAGS and arg not in _PATH_FLAGS:
            if len(arg) > 2 and value is None and (arg[:2] in _INT_FLAGS
                                                    or arg[:2] in _PATH_FLAGS):
                arg, value = arg[:2], arg[2:]
            else:
                raise ArgError("unknown option '%s'" % argv[i])
        if value is None:
            if i + 1 >= len(argv):
                raise ArgError("option %s requires a value" % arg)
            i += 1
            value = argv[i]
        if arg in _INT_FLAGS:
            try:
                opts[_INT_FLAGS[arg]] = int(value)
            except ValueError:
                raise ArgError("option %s expects an integer number of seconds, got '%s'"
                               % (arg, value))
        else:
            opts[_PATH_FLAGS[arg]] = value
        i += 1
    return opts


def main(argv=None):
    global _CUSTOM_PAYLOAD, _CUSTOM_CONFIG
    argv = sys.argv[1:] if argv is None else argv
    try:
        opts = parse_args(argv)
    except ArgError as exc:
        print("Error: %s" % exc)
        print("Usage: pwd_manager.py [-t N] [-p N] [-a N] [-v PATH] [-c PATH] "
              "[-i FILE | -x FILE] [-f json] [-e] [-k]")
        sys.exit(2)
    if opts.get("change_key"):
        sys.exit(print_change_key_advice())
    if opts.get("import") and opts.get("export"):
        print("Error: -i and -x cannot be used together.")
        sys.exit(2)
    if opts.get("import") or opts.get("export"):
        fmt = opts.get("format", "json")
        if fmt != "json":
            print("Error: unsupported format '%s': only 'json' is supported." % fmt)
            sys.exit(1)
    if opts.get("vault"):
        _CUSTOM_PAYLOAD = os.path.abspath(os.path.expanduser(opts["vault"]))
    if opts.get("config"):
        _CUSTOM_CONFIG = os.path.abspath(os.path.expanduser(opts["config"]))
    updates = {}
    messages = {
        "clipboard_ttl": "The clipboard auto-clear delay has been set to %d seconds.",
        "hide_delay": "The password hide delay has been set to %d seconds.",
        "auto_lock": "The auto-lock delay has been set to %d seconds.",
    }
    for key in ("clipboard_ttl", "hide_delay", "auto_lock"):
        if key in opts:
            updates[key] = opts[key]
            print(messages[key] % opts[key])
    if updates:
        save_settings(updates)
    if opts.get("erase"):
        try:
            code = erase_vault()
        except (Quit, KeyboardInterrupt):
            code = 0
        sys.exit(code)
    try:
        code = run(opts)
    except (Quit, KeyboardInterrupt):
        code = 0
    if code == 0:
        print("Goodbye!")
    sys.exit(code)


if __name__ == "__main__":
    main()
