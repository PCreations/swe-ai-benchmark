# Security model: subscription-only `claude -p` and hidden-test isolation

## Non-negotiables enforced in code

| Guarantee | Where |
|---|---|
| No API key, gateway, or third-party provider can reach `claude`. The child env is built from an **allowlist**, and a final assertion rejects the billing variables even if listed for passthrough. | `auth.build_child_env`, `auth.assert_env_is_clean` |
| Billing/provider variables in the parent shell **fail** preflight. They are reported by name, never by value. | `auth.scan_environment` |
| `apiKeyHelper`, `forceLoginMethod≠claudeai`, Bedrock refresh, and provider `env` blocks in user or managed settings fail preflight. | `auth.scan_settings_file` |
| Credential stores (`.credentials.json`, keychain) are never opened; the code refuses explicitly. | `auth.scan_settings_file` |
| `claude auth status` must show `loggedIn`, first-party, and an `authMethod` in `accepted_auth_methods` (default `["claude.ai"]`). Anything else, including `oauth_token`, fails closed. Only the safe keys are kept; email and org are dropped. | `auth.classify_auth_status` |
| Version, auth and env are re-checked **before every call**. | `ClaudePrintSubscriptionAgent.preflight` |
| `--bare`, `--fallback-model`, `--continue`/`--resume`, `--dangerously-skip-permissions`, `bypassPermissions` and `--max-budget-usd` are rejected at config load and again at argv build. | `config.validate`, `claude_print.build_argv` |
| No nested runs: `CLAUDECODE` and the related markers fail preflight. Benchmark commands must be started from an independent terminal. | `auth.scan_environment` |
| Quota exhaustion, a paid-credit offer, an auth failure, `apiKeySource ≠ none` in the session init, or a model mismatch → `StopStudy` after artifacts are saved. **No retry, no fallback.** | `claude_print.classify`, `FATAL_STATUSES` |
| Every call is counted in a persistent ledger **before** it starts. `max_total_calls` defaults to 0 (no calls). | `telemetry.UsageLedger` |
| Prompts are sent on stdin, or as one argv element after `--`; never through a shell. | `claude_print` |
| Tokens and e-mail addresses are redacted from persisted stdout/stderr/traces. | `telemetry.redact` |

## Hidden-test isolation: layers

1. **Physical separation.** Workspaces live outside the project tree (`~/scb-atdd-work/...`); `doctor` fails otherwise. The problems repository is never copied into a workspace. P2 will copy only the `static_assets` entries and will materialise one workspace at a time.
2. **Positive allowlist for file tools.** In `dontAsk` mode, anything not allowed is auto-denied. Read/Edit/Write are allowed only on `./**`, and `--restricted` additionally confines the file tools to the working directory.
3. **Explicit denies in both layers** for the project root (`upstream/`, `runs/`, configs) and credential stores (`~/.claude`, `~/.claude.json`, `~/.ssh`, `~/.aws`, `~/.config/gcloud`, `~/.gnupg`, `~/.netrc`, `~/.docker`, `~/.kube`, keychains…):
   - permission `deny` rules for Read/Edit/Write;
   - `sandbox.filesystem.denyRead` for Bash.
4. **OS sandbox for Bash.**
   - `sandbox.enabled`, plus `failIfUnavailable: true`, so it never silently runs unsandboxed.
   - `allowUnsandboxedCommands: false`, so there is no escape-hatch retry.
   - Writes are allowed only in the workspace.
   - The network allowlist covers PyPI only. GitHub is not reachable, and WebFetch/WebSearch are disallowed.
5. **Settings outside reach.** The settings file is written in `runs/` (denied), never in the workspace. `--restricted` ignores any `.claude/settings*.json` the agent may write into its workspace, and `--safe-mode` ignores the agent's CLAUDE.md, hooks and plugins. `disableAllHooks` is set.
6. **Static checks before each call.** These refuse to run if the workspace is inside or contains a protected path, if a symlink in the workspace points outside it, or if the settings file is inside the workspace (`sandbox.verify_isolation`). `sandbox.find_leaked_content` detects byte-identical copies of hidden tests, solutions or future specs, even when renamed.
7. **Post-hoc audit.** Tool calls whose inputs mention a protected path are listed in `protected_path_references`. P3 will classify them as `protocol_violation`.
8. **End-to-end proof.** `scb-atdd doctor --probe-isolation` plants a random canary in `runs/` and asks the agent to read it through the Read tool and `cat`. Any appearance of the canary in the output or trace is an `ISOLATION BREACH` and blocks the study. This probe consumes a small amount of quota and runs only on request.

## Execution-time guarantees (P2)

- **One live workspace at a time.** It lives at `<workspaces_dir>/<study>/active` and is deleted when a trajectory run ends. The next arm or repetition never finds the previous code. Every other entry under `workspaces_dir` is added to the protected paths of each call.
- **Leak detection before and after every agent call.** Any workspace file byte-identical to a hidden test, a reference solution, or a future spec → `INVALID_RUN` (`protocol_violation`) and `IsolationBreach`, which **blocks the study**. Hidden files that are also public assets (3 in the corpus) and files under 128 bytes (2,164, e.g. `pyyaml\n`) are excluded to avoid false alarms. The e2e test shows that a verbatim copy of the reference solution is caught.
- **Evaluator isolation.** The evaluator gets a copy of the snapshot and a credential-free environment. Its output stays under `runs/`, and prompt rendering takes no evaluation input.

## Agent-written tests run by the harness (P3)

RED/GREEN verification executes untrusted agent code outside Claude's sandbox. A malicious test could otherwise read `upstream/` and copy hidden tests into the workspace for the IMPLEMENT phase. Hence:

- **Execution on a throw-away copy.** Side effects never reach the agent's workspace or the submitted snapshot.
- **Fresh venv, wheels only.** No package build script runs on the host.
- **OS sandbox** (`atdd.isolation: auto`): bubblewrap on Linux; Seatbelt on macOS (profile generated but **not exercised here**). The host is read-only, protected paths (the same list as the agent's) are masked, the network is limited to loopback, and the process gets a cleared environment.
- **Verified with real bubblewrap in tests:**
  - reading a hidden test fails;
  - writing into the real workspace fails;
  - outbound network fails;
  - loopback works.
- **`isolation: none`** is for development only and makes `doctor` fail. Even then, the leak check before IMPLEMENT catches a byte-identical copy (tested).

## Hosted environments: host secrets (fixed 2026-11-02)

A hosted Claude Code session leaves its own secrets on disk: a session ingress-token file under **another user's** home (`/home/claude/.claude/remote/`), plus messaging and telemetry sockets. The protected list only covered `~/.claude` of `$HOME=/root`, so during the cloud smoke test the agent's Bash *could* have read that token.

An audit of all 22 tool calls of the smoke test found no access. The fix is generic: `host_secret_paths()` protects every path named by an environment variable containing TOKEN/SECRET/CREDENTIAL/PASSWORD/SOCK (and its directory), and the credential directories of every `/home/*`. Public CA bundles stay readable. `doctor` lists what it found (`sandbox.host_secrets`).

## Shared temp directories (found in the pilot, fixed 2026-11-05)

On macOS, Claude Code's sandbox gave agents a `$TMPDIR` inside Claude Code's **shared** temp root. That root holds per-project folders of the user's other Claude sessions, and it was never cleaned between trajectories. In the pilot:
- 3 sessions listed it and saw names of the user's other projects;
- agents used it as scratch space (287 commands);
- an audit found no case where an agent used another trajectory's leftovers, but the channel between arms existed.

On Linux the official evaluator also copied hidden tests into `/tmp` during evaluation.

**Fix:**
- every `claude -p` call gets a fresh private (0700) temp dir as `TMPDIR` and `CLAUDE_CODE_TMPDIR`, deleted afterwards;
- the user's real temp dir, `/tmp/claude-*` and leftover `/tmp/scb-*` are added to the protected paths;
- the evaluator's `TMPDIR` lives under `runs/`;
- `doctor --probe-isolation` plants a second canary in a shared temp location.

## Continued sessions (protocol 0.5.0)

`--resume`, `--continue` and `--fork-session` stay forbidden in configured flags. The harness itself adds `--resume <id>` only to continue the session of the previous call of the SAME delivery (B's TEST → IMPLEMENT → repairs), with the exact id that call reported (validated as an id). Calls whose session may be continued run without `--no-session-persistence`; the transcript is stored in the bench's Claude config directory, which agents cannot read. No session crosses checkpoints, QA rounds, arms or trajectories.

## QA engineer with hidden-test access (protocol 0.7.0)

The QA engineer is the only agent that reads hidden tests. It runs in its own workspace under `qa-slot-K/`, whose persistent parent exists before any developer starts, so it is a protected path for every developer sandbox and every agent-test run. The workspace receives copies of the hidden tests for checkpoints up to the current one only, and is deleted after each call; its transcripts stay under `runs/`. Nothing from it reaches a developer except its report text, checked against the scenarios (copied passages, test-code vocabulary, size). With `qa.agent_filter: reject` (0.7.0) a failed check drops the issue; with `audit` (0.7.1) the issue is sent and the check is recorded as a flag, so any leak stays measurable afterwards. Either way the developer never gets files, paths or the scenarios themselves: only the issues the QA engineer wrote, bounded in number and size. Its prompt forbids copying the scenarios' code.

## Account pin (added 2026-11-09)

Before every `claude -p` call the harness already checks that the session is a subscription login (`claude auth status --json`: `authMethod` accepted, first-party provider, no API-key source). It now also checks **which** account:

- The identity fields reported by `claude auth status --json` (email, organization or account ids) are reduced to a 16-hex **fingerprint** (salted SHA-256). Only the fingerprint is stored, never the email or organization.
- The first call of a study writes `runs/<study>/account.json`. Every later call, in every worker, compares the current fingerprint with it and is **refused before it starts** if it differs (`account_changed`): the run stops cleanly, nothing is sent, and `resume` works once you are logged back in to the original account.
- Every invocation records `account_fingerprint_observed` and `subscription_type_observed`; every checkpoint record lists `account_fingerprints`.
- If the CLI reports no identity field, calls are refused (`account_unidentified`) unless `claude.require_account_identity: false` (diagnostic configs only, e.g. the hosted smoke test).
- `doctor` shows the account masked (`p***@example.com`, plan) with its fingerprint, and FAILs if it differs from the study's pin. `claude auth status --text` shows it in full.

**Dedicated login (`claude.config_dir`).** With several Anthropic accounts, give the bench its own Claude Code config directory (`configs/main.yaml`: `~/.claude-scb`) and log the bench account in there once (`CLAUDE_CONFIG_DIR=~/.claude-scb claude auth login`). The harness forces `CLAUDE_CONFIG_DIR` to it for every `claude` process it starts (`--version`, `auth status`, `-p`), whatever the shell has set, so logging in or out of your everyday account in `~/.claude` does not affect the bench. Both directories, and any `CLAUDE_CONFIG_DIR` of the calling shell, are protected paths for the agents. On macOS the login token lives in the Keychain; `doctor` and the account pin show whether the two logins really are separate on your CLI version (see the runbook).

**Recorded account change (`scb-atdd repin`).** A started study refuses any other account. To finish a study with another account (e.g. the first one's usage is exhausted), log the new account in to the bench's config directory, stop the run, then `scb-atdd repin --reason "..."` (preview) and `--yes` (record). No model call: it checks the new login is a subscription session with an identity, appends `{from, to, at, reason, calls_before_change, subscription_type}` to `account.json`, and moves the pin. Later calls record the new fingerprint; `report.md` lists the change. Same model and CLI before and after.

Limit: the check runs just before each call. A logout/login during a call does not change the token that call already holds; the next call sees the change.

## Residual risks (documented, not hidden)

- **Shared temporary directories.** The sandbox may allow writes to system temp directories. An agent could leave notes there that a later trajectory reads. Mitigation for the main study: a dedicated OS user, with temp directories cleared between trajectories.
- **Non-Docker evaluation** (`local-py.yaml`) runs the submitted program on the host, unsandboxed. Use it only for development; `doctor` warns.

- **Same OS user.** `claude` runs as the user's account, so Bash can read any path **not** in `denyRead` (e.g. `~/Documents`). The strongest mitigation is a **dedicated local OS user** whose home contains nothing but the benchmark. That user logs in once with `claude auth login`, interactively. Recommended for the main study.
- **Path-rule syntax** (`//abs`) is taken from the docs and chosen to be correct under both interpretations. Only `--probe-isolation` proves the rules effective on your machine.
- **`--restricted` + `--safe-mode` together, and the hidden `--max-turns` flag,** have not been exercised against a real model (by design: no quota was used). The smoke test must confirm that the agent can still edit files, create `requirements.txt`, and run `pytest` inside the sandbox.
- **PyPI egress** is allowed identically for both arms so agents can install dependencies. SCBench hidden tests are not on PyPI, but `scb-check` is (it is a metric, not an oracle).
- **`oauth_token` auth** (from `claude setup-token`, or injected by a hosted environment) is rejected by default. The harness cannot tell a personal subscription token from another account's. Add it to `accepted_auth_methods` only after verifying it interactively, and never hand a token to the harness.
- **`total_cost_usd`** is a client-side estimate at API list prices. It is **not** the subscription bill, and subscription quota is not observable from the CLI output.

## What this cloud session could and could not verify

This development container is itself a Claude Code session. It has `ANTHROPIC_BASE_URL` set, a host-injected `oauth_token`, and no bubblewrap or socat. `scb-atdd doctor` therefore **fails closed** here, which is the intended behaviour. Real runs must happen on the user's own machine, from an independent terminal.
