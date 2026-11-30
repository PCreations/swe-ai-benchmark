"""Oracle 6.3: blind review of a run's diff by a separate agent session, on a fixed grid.

The reviewer sees the ticket and the diff only, in an empty workspace: no repository, no arm, no transcript. Files that
would reveal the arm are stripped from the diff before it is shown (project guide, skills and their state, any file
under the agent's configuration directory).
"""
import json
import re
import shutil
from pathlib import Path

from .config import BENCH_ROOT, EFFORT, MODEL
from .session import Spec, launch

CRITERIA = ('conventions', 'reuse', 'scope', 'readability', 'tests', 'risk')
GRID = '''| Criterion | 0 | 1 | 2 |
| --- | --- | --- | --- |
| conventions (project conventions) | Ignored | Partly followed | Followed |
| reuse (reuse of existing code) | Duplicates what exists | Partial | Reuses |
| scope (scope of the change) | Touches unrelated parts | A few strays | Limited to the task |
| readability (for the next developer) | Hard | Acceptable | Clear |
| tests (tests added) | None or brittle | Partial | Cover the behaviour |
| risk (risk introduced) | High | Moderate | Low |'''

REVEALING = re.compile(r'^(CLAUDE\.md|AGENTS\.md|\.claude/|.*\.claude/work/|.*acceptance-tests\.json$)')


def strip_diff(diff):
    """Remove the per-file sections of the diff whose path reveals the arm."""
    out, keep = [], True
    for line in diff.splitlines(keepends=True):
        if line.startswith('diff --git '):
            m = re.match(r'diff --git a/(\S+) b/(\S+)', line)
            keep = not (m and (REVEALING.match(m.group(1)) or REVEALING.match(m.group(2))))
        # A line naming the agent's configuration directory (e.g. `.claude/work/` added to .gitignore) reveals the arm.
        if keep and not (line.startswith(('+', '-')) and '.claude' in line and not line.startswith(('+++', '---'))):
            out.append(line)
    return ''.join(out)


PROMPT = '''You are reviewing a change made to Indico (an open-source event management application written in Python/Flask/SQLAlchemy with a React front end) in answer to the ticket in `ticket.md`. The change is the unified diff in `change.diff`. Read both files. You have no access to the rest of the repository; judge from the diff and your knowledge of Indico.

Score the change on this grid (0, 1 or 2 per criterion):

{grid}

Also list the DEFECTS you find: concrete problems a maintainer would have to fix before merging — wrong or missing behaviour required by the ticket, a bug introduced, a security or data-integrity problem, a missing migration, a broken existing behaviour. Do not list style preferences. Each defect: one sentence, with the file it is in.

Reply with ONLY a JSON object, no prose before or after, exactly of this form:
{{"scores": {{"conventions": 0, "reuse": 0, "scope": 0, "readability": 0, "tests": 0, "risk": 0}}, "defects": [{{"file": "...", "defect": "..."}}], "summary": "one or two sentences"}}'''


def parse_reply(text):
    m = re.search(r'\{.*\}', text or '', re.S)
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
    except ValueError:
        return None
    s = v.get('scores', {})
    if not all(isinstance(s.get(c), int) and 0 <= s[c] <= 2 for c in CRITERIA):
        return None
    return {'scores': {c: s[c] for c in CRITERIA}, 'score': sum(s[c] for c in CRITERIA), 'defects': v.get('defects') or [],
            'summary': v.get('summary', '')}


def review(run_id, ticket, diff, out_dir, max_usd=3):
    ws = BENCH_ROOT / 'ws' / f'review-{run_id}'
    shutil.rmtree(ws, ignore_errors=True)
    ws.mkdir(parents=True)
    (ws / 'ticket.md').write_text(ticket)
    (ws / 'change.diff').write_text(strip_diff(diff))
    o = launch(Spec(run_id=f'review-{run_id}', workspace=ws, prompt=PROMPT.format(grid=GRID), tools=('Read', 'Grep', 'Glob'),
                    model=MODEL, effort=EFFORT, max_turns=30, max_minutes=15, max_usd=max_usd, out_dir=Path(out_dir)))
    shutil.rmtree(ws, ignore_errors=True)
    parsed = parse_reply(o.result.get('result', '')) if o.status == 'ok' else None
    return {'status': o.status, 'error': o.error, 'served': o.served, 'cost_usd': o.result.get('total_cost_usd'), 'review': parsed}
