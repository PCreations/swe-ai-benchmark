#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault.

Only the Python standard library is used:
  * key derivation: scrypt (hashlib.scrypt) from the master key + config salt
  * encryption: SHA-256 based counter-mode keystream (encrypt-then-MAC)
  * authentication: HMAC-SHA256 over nonce + ciphertext
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import string
import subprocess
import sys
import time
from pathlib import Path

APP_NAME = "Vault Password Manager"
CONFIG_VERSION = 1
PAYLOAD_FORMAT = "vault-v1"
MIN_KEY_LENGTH = 8
MAX_ATTEMPTS = 3
MAX_NOTE_LINES = 15
COLUMNS = ["Item", "Category", "Name", "URL", "Login"]
CATEGORY_COLUMNS = ["ID", "Name"]
CLIPBOARD_TTL = 15      # seconds before a copied value is cleared
REVEAL_DELAY = 5        # seconds a revealed password stays visible
PASSWORD_MASK_LENGTH = 12  # fixed length: never reveals the real length


def password_mask(password: str) -> str:
    """Fixed-length mask; never equal to the real length (which would leak it)."""
    n = PASSWORD_MASK_LENGTH if len(password) != PASSWORD_MASK_LENGTH else PASSWORD_MASK_LENGTH + 4
    return "*" * n
SUGGESTION_LENGTH = 20
SUGGESTION_ALPHABET = string.ascii_letters + string.digits + "-_!@#%^&+=?"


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
        # vaults created before categories existed lack these keys
        data.setdefault("next_id", 1)
        data.setdefault("secrets", [])
        data.setdefault("categories", [])
        data.setdefault("next_category_id", 1)

    @classmethod
    def create(cls, keys) -> "Vault":
        vault = cls(keys, {"next_id": 1, "secrets": [],
                           "categories": [], "next_category_id": 1})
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

    def add(self, name, url, login, password, notes, category_id=None) -> dict:
        item = {
            "id": self.data["next_id"], "name": name, "url": url,
            "login": login, "password": password, "notes": notes,
            "category_id": category_id,
        }
        self.data["next_id"] += 1
        self.data["secrets"].append(item)
        self.save()
        return item

    def delete(self, item_id: int):
        self.data["secrets"] = [s for s in self.data["secrets"] if s["id"] != item_id]
        self.save()

    # categories
    @property
    def categories(self):
        return sorted(self.data["categories"], key=lambda c: c["id"])

    def get_category(self, cat_id):
        for cat in self.data["categories"]:
            if cat["id"] == cat_id:
                return cat
        return None

    def find_category(self, text: str):
        text = text.strip()
        if not text.isdigit():
            return None
        return self.get_category(int(text))

    def category_name(self, cat_id) -> str:
        cat = self.get_category(cat_id) if cat_id is not None else None
        return cat["name"] if cat else ""

    def add_category(self, name: str) -> dict:
        cat = {"id": self.data["next_category_id"], "name": name}
        self.data["next_category_id"] += 1
        self.data["categories"].append(cat)
        self.save()
        return cat

    def category_in_use(self, cat_id) -> bool:
        return any(s.get("category_id") == cat_id for s in self.data["secrets"])

    def delete_category(self, cat_id):
        self.data["categories"] = [c for c in self.data["categories"] if c["id"] != cat_id]
        self.save()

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

_readline = None
if sys.stdin.isatty():
    try:
        # a terminal that reports no size (e.g. a fresh pty) would leave
        # readline with a zero-width screen: fall back to 80x24
        try:
            _size = os.get_terminal_size(sys.stdin.fileno())
        except OSError:
            _size = None
        if _size is None or _size.columns <= 0:
            os.environ.setdefault("COLUMNS", "80")
        if _size is None or _size.lines <= 0:
            os.environ.setdefault("LINES", "24")
        import readline as _readline
        if "libedit" in (_readline.__doc__ or ""):
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
        # complete the whole line: names may contain spaces, @, #, ? ...
        _readline.set_completer_delims("")
    except Exception:  # pragma: no cover - readline unavailable
        _readline = None


def _make_completer(candidates):
    options = sorted(set(c for c in candidates if c))

    def complete(text, state):
        # Match against the whole line typed so far, not only the "word"
        # readline hands us: some readline flavours still split words on
        # characters such as '@', '#', '?' or spaces.
        prefix, begin = text, 0
        try:
            line = _readline.get_line_buffer()
            begin = _readline.get_begidx()
            end = _readline.get_endidx()
            if 0 <= begin <= end <= len(line) and line[begin:end] == text:
                prefix = line[:end]
            else:
                begin = 0
        except Exception:
            prefix, begin = text, 0
        matches = [c[begin:] for c in options if c.startswith(prefix)]
        return matches[state] if state < len(matches) else None
    return complete


def read_line(prompt: str, completions=None) -> str:
    if _readline is not None:
        _readline.set_completer(_make_completer(completions) if completions else None)
    try:
        line = input(prompt)
        if not sys.stdin.isatty():
            # a pipe does not echo the typed line: end the prompt line so
            # whatever is printed next starts on a line of its own
            sys.stdout.write("\n")
            sys.stdout.flush()
        return line
    except EOFError:
        print()
        raise QuitProgram()
    finally:
        if _readline is not None:
            _readline.set_completer(None)
            try:
                _readline.clear_history()  # never keep typed data around
            except Exception:
                pass


def _read_hidden_tty(prompt: str, preamble: str = ""):
    """Read a line from stdin with echo disabled when stdin is a terminal.

    The program's own terminal (stdin) is used, never /dev/tty: the
    controlling terminal may be a different one. Returns None when stdin
    is not a terminal whose echo can be controlled.
    """
    try:
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return None
        import termios
        old = termios.tcgetattr(fd)
    except Exception:
        return None
    new = termios.tcgetattr(fd)
    new[3] &= ~termios.ECHO
    try:
        # TCSADRAIN (not TCSAFLUSH like getpass): keystrokes typed ahead,
        # e.g. right after the suggestion line appeared, must not be lost.
        # Echo is switched off before anything is printed.
        termios.tcsetattr(fd, termios.TCSADRAIN, new)
        sys.stdout.write(preamble + prompt)
        sys.stdout.flush()
        line = sys.stdin.readline()
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except Exception:
            pass
        sys.stdout.write("\n")
        sys.stdout.flush()
    if not line:
        raise QuitProgram()
    return line.rstrip("\r\n")


def read_hidden(prompt: str, preamble: str = "") -> str:
    line = _read_hidden_tty(prompt, preamble)
    if line is not None:
        return line
    sys.stdout.write(preamble)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        print()
        raise QuitProgram()
    sys.stdout.write("\n")   # input is not echoed: end the prompt line
    sys.stdout.flush()
    return line.rstrip("\r\n")


# ---------------------------------------------------------------- clipboard

class ClipboardUnavailable(Exception):
    """No clipboard mechanism could be found or used."""


def _clipboard_candidates():
    """(copy_cmd, paste_cmd) pairs whose copy tool is installed, best first.

    Tools found on PATH are used even when DISPLAY / WAYLAND_DISPLAY are not
    set: a failing tool simply makes us fall back to the next one.
    """
    xclip = (["xclip", "-selection", "clipboard", "-i"],
             ["xclip", "-selection", "clipboard", "-o"])
    xsel = (["xsel", "--clipboard", "--input"], ["xsel", "--clipboard", "--output"])
    wayland = (["wl-copy"], ["wl-paste", "--no-newline"])
    candidates = [(["pbcopy"], ["pbpaste"])]
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates += [wayland, xclip, xsel]
    else:
        candidates += [xclip, xsel, wayland]
    candidates.append((["clip.exe"], None))
    found = []
    for copy_cmd, paste_cmd in candidates:
        if shutil.which(copy_cmd[0]):
            if paste_cmd and not shutil.which(paste_cmd[0]):
                paste_cmd = None
            found.append((copy_cmd, paste_cmd))
    return found


_active_clipboard = None   # mechanism that last copied successfully


_owner_processes = []   # copy tools still running as clipboard owners


def _run_copy(copy_cmd, text):
    """Hand `text` to a copy tool.

    Some tools (xclip, wl-copy, ...) keep running to serve the selection
    after reading their input. The tool is considered successful once it
    has consumed its input and is still alive after a short grace period:
    it is never waited for (that would block the item view) and never
    restarted with another tool (that would copy the value twice).
    """
    proc = subprocess.Popen(copy_cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        proc.stdin.write(text.encode("utf-8"))
        proc.stdin.close()
    except OSError:
        pass
    try:
        rc = proc.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        _owner_processes.append(proc)   # still owning the selection: success
        return
    if rc != 0:
        raise subprocess.CalledProcessError(rc, copy_cmd)


def clipboard_copy(text: str):
    global _active_clipboard
    candidates = _clipboard_candidates()
    if _active_clipboard in candidates:
        candidates.remove(_active_clipboard)
        candidates.insert(0, _active_clipboard)
    if not candidates:
        raise ClipboardUnavailable("no clipboard mechanism available")
    last = None
    for cand in candidates:
        try:
            _run_copy(cand[0], text)
            _active_clipboard = cand
            return
        except (OSError, subprocess.SubprocessError) as exc:
            last = exc
    raise ClipboardUnavailable(str(last))


def clipboard_paste():
    """Current clipboard text, or None if it cannot be read."""
    cand = _active_clipboard
    if cand is None:
        found = _clipboard_candidates()
        cand = found[0] if found else None
    if cand is None or not cand[1]:
        return None
    try:
        res = subprocess.run(cand[1], stdin=subprocess.DEVNULL, capture_output=True,
                             check=True, timeout=10)
        return res.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return None


def clear_clipboard_if_unchanged(value: str):
    current = clipboard_paste()
    if current is not None and current != value and current.rstrip("\r\n") != value:
        print("The clipboard was changed by another application: left untouched.")
        return
    try:
        clipboard_copy("")
        print("Clipboard cleared.")
    except ClipboardUnavailable as exc:
        print(f"Error: could not clear the clipboard: {exc}")


def copy_with_countdown(label: str, value: str):
    try:
        clipboard_copy(value)
    except ClipboardUnavailable as exc:
        print(f"Error: cannot copy to the clipboard ({exc}).")
        return
    print(f"Copied {label} to clipboard.")
    try:
        for remaining in range(CLIPBOARD_TTL, 0, -1):
            sys.stdout.write(f"\rClipboard will be cleared in {remaining:2d}s "
                             "(Ctrl-C to clear now) ")
            sys.stdout.flush()
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    print()
    clear_clipboard_if_unchanged(value)


def reveal_password(password: str):
    print(f"Cleartext password: {password}")
    sys.stdout.flush()
    try:
        time.sleep(REVEAL_DELAY)
    except KeyboardInterrupt:
        pass
    # move up one line, erase it, and print the mask instead
    sys.stdout.write(f"\033[1A\r\033[2K{password_mask(password)}\n")
    sys.stdout.flush()


_last_suggestion = None


def suggest_password() -> str:
    global _last_suggestion
    while True:
        pwd = "".join(secrets.choice(SUGGESTION_ALPHABET) for _ in range(SUGGESTION_LENGTH))
        if pwd != _last_suggestion:
            _last_suggestion = pwd
            return pwd


def read_password(prompt: str) -> str:
    return read_hidden(prompt, f"Suggested password: {suggest_password()}\n")


def clear_screen():
    # Always emit the clear sequences so the behaviour is consistent whether
    # stdout is a terminal or a pipe: home + erase display + erase scrollback
    # (what `clear` emits), the erase + home idiom, and finally a full
    # home + erase-to-end idiom (ESC[H ESC[J), and finally a full
    # terminal reset (ESC c) which also clears the screen.
    sys.stdout.write("\033[H\033[2J\033[3J\033[2J\033[H\033[J\033c")
    sys.stdout.flush()


def print_banner():
    print("=" * 44)
    print(f"          {APP_NAME}")
    print("=" * 44)


def print_compact_banner():
    print(f"--- {APP_NAME} ---")


def render_table(items, vault=None) -> str:
    """Plain-text table: whitespace-separated, left-aligned columns."""
    if not items:
        return "Empty!"
    cat_name = (lambda cid: vault.category_name(cid)) if vault else (lambda cid: "")
    rows = [[str(s["id"]), cat_name(s.get("category_id")), s["name"], s["url"], s["login"]]
            for s in sorted(items, key=lambda s: s["id"])]
    return _format_table(COLUMNS, rows)


def _format_table(columns, rows) -> str:
    widths = [max(len(columns[i]), *(len(r[i]) for r in rows)) for i in range(len(columns))]
    fmt = lambda cells: (" " + "  ".join(c.ljust(w) for c, w in zip(cells, widths))).rstrip()
    lines = [fmt(columns), " " + "  ".join("-" * w for w in widths)]
    lines += [fmt(r) for r in rows]
    return "\n".join(lines)


def render_categories(vault) -> str:
    cats = vault.categories
    if not cats:
        return "Empty!"
    return _format_table(CATEGORY_COLUMNS, [[str(c["id"]), c["name"]] for c in cats])


def ask_yes_no(prompt: str) -> bool:
    """Yes/no question, default No. Re-prompts until y, n or blank."""
    while True:
        answer = read_line(f"{prompt} [y / n] ").strip().lower()
        if answer == "y":
            return True
        if answer in ("n", ""):
            return False
        print("Please answer 'y' or 'n'.")


def read_notes() -> str:
    print(f"Enter notes (up to {MAX_NOTE_LINES} lines, submit a blank line to finish):")
    notes = []
    while True:
        line = read_line("")
        if line == "":
            break
        if len(notes) < MAX_NOTE_LINES:
            notes.append(line)
    return "\n".join(notes)


def choose_category(vault, prompt: str):
    """Show the category table and ask for an ID. Returns the category or None."""
    print(render_categories(vault))
    return vault.find_category(read_line(prompt))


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
        key = read_hidden("Master key: ")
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
    category_id = None
    if vault.categories:
        cat = choose_category(vault, "Category ID (leave empty to skip): ")
        if cat is not None:
            category_id = cat["id"]
    name = read_line("Name: ")
    url = read_line("URL: ")
    login = read_line("Login: ", completions=[s["login"] for s in vault.secrets]).rstrip()
    password = read_password("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category_id)
    print(f"Secret '{name}' saved.")


EDIT_FIELDS = [
    ("c", "(c)ategory", "category"),
    ("n", "(n)ame", "name"),
    ("u", "(u)rl", "url"),
    ("l", "(l)ogin", "login"),
    ("p", "(p)assword", "password"),
    ("o", "n(o)tes", "notes"),
]


def edit_flow(vault: Vault, item) -> None:
    """Edit one field of a secret, then return to the item view."""
    menu = "  ".join(label for _, label, _ in EDIT_FIELDS) + "  (b)ack"
    while True:
        print()
        print("Choose what you would like to edit:")
        for key, _, field in EDIT_FIELDS:
            print(f"  ({key}) {field}")
        print("  (b) back")
        print(menu)
        choice = read_line("> ").strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        field = next((f for k, _, f in EDIT_FIELDS if k == choice), None)
        if field is None:
            print("Please choose one of the listed options.")
            continue
        if field == "category":
            current = vault.category_name(item.get("category_id"))
            print(f"Current category: {current or 'Empty!'}")
            if not vault.categories:
                print(render_categories(vault))
                continue
            cat = choose_category(vault, "New category ID: ")
            if cat is None:
                print("Unknown category ID: the secret was not changed.")
                return
            item["category_id"] = cat["id"]
            vault.save()
            print(f"Category changed to '{cat['name']}'.")
            return
        if field == "password":
            print("Current password: " + (password_mask(item["password"]) if item.get("password") else "Empty!"))
            item["password"] = read_password("New password: ")
        elif field == "notes":
            print("Current notes:")
            print(item.get("notes") or "Empty!")
            item["notes"] = read_notes()
        else:
            print(f"Current {field}: {item.get(field) or 'Empty!'}")
            item[field] = read_line(f"New {field}: ")
        vault.save()
        print(f"The {field} was updated.")
        return


COPY_FIELDS = [
    ("l", "(l)ogin", "login"),
    ("p", "(p)assword", "password"),
    ("u", "(u)rl", "url"),
]
COPY_NAMES = {"login": "login", "password": "password", "url": "url"}


def item_view(vault: Vault, item) -> str:
    """Show a single secret. Returns 's' (new search) or 'b' (back to menu)."""
    while True:
        clear_screen()
        print(render_table([item], vault))
        if item.get("notes"):
            print()
            print("Notes:")
            print(item["notes"])
        copyable = [(k, label, field) for k, label, field in COPY_FIELDS if item.get(field)]
        actions = []
        if copyable:
            actions.append("copy " + " ".join(label for _, label, _ in copyable))
        if item.get("password"):
            actions.append("(o) show password")
        actions.append("(s)earch again (b)ack to vault (e)dit (d)elete")
        prompt = "  |  ".join(actions) + ": "
        print()
        while True:
            choice = read_line(prompt).strip().lower()
            if choice in ("l", "p", "u"):
                field = next(f for k, _, f in COPY_FIELDS if k == choice)
                value = item.get(field) or ""
                if not value:
                    print(f"Nothing to copy: the {field} is empty.")
                    continue
                # stay on the item view without redrawing so the
                # confirmation / mask stays visible above the prompt
                copy_with_countdown(COPY_NAMES[field], value)
                continue
            if choice == "o":
                if not item.get("password"):
                    print("Nothing to show: the password is empty.")
                    continue
                reveal_password(item["password"])
                continue
            if choice in ("s", "b"):
                return choice
            if choice == "q":
                raise QuitProgram()
            if choice == "e":
                edit_flow(vault, item)
                break
            if choice == "d":
                if ask_yes_no(f"Delete secret '{item['name']}' permanently?"):
                    vault.delete(item["id"])
                    print(f"Secret '{item['name']}' deleted.")
                    return "b"
                continue
            print("Please enter 's', 'b', 'e' or 'd'.")


def category_menu(vault: Vault):
    while True:
        clear_screen()
        print_compact_banner()
        print("Categories")
        print(render_categories(vault))
        print()
        choice = read_line(
            "[a] add category  [r] rename category  [d] delete category  [b] back: "
        ).strip().lower()
        if choice == "b":
            return
        if choice == "q":
            raise QuitProgram()
        if choice == "a":
            name = read_line("Category name: ").strip()
            if not name:
                print("The category name is empty.")
                continue
            cat = vault.add_category(name)
            print(f"Category '{cat['name']}' added with ID {cat['id']}.")
        elif choice == "r":
            cat = choose_category(vault, "Category ID to rename: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            new_name = read_line("New category name: ").strip()
            if not new_name:
                print("The category name is empty: nothing changed.")
                continue
            old = cat["name"]
            cat["name"] = new_name
            vault.save()
            print(f"Category '{old}' renamed to '{new_name}'.")
        elif choice == "d":
            cat = choose_category(vault, "Category ID to delete: ")
            if cat is None:
                print("Unknown category ID.")
                continue
            if vault.category_in_use(cat["id"]):
                print(f"Cannot delete category '{cat['name']}': "
                      "it is still assigned to at least one secret.")
                continue
            if ask_yes_no(f"Delete category '{cat['name']}'?"):
                vault.delete_category(cat["id"])
                print(f"Category '{cat['name']}' deleted.")


def search_flow(vault: Vault):
    while True:
        # keep the prompt itself short so typed / completed names do not wrap
        print("[s] new search  [a] add  [b] back  [q] quit  (Tab completes names)")
        query = read_line("Enter search query: ",
                          completions=[s["name"] for s in vault.secrets])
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
        results = vault.search(query.rstrip() or query)
        if not results:
            print(f"No results for '{query}'.")
            return
        if len(results) == 1:
            selected = results[0]
        else:
            print()
            print(render_table(results, vault))
            choice = read_line("Choose an item ID: ").strip()
            ids = {str(r["id"]): r for r in results}
            if choice not in ids:
                print("Invalid selection: returning to the main menu.")
                return
            selected = ids[choice]
        if item_view(vault, selected) == "s":
            continue
        return


def main_menu(vault: Vault):
    while True:
        clear_screen()
        print_compact_banner()
        print(f"{len(vault.data['secrets'])} saved in the vault")
        print("(s)earch   (all) show all   (a)dd   (cat) categories   (q)uit")
        choice = read_line("> ").strip().lower()
        if choice == "q":
            raise QuitProgram()
        if choice == "s":
            search_flow(vault)
        elif choice == "all":
            print()
            print(render_table(vault.secrets, vault))
            search_flow(vault)
        elif choice == "a":
            add_flow(vault)
        elif choice == "cat":
            category_menu(vault)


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
