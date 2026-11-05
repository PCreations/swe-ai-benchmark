import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pwd_manager as pm  # noqa: E402


@pytest.fixture
def vault(monkeypatch):
    v = pm.Vault(None, {})
    monkeypatch.setattr(v, "save", lambda: None)
    return v


def test_category_ids_and_in_use(vault):
    a = vault.add_category("A")
    b = vault.add_category("B")
    assert (a["id"], b["id"]) == (1, 2)
    item = vault.add("n", "u", "l", "p", "", a["id"])
    assert vault.category_in_use(a) and not vault.category_in_use(b)
    assert vault.category_name(item["category"]) == "A"
    vault.delete(item)
    assert not vault.category_in_use(a)
    vault.delete_category(a)
    assert vault.add_category("C")["id"] == 3  # IDs are never reused


def test_find_category_unknown_or_blank(vault):
    vault.add_category("A")
    assert vault.find_category("1")["name"] == "A"
    assert vault.find_category("") is None
    assert vault.find_category("99") is None
    assert vault.find_category("x") is None


@pytest.mark.parametrize("answers,expected", [
    (["y"], True), (["n"], False), ([""], False), (["maybe", "Y"], True),
])
def test_confirm(monkeypatch, answers, expected):
    it = iter(answers)
    monkeypatch.setattr(pm, "read_line", lambda prompt="": next(it))
    assert pm.confirm("Sure?") is expected
