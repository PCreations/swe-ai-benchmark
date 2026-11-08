"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
import sys
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")


class QuitProgram(Exception):
    """Raised to leave the program cleanly (user quit or end of input)."""


# ---------------------------------------------------------------- paths


def vault_dir() -> Path:
    return Path.home() / ".vault"


def config_path() -> Path:
    return vault_dir() / "config.json"


def payload_path() -> Path:
    return vault_dir() / "vault.dat"


# ---------------------------------------------------------------- input / output


def read_line(prompt: str = "") -> str:
    """Read one visible line from stdin; raise QuitProgram on end of input."""
    if prompt:
        sys.stdout.write(prompt)
        sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        sys.stdout.write("\n")
        raise QuitProgram()
    return line.rstrip("\r\n")


def read_secret(prompt: str) -> str:
    """Read a hidden entry when attached to a terminal, else a plain line."""
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise QuitProgram()
    return read_line(prompt)


def clear_screen() -> None:
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner() -> None:
    line = "=" * 40
    print(line)
    print(f"  {APP_NAME}".center(40).rstrip())
    print(line)


def compact_banner() -> None:
    print(f"--- {APP_NAME} ---")


# ---------------------------------------------------------------- crypto / storage


def derive_key(master: str, salt: bytes, iterations: int = KDF_ITERATIONS) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=iterations)
    return kdf.derive(master.encode("utf-8"))


class Vault:
    def __init__(self, key: bytes, data: dict):
        self.key = key
        self.data = data

    @property
    def items(self) -> list:
        return self.data["items"]

    def save(self) -> None:
        nonce = os.urandom(12)
        plaintext = json.dumps(self.data).encode("utf-8")
        ciphertext = AESGCM(self.key).encrypt(nonce, plaintext, b"vault-v1")
        blob = json.dumps({
            "version": CONFIG_VERSION,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        })
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_text(blob, encoding="utf-8")
        os.replace(tmp, payload_path())

    @classmethod
    def open(cls, key: bytes):
        """Return the decrypted vault, or None if the key is wrong."""
        blob = json.loads(payload_path().read_text(encoding="utf-8"))
        nonce = base64.b64decode(blob["nonce"])
        ciphertext = base64.b64decode(blob["ciphertext"])
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, b"vault-v1")
        except InvalidTag:
            return None
        return cls(key, json.loads(plaintext.decode("utf-8")))

    def add(self, name, url, login, password, notes) -> dict:
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        item = {"id": item_id, "name": name, "url": url, "login": login,
                "password": password, "notes": notes}
        self.items.append(item)
        self.save()
        return item

    def get(self, item_id: int):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def sorted_items(self) -> list:
        return sorted(self.items, key=lambda i: i["id"])

    def search(self, query: str) -> list:
        return [i for i in self.sorted_items()
                if query in i["name"] or query in i["url"] or query in i["login"]]


def load_config() -> dict:
    return json.loads(config_path().read_text(encoding="utf-8"))


# ---------------------------------------------------------------- setup / unlock


def run_setup() -> None:
    while True:
        banner()
        print("Welcome! No vault was found, let's create one.")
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

    salt = secrets.token_hex(16)
    config = {"version": CONFIG_VERSION, "kdf": "pbkdf2-sha256",
              "iterations": KDF_ITERATIONS, "salt": salt}
    config_path().write_text(json.dumps(config, indent=2), encoding="utf-8")
    vault = Vault(derive_key(key, bytes.fromhex(salt)), {"next_id": 1, "items": []})
    vault.save()
    print("Your vault has been created.")
    print(f"Salt: {salt}")
    print("Please write down this salt and keep it somewhere safe.\n")


def unlock() -> Vault:
    config = load_config()
    salt = bytes.fromhex(config["salt"])
    iterations = config.get("iterations", KDF_ITERATIONS)
    banner()
    for _ in range(MAX_ATTEMPTS):
        master = read_secret("Master key: ")
        vault = Vault.open(derive_key(master, salt, iterations))
        if vault is not None:
            return vault
        print("Error: wrong master key.")
    print("Too many failed attempts: the vault is locked. "
          "Restart the program and enter the correct master key.")
    sys.exit(1)


# ---------------------------------------------------------------- display


def print_table(items) -> None:
    if not items:
        print("Empty!")
        return
    rows = [(str(i["id"]), "", i["name"], i["url"], i["login"]) for i in items]
    widths = [max(len(c), *(len(r[n]) for r in rows)) for n, c in enumerate(COLUMNS)]

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(COLUMNS))
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


# ---------------------------------------------------------------- actions


def add_secret(vault: Vault) -> None:
    print("\nAdd a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with an empty line):")
    notes = []
    while True:
        line = read_line()
        if not line.strip():
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    vault.add(name, url, login, password, "\n".join(notes))
    print(f"Secret '{name}' saved.")


def item_view(vault: Vault, item: dict) -> None:
    clear_screen()
    compact_banner()
    print_table([item])
    if item.get("notes"):
        print("\nNotes:")
        print(item["notes"])
    choice = read_line("\n[s] new search, [b] back to menu: ").strip().lower()
    if choice == "s":
        search(vault)


def search(vault: Vault) -> None:
    query = read_line("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ")
    shortcut = query.strip().lower()
    if len(shortcut) == 1 and shortcut in "sabq" and query.strip() == query:
        if shortcut == "s":
            return search(vault)
        if shortcut == "a":
            return add_secret(vault)
        if shortcut == "q":
            raise QuitProgram()
        return  # "b": back to the menu
    if query == "":
        print("The search query is empty.")
        return

    results = []
    if query.isdigit():
        found = vault.get(int(query))
        if found is not None:
            results = [found]
    if not results:
        results = vault.search(query)

    if not results:
        print("No results found.")
        return
    if len(results) == 1:
        return item_view(vault, results[0])

    print_table(results)
    choice = read_line("Choose a result by Item ID: ").strip()
    for item in results:
        if choice == str(item["id"]):
            return item_view(vault, item)


def main_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            return
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.sorted_items())
            search(vault)
        elif choice == "a":
            add_secret(vault)


def main() -> int:
    vault_dir().mkdir(parents=True, exist_ok=True)
    try:
        if not payload_path().exists():
            run_setup()
        elif not config_path().exists():
            print(f"Error: the vault exists but its config file ({config_path()}) "
                  "is missing. Cannot unlock the vault.", file=sys.stderr)
            return 2
        vault = unlock()
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        pass
    print("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
