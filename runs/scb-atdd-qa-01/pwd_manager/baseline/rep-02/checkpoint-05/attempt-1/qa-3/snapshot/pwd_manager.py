#!/usr/bin/env python3
"""Interactive command-line password manager with an encrypted vault."""

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import select
import shutil
import signal
import subprocess
import sys
import threading
import time

try:
    import termios
except ImportError:  # pragma: no cover - non-POSIX platforms
    termios = None

try:
    import readline as _readline
except ImportError:  # pragma: no cover
    _readline = None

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


class Locked(Exception):
    """Raised when the vault gets locked (inactivity or manual lock)."""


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
        os.makedirs(os.path.dirname(os.path.abspath(VAULT_FILE)),
                    exist_ok=True)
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


# Settings supplied on the command line for this run (also persisted).
_OVERRIDES = {}
SETTING_KEYS = ("clipboard_ttl", "hide_delay", "auto_lock")


def _save_config(cfg):
    parent = os.path.dirname(os.path.abspath(CONFIG_FILE))
    os.makedirs(parent, exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    os.replace(tmp, CONFIG_FILE)
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass


def write_config(salt):
    cfg = {"version": VERSION, "salt": salt, "kdf": "pbkdf2-sha256",
           "iterations": KDF_ITERATIONS}
    try:
        old = load_config()
    except Exception:
        old = {}
    if isinstance(old, dict):
        for key in SETTING_KEYS:
            if key in old:
                cfg[key] = old[key]
    cfg.update(_OVERRIDES)
    _save_config(cfg)
    return cfg


def persist_overrides():
    """Store command-line settings in the config file for future runs."""
    if not _OVERRIDES or not os.path.isfile(CONFIG_FILE):
        return
    try:
        cfg = load_config()
        if not isinstance(cfg, dict):
            return
    except Exception:
        return
    cfg.update(_OVERRIDES)
    try:
        _save_config(cfg)
    except OSError:
        pass


# -------------------------------------------------------------------- io ---

_CURRENT_PROMPT = [""]
_LAST_ACTIVITY = [time.monotonic(), time.time()]


def _touch():
    _LAST_ACTIVITY[0] = time.monotonic()
    _LAST_ACTIVITY[1] = time.time()


def _idle_seconds():
    return max(time.monotonic() - _LAST_ACTIVITY[0],
               time.time() - _LAST_ACTIVITY[1])


# Inactivity lock: seconds (None/<=0 when disabled).  The timer is only
# checked while the program waits for user input, so a lock never interrupts
# work.
_LOCK_LIMIT = [None]
_HAS_ITIMER = hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM")
_POLL_INTERVAL = 0.1


def _lock_expired():
    limit = _LOCK_LIMIT[0]
    return bool(limit) and limit > 0 and _idle_seconds() >= limit


def _raise_locked():
    # Input typed after the deadline belongs to the locked session: drop it.
    _INBUF.clear()
    raise Locked("inactivity")


def _on_alarm(signum, frame):
    raise Locked("inactivity")


class _InputWait(object):
    """Arms a real-time alarm while blocked in a non-pollable read."""

    def __enter__(self):
        limit = _LOCK_LIMIT[0]
        self.armed = False
        if not limit or limit <= 0:
            return self
        remaining = limit - _idle_seconds()
        if remaining <= 0:
            _raise_locked()
        if _HAS_ITIMER and threading.current_thread() is \
                threading.main_thread():
            signal.signal(signal.SIGALRM, _on_alarm)
            signal.setitimer(signal.ITIMER_REAL, remaining)
            self.armed = True
        return self

    def __exit__(self, *exc):
        if self.armed:
            signal.setitimer(signal.ITIMER_REAL, 0)
        return False


_INBUF = bytearray()
_STDIN_EOF = [False]


def _can_poll():
    if os.name == "nt":
        return False
    try:
        sys.stdin.fileno()
    except (AttributeError, ValueError, OSError):
        return False
    return True


def _raw_readline():
    """Read one line from stdin ("" on EOF), locking when idle too long.

    stdin is polled so the inactivity deadline is honoured even while the
    program sits at a prompt; a line is never consumed once the deadline
    has passed."""
    if not _can_poll():
        with _InputWait():
            line = sys.stdin.readline()
        if _lock_expired():
            _raise_locked()
        return line
    fd = sys.stdin.fileno()
    while True:
        if _lock_expired():
            _raise_locked()
        _check_raw_interrupt()
        idx = _INBUF.find(b"\n")
        if idx >= 0:
            data = bytes(_INBUF[:idx + 1])
            del _INBUF[:idx + 1]
            return data.decode("utf-8", errors="replace")
        if _STDIN_EOF[0]:
            data = bytes(_INBUF)
            _INBUF.clear()
            return data.decode("utf-8", errors="replace")
        timeout = _POLL_INTERVAL if _LOCK_LIMIT[0] else None
        try:
            ready, _, _ = select.select([fd], [], [], timeout)
        except InterruptedError:  # pragma: no cover
            continue
        if not ready:
            continue
        try:
            chunk = os.read(fd, 65536)
        except InterruptedError:  # pragma: no cover
            continue
        except OSError:
            chunk = b""
        if not chunk:
            _STDIN_EOF[0] = True
        else:
            _INBUF.extend(chunk)


def _check_raw_interrupt():
    """A literal Ctrl-C byte (terminal without signal generation) acts as
    a keyboard interrupt once it reaches the current line: the partial line
    it was typed on is dropped."""
    idx = _INBUF.find(b"\x03")
    if idx < 0:
        return
    nl = _INBUF.find(b"\n")
    if 0 <= nl < idx:
        return  # complete lines before it are consumed first
    end = idx + 1
    if _INBUF[end:end + 2] == b"\r\n":
        end += 2
    elif _INBUF[end:end + 1] in (b"\n", b"\r"):
        end += 1
    del _INBUF[:end]
    raise KeyboardInterrupt()


def read_line(prompt=""):
    _CURRENT_PROMPT[0] = prompt
    if _lock_expired():
        _raise_locked()
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = _raw_readline()
    _touch()
    if line == "":
        sys.stdout.write("\n")
        raise Quit()
    return line.rstrip("\r\n")


def read_hidden(prompt):
    """Read a line without echoing it when stdin is a terminal.

    Unlike getpass, the terminal mode is switched without flushing pending
    input, so lines typed ahead are never discarded.
    """
    _CURRENT_PROMPT[0] = prompt
    if _lock_expired():
        _raise_locked()
    return _read_hidden(prompt)


def _read_hidden(prompt):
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
        line = _raw_readline()
        _touch()
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
    sys.stdout.write("\n")
    sys.stdout.flush()
    if line == "":
        raise Quit()
    return line.rstrip("\r\n")


# ------------------------------------------------- keyboard helpers ---

DEFAULT_CLIPBOARD_TTL = 15
DEFAULT_HIDE_DELAY = 5
DEFAULT_AUTO_LOCK = 900




# ------------------------------------------------------------ completion ---

_READLINE_READY = [False]


def _setup_readline():
    if _readline is None:
        return False
    if _READLINE_READY[0]:
        return True
    try:
        # Complete on the whole line so names with spaces, '@', '#', '?'
        # and other punctuation are handled as a single token.
        _readline.set_completer_delims("")
        doc = getattr(_readline, "__doc__", "") or ""
        if "libedit" in doc:
            _readline.parse_and_bind("bind ^I rl_complete")
        else:
            _readline.parse_and_bind("tab: complete")
    except Exception:  # pragma: no cover
        return False
    _READLINE_READY[0] = True
    return True


def make_completer(candidates):
    options = sorted({c for c in candidates if c})

    def completer(text, state):
        matches = [c for c in options if c.startswith(text)]
        if not matches:
            low = text.lower()
            matches = [c for c in options if c.lower().startswith(low)]
        return matches[state] if state < len(matches) else None

    return completer


def read_line_complete(prompt, candidates):
    """Read a line with tab-completion over ``candidates`` on a terminal."""
    if _INBUF or not (sys.stdin.isatty() and _setup_readline()):
        return read_line(prompt)
    old = _readline.get_completer()
    _readline.set_completer(make_completer(candidates))
    _readline.set_completer_delims("")
    try:
        with _InputWait():
            line = input(prompt)
        if _lock_expired():
            _raise_locked()
        _touch()
    except EOFError:
        sys.stdout.write("\n")
        raise Quit()
    finally:
        _readline.set_completer(old)
        try:
            _readline.clear_history()
        except Exception:  # pragma: no cover
            pass
    return line.rstrip("\r\n")


# ------------------------------------------------------------- passwords ---

_GROUPS = ["abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
           "0123456789", "!#$%&*+-=?@^_"]
_ALPHABET = "".join(_GROUPS)
_last_suggestion = [None]


def generate_password(length=20):
    while True:
        chars = [secrets.choice(g) for g in _GROUPS]
        chars += [secrets.choice(_ALPHABET) for _ in range(length - len(chars))]
        for i in range(len(chars) - 1, 0, -1):
            j = secrets.randbelow(i + 1)
            chars[i], chars[j] = chars[j], chars[i]
        pwd = "".join(chars)
        if pwd != _last_suggestion[0]:
            _last_suggestion[0] = pwd
            return pwd


def print_suggestion():
    print("Suggested password (generated password): %s" % generate_password())
    sys.stdout.flush()


# ------------------------------------------------------------- settings ---

def _setting(env_names, cfg_keys, default):
    val = None
    for key in cfg_keys:
        if key in _OVERRIDES:
            return float(_OVERRIDES[key])
    for env_name in env_names:
        if os.environ.get(env_name) not in (None, ""):
            val = os.environ[env_name]
            break
    if val is None:
        try:
            cfg = load_config()
        except Exception:
            cfg = {}
        for key in cfg_keys:
            if isinstance(cfg, dict) and cfg.get(key) is not None:
                val = cfg[key]
                break
    try:
        num = float(val)
        if num == num and num not in (float("inf"), float("-inf")):
            return num
    except (TypeError, ValueError):
        pass
    return default


def clipboard_ttl():
    return _setting(("VAULT_CLIPBOARD_TTL", "CLIPBOARD_TTL",
                     "PWD_MANAGER_CLIPBOARD_TTL", "VAULT_CLIPBOARD_TIMEOUT"),
                    ("clipboard_ttl", "clipboardTTL", "clipboard_timeout"),
                    DEFAULT_CLIPBOARD_TTL)


def hide_delay():
    return _setting(("VAULT_HIDE_DELAY", "HIDE_DELAY",
                     "PWD_MANAGER_HIDE_DELAY"),
                    ("hide_delay", "hideDelay", "show_password_delay"),
                    DEFAULT_HIDE_DELAY)


def auto_lock():
    return _setting(("VAULT_AUTO_LOCK", "AUTO_LOCK", "PWD_MANAGER_AUTO_LOCK"),
                    ("auto_lock", "autoLock", "auto_lock_timeout"),
                    DEFAULT_AUTO_LOCK)


# ------------------------------------------------------------- clipboard ---

class ClipboardError(Exception):
    pass


def _clipboard_candidates():
    """Return [(copy_cmd, paste_cmd)] for every available tool, in order."""
    wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    cands = []
    if sys.platform == "darwin":
        cands.append((["pbcopy"], ["pbpaste"]))
    if sys.platform.startswith("win") or sys.platform == "cygwin":
        cands.append((["clip"], ["powershell", "-NoProfile", "-Command",
                                 "Get-Clipboard"]))
    if wayland:
        cands.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    cands.append((["xclip", "-selection", "clipboard"],
                  ["xclip", "-selection", "clipboard", "-o"]))
    cands.append((["xsel", "--clipboard", "--input"],
                  ["xsel", "--clipboard", "--output"]))
    if not wayland:
        cands.append((["wl-copy"], ["wl-paste", "--no-newline"]))
    if sys.platform != "darwin":
        cands.append((["pbcopy"], ["pbpaste"]))
    found = []
    for copy_cmd, paste_cmd in cands:
        if shutil.which(copy_cmd[0]):
            found.append((copy_cmd, paste_cmd if shutil.which(paste_cmd[0])
                          else None))
    return found


def _pyperclip():
    try:
        import pyperclip
        return pyperclip
    except Exception:
        return None


def _run_clip(cmd, **kw):
    return subprocess.run(cmd, stderr=subprocess.DEVNULL, timeout=5,
                          start_new_session=True, **kw)


def _copy_with_tool(copy_cmd, data):
    """Run a clipboard copy tool; True if it accepted the data.

    Some tools (xclip-style) stay alive in the foreground to serve the
    selection.  A tool still running after it consumed its input is treated
    as a success and left running detached, so the value is never copied a
    second time by a fallback tool (which could overwrite a newer clipboard
    content set by another application in the meantime)."""
    proc = subprocess.Popen(copy_cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        ok = _await_copy_tool(proc, data)
    except BaseException:
        # Interrupted (Ctrl-C): abort the copy so that the tool can never
        # store the value later, over content set by another application.
        _kill_tool(proc)
        raise
    if ok and data:
        # The tool (or a child it forked to serve/store the selection) may
        # still be alive: remember its process group so that it can be
        # stopped before the clipboard is checked/cleared, and can never
        # store the value late over content set by another application.
        _LINGERING.append(proc)
    return ok


_LINGERING = []


def _stop_lingering_tools():
    while _LINGERING:
        proc = _LINGERING.pop()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, AttributeError, NameError):
            try:
                if proc.poll() is None:
                    proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=2)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass


def _kill_tool(proc):
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError, NameError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        pass


def _await_copy_tool(proc, data):
    try:
        try:
            proc.stdin.write(data)
        finally:
            proc.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    # Wait until the tool exits, or until the clipboard demonstrably holds
    # the new value (foreground tools).  Never report success before the
    # value has really been stored: a slow tool finishing *after* we report
    # the copy could overwrite content set later by another application.
    text = data.decode("utf-8", errors="replace")
    start = time.monotonic()
    next_check = start + 0.3
    while True:
        try:
            rc = proc.wait(timeout=0.05)
        except subprocess.TimeoutExpired:
            rc = None
        if rc is not None:
            if rc != 0:
                return False
            _wait_until_stored(text)
            return True
        now = time.monotonic()
        if now >= next_check:
            next_check = now + 0.3
            if proc.poll() is None:
                current = clipboard_paste()
                if current is not None and (
                        current == text or current.rstrip("\r\n") == text):
                    return True
        if now - start > 30:
            return True


def _wait_until_stored(text, limit=2.0):
    """After a tool exited successfully, wait (briefly) until the clipboard
    really holds the value: some tools hand the data to a background process
    that stores it a little later.  Reporting the copy before that would let
    the late write overwrite content another application sets meanwhile."""
    end = time.monotonic() + limit
    can_read = any(p for _, p in _clipboard_candidates()) or \
        _pyperclip() is not None
    while True:
        current = clipboard_paste()
        if current is None and not can_read:
            return
        if current is None:
            if time.monotonic() >= end:
                return
            time.sleep(0.02)
            continue
        if current == text or current.rstrip("\r\n") == text:
            return
        if time.monotonic() >= end:
            return
        time.sleep(0.02)


def clipboard_copy(text):
    for copy_cmd, _ in _clipboard_candidates():
        try:
            if _copy_with_tool(copy_cmd, text.encode("utf-8")):
                return
        except (OSError, subprocess.SubprocessError):
            pass
        # A tool reporting failure may still have stored the value; never
        # copy it a second time with a fallback tool (that late write could
        # overwrite content another application set in the meantime).
        if text and clipboard_paste() in (text, text + "\n"):
            return
    pc = _pyperclip()
    if pc is not None:
        try:
            pc.copy(text)
            return
        except Exception:
            pass
    raise ClipboardError("no clipboard mechanism is available")


def clipboard_paste():
    """Return the clipboard text, or None if it cannot be read."""
    for _, paste_cmd in _clipboard_candidates():
        if paste_cmd is None:
            continue
        try:
            proc = _run_clip(paste_cmd, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE)
            if proc.returncode == 0:
                return proc.stdout.decode("utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError):
            pass
    pc = _pyperclip()
    if pc is not None:
        try:
            return pc.paste()
        except Exception:
            pass
    return None


def _clipboard_unchanged(value):
    current = clipboard_paste()
    return current is None or current == value \
        or current.rstrip("\r\n") == value


def clear_clipboard_if_unchanged(value, quiet=False):
    """Clear the clipboard unless another application changed it."""
    _stop_lingering_tools()
    if not _clipboard_unchanged(value):
        if not quiet:
            print("The clipboard was changed by another application; "
                  "it was left untouched.")
        return False
    try:
        clipboard_copy("")
        if not quiet:
            print("The clipboard has been cleared.")
        return True
    except ClipboardError:
        if not quiet:
            print("Error: the clipboard could not be cleared.")
        return False


# Pending clipboard clear: {"value", "deadline", "timer"}
_PENDING = {}
_PENDING_LOCK = threading.Lock()


def _take_pending():
    with _PENDING_LOCK:
        if not _PENDING:
            return None
        pending = dict(_PENDING)
        _PENDING.clear()
    timer = pending.get("timer")
    if timer is not None:
        timer.cancel()
    return pending


def _on_ttl_expired(token):
    with _PENDING_LOCK:
        if _PENDING.get("token") is not token:
            return
        value = _PENDING["value"]
        _PENDING.clear()
    sys.stdout.write("\n")
    try:
        clear_clipboard_if_unchanged(value)
    except Exception:  # pragma: no cover
        pass
    sys.stdout.write(_CURRENT_PROMPT[0])
    sys.stdout.flush()


def clear_pending_now():
    """Ctrl-C handler: clear the clipboard immediately if a clear is due.

    Returns True if a countdown was pending."""
    pending = _take_pending()
    if pending is None:
        return False
    sys.stdout.write("\n")
    clear_clipboard_if_unchanged(pending["value"])
    sys.stdout.flush()
    return True


def handoff_pending():
    """On exit, let a detached helper finish the clipboard countdown."""
    pending = _take_pending()
    if pending is None:
        return
    remaining = max(0.0, pending["deadline"] - time.monotonic())
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__),
             "--clear-clipboard-after", "%.3f" % remaining],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        proc.stdin.write(pending["value"].encode("utf-8"))
        proc.stdin.close()
    except (OSError, ValueError):
        try:
            clear_clipboard_if_unchanged(pending["value"], quiet=True)
        except Exception:
            pass


def _clipboard_helper(delay):
    value = sys.stdin.buffer.read().decode("utf-8")
    try:
        time.sleep(max(0.0, float(delay)))
    except (ValueError, KeyboardInterrupt):
        pass
    clear_clipboard_if_unchanged(value, quiet=True)
    return 0


def copy_with_countdown(label, value):
    _take_pending()
    ttl = clipboard_ttl()
    token = object()
    # Register the pending clear before copying so that a Ctrl-C arriving
    # while the copy is in progress still wipes (or preserves) correctly.
    with _PENDING_LOCK:
        _PENDING.clear()
        _PENDING.update({"value": value, "token": token, "timer": None,
                         "deadline": time.monotonic() + max(0.0, ttl)})
    try:
        clipboard_copy(value)
    except ClipboardError:
        _take_pending()
        print("Error: could not copy the %s: no clipboard mechanism is "
              "available." % label)
        return
    print("Copied %s to clipboard." % label)
    secs = int(ttl) if float(ttl).is_integer() else ttl
    print("Clipboard countdown started: %s second%s until it is wiped "
          "(press Ctrl-C to wipe it now)." % (secs, "" if secs == 1 else "s"))
    sys.stdout.flush()
    timer = threading.Timer(max(0.0, ttl), _on_ttl_expired, args=(token,))
    timer.daemon = True
    with _PENDING_LOCK:
        if _PENDING.get("token") is not token:
            return  # already handled (e.g. Ctrl-C during the copy)
        _PENDING.update({"timer": timer,
                         "deadline": time.monotonic() + max(0.0, ttl)})
        timer.start()


# --------------------------------------------------------- show password ---

def _mask_for(password):
    n = 8 + secrets.randbelow(9)
    if n == len(password):
        n = n + 1 if n < 16 else n - 1
    return "*" * n


def show_password(password):
    sys.stdout.write("Password: %s" % password)
    sys.stdout.flush()
    try:
        time.sleep(max(0.0, hide_delay()))
    except KeyboardInterrupt:
        pass
    sys.stdout.write("\r\033[2KPassword: %s\n" % _mask_for(password))
    sys.stdout.flush()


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
        key = read_hidden("Choose a master key: ")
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
    disarm_auto_lock()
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
    login = read_line_complete(
        "Login: ", [s.get("login", "") for s in vault.items])
    print_suggestion()
    password = read_hidden("Password: ")
    notes = read_notes()
    vault.add(name, url, login, password, notes, category)
    print("The new secret has been saved to the vault.")


EDIT_FIELDS = [
    ("c", "1", "category", "(c)ategory", ("cat", "categories")),
    ("n", "2", "name", "(n)ame", ("na",)),
    ("u", "3", "url", "(U)RL", ()),
    ("l", "4", "login", "(l)ogin", ()),
    ("p", "5", "password", "(p)assword", ("pw", "pass")),
    ("o", "6", "notes", "n(o)tes", ("note", "no", "t")),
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
            print_suggestion()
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


COPY_ACTIONS = [("l", "(l)ogin", "login"), ("p", "(p)assword", "password"),
                ("u", "(u)rl", "url")]


def item_view(vault, item):
    """Returns 'search' or 'menu'."""
    redraw = True
    while True:
        if redraw:
            clear_screen()
            render_table([item], vault)
            if item.get("notes"):
                print()
                print("Notes:")
                print(item["notes"])
            print()
        redraw = True
        copyable = [(key, label, field) for key, label, field in COPY_ACTIONS
                    if item.get(field)]
        actions = ["(e)dit", "(d)elete", "(s)earch", "(b)ack to vault"]
        actions += ["copy %s" % label for _, label, _ in copyable]
        if item.get("password"):
            actions.append("(o) show password")
        prompt = "Item actions [%s]: " % ", ".join(actions)
        try:
            choice = read_line(prompt).strip().lower()
        except KeyboardInterrupt:
            if clear_pending_now():
                redraw = False
                continue
            raise
        action = None
        for key, _, field in COPY_ACTIONS:
            if choice == key:
                action = field
        if action is not None:
            value = item.get(action) or ""
            if not value:
                print("There is nothing to copy: the %s is empty."
                      % FIELD_LABELS[action])
            else:
                try:
                    copy_with_countdown(FIELD_LABELS[action], value)
                except KeyboardInterrupt:
                    clear_pending_now()
            redraw = False
            continue
        if choice == "o":
            if item.get("password"):
                show_password(item["password"])
            else:
                print("There is no password to show.")
            redraw = False
            continue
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
        query = read_line_complete(
            "Enter a search query [(s)earch, (a)dd, (b)ack, (q)uit]: ",
            [s["name"] for s in vault.items])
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
            "(s)earch, (all) show all, (a)dd, (cat) categories, (l)ock, "
            "(q)uit: "
        ).strip().lower()
        if choice == "l":
            raise Locked("manual")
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


# ------------------------------------------------------------ auto-lock ---

def start_auto_lock():
    """Arm the inactivity lock (re-read the configured timeout)."""
    limit = auto_lock()
    _LOCK_LIMIT[0] = limit if limit > 0 else None
    _touch()
    if _LOCK_LIMIT[0] and not _HAS_ITIMER:
        _start_watch_thread()


def disarm_auto_lock():
    _LOCK_LIMIT[0] = None
    if _HAS_ITIMER:
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
        except ValueError:  # pragma: no cover - not the main thread
            pass


_WATCH_STARTED = [False]


def _start_watch_thread():  # pragma: no cover - platforms without SIGALRM
    """Fallback without SIGALRM: exit the program after the timeout."""
    if _WATCH_STARTED[0]:
        return
    _WATCH_STARTED[0] = True

    def watch():
        while True:
            limit = _LOCK_LIMIT[0]
            if limit:
                remaining = _LAST_ACTIVITY[0] + limit - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 1.0))
            else:
                time.sleep(1.0)
        sys.stdout.write("\nThe vault has been locked after %s seconds of "
                         "inactivity.\nGoodbye!\n" % _fmt_num(limit))
        sys.stdout.flush()
        try:
            handoff_pending()
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


def session(vault, cfg):
    """Main menu loop with locking and re-authentication."""
    while True:
        start_auto_lock()
        try:
            main_menu(vault)
            return
        except Locked as exc:
            disarm_auto_lock()
            vault = None
            if exc.args and exc.args[0] == "manual":
                print("The vault has been locked.")
            else:
                print()
                print("The vault has been locked after %s seconds of "
                      "inactivity." % _fmt_num(auto_lock()))
            print("Please re-enter your master key to unlock it.")
            sys.stdout.flush()
            vault = unlock(cfg)


# ------------------------------------------------------- import / export ---

FILE_FIELDS = ("name", "url", "login", "password", "notes", "category")


def _fmt_num(value):
    value = float(value)
    return str(int(value)) if value.is_integer() else str(value)


def export_vault(vault, path):
    records = []
    for s in vault.items:
        records.append({
            "name": s.get("name", "") or "",
            "url": s.get("url", "") or "",
            "login": s.get("login", "") or "",
            "password": s.get("password", "") or "",
            "notes": s.get("notes", "") or "",
            "category": vault.category_name(s.get("category")),
        })
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(records, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except OSError as exc:
        print("Error: could not write the export file %s (%s)."
              % (path, exc.strerror or exc))
        return 1
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    print("%d items have been exported to %s." % (len(records), path))
    return 0


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return json.dumps(value)
    return json.dumps(value, ensure_ascii=False)


def read_import_file(path):
    """Return a list of normalized records, or None after printing an error."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        reason = getattr(exc, "strerror", None) or str(exc)
        print("Error: could not open the import file %s (%s)." % (path, reason))
        return None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        print("Error: the import file %s is not valid JSON (%s)."
              % (path, exc))
        return None
    if not isinstance(data, list):
        print("Error: the import file %s must contain a JSON array of "
              "objects." % path)
        return None
    records = []
    for idx, elem in enumerate(data, 1):
        if not isinstance(elem, dict):
            print("Error: element %d of the import file %s is not a JSON "
                  "object. Nothing was imported." % (idx, path))
            return None
        records.append({f: _as_text(elem.get(f)) for f in FILE_FIELDS})
    return records


def import_records(vault, records):
    by_name = {}
    for c in vault.categories:
        by_name.setdefault(c["name"], c["id"])
    for rec in records:
        cat_name = rec["category"].strip()
        cid = None
        if cat_name:
            cid = by_name.get(cat_name)
            if cid is None:
                cid = vault.data["next_cat_id"]
                vault.data["next_cat_id"] = cid + 1
                vault.data["categories"].append({"id": cid, "name": cat_name})
                by_name[cat_name] = cid
        sid = vault.data["next_id"]
        vault.data["next_id"] = sid + 1
        vault.data["secrets"].append({
            "id": sid, "category": cid, "name": rec["name"],
            "url": rec["url"], "login": rec["login"],
            "password": rec["password"], "notes": rec["notes"],
        })
    vault.save()


def import_flow(vault, path):
    records = read_import_file(path)
    if records is None:
        return 1
    print("The following items will be imported from %s:" % path)
    if records:
        _print_table(["Name", "URL", "Login", "Category"],
                     [[r["name"], r["url"], r["login"], r["category"]]
                      for r in records])
    else:
        print("Empty!")
    print()
    if not ask_yes_no("Do you want to import these %d items?" % len(records)):
        print("Import cancelled. Nothing was changed.")
        return 0
    try:
        import_records(vault, records)
    except OSError as exc:
        print("Error: the vault could not be saved (%s). Nothing was "
              "imported." % (exc.strerror or exc))
        return 1
    print("%d items have been imported." % len(records))
    return 0


# ------------------------------------------------------------------- cli ---

class ArgError(Exception):
    pass


USAGE = ("usage: pwd_manager.py [-t SECONDS] [-p SECONDS] [-a SECONDS] "
         "[-v PATH] [-c PATH] [-i FILE | -x FILE] [-f FORMAT] [-e] [-k]")

SWITCHES = {"-e": "e", "-k": "k"}


def parse_args(argv):
    opts = {}
    flags = {"-t": "t", "-p": "p", "-a": "a", "-v": "v", "-c": "c",
             "-i": "i", "-x": "x", "-f": "f"}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            raise ArgError(None)
        key, val = None, None
        if arg in SWITCHES:
            opts[SWITCHES[arg]] = True
            i += 1
            continue
        if arg in flags:
            key = flags[arg]
            if i + 1 >= len(argv):
                raise ArgError("option %s requires a value" % arg)
            val = argv[i + 1]
            i += 2
        elif len(arg) > 2 and arg[:2] in flags:
            key, val = flags[arg[:2]], arg[2:]
            i += 1
        else:
            raise ArgError("unrecognized argument: %s" % arg)
        if key in ("t", "p", "a"):
            try:
                num = float(val)
                if num != num or num in (float("inf"), float("-inf")):
                    raise ValueError
            except ValueError:
                raise ArgError("option -%s expects a number, got '%s'"
                               % (key, val))
            val = int(num) if num.is_integer() else num
        elif val == "":
            raise ArgError("option -%s requires a non-empty value" % key)
        opts[key] = val
    return opts


def _prepare_path(path):
    path = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def apply_options(opts):
    global VAULT_FILE, CONFIG_FILE
    if "v" in opts:
        VAULT_FILE = _prepare_path(opts["v"])
    if "c" in opts:
        CONFIG_FILE = _prepare_path(opts["c"])
    os.makedirs(os.path.dirname(os.path.abspath(VAULT_FILE)), exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(CONFIG_FILE)), exist_ok=True)
    msgs = []
    if "t" in opts:
        _OVERRIDES["clipboard_ttl"] = opts["t"]
        msgs.append("Clipboard auto-clear timeout set to %s seconds."
                    % opts["t"])
    if "p" in opts:
        _OVERRIDES["hide_delay"] = opts["p"]
        msgs.append("Password hide delay set to %s seconds." % opts["p"])
    if "a" in opts:
        _OVERRIDES["auto_lock"] = opts["a"]
        msgs.append("Auto-lock timeout set to %s seconds." % opts["a"])
    persist_overrides()
    for m in msgs:
        print(m)


def run(argv=None):
    try:
        opts = parse_args(sys.argv[1:] if argv is None else argv)
    except ArgError as exc:
        if exc.args and exc.args[0]:
            print("Error: %s" % exc.args[0])
            print(USAGE)
            return 2
        print(USAGE)
        return 0
    if "i" in opts and "x" in opts:
        print("Error: import (-i) and export (-x) cannot be used together.")
        return 2
    actions = [f for f in ("i", "x", "e", "k") if f in opts]
    if len(actions) > 1:
        print("Error: the options %s cannot be used together."
              % ", ".join("-" + f for f in actions))
        return 2
    if "k" in opts:
        print_change_key_advice()
        return 0
    one_shot = "i" in opts or "x" in opts
    if one_shot:
        fmt = opts.get("f", "json")
        if fmt != "json":
            print("Error: unsupported file format '%s'. Only 'json' is "
                  "supported." % fmt)
            return 1
    try:
        apply_options(opts)
    except OSError as exc:
        print("Error: could not prepare the vault paths (%s)."
              % (exc.strerror or exc))
        return 1
    if "e" in opts:
        return erase_vault()
    if os.path.isfile(VAULT_FILE) and not os.path.isfile(CONFIG_FILE):
        print_missing_config()
        return 1
    if "i" in opts:
        print("Warning: importing will add items to your vault. Please back "
              "up your vault before importing.")
    if not os.path.isfile(VAULT_FILE):
        setup()
    if not os.path.isfile(CONFIG_FILE):
        print_missing_config()
        return 1
    try:
        cfg = load_config()
        if not cfg.get("salt"):
            raise ValueError("missing salt")
    except (OSError, ValueError, AttributeError):
        print("Error: the config file (%s) is unreadable or invalid."
              % CONFIG_FILE)
        return 1
    persist_overrides()
    vault = unlock(cfg)
    if "x" in opts:
        return export_vault(vault, opts["x"])
    if "i" in opts:
        return import_flow(vault, opts["i"])
    session(vault, cfg)
    return 0


def print_missing_config():
    print("Error: the vault file (%s) exists but its config file (%s) is "
          "missing. The config file is required to unlock the vault. Please "
          "restore the config file (e.g. from a backup) and try again."
          % (VAULT_FILE, CONFIG_FILE))


def print_change_key_advice():
    print("Changing the master key is not supported directly. To change it:")
    print("  1. Export the current vault to JSON:")
    print("       python pwd_manager.py -x vault_export.json")
    print("  2. Create a new vault with the desired master key (e.g. using "
          "new paths):")
    print("       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH")
    print("  3. Import the JSON file into the new vault:")
    print("       python pwd_manager.py -v NEW_VAULT_PATH -c NEW_CONFIG_PATH "
          "-i vault_export.json")
    print("Then securely delete the exported JSON file, as it contains your "
          "secrets in plain text.")


def erase_vault():
    print("Erase mode: this will permanently delete the vault file (%s) and "
          "its config file (%s)." % (VAULT_FILE, CONFIG_FILE))
    if not ask_yes_no("Are you sure you want to erase the vault?"):
        print("Erase cancelled. Nothing was deleted.")
        return 0
    errors = []
    for path in (VAULT_FILE, CONFIG_FILE):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            errors.append("%s (%s)" % (path, exc.strerror or exc))
    if errors:
        print("Error: could not delete: %s." % ", ".join(errors))
        return 1
    print("The vault and its config file have been deleted.")
    return 0


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--clear-clipboard-after":
        sys.exit(_clipboard_helper(sys.argv[2]))
    try:
        code = run()
    except Quit:
        print("Goodbye!")
        code = 0
    except KeyboardInterrupt:
        clear_pending_now()
        print("\nGoodbye!")
        code = 0
    finally:
        handoff_pending()
    sys.exit(code)


if __name__ == "__main__":
    main()
