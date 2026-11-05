import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402


def test_roundtrip_and_fresh_nonce():
    keys = pm.derive_keys("correct-horse-1", b"s" * 16)
    a = pm.encrypt(keys, b"hello secret")
    b = pm.encrypt(keys, b"hello secret")
    assert a != b
    assert pm.decrypt(keys, a) == b"hello secret"
    assert b"hello secret" not in a


def test_wrong_key_and_tamper_rejected():
    keys = pm.derive_keys("correct-horse-1", b"s" * 16)
    bad = pm.derive_keys("wrong-horse-1", b"s" * 16)
    blob = pm.encrypt(keys, b"data")
    with pytest.raises(pm.CryptoError):
        pm.decrypt(bad, blob)
    tampered = blob[:-1] + bytes([blob[-1] ^ 1])
    with pytest.raises(pm.CryptoError):
        pm.decrypt(keys, tampered)


def test_table_columns_and_empty():
    assert pm.render_table([]) == "Empty!"
    out = pm.render_table([
        {"id": 2, "name": "b", "url": "u2", "login": "l2"},
        {"id": 1, "name": "a", "url": "u1", "login": "l1"},
    ])
    lines = out.splitlines()
    assert lines[0].split(" | ")[:2] == ["Item", "Category"]
    assert lines[2].startswith("1") and lines[3].startswith("2")
