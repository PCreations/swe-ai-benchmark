"""v2: the browser QA oracle. A separate agent session tests a deployed delivery as a human tester would.

The QA agent gets the ticket (with its acceptance criteria and Expected interface), the URL, the seeded accounts and a
mailbox where the application's emails arrive. It has no access to the code, the tests, the implementer's transcript or
the arm. Its Bash runs in the sandbox with the deployment's host as the only allowed domain. It writes qa-report.md:
one section per bug, with steps to reproduce from the seeded state, what was expected (which part of the ticket) and
what was observed, and nothing about causes or fixes. The report is handed verbatim to the implementer.
"""
import re
import shutil
from pathlib import Path

from .config import BENCH_ROOT, EFFORT, MODEL, PKG, QA_ROOT
from .deploy import Deployment
from .session import Spec, launch

REPORT = 'qa-report.md'
QA_TOOLS = ('Read', 'Write', 'Edit', 'Bash', 'Glob', 'Grep')
QA_CAPS = {'turns': 80, 'minutes': 40, 'usd': 10}
NO_BUG = 'No bugs found.'

PROMPT = '''You are a QA tester. A developer has just delivered the change described in `ticket.md` to Indico, an event management web application. That version is running for you at {url}. Your job is to check, as a human tester would, that it does what the ticket asks, and to report every problem you find.

This directory holds what you may use:
- `ticket.md`: the ticket as the developer received it, with its acceptance criteria and its Expected interface;
- `accounts.md`: the accounts you can log in with, their roles, and the seeded data;
- `mailbox/`: the emails the application sends (one file per message), so you can check notifications;
- `qa_browser.js`: a helper that gives you a Chromium browser able to reach the application (`const {{ browser }} = require('./qa_browser'); const b = await browser();`), for Playwright scripts you write and run with node. You can also use curl against {url}.

How to work: write your Playwright scripts to files with the Write tool, then run them with short commands (`node check.js`), each finishing within about a minute (use timeouts in your scripts). If a command is ever refused, it is not a ban on Bash: rephrase it more simply (for instance move the logic into a script file) and go on. Emails can take a few seconds to arrive in `mailbox/`.

Test through the application only: its pages, forms and links, its HTTP endpoints named in the ticket, and its emails. You have no access to the application's code or tests: do not look for them and do not leave this directory. Do not restart or stop anything. Exercise each acceptance criterion, including the obvious refusals and the roles that should or should not be allowed, as a careful tester would; set up the data you need through the application itself.

When you are done, write `{report}` in this directory. For each problem, a section:

## Bug <n>: <short title>
**Steps to reproduce** (from the seeded state, numbered, precise enough for someone else to follow)
**Expected** (what should happen, and which part of the ticket says so)
**Observed** (what happens instead: page, message, HTTP status, email or its absence)

Describe only what a user can see. Do not guess at causes, do not mention code, and do not suggest fixes. If everything works, the file holds exactly one line: "{no_bug}". This report will be given as it is to the developer.'''


def qa_session(run_id, rnd, ticket, dep: Deployment, out_dir, caps=None, tries=2):
    """Runs the QA; a session that ends without a report is replayed once (a QA failure is not the implementer's)."""
    for t in range(1, tries + 1):
        r = _qa_once(run_id, rnd, ticket, dep, Path(out_dir) if t == 1 else Path(out_dir) / f'retry{t}', caps)
        if r['report'] is not None or r['error'] is not None:
            return r
    return r


def _qa_once(run_id, rnd, ticket, dep: Deployment, out_dir, caps=None):
    caps = {**QA_CAPS, **(caps or {})}
    name = f'{run_id}-qa{rnd}'
    ws = QA_ROOT / 'ws' / name
    shutil.rmtree(ws, ignore_errors=True)
    ws.mkdir(parents=True)
    (ws / 'ticket.md').write_text(ticket)
    shutil.copy(PKG / 'bench' / 'qa_browser.js', ws / 'qa_browser.js')
    info = dep.info()
    lines = [f'Application: {info["url"]}', f'Password of every account: {info["password"]}', '', 'Accounts:']
    lines += [f'- `{a["username"]}` ({a["first_name"]} {a["last_name"]}, {a["email"]}): {a["role"]}' for a in info['accounts']]
    lines += ['', 'Seeded data: a category "Conferences" holding the event "Bench Conference 2027" '
              f'(id {info.get("event_id")}), which has a registration form "Participants" (id {info.get("regform_id")}), open, '
              'with the personal data fields only.', 'Log in at /login/ (username and password).']
    if info.get('config'):
        lines += ['', 'This instance runs with these settings in its configuration file (indico.conf), which you cannot change:']
        lines += [f'- `{k} = {v!r}`' for k, v in info['config'].items()]
    if info.get('clock_url'):
        lines += ['', 'Time: you cannot wait hours, and the periodic background check does not run on its own on this instance. '
                  'Instead, a tester\'s control makes time pass:', '',
                  f'    curl -s -X POST "{info["clock_url"]}?hours=N"', '',
                  'It moves every stored payment deadline N hours earlier (so a deadline shown afterwards is N hours earlier '
                  'than before: that is the control, not a bug), then runs the background check once, as the scheduled job '
                  'would. Use it instead of waiting; never wait for real time to pass.']
    (ws / 'accounts.md').write_text('\n'.join(lines) + '\n')
    mailbox = ws / 'mailbox'
    dep.attach_mailbox(mailbox)
    o = launch(Spec(run_id=name, workspace=ws, prompt=PROMPT.format(url=info['url'], report=REPORT, no_bug=NO_BUG), tools=QA_TOOLS,
                    model=MODEL, effort=EFFORT, max_turns=caps['turns'], max_minutes=caps['minutes'], max_usd=caps['usd'],
                    out_dir=Path(out_dir), root=QA_ROOT, allowed_domains=(Deployment.HOST,),
                    extra_deny=('/srv/bench', str(BENCH_ROOT), '/opt/claude-code'),
                    extra_env={'NODE_PATH': '/opt/node22/lib/node_modules', 'PLAYWRIGHT_BROWSERS_PATH': '/opt/pw-browsers'}))
    report_path = ws / REPORT
    report = report_path.read_text() if report_path.exists() else None
    (Path(out_dir) / 'qa-report.md').write_text(report or '')
    shutil.rmtree(ws, ignore_errors=True)
    return {'status': o.status, 'error': o.error, 'served': o.served, 'cost_usd': o.result.get('total_cost_usd'),
            'turns': o.result.get('num_turns'), 'duration_s': o.duration_s, 'report': report, 'bugs': count_bugs(report)}


def count_bugs(report):
    if report is None:
        return None
    return len(re.findall(r'^##\s*Bug\b', report, flags=re.M | re.I))


FIX_PROMPT = '''A QA tester checked your delivery in the running application and reported the problems below. Fix them in the code, then make sure what the ticket asks still works. The ticket is unchanged; it is repeated after the report.

--- QA report ---
{report}
--- end of the QA report ---

--- Ticket ---
{ticket}'''
