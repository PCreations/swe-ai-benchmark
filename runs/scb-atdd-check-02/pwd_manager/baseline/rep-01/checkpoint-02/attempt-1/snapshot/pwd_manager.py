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

    # ---- categories -----------------------------------------------------

    @property
    def categories(self):
        return sorted(self.data.setdefault("categories", []), key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.data.setdefault("categories", []):
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text):
        text = (text or "").strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        if cat_id is None:
            return ""
        cat = self.get_category(cat_id)
        return cat["name"] if cat else ""

    def add_category(self, name):
        new_id = self.data.get("next_category_id", 1)
        self.data.setdefault("categories", []).append({"id": new_id, "name": name})
        self.data["next_category_id"] = new_id + 1
        self.save()
        return new_id

    def rename_category(self, cat_id, name):
        cat = self.get_category(cat_id)
        cat["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.data["secrets"])

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.data.get("categories", [])
                                   if c["id"] != cat_id]
        self.save()

    # ---- secrets --------------------------------------------------------

    def delete(self, secret_id):
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != secret_id]
        self.save()

    def add(self, name, url, login, password, notes, category=None):
        new_id = self.data.get("next_id", 1)
        self.data["secrets"].append({
            "id": new_id,
            "category": category,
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

def _render(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(sep)
    print(fmt(columns))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


def print_table(items, vault=None):
    items = sorted(items, key=lambda s: s["id"])
    if not items:
        print("Empty!")
        return
    rows = [(str(s["id"]),
             vault.category_name(s.get("category")) if vault else "",
             s.get("name", ""), s.get("url", ""), s.get("login", ""))
            for s in items]
    _render(COLUMNS, rows)


def print_categories(vault):
    cats = vault.categories
    if not cats:
        print("Empty!")
        return
    _render(("ID", "Category"), [(str(c["id"]), c["name"]) for c in cats])


def confirm(text):
    """Yes/no prompt, default No. Returns True only for 'y'."""
    while True:
        answer = prompt("%s [y / n] " % text).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print("Notes (submit a blank line to finish, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        line = prompt("")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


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
    category = None
    if vault.categories:
        print_categories(vault)
        cat = vault.find_category(prompt("Category ID (leave empty to skip): "))
        if cat is not None:
            category = cat["id"]
    name = prompt("Name: ")
    url = prompt("URL: ")
    login = prompt("Login: ")
    password = prompt_hidden("Password: ")
    notes = read_notes()
    new_id = vault.add(name, url, login, password, notes, category)
    print("Secret saved (ID %d)." % new_id)


EDIT_FIELDS = (
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
)


def edit_secret(vault, item):
    """Edit menu for a secret. Returns after a successful edit or on back."""
    while True:
        print("Edit secret %d:" % item["id"])
        print("  ".join("[%s] %s" % (k, label.lower()) for k, _, label in EDIT_FIELDS)
              + "  [b] back")
        choice = prompt("Field to edit: ").strip().lower()
        if choice in ("b", ""):
            return
        if choice == "q":
            raise QuitProgram()
        field = next((f for f in EDIT_FIELDS if f[0] == choice), None)
        if field is None:
            print("Unknown option.")
            continue
        _, key, label = field
        if key == "category":
            current = vault.category_name(item.get("category"))
            print("Current category: %s" % (current if current else "Empty!"))
            print_categories(vault)
            if not vault.categories:
                continue
            cat = vault.find_category(prompt("New category ID: "))
            if cat is None:
                print("Unknown category ID; nothing changed.")
                continue
            item["category"] = cat["id"]
        elif key == "notes":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
        elif key == "password":
            print("Current password: %s" % item.get("password", ""))
            item["password"] = prompt_hidden("New password: ")
        else:
            print("Current %s: %s" % (label, item.get(key, "")))
            item[key] = prompt("New %s: " % label)
        vault.save()
        print("%s updated." % label)
        return


def item_view(vault, item):
    """Show a single item. Returns an action: 'search' or 'menu'."""
    while True:
        clear_screen()
        print_table([item], vault)
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        choice = prompt("\n[s] new search  [e] edit  [d] delete  "
                        "[b] back to menu: ").strip().lower()
        if choice == "s":
            return "search"
        if choice == "q":
            raise QuitProgram()
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if confirm("Delete secret '%s'?" % item.get("name", "")):
                vault.delete(item["id"])
                print("Secret deleted.")
                return "menu"
            print("Secret kept.")
            continue
        return "menu"


def category_menu(vault):
    while True:
        clear_screen()
        print("Categories")
        print_categories(vault)
        choice = prompt("[a] add category  [r] rename category  "
                        "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = prompt("Category name: ").strip()
            if not name:
                print("Error: the category name is empty.")
                continue
            new_id = vault.add_category(name)
            print("Category '%s' added (ID %d)." % (name, new_id))
        elif choice == "r":
            print_categories(vault)
            cat = vault.find_category(prompt("Category ID to rename: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = prompt("New name: ").strip()
            if not name:
                print("Error: the category name is empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat["id"], name)
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            print_categories(vault)
            cat = vault.find_category(prompt("Category ID to delete: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: category '%s' is assigned to at least one secret "
                      "and cannot be deleted." % cat["name"])
                continue
            if confirm("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("Category kept.")
        else:
            print("Unknown option.")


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
            print_table(results, vault)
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
        print("[s] search   [all] show all   [a] add   [cat] categories   [q] quit")
        choice = prompt("> ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.secrets, vault)
            search_flow(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)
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
