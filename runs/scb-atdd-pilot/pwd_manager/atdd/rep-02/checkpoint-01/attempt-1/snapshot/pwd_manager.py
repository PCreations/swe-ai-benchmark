#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Storage layout (under ``~/.vault/``):

* ``config.json`` – format marker, version, KDF parameters and the random
  salt generated once during setup.
* ``vault.dat``   – the encrypted payload (all secrets, serialized as JSON).

Cryptography uses only the Python standard library:

* key derivation: scrypt(master key, salt) -> 64 bytes, split into an
  encryption key and a MAC key;
* encryption: HMAC-SHA256 used as a PRF in counter mode with a random
  16-byte nonce per write (stream cipher);
* integrity: encrypt-then-MAC with HMAC-SHA256 over the header, nonce and
  ciphertext. A wrong master key fails MAC verification.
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
FORMAT = "pwd-manager-vault"
VERSION = 1
MIN_KEY_LEN = 8
MAX_NOTE_LINES = 15
MAX_ATTEMPTS = 3
COLUMNS = ("Item", "Category", "Name", "URL", "Login")

CONFIG_NAME = "config.json"
PAYLOAD_NAME = "vault.dat"
MAGIC = b"PWDV1"

SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1


class QuitProgram(Exception):
    """Raised to leave the program cleanly."""


class CryptoError(Exception):
    """Raised when the payload cannot be authenticated/decrypted."""


# ---------------------------------------------------------------- paths


def vault_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".vault"


def config_path() -> Path:
    return vault_dir() / CONFIG_NAME


def payload_path() -> Path:
    return vault_dir() / PAYLOAD_NAME


# ---------------------------------------------------------------- crypto


def derive_keys(master: str, salt: bytes, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P):
    material = hashlib.scrypt(
        master.encode("utf-8"), salt=salt, n=n, r=r, p=p,
        maxmem=128 * r * n * 2 + 1024 * 1024, dklen=64,
    )
    return material[:32], material[32:]


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt(keys, plaintext: bytes) -> bytes:
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    body = MAGIC + nonce + ciphertext
    tag = hmac.new(mac_key, body, hashlib.sha256).digest()
    return body + tag


def decrypt(keys, blob: bytes) -> bytes:
    enc_key, mac_key = keys
    if len(blob) < len(MAGIC) + 16 + 32 or not blob.startswith(MAGIC):
        raise CryptoError("corrupt vault payload")
    body, tag = blob[:-32], blob[-32:]
    expected = hmac.new(mac_key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise CryptoError("authentication failed")
    nonce = body[len(MAGIC):len(MAGIC) + 16]
    ciphertext = body[len(MAGIC) + 16:]
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


# ---------------------------------------------------------------- storage


def _atomic_write(path: Path, data: bytes) -> None:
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


def write_config(salt: bytes) -> dict:
    config = {
        "format": FORMAT,
        "version": VERSION,
        "kdf": {"name": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    _atomic_write(config_path(), json.dumps(config, indent=2).encode("utf-8"))
    return config


def read_config() -> dict:
    with open(config_path(), "r", encoding="utf-8") as fh:
        config = json.load(fh)
    if config.get("format") != FORMAT or "salt" not in config:
        raise ValueError("unrecognized config file format")
    return config


def keys_from_config(config: dict, master: str):
    kdf = config.get("kdf", {})
    salt = base64.b64decode(config["salt"])
    return derive_keys(
        master, salt,
        n=kdf.get("n", SCRYPT_N), r=kdf.get("r", SCRYPT_R), p=kdf.get("p", SCRYPT_P),
    )


class Vault:
    def __init__(self, keys, data: dict):
        self.keys = keys
        self.next_id = data.get("next_id", 1)
        self.items = data.get("items", [])

    @classmethod
    def create(cls, keys) -> "Vault":
        vault = cls(keys, {"next_id": 1, "items": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, keys) -> "Vault":
        blob = payload_path().read_bytes()
        data = json.loads(decrypt(keys, blob).decode("utf-8"))
        return cls(keys, data)

    def save(self) -> None:
        data = {"version": VERSION, "next_id": self.next_id, "items": self.items}
        plaintext = json.dumps(data).encode("utf-8")
        _atomic_write(payload_path(), encrypt(self.keys, plaintext))

    def add(self, name, url, login, password, notes) -> dict:
        item = {
            "id": self.next_id,
            "name": name,
            "url": url,
            "login": login,
            "password": password,
            "notes": notes,
        }
        self.next_id += 1
        self.items.append(item)
        self.save()
        return item

    def sorted_items(self):
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id: int):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query: str):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [
            i for i in self.sorted_items()
            if query in i["name"] or query in i["url"] or query in i["login"]
        ]


# ---------------------------------------------------------------- terminal I/O


def interactive() -> bool:
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def read_line(prompt: str = "") -> str:
    line = input(prompt)
    return line.rstrip("\r")


def read_secret(prompt: str) -> str:
    if interactive():
        return getpass.getpass(prompt)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    print()
    return line.rstrip("\r\n")


def clear_screen() -> None:
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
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
    print(f"== {APP_NAME} ==")


def render_table(items) -> str:
    if not items:
        return "Empty!"
    rows = [
        [str(i["id"]), "", i["name"], i["url"], i["login"]]
        for i in sorted(items, key=lambda x: x["id"])
    ]
    widths = [len(c) for c in COLUMNS]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    sep = "-+-".join("-" * w for w in widths)
    lines = [fmt(COLUMNS), sep] + [fmt(r) for r in rows]
    return "\n".join(lines)


# ---------------------------------------------------------------- flows


def run_setup() -> None:
    while True:
        banner()
        print("Welcome! No vault was found, so let's create one.")
        print(f"Choose a master key (at least {MIN_KEY_LEN} characters).")
        key = read_secret("Master key: ")
        confirm = read_secret("Confirm master key: ")
        if len(key) < MIN_KEY_LEN:
            print(f"Error: the master key must be at least {MIN_KEY_LEN} characters long.")
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break

    salt = secrets.token_bytes(16)
    config = write_config(salt)
    Vault.create(keys_from_config(config, key))
    print("Vault created successfully.")
    print(f"Your config salt is: {config['salt']}")
    print("Please write it down and keep it somewhere safe.")


def unlock(config: dict) -> Vault:
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_secret("Enter master key: ")
        try:
            return Vault.open(keys_from_config(config, key))
        except (CryptoError, ValueError):
            remaining = MAX_ATTEMPTS - attempt
            if remaining:
                print(f"Error: invalid master key ({remaining} attempt(s) left).")
    print("Too many failed attempts: the vault is locked. "
          "Restart the program and enter the correct master key.")
    raise SystemExit(1)


def add_flow(vault: Vault) -> None:
    print("Add a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    print(f"Notes (blank line to finish, max {MAX_NOTE_LINES} lines):")
    notes = []
    while True:
        try:
            line = read_line()
        except EOFError:
            break
        if line == "":
            break
        if line.strip() and len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    item = vault.add(name, url, login, password, "\n".join(notes))
    print(f"Secret '{item['name']}' saved with ID {item['id']}.")


def item_view(vault: Vault, item: dict) -> str:
    """Show one secret. Returns 'search' or 'menu'."""
    clear_screen()
    print(render_table([item]))
    if item.get("notes"):
        print()
        print("Notes:")
        print(item["notes"])
    while True:
        choice = read_line("\n[s] new search  [b] back to menu: ").strip().lower()
        if choice == "s":
            return "search"
        if choice == "b":
            return "menu"
        print("Please enter 's' or 'b'.")


def search_flow(vault: Vault) -> None:
    """Run the search prompt loop; returns when control goes back to the menu."""
    while True:
        query = read_line(
            "Enter search query ([s] new search, [a] add, [b] back, [q] quit): "
        )
        shortcut = query.strip().lower()
        if shortcut == "q":
            raise QuitProgram
        if shortcut == "b":
            return
        if shortcut == "s":
            continue
        if shortcut == "a":
            add_flow(vault)
            return
        if query.strip() == "":
            print("The search query is empty.")
            return

        results = vault.search(query)
        if not results:
            print(f"No results found for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results))
            choice = read_line("Choose a result by ID: ").strip()
            ids = {str(i["id"]): i for i in results}
            if choice not in ids:
                return
            selected = ids[choice]
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print(f"{len(vault.items)} saved in the vault")
        print("[s] search  [all] show all  [a] add  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print(render_table(vault.sorted_items()))
            search_flow(vault)
        elif choice == "a":
            add_flow(vault)


def main() -> int:
    try:
        vault_dir().mkdir(parents=True, exist_ok=True)
        if not payload_path().exists():
            run_setup()
        if not config_path().exists():
            print(
                f"Error: vault payload found at {payload_path()} but the config "
                f"file {config_path()} is missing. Cannot unlock the vault.",
                file=sys.stderr,
            )
            return 2
        try:
            config = read_config()
        except (OSError, ValueError, KeyError) as exc:
            print(f"Error: cannot read config file {config_path()}: {exc}",
                  file=sys.stderr)
            return 2
        vault = unlock(config)
        main_menu(vault)
    except QuitProgram:
        print("Goodbye!")
        return 0
    except (EOFError, KeyboardInterrupt):
        print()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
