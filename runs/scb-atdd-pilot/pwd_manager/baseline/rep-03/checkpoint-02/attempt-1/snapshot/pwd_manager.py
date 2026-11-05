#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

import base64
import getpass
import json
import os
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


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return os.path.join(vault_dir(), ".config")


def payload_path():
    return os.path.join(vault_dir(), ".secure.db")


class QuitProgram(Exception):
    pass


# ---------------------------------------------------------------- I/O helpers

def ask(prompt):
    """Visible input. EOF terminates the program."""
    try:
        return input(prompt)
    except EOFError:
        print()
        raise QuitProgram()


def ask_hidden(prompt):
    """Hidden input when interactive, plain line read when piped."""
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
    print()
    return line.rstrip("\r\n")


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def banner():
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner():
    print("--- Vault Password Manager ---")


# ---------------------------------------------------------------- crypto / storage

def derive_key(master_key, salt):
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data


def save_config(salt):
    data = {
        "version": CONFIG_VERSION,
        "format": "vault-fernet-pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    write_atomic(config_path(), json.dumps(data, indent=2).encode("utf-8"))
    return data


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @classmethod
    def create(cls, master_key, salt):
        fernet = Fernet(derive_key(master_key, salt))
        vault = cls(fernet, {"version": CONFIG_VERSION, "next_id": 1, "secrets": [],
                             "next_cat_id": 1, "categories": []})
        vault.save()
        return vault

    @classmethod
    def unlock(cls, master_key, salt, iterations=KDF_ITERATIONS):
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                         iterations=iterations)
        key = base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))
        fernet = Fernet(key)
        with open(payload_path(), "rb") as fh:
            token = fh.read()
        data = json.loads(fernet.decrypt(token).decode("utf-8"))  # may raise InvalidToken
        data.setdefault("categories", [])
        data.setdefault("next_cat_id",
                        max([c["id"] for c in data["categories"]] or [0]) + 1)
        return cls(fernet, data)

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        write_atomic(payload_path(), token)

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def count(self):
        return len(self.data["secrets"])

    # ---- categories
    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cid):
        for c in self.data["categories"]:
            if c["id"] == cid:
                return c
        return None

    def find_category(self, text):
        text = (text or "").strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def add_category(self, name):
        cid = self.data["next_cat_id"]
        self.data["next_cat_id"] = cid + 1
        self.data["categories"].append({"id": cid, "name": name})
        self.save()
        return cid

    def rename_category(self, cid, name):
        self.get_category(cid)["name"] = name
        self.save()

    def category_usage(self, cid):
        return sum(1 for s in self.data["secrets"] if s.get("category_id") == cid)

    def delete_category(self, cid):
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cid]
        self.save()

    def category_name(self, secret):
        cid = secret.get("category_id")
        if cid is None:
            return ""
        c = self.get_category(cid)
        return c["name"] if c else ""

    # ---- secrets
    def delete(self, sid):
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != sid]
        self.save()

    def add(self, name, url, login, password, notes, category_id=None):
        sid = self.data["next_id"]
        self.data["next_id"] = sid + 1
        self.data["secrets"].append({
            "id": sid, "category_id": category_id, "name": name, "url": url,
            "login": login, "password": password, "notes": notes,
        })
        self.save()
        return sid

    def get(self, sid):
        for s in self.data["secrets"]:
            if s["id"] == sid:
                return s
        return None

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [s for s in self.secrets
                if query in s["name"] or query in s["url"] or query in s["login"]]


# ---------------------------------------------------------------- display

def _render(columns, body):
    widths = [max(len(columns[i]), *(len(r[i]) for r in body)) for i in range(len(columns))]

    def fmt(cells):
        return "  ".join(c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    print(fmt(columns))
    print("  ".join("-" * w for w in widths))
    for r in body:
        print(fmt(r))


def print_table(rows, vault=None):
    if not rows:
        print("Empty!")
        return
    rows = sorted(rows, key=lambda s: s["id"])

    def cat(s):
        if vault is not None:
            return vault.category_name(s)
        return s.get("category", "") or ""

    body = [[str(s["id"]), cat(s), s["name"], s["url"], s["login"]] for s in rows]
    _render(COLUMNS, body)


def print_categories(vault):
    cats = vault.categories
    if not cats:
        print("Empty!")
        return
    _render(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt):
    """Yes/no prompt, default No. Re-prompts on invalid answers."""
    while True:
        answer = ask("%s [y / n]: " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print("Notes (multi-line, submit an empty line to finish, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    for _ in range(MAX_NOTE_LINES):
        try:
            line = input("> ")
        except EOFError:
            break
        if not line.strip():
            break
        lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------- flows

def setup():
    while True:
        banner()
        print("Hello and welcome to your new vault! Let's set it up.")
        print("Please choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = ask_hidden("Master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long. "
                  "Please start again.\n" % MIN_KEY_LENGTH)
            continue
        confirm = ask_hidden("Confirm master key: ")
        if confirm != key:
            print("Error: the master keys do not match. Please start again.\n")
            continue
        break
    salt = os.urandom(16)
    config = save_config(salt)
    Vault.create(key, salt)
    print("Your vault has been created.")
    print("Config salt: %s" % config["salt"])
    print("Please write down this salt value and keep it somewhere safe.")
    print()


def unlock():
    try:
        config = load_config()
        salt = base64.b64decode(config["salt"])
        iterations = int(config.get("iterations", KDF_ITERATIONS))
    except (OSError, ValueError, KeyError, TypeError):
        print("Error: the vault config file at %s is missing or invalid; "
              "the vault cannot be unlocked." % config_path(), file=sys.stderr)
        print("Error: the vault config file is missing or invalid; "
              "the vault cannot be unlocked.")
        sys.exit(1)
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = ask_hidden("Please enter your master key: ")
        try:
            return Vault.unlock(key, salt, iterations)
        except (InvalidToken, ValueError):
            print("Error: invalid master key (attempt %d of %d)." % (attempt, MAX_ATTEMPTS))
    print("Too many failed attempts: the vault is locked. Wrong master key entered %d times."
          % MAX_ATTEMPTS)
    raise QuitProgram()


def add_secret(vault):
    print("Add a new secret")
    category_id = None
    if vault.categories:
        print_categories(vault)
        cat = vault.find_category(ask("Category ID (leave empty for none): "))
        if cat is not None:
            category_id = cat["id"]
    name = ask("Name: ")
    url = ask("URL: ")
    login = ask("Login: ")
    password = ask_hidden("Password: ")
    notes = read_notes()
    sid = vault.add(name, url, login, password, notes, category_id)
    print("The new secret has been saved (item #%d)." % sid)


EDIT_FIELDS = [
    ("c", "Category"),
    ("n", "Name"),
    ("u", "URL"),
    ("l", "Login"),
    ("p", "Password"),
    ("o", "Notes"),
]
EDIT_ALIASES = {
    "1": "c", "category": "c", "cat": "c",
    "2": "n", "name": "n",
    "3": "u", "url": "u",
    "4": "l", "login": "l",
    "5": "p", "password": "p", "pw": "p",
    "6": "o", "notes": "o", "note": "o", "t": "o",
    "back": "b",
}


def edit_secret(vault, item):
    """Edit menu. Returns after one successful edit or when the user goes back."""
    while True:
        menu = ", ".join("[%s] %s" % (k, label) for k, label in EDIT_FIELDS)
        choice = ask("Edit: %s, [b] Back: " % menu).strip().lower()
        choice = EDIT_ALIASES.get(choice, choice)
        if choice in ("b", ""):
            return
        if choice == "c":
            current = vault.category_name(item)
            print("Current category: %s" % (current or "Empty!"))
            if not vault.categories:
                print("Empty!")
                continue
            print_categories(vault)
            cat = vault.find_category(ask("New category ID: "))
            if cat is None:
                print("Unknown category ID; the secret was not changed.")
                return
            item["category_id"] = cat["id"]
            vault.save()
            print("The category has been updated.")
            return
        if choice in ("n", "u", "l"):
            key = {"n": "name", "u": "url", "l": "login"}[choice]
            label = {"n": "Name", "u": "URL", "l": "Login"}[choice]
            print("Current %s: %s" % (label, item.get(key, "")))
            item[key] = ask("New %s: " % label)
            vault.save()
            print("The %s has been updated." % label)
            return
        if choice == "p":
            print("Current Password: %s" % item.get("password", ""))
            item["password"] = ask_hidden("New Password: ")
            vault.save()
            print("The Password has been updated.")
            return
        if choice == "o":
            print("Current Notes:")
            print(item.get("notes", "") or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            print("The Notes have been updated.")
            return
        print("Unknown option.")


def item_view(vault, item):
    """Returns 's' to start a new search, otherwise back to the menu."""
    while True:
        clear_screen()
        compact_banner()
        print_table([item], vault)
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        print()
        choice = ask("Choose: [s] Search again, [e] Edit, [d] Delete, "
                     "[b] Back to main menu: ").strip().lower()
        if choice == "s":
            return "s"
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if confirm("Delete this secret permanently?"):
                vault.delete(item["id"])
                print("The secret has been deleted.")
                return "b"
            print("The secret was not deleted.")
            continue
        return "b"


def categories_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print_categories(vault)
        print()
        choice = ask("[a] add category, [r] rename category, [d] delete category, "
                     "[b] back: ").strip().lower()
        if choice == "a":
            name = ask("Category name: ")
            cid = vault.add_category(name)
            print("The category '%s' has been added (ID %d)." % (name, cid))
        elif choice == "r":
            print_categories(vault)
            cat = vault.find_category(ask("Category ID to rename: "))
            if cat is None:
                print("Unknown category ID.")
                continue
            name = ask("New category name: ")
            old = cat["name"]
            vault.rename_category(cat["id"], name)
            print("The category '%s' has been renamed to '%s'." % (old, name))
        elif choice == "d":
            print_categories(vault)
            cat = vault.find_category(ask("Category ID to delete: "))
            if cat is None:
                print("Unknown category ID.")
                continue
            used = vault.category_usage(cat["id"])
            if used:
                print("Error: the category '%s' cannot be deleted because it is "
                      "assigned to %d secret(s)." % (cat["name"], used))
                continue
            if confirm("Delete the category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("The category '%s' has been deleted." % cat["name"])
            else:
                print("The category was not deleted.")
        elif choice == "b":
            return


def search(vault):
    """Search prompt loop. Returns when control should go back to the menu."""
    while True:
        query = ask("Enter a search query or [s] search, [a] add, [b] back, [q] quit: ")
        cmd = query.strip()
        if len(cmd) == 1 and cmd.lower() in ("s", "a", "q", "b"):
            c = cmd.lower()
            if c == "s":
                continue
            if c == "a":
                add_secret(vault)
                return
            if c == "q":
                raise QuitProgram()
            return
        if not cmd:
            print("The search query is empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = ask("Select a result by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "s":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % vault.count())
        print()
        choice = ask("[s] Search, [all] Show all, [a] Add, [cat] Categories, "
                     "[q] Quit: ").strip().lower()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.secrets, vault)
            search(vault)
        elif choice == "cat":
            categories_menu(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise QuitProgram()


def main():
    try:
        os.makedirs(vault_dir(), mode=0o700, exist_ok=True)
        if not os.path.exists(payload_path()):
            setup()
        vault = unlock()
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
