# "No-net" protocol — v0.4 (draft, not frozen)

Status: draft of 27 November 2026. Nothing is frozen until a preregistration
file carries this document's fingerprint. Deadlines: first trends on
2 December, study complete by 16 December.

## 1. What the earlier experiments established

| Experiment | Result |
|---|---|
| SlopCodeBench, enforced ATDD | Correctness unchanged, cost × 1.7 to 4.1 |
| F-PLATFORM, no gate | Method × 2, correctness unchanged |
| F-PLATFORM-QA and NET, blocking gate | Method × 1.46 in tokens, same number of repairs |
| F-PLATFORM-XL, 40,000-line base | "Dirty" base 26 to 30% cheaper than the "clean" base, with or without a gate |

The idea that a clean base is cheaper to extend has been tested and refuted in
that setting. This protocol does not replay it.

## 2. What those six experiments have in common

1. **A complete, consolidated specification rewritten every period.** The agent
   never has to recover from the code or the tests what the software is meant
   to do.
2. **Feedback that is perfect or absent.** Either a gate that replays every
   rule and hands back a reproduction, or nothing.
3. **A monotone roadmap with perfect specifications.** Rules are right the
   first time; nothing delivered is ever taken back; screens do not exist.
4. **API only.** Reading the code is close to verifying it. There is no user
   interface, where a defect can be invisible from the code.
5. **Manufactured disorder.** The "dirty" XL base is the clean one with files
   merged and tests removed, around background modules no ticket touches.

## 3. Question

On a product with a user interface, moving requirements, and feedback that is
partial and late, does a development discipline reduce the stock of defects and
the cost of bringing the product back to correct, enough to pay for itself?
And how does the price of a ticket of comparable effort change as the product
ages?

- **H-debt**: at the same age, a repository built under the discipline is
  cheaper to bring fully back to green.
- **H-total**: build + fixes + return to green is lower under the discipline.
- **Refutation**: a D/T debt ratio at the last snapshot whose interval excludes
  0.9 from above, and a defect stock in D that is not lower.

## 4. Pilot design

The scenario, reference model, HTTP gate, per-call ledger and session isolation
are those of F-PLATFORM-NET, unchanged. Everything the agents read is in
English, through a translation overlay that leaves the frozen sources intact.

### 4.1 A web interface

Besides the API, the candidate builds a single-page application (React,
TypeScript, Vite) served by the same service. It receives a screen
specification. An oracle replays the reference model's sequences through a real
browser and compares what the user sees with the model's expected response.
Details in `docs/no-net/design.md`.

### 4.2 Moving specifications

A trajectory is a path of about 30 steps, the same for every arm, fixed before
the first model call:

- advance: one increment of the scenario;
- big batch: several increments in one request;
- withdrawal: the client takes back delivered features; rules leave, the rules
  they had replaced come back, routes and screens disappear;
- reintroduction, later, of what was withdrawn;
- screen redesign with rules unchanged: labels, navigation, placement of
  actions, formats.

The reference model is not modified: it is defined per period and the gate
starts from an empty state, so the expected state at each step is computable
whatever the path.

Limit: the content of a rule does not change beyond what the scenario already
planned. A rule delivered wrong and corrected by an erratum would require
changing the reference model; this is an option for the full study.

### 4.3 Tickets of comparable effort

What a step brings is a request, of variable size. The implementing agent
first splits it, in a session that delivers no code, into 1 to 8 tickets of
comparable effort (about one business rule with its screen). Each ticket is
then delivered in its own session. Acceptance covers the whole step, after the
last ticket. Splitting is costed separately.

### 4.4 A ticket tracker instead of the consolidated specification

- `docs/spec.md` is no longer written.
- The agent has read access to a tracker (`tracker/`), as it would consult
  Jira: every request and ticket as issued, never updated when a rule is later
  replaced or withdrawn; incident reports; QA reports.
- Tracker reads are counted per session.

### 4.5 Partial and late feedback

- **Acceptance, through the API only**: immediate, only on what the step
  changes. At most three repair rounds with the implementing agent, then the
  step is closed as it stands. Nothing checked through the browser ever blocks
  delivery.
- **Hidden measurement**: the oracle runs on every delivered version, for
  measurement only, on a separate deployment and in parallel with the following
  steps. Over HTTP it is the full gate, never sampled. Through the interface
  it replays a sample by default (`measure.ui`): every rule the step changes,
  and older rules through their shortest sequence, in an order drawn from a
  seed on repetition and step — identical across arms — within a budget of
  3,000 interface steps (a full replay takes 13 to 17 minutes from the 18th
  increment on). A rule not replayed at a step is not measured through the
  interface at that step.
- **Incidents**: each rule failing at the hidden measurement is reported with
  probability 0.25 per step, drawn from a seed per rule and measured step,
  identical across arms. Findings are grouped into one report per distinct
  observation: one interface defect that fails many rules with the same
  symptom is reported once, with the rules concerned. The report gives the
  symptom as a user would describe it, with no reproduction sequence. It is
  attached to the first request issued after its measurement completes: in
  practice two requests later, since the next request is issued as soon as a
  step closes. The measured step, the issuing step and the delay are recorded.
- **Exploratory QA, in parallel**: while the candidate works on step n, a QA
  agent explores, through the browser and the API, the version delivered at
  the end of step n−1, deployed separately. It has no access to the oracle or
  the repository. Its report, false positives included, arrives with request
  n+1.

### 4.6 Debt measured in dollars

At four fixed steps the repository of each trajectory is copied. On the copy,
a neutral agent (arm T instruction, fresh session) gets the full blocking
HTTP gate and must bring everything back to green; the interface of the probed
repository is measured apart, without blocking. The price
of that is the repository's debt at that age. A second copy receives the next
request with the same gate: the marginal cost of an identical request on the
repositories of both arms. Copies are discarded.

### 4.65 Questions to the product owner

The implementing agent can ask the product owner for a clarification on a
request (`ask-po "<question>"`), in every arm. A product-owner agent holding
the private specification answers briefly, only what was asked. The rule texts
are in the request; their clarifications are not, and can only be obtained by
asking. Questions per session are capped. Questions and answers are kept in
the tracker, costed apart, and counted per ticket and per arm.

### 4.7 Arms

| Arm | Content |
|---|---|
| **T** | Delivery instruction only |
| **B** | ATDD with the owner's `acceptance-testing` and `coding-acceptance-tests` skills installed in the session, invoked in every session. Stated in every session as non-optional: acceptance scenarios cover behaviours only, the happy path(s) and one sad path per behaviour, every other case in unit tests; every scenario runs in-process on simple shared in-memory stubs; the API and UI channels replay only a few scenarios |
| ~~A~~ | Second wording, stopped on 28 November after one or two steps at the owner's request: it still allowed "one representative example per rule", which left too many acceptance scenarios. Data kept, not part of the comparison |
| ~~D~~ | First wording of the ATDD arm, abandoned on 28 November after about 12 steps per machine: the agent recorded the in-process channel as not applicable, played every scenario through the real service and a real browser, and kept every variant at acceptance level (823 tests and 4 minutes per run at step 10). Its data is kept, labelled as such, and is not part of the comparison |
| **V** | Verify in a real browser before delivering; no obligation to write or keep automated tests |

Sonnet 5.5 or Opus 5.5 for every role, declared explicitly in the manifest;
3 repetitions per arm for the pilot.

### 4.8 Measures

- Price of a ticket produced by splitting, per step and per step type.
- Defect stock per step, by channel (HTTP, interface); age of defects. For the
  interface: rules verified, failed, unverified (no screen can check them to
  the end) and not replayed by the sample are counted apart.
- Incident reports: measured step, issuing step, delay.
- Price per step, split into splitting, build, acceptance, incident fixes.
- Debt and marginal cost at the four snapshots.
- Manipulation check: number of tests, coverage, file sizes, by arm.
- Tracker reads; number of tickets per request.
- QA agent, product owner and probe agents are costed apart from the developer.
- The pilot runs three trajectories at a time (4 CPUs); bench time on the
  critical path of a step is one HTTP gate per acceptance round.

## 5. Full study (3 to 13 December), to be decided on 2 December

- 8 repetitions per arm, frozen and preregistered protocol;
- a factorial design isolating the interface, the tracker and partial
  feedback, which the pilot changes all at once;
- two report probabilities (0.1 and 0.5);
- a second model;
- errata on rules, if the reference model can be recalibrated in time.

## 6. Known limits

- One product, one stack; the business rules are those of the NET scenario.
- Latency and concurrency rules are not exercised by the gate.
- Return to green by a neutral agent measures the debt the oracle can see, not
  structural debt.
- The QA agent adds variance of its own.
- Human review cost is not measured.
