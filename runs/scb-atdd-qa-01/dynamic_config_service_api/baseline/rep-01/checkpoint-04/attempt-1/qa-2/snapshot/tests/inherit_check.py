import os, sys
sys.path.insert(0, os.path.dirname(__file__))
import io, contextlib
with contextlib.redirect_stdout(io.StringIO()):
    import smoke  # noqa: runs smoke scenarios against a fresh store
from smoke import req, cs
cs.STORE = cs.Store()
S = {"env": "prod", "app": "billing"}
print(req("/v1/configs/base", {"scope": {"env": "prod"}, "config": {"db": {"host": "prod.db", "pool": 4}}}))
print(req("/v1/configs/billing", {"scope": S, "includes": [{"name": "base", "scope": {"env": "prod"}}], "config": {"db": {"pool": 8}, "feature_flags": ["a", "b"]}}))
print(req("/v1/configs/billing", {"scope": S, "config": {"db": {"pool": 16}}, "inherits_active": True}))
print(req("/v1/configs/billing:resolve", {"scope": S}))
print(req("/v1/configs/billing:rollback", {"scope": S, "to_version": 1}))
print(req("/v1/configs/billing:resolve", {"scope": S, "version": 2, "dry_run": True}))
print(req("/v1/configs/billing", {"scope": S, "config": {"z": 1}}))
print(req("/v1/configs/billing:resolve", {"scope": S}))
