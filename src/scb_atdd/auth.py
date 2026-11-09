"""Subscription-only authentication guard. Fails closed.

Responsibilities:
* detect environment variables that could route `claude` to API billing or a
  third-party provider (reported by NAME only, never by value);
* detect settings that force API-key auth (``apiKeyHelper``, console login,
  provider switches inside ``env``) in user and managed settings files;
* build a sanitized child environment from an allowlist, so even a stray
  ``ANTHROPIC_API_KEY`` in the parent shell can never reach `claude`;
* interpret ``claude auth status --json`` conservatively.

This module never opens credential stores (``.credentials.json``, keychains)
and never retrieves, prints or copies tokens.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

# Variables that select API-key billing, a gateway, or a third-party provider.
BILLING_ENV_VARS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "Anthropic API key (pay-as-you-go API billing)",
    "ANTHROPIC_AUTH_TOKEN": "bearer token for an API gateway",
    "ANTHROPIC_BASE_URL": "custom API endpoint / gateway",
    "ANTHROPIC_CUSTOM_HEADERS": "custom API headers (gateway setups)",
    "ANTHROPIC_BEDROCK_BASE_URL": "Amazon Bedrock endpoint",
    "ANTHROPIC_VERTEX_BASE_URL": "Google Vertex endpoint",
    "ANTHROPIC_VERTEX_PROJECT_ID": "Google Vertex project",
    "ANTHROPIC_FOUNDRY_API_KEY": "Microsoft Foundry API key",
    "ANTHROPIC_FOUNDRY_BASE_URL": "Microsoft Foundry endpoint",
    "ANTHROPIC_FOUNDRY_RESOURCE": "Microsoft Foundry resource",
    "AWS_BEARER_TOKEN_BEDROCK": "Amazon Bedrock bearer token",
    "CLAUDE_CODE_USE_BEDROCK": "switches provider to Amazon Bedrock",
    "CLAUDE_CODE_USE_VERTEX": "switches provider to Google Vertex",
    "CLAUDE_CODE_USE_FOUNDRY": "switches provider to Microsoft Foundry",
    "CLAUDE_CODE_OAUTH_TOKEN": (
        "token supplied through the environment; the harness must not handle "
        "tokens — log in interactively with `claude auth login` instead"
    ),
}

# Present when this process runs inside a Claude Code session. Benchmark runs
# must start from an independent terminal, never from a nested session.
NESTED_SESSION_ENV_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")

# Base allowlist for the child environment. Everything else is dropped.
BASE_ENV_ALLOWLIST = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM",
    "TMPDIR", "TZ", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "CLAUDE_CONFIG_DIR",
)

# Fixed variables set identically for every invocation in both arms.
FIXED_CHILD_ENV = {
    "DISABLE_AUTOUPDATER": "1",  # CLI version must stay pinned for the study
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CI": "1",
}

SETTINGS_KEYS_FORCING_API = {
    "apiKeyHelper": "obtains an API key from a helper script",
    "awsAuthRefresh": "Amazon Bedrock credential refresh",
    "awsCredentialExport": "Amazon Bedrock credential export",
}

CREDENTIAL_FILENAMES = frozenset({".credentials.json", "credentials.json"})


class AuthError(RuntimeError):
    """Authentication is not a verified subscription session."""


@dataclass(frozen=True)
class Finding:
    level: str  # "FAIL" or "WARN"
    code: str
    message: str


def scan_environment(env: Mapping[str, str], *, tolerated: Iterable[str] = (),
                     allow_nested: bool = False) -> list[Finding]:
    """Report billing/provider variables and nested-session markers by name only.

    ``tolerated`` / ``allow_nested`` come from explicit config waivers; the
    findings are then WARN instead of FAIL (the variables are still stripped
    from the claude child environment).
    """
    tolerated = set(tolerated)
    findings: list[Finding] = []
    for name, why in BILLING_ENV_VARS.items():
        if name in env:
            if name in tolerated:
                findings.append(Finding("WARN", "billing_env_var_waived",
                                        f"WAIVED: {name} is set ({why}); stripped from the claude child env"))
            else:
                findings.append(Finding("FAIL", "billing_env_var", f"{name} is set ({why}); unset it"))
    nested = [n for n in NESTED_SESSION_ENV_VARS if n in env]
    if nested and allow_nested:
        findings.append(Finding("WARN", "nested_claude_session_waived",
                                f"WAIVED: running inside a Claude Code session ({', '.join(nested)})"))
    elif nested:
        findings.append(
            Finding(
                "FAIL",
                "nested_claude_session",
                "running inside a Claude Code session "
                f"({', '.join(nested)} set); launch benchmark commands from an "
                "independent system terminal",
            )
        )
    return findings


def build_child_env(
    parent: Mapping[str, str],
    passthrough: Iterable[str] = (),
    config_dir: Path | str | None = None,
) -> dict[str, str]:
    """Allowlist-based child environment. Billing variables can never pass.

    ``config_dir`` (the study's ``claude.config_dir``) forces ``CLAUDE_CONFIG_DIR``: the bench then
    always uses its own Claude login, whatever the calling shell has set.
    """
    allowed = set(BASE_ENV_ALLOWLIST) | set(passthrough)
    env = {k: v for k, v in parent.items() if k in allowed or k.startswith("LC_")}
    if config_dir is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    env.update(FIXED_CHILD_ENV)
    assert_env_is_clean(env)
    return env


def assert_env_is_clean(env: Mapping[str, str]) -> None:
    leaked = sorted(set(env) & (set(BILLING_ENV_VARS) | set(NESTED_SESSION_ENV_VARS)))
    if leaked:
        raise AuthError(f"refusing to launch claude: forbidden variables in child env: {leaked}")


def settings_files(home: Path, platform: str, claude_config_dir: str | None = None) -> list[Path]:
    """User and managed settings files that `claude` may load (not credentials)."""
    config_dir = Path(claude_config_dir).expanduser() if claude_config_dir else home / ".claude"
    files = [config_dir / "settings.json"]
    if platform == "darwin":
        files.append(Path("/Library/Application Support/ClaudeCode/managed-settings.json"))
    elif platform.startswith("linux"):
        files.append(Path("/etc/claude-code/managed-settings.json"))
    return files


def scan_settings_file(path: Path) -> list[Finding]:
    """Inspect a settings file for keys that force API billing. Values are never reported."""
    if path.name in CREDENTIAL_FILENAMES:
        raise AuthError(f"refusing to read credential store {path}")
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        return [Finding("FAIL", "settings_unreadable", f"{path}: cannot parse ({type(exc).__name__})")]
    if not isinstance(data, dict):
        return [Finding("FAIL", "settings_unreadable", f"{path}: not a JSON object")]
    findings: list[Finding] = []
    for key, why in SETTINGS_KEYS_FORCING_API.items():
        if key in data:
            findings.append(Finding("FAIL", "settings_force_api", f"{path}: '{key}' is set ({why})"))
    login = data.get("forceLoginMethod")
    if login is not None and login != "claudeai":
        findings.append(Finding("FAIL", "settings_force_api", f"{path}: forceLoginMethod is not 'claudeai'"))
    env_block = data.get("env")
    if isinstance(env_block, dict):
        for name in sorted(set(env_block) & set(BILLING_ENV_VARS)):
            findings.append(Finding("FAIL", "settings_billing_env", f"{path}: env.{name} is set"))
    if data.get("hooks"):
        findings.append(
            Finding("WARN", "settings_hooks", f"{path}: hooks configured (ignored under --restricted/--safe-mode)")
        )
    return findings


@dataclass
class AuthVerdict:
    ok: bool
    code: str
    message: str
    observed: dict[str, object] = field(default_factory=dict)
    # One-way fingerprint of the logged-in account (see account_fingerprint); never the identity itself.
    account_fingerprint: str | None = None
    # Human-readable account, for `doctor` output only: never stored in artifacts.
    account_label: str | None = None


# Documented authMethod values (code.claude.com/docs/en/cli-reference):
# none, claude.ai, oauth_token, api_key, api_key_helper, third_party.
API_KEY_AUTH_METHODS = frozenset({"api_key", "api_key_helper"})

# Only these keys of `claude auth status --json` are ever retained or printed.
SAFE_STATUS_KEYS = ("loggedIn", "authMethod", "apiProvider", "subscriptionType", "apiKeySource")


# Identity fields `claude auth status --json` may report for a claude.ai login. Only a hash of them
# is ever stored; `doctor` shows them masked. `claude auth status` shows them in full.
IDENTITY_KEYS = ("email", "emailAddress", "accountUuid", "accountId", "orgId", "organizationId", "orgUuid",
                 "organizationUuid")
LABEL_KEYS = ("email", "emailAddress", "orgName", "organizationName")


def account_fingerprint(payload: Mapping) -> str | None:
    """Stable one-way fingerprint of the account identity fields (None if none is reported)."""
    pairs = sorted((k, str(payload[k]).strip().lower()) for k in IDENTITY_KEYS
                   if isinstance(payload.get(k), str) and payload[k].strip())
    if not pairs:
        return None
    blob = "scb-atdd-account-v1\n" + json.dumps(pairs)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _mask(value: str) -> str:
    """`person@example.com` -> `p***@example.com`; `Secret Org` -> `Se***`. Recognizable, not copyable."""
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:1]}***@{domain}"
    return f"{value[:2]}***"


def account_label(payload: Mapping) -> str | None:
    """Masked, for terminal output only (doctor output gets pasted into chats and issues)."""
    parts = [_mask(str(payload[k])) for k in LABEL_KEYS if isinstance(payload.get(k), str) and payload[k]]
    if payload.get("subscriptionType"):
        parts.append(f"plan {payload['subscriptionType']}")
    return " · ".join(parts) or None


def classify_auth_status(payload: object, accepted_methods: Iterable[str]) -> AuthVerdict:
    """Decide whether `claude auth status --json` shows a usable subscription session."""
    if not isinstance(payload, dict):
        return AuthVerdict(False, "auth_status_unparseable", "auth status is not a JSON object")
    observed = {k: payload[k] for k in SAFE_STATUS_KEYS if k in payload}
    accepted = list(accepted_methods)
    method = payload.get("authMethod")
    if payload.get("loggedIn") is not True or method == "none":
        return AuthVerdict(False, "not_logged_in", "not logged in: run `claude auth login` interactively", observed)
    # apiProvider is not documented; fail only when present and non-first-party.
    provider = payload.get("apiProvider", "firstParty")
    if method == "third_party" or provider != "firstParty":
        return AuthVerdict(False, "third_party_provider", f"authMethod={method!r}, apiProvider={provider!r}", observed)
    if payload.get("apiKeySource"):
        return AuthVerdict(False, "api_key_auth", "an API key source is active", observed)
    if method in API_KEY_AUTH_METHODS or (
        isinstance(method, str) and "api" in method.lower() and "key" in method.lower()
    ):
        return AuthVerdict(False, "api_key_auth", f"authMethod={method!r} is API-key based", observed)
    if method not in accepted:
        return AuthVerdict(
            False,
            "auth_method_ambiguous",
            f"authMethod={method!r} is not in accepted_auth_methods={accepted}. Verify interactively "
            "(run `claude`, then `/status`) that this is your Claude subscription login. Only then "
            "add the value to claude.accepted_auth_methods in your config.",
            observed,
        )
    return AuthVerdict(True, "subscription_session", f"authMethod={method!r}, apiProvider='firstParty'", observed,
                       account_fingerprint(payload), account_label(payload))


def read_auth_status(binary: str, env: Mapping[str, str], timeout: float = 30.0) -> object:
    """Run `claude auth status --json` (local; no model call). Raw output is not kept."""
    proc = subprocess.run(
        [binary, "auth", "status", "--json"],
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def check_subscription_auth(binary: str, env: Mapping[str, str], accepted_methods: Iterable[str]) -> AuthVerdict:
    try:
        payload = read_auth_status(binary, env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return AuthVerdict(False, "auth_status_failed", f"`{binary} auth status` failed: {type(exc).__name__}")
    return classify_auth_status(payload, accepted_methods)


def require_subscription_auth(binary: str, accepted_methods: Iterable[str], parent_env: Mapping[str, str] | None = None,
                              passthrough: Iterable[str] = ()) -> AuthVerdict:
    """Raise AuthError unless env, settings and auth status all pass."""
    parent_env = os.environ if parent_env is None else parent_env
    fails = [f for f in scan_environment(parent_env) if f.level == "FAIL"]
    if fails:
        raise AuthError("; ".join(f.message for f in fails))
    verdict = check_subscription_auth(binary, build_child_env(parent_env, passthrough), accepted_methods)
    if not verdict.ok:
        raise AuthError(f"{verdict.code}: {verdict.message}")
    return verdict
