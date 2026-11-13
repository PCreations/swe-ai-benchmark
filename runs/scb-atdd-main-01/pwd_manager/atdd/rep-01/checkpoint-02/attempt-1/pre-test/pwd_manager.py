#!/usr/bin/env python3
"""Interactive command-line password manager backed by an encrypted vault."""

import base64
import getpass
import json
import os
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

BANNER = r"""
==============================================
         Vault Password Manager
==============================================
"""
COMPACT_BANNER = "=== Vault Password Manager ==="


def vault_dir() -> Path:
    return Path.home() / ".vault"


def config_path() -> Path:
    return vault_dir() / "config.json"


def payload_path() -> Path:
    return vault_dir() / "vault.dat"


# ------------------------------------------------------------------ I/O


def read_line(prompt: str = "") -> str:
    try:
        return input(prompt)
    except EOFError:
        print()
        sys.exit(0)


def read_secret(prompt: str) -> str:
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            print()
            sys.exit(0)
    return read_line(prompt)


def clear_screen() -> None:
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    else:
        print()


def atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ------------------------------------------------------------------ crypto


def derive_key(master: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations
    )
    return base64.urlsafe_b64encode(kdf.derive(master.encode("utf-8")))


class Vault:
    def __init__(self, fernet: Fernet, data: dict):
        self.fernet = fernet
        self.data = data

    @property
    def secrets(self) -> list:
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def save(self) -> None:
        raw = json.dumps(self.data).encode("utf-8")
        atomic_write(payload_path(), self.fernet.encrypt(raw))

    def add(self, name, url, login, password, notes) -> dict:
        secret = {
            "id": self.data["next_id"],
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        }
        self.data["next_id"] += 1
        self.data["secrets"].append(secret)
        self.save()
        return secret

    def get(self, secret_id: int):
        for s in self.data["secrets"]:
            if s["id"] == secret_id:
                return s
        return None


def load_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg["salt_bytes"] = base64.b64decode(cfg["salt"])
    return cfg


def try_unlock(master: str, cfg: dict):
    key = derive_key(master, cfg["salt_bytes"], cfg.get("iterations", KDF_ITERATIONS))
    fernet = Fernet(key)
    try:
        raw = fernet.decrypt(payload_path().read_bytes())
    except InvalidToken:
        return None
    return Vault(fernet, json.loads(raw.decode("utf-8")))


# ------------------------------------------------------------------ setup / unlock


def run_setup() -> None:
    print(BANNER)
    while True:
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LENGTH} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.\n")
            continue
        if key != confirm:
            print("Error: the master keys do not match.\n")
            continue
        break

    salt = os.urandom(16)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    cfg = {
        "format": "vault-password-manager",
        "version": CONFIG_VERSION,
        "kdf": "pbkdf2-sha256",
        "iterations": KDF_ITERATIONS,
        "salt": salt_b64,
    }
    atomic_write(config_path(), json.dumps(cfg, indent=2).encode("utf-8"))
    fernet = Fernet(derive_key(key, salt, KDF_ITERATIONS))
    Vault(fernet, {"version": CONFIG_VERSION, "next_id": 1, "secrets": []}).save()
    print("\nYour vault has been created.")
    print(f"Config salt: {salt_b64}")
    print("Please write it down and keep it somewhere safe.\n")


def run_unlock() -> Vault:
    try:
        cfg = load_config()
    except (OSError, ValueError, KeyError) as exc:
        print(
            f"Error: vault data exists but the config file {config_path()} "
            f"is missing or unreadable ({exc.__class__.__name__}). Cannot unlock the vault."
        )
        sys.exit(2)
    print(BANNER)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        master = read_secret("Enter master key: ")
        vault = try_unlock(master, cfg)
        if vault is not None:
            return vault
        remaining = MAX_ATTEMPTS - attempt
        print(f"Error: wrong master key. {remaining} attempt(s) left.")
    print("Too many failed attempts: the vault is locked. Wrong master key entered 3 times.")
    sys.exit(1)


# ------------------------------------------------------------------ display


def print_table(secrets: list) -> None:
    if not secrets:
        print("Empty!")
        return
    rows = [
        (str(s["id"]), "", s["name"], s["url"], s["login"])
        for s in sorted(secrets, key=lambda s: s["id"])
    ]
    widths = [len(c) for c in COLUMNS]
    for row in rows:
        widths = [max(w, len(cell)) for w, cell in zip(widths, row)]

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(COLUMNS))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


# ------------------------------------------------------------------ actions


class App:
    def __init__(self, vault: Vault):
        self.vault = vault

    def menu_loop(self) -> None:
        while True:
            clear_screen()
            print(COMPACT_BANNER)
            print(f"{len(self.vault.secrets)} saved in the vault")
            print("[s] search  [all] show all  [a] add  [q] quit")
            choice = read_line("> ").strip().lower()
            if choice == "s":
                self.search()
            elif choice == "all":
                print_table(self.vault.secrets)
                self.search()
            elif choice == "a":
                self.add()
            elif choice == "q":
                self.quit()

    def quit(self) -> None:
        print("Goodbye!")
        sys.exit(0)

    def add(self) -> None:
        print("Add a new secret")
        name = read_line("Name: ")
        url = read_line("URL: ")
        login = read_line("Login: ")
        password = read_secret("Password: ")
        print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
        notes = []
        while True:
            line = read_line()
            if line == "":
                break
            if len(notes) < MAX_NOTE_LINES:
                notes.append(line)
        secret = self.vault.add(name, url, login, password, "\n".join(notes))
        print(f"Secret '{secret['name']}' saved with ID {secret['id']}.")

    def find(self, query: str) -> list:
        if query.isdigit():
            found = self.vault.get(int(query))
            if found is not None:
                return [found]
        return [
            s
            for s in self.vault.secrets
            if query in s["name"] or query in s["url"] or query in s["login"]
        ]

    def search(self) -> None:
        while True:
            query = read_line("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ")
            short = query.strip().lower()
            if short == "s":
                continue
            if short == "a":
                self.add()
                return
            if short == "q":
                self.quit()
            if short == "b":
                return
            break

        if query.strip() == "":
            print("The search query is empty.")
            return
        results = self.find(query)
        if not results:
            print("No results found.")
            return
        if len(results) == 1:
            self.item_view(results[0])
            return
        print_table(results)
        choice = read_line("Choose a result by ID: ").strip()
        for s in results:
            if choice == str(s["id"]):
                self.item_view(s)
                return

    def item_view(self, secret: dict) -> None:
        clear_screen()
        print_table([secret])
        if secret.get("notes"):
            print("\nNotes:")
            print(secret["notes"])
        choice = read_line("\n[s] new search  [b] back: ").strip().lower()
        if choice == "s":
            self.search()


def main() -> None:
    vault_dir().mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(vault_dir(), 0o700)
    except OSError:
        pass
    if not payload_path().is_file():
        run_setup()
        # Setup never leaves the vault open: unlock once more.
    vault = run_unlock()
    App(vault).menu_loop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
        sys.exit(130)
