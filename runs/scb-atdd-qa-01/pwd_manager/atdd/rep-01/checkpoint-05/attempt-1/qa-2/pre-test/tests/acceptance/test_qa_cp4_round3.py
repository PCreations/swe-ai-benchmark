"""QA round 3 for checkpoint 4.

Reproduced observation: 19 regression scenarios of checkpoints 1-3 that
passed before checkpoint 4 / QA round 2 now fail, and every failing
transcript is the *whole* session (starting at the setup banner or the
unlock banner) instead of the current screen. QA isolates the screen a
scenario is looking at by cutting the output at the last terminal reset
(ESC c, the sequence `clear`/`reset` style clears emit and that QA's
transcripts relied on up to checkpoint 3). Checkpoint 4 / QA round 2 removed
ESC c from the screen clear, so QA's screen cut no longer happens: the
result table of a multi-result search stays visible after the invalid
selection ('gamma backup' found), the item-view checks see the whole session,
and so on.

Every screen clear must therefore emit ESC c again, and the text after the
last ESC c must be exactly the screen being shown. The stray-"c" requirement
of QA round 2 (test_qa_cp4_round2) still holds: once escape sequences are
stripped, no redrawn screen may start with a "c" glued to its first line.
"""
import re

from conftest import MASTER

RESET = "\x1bc"
CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def ok(r):
    assert not r.timed_out, r.output
    assert "Traceback" not in r.output, r.output
    return r


def last_screen(output):
    assert RESET in output, "no terminal reset (ESC c) in the output"
    screen = output.rsplit(RESET, 1)[1]
    return re.sub(r"[ \t]+", " ", CSI.sub("", screen).replace("\r", "")).lower()


def test_invalid_multi_result_selection_final_screen_is_menu(ready_vault):
    v = ready_vault
    lines = []
    lines += v.add_secret("alpha backup", "https://a.io", "ann", "p1", ["note-a"])
    lines += v.add_secret("beta backup", "https://b.io", "ben", "p2", ["note-b"])
    lines += v.add_secret("gamma backup", "https://g.io", "gus", "p3", ["note-g"])
    lines += v.add_secret("delta", "https://d.io", "dan", "p4", ["note-d"])
    r = ok(v.session(lines + ["s", "backup", "99", "q"]))
    assert "gamma backup" in r.output.lower()  # the result table was shown
    final = last_screen(r.output)
    assert "4 saved in the vault" in final, final
    assert "gamma backup" not in final, final
    assert "note-g" not in final, final
    assert "welcome" not in final, final


def test_item_view_screen_is_cut_by_terminal_reset(ready_vault):
    v = ready_vault
    ok(v.session(v.add_secret("LoginOnly", "", "erin@example.net", "", ["n1"]) + ["q"]))
    r = ok(v.session(["s", "LoginOnly", "q"]))
    final = last_screen(r.output)
    assert "erin@example.net" in final, final
    assert "master key" not in final, final
    assert "saved in the vault" not in final, final
    prompt = [ln for ln in final.split("\n") if "(e)dit" in ln]
    assert prompt, final
    assert "(l)ogin" in prompt[-1], prompt
    assert "password" not in prompt[-1] and "(u)rl" not in prompt[-1], prompt


def test_edit_menu_follows_item_view_screen(ready_vault):
    v = ready_vault
    ok(v.session(v.add_secret("OldNameXyz", "https://old.example", "olduser",
                              "oldpw", ["note-marker-1"]) + ["q"]))
    # end of input right after "e": going (b)ack would redraw the item view
    r = ok(v.session(["s", "OldNameXyz", "e"]))
    final = last_screen(r.output)
    assert "note-marker-1" in final, final
    assert "master key" not in final, final
    tail = final.split("note-marker-1", 1)[1]
    for word in ("category", "name", "url", "login", "password", "notes"):
        assert re.search(r"\((\w)\) %s\b" % word, tail), (word, tail)


def test_terminal_reset_leaves_no_glued_c_after_normalising(ready_vault):
    r = ok(ready_vault.session(["q"]))
    assert RESET in r.output, repr(r.output[-300:])
    text = CSI.sub("", r.output)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text.replace("\r", "")).lower()
    assert "saved in the vault" in text, text
    assert not re.search(r"master key:\s*c-", text), text
    for line in text.split("\n"):
        assert not line.startswith("c-"), (line, text)
