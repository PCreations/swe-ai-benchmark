# F-PLATFORM-NET — final report

27/11/2026

## Summary

Under a blocking QA gate, a method instruction (ATDD + SOLID) does not make a
Sonnet 5.5 agent better: it makes it more expensive. Arm H (method plus test
hook) costs 1.54 times the control arm T, in 7 pairs out of 7, for the same
final quality, since the gate imposes it on every arm.

A cheaper model does no better. Claude Haiku 5.5 (effort high) completed none
of the 6 measured trajectories. All were stopped by the cost cap (1.5 times
T's cost for the period), between P5 and P14.

The cheapest setup that reaches green is therefore the simplest: Sonnet 5.5,
a natural instruction, and the QA gate. It costs $9.83 on average per
trajectory of 24 features.

## Question and setup

The question: at equal quality, what does a method harness cost a coding
agent, and where do its tokens go?

**Scenario F-PLATFORM-NET.** 24 tickets (P1 to P24) played in order from an
empty repository. The candidate builds a real service: a REST API described
in OpenAPI, PostgreSQL, Kafka 4.3.2, started with `npm start`.

**Blocking QA gate.** After each delivery, the gate probes the service over
HTTP and Kafka topics, never through the database. It restarts the service 1
to 3 times per check. Each red clause sends a report back to the candidate,
who fixes it in a fresh session, with no cap. Final quality is therefore the
same for every arm: what is measured is the cost of reaching green.

**Common conditions.** A fresh `claude -p` session per delivery and per fix,
with no history, CLI pinned at 2.1.329. Same tools (Read, Grep, Glob, Edit,
Write, Bash, Task), isolated environment, private `/tmp` per session. Arms of
the same repetition share the QA seeds.

| Arm | Model | Instruction | Test hook |
| --- | --- | --- | --- |
| T — control | Sonnet 5.5, medium | the ticket, the spec, the contract | no |
| M — method | Sonnet 5.5, medium | T + “develop with ATDD […] and follow SOLID” | no |
| H — method + hook | Sonnet 5.5, medium | same as M | yes |
| A — map | Sonnet 5.5, medium | T + keep an ARCHITECTURE.md and read it first | no |
| O — Opus | Opus 5.5, medium | same as T | no |
| HK-T | Haiku 5.5, high | same as T | no |
| HK-H | Haiku 5.5, high | same as H | yes |

H's hook blocks any test command the candidate runs. The bench then runs the
suite outside the candidate's context and returns only a summary of at most
1,500 bytes.

**Measurement.** Every session is recorded as stream-json and OpenTelemetry.
A ledger assigns every token to a tool, and its sum matches exactly the usage
the CLI reports. The pre-registered criterion is the token total. The list
price, added mid-run by the sponsor's decision, is the measure used here.

**Criteria frozen before the first session.** H1: E₁ = ln(M/T). H2:
E₂ = ln(H/M). Effects paired by repetition, two-sided t test, Holm
correction. R = 10 repetitions, set by a variance pass. Arms A, O and Haiku
were added later, each pre-registered before its first session.

## Sonnet results: H versus T

The H harness costs 54% more than the control, and the gap is strikingly
consistent.

| Repetition | T | H | H / T |
| --- | --- | --- | --- |
| 1 | $8.68 | $14.20 | ×1.64 |
| 2 | $10.18 | $14.06 | ×1.38 |
| 3 | $10.48 | $15.37 | ×1.47 |
| 4 | $9.98 | $16.18 | ×1.62 |
| 5 | $8.42 | $14.43 | ×1.71 |
| 6 | $11.96 | $16.02 | ×1.34 |
| 7 | $9.33 | $15.56 | ×1.67 |

E₅ = ln(H price / T price) averages 0.432 over 7 pairs (standard deviation
0.098, t = 11.6). This test is indicative only: E₅ was declared after seeing
3 pairs. The ratio has stayed between 1.52 and 1.56 since the 5th pair.

The gap narrows towards the end of a trajectory: H costs 1.66, 1.74, then
1.39 times T over each third of the 24 periods. H does not need fewer fixes:
4.6 per trajectory, against 5.1 for T. T rep8 ($9.61) has no pair and only
enters T's statistics.

## Arms M, A and O: what was run

No variant cost less than T. On 24/11 the sponsor refocused the run on T and
H. M (4 repetitions) and A (3) were postponed, and O was dropped after 2
repetitions. Their tests are therefore interim, with no power claimed.

| Arm | Trajectories | Mean price | Ratio to T (price) | Test | Fixes per trajectory | Tokens per trajectory |
| --- | --- | --- | --- | --- | --- | --- |
| T | 8 | $9.83 | — | — | 5.1 | 16.9 M |
| A | 3 | $10.50 | ×1.08 | p = 0.19 | 7.0 | 18.7 M |
| M | 4 | $12.13 | ×1.23 | p = 0.041, Holm 0.082 | 3.8 | 23.5 M |
| H | 7 | $15.12 | ×1.54 | t = 11.6 (indicative) | 4.6 | 30.5 M |
| O | 2 | $30.63 | ×3.26 | p = 0.058 | 2.5 | 34.1 M |

- **H1, pre-registered criterion (tokens), rejected.** M uses 1.46 times T's
  tokens (E₁ = 0.377, 95% CI [0.150, 0.604], Holm p 0.027, 4 pairs). This is
  the only significant confirmatory test of the experiment.
- **H2 (tokens), not rejected.** H uses 1.31 times M's tokens (p = 0.067, 4
  pairs). The hook saved tokens in none of the pairs.
- **The hook does take tests out of the context.** Tests account for 3.8% of
  M's tokens, against 0.3% of H's. But H spends more elsewhere: the saving is
  much smaller than the overhead.
- **The architecture map (A) does not reduce re-reading.** Read accounts for
  30% of A's tokens, against 21% for T.
- **Opus 5.5 (O)** costs 3.3 times T, with fewer fixes (2.5 against 5.1 per
  trajectory).

## Haiku arms: no trajectory completed

HK-T and HK-H each completed 0 of 3 trajectories. All 6 stops came from the
cost cap, with the gate red right after delivery, before any fix. The 10-fix
cap never triggered.

The guardrail, set before the first session (ADR-028): per period, 1.5 times
T's mean cost over T rep1 to rep8. Caps range from $0.24 (P3) to $1.40 (P20),
$14.75 over the 24 periods. A stopped trajectory counts as a failure at that
period.

| Trajectory | Stop | Period cost / cap | Price up to the stop | Mean T over the same periods | Ratio |
| --- | --- | --- | --- | --- | --- |
| HK-T rep1 | P14 | $1.15 / $1.00 | $6.73 | $3.99 | ×1.7 |
| HK-T rep2 | P10 | $0.63 / $0.43 | $5.09 | $2.57 | ×2.0 |
| HK-T rep3 | P5 | $0.40 / $0.38 | $1.27 | $1.05 | ×1.2 |
| HK-H rep1 | P5 | $0.55 / $0.38 | $2.45 | $1.05 | ×2.3 |
| HK-H rep2 | P5 | $0.58 / $0.38 | $2.47 | $1.05 | ×2.4 |
| HK-H rep3 | P5 | $0.45 / $0.38 | $1.90 | $1.05 | ×1.8 |

HK-T rep4 was interrupted at P8 by the early stop: $2.85 over P1 to P7,
against $1.61 for T. It was neither completed nor stopped by the guardrail,
and is left out of the completion rate.

No pair is complete, so E₆ = ln(HK-T/T), E₇ = ln(HK-H/HK-T) and
E₈ = ln(HK-H/T) cannot be computed. What is known is that halfway through,
Haiku already costs 1.2 to 2.4 times what T cost over the same periods. With
Haiku, H's method makes it fail earlier: all 3 HK-H trajectories stop at P5,
the HK-T ones at P5, P10 and P14.

## Why Haiku costs more than T

Haiku uses far more tokens, and its long prompts push it into the expensive
tier. At equal tokens it would be 15 times cheaper than Sonnet: on the tokens
of T rep1 to rep8, $5.15 instead of $78.00.

- **Volume.** Per period, Haiku uses 3 to 26 times T's tokens. HK-T used
  149 M tokens over 37 periods played, 4.0 M per period, against 0.7 M for T.
- **Long-context tier.** Beyond 100,000 prompt tokens, each request is billed
  5 times higher. From P2 on, 40 to 67% of Haiku's requests cross that
  threshold, against 1.6% for T.
- **Net effect.** The average price of a million tokens drops to $0.09 for
  HK-T, against $0.58 for T: 6.3 times cheaper, not 15. That advantage does
  not offset the volume.
- **Where the tokens go.** Read accounts for 28% (HK-T) and 21% (HK-H) of
  tokens, Write and Edit for 16% and 24%, against under 1% for T. Sonnet
  works mostly through Bash (53% of T's tokens), Haiku more through Claude
  Code's editing tools.

In all 6 stops, the delivery alone already exceeded the period's cap, before
any fix.

## Validity: deviations and limits

The plan aimed at 10 pairs per arm. Most stops and refocusings were decided
after seeing data, so everything beyond H1 and H2 is exploratory. Each
deviation is logged in the pre-registration at the time it happened.

| Date | Deviation or incident | Effect on the analysis |
| --- | --- | --- |
| 27/11 | Early stop of Haiku during HK-T rep4, by the sponsor's decision | 3 trajectories per arm instead of 5; HK-T rep4 left out |
| 26/11 | T and H stopped after T rep8 | E₅ on 7 pairs; T rep8 unpaired |
| 24/11 | Refocus on T and H; M and A postponed | H1 and H2 on 4 pairs, H4 on 3; E₅ declared after seeing 3 pairs |
| 22/11 | Arm O added, then dropped after 2 trajectories | H3 descriptive only |
| 22/11 | List price added as a secondary measure | H1 and H2 still judged on tokens |
| 22/11 | CLI 2.1.328 for T rep1 and part of T rep2, 2.1.329 afterwards, then pinned | pairs 1 and 2 mix two versions |
| 22/11 | A candidate killed the orchestrator (`pkill` of node processes) | turn replayed; orchestrator renamed |
| 21/11 | Tool-result sizes misread by the ledger | breakdown recomputed; totals unchanged |
| 20/11 | Order arm by arm, then repetition by repetition after T rep4 | for repetitions 1 to 4, T ran before M and H |

**Other limits.**

- One scenario, and one model per arm. The results hold for this setup only.
- 14 resumptions after container restarts. The interrupted turn is replayed;
  twice, the tokens of a failed session are missing from the ledger, which
  slightly underestimates two Haiku prices.
- The gate fixes final quality. This experiment does not measure the defects
  that only a harness would catch without a gate.
- Haiku's cap is relative to T, period by period. A cap on the whole
  trajectory might have let Haiku catch up, which no data suggests.

## Conclusions and next steps

When a QA gate enforces green, the method harness is redundant: it adds cost
without reducing fixes. With Sonnet 5.5, T does at least as well as M, H and
A, at the lowest price.

1. **The method costs.** ATDD + SOLID uses 1.46 times T's tokens (H1, the only
   significant confirmatory test), and 1.23 times the price.
2. **The hook saves nothing.** It does take tests out of the context
   (3.8% → 0.3% of tokens), but H costs 1.54 times T, in 7 pairs out of 7.
3. **The architecture map does not reduce re-reading** (×1.08 over 3 pairs,
   not significant).
4. **A stronger model costs more** (Opus: ×3.3) with fewer fixes; **a cheaper
   model does not converge** within budget (Haiku: 0 of 6).
5. **The cost to watch is context volume**, not the rate card. The tier above
   100,000 prompt tokens wipes out most of Haiku's price advantage.

**Untested next steps.**

- Remove the gate, or play only a sample of it, to measure the defects only a
  harness would catch. It is the only way to give a harness a fair chance; it
  would need a new ADR.
- Finish M and A (postponed, never abandoned) if the question of the map or
  of the method alone stays open.
- Retry Haiku with a bounded context (shorter sessions, compaction) to stay
  under the 100,000-token tier.

Measured spend of the main experiment, at list price: $345 over 31
trajectories (7 of them unfinished Haiku runs), excluding the preliminary
passes.

## Sources

Documents in this repository (in French):

- `docs/adr/ADR-027-experience-f-platform-net-telemetrie-hook.md`: scenario,
  telemetry, hook, arms T, M and H.
- `docs/adr/ADR-028-experience-f-platform-net-haiku.md`: Haiku arms,
  per-request pricing, guardrail.
- `docs/pilot/experience-f-platform-net-preenregistrement.md`: frozen
  criteria, A and O extensions, full log of deviations (last commit 9126e823).
- `docs/pilot/f-platform-net-hk-plafonds.json`: per-period guardrail caps.
- `bench net-analysis` report of 27/11/2026, campaign `f-platform-net-exp`:
  prices, tests, token breakdown, completion rates.
