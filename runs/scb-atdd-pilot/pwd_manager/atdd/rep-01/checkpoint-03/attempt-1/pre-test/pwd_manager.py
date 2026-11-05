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
CATEGORY_COLUMNS = ("ID", "Category")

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
        vault = cls(Fernet(key), {"next_id": 1, "items": [],
                                  "next_category_id": 1, "categories": []})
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
        data.setdefault("categories", [])
        data.setdefault("next_category_id", 1)
        return cls(fernet, data)

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_bytes(token)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes, category=None):
        item = {"id": self.data["next_id"], "name": name, "url": url,
                "login": login, "password": password, "notes": notes,
                "category": category}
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

    def delete(self, item_id):
        self.data["items"] = [i for i in self.items if i["id"] != item_id]
        self.save()

    def update(self, item, field, value):
        item[field] = value
        self.save()

    # -- categories

    @property
    def categories(self):
        return self.data["categories"]

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text):
        """Look up a category by its ID typed as text; None if unknown."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat = {"id": self.data["next_category_id"], "name": name}
        self.data["next_category_id"] += 1
        self.categories.append(cat)
        self.save()
        return cat

    def rename_category(self, cat, name):
        cat["name"] = name
        self.save()

    def category_usage(self, cat_id):
        return sum(1 for i in self.items if i.get("category") == cat_id)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [i for i in self.sorted_items()
                if query in i["name"] or query in i["url"] or query in i["login"]]


# ---------------------------------------------------------------- display


def format_grid(columns, rows):
    widths = [max(len(columns[c]), *(len(r[c]) for r in rows)) for c in range(len(columns))]

    def fmt(cells):
        return "| " + " | ".join(cell.ljust(w) for cell, w in zip(cells, widths)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = [sep, fmt(columns), sep] + [fmt(r) for r in rows] + [sep]
    return "\n".join(lines)


def render_table(items, vault=None):
    if not items:
        return "Empty!"

    def cat_name(item):
        return vault.category_name(item.get("category")) if vault else ""

    rows = [[str(i["id"]), cat_name(i), i["name"], i["url"], i["login"]]
            for i in sorted(items, key=lambda i: i["id"])]
    return format_grid(COLUMNS, rows)


def render_categories(vault):
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return format_grid(CATEGORY_COLUMNS, [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt):
    """Ask a yes/no question; default is No. Re-prompts on anything else."""
    while True:
        answer = read_line("%s [y / n]: " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False


def read_notes():
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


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
    category = None
    if vault.categories:
        print(render_categories(vault))
        cat = vault.find_category(read_line("Category ID (leave empty to skip): "))
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    print("Notes (finish with a blank line, max %d lines):" % MAX_NOTE_LINES)
    notes = read_notes()
    item = vault.add(name, url, login, password, notes, category)
    print("Secret '%s' saved with ID %d." % (item["name"], item["id"]))


EDIT_FIELDS = (("c", "category"), ("n", "name"), ("u", "url"), ("l", "login"),
               ("p", "password"), ("o", "notes"))
EDIT_PROMPT = "  ".join("[%s] %s" % kv for kv in EDIT_FIELDS) + "  [b] back: "


def edit_category(vault, item):
    """Returns True when the category was changed."""
    current = vault.category_name(item.get("category"))
    print("Current category: %s" % (current or "Empty!"))
    print(render_categories(vault))
    if not vault.categories:
        return False
    cat = vault.find_category(read_line("New category ID: "))
    if cat is None:
        print("Unknown category ID; the category was not changed.")
        return False
    vault.update(item, "category", cat["id"])
    print("Category changed to '%s'." % cat["name"])
    return True


def edit_field(vault, item, field):
    if field == "password":
        print("Current password: %s" % ("*" * 8 if item.get("password") else "Empty!"))
        value = read_hidden("New password: ")
    elif field == "notes":
        print("Current notes:")
        print(item.get("notes") or "Empty!")
        print("New notes (finish with a blank line, max %d lines):" % MAX_NOTE_LINES)
        value = read_notes()
    else:
        print("Current %s: %s" % (field, item.get(field, "")))
        value = read_line("New %s: " % field)
    vault.update(item, field, value)
    print("The %s was updated." % field)


def edit_item(vault, item):
    keys = dict(EDIT_FIELDS)
    while True:
        print("Edit secret")
        choice = read_line(EDIT_PROMPT).strip().lower()
        if choice == "b":
            return
        field = keys.get(choice)
        if field is None:
            continue
        if field == "category":
            if edit_category(vault, item):
                return
            continue
        edit_field(vault, item, field)
        return


def show_item(vault, item):
    clear_screen()
    print(COMPACT_BANNER)
    print(render_table([item], vault))
    if item.get("notes"):
        print("Notes:")
        print(item["notes"])


def item_view(vault, item):
    """Show a single item. Returns 's' for a new search or 'b' for the menu."""
    show_item(vault, item)
    while True:
        choice = read_line("[s] new search, [b] back to menu, [e] edit, [d] delete: ").strip().lower()
        if choice in ("s", "b"):
            return choice
        if choice == "e":
            edit_item(vault, item)
            show_item(vault, item)
        elif choice == "d":
            if confirm("Delete secret '%s' permanently?" % item["name"]):
                vault.delete(item["id"])
                print("Secret '%s' deleted." % item["name"])
                return "b"
            print("The secret was kept.")


def pick_category(vault):
    print(render_categories(vault))
    if not vault.categories:
        return None
    cat = vault.find_category(read_line("Category ID: "))
    if cat is None:
        print("Unknown category ID.")
    return cat


def categories_menu(vault):
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        print("Categories")
        print(render_categories(vault))
        choice = read_line("[a] add category  [r] rename category  [d] delete category"
                           "  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            cat = vault.add_category(name)
            print("Category '%s' added with ID %d." % (cat["name"], cat["id"]))
        elif choice == "r":
            cat = pick_category(vault)
            if cat is None:
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat, name)
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = pick_category(vault)
            if cat is None:
                continue
            used = vault.category_usage(cat["id"])
            if used:
                print("Cannot delete category '%s': it is assigned to %d secret(s)."
                      % (cat["name"], used))
                continue
            if confirm("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("The category was kept.")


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
            print(render_table(results, vault))
            choice = read_line("Select a result by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "s":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        print("%d saved in the vault" % len(vault.items))
        print("[s] search  [all] show all  [a] add  [cat] categories  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print(render_table(vault.sorted_items(), vault))
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            categories_menu(vault)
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
