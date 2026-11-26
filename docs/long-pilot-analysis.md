# Long-horizon pilot analysis (`scb-atdd-long-pilot-01`, protocol 0.8.0)

cfgpipe extended to 25 chained tickets (6 upstream + 19 new: features, change requests, incidents, non-functional),
2 arms × 1 repetition = 2 trajectories, 50 checkpoints. Run 2026-11-26 with `--workers 2`. One problem: every interval
below is a ticket bootstrap, descriptive only; the preregistered decision rule cannot be applied. Aggregates only; raw
data on the private `long-pilot-data` branch.

## 1. Integrity — OK

- 2/2 trajectories complete, 50/50 checkpoints evaluated, 0 censored. 101 `claude -p` calls: 100 success, 1 `max_turns`
  (B's TEST phase at ticket 19, at its share of the budget), 0 timeout.
- Every call: `claude-opus-5-5` requested and served, CLI 2.1.317, `authMethod` claude.ai, `apiKeySource` none, one
  account fingerprint, usage per call. Problems tree ffc9b571705e as locked.
- API-equivalent cost: $79.3 in the ledger (developers A $15.0, B $61.7; QA engineer $2.6). Planned: about 165 calls
  and $155.
- Budgets: the 80-turn limit was never reached by a whole ticket (largest: A 38 turns, B 53).
- The official evaluator handled the retired tests of the 5 change requests and 2 incidents without infrastructure
  failure.

## 2. Outcome: both arms deliver every ticket

| | A | B |
|---|---|---|
| tickets accepted by QA | 25 / 25 | 25 / 25 |
| accepted at first delivery | 20 / 25 | 20 / 25 |
| QA fix rounds (total) | 5 | 5 |
| developer cost, total / per ticket | $15.0 / $0.60 | $61.7 / $2.47 |
| developer turns per ticket | 14 | 32 |
| agent wall clock, total | 0.85 h | 3.85 h |
| final production code (lines) | 2,306 | 2,222 |
| erosion, mean / final | 0.59 / 0.68 | 0.64 / 0.77 |
| verbosity, mean | 0.34 | 0.51 |
| true regressions | 0 | 0 |

Rejected first deliveries: A at tickets 1–4 and 22; B at 1–3, 6 and 16. All fixed in one round.

## 3. Long-horizon outcomes: no narrowing

| outcome | estimate | 95 % ticket-bootstrap interval (descriptive) |
|---|---|---|
| H1: change of the B/A cost ratio per ticket | +0.5 % | [−1.2 %, +2.2 %] |
| H2: B/A ratio over tickets 17–25 | 4.40 | [3.52, 5.56] |
| H3: change per ticket of (B outside its TEST phase) / A | +0.3 % | [−1.5 %, +2.4 %] |
| H3 on the 5 change requests | +0.7 % | [+0.1 %, +4.0 %] |
| B/A ratio, all tickets | 4.14 | [3.75, 4.59] |
| B/A ratio by type: F / CR / INC / NF | 4.02 / 4.40 / 3.43 / 4.88 | |

- The ratio is flat. Mean cost per ticket by third of the roadmap: A $0.51 → $0.64 → $0.65; B $2.09 → $2.46 → $2.81.
  Raw cost grows 1.6 % per ticket in A and 2.1 % in B.
- To reach parity at ticket 25 from a ratio of 4.1, the ratio would have to fall by about 5.5 % per ticket. The most
  favourable bound seen (−1.2 %) puts parity near ticket 120.
- Change requests are not cheaper for B: its ratio there (4.40) is above the feature ratio (4.02).

## 4. Why: A is not in difficulty, and B's overhead grows

- **A pays no visible maintenance penalty.** 14 turns and $0.60 per ticket, nearly constant over 25 tickets, 80 %
  accepted at first delivery, no regression. Its token breakdown has no test activity at all: A reads the file, edits,
  and delivers. A 2,300-line single-file program stays within what the model handles directly.
- **B's cost is dominated by its own process.** 44 % of B's cost is re-reading its session (the IMPLEMENT phase resumes
  the TEST session); the TEST phase itself is 35 % ($21.6, rising from $0.70 to $0.98 per ticket). B's acceptance
  suite reaches 1,145 test functions, and B's wall clock per ticket rises from 6 to 12 minutes.
- **B outside its TEST phase still costs 2.7 times A**, flat. In the main study (separate sessions) that ratio was
  1.0–1.15; the difference here is the resumed session.
- **B's code is not cleaner here**: erosion is higher in B (0.77 against 0.68 at ticket 25), the reverse of the
  0.7.1 study; duplicated lines are lower in B (89 against 142).
- B rewrote existing acceptance tests at 7 tickets (3, 5, 9, 15, 17, 19, 25), 3 of them change requests; 9 tests at
  ticket 15 (shared store keys).

## 5. Go / no-go for the main study

Works as designed: tickets, retired tests, evaluator, budgets, statistics, cost (about half the estimate).

Does not support launching the main study as designed: the hypothesis needs arm A to slow down as the code base
ages, and on this problem it does not within 25 tickets. Five more problems of the same kind and size would most
likely measure the same flat ratio with a proper interval, for about $1,000 API-equivalent (the pilot's cost × 12)
plus the authoring of about 95 tickets. Limits of this reading: one problem, one repetition per arm, a small single-file CLI.
