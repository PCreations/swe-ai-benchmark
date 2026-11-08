#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Only the Python standard library is used:
- key derivation: scrypt (hashlib.scrypt) with a per-vault random salt
- encryption: HMAC-SHA256 counter-mode keystream with a random nonce,
  authenticated with HMAC-SHA256 (encrypt-then-MAC).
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
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ("Item", "Category", "Name", "URL", "Login")

BANNER = """\
==========================================
          Vault Password Manager
=========================================="""
COMPACT_BANNER = "--- Vault Password Manager ---"


class Quit(Exception):
    """Raised to leave the program cleanly."""


# ---------------------------------------------------------------- paths


def vault_dir() -> Path:
    return Path.home() / ".vault"


def config_path() -> Path:
    return vault_dir() / "config.json"


def payload_path() -> Path:
    return vault_dir() / "vault.dat"


# ---------------------------------------------------------------- crypto


class DecryptionError(Exception):
    pass


def derive_keys(master: str, salt: bytes):
    material = hashlib.scrypt(
        master.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=64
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
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return nonce + tag + ciphertext


def decrypt(keys, blob: bytes) -> bytes:
    enc_key, mac_key = keys
    if len(blob) < 48:
        raise DecryptionError("payload too short")
    nonce, tag, ciphertext = blob[:16], blob[16:48], blob[48:]
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise DecryptionError("invalid key or corrupted payload")
    stream = _keystream(enc_key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


# ---------------------------------------------------------------- storage


class VaultStore:
    def __init__(self, keys, data=None):
        self.keys = keys
        self.data = data or {"next_id": 1, "secrets": []}

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        tmp = payload_path().with_suffix(".tmp")
        tmp.write_bytes(encrypt(self.keys, raw))
        os.replace(tmp, payload_path())

    @classmethod
    def load(cls, keys):
        raw = decrypt(keys, payload_path().read_bytes())
        return cls(keys, json.loads(raw.decode("utf-8")))

    def add(self, name, url, login, password, notes):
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

    def get(self, secret_id):
        for s in self.data["secrets"]:
            if s["id"] == secret_id:
                return s
        return None

    def search(self, query):
        if query.isdigit():
            found = self.get(int(query))
            if found is not None:
                return [found]
        return [
            s
            for s in self.secrets
            if query in s["name"] or query in s["url"] or query in s["login"]
        ]


def load_config():
    data = json.loads(config_path().read_text(encoding="utf-8"))
    return base64.b64decode(data["salt"])


def write_config(salt: bytes):
    config = {
        "version": FORMAT_VERSION,
        "kdf": "scrypt",
        "cipher": "hmac-sha256-ctr+hmac-sha256",
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    config_path().write_text(json.dumps(config, indent=2), encoding="utf-8")
    return config


# ---------------------------------------------------------------- terminal I/O


def read_line(prompt: str = "") -> str:
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        print()
        raise Quit()
    return line.rstrip("\r\n")


def read_hidden(prompt: str) -> str:
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise Quit()
    return read_line(prompt)


def clear_screen():
    if sys.stdout.isatty() and os.environ.get("TERM", "") != "dumb":
        sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def render_table(rows):
    if not rows:
        return "Empty!"
    data = [
        [str(s["id"]), "", s["name"], s["url"], s["login"]] for s in rows
    ]
    widths = [
        max(len(col), *(len(r[i]) for r in data)) for i, col in enumerate(COLUMNS)
    ]

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    sep = "-+-".join("-" * w for w in widths)
    return "\n".join([fmt(COLUMNS), sep] + [fmt(r) for r in data])


# ---------------------------------------------------------------- flows


def run_setup():
    while True:
        print(BANNER)
        print("Hello and welcome! Let's create your new vault.")
        key = read_hidden("Choose a master key: ")
        confirm = read_hidden("Confirm the master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print(f"Error: the master key must be at least {MIN_KEY_LENGTH} characters long.")
            continue
        if key != confirm:
            print("Error: the master keys do not match.")
            continue
        break
    salt = secrets.token_bytes(16)
    config = write_config(salt)
    VaultStore(derive_keys(key, salt)).save()
    print("Vault created successfully.")
    print(f"Your config salt is: {config['salt']}")
    print("Please write this salt down and keep it somewhere safe.")


def unlock():
    print(BANNER)
    salt = load_config()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_hidden("Master key: ")
        keys = derive_keys(key, salt)
        try:
            return VaultStore.load(keys)
        except (DecryptionError, ValueError):
            remaining = MAX_ATTEMPTS - attempt
            print(f"Error: wrong master key ({remaining} attempt(s) left).")
    print("Too many failed attempts: the vault is locked. Check your master key and try again.")
    return None


def add_secret(store: VaultStore):
    print("Add a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    secret = store.add(name, url, login, password, "\n".join(notes))
    print(f"Secret '{secret['name']}' saved with ID {secret['id']}.")


def item_view(store: VaultStore, secret):
    """Return the next action: 'search', 'menu', or raise Quit."""
    clear_screen()
    print(render_table([secret]))
    if secret.get("notes"):
        print()
        print("Notes:")
        print(secret["notes"])
    print()
    choice = read_line("[s] new search, [b] back to menu: ").strip().lower()
    if choice == "s":
        return "search"
    if choice == "q":
        raise Quit()
    return "menu"


def search_flow(store: VaultStore):
    while True:
        query = read_line("Enter a search query ([s] search, [a] add, [b] back, [q] quit): ")
        if len(query) == 1 and query.lower() in "sabq":
            cmd = query.lower()
            if cmd == "s":
                continue
            if cmd == "a":
                add_secret(store)
                return
            if cmd == "q":
                raise Quit()
            return  # 'b'
        if query.strip() == "":
            print("The search query is empty.")
            return
        results = store.search(query)
        if not results:
            print(f"No results found for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print(render_table(results))
            choice = read_line("Choose a result by ID: ").strip()
            by_id = {str(s["id"]): s for s in results}
            selected = by_id.get(choice)
            if selected is None:
                return
        if item_view(store, selected) == "search":
            continue
        return


def main_menu(store: VaultStore):
    while True:
        clear_screen()
        print(COMPACT_BANNER)
        print(f"{len(store.data['secrets'])} saved in the vault")
        print("[s] search  [all] show all  [a] add  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            return
        if choice == "s":
            search_flow(store)
        elif choice == "all":
            print(render_table(store.secrets))
            search_flow(store)
        elif choice == "a":
            add_secret(store)
        else:
            print(f"Unknown command: {choice!r}")


def main() -> int:
    try:
        vault_dir().mkdir(parents=True, exist_ok=True)
        if not payload_path().exists():
            run_setup()
            return 0
        if not config_path().exists():
            print(
                f"Error: the vault payload exists but the config file {config_path()} "
                "is missing. The vault cannot be unlocked without its salt.",
                file=sys.stderr,
            )
            return 1
        try:
            store = unlock()
        except (KeyError, ValueError) as exc:
            print(f"Error: the config file is invalid ({exc}).", file=sys.stderr)
            return 1
        if store is None:
            return 1
        main_menu(store)
        print("Goodbye!")
        return 0
    except (Quit, KeyboardInterrupt):
        return 0


if __name__ == "__main__":
    sys.exit(main())
