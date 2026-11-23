"""QA round 1 (checkpoint 4): reproductions of the rejected scenarios.

* Inheritance reference updates (spec Example 5 and variants): when the only
  rules are file relocation rules, the output contains exactly the
  ``file_relocated`` events followed by the ``inheritance_reference_update``
  events.  The current code additionally emits a plain
  ``{"event": "file_updated", "file": "app.yaml", "rules_applied": []}`` event
  (from inheritance resolution) and writes the merged parent keys into the
  child, while Example 5 shows ``app.yaml`` afterwards containing only
  ``extends: common/base.yaml`` and ``app: myapp``.
* ``relocate_files`` moves every matching file, not only yaml/json/toml
  configs, and supports recursive patterns (QA observed ``[]`` for a
  ``logs/archive/...`` -> ``logs_flat/...`` scenario).
* An invalid glob in a ``relocate_files`` source pattern is reported as
  ``Error: invalid file pattern in rule '<name>': <pattern>`` with exit 1.
"""

from test_checkpoint4 import YAML_INH, assert_ok, events, go, moved, ref_update, yaml_file


def test_qa1_example5_exact_output_and_content(tmp_path):
    proc, target = go(tmp_path, {
        "move_base_configs": {"type": "relocate_files", "scope": "file",
                              "source_pattern": "base.yaml",
                              "destination": "common/"}},
        {"base.yaml": "timeout: 30\nregion: us-west-2\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("base.yaml", "common/base.yaml"),
        ref_update("app.yaml"),
    ]
    assert yaml_file(target / "app.yaml") == {"extends": "common/base.yaml",
                                              "app": "myapp"}
    assert yaml_file(target / "common/base.yaml") == {"timeout": 30,
                                                      "region": "us-west-2"}


def test_qa1_multi_reference_update(tmp_path):
    proc, target = go(tmp_path, {
        "share_base": {"type": "relocate_files", "scope": "file",
                       "source_pattern": "base.yaml",
                       "destination": "shared/"}},
        {"base.yaml": "timeout: 30\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n",
         "worker.yaml": "extends: base.yaml\nworker: w\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("base.yaml", "shared/base.yaml"),
        ref_update("app.yaml"),
        ref_update("worker.yaml"),
    ]
    assert yaml_file(target / "app.yaml") == {"extends": "shared/base.yaml",
                                              "app": "myapp"}
    assert yaml_file(target / "worker.yaml") == {"extends": "shared/base.yaml",
                                                 "worker": "w"}


def test_qa1_move_base_and_app(tmp_path):
    proc, target = go(tmp_path, {
        "a_move_base": {"type": "relocate_files", "scope": "file",
                        "source_pattern": "base.yaml",
                        "destination": "common/"},
        "b_move_app": {"type": "path_rename", "scope": "file",
                       "path_pattern": "app.yaml",
                       "new_path": "deploy/app.yaml"}},
        {"base.yaml": "timeout: 30\n",
         "app.yaml": "extends: base.yaml\napp: myapp\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("base.yaml", "common/base.yaml"),
        moved("app.yaml", "deploy/app.yaml"),
        ref_update("deploy/app.yaml"),
    ]
    assert yaml_file(target / "deploy/app.yaml") == {
        "extends": "../common/base.yaml", "app": "myapp"}
    assert yaml_file(target / "common/base.yaml") == {"timeout": 30}


def _log_files():
    return {
        "logs/archive/2024-01-01/app.log": "a1\n",
        "logs/archive/2024-01-01/db.log": "d1\n",
        "logs/archive/2024-01-02/app.log": "a2\n",
    }


def test_qa1_relocate_non_config_files_with_variable(tmp_path):
    proc, target = go(tmp_path, {
        "flatten_logs": {"type": "relocate_files", "scope": "file",
                         "source_pattern": "logs/archive/$day/*.log",
                         "destination": "logs_flat/${day}/"}},
        _log_files())
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("logs/archive/2024-01-01/app.log", "logs_flat/2024-01-01/app.log"),
        moved("logs/archive/2024-01-01/db.log", "logs_flat/2024-01-01/db.log"),
        moved("logs/archive/2024-01-02/app.log", "logs_flat/2024-01-02/app.log"),
    ]
    assert (target / "logs_flat/2024-01-01/app.log").read_text() == "a1\n"
    assert (target / "logs_flat/2024-01-02/app.log").read_text() == "a2\n"
    assert not (target / "logs/archive/2024-01-01/app.log").exists()


def test_qa1_relocate_recursive_pattern(tmp_path):
    proc, target = go(tmp_path, {
        "flatten_logs": {"type": "relocate_files", "scope": "file",
                         "source_pattern": "logs/archive/**/*.log",
                         "destination": "logs_flat/"}},
        _log_files())
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("logs/archive/2024-01-01/app.log", "logs_flat/2024-01-01/app.log"),
        moved("logs/archive/2024-01-01/db.log", "logs_flat/2024-01-01/db.log"),
        moved("logs/archive/2024-01-02/app.log", "logs_flat/2024-01-02/app.log"),
    ]
    assert (target / "logs_flat/2024-01-01/db.log").read_text() == "d1\n"


def test_qa1_invalid_relocate_pattern(tmp_path):
    proc, target = go(tmp_path, {
        "bad_relocate": {"type": "relocate_files", "scope": "file",
                         "source_pattern": "environments/*.{yaml",
                         "destination": "configs/"}},
        {"environments/app.yaml": "a: 1\n"})
    assert proc.returncode == 1
    assert proc.stdout.strip() == ""
    assert ("Error: invalid file pattern in rule 'bad_relocate': environments/*.{yaml"
            in proc.stderr)
    assert (target / "environments/app.yaml").exists()


def test_qa1_invalid_path_rename_pattern(tmp_path):
    proc, target = go(tmp_path, {
        "bad_rename": {"type": "path_rename", "scope": "file",
                       "path_pattern": "services/[abc/config.yaml",
                       "new_path": "configs/x.yaml"}},
        {"services/api/config.yaml": "a: 1\n"})
    assert proc.returncode == 1
    assert ("Error: invalid file pattern in rule 'bad_rename': services/[abc/config.yaml"
            in proc.stderr)
    assert (target / "services/api/config.yaml").exists()


def test_qa1_list_reference_updated_after_move(tmp_path):
    proc, target = go(tmp_path, {
        "move_base": {"type": "relocate_files", "scope": "file",
                      "source_pattern": "base.yaml", "destination": "common/"}},
        {"base.yaml": "timeout: 30\n",
         "extra.yaml": "retries: 2\n",
         "app.yaml": "extends:\n- base.yaml\n- extra.yaml\napp: myapp\n"},
        inheritance=YAML_INH)
    assert_ok(proc)
    assert events(proc.stdout) == [
        moved("base.yaml", "common/base.yaml"),
        ref_update("app.yaml"),
    ]
    assert yaml_file(target / "app.yaml") == {
        "extends": ["common/base.yaml", "extra.yaml"], "app": "myapp"}
