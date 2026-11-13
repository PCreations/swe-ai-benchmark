#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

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


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return os.path.join(vault_dir(), "config.json")


def vault_path():
    return os.path.join(vault_dir(), "vault.enc")


class QuitProgram(Exception):
    pass


# --------------------------------------------------------------------------
# Input helpers
# --------------------------------------------------------------------------

def read_line(prompt=""):
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        sys.stdout.write("\n")
        raise QuitProgram()
    return line.rstrip("\r\n")


def read_secret(prompt=""):
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise QuitProgram()
    return read_line(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
    else:
        sys.stdout.write("\n")
    sys.stdout.flush()


def banner():
    print("=" * 44)
    print("          Vault Password Manager")
    print("=" * 44)


def compact_banner():
    print("--- Vault Password Manager ---")


# --------------------------------------------------------------------------
# Crypto / storage
# --------------------------------------------------------------------------

def derive_key(master, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    return cfg


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @property
    def categories(self):
        if "categories" not in self.data:
            self.data["categories"] = []
        return self.data["categories"]

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text):
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        if cat_id is None:
            return ""
        cat = self.get_category(cat_id)
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data.get("next_cat_id", 1)
        self.data["next_cat_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def category_in_use(self, cat_id):
        return any(i.get("category") == cat_id for i in self.items)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories
                                   if c["id"] != cat_id]
        self.save()

    def delete_item(self, item_id):
        self.data["items"] = [i for i in self.items if i["id"] != item_id]
        self.save()

    def save(self):
        payload = json.dumps(self.data).encode("utf-8")
        write_atomic(vault_path(), self.fernet.encrypt(payload))

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append({
            "id": item_id,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
            "category": category,
        })
        self.save()
        return item_id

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
        return [
            i for i in self.sorted_items()
            if query in i.get("name", "")
            or query in i.get("url", "")
            or query in i.get("login", "")
        ]


def open_vault(master, salt):
    fernet = Fernet(derive_key(master, salt))
    with open(vault_path(), "rb") as fh:
        token = fh.read()
    data = json.loads(fernet.decrypt(token).decode("utf-8"))
    return Vault(fernet, data)


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def render_table(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return "| " + " | ".join(c.ljust(widths[n]) for n, c in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(sep)
    print(fmt(columns))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


def print_table(items, vault=None):
    if not items:
        print("Empty!")
        return
    rows = [[str(i["id"]),
             vault.category_name(i.get("category")) if vault else "",
             i.get("name", ""), i.get("url", ""), i.get("login", "")]
            for i in sorted(items, key=lambda x: x["id"])]
    render_table(COLUMNS, rows)


def print_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        print("Empty!")
        return
    render_table(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt):
    while True:
        answer = read_line("%s [y / n]: " % prompt).strip().lower()
        if answer == "":
            return False
        if answer == "y":
            return True
        if answer == "n":
            return False


# --------------------------------------------------------------------------
# Setup / unlock
# --------------------------------------------------------------------------

def run_setup():
    while True:
        banner()
        print("Hello and welcome! Let's set up your new vault.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key1 = read_secret("Master key: ")
        key2 = read_secret("Confirm master key: ")
        if len(key1) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long."
                  % MIN_KEY_LENGTH)
            print()
            continue
        if key1 != key2:
            print("Error: the master keys do not match.")
            print()
            continue
        break

    salt = secrets.token_bytes(16)
    salt_hex = salt.hex()
    cfg = {"version": CONFIG_VERSION, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS, "salt": salt_hex}
    write_atomic(config_path(), json.dumps(cfg, indent=2).encode("utf-8"))
    vault = Vault(Fernet(derive_key(key1, salt)),
                  {"version": CONFIG_VERSION, "next_id": 1, "items": [],
                   "next_cat_id": 1, "categories": []})
    vault.save()
    print()
    print("Your vault has been created.")
    print("Salt: %s" % salt_hex)
    print("Please write down this salt and keep it somewhere safe.")
    print()


def unlock():
    try:
        cfg = load_config()
        salt = bytes.fromhex(cfg["salt"])
    except (OSError, ValueError, KeyError, TypeError):
        print("Error: config file %s is missing or invalid, but a vault "
              "exists. Cannot unlock the vault." % config_path())
        sys.exit(1)

    banner()
    for attempt in range(MAX_ATTEMPTS):
        master = read_secret("Enter master key: ")
        try:
            return open_vault(master, salt)
        except (InvalidToken, ValueError):
            remaining = MAX_ATTEMPTS - attempt - 1
            print("Error: wrong master key. %d attempt(s) left." % remaining)
    print("Too many failed attempts. The vault is locked; "
          "restart and enter the correct master key.")
    sys.exit(1)


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------

def read_notes():
    print("Notes (finish with a blank line):")
    notes = []
    while True:
        line = read_line("")
        if line.strip() == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def add_secret(vault):
    print()
    print("Add a new secret")
    category = None
    if vault.categories:
        print_category_table(vault)
        choice = read_line("Category ID (leave empty to skip): ")
        cat = vault.find_category(choice)
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    print("Secret #%d saved successfully." % item_id)


FIELD_LABELS = [
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
]


def edit_category(vault, item):
    current = vault.category_name(item.get("category"))
    print("Current category: %s" % (current if current else "Empty!"))
    if not vault.categories:
        print("Empty!")
        return False
    print_category_table(vault)
    choice = read_line("New category ID: ")
    cat = vault.find_category(choice)
    if cat is None:
        print("Unknown category ID. The secret was not changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    print("Category updated to '%s'." % cat["name"])
    return True


def edit_flow(vault, item):
    """Edit menu. Returns after a successful edit or on 'back'."""
    menu = "  ".join("[%s] %s" % (k, label.lower())
                     for k, _, label in FIELD_LABELS)
    while True:
        print()
        choice = read_line("Edit: %s  [b] back: " % menu).strip().lower()
        if choice == "b":
            return
        field = None
        for key, fld, label in FIELD_LABELS:
            if choice == key:
                field = (fld, label)
        if field is None:
            continue
        fld, label = field
        if fld == "category":
            if edit_category(vault, item):
                return
            continue
        current = item.get(fld, "")
        if fld == "notes":
            print("Current notes:")
            print(current if current else "Empty!")
            item["notes"] = read_notes()
        else:
            print("Current %s: %s" % (label.lower(), current))
            if fld == "password":
                item[fld] = read_secret("New password: ")
            else:
                item[fld] = read_line("New %s: " % label.lower())
        vault.save()
        print("%s updated successfully." % label)
        return


def item_view(vault, item):
    """Returns 'search' or 'menu'."""
    while True:
        clear_screen()
        print_table([item], vault)
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        print()
        choice = read_line("[s] new search  [b] back to menu  [e] edit  "
                           "[d] delete: ").strip().lower()
        if choice == "s":
            return "search"
        if choice == "e":
            edit_flow(vault, item)
            continue
        if choice == "d":
            if ask_yes_no("Delete secret #%d '%s'?" % (item["id"],
                                                       item.get("name", ""))):
                vault.delete_item(item["id"])
                print("Secret #%d deleted." % item["id"])
                return "menu"
            continue
        return "menu"


def category_menu(vault):
    while True:
        clear_screen()
        print("Categories")
        print_category_table(vault)
        print()
        choice = read_line("[a] add category  [r] rename category  "
                           "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            cat_id = vault.add_category(name)
            print("Category #%d '%s' added." % (cat_id, name))
        elif choice == "r":
            print_category_table(vault)
            cat = vault.find_category(read_line("Category ID to rename: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            print_category_table(vault)
            cat = vault.find_category(read_line("Category ID to delete: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: category '%s' is assigned to at least one "
                      "secret and cannot be deleted." % cat["name"])
                continue
            if ask_yes_no("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("Category not deleted.")


def search_flow(vault):
    """Search prompt loop. Returns when control should go back to the menu."""
    while True:
        query = read_line(
            "Enter search query ([s] search, [a] add, [b] back, [q] quit): ")
        low = query.strip().lower()
        if len(query.strip()) == 1 and low in ("s", "a", "b", "q"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "b":
                return
            raise QuitProgram()
        if query.strip() == "":
            print("The search query cannot be empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = read_line("Choose a result by Item ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % len(vault.items))
        print()
        print("[s] search  [all] show all  [a] add  [cat] categories  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.sorted_items(), vault)
            search_flow(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)


def main():
    os.makedirs(vault_dir(), exist_ok=True)
    try:
        os.chmod(vault_dir(), 0o700)
    except OSError:
        pass
    try:
        if not os.path.exists(vault_path()):
            run_setup()
        vault = unlock()
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
