"""Acceptance tests for checkpoint 5: auto-lock, manual lock, erase mode,
change-master-key advisory and the startup integrity guard."""
import re
import subprocess
import sys
import threading
import time

import pytest

from conftest import MASTER, PROGRAM, Result, add_input
from cp3_support import program_env

MENU = "saved in the vault"
BANNER_TEXT = "Vault Password Manager"
YN_MARKER = re.compile(r"\[\s*y\s*/\s*n\s*\]", re.I)
MASTER_PROMPT = re.compile(r"master key", re.I)


def run_args(vault, args, stdin_text, timeout=60):
    env = program_env(vault.home, vault.clipboard)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *[str(a) for a in args]],
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(vault.home),
        timeout=timeout,
        start_new_session=True,
    )
    return Result(proc)


class Live:
    """Program with stdin kept open, so the test can stay idle at a prompt."""

    def __init__(self, vault, args=()):
        env = program_env(vault.home, vault.clipboard)
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *[str(a) for a in args]],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=str(vault.home),
            start_new_session=True,
        )
        self._chunks = []
        self._lock = threading.Lock()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self):
        while True:
            data = self.proc.stdout.read1(4096)
            if not data:
                return
            with self._lock:
                self._chunks.append(data)

    @property
    def output(self):
        with self._lock:
            return b"".join(self._chunks).decode("utf-8", "replace")

    def send(self, text):
        try:
            self.proc.stdin.write(text.encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def wait_count(self, pattern, count, timeout=30):
        rx = re.compile(pattern, re.I)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if len(rx.findall(self.output)) >= count:
                return True
            if self.proc.poll() is not None:
                self._reader.join(2)
                return len(rx.findall(self.output)) >= count
            time.sleep(0.05)
        return False

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(30)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
        self._reader.join(5)
        return self.output


@pytest.fixture
def one_secret(ready_vault):
    r = ready_vault.session(add_input("alpha", "https://alpha.example.com", "alice", "pw-alpha"))
    assert "1 saved in the vault" in r.output, r
    return ready_vault


def menu_lines(output):
    """Lines printed right after the first main-menu header, up to the prompt."""
    idx = output.index(MENU)
    tail = output[idx:]
    end = tail.find(">")
    return tail if end < 0 else tail[:end]


def relock_segment(output):
    """Output after the first main menu and up to the second one."""
    first = output.index(MENU)
    second = output.find(MENU, first + len(MENU))
    return output[first + len(MENU):] if second < 0 else output[first + len(MENU):second]


# ---------------------------------------------------------------- manual lock


def test_menu_advertises_lock_command(one_secret):
    r = one_secret.session("")
    seg = menu_lines(r.output).lower()
    assert "lock" in seg, r
    assert re.search(r"[\[(]l[\])]", seg), r


@pytest.mark.parametrize("cmd", ["l", "L"])
def test_lock_command_requires_reauth_and_returns_to_menu(one_secret, cmd):
    r = one_secret.run(f"{MASTER}\n{cmd}\n{MASTER}\nq\nq\n")
    assert r.output.count(MENU) >= 2, r
    seg = relock_segment(r.output)
    assert "lock" in seg.lower(), r
    assert MASTER_PROMPT.search(seg), r
    assert BANNER_TEXT in seg, r
    assert "Unknown command" not in r.output, r
    assert "Traceback" not in r.output, r


def test_lock_command_shows_banner_before_master_prompt(one_secret):
    r = one_secret.run(f"{MASTER}\nl\n{MASTER}\nq\n")
    seg = relock_segment(r.output)
    banner = seg.find(BANNER_TEXT)
    prompts = [m.start() for m in MASTER_PROMPT.finditer(seg)]
    assert banner >= 0 and prompts, r
    assert any(p > banner for p in prompts), r


def test_lock_then_wrong_key_then_right_key_returns_to_menu(one_secret):
    r = one_secret.run(f"{MASTER}\nl\nwrong-key-1\n{MASTER}\nall\nb\nq\nq\n")
    assert r.output.count(MENU) >= 2, r
    after = relock_segment(r.output)
    assert "wrong" in after.lower() or "attempt" in after.lower(), r
    assert "alice" in r.output.split(MENU, 2)[-1], r


def test_lock_then_two_failures_then_success(one_secret):
    r = one_secret.run(f"{MASTER}\nl\nwrong-key-1\nwrong-key-2\n{MASTER}\nq\nq\n")
    assert r.output.count(MENU) == 2, r
    assert "Unknown command" not in r.output, r
    assert len(re.findall(r"wrong master key", r.output, re.I)) == 2, r
    assert "Traceback" not in r.output, r


def test_lock_then_three_failures_locks_out(one_secret):
    r = one_secret.run(
        f"{MASTER}\nl\nwrong-key-1\nwrong-key-2\nwrong-key-3\n{MASTER}\nq\nq\n"
    )
    assert r.output.count(MENU) == 1, r
    tail = relock_segment(r.output).lower()
    assert "lock" in tail, r
    assert "Traceback" not in r.output, r


def test_lock_does_not_lose_data(one_secret):
    r = one_secret.run(f"{MASTER}\nl\n{MASTER}\nq\n")
    assert r.output.count("1 saved in the vault") == 2, r
    assert "Unknown command" not in r.output, r
    r2 = one_secret.session("all\nb\n")
    assert "alice" in r2.output, r2


# ---------------------------------------------------------------- auto lock


def test_auto_lock_when_idle_at_menu_without_further_input(one_secret):
    live = Live(one_secret, ["-a", "2"])
    try:
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 1), live.output
        # stay idle: the program must lock and prompt for the key on its own
        assert live.wait_count(r"master key", 2, timeout=30), live.output
        seg = relock_segment(live.output)
        assert "lock" in seg.lower(), live.output
        assert BANNER_TEXT in seg, live.output
        assert MENU not in live.output.split(MENU, 1)[1], live.output
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 2), live.output
        live.send("q\n")
    finally:
        out = live.close()
    assert "Traceback" not in out, out


def test_auto_lock_uses_configured_value_from_a_flag(one_secret):
    live = Live(one_secret, ["-a", "600"])
    try:
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 1), live.output
        time.sleep(4)
        assert len(MASTER_PROMPT.findall(live.output)) == 1, live.output
        live.send("q\n")
    finally:
        out = live.close()
    assert "Traceback" not in out, out


def test_auto_lock_value_persists_to_next_run(one_secret):
    r = run_args(one_secret, ["-a", "2"], f"{MASTER}\nq\n")
    assert MENU in r.output, r
    live = Live(one_secret)
    try:
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 1), live.output
        assert live.wait_count(r"master key", 2, timeout=30), live.output
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 2), live.output
        live.send("q\n")
    finally:
        out = live.close()
    assert "Traceback" not in out, out


def test_auto_lock_three_failures_exits(one_secret):
    live = Live(one_secret, ["-a", "2"])
    try:
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 1), live.output
        assert live.wait_count(r"master key", 2, timeout=30), live.output
        live.send("wrong-key-1\nwrong-key-2\nwrong-key-3\n")
        live.proc.wait(30)
    finally:
        out = live.close()
    assert out.count(MENU) == 1, out
    assert "Traceback" not in out, out


def test_activity_resets_inactivity_timer(one_secret):
    live = Live(one_secret, ["-a", "6"])
    try:
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 1), live.output
        # interact every ~2s for ~8s total: more than the timeout overall,
        # but never idle long enough to lock
        for i in range(4):
            time.sleep(2)
            live.send("zz\n")
            assert live.wait_count(MENU, i + 2), live.output
        assert len(MASTER_PROMPT.findall(live.output)) == 1, live.output
        live.send("q\n")
    finally:
        out = live.close()
    assert "Traceback" not in out, out


def test_timer_resets_after_reauth(one_secret):
    live = Live(one_secret, ["-a", "3"])
    try:
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 1), live.output
        assert live.wait_count(r"master key", 2, timeout=30), live.output
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 2), live.output
        live.send("zz\n")
        assert live.wait_count(MENU, 3), live.output
        assert len(MASTER_PROMPT.findall(live.output)) == 2, live.output
        # and it locks again after another idle period
        assert live.wait_count(r"master key", 3, timeout=30), live.output
        live.send(f"{MASTER}\n")
        assert live.wait_count(MENU, 4), live.output
        live.send("q\n")
    finally:
        out = live.close()
    assert "Traceback" not in out, out


# ---------------------------------------------------------------- erase


def default_files(vault):
    return vault.dir / "vault.dat", vault.dir / "config.json"


def test_erase_yes_deletes_vault_and_config(ready_vault):
    payload, config = default_files(ready_vault)
    assert payload.exists() and config.exists()
    r = run_args(ready_vault, ["-e"], "y\n")
    assert YN_MARKER.search(r.output), r
    assert not payload.exists(), r
    assert not config.exists(), r
    after = r.output[YN_MARKER.search(r.output).end():].lower()
    assert re.search(r"delet|eras|remov", after), r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r


def test_erase_does_not_ask_for_master_key(ready_vault):
    r = run_args(ready_vault, ["-e"], "y\n")
    assert "master key:" not in r.output.lower(), r
    payload, config = default_files(ready_vault)
    assert not payload.exists() and not config.exists(), r


def test_erase_uppercase_yes(ready_vault):
    payload, config = default_files(ready_vault)
    r = run_args(ready_vault, ["-e"], "Y\n")
    assert not payload.exists() and not config.exists(), r


@pytest.mark.parametrize("answer", ["\n", "n\n", "N\n"])
def test_erase_default_and_no_keep_files(ready_vault, answer):
    payload, config = default_files(ready_vault)
    before = (payload.read_bytes(), config.read_bytes())
    r = run_args(ready_vault, ["-e"], answer + "y\n")
    assert YN_MARKER.search(r.output), r
    assert len(YN_MARKER.findall(r.output)) == 1, r
    assert (payload.read_bytes(), config.read_bytes()) == before, r
    assert MENU not in r.output, r
    assert "Traceback" not in r.output, r
    r2 = ready_vault.session("")
    assert "0 saved in the vault" in r2.output, r2


def test_erase_invalid_answer_reprompts_then_no(ready_vault):
    payload, config = default_files(ready_vault)
    r = run_args(ready_vault, ["-e"], "maybe\nyes please\nn\ny\n")
    assert len(YN_MARKER.findall(r.output)) == 3, r
    assert payload.exists() and config.exists(), r


def test_erase_invalid_answer_reprompts_then_yes(ready_vault):
    payload, config = default_files(ready_vault)
    r = run_args(ready_vault, ["-e"], "x\ny\n")
    assert len(YN_MARKER.findall(r.output)) == 2, r
    assert not payload.exists() and not config.exists(), r


def test_erase_with_custom_paths_only_touches_those(vault, tmp_path):
    vault.setup()
    default_payload, default_config = default_files(vault)
    custom_payload = tmp_path / "custom" / "my.vault"
    custom_config = tmp_path / "custom" / "my.conf"
    r = run_args(vault, ["-v", custom_payload, "-c", custom_config], f"{MASTER}\n{MASTER}\n")
    assert custom_payload.exists() and custom_config.exists(), r
    r = run_args(vault, ["-e", "-v", custom_payload, "-c", custom_config], "y\n")
    assert YN_MARKER.search(r.output), r
    assert not custom_payload.exists(), r
    assert not custom_config.exists(), r
    assert default_payload.exists() and default_config.exists(), r


def test_erase_with_custom_paths_no_keeps_them(vault, tmp_path):
    custom_payload = tmp_path / "custom" / "my.vault"
    custom_config = tmp_path / "custom" / "my.conf"
    run_args(vault, ["-v", custom_payload, "-c", custom_config], f"{MASTER}\n{MASTER}\n")
    assert custom_payload.exists() and custom_config.exists()
    r = run_args(vault, ["-e", "-v", custom_payload, "-c", custom_config], "\n")
    assert YN_MARKER.search(r.output), r
    assert custom_payload.exists() and custom_config.exists(), r


def test_after_erase_next_run_creates_new_vault(ready_vault):
    run_args(ready_vault, ["-e"], "y\n")
    r = ready_vault.run("new-master-key\nnew-master-key\n")
    assert "created" in r.output.lower(), r
    r2 = ready_vault.run("new-master-key\nq\n")
    assert "0 saved in the vault" in r2.output, r2


# ---------------------------------------------------------------- change key advisory


def test_change_key_flag_prints_guidance_and_exits(one_secret):
    payload, config = default_files(one_secret)
    before = (payload.read_bytes(), config.read_bytes())
    r = run_args(one_secret, ["-k"], f"{MASTER}\nq\n")
    low = r.output.lower()
    assert "export" in low, r
    assert "import" in low, r
    assert "json" in low, r
    assert "new" in low and "vault" in low, r
    assert MENU not in r.output, r
    assert (payload.read_bytes(), config.read_bytes()) == before, r
    assert "Traceback" not in r.output, r


def test_change_key_flag_does_not_prompt_for_master_key(one_secret):
    r = run_args(one_secret, ["-k"], "")
    assert "export" in r.output.lower(), r
    assert "usage" not in r.output.lower(), r
    assert "master key:" not in r.output.lower(), r
    assert "wrong master key" not in r.output.lower(), r
    assert "Traceback" not in r.output, r


def test_change_key_guidance_order(one_secret):
    r = run_args(one_secret, ["-k"], "")
    low = r.output.lower()
    exp = low.find("export")
    imp = low.rfind("import")
    assert 0 <= exp < imp, r


# ---------------------------------------------------------------- integrity guard


def test_missing_config_with_existing_vault_errors(ready_vault):
    payload, config = default_files(ready_vault)
    config.unlink()
    r = ready_vault.run(f"{MASTER}\nq\n")
    assert r.returncode != 0, r
    low = r.output.lower()
    assert "config" in low, r
    assert "restore" in low, r
    assert MENU not in r.output, r
    assert payload.exists(), r


def test_missing_custom_config_with_existing_custom_vault_errors(vault, tmp_path):
    custom_payload = tmp_path / "c" / "v.dat"
    custom_config = tmp_path / "c" / "conf.json"
    run_args(vault, ["-v", custom_payload, "-c", custom_config], f"{MASTER}\n{MASTER}\n")
    custom_config.unlink()
    r = run_args(vault, ["-v", custom_payload, "-c", custom_config], f"{MASTER}\nq\n")
    assert r.returncode != 0, r
    low = r.output.lower()
    assert "config" in low and "restore" in low, r
    assert MENU not in r.output, r
