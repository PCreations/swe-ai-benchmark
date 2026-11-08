#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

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
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")


class QuitProgram(Exception):
    """Raised to exit the program cleanly."""


def vault_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".vault"


def config_path() -> Path:
    return vault_dir() / "config.json"


def payload_path() -> Path:
    return vault_dir() / "vault.enc"


# --------------------------------------------------------------------------- I/O

def _interactive() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def prompt(text: str) -> str:
    sys.stdout.write(text)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        print()
        raise QuitProgram()
    return line.rstrip("\r\n")


def prompt_hidden(text: str) -> str:
    if _interactive():
        try:
            return getpass.getpass(text)
        except EOFError:
            raise QuitProgram()
    return prompt(text)


def clear_screen() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner() -> None:
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner() -> None:
    print("--- Vault Password Manager ---")


# ------------------------------------------------------------------------ crypto

def derive_key(master: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=KDF_ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


class Vault:
    def __init__(self, fernet: Fernet, data: dict):
        self.fernet = fernet
        self.data = data

    @property
    def items(self) -> list:
        return self.data["items"]

    def save(self) -> None:
        blob = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        path = payload_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, path)

    def add(self, name, url, login, password, notes) -> dict:
        item = {
            "id": self.data["next_id"],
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
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id: int):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def search(self, term: str) -> list:
        return [i for i in self.sorted_items()
                if term in i["name"] or term in i["url"] or term in i["login"]]


def load_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config missing salt")
    return cfg


# ------------------------------------------------------------------------- setup

def run_setup() -> None:
    while True:
        banner()
        print("Hello and welcome! Let's set up your new vault.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = prompt_hidden("Master key: ")
        confirm = prompt_hidden("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if key != confirm:
            print("Error: master keys do not match.")
            continue
        break

    salt_hex = secrets.token_hex(16)
    cfg = {"version": CONFIG_VERSION, "salt": salt_hex, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS}
    with open(config_path(), "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    fernet = Fernet(derive_key(key, bytes.fromhex(salt_hex)))
    Vault(fernet, {"version": CONFIG_VERSION, "next_id": 1, "items": []}).save()
    print("Vault created successfully!")
    print(f"Your salt is: {salt_hex}")
    print("Please write down your salt and keep it somewhere safe.")


def unlock() -> Vault:
    try:
        cfg = load_config()
        salt = bytes.fromhex(cfg["salt"])
        iterations = int(cfg.get("iterations", KDF_ITERATIONS))
    except FileNotFoundError:
        print(f"Error: vault config file not found at {config_path()}. "
              "The vault cannot be opened without its config (salt).", file=sys.stderr)
        sys.exit(2)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        print(f"Error: vault config file at {config_path()} is invalid or corrupted.",
              file=sys.stderr)
        sys.exit(2)

    banner()
    blob = payload_path().read_bytes()
    for _ in range(MAX_ATTEMPTS):
        key = prompt_hidden("Enter master key: ")
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                         iterations=iterations)
        fernet = Fernet(base64.urlsafe_b64encode(kdf.derive(key.encode("utf-8"))))
        try:
            data = json.loads(fernet.decrypt(blob).decode("utf-8"))
        except InvalidToken:
            print("Error: invalid master key.")
            continue
        return Vault(fernet, data)
    print("Too many failed attempts. The vault is locked; wrong master key entered 3 times.")
    sys.exit(1)


# ------------------------------------------------------------------------- views

def print_table(items: list) -> None:
    if not items:
        print("Empty!")
        return
    rows = [[str(i["id"]), "", i["name"], i["url"], i["login"]]
            for i in sorted(items, key=lambda x: x["id"])]
    widths = [max(len(COLUMNS[c]), *(len(r[c]) for r in rows)) for c in range(len(COLUMNS))]

    def fmt(cells):
        return "| " + " | ".join(cell.ljust(widths[n]) for n, cell in enumerate(cells)) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    print(sep)
    print(fmt(COLUMNS))
    print(sep)
    for r in rows:
        print(fmt(r))
    print(sep)


def add_secret(vault: Vault) -> None:
    print("Add a new secret")
    name = prompt("Name: ")
    url = prompt("URL: ")
    login = prompt("Login: ")
    password = prompt_hidden("Password: ")
    print("Notes (finish with an empty line):")
    lines = []
    while True:
        try:
            line = prompt("")
        except QuitProgram:
            break
        if not line.strip():
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    vault.add(name, url, login, password, "\n".join(lines))
    print("Secret saved to the vault.")


def item_view(vault: Vault, item: dict) -> str:
    """Show one item. Returns 's' for a new search or 'b' to go back."""
    clear_screen()
    compact_banner()
    print_table([item])
    if item.get("notes"):
        print("Notes:")
        print(item["notes"])
    choice = prompt("[s] search again, [b] back to menu: ").strip().lower()
    if choice == "q":
        raise QuitProgram()
    return "s" if choice == "s" else "b"


def search_flow(vault: Vault) -> None:
    while True:
        query = prompt("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ")
        low = query.lower()
        if len(query) == 1 and low in ("s", "a", "q", "b"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "q":
                raise QuitProgram()
            return  # 'b'
        if not query.strip():
            print("Search query cannot be empty.")
            return

        results = None
        if query.strip().isdigit():
            item = vault.get(int(query.strip()))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.search(query)

        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results)
            choice = prompt("Select an item by ID: ").strip()
            ids = {str(i["id"]): i for i in results}
            selected = ids.get(choice)
            if selected is None:
                return
        if item_view(vault, selected) == "s":
            continue
        return


def main_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [q] quit")
        choice = prompt("> ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print_table(vault.sorted_items())
            search_flow(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise QuitProgram()


def main() -> int:
    try:
        vault_dir().mkdir(parents=True, exist_ok=True)
        if not payload_path().exists():
            run_setup()
        vault = unlock()
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
