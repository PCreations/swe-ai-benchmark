"""Preregistered prompt templates: rendering and integrity.

Every prompt = SHARED PREFIX (byte-identical across arms for a given
checkpoint) + ARM BLOCK. The shared prefix holds all factual context:
workspace state, working rules, budget, execution conventions (taken from
upstream ``configs/prompts/just-solve.jinja``), program interface and the
specification. Only the arm block differs between A, B/TEST and B/IMPLEMENT.

Templates use ``string.Template`` placeholders (``$name``). Substituted values
(e.g. the specification) are inserted verbatim and never re-interpreted.

Template files are locked by ``configs/prompts/prompts.lock.json``. Any edit
changes the hash, makes ``verify_lock`` fail, and requires a new
``protocol_version`` (see docs/protocol.md).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from string import Template

import yaml

TEMPLATE_FILES = (
    "shared-context.md",
    "workspace-first.md",
    "workspace-continuation.md",
    "conventions-first.md",
    "conventions-continuation.md",
    "baseline.md",
    "atdd-test.md",
    "atdd-implement.md",
    "atdd-repair.md",
    "workspace-qa.md",
    "qa-fix.md",
    "atdd-qa-test.md",
    "atdd-qa-implement.md",
    "qa-agent.md",
)
LOCK_FILE = "prompts.lock.json"

BASELINE, ATDD_TEST, ATDD_IMPLEMENT, ATDD_REPAIR = "baseline", "atdd-test", "atdd-implement", "atdd-repair"
QA_FIX, ATDD_QA_TEST, ATDD_QA_IMPLEMENT = "qa-fix", "atdd-qa-test", "atdd-qa-implement"
KINDS = (BASELINE, ATDD_TEST, ATDD_IMPLEMENT, ATDD_REPAIR, QA_FIX, ATDD_QA_TEST, ATDD_QA_IMPLEMENT)
QA_KINDS = (QA_FIX, ATDD_QA_TEST, ATDD_QA_IMPLEMENT)
DEFAULT_GATE_RUNS = 2


def acceptance_environment(python_version: str = "3.12") -> str:
    """Factual description of where the harness runs the agent's acceptance tests."""
    return (f"a fresh Python {python_version} environment containing only pytest and the dependencies "
            "your program declares, without network access")
DEFAULT_ACCEPTANCE_TEST_COMMAND = "python -m pytest -q tests/acceptance"

# Exact copies of upstream regexes (slop-code-bench src/slop_code/common/render.py)
# so the agent receives the specification exactly as SlopCodeBench renders it.
_CANARY_HTML_COMMENT = re.compile(r"^<!-- [\s\S]+ -->\n?")
_ENTRY_FILE = re.compile(r"%%%ENTRYPOINT:entry_file%%%")
_ENTRY_COMMAND = re.compile(r"%%%ENTRYPOINT:entry_command%%%")


class PromptError(ValueError):
    pass


def prepare_spec(raw_spec: str, entry_file: str, entry_command: str) -> str:
    """Mirror upstream ``strip_canary_string`` + ``replace_spec_placeholders``."""
    spec = _CANARY_HTML_COMMENT.sub("", raw_spec)
    spec = _ENTRY_FILE.sub(lambda _m: entry_file, spec)
    return _ENTRY_COMMAND.sub(lambda _m: entry_command, spec)


@dataclass(frozen=True)
class EntryPoint:
    entry_file: str
    entry_command: str


def entry_point(environment_yaml: Path, problem_entry_file: str) -> EntryPoint:
    """Mirror upstream ``EnvironmentSpec.format_entry_file`` / ``get_command(is_agent_run=True)``."""
    commands = (yaml.safe_load(environment_yaml.read_text()) or {}).get("commands") or {}
    entry_file = str(commands.get("entry_file", "{entry_file}")).format(entry_file=problem_entry_file)
    if not entry_file:
        raise PromptError("formatted entry file is empty")
    command = commands.get("agent_command") or commands.get("command") or ""
    return EntryPoint(entry_file, f"{str(command).strip()} {entry_file}".strip())


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def template_hashes(prompts_dir: Path) -> dict[str, str]:
    return {name: _sha((prompts_dir / name).read_text()) for name in TEMPLATE_FILES}


def protocol_prompt_hash(hashes: dict[str, str]) -> str:
    """Single hash over all template hashes (order-independent, name-bound)."""
    return _sha(json.dumps(hashes, sort_keys=True))


def write_lock(prompts_dir: Path) -> dict:
    hashes = template_hashes(prompts_dir)
    lock = {"templates": hashes, "prompt_set_sha256": protocol_prompt_hash(hashes)}
    (prompts_dir / LOCK_FILE).write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n")
    return lock


def verify_lock(prompts_dir: Path) -> list[str]:
    """Return mismatches between template files and the committed lock (empty = OK)."""
    lock_path = prompts_dir / LOCK_FILE
    if not lock_path.is_file():
        return [f"missing {lock_path}"]
    locked = json.loads(lock_path.read_text()).get("templates", {})
    current = template_hashes(prompts_dir)
    problems = [f"{n}: modified since lock" for n in TEMPLATE_FILES if locked.get(n) != current[n]]
    problems += [f"{n}: in lock but not a template" for n in sorted(set(locked) - set(current))]
    return problems


@dataclass(frozen=True)
class RenderedPrompt:
    kind: str
    text: str
    shared_prefix: str
    prompt_sha256: str
    shared_prefix_sha256: str
    prompt_set_sha256: str


@dataclass(frozen=True)
class CheckpointContext:
    """Factual inputs identical for every arm at a given checkpoint."""

    spec: str  # already prepared with prepare_spec
    entry: EntryPoint
    is_first_checkpoint: bool
    checkpoint_turn_budget: int
    qa_round: int = 0  # > 0: a QA fix round of an already delivered checkpoint


def _load(prompts_dir: Path, name: str) -> Template:
    return Template((prompts_dir / name).read_text())


def render_qa_agent(prompts_dir: Path, **values) -> RenderedPrompt:
    """Protocol 0.7.0: the QA engineer's prompt (no developer context; locked like the others)."""
    problems = verify_lock(prompts_dir)
    if problems:
        raise PromptError("prompt templates do not match lock: " + "; ".join(problems))
    text = _load(prompts_dir, "qa-agent.md").substitute(values)
    return RenderedPrompt("qa-agent", text, "", _sha(text), _sha(""), protocol_prompt_hash(template_hashes(prompts_dir)))


def render_shared(prompts_dir: Path, ctx: CheckpointContext) -> str:
    suffix = "first" if ctx.is_first_checkpoint and not ctx.qa_round else "continuation"
    workspace = "workspace-qa.md" if ctx.qa_round else f"workspace-{suffix}.md"
    return _load(prompts_dir, "shared-context.md").substitute(
        workspace_state=(prompts_dir / workspace).read_text().rstrip("\n"),
        conventions=(prompts_dir / f"conventions-{suffix}.md").read_text(),
        checkpoint_turn_budget=ctx.checkpoint_turn_budget,
        entry_file=ctx.entry.entry_file,
        entry_command=ctx.entry.entry_command,
        spec=ctx.spec.strip(),
    )


def render(
    prompts_dir: Path,
    kind: str,
    ctx: CheckpointContext,
    *,
    phase_turn_budget: int | None = None,
    red_summary: str | None = None,
    acceptance_test_command: str = DEFAULT_ACCEPTANCE_TEST_COMMAND,
    gate_report: str | None = None,
    gate_runs: int = DEFAULT_GATE_RUNS,
    python_version: str = "3.12",
    test_time_limit: float = 60,
    suite_time_limit: float = 600,
    qa_report: str | None = None,
    qa_max_rounds: int = 3,
) -> RenderedPrompt:
    if kind not in KINDS:
        raise PromptError(f"unknown prompt kind {kind!r}")
    problems = verify_lock(prompts_dir)
    if problems:
        raise PromptError("prompt templates do not match lock: " + "; ".join(problems))
    shared = render_shared(prompts_dir, ctx).rstrip("\n")
    values: dict[str, object] = {"entry_command": ctx.entry.entry_command,
                                 "acceptance_test_command": acceptance_test_command}
    values["gate_runs"] = gate_runs
    values["acceptance_environment"] = acceptance_environment(python_version)
    values["test_time_limit"] = f"{test_time_limit:g}"
    values["suite_time_limit"] = f"{suite_time_limit:g}"
    if kind in QA_KINDS:
        if not qa_report or not qa_report.strip() or ctx.qa_round < 1:
            raise PromptError(f"{kind} requires the harness-generated qa_report and a QA round >= 1")
        values.update(qa_report=qa_report.strip(), qa_round=ctx.qa_round, qa_max_rounds=qa_max_rounds)
    if kind in (ATDD_TEST, ATDD_IMPLEMENT, ATDD_REPAIR, QA_FIX, ATDD_QA_TEST, ATDD_QA_IMPLEMENT):
        if phase_turn_budget is None or phase_turn_budget <= 0:
            raise PromptError(f"{kind} requires a positive phase_turn_budget")
        values["phase_turn_budget"] = phase_turn_budget
    if kind in (ATDD_IMPLEMENT, ATDD_QA_IMPLEMENT):
        if not red_summary or not red_summary.strip():
            raise PromptError("atdd-implement requires the harness-generated red_summary")
        values["red_summary"] = red_summary.strip()
    if kind == ATDD_REPAIR:
        if not gate_report or not gate_report.strip():
            raise PromptError("atdd-repair requires the harness-generated gate_report")
        values["gate_report"] = gate_report.strip()
    block = _load(prompts_dir, f"{kind}.md").substitute(values)
    text = shared + "\n" + block
    hashes = template_hashes(prompts_dir)
    return RenderedPrompt(kind, text, shared, _sha(text), _sha(shared), protocol_prompt_hash(hashes))
