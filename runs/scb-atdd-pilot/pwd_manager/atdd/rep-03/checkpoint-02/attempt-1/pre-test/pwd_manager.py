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
        self.data = data  # {"next_id": int, "items": [ {...}, ... ]}

    @property
    def items(self):
        return sorted(self.data["items"], key=lambda i: i["id"])

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        blob = base64.b64encode(encrypt(self.keys, raw))
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, payload_path())

    def add(self, name, url, login, password, notes):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.data["items"].append({
            "id": item_id, "name": name, "url": url, "login": login,
            "password": password, "notes": notes,
        })
        self.save()
        return item_id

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


def print_table(items):
    if not items:
        print("Empty!")
        return
    rows = [[str(i["id"]), "", i["name"], i["url"], i["login"]] for i in items]
    widths = [max(len(h), *(len(r[c]) for r in rows)) for c, h in enumerate(HEADERS)]

    def fmt(cells):
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(HEADERS))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))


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
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = read_line("> ")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    item_id = vault.add(name, url, login, password, "\n".join(notes))
    print(f"Secret saved (ID {item_id}).")


def item_view(vault: Vault, item):
    """Return the next action: 'search' or 'menu'."""
    clear_screen()
    print_table([item])
    if item.get("notes"):
        print()
        print("Notes:")
        print(item["notes"])
    print()
    choice = read_line("[s] new search  [b] back to menu: ").strip().lower()
    return "search" if choice == "s" else "menu"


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
            print_table(results)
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
        print("[s] search  [all] show all  [a] add  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise Quit()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.items)
            search(vault)
        elif choice == "a":
            add_secret(vault)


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
