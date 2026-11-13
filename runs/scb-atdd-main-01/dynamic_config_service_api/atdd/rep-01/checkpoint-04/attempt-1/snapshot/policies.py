"""Organization guardrails: policy bundles, bindings, stacks and evaluation."""

import base64
import binascii
import io
import json
import tarfile
import time
from datetime import datetime, timezone
from urllib.parse import unquote

import config_server as cs
import rego
from config_server import ApiError, STORE, invalid

MAX_BUNDLES = 500
MAX_BUNDLE_VERSIONS = 200
MAX_BINDINGS = 5000
MAX_MODULES_BYTES = 1024 * 1024
MAX_TARBALL_BYTES = 8 * 1024 * 1024
MAX_GRAPH = 2000
MAX_VIOLATIONS = 1000
EVAL_BUDGET = 0.5
DEFAULT_GRAPH_KEYS = ["env", "tenant"]
ENTRY_PACKAGE = ("guardrails",)
ENTRYPOINTS = ("deny", "warn")


def not_found(message, **details):
    return ApiError("policy_not_found", message, details)


def now_rfc3339():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- bundles


def _modules_from_tarball(b64):
    if not isinstance(b64, str):
        raise invalid("tarball_b64 must be a string", field="tarball_b64")
    try:
        blob = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError("policy_invalid", "tarball_b64 is not valid base64", {"field": "tarball_b64"})
    modules, data = {}, {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
            for member in tar:
                if member.isdir():
                    continue
                if not member.isfile():
                    raise ApiError(
                        "policy_invalid", "bundle archive may only contain regular files", {"member": member.name}
                    )
                path = member.name.lstrip("./").lstrip("/")
                if ".." in path.split("/"):
                    raise ApiError("policy_invalid", "bundle archive paths must be relative", {"member": member.name})
                total += member.size
                if total > MAX_TARBALL_BYTES:
                    raise ApiError("too_large", "bundle archive is too large", {"max_bytes": MAX_TARBALL_BYTES})
                content = tar.extractfile(member).read()
                if path.endswith(".rego"):
                    try:
                        modules[path] = content.decode("utf-8")
                    except UnicodeDecodeError:
                        raise ApiError("policy_invalid", "rego module is not UTF-8", {"module": path})
                elif path == "data.json" or path.endswith("/data.json"):
                    try:
                        doc = json.loads(content.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        raise ApiError("policy_invalid", "data.json is not valid JSON", {"member": path})
                    cur = data
                    for part in path.split("/")[:-1]:
                        cur = cur.setdefault(part, {})
                        if not isinstance(cur, dict):
                            raise ApiError("policy_invalid", "conflicting data documents", {"member": path})
                    if not isinstance(doc, dict):
                        raise ApiError("policy_invalid", "data.json must contain an object", {"member": path})
                    cur.update(doc)
    except (tarfile.TarError, EOFError, OSError):
        raise ApiError("policy_invalid", "tarball_b64 is not a valid tar archive", {"field": "tarball_b64"})
    return modules, data


def compile_or_raise(modules, data):
    try:
        compiled = rego.compile_bundle(modules, data)
    except rego.RegoError as e:
        raise ApiError("policy_invalid", f"bundle cannot be compiled: {e.message}", e.details())
    except RecursionError:
        raise ApiError("policy_invalid", "bundle nesting too deep", {"reason": "too_deep"})
    rules = compiled.packages.get(ENTRY_PACKAGE, {})
    missing = [e for e in ENTRYPOINTS if e not in rules or any(r.kind == "func" for r in rules[e])]
    if missing:
        raise ApiError(
            "policy_invalid",
            "bundle must define data.guardrails.deny and data.guardrails.warn",
            {"missing_entrypoints": [f"data.guardrails.{m}" for m in missing]},
        )
    # Trial evaluation: entrypoints must evaluate to arrays/sets.
    trial = {"target": {"name": "", "scope": {}, "version_used": None, "resolved_config": {}},
             "graph": {"by_name": {}, "members": []}, "now": now_rfc3339()}
    try:
        rego.evaluate_entrypoints(compiled, ENTRY_PACKAGE, ENTRYPOINTS, trial, time.monotonic() + EVAL_BUDGET)
    except rego.EvalError as e:
        if "must evaluate" in str(e):
            raise ApiError("policy_invalid", str(e), {"reason": "entrypoint_not_array"})
    except (rego.EvalTimeout, RecursionError):
        pass
    return compiled


def handle_bundle_create(bname, body):
    has_mod = "rego_modules" in body
    has_tar = "tarball_b64" in body
    if has_mod == has_tar:
        raise invalid("exactly one of rego_modules or tarball_b64 is required", field="rego_modules")
    data = body.get("data")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise invalid("data must be an object", field="data")
    metadata = body.get("metadata")
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        raise invalid("metadata must be an object", field="metadata")
    if has_mod:
        modules = body["rego_modules"]
        if not isinstance(modules, dict):
            raise invalid("rego_modules must be an object of file name to source", field="rego_modules")
        for k, v in modules.items():
            if not k or not isinstance(v, str):
                raise invalid("rego_modules values must be strings", field=f"rego_modules.{k}")
    else:
        modules, tar_data = _modules_from_tarball(body["tarball_b64"])
        if tar_data:
            merged = dict(tar_data)
            merged.update(data)
            data = merged
    size = sum(len(k.encode("utf-8")) + len(v.encode("utf-8")) for k, v in modules.items())
    if size > MAX_MODULES_BYTES:
        raise ApiError("too_large", "rego_modules exceed 1 MiB", {"max_bytes": MAX_MODULES_BYTES, "bytes": size})
    if not modules:
        raise ApiError("policy_invalid", "bundle contains no rego modules", {"field": "rego_modules"})
    compiled = compile_or_raise(modules, data)
    with STORE.lock:
        versions = STORE.policy_bundles.get(bname)
        if versions is None:
            if len(STORE.policy_bundles) >= MAX_BUNDLES:
                raise ApiError("policy_conflict", "maximum number of bundles reached", {"max": MAX_BUNDLES})
            versions = STORE.policy_bundles[bname] = []
        if len(versions) >= MAX_BUNDLE_VERSIONS:
            raise ApiError(
                "policy_conflict", "maximum number of bundle versions reached", {"max": MAX_BUNDLE_VERSIONS}
            )
        number = len(versions) + 1
        versions.append({
            "version": number,
            "rego_modules": cs.copy_json(modules),
            "data": cs.copy_json(data),
            "metadata": cs.copy_json(metadata),
            "compiled": compiled,
        })
        return 201, {"bundle_name": bname, "version": number}


def lookup_bundle(bname, number):
    versions = STORE.policy_bundles.get(bname)
    if not versions:
        raise not_found("policy bundle not found", bundle_name=bname)
    if not cs.is_int(number) or not 1 <= number <= len(versions):
        raise not_found("policy bundle version not found", bundle_name=bname, version=number)
    return versions[number - 1]


def handle_bundle_list(bname, body):
    with STORE.lock:
        versions = STORE.policy_bundles.get(bname)
        if not versions:
            raise not_found("policy bundle not found", bundle_name=bname)
        out = [
            {"version": v["version"], "metadata": v["metadata"], "modules": sorted(v["rego_modules"])}
            for v in versions
        ]
        return 200, {"bundle_name": bname, "versions": cs.copy_json(out)}


def handle_bundle_get(bname, number, body):
    with STORE.lock:
        b = lookup_bundle(bname, number)
        return 200, cs.copy_json({
            "bundle_name": bname,
            "version": b["version"],
            "rego_modules": b["rego_modules"],
            "data": b["data"],
            "metadata": b["metadata"],
        })


# --------------------------------------------------------------------------- bindings


def parse_bundle_ref(value, field="bundle"):
    if not isinstance(value, dict):
        raise invalid(f"{field} must be an object with name and version", field=field)
    name = value.get("name")
    if not isinstance(name, str) or not name:
        raise invalid(f"{field}.name must be a non-empty string", field=f"{field}.name")
    cs.validate_version_value(value.get("version"), f"{field}.version")
    return name, value["version"]


def handle_binding_create(body):
    bname, bver = parse_bundle_ref(body.get("bundle"))
    selector = body.get("selector")
    if not isinstance(selector, dict) or not selector:
        raise invalid("selector must be a non-empty object of string to string", field="selector")
    for k, v in selector.items():
        if not k or not isinstance(v, str):
            raise invalid("selector values must be strings", field=f"selector.{k}")
    graph_keys = body.get("graph_keys")
    if graph_keys is None:
        graph_keys = list(DEFAULT_GRAPH_KEYS)
    if not isinstance(graph_keys, list) or not all(isinstance(k, str) and k for k in graph_keys):
        raise invalid("graph_keys must be a list of non-empty strings", field="graph_keys")
    seen = []
    for k in graph_keys:
        if k not in seen:
            seen.append(k)
    graph_keys = seen
    priority = body.get("priority", 0)
    if not cs.is_int(priority):
        raise invalid("priority must be an integer", field="priority")
    with STORE.lock:
        lookup_bundle(bname, bver)
        sel_key = cs.scope_key(selector)
        for b in STORE.policy_bindings:
            if (b["bundle"]["name"], b["bundle"]["version"], b["priority"]) == (bname, bver, priority) and \
                    cs.scope_key(b["selector"]) == sel_key:
                raise ApiError(
                    "policy_conflict",
                    "a binding with this selector already exists for this bundle and priority",
                    {"binding_id": b["binding_id"]},
                )
        if len(STORE.policy_bindings) >= MAX_BINDINGS:
            raise ApiError("policy_conflict", "maximum number of bindings reached", {"max": MAX_BINDINGS})
        binding = {
            "binding_id": len(STORE.policy_bindings) + 1,
            "bundle": {"name": bname, "version": bver},
            "selector": dict(selector),
            "graph_keys": graph_keys,
            "priority": priority,
        }
        STORE.policy_bindings.append(binding)
        return 201, cs.copy_json(binding)


def handle_binding_list(body):
    with STORE.lock:
        return 200, {"bindings": cs.copy_json(STORE.policy_bindings)}


def stack_entry(b):
    return {"bundle": dict(b["bundle"]), "selector": dict(b["selector"]),
            "graph_keys": list(b["graph_keys"]), "priority": b["priority"]}


def matching_bindings(scope):
    out = [b for b in STORE.policy_bindings if all(scope.get(k) == v for k, v in b["selector"].items())]
    out.sort(key=lambda b: (-b["priority"], b["bundle"]["name"], b["bundle"]["version"], b["binding_id"]))
    return out


def _target_body(body):
    name = body.get("name")
    if not isinstance(name, str) or not name:
        raise invalid("name must be a non-empty string", field="name")
    return name, cs.get_scope(body)


def handle_stack(body):
    name, scope = _target_body(body)
    with STORE.lock:
        stack = [stack_entry(b) for b in matching_bindings(scope)]
        return 200, {"name": name, "scope": scope, "policy_stack": stack}


# --------------------------------------------------------------------------- evaluation


def build_graph(name, scope, ver, resolved, graph_keys, include_graph):
    target = {"name": name, "scope": dict(scope), "version_used": ver.number, "resolved_config": resolved}
    members = [target]
    truncated = False
    if include_graph:
        tkey = (name, cs.scope_key(scope))
        candidates = []
        for key, p in STORE.pairs.items():
            if key == tkey or p.active is None:
                continue
            if all(p.scope.get(k) == scope.get(k) for k in graph_keys):
                candidates.append(p)
        candidates.sort(key=lambda p: (p.name, cs.scope_key(p.scope)))
        for p in candidates:
            if len(members) >= MAX_GRAPH:
                truncated = True
                break
            v = p.get(p.active)
            try:
                res = cs.resolve_version(p.name, p.scope, v)
            except (ApiError, RecursionError):
                continue
            members.append({"name": p.name, "scope": dict(p.scope), "version_used": v.number, "resolved_config": res})
        members.sort(key=lambda m: (m["name"], cs.scope_key(m["scope"])))
    by_name = {}
    for m in members:
        if m["name"] not in by_name:
            by_name[m["name"]] = m
    by_name[name] = target
    by_name = {k: by_name[k] for k in sorted(by_name)}
    return {"by_name": by_name, "members": members}, truncated


def _violation(raw, severity, bundle_ref, target_info, graph):
    if not isinstance(raw, dict):
        raw = {"message": raw if isinstance(raw, str) else cs.cj(raw)}
    tname = raw.get("target")
    if not isinstance(tname, str) or not tname:
        tname = target_info["name"]
    if tname == target_info["name"]:
        tgt = target_info
    else:
        m = graph["by_name"].get(tname)
        if m is not None:
            tgt = {"name": tname, "scope": m["scope"], "version_used": m["version_used"]}
        else:
            tgt = {"name": tname, "scope": dict(target_info["scope"]), "version_used": None}
    rid = raw.get("id", raw.get("rule_id", ""))
    path = raw.get("path", "")
    msg = raw.get("message", raw.get("msg", ""))
    out = {
        "policy": dict(bundle_ref),
        "target": cs.copy_json(tgt),
        "rule_id": rid if isinstance(rid, str) else cs.cj(rid),
        "severity": severity,
        "path": path if isinstance(path, str) else cs.cj(path),
        "message": msg if isinstance(msg, str) else cs.cj(msg),
    }
    if "evidence" in raw:
        out["evidence"] = raw["evidence"]
    return out


def _vkey(v):
    return (v["target"]["name"], v["policy"]["name"], v["policy"]["version"], v["rule_id"], v["path"],
            v["severity"], v["message"], cs.cj(v))


def _finish(stack, violations, graph_truncated, truncated=False):
    uniq = {}
    for v in violations:
        uniq.setdefault(cs.cj(v), v)
    vs = sorted(uniq.values(), key=_vkey)
    if len(vs) > MAX_VIOLATIONS:
        vs = vs[:MAX_VIOLATIONS]
        truncated = True
    result = {
        "policy_stack": stack,
        "violations": vs,
        "tally": {
            "errors": sum(1 for v in vs if v["severity"] == "error"),
            "warnings": sum(1 for v in vs if v["severity"] == "warn"),
        },
    }
    if truncated:
        result["truncated"] = True
    if graph_truncated:
        result["details"] = {"graph_truncated": True}
    return cs._normalize_numbers(result)


def run_policies(name, scope, ver, resolved, include_graph=True, bindings=None):
    """Evaluate the policy stack for a target (lock held). Returns the result object."""
    if bindings is None:
        bindings = matching_bindings(scope)
    stack = [stack_entry(b) for b in bindings]
    if not bindings:
        return _finish([], [], False)
    target_info = {"name": name, "scope": dict(scope), "version_used": ver.number}
    graphs = {}
    violations = []
    graph_truncated = False
    now = now_rfc3339()
    deadline = time.monotonic() + EVAL_BUDGET
    for b in bindings:
        key = tuple(b["graph_keys"])
        if key not in graphs:
            graphs[key] = build_graph(name, scope, ver, resolved, b["graph_keys"], include_graph)
        graph, gt = graphs[key]
        graph_truncated = graph_truncated or gt
        bundle = lookup_bundle(b["bundle"]["name"], b["bundle"]["version"])
        target_doc = {
            "name": name,
            "scope": dict(scope),
            "version_used": ver.number,
            "resolved_config": resolved,
        }
        input_doc = {"target": target_doc, "graph": graph, "now": now}
        try:
            out = rego.evaluate_entrypoints(bundle["compiled"], ENTRY_PACKAGE, ENTRYPOINTS, input_doc, deadline)
        except rego.EvalTimeout:
            partial = _finish(stack, violations, graph_truncated)
            raise ApiError(
                "evaluation_timeout",
                "policy evaluation exceeded the 500 ms budget",
                {"budget_ms": int(EVAL_BUDGET * 1000), "partial_result": partial},
            )
        except (rego.EvalError, RecursionError) as e:
            raise ApiError(
                "policy_invalid",
                f"policy evaluation failed: {e}",
                {"bundle": dict(b["bundle"]), "reason": str(e) or type(e).__name__},
            )
        for sev, entry in (("error", "deny"), ("warn", "warn")):
            for raw in out[entry]:
                violations.append(_violation(raw, sev, b["bundle"], target_info, graph))
    return _finish(stack, violations, graph_truncated)


def _load_target(name, scope, version):
    p = STORE.require_pair(name, scope)
    number = p.active if version is None else version
    if number is None:
        raise ApiError("not_found", "config has no active version", {"name": name, "scope": scope})
    ver = p.get(number)
    if ver is None:
        raise ApiError("not_found", "version not found", {"name": name, "scope": scope, "version": number})
    return p, ver


def handle_evaluate(body):
    name, scope = _target_body(body)
    version = body.get("version")
    if version is not None:
        cs.validate_version_value(version, "version")
    include_graph = body.get("include_graph", True)
    if include_graph is None:
        include_graph = True
    if not isinstance(include_graph, bool):
        raise invalid("include_graph must be a boolean", field="include_graph")
    with STORE.lock:
        _, ver = _load_target(name, scope, version)
        resolved = cs.resolve_version(name, scope, ver)
        _, schema = cs.effective_schema(name, scope, None)
        if schema is not None:
            cs.check_valid(schema, resolved)
        return 200, run_policies(name, scope, ver, resolved, include_graph=include_graph)


# --------------------------------------------------------------------------- explain


def _scope_text(scope, sep):
    return sep.join(f"{k}={scope[k]}" for k in sorted(scope))


def _pointer_get(doc, ptr):
    cur = doc
    for part in cs._split_pointer(ptr):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(ptr)
    return cur


def handle_explain(body):
    v = body.get("violation")
    if not isinstance(v, dict):
        raise invalid("violation must be an object", field="violation")
    bname, bver = parse_bundle_ref(v.get("policy"), "violation.policy")
    target = v.get("target")
    if not isinstance(target, dict):
        raise invalid("violation.target must be an object", field="violation.target")
    tname = target.get("name")
    if not isinstance(tname, str) or not tname:
        raise invalid("violation.target.name must be a non-empty string", field="violation.target.name")
    scope = cs.validate_scope(target.get("scope", {}), "violation.target.scope")
    tversion = target.get("version_used", target.get("version"))
    if tversion is not None:
        cs.validate_version_value(tversion, "violation.target.version")
    rule_id = v.get("rule_id")
    if not isinstance(rule_id, str) or not rule_id:
        raise invalid("violation.rule_id must be a non-empty string", field="violation.rule_id")
    path = v.get("path", "")
    if not isinstance(path, str):
        raise invalid("violation.path must be a string", field="violation.path")

    with STORE.lock:
        bundle = lookup_bundle(bname, bver)
        lines = []
        bindings = [b for b in matching_bindings(scope) if b["bundle"] == {"name": bname, "version": bver}]
        if bindings:
            lines.append("Selector matched: " + _scope_text(bindings[0]["selector"], " "))
        else:
            lines.append(f"Selector matched: none (no binding of {bname}@{bver} applies to this scope)")
        label = f"{tname}@{'/'.join(scope[k] for k in sorted(scope))}"
        found = None
        try:
            _, ver = _load_target(tname, scope, tversion)
            resolved = cs.resolve_version(tname, scope, ver)
        except ApiError:
            ver = resolved = None
            lines.append(f"Resolved {label}: config not found")
        if resolved is not None:
            try:
                value = cs.cj(_pointer_get(resolved, path))
            except KeyError:
                value = "<undefined>"
            lines.append(f"Resolved {label} {path or '/'} = {value}")
            binding = bindings[0] if bindings else {
                "bundle": {"name": bname, "version": bver}, "selector": {}, "graph_keys": list(DEFAULT_GRAPH_KEYS),
                "priority": 0, "binding_id": 0,
            }
            try:
                result = run_policies(tname, scope, ver, resolved, bindings=[binding])
            except ApiError:
                result = {"violations": []}
            for cand in result["violations"]:
                if cand["rule_id"] == rule_id and cand["path"] == path and cand["target"]["name"] == tname:
                    found = cand
                    break
        hints = bundle["data"].get("explain") if isinstance(bundle["data"], dict) else None
        hint = hints.get(rule_id) if isinstance(hints, dict) else None
        if isinstance(hint, str):
            lines.append(hint)
        elif isinstance(hint, list) and all(isinstance(h, str) for h in hint):
            lines.extend(hint)
        elif found is not None:
            ev = found.get("evidence")
            if isinstance(ev, dict) and "expected" in ev:
                lines.append(f"Rule {rule_id} expects {cs.cj(ev['expected'])}: {found['message']}")
            else:
                lines.append(f"Rule {rule_id}: {found['message']}")
        else:
            lines.append(f"Rule {rule_id} did not fire for this target")
        if found is None:
            lines.append("Decision: ALLOW (no matching violation)")
        elif found["severity"] == "error":
            lines.append("Decision: DENY (error)")
        else:
            lines.append("Decision: WARN (warning)")
        return 200, {"explain": lines}


# --------------------------------------------------------------------------- routing


def route_policies(path, raw):
    rest = path[len("/v1/policies/"):]
    nf = ApiError("not_found", "route not found", {"method": "POST", "path": path})
    simple = {
        "bindings": handle_binding_create,
        "bindings:list": handle_binding_list,
        "stack": handle_stack,
        "evaluate": handle_evaluate,
        "explain": handle_explain,
    }
    if rest in simple:
        if rest == "bindings" and not raw.strip():
            raise invalid("request body is required")
        return simple[rest](cs.parse_body(raw))
    if not rest.startswith("bundles/"):
        raise nf
    parts = rest[len("bundles/"):].split("/")
    bname = unquote(parts[0])
    if not bname:
        raise invalid("bundle name must be a non-empty string", field="bundle_name")
    if len(parts) == 2:
        if parts[1] == "versions":
            if not raw.strip():
                raise invalid("request body is required")
            return handle_bundle_create(bname, cs.parse_body(raw))
        if parts[1] == "versions:list":
            return handle_bundle_list(bname, cs.parse_body(raw))
    if len(parts) == 3 and parts[1] == "versions" and parts[2].endswith(":get"):
        number = cs.parse_version_segment(unquote(parts[2][: -len(":get")]))
        return handle_bundle_get(bname, number, cs.parse_body(raw))
    raise nf
