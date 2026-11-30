# Indico bench v2 — large tickets, chained requests, browser QA in the loop

Decided by the owner on 2026-11-30, after the mini-pilot and the first half of the main batch showed that small
isolated tickets (2 to 77 lines of Python in the reference) do not discriminate the arms: every arm delivers them.
The v1 main batch runs to its end and is kept as the small-ticket baseline.

## 1. What changes

| | v1 | v2 |
| --- | --- | --- |
| Tickets | small real tickets, issue text as written | **Track L**: large real tickets (option 1); **Track S**: a chained feature of successive requests (option 2) |
| Feedback during the run | none: one session, then oracles | **browser QA in the loop**: after each delivery a QA agent tests the running Indico in a browser and reports bugs as a human tester would; the implementer gets the report and fixes, up to K rounds |
| Defect stages | 1 agent, 2 hidden tests, 3 regressions, 4 review | 1 agent, **QA (found in the loop)**, then delivered: hidden tests, regressions, review |
| Caps | 150 turns, 60 min, 15 $ | per session about 500 turns, 3 h, 50 $ (recalibrated at the v2 mini-pilot) |

## 2. Track L — large real tickets

- Pool: merged PRs of indico/indico since 2023 that change at least ~150 lines of Python application code, or ~300
  lines of application code with server-side behaviour (27 such PRs since mid-2024 alone; extended back to 2023).
- Ticket: the need, as the issue or the PR description states it, rewritten as a product ticket (what, for whom,
  acceptance criteria in user terms), plus a short **Expected interface** section that names what the hidden tests
  and the QA use (URLs, setting names, model or field names) — and nothing about how to implement it. This is the
  departure from v1 (where the ticket was the issue text as written): without it, a correct solution designed
  differently would fail tests written against the PR's own names. The rewrite is done by a separate agent under fixed
  rules and frozen before any run.
- Hidden tests: the PR's tests when they use only declared names, else bench tests against the declared interface;
  validated as in v1 (fail at start, pass with the reference PR, stable 3+2).
- Draw: classified and drawn at random with a fixed seed, as in v1; target about 10 tasks.

## 3. Track S — a chained feature (debt)

- One substantial feature grafted onto Indico, cut into 6 to 8 successive requests, each delivered on top of the arm's
  own previous result (replayed PRs do not chain: each arm's code diverges). Candidate features (owner picks):
  - **Waiting list and seat transfers for registrations** — capacity, automatic promotion, transfer of a seat to
    another person with approval, notifications, manager overview, payment interaction.
  - **Room booking approval chains** — per-room approvers, delegations, escalation after a delay, conflict handling,
    audit log, export.
  - **Abstract reviewing assignments** — reviewer pools, conflicts of interest, load balancing, deadlines and
    reminders, reassignment.
- Each request: product text + Expected interface + acceptance criteria. Hidden tests written in advance per request,
  validated against a reference implementation written by the bench (not measured), step by step.
- Debt measure, in addition to the per-step defects: regressions of earlier steps' hidden tests at each later step,
  and at the end a probe request implemented by a neutral agent (arm A) on each arm's final code: its cost and defects.

## 4. Browser QA oracle in the loop

- Deployment of a delivery: the agent's tree, Indico configured for development (indico.conf, a fresh database with
  `indico db prepare`), web assets built (webpack, node modules prepared beforehand, no network for the agent), seed
  data (users with known passwords and roles, a category, events), `indico run` on a local port.
- QA session: a separate headless agent session with Playwright and Chromium, the ticket (with its Expected interface
  and acceptance criteria), the seeded accounts and the URL. No access to the code, the tests, the transcript or the
  arm. It explores as a tester and writes `qa-report.md`: for each bug a title, the steps to reproduce from the seeded
  state, what was expected (which part of the ticket) and what was observed. No hint at a cause or a fix.
- Loop: the report goes verbatim to the implementer in a new session on the same workspace ("QA found these problems;
  fix them"). Up to K = 2 QA rounds per delivery (QA, fix, QA, fix), then the oracles. A QA round that finds nothing
  ends the loop.
- Measures added per run: number of QA rounds, bugs reported per round, bugs still reproducible at the next round,
  cost and duration of each fix session, and the defects delivered after the loop. The same QA model, prompt and seed
  data in every arm; QA reports kept; a sample checked by the owner for false positives.

## 5. Arms

A, C, B as in v1. Open question for the owner: add arm **Q** (C + the three rules applied in Indico's own test idiom:
pytest `*_test.py` beside the code with the existing fixtures and test client, no DSL or driver layer), since B as
written imports a TypeScript four-layer test architecture that the reviewer penalizes as foreign to the project.

## 6. Order of work and gates

1. Feasibility spike (no model calls): build assets, configure and run Indico at a start commit, seed data, drive a
   login and an event page with Playwright, tear down. Measure the deployment time.
2. Track L: mine, rewrite tickets, write and validate hidden tests; Track S: owner picks the feature, the bench writes
   the requests, hidden tests and reference implementation.
3. QA loop in the runner; dry run on one task and one arm.
4. v2 mini-pilot: 2 Track L tasks x arms x 1 repetition, plus the first 2 steps of Track S for each arm. Cost per run
   measured, estimate for the full v2, owner's go-ahead (gate).
5. v2 main batch, analysis, report.

## 7. Cost, roughly, before measurement

A large-ticket run is one implementation session, up to two QA sessions and up to two fix sessions, plus the review:
several dollars per run at API prices, so a full v2 is in the hundreds of dollars and spans several of the owner's
usage windows. The v2 mini-pilot measures it before anything larger is launched.
