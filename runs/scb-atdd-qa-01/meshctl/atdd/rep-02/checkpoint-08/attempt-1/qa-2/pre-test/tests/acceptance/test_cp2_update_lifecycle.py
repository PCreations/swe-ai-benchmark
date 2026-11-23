"""Checkpoint 2: mesh update, merge rules, conditions, instance lifecycle,
storage, replication factor and extended status."""
import pytest

from conftest import error_set


def make(name, body=""):
    return f"metadata:\n  name: {name}\nspec:\n{body or '  {}'}\n"


def update(mesh, content, filename="update.yaml"):
    path = mesh.write(filename, content)
    return mesh.run("update", "-f", str(path))


def cond_map(data):
    conds = data["status"]["conditions"]
    assert isinstance(conds, list)
    types = [c["type"] for c in conds]
    assert types == sorted(types), types
    assert len(types) == len(set(types)), types
    for c in conds:
        assert set(c) == {"type", "status", "message"}, c
        assert c["status"] in ("True", "False")
        assert isinstance(c["message"], str)
    return {c["type"]: c for c in conds}


# ------------------------------------------------------------------ create status


def test_create_status_fields(mesh):
    rc, data = mesh.create(make("st", "  instances: 3"))
    assert rc == 0
    st = data["status"]
    assert st["state"] == "Running"
    assert st["stable"] is True
    assert st["instances"] == {"ready": 3, "starting": 0, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert st["conditions"] == [
        {"type": "Healthy", "status": "True", "message": ""},
        {"type": "PrechecksPassed", "status": "True", "message": ""},
    ]


def test_describe_status_after_create(mesh):
    _, created = mesh.create(make("std", "  instances: 2"))
    _, data = mesh.run("describe", "std")
    assert data == created
    assert data["status"]["instances"] == {"ready": 2, "starting": 0, "stopped": 0}


def test_list_status_state(mesh):
    mesh.create(make("lst"))
    _, data = mesh.run("list")
    assert [d["name"] for d in data] == ["lst"]
    assert data[0]["status"]["state"] == "Running"


# ------------------------------------------------------------------ storage


def test_storage_defaults_on_create(mesh):
    _, data = mesh.create(make("sto"))
    storage = data["spec"]["network"]["storage"]
    assert storage["ephemeral"] is False
    assert storage["size"] == "1Gi"


def test_storage_explicit_size_and_class(mesh):
    _, data = mesh.create(
        make("stoc", "  network:\n    storage:\n      size: 5Gi\n      className: fast")
    )
    storage = data["spec"]["network"]["storage"]
    assert storage["size"] == "5Gi"
    assert storage["ephemeral"] is False
    assert storage["className"] == "fast"


def test_ephemeral_storage_outputs_only_ephemeral(mesh):
    _, data = mesh.create(
        make("eph", "  network:\n    storage:\n      ephemeral: true\n      size: 2Gi")
    )
    assert data["spec"]["network"]["storage"] == {"ephemeral": True}
    _, desc = mesh.run("describe", "eph")
    assert desc["spec"]["network"]["storage"] == {"ephemeral": True}


def test_ephemeral_size_is_stored_and_reappears(mesh):
    mesh.create(make("ephs", "  network:\n    storage:\n      ephemeral: true\n      size: 2Gi"))
    rc, data = update(mesh, make("ephs", "  network:\n    storage:\n      ephemeral: false"))
    assert rc == 0
    assert data["spec"]["network"]["storage"]["ephemeral"] is False
    assert data["spec"]["network"]["storage"]["size"] == "2Gi"


@pytest.mark.parametrize("bad", ["1G", "abc", "1.5Gi", "-1Gi"])
def test_storage_size_invalid_on_create(mesh, bad):
    _, data = mesh.create(make("stob", f'  network:\n    storage:\n      size: "{bad}"'))
    assert ("spec.network.storage.size", "invalid") in error_set(data)


def test_storage_size_immutable(mesh):
    mesh.create(make("imm", "  network:\n    storage:\n      size: 1Gi"))
    rc, data = update(mesh, make("imm", "  network:\n    storage:\n      size: 2Gi"))
    assert rc != 0
    assert error_set(data) == {("spec.network.storage.size", "immutable")}
    assert data["errors"][0]["message"] == (
        "field 'spec.network.storage.size' is immutable after creation"
    )
    _, desc = mesh.run("describe", "imm")
    assert desc["spec"]["network"]["storage"]["size"] == "1Gi"


def test_storage_default_size_immutable(mesh):
    mesh.create(make("immd"))
    _, data = update(mesh, make("immd", "  network:\n    storage:\n      size: 3Gi"))
    assert error_set(data) == {("spec.network.storage.size", "immutable")}


def test_storage_size_immutable_even_when_ephemeral(mesh):
    mesh.create(make("imme", "  network:\n    storage:\n      ephemeral: true\n      size: 1Gi"))
    _, data = update(mesh, make("imme", "  network:\n    storage:\n      size: 4Gi"))
    assert error_set(data) == {("spec.network.storage.size", "immutable")}


def test_storage_same_size_update_allowed(mesh):
    mesh.create(make("same", "  network:\n    storage:\n      size: 1Gi"))
    rc, data = update(mesh, make("same", "  network:\n    storage:\n      size: 1Gi"))
    assert rc == 0
    assert data["spec"]["network"]["storage"]["size"] == "1Gi"


def test_classname_update_keeps_size_and_replication(mesh):
    _, created = mesh.create(
        make("cls", "  instances: 3\n  network:\n    replicationFactor: 2\n    storage:\n      size: 8Gi")
    )
    rc, data = update(mesh, make("cls", "  network:\n    storage:\n      className: gold"))
    assert rc == 0
    net = data["spec"]["network"]
    assert net["storage"]["className"] == "gold"
    assert net["storage"]["size"] == "8Gi"
    assert net["storage"]["ephemeral"] is False
    assert net["replicationFactor"] == 2
    _, desc = mesh.run("describe", "cls")
    assert desc["spec"]["network"] == net


# ------------------------------------------------------------------ replication


def test_replication_default_single_instance(mesh):
    _, data = mesh.create(make("rf1"))
    assert data["spec"]["network"]["replicationFactor"] == 1


@pytest.mark.parametrize("n", [2, 3, 5])
def test_replication_default_within_bounds(mesh, n):
    _, data = mesh.create(make("rfd", f"  instances: {n}"))
    rf = data["spec"]["network"]["replicationFactor"]
    assert isinstance(rf, int) and not isinstance(rf, bool)
    assert 1 <= rf <= n


def test_replication_explicit(mesh):
    _, data = mesh.create(make("rfe", "  instances: 4\n  network:\n    replicationFactor: 3"))
    assert data["spec"]["network"]["replicationFactor"] == 3


@pytest.mark.parametrize("value", [0, -1])
def test_replication_below_one_invalid(mesh, value):
    _, data = mesh.create(make("rfl", f"  instances: 3\n  network:\n    replicationFactor: {value}"))
    assert ("spec.network.replicationFactor", "invalid") in error_set(data)


def test_replication_exceeds_instances_on_create(mesh):
    _, data = mesh.create(make("rfx", "  instances: 3\n  network:\n    replicationFactor: 5"))
    assert error_set(data) == {("spec.network.replicationFactor", "invalid")}
    msg = data["errors"][0]["message"]
    assert "5" in msg and "3" in msg
    _, lst = mesh.run("list")
    assert lst == []


def test_replication_exceeds_instances_after_merge(mesh):
    mesh.create(make("rfm", "  instances: 4\n  network:\n    replicationFactor: 3"))
    rc, data = update(mesh, make("rfm", "  instances: 2"))
    assert rc != 0
    assert error_set(data) == {("spec.network.replicationFactor", "invalid")}
    msg = data["errors"][0]["message"]
    assert "3" in msg and "2" in msg
    _, desc = mesh.run("describe", "rfm")
    assert desc["spec"]["instances"] == 4
    assert desc["spec"]["network"]["replicationFactor"] == 3
    assert "Scaling" not in cond_map(desc)


def test_replication_update_exceeds_stored_instances(mesh):
    mesh.create(make("rfu", "  instances: 2"))
    _, data = update(mesh, make("rfu", "  network:\n    replicationFactor: 7"))
    assert error_set(data) == {("spec.network.replicationFactor", "invalid")}
    msg = data["errors"][0]["message"]
    assert "7" in msg and "2" in msg


# ------------------------------------------------------------------ update basics


def test_update_not_found(mesh):
    rc, data = update(mesh, make("missing", "  runtime: 3.1.1"))
    assert rc != 0
    assert error_set(data) == {("metadata.name", "not_found")}


def test_update_merges_and_keeps_omitted_fields(mesh):
    mesh.create(
        make(
            "mrg",
            "  instances: 2\n  runtime: 3.1.1\n  resources:\n    memory:\n      limit: 2Gi\n"
            "      request: 512Mi\n  access:\n    authentication:\n      enabled: false",
        )
    )
    rc, data = update(mesh, make("mrg", "  runtime: 4.0.0"))
    assert rc == 0
    spec = data["spec"]
    assert spec["runtime"] == "4.0.0"
    assert spec["instances"] == 2
    assert spec["resources"]["memory"] == {"limit": "2Gi", "request": "512Mi"}
    assert spec["access"] == {"authentication": {"enabled": False}, "encryption": {"source": "None", "clientMode": "None"}, "permissions": {"enabled": False}}
    assert spec["migration"] == {"strategy": "FullStop"}
    _, desc = mesh.run("describe", "mrg")
    assert desc["spec"] == spec


def test_update_nested_leaf_does_not_redefault_siblings(mesh):
    mesh.create(
        make("leaf", "  resources:\n    memory:\n      limit: 2Gi\n      request: 512Mi")
    )
    _, data = update(mesh, make("leaf", "  resources:\n    memory:\n      limit: 4Gi"))
    assert data["spec"]["resources"]["memory"] == {"limit": "4Gi", "request": "512Mi"}


def test_update_does_not_rerun_defaults_for_omitted_auth(mesh):
    mesh.create(make("auth", "  access:\n    authentication:\n      enabled: false"))
    _, data = update(mesh, make("auth", "  access: {}"))
    assert data["spec"]["access"] == {"authentication": {"enabled": False}, "encryption": {"source": "None", "clientMode": "None"}, "permissions": {"enabled": False}}


def test_update_validation_errors_accumulated_and_nothing_persisted(mesh):
    mesh.create(make("acc", "  instances: 2\n  runtime: 3.1.1"))
    rc, data = update(
        mesh,
        make(
            "acc",
            "  instances: 3\n  runtime: bad\n  migration:\n    strategy: Rolling\n"
            "  network:\n    storage:\n      size: 9Gi",
        ),
    )
    assert rc != 0
    assert {
        ("spec.runtime", "invalid"),
        ("spec.migration.strategy", "invalid"),
        ("spec.network.storage.size", "immutable"),
    } <= error_set(data)
    _, desc = mesh.run("describe", "acc")
    assert desc["spec"]["instances"] == 2
    assert desc["spec"]["runtime"] == "3.1.1"
    assert desc["status"]["instances"] == {"ready": 2, "starting": 0, "stopped": 0}
    assert set(cond_map(desc)) == {"Healthy", "PrechecksPassed"}


def test_update_invalid_instances(mesh):
    mesh.create(make("ui"))
    _, data = update(mesh, make("ui", "  instances: -2"))
    assert ("spec.instances", "invalid") in error_set(data)


def test_update_autoscaling_forbidden(mesh):
    mesh.create(make("uas"))
    _, data = update(mesh, make("uas", "  autoScaling:\n    enabled: true"))
    assert ("spec.autoScaling", "forbidden") in error_set(data)


def test_update_cpu_normalized(mesh):
    mesh.create(make("ucpu"))
    _, data = update(mesh, make("ucpu", '  resources:\n    cpu:\n      limit: "2"'))
    assert data["spec"]["resources"]["cpu"]["limit"] == "2000m"


# ------------------------------------------------------------------ scale up / down


def test_scale_up_transient_then_settles(mesh):
    mesh.create(make("up", "  instances: 2"))
    rc, data = update(mesh, make("up", "  instances: 5"))
    assert rc == 0
    assert data["spec"]["instances"] == 5
    st = data["status"]
    assert st["state"] == "Running"
    assert st["stable"] is False
    assert st["instances"]["ready"] == 2
    assert st["instances"]["starting"] == 3
    conds = cond_map(data)
    assert conds["Scaling"]["status"] == "True"
    assert conds["Scaling"]["message"] != ""
    assert {"Healthy", "PrechecksPassed", "Scaling"} <= set(conds)

    _, desc = mesh.run("describe", "up")
    assert desc["spec"]["instances"] == 5
    assert desc["status"]["instances"]["ready"] == 5
    assert desc["status"]["instances"]["starting"] == 0
    assert desc["status"]["stable"] is True
    assert "Scaling" not in cond_map(desc)

    _, again = mesh.run("describe", "up")
    assert again == desc


def test_scale_down_transient(mesh):
    mesh.create(make("down", "  instances: 4"))
    rc, data = update(mesh, make("down", "  instances: 2"))
    assert rc == 0
    assert data["spec"]["instances"] == 2
    assert data["status"]["state"] == "Running"
    conds = cond_map(data)
    assert conds["Scaling"]["status"] == "True"

    _, desc = mesh.run("describe", "down")
    assert "Scaling" not in cond_map(desc)
    assert desc["spec"]["instances"] == 2
    assert desc["status"]["instances"]["ready"] == 2
    assert desc["status"]["instances"]["starting"] == 0


def test_update_without_instance_change_no_scaling(mesh):
    mesh.create(make("noscale", "  instances: 2"))
    _, data = update(mesh, make("noscale", "  instances: 2\n  runtime: 4.0.0"))
    assert "Scaling" not in cond_map(data)
    assert data["status"]["instances"] == {"ready": 2, "starting": 0, "stopped": 0}


# ------------------------------------------------------------------ stop / resume


def test_stop(mesh):
    mesh.create(make("stop", "  instances: 3"))
    rc, data = update(mesh, make("stop", "  instances: 0"))
    assert rc == 0
    st = data["status"]
    assert data["spec"]["instances"] == 0
    assert st["state"] == "Stopped"
    assert st["instances"] == {"ready": 0, "starting": 0, "stopped": 3}
    assert st["desiredInstancesOnResume"] == 3
    conds = cond_map(data)
    assert conds["GracefulShutdown"] == {
        "type": "GracefulShutdown",
        "status": "True",
        "message": "",
    }


def test_stop_persists_until_resume(mesh):
    mesh.create(make("stopp", "  instances: 2"))
    update(mesh, make("stopp", "  instances: 0"))
    for _ in range(2):
        _, desc = mesh.run("describe", "stopp")
        assert desc["status"]["state"] == "Stopped"
        assert desc["status"]["desiredInstancesOnResume"] == 2
        assert desc["status"]["instances"] == {"ready": 0, "starting": 0, "stopped": 2}
        assert "GracefulShutdown" in cond_map(desc)
    _, lst = mesh.run("list")
    assert lst[0]["status"]["state"] == "Stopped"


def test_resume_with_explicit_count(mesh):
    mesh.create(make("res", "  instances: 3"))
    update(mesh, make("res", "  instances: 0"), filename="stop.yaml")
    rc, data = update(mesh, make("res", "  instances: 4"), filename="resume.yaml")
    assert rc == 0
    st = data["status"]
    assert data["spec"]["instances"] == 4
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": 4, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_map(data)

    _, desc = mesh.run("describe", "res")
    assert desc["status"]["instances"]["ready"] == 4
    assert desc["status"]["instances"]["starting"] == 0
    assert desc["status"]["state"] == "Running"
    assert "desiredInstancesOnResume" not in desc["status"]
    assert "GracefulShutdown" not in cond_map(desc)


# Spec: "If spec.instances is omitted or null, use status.desiredInstancesOnResume".
# QA round 2 ("resume omitted uses stored: assert 0 == 2") confirmed that an
# omitted spec.instances resumes a stopped mesh too.
@pytest.mark.parametrize("body", ["  instances: null", "  {}"], ids=["null", "omitted"])
def test_resume_uses_desired_instances_when_null_or_omitted(mesh, body):
    mesh.create(make("resd", "  instances: 3"))
    update(mesh, make("resd", "  instances: 0"), filename="stop.yaml")
    rc, data = update(mesh, make("resd", body), filename="resume.yaml")
    assert rc == 0
    st = data["status"]
    assert data["spec"]["instances"] == 3
    assert st["state"] == "Running"
    assert st["instances"] == {"ready": 0, "starting": 3, "stopped": 0}
    assert "desiredInstancesOnResume" not in st
    assert "GracefulShutdown" not in cond_map(data)

    _, desc = mesh.run("describe", "resd")
    assert desc["status"]["instances"]["ready"] == 3
    assert desc["status"]["instances"]["starting"] == 0
