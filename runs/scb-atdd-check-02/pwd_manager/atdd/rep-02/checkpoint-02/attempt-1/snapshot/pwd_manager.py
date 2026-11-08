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
        self.data.setdefault("next_id", 1)
        self.data.setdefault("secrets", [])
        self.data.setdefault("next_cat_id", 1)
        self.data.setdefault("categories", [])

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

    def add(self, name, url, login, password, notes, category=None):
        secret = {
            "id": self.data["next_id"],
            "category": category,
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

    def delete(self, secret_id):
        self.data["secrets"] = [
            s for s in self.data["secrets"] if s["id"] != secret_id
        ]
        self.save()

    def update(self, secret, field, value):
        secret[field] = value
        self.save()

    # -- categories

    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cat_id):
        for c in self.data["categories"]:
            if c["id"] == cat_id:
                return c
        return None

    def find_category(self, text):
        """Category matching a user-typed ID, or None."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id):
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name):
        cat = {"id": self.data["next_cat_id"], "name": name}
        self.data["next_cat_id"] += 1
        self.data["categories"].append(cat)
        self.save()
        return cat

    def rename_category(self, cat, name):
        cat["name"] = name
        self.save()

    def category_in_use(self, cat_id):
        return any(s.get("category") == cat_id for s in self.data["secrets"])

    def delete_category(self, cat_id):
        self.data["categories"] = [
            c for c in self.data["categories"] if c["id"] != cat_id
        ]
        self.save()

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


def ask_yes_no(prompt: str) -> bool:
    """Yes/no question, default No; re-prompts on anything but y, n or blank."""
    while True:
        answer = read_line(f"{prompt} [y / n] (default: n): ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print(f"Notes (up to {MAX_NOTE_LINES} lines, finish with a blank line):")
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def render_categories(store):
    cats = store.categories
    if not cats:
        return "Empty!"
    return _format_table(("ID", "Category"), [[str(c["id"]), c["name"]] for c in cats])


def render_table(rows, store=None):
    if not rows:
        return "Empty!"
    data = [
        [
            str(s["id"]),
            store.category_name(s.get("category")) if store else "",
            s["name"],
            s["url"],
            s["login"],
        ]
        for s in rows
    ]
    return _format_table(COLUMNS, data)


def _format_table(columns, data):
    widths = [
        max(len(col), *(len(r[i]) for r in data)) for i, col in enumerate(columns)
    ]

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    sep = "-+-".join("-" * w for w in widths)
    return "\n".join([fmt(columns), sep] + [fmt(r) for r in data])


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
    category = None
    if store.categories:
        print(render_categories(store))
        cat = store.find_category(
            read_line("Category ID (leave empty for no category): ")
        )
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    notes = read_notes()
    secret = store.add(name, url, login, password, notes, category)
    print(f"Secret '{secret['name']}' saved with ID {secret['id']}.")


# ---------------------------------------------------------------- categories


def category_menu(store: VaultStore):
    while True:
        clear_screen()
        print("Categories")
        print(render_categories(store))
        choice = read_line(
            "[a] add category, [r] rename category, [d] delete category, "
            "[b] back to menu: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise Quit()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            cat = store.add_category(name)
            print(f"Category '{cat['name']}' added with ID {cat['id']}.")
        elif choice == "r":
            cat = choose_category(store)
            if cat is None:
                continue
            name = read_line(f"New name for '{cat['name']}': ").strip()
            if not name:
                print("Error: the category name cannot be empty.")
                continue
            old = cat["name"]
            store.rename_category(cat, name)
            print(f"Category '{old}' renamed to '{name}'.")
        elif choice == "d":
            cat = choose_category(store)
            if cat is None:
                continue
            if store.category_in_use(cat["id"]):
                print(
                    f"Error: category '{cat['name']}' is assigned to at least one "
                    "secret and cannot be deleted."
                )
                continue
            if ask_yes_no(f"Delete category '{cat['name']}'?"):
                store.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Deletion cancelled.")
        else:
            print(f"Unknown command: {choice!r}")


def choose_category(store: VaultStore):
    """Show the category table, ask for an ID; return the category or None."""
    print(render_categories(store))
    if not store.categories:
        return None
    cat = store.find_category(read_line("Category ID: "))
    if cat is None:
        print("Error: unknown category ID.")
    return cat


# ---------------------------------------------------------------- item view


EDIT_PROMPT = (
    "Edit: [c] category, [n] name, [u] url, [l] login, [p] password, "
    "[o] notes, [b] back: "
)


def edit_secret(store: VaultStore, secret):
    """Edit menu; returns after a successful edit or on back."""
    while True:
        choice = read_line(EDIT_PROMPT).strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise Quit()
        if choice == "c":
            current = store.category_name(secret.get("category")) or "Empty!"
            print(f"Current category: {current}")
            print(render_categories(store))
            if not store.categories:
                continue
            cat = store.find_category(
                read_line("New category ID: ")
            )
            if cat is None:
                print("Unknown category ID: nothing changed.")
                continue
            store.update(secret, "category", cat["id"])
            print(f"Category updated to '{cat['name']}'.")
            return
        if choice in ("n", "u", "l"):
            field, label = {
                "n": ("name", "Name"),
                "u": ("url", "URL"),
                "l": ("login", "Login"),
            }[choice]
            print(f"Current {label}: {secret.get(field, '')}")
            value = read_line(f"New {label}: ")
            store.update(secret, field, value)
            print(f"{label} updated.")
            return
        if choice == "p":
            print("Current password: " + "*" * 8)
            value = read_hidden("New password: ")
            store.update(secret, "password", value)
            print("Password updated.")
            return
        if choice == "o":
            print("Current notes:")
            print(secret.get("notes") or "Empty!")
            store.update(secret, "notes", read_notes())
            print("Notes updated.")
            return
        print(f"Unknown command: {choice!r}")


def item_view(store: VaultStore, secret):
    """Return the next action: 'search', 'menu', or raise Quit."""
    while True:
        clear_screen()
        print(render_table([secret], store))
        if secret.get("notes"):
            print()
            print("Notes:")
            print(secret["notes"])
        print()
        choice = read_line(
            "[s] new search, [b] back to menu, [e] edit, [d] delete: "
        ).strip().lower()
        if choice == "s":
            return "search"
        if choice == "q":
            raise Quit()
        if choice == "e":
            edit_secret(store, secret)
            continue
        if choice == "d":
            if ask_yes_no(f"Delete secret '{secret['name']}'?"):
                store.delete(secret["id"])
                print(f"Secret '{secret['name']}' deleted.")
                return "menu"
            print("Deletion cancelled.")
            continue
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
            print(render_table(results, store))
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
        print("[s] search  [all] show all  [a] add  [cat] categories  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            return
        if choice == "s":
            search_flow(store)
        elif choice == "all":
            print(render_table(store.secrets, store))
            search_flow(store)
        elif choice == "cat":
            category_menu(store)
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
