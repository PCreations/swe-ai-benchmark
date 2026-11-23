"""QA round 1: `LiveMigration` must be rejected whenever `spec.regions` is
configured, not only when a runtime version change is requested.

Spec: "Reject `LiveMigration` when `spec.regions` is configured." with
field `spec.migration.strategy`, type `invalid`, message
"LiveMigration strategy is not supported with multi-region topology".
"""
import pytest

from test_cp6_migration import doc, failed, has_message, ok, resource, spec_lines

MSG = "LiveMigration strategy is not supported with multi-region topology"
# Checkpoint 8 turned spec.regions into an object with a required `local`.
REGIONS = "regions:\n  local:\n    name: us-east\n    expose:\n      type: Internal"


def assert_rejected(res):
    errors = failed(res)
    assert res.returncode == 1, res
    assert has_message(errors, "spec.migration.strategy", "invalid", MSG), errors


def test_create_livemigration_with_regions_rejected(mesh):
    assert_rejected(mesh.create(doc("my-mesh", spec_lines(
        strategy="LiveMigration", extra=REGIONS))))
    assert mesh.describe("my-mesh").returncode != 0


def test_create_livemigration_with_regions_and_runtime_rejected(mesh):
    assert_rejected(mesh.create(doc("my-mesh", spec_lines(
        "3.1.1", "LiveMigration", extra=REGIONS))))
    assert mesh.describe("my-mesh").returncode != 0


def test_update_adding_livemigration_to_regional_mesh_rejected(mesh):
    created = resource(ok(mesh.create(doc("my-mesh", spec_lines(extra=REGIONS)))))
    assert_rejected(mesh.update(doc("my-mesh", spec_lines(
        strategy="LiveMigration", extra=REGIONS))))
    assert resource(ok(mesh.describe("my-mesh"))) == created


def test_update_adding_regions_to_livemigration_mesh_rejected(mesh):
    created = resource(ok(mesh.create(doc("my-mesh", spec_lines(
        "3.1.1", "LiveMigration")))))
    assert_rejected(mesh.update(doc("my-mesh", spec_lines(
        "3.1.1", "LiveMigration", extra=REGIONS))))
    assert resource(ok(mesh.describe("my-mesh"))) == created


@pytest.mark.parametrize("strategy", ["FullStop", "RollingPatch"])
def test_other_strategies_with_regions_accepted(mesh, strategy):
    out = resource(ok(mesh.create(doc("my-mesh", spec_lines(
        "3.1.1", strategy, extra=REGIONS)))))
    assert out["spec"]["regions"]["local"]["name"] == "us-east"
    assert out["spec"]["regions"]["local"]["expose"] == {"type": "Internal"}
