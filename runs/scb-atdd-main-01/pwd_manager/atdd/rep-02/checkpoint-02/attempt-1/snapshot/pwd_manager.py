#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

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

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")
CATEGORY_COLUMNS = ("ID", "Category")


class QuitProgram(Exception):
    """Raised to exit the program cleanly (user quit or end of input)."""


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

def vault_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".vault"


def config_path() -> Path:
    return vault_dir() / "config.json"


def payload_path() -> Path:
    return vault_dir() / "vault.dat"


# --------------------------------------------------------------------------
# Input / output helpers
# --------------------------------------------------------------------------

def read_line(prompt: str = "") -> str:
    """Read a visible line; raise QuitProgram on end of input."""
    try:
        return input(prompt)
    except EOFError:
        print()
        raise QuitProgram()


def read_secret(prompt: str) -> str:
    """Read a hidden line when a terminal is available, else a plain line."""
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


def clear_screen() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


def banner() -> None:
    line = "=" * 40
    print(line)
    print(f"{APP_NAME:^40}")
    print(line)


def compact_banner() -> None:
    print(f"--- {APP_NAME} ---")


# --------------------------------------------------------------------------
# Crypto and storage
# --------------------------------------------------------------------------

def derive_key(master: str, salt_hex: str, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes.fromhex(salt_hex),
        iterations=iterations,
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


def load_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_config(salt_hex: str) -> None:
    data = {
        "version": CONFIG_VERSION,
        "format": "pwd_manager-fernet-pbkdf2",
        "kdf_iterations": KDF_ITERATIONS,
        "salt": salt_hex,
    }
    with open(config_path(), "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


class Vault:
    def __init__(self, fernet: Fernet, data: dict):
        self.fernet = fernet
        self.data = data

    @property
    def items(self) -> list:
        return self.data["items"]

    @property
    def categories(self) -> list:
        self.data.setdefault("next_category_id", 1)
        return self.data.setdefault("categories", [])

    def add_category(self, name: str) -> dict:
        cats = self.categories
        cat = {"id": self.data["next_category_id"], "name": name}
        self.data["next_category_id"] += 1
        cats.append(cat)
        self.save()
        return cat

    def category_by_id(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def category_lookup(self, text: str):
        text = text.strip()
        if not text.isdigit():
            return None
        return self.category_by_id(int(text))

    def category_name(self, cat_id) -> str:
        if cat_id is None:
            return ""
        cat = self.category_by_id(cat_id)
        return cat["name"] if cat else ""

    def category_in_use(self, cat_id) -> bool:
        return any(it.get("category") == cat_id for it in self.items)

    def delete_category(self, cat_id) -> None:
        self.data["categories"] = [c for c in self.categories if c["id"] != cat_id]
        self.save()

    def delete_item(self, item: dict) -> None:
        self.data["items"] = [it for it in self.items if it["id"] != item["id"]]
        self.save()

    def save(self) -> None:
        raw = json.dumps(self.data).encode("utf-8")
        token = self.fernet.encrypt(raw)
        tmp = payload_path().with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            fh.write(token)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes, category=None) -> dict:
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

    def sorted_items(self) -> list:
        return sorted(self.items, key=lambda it: it["id"])

    def by_id(self, item_id: int):
        for it in self.items:
            if it["id"] == item_id:
                return it
        return None

    def search(self, query: str) -> list:
        if query.isdigit():
            hit = self.by_id(int(query))
            if hit is not None:
                return [hit]
        return [
            it for it in self.sorted_items()
            if query in it["name"] or query in it["url"] or query in it["login"]
        ]


def create_vault(master: str, salt_hex: str) -> None:
    fernet = Fernet(derive_key(master, salt_hex, KDF_ITERATIONS))
    Vault(fernet, {"version": CONFIG_VERSION, "next_id": 1, "items": [],
                    "next_category_id": 1, "categories": []}).save()


def open_vault(master: str, config: dict):
    iterations = int(config.get("kdf_iterations", KDF_ITERATIONS))
    fernet = Fernet(derive_key(master, config["salt"], iterations))
    with open(payload_path(), "rb") as fh:
        token = fh.read()
    try:
        raw = fernet.decrypt(token)
    except InvalidToken:
        return None
    return Vault(fernet, json.loads(raw.decode("utf-8")))


# --------------------------------------------------------------------------
# Display
# --------------------------------------------------------------------------

def print_table(items: list, vault=None) -> None:
    if not items:
        print("Empty!")
        return
    rows = [
        [str(it["id"]),
         vault.category_name(it.get("category")) if vault is not None else "",
         it["name"], it["url"], it["login"]]
        for it in sorted(items, key=lambda it: it["id"])
    ]
    render_table(COLUMNS, rows)


def print_categories(vault) -> None:
    cats = sorted(vault.categories, key=lambda c: c["id"])
    if not cats:
        print("Empty!")
        return
    render_table(CATEGORY_COLUMNS, [[str(c["id"]), c["name"]] for c in cats])


def render_table(columns, rows) -> None:
    widths = [len(c) for c in columns]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    print(sep)
    print(fmt(columns))
    print(sep)
    for row in rows:
        print(fmt(row))
    print(sep)


# --------------------------------------------------------------------------
# Flows
# --------------------------------------------------------------------------

def run_setup() -> None:
    while True:
        banner()
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break
    salt_hex = secrets.token_hex(16)
    write_config(salt_hex)
    create_vault(key, salt_hex)
    print("Vault created successfully.")
    print(f"Your salt is: {salt_hex}")
    print("Please write down this salt and keep it somewhere safe.")
    print("Unlock the vault with your master key to continue.")


def unlock(config: dict) -> Vault:
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_secret("Master key: ")
        vault = open_vault(key, config)
        if vault is not None:
            return vault
        print("Error: invalid master key.")
    print("Too many failed attempts. The vault is locked: master key rejected.")
    sys.exit(1)


def read_notes() -> str:
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def ask_yes_no(question: str) -> bool:
    """Ask a yes/no question with a default of No; re-prompt on other input."""
    while True:
        answer = read_line(f"{question} [y / n] (default: n): ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def choose_category(vault: Vault, prompt: str):
    """Show the category table, then ask for an ID. Returns category or None."""
    print_categories(vault)
    return vault.category_lookup(read_line(prompt))


def add_secret(vault: Vault) -> None:
    print("Add a new secret")
    category = None
    if vault.categories:
        cat = choose_category(vault, "Category ID (leave empty for none): ")
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category)
    print(f"Secret '{name}' saved.")


def category_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print("Categories")
        print_categories(vault)
        choice = read_line(
            "[a] add category  [r] rename category  [d] delete category  [b] back: "
        ).strip().lower()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            cat = vault.add_category(name)
            print(f"Category '{cat['name']}' added with ID {cat['id']}.")
        elif choice == "r":
            cat = choose_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Error: unknown category ID.")
                continue
            name = read_line(f"New name for '{cat['name']}': ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print(f"Category '{old}' renamed to '{name}'.")
        elif choice == "d":
            cat = choose_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Error: unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print(f"Error: category '{cat['name']}' is assigned to at least "
                      "one secret and cannot be deleted.")
                continue
            if ask_yes_no(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Category kept.")
        elif choice == "b":
            return


def edit_item(vault: Vault, item: dict) -> None:
    """Edit menu. Returns after a successful edit or on 'b'."""
    fields = {"2": ("name", "name"), "3": ("url", "URL"), "4": ("login", "login")}
    while True:
        choice = read_line(
            "Edit: [1] category  [2] name  [3] URL  [4] login  [5] password  "
            "[6] notes  [b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "1":
            current = vault.category_name(item.get("category"))
            print(f"Current category: {current or 'Empty!'}")
            if not vault.categories:
                print_categories(vault)
                continue
            cat = choose_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID; nothing changed.")
                continue
            item["category"] = cat["id"]
            vault.save()
            print(f"Category changed to '{cat['name']}'.")
            return
        if choice in fields:
            key, label = fields[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            print(f"The {label} was updated.")
            return
        if choice == "5":
            print("Current password: " + ("*" * 8 if item["password"] else "Empty!"))
            item["password"] = read_secret("New password: ")
            vault.save()
            print("The password was updated.")
            return
        if choice == "6":
            print("Current notes:")
            print(item["notes"] or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            print("The notes were updated.")
            return
        print("Unknown choice.")


def item_view(vault: Vault, item: dict) -> str:
    """Show one item. Returns 'search' or 'menu'."""
    while True:
        clear_screen()
        compact_banner()
        print_table([item], vault)
        if item.get("notes"):
            print("Notes:")
            print(item["notes"])
        choice = read_line(
            "[s] new search, [e] edit, [d] delete, [b] back to menu: "
        ).strip().lower()
        if choice == "s":
            return "search"
        if choice == "e":
            edit_item(vault, item)
            continue
        if choice == "d":
            if ask_yes_no(f"Delete secret '{item['name']}' permanently?"):
                vault.delete_item(item)
                print(f"Secret '{item['name']}' deleted.")
                return "delete"
            print("Secret kept.")
            continue
        return "menu"


def search_flow(vault: Vault) -> None:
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
            print("The search query is empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            choice = read_line("Choose an item by ID: ").strip()
            ids = {str(it["id"]): it for it in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [cat] categories  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.sorted_items(), vault)
            search_flow(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "cat":
            category_menu(vault)
        elif choice == "q":
            raise QuitProgram()


def main() -> int:
    vault_dir().mkdir(parents=True, exist_ok=True)
    try:
        if not payload_path().exists():
            run_setup()
        if not config_path().exists():
            print(
                f"Error: the vault exists at {payload_path()} but its config file "
                f"{config_path()} is missing. The vault cannot be unlocked.",
                file=sys.stderr,
            )
            return 2
        try:
            config = load_config()
            config["salt"]
        except (OSError, ValueError, KeyError) as exc:
            print(f"Error: the config file is unreadable: {exc}", file=sys.stderr)
            return 2
        vault = unlock(config)
        main_menu(vault)
    except QuitProgram:
        return 0
    except KeyboardInterrupt:
        print()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
