#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_NOTE_LINES = 15
MAX_ATTEMPTS = 3
COLUMNS = ("Item", "Category", "Name", "URL", "Login")

BANNER = r"""
==============================================
           Vault Password Manager
==============================================
"""
COMPACT_BANNER = "=== Vault Password Manager ==="


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


# ---------------------------------------------------------------- paths


def vault_dir():
    return Path.home() / ".vault"


def config_path():
    return vault_dir() / "config.json"


def payload_path():
    return vault_dir() / "vault.enc"


# ---------------------------------------------------------------- I/O


def read_line(prompt=""):
    try:
        return input(prompt)
    except EOFError:
        print()
        raise QuitProgram()


def read_hidden(prompt=""):
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            print()
            raise QuitProgram()
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        print()
        raise QuitProgram()
    return line.rstrip("\r\n")


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


# ---------------------------------------------------------------- crypto / storage


def derive_key(master, salt):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    return cfg


def write_config(salt):
    cfg = {"version": CONFIG_VERSION, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS, "salt": salt.hex()}
    with open(config_path(), "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    return cfg


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @classmethod
    def create(cls, master, cfg):
        key = derive_key(master, bytes.fromhex(cfg["salt"]))
        vault = cls(Fernet(key), {"next_id": 1, "items": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master, cfg):
        key = derive_key(master, bytes.fromhex(cfg["salt"]))
        fernet = Fernet(key)
        token = payload_path().read_bytes()
        try:
            data = json.loads(fernet.decrypt(token).decode("utf-8"))
        except InvalidToken:
            return None
        return cls(fernet, data)

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_bytes(token)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes):
        item = {"id": self.data["next_id"], "name": name, "url": url,
                "login": login, "password": password, "notes": notes}
        self.data["next_id"] += 1
        self.items.append(item)
        self.save()
        return item

    def sorted_items(self):
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [i for i in self.sorted_items()
                if query in i["name"] or query in i["url"] or query in i["login"]]


# ---------------------------------------------------------------- display


def render_table(items):
    if not items:
        return "Empty!"
    rows = [[str(i["id"]), "", i["name"], i["url"], i["login"]]
            for i in sorted(items, key=lambda i: i["id"])]
    widths = [max(len(COLUMNS[c]), *(len(r[c]) for r in rows)) for c in range(len(COLUMNS))]

    def fmt(cells):
        return "| " + " | ".join(cell.ljust(w) for cell, w in zip(cells, widths)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = [sep, fmt(COLUMNS), sep] + [fmt(r) for r in rows] + [sep]
    return "\n".join(lines)


# ---------------------------------------------------------------- flows


def setup():
    print(BANNER)
    print("Welcome! No vault was found, so let's create one.")
    while True:
        key = read_hidden("Choose a master key: ")
        confirm = read_hidden("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long." % MIN_KEY_LENGTH)
            print()
            print("Welcome! Let's try creating your vault again.")
            continue
        if key != confirm:
            print("Error: the keys do not match.")
            print()
            print("Welcome! Let's try creating your vault again.")
            continue
        break
    salt = secrets.token_bytes(16)
    cfg = write_config(salt)
    Vault.create(key, cfg)
    print("Vault created successfully.")
    print("Your salt is: %s" % cfg["salt"])
    print("Please write it down and keep it somewhere safe.")
    print()


def unlock():
    if not config_path().exists():
        print("Error: vault data found at %s but the config file %s is missing. "
              "Cannot unlock the vault." % (payload_path(), config_path()), file=sys.stderr)
        sys.exit(2)
    try:
        cfg = load_config()
        bytes.fromhex(cfg["salt"])
    except (ValueError, KeyError, TypeError, OSError):
        print("Error: the config file %s is invalid." % config_path(), file=sys.stderr)
        sys.exit(2)
    print(BANNER)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_hidden("Enter master key: ")
        vault = Vault.open(master, cfg)
        if vault is not None:
            return vault
        print("Error: incorrect master key (attempt %d of %d)." % (attempt, MAX_ATTEMPTS))
    print("Too many failed attempts. The vault is locked; master key not accepted.")
    sys.exit(1)


def add_secret(vault):
    print()
    print("Add a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    print("Notes (finish with a blank line):")
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    item = vault.add(name, url, login, password, "\n".join(notes))
    print("Secret '%s' saved with ID %d." % (item["name"], item["id"]))


def item_view(item):
    """Show a single item. Returns 's' for a new search or 'b' for the menu."""
    clear_screen()
    print(COMPACT_BANNER)
    print(render_table([item]))
    if item.get("notes"):
        print("Notes:")
        print(item["notes"])
    while True:
        choice = read_line("[s] new search, [b] back to menu: ").strip().lower()
        if choice in ("s", "b"):
            return choice


def search(vault):
    while True:
        query = read_line("Enter search query ([s] search, [a] add, [b] back, [q] quit): ")
        if len(query) == 1 and query.lower() in "sabq":
            cmd = query.lower()
            if cmd == "s":
                continue
            if cmd == "a":
                add_secret(vault)
                return
            if cmd == "q":
                raise QuitProgram()
            return  # 'b'
        if query == "":
            print("The search query cannot be empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results))
            choice = read_line("Select a result by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(selected) == "s":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        print("%d saved in the vault" % len(vault.items))
        print("[s] search  [all] show all  [a] add  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print(render_table(vault.sorted_items()))
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise QuitProgram()


def main():
    vault_dir().mkdir(parents=True, exist_ok=True)
    try:
        if not payload_path().exists():
            setup()
        vault = unlock()
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
