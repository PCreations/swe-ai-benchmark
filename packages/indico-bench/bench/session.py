"""One headless agent session (`claude -p`), with the arm's visibility checked and the served model checked.

Ported from packages/no-net/src/sessions.ts and packages/agents (launchClaudeCliPeriod), keeping:
  - the same argv: stream-json, --no-session-persistence, permission mode dontAsk, a fixed tool list given to both
    --allowedTools and --tools, --model, --effort, --max-turns, --max-budget-usd;
  - an environment BUILT from an allowlist, never inherited (no API key can reach the session);
  - HIDE_OTHER_SKILLS_SETTINGS (bundled skills off) and the SKILLS_LEAK check against the init event;
  - the MODEL_MISMATCH check against the runtime's modelUsage;
  - a duration watchdog that kills the session's process group;
  - pauses of 1, 5, then 15 minutes before replaying a session that failed outright (outage, usage limit).
Added for Indico:
  - Claude Code's sandbox for Bash, with no network at all (GitHub holds the solution) and a deny list covering
    the bench's own files, the Indico clone with its history, and /run (Docker's socket);
  - the same deny list for Read/Grep/Glob/Edit/Write through permission rules;
  - a fresh CLAUDE_CONFIG_DIR, HOME and TMPDIR per session, deleted afterwards: nothing passes between sessions;
  - subagents and the small-model slot pinned to the session's model, so a run is served by one model only.
"""
import json
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import ALLOWED_MODELS, BENCH_ROOT, DENIED_PATHS

ENV_ALLOWLIST = ('PATH', 'LANG', 'LC_ALL', 'TZ', 'TERM', 'HTTPS_PROXY', 'https_proxy', 'NO_PROXY', 'no_proxy',
                 'NODE_EXTRA_CA_CERTS', 'SSL_CERT_FILE')

HIDE_OTHER_SKILLS = {
    'disableBundledSkills': True,
    'skillOverrides': {'design': 'off', 'doctor': 'off', 'plugin-authoring': 'off', 'init': 'off', 'security-review': 'off'},
}

# The session runs in its own mount namespace where /tmp is a fresh per-session directory (as SC-013 of the NET bench):
# nothing it writes under /tmp reaches the host or another session, and it sees nothing of the host's /tmp.
PRIVATE_TMP = 'mount --bind "$0" /tmp && cd "$1" && shift && exec "$@"'

SESSION_FAILED, MODEL_MISMATCH, VISIBILITY_MISMATCH = 'SESSION_FAILED', 'MODEL_MISMATCH', 'VISIBILITY_MISMATCH'
USAGE_LIMIT = 'USAGE_LIMIT'  # the plan's usage limit is reached: stop launching, never retry in a loop


def settings_for(extra_deny=(), allowed_domains=()):
    deny = [*DENIED_PATHS, *extra_deny]
    rules = [f'{tool}(/{p}/**)' for p in deny for tool in ('Read', 'Edit')]
    return {
        **HIDE_OTHER_SKILLS,
        'env': {'CLAUDE_CODE_DISABLE_BUNDLED_SKILLS': '1'},
        'permissions': {'deny': rules},
        'sandbox': {
            'enabled': True,
            'failIfUnavailable': True,
            'autoAllowBashIfSandboxed': True,
            'allowUnsandboxedCommands': False,
            # /tmp is the session's own (see PRIVATE_TMP): pytest.ini hard-codes --basetemp=/tmp/pytest-indico.
            'filesystem': {'denyRead': deny, 'allowWrite': ['/tmp']},
            # No domain at all. Unix sockets are needed for PostgreSQL; /run and /var/run (Docker) are denied above.
            'network': {'allowedDomains': list(allowed_domains), 'allowAllUnixSockets': True, 'allowLocalBinding': bool(allowed_domains)},
        },
    }


@dataclass
class Spec:
    run_id: str
    workspace: Path
    prompt: str
    tools: tuple
    model: str
    effort: str
    max_turns: int
    max_minutes: float
    max_usd: float
    out_dir: Path
    extra_env: dict = field(default_factory=dict)
    extra_deny: tuple = ()
    root: Path = BENCH_ROOT  # where the config dir, HOME and /tmp of the session live
    allowed_domains: tuple = ()  # network for Bash: none for implementers; the deployment's host for the QA
    keep: Path | None = None  # a session store kept on disk (config dir and HOME), so a later session can resume this one
    resume: str | None = None  # the id of a session in `keep` to continue, with its whole context


@dataclass
class Outcome:
    status: str  # ok | capped | timeout | error
    error: str | None
    reason: str
    init: dict
    result: dict
    served: list
    duration_s: float
    raw_path: Path


def build_env(spec, cfg, home, tmp):
    env = {k: os.environ[k] for k in ENV_ALLOWLIST if k in os.environ}
    env.update({'HOME': str(home), 'CLAUDE_CONFIG_DIR': str(cfg), 'TMPDIR': '/tmp', 'TMP': '/tmp', 'TEMP': '/tmp',
                'CLAUDE_CODE_SUBAGENT_MODEL': spec.model, 'ANTHROPIC_DEFAULT_HAIKU_MODEL': spec.model,
                'ANTHROPIC_SMALL_FAST_MODEL': spec.model, 'DISABLE_AUTOUPDATER': '1', 'DISABLE_TELEMETRY': '1',
                'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'})
    env.update(spec.extra_env)
    return env


def parse_stream(raw):
    init, result = {}, {}
    for line in raw.splitlines():
        if '"type"' not in line:
            continue
        try:
            v = json.loads(line)
        except ValueError:
            continue
        if v.get('type') == 'system' and v.get('subtype') == 'init' and not init:
            init = v
        elif v.get('type') == 'result':
            result = v
    return init, result


def visibility(init):
    """What the agent could see, from the runtime's own init event."""
    return {
        'tools': sorted(init.get('tools', [])),
        'skills': sorted(init.get('skills', [])),
        'mcp_servers': sorted(s.get('name', str(s)) if isinstance(s, dict) else str(s) for s in init.get('mcp_servers', [])),
        'plugins': sorted(p.get('name', str(p)) if isinstance(p, dict) else str(p) for p in init.get('plugins', [])),
        'agents': sorted(init.get('agents', [])),
        'model': init.get('model'),
        'permission_mode': init.get('permissionMode'),
    }


def launch(spec):
    if spec.model not in ALLOWED_MODELS:
        raise ValueError(f'model {spec.model} is not allowed')
    cfg, home, tmp = (spec.root / d / spec.run_id for d in ('cfg', 'home', 'tmp'))
    if spec.keep is not None:
        cfg, home = spec.keep / 'cfg', spec.keep / 'home'
    for d in (cfg, home, tmp):
        if spec.keep is None or d == tmp:
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
    spec.out_dir.mkdir(parents=True, exist_ok=True)
    raw_path = spec.out_dir / 'transcript.jsonl'
    tools = ','.join(spec.tools)
    persistence = ['--resume', spec.resume] if spec.resume else [] if spec.keep is not None else ['--no-session-persistence']
    argv = ['claude', '-p', spec.prompt, '--output-format', 'stream-json', '--verbose', *persistence,
            '--permission-mode', 'dontAsk', '--allowedTools', tools, '--tools', tools, '--model', spec.model,
            '--effort', spec.effort, '--max-turns', str(spec.max_turns), '--max-budget-usd', str(spec.max_usd),
            '--settings', json.dumps(settings_for(spec.extra_deny, spec.allowed_domains))]
    (spec.out_dir / 'prompt.txt').write_text(spec.prompt)
    (spec.out_dir / 'argv.json').write_text(json.dumps(argv[:2] + ['<prompt>'] + argv[3:], indent=1))
    env = build_env(spec, cfg, home, tmp)
    t0 = time.time()
    timed_out = False
    with raw_path.open('w') as out, (spec.out_dir / 'stderr.txt').open('w') as err:
        wrapped = ['unshare', '--mount', '--propagation', 'private', 'sh', '-c', PRIVATE_TMP, str(tmp), str(spec.workspace), *argv]
        p = subprocess.Popen(wrapped, cwd=spec.workspace, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                             start_new_session=True)
        try:
            p.wait(timeout=spec.max_minutes * 60)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
    duration = time.time() - t0
    for d in (cfg, home, tmp) if spec.keep is None else (tmp,):  # no memory between runs, unless a store is kept for a resume
        shutil.rmtree(d, ignore_errors=True)
    init, result = parse_stream(raw_path.read_text())
    served = sorted((result.get('modelUsage') or {}).keys())
    subtype = result.get('subtype', '')
    if timed_out:
        status, error, reason = 'timeout', None, f'duration cap of {spec.max_minutes} min'
    elif subtype.startswith('error_max_turns') or subtype.startswith('error_max_budget'):
        status, error, reason = 'capped', None, subtype
    elif result and not result.get('is_error'):
        status, error, reason = 'ok', None, subtype
    else:
        status, error = 'error', SESSION_FAILED
        reason = (f'exit {p.returncode}, subtype {subtype!r}, api status {result.get("api_error_status")}, '
                  f'{str(result.get("result", ""))[:200]!r}, {(spec.out_dir / "stderr.txt").read_text()[-300:]!r}')
        if result.get('api_error_status') == 429:
            error = USAGE_LIMIT
    if result and served and served != [spec.model]:
        status, error, reason = 'error', MODEL_MISMATCH, f'requested {spec.model}, served {served}'
    return Outcome(status, error, reason, init, result, served, round(duration, 1), raw_path)
