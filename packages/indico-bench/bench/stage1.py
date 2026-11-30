"""Stage 1 defects: found by the agent itself, read from its transcript.

Definition (fixed before the main batch): one stage-1 defect is one episode where
  1. a pytest run of the agent reports failing tests (FAILED/ERROR lines of pytest's summary),
  2. the agent then edits application code (a non-test file),
  3. a later pytest run no longer reports at least one of those failures while reporting passes.
Consecutive failing runs with no application edit in between belong to the same episode. An edit is an Edit/Write
call, or a Bash command that writes files (sed -i, perl -i, redirection, tee, patch, git apply/checkout, mv/cp, a
script that opens a file for writing); a Bash edit counts as an application edit unless every path it names is a test
path. A failure the agent "fixes"
by editing only tests is not counted: the code was not wrong, or the defect was hidden rather than fixed.
"""
import json
import re

from .oracle import is_test_path

WRITE_RE = re.compile(r"(\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-p?i|(?<![0-9&2])>{1,2}\s*(?!/dev/null|&)\S|\btee\b|\bpatch\b|"
                      r"\bgit\s+(apply|checkout|restore)\b|\b(mv|cp)\s|open\([^)]*['\"][wa]['\"]|write_text\(|\.write\()")
PATH_RE = re.compile(r'[\w./-]+\.(?:py|js|jsx|ts|tsx|html|txt|tpl|tex|scss|yaml|json|rst|cfg|ini)\b')
FAIL_RE = re.compile(r'^(?:FAILED|ERROR)\s+(\S+?::\S+?)(?:\s+-\s|$)', re.M)
PASS_RE = re.compile(r'\b\d+ passed\b')


def _events(raw):
    """Chronological (kind, payload): ('bash', (id, command)), ('result', (id, text)), ('edit', path)."""
    for line in raw.splitlines():
        try:
            v = json.loads(line)
        except ValueError:
            continue
        msg = v.get('message') if isinstance(v, dict) else None
        if not isinstance(msg, dict) or not isinstance(msg.get('content'), list):
            continue
        for b in msg['content']:
            if not isinstance(b, dict):
                continue
            if b.get('type') == 'tool_use':
                name, inp = b.get('name'), b.get('input') or {}
                if name == 'Bash':
                    yield 'bash', (b.get('id'), str(inp.get('command', '')))
                elif name in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
                    yield 'edit', str(inp.get('file_path', ''))
            elif b.get('type') == 'tool_result':
                c = b.get('content')
                text = c if isinstance(c, str) else '\n'.join(x.get('text', '') for x in c or [] if isinstance(x, dict))
                yield 'result', (b.get('tool_use_id'), text)


def analyse(raw, workspace=''):
    pytest_ids, runs, episodes = set(), [], 0
    open_failures, app_edit_since = set(), False
    edits = []
    for kind, payload in _events(raw):
        if kind == 'bash':
            tid, cmd = payload
            if 'pytest' in cmd:
                pytest_ids.add(tid)
            elif WRITE_RE.search(cmd):
                paths = PATH_RE.findall(cmd)
                edits.append(f'bash:{cmd[:80]}')
                if not paths or not all(is_test_path(p.lstrip('./')) for p in paths):
                    app_edit_since = True
        elif kind == 'edit':
            rel = payload[len(workspace):].lstrip('/') if workspace and payload.startswith(workspace) else payload
            edits.append(rel)
            if not is_test_path(rel):
                app_edit_since = True
        elif kind == 'result':
            tid, text = payload
            if tid not in pytest_ids:
                continue
            failing = {m.group(1) for m in FAIL_RE.finditer(text)}
            passing = bool(PASS_RE.search(text))
            runs.append({'failing': len(failing), 'passing': passing})
            if open_failures and app_edit_since and passing and (open_failures - failing):
                episodes += 1
                open_failures = set()
            if failing:
                if app_edit_since or not open_failures:
                    open_failures = set(failing)
                else:
                    open_failures |= failing
                app_edit_since = False
    return {'defects_stage1': episodes, 'pytest_runs': len(runs), 'pytest_runs_failing': sum(1 for r in runs if r['failing']),
            'edits': len(edits), 'bash_edits': sum(1 for e in edits if e.startswith('bash:')),
            'test_edits': sum(1 for e in edits if not e.startswith('bash:') and is_test_path(e))}
