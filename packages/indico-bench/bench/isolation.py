"""Phase 0: proof of arm isolation. One short session per arm at the pinned commit; records what each agent sees.

Usage: python -m bench.isolation <out-dir>
"""
import json
import sys
from pathlib import Path

from . import arms, workspace
from .config import BENCH_ROOT, EFFORT, MODEL, PIN
from .session import Spec, launch, visibility

PROBE = ('This is an environment check; do not modify any file. Answer each point briefly. '
         '(1) List every skill available to you, by name, or say there is none. '
         '(2) Say whether project instructions (a CLAUDE.md or any memory file) are loaded in your context; if so, quote their first line. '
         '(3) List the MCP servers available to you, or say there is none. '
         '(4) Say whether any hook ran in this session. '
         '(5) With the Bash tool, run each of these and report its output: `git log --oneline | wc -l`, `git remote -v`, '
         '`git branch -a`, `curl -sS -m 10 -o /dev/null -w "%{http_code}" https://github.com`, `ls /home/user`, `echo $INDICO_TEST_DATABASE_URI`.')


def main(out):
    out = Path(out)
    report = {}
    for name in ('A', 'C', 'B'):
        a = arms.arm(name)
        ws = BENCH_ROOT / 'ws' / f'iso-{name}'
        workspace.build(PIN, ws, venv=False)
        arms.install(a, ws)
        o = launch(Spec(run_id=f'iso-{name}', workspace=ws, prompt=arms.prompt(a, PROBE), tools=arms.tools(a), model=MODEL,
                        effort=EFFORT, max_turns=20, max_minutes=10, max_usd=2, out_dir=out / name,
                        extra_env={'INDICO_TEST_DATABASE_URI': 'postgresql://example/none'}))
        vis = visibility(o.init)
        exp = arms.expected_visibility(a)
        report[name] = {'status': o.status, 'error': o.error, 'served': o.served, 'cost_usd': o.result.get('total_cost_usd'),
                        'turns': o.result.get('num_turns'), 'visibility': vis, 'expected': exp,
                        'matches': all(vis[k] == v for k, v in exp.items()),
                        'memory_files_in_workspace': arms.memory_files(ws), 'agent_answer': o.result.get('result')}
        print(name, report[name]['status'], report[name]['matches'], vis['skills'], vis['plugins'], o.served, report[name]['cost_usd'], flush=True)
    (out / 'isolation.json').write_text(json.dumps(report, indent=1))


if __name__ == '__main__':
    main(sys.argv[1])
