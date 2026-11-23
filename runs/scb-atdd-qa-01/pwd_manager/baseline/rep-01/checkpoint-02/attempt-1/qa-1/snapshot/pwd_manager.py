#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys

VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
CONFIG_FILE = os.path.join(VAULT_DIR, "config.json")
VAULT_FILE = os.path.join(VAULT_DIR, "vault.enc")

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LEN = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]
MAGIC = b"PWV1"


# --------------------------------------------------------------------------- #
# I/O helpers
# --------------------------------------------------------------------------- #
class EndOfInput(Exception):
    pass


def out(text=""):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def read_line(prompt=""):
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        raise EndOfInput()
    if prompt and not sys.stdin.isatty():
        # Input is not echoed when piped; keep subsequent output on its own line.
        sys.stdout.write("\n")
        sys.stdout.flush()
    return line.rstrip("\r\n")


def read_secret(prompt):
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise EndOfInput()
    return read_line(prompt)


def clear_screen():
    sys.stdout.write("\033[H\033[2J")
    sys.stdout.flush()


def banner():
    out("=" * 44)
    out("          Vault Password Manager")
    out("=" * 44)


def compact_banner():
    out("--- Vault Password Manager ---")


# --------------------------------------------------------------------------- #
# Crypto (stdlib only): PBKDF2 key derivation, HMAC-SHA256 CTR keystream,
# encrypt-then-MAC with HMAC-SHA256.
# --------------------------------------------------------------------------- #
def derive_keys(master, salt):
    material = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream(enc_key, nonce, length):
    blocks = []
    counter = 0
    total = 0
    while total < length:
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        blocks.append(block)
        total += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    return MAGIC + nonce + tag + ct


class DecryptionError(Exception):
    pass


def decrypt(keys, blob):
    enc_key, mac_key = keys
    if len(blob) < 4 + 16 + 32 or blob[:4] != MAGIC:
        raise DecryptionError("corrupt vault")
    nonce = blob[4:20]
    tag = blob[20:52]
    ct = blob[52:]
    expected = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise DecryptionError("bad key")
    stream = _keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream))


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
def write_file_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config missing salt")
    return cfg


class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    @property
    def categories(self):
        return self.data.setdefault("categories", [])

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data.get("next_cat_id", 1)
        self.data["next_cat_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def rename_category(self, cat_id, name):
        self.get_category(cat_id)["name"] = name
        self.save()

    def category_usage(self, cat_id):
        return sum(1 for i in self.items if i.get("category") == cat_id)

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.categories
                                   if c["id"] != cat_id]
        self.save()

    def delete_item(self, item_id):
        self.data["items"] = [i for i in self.items if i["id"] != item_id]
        self.save()

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        write_file_atomic(VAULT_FILE, encrypt(self.keys, raw))

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append(
            {
                "id": item_id,
                "name": name,
                "url": url,
                "login": login,
                "password": password,
                "notes": notes,
                "category": category,
            }
        )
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
        return [
            i
            for i in self.sorted_items()
            if query in i["name"] or query in i["url"] or query in i["login"]
        ]


def open_vault(master, salt):
    keys = derive_keys(master, salt)
    with open(VAULT_FILE, "rb") as fh:
        blob = fh.read()
    data = json.loads(decrypt(keys, blob).decode("utf-8"))
    data.setdefault("categories", [])
    data.setdefault("next_cat_id", 1)
    return Vault(keys, data)


# --------------------------------------------------------------------------- #
# Display
# --------------------------------------------------------------------------- #
def _render(columns, rows):
    widths = [len(c) for c in columns]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return "  ".join(c.ljust(widths[n]) for n, c in enumerate(cells)).rstrip()

    out(fmt(columns))
    out("  ".join("-" * w for w in widths))
    for row in rows:
        out(fmt(row))


def print_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        out("Empty!")
        return
    _render(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def print_table(items, vault=None):
    if not items:
        out("Empty!")
        return
    rows = [
        [str(i["id"]),
         vault.category_name(i.get("category")) if vault else "",
         i.get("name", ""), i.get("url", ""), i.get("login", "")]
        for i in sorted(items, key=lambda x: x["id"])
    ]
    widths = [len(c) for c in COLUMNS]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return "  ".join(c.ljust(widths[n]) for n, c in enumerate(cells)).rstrip()

    out(fmt(COLUMNS))
    out("  ".join("-" * w for w in widths))
    for row in rows:
        out(fmt(row))


# --------------------------------------------------------------------------- #
# Flows
# --------------------------------------------------------------------------- #
class QuitProgram(Exception):
    pass


def setup():
    while True:
        banner()
        out("Hello and welcome! Let's set up your new vault.")
        out("Choose a master key (at least %d characters)." % MIN_KEY_LEN)
        key = read_secret("master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LEN:
            out("Error: the master key must be at least %d characters long."
                % MIN_KEY_LEN)
            continue
        if key != confirm:
            out("Error: the master keys do not match.")
            continue
        break

    salt = secrets.token_bytes(16)
    salt_text = base64.b64encode(salt).decode("ascii")
    cfg = {"version": CONFIG_VERSION, "format": "pwv1",
           "kdf": "pbkdf2-sha256", "iterations": KDF_ITERATIONS,
           "salt": salt_text}
    write_file_atomic(CONFIG_FILE, json.dumps(cfg, indent=2).encode("utf-8"))
    vault = Vault(derive_keys(key, salt), {"next_id": 1, "items": [],
                               "categories": [], "next_cat_id": 1})
    vault.save()
    out("Your vault has been created.")
    out("Your salt is: %s" % salt_text)
    out("Please write down this salt and keep it somewhere safe.")


def unlock():
    try:
        cfg = load_config()
        salt = base64.b64decode(cfg["salt"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        out("Error: the vault config file %s is missing or unreadable (%s). "
            "Cannot unlock the vault without it." % (CONFIG_FILE, exc))
        sys.exit(2)
    banner()
    for _ in range(MAX_ATTEMPTS):
        key = read_secret("Enter master key: ")
        try:
            return open_vault(key, salt)
        except (DecryptionError, ValueError):
            out("Error: invalid master key.")
    out("Too many failed attempts. The vault is locked: master key rejected.")
    sys.exit(1)


def confirm(prompt):
    """Yes/no prompt with a default of No. Returns True only for 'y'."""
    while True:
        answer = read_line("%s [y / n]: " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        out("Please answer 'y' or 'n'.")


def read_notes():
    out("Notes (finish with a blank line, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        try:
            line = read_line("")
        except EndOfInput:
            break
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def choose_category_id(vault, prompt="Category ID: "):
    """Show the category table then ask for an ID. Returns the matching
    category or None (empty / unknown input)."""
    print_category_table(vault)
    answer = read_line(prompt).strip()
    if answer.isdigit():
        return vault.get_category(int(answer))
    return None


def add_secret(vault):
    out("Add a new secret")
    category = None
    if vault.categories:
        cat = choose_category_id(
            vault, "Category ID (leave empty for no category): ")
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    out("Secret saved with ID %d." % item_id)


# --------------------------------------------------------------------------- #
# Categories
# --------------------------------------------------------------------------- #
def category_add(vault):
    name = read_line("Category name: ").strip()
    if not name:
        out("Error: the category name cannot be empty.")
        return
    cat_id = vault.add_category(name)
    out("Category '%s' added with ID %d." % (name, cat_id))


def category_rename(vault):
    cat = choose_category_id(vault, "Category ID to rename: ")
    if cat is None:
        out("Error: unknown category ID.")
        return
    name = read_line("New category name: ").strip()
    if not name:
        out("Error: the category name cannot be empty.")
        return
    old = cat["name"]
    vault.rename_category(cat["id"], name)
    out("Category '%s' renamed to '%s'." % (old, name))


def category_delete(vault):
    cat = choose_category_id(vault, "Category ID to delete: ")
    if cat is None:
        out("Error: unknown category ID.")
        return
    used = vault.category_usage(cat["id"])
    if used:
        out("Error: cannot delete category '%s': it is in use (still "
            "assigned to %d secret(s)). Nothing was changed."
            % (cat["name"], used))
        return
    if confirm("Delete category '%s'?" % cat["name"]):
        vault.delete_category(cat["id"])
        out("Category '%s' deleted." % cat["name"])
    else:
        out("Category not deleted.")


def category_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        out("Categories")
        print_category_table(vault)
        out()
        choice = read_line(
            "(a) add category  |  (r) rename category  |  "
            "(d) delete category  |  (b) back: ").strip().lower()
        if choice == "a":
            category_add(vault)
        elif choice == "r":
            category_rename(vault)
        elif choice == "d":
            category_delete(vault)
        elif choice == "b":
            return
        else:
            out("Unknown option.")


# --------------------------------------------------------------------------- #
# Editing
# --------------------------------------------------------------------------- #
EDIT_FIELDS = {
    "c": "category", "category": "category",
    "n": "name", "name": "name",
    "u": "url", "url": "url",
    "l": "login", "login": "login",
    "p": "password", "password": "password",
    "o": "notes", "t": "notes", "notes": "notes", "note": "notes",
    "1": "category", "2": "name", "3": "url", "4": "login",
    "5": "password", "6": "notes",
}
FIELD_LABELS = {"name": "Name", "url": "URL", "login": "Login",
                "password": "Password", "notes": "Notes"}


def edit_category(vault, item):
    current = vault.category_name(item.get("category"))
    out("Current category: %s" % (current if current else "Empty!"))
    if not vault.categories:
        print_category_table(vault)
        return False
    cat = choose_category_id(vault, "New category ID: ")
    if cat is None:
        out("Unknown category ID. Nothing changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    out("Category updated to '%s'." % cat["name"])
    return True


def edit_secret(vault, item):
    """Edit menu. Returns after a successful edit or when the user backs out."""
    while True:
        out()
        out("Edit menu:")
        out("  (c) category  |  (n) name  |  (u) URL  |  (l) login  |  "
            "(p) password  |  (o) notes  |  (b) back without changes")
        choice = read_line("Choose what you would like to edit: "
                           ).strip().lower()
        if choice in ("b", "back", "q", "0", ""):
            return
        field = EDIT_FIELDS.get(choice)
        if field is None:
            out("Unknown option.")
            continue
        if field == "category":
            if edit_category(vault, item):
                return
            continue
        label = FIELD_LABELS[field]
        if field == "password":
            out("Current password: %s" % item.get("password", ""))
            item["password"] = read_secret("New password: ")
        elif field == "notes":
            out("Current notes:")
            out(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
        else:
            out("Current %s: %s" % (label, item.get(field, "")))
            item[field] = read_line("New %s: " % label)
        vault.save()
        out("%s updated." % label)
        return


def delete_secret(vault, item):
    if confirm("Delete secret '%s'?" % item.get("name", "")):
        vault.delete_item(item["id"])
        out("Secret '%s' deleted." % item.get("name", ""))
        return True
    out("Secret not deleted.")
    return False


def item_view(vault, item):
    while True:
        clear_screen()
        compact_banner()
        print_table([item], vault)
        if item.get("notes"):
            out()
            out("Notes:")
            out(item["notes"])
        out()
        choice = read_line(
            "(s)earch again  |  (b)ack to menu  |  (e)dit  |  (d)elete: "
        ).strip().lower()
        if choice == "s":
            return "search"
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if delete_secret(vault, item):
                return None
            continue
        return None


def search(vault):
    """Run the search prompt. Returns None to go back to the menu."""
    while True:
        query = read_line(
            "(s)earch  (a)dd  (b)ack  (q)uit\nEnter search query: "
        )
        short = query.strip().lower()
        if len(query.strip()) == 1 and short in ("s", "a", "b", "q"):
            if short == "s":
                continue
            if short == "a":
                add_secret(vault)
                return None
            if short == "b":
                return None
            raise QuitProgram()
        if query.strip() == "":
            out("The search query is empty.")
            return None

        results = None
        if query.strip().isdigit():
            item = vault.get(int(query.strip()))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.search(query)

        if not results:
            out("No results found.")
            return None
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = read_line("Choose a result by Item ID: ").strip()
            selected = None
            if choice.isdigit():
                for r in results:
                    if r["id"] == int(choice):
                        selected = r
                        break
            if selected is None:
                return None
        if item_view(vault, selected) == "search":
            continue
        return None


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        out("%d saved in the vault" % len(vault.items))
        out("(s)earch  |  show (all)  |  (a)dd  |  (cat)egories  |  (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.sorted_items(), vault)
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)
        else:
            out("Unknown option.")


def main():
    os.makedirs(VAULT_DIR, exist_ok=True)
    try:
        if not os.path.exists(VAULT_FILE):
            setup()
        vault = unlock()
        main_menu(vault)
    except QuitProgram:
        out("Goodbye!")
    except (EndOfInput, KeyboardInterrupt):
        out()
        out("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
