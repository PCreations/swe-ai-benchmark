#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Cryptography uses only the standard library:
  * key derivation: PBKDF2-HMAC-SHA256 with a random per-vault salt
  * encryption: HMAC-SHA256 in counter mode as a keystream (random nonce)
  * integrity / key check: encrypt-then-MAC with HMAC-SHA256
"""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
from pathlib import Path

FORMAT_VERSION = 1
KDF_ITERATIONS = 200_000
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
MIN_KEY_LENGTH = 8

CLEAR = "\033[2J\033[H"
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]

BANNER = r"""
+------------------------------------------+
|          Vault Password Manager          |
+------------------------------------------+
"""
COMPACT_BANNER = "== Vault Password Manager =="


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


class VaultError(Exception):
    """Raised for unrecoverable vault problems."""


# --------------------------------------------------------------------- paths


def vault_dir():
    return Path.home() / ".vault"


def config_path():
    return vault_dir() / "config.json"


def payload_path():
    return vault_dir() / "vault.dat"


# -------------------------------------------------------------------- crypto


def derive_keys(master, salt):
    material = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream(key, nonce, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    cipher = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    return nonce + tag + cipher


def decrypt(keys, blob):
    """Return plaintext, or None if the key is wrong / data tampered."""
    enc_key, mac_key = keys
    if len(blob) < 48:
        return None
    nonce, tag, cipher = blob[:16], blob[16:48], blob[48:]
    expected = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return None
    stream = _keystream(enc_key, nonce, len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream))


# --------------------------------------------------------------------- vault


class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @property
    def secrets(self):
        return self.data["secrets"]

    @property
    def categories(self):
        self.data.setdefault("next_category_id", 1)
        return self.data.setdefault("categories", [])

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def category_by_id(self, cat_id):
        for c in self.categories:
            if c["id"] == cat_id:
                return c
        return None

    def resolve_category(self, text):
        """Return the category matching a user-typed ID, or None."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.category_by_id(int(text))

    def category_name(self, cat_id):
        cat = self.category_by_id(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cats = self.categories
        new_id = self.data["next_category_id"]
        self.data["next_category_id"] = new_id + 1
        cats.append({"id": new_id, "name": name})
        self.save()
        return new_id

    def rename_category(self, cat, name):
        cat["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.secrets)

    def delete_category(self, cat):
        self.categories.remove(cat)
        self.save()

    def delete_secret(self, item):
        self.secrets.remove(item)
        self.save()

    def count(self):
        return len(self.secrets)

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        blob = base64.b64encode(encrypt(self.keys, raw))
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes, category=None):
        new_id = self.data["next_id"]
        self.data["next_id"] = new_id + 1
        self.secrets.append(
            {
                "id": new_id,
                "name": name,
                "url": url,
                "login": login,
                "password": password,
                "notes": notes,
                "category": category,
            }
        )
        self.save()
        return new_id

    def sorted_secrets(self):
        return sorted(self.secrets, key=lambda s: s["id"])

    def by_id(self, item_id):
        for s in self.secrets:
            if s["id"] == item_id:
                return s
        return None

    def search(self, query):
        if query.isdigit():
            found = self.by_id(int(query))
            if found is not None:
                return [found]
        return [
            s
            for s in self.sorted_secrets()
            if query in s["name"] or query in s["url"] or query in s["login"]
        ]


def load_config():
    path = config_path()
    if not path.is_file():
        raise VaultError(
            f"Error: vault data found but config file {path} is missing. "
            "The vault cannot be opened without its salt."
        )
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        salt = bytes.fromhex(cfg["salt"])
    except (ValueError, KeyError, TypeError) as exc:
        raise VaultError(f"Error: config file {path} is corrupted ({exc}).")
    return cfg, salt


def try_unlock(master, salt):
    keys = derive_keys(master, salt)
    try:
        blob = base64.b64decode(payload_path().read_bytes())
    except (ValueError, OSError):
        raise VaultError("Error: vault payload is unreadable.")
    raw = decrypt(keys, blob)
    if raw is None:
        return None
    return Vault(keys, json.loads(raw.decode("utf-8")))


# ------------------------------------------------------------------------ io


def read_line(prompt=""):
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        print()
        raise QuitProgram()
    return line.rstrip("\r\n")


def read_secret(prompt):
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise QuitProgram()
    return read_line(prompt)


def clear_screen():
    sys.stdout.write(CLEAR)
    sys.stdout.flush()


def _grid(columns, rows):
    widths = [
        max(len(columns[i]), *(len(r[i]) for r in rows)) for i in range(len(columns))
    ]
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    lines = [sep, fmt(columns), sep]
    lines += [fmt(r) for r in rows]
    lines.append(sep)
    return "\n".join(lines)


def render_table(items, vault=None):
    if not items:
        return "Empty!"
    rows = [
        [str(s["id"]), vault.category_name(s.get("category")) if vault else "",
         s["name"], s["url"], s["login"]]
        for s in items
    ]
    return _grid(COLUMNS, rows)


def render_categories(vault):
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return _grid(["ID", "Category"], [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt):
    """Yes/no question with a default of No; re-prompts on invalid input."""
    while True:
        answer = read_line(f"{prompt} [y / n] (default: n): ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with an empty line):")
    notes = []
    while True:
        line = read_line("> ")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


# --------------------------------------------------------------------- flows


def run_setup():
    while True:
        print(BANNER)
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters.\n")
            continue
        if key != confirm:
            print("Error: the master keys do not match.\n")
            continue
        break

    salt = secrets.token_bytes(16)
    cfg = {"version": FORMAT_VERSION, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS, "salt": salt.hex()}
    config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    vault = Vault(derive_keys(key, salt), {"version": FORMAT_VERSION,
                                           "next_id": 1, "secrets": [],
                                           "next_category_id": 1,
                                           "categories": []})
    vault.save()
    print("Vault created successfully.")
    print(f"Your salt is: {salt.hex()}")
    print("Please write it down and keep it somewhere safe.\n")


def run_unlock():
    _cfg, salt = load_config()
    print(BANNER)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_secret("Enter master key: ")
        vault = try_unlock(key, salt)
        if vault is not None:
            return vault
        remaining = MAX_ATTEMPTS - attempt
        if remaining:
            print(f"Error: wrong master key ({remaining} attempt(s) left).")
    print("Too many failed attempts: vault locked. Wrong master key, exiting.")
    return None


def add_flow(vault):
    print("\nAdd a new secret")
    category = None
    if vault.categories:
        print(render_categories(vault))
        cat = vault.resolve_category(
            read_line("Category ID (leave empty for no category): "))
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    notes = read_notes()
    new_id = vault.add(name, url, login, password, notes, category)
    print(f"Secret '{name}' saved with ID {new_id}.")


EDIT_MENU = ("[c] category  [n] name  [u] url  [l] login  [p] password  "
             "[o] notes  [b] back")
TEXT_FIELDS = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}


def edit_category(vault, item):
    """Returns True when the edit flow should go back to the item view."""
    current = vault.category_name(item.get("category"))
    print(f"Current category: {current or 'Empty!'}")
    print(render_categories(vault))
    if not vault.categories:
        return False
    cat = vault.resolve_category(read_line("New category ID: "))
    if cat is None:
        print("Unknown category ID: nothing changed.")
        return True
    item["category"] = cat["id"]
    vault.save()
    print(f"Category set to '{cat['name']}'.")
    return True


def edit_flow(vault, item):
    """Edit menu for one secret; returns to the item view when done."""
    while True:
        print("\nEdit secret:")
        choice = read_line(EDIT_MENU + "\n> ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "c":
            if edit_category(vault, item):
                return
            continue
        if choice in TEXT_FIELDS:
            key, label = TEXT_FIELDS[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            print(f"{label} updated.")
            return
        if choice == "p":
            print("Current password: ********")
            item["password"] = read_secret("New password: ")
            vault.save()
            print("Password updated.")
            return
        if choice == "o":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            print("Notes updated.")
            return
        print("Unknown option.")


def item_view(vault, item):
    """Show one secret. Returns an action: 'search' or 'menu'."""
    while True:
        clear_screen()
        print(render_table([item], vault))
        if item.get("notes"):
            print("\nNotes:")
            print(item["notes"])
        while True:
            choice = read_line(
                "\n[s] new search  [e] edit  [d] delete  [b] back to menu: "
            ).strip().lower()
            if choice == "s":
                return "search"
            if choice == "b":
                return "menu"
            if choice == "q":
                raise QuitProgram()
            if choice == "e":
                edit_flow(vault, item)
                break
            if choice == "d":
                if ask_yes_no(f"Delete secret '{item['name']}'?"):
                    vault.delete_secret(item)
                    print(f"Secret '{item['name']}' deleted.")
                    return "menu"
                print("Deletion cancelled.")
                continue
            print("Unknown option.")


def category_menu(vault):
    while True:
        clear_screen()
        print("Categories\n")
        print(render_categories(vault))
        choice = read_line(
            "\n[a] add category  [r] rename category  [d] delete category  "
            "[b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            new_id = vault.add_category(name)
            print(f"Category '{name}' added with ID {new_id}.")
        elif choice in ("r", "d"):
            print(render_categories(vault))
            if not vault.categories:
                continue
            cat = vault.resolve_category(read_line("Category ID: "))
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if choice == "r":
                name = read_line(f"New name for '{cat['name']}': ").strip()
                if not name:
                    print("Error: the category name cannot be empty.")
                    continue
                old = cat["name"]
                vault.rename_category(cat, name)
                print(f"Category '{old}' renamed to '{name}'.")
            else:
                if vault.category_in_use(cat["id"]):
                    print(f"Error: category '{cat['name']}' is assigned to at "
                          "least one secret and cannot be deleted.")
                    continue
                if ask_yes_no(f"Delete category '{cat['name']}'?"):
                    vault.delete_category(cat)
                    print(f"Category '{cat['name']}' deleted.")
                else:
                    print("Deletion cancelled.")
        else:
            print("Unknown option.")


def search_flow(vault):
    """Search prompt loop. Returns when control should go back to the menu."""
    while True:
        query = read_line("\nEnter search query ([s] search, [a] add, [b] back, [q] quit): ")
        shortcut = query.lower()
        if shortcut == "q":
            raise QuitProgram()
        if shortcut == "b":
            return
        if shortcut == "s":
            continue
        if shortcut == "a":
            add_flow(vault)
            return
        if query == "":
            print("Error: the search query cannot be empty.")
            return

        results = vault.search(query)
        if not results:
            print(f"No results found for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results, vault))
            choice = read_line("Choose an item by ID: ").strip()
            ids = {str(s["id"]): s for s in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        print(f"{vault.count()} saved in the vault\n")
        print("[s] search   [all] show all   [a] add   [cat] categories   [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print(render_table(vault.sorted_secrets(), vault))
            search_flow(vault)
        elif choice == "a":
            add_flow(vault)
        elif choice == "cat":
            category_menu(vault)
        else:
            print("Unknown option.")


def main():
    try:
        vault_dir().mkdir(parents=True, exist_ok=True)
        if not payload_path().is_file():
            run_setup()
        vault = run_unlock()
        if vault is None:
            return 1
        main_menu(vault)
    except QuitProgram:
        print("Goodbye!")
        return 0
    except VaultError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nGoodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
