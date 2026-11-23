"""QA round 1 feedback for checkpoint 7.

Scenario: "exposure mode change on update revalidates merged state".
Update merges the patch into the stored spec and revalidates the merged state as a
whole. Changing `spec.exposure.type` while the stored exposure still carries fields
of the previous mode leaves those fields in the merged state; they are not allowed
for the new mode and must be reported as forbidden (exit code 1), leaving the
stored mesh unchanged.
"""
import pytest

from conftest import error_set

_counter = {"n": 0}


def doc(name, body="  {}"):
    return f"metadata:\n  name: {name}\nspec:\n{body}\n"


def create(mesh, name, body="  {}"):
    _counter["n"] += 1
    return mesh.create(doc(name, body), filename=f"qa7c{_counter['n']}.yaml")


def update(mesh, name, body="  {}"):
    _counter["n"] += 1
    path = mesh.write(f"qa7u{_counter['n']}.yaml", doc(name, body))
    return mesh.run("update", "-f", str(path))


@pytest.mark.parametrize(
    "create_body, update_body, forbidden, old_details",
    [
        (
            "  exposure:\n    type: Gateway\n    hostname: a.example.com",
            "  exposure:\n    type: Balancer",
            "spec.exposure.hostname",
            {"host": "a.example.com", "port": 443, "protocol": "https"},
        ),
        (
            "  exposure:\n    type: Gateway\n    annotations:\n      team: platform",
            "  exposure:\n    type: DirectPort",
            "spec.exposure.annotations",
            None,
        ),
        (
            "  exposure:\n    type: DirectPort\n    directPort: 30222",
            "  exposure:\n    type: Balancer",
            "spec.exposure.directPort",
            {"host": "{name}", "port": 30222, "protocol": "https"},
        ),
        (
            "  exposure:\n    type: DirectPort\n    directPort: 30222",
            "  exposure:\n    type: Gateway",
            "spec.exposure.directPort",
            {"host": "{name}", "port": 30222, "protocol": "https"},
        ),
    ],
)
def test_exposure_mode_change_revalidates_merged_state(
    mesh, create_body, update_body, forbidden, old_details
):
    _counter["n"] += 1
    name = f"modechg{_counter['n']}"
    rc, created = create(mesh, name, create_body)
    assert rc == 0, created
    before = created["status"]["connectionDetails"]
    if old_details is not None:
        expected = dict(old_details)
        expected["host"] = expected["host"].replace("{name}", name)
        assert before == expected

    rc, data = update(mesh, name, update_body)
    assert rc == 1, data
    assert (forbidden, "forbidden") in error_set(data)

    # rejected update leaves the stored mesh untouched
    rc, desc = mesh.run("describe", name)
    assert rc == 0, desc
    assert desc["status"]["connectionDetails"] == before
    assert desc["spec"]["exposure"]["type"] == created["spec"]["exposure"]["type"]


def test_exposure_mode_change_without_leftover_fields_succeeds(mesh):
    # Control case: the stored exposure has no mode-specific fields left over
    # that the new mode forbids, so switching modes is accepted.
    rc, data = create(mesh, "modeok", "  exposure:\n    type: Gateway")
    assert rc == 0, data
    rc, data = update(mesh, "modeok", "  exposure:\n    type: Balancer\n    port: 7000")
    assert rc == 0, data
    rc, desc = mesh.run("describe", "modeok")
    assert desc["status"]["connectionDetails"] == {
        "host": "modeok-external", "port": 7000, "protocol": "https"
    }
