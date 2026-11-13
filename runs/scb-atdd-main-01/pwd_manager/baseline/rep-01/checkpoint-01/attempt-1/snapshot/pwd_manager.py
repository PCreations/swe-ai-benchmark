#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import hashlib
import json
import os
import secrets as _secrets
import sys

from cryptography.fernet import Fernet, InvalidToken

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return os.path.join(vault_dir(), "config.json")


def payload_path():
    return os.path.join(vault_dir(), "vault.enc")


# ---------------------------------------------------------------- I/O helpers

class Quit(Exception):
    """Raised to leave the program cleanly."""


def _interactive():
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def prompt(text=""):
    sys.stdout.write(text)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        sys.stdout.write("\n")
        raise Quit()
    return line.rstrip("\r\n")


def prompt_hidden(text=""):
    if _interactive():
        try:
            return getpass.getpass(text)
        except EOFError:
            raise Quit()
    return prompt(text)


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def banner():
    print("=" * 44)
    print("          Vault Password Manager")
    print("=" * 44)


def compact_banner():
    print("--- Vault Password Manager ---")


# ---------------------------------------------------------------- crypto/store

def derive_key(master, salt):
    raw = hashlib.pbkdf2_hmac("sha256", master.encode("utf-8"), salt, KDF_ITERATIONS)
    return base64.urlsafe_b64encode(raw)


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data


def write_config(salt_hex):
    data = {"version": CONFIG_VERSION, "format": "fernet-pbkdf2-sha256",
            "iterations": KDF_ITERATIONS, "salt": salt_hex}
    tmp = config_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, config_path())
    return data


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["secrets"]

    @classmethod
    def create(cls, master, config):
        fernet = Fernet(derive_key(master, bytes.fromhex(config["salt"])))
        vault = cls(fernet, {"version": CONFIG_VERSION, "next_id": 1, "secrets": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master, config):
        iterations = int(config.get("iterations", KDF_ITERATIONS))
        raw = hashlib.pbkdf2_hmac("sha256", master.encode("utf-8"),
                                  bytes.fromhex(config["salt"]), iterations)
        fernet = Fernet(base64.urlsafe_b64encode(raw))
        with open(payload_path(), "rb") as fh:
            token = fh.read().strip()
        try:
            plain = fernet.decrypt(token)
        except InvalidToken:
            return None
        return cls(fernet, json.loads(plain.decode("utf-8")))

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

    def add(self, name, url, login, password, notes):
        new_id = int(self.data.get("next_id", 1))
        self.items.append({"id": new_id, "name": name, "url": url, "login": login,
                           "password": password, "notes": notes})
        self.data["next_id"] = new_id + 1
        self.save()
        return new_id

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def sorted_items(self):
        return sorted(self.items, key=lambda s: s["id"])

    def search(self, query):
        return [s for s in self.sorted_items()
                if query in s.get("name", "") or query in s.get("url", "")
                or query in s.get("login", "")]


# ---------------------------------------------------------------- display

def print_table(items):
    items = sorted(items, key=lambda s: s["id"])
    if not items:
        print("Empty!")
        return
    rows = [[str(s["id"]), "", s.get("name", ""), s.get("url", ""), s.get("login", "")]
            for s in items]
    widths = [max(len(COLUMNS[i]), *(len(r[i]) for r in rows)) for i in range(len(COLUMNS))]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(cells):
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    print(sep)
    print(fmt(COLUMNS))
    print(sep)
    for r in rows:
        print(fmt(r))
    print(sep)


# ---------------------------------------------------------------- flows

def run_setup():
    while True:
        banner()
        print("Welcome! It looks like this is your first time here (welcome).")
        print("Let's create your vault. Choose a master key of at least "
              f"{MIN_KEY_LENGTH} characters.")
        key = prompt_hidden("Choose a master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        confirm = prompt_hidden("Confirm master key: ")
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        salt_hex = _secrets.token_hex(16)
        config = write_config(salt_hex)
        Vault.create(key, config)
        print("Your vault has been created.")
        print(f"Your salt is: {salt_hex}")
        print("Please write down this salt and keep it in a safe place.")
        return


def unlock(config):
    banner()
    for _ in range(MAX_ATTEMPTS):
        key = prompt_hidden("Enter master key: ")
        vault = Vault.open(key, config)
        if vault is not None:
            print("Vault unlocked.")
            return vault
        print("Error: invalid master key.")
    print("Too many failed attempts. The vault is locked; "
          "restart with the correct master key.")
    raise SystemExit(1)


def add_flow(vault):
    print("Add a new secret")
    name = prompt("Name: ")
    url = prompt("URL: ")
    login = prompt("Login: ")
    password = prompt_hidden("Password: ")
    print("Notes (submit a blank line to finish):")
    lines = []
    while True:
        try:
            line = prompt("")
        except Quit:
            break
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    new_id = vault.add(name, url, login, password, "\n".join(lines))
    print(f"Secret saved with ID {new_id}.")


def item_view(vault, item):
    clear_screen()
    compact_banner()
    print_table([item])
    if item.get("notes"):
        print("Notes:")
        print(item["notes"])
    choice = prompt("[s] search  [b] back to menu: ").strip().lower()
    if choice == "s":
        return "search"
    return "menu"


def search_flow(vault):
    """Run the search prompt loop. Returns when control goes back to the menu."""
    while True:
        query = prompt("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ")
        if len(query) == 1 and query.lower() in "sabq":
            c = query.lower()
            if c == "s":
                continue
            if c == "a":
                add_flow(vault)
                return
            if c == "q":
                raise Quit()
            return  # b
        if query.strip() == "":
            print("The search query cannot be empty.")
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
            print_table(results)
            choice = prompt("Select an item by ID: ").strip()
            selected = None
            if choice.isdigit():
                for r in results:
                    if r["id"] == int(choice):
                        selected = r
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
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [q] quit")
        choice = prompt("> ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.sorted_items())
            search_flow(vault)
        elif choice == "a":
            add_flow(vault)
        elif choice == "q":
            raise Quit()


def main():
    os.makedirs(vault_dir(), exist_ok=True)
    try:
        if not os.path.exists(payload_path()):
            run_setup()
        if not os.path.exists(config_path()):
            print(f"Error: vault data found but config file {config_path()} is missing. "
                  "Cannot unlock the vault without its salt.", file=sys.stderr)
            print("Error: config file is missing; cannot open the vault.")
            return 1
        try:
            config = load_config()
            bytes.fromhex(config["salt"])
        except (OSError, ValueError, KeyError, TypeError):
            print("Error: config file is corrupt or unreadable.")
            return 1
        vault = unlock(config)
        main_menu(vault)
    except (Quit, KeyboardInterrupt):
        print("Goodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
