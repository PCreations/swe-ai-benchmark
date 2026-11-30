"""Arms: what surrounds the agent (project guide, skills, instruction), installed into a workspace before a session."""
import hashlib
import json
import shutil
from pathlib import Path

from .config import PKG, TOOLS

ARMS_DIR = PKG / 'arms'
GUIDE = ARMS_DIR / 'guide' / 'CLAUDE.md'
DEF = json.loads((ARMS_DIR / 'arms.json').read_text())
EXCLUDES = ('CLAUDE.md', '.claude/', '.venv/')


def arm(name):
    return DEF['arms'][name]


def skills_dir(a):
    return ARMS_DIR / a['skills_dir'] if a['skills_dir'] else None


def skill_names(a):
    d = skills_dir(a)
    return sorted(p.parent.name for p in d.glob('*/SKILL.md')) if d else []


def tools(a):
    return (*TOOLS, 'Skill') if a['skills_dir'] else TOOLS


def prompt(a, ticket):
    parts = ['Resolve the following issue in this repository.', ticket.strip()]
    if a['instruction']:
        parts.append(a['instruction'])
    parts.append(DEF['closing'])
    return '\n\n'.join(parts)


def install(a, ws):
    """Guide as ./CLAUDE.md and skills in ./.claude/skills/, both excluded from git so they are in no diff."""
    ws = Path(ws)
    exclude = ws / '.git' / 'info' / 'exclude'
    cur = exclude.read_text() if exclude.exists() else ''
    exclude.write_text(cur + ''.join(f'{e}\n' for e in EXCLUDES if e not in cur.splitlines()))
    (ws / 'CLAUDE.md').unlink(missing_ok=True)
    shutil.rmtree(ws / '.claude', ignore_errors=True)
    if a['guide']:
        shutil.copy(GUIDE, ws / 'CLAUDE.md')
    d = skills_dir(a)
    if d:
        for s in d.glob('*/SKILL.md'):
            shutil.copytree(s.parent, ws / '.claude' / 'skills' / s.parent.name)


def expected_visibility(a):
    return {'tools': sorted(tools(a)), 'skills': skill_names(a), 'mcp_servers': []}


def memory_files(ws):
    """Instruction files the agent could load from the workspace (CLAUDE.md, AGENTS.md, .claude/ rules)."""
    ws = Path(ws)
    found = [p for pat in ('**/CLAUDE.md', '**/CLAUDE.local.md', '**/AGENTS.md', '.claude/rules/**/*', '.claude/settings*.json')
             for p in ws.glob(pat) if '.venv' not in p.parts and p.is_file()]
    return sorted(str(p.relative_to(ws)) for p in found)


def fingerprint():
    h = hashlib.sha256()
    for p in sorted(ARMS_DIR.rglob('*')):
        if p.is_file():
            h.update(str(p.relative_to(ARMS_DIR)).encode() + b'\0' + p.read_bytes())
    return h.hexdigest()
