from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from scb_atdd.claude_print import ClaudePrintSubscriptionAgent
from scb_atdd.config import StudyConfig
from scb_atdd.sandbox import default_protected_paths
from scb_atdd.telemetry import UsageLedger

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass
class FakeClaude:
    binary: Path
    scenario_path: Path
    record_path: Path

    def set(self, **scenario) -> None:
        scenario.setdefault("record_path", str(self.record_path))
        self.scenario_path.write_text(json.dumps(scenario))

    def calls(self) -> list[dict]:
        if not self.record_path.exists():
            return []
        return [json.loads(line) for line in self.record_path.read_text().splitlines() if line]


@pytest.fixture
def fake_claude(tmp_path: Path) -> FakeClaude:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    scenario = tmp_path / "scenario.json"
    launcher = bindir / "claude"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"sys.path.insert(0, {str(FIXTURES)!r})\n"
        "import fake_claude\n"
        f"sys.exit(fake_claude.main({str(scenario)!r}))\n"
    )
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    fc = FakeClaude(launcher, scenario, tmp_path / "calls.jsonl")
    fc.set(mode="success")
    return fc


@dataclass
class Env:
    cfg: StudyConfig
    project: Path
    home: Path
    workspace: Path
    artifacts: Path
    parent_env: dict[str, str]


@pytest.fixture
def env(tmp_path: Path, fake_claude: FakeClaude) -> Env:
    project = tmp_path / "project"
    (project / "configs").mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    workspace = tmp_path / "work" / "ws1"
    workspace.mkdir(parents=True)
    cfg = StudyConfig(project_root=project)
    cfg.claude.binary = str(fake_claude.binary)
    cfg.claude.cli_version = "2.1.316"
    cfg.claude.model = "claude-test-model-1"
    cfg.safeguards.max_total_calls = 10
    cfg.limits.invocation_timeout_seconds = 30
    cfg.limits.kill_grace_seconds = 1
    cfg.paths.workspaces_dir = tmp_path / "work"
    parent_env = {"PATH": os.environ["PATH"], "HOME": str(home), "LANG": "C.UTF-8"}
    return Env(cfg, project, home, workspace, project / "runs" / "art", parent_env)


def make_agent(e: Env, *, max_total_calls: int | None = None, parent_env: dict | None = None):
    ledger = UsageLedger(e.project / "runs" / "ledger.json",
                         max_total_calls=max_total_calls if max_total_calls is not None else e.cfg.safeguards.max_total_calls)
    protected = default_protected_paths(e.project, e.home)
    return ClaudePrintSubscriptionAgent(e.cfg, ledger, protected_paths=protected,
                                        parent_env=parent_env or e.parent_env), ledger
