#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Encryption uses only the Python standard library:
  * PBKDF2-HMAC-SHA256 key derivation from the master key + config salt
  * HMAC-SHA256 in counter mode as a keystream cipher
  * HMAC-SHA256 encrypt-then-MAC authentication (also verifies the master key)
"""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
PAYLOAD_FORMAT = "vault-hmac-ctr-v1"
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_NOTE_LINES = 15
MAX_UNLOCK_ATTEMPTS = 3
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return os.path.join(vault_dir(), "config.json")


def payload_path():
    return os.path.join(vault_dir(), "vault.dat")


# --------------------------------------------------------------------------
# Input / output helpers
# --------------------------------------------------------------------------

class EndOfInput(Exception):
    pass


def read_line(prompt=""):
    try:
        return input(prompt)
    except EOFError:
        raise EndOfInput()


def read_secret(prompt):
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise EndOfInput()
    return read_line(prompt)


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


def print_banner():
    line = "=" * 44
    print(line)
    print("  " + APP_NAME)
    print("  Secure storage for your secrets")
    print(line)


def print_compact_banner():
    print("--- " + APP_NAME + " ---")


# --------------------------------------------------------------------------
# Crypto
# --------------------------------------------------------------------------

def derive_keys(master_key, salt):
    material = hashlib.pbkdf2_hmac(
        "sha256", master_key.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream_xor(enc_key, nonce, data):
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        chunk = data[pos:pos + len(block)]
        for i, b in enumerate(chunk):
            out[pos + i] = b ^ block[i]
        pos += len(block)
        counter += 1
    return bytes(out)


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    ciphertext = _keystream_xor(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return {
        "format": PAYLOAD_FORMAT,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
    }


def decrypt(keys, blob):
    """Return plaintext bytes, or None when the key is wrong / data tampered."""
    enc_key, mac_key = keys
    try:
        nonce = base64.b64decode(blob["nonce"])
        ciphertext = base64.b64decode(blob["ciphertext"])
        tag = base64.b64decode(blob["tag"])
    except (KeyError, TypeError, ValueError):
        return None
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, tag):
        return None
    return _keystream_xor(enc_key, nonce, ciphertext)


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------

def write_file_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config file has no salt")
    return cfg


class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @property
    def secrets(self):
        return self.data["secrets"]

    def save(self):
        plaintext = json.dumps(self.data).encode("utf-8")
        blob = encrypt(self.keys, plaintext)
        write_file_atomic(payload_path(), json.dumps(blob))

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
        c = self.get_category(cat_id) if cat_id is not None else None
        return c["name"] if c else ""

    def add_category(self, name):
        cat_id = self.data["next_cat_id"]
        self.data["next_cat_id"] = cat_id + 1
        self.categories.append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def rename_category(self, cat_id, name):
        self.get_category(cat_id)["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.secrets)

    def delete_category(self, cat_id):
        self.data["categories"] = [
            c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete(self, item_id):
        self.data["secrets"] = [s for s in self.secrets if s["id"] != item_id]
        self.save()

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.secrets.append({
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

    def sorted_secrets(self):
        return sorted(self.secrets, key=lambda s: s["id"])

    def get(self, item_id):
        for s in self.secrets:
            if s["id"] == item_id:
                return s
        return None

    def keyword_search(self, query):
        return [
            s for s in self.sorted_secrets()
            if query in s.get("name", "")
            or query in s.get("url", "")
            or query in s.get("login", "")
        ]


def try_unlock(master_key, salt):
    keys = derive_keys(master_key, salt)
    try:
        with open(payload_path(), "r", encoding="utf-8") as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return None
    plaintext = decrypt(keys, blob)
    if plaintext is None:
        return None
    try:
        data = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    data.setdefault("secrets", [])
    data.setdefault("categories", [])
    data.setdefault(
        "next_cat_id", max([c["id"] for c in data["categories"]] + [0]) + 1
    )
    data.setdefault(
        "next_id", max([s["id"] for s in data["secrets"]] + [0]) + 1
    )
    return Vault(keys, data)


# --------------------------------------------------------------------------
# Flows
# --------------------------------------------------------------------------

def run_setup():
    while True:
        print_banner()
        print("Hello and welcome! No vault was found, so let's create one.")
        print("Choose a master key (at least %d characters)." % MIN_KEY_LENGTH)
        key = read_secret("Choose a master key: ")
        confirm = read_secret("Enter the master key again: ")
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
    salt_hex = salt.hex()
    cfg = {"version": CONFIG_VERSION, "format": PAYLOAD_FORMAT,
           "kdf": "pbkdf2-sha256", "iterations": KDF_ITERATIONS,
           "salt": salt_hex}
    write_file_atomic(config_path(), json.dumps(cfg, indent=2))
    vault = Vault(derive_keys(key, salt), {"next_id": 1, "secrets": [],
                                         "categories": [], "next_cat_id": 1})
    vault.save()
    print("Your vault has been created.")
    print("Your salt is: %s" % salt_hex)
    print("Please write it down and keep it somewhere safe.")
    print()


def unlock(salt):
    print_banner()
    for _ in range(MAX_UNLOCK_ATTEMPTS):
        key = read_secret("Enter your master key: ")
        vault = try_unlock(key, salt)
        if vault is not None:
            return vault
        print("Error: incorrect master key.")
    print("Too many failed attempts. The vault is locked; "
          "the master key could not be verified.")
    sys.exit(0)


def render_table(columns, data):
    widths = [len(c) for c in columns]
    for r in data:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], len(cell))

    def fmt(cells):
        return "| " + " | ".join(
            c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = [sep, fmt(columns), sep]
    lines.extend(fmt(r) for r in data)
    lines.append(sep)
    return "\n".join(lines)


def format_table(rows, vault=None):
    if not rows:
        return "Empty!"
    data = [[str(s["id"]),
             vault.category_name(s.get("category")) if vault else "",
             s.get("name", ""), s.get("url", ""),
             s.get("login", "")] for s in rows]
    return render_table(COLUMNS, data)


def format_category_table(vault):
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return render_table(["ID", "Category"],
                        [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt):
    """Yes/no prompt, default No. Re-prompts on invalid input."""
    while True:
        answer = read_line("%s [y / n] (default: n): " % prompt).strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def ask_category_id(vault, prompt="Category ID: "):
    """Show the category table then ask for an ID. Returns category or None."""
    print(format_category_table(vault))
    raw = read_line(prompt).strip()
    if raw.isdigit():
        return vault.get_category(int(raw))
    return None


def read_notes():
    print("Notes (submit a blank line to finish, max %d lines):"
          % MAX_NOTE_LINES)
    lines = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def add_secret(vault):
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
    vault.add(name, url, login, password, notes, category)
    print("Secret saved in the vault.")


EDIT_FIELDS = [
    ("c", "category", "Category"),
    ("n", "name", "Name"),
    ("u", "url", "URL"),
    ("l", "login", "Login"),
    ("p", "password", "Password"),
    ("o", "notes", "Notes"),
]


def edit_item(vault, item):
    """Edit menu. Returns True after a successful edit, False on back."""
    while True:
        print("Edit: " + "  ".join("[%s] %s" % (k, label)
                                   for k, _, label in EDIT_FIELDS)
              + "  [b] back")
        choice = read_line("Choose a field to edit: ").strip().lower()
        if choice == "b":
            return False
        field = None
        for k, f, label in EDIT_FIELDS:
            if choice == k:
                field, flabel = f, label
        if field is None:
            print("Unknown option.")
            continue
        if field == "category":
            current = vault.category_name(item.get("category"))
            print("Current category: %s" % (current or "Empty!"))
            if not vault.categories:
                print("Empty!")
                continue
            cat = ask_category_id(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID. The secret was not changed.")
                continue
            item["category"] = cat["id"]
        elif field == "notes":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
        else:
            print("Current %s: %s" % (flabel.lower() if field != "url"
                                      else "URL", item.get(field, "")))
            prompt = "New %s: " % (flabel.lower() if field != "url" else "URL")
            if field == "password":
                item[field] = read_secret(prompt)
            else:
                item[field] = read_line(prompt)
        vault.save()
        print("%s updated." % flabel)
        return True


def show_item(vault, item):
    """Return the next action: 'search' or 'menu'."""
    clear_screen()
    while True:
        print(format_table([item], vault))
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        choice = read_line("[s] new search, [b] back to menu, [e] edit, "
                           "[d] delete: ").strip().lower()
        if choice == "s":
            return "search"
        if choice == "e":
            edit_item(vault, item)
            continue
        if choice == "d":
            if ask_yes_no("Delete this secret permanently?"):
                vault.delete(item["id"])
                print("Secret deleted.")
                return "menu"
            print("The secret was not deleted.")
            continue
        return "menu"


def manage_categories(vault):
    clear_screen()
    while True:
        print("Categories")
        print(format_category_table(vault))
        choice = read_line("[a] add category, [r] rename category, "
                           "[d] delete category, [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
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
                print("The category name cannot be empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat["id"], name)
            print("Category '%s' renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = ask_category_id(vault)
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: category '%s' is still assigned to at least "
                      "one secret and cannot be deleted." % cat["name"])
                continue
            if ask_yes_no("Delete category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("Category '%s' deleted." % cat["name"])
            else:
                print("The category was not deleted.")
        else:
            print("Unknown option.")


def search(vault):
    """Run the search prompt. Returns 'menu', 'add' or 'quit'."""
    while True:
        query = read_line("Enter search query ([b] back, [s] search, "
                          "[a] add, [q] quit): ")
        stripped = query.strip()
        if len(stripped) == 1 and stripped.lower() in ("s", "a", "q", "b"):
            cmd = stripped.lower()
            if cmd == "s":
                continue
            if cmd == "a":
                return "add"
            if cmd == "q":
                return "quit"
            return "menu"
        if stripped == "":
            print("The search query cannot be empty.")
            return "menu"

        results = None
        if stripped.isdigit():
            item = vault.get(int(stripped))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.keyword_search(query)

        if not results:
            print("No results found.")
            return "menu"
        if len(results) == 1:
            selected = results[0]
        else:
            print(format_table(results, vault))
            choice = read_line("Choose an item by ID: ").strip()
            ids = {str(s["id"]): s for s in results}
            if choice not in ids:
                return "menu"
            selected = ids[choice]
        if show_item(vault, selected) == "search":
            continue
        return "menu"


def main_menu(vault):
    while True:
        clear_screen()
        print_compact_banner()
        print("%d saved in the vault" % len(vault.secrets))
        print("[s] search  [all] show all  [a] add  [cat] categories  [q] quit")
        choice = read_line("> ").strip().lower()
        action = None
        if choice == "q":
            return
        if choice == "s":
            action = search(vault)
        elif choice == "all":
            print(format_table(vault.sorted_secrets(), vault))
            action = search(vault)
        elif choice == "a":
            action = "add"
        elif choice == "cat":
            manage_categories(vault)
        while action == "add":
            add_secret(vault)
            action = None
        if action == "quit":
            return


def main():
    try:
        os.makedirs(vault_dir(), exist_ok=True)
    except OSError as exc:
        print("Error: cannot create vault directory %s: %s"
              % (vault_dir(), exc))
        return 1

    try:
        if not os.path.exists(payload_path()):
            run_setup()
        if not os.path.exists(config_path()):
            print("Error: the vault exists but its config file (%s) is "
                  "missing. Cannot unlock the vault without the salt."
                  % config_path())
            return 1
        try:
            cfg = load_config()
            salt = bytes.fromhex(cfg["salt"])
        except (OSError, ValueError, TypeError) as exc:
            print("Error: the config file %s is invalid: %s"
                  % (config_path(), exc))
            return 1
        vault = unlock(salt)
        main_menu(vault)
        print("Goodbye!")
    except (EndOfInput, KeyboardInterrupt):
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
