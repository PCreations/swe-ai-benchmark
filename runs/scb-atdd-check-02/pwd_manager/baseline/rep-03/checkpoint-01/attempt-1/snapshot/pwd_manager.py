#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
import sys

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
CONFIG_PATH = os.path.join(VAULT_DIR, "config.json")
VAULT_PATH = os.path.join(VAULT_DIR, "vault.enc")

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


# ---------------------------------------------------------------- I/O helpers

def _is_tty():
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def read_line(prompt=""):
    """Read a visible line from stdin; raise QuitProgram on EOF."""
    if _is_tty():
        try:
            return input(prompt)
        except EOFError:
            print()
            raise QuitProgram()
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        print()
        raise QuitProgram()
    return line.rstrip("\r\n")


def read_secret(prompt=""):
    """Read a hidden line when interactive, otherwise read a plain line."""
    if _is_tty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            print()
            raise QuitProgram()
    return read_line(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner():
    line = "=" * 44
    print(line)
    print("          Vault Password Manager")
    print(line)


def compact_banner():
    print("--- Vault Password Manager ---")


# ------------------------------------------------------------------- crypto

def derive_key(master, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


# -------------------------------------------------------------------- vault

class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    def count(self):
        return len(self.items)

    def save(self):
        payload = json.dumps(self.data).encode("utf-8")
        token = self.fernet.encrypt(payload)
        tmp = VAULT_PATH + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(token)
        os.replace(tmp, VAULT_PATH)
        try:
            os.chmod(VAULT_PATH, 0o600)
        except OSError:
            pass

    def add(self, name, url, login, password, notes):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append({
            "id": item_id,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        })
        self.save()
        return item_id

    def sorted_items(self):
        return sorted(self.items, key=lambda it: it["id"])

    def get(self, item_id):
        for it in self.items:
            if it["id"] == item_id:
                return it
        return None

    def search(self, query):
        return [
            it for it in self.sorted_items()
            if query in it.get("name", "")
            or query in it.get("url", "")
            or query in it.get("login", "")
        ]


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    salt = base64.b64decode(cfg["salt"])
    return cfg, salt


def write_config(salt):
    cfg = {
        "version": CONFIG_VERSION,
        "format": "fernet-pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    return cfg


def try_unlock(master, salt, iterations=KDF_ITERATIONS):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=iterations)
    key = base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))
    fernet = Fernet(key)
    with open(VAULT_PATH, "rb") as fh:
        token = fh.read()
    try:
        data = json.loads(fernet.decrypt(token).decode("utf-8"))
    except (InvalidToken, ValueError):
        return None
    data.setdefault("items", [])
    data.setdefault("next_id", max([it["id"] for it in data["items"]] or [0]) + 1)
    return Vault(fernet, data)


# -------------------------------------------------------------------- flows

def run_setup():
    while True:
        banner()
        print("Hello and welcome! No vault was found, so let's create one.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = read_secret("Enter a master key: ")
        confirm = read_secret("Confirm the master key: ")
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
    cfg = write_config(salt)
    vault = Vault(Fernet(derive_key(key, salt)), {"version": CONFIG_VERSION,
                                                  "next_id": 1, "items": []})
    vault.save()
    print("Your vault has been created.")
    print("Config salt: %s" % cfg["salt"])
    print("Please write down this salt value and keep it somewhere safe.")
    print()


def run_unlock():
    if not os.path.exists(CONFIG_PATH):
        print("Error: the vault payload exists at %s but the config file %s "
              "is missing. Cannot unlock the vault." % (VAULT_PATH, CONFIG_PATH),
              file=sys.stderr)
        print("Error: config file is missing; cannot unlock the vault.")
        sys.exit(2)
    try:
        cfg, salt = load_config()
        iterations = int(cfg.get("iterations", KDF_ITERATIONS))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("Error: the config file %s is invalid (%s)." % (CONFIG_PATH, exc))
        sys.exit(2)

    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_secret("Enter your master key: ")
        vault = try_unlock(master, salt, iterations)
        if vault is not None:
            print("Vault unlocked.")
            return vault
        remaining = MAX_ATTEMPTS - attempt
        if remaining:
            print("Error: incorrect master key. %d attempt(s) left." % remaining)
    print("Too many failed attempts. The vault is locked; "
          "please restart and enter the correct master key.")
    sys.exit(1)


def print_table(items):
    if not items:
        print("Empty!")
        return
    rows = [(str(it["id"]), "", it.get("name", ""), it.get("url", ""),
             it.get("login", "")) for it in sorted(items, key=lambda i: i["id"])]
    widths = [len(c) for c in COLUMNS]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    print(fmt(COLUMNS))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def add_secret(vault):
    print()
    print("Add a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    print("Notes (finish with a blank line):")
    lines = []
    while True:
        line = read_line("")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    notes = "\n".join(lines)
    item_id = vault.add(name, url, login, password, notes)
    print("Secret saved with ID %d." % item_id)


def item_view(vault, item):
    """Show one secret. Returns 's' to search again, otherwise None."""
    clear_screen()
    compact_banner()
    print_table([item])
    if item.get("notes"):
        print()
        print("Notes:")
        print(item["notes"])
    print()
    choice = read_line("[s] search  [b] back to menu: ").strip().lower()
    if choice == "s":
        return "s"
    if choice == "q":
        raise QuitProgram()
    return None


def search(vault):
    """Run the search prompt loop. Returns when control goes back to the menu."""
    while True:
        query = read_line(
            "Enter search query ([s] new search, [a] add, [b] back, [q] quit): ")
        low = query.lower()
        if len(query) == 1 and low in ("s", "a", "q", "b"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "q":
                raise QuitProgram()
            return
        if query.strip() == "":
            print("Search query cannot be empty.")
            return

        results = None
        stripped = query.strip()
        if stripped.isdigit():
            item = vault.get(int(stripped))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.search(query)

        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            if item_view(vault, results[0]) == "s":
                continue
            return
        print_table(results)
        choice = read_line("Choose a result by ID: ").strip()
        ids = {str(it["id"]): it for it in results}
        if choice in ids:
            if item_view(vault, ids[choice]) == "s":
                continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % vault.count())
        print("[s] search   [all] show all   [a] add   [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.sorted_items())
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise QuitProgram()
        else:
            print("Unknown option.")


def main():
    os.makedirs(VAULT_DIR, exist_ok=True)
    try:
        os.chmod(VAULT_DIR, 0o700)
    except OSError:
        pass
    try:
        if not os.path.exists(VAULT_PATH):
            run_setup()
        vault = run_unlock()
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
