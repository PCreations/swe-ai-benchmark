"""Piped end-to-end check of categories, editing and deletion."""
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "pwd_manager.py")

home = tempfile.mkdtemp()
inp = "\n".join([
    "password1", "password1", "password1",
    "cat", "a", "Work", "b",
    "a", "1", "site", "u", "l", "pw", "n1", "",
    "cat", "d", "1", "b",
    "s", "site", "e", "n", "newname", "e", "c", "1",
    "e", "o", "line1", "line2", "",
    "d", "y",
    "cat", "d", "1", "y", "b", "q", "",
])
res = subprocess.run([sys.executable, PROG], input=inp, capture_output=True,
                     text=True, env=dict(os.environ, HOME=home), timeout=60)
print(re.sub(r"\x1b\[[0-9;]*[HJ]", "", res.stdout)[-4000:])
print(res.stderr)
