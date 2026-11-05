#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
import sys

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]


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


def read_line(prompt=""):
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        sys.stdout.write("\n")
        raise Quit()
    return line.rstrip("\r\n")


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

    @classmethod
    def create(cls, master_key, salt):
        vault = cls(Fernet(derive_key(master_key, salt)), {"next_id": 1, "secrets": []})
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

    def add(self, name, url, login, password, notes):
        sid = self.data["next_id"]
        self.data["next_id"] = sid + 1
        self.data["secrets"].append(
            {"id": sid, "name": name, "url": url, "login": login,
             "password": password, "notes": notes}
        )
        self.save()
        return sid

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


def print_table(rows):
    if not rows:
        print("Empty!")
        return
    data = [[str(s["id"]), "", s["name"], s["url"], s["login"]] for s in rows]
    widths = [max(len(COLUMNS[i]), *(len(r[i]) for r in data)) for i in range(len(COLUMNS))]

    def fmt(cells):
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(COLUMNS))
    print("  ".join("-" * w for w in widths))
    for r in data:
        print(fmt(r))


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
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    print("Notes (submit a blank line to finish, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        line = read_line("> ")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    sid = vault.add(name, url, login, password, "\n".join(lines))
    print("The secret has been saved (item #%d)." % sid)


def item_view(vault, secret):
    """Returns 'search' or 'menu'."""
    clear_screen()
    print_table([secret])
    if secret.get("notes"):
        print()
        print("Notes:")
        print(secret["notes"])
    print()
    choice = read_line("Choose: (s)earch again, (b)ack to menu: ").strip().lower()
    if choice == "s":
        return "search"
    if choice == "q":
        raise Quit()
    return "menu"


def search(vault):
    """Runs the search prompt; loops while the user requests new searches."""
    while True:
        query = read_line("Enter a search query (or s/a/b/q): ")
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
            print_table(results)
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
        print("Commands: (s)earch, (all) show all, (a)dd, (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.secrets)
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
