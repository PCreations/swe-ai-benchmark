# swe-ai-benchmark

Controlled experiments on one question: when a coding agent writes the code, does a development method (acceptance tests first, ATDD, SOLID, clean structure, reviews) make the software better or cheaper than an agent that is simply handed the ticket?

Every study follows the same design. Two or more arms run the same model, the same tickets and the same tools, with one difference: the method. Cost is measured in tokens or dollars. Quality is judged by checks the agent never sees: hidden tests, a reference model, or acceptance scenarios.

`main` holds only this index. Each study lives on its own branch, listed below.

## The studies cited in the talk

The talk *Review the Intention, Then the Proof, Not the Code: (A)TDD in the Age of AI* cites ten studies, numbered 0 to 9, and one long run still in progress. Each study was built to answer the objection to the one before. "Method cost" is the method arm's cost relative to the plain agent.

| # | Study | What got harder | Method cost | Branch | Report |
|---|---|---|---|---|---|
| 0 | Public benchmark | SlopCodeBench, 35 problems, up to 8 checkpoints, ATDD enforced by the harness | ×1.7–4.1 | [`claude/affectionate-hamilton-8dnsmr`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/affectionate-hamilton-8dnsmr) | [main study](https://github.com/PCreations/swe-ai-benchmark/blob/claude/affectionate-hamilton-8dnsmr/docs/main-study-analysis.md), [QA study](https://github.com/PCreations/swe-ai-benchmark/blob/claude/affectionate-hamilton-8dnsmr/docs/qa-study-analysis.md), [QA agent](https://github.com/PCreations/swe-ai-benchmark/blob/claude/affectionate-hamilton-8dnsmr/docs/qa-agent-analysis.md), [long pilot](https://github.com/PCreations/swe-ai-benchmark/blob/claude/affectionate-hamilton-8dnsmr/docs/long-pilot-analysis.md) |
| 1 | From scratch | empty repository, 24 chained tickets, no gate | ×2.0 | [`claude/gallant-fermi-51jlsx`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/gallant-fermi-51jlsx) | [F-PLATFORM results](https://github.com/PCreations/swe-ai-benchmark/blob/claude/gallant-fermi-51jlsx/docs/pilot/experience-f-platform-resultats.md) (French) |
| 2 | Inherited base | 40,000-line base prepared twice, clean vs messy | ×1.3 | [`claude/gallant-fermi-51jlsx`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/gallant-fermi-51jlsx) | [F-PLATFORM-XL results](https://github.com/PCreations/swe-ai-benchmark/blob/claude/gallant-fermi-51jlsx/docs/pilot/experience-f-platform-xl-resultats.md) (French) |
| 3 | + a gate | study 1 with a blocking QA gate, fixed until green | ×1.7 | [`claude/gallant-fermi-51jlsx`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/gallant-fermi-51jlsx) | [F-PLATFORM-QA results](https://github.com/PCreations/swe-ai-benchmark/blob/claude/gallant-fermi-51jlsx/docs/pilot/experience-f-platform-qa-resultats.md) (French) |
| 4 | Base + gate | the gate on the large base | ×1.4 | [`claude/gallant-fermi-51jlsx`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/gallant-fermi-51jlsx) | [F-PLATFORM-XL-QA results](https://github.com/PCreations/swe-ai-benchmark/blob/claude/gallant-fermi-51jlsx/docs/pilot/experience-f-platform-xl-qa-resultats.md), [summary](https://github.com/PCreations/swe-ai-benchmark/blob/claude/gallant-fermi-51jlsx/docs/pilot/experience-f-platform-xl-qa-synthese.md) (French) |
| 5 | Real service | REST + PostgreSQL + Kafka, black-box gate, 7 arms including a code map, a larger and a smaller model | ×1.5 | [`claude/gallant-fermi-51jlsx`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/gallant-fermi-51jlsx) | [F-PLATFORM-NET paper](https://github.com/PCreations/swe-ai-benchmark/blob/claude/gallant-fermi-51jlsx/docs/pilot/f-platform-net-paper.md), [final report](https://github.com/PCreations/swe-ai-benchmark/blob/claude/gallant-fermi-51jlsx/docs/pilot/f-platform-net-final-report.md) |
| 6 | UI, moving specs | web UI, withdrawals and redesigns, a product-owner agent, partial feedback, incidents | ×2.3 | [`claude/loving-goldberg-9xuy7p`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/loving-goldberg-9xuy7p) | [protocol](https://github.com/PCreations/swe-ai-benchmark/blob/claude/loving-goldberg-9xuy7p/PROTOCOL.md), [design](https://github.com/PCreations/swe-ai-benchmark/blob/claude/loving-goldberg-9xuy7p/docs/no-net/design.md); results summarised in [INDICO_PLAN.md §1](https://github.com/PCreations/swe-ai-benchmark/blob/claude/loving-goldberg-9xuy7p/packages/no-net/INDICO_PLAN.md) |
| 7 | Someone else's code | Indico, 213,000 lines of open source, small real tickets | ×3.9 | [`indico-bench`](https://github.com/PCreations/swe-ai-benchmark/tree/indico-bench) | [phase 4 report](https://github.com/PCreations/swe-ai-benchmark/blob/indico-bench/packages/indico-bench/records/phase4/RAPPORT.md) (French) |
| 8 | Chained feature | 7 chained steps on Indico, a QA agent testing in a browser | ×1.5 | [`indico-bench`](https://github.com/PCreations/swe-ai-benchmark/tree/indico-bench) | [Track S results](https://github.com/PCreations/swe-ai-benchmark/blob/indico-bench/packages/indico-bench/records/v2/TRACK_S_RESULTS.md) |
| 9 | Our own product | a 1.4M-line product, its real history, the team's own acceptance tests | ×2.0 | — | not published in this repository |
| — | The long run | one product built from an empty starter, 140 chained tickets, hidden acceptance suite after every ticket, QA every 10 tickets | ×5.8 so far | [`indico-bench`](https://github.com/PCreations/swe-ai-benchmark/tree/indico-bench) | [`packages/trial-bench`](https://github.com/PCreations/swe-ai-benchmark/tree/indico-bench/packages/trial-bench), per-ticket results in [`results/`](https://github.com/PCreations/swe-ai-benchmark/tree/indico-bench/packages/trial-bench/results) |

## The branches

| Branch | What it holds |
|---|---|
| [`claude/affectionate-hamilton-8dnsmr`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/affectionate-hamilton-8dnsmr) | `scb-atdd`, a Python extension of [SlopCodeBench](https://github.com/SprocketLab/slop-code-bench): a baseline agent against harness-enforced ATDD on the official problems, with pilots, a main study, QA studies, a cost-per-feature analysis and a long-horizon pilot. Its [README](https://github.com/PCreations/swe-ai-benchmark/blob/claude/affectionate-hamilton-8dnsmr/README.md) documents setup and commands. |
| [`claude/gallant-fermi-51jlsx`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/gallant-fermi-51jlsx) | The TypeScript benchmark platform and the F-PLATFORM series (studies 1 to 5): a booking-platform scenario, a black-box gate replaying its clauses, pre-registered analyses. Specification in `docs/cahier.md` and decisions in `docs/adr/` (French). |
| [`claude/loving-goldberg-9xuy7p`](https://github.com/PCreations/swe-ai-benchmark/tree/claude/loving-goldberg-9xuy7p) | The platform plus the No-net pilot (study 6): the same scenario in English, a web UI judged by a Playwright oracle, moving requirements and incidents. Raw results are not committed. |
| [`indico-bench`](https://github.com/PCreations/swe-ai-benchmark/tree/indico-bench) | The above plus the benches on real or realistic products: Indico (studies 7 and 8) and the long run (`trial-bench`). |

## The long run, in progress

`trial-bench` builds a clinical-study patient follow-up platform from an empty NestJS + React starter, over 140 anonymised tickets, 8 of them change requests from a real product history. Two chains run the same backlog:

- **N**: the agent alone, given the ticket.
- **M**: the agent with ATDD skills, two blind reviewers and a review-fix session.

After every ticket, a hidden Playwright acceptance suite judges the whole product without telling the agent. Every tenth ticket, the failures go back to the agent as a QA report, fixed until green.

The per-ticket results are in [`packages/trial-bench/results/`](https://github.com/PCreations/swe-ai-benchmark/tree/indico-bench/packages/trial-bench/results), one JSON file per judged ticket. On tickets T001 to T082, both chains:

| | N, without the method | M, with the method |
|---|---|---|
| Agent cost | $29.76 | $171.43 |
| Open defects, summed after each ticket | 367 | 83 |
| Tickets with no open defect | 31 | 43 |
| Fix rounds to get QA green, T010 to T080 | 13 | 13 |

An open defect is counted once per ticket it stays open, so the second row counts defect-tickets, not distinct defects. Both chains end every QA round green. These are interim figures from one run per chain, and they include faults of the judge that were found and fixed during the run; the incidents are listed in `packages/trial-bench/tbench/page.py`.
