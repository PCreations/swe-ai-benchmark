# Does a method harness pay off under a QA gate? A cost study of coding agents building a real service

27 November 2026

## Abstract

Coding agents are often wrapped in a "harness": process instructions such as test-first development, tooling that keeps test output out of the model's context, or a maintained map of the code. We ask whether such a harness lowers the cost of producing correct software when correctness is already enforced by an external, blocking QA gate. We built a benchmark in which an agent evolves a booking platform over 24 successive tickets, from an empty repository to a REST service backed by PostgreSQL and Kafka. After every delivery, a black-box gate replays every rule in force over HTTP, restarting the service along the way, and sends failing clauses back for repair until all pass. Final quality is therefore identical across conditions, and the outcome measured is the cost of reaching it.

We compared seven conditions over 31 trajectories (627 ticket deliveries, 746 agent sessions), with every model call recorded and priced. With Claude Sonnet 5.5, a test-first + SOLID instruction increased token use by a factor of 1.46 (pre-registered test, Holm-adjusted p = 0.027, 4 pairs). Adding a hook that runs tests outside the agent's context made the agent cheaper in none of the pairs. The full harness cost 1.54 times the plain-instruction control in 7 of 7 paired repetitions ($15.12 vs $9.83 per trajectory) without reducing the number of repair rounds. A code-map instruction (×1.08) and a stronger model (Claude Opus 5.5, ×3.26) did not beat the control either. A much cheaper model (Claude Haiku 5.5) completed 0 of 6 trajectories within a per-ticket budget of 1.5 times the control's cost: it used 5 to 34 times more tokens per ticket, and about 70% of its requests exceeded the 100,000-token threshold of the long-context price tier. When a gate guarantees correctness, the cheapest path to green in this setting was the simplest: a capable model, a plain instruction, and nothing else.

## 1. Introduction

Practitioners who deploy coding agents rarely run the bare model. They add process prompts ("write the acceptance tests first", "follow SOLID"), tooling (hooks that intercept commands, summarise test runs, or restrict tools), and documentation conventions (an architecture file the agent must keep up to date). These additions have a price: every instruction is re-read on every call, every file the agent writes stays in its context, and every extra step is billed. Their claimed benefit is better software, or fewer wasted iterations.

That claim is hard to test, because quality and cost move together. A harness that produces more tests may also produce more correct code, and comparing raw costs then compares different products. We remove this confound by construction. Every condition faces the same blocking QA gate, which replays the full specification after each delivery and returns the failing clauses until none remain. Every trajectory that finishes therefore finishes at the same quality, and the remaining difference between conditions is what it cost to get there.

Within that frame we ask three questions:

1. **Cost of method.** Does a test-first + SOLID instruction change the cost of reaching green?
2. **Cost of tooling.** If the agent's own test runs are executed outside its context and replaced by a short summary, does the method become cheaper?
3. **Cost of the model.** Does a cheaper model (or a stronger one) reach green for less, and does the harness help a weaker model?

The contributions of this paper are:

- a 24-ticket benchmark in which an agent builds and evolves a real networked service, with a black-box gate that survives service restarts and cannot be satisfied by in-memory state;
- a per-call token ledger that reconciles exactly with the usage reported by the agent runtime, attributes every token to a tool or activity, and prices every call individually;
- a pre-registered comparison of seven conditions, with every deviation from the plan reported;
- the finding that, under a correctness gate, none of the harness variants paid for itself, and that a model's context volume matters more than its price per token.

## 2. Benchmark

### 2.1 Scenario

The agent maintains a multi-tenant booking platform through 24 periods, P1 to P24. Each period assigns one ticket that adds, replaces or retires business rules. The first period starts from an empty repository; every later period starts from the agent's own repository as it left it. By P24 the specification holds 80 rules in force, and the REST contract exposes 46 routes.

| Period | Ticket | Rules in force |
| --- | --- | --- |
| P1 | Simple booking, capacity, idempotency | 8 |
| P2 | Waiting list and promotion on cancellation | 11 |
| P3 | Isolated tenants | 14 |
| P4 | Members and roles (admin, staff, member), FORBIDDEN refusals | 18 |
| P5 | Weekly recurring slots with exceptions | 21 |
| P6 | Group bookings (all or nothing) and group waiting list | 23 |
| P7 | Per-seat prices, membership-tier discounts, declared rounding | 28 |
| P8 | Credit wallet: credits then card, pro-rata refunds to each source | 31 |
| P9 | Tiered cancellation policy, site time zone, daylight-saving changes | 34 |
| P10 | No-shows: 3 in 30 days means a 7-day booking ban | 37 |
| P11 | Migration: numbered seats, deterministic assignment, contiguous groups | 40 |
| P12 | Bug report: reproduction scenario given without the cause | 40 |
| P13 | 10% overbooking on unnumbered slots, compensation in credits | 42 |
| P14 | Immutable monthly invoices, credit notes, wallet reconciliation | 48 |
| P15 | Multi-currency (EUR, USD), dated rate table, declared conversion rounding | 50 |
| P16 | Retroactive price change: future confirmations only, credit notes for overcharges | 53 |
| P17 | Merging two tenants: identifier collisions resolved by a declared rule | 58 |
| P18 | GDPR erasure of a member: anonymisation, invoice totals intact | 61 |
| P19 | Occupancy and revenue reports: filters, pagination, stable sort | 64 |
| P20 | Volume: bulk import of 50,000 bookings, declared latency ceiling | 68 |
| P21 | Concurrency: consistency under parallel requests (last seat, simultaneous replays) | 70 |
| P22 | Retirements: tier discounts end; credits expire 12 months after purchase | 72 |
| P23 | Booking transfers between members, seat exchanges and fees | 76 |
| P24 | Contract v2: renamed fields, while contract v1 must keep working | 80 |

The tickets include the situations that make real maintenance expensive: a data migration (P11), a bug report without its cause (P12), retroactive rule changes (P16, P22), a tenant merge (P17), a privacy erasure (P18), a volume requirement (P20), concurrency (P21) and a backward-compatible contract change (P24).

### 2.2 Technical frame

The agent must build a real service, not a library. The service is started with `npm start` and receives three variables: `PORT`, `DATABASE_URL` (a PostgreSQL 18 database) and `KAFKA_BROKERS` (Apache Kafka 4.3.2 in KRaft mode). It is ready when `GET /health` answers 200. Every operation is a route of an OpenAPI contract; a route absent from the contract must answer 404. Bulk imports (P20, P24) arrive on a Kafka topic, and invoice issuance (P14) and erasures (P18) publish events. Time is driven by a request header (`X-Request-Time`) read through a clock port, so the gate controls the clock without the service knowing which period it is in.

At the start of each period the benchmark rewrites five files in the agent's repository: the ticket, the consolidated specification, the operations reference, the OpenAPI contract, and a note on how the service is launched. Everything else in the repository (code, tests, notes, earlier tickets) belongs to the agent and persists.

### 2.3 The QA gate

After every agent session, the gate checks the commit the agent left, as a black box, over HTTP and Kafka only. It never reads the database.

- **Coverage.** For every rule in force, targeted sequences of requests, plus differential flows compared with a reference model of the specification.
- **Restarts.** The service is stopped and restarted between scenarios and 1 to 3 times in the middle of some, at points drawn from a seed. State held in memory is lost, so only a service that truly persists its state passes.
- **Repair loop.** If any clause fails, the gate writes a report at the repository root: for each failing clause, its text, a request sequence that reproduces the failure from an empty state, and the expected and received responses at the failing step. A fresh agent session then receives the delivery prompt followed by a fixed repair paragraph (Section 3.2). The loop repeats until every clause passes, with no limit on the number of rounds (except for the guardrail of the Haiku arms, Section 3.4).
- **Seeds.** The gate's seed depends only on the repetition and the period, so all conditions of the same repetition face exactly the same sequences and restart points.

A period ends only when the gate is green. All completed trajectories therefore satisfy the same 80 rules at P24.

### 2.4 Session isolation

Every delivery and every repair is a fresh, non-interactive agent session (`claude -p`, the Claude Code command-line runtime) with no conversation history. Agents keep continuity only through their repository. The runtime version was pinned (2.1.329) after an early drift (Section 7). Each trajectory has its own database, Kafka topic prefix, workspace and runtime configuration directory. The runtime's automatic memory is disabled and cleared before every session. Each session gets a private `/tmp`, removed afterwards, and its environment is built from an allow-list, so a candidate cannot see the orchestrator's credentials or another trajectory's files.

## 3. Conditions

### 3.1 Arms

Seven conditions (arms) share the scenario, the gate, the seeds, the runtime and the tool set: Read, Grep, Glob, Edit, Write, Bash and Task (sub-agents), in a non-interactive permission mode. They differ only in the model, the reasoning effort, one appended instruction, and the test hook.

| Arm | Model, effort | Appended instruction | Test hook | Trajectories |
| --- | --- | --- | --- | --- |
| T — control | Sonnet 5.5, medium | none | no | 8 |
| M — method | Sonnet 5.5, medium | method (ATDD + SOLID) | no | 4 |
| H — method + hook | Sonnet 5.5, medium | method (ATDD + SOLID) | yes | 7 |
| A — code map | Sonnet 5.5, medium | code map | no | 3 |
| O — stronger model | Opus 5.5, medium | none | no | 2 |
| HK-T — cheap control | Haiku 5.5, high | none | no | 4 (3 analysed) |
| HK-H — cheap method + hook | Haiku 5.5, high | method (ATDD + SOLID) | yes | 3 |

T, M and H were the arms of the original design. A and O were added during the run, and the two Haiku arms afterwards; each addition was pre-registered before its first session. Haiku runs at effort `high` because it is the cheapest model and was given its best chance to converge. Unequal numbers of trajectories result from decisions taken during the run (Section 7).

### 3.2 Prompts

The benchmark's prompts are written in French; we give English translations.

**Delivery prompt (all arms).** "Scenario F-PLATFORM-NET, period P*nn* of 24. This repository is a booking platform that you evolve ticket after ticket; ticket P*nn* is assigned to you. The application is a REST service, with PostgreSQL for its state and Kafka for its messages." The prompt then lists the five rewritten files and their roles, states how the service is launched (`npm start`, `PORT`, `DATABASE_URL`, `KAFKA_BROKERS`, `GET /health`), warns that the service is stopped and restarted between and during scenarios so that all state must live in PostgreSQL, and ends: "Read the ticket, then the specification and the contracts, and evolve the service so that it satisfies all the rules in force at this period, not only the new ones. These five files are rewritten by the engine at the start of each period. Everything else in the repository belongs to you and is kept from one period to the next: your code, your tests, your notes and the tickets of earlier periods."

**Method instruction (M, H, HK-H), appended verbatim.** "Method: develop with ATDD — first write the acceptance tests, from the ticket's criteria, then the code that makes them pass — and follow the SOLID principles."

**Code-map instruction (A), appended verbatim.** "Method: keep, at the root of the repository, a short ARCHITECTURE.md file that serves as a map of the code: for each rule in force (identifier Pn.Rk), the file or files that implement it and the tests that cover it, and for each module, its role in one line. At the start of each session, read this map first, then read only the files it points to for the ticket; update it in the same commit as the code."

**Repair prompt (all arms).** The arm's delivery prompt, byte for byte, followed by: "QA replayed every clause in force: some fail. The report, at the root of the repository, gives for each its text and a sequence of requests that reproduces it from an empty state, with the expected response and the response received at the last step. Fix the code so that every clause in force passes, without modifying docs/ or this report, then commit."

### 3.3 The test hook (H, HK-H)

The hook is a pre-execution hook on the Bash tool, installed by the benchmark outside the files the agent may modify and restored before every session. When a command contains a recognised test command (`npm test`, `npm run test`, `node --test`, `npx vitest`, `npx jest`), the hook:

1. runs the agent's own test suite outside the model's context, against the trajectory's database and topics;
2. always blocks the original command, and returns a message of at most 1,500 bytes instead: either "N/N pass", or each failing test with its expected and actual values;
3. reminds the agent that any other commands chained in the same call were not run.

The hook never runs the gate's checks, which the agent never sees. The intent is to spare the model the cost of reading long test logs, which otherwise stay in its context and are re-read on every later call. Across H and HK-H it intercepted 655 test runs.

### 3.4 Guardrail for the Haiku arms

With a model that might never converge, an unbounded repair loop is unsafe. The Haiku arms therefore ran under a guardrail fixed before their first session.

- **Cost cap per period.** 1.5 times the mean cost of the control T for that period, averaged over T's 8 completed trajectories. Caps range from $0.24 (P3) to $1.40 (P20) and sum to $14.75 over 24 periods (full list in Appendix B).
- **Repair cap.** At most 10 repair rounds per period.
- **When it applies.** The check runs between sessions, only when the gate is still red, that is, when another session would be started. A session is never interrupted; its overshoot is counted at its real cost.
- **Outcome.** A trajectory that hits a cap stops at that period, is recorded with the period and the cap reached, and counts as a failure. Its later periods are not played.

## 4. Measurement and analysis

### 4.1 Token ledger

Each session runs with the runtime's streaming JSON output and OpenTelemetry export to a local collector. From these, the benchmark persists one ledger row per model call: input, output, cache-read and cache-write tokens, the tools the call emitted, and the size of each tool result it received. For every session, the ledger's sums must equal the usage the runtime reports; a mismatch is a named failure, never a silent row. All 746 analysed sessions reconciled.

Tokens are also attributed to the activity that caused them. A call's output tokens are split among the tools it emits. A tool result is charged once when it is written to the context, then again, in proportion to its size, every time a later call re-reads the context. This second charge (persistence) usually dominates: a file read once at the start of a session is paid for on every subsequent call. Activities are reading (files, searches, Bash reads), writing (Edit, Write, Bash writes), running tests, running the server, version control, sub-agents, and model text without tools.

### 4.2 Cost measures

The **cost of a period** is the cost of every session it took to reach green: the delivery plus all repairs. The **cost of a trajectory** is the sum over P1 to P24.

- **Tokens (pre-registered primary measure).** The sum of all four token types. It weighs a cache read like an output token, although cache reads make up about 90% of tokens and are priced 100 times lower.
- **Price (secondary measure, used throughout this paper).** Every ledger call priced at the provider's list price, in US dollars per million tokens:

| Model | Input | Cache write (1 h) | Cache read | Output |
| --- | --- | --- | --- | --- |
| Sonnet 5.5 | 2.00 | 4.00 | 0.10 | 10.00 |
| Opus 5.5 | 4.00 | 8.00 | 0.20 | 20.00 |
| Haiku 5.5, prompt ≤ 100,000 tokens | 0.10 | 0.20 | 0.01 | 0.50 |
| Haiku 5.5, prompt > 100,000 tokens | 0.50 | 1.00 | 0.05 | 2.50 |

For Haiku, the prompt length of a call is its input plus cache-read plus cache-write tokens, and each call is priced on its own tier. A trajectory's price is therefore the sum over calls, never a rate applied to a total. For Sonnet, the computed price matched the runtime's own cost report to within $0.0001 on every session checked. The runtime only writes one-hour cache entries, which is the rate used.

### 4.3 Hypotheses

All effects are log-ratios paired by repetition: arms of repetition *k* share the gate's seeds, so the pair removes seed-to-seed variation.

| Effect | Definition | Status | Measure |
| --- | --- | --- | --- |
| E₁ (H1) | ln(cost M / cost T) | pre-registered, primary | tokens |
| E₂ (H2) | ln(cost H / cost M) | pre-registered, primary | tokens |
| E₃ (H3) | ln(price O / price T) | pre-registered with arm O | price |
| E₄ (H4) | ln(price A / price T) | pre-registered with arm A | price |
| E₅ | ln(price H / price T) | declared after 3 pairs: exploratory | price |
| C1 | completion rate of each Haiku arm | pre-registered with the Haiku arms | — |
| E₆, E₇, E₈ | ln(HK-T/T), ln(HK-H/HK-T), ln(HK-H/T) on complete pairs | pre-registered with the Haiku arms | price |

Each effect is tested with a two-sided one-sample t test on its paired values (H0: effect = 0), reported with a 95% confidence interval. H1 and H2 form one family under Holm correction at a global α of 0.05; the secondary price versions of E₁ and E₂ form a second Holm family; every other effect stands alone. A non-rejection means that no effect was detected at the sample size reached, not that there is none.

### 4.4 Sample size

Before the experiment, a variance pass ran 3 repetitions of T, M and H outside the analysis. The pre-registered rule took the smallest R giving 80% power to detect a ratio of 1.15 on E₁ and E₂ at α = 0.05, with a minimum of 10. The observed standard deviations (0.133 for E₁, 0.030 for E₂) gave R = 10. As Section 7 reports, the run stopped short of that target for every arm.

## 5. Results

### 5.1 Overview

Every Sonnet and Opus trajectory reached green at all 24 periods; no Haiku trajectory did. No condition was cheaper than the plain control T.

| Arm | Completed | Mean price per trajectory | Tokens per trajectory | Repair rounds per trajectory | Calls per period | Calls with prompt > 100k tokens | Median prompt per call |
| --- | --- | --- | --- | --- | --- | --- | --- |
| T | 8 / 8 | $9.83 | 16.9 M | 5.1 | 15.6 | 1.6% | 42k |
| A | 3 / 3 | $10.50 | 18.7 M | 7.0 | 16.8 | 2.2% | 42k |
| M | 4 / 4 | $12.13 | 23.5 M | 3.8 | 18.0 | 8.0% | 51k |
| H | 7 / 7 | $15.12 | 30.5 M | 4.6 | 21.2 | 11.4% | 55k |
| O | 2 / 2 | $30.63 | 34.1 M | 2.5 | 21.5 | 19.3% | 60k |
| HK-T | 0 / 3 | stopped (Section 5.6) | — | — | 38.1 | 68.0% | 121k |
| HK-H | 0 / 3 | stopped (Section 5.6) | — | — | 39.1 | 71.2% | 128k |

Repair rounds were rare for every arm: no period of any arm needed more than 2. Most periods were green on delivery, and repairs concentrate in the hardest tickets (P14, P20, P21, P23). No agent in any arm ever used the sub-agent tool.

### 5.2 Method and hook (Sonnet)

**H1 is rejected: the method costs more.** M used more tokens than T in all 4 pairs: E₁ = 0.377 (ratio ×1.46), 95% CI \[0.150, 0.604\], t = 5.28, df = 3, Holm-adjusted p = 0.027. In price the effect is smaller (×1.23, p = 0.041, Holm-adjusted p = 0.082), because much of M's extra volume is cheap cache reads.

**H2 is not rejected: the hook does not make the method cheaper.** H used more tokens than M in all 4 pairs: E₂ = 0.271 (×1.31), 95% CI \[−0.035, 0.578\], p = 0.067. The sign is the opposite of the hook's purpose. In price: ×1.23, p = 0.054.

**H costs 1.54 times T (E₅, exploratory).** Over the 7 complete pairs, E₅ = 0.432 (standard deviation 0.098, t = 11.6, df = 6). H was more expensive in every pair, by a factor of 1.34 to 1.71 (Figure 1). The running ratio stayed between 1.52 and 1.56 from the 5th pair on. The gap narrows late in the trajectory: H cost 1.66, 1.74 and 1.39 times T over periods 1–8, 9–16 and 17–24.

**Figure 1. H costs 1.54 times T, in all 7 pairs.** Price of a 24-ticket trajectory at list price; each pair shares the gate's seeds. T's 8th repetition has no H pair.

| Repetition | T | H | H / T |
| --- | --- | --- | --- |
| 1 | $8.68 | $14.20 | ×1.64 |
| 2 | $10.18 | $14.06 | ×1.38 |
| 3 | $10.48 | $15.37 | ×1.47 |
| 4 | $9.98 | $16.18 | ×1.62 |
| 5 | $8.42 | $14.43 | ×1.71 |
| 6 | $11.96 | $16.02 | ×1.34 |
| 7 | $9.33 | $15.56 | ×1.67 |

The hook did its narrow job: test runs fell from 3.8% of M's tokens to 0.3% of H's. But that saving was overwhelmed elsewhere. H's sessions were longer (21.2 calls per period against 18.0 for M) and its contexts larger (11.4% of calls above 100k tokens, against 8.0%). The method arms also did not need fewer repairs: 3.8 (M) and 4.6 (H) rounds per trajectory, against 5.1 for T, a difference of about one round over 24 periods.

### 5.3 Code map and stronger model

**A (code map), E₄ not significant.** A cost 1.08 times T (E₄ = 0.074, 95% CI \[−0.089, 0.237\], p = 0.19, 3 pairs). The map did not reduce reading: reading took 65.4% of A's tokens against 61.4% for T, and A needed the most repairs (7.0 per trajectory).

**O (Opus 5.5), E₃ not significant.** O cost 3.26 times T (E₃ = 1.18, p = 0.058, 2 pairs). It needed the fewest repairs (2.5 per trajectory), but each of its tokens costs twice as much and it used twice as many.

### 5.4 Where the tokens go

In every arm, most tokens pay for reading. The share of reading barely moves between conditions; the harness instructions add volume without changing its composition.

| Arm | Reading | Writing | Model text | Running tests | Running the server |
| --- | --- | --- | --- | --- | --- |
| T | 61.4% | 12.6% | 23.3% | 1.9% | 0.7% |
| M | 66.1% | 9.9% | 19.7% | 3.8% | 0.5% |
| H | 65.3% | 12.3% | 21.7% | 0.3% | 0.3% |
| A | 65.4% | 12.4% | 18.5% | 3.2% | 0.4% |
| HK-T | 61.0% | 26.7% | 7.7% | 3.9% | 0.6% |
| HK-H | 57.6% | 30.5% | 8.3% | 0.1% | 1.0% |

Running tests, the target of the hook, never exceeded 4% of any arm's tokens. Even a perfect hook could have saved at most that share, while the method instruction that came with it added 46% to the token count. Haiku stands apart: writing takes 27–31% of its tokens, more than twice the Sonnet arms, while model text falls to 8%.

### 5.5 Cost over the trajectory

The cost of a period grows with the size of the system. For T, the mean price per period rose from $0.16–0.26 over P1–P5 (8 to 21 rules in force) to $0.55–0.93 over P20–P24 (68 to 80 rules). Spikes coincide with the hardest tickets: invoices (P14, $0.67), tenant merge (P17, $0.65) and bulk import (P20, $0.93). H follows the same profile about 1.5 times higher (Figure 2).

**Figure 2. Mean price per ticket: H above T in 23 of 24 periods, Haiku above T from P2.** Mean price per period over the trajectories that completed that period (T: 8, H: 7; Haiku: 4 falling to 1 as trajectories stop). Periods at which a Haiku trajectory was stopped are not included, so the Haiku columns understate its cost. The cap only applies when the gate is still red.

| Period | T | H | HK-T | HK-H | Haiku cap |
| --- | --- | --- | --- | --- | --- |
| P1 | $0.22 | $0.45 | $0.06 | $0.25 | $0.33 |
| P2 | $0.17 | $0.31 | $0.18 | $0.40 | $0.26 |
| P3 | $0.16 | $0.29 | $0.22 | $0.37 | $0.24 |
| P4 | $0.25 | $0.43 | $0.43 | $0.72 | $0.37 |
| P5 | $0.26 | $0.44 | $0.58 | — | $0.38 |
| P6 | $0.28 | $0.35 | $0.51 | — | $0.42 |
| P7 | $0.28 | $0.45 | $0.54 | — | $0.43 |
| P8 | $0.35 | $0.54 | $0.54 | — | $0.53 |
| P9 | $0.32 | $0.53 | $0.99 | — | $0.47 |
| P10 | $0.29 | $0.52 | $0.61 | — | $0.43 |
| P11 | $0.29 | $0.65 | $0.55 | — | $0.43 |
| P12 | $0.16 | $0.30 | $0.32 | — | $0.24 |
| P13 | $0.30 | $0.63 | $0.58 | — | $0.45 |
| P14 | $0.67 | $0.99 | — | — | $1.00 |
| P15 | $0.43 | $0.58 | — | — | $0.65 |
| P16 | $0.34 | $0.58 | — | — | $0.50 |
| P17 | $0.65 | $0.81 | — | — | $0.98 |
| P18 | $0.49 | $0.88 | — | — | $0.73 |
| P19 | $0.44 | $0.42 | — | — | $0.66 |
| P20 | $0.93 | $1.43 | — | — | $1.40 |
| P21 | $0.70 | $0.91 | — | — | $1.05 |
| P22 | $0.63 | $0.89 | — | — | $0.95 |
| P23 | $0.69 | $1.05 | — | — | $1.03 |
| P24 | $0.55 | $0.70 | — | — | $0.82 |

### 5.6 Haiku: no trajectory completed

**C1: the completion rate is 0 of 3 for HK-T and 0 of 3 for HK-H.** All six stops came from the cost cap. In every case the gate was red after the delivery session and the delivery alone had already exceeded the period's cap, so no repair was attempted in the stopped period. Earlier periods needed 3 repairs in total across the six trajectories, and the repair cap was never reached.

| Trajectory | Stopped at | Cost of that period / cap | Price up to the stop | T's mean price over the same periods | Ratio |
| --- | --- | --- | --- | --- | --- |
| HK-T rep1 | P14 | $1.15 / $1.00 | $6.73 | $3.99 | ×1.7 |
| HK-T rep2 | P10 | $0.63 / $0.43 | $5.09 | $2.57 | ×2.0 |
| HK-T rep3 | P5 | $0.40 / $0.38 | $1.27 | $1.05 | ×1.2 |
| HK-H rep1 | P5 | $0.55 / $0.38 | $2.45 | $1.05 | ×2.3 |
| HK-H rep2 | P5 | $0.58 / $0.38 | $2.47 | $1.05 | ×2.4 |
| HK-H rep3 | P5 | $0.45 / $0.38 | $1.90 | $1.05 | ×1.8 |

A fourth HK-T trajectory was interrupted at P8 when the experiment was stopped. It had cost $2.85 over P1–P7, against $1.61 for T, and is excluded from C1. Because no Haiku trajectory is complete, E₆, E₇ and E₈ cannot be computed. Up to their stopping points, the Haiku trajectories had already cost 1.2 to 2.4 times what T cost over the same periods.

The mechanism is volume. At P1, Haiku was cheaper than T ($0.06 against $0.22 per period). From P2 on it was not: it used 5 to 34 times T's tokens per period (median about 13 times), made 38–39 model calls per period against 16 for T, and ran with a median prompt of 121–128k tokens. About 70% of its calls therefore crossed the 100,000-token threshold and were billed at the long-context rate, five times the base rate. Its effective price per million tokens was $0.09 (HK-T), against $0.58 for T: 6.3 times cheaper, where equal volumes would have made it 15 times cheaper. That discount did not offset volumes an order of magnitude larger. The method and hook made Haiku worse, not better: all three HK-H trajectories stopped at P5, while HK-T reached P5, P10 and P14.

## 6. Discussion

### 6.1 Why the harness does not pay off

A harness can only save money by reducing work the agent would otherwise do. Under a blocking gate, the work that remains is small: the control T already reached green on delivery in most periods and needed about 5 repair rounds per 24-ticket trajectory. The method could, at best, have removed a few of those rounds. It removed about one, and it added a test suite that the agent writes, reads back, re-reads in later calls and maintains across 24 tickets. Since reading dominates every arm's cost (Section 5.4), each file a method asks the agent to create is paid for many times over.

The hook illustrates the same arithmetic. It targets test output, which was under 4% of tokens. Removing that share cannot compensate for an instruction that adds tens of percent elsewhere. A cost intervention is only worth testing against the largest cost component, here re-reading code, and none of the variants we tried reduced it; the code map, which was designed for it, slightly increased it.

This does not show that test-first development is useless for agents. It shows that its main benefit, catching defects, is redundant when an external gate catches them anyway, and that its cost remains.

### 6.2 Why the cheap model fails

Price per token is a poor predictor of price per task. Haiku 5.5 is listed at a twentieth of Sonnet's base rates, and on T's own token volumes it would have cost 15 times less ($5.15 instead of $78.00 for T's 8 trajectories). In practice it made about 2.4 times as many calls per period, carried contexts about three times larger, and pushed most calls into the long-context tier. Its larger share of writing suggests that it rewrites whole files where Sonnet edits them, which inflates both the output and the context that every later call re-reads. The result is a model that costs more than Sonnet per ticket before the first repair.

The method and hook hurt Haiku more than Sonnet. HK-H stopped at P5 in all three repetitions, earlier than any HK-T trajectory. Asking a weaker model to also write and maintain acceptance tests multiplies the volume problem rather than compensating for weaker reasoning.

### 6.3 Practical implications

- With a reliable correctness gate, measure a harness by what it costs to reach the gate, and expect process instructions to add cost.
- Optimise the dominant cost component. Here that is re-reading the code base, not test output.
- Compare models on cost per completed task, not cost per token. Context growth and long-context pricing tiers can reverse a 15-fold list-price advantage.
- A stronger model needs fewer repairs, but in this setting not few enough to offset a doubled rate and a doubled volume.

## 7. Threats to validity

### 7.1 Deviations from the plan

The pre-registered design aimed at 10 paired repetitions of T, M and H. The run ended well short of that, through decisions taken by the study owner after seeing interim data. Every deviation below was recorded when it happened; none removed data already collected.

| Deviation | Consequence for the analysis |
| --- | --- |
| After the first 4 repetitions of T, the run order changed from arm by arm to repetition by repetition. | In repetitions 1 to 4, T ran days before M and H. |
| The runtime was updated (2.1.328 to 2.1.329) during T's first two repetitions, then pinned. | Pairs 1 and 2 mix two runtime versions. |
| Price was added as a secondary measure during the run. | H1 and H2 remain judged on tokens. |
| Arm O was added, then dropped after 2 trajectories. | E₃ is descriptive only. |
| Arm A was added, then postponed after 3 trajectories; M was postponed after 4. | H1 and H2 rest on 4 pairs, H4 on 3. |
| The H-versus-T comparison (E₅) was declared after seeing 3 pairs. | E₅ is exploratory. |
| T and H were stopped after T's 8th repetition. | E₅ rests on 7 pairs; T rep8 is unpaired. |
| The Haiku arms were stopped during HK-T rep4, before the planned 5 repetitions each. | C1 rests on 3 trajectories per arm; HK-T rep4 is excluded. |

### 7.2 Incidents

- **Restarts.** The host container restarted 14 times during the experiment. Each time, the run resumed from the last persisted session, replaying the interrupted one. In two Haiku sessions, the tokens of an interrupted or failed session are missing from the ledger, which slightly underestimates two Haiku prices; the direction of this error favours Haiku.
- **A candidate killed the orchestrator.** During a repair, an agent ran a command that killed every `node` process on the machine, the orchestrator included. The interrupted turn was replayed, and the orchestrator was relaunched under another process name.
- **Ledger defect.** For part of the run, tool-result sizes were misread, which skewed the per-activity breakdown but not the session totals. The ledger was rebuilt from the raw recordings, and all sessions reconcile.
- **Isolation.** A variance pass revealed that agents wrote to the shared `/tmp` by literal path. That pass was excluded, and every session of the experiment ran with a private `/tmp`.

### 7.3 Scope

- One scenario, one domain and one language stack. The results hold for this setup; the size of the harness penalty may differ on other code bases.
- One model per arm, at one effort level, and one version of each instruction.
- The gate fixes final quality, so this study cannot measure defects that a harness would catch and a gate would miss. With a weaker gate, or none, the balance could differ.
- The Haiku cap is relative to T, period by period. A whole-trajectory budget might have let Haiku recover after an expensive period, although its cost was above T's in every period from P2 on.
- With 2 to 8 trajectories per arm, only large effects can be detected; the non-significant results for A and O are not evidence of no effect.

## 8. Conclusion and future work

When correctness is enforced by an external gate, a method harness is not a saving but a surcharge. A test-first + SOLID instruction increased token use by 46% (the one confirmatory result of the study). Running tests outside the agent's context did not recover that cost, and the full harness cost 54% more than a plain instruction in every one of 7 paired repetitions, with about the same number of repair rounds. A code map did not reduce reading. A stronger model cost three times as much; a much cheaper model could not finish within 1.5 times the control's budget, because its context volume outgrew its price advantage.

Three directions follow:

1. **Remove or sample the gate.** The only way to credit a harness with the defects it prevents is to stop catching them externally. A design that plays the gate on a sample of periods, or only at the end, would measure the quality a harness buys alongside its cost.
2. **Complete the postponed arms.** M and A were postponed, not abandoned; more pairs would tighten E₁, E₂ and E₄.
3. **Bound the context.** A cheap model with enforced short sessions or context compaction might stay below the long-context tier, which is where its price advantage was lost.

## Appendix A. Per-trajectory data

Price at list price (Section 4.2), tokens of all four types, and repair rounds summed over the periods played. Trajectories of the same repetition share the gate's seeds.

| Arm | Repetition | Outcome | Price | Tokens | Repair rounds |
| --- | --- | --- | --- | --- | --- |
| T | 1 | completed | $8.68 | 13.8 M | 4 |
| T | 2 | completed | $10.18 | 17.2 M | 7 |
| T | 3 | completed | $10.48 | 15.8 M | 7 |
| T | 4 | completed | $9.98 | 17.5 M | 6 |
| T | 5 | completed | $8.42 | 12.0 M | 5 |
| T | 6 | completed | $11.96 | 25.7 M | 4 |
| T | 7 | completed | $9.33 | 14.0 M | 5 |
| T | 8 | completed (unpaired) | $9.61 | 19.4 M | 3 |
| M | 1 | completed | $12.13 | 24.0 M | 5 |
| M | 2 | completed | $13.49 | 26.4 M | 4 |
| M | 3 | completed | $11.14 | 19.9 M | 3 |
| M | 4 | completed | $11.78 | 23.6 M | 3 |
| H | 1 | completed | $14.20 | 30.1 M | 4 |
| H | 2 | completed | $14.06 | 26.9 M | 5 |
| H | 3 | completed | $15.37 | 31.4 M | 4 |
| H | 4 | completed | $16.18 | 34.5 M | 3 |
| H | 5 | completed | $14.43 | 29.8 M | 4 |
| H | 6 | completed | $16.02 | 31.6 M | 6 |
| H | 7 | completed | $15.56 | 29.2 M | 6 |
| A | 1 | completed | $10.02 | 17.3 M | 6 |
| A | 2 | completed | $10.87 | 19.5 M | 7 |
| A | 3 | completed | $10.62 | 19.2 M | 8 |
| O | 1 | completed | $31.50 | 36.1 M | 2 |
| O | 2 | completed | $29.77 | 32.1 M | 3 |
| HK-T | 1 | stopped at P14 (cost) | $6.73 | — | 1 |
| HK-T | 2 | stopped at P10 (cost) | $5.09 | — | 2 |
| HK-T | 3 | stopped at P5 (cost) | $1.27 | — | 0 |
| HK-T | 4 | interrupted at P8 (excluded) | $2.85 | — | 2 |
| HK-H | 1 | stopped at P5 (cost) | $2.45 | — | 0 |
| HK-H | 2 | stopped at P5 (cost) | $2.47 | — | 0 |
| HK-H | 3 | stopped at P5 (cost) | $1.90 | — | 0 |

Total measured spend: $345 at list price over the 31 trajectories, excluding the preliminary short and variance passes.

## Appendix B. Haiku guardrail caps

Cap per period, in US dollars: 1.5 times T's mean price for that period over T's 8 completed trajectories. The caps were fixed, and their file fingerprinted, before the first Haiku session.

| Period | Cap | Period | Cap | Period | Cap |
| --- | --- | --- | --- | --- | --- |
| P1 | 0.33 | P9 | 0.47 | P17 | 0.98 |
| P2 | 0.26 | P10 | 0.43 | P18 | 0.73 |
| P3 | 0.24 | P11 | 0.43 | P19 | 0.66 |
| P4 | 0.37 | P12 | 0.24 | P20 | 1.40 |
| P5 | 0.38 | P13 | 0.45 | P21 | 1.05 |
| P6 | 0.42 | P14 | 1.00 | P22 | 0.95 |
| P7 | 0.43 | P15 | 0.65 | P23 | 1.03 |
| P8 | 0.53 | P16 | 0.50 | P24 | 0.82 |

## Appendix C. Statistical results

| Effect | n pairs | Mean | Ratio | 95% CI of the mean | p | Holm p | Decision |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E₁ = ln(M/T), tokens | 4 | 0.377 | 1.46 | \[0.150, 0.604\] | 0.013 | 0.027 | rejected |
| E₂ = ln(H/M), tokens | 4 | 0.271 | 1.31 | \[−0.035, 0.578\] | 0.067 | 0.067 | not rejected |
| ln(M/T), price | 4 | 0.211 | 1.23 | \[0.016, 0.405\] | 0.041 | 0.082 | not rejected |
| ln(H/M), price | 4 | 0.210 | 1.23 | \[−0.006, 0.426\] | 0.054 | 0.082 | not rejected |
| E₃ = ln(O/T), price | 2 | 1.181 | 3.26 | \[−0.191, 2.553\] | 0.058 | — | not rejected |
| E₄ = ln(A/T), price | 3 | 0.074 | 1.08 | \[−0.089, 0.237\] | 0.19 | — | not rejected |
| E₅ = ln(H/T), price, exploratory | 7 | 0.432 | 1.54 | — | t = 11.6 | — | indicative |
| E₆, E₇, E₈ (Haiku) | 0 | — | — | — | — | — | not computable |
