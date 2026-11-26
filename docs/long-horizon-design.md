# Long-horizon study design (draft, 2026-11-24)

Status: **design for review. Nothing here has been built or run.** Every model call (pilot or study) needs the user's
explicit approval; authoring tickets uses no `claude -p` call.

## 1. Question

Does harness-enforced ATDD pay back in cost when one code base receives many features? In the studies so far
(8 checkpoints at most), B's cost per feature is 2–3 times A's. The ratio narrows by about 5 % per checkpoint, but
the analysis of cost normalized by ticket size (`cost-per-feature-analysis.md`) shows this comes mostly from the
dilution of the TEST phase. The implementation itself is not cheaper on ATDD code, and the extrapolated crossover
(checkpoint 21, 95 % CI [13, 120]) lies outside the benchmark.

This study extends the horizon to **24 chained tickets per code base**, with the ticket mix a maintained product
receives (features, but also change requests that rewrite earlier behaviour, incidents and non-functional work).
That is where a regression net and less eroded code should pay.

**Hypotheses (preregistered before any call):**

- **H1, narrowing.** The B/A cost ratio falls with the ticket index.
- **H2, payback.** Over the last third of the horizon (tickets 17–24), B costs no more than A.
- **H3, mechanism.** B's *implementation* cost (TEST excluded) falls relative to A's, mainly on change-request tickets.

H1 without H3 means the fixed overhead is being diluted, not that quality pays off.

## 2. Material: 6 SCBench problems, each extended to 24 tickets

The upstream problems are Apache-2.0. Extensions keep the license notice and the canary, and live in this repository
(`problems/long/<name>/`), pinned by their own lock hash. Their first checkpoints are the upstream ones, unchanged,
which gives a direct replication anchor with the earlier studies.

| problem | domain | upstream tickets | new tickets | reference LOC today |
|---|---|---|---|---|
| cfgpipe | configuration resolver CLI | 6 | 18 | 933 |
| execution_server | HTTP job execution service | 6 | 18 | 1,990 |
| mvvault | versioned data archive CLI | 6 | 18 | 1,855 |
| log_query | query language over NDJSON | 5 | 19 | 3,111 |
| etl_pipeline | pipeline DSL | 5 | 19 | 3,214 |
| file_backup | backup scheduler CLI | 4 | 20 | 1,830 |

Selection rule, fixed now: accepted at 100 % in both arms of the QA study (so no known specification trap), at least
4 upstream checkpoints, reference code under 3,500 lines, and six distinct domains. Excluded on this rule:
circuit_eval and sith (code bases already 5,000–9,500 lines), datagate (B 57 %), and the problems with known
ambiguities.

### Ticket mix (new tickets, fixed order, the same for both arms)

| type | share | what it is | why |
|---|---|---|---|
| feature | about 50 % | additive, like SCBench | continuity |
| change request | about 25 % | rewrites a behaviour from an earlier ticket (new default, new output format, a rule reversed); the hidden tests of the old behaviour are **retired** | the case where a regression net should pay |
| incident | about 10 % | a "production" report on an edge case that crosses several earlier features | rewards coherent code |
| non-functional | about 15 % | deprecating a flag with an alias, migrating a config or storage format, a scale limit (checked by input size with generous time limits, never by tight timing) | maintenance work |

**Ticket size held in a band.** Each new ticket changes 40 to 200 lines of the reference solution, so a later ticket
is not larger by construction. Every ticket carries three preregistered size measures: reference churn (primary),
words of the specification, and new hidden tests.

### Retired tests (change requests)

A hidden test can carry `@pytest.mark.retired(at=N)`. The problem's `conftest.py` skips it when `--checkpoint` ≥ N
(the evaluator already passes `--checkpoint`). Skipped tests are neither required nor counted. Calibration checks that
every retired test **fails** on the new reference: this proves the change is real, and that an agent that ignores the
ticket gets caught.

### Authoring pipeline (no `claude -p` call)

1. **Roadmap per problem**: 18–20 typed and ordered tickets, each with a one-line summary. Reviewed by the user, who
   plays the product owner.
2. **Per ticket**:
   - a specification in SCBench style (user-facing behaviour with examples);
   - the change to the reference solution;
   - black-box hidden tests in the core / functionality / error groups, run through the program's public interface only;
   - the list of retired tests.
3. **Automated checks**:
   - the reference passes every required test of the ticket, twice, with the official Docker evaluator;
   - churn falls within the band;
   - retired tests fail on the new reference;
   - per-test time stays under 30 s.
4. **Derivability audit**: for every hidden test, can its expected value be derived from the specifications so far?
   Each case where it can't is fixed in the specification. The earlier studies showed that most persistent failures
   came from spec ambiguities, and the QA agent should not have to settle a decision that the ticket could have
   stated.
5. **Freeze**: lock hash, calibration of the 144 checkpoints with a sequential recheck (same rule as before:
   non-deterministic problems are excluded before any call).

Authoring is done by Claude in a development session in this repository, with the user reviewing the roadmaps. Bias:
the same model family writes the tickets and solves them. The bias is identical in both arms, so it doesn't affect
the comparison, but it is documented.

## 3. Protocol

Unchanged from 0.7.1 except where noted.

- Arms A (control) and B (harness-enforced ATDD, TEST + IMPLEMENT + repairs in a single session). QA by the
  hidden tests, with reports written by the QA agent (audit mode), at most 3 fix rounds, QA tokens counted
  separately.
- Same model, CLI, effort, prompts, sandbox and budgets as the 0.7.1 study.
- **Turn budget raised for both arms**, from 60 to 80, because the code bases will grow to 5–8,000 lines. Fixed
  before the pilot, and confirmed or adjusted only from the pilot's data (`max_turns` hits).
- A trajectory continues whatever happens: a ticket that isn't accepted after 3 rounds does not stop the next one
  (intention to treat). This is how real maintenance works: debt carries forward.
- Change requests: in B, the TEST phase may rewrite the acceptance tests that the ticket makes obsolete. These
  changes are already recorded (`test_phase_modified_existing`, `weakening_flags`) and not rejected, since the
  protocol already plans for a spec changing the contract. The hidden tests catch any abusive deletion.
- Run order: the two arms of the same (problem, repetition) run side by side on different workers, so model drift
  over the week affects both equally.

### Scale

6 problems × 24 tickets × 2 arms × **2 repetitions** = 24 trajectories, 576 checkpoints. The statistical power comes
from the number of problems (bootstrap by problem), not from repetitions.

Estimate, projected from the 0.7.1 study (3.2 calls per checkpoint, rising with code size):

- about 2,000–2,400 calls;
- about $1,800–2,300 API-equivalent;
- 6–8 days with `--workers 3`.

Probably more than one account's usage limit: the `repin` procedure exists.

## 4. Outcomes (preregistered)

- **Primary.** Slope of log(B cost / A cost) against the ticket index, on matched tickets (mean over repetitions),
  with problem fixed effects and a 95 % problem-bootstrap CI. Cost = developer cost until QA acceptance (or 3 rounds),
  QA excluded.
- **Key secondaries:**
  - H2: geometric-mean B/A ratio over tickets 17–24, with CI;
  - H3: the same slope for B's IMPLEMENT phase / A, overall and on change requests only;
  - B/A ratio by ticket type;
  - normalized-cost growth per arm (log cost / reference churn, problem fixed effects).
- **Other secondaries:**
  - QA acceptance;
  - QA rounds per ticket;
  - real regressions;
  - erosion and verbosity per ticket;
  - `max_turns` hits;
  - wall clock;
  - code size;
  - QA cost.

Implemented in `src/scb_atdd/longhorizon.py` and written by `scb-atdd report` (section "Long-horizon outcomes",
`stats.json` → `long_horizon`, `tickets.csv`) whenever the records carry ticket types. Definitions fixed there:

- a ticket is *matched* when both arms have a known cost; each arm's cost is its mean over repetitions;
- the last third of a problem with n tickets starts at ticket ⌊2n/3⌋ + 1 (17 for 24 or 25 tickets);
- "B's IMPLEMENT phase" is measured as B's developer cost minus the cost of its TEST phase call;
- slopes are reported as a relative change per ticket; with a single problem (pilot) no problem-bootstrap
  interval exists, and a ticket-bootstrap interval is given as descriptive only.

**Decision rule, written before the data:**

| outcome | interpretation |
|---|---|
| H2 upper bound < 1 | **quality pays off** within 24 tickets |
| H1 CI < 0 and H3 CI < 0, H2 not reached | quality pays off but has not caught up; crossover extrapolated with CI |
| H1 CI < 0, H3 not | dilution of the fixed overhead only |
| H1 CI contains 0 | no narrowing |

Statistical limit: 6 clusters make the bootstrap CIs wide. The results will be reported as estimates with intervals,
without a significance claim.

## 5. Harness work (tested without any model call)

1. A second problem root (`problems/long/`) with its own lock and pin, the calibration being reused.
2. A `retired(at=N)` marker in a shared conftest, with calibration checks (a retired test fails on the new reference).
3. Ticket metadata in every record (type, the three size measures, cumulative reference LOC).
4. Statistics for the preregistered outcomes, and per-ticket curves in the report and token breakdown.
5. Configuration `configs/long-horizon-pilot.yaml` (protocol 0.8.0), with a dry-run giving the call plan.

## 6. Steps and approvals

| step | model calls | approval |
|---|---|---|
| 1. Roadmaps for the 6 problems | none | user review |
| 2. Full authoring of **cfgpipe** (25 tickets as written), plus harness changes — done 2026-11-25 | none | — |
| 3. Pilot: cfgpipe, 1 repetition per arm (50 checkpoints, about 165 calls, about $155) | yes | **explicit** |
| 4. Go / no-go: budgets, determinism, ticket costs, protocol adjustments (all before the main study) | none | user |
| 5. Authoring of the other 5 problems, calibration, freeze | none | — |
| 6. Main study (2,000–2,400 calls) | yes | **explicit** |

The pilot is not part of the analysis (its problem is rerun in the main study with frozen parameters).
