#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Uses only the Python standard library:
  * key derivation: PBKDF2-HMAC-SHA256 with a per-vault random salt
  * encryption: SHA-256 counter-mode keystream with a random nonce
  * integrity / key check: HMAC-SHA256 (encrypt-then-MAC)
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

VERSION = 1
FORMAT = "vault-pbkdf2-sha256-ctr-hmac"
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
HEADERS = ["Item", "Category", "Name", "URL", "Login"]
CAT_HEADERS = ["ID", "Category"]


class Quit(Exception):
    """Raised to leave the program cleanly (user quit or end of input)."""


# ------------------------------------------------------------------ paths

def vault_dir() -> Path:
    return Path.home() / ".vault"


def config_path() -> Path:
    return vault_dir() / "config.json"


def payload_path() -> Path:
    return vault_dir() / "vault.dat"


# ------------------------------------------------------------------ crypto

def derive_keys(master: str, salt: bytes):
    material = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray()
    counter = 0
    for i in range(0, len(data), 32):
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        chunk = data[i:i + 32]
        out.extend(b ^ k for b, k in zip(chunk, block))
        counter += 1
    return bytes(out)


def encrypt(keys, plaintext: bytes) -> bytes:
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    ct = _keystream_xor(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return nonce + tag + ct


def decrypt(keys, blob: bytes):
    """Return plaintext, or None when the key is wrong / data tampered."""
    enc_key, mac_key = keys
    if len(blob) < 48:
        return None
    nonce, tag, ct = blob[:16], blob[16:48], blob[48:]
    expected = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return None
    return _keystream_xor(enc_key, nonce, ct)


# ------------------------------------------------------------------ storage

class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data  # {"next_id", "items", "next_cat_id", "categories"}
        data.setdefault("next_id", 1)
        data.setdefault("items", [])
        data.setdefault("next_cat_id", 1)
        data.setdefault("categories", [])
        for item in data["items"]:
            item.setdefault("category", None)

    @property
    def items(self):
        return sorted(self.data["items"], key=lambda i: i["id"])

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        blob = base64.b64encode(encrypt(self.keys, raw))
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes, category=None):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.data["items"].append({
            "id": item_id, "name": name, "url": url, "login": login,
            "password": password, "notes": notes, "category": category,
        })
        self.save()
        return item_id

    def delete(self, item_id):
        self.data["items"] = [i for i in self.data["items"] if i["id"] != item_id]
        self.save()

    # categories
    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.data["categories"]:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat_id = self.data["next_cat_id"]
        self.data["next_cat_id"] = cat_id + 1
        self.data["categories"].append({"id": cat_id, "name": name})
        self.save()
        return cat_id

    def rename_category(self, cat_id, name):
        self.get_category(cat_id)["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(i.get("category") == cat_id for i in self.data["items"])

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cat_id]
        self.save()

    def get(self, item_id):
        for item in self.data["items"]:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query):
        return [i for i in self.items
                if query in i["name"] or query in i["url"] or query in i["login"]]


def load_config():
    data = json.loads(config_path().read_text(encoding="utf-8"))
    return bytes.fromhex(data["salt"])


def try_unlock(master: str, salt: bytes):
    keys = derive_keys(master, salt)
    try:
        blob = base64.b64decode(payload_path().read_bytes())
    except (OSError, ValueError):
        return None
    raw = decrypt(keys, blob)
    if raw is None:
        return None
    return Vault(keys, json.loads(raw.decode("utf-8")))


# ------------------------------------------------------------------ I/O

def read_line(prompt: str = "") -> str:
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        print()
        raise Quit()
    return line.rstrip("\r\n")


def read_secret(prompt: str) -> str:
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
    print("=" * 44)
    print("          Vault Password Manager")
    print("=" * 44)


def compact_banner():
    print("--- Vault Password Manager ---")


def _print_rows(headers, rows):
    if not rows:
        print("Empty!")
        return
    widths = [max(len(h), *(len(r[c]) for r in rows)) for c, h in enumerate(headers)]

    def fmt(cells):
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(headers))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))


def print_table(vault, items):
    rows = [[str(i["id"]), vault.category_name(i.get("category")),
             i["name"], i["url"], i["login"]] for i in items]
    _print_rows(HEADERS, rows)


def print_categories(vault):
    _print_rows(CAT_HEADERS, [[str(c["id"]), c["name"]] for c in vault.categories])


def confirm(question: str) -> bool:
    """Yes/no prompt, default No; re-prompts on anything else."""
    while True:
        answer = read_line(f"{question} [y / n]: ").strip().lower()
        if answer in ("", "n"):
            return False
        if answer == "y":
            return True


def choose_category(vault, prompt):
    """Show the category table, ask for an ID; return the category or None."""
    print_categories(vault)
    answer = read_line(prompt).strip()
    if not answer.isdigit():
        return None
    return vault.get_category(int(answer))


def read_notes():
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = read_line("> ")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


# ------------------------------------------------------------------ flows

def setup():
    while True:
        banner()
        print("Welcome! No vault was found, let's create one.")
        master = read_secret("Choose a master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(master) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if master != confirm:
            print("Error: the master keys do not match.")
            continue
        break

    salt = secrets.token_bytes(16)
    config = {"version": VERSION, "format": FORMAT,
              "kdf_iterations": KDF_ITERATIONS, "salt": salt.hex()}
    config_path().write_text(json.dumps(config, indent=2), encoding="utf-8")
    vault = Vault(derive_keys(master, salt), {"next_id": 1, "items": []})
    vault.save()
    print("Your vault has been created.")
    print(f"Your salt is: {salt.hex()}")
    print("Please write it down and keep it somewhere safe.")


def unlock(salt: bytes) -> Vault:
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_secret("Enter your master key: ")
        vault = try_unlock(master, salt)
        if vault is not None:
            return vault
        print("Error: invalid master key.")
    print("Too many failed attempts: the vault is locked. "
          "Restart the program and enter the correct master key.")
    raise Quit()


def add_secret(vault: Vault):
    print("Add a new secret")
    category = None
    name = None
    if vault.categories:
        print_categories(vault)
        answer = read_line("Category ID (leave empty for none): ").strip()
        if answer.isdigit():
            cat = vault.get_category(int(answer))
            category = cat["id"] if cat else None
        elif answer:
            # Not an ID at all: the user skipped the category and typed the name.
            name = answer
    if name is None:
        name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    notes = read_notes()
    item_id = vault.add(name, url, login, password, notes, category)
    print(f"Secret saved (ID {item_id}).")


EDIT_PROMPT = ("Edit: [c] category  [n] name  [u] url  [l] login  "
               "[p] password  [o] notes  [b] back: ")
TEXT_FIELDS = {"n": ("name", "Name"), "u": ("url", "URL"), "l": ("login", "Login")}


def edit_item(vault: Vault, item):
    """Run the edit menu; return a confirmation message, or None if nothing changed."""
    while True:
        choice = read_line(EDIT_PROMPT).strip().lower()
        if choice == "b":
            return None
        if choice == "c":
            current = vault.category_name(item.get("category"))
            print(f"Current category: {current or 'Empty!'}")
            if not vault.categories:
                print_categories(vault)
                continue
            cat = choose_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID: nothing changed.")
                continue
            item["category"] = cat["id"]
            vault.save()
            return f"Category updated: {current or 'none'} -> {cat['name']}."
        if choice in TEXT_FIELDS:
            key, label = TEXT_FIELDS[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            return f"{label} updated."
        if choice == "p":
            print("Current password: ********")
            item["password"] = read_secret("New password: ")
            vault.save()
            return "Password updated."
        if choice == "o":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            return "Notes updated."


def show_item(vault: Vault, item):
    clear_screen()
    print_table(vault, [item])
    if item.get("notes"):
        print()
        print("Notes:")
        print(item["notes"])
    print()


def item_view(vault: Vault, item):
    """Return the next action: 'search' or 'menu'."""
    show_item(vault, item)
    while True:
        choice = read_line(
            "[s] new search  [e] edit  [d] delete  [b] back to menu: ").strip().lower()
        if choice == "s":
            return "search"
        if choice == "e":
            message = edit_item(vault, item)
            if message:
                # Re-render the updated item, then confirm the change.
                show_item(vault, item)
                print(message)
            continue
        if choice == "d":
            if confirm(f"Delete secret '{item['name']}'?"):
                vault.delete(item["id"])
                print(f"Secret '{item['name']}' deleted.")
                return "menu"
            continue
        return "menu"


def category_menu(vault: Vault):
    while True:
        clear_screen()
        print("Categories")
        print_categories(vault)
        choice = read_line("[a] add category  [r] rename category  "
                           "[d] delete category  [b] back: ").strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ")
            cat_id = vault.add_category(name)
            print(f"Category '{name}' added (ID {cat_id}).")
        elif choice == "r":
            cat = choose_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            old = cat["name"]
            name = read_line("New category name: ")
            vault.rename_category(cat["id"], name)
            print(f"Category '{old}' renamed to '{name}'.")
        elif choice == "d":
            cat = choose_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print(f"Category '{cat['name']}' is assigned to secrets "
                      "and cannot be deleted.")
                continue
            if confirm(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")


def search(vault: Vault):
    """Run the search prompt loop; returns when control goes back to the menu."""
    while True:
        query = read_line("Enter a search query ([s]earch, [a]dd, [b]ack, [q]uit): ")
        short = query.lower()
        if short == "q":
            raise Quit()
        if short == "b":
            return
        if short == "s":
            continue
        if short == "a":
            add_secret(vault)
            return
        if query.strip() == "":
            print("The search query is empty.")
            return

        results = []
        if query.strip().isdigit():
            found = vault.get(int(query.strip()))
            if found is not None:
                results = [found]
        if not results:
            results = vault.search(query)

        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(vault, results)
            choice = read_line("Choose an item by ID: ").strip()
            by_id = {str(r["id"]): r for r in results}
            selected = by_id.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) != "search":
            return


def main_menu(vault: Vault):
    while True:
        clear_screen()
        compact_banner()
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [cat] categories  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise Quit()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault, vault.items)
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)


def main() -> int:
    try:
        vault_dir().mkdir(parents=True, exist_ok=True)
        if not payload_path().exists():
            setup()
        if not config_path().exists():
            print(f"Error: the vault config file is missing ({config_path()}). "
                  "The vault cannot be unlocked without its config (salt).")
            return 1
        try:
            salt = load_config()
        except (OSError, ValueError, KeyError) as exc:
            print(f"Error: the vault config file is invalid: {exc}")
            return 1
        vault = unlock(salt)
        main_menu(vault)
    except (Quit, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
