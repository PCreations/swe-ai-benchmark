#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys

VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
CONFIG_FILE = os.path.join(VAULT_DIR, "config.json")
VAULT_FILE = os.path.join(VAULT_DIR, "vault.enc")

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LEN = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]
MAGIC = b"PWV1"


# --------------------------------------------------------------------------- #
# I/O helpers
# --------------------------------------------------------------------------- #
class EndOfInput(Exception):
    pass


def out(text=""):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def read_line(prompt=""):
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        raise EndOfInput()
    if prompt and not sys.stdin.isatty():
        # Input is not echoed when piped; keep subsequent output on its own line.
        sys.stdout.write("\n")
        sys.stdout.flush()
    return line.rstrip("\r\n")


def read_secret(prompt):
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise EndOfInput()
    return read_line(prompt)


def clear_screen():
    sys.stdout.write("\033[H\033[2J")
    sys.stdout.flush()


def banner():
    out("=" * 44)
    out("          Vault Password Manager")
    out("=" * 44)


def compact_banner():
    out("--- Vault Password Manager ---")


# --------------------------------------------------------------------------- #
# Crypto (stdlib only): PBKDF2 key derivation, HMAC-SHA256 CTR keystream,
# encrypt-then-MAC with HMAC-SHA256.
# --------------------------------------------------------------------------- #
def derive_keys(master, salt):
    material = hashlib.pbkdf2_hmac(
        "sha256", master.encode("utf-8"), salt, KDF_ITERATIONS, dklen=64
    )
    return material[:32], material[32:]


def _keystream(enc_key, nonce, length):
    blocks = []
    counter = 0
    total = 0
    while total < length:
        block = hmac.new(
            enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256
        ).digest()
        blocks.append(block)
        total += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    return MAGIC + nonce + tag + ct


class DecryptionError(Exception):
    pass


def decrypt(keys, blob):
    enc_key, mac_key = keys
    if len(blob) < 4 + 16 + 32 or blob[:4] != MAGIC:
        raise DecryptionError("corrupt vault")
    nonce = blob[4:20]
    tag = blob[20:52]
    ct = blob[52:]
    expected = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise DecryptionError("bad key")
    stream = _keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream))


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
def write_file_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if "salt" not in cfg:
        raise ValueError("config missing salt")
    return cfg


class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @property
    def items(self):
        return self.data["items"]

    def save(self):
        raw = json.dumps(self.data).encode("utf-8")
        write_file_atomic(VAULT_FILE, encrypt(self.keys, raw))

    def add(self, name, url, login, password, notes):
        item_id = self.data["next_id"]
        self.data["next_id"] = item_id + 1
        self.items.append(
            {
                "id": item_id,
                "name": name,
                "url": url,
                "login": login,
                "password": password,
                "notes": notes,
            }
        )
        self.save()
        return item_id

    def sorted_items(self):
        return sorted(self.items, key=lambda i: i["id"])

    def get(self, item_id):
        for item in self.items:
            if item["id"] == item_id:
                return item
        return None

    def search(self, query):
        return [
            i
            for i in self.sorted_items()
            if query in i["name"] or query in i["url"] or query in i["login"]
        ]


def open_vault(master, salt):
    keys = derive_keys(master, salt)
    with open(VAULT_FILE, "rb") as fh:
        blob = fh.read()
    data = json.loads(decrypt(keys, blob).decode("utf-8"))
    return Vault(keys, data)


# --------------------------------------------------------------------------- #
# Display
# --------------------------------------------------------------------------- #
def print_table(items):
    if not items:
        out("Empty!")
        return
    rows = [
        [str(i["id"]), "", i.get("name", ""), i.get("url", ""), i.get("login", "")]
        for i in sorted(items, key=lambda x: x["id"])
    ]
    widths = [len(c) for c in COLUMNS]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return "  ".join(c.ljust(widths[n]) for n, c in enumerate(cells)).rstrip()

    out(fmt(COLUMNS))
    out("  ".join("-" * w for w in widths))
    for row in rows:
        out(fmt(row))


# --------------------------------------------------------------------------- #
# Flows
# --------------------------------------------------------------------------- #
class QuitProgram(Exception):
    pass


def setup():
    while True:
        banner()
        out("Hello and welcome! Let's set up your new vault.")
        out("Choose a master key (at least %d characters):" % MIN_KEY_LEN)
        key = read_secret("master key: ")
        out("Enter the same master key again to confirm:")
        confirm = read_secret("master key: ")
        if len(key) < MIN_KEY_LEN:
            out("Error: the master key must be at least %d characters long."
                % MIN_KEY_LEN)
            continue
        if key != confirm:
            out("Error: the master keys do not match.")
            continue
        break

    salt = secrets.token_bytes(16)
    salt_text = base64.b64encode(salt).decode("ascii")
    cfg = {"version": CONFIG_VERSION, "format": "pwv1",
           "kdf": "pbkdf2-sha256", "iterations": KDF_ITERATIONS,
           "salt": salt_text}
    write_file_atomic(CONFIG_FILE, json.dumps(cfg, indent=2).encode("utf-8"))
    vault = Vault(derive_keys(key, salt), {"next_id": 1, "items": []})
    vault.save()
    out("Your vault has been created.")
    out("Your salt is: %s" % salt_text)
    out("Please write down this salt and keep it somewhere safe.")


def unlock():
    try:
        cfg = load_config()
        salt = base64.b64decode(cfg["salt"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        out("Error: the vault config file %s is missing or unreadable (%s). "
            "Cannot unlock the vault without it." % (CONFIG_FILE, exc))
        sys.exit(2)
    banner()
    for _ in range(MAX_ATTEMPTS):
        key = read_secret("Enter master key: ")
        try:
            return open_vault(key, salt)
        except (DecryptionError, ValueError):
            out("Error: invalid master key.")
    out("Too many failed attempts. The vault is locked: master key rejected.")
    sys.exit(1)


def add_secret(vault):
    out("Add a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    out("Notes (finish with a blank line):")
    lines = []
    while True:
        try:
            line = read_line("")
        except EndOfInput:
            break
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    item_id = vault.add(name, url, login, password, "\n".join(lines))
    out("Secret saved with ID %d." % item_id)


def item_view(vault, item):
    clear_screen()
    compact_banner()
    print_table([item])
    if item.get("notes"):
        out()
        out("Notes:")
        out(item["notes"])
    out()
    choice = read_line("(s)earch again  |  (b)ack to menu: ").strip().lower()
    if choice == "s":
        return "search"
    return None


def search(vault):
    """Run the search prompt. Returns None to go back to the menu."""
    while True:
        query = read_line(
            "(s)earch  (a)dd  (b)ack  (q)uit\nEnter search query: "
        )
        short = query.strip().lower()
        if len(query.strip()) == 1 and short in ("s", "a", "b", "q"):
            if short == "s":
                continue
            if short == "a":
                add_secret(vault)
                return None
            if short == "b":
                return None
            raise QuitProgram()
        if query.strip() == "":
            out("The search query is empty.")
            return None

        results = None
        if query.strip().isdigit():
            item = vault.get(int(query.strip()))
            if item is not None:
                results = [item]
        if results is None:
            results = vault.search(query)

        if not results:
            out("No results found.")
            return None
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results)
            choice = read_line("Choose a result by Item ID: ").strip()
            selected = None
            if choice.isdigit():
                for r in results:
                    if r["id"] == int(choice):
                        selected = r
                        break
            if selected is None:
                return None
        if item_view(vault, selected) == "search":
            continue
        return None


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        out("%d saved in the vault" % len(vault.items))
        out("(s)earch  |  show (all)  |  (a)dd  |  (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
        if choice == "s":
            search(vault)
        elif choice == "all":
            print_table(vault.sorted_items())
            search(vault)
        elif choice == "a":
            add_secret(vault)
        else:
            out("Unknown option.")


def main():
    os.makedirs(VAULT_DIR, exist_ok=True)
    try:
        if not os.path.exists(VAULT_FILE):
            setup()
        vault = unlock()
        main_menu(vault)
    except QuitProgram:
        out("Goodbye!")
    except (EndOfInput, KeyboardInterrupt):
        out()
        out("Goodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
