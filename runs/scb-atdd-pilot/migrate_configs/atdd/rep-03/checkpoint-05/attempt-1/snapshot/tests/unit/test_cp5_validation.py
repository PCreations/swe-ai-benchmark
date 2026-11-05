import migrate


def V(rtype, **kw):
    d = {"type": rtype, "scope": "validation"}
    d.update(kw)
    return d


def test_min_message():
    errs = migrate.validate_data({"t": 5}, V("validate_value", key="t", constraint={"min": 10}))
    assert errs == ["value 5 at key 't' is less than min: 10"]


def test_length_max_message():
    errs = migrate.validate_data(
        {"n": "abcd"}, V("validate_value", key="n", constraint={"length_max": 3})
    )
    assert errs == ["value at key 'n' length 4 exceeds max length: 3"]


def test_multiple_duplicates_listed_once():
    data = {"s": [{"n": "a"}, {"n": "b"}, {"n": "a"}, {"n": "b"}, {"n": "a"}]}
    errs = migrate.validate_data(data, V("unique_array_values", array_path="s", field="n"))
    assert errs == ["duplicate values for field 'n' in array at 's': a, b"]


def test_wildcard_concrete_paths():
    data = {"a": [{"b": [{"c": 1}, {"c": "x"}]}]}
    errs = migrate.validate_data(
        data, V("validate_type", key="a[*].b[*].c", expected_type="number")
    )
    assert errs == ["expected type number at key 'a[0].b[1].c', got string"]


def test_invalid_validation_rule_rejected():
    assert migrate.check_validation_rule("r", V("validate_type", key="k", expected_type="int"))
    assert migrate.check_validation_rule("r", V("bogus")) is not None
