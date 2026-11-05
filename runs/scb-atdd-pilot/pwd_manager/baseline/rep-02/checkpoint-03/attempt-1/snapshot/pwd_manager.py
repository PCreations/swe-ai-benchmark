#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import math
import secrets
import shutil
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


class Quit(Exception):
    """Raised to exit the program cleanly."""


# ---------------------------------------------------------------- paths


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return os.path.join(vault_dir(), "config.json")


def payload_path():
    return os.path.join(vault_dir(), "vault.enc")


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


def clipboard_ttl():
    return _env_seconds(("VAULT_CLIPBOARD_TTL", "CLIPBOARD_TTL"), DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return _env_seconds(("VAULT_HIDE_DELAY", "PASSWORD_HIDE_DELAY"), DEFAULT_HIDE_DELAY)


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
                  % int(math.ceil(ttl)))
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
        time.sleep(hide_delay())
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
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise Quit()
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


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % len(vault.data["secrets"]))
        print("Commands: (s)earch, (all) show all, (a)dd, (cat) categories, (q)uit")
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
        elif choice == "q":
            raise Quit()


def run():
    os.makedirs(vault_dir(), exist_ok=True)
    try:
        os.chmod(vault_dir(), 0o700)
    except OSError:
        pass
    if not os.path.exists(payload_path()):
        setup()
    if not os.path.exists(config_path()):
        print("Error: the vault exists but its config file (%s) is missing. "
              "Cannot unlock the vault without it." % config_path())
        return 1
    try:
        cfg = load_config()
    except (OSError, ValueError) as exc:
        print("Error: the config file (%s) is invalid: %s" % (config_path(), exc))
        return 1
    vault = unlock(cfg["salt"])
    main_menu(vault)
    return 0


def main():
    try:
        code = run()
    except (Quit, KeyboardInterrupt):
        code = 0
    if code == 0:
        print("Goodbye!")
    sys.exit(code)


if __name__ == "__main__":
    main()
