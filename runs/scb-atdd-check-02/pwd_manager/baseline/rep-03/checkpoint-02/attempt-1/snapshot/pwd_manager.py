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

    @property
    def categories(self):
        return self.data["categories"]

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for c in self.categories:
            if c["id"] == cat_id:
                return c
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data["next_category_id"]
        self.data["next_category_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def category_in_use(self, cat_id):
        return any(it.get("category") == cat_id for it in self.items)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories
                                   if c["id"] != cat_id]
        self.save()

    def delete(self, item_id):
        self.data["items"] = [it for it in self.items if it["id"] != item_id]
        self.save()

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append({
            "id": item_id,
            "category": category,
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


def _ensure_categories(data):
    data.setdefault("categories", [])
    data.setdefault("next_category_id",
                    max([c["id"] for c in data["categories"]] or [0]) + 1)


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
    _ensure_categories(data)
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
                                                  "next_id": 1, "items": [],
                                                  "categories": [],
                                                  "next_category_id": 1})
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


def print_table(items, vault=None):
    if not items:
        print("Empty!")
        return
    rows = [(str(it["id"]),
             vault.category_name(it.get("category")) if vault else "",
             it.get("name", ""), it.get("url", ""), it.get("login", ""))
            for it in sorted(items, key=lambda i: i["id"])]
    _print_grid(COLUMNS, rows)


def _print_grid(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)).rstrip()

    print(fmt(columns))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def print_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        print("Empty!")
        return
    _print_grid(("ID", "Category"), [(str(c["id"]), c["name"]) for c in cats])


def ask_yes_no(prompt):
    """Ask a yes/no question (default No). Returns True for yes."""
    while True:
        ans = read_line("%s [y / n]: " % prompt).strip().lower()
        if ans == "y":
            return True
        if ans in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def ask_category_id(vault, prompt="Category ID: "):
    """Show the category table and ask for an ID. Returns category or None."""
    print_category_table(vault)
    raw = read_line(prompt).strip()
    if raw.isdigit():
        return vault.get_category(int(raw))
    return None


def read_notes():
    print("Notes (finish with a blank line, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        line = read_line("")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def add_secret(vault):
    print()
    print("Add a new secret")
    category = None
    if vault.categories:
        cat = ask_category_id(
            vault, "Category ID (leave empty for no category): ")
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    print("Secret saved with ID %d." % item_id)


EDIT_FIELDS = (
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
)


def edit_category(vault, item):
    current = vault.category_name(item.get("category"))
    print("Current category: %s" % (current if current else "Empty!"))
    if not vault.categories:
        print("Empty!")
        return False
    cat = ask_category_id(vault, "New category ID: ")
    if cat is None:
        print("Unknown category ID; nothing changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    return True


def edit_secret(vault, item):
    """Edit menu. Returns after one successful edit or on back."""
    while True:
        print()
        print("Edit: [c] category  [n] name  [u] URL  [l] login  "
              "[p] password  [o] notes  [b] back")
        choice = read_line("Edit> ").strip().lower()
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
            if edit_category(vault, item):
                print("Category updated.")
                return
            continue
        if key == "password":
            print("Current password: %s" % item.get("password", ""))
            item["password"] = read_secret("New password: ")
        elif key == "notes":
            print("Current notes:")
            print(item.get("notes", "") or "Empty!")
            item["notes"] = read_notes()
        else:
            print("Current %s: %s" % (label, item.get(key, "")))
            item[key] = read_line("New %s: " % label)
        vault.save()
        print("%s updated." % label)
        return


def item_view(vault, item):
    """Show one secret. Returns 's' to search again, otherwise None."""
    while True:
        clear_screen()
        compact_banner()
        print_table([item], vault)
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        print()
        choice = read_line(
            "[s] search  [b] back  [e] edit  [d] delete: ").strip().lower()
        if choice == "s":
            return "s"
        if choice == "q":
            raise QuitProgram()
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if ask_yes_no("Delete this secret permanently?"):
                vault.delete(item["id"])
                print("Secret deleted.")
                return None
            continue
        return None


def category_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print_category_table(vault)
        print()
        choice = read_line("[a] add category  [r] rename category  "
                           "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Category name cannot be empty.")
                continue
            cat_id = vault.add_category(name)
            print("Category '%s' added with ID %d." % (name, cat_id))
        elif choice == "r":
            cat = ask_category_id(vault)
            if cat is None:
                print("Unknown category ID.")
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("Category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = ask_category_id(vault)
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Cannot delete category '%s': it is still assigned to "
                      "at least one secret." % cat["name"])
                continue
            if ask_yes_no("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
        else:
            print("Unknown option.")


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
        print_table(results, vault)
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
        print("[s] search   [all] show all   [a] add   [cat] categories   [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.sorted_items(), vault)
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)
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
