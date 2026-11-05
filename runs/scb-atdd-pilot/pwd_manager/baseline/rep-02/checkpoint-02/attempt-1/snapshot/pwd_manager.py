#!/usr/bin/env python3
"""Vault Password Manager - interactive CLI password manager with an encrypted vault."""

import base64
import getpass
import json
import os
import secrets
import sys

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

CONFIG_VERSION = 1
KDF_ITERATIONS = 200_000
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]
CATEGORY_COLUMNS = ["ID", "Category"]


class Quit(Exception):
    """Raised to exit the program cleanly."""


# ---------------------------------------------------------------- paths


def vault_dir():
    return os.path.join(os.path.expanduser("~"), ".vault")


def config_path():
    return os.path.join(vault_dir(), "config.json")


def payload_path():
    return os.path.join(vault_dir(), "vault.enc")


# ---------------------------------------------------------------- I/O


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
    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()


def banner():
    print("=" * 40)
    print("        Vault Password Manager")
    print("=" * 40)


def compact_banner():
    print("--- Vault Password Manager ---")


# ---------------------------------------------------------------- crypto


def derive_key(master_key, salt):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt.encode("utf-8"),
        iterations=KDF_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))


class Vault:
    def __init__(self, fernet, data):
        self.fernet = fernet
        self.data = data
        data.setdefault("next_id", 1)
        data.setdefault("secrets", [])
        data.setdefault("categories", [])
        data.setdefault("next_cat_id", 1)

    @classmethod
    def create(cls, master_key, salt):
        vault = cls(Fernet(derive_key(master_key, salt)),
                    {"next_id": 1, "secrets": [], "next_cat_id": 1, "categories": []})
        vault.save()
        return vault

    @classmethod
    def open(cls, master_key, salt):
        fernet = Fernet(derive_key(master_key, salt))
        with open(payload_path(), "rb") as fh:
            token = fh.read()
        try:
            data = json.loads(fernet.decrypt(token).decode("utf-8"))
        except (InvalidToken, ValueError):
            return None
        return cls(fernet, data)

    def save(self):
        token = self.fernet.encrypt(json.dumps(self.data).encode("utf-8"))
        tmp = payload_path() + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(token)
        os.replace(tmp, payload_path())
        try:
            os.chmod(payload_path(), 0o600)
        except OSError:
            pass

    @property
    def secrets(self):
        return sorted(self.data["secrets"], key=lambda s: s["id"])

    def add(self, name, url, login, password, notes, category_id=None):
        sid = self.data["next_id"]
        self.data["next_id"] = sid + 1
        self.data["secrets"].append(
            {"id": sid, "name": name, "url": url, "login": login,
             "password": password, "notes": notes, "category_id": category_id}
        )
        self.save()
        return sid

    def delete(self, sid):
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != sid]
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

    def category_name(self, cid):
        c = self.get_category(cid) if cid is not None else None
        return c["name"] if c else ""

    def add_category(self, name):
        cid = self.data["next_cat_id"]
        self.data["next_cat_id"] = cid + 1
        self.data["categories"].append({"id": cid, "name": name})
        self.save()
        return cid

    def category_in_use(self, cid):
        return any(s.get("category_id") == cid for s in self.data["secrets"])

    def delete_category(self, cid):
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cid]
        self.save()

    def get(self, sid):
        for s in self.data["secrets"]:
            if s["id"] == sid:
                return s
        return None

    def search(self, query):
        return [s for s in self.secrets
                if query in s["name"] or query in s["url"] or query in s["login"]]


# ---------------------------------------------------------------- config


def load_config():
    with open(config_path(), "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    if not isinstance(cfg, dict) or not cfg.get("salt"):
        raise ValueError("config missing salt")
    return cfg


def write_config(salt):
    with open(config_path(), "w", encoding="utf-8") as fh:
        json.dump({"version": CONFIG_VERSION, "format": "fernet-pbkdf2-sha256",
                   "iterations": KDF_ITERATIONS, "salt": salt}, fh, indent=2)
    try:
        os.chmod(config_path(), 0o600)
    except OSError:
        pass


# ---------------------------------------------------------------- display


def _render(columns, data):
    widths = [max(len(columns[i]), *(len(r[i]) for r in data)) for i in range(len(columns))]

    def fmt(cells):
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()

    print(fmt(columns))
    print("  ".join("-" * w for w in widths))
    for r in data:
        print(fmt(r))


def print_table(rows, vault=None):
    if not rows:
        print("Empty!")
        return
    data = [[str(s["id"]),
             vault.category_name(s.get("category_id")) if vault is not None else "",
             s["name"], s["url"], s["login"]] for s in rows]
    _render(COLUMNS, data)


def print_category_table(vault):
    cats = vault.categories
    if not cats:
        print("Empty!")
        return
    _render(CATEGORY_COLUMNS, [[str(c["id"]), c["name"]] for c in cats])


def confirm(prompt):
    """Yes/no prompt with default No; re-prompts on invalid input."""
    while True:
        ans = read_line("%s [y / n]: " % prompt).strip().lower()
        if ans == "y":
            return True
        if ans in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes():
    print("Notes (submit a blank line to finish, max %d lines):" % MAX_NOTE_LINES)
    lines = []
    while True:
        line = read_line("> ")
        if line.strip() == "":
            break
        if len(lines) < MAX_NOTE_LINES:
            lines.append(line)
    return "\n".join(lines)


def pick_category(vault, prompt):
    """Shows the category table right before asking for an ID. Returns category or None."""
    print_category_table(vault)
    raw = read_line(prompt).strip()
    if raw.isdigit():
        return vault.get_category(int(raw))
    return None


# ---------------------------------------------------------------- flows


def setup():
    banner()
    print("Hello and welcome to Vault, your password manager!")
    while True:
        print("Please choose a master key. It must be at least %d characters long." % MIN_KEY_LENGTH)
        key = read_hidden("Master key: ")
        confirm = read_hidden("Confirm master key: ")
        if len(key) < MIN_KEY_LENGTH:
            print("Error: the master key must be at least %d characters long. Please try again."
                  % MIN_KEY_LENGTH)
            continue
        if key != confirm:
            print("Error: the master keys do not match. Please try again.")
            continue
        break
    salt = secrets.token_hex(16)
    write_config(salt)
    Vault.create(key, salt)
    print("Your vault has been created.")
    print("Your config salt is: %s" % salt)
    print("Please write it down and keep it in a safe place: "
          "you will need it to recover your vault.")


def unlock(salt):
    banner()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        key = read_hidden("Please enter your master key: ")
        vault = Vault.open(key, salt)
        if vault is not None:
            return vault
        print("Error: invalid master key (attempt %d of %d)." % (attempt, MAX_ATTEMPTS))
    print("Too many failed attempts: your vault is locked. "
          "The master key could not be verified.")
    raise Quit()


def add_secret(vault):
    print("Add a new secret")
    category_id = None
    if vault.categories:
        cat = pick_category(vault, "Category ID (leave empty for none): ")
        if cat is not None:
            category_id = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ")
    password = read_hidden("Password: ")
    notes = read_notes()
    sid = vault.add(name, url, login, password, notes, category_id)
    print("The secret has been saved (item #%d)." % sid)


EDIT_FIELDS = {
    "c": "category", "category": "category",
    "n": "name", "name": "name",
    "u": "url", "url": "url",
    "l": "login", "login": "login",
    "p": "password", "password": "password",
    "o": "notes", "notes": "notes",
}


def edit_secret(vault, secret):
    """Edit menu. Returns after a successful edit or when the user goes back."""
    while True:
        print()
        choice = read_line("Edit: (c)ategory, (n)ame, (u)rl, (l)ogin, (p)assword, "
                           "n(o)tes, (b)ack: ").strip().lower()
        if choice in ("b", "back", ""):
            return
        if choice == "q":
            raise Quit()
        field = EDIT_FIELDS.get(choice)
        if field is None:
            print("Unknown option.")
            continue
        if field == "category":
            current = vault.category_name(secret.get("category_id"))
            print("Current category: %s" % (current if current else "Empty!"))
            if not vault.categories:
                print_category_table(vault)
                continue
            cat = pick_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID: the secret was not changed.")
                return
            secret["category_id"] = cat["id"]
        elif field == "password":
            print("Current password: %s" % secret.get("password", ""))
            secret["password"] = read_hidden("New password: ")
        elif field == "notes":
            print("Current notes:")
            print(secret.get("notes") or "Empty!")
            secret["notes"] = read_notes()
        else:
            label = {"name": "Name", "url": "URL", "login": "Login"}[field]
            print("Current %s: %s" % (label, secret.get(field, "")))
            secret[field] = read_line("New %s: " % label)
        vault.save()
        print("The %s has been updated." % field)
        return


def item_view(vault, secret):
    """Returns 'search' or 'menu'."""
    while True:
        clear_screen()
        print_table([secret], vault)
        if secret.get("notes"):
            print()
            print("Notes:")
            print(secret["notes"])
        print()
        choice = read_line("Choose: (s)earch again, (b)ack to menu, (e)dit, (d)elete: "
                           ).strip().lower()
        if choice == "s":
            return "search"
        if choice == "q":
            raise Quit()
        if choice == "e":
            edit_secret(vault, secret)
            continue
        if choice == "d":
            if confirm("Are you sure you want to delete this secret?"):
                vault.delete(secret["id"])
                print("The secret has been deleted.")
                return "menu"
            print("The secret was not deleted.")
            continue
        return "menu"


def category_menu(vault):
    while True:
        clear_screen()
        compact_banner()
        print_category_table(vault)
        print()
        choice = read_line("Choose: (a) add category, (r) rename category, "
                           "(d) delete category, (b) back: ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise Quit()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            cid = vault.add_category(name)
            print("The category '%s' has been added (ID %d)." % (name, cid))
        elif choice == "r":
            cat = pick_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            name = read_line("New category name: ").strip()
            if not name:
                print("The category name cannot be empty.")
                continue
            old = cat["name"]
            cat["name"] = name
            vault.save()
            print("The category '%s' has been renamed to '%s'." % (old, name))
        elif choice == "d":
            cat = pick_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print("Error: the category '%s' is still assigned to at least one secret "
                      "and cannot be deleted." % cat["name"])
                continue
            if confirm("Are you sure you want to delete the category '%s'?" % cat["name"]):
                vault.delete_category(cat["id"])
                print("The category '%s' has been deleted." % cat["name"])
            else:
                print("The category was not deleted.")


def search(vault):
    """Runs the search prompt; loops while the user requests new searches."""
    while True:
        query = read_line("Enter a search query (or s/a/b/q): ")
        q = query.strip()
        low = q.lower()
        if len(q) == 1 and low in ("s", "a", "q", "b"):
            if low == "s":
                continue
            if low == "a":
                add_secret(vault)
                return
            if low == "q":
                raise Quit()
            return  # b
        if q == "":
            print("The search query cannot be empty.")
            return
        results = None
        if q.isdigit():
            found = vault.get(int(q))
            if found is not None:
                results = [found]
        if results is None:
            results = vault.search(query)
        if not results:
            print("No results found for '%s'." % query)
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print_table(results, vault)
            pick = read_line("Select a result by ID: ").strip()
            selected = None
            for s in results:
                if pick == str(s["id"]):
                    selected = s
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
        print("%d saved in the vault" % len(vault.data["secrets"]))
        print("Commands: (s)earch, (all) show all, (a)dd, (cat) categories, (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "s":
            search(vault)
        elif choice == "cat":
            category_menu(vault)
        elif choice == "all":
            print_table(vault.secrets, vault)
            search(vault)
        elif choice == "a":
            add_secret(vault)
        elif choice == "q":
            raise Quit()


def run():
    os.makedirs(vault_dir(), exist_ok=True)
    try:
        os.chmod(vault_dir(), 0o700)
    except OSError:
        pass
    if not os.path.exists(payload_path()):
        setup()
    if not os.path.exists(config_path()):
        print("Error: the vault exists but its config file (%s) is missing. "
              "Cannot unlock the vault without it." % config_path())
        return 1
    try:
        cfg = load_config()
    except (OSError, ValueError) as exc:
        print("Error: the config file (%s) is invalid: %s" % (config_path(), exc))
        return 1
    vault = unlock(cfg["salt"])
    main_menu(vault)
    return 0


def main():
    try:
        code = run()
    except (Quit, KeyboardInterrupt):
        code = 0
    if code == 0:
        print("Goodbye!")
    sys.exit(code)


if __name__ == "__main__":
    main()
