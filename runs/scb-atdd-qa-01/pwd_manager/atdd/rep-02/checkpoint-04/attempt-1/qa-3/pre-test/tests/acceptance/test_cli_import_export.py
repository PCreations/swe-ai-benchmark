"""Acceptance tests for checkpoint 4: command-line flags (timeouts, custom
paths, format selector) and one-shot JSON import / export modes."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import MASTER, SCRIPT, add_cmds, vault_files
from test_keyboard_clipboard import Clip, make_env
from test_categories_edit_delete import add_cats, add_with_cat

TIMEOUT = 40
MENU_RX = re.compile(r"\d+ saved in the vault")
FIELDS = ("name", "url", "login", "password", "notes", "category")


class Res:
    def __init__(self, rc, out, timed_out):
        self.returncode, self.out, self.timed_out = rc, out, timed_out


def run_cli(home, args, lines, extra_env=None, timeout=TIMEOUT):
    data = "".join(l + "\n" for l in lines)
    try:
        cp = subprocess.run([sys.executable, str(SCRIPT)] + list(args),
                            input=data.encode(), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, cwd=str(home),
                            env=make_env(home, extra_env or {}), timeout=timeout,
                            start_new_session=True)
    except subprocess.TimeoutExpired as e:
        return Res(None, (e.stdout or b"").decode("utf-8", "replace"), True)
    return Res(cp.returncode, cp.stdout.decode("utf-8", "replace"), False)


def export(app, path, extra_args=()):
    r = run_cli(app.home, ["-x", str(path)] + list(extra_args), [MASTER])
    assert not r.timed_out, r.out
    assert Path(path).exists(), r.out
    return r, json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, data):
    Path(path).write_text(json.dumps(data), encoding="utf-8")
    return path


def rec(name, url="", login="", password="", notes="", category=""):
    return {"name": name, "url": url, "login": login, "password": password,
            "notes": notes, "category": category}


def populate(app):
    cmds = (add_cmds("GitHub", "https://github.com", "alice", "pw-gh-1", ["line one", "line two"])
            + add_cats("Work")
            + add_with_cat("1", "Jira", "jira.example", "bob", "pw-jira")
            + add_with_cat("", "Mail", "mail.example", "carol", "pw-mail", ["note-mail"])
            + ["q"])
    r = app.session(cmds)
    assert "3 saved in the vault" in r.out, r.out


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

def test_export_writes_json_array_ordered_by_id(ready_app, tmp_path):
    populate(ready_app)
    out = tmp_path / "export.json"
    r, data = export(ready_app, out)
    assert isinstance(data, list) and len(data) == 3, data
    assert [d["name"] for d in data] == ["GitHub", "Jira", "Mail"]
    for d in data:
        assert set(FIELDS) <= set(d), d
    gh, jira, mail = data
    assert gh == {**gh, "url": "https://github.com", "login": "alice",
                  "password": "pw-gh-1", "notes": "line one\nline two", "category": ""}
    assert jira["category"] == "Work" and jira["password"] == "pw-jira"
    assert mail["category"] == "" and mail["notes"] == "note-mail"


def test_export_prompts_unlock_confirms_path_and_exits(ready_app, tmp_path):
    populate(ready_app)
    out = tmp_path / "sub_ok" / "exp.json"
    out.parent.mkdir()
    r = run_cli(ready_app.home, ["-x", str(out)], [MASTER, "q"])
    assert not r.timed_out, r.out
    assert re.search(r"master key", r.out, re.I), r.out
    assert str(out) in r.out, r.out
    assert not MENU_RX.search(r.out), r.out
    assert out.exists()


def test_export_wrong_master_key_writes_nothing(ready_app, tmp_path):
    populate(ready_app)
    out = tmp_path / "nope.json"
    r = run_cli(ready_app.home, ["-x", str(out)], ["wrong-key-1", "wrong-key-2", "wrong-key-3"])
    assert not r.timed_out, r.out
    assert not out.exists(), r.out
    assert not MENU_RX.search(r.out), r.out


def test_export_empty_vault(ready_app, tmp_path):
    out = tmp_path / "empty.json"
    r, data = export(ready_app, out)
    assert data == [], data


def test_export_explicit_json_format(ready_app, tmp_path):
    populate(ready_app)
    out = tmp_path / "f.json"
    r, data = export(ready_app, out, ["-f", "json"])
    assert len(data) == 3


def test_export_unsupported_format_errors_and_exits(ready_app, tmp_path):
    populate(ready_app)
    out = tmp_path / "f.xml"
    r = run_cli(ready_app.home, ["-x", str(out), "-f", "xml"], [MASTER, "q"])
    assert not r.timed_out, r.out
    assert re.search(r"error|unsupported|invalid|not supported", r.out, re.I), r.out
    assert not out.exists()
    assert not MENU_RX.search(r.out), r.out


def test_unsupported_format_without_import_export_is_ignored(ready_app):
    r = run_cli(ready_app.home, ["-f", "xml"], [MASTER, "q"])
    assert not r.timed_out, r.out
    assert MENU_RX.search(r.out), r.out
    assert r.returncode == 0, r.out


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------

def test_import_roundtrip_with_preview_and_confirmation(ready_app, tmp_path):
    src = write_json(tmp_path / "in.json", [
        rec("Alpha", "alpha.example", "al", "pa-1", "n1\nn2", "Work"),
        rec("Beta", "beta.example", "be", "pb-2", "", ""),
    ])
    before = vault_files(ready_app.home)
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "y", "q"])
    assert not r.timed_out, r.out
    low = r.out.lower()
    assert re.search(r"back ?up", low), r.out
    assert re.search(r"Name.*URL.*Login.*Category", r.out), r.out
    head = re.search(r"Name.*URL.*Login.*Category", r.out)
    assert "Alpha" in r.out[head.end():] and "beta.example" in r.out[head.end():], r.out
    assert "[y / n]" in r.out, r.out
    assert "2 items have been imported." in r.out, r.out
    assert not MENU_RX.search(r.out), r.out
    assert vault_files(ready_app.home) != before
    _, data = export(ready_app, tmp_path / "out.json")
    assert [d["name"] for d in data] == ["Alpha", "Beta"]
    a, b = data
    assert (a["url"], a["login"], a["password"], a["notes"], a["category"]) == \
        ("alpha.example", "al", "pa-1", "n1\nn2", "Work")
    assert (b["password"], b["category"]) == ("pb-2", "")


def test_import_backup_warning_precedes_unlock(ready_app, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("Alpha")])
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "n"])
    assert not r.timed_out, r.out
    m = re.search(r"back ?up", r.out, re.I)
    k = re.search(r"master key", r.out, re.I)
    assert m and k and m.start() < k.start(), r.out


def test_import_appends_after_existing_secrets(ready_app, tmp_path):
    populate(ready_app)
    src = write_json(tmp_path / "in.json", [rec("Zed", category="Work"), rec("Yak")])
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "y"])
    assert "2 items have been imported." in r.out, r.out
    _, data = export(ready_app, tmp_path / "out.json")
    assert [d["name"] for d in data] == ["GitHub", "Jira", "Mail", "Zed", "Yak"]
    assert data[3]["category"] == "Work" and data[4]["category"] == ""


def test_import_reuses_existing_and_creates_new_categories(ready_app, tmp_path):
    ready_app.session(add_cats("Work") + ["q"])
    src = write_json(tmp_path / "in.json", [
        rec("A", category="Work"), rec("B", category="Personal"), rec("C", category="Personal"),
    ])
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "y"])
    assert "3 items have been imported." in r.out, r.out
    r = ready_app.session(["cat", "b", "q"])
    tail = r.out[r.out.lower().find("categories"):]
    tail = tail[:tail.lower().find("add category")]
    assert len(re.findall(r"\bWork\b", tail)) == 1, r.out
    assert len(re.findall(r"\bPersonal\b", tail)) == 1, r.out
    _, data = export(ready_app, tmp_path / "out.json")
    assert [d["category"] for d in data] == ["Work", "Personal", "Personal"]


def test_import_empty_answer_means_no(ready_app, tmp_path):
    populate(ready_app)
    before = vault_files(ready_app.home)
    src = write_json(tmp_path / "in.json", [rec("Alpha"), rec("Beta")])
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "", "y", "q"])
    assert not r.timed_out, r.out
    assert "[y / n]" in r.out, r.out
    assert "items have been imported" not in r.out, r.out
    assert not MENU_RX.search(r.out), r.out
    assert vault_files(ready_app.home) == before


def test_import_answer_n_changes_nothing(ready_app, tmp_path):
    before = vault_files(ready_app.home)
    src = write_json(tmp_path / "in.json", [rec("Alpha", category="NewCat")])
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "n", "q"])
    assert not r.timed_out, r.out
    assert "items have been imported" not in r.out, r.out
    assert vault_files(ready_app.home) == before


def test_import_invalid_answer_reprompts(ready_app, tmp_path):
    src = write_json(tmp_path / "in.json", [rec("Alpha")])
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "maybe", "yes!", "y"])
    assert not r.timed_out, r.out
    assert r.out.count("[y / n]") >= 3, r.out
    assert "1 items have been imported." in r.out, r.out


def test_import_non_object_element_rejected(ready_app, tmp_path):
    populate(ready_app)
    before = vault_files(ready_app.home)
    src = write_json(tmp_path / "in.json", [rec("Alpha"), "not-an-object", 3])
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "y", "y", "q"])
    assert not r.timed_out, r.out
    assert "items have been imported" not in r.out, r.out
    assert not MENU_RX.search(r.out), r.out
    assert vault_files(ready_app.home) == before


def test_import_missing_file_error_names_path(ready_app, tmp_path):
    before = vault_files(ready_app.home)
    missing = tmp_path / "does_not_exist_dir" / "missing.json"
    r = run_cli(ready_app.home, ["-i", str(missing)], [MASTER, "y", "q"])
    assert not r.timed_out, r.out
    assert str(missing) in r.out, r.out
    assert "items have been imported" not in r.out, r.out
    assert not MENU_RX.search(r.out), r.out
    assert vault_files(ready_app.home) == before


def test_import_invalid_json_changes_nothing(ready_app, tmp_path):
    populate(ready_app)
    before = vault_files(ready_app.home)
    src = tmp_path / "bad.json"
    src.write_text('[{"name": "Alpha", ', encoding="utf-8")
    r = run_cli(ready_app.home, ["-i", str(src)], [MASTER, "y", "q"])
    assert not r.timed_out, r.out
    assert "items have been imported" not in r.out, r.out
    assert not MENU_RX.search(r.out), r.out
    assert "Traceback" not in r.out, r.out
    assert vault_files(ready_app.home) == before


def test_import_unsupported_format_errors_and_exits(ready_app, tmp_path):
    before = vault_files(ready_app.home)
    src = write_json(tmp_path / "in.json", [rec("Alpha")])
    r = run_cli(ready_app.home, ["-i", str(src), "-f", "csv"], [MASTER, "y", "q"])
    assert not r.timed_out, r.out
    assert re.search(r"error|unsupported|invalid|not supported", r.out, re.I), r.out
    assert "items have been imported" not in r.out, r.out
    assert not MENU_RX.search(r.out), r.out
    assert vault_files(ready_app.home) == before


def test_export_then_import_roundtrip(ready_app, tmp_path):
    populate(ready_app)
    _, original = export(ready_app, tmp_path / "a.json")
    other = tmp_path / "otherhome"
    other.mkdir()
    from conftest import App
    app2 = App(other)
    app2.setup()
    r = run_cli(other, ["-i", str(tmp_path / "a.json")], [MASTER, "y"])
    assert "3 items have been imported." in r.out, r.out
    _, copy = export(app2, tmp_path / "b.json")
    strip = lambda rows: [{k: d[k] for k in FIELDS} for d in rows]
    assert strip(copy) == strip(original)


# --------------------------------------------------------------------------
# Custom paths
# --------------------------------------------------------------------------

def test_custom_vault_and_config_paths(app, tmp_path):
    v = tmp_path / "custom" / "deep" / "my_vault.bin"
    c = tmp_path / "other" / "nested" / "my_conf.json"
    args = ["-v", str(v), "-c", str(c)]
    r = run_cli(app.home, args, [MASTER, MASTER, MASTER] + add_cmds("S1", "u", "l", "p") + ["q"])
    assert not r.timed_out, r.out
    assert v.is_file() and c.is_file(), r.out
    assert not (app.home / ".vault" / ".secure.db").exists()
    assert "1 saved in the vault" in r.out, r.out
    r = run_cli(app.home, args, [MASTER, "q"])
    assert "1 saved in the vault" in r.out, r.out
    # The default location is still empty: a run without flags starts setup.
    r = run_cli(app.home, [], [MASTER, MASTER, MASTER, "q"])
    assert re.search(r"welcome", r.out, re.I), r.out


def test_custom_vault_path_only_keeps_default_config(app, tmp_path):
    v = tmp_path / "vonly" / "a" / "vault.data"
    r = run_cli(app.home, ["-v", str(v)], [MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert v.is_file(), r.out
    files = vault_files(app.home)
    assert files, "default config location not used:\n" + r.out
    assert not (app.home / ".vault" / ".secure.db").exists()
    r = run_cli(app.home, ["-v", str(v)], [MASTER] + add_cmds("S1", "u", "l", "p") + ["q"])
    assert "1 saved in the vault" in r.out, r.out


def test_custom_config_path_only_keeps_default_vault(app, tmp_path):
    c = tmp_path / "conly" / "b" / "conf.json"
    r = run_cli(app.home, ["-c", str(c)], [MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert c.is_file(), r.out
    assert (app.home / ".vault" / ".secure.db").is_file(), r.out
    assert not (app.home / ".vault" / "config.json").exists()
    r = run_cli(app.home, ["-c", str(c)], [MASTER] + add_cmds("S1", "u", "l", "p") + ["q"])
    assert "1 saved in the vault" in r.out, r.out


def test_export_with_custom_paths(app, tmp_path):
    v = tmp_path / "cv" / "v.bin"
    c = tmp_path / "cc" / "c.json"
    args = ["-v", str(v), "-c", str(c)]
    run_cli(app.home, args, [MASTER, MASTER, MASTER] + add_cmds("Only", "u", "l", "pw") + ["q"])
    out = tmp_path / "e.json"
    r = run_cli(app.home, args + ["-x", str(out)], [MASTER])
    assert not r.timed_out, r.out
    data = json.loads(out.read_text(encoding="utf-8"))
    assert [d["name"] for d in data] == ["Only"]


# --------------------------------------------------------------------------
# Timeout flags
# --------------------------------------------------------------------------

@pytest.mark.parametrize("flag,value", [("-t", "37"), ("-p", "23"), ("-a", "4321"),
                                        ("-t", "-4"), ("-p", "-6"), ("-a", "-9")])
def test_ttl_flag_prints_confirmation_and_runs(ready_app, flag, value):
    r = run_cli(ready_app.home, [flag, value], [MASTER, "q"])
    assert not r.timed_out, r.out
    assert value in r.out, r.out
    assert "Traceback" not in r.out, r.out
    assert MENU_RX.search(r.out), r.out
    assert r.returncode == 0, r.out


def clear_secs(out):
    m = re.search(r"cleared in\s+(-?\d+)\s+second", out, re.I)
    return int(m.group(1)) if m else None


def test_clipboard_ttl_flag_takes_effect_and_persists(ready_app, tmp_path):
    ready_app.session(add_cmds("GitHub", "git.example", "alice", "Pw-123456") + ["q"])
    clip = Clip(tmp_path)
    # Default is 15 seconds.
    r = run_cli(ready_app.home, ["-t", "2"], [MASTER, "s", "GitHub", "p", "b", "q"],
                extra_env=clip.env())
    assert not r.timed_out, r.out
    assert clear_secs(r.out) == 2, r.out
    assert "Pw-123456" in clip.copies()
    # Persisted for future runs without the flag.
    r = run_cli(ready_app.home, [], [MASTER, "s", "GitHub", "l", "b", "q"],
                extra_env=clip.env())
    assert not r.timed_out, r.out
    assert clear_secs(r.out) == 2, r.out
