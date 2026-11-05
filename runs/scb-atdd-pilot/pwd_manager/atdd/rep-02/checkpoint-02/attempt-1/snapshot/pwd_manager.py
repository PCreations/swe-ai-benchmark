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
CATEGORY_COLUMNS = ("ID", "Category")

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
        self.next_cat_id = data.get("next_cat_id", 1)
        self.categories = data.get("categories", [])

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
        data = {
            "version": VERSION,
            "next_id": self.next_id,
            "items": self.items,
            "next_cat_id": self.next_cat_id,
            "categories": self.categories,
        }
        plaintext = json.dumps(data).encode("utf-8")
        _atomic_write(payload_path(), encrypt(self.keys, plaintext))

    def add(self, name, url, login, password, notes, category=None) -> dict:
        item = {
            "id": self.next_id,
            "category": category,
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

    def delete(self, item: dict) -> None:
        self.items = [i for i in self.items if i["id"] != item["id"]]
        self.save()

    # categories

    def sorted_categories(self):
        return sorted(self.categories, key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.categories:
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text: str):
        """Resolve a user-entered category ID; None if blank/unknown."""
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id) -> str:
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name: str) -> dict:
        cat = {"id": self.next_cat_id, "name": name}
        self.next_cat_id += 1
        self.categories.append(cat)
        self.save()
        return cat

    def rename_category(self, cat: dict, name: str) -> None:
        cat["name"] = name
        self.save()

    def category_in_use(self, cat: dict) -> bool:
        return any(i.get("category") == cat["id"] for i in self.items)

    def delete_category(self, cat: dict) -> None:
        self.categories = [c for c in self.categories if c["id"] != cat["id"]]
        self.save()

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


def _format_table(columns, rows) -> str:
    widths = [len(c) for c in columns]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def fmt(cells):
        return " | ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    sep = "-+-".join("-" * w for w in widths)
    lines = [fmt(columns), sep] + [fmt(r) for r in rows]
    return "\n".join(lines)


def render_table(items, vault=None) -> str:
    if not items:
        return "Empty!"
    rows = [
        [str(i["id"]),
         vault.category_name(i.get("category")) if vault else "",
         i["name"], i["url"], i["login"]]
        for i in sorted(items, key=lambda x: x["id"])
    ]
    return _format_table(COLUMNS, rows)


def render_categories(vault) -> str:
    cats = vault.sorted_categories()
    if not cats:
        return "Empty!"
    return _format_table(CATEGORY_COLUMNS,
                         [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt: str) -> bool:
    """Yes/no prompt, default No; re-prompts on anything else."""
    while True:
        answer = read_line(f"{prompt} [y / n]: ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes() -> str:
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
    return "\n".join(notes)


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
    category = None
    if vault.categories:
        print(render_categories(vault))
        cat = vault.find_category(read_line("Category ID (blank to skip): "))
        category = cat["id"] if cat else None
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_secret("Password: ")
    notes = read_notes()
    item = vault.add(name, url, login, password, notes, category)
    print(f"Secret '{item['name']}' saved with ID {item['id']}.")


EDIT_FIELDS = {
    "n": ("name", "Name"),
    "u": ("url", "URL"),
    "l": ("login", "Login"),
}


def edit_category(vault: Vault, item: dict):
    """True if changed, False if unchanged, None to stay in the edit menu."""
    current = vault.category_name(item.get("category"))
    print(f"Current category: {current or 'Empty!'}")
    if not vault.categories:
        print("Empty!")
        return None
    print(render_categories(vault))
    cat = vault.find_category(read_line("New category ID: "))
    if cat is None:
        print("Unknown category ID: nothing changed.")
        return False
    item["category"] = cat["id"]
    vault.save()
    print(f"Category set to '{cat['name']}'.")
    return True


def edit_flow(vault: Vault, item: dict) -> None:
    while True:
        choice = read_line(
            "\nEdit: [c] category  [n] name  [u] URL  [l] login  "
            "[p] password  [o] notes  [b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "c":
            if edit_category(vault, item) is None:
                continue
            return
        if choice in EDIT_FIELDS:
            key, label = EDIT_FIELDS[choice]
            print(f"Current {label}: {item[key]}")
            item[key] = read_line(f"New {label}: ")
            vault.save()
            print(f"{label} updated.")
            return
        if choice == "p":
            item["password"] = read_secret("New password: ")
            vault.save()
            print("Password updated.")
            return
        if choice == "o":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
            vault.save()
            print("Notes updated.")
            return
        print("Please choose one of c, n, u, l, p, o or b.")


def item_view(vault: Vault, item: dict) -> str:
    """Show one secret. Returns 'search' or 'menu'."""
    while True:
        clear_screen()
        print(render_table([item], vault))
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        while True:
            choice = read_line(
                "\n[s] new search  [b] back to menu  [e] edit  [d] delete: "
            ).strip().lower()
            if choice == "s":
                return "search"
            if choice == "b":
                return "menu"
            if choice == "e":
                edit_flow(vault, item)
                break
            if choice == "d":
                if confirm(f"Delete secret '{item['name']}'?"):
                    vault.delete(item)
                    print(f"Secret '{item['name']}' deleted.")
                    return "menu"
                print("Deletion cancelled.")
                continue
            print("Please enter 's', 'b', 'e' or 'd'.")


def select_category(vault: Vault):
    print(render_categories(vault))
    cat = vault.find_category(read_line("Category ID: "))
    if cat is None:
        print("Unknown category ID.")
    return cat


def categories_flow(vault: Vault) -> None:
    while True:
        clear_screen()
        compact_banner()
        print("Categories")
        print(render_categories(vault))
        choice = read_line(
            "[a] add category  [r] rename category  [d] delete category  "
            "[b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name is empty.")
                continue
            cat = vault.add_category(name)
            print(f"Category '{cat['name']}' added with ID {cat['id']}.")
        elif choice == "r":
            cat = select_category(vault)
            if cat is None:
                continue
            new = read_line("New category name: ").strip()
            if not new:
                print("The category name is empty.")
                continue
            old = cat["name"]
            vault.rename_category(cat, new)
            print(f"Category '{old}' renamed to '{new}'.")
        elif choice == "d":
            cat = select_category(vault)
            if cat is None:
                continue
            if vault.category_in_use(cat):
                print(f"Category '{cat['name']}' is assigned to at least one "
                      "secret and cannot be deleted.")
                continue
            if confirm(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat)
                print(f"Category '{cat['name']}' deleted.")
            else:
                print("Deletion cancelled.")
        else:
            print("Please enter 'a', 'r', 'd' or 'b'.")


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
            print(render_table(results, vault))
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
        print("[s] search  [all] show all  [a] add  [cat] categories  [q] quit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print(render_table(vault.sorted_items(), vault))
            search_flow(vault)
        elif choice == "a":
            add_flow(vault)
        elif choice == "cat":
            categories_flow(vault)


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
