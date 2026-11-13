"""Acceptance tests: mesh update, merge rules, conditions, lifecycle, storage,
replication factor and status."""

import pytest

from conftest import errors_of, has_error


def doc(name, spec_lines=""):
    if spec_lines:
        return f"metadata:\n  name: {name}\nspec:\n{spec_lines}"
    return f"metadata:\n  name: {name}\n"


def update(cli, text):
    path = cli.write(text)
    return cli.json("mesh", "update", "-f", str(path))


def describe(cli, name):
    return cli.json("mesh", "describe", name)


def cond_map(out):
    conds = out["status"]["conditions"]
    assert isinstance(conds, list)
    types = [c["type"] for c in conds]
    assert types == sorted(types), types
    assert len(types) == len(set(types)), types
    for c in conds:
        assert set(c) >= {"type", "status", "message"}, c
        assert c["status"] in ("True", "False"), c
        assert isinstance(c["message"], str), c
    return {c["type"]: c for c in conds}


def ok(out):
    assert isinstance(out, dict) and "errors" not in out, out
    return out


# ---------------------------------------------------------------- update basics

def test_update_not_found(cli):
    out = update(cli, doc("ghost", "  instances: 2\n"))
    assert has_error(out, "metadata.name", "not_found"), out
    d = describe(cli, "ghost")
    assert has_error(d, "metadata.name", "not_found")


def test_update_partial_keeps_omitted_fields(cli):
    ok(cli.create(doc("pm", (
        "  instances: 2\n"
        "  runtime: 3.1.1\n"
        "  resources:\n"
        "    memory:\n      limit: 2Gi\n      request: 512Mi\n"
        "    cpu:\n      limit: '2'\n      request: 500m\n"
        "  access:\n    authentication:\n      enabled: false\n"
    ))))
    out = ok(update(cli, doc("pm", "  runtime: 4.0.0\n")))
    s = out["spec"]
    assert s["runtime"] == "4.0.0"
    assert s["instances"] == 2
    assert s["resources"]["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert s["resources"]["cpu"]["request"] == "500m"
    assert str(s["resources"]["cpu"]["limit"]) == "2"
    assert s["access"]["authentication"]["enabled"] is False
    assert s["migration"]["strategy"] == "FullStop"
    d = describe(cli, "pm")
    assert d["spec"] == s


def test_update_nested_merge_field_by_field(cli):
    ok(cli.create(doc("nm", (
        "  resources:\n"
        "    memory:\n      limit: 2Gi\n      request: 512Mi\n"
        "    cpu:\n      limit: 1000m\n      request: 500m\n"
    ))))
    out = ok(update(cli, doc("nm", "  resources:\n    memory:\n      limit: 4Gi\n")))
    res = out["spec"]["resources"]
    assert res["memory"] == {"limit": "4Gi", "request": "512Mi"}
    assert res["cpu"] == {"limit": "1000m", "request": "500m"}
    assert describe(cli, "nm")["spec"]["resources"] == res


def test_update_leaf_replaces_value(cli):
    ok(cli.create(doc("lf")))
    out = ok(update(cli, doc("lf", "  access:\n    authentication:\n      enabled: false\n")))
    assert out["spec"]["access"]["authentication"]["enabled"] is False
    assert describe(cli, "lf")["spec"]["access"]["authentication"]["enabled"] is False


def test_update_invalid_rejected_and_not_persisted(cli):
    created = ok(cli.create(doc("bad", "  instances: 2\n  runtime: 4.0.0\n")))
    out = update(cli, doc("bad", (
        "  instances: 3\n"
        "  runtime: nope\n"
        "  migration:\n    strategy: Rolling\n"
    )))
    assert has_error(out, "spec.runtime", "invalid"), out
    assert has_error(out, "spec.migration.strategy", "invalid"), out
    d = describe(cli, "bad")
    assert d["spec"] == created["spec"]
    assert d["status"]["instances"] == {"ready": 2, "starting": 0, "stopped": 0}


def test_update_parse_error(cli):
    ok(cli.create(doc("pe")))
    path = cli.write("metadata: [unclosed\n")
    out = cli.json("mesh", "update", "-f", str(path))
    errors_of(out)


# ---------------------------------------------------------------- create status

def test_create_status_fields(cli):
    out = ok(cli.create(doc("st", "  instances: 3\n")))
    st = out["status"]
    assert st["state"] == "Running"
    assert st["stable"] is True
    assert st["instances"] == {"ready": 3, "starting": 0, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    conds = out["status"]["conditions"]
    assert conds == [
        {"type": "Healthy", "status": "True", "message": ""},
        {"type": "PrechecksPassed", "status": "True", "message": ""},
    ]


def test_describe_after_create_has_same_status(cli):
    created = ok(cli.create(doc("ds", "  instances: 2\n")))
    d = describe(cli, "ds")
    assert d["status"] == created["status"]
    assert d["status"]["instances"] == {"ready": 2, "starting": 0, "stopped": 0}


# ---------------------------------------------------------------- scaling

def test_scale_up(cli):
    ok(cli.create(doc("up", "  instances: 2\n")))
    out = ok(update(cli, doc("up", "  instances: 5\n")))
    assert out["spec"]["instances"] == 5
    st = out["status"]
    assert st["state"] == "Running"
    assert st["instances"]["ready"] == 2
    assert st["instances"]["starting"] == 3
    assert st["stable"] is False
    cm = cond_map(out)
    assert cm["Scaling"]["status"] == "True"
    assert cm["Scaling"]["message"] != ""

    d = describe(cli, "up")
    assert d["spec"]["instances"] == 5
    assert d["status"]["instances"]["ready"] == 5
    assert d["status"]["instances"]["starting"] == 0
    assert d["status"]["stable"] is True
    assert "Scaling" not in cond_map(d)

    d2 = describe(cli, "up")
    assert "Scaling" not in cond_map(d2)
    assert d2["status"]["instances"]["ready"] == 5


def test_scale_down(cli):
    ok(cli.create(doc("down", "  instances: 4\n  network:\n    replicationFactor: 1\n")))
    out = ok(update(cli, doc("down", "  instances: 2\n")))
    assert out["spec"]["instances"] == 2
    assert out["status"]["state"] == "Running"
    cm = cond_map(out)
    assert cm["Scaling"]["status"] == "True"

    d = describe(cli, "down")
    assert d["spec"]["instances"] == 2
    assert "Scaling" not in cond_map(d)
    assert d["status"]["instances"]["ready"] == 2
    assert d["status"]["instances"]["starting"] == 0


# ---------------------------------------------------------------- stop / resume

def _stop(cli, name, count):
    ok(cli.create(doc(name, f"  instances: {count}\n  network:\n    replicationFactor: 1\n")))
    return ok(update(cli, doc(name, "  instances: 0\n")))


def _check_stopped(out, count):
    st = out["status"]
    assert out["spec"]["instances"] == 0
    assert st["state"] == "Stopped"
    assert st["desiredInstancesOnResume"] == count
    assert st["instances"] == {"ready": 0, "starting": 0, "stopped": count}
    cm = cond_map(out)
    assert cm["GracefulShutdown"]["status"] == "True"
    assert cm["GracefulShutdown"]["message"] == ""


def test_stop(cli):
    out = _stop(cli, "stp", 3)
    _check_stopped(out, 3)
    d = describe(cli, "stp")
    _check_stopped(d, 3)
    # still kept on later describes
    _check_stopped(describe(cli, "stp"), 3)


def test_stop_state_in_list(cli):
    _stop(cli, "lst", 2)
    ok(cli.create(doc("other")))
    out = cli.json("mesh", "list")
    states = {m["name"]: m["status"]["state"] for m in out}
    assert states == {"lst": "Stopped", "other": "Running"}


def test_stop_kept_across_unrelated_update(cli):
    _stop(cli, "keep", 2)
    out = ok(update(cli, doc("keep", "  instances: 0\n  runtime: 4.0.0\n")))
    _check_stopped(out, 2)
    _check_stopped(describe(cli, "keep"), 2)


def _check_resumed(out, target, d):
    st = out["status"]
    assert out["spec"]["instances"] == target
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": target, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_map(out)

    dst = d["status"]
    assert d["spec"]["instances"] == target
    assert dst["state"] == "Running"
    assert dst["instances"]["ready"] == target
    assert dst["instances"]["starting"] == 0
    assert dst["instances"]["stopped"] == 0
    assert "desiredInstancesOnResume" not in dst
    assert "GracefulShutdown" not in cond_map(d)


def test_resume_with_explicit_count(cli):
    _stop(cli, "res", 3)
    out = ok(update(cli, doc("res", "  instances: 5\n")))
    _check_resumed(out, 5, describe(cli, "res"))


def test_resume_with_null_uses_desired(cli):
    _stop(cli, "resn", 3)
    out = ok(update(cli, doc("resn", "  instances: null\n")))
    _check_resumed(out, 3, describe(cli, "resn"))


# ---------------------------------------------------------------- storage

def test_storage_defaults(cli):
    out = ok(cli.create(doc("sd")))
    storage = out["spec"]["network"]["storage"]
    assert storage["ephemeral"] is False
    assert storage["size"] == "1Gi"
    assert describe(cli, "sd")["spec"]["network"]["storage"] == storage


@pytest.mark.parametrize("size", ["0", "512Mi", "10Gi", "1Ti", "2048Ki"])
def test_storage_size_valid(cli, size):
    out = ok(cli.create(doc("sv", f"  network:\n    storage:\n      size: '{size}'\n")))
    assert out["spec"]["network"]["storage"]["size"] == size


@pytest.mark.parametrize("size", ["-1Gi", "1GB", "abc", "1.5Gi", "Gi"])
def test_storage_size_invalid(cli, size):
    out = cli.create(doc("si", f"  network:\n    storage:\n      size: '{size}'\n"))
    assert has_error(out, "spec.network.storage.size", "invalid"), out
    assert has_error(describe(cli, "si"), "metadata.name", "not_found")


def test_storage_ephemeral_output_only_ephemeral(cli):
    out = ok(cli.create(doc("eph", "  network:\n    storage:\n      ephemeral: true\n      size: 5Gi\n")))
    assert out["spec"]["network"]["storage"] == {"ephemeral": True}
    assert describe(cli, "eph")["spec"]["network"]["storage"] == {"ephemeral": True}


def test_storage_ephemeral_keeps_size_when_toggled_off(cli):
    ok(cli.create(doc("ephs", "  network:\n    storage:\n      ephemeral: true\n      size: 5Gi\n")))
    out = ok(update(cli, doc("ephs", "  network:\n    storage:\n      ephemeral: false\n")))
    st = out["spec"]["network"]["storage"]
    assert st["ephemeral"] is False
    assert st["size"] == "5Gi"


def test_storage_size_immutable(cli):
    created = ok(cli.create(doc("imm", "  network:\n    storage:\n      size: 2Gi\n")))
    out = update(cli, doc("imm", "  network:\n    storage:\n      size: 4Gi\n"))
    assert has_error(out, "spec.network.storage.size", "immutable"), out
    msgs = [e["message"] for e in out["errors"]
            if e["field"] == "spec.network.storage.size" and e["type"] == "immutable"]
    assert "field 'spec.network.storage.size' is immutable after creation" in msgs
    d = describe(cli, "imm")
    assert d["spec"] == created["spec"]
    assert d["spec"]["network"]["storage"]["size"] == "2Gi"


def test_storage_size_immutable_even_when_ephemeral(cli):
    ok(cli.create(doc("imme", "  network:\n    storage:\n      ephemeral: true\n      size: 2Gi\n")))
    out = update(cli, doc("imme", "  network:\n    storage:\n      size: 3Gi\n"))
    assert has_error(out, "spec.network.storage.size", "immutable"), out
    # stored size remains 2Gi: turning ephemeral off reveals it
    out2 = ok(update(cli, doc("imme", "  network:\n    storage:\n      ephemeral: false\n")))
    assert out2["spec"]["network"]["storage"]["size"] == "2Gi"


def test_storage_size_immutable_with_other_changes_not_persisted(cli):
    created = ok(cli.create(doc("immo", "  instances: 2\n")))
    out = update(cli, doc("immo", "  instances: 3\n  network:\n    storage:\n      size: 8Gi\n"))
    assert has_error(out, "spec.network.storage.size", "immutable"), out
    d = describe(cli, "immo")
    assert d["spec"] == created["spec"]
    assert d["status"]["instances"] == {"ready": 2, "starting": 0, "stopped": 0}
    assert "Scaling" not in cond_map(d)


def test_storage_same_size_update_allowed(cli):
    ok(cli.create(doc("same", "  network:\n    storage:\n      size: 2Gi\n")))
    out = ok(update(cli, doc("same", "  network:\n    storage:\n      size: 2Gi\n")))
    assert out["spec"]["network"]["storage"]["size"] == "2Gi"


def test_storage_classname_update_keeps_size_and_replication(cli):
    created = ok(cli.create(doc("cls", (
        "  instances: 3\n"
        "  network:\n    replicationFactor: 2\n    storage:\n      size: 3Gi\n"
    ))))
    assert created["spec"]["network"]["replicationFactor"] == 2
    out = ok(update(cli, doc("cls", "  network:\n    storage:\n      className: fast\n")))
    net = out["spec"]["network"]
    assert net["storage"]["className"] == "fast"
    assert net["storage"]["size"] == "3Gi"
    assert net["storage"]["ephemeral"] is False
    assert net["replicationFactor"] == 2
    d = describe(cli, "cls")
    assert d["spec"]["network"] == net


def test_storage_classname_update_keeps_default_replication(cli):
    created = ok(cli.create(doc("clsd", "  instances: 3\n")))
    rf = created["spec"]["network"]["replicationFactor"]
    size = created["spec"]["network"]["storage"]["size"]
    out = ok(update(cli, doc("clsd", "  network:\n    storage:\n      className: slow\n")))
    assert out["spec"]["network"]["replicationFactor"] == rf
    assert out["spec"]["network"]["storage"]["size"] == size


# ---------------------------------------------------------------- replication factor

@pytest.mark.parametrize("n", [1, 2, 5])
def test_replication_default_is_valid(cli, n):
    out = ok(cli.create(doc("rfd", f"  instances: {n}\n")))
    rf = out["spec"]["network"]["replicationFactor"]
    assert isinstance(rf, int) and not isinstance(rf, bool)
    assert 1 <= rf <= n


def test_replication_explicit_kept(cli):
    out = ok(cli.create(doc("rfe", "  instances: 4\n  network:\n    replicationFactor: 3\n")))
    assert out["spec"]["network"]["replicationFactor"] == 3


def test_replication_equal_instances_ok(cli):
    out = ok(cli.create(doc("rfq", "  instances: 2\n  network:\n    replicationFactor: 2\n")))
    assert out["spec"]["network"]["replicationFactor"] == 2


@pytest.mark.parametrize("val", ["0", "-1"])
def test_replication_below_one_invalid(cli, val):
    out = cli.create(doc("rfl", f"  instances: 3\n  network:\n    replicationFactor: {val}\n"))
    assert has_error(out, "spec.network.replicationFactor", "invalid"), out


def test_replication_exceeds_instances_on_create(cli):
    out = cli.create(doc("rfx", "  instances: 2\n  network:\n    replicationFactor: 5\n"))
    assert has_error(out, "spec.network.replicationFactor", "invalid"), out
    msgs = [e["message"] for e in out["errors"] if e["field"] == "spec.network.replicationFactor"]
    assert any("5" in m and "2" in m for m in msgs), msgs
    assert has_error(describe(cli, "rfx"), "metadata.name", "not_found")


def test_replication_exceeds_after_merge_on_update(cli):
    created = ok(cli.create(doc("rfu", "  instances: 4\n  network:\n    replicationFactor: 3\n")))
    out = update(cli, doc("rfu", "  instances: 2\n"))
    assert has_error(out, "spec.network.replicationFactor", "invalid"), out
    msgs = [e["message"] for e in out["errors"] if e["field"] == "spec.network.replicationFactor"]
    assert any("3" in m and "2" in m for m in msgs), msgs
    d = describe(cli, "rfu")
    assert d["spec"] == created["spec"]
    assert "Scaling" not in cond_map(d)


def test_replication_update_raise_over_instances(cli):
    ok(cli.create(doc("rfr", "  instances: 3\n  network:\n    replicationFactor: 1\n")))
    out = update(cli, doc("rfr", "  network:\n    replicationFactor: 7\n"))
    assert has_error(out, "spec.network.replicationFactor", "invalid"), out
    msgs = [e["message"] for e in out["errors"] if e["field"] == "spec.network.replicationFactor"]
    assert any("7" in m and "3" in m for m in msgs), msgs
    assert describe(cli, "rfr")["spec"]["network"]["replicationFactor"] == 1


def test_update_accumulates_errors(cli):
    ok(cli.create(doc("acc", "  instances: 3\n  network:\n    replicationFactor: 1\n    storage:\n      size: 1Gi\n")))
    out = update(cli, doc("acc", (
        "  runtime: bad\n"
        "  network:\n    replicationFactor: 9\n    storage:\n      size: 2Gi\n"
    )))
    assert has_error(out, "spec.runtime", "invalid"), out
    assert has_error(out, "spec.network.storage.size", "immutable"), out
    assert has_error(out, "spec.network.replicationFactor", "invalid"), out
