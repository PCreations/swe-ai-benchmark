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

VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
CONFIG_PATH = os.path.join(VAULT_DIR, "config.json")
VAULT_PATH = os.path.join(VAULT_DIR, "vault.enc")

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
CATEGORY_COLUMNS = ("ID", "Name")


class QuitProgram(Exception):
    """Raised to exit the program cleanly."""


# --------------------------------------------------------------------------
# Input / output helpers
# --------------------------------------------------------------------------

def read_line(prompt=""):
    """Read a visible line from stdin; raise QuitProgram on EOF."""
    if sys.stdin.isatty():
        try:
            return input(prompt)
        except EOFError:
            print()
            raise QuitProgram()
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        print()
        raise QuitProgram()
    if prompt:
        # Mimic the newline a terminal echoes when Enter is pressed, so
        # following output starts on its own line.
        sys.stdout.write("\n")
        sys.stdout.flush()
    return line.rstrip("\r\n")


def read_secret(prompt):
    """Read a hidden entry when interactive; fall back to stdin when piped."""
    if sys.stdin.isatty():
        try:
            import termios
            fd = sys.stdin.fileno()
            old = termios.tcgetattr(fd)
        except (ImportError, OSError, ValueError, AttributeError):
            termios = None
        if termios is None:
            try:
                return getpass.getpass(prompt)
            except EOFError:
                print()
                raise QuitProgram()
        new = list(old)
        new[3] &= ~termios.ECHO
        try:
            # TCSADRAIN (unlike getpass's TCSAFLUSH) keeps type-ahead input.
            termios.tcsetattr(fd, termios.TCSADRAIN, new)
            sys.stdout.write(prompt)
            sys.stdout.flush()
            line = sys.stdin.readline()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            sys.stdout.write("\n")
            sys.stdout.flush()
        if not line:
            raise QuitProgram()
        return line.rstrip("\r\n")
    return read_line(prompt)


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def banner():
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner():
    print("--- Vault Password Manager ---")


# --------------------------------------------------------------------------
# Crypto / storage
# --------------------------------------------------------------------------

def derive_fernet(master_key, salt_hex, iterations):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes.fromhex(salt_hex),
        iterations=iterations,
    )
    return Fernet(base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8"))))


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @property
    def categories(self):
        self.data.setdefault("next_cat_id", 1)
        return self.data.setdefault("categories", [])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        self.categories  # ensure keys exist
        cat = {"id": self.data["next_cat_id"], "name": name}
        self.data["next_cat_id"] += 1
        self.categories.append(cat)
        self.save()
        return cat

    def category_in_use(self, cat_id):
        return any(i.get("category") == cat_id for i in self.items)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete(self, item):
        self.data["items"] = [i for i in self.items if i["id"] != item["id"]]
        self.save()

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        write_atomic(VAULT_PATH, self.fernet.encrypt(raw))

    def add(self, name, url, login, password, notes, category=None):
        item = {
            "id": self.data["next_id"],
            "category": category,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        }
        self.data["next_id"] += 1
        self.items.append(item)
        self.save()
        return item

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def keyword(self, query):
        return sorted(
            (i for i in self.items
             if query in i["name"] or query in i["url"] or query in i["login"]),
            key=lambda i: i["id"],
        )


def try_unlock(master_key, config):
    fernet = derive_fernet(master_key, config["salt"], config.get("iterations", KDF_ITERATIONS))
    with open(VAULT_PATH, "rb") as fh:
        token = fh.read()
    try:
        data = json.loads(fernet.decrypt(token).decode("utf-8"))
    except (InvalidToken, ValueError):
        return None
    return Vault(fernet, data)


# --------------------------------------------------------------------------
# Setup and unlock
# --------------------------------------------------------------------------

def run_setup():
    while True:
        banner()
        print("Hello and welcome! Let's create your vault.")
        # The whole prompt (instruction line included) is written only once
        # echo is disabled, so nothing typed in response can be echoed.
        key = read_secret("Choose a master key.\nmaster key: ")
        confirm = read_secret("Confirm master key:\nmaster key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key is too short (minimum %d).\n" % MIN_KEY_LENGTH)
            continue
        if key != confirm:
            print("Error: the master keys do not match.\n")
            continue
        break

    salt = secrets.token_hex(16)
    config = {"version": CONFIG_VERSION, "salt": salt, "iterations": KDF_ITERATIONS}
    write_atomic(CONFIG_PATH, json.dumps(config, indent=2).encode("utf-8"))
    vault = Vault(derive_fernet(key, salt, KDF_ITERATIONS), {"next_id": 1, "items": []})
    vault.save()
    print("Your vault has been created.")
    print("Config salt: %s" % salt)
    print("Please write down this salt and keep it somewhere safe.\n")


def run_unlock():
    if not os.path.exists(CONFIG_PATH):
        print("Error: the vault exists but its config file (%s) is missing. "
              "Cannot unlock the vault without its salt." % CONFIG_PATH, file=sys.stderr)
        sys.exit(2)
    try:
        config = load_config()
        config["salt"]
    except (OSError, ValueError, KeyError, TypeError):
        print("Error: the config file (%s) is unreadable or corrupted." % CONFIG_PATH,
              file=sys.stderr)
        sys.exit(2)

    banner()
    for attempt in range(MAX_ATTEMPTS):
        key = read_secret("Enter your master key: ")
        vault = try_unlock(key, config)
        if vault is not None:
            return vault
        remaining = MAX_ATTEMPTS - attempt - 1
        print("Error: wrong master key. %d attempt(s) left." % remaining)
    print("Too many failed attempts: the vault is locked. Invalid master key.")
    sys.exit(1)


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def _print_rows(columns, rows):
    widths = [max(len(columns[c]), *(len(r[c]) for r in rows)) for c in range(len(columns))]

    def fmt(row):
        cells = [row[0].rjust(widths[0])]
        cells += [cell.ljust(w) for cell, w in zip(row[1:], widths[1:])]
        return (" " + "  ".join(cells)).rstrip()

    print(fmt(columns))
    print(" " + "  ".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def print_table(items, vault):
    if not items:
        print("Empty!")
        return
    rows = [
        (str(i["id"]), vault.category_name(i.get("category")), i["name"], i["url"], i["login"])
        for i in sorted(items, key=lambda i: i["id"])
    ]
    _print_rows(COLUMNS, rows)


def print_categories(categories):
    if not categories:
        print("Empty!")
        return
    rows = [(str(c["id"]), c["name"]) for c in sorted(categories, key=lambda c: c["id"])]
    _print_rows(CATEGORY_COLUMNS, rows)


def read_notes():
    print("Notes (finish with an empty line):")
    notes = []
    while True:
        line = read_line()
        if line == "":
            break
        if line.strip() and len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def confirm(question):
    """Yes/no prompt defaulting to No; re-prompts on anything else."""
    while True:
        answer = read_line("%s [y / n]: " % question).strip().lower()
        if answer == "y":
            return True
        if answer in ("", "n"):
            return False
        print("Please answer y or n.")


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------

class App:
    def __init__(self, vault):
        self.vault = vault

    # -- helpers -----------------------------------------------------------

    def choose_category(self, prompt="Category ID: "):
        """Show the category table and ask for an ID; return the category or None."""
        print_categories(self.vault.categories)
        answer = read_line(prompt).strip()
        if answer.isdigit():
            return self.vault.get_category(int(answer))
        return None

    # -- categories --------------------------------------------------------

    def categories_menu(self):
        while True:
            clear_screen()
            compact_banner()
            print("Categories")
            print_categories(self.vault.categories)
            choice = read_line("[a] add category   [r] rename category   "
                               "[d] delete category   [b] back: ").strip().lower()
            if choice == "a":
                name = read_line("Category name: ").strip()
                if not name:
                    print("The category name is empty.")
                    continue
                cat = self.vault.add_category(name)
                print("Category '%s' added (ID %d)." % (cat["name"], cat["id"]))
            elif choice == "r":
                cat = self.choose_category()
                if cat is None:
                    print("Unknown category.")
                    continue
                name = read_line("New name for '%s': " % cat["name"]).strip()
                if not name:
                    print("The category name is empty. Nothing changed.")
                    continue
                cat["name"] = name
                self.vault.save()
                print("Category renamed to '%s'." % name)
            elif choice == "d":
                cat = self.choose_category()
                if cat is None:
                    print("Unknown category.")
                    continue
                if self.vault.category_in_use(cat["id"]):
                    print("Cannot delete category '%s': it is still assigned to "
                          "at least one secret." % cat["name"])
                    continue
                if confirm("Delete category '%s'?" % cat["name"]):
                    self.vault.delete_category(cat["id"])
                    print("Category '%s' deleted." % cat["name"])
            elif choice == "b":
                return

    def menu_loop(self):
        while True:
            clear_screen()
            compact_banner()
            print("%d saved in the vault" % len(self.vault.items))
            print("(s)earch   (all) show all   (a)dd   (cat) categories   (q)uit")
            choice = read_line("> ").strip().lower()
            if choice == "s":
                self.search()
            elif choice == "all":
                print_table(self.vault.items, self.vault)
                self.search()
            elif choice == "cat":
                self.categories_menu()
            elif choice == "a":
                self.add()
            elif choice == "q":
                raise QuitProgram()

    def add(self):
        print("Add a new secret")
        category = None
        if self.vault.categories:
            cat = self.choose_category("Category ID (empty to skip): ")
            category = cat["id"] if cat else None
        name = read_line("Name: ")
        url = read_line("URL: ")
        login = read_line("Login: ")
        password = read_secret("Password: ")
        notes = read_notes()
        self.vault.add(name, url, login, password, notes, category)
        print("Secret saved!")

    def search(self):
        query = read_line("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ")
        if len(query) == 1 and query.lower() in "sabq":
            cmd = query.lower()
            if cmd == "s":
                return self.search()
            if cmd == "a":
                return self.add()
            if cmd == "q":
                raise QuitProgram()
            return None
        if query == "":
            print("The search query is empty.")
            return None

        results = []
        if query.isdigit():
            item = self.vault.get(int(query))
            if item is not None:
                results = [item]
        if not results:
            results = self.vault.keyword(query)

        if not results:
            print("No results found.")
            return None
        if len(results) == 1:
            return self.item_view(results[0])

        print_table(results, self.vault)
        choice = read_line("Choose an item by ID: ").strip()
        for item in results:
            if choice == str(item["id"]):
                return self.item_view(item)
        return None

    def item_view(self, item):
        message = None
        while True:
            clear_screen()
            if message:
                print(message)
            print_table([item], self.vault)
            if item["notes"]:
                print()
                print("Notes:")
                print(item["notes"])
            print()
            choice = read_line("[s] new search   [b] back   [e] edit   [d] delete: ").strip().lower()
            message = None
            if choice == "s":
                return self.search()
            if choice == "e":
                message = self.edit(item)
                continue
            if choice == "d":
                if confirm("Delete secret '%s'?" % item["name"]):
                    self.vault.delete(item)
                    print("Secret '%s' deleted." % item["name"])
                    return None
                continue
            return None

    def edit(self, item):
        """Edit menu; returns a confirmation message or None if nothing changed."""
        fields = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}
        while True:
            choice = read_line("Edit: [c] category  [n] name  [u] URL  [l] login  "
                               "[p] password  [o] notes  [b] back: ").strip().lower()
            if choice == "b":
                return None
            if choice == "c":
                current = self.vault.category_name(item.get("category"))
                print("Current category: %s" % (current or "Empty!"))
                if not self.vault.categories:
                    print("Empty!")
                    continue
                cat = self.choose_category("New category ID: ")
                if cat is None:
                    print("Unknown category. Nothing changed.")
                    continue
                item["category"] = cat["id"]
                self.vault.save()
                print("Category updated.")
                return "Category updated."
            if choice in fields:
                key, label = fields[choice]
                print("Current %s: %s" % (label, item[key]))
                item[key] = read_line("New %s: " % label)
            elif choice == "p":
                print("Current password: %s" % item["password"])
                item["password"] = read_secret("New password: ")
                label = "Password"
            elif choice == "o":
                print("Current notes:")
                print(item["notes"] or "Empty!")
                item["notes"] = read_notes()
                label = "Notes"
            else:
                print("Unknown choice.")
                continue
            self.vault.save()
            message = "%s updated." % label
            print(message)
            return message


def main():
    os.makedirs(VAULT_DIR, exist_ok=True)
    try:
        if not os.path.exists(VAULT_PATH):
            run_setup()
        vault = run_unlock()
        App(vault).menu_loop()
    except (QuitProgram, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
