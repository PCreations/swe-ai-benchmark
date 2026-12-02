# Track S full batch: incidents and protocol changes (2026-12-01/02)

Run list `runs/v2-trackS.json` (36 runs: 6 chains A/C/Q x r1/r2, steps S1-S7, interleaved). Sonnet 5.5, effort medium.

## 1. Container restart during S6-A-r1 (2026-12-01 ~21:50 UTC)

The run was cut off mid-QA. Its partial directory is kept in `runs2-superseded/S6-A-r1-interrupted-restart`;
the run was restarted from scratch.

## 2. S6: the QA waited in real time (S6-A-r1, attempt 1, invalid QA_NO_REPORT)

S6 withdraws unpaid waiting-list offers after a payment delay of at least one hour, checked by a periodic job. The QA
waited for real time to pass, ran out of time twice, and the run was invalid
(`runs2-superseded/S6-A-r1-invalid-qa-waited-real-time`).
Change: S6's `task.json` gets `qa_clock`; the QA instance serves `bench/qa_clock.py`, a tester's control that moves the
stored payment deadlines (the ticket's Expected interface, `Registration.payment_deadline_dt`) N hours earlier and then
calls `expire_waitlist_offers()` once, as the hidden tests do. The QA is told about it in `accounts.md`. The
implementer never sees it. No arm had reached S6 before the change.

## 3. S6: the clock control hid a production failure (S6-A-r1, S6-C-r1, and S7-A-r1 built on S6-A-r1)

The first version of the control ran the job inside a Flask request context. Both S6-A-r1 and S6-C-r1 delivered a job
that only works inside a web request (an existing registration-log signal handler reads the request): it would crash
when run by the scheduler, and the hidden test `test_expired_offer_is_withdrawn_and_next_promoted` caught it, but the QA
could not see it and reported no bug, so the implementer never got the chance to fix it.
Change: the control now runs the job with an application context only, as Celery does (the task's own wrapper adds a
request context only when the task declares one).
The three affected runs are superseded (`runs2-superseded/*-clock-masked-request-context`) and rerun: chain A-r1 and
C-r1 were reset to their S5 head (S6/S7 hidden tests removed from their `passed_hidden`), so that every S6 run of every
arm is measured with the same control.

## 4. Rerun of S6-C-r1 stopped at the chain-recording step (2026-12-02 09:38 UTC)

The rerun completed (implementation, two QA rounds, oracles) but recording its code in the chain repository failed:
the branch `S6-C-r1` of the superseded run was still there and git refused to overwrite it. The batch stopped. The
run is discarded for this infrastructure reason, independent of its outcome
(`runs2-superseded/S6-C-r1-crashed-chain-ref`), and run again. The runner now moves an existing branch to
`refs/superseded/<run>-<n>` before recording a rerun; the superseded branches of S6-A-r1, S7-A-r1 and S6-C-r1 were moved
there by hand.

## Note for the analysis: chain regressions are "outstanding", not "new"

`chain_regressions` of a step counts the hidden tests of earlier steps that passed at some earlier step and fail at
this one. A regression introduced at step k and left unfixed is therefore counted again at k+1, k+2... (seen first on
chain A-r1: two S1/S2 tests broken at S6, still broken at S7). The Track S analysis reports both counts: outstanding
(as recorded) and new at this step (failing now, passing at the previous step's delivery, from consecutive
`oracle.json` files), and delivered defects per step use the new ones, so that a regression is charged once, to the
step that caused it.

## 5. Open question: S6 "chain regressions" that only partial form posts can see (S6-A-r1, S6-C-r1)

Both reruns break the same two earlier hidden tests: S1 `test_manager_enables_waiting_list_in_form_settings` and S2
`test_raising_capacity_promotes_as_many_as_free_seats` (200 instead of 302). Cause: these tests post the registration
form settings with only the fields they care about; S6 adds a required "payment delay (hours)" field, so a post without
it is refused. In the browser the field is shown pre-filled (48), so a user does not see a problem; the reference made
the field optional, as did S6-A-r2. These are real changes of behaviour for a client posting partial data, but not
defects a user would meet. Tests stay frozen during the batch; the analysis reports these two cases separately, and the
owner is asked whether S1/S2 should post the form as the page renders it (then all runs are rescored, oracles only).

## Parallel workers (from Track L, 2026-12-02)

Track L runs on three workers in parallel (`run_parallel.sh`): each has its own roots (`/srv/bw<i>`, `/srv/qw<i>`),
its own port, and a deny list holding the other workers' roots, so no session can read another run's workspace.
Builds, the journal and the backup are serialized by file locks. Tasks are split between workers so that a task never
runs on two workers at once. Agent minutes are measured under shared load from here on and are not comparable with
Track S; costs are.

Two limits of this isolation, checked after the fact rather than prevented (changing them mid-batch would change the
conditions between runs): all sessions share the PostgreSQL credential, so a session could in principle connect to
another run's database; and all deployments share one host name, so a QA session could in principle reach another
worker's port. The Track L analysis audits every transcript for both (another run's database name or a listing of
databases; a port other than the worker's own) and discards any run where it happened.

## Track L: 2023 commits could not be deployed (2026-12-02)

L02-A-r2 ended with no QA: the bench could not deploy the delivery, because `indico i18n compile` does not exist at
L01's and L02's start commits (2023; the command was `compile-catalog`). The agent was handed "the application cannot
be started" twice for a fault of the bench. The run is superseded
(`runs2-superseded/L02-A-r2-bench-could-not-deploy-2023-commit`) and rerun. The deployment now tries the current
command, then the 2023 one, then `pybabel compile`. The reference commits of L01 and L02 are deployed as a smoke test
before any run on them.
