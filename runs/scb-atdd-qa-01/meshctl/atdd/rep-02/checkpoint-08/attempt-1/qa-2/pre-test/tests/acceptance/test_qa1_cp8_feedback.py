"""QA round 1 feedback for checkpoint 8 (regions, configBundleRef)."""
from conftest import error_set

KS = "{secretRef: s1, alias: a1, filename: f1.p12}"
TKS = "spec.regions.local.encryption.transportKeyStore"


def _doc(name, body):
    return f"metadata:\n  name: {name}\nspec:\n{body}"


def _region(expose, extra=""):
    return (
        "  regions:\n    local:\n      name: us-east\n"
        f"      expose:\n        type: {expose}\n" + extra
    )


GATEWAY_WITH_KEYSTORE = _region(
    "Gateway",
    f"      encryption:\n        transportKeyStore: {KS}\n        trustStore: {KS}\n",
)


def _update(mesh, name, body, fname):
    path = mesh.write(fname, _doc(name, body))
    return mesh.run("update", "-f", str(path))


def _not_found(mesh, name):
    rc, data = mesh.run("describe", name)
    assert rc != 0, data
    assert error_set(data) == {("metadata.name", "not_found")}


# --------------------------------------------------- configBundleRef null on create


def test_config_bundle_ref_null_on_create_rejected(mesh):
    rc, data = mesh.create(_doc("bad-mesh", "  configBundleRef: null\n"), filename="cbnull.yaml")
    assert rc == 1, data
    assert ("spec.configBundleRef", "invalid") in error_set(data)
    _not_found(mesh, "bad-mesh")


# ------------------------------- gateway transport key store required after expose change


def test_gateway_keystore_required_after_encryption_cleared_by_expose_change(mesh):
    rc, data = mesh.create(_doc("geo-mesh", GATEWAY_WITH_KEYSTORE), filename="gw.yaml")
    assert rc == 0, data
    # Switch away from Gateway and explicitly clear the encryption section.
    rc, data = _update(mesh, "geo-mesh", _region("Internal", "      encryption: null\n"), "u1.yaml")
    assert rc == 0, data
    assert "encryption" not in data["spec"]["regions"]["local"], data
    # Switching back to Gateway without a transport key store must be rejected.
    rc, data = _update(mesh, "geo-mesh", _region("Gateway"), "u2.yaml")
    assert rc == 1, data
    assert (TKS, "required") in error_set(data)
    rc, desc = mesh.run("describe", "geo-mesh")
    assert rc == 0, desc
    assert desc["spec"]["regions"]["local"]["expose"]["type"] == "Internal"


def test_gateway_keystore_required_after_expose_change_redeclaring_region(mesh):
    rc, data = mesh.create(_doc("geo-mesh", GATEWAY_WITH_KEYSTORE), filename="gw.yaml")
    assert rc == 0, data
    # Re-declare the local region as Internal without any encryption section.
    rc, data = _update(mesh, "geo-mesh", _region("Internal"), "u1.yaml")
    assert rc == 0, data
    # Changing the expose type back to Gateway without encryption must fail.
    rc, data = _update(mesh, "geo-mesh", _region("Gateway"), "u2.yaml")
    assert rc == 1, data
    assert (TKS, "required") in error_set(data)
    rc, desc = mesh.run("describe", "geo-mesh")
    assert rc == 0, desc
    assert desc["spec"]["regions"]["local"]["expose"]["type"] == "Internal"
