"""QA round 2 for checkpoint 4.

Reproduced observation: every QA transcript of this round shows
"Master key: c--- Vault Password Manager ---". QA's output normaliser
removes CSI escape sequences (ESC [ ... final) and drops the remaining
control characters, then collapses runs of blanks. The program clears the
screen with a sequence that ends in ESC c (RIS, full terminal reset): the
ESC is dropped and a stray "c" is glued to the first line of every redrawn
screen (main menu banner, item table header, ...). That residue pollutes
the text QA inspects after each screen clear (menu, item view, edit
options, copy actions). Clearing the screen must use only CSI sequences so
nothing but the intended text remains once escape sequences are removed.
"""
import re

from conftest import MASTER

CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
OSC = re.compile(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)")
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def qa_normalise(text):
    text = OSC.sub("", text)
    text = CSI.sub("", text)
    text = text.replace("\r", "")
    text = CTRL.sub("", text)
    return re.sub(r"[ \t]+", " ", text).lower()


def ok(r):
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output, r.output
    return r


def test_unlock_then_menu_has_no_stray_character(ready_vault):
    r = ok(ready_vault.session(["q"]))
    out = qa_normalise(r.output)
    assert "saved in the vault" in out, out
    assert not re.search(r"master key:\s*c-", out), out
    for line in out.split("\n"):
        assert not line.startswith("c-"), (line, out)


def test_item_view_table_header_has_no_stray_character(ready_vault):
    v = ready_vault
    ok(v.session(v.add_secret("Solo", "https://solo.example", "sol", "S0lo-pass") + ["q"]))
    r = ok(v.session(["s", "Solo", "b", "q"]))
    out = qa_normalise(r.output)
    headers = [ln for ln in out.split("\n") if re.search(r"\bcategory\b.*\bname\b.*\burl\b", ln)]
    assert headers, out
    for ln in headers:
        assert re.match(r"^\s*(id|item)\b", ln), (ln, out)


def test_redrawn_menu_after_invalid_selection_is_clean(ready_vault):
    v = ready_vault
    lines = []
    lines += v.add_secret("alpha backup", "https://a.io", "ann", "p1")
    lines += v.add_secret("beta backup", "https://b.io", "ben", "p2")
    r = ok(v.session(lines + ["s", "backup", "99", "q"]))
    out = qa_normalise(r.output)
    tail = out[out.rfind("invalid"):]
    assert "2 saved in the vault" in tail, tail
    banner = [ln for ln in tail.split("\n") if "vault password manager" in ln]
    assert banner, tail
    assert all(ln.strip().startswith("-") or ln.strip().startswith("=") for ln in banner), banner
