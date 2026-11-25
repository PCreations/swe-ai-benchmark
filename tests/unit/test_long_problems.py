"""Long-horizon problem root: in-repository problems, content lock, ticket metadata, retired tests. No model call."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scb_atdd import study as st
from scb_atdd import upstream as up
from scb_atdd.config import ConfigError, validate
from test_trajectory import study  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parents[2]
CFGPIPE = REPO / "problems" / "long" / "cfgpipe"


def make_root(tmp_path: Path) -> Path:
    root = tmp_path / "problems" / "long"
    p = root / "toy"
    (p / "tests").mkdir(parents=True)
    (p / "config.yaml").write_text("name: toy\nentry_file: toy\ncheckpoints:\n  checkpoint_1: {order: 1}\n"
                                   "  checkpoint_2: {order: 2}\n")
    (p / "tickets.yaml").write_text("- {checkpoint: 1, id: U1, type: F, title: a, rewrites: []}\n"
                                    "- {checkpoint: 2, id: R2, type: CR, title: b, rewrites: [1]}\n")
    (p / "tests" / "test_checkpoint_1.py").write_text("def test_a():\n    pass\n")
    return root


def test_tree_hash_changes_with_content_and_ignores_caches(tmp_path):
    root = make_root(tmp_path)
    h = up.tree_sha256(root)
    (root / "toy" / "tests" / "__pycache__").mkdir()
    (root / "toy" / "tests" / "__pycache__" / "x.pyc").write_bytes(b"x")
    assert up.tree_sha256(root) == h
    (root / "toy" / "tests" / "test_checkpoint_1.py").write_text("def test_a():\n    assert True\n")
    assert up.tree_sha256(root) != h


def test_lock_is_verified(tmp_path):
    root = make_root(tmp_path)
    lock = tmp_path / "long.lock.yaml"
    assert "missing" in up.verify_problems_lock(root, lock)[0]
    data = up.problems_lock_data(root)
    assert data["problem_count"] == 1 and data["checkpoint_count"] == 2
    lock.write_text(yaml.safe_dump(data))
    assert up.verify_problems_lock(root, lock) == []
    (root / "toy" / "config.yaml").write_text((root / "toy" / "config.yaml").read_text() + "# changed\n")
    assert "!= locked" in up.verify_problems_lock(root, lock)[0]


def test_ticket_metadata_is_loaded(tmp_path):
    info = up.load_problem(make_root(tmp_path) / "toy")
    assert info.tickets["checkpoint_2"] == {"id": "R2", "type": "CR", "rewrites": [1]}
    assert up.load_problem(tmp_path / "problems" / "long" / "toy").checkpoints == ("checkpoint_1", "checkpoint_2")


def test_config_uses_the_in_repo_root_and_requires_its_lock(study, monkeypatch):
    cfg = study.cfg
    root = make_root(study.project)
    cfg.paths.problems_dir = "problems/long"
    with pytest.raises(ConfigError, match="set together"):
        validate(cfg)
    cfg.paths.problems_lock = "configs/long.lock.yaml"
    validate(cfg)
    assert cfg.problems_dir == root.resolve() or cfg.problems_dir == root
    monkeypatch.setattr(st, "verify_pins", lambda *a: [])
    assert any("problems lock missing" in i for i in st.preflight(cfg))
    cfg.problems_lock.parent.mkdir(exist_ok=True)
    cfg.problems_lock.write_text(yaml.safe_dump(up.problems_lock_data(cfg.problems_dir)))
    assert not any("problems" in i for i in st.preflight(cfg))
    assert st.invariants(cfg)["problems_tree_sha256"] == up.tree_sha256(cfg.problems_dir)
    cfg.paths.problems_dir = "/somewhere/else"
    with pytest.raises(ConfigError, match="inside the project tree"):
        validate(cfg)


def test_upstream_studies_record_no_tree_hash(study):
    assert st.invariants(study.cfg)["problems_tree_sha256"] is None


def run_tests(tmp_path: Path, checkpoint: int, *extra: str) -> str:
    """Collect cfgpipe's hidden tests with a patched RETIRED registry."""
    work = tmp_path / "ws"
    work.mkdir(parents=True, exist_ok=True)
    conftest = (CFGPIPE / "tests" / "conftest.py").read_text()
    conftest = conftest.replace("RETIRED: dict[int, list[str]] = {", "RETIRED: dict[int, list[str]] = {\n"
                                "    990: ['test_x.py::test_old', 'test_x.py::test_param[b]'],", 1)
    (work / "conftest.py").write_text(conftest)
    (work / "test_x.py").write_text(
        "import pytest\n\ndef test_old():\n    pass\n\ndef test_kept():\n    pass\n\n"
        "@pytest.mark.parametrize('v', ['a', 'b'])\ndef test_param(v):\n    pass\n")
    out = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q",
                          "--entrypoint=x", f"--checkpoint=checkpoint_{checkpoint}", *extra, "test_x.py"],
                         cwd=work, capture_output=True, text=True)
    return out.stdout


@pytest.mark.skipif(not CFGPIPE.is_dir(), reason="long problems not present")
def test_retired_tests_are_deselected_from_their_checkpoint_on(tmp_path):
    before = run_tests(tmp_path / "a", 989)
    assert all(t in before for t in ("test_old", "test_kept", "test_param[a]", "test_param[b]"))
    after = run_tests(tmp_path / "b", 990)
    assert "test_kept" in after and "test_param[a]" in after
    assert "test_old" not in after and "test_param[b]" not in after
    only = run_tests(tmp_path / "c", 989, "--only-retired-at=990")
    assert "test_old" in only and "test_param[b]" in only and "test_kept" not in only


@pytest.mark.skipif(not CFGPIPE.is_dir(), reason="long problems not present")
def test_retired_tests_stay_deselected_when_an_earlier_checkpoint_is_listed(tmp_path):
    """The official evaluator lists earlier tests with --checkpoint set to the EARLIER checkpoint; the
    conftest must still see, from the test files present, that checkpoint 990 is being evaluated."""
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "test_checkpoint_990.py").write_text("def test_new():\n    pass\n")
    listed = run_tests(tmp_path, 3)
    assert "test_kept" in listed and "test_old" not in listed and "test_param[b]" not in listed


def test_checker_measures_churn(tmp_path):
    sys.path.insert(0, str(REPO / "scripts"))
    import long_check
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    (a / "m.py").write_text("x = 1\n# note\n\ny = 2\n")
    (b / "m.py").write_text("x = 1\n# another note\ny = 3\nz = 4\n")
    assert long_check.churn(a, b) == 2  # y changed, z added; comments and blank lines ignored
