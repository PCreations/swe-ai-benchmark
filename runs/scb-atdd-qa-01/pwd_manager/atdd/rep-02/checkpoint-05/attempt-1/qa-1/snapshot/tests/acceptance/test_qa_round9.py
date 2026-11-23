"""Acceptance tests reproducing QA round 3 (checkpoint 3) failures.

Observations from QA's report:
- The checkpoint-1 regression "setup master key entries do not echo in tty"
  again waits for the setup prompt with r"choose(?: a)? master key:\\s*$"
  (anchored at the end of the output). The current prompt prints
  "Please choose a master key:" and then a separate "Master key: " prompt,
  so the text right before the cursor is "\\nMaster key: " and QA times out.
  The prompt actually waiting for the first entry must itself read
  "... choose a master key: ".
- The copy confirmations for login / url do not show a line containing both
  "cop..." and the field name (QA: r"cop\\w*[^\\n]*url|url[^\\n]*cop\\w*").
  Whatever the outcome of the copy (copied, or clipboard error), the message
  printed for a copy action must name the selected field.
"""
import os
import re
from pathlib import Path

import pytest

from conftest import MASTER, add_cmds, vault_files
from test_keyboard_clipboard import PW, item_views, run_piped


# --------------------------------------------------------------------------
# Setup prompt: QA waits for r"choose(?: a)? master key:\s*$"
# --------------------------------------------------------------------------

def test_setup_first_entry_prompt_reads_choose_a_master_key(app):
    r = app.run([MASTER, MASTER, MASTER, "q"])
    assert not r.timed_out, r.out
    assert vault_files(app.home), r.out
    welcome = re.search(r"welcome", r.out, re.I)
    assert welcome, r.out
    rest = r.out[welcome.end():]
    confirm = re.search(r"confirm|repeat|again", rest, re.I)
    assert confirm, r.out
    # Piped input: the prompt waiting for the first key is the last
    # non-empty line printed before the confirmation prompt.
    lines = [l for l in rest[:confirm.start()].splitlines() if l.strip()]
    assert lines, r.out
    prompt_line = lines[-1]
    assert re.search(r"choose(?: a)? master key:\s*$", prompt_line, re.I), \
        (prompt_line, r.out)


# --------------------------------------------------------------------------
# Copy messages name the selected field, even when the clipboard fails
# --------------------------------------------------------------------------

@pytest.fixture
def no_clip_env(tmp_path):
    empty = tmp_path / "emptybin"
    empty.mkdir()
    return {"PATH": str(empty)}


@pytest.mark.parametrize("key,field", [("l", "login"), ("u", "url"), ("p", "password")])
def test_copy_message_names_field_when_clipboard_unavailable(ready_app, no_clip_env,
                                                             key, field):
    ready_app.session(add_cmds("GitHub", "https://git.example.com", "alice", PW) + ["q"])
    r = run_piped(ready_app.home, ["s", "GitHub", key, "b", "q"], no_clip_env, timeout=40)
    assert not r.timed_out, r.out
    assert r.returncode == 0, r.out
    assert "Traceback" not in r.out, r.out
    low = r.out.lower()
    first = low.find("(d)elete")
    assert first != -1, r.out
    tail = "\n".join(l for l in low[low.find("\n", first):].splitlines()
                     if "(d)elete" not in l)
    assert re.search(r"cop\w*[^\n]*%s|%s[^\n]*cop\w*" % (field, field), tail), r.out
    assert re.search(r"error|unavailable|not available|could not|cannot|unable|failed",
                     tail), r.out
