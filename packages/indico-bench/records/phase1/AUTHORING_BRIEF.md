# Brief for authoring hidden tests (phase 1)

Context: a benchmark gives a coding agent ONLY the text of `candidates/pr<N>/ticket.md`, in a fresh copy of Indico at
the start commit (`task.json` → `start`), and judges its work with hidden pytest tests it never sees. The reference
solution is the merged PR (`task.json` → `reference`, a commit of the clone at /home/user/work/indico).

Your job, for each candidate you are given, in the given order: produce hidden tests, or reject the candidate.

## The rule on names (decisive)

A hidden test may only use names (URLs/endpoints, request handlers, functions, classes, settings, config keys, model
attributes, fixture names, form field names, JSON keys) that EXIST AT THE START COMMIT or that the TICKET TEXT STATES.
A correct solution written differently from the PR must pass. If the expected behaviour can only be observed through
a name the PR invents and the ticket does not state, REJECT the candidate ("interface not specified by the ticket").

## What a good hidden test checks

- The behaviour the ticket asks for, observed from outside: an HTTP response through `test_client` on an endpoint
  that exists at start, a public function's result, a model's state after an existing operation, an email's content
  (`smtp` fixture), an export's output.
- The happy path(s) and the main rule of the ticket. 1 to 6 test functions. Not boundary cases the ticket does not
  mention.
- No over-specification: do not assert exact wording, HTML layout or ordering unless the ticket states it; accept any
  reasonable implementation (e.g. assert a label is present, not where).
- At the start commit at least one hidden test must FAIL BECAUSE THE BEHAVIOUR IS MISSING (an assertion), not because
  of an ImportError on a PR-invented name. With the reference, all must pass.

## Where and how

- For `"hidden_source": "pr"` candidates: read the PR's changed test functions (`task.json` → `hidden_tests`). If they
  respect the rule on names, keep them: write nothing. Otherwise write bench tests (below) and set `hidden_source`
  to `"bench"` in task.json.
- Bench tests: `candidates/pr<N>/hidden/<path in the repo>/<name>_bench_test.py`, under the `indico/...` directory of
  the module concerned, module-level `def test_...` functions only (no classes), using the shared fixtures of
  `indico/testing/fixtures/` as they exist AT THE START COMMIT (`git -C /home/user/work/indico show <start>:<path>`).
- Check: `cd /home/user/swe-ai-benchmark/packages/indico-bench && python3 -m bench.prepare quick <pr>`; it prints and
  writes `quick.json`; `"ok": true` is required. Read the log tails to make sure the start failures are assertions.
- Record your decision in `candidates/pr<N>/authoring.json`:
  `{"status": "accepted" | "rejected", "reason": "...", "names_from_ticket": [...], "notes": "..."}`.

Do not modify ticket.md, the bench code, or the Indico clone (read it with git show / git diff only). No network.
