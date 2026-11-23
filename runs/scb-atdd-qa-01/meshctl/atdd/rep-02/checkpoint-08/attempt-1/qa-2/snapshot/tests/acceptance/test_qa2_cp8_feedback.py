"""QA round 2 feedback for checkpoint 8: Gateway transport key store required on
update after an expose type change.

A stale transportKeyStore from the stored encryption section must not satisfy
the Gateway requirement when the update re-declares the encryption section
without it, or explicitly clears it with null.
"""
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


def _update(mesh, name, body, fname):
    path = mesh.write(fname, _doc(name, body))
    return mesh.run("update", "-f", str(path))


def _expose(mesh, name):
    rc, desc = mesh.run("describe", name)
    assert rc == 0, desc
    return desc["spec"]["regions"]["local"]


def test_gateway_keystore_required_when_encryption_redeclared_after_expose_change(mesh):
    full = f"      encryption:\n        transportKeyStore: {KS}\n        trustStore: {KS}\n"
    trust_only = f"      encryption:\n        trustStore: {KS}\n"
    rc, data = mesh.create(_doc("geo-mesh", _region("Gateway", full)), filename="gw.yaml")
    assert rc == 0, data
    # Leave Gateway mode, re-declaring encryption with only a trust store.
    rc, data = _update(mesh, "geo-mesh", _region("Internal", trust_only), "u1.yaml")
    assert rc == 0, data
    # Back to Gateway, still without a transport key store: must be rejected.
    rc, data = _update(mesh, "geo-mesh", _region("Gateway", trust_only), "u2.yaml")
    assert rc == 1, data
    assert (TKS, "required") in error_set(data)
    assert _expose(mesh, "geo-mesh")["expose"]["type"] == "Internal"


def test_gateway_keystore_explicit_null_rejected_on_expose_change(mesh):
    full = f"      encryption:\n        transportKeyStore: {KS}\n        trustStore: {KS}\n"
    rc, data = mesh.create(_doc("geo-mesh", _region("Internal", full)), filename="in.yaml")
    assert rc == 0, data
    # Switch to Gateway while explicitly clearing the transport key store.
    body = _region(
        "Gateway",
        f"      encryption:\n        transportKeyStore: null\n        trustStore: {KS}\n",
    )
    rc, data = _update(mesh, "geo-mesh", body, "u1.yaml")
    assert rc == 1, data
    assert (TKS, "required") in error_set(data)
    local = _expose(mesh, "geo-mesh")
    assert local["expose"]["type"] == "Internal"
    assert "transportKeyStore" in local["encryption"]
