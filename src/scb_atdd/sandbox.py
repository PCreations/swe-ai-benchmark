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
from collections.abc import Iterable, Mapping, Sequence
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
    extra_write: tuple[Path, ...] = ()  # e.g. the invocation's private temp dir


SECRET_ENV_MARKERS = ("TOKEN", "SECRET", "CREDENTIAL", "PASSWORD", "SOCK")


def host_secret_paths(env: Mapping[str, str], homes_root: Path = Path("/home")) -> list[Path]:
    """Secrets a hosting environment may leave on disk (e.g. a hosted Claude Code session's
    ingress-token file or messaging socket) + credential dirs of every local home.

    Any env var whose NAME contains a secret marker and whose value is an existing
    absolute path is protected together with its parent directory. Values are
    never read or printed.
    """
    out: list[Path] = []
    for name, value in env.items():
        if any(m in name.upper() for m in SECRET_ENV_MARKERS) and value.startswith("/"):
            path = Path(value)
            if path.exists():
                out += [path, path.parent]
    if homes_root.is_dir():
        for home in sorted(homes_root.iterdir()):
            if home.is_dir():
                out += [home / p for p in SENSITIVE_HOME_PATHS if (home / p).exists()]
    return out


def temp_roots(env: Mapping[str, str], *, keep: Path | None = None,
               tmp_dirs: Sequence[Path] = (Path("/tmp"), Path("/private/tmp"))) -> list[Path]:
    """Shared temp locations an agent must not browse: the user's own temp dir, Claude Code's
    default temp roots (``/tmp/claude-*``) and leftovers of earlier invocations (``/tmp/scb-*``).

    ``keep`` (the current invocation's private temp dir) and its ancestors are never returned,
    so the agent keeps write access to its own temp dir.
    """
    keep = keep.resolve() if keep else None
    out: list[Path] = []
    if env.get("TMPDIR"):
        out.append(Path(env["TMPDIR"]))
    for base in tmp_dirs:
        if base.is_dir():
            out += sorted(base.glob("claude-*")) + sorted(base.glob("scb-*"))
    result, seen = [], set()
    for p in out:
        r = p.resolve()
        if keep is not None and (r == keep or r in keep.parents):
            continue
        if str(r) not in seen and r.exists():
            seen.add(str(r))
            result.append(r)
    return result


def default_protected_paths(project_root: Path, home: Path, extra: Iterable[str | Path] = (),
                            env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """Project tree (upstream clones, runs, evaluator output) + credential stores + host secrets."""
    paths = [project_root.resolve()]
    paths += [home / p for p in SENSITIVE_HOME_PATHS]
    env = os.environ if env is None else env
    paths += host_secret_paths(env)
    if env.get("CLAUDE_CONFIG_DIR"):  # a non-default Claude login of the calling shell
        paths.append(Path(env["CLAUDE_CONFIG_DIR"]).expanduser().resolve())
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
                "allowWrite": [abs_rule(policy.workspace), *(abs_rule(p) for p in policy.extra_write)],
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
                # Outward links are normal (a .venv links to the system python);
                # only links into protected material are refused.
                target = entry.resolve()
                if any(_is_within(target, p) for p in policy.protected_paths):
                    problems.append(f"symlink {entry.relative_to(ws)} points into a protected path")
    return problems


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


LEAK_MIN_BYTES = 128  # smaller hidden files (e.g. "pyyaml\n") are too generic to signal a leak


def _digests(paths: Sequence[Path]) -> set[str]:
    out = set()
    for f in paths:
        if f.is_dir():
            out |= {sha256_file(x) for x in f.rglob("*") if x.is_file() and not x.is_symlink()}
        elif f.is_file():
            out.add(sha256_file(f))
    return out


def find_leaked_content(workspace: Path, hidden_files: Sequence[Path], *, public: Sequence[Path] = (),
                        min_bytes: int = LEAK_MIN_BYTES) -> list[str]:
    """Workspace files byte-identical to a hidden file (tests, solutions, future specs).

    Hidden content that is also public (identical to a static asset), and hidden
    files smaller than ``min_bytes``, are excluded to avoid false alarms.
    """
    allowed = _digests(public)
    hidden = {}
    for f in hidden_files:
        if f.is_file() and f.stat().st_size >= min_bytes:
            digest = sha256_file(f)
            if digest not in allowed:
                hidden[digest] = f
    leaks = []
    for root, _dirs, files in os.walk(workspace):
        for name in files:
            p = Path(root) / name
            if p.is_symlink() or not p.is_file() or p.stat().st_size < min_bytes:
                continue
            digest = sha256_file(p)
            if digest in hidden:
                leaks.append(f"{p.relative_to(workspace)} == {hidden[digest].name}")
    return sorted(leaks)
