# Authoring guide for long-horizon tickets

How a ticket of an extended problem (`problems/long/<problem>/`) is written. No `claude -p` call is involved.
The behaviour of each ticket is fixed by the problem's contract file (`docs/long/<problem>-contracts.md`); this
guide fixes the form.

## What a ticket is made of

For checkpoint N of `problems/long/<problem>/`:

| file | content |
|---|---|
| `checkpoint_N.md` | The specification the developer agents receive. |
| `solutions/checkpoint_N/` | Reference solution: a copy of `checkpoint_{N-1}` plus the ticket's change. |
| `tests/test_checkpoint_N.py` | Hidden tests of the ticket. |
| `tests/conftest.py` → `RETIRED[N]` | Earlier tests that the ticket makes obsolete (change requests only). |
| `config.yaml` | A `checkpoint_N` entry copied from the previous ones (`include_prior_tests: true`). |
| `tickets.yaml` | `- {checkpoint: N, id: R<k>, type: F|CR|INC|NF, title: "...", rewrites: [..]}` |

Checkpoints 1..K of the upstream problem (specifications, tests, solutions, `tests/utils.py`) are never modified.
New helpers go to `tests/utils_long.py`.

## Size: every ticket in the same band

`python scripts/long_check.py problems/long/<problem> N` measures the lines changed in the reference solution
(non-blank, non-comment). **Band: 70–150 lines, target about 100.**

- Natural implementation above 150: split into two consecutive tickets, each with its own specification and tests
  (both keep the roadmap id, suffixed `a` / `b`). Later tickets shift by one.
- Below 70: add the extensions that the contract lists for that ticket, in order, until the size is in the band.
  Never pad the reference with refactoring, comments or dead code.
- The reference change is minimal and in the style of the existing code: no refactoring beyond what the ticket needs.

## Specification (`checkpoint_N.md`)

- Same form as the upstream ones: title `## <problem> - <Title>`, numbered sections, a first "Feature Increment"
  section saying what is added or changed, then rules, then examples. 300–600 words. Invocations use the
  `%%%ENTRYPOINT:entry_command%%%` placeholder.
- It describes behaviour through the public interface. No implementation hint, no mention of tests.
- It states what stays: "Everything specified earlier remains in effect unless stated here."
- A change request says explicitly which earlier rule it replaces ("This replaces the rule of … : …").
- An incident is written as a production report: what was observed, what is expected, in which situations.
- **Derivability.** Every value a hidden test expects must follow from the specifications 1..N alone. When the
  contract leaves a detail open, decide it and write it in the specification. Exact strings are specified only when
  tests compare them exactly; error wording stays free, but the specification says which tokens an error must
  contain (the full dotted path, the source name, the offending value...).

## Hidden tests (`tests/test_checkpoint_N.py`)

- 18–30 tests, in the style of the upstream files: black box through `utils.run_cfgpipe` / the watch helpers and
  the `store_server` fixture; canary header copied from the upstream files.
- Groups as upstream: unmarked = core (the main behaviour, 5–8 tests), `@pytest.mark.functionality`,
  `@pytest.mark.error`.
- Deterministic. No dependence on wall-clock time beyond the upstream watch helpers' timeouts, on dictionary order
  the specification leaves open, or on the machine. Each test under 10 s.
- Tests check only what the specifications state. Error tests check a non-zero exit (or the exact code when the
  specification gives one), empty stdout when specified, and the tokens the specification requires.
- At least one test per rule of the specification, including the interaction with earlier features that the
  contract names.
- **Retired tests**: only tests whose expectation contradicts the new specification. Add their ids to `RETIRED[N]`
  in `tests/conftest.py` (`"test_checkpoint_K.py::test_name"`, or with `[param-id]` for one case). Every other
  earlier test must still pass.
  The conftest leaves retired tests out of collection (never *deselects* them: the official evaluator compares
  pytest's collected count with the results and reports a deselected test as an infrastructure failure), and
  reads the evaluated checkpoint from the test files present, because the evaluator lists earlier tests with
  `--checkpoint` set to their own checkpoint.

## Checks before a ticket is done

```
.venv/bin/python scripts/long_check.py problems/long/<problem> N
```

must end with `"ok": true`: size in the band; the reference passes every applicable test of checkpoints 1..N, twice;
at least 60 % of the new tests fail on the previous reference; every retired test fails on the new reference; the
tests listed the way the official evaluator lists them are exactly the tests run.
Then re-read the specification once against the tests for derivability.
