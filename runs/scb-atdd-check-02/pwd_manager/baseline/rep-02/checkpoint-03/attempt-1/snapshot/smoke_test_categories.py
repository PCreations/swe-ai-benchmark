"""Smoke test for categories, edit, and delete flows."""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def run(home, lines):
    env = dict(os.environ, HOME=home)
    p = subprocess.run([sys.executable, os.path.join(HERE, "pwd_manager.py")],
                       input="\n".join(lines) + "\n", capture_output=True, text=True, env=env)
    return p.returncode, p.stdout + p.stderr


home = tempfile.mkdtemp()
code, out = run(home, [
    "password1", "password1", "password1",
    "a", "NoCat", "u", "l", "p", "",            # no categories -> no category prompt
    "cat", "a", "Work", "a", "Home", "r", "2", "Personal", "b",
    "a", "1", "GitHub", "gh.com", "me", "pw", "", # categorized
    "a", "99", "Other", "o.com", "x", "pw", "",   # unknown id -> uncategorized
    "cat", "d", "1", "d", "2", "maybe", "", "d", "2", "y", "b",
    "all", "s", "GitHub",
    "e", "n", "GitHub2",
    "e", "c", "42", "b",
    "d", "x", "n",
    "d", "y",
    "all", "b",
    "q",
])
print(out)
assert "Empty!" in out
assert "cannot be deleted" in out
assert "[y / n]" in out and "Please answer y or n." in out
assert "Category 'Personal' deleted." in out
assert "Secret deleted." in out
assert "Unknown category ID; secret unchanged." in out
assert "Current Name: GitHub" in out
print("OK", code)
