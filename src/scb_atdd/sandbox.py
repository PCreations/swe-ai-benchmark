"""Per-invocation Claude Code settings: permissions + OS sandbox, identical for both arms.

Two layers are needed because they cover different tools
(code.claude.com/docs/en/sandboxing: "A denyRead entry doesn't stop the Read
tool"):

* ``sandbox.*``  -> Bash and its child processes (bubblewrap / Seatbelt);
* ``permissions.*`` -> built-in file tools (Read, Edit, Write, Glob, Grep).

Under ``dontAsk`` every tool call not explicitly allowed is auto-denied, so the
allow list is the positive boundary: file tools may only touch ``./**`` (the
workspace). Protected paths are additionally denied in both layers.

Path syntax: ``//abs/path`` (absolute) is used everywhere. On POSIX a leading
``//`` resolves to ``/``, so the rule is correct whether a given settings key
treats it as "absolute" or literally. This must still be confirmed end to end
with ``scb-atdd doctor --probe-isolation`` (consumes a small amount of quota).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

# Home-relative locations holding credentials or personal secrets.
SENSITIVE_HOME_PATHS = (
    ".claude", ".claude.json", ".ssh", ".aws", ".azure", ".config/gcloud", ".gnupg",
    ".netrc", ".git-credentials", ".config/gh", ".docker", ".kube", ".npmrc",
    ".pypirc", ".codex", ".gemini", ".local/share/opencode", "Library/Keychains",
)


def abs_rule(path: Path) -> str:
    return "/" + str(path.resolve())


@dataclass(frozen=True)
class SandboxPolicy:
    workspace: Path
    protected_paths: tuple[Path, ...]
    tools: tuple[str, ...]
    disallowed_tools: tuple[str, ...]
    network_allowed_domains: tuple[str, ...]
    permission_mode: str = "dontAsk"


def default_protected_paths(project_root: Path, home: Path, extra: Iterable[str | Path] = ()) -> tuple[Path, ...]:
    """Project tree (upstream clones, runs, evaluator output) + credential stores."""
    paths = [project_root.resolve()]
    paths += [home / p for p in SENSITIVE_HOME_PATHS]
    paths += [Path(p).expanduser().resolve() for p in extra]
    seen: dict[str, Path] = {}
    for p in paths:
        seen.setdefault(str(p), p)
    return tuple(seen.values())


_FILE_TOOLS_ALLOW = {
    "Read": ["Read(./**)"],
    "Edit": ["Edit(./**)"],
    "Write": ["Write(./**)"],
    "Glob": ["Glob"],
    "Grep": ["Grep"],
}


def build_settings(policy: SandboxPolicy) -> dict:
    allow: list[str] = []
    for tool in policy.tools:
        allow += _FILE_TOOLS_ALLOW.get(tool, [tool])
    deny = list(policy.disallowed_tools)
    for p in policy.protected_paths:
        for tool in ("Read", "Edit", "Write"):
            deny += [f"{tool}({abs_rule(p)})", f"{tool}({abs_rule(p)}/**)"]
    return {
        "permissions": {
            "defaultMode": policy.permission_mode,
            "allow": allow,
            "deny": deny,
        },
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,  # never fall back to unsandboxed commands
            "allowUnsandboxedCommands": False,  # no dangerouslyDisableSandbox escape hatch
            "autoAllowBashIfSandboxed": True,
            "filesystem": {
                "allowWrite": [abs_rule(policy.workspace)],
                "denyRead": [abs_rule(p) for p in policy.protected_paths],
            },
            "network": {"allowedDomains": list(policy.network_allowed_domains)},
        },
        "disableAllHooks": True,
        "enableAllProjectMcpServers": False,
    }


def write_settings(policy: SandboxPolicy, dest: Path) -> tuple[Path, str]:
    """Write settings JSON (outside the workspace) and return (path, sha256)."""
    text = json.dumps(build_settings(policy), indent=2, sort_keys=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text)
    return dest, hashlib.sha256(text.encode()).hexdigest()


class IsolationError(RuntimeError):
    """The agent zone could reach protected material."""


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def verify_isolation(policy: SandboxPolicy, settings_path: Path | None = None) -> list[str]:
    """Static, model-free isolation checks. Returns a list of problems (empty = OK)."""
    problems: list[str] = []
    ws = policy.workspace
    if not ws.is_dir():
        return [f"workspace {ws} does not exist"]
    for p in policy.protected_paths:
        if _is_within(ws, p):
            problems.append(f"workspace {ws} is inside protected path {p}")
        if _is_within(p, ws):
            problems.append(f"protected path {p} is inside the workspace")
    if settings_path is not None and _is_within(settings_path, ws):
        problems.append("settings file is inside the workspace (agent could edit it)")
    for root, dirs, files in os.walk(ws):
        for name in dirs + files:
            entry = Path(root) / name
            if entry.is_symlink():
                target = entry.resolve()
                if not _is_within(target, ws):
                    problems.append(f"symlink {entry.relative_to(ws)} points outside the workspace")
    return problems


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def find_leaked_content(workspace: Path, hidden_files: Sequence[Path]) -> list[str]:
    """Return workspace files whose bytes equal any hidden file (tests, solutions, future specs)."""
    hidden = {}
    for f in hidden_files:
        if f.is_file() and f.stat().st_size > 0:
            hidden[sha256_file(f)] = f
    leaks = []
    for root, _dirs, files in os.walk(workspace):
        for name in files:
            p = Path(root) / name
            if p.is_symlink() or not p.is_file():
                continue
            digest = sha256_file(p)
            if digest in hidden:
                leaks.append(f"{p.relative_to(workspace)} == {hidden[digest].name}")
    return sorted(leaks)
