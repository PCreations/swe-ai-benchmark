#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import secrets as _secrets
import sys

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return os.path.join(vault_dir(), "config.json")


def vault_path():
    return os.path.join(vault_dir(), "vault.enc")


# --------------------------------------------------------------------------
# I/O helpers
# --------------------------------------------------------------------------

class QuitProgram(Exception):
    """Raised to leave the program cleanly (quit command or end of input)."""


def _stdin_is_tty():
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def prompt(text):
    """Read a visible line of input. Raises QuitProgram on EOF."""
    sys.stdout.write(text)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        sys.stdout.write("\n")
        raise QuitProgram()
    return line.rstrip("\r\n")


def prompt_hidden(text):
    """Read a hidden line of input when possible; fall back to plain input."""
    if _stdin_is_tty():
        try:
            return getpass.getpass(text)
        except EOFError:
            raise QuitProgram()
    return prompt(text)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def show_banner():
    line = "=" * 44
    print(line)
    print("          Vault Password Manager")
    print(line)


def show_compact_banner():
    print("== Vault Password Manager ==")


# --------------------------------------------------------------------------
# Crypto / storage
# --------------------------------------------------------------------------

def derive_key(master_key, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data


def write_config(salt):
    data = {
        "version": CONFIG_VERSION,
        "format": "fernet-pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": salt.hex(),
    }
    _atomic_write(config_path(), json.dumps(data, indent=2).encode("utf-8"))


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class Vault:
    def __init__(self, fernet, data):
        self._fernet = fernet
        self.data = data

    @classmethod
    def create(cls, master_key, salt):
        fernet = Fernet(derive_key(master_key, salt))
        vault = cls(fernet, {"version": CONFIG_VERSION, "next_id": 1, "secrets": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master_key, salt, iterations=KDF_ITERATIONS):
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                         iterations=iterations)
        key = base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))
        fernet = Fernet(key)
        with open(vault_path(), "rb") as fh:
            token = fh.read()
        try:
            plain = fernet.decrypt(token)
        except InvalidToken:
            return None
        return cls(fernet, json.loads(plain.decode("utf-8")))

    def save(self):
        payload = json.dumps(self.data).encode("utf-8")
        _atomic_write(vault_path(), self._fernet.encrypt(payload))

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def count(self):
        return len(self.data["secrets"])

    def add(self, name, url, login, password, notes):
        new_id = self.data.get("next_id", 1)
        self.data["secrets"].append({
            "id": new_id,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        })
        self.data["next_id"] = new_id + 1
        self.save()
        return new_id

    def get(self, secret_id):
        for item in self.data["secrets"]:
            if item["id"] == secret_id:
                return item
        return None

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [
            s for s in self.secrets
            if query in s.get("name", "")
            or query in s.get("url", "")
            or query in s.get("login", "")
        ]


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def print_table(items):
    items = sorted(items, key=lambda s: s["id"])
    if not items:
        print("Empty!")
        return
    rows = [(str(s["id"]), "", s.get("name", ""), s.get("url", ""), s.get("login", ""))
            for s in items]
    widths = [len(c) for c in COLUMNS]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(sep)
    print(fmt(COLUMNS))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


# --------------------------------------------------------------------------
# Flows
# --------------------------------------------------------------------------

def run_setup():
    while True:
        show_banner()
        print("Hello and welcome! No vault was found, let's set one up.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = prompt_hidden("Enter a master key: ")
        confirm = prompt_hidden("Confirm the master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long."
                  % MIN_KEY_LENGTH)
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break

    salt = _secrets.token_bytes(16)
    write_config(salt)
    Vault.create(key, salt)
    print("Your vault has been created.")
    print("Config salt: %s" % salt.hex())
    print("Please write down this salt and keep it somewhere safe.")


def unlock(config):
    salt = bytes.fromhex(config["salt"])
    iterations = int(config.get("iterations", KDF_ITERATIONS))
    show_banner()
    for _ in range(MAX_ATTEMPTS):
        key = prompt_hidden("Enter your master key: ")
        vault = Vault.open(key, salt, iterations)
        if vault is not None:
            return vault
        print("Error: incorrect master key.")
    print("Too many failed attempts. The vault is locked; "
          "you need the correct master key to unlock it.")
    return None


def add_secret(vault):
    print("Add a new secret")
    name = prompt("Name: ")
    url = prompt("URL: ")
    login = prompt("Login: ")
    password = prompt_hidden("Password: ")
    print("Notes (submit a blank line to finish):")
    lines = []
    while True:
        line = prompt("")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    new_id = vault.add(name, url, login, password, "\n".join(lines))
    print("Secret saved (ID %d)." % new_id)


def item_view(vault, item):
    """Show a single item. Returns an action: 'search' or 'menu'."""
    clear_screen()
    print_table([item])
    if item.get("notes"):
        print("Notes:")
        print(item["notes"])
    choice = prompt("\n[s] new search  [b] back to menu: ").strip().lower()
    if choice == "s":
        return "search"
    if choice == "q":
        raise QuitProgram()
    return "menu"


def search_flow(vault):
    """Run the search prompt. Returns when control should go back to the menu."""
    while True:
        query = prompt("Enter search query ([s] new search, [a] add, "
                       "[b] back, [q] quit): ")
        if len(query) == 1:
            short = query.lower()
            if short == "s":
                continue
            if short == "a":
                add_secret(vault)
                return
            if short == "q":
                raise QuitProgram()
            if short == "b":
                return
        if query == "":
            print("The search query is empty.")
            return

        results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results)
            choice = prompt("Choose a result by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        show_compact_banner()
        print("%d saved in the vault" % vault.count())
        print("[s] search   [all] show all   [a] add   [q] quit")
        choice = prompt("> ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.secrets)
            search_flow(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise QuitProgram()
        else:
            print("Unknown option.")


def main():
    os.makedirs(vault_dir(), exist_ok=True)
    try:
        os.chmod(vault_dir(), 0o700)
    except OSError:
        pass
    try:
        if not os.path.exists(vault_path()):
            run_setup()
        if not os.path.exists(config_path()):
            print("Error: the vault exists but its config file (%s) is missing. "
                  "Cannot unlock the vault without it." % config_path(),
                  file=sys.stderr)
            print("Error: config file is missing; cannot open the vault.")
            return 1
        try:
            config = load_config()
            bytes.fromhex(config["salt"])
        except (OSError, ValueError, KeyError, TypeError):
            print("Error: the config file %s is unreadable or corrupt." % config_path())
            return 1
        vault = unlock(config)
        if vault is None:
            return 1
        main_menu(vault)
    except QuitProgram:
        print("Goodbye!")
        return 0
    except KeyboardInterrupt:
        print("\nGoodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
