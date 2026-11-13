"""Successful merge / layering behaviour."""

MIN_BASE = """\
experiment_name: exp
training:
  lr: 0.1
resources:
  profile: standard
"""


def assert_ok(res):
    assert res.returncode == 0, f"stderr: {res.stderr}"
    assert res.out_files() == ["final_spec.json", "warnings.txt"]


def test_example1_successful_merge(case):
    case.set_base(
        "experiment_name: qp-trials\n"
        "training:\n  optimizer: adam\n"
        "resources:\n  accelerators:\n    - type: a100\n      count: 4\n"
    )
    case.set_defaults(
        "training:\n  batch_size: 32\n"
        "resources:\n  profile: standard\n  world_size: 1\n"
    )
    case.set_run("training:\n  batch_size: 64\nresources:\n  world_size: 8\n")
    case.set_flags('{\n  "training": { "optimizer": "adamw" }\n}\n')
    res = case.run()
    assert_ok(res)
    assert res.stderr.strip() == ""
    spec = res.spec()
    assert spec["experiment_name"] == "qp-trials"
    assert spec["training"] == {"batch_size": 64, "optimizer": "adamw"}
    assert spec["resources"]["accelerators"] == [{"count": 4, "type": "a100"}]
    assert spec["resources"]["world_size"] == 8


def test_minimal_success_outputs(case):
    case.set_base(MIN_BASE)
    case.set_defaults("training:\n  lr: 0.5\n")
    res = case.run()
    assert_ok(res)
    assert res.stderr.strip() == ""
    spec = res.spec()
    assert spec["experiment_name"] == "exp"
    assert spec["resources"] == {"profile": "standard"}
    # base is lowest precedence; defaults.yaml is above it
    assert spec["training"]["lr"] == 0.5


def test_final_spec_sorted_keys_and_trailing_newline(case):
    case.set_base(
        "zeta: 1\n"
        "experiment_name: exp\n"
        "training:\n  zz: 1\n  aa:\n    y: 1\n    b: 2\n  mm: 3\n"
        "resources:\n  profile: p\n"
        "alpha: [3, 1, 2]\n"
    )
    case.set_defaults("{}\n")
    res = case.run()
    assert_ok(res)
    text = res.spec_text()
    assert text.endswith("\n")
    assert not text.endswith("\n\n")

    import json

    # Re-serialise with sorted keys in the same style and compare key order.
    def key_order(obj, acc):
        if isinstance(obj, dict):
            keys = list(obj.keys())
            acc.append(keys)
            for k in keys:
                key_order(obj[k], acc)
        elif isinstance(obj, list):
            for v in obj:
                key_order(v, acc)
        return acc

    parsed = json.loads(text)  # preserves file order
    for keys in key_order(parsed, []):
        assert keys == sorted(keys)
    assert parsed["alpha"] == [3, 1, 2]


def test_missing_run_yaml_is_ok(case):
    case.set_base(MIN_BASE)
    case.set_defaults("training:\n  epochs: 3\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"] == {"epochs": 3, "lr": 0.1}


def test_missing_flags_file_is_ok(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    assert not case.flags.exists()
    res = case.run()
    assert_ok(res)
    assert res.spec()["experiment_name"] == "exp"


def test_empty_flags_file_is_ok(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_flags("")
    res = case.run()
    assert_ok(res)
    assert res.spec()["experiment_name"] == "exp"


def test_missing_env_file_is_ok(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.env.unlink()
    res = case.run()
    assert_ok(res)


def test_env_values_parsed_but_ignored(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_env("FOO=bar\nexperiment_name=other\nEMPTY=\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["experiment_name"] == "exp"
    assert "FOO" not in res.spec()


def test_precedence_order_full_chain(case):
    case.set_base(
        "experiment_name: exp\n"
        "training:\n  a: base\n  b: base\n  c: base\n  d: base\n"
        "resources:\n  profile: p\n"
    )
    case.set_defaults("training:\n  b: defaults\n  c: defaults\n  d: defaults\n")
    case.set_run("training:\n  c: run\n  d: run\n")
    case.set_flags('{"training": {"d": "flags"}}')
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"] == {
        "a": "base", "b": "defaults", "c": "run", "d": "flags"
    }


def test_deep_merge_nested_objects(case):
    case.set_base(
        "experiment_name: exp\n"
        "training:\n  optim:\n    name: sgd\n    params:\n      lr: 0.1\n      momentum: 0.9\n"
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_run("training:\n  optim:\n    params:\n      lr: 0.01\n      decay: 0.5\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"] == {
        "optim": {"name": "sgd", "params": {"decay": 0.5, "lr": 0.01, "momentum": 0.9}}
    }


def test_arrays_replace_wholesale(case):
    case.set_base(
        "experiment_name: exp\n"
        "training:\n  tags: [a, b, c]\n"
        "resources:\n  accelerators:\n    - {type: a100, count: 4}\n    - {type: v100, count: 2}\n"
    )
    case.set_defaults("{}\n")
    case.set_run("training:\n  tags: [z]\n")
    case.set_flags('{"resources": {"accelerators": [{"type": "h100", "count": 1}]}}')
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert spec["training"]["tags"] == ["z"]
    assert spec["resources"]["accelerators"] == [{"count": 1, "type": "h100"}]


def test_array_order_preserved_from_winner(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.set_run("training:\n  order: [3, 1, 2, 10]\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"]["order"] == [3, 1, 2, 10]


def test_scalar_types_preserved(case):
    case.set_base(
        "experiment_name: exp\n"
        "training:\n"
        "  quoted_num: \"64\"\n"
        "  int_val: 64\n"
        "  float_val: 0.25\n"
        "  t: true\n"
        "  f: false\n"
        "  n: null\n"
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    res = case.run()
    assert_ok(res)
    tr = res.spec()["training"]
    assert tr["quoted_num"] == "64"
    assert tr["int_val"] == 64 and isinstance(tr["int_val"], int)
    assert tr["float_val"] == 0.25
    assert tr["t"] is True
    assert tr["f"] is False
    assert "n" in tr and tr["n"] is None


def test_yaml_anchors_and_aliases_resolved(case):
    case.set_base(
        "common: &common\n  lr: 0.1\n  epochs: 5\n"
        "experiment_name: exp\n"
        "training: *common\n"
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert spec["training"] == {"epochs": 5, "lr": 0.1}
    assert spec["common"] == {"epochs": 5, "lr": 0.1}


def test_base_may_be_json(case):
    case.set_base(
        '{"experiment_name": "json-exp", "training": {"x": 1}, '
        '"resources": {"profile": "p"}}'
    )
    case.set_defaults("{}\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["experiment_name"] == "json-exp"


def test_defaults_fill_missing_required_sections(case):
    case.set_base("experiment_name: exp\n")
    case.set_defaults("training:\n  batch_size: 32\nresources:\n  profile: standard\n")
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert spec["training"] == {"batch_size": 32}
    assert spec["resources"] == {"profile": "standard"}


def test_experiment_name_from_flags(case):
    case.set_base("training: {}\nresources:\n  profile: p\n")
    case.set_defaults("{}\n")
    case.set_flags('{"experiment_name": "from-flags"}')
    res = case.run()
    assert_ok(res)
    assert res.spec()["experiment_name"] == "from-flags"


def test_unknown_files_in_overrides_ignored(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    case.write("overrides/other.yaml", "experiment_name: hijacked\n")
    case.write("overrides/junk.txt", ": : not yaml [[[\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["experiment_name"] == "exp"


def test_flags_in_any_order(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    args = [
        "--out", str(case.out),
        "--env", str(case.env),
        "--flags", str(case.flags),
        "--base", str(case.base),
        "--overrides", str(case.overrides),
    ]
    res = case.run(args)
    assert_ok(res)
    assert res.spec()["experiment_name"] == "exp"


def test_duplicate_flag_last_wins(case):
    case.set_base(MIN_BASE)
    case.set_defaults("{}\n")
    other = case.write("other_base.yaml", MIN_BASE.replace("experiment_name: exp", "experiment_name: second"))
    args = ["--base", str(case.tmp / "does-not-exist.yaml")] + case.default_args()
    args = args[:]  # first --base bogus
    # replace the default --base with the other file
    idx = [i for i, a in enumerate(args) if a == "--base"][1]
    args[idx + 1] = str(other)
    res = case.run(args)
    assert_ok(res)
    assert res.spec()["experiment_name"] == "second"


def test_unicode_values_round_trip(case):
    case.set_base(
        "experiment_name: \"expé-🚀\"\n"
        "training:\n  note: \"日本語\"\n"
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    res = case.run()
    assert_ok(res)
    spec = res.spec()
    assert spec["experiment_name"] == "expé-🚀"
    assert spec["training"]["note"] == "日本語"


def test_valid_world_size_and_accelerators(case):
    case.set_base(
        "experiment_name: exp\ntraining: {}\n"
        "resources:\n  world_size: 16\n  accelerators:\n    - type: a100\n      count: 8\n"
    )
    case.set_defaults("{}\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["resources"] == {
        "accelerators": [{"count": 8, "type": "a100"}],
        "world_size": 16,
    }
