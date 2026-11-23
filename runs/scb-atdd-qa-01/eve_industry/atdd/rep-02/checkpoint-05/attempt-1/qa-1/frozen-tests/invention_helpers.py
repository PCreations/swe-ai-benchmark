"""Helpers for parsing the canonical `industry.py invention` block."""
import re

DECRYPTOR_ORDER = [
    "None",
    "Accelerant Decryptor",
    "Attainment Decryptor",
    "Augmentation Decryptor",
    "Optimized Attainment Decryptor",
    "Optimized Augmentation Decryptor",
    "Parity Decryptor",
    "Process Decryptor",
    "Symmetry Decryptor",
]

# name -> (probability multiplier %, runs, me, te)
DECRYPTORS = {
    "None": (0, 0, 0, 0),
    "Accelerant Decryptor": (20, 1, 2, 10),
    "Attainment Decryptor": (80, 4, -1, 4),
    "Augmentation Decryptor": (-40, 9, -2, 2),
    "Optimized Attainment Decryptor": (90, 2, 1, -2),
    "Optimized Augmentation Decryptor": (-10, 7, 2, 0),
    "Parity Decryptor": (50, 3, 1, -2),
    "Process Decryptor": (10, 0, 3, 6),
    "Symmetry Decryptor": (0, 2, 1, 8),
}


def _cells(line):
    s = line.strip()
    assert s.startswith("|") and s.endswith("|"), line
    return [c.strip() for c in s[1:-1].split("|")]


def parse_invention(stdout):
    lines = [ln.rstrip("\r") for ln in stdout.rstrip("\n").split("\n")]
    idx = max(i for i, ln in enumerate(lines) if ln.startswith("ITEM: "))
    block = lines[idx:]
    out = {}
    for i, (key, label) in enumerate([("item", "ITEM: "), ("group", "Group: "),
                                      ("market", "Market Group: "),
                                      ("tech", "Tech Level: ")]):
        assert block[i].startswith(label), (i, block)
        out[key] = block[i][len(label):]
    assert block[4].strip() == "", block
    assert block[5] == "Invention:", block
    pos = 6
    out["base"] = None
    if block[pos].startswith("Base: "):
        out["base"] = block[pos][len("Base: "):]
        pos += 1
    for key, label in [("datacores", "Datacores: "),
                       ("per_run", "Required Per Run: "),
                       ("skills", "Skills: "), ("time", "Time: ")]:
        assert block[pos].startswith(label), (label, block)
        out[key] = block[pos][len(label):]
        pos += 1
    assert block[pos] == "Probabilities:", block
    header = _cells(block[pos + 1])
    out["header"] = header
    sep = _cells(block[pos + 2])
    assert len(sep) == len(header) and all(re.fullmatch(r":?-+:?", c) for c in sep), block
    rows = []
    for ln in block[pos + 3:]:
        cells = _cells(ln)
        assert len(cells) == len(header), ln
        rows.append(tuple(cells))
    out["rows"] = rows
    return out
