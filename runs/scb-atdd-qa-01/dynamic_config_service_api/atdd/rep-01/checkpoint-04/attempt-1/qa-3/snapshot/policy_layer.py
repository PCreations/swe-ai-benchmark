"""Organization-level guardrails: policy bundles, bindings and evaluation.

Mixed into the config server's ``Store``.  All methods that touch state
expect to be called with ``self.lock`` held, except the public endpoint
methods which take it themselves.
"""
import base64
import binascii
import io
import json
import posixpath
import tarfile
import time
from datetime import datetime, timezone

import rego_engine

MAX_BUNDLES = 500
MAX_BUNDLE_VERSIONS = 200
MAX_POLICY_BINDINGS = 5000
MAX_MODULE_BYTES = 1024 * 1024
MAX_GRAPH = 2000
MAX_VIOLATIONS = 1000
EVAL_BUDGET_S = 0.5
DEFAULT_GRAPH_KEYS = ["env", "tenant"]


_CS = None


def set_api(module):
    """The server module injects itself (it may be running as __main__)."""
    global _CS
    _CS = module


def _api():
    return _CS


def _err(status, code, msg, details=None):
    return _api().ApiError(status, code, msg, details or {})


def policy_invalid(msg, **d):
    return _err(422, "policy_invalid", msg, d)


def policy_not_found(msg, **d):
    return _err(404, "policy_not_found", msg, d)


def policy_conflict(msg, **d):
    return _err(409, "policy_conflict", msg, d)


def invalid(msg, **d):
    return _err(400, "invalid_input", msg, d)


def too_large(msg, **d):
    return _err(413, "too_large", msg, d)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _pointer_get(doc, path):
    if path == "":
        return True, doc
    if not isinstance(path, str) or not path.startswith("/"):
        return False, None
    cur = doc
    for raw in path[1:].split("/"):
        tok = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and tok in cur:
            cur = cur[tok]
        elif isinstance(cur, list) and tok.isdigit() and int(tok) < len(cur):
            cur = cur[int(tok)]
        else:
            return False, None
    return True, cur


def _compact(v):
    return json.dumps(v, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _selector_text(sel):
    return " ".join("%s=%s" % (k, sel[k]) for k in sorted(sel))


def _read_tarball(b64):
    if not isinstance(b64, str):
        raise policy_invalid("tarball_b64 must be a base64 string", field="tarball_b64")
    try:
        blob = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise policy_invalid("tarball_b64 is not valid base64", field="tarball_b64")
    modules, data = {}, {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tf:
            for member in tf.getmembers():
                if member.isdir():
                    continue
                if not member.isfile():
                    raise policy_invalid("bundle may only contain regular files",
                                         member=member.name)
                name = posixpath.normpath(member.name.lstrip("./") or member.name)
                if name.startswith("/") or name.startswith("..") or "/../" in name:
                    raise policy_invalid("bundle paths must be relative", member=member.name)
                base = posixpath.basename(name)
                if name.endswith(".rego"):
                    total += member.size
                    if total > MAX_MODULE_BYTES:
                        raise too_large("rego modules exceed 1 MiB",
                                        max_bytes=MAX_MODULE_BYTES)
                    content = tf.extractfile(member).read()
                    try:
                        modules[name] = content.decode("utf-8")
                    except UnicodeDecodeError:
                        raise policy_invalid("rego modules must be UTF-8", member=name)
                elif base == "data.json":
                    content = tf.extractfile(member).read()
                    try:
                        value = json.loads(content.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        raise policy_invalid("invalid data.json", member=name)
                    parts = [p for p in posixpath.dirname(name).split("/") if p]
                    cur = data
                    for p in parts:
                        cur = cur.setdefault(p, {})
                        if not isinstance(cur, dict):
                            raise policy_invalid("conflicting data.json", member=name)
                    if parts:
                        if not isinstance(value, dict):
                            raise policy_invalid("data.json must be an object", member=name)
                        cur.update(value)
                    else:
                        if not isinstance(value, dict):
                            raise policy_invalid("data.json must be an object", member=name)
                        data.update(value)
                # other files (.manifest, signatures) are ignored
    except (tarfile.TarError, EOFError, OSError):
        raise policy_invalid("tarball_b64 is not a valid tar.gz archive", field="tarball_b64")
    return modules, data


class PolicyMixin:
    def _init_policies(self):
        self.bundles = {}          # name -> [version record]
        self.pbindings = []        # list of binding dicts
        self.next_binding_id = 1

    # -- bundles -----------------------------------------------------------

    def create_bundle(self, bname, body):
        has_modules = body.get("rego_modules") is not None
        has_tar = body.get("tarball_b64") is not None
        if has_modules == has_tar:
            raise policy_invalid("exactly one of rego_modules or tarball_b64 is required")
        metadata = body.get("metadata")
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise invalid("metadata must be an object", field="metadata")
        data = body.get("data")
        if has_tar:
            modules, tar_data = _read_tarball(body["tarball_b64"])
            if data is None:
                data = tar_data
        else:
            modules = body["rego_modules"]
            if not isinstance(modules, dict) or not modules:
                raise policy_invalid("rego_modules must be a non-empty object of strings",
                                     field="rego_modules")
            total = 0
            for k, v in modules.items():
                if not isinstance(v, str) or not k:
                    raise policy_invalid("rego_modules values must be strings",
                                         field="rego_modules")
                total += len(v.encode("utf-8"))
            if total > MAX_MODULE_BYTES:
                raise too_large("rego modules exceed 1 MiB", max_bytes=MAX_MODULE_BYTES)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise policy_invalid("data must be an object", field="data")
        if not modules:
            raise policy_invalid("bundle contains no rego modules")
        try:
            compiled = rego_engine.compile_bundle(modules, data)
        except rego_engine.RegoError as e:
            raise policy_invalid("bundle failed to compile: %s" % e, reason=str(e))
        except RecursionError:
            raise policy_invalid("bundle failed to compile: nesting too deep")
        # entrypoints must evaluate to arrays
        sample = {"target": {"name": "", "scope": {}, "version_used": None,
                             "resolved_config": {}, "provenance": []},
                  "graph": {"by_name": {}, "members": []}, "now": _now()}
        try:
            rego_engine.evaluate(compiled, sample, time.monotonic() + 0.2)
        except rego_engine.EvalError as e:
            if "is not an array" in str(e):
                raise policy_invalid(str(e))
        except (rego_engine.EvalTimeout, RecursionError):
            pass
        with self.lock:
            versions = self.bundles.get(bname)
            if versions is None and len(self.bundles) >= MAX_BUNDLES:
                raise policy_conflict("maximum number of bundles reached",
                                      max_bundles=MAX_BUNDLES)
            if versions is not None and len(versions) >= MAX_BUNDLE_VERSIONS:
                raise policy_conflict("maximum number of bundle versions reached",
                                      max_versions=MAX_BUNDLE_VERSIONS)
            if versions is None:
                versions = self.bundles[bname] = []
            versions.append({"rego_modules": dict(modules), "data": data,
                             "metadata": metadata, "compiled": compiled})
            return {"bundle_name": bname, "version": len(versions)}

    def _bundle(self, bname, version):
        versions = self.bundles.get(bname)
        if versions is None:
            raise policy_not_found("bundle not found", bundle=bname)
        if not _is_int(version) or not 1 <= version <= len(versions):
            raise policy_not_found("bundle version not found", bundle=bname, version=version)
        return versions[version - 1]

    def list_bundle_versions(self, bname, body):
        with self.lock:
            versions = self.bundles.get(bname)
            if versions is None:
                raise policy_not_found("bundle not found", bundle=bname)
            return {"bundle_name": bname, "versions": [
                {"version": i + 1, "metadata": v["metadata"],
                 "modules": sorted(v["rego_modules"])}
                for i, v in enumerate(versions)]}

    def get_bundle_version(self, bname, version, body):
        with self.lock:
            rec = self._bundle(bname, version)
            return {"bundle_name": bname, "version": version,
                    "rego_modules": rec["rego_modules"], "data": rec["data"],
                    "metadata": rec["metadata"]}

    # -- bindings ----------------------------------------------------------

    def create_policy_binding(self, body):
        cs = _api()
        bundle = body.get("bundle")
        if not isinstance(bundle, dict) or not isinstance(bundle.get("name"), str) \
                or not bundle.get("name"):
            raise invalid("bundle.name is required", field="bundle")
        bver = bundle.get("version")
        if not _is_int(bver) or bver < 1:
            raise invalid("bundle.version must be a positive integer", field="bundle.version")
        selector = body.get("selector")
        cs.validate_scope(selector, "selector")
        if not selector:
            raise invalid("selector must be a non-empty object", field="selector")
        graph_keys = body.get("graph_keys")
        if graph_keys is None:
            graph_keys = list(DEFAULT_GRAPH_KEYS)
        if not isinstance(graph_keys, list) or any(
                not isinstance(k, str) or not k for k in graph_keys) \
                or len(set(graph_keys)) != len(graph_keys):
            raise invalid("graph_keys must be a list of unique non-empty strings",
                          field="graph_keys")
        priority = body.get("priority", 0)
        if priority is None:
            priority = 0
        if not _is_int(priority):
            raise invalid("priority must be an integer", field="priority")
        with self.lock:
            self._bundle(bundle["name"], bver)
            ref = {"name": bundle["name"], "version": bver}
            for b in self.pbindings:
                if b["bundle"] == ref and b["selector"] == selector \
                        and b["priority"] == priority:
                    raise policy_conflict("duplicate binding", binding_id=b["binding_id"])
            if len(self.pbindings) >= MAX_POLICY_BINDINGS:
                raise policy_conflict("maximum number of bindings reached",
                                      max_bindings=MAX_POLICY_BINDINGS)
            binding = {"binding_id": self.next_binding_id, "bundle": ref,
                       "selector": dict(selector), "graph_keys": list(graph_keys),
                       "priority": priority}
            self.next_binding_id += 1
            self.pbindings.append(binding)
            return dict(binding)

    def list_policy_bindings(self, body):
        with self.lock:
            return {"bindings": [dict(b) for b in self.pbindings]}

    def _stack_bindings(self, scope):
        matched = [b for b in self.pbindings
                   if all(scope.get(k) == v for k, v in b["selector"].items())]
        matched.sort(key=lambda b: (-b["priority"], b["bundle"]["name"],
                                    b["bundle"]["version"], b["binding_id"]))
        return matched

    @staticmethod
    def _stack_entry(b):
        return {"bundle": dict(b["bundle"]), "selector": dict(b["selector"]),
                "graph_keys": list(b["graph_keys"]), "priority": b["priority"]}

    def policy_stack(self, body):
        cs = _api()
        name = body.get("name")
        if not isinstance(name, str) or not name:
            raise invalid("name is required", field="name")
        scope = cs.require_scope(body)
        with self.lock:
            return {"name": name, "scope": scope,
                    "policy_stack": [self._stack_entry(b)
                                     for b in self._stack_bindings(scope)]}

    # -- evaluation --------------------------------------------------------

    def _graph_members(self, name, scope, graph_keys, cache):
        cs = _api()
        target_sk = cs.scope_key(scope)
        members = []
        for (n, sk), pair in self.pairs.items():
            if pair.active is None or (n == name and sk == target_sk):
                continue
            mscope = json.loads(sk)
            if any(mscope.get(k) != scope.get(k) for k in graph_keys):
                continue
            members.append((n, sk, mscope, pair.active))
        members.sort(key=lambda m: (m[0], m[1]))
        out = []
        for n, sk, mscope, ver in members:
            key = (n, sk, ver)
            if key not in cache:
                try:
                    cache[key] = cs.Resolver(self).resolve_root(n, mscope, ver)
                except cs.ApiError:
                    cache[key] = None
            if cache[key] is not None:
                out.append({"name": n, "scope": mscope, "version_used": ver,
                            "resolved_config": cache[key]})
        return out

    def run_policies(self, name, scope, version, resolved, provenance=None,
                     include_graph=True, only_bundle=None):
        """Evaluate the policy stack for a target.  Returns the canonical result.
        Raises 408 evaluation_timeout."""
        cs = _api()
        bindings = self._stack_bindings(scope)
        if only_bundle is not None:
            bindings = [b for b in bindings if b["bundle"] == only_bundle]
        target_doc = {"name": name, "scope": scope, "version_used": version}
        target_in = dict(target_doc, resolved_config=resolved,
                         provenance=provenance or [])
        now = _now()
        cache = {}
        violations = {}
        graph_truncated = False
        stack = [self._stack_entry(b) for b in bindings]
        for b in bindings:
            others = self._graph_members(name, scope, b["graph_keys"], cache) \
                if include_graph else []
            if len(others) + 1 > MAX_GRAPH:
                graph_truncated = True
                others = others[:MAX_GRAPH - 1]
            members = sorted([dict(target_doc, resolved_config=resolved)] + others,
                             key=lambda m: (m["name"], cs.scope_key(m["scope"])))
            by_name = {}
            by_name[name] = dict(target_doc, resolved_config=resolved)
            for m in members:
                by_name.setdefault(m["name"], m)
            by_name = {k: by_name[k] for k in sorted(by_name)}
            ctx = {"target": target_in,
                   "graph": {"by_name": by_name, "members": members},
                   "now": now}
            rec = self._bundle(b["bundle"]["name"], b["bundle"]["version"])
            try:
                deny, warn = rego_engine.evaluate(rec["compiled"], ctx,
                                                  time.monotonic() + EVAL_BUDGET_S)
            except rego_engine.EvalTimeout:
                partial = self._result(stack, violations, graph_truncated)
                raise cs.ApiError(408, "evaluation_timeout",
                                  "policy evaluation exceeded 500 ms",
                                  dict(partial, bundle=dict(b["bundle"]), partial=True))
            except (rego_engine.EvalError, RecursionError) as e:
                deny = [{"id": "policy_evaluation_error", "message": str(e) or
                         "policy evaluation failed", "path": "", "target": name}]
                warn = []
            for severity, items in (("error", deny), ("warn", warn)):
                for item in items:
                    v = self._violation(b["bundle"], severity, item, name, target_doc,
                                        by_name)
                    violations.setdefault(_compact(v), v)
        return self._result(stack, violations, graph_truncated)

    @staticmethod
    def _violation(bundle, severity, item, name, target_doc, by_name):
        if not isinstance(item, dict):
            item = {"message": item if isinstance(item, str) else _compact(item)}
        tname = item.get("target")
        if not isinstance(tname, str) or tname == name:
            target = dict(target_doc)
        elif tname in by_name:
            m = by_name[tname]
            target = {"name": tname, "scope": m["scope"], "version_used": m["version_used"]}
        else:
            target = {"name": tname, "scope": target_doc["scope"], "version_used": None}
        rid = item.get("id", item.get("rule_id", ""))
        path = item.get("path", "")
        msg = item.get("message", item.get("msg", ""))
        v = {"policy": dict(bundle), "target": target,
             "rule_id": rid if isinstance(rid, str) else _compact(rid),
             "severity": severity,
             "path": path if isinstance(path, str) else "",
             "message": msg if isinstance(msg, str) else _compact(msg)}
        if "evidence" in item:
            v["evidence"] = item["evidence"]
        else:
            doc = by_name.get(target["name"], {}).get("resolved_config")
            found, actual = _pointer_get(doc, v["path"]) if (
                isinstance(doc, (dict, list)) and v["path"]) else (False, None)
            ev = {"actual": actual if found else None}
            if "expected" in item:
                ev["expected"] = item["expected"]
            elif isinstance(ev["actual"], bool):
                ev["expected"] = not ev["actual"]
            v["evidence"] = ev
        return v

    @staticmethod
    def _result(stack, violations, graph_truncated):
        items = sorted(violations.values(), key=lambda v: (
            v["target"]["name"], v["policy"]["name"], v["policy"]["version"],
            v["rule_id"], v["path"], v["severity"], v["message"], _compact(v)))
        out = {"policy_stack": stack}
        if len(items) > MAX_VIOLATIONS:
            items = items[:MAX_VIOLATIONS]
            out["truncated"] = True
        out["violations"] = items
        out["tally"] = {"errors": sum(1 for v in items if v["severity"] == "error"),
                        "warnings": sum(1 for v in items if v["severity"] == "warn")}
        if graph_truncated:
            out["details"] = {"graph_truncated": True}
        return out

    def _resolve_target(self, name, scope, version):
        cs = _api()
        pair = self.get_pair(name, scope)
        if version is None:
            # default to the active version; configs that were never activated
            # are evaluated at their latest draft
            version = pair.active if pair.active is not None else len(pair.versions)
        self.get_version(pair, name, scope, version)
        resolver = cs.Resolver(self)
        resolved = resolver.resolve_root(name, scope, version)
        provenance = [{"name": n, "scope": s, "version_used": v}
                      for (n, _sk, v, s) in resolver.graph]
        return version, resolved, provenance

    def evaluate_policies(self, body):
        cs = _api()
        name = body.get("name")
        if not isinstance(name, str) or not name:
            raise invalid("name is required", field="name")
        scope = cs.require_scope(body)
        version = body.get("version")
        if version is not None:
            version = cs.parse_version(version)
        include_graph = body.get("include_graph", True)
        if include_graph is None:
            include_graph = True
        if not isinstance(include_graph, bool):
            raise invalid("include_graph must be a boolean", field="include_graph")
        with self.lock:
            version, resolved, prov = self._resolve_target(name, scope, version)
            ref, schema = self.effective_schema(name, scope, {})
            if ref is not None:
                cs.validate_against(schema, resolved)
            return self.run_policies(name, scope, version, resolved, prov, include_graph)

    def explain_violation(self, body):
        cs = _api()
        viol = body.get("violation")
        if not isinstance(viol, dict):
            raise invalid("violation is required", field="violation")
        pol = viol.get("policy")
        if not isinstance(pol, dict) or not isinstance(pol.get("name"), str):
            raise invalid("violation.policy is required", field="violation.policy")
        target = viol.get("target")
        if not isinstance(target, dict) or not isinstance(target.get("name"), str):
            raise invalid("violation.target is required", field="violation.target")
        scope = cs.validate_scope(target.get("scope", {}), "violation.target.scope")
        rule_id = viol.get("rule_id")
        if not isinstance(rule_id, str):
            raise invalid("violation.rule_id must be a string", field="violation.rule_id")
        path = viol.get("path", "")
        if path is None:
            path = ""
        if not isinstance(path, str):
            raise invalid("violation.path must be a string", field="violation.path")
        version = target.get("version_used", target.get("version"))
        if version is not None:
            version = cs.parse_version(version)
        with self.lock:
            bundle = {"name": pol["name"], "version": pol.get("version")}
            self._bundle(bundle["name"], bundle["version"])
            name = target["name"]
            version, resolved, prov = self._resolve_target(name, scope, version)
            matched = [b for b in self._stack_bindings(scope) if b["bundle"] == bundle]
            lines = []
            if matched:
                sel = matched[0]["selector"]
                lines.append("Selector matched: %s" % _selector_text(sel))
            else:
                sel = scope
                lines.append("Selector matched: none (bundle %s@%d is not bound to this "
                             "target)" % (bundle["name"], bundle["version"]))
            ident = "%s@%s" % (name, "/".join(scope[k] for k in sorted(scope)))
            found, value = _pointer_get(resolved, path)
            shown = _compact(value) if found else "<undefined>"
            lines.append("Resolved %s %s = %s" % (ident, path or "/", shown))
            hit = None
            if matched:
                result = self.run_policies(name, scope, version, resolved, prov,
                                           only_bundle=bundle)
                for v in result["violations"]:
                    if v["rule_id"] == rule_id and v["policy"] == bundle \
                            and v["target"]["name"] == name and (not path or v["path"] == path):
                        hit = v
                        break
            if hit is None:
                lines.append("Rule %s did not fire for the current configuration" % rule_id)
                lines.append("Decision: ALLOW")
            else:
                ev = hit.get("evidence")
                if isinstance(ev, dict) and "expected" in ev:
                    lines.append("Rule %s expects %s when %s" % (
                        rule_id, _compact(ev["expected"]), _selector_text(sel)))
                else:
                    lines.append("Rule %s: %s" % (rule_id, hit["message"]))
                if hit["severity"] == "error":
                    lines.append("Decision: DENY (error)")
                else:
                    lines.append("Decision: WARN (warning)")
            return {"explain": lines}


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
