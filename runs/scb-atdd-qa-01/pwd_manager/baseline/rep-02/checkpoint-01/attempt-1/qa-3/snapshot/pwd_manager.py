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

VERSION = 1
VAULT_DIR = os.path.join(os.path.expanduser("~"), ".vault")
VAULT_FILE = os.path.join(VAULT_DIR, ".secure.db")
CONFIG_FILE = os.path.join(VAULT_DIR, "configs")

KDF_ITERATIONS = 200000
MAGIC = b"VLT1"
MIN_KEY_LEN = 8
MAX_NOTE_LINES = 15
MAX_ATTEMPTS = 3


class Quit(Exception):
    """Raised to exit the program cleanly."""


# ---------------------------------------------------------------- crypto ---

def derive_keys(master_key, salt):
    raw = hashlib.pbkdf2_hmac(
        "sha256", master_key.encode("utf-8"), salt.encode("utf-8"),
        KDF_ITERATIONS, dklen=64)
    return raw[:32], raw[32:]


def _keystream(enc_key, nonce, length):
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(enc_key, nonce + counter.to_bytes(8, "big"),
                        hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def encrypt(keys, plaintext):
    enc_key, mac_key = keys
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    return MAGIC + nonce + tag + ct


def decrypt(keys, blob):
    enc_key, mac_key = keys
    if len(blob) < 4 + 16 + 32 or blob[:4] != MAGIC:
        raise ValueError("corrupt vault")
    nonce, tag, ct = blob[4:20], blob[20:52], blob[52:]
    expected = hmac.new(mac_key, MAGIC + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("bad key")
    stream = _keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream))


# ----------------------------------------------------------------- vault ---

class Vault:
    def __init__(self, keys, data):
        self.keys = keys
        self.data = data

    @classmethod
    def create(cls, keys):
        vault = cls(keys, {"version": VERSION, "next_id": 1, "secrets": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, keys):
        with open(VAULT_FILE, "rb") as fh:
            blob = fh.read()
        data = json.loads(decrypt(keys, blob).decode("utf-8"))
        return cls(keys, data)

    def save(self):
        payload = json.dumps(self.data).encode("utf-8")
        blob = encrypt(self.keys, payload)
        tmp = VAULT_FILE + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, VAULT_FILE)
        try:
            os.chmod(VAULT_FILE, 0o600)
        except OSError:
            pass

    @property
    def items(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def count(self):
        return len(self.data["secrets"])

    def add(self, name, url, login, password, notes):
        sid = self.data["next_id"]
        self.data["next_id"] = sid + 1
        self.data["secrets"].append({
            "id": sid, "category": "", "name": name, "url": url,
            "login": login, "password": password, "notes": notes,
        })
        self.save()
        return sid

    def get(self, sid):
        for item in self.data["secrets"]:
            if item["id"] == sid:
                return item
        return None

    def search(self, query):
        if query.isdigit():
            item = self.get(int(query))
            if item is not None:
                return [item]
        return [s for s in self.items
                if query in s["name"] or query in s["url"]
                or query in s["login"]]


# ---------------------------------------------------------------- config ---

def load_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_config(salt):
    cfg = {"version": VERSION, "salt": salt, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS}
    with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass
    return cfg


# -------------------------------------------------------------------- io ---

def read_line(prompt=""):
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if line == "":
        sys.stdout.write("\n")
        raise Quit()
    return line.rstrip("\r\n")


def read_hidden(prompt):
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise Quit()
    return read_line(prompt)


def clear_screen():
    sys.stdout.write("\033[H\033[2J")
    sys.stdout.flush()


def banner():
    print("=" * 50)
    print("              Vault Password Manager")
    print("=" * 50)


def compact_banner():
    print("--- Vault Password Manager ---")


def render_table(items):
    if not items:
        print("Empty!")
        return
    headers = ["Item", "Category", "Name", "URL", "Login"]
    rows = [[str(s["id"]), s.get("category", "") or "", s["name"], s["url"],
             s["login"]] for s in sorted(items, key=lambda s: s["id"])]
    widths = [max(len(h), *(len(r[i]) for r in rows))
              for i, h in enumerate(headers)]

    def fmt(cells):
        return (" " + "  ".join(c.ljust(w)
                                for c, w in zip(cells, widths))).rstrip()

    print(fmt(headers))
    print(" " + "  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))


# ----------------------------------------------------------------- flows ---

def setup():
    while True:
        banner()
        print("Hi! Welcome to the Vault Password Manager.")
        print("Let's create your vault. Choose a master key "
              "(at least %d characters)." % MIN_KEY_LEN)
        key = read_hidden("master key: ")
        if len(key) < MIN_KEY_LEN:
            print("Error: the master key must be at least %d characters "
                  "long. Please try again." % MIN_KEY_LEN)
            continue
        print("Please confirm your master key by entering it again.")
        confirm = read_hidden("master key: ")
        if key != confirm:
            print("Error: the master keys do not match. Please try again.")
            continue
        break
    salt = secrets.token_hex(32)
    write_config(salt)
    Vault.create(derive_keys(key, salt))
    print("Your vault has been created.")
    print("Your salt is: %s" % salt)
    print("Please write it down and keep it somewhere safe.")


def unlock(cfg):
    banner()
    salt = cfg["salt"]
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_hidden("Please enter your master key: ")
        try:
            return Vault.open(derive_keys(key, salt))
        except ValueError:
            if attempt < MAX_ATTEMPTS:
                print("Error: the master key is incorrect. Please try again.")
    print("Your master key was incorrect %d times. The vault is locked."
          % MAX_ATTEMPTS)
    raise Quit()


def add_secret(vault):
    print("Add a new secret")
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    print("Notes (submit a blank line to finish):")
    lines = []
    while True:
        line = read_line("> ")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    vault.add(name, url, login, password, "\n".join(lines))
    print("The new secret has been saved to the vault.")


def item_view(vault, item):
    """Returns 'search' or 'menu'."""
    clear_screen()
    render_table([item])
    if item.get("notes"):
        print()
        print("Notes:")
        print(item["notes"])
    print()
    choice = read_line("(s)earch again, (b)ack to menu: ").strip().lower()
    if choice == "s":
        return "search"
    if choice == "q":
        raise Quit()
    return "menu"


def search_flow(vault):
    """Run the search prompt loop; returns when control goes back to menu."""
    while True:
        query = read_line(
            "Enter a search query [(s)earch, (a)dd, (b)ack, (q)uit]: ")
        low = query.lower()
        if len(query) == 1 and low in ("s", "a", "b", "q"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "b":
                return
            raise Quit()
        if query.strip() == "":
            print("The search query is empty.")
            return
        results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            render_table(results)
            choice = read_line("Select a result by ID: ").strip()
            selected = None
            for r in results:
                if choice == str(r["id"]):
                    selected = r
                    break
            if selected is None:
                return
        if item_view(vault, selected) == "search":
            continue
        return


def main_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print("%d saved in the vault" % vault.count())
        print()
        choice = read_line(
            "(s)earch, (all) show all, (a)dd, (q)uit: ").strip().lower()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            render_table(vault.items)
            search_flow(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise Quit()


def run():
    os.makedirs(VAULT_DIR, exist_ok=True)
    if not os.path.isfile(VAULT_FILE):
        setup()
    if not os.path.isfile(CONFIG_FILE):
        print("Error: the vault exists but its config file (%s) is missing. "
              "The vault cannot be unlocked without it." % CONFIG_FILE)
        return 1
    try:
        cfg = load_config()
        if not cfg.get("salt"):
            raise ValueError("missing salt")
    except (OSError, ValueError):
        print("Error: the config file (%s) is unreadable or invalid."
              % CONFIG_FILE)
        return 1
    vault = unlock(cfg)
    main_menu(vault)
    return 0


def main():
    try:
        code = run()
    except Quit:
        print("Goodbye!")
        code = 0
    except KeyboardInterrupt:
        print("\nGoodbye!")
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
