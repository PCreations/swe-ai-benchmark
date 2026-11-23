"""QA round 1 (checkpoint 8).

1. "config bundle null on create": the spec says `spec.configBundleRef` is
   optional and "On create, when present, it must be a string". An explicit
   `null` is present but not a string, so the create fails with exit code 1 and
   an `invalid` error on `spec.configBundleRef`. (Only *update* gives `null`
   the meaning "remove the stored value".)

2. "gateway keystore required on update after expose change": the merged
   state of an update is revalidated. If an update switches
   `spec.regions.local.expose.type` to "Gateway" while removing the transport
   key store (explicit `null`, the same removal convention the spec uses for
   `configBundleRef`), the merged mesh has no `transportKeyStore` and the
   update must fail with a `required` error on
   `spec.regions.local.encryption.transportKeyStore`, leaving the stored mesh
   unchanged.
"""
import pytest

from conftest import get_errors, has_error

KS = "          secretRef: sec\n          alias: al\n          filename: ks.p12\n"

INTERNAL_WITH_TRANSPORT = (
    "metadata:\n  name: geo-mesh\nspec:\n"
    "  regions:\n    local:\n      name: us-east\n"
    "      expose:\n        type: Internal\n"
    "      encryption:\n"
    "        transportKeyStore:\n" + KS +
    "        trustStore:\n" + KS
)

GATEWAY_WITH_TRANSPORT = INTERNAL_WITH_TRANSPORT.replace("type: Internal", "type: Gateway")


def created(res):
    assert res.returncode == 0, res
    assert isinstance(res.json, dict) and "errors" not in res.json, res
    return res.json


def stored(mesh, name):
    res = mesh.describe(name)
    assert res.returncode == 0, res
    return res.json["spec"]


def test_config_bundle_ref_null_on_create_rejected(mesh):
    res = mesh.create("metadata:\n  name: bad-mesh\nspec:\n  configBundleRef: null\n")
    assert res.returncode == 1, res
    errors = get_errors(res)
    assert has_error(errors, "spec.configBundleRef", "invalid"), errors
    assert mesh.describe("bad-mesh").returncode != 0


@pytest.mark.parametrize("encryption_yaml", [
    "      encryption:\n        transportKeyStore: null\n",
    "      encryption: null\n",
], ids=["transport-keystore-null", "encryption-null"])
def test_gateway_keystore_required_on_update_after_expose_change(mesh, encryption_yaml):
    created(mesh.create(INTERNAL_WITH_TRANSPORT))
    before = stored(mesh, "geo-mesh")
    res = mesh.update(
        "metadata:\n  name: geo-mesh\nspec:\n"
        "  regions:\n    local:\n      name: us-east\n"
        "      expose:\n        type: Gateway\n" + encryption_yaml
    )
    assert res.returncode == 1, res
    errors = get_errors(res)
    assert has_error(errors, "spec.regions.local.encryption.transportKeyStore",
                     "required"), errors
    assert stored(mesh, "geo-mesh") == before


def test_gateway_keystore_required_after_switching_away_and_back(mesh):
    created(mesh.create(GATEWAY_WITH_TRANSPORT))
    # Switch to Internal and drop the transport key store (allowed: not Gateway).
    created(mesh.update(
        "metadata:\n  name: geo-mesh\nspec:\n"
        "  regions:\n    local:\n      expose:\n        type: Internal\n"
        "      encryption:\n        transportKeyStore: null\n"
    ))
    assert "transportKeyStore" not in stored(mesh, "geo-mesh")["regions"]["local"]["encryption"]
    before = stored(mesh, "geo-mesh")
    res = mesh.update(
        "metadata:\n  name: geo-mesh\nspec:\n"
        "  regions:\n    local:\n      expose:\n        type: Gateway\n"
    )
    assert res.returncode == 1, res
    errors = get_errors(res)
    assert has_error(errors, "spec.regions.local.encryption.transportKeyStore",
                     "required"), errors
    assert stored(mesh, "geo-mesh") == before
