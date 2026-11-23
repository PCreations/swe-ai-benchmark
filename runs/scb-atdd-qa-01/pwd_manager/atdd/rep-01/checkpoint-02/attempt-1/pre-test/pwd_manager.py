#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Only the Python standard library is used:
  * key derivation: scrypt (hashlib.scrypt) from the master key + config salt
  * encryption: SHA-256 based counter-mode keystream (encrypt-then-MAC)
  * authentication: HMAC-SHA256 over nonce + ciphertext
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

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
PAYLOAD_FORMAT = "vault-v1"
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


class InvalidKey(Exception):
    """Raised when the master key cannot decrypt the vault."""


# ---------------------------------------------------------------- paths

def vault_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".vault"


def config_path() -> Path:
    return vault_dir() / "config.json"


def payload_path() -> Path:
    return vault_dir() / "vault.enc"


# ---------------------------------------------------------------- crypto

def derive_keys(master: str, salt: bytes):
    material = hashlib.scrypt(
        master.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1,
        maxmem=64 * 1024 * 1024, dklen=64,
    )
    return material[:32], material[32:]


def _keystream_xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    for offset in range(0, len(data), 32):
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        chunk = data[offset:offset + 32]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        counter += 1
    return bytes(out)


def encrypt(keys, plaintext: bytes) -> dict:
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    ct = _keystream_xor(enc_key, nonce, plaintext)
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return {"format": PAYLOAD_FORMAT, "nonce": b64(nonce), "ciphertext": b64(ct), "tag": b64(tag)}


def decrypt(keys, blob: dict) -> bytes:
    enc_key, mac_key = keys
    try:
        nonce = base64.b64decode(blob["nonce"])
        ct = base64.b64decode(blob["ciphertext"])
        tag = base64.b64decode(blob["tag"])
    except (KeyError, ValueError, TypeError) as exc:
        raise InvalidKey("corrupted vault payload") from exc
    expected = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, tag):
        raise InvalidKey("invalid master key")
    return _keystream_xor(enc_key, nonce, ct)


# ---------------------------------------------------------------- storage

def _atomic_write(path: Path, text: str):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config file has no salt")
    return cfg


class Vault:
    def __init__(self, keys, data: dict):
        self.keys = keys
        self.data = data

    @classmethod
    def create(cls, keys) -> "Vault":
        vault = cls(keys, {"next_id": 1, "secrets": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, keys) -> "Vault":
        with open(payload_path(), "r", encoding="utf-8") as fh:
            try:
                blob = json.load(fh)
            except ValueError as exc:
                raise InvalidKey("corrupted vault payload") from exc
        plain = decrypt(keys, blob)
        try:
            data = json.loads(plain.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise InvalidKey("invalid master key") from exc
        return cls(keys, data)

    def save(self):
        plain = json.dumps(self.data).encode("utf-8")
        _atomic_write(payload_path(), json.dumps(encrypt(self.keys, plain)))

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def add(self, name, url, login, password, notes) -> dict:
        item = {
            "id": self.data["next_id"], "name": name, "url": url,
            "login": login, "password": password, "notes": notes,
        }
        self.data["next_id"] += 1
        self.data["secrets"].append(item)
        self.save()
        return item

    def get(self, item_id: int):
        for item in self.data["secrets"]:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query: str):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [
            s for s in self.secrets
            if query in s["name"] or query in s["url"] or query in s["login"]
        ]


# ---------------------------------------------------------------- terminal io

def read_line(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        print()
        raise QuitProgram()


def read_hidden(prompt: str) -> str:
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
    return line.rstrip("\r\n")


def clear_screen():
    # Always emit the clear sequences so the behaviour is consistent whether
    # stdout is a terminal or a pipe: home + erase display + erase scrollback
    # (what `clear` emits), the erase + home idiom, and finally a full
    # terminal reset (ESC c) which also clears the screen.
    sys.stdout.write("\033[H\033[2J\033[3J\033[2J\033[H\033c")
    sys.stdout.flush()


def print_banner():
    print("=" * 44)
    print(f"          {APP_NAME}")
    print("=" * 44)


def print_compact_banner():
    print(f"--- {APP_NAME} ---")


def render_table(items) -> str:
    """Plain-text table: whitespace-separated, left-aligned columns."""
    if not items:
        return "Empty!"
    rows = [[str(s["id"]), "", s["name"], s["url"], s["login"]]
            for s in sorted(items, key=lambda s: s["id"])]
    widths = [max(len(COLUMNS[i]), *(len(r[i]) for r in rows)) for i in range(len(COLUMNS))]
    fmt = lambda cells: (" " + "  ".join(c.ljust(w) for c, w in zip(cells, widths))).rstrip()
    lines = [fmt(COLUMNS), " " + "  ".join("-" * w for w in widths)]
    lines += [fmt(r) for r in rows]
    return "\n".join(lines)


# ---------------------------------------------------------------- flows

def run_setup():
    while True:
        print_banner()
        print("Hello and welcome! No vault was found, so let's create one.")
        key = read_hidden("Choose a master key: ")
        confirm = read_hidden("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break
    salt = secrets.token_bytes(16)
    salt_hex = salt.hex()
    _atomic_write(config_path(), json.dumps({"version": CONFIG_VERSION, "salt": salt_hex}, indent=2))
    Vault.create(derive_keys(key, salt))
    print("Vault created successfully.")
    print(f"Your salt is: {salt_hex}")
    print("Please write down this salt and keep it somewhere safe.")


def unlock() -> Vault:
    cfg = load_config()
    salt = bytes.fromhex(cfg["salt"])
    print_banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_hidden("Enter master key: ")
        try:
            return Vault.open(derive_keys(key, salt))
        except InvalidKey:
            remaining = MAX_ATTEMPTS - attempt
            if remaining:
                print(f"Error: wrong master key. {remaining} attempt(s) left.")
    print("Too many failed attempts: the vault is locked. Restart and enter the correct master key.")
    sys.exit(1)


def add_flow(vault: Vault):
    print("Add a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    print(f"Notes (up to {MAX_NOTE_LINES} lines, submit a blank line to finish):")
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    vault.add(name, url, login, password, "\n".join(notes))
    print(f"Secret '{name}' saved.")


def item_view(item) -> str:
    """Show a single secret. Returns 's' (new search) or 'b' (back to menu)."""
    clear_screen()
    print(render_table([item]))
    if item.get("notes"):
        print()
        print("Notes:")
        print(item["notes"])
    print()
    while True:
        choice = read_line("[s] new search  [b] back to menu: ").strip().lower()
        if choice in ("s", "b"):
            return choice
        if choice == "q":
            raise QuitProgram()
        print("Please enter 's' or 'b'.")


def search_flow(vault: Vault):
    while True:
        query = read_line("Enter search query ([s] new search, [a] add, [b] back, [q] quit): ")
        shortcut = query.lower()
        if shortcut == "s":
            continue
        if shortcut == "a":
            add_flow(vault)
            return
        if shortcut == "q":
            raise QuitProgram()
        if shortcut == "b":
            return
        if query == "":
            print("The search query is empty.")
            return
        results = vault.search(query)
        if not results:
            print(f"No results for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print()
            print(render_table(results))
            choice = read_line("Choose an item by ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(selected) == "s":
            continue
        return


def main_menu(vault: Vault):
    while True:
        clear_screen()
        print_compact_banner()
        print(f"{len(vault.data['secrets'])} saved in the vault")
        print("(s)earch   (all) show all   (a)dd   (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print()
            print(render_table(vault.secrets))
            search_flow(vault)
        elif choice == "a":
            add_flow(vault)


def main() -> int:
    vault_dir().mkdir(parents=True, exist_ok=True)
    try:
        if not payload_path().exists():
            run_setup()
        if not config_path().exists():
            print(
                f"Error: the vault payload exists at {payload_path()} but the config file "
                f"{config_path()} is missing. Cannot unlock the vault without its salt.",
                file=sys.stderr,
            )
            return 2
        try:
            vault = unlock()
        except (ValueError, OSError) as exc:
            print(f"Error: cannot read vault config: {exc}", file=sys.stderr)
            return 2
        main_menu(vault)
    except (QuitProgram, KeyboardInterrupt):
        print("Goodbye!")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
