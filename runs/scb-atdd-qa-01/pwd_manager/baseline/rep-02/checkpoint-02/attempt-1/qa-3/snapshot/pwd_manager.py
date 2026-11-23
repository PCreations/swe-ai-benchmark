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

try:
    import termios
except ImportError:  # pragma: no cover - non-POSIX platforms
    termios = None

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
        vault = cls(keys, {"version": VERSION, "next_id": 1, "secrets": [],
                           "next_cat_id": 1, "categories": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, keys):
        with open(VAULT_FILE, "rb") as fh:
            blob = fh.read()
        data = json.loads(decrypt(keys, blob).decode("utf-8"))
        data.setdefault("categories", [])
        data.setdefault("next_cat_id", 1)
        for item in data.get("secrets", []):
            if not isinstance(item.get("category"), int):
                item["category"] = None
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

    def add(self, name, url, login, password, notes, category=None):
        sid = self.data["next_id"]
        self.data["next_id"] = sid + 1
        self.data["secrets"].append({
            "id": sid, "category": category, "name": name, "url": url,
            "login": login, "password": password, "notes": notes,
        })
        self.save()
        return sid

    def get(self, sid):
        for item in self.data["secrets"]:
            if item["id"] == sid:
                return item
        return None

    def delete(self, sid):
        self.data["secrets"] = [s for s in self.data["secrets"]
                                if s["id"] != sid]
        self.save()

    # categories
    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cid):
        for c in self.data["categories"]:
            if c["id"] == cid:
                return c
        return None

    def find_category(self, text):
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cid):
        c = self.get_category(cid) if isinstance(cid, int) else None
        return c["name"] if c else ""

    def add_category(self, name):
        cid = self.data["next_cat_id"]
        self.data["next_cat_id"] = cid + 1
        self.data["categories"].append({"id": cid, "name": name})
        self.save()
        return cid

    def rename_category(self, cid, name):
        self.get_category(cid)["name"] = name
        self.save()

    def category_in_use(self, cid):
        return any(s.get("category") == cid for s in self.data["secrets"])

    def delete_category(self, cid):
        self.data["categories"] = [c for c in self.data["categories"]
                                   if c["id"] != cid]
        self.save()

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
    """Read a line without echoing it when stdin is a terminal.

    Unlike getpass, the terminal mode is switched without flushing pending
    input, so lines typed ahead are never discarded.
    """
    if not sys.stdin.isatty():
        return read_line(prompt)
    if termios is None:
        try:
            return getpass.getpass(prompt)
        except EOFError:
            raise Quit()
    fd = sys.stdin.fileno()
    try:
        old = termios.tcgetattr(fd)
    except termios.error:
        return read_line(prompt)
    new = termios.tcgetattr(fd)
    new[3] &= ~termios.ECHO
    try:
        termios.tcsetattr(fd, termios.TCSANOW, new)
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = sys.stdin.readline()
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
    sys.stdout.write("\n")
    sys.stdout.flush()
    if line == "":
        raise Quit()
    return line.rstrip("\r\n")


def clear_screen():
    sys.stdout.write("\033[H\033[2J")
    sys.stdout.flush()


def banner():
    print("=" * 50)
    print("              Vault Password Manager")
    print("=" * 50)


def compact_banner():
    print("--- Vault Password Manager ---")


def _print_table(headers, rows):
    widths = [max(len(h), *(len(r[i]) for r in rows))
              for i, h in enumerate(headers)]

    def fmt(cells):
        return (" " + "  ".join(c.ljust(w)
                                for c, w in zip(cells, widths))).rstrip()

    print(fmt(headers))
    print(" " + "  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))


def render_table(items, vault=None):
    if not items:
        print("Empty!")
        return
    headers = ["Item", "Category", "Name", "URL", "Login"]

    def cat(s):
        if vault is not None:
            return vault.category_name(s.get("category"))
        return ""

    rows = [[str(s["id"]), cat(s), s["name"], s["url"], s["login"]]
            for s in sorted(items, key=lambda s: s["id"])]
    _print_table(headers, rows)


def render_categories(vault):
    cats = vault.categories
    if not cats:
        print("Empty!")
        return
    _print_table(["ID", "Category"],
                 [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt):
    """Yes/no prompt defaulting to No. Returns True only for 'y'."""
    while True:
        ans = read_line("%s [y / n]: " % prompt).strip().lower()
        if ans == "y":
            return True
        if ans in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


# ----------------------------------------------------------------- flows ---

def setup():
    while True:
        banner()
        print("Hi! Welcome to the Vault Password Manager.")
        print("Let's create your vault.")
        key = read_hidden("Choose a master key (at least %d characters):\n"
                          "Master key: " % MIN_KEY_LEN)
        if len(key) < MIN_KEY_LEN:
            print("Error: the master key must be at least %d characters "
                  "long. Please try again." % MIN_KEY_LEN)
            continue
        confirm = read_hidden("Confirm master key: ")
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
        key = read_hidden("Please enter your master key:\nMaster key: ")
        try:
            return Vault.open(derive_keys(key, salt))
        except ValueError:
            if attempt < MAX_ATTEMPTS:
                print("Error: the master key is incorrect. Please try again.")
    print("Your master key was incorrect %d times. The vault is locked."
          % MAX_ATTEMPTS)
    raise Quit()


def read_notes():
    print("Notes (submit a blank line to finish):")
    lines = []
    while True:
        line = read_line("> ")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def add_secret(vault):
    print("Add a new secret")
    category = None
    if vault.categories:
        render_categories(vault)
        cat = vault.find_category(
            read_line("Category ID (leave empty to skip): "))
        if cat is not None:
            category = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category)
    print("The new secret has been saved to the vault.")


EDIT_FIELDS = [
    ("c", "1", "category", "(c)ategory", ("cat", "categories")),
    ("na", "2", "name", "(na)me", ("n",)),
    ("u", "3", "url", "(U)RL", ()),
    ("l", "4", "login", "(l)ogin", ()),
    ("p", "5", "password", "(p)assword", ("pw", "pass")),
    ("no", "6", "notes", "(no)tes", ("note", "o", "t")),
]
FIELD_LABELS = {"name": "name", "url": "URL", "login": "login",
                "password": "password", "notes": "notes",
                "category": "category"}


def edit_secret(vault, item):
    """Edit menu; returns after a successful edit or on back."""
    menu = ("Choose what you would like to edit: "
            + ", ".join(f[3] for f in EDIT_FIELDS)
            + ", (b)ack without changes: ")
    while True:
        choice = read_line(menu).strip().lower()
        field = None
        for f in EDIT_FIELDS:
            if choice in (f[0], f[1], f[2]) + f[4]:
                field = f[2]
                break
        if field is None:
            if choice in ("b", "back", "", "0", "x"):
                return
            if choice == "q":
                raise Quit()
            print("Unknown option.")
            continue
        label = FIELD_LABELS[field]
        if field == "category":
            current = vault.category_name(item.get("category"))
            print("Current category (previous value): %s" % (current or "Empty!"))
            if not vault.categories:
                print("Empty!")
                continue
            render_categories(vault)
            cat = vault.find_category(read_line("New category ID: "))
            if cat is None:
                print("Unknown category ID. Nothing was changed.")
                continue
            item["category"] = cat["id"]
        elif field == "password":
            print("Current password (previous value): %s" % item.get("password", ""))
            item["password"] = read_hidden("New password: ")
        elif field == "notes":
            print("Current notes (previous value):")
            print(item.get("notes", "") or "Empty!")
            item["notes"] = read_notes()
        else:
            print("Current %s (previous value): %s" % (label, item.get(field, "")))
            item[field] = read_line("New %s: " % label)
        vault.save()
        print("The secret has been updated (%s changed)." % label)
        return


def item_view(vault, item):
    """Returns 'search' or 'menu'."""
    while True:
        clear_screen()
        render_table([item], vault)
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        print()
        choice = read_line("(s)earch again, (b)ack to menu, (e)dit, "
                           "(d)elete: ").strip().lower()
        if choice == "s":
            return "search"
        if choice == "q":
            raise Quit()
        if choice == "e":
            edit_secret(vault, item)
            continue
        if choice == "d":
            if ask_yes_no("Are you sure you want to delete this secret?"):
                vault.delete(item["id"])
                print("The secret has been deleted.")
                return "menu"
            continue
        return "menu"


def read_category_name(prompt):
    while True:
        name = read_line(prompt).strip()
        if name:
            return name
        print("The category name cannot be empty.")


def category_menu(vault):
    while True:
        clear_screen()
        render_categories(vault)
        print()
        choice = read_line("(a) add category, (r) rename category, "
                           "(d) delete category, (b) back: ").strip().lower()
        if choice == "a":
            name = read_category_name("Category name: ")
            vault.add_category(name)
            print("The category '%s' has been added." % name)
        elif choice == "r":
            render_categories(vault)
            cat = vault.find_category(read_line("Category ID: "))
            if cat is None:
                print("Unknown category ID.")
                continue
            old = cat["name"]
            name = read_category_name("New category name: ")
            vault.rename_category(cat["id"], name)
            print("The category '%s' has been renamed to '%s'."
                  % (old, name))
        elif choice == "d":
            render_categories(vault)
            cat = vault.find_category(read_line("Category ID: "))
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: the category '%s' is in use (assigned to at "
                      "least one secret) and cannot be deleted." % cat["name"])
                continue
            if ask_yes_no("Delete the category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("The category '%s' has been deleted." % cat["name"])
            else:
                print("The category was not deleted.")
        elif choice == "b":
            return
        elif choice == "q":
            raise Quit()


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
            render_table(results, vault)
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
            "(s)earch, (all) show all, (a)dd, (cat) categories, (q)uit: "
        ).strip().lower()
        if choice == "cat":
            category_menu(vault)
        elif choice == "s":
            search_flow(vault)
        elif choice == "all":
            render_table(vault.items, vault)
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
