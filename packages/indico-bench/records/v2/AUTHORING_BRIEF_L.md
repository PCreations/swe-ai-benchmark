# Brief for authoring Track L tasks (v2: large tickets)

A benchmark gives a coding agent ONLY `candidatesL/pr<N>/ticket.md`, in a fresh copy of Indico at the start commit
(`task.json` → `start`). It works up to ~3 hours; a QA agent then tests the running application in a browser with the
same ticket and reports bugs; the agent fixes; finally hidden pytest tests judge the result. The reference solution is
the merged PR (`task.json` → `reference`, a commit of the clone at /home/user/work/indico). `source.md` holds the PR
description, the linked issues and screening notes. Your job per candidate: write the ticket and the hidden tests, or
reject the candidate.

## The ticket (`ticket.md`)

Written as a product owner would for a developer who knows Indico but not this change:
- `# <title>`; context (who needs what, why); the need; **Acceptance criteria** as a list, in user terms (what users,
  managers or admins can do and see, what is refused and with what kind of message, what emails say in substance);
- `## Expected interface`: ONLY the names the hidden tests and the QA rely on: URLs/endpoints (with method), setting or
  config names, model/field names, JSON keys, form field names, export column titles. Take them from the reference.
- No implementation guidance: no files to edit, no algorithm, no library choice, no mention of tests or a benchmark.
- Everything the hidden tests check must follow from the acceptance criteria and the interface. If a behaviour the
  tests need cannot be stated without dictating the implementation, drop it from the tests instead.
- Size: what the PR delivers, minus incidental refactors. No secrets, no links to the PR or commits.

## The hidden tests

- If the PR has tests (`hidden_source: "pr"`) and its changed test functions only use names that exist at the start
  commit or that your Expected interface declares, and check behaviour stated in your criteria, keep them (write
  nothing). Otherwise write bench tests and set `hidden_source` to `"bench"` in task.json.
- Bench tests: `candidatesL/pr<N>/hidden/<path in the repo>/<name>_bench_test.py`, module-level `def test_...` only,
  shared fixtures as they exist at the start commit, Flask `test_client` for endpoints. 4 to 10 tests: the main
  behaviours (happy paths) and the key refusals of the ticket; no boundary trivia, no exact wording or layout unless the
  ticket states it.
- At the start commit at least one hidden test must FAIL BECAUSE THE BEHAVIOUR IS MISSING (assertion, or a 404 on an
  endpoint the interface declares), and with the reference all must pass.
- Check: `cd /home/user/swe-ai-benchmark/packages/indico-bench && python3 -m bench.prepare quick candidatesL/pr<N>` →
  `"ok": true` required; read the log tails.

Reject the candidate (write `authoring.json` with `"status": "rejected"`) if the need cannot be written as a ticket
without dictating the implementation, if the behaviour is not observable server-side, or if the tests cannot be made
to pass with the reference. Record your decision in `candidatesL/pr<N>/authoring.json`:
`{"status": "accepted" | "rejected", "reason": "...", "interface": [...], "notes": "..."}`.
Do not modify the bench code or the Indico clone. No network. Do not use /srv/bench/ws, cfg, home or tmp.
