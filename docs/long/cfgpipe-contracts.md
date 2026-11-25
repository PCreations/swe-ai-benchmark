# cfgpipe: ticket contracts (R7–R24)

The behaviour each new ticket must specify. Roadmap ids (R7…) stay fixed; checkpoint numbers follow the order below
and shift when a ticket is split. Form and checks: `authoring-guide.md`. "Extensions" are added, in order, only when
the reference change is under the size band.

Facts about the reference at checkpoint 6 that matter:

- Sources are applied lowest to highest (`default`, `env`, `file`, `primary-store`, `secondary-store`, `arg`); the
  highest one that provides a value wins. A parse failure of any provided value is fatal.
- Booleans accept `true` / `false` in any case, nothing else. Floats render with six decimals.
- Arg matching already accepts `--name=value`, `-name=value` and `--name value`; last occurrence wins.
- Global flags must come before the schema path. Errors are free text on stderr; exit 2 for usage, 1 otherwise.
- "String representation" below means the representation used in change events (ticket 4–5).

Changes to the roadmap decided while writing the contracts: R14 and R21 are different incidents (the original ones
could not occur in the reference: redacted values never leak, and R15 makes shared keys legal), and R24 is about
store traffic instead of schema size (nothing in the reference is slow on a large schema).

---

## R7 (F) Output formats

- Global flag `--format json|env|flat`, default `json` (unchanged output). Unknown value: setup error before
  resolution.
- `env`: one `KEY=value` line per resolved parameter. KEY = composed path upper-cased, every character outside
  `[A-Z0-9_]` replaced by `_`. Value = string representation (redacted stays masked), written raw (no quoting).
  Lines sorted by KEY in byte order. Two parameters giving the same KEY: schema error before resolution naming both
  composed paths (only when `--format env` is requested).
- `flat`: one JSON object whose keys are composed paths and whose values are the type-native JSON values of `json`.
- `--output <path>`: write the result there instead of stdout (stdout stays empty); on any failure the file is not
  created or changed. Parent directory must exist, else setup error.
- With `--watch`: `--format` other than `json`, or `--output`, is a setup error before resolution.
- Extension: `--format yaml` is NOT wanted. If small: `--format env --env-export` prefixes each line with `export `.

## R8 (F) Constraints: `choices`, `min`, `max`

- Declaration field `choices`: non-empty JSON array of strings. Each choice must parse for the declared type, else
  schema error before resolution naming the composed path and the choice. Matching compares string
  representations (integer `08` matches choice `8`).
- `min` / `max` (strings) for `integer`, `float`, `duration`, `port`: inclusive bounds, parsed with the declared
  type; on other types, or unparsable, or `min` > `max`: schema error naming the path.
- `choices`, `min`, `max` are not allowed on `redacted` (schema error).
- A resolved value violating a constraint is fatal: the error names the composed path, the source, the constraint
  (`choices`, `min` or `max`) and, for non-redacted types, the value. The value of the winning source is checked;
  as for parse failures, a violating value from **any** providing source is fatal.
- A group must not carry `choices`, `min` or `max` with a non-object value (same rule as source annotations).
- Watch mode: a runtime update that violates a constraint is skipped like a parse failure (no event, monitoring
  continues).

## R9 (CR) Environment beats file; configurable priority

- New default order, lowest to highest: `default`, `file`, `env`, `primary-store`, `secondary-store`, `arg`.
  **Replaces ticket 1 §4 / ticket 2 §4 / ticket 4 §5** (env was below file).
- Global flag `--priority <a,b,c,d,e,f>`: a comma-separated permutation of the six source names, lowest to highest,
  used for every parameter. Not a permutation: setup error.
- Declaration field `priority`: JSON array, a permutation of the six names, for that parameter (wins over the
  flag). Invalid: schema error naming the path. A group must not carry it.
- Priority governs seed-time resolution. Watch-mode monitoring rules are unchanged.
- Sources a parameter does not declare are simply skipped.

## R10 (F) Optional parameters

- Declaration field `required`: JSON boolean, default `true`; anything else is a schema error.
- An optional parameter that no source provides is left out: absent from the output in every format, no seed event.
  A group whose parameters are all left out still appears as an empty object in `json`.
- Unresolved required parameters still fail, and the error names only them.
- Global flag `--allow-unresolved`: every parameter behaves as optional.
- Watch mode: a left-out parameter monitored through a store gets its first value from a runtime update; the event
  has `previous` `""`.
- Parse failures and constraint violations are still fatal for optional parameters.
- Extension: declaration field `deprecated` (string message): when a deprecated parameter is resolved from a source
  other than `default`, one warning line containing the composed path and the message goes to stderr; the output is
  unchanged.

## R11 (F) `--explain`

- Global flag. Instead of the configuration, stdout gets one JSON object keyed by composed path. Each value:
  `source` (winning source name, or `null` if left out), `consulted` (declared sources, in the effective priority
  order, lowest first), `provided` (those that provided a value, same order), `value` (string representation,
  masked for redacted, `null` if left out).
- Store lookups, parse failures, constraint violations and unresolved required parameters behave as usual.
- `--explain` with `--watch`, or with `--format` other than `json`, is a setup error. `--output` applies.

## R12 (NF) Structured errors and exit codes

- Exit codes, for both error formats: `2` usage and setup (bad or incomplete flags, flag combinations, missing schema
  argument); `3` schema (file missing or unreadable, invalid JSON, any schema validation failure); `4` resolution
  (unresolved parameters, parse failure, constraint violation); `5` store failure (seed or watch connector failure,
  malformed store response). Success stays `0`.
- Global flag `--error-format text|json`, default `text` (free text as before). With `json`, stderr holds exactly
  one line: a JSON object with `code` (`USAGE`, `SCHEMA`, `UNRESOLVED`, `PARSE`, `CONSTRAINT`, `STORE`), `message`
  (non-empty), and when they apply `path` (composed path), `paths` (array, for `UNRESOLVED`), `source`.
- Warnings (ticket R10's deprecation line, runtime notes) are not errors: with `json` they are written as
  `{"warning": "..."}` lines and do not count toward the single error line.
- An invalid `--error-format` value is a usage error reported as text.

## R13 (F) Value interpolation

- Placeholders `${composed.path}` are recognized in `default` values only; values from other sources are literal.
  `$${` is a literal `${`.
- When the default is the winning source, each placeholder is replaced by the referenced parameter's string
  representation, then the result is parsed for the declared type (and constraints apply).
- Schema errors before resolution: reference to a path that is not a parameter (names the path and the reference);
  a cycle among defaults (names every path of the cycle); an unterminated `${`.
- Reference to a parameter that is left out (optional, unresolved): resolution error naming both paths.
- `--explain` shows the expanded value; the source stays `default`.
- Parameters are still output in schema order whatever the reference order.

## R14 (INC) Stale derived values in watch mode

Production report: a parameter whose default interpolates another one kept its seed value after the referenced
parameter changed at runtime.

- In watch mode, when a runtime update changes a parameter, every parameter whose **current** value comes from an
  interpolated default referencing it (directly or transitively) is recomputed.
- For each dependent whose string representation changes, a change event follows the event of the parameter that
  triggered it, dependents in schema order.
- A recomputed value that fails parsing or violates a constraint is skipped: the dependent keeps its value, no
  event, monitoring continues.
- A dependent whose value comes from another source than its default is not touched.
- The same applies when a left-out optional parameter (R10) gets its first value at runtime: dependents that failed
  to resolve at seed time because of it cannot exist (that was a seed error), but dependents that are themselves
  optional and were left out for that reason get their first value (`previous` `""`).
  For this, R13's "reference to a left-out parameter" rule is refined: if the dependent is optional, it is left out
  instead of failing.

## R15 (CR) Shared store keys

- Several parameters may declare the same `primary-store` key, and the same `secondary-store` key.
  **Replaces ticket 2 §3, ticket 3 §5, ticket 4 §5** (duplicates were schema errors).
- Seed time: one lookup per distinct key per store (observable by the store); each parameter parses the value for
  its own type; a parse failure is fatal as before and names the parameter.
- Watch mode: a store update for a shared key is applied to each parameter declaring it, in schema order, each with
  its own version tracking, parsing and constraint checks; a failure for one parameter does not stop the others.
  Monitoring requests list each key once.
- Keys are compared after prefix composition (ticket 6): declared keys that compose to the same store key are the
  same key.

## R16 (F) Types `size` and `url`

- `size`: digits, optional fraction, optional unit among `B`, `KB`, `MB`, `GB` (powers of 1000) and `KiB`, `MiB`,
  `GiB` (powers of 1024), case-sensitive, no space. No unit = bytes. The result must be a whole number of bytes,
  else parse failure. String representation: decimal bytes. JSON: number. `min` / `max` apply.
- `url`: scheme `http` or `https`, non-empty host, optional port 1–65535, optional path, query and fragment; no
  credentials. Normalization: scheme and host lower-cased, the scheme's default port removed; nothing else changes.
  JSON: string.
- Both are valid `type` values everywhere (choices, interpolation, change events, `--format env`).

## R17 (F) Richer arg matching

- `--name value` (and `-name value`) is part of the contract.
- For a parameter of type `boolean`: a bare `--name` means `true` and `--no-name` means `false`. If the token after
  `--name` is a boolean literal it is taken as the value; otherwise it is not consumed.
- `--`: tokens after it take no part in arg matching.
- For `list` and `map` parameters, repeated occurrences accumulate in order, joined with `,` (other types: last
  wins, as before).
- A token `--name` for a non-boolean parameter with no following value: fatal usage error naming the arg name.
- The name matched is the declared `arg` value; `--no-` applies to that name.

## R18 (CR) Number and boolean literals

- Floats print in their shortest decimal form that round-trips, always with a decimal point and at least one
  digit after it (`0.75`, `3.0`), never in scientific notation, in the configuration and in change events.
  **Replaces ticket 4 §3 and ticket 5 §3** (six fixed decimals).
- Float input also accepts a leading `+`, a missing integer or fraction part (`.5`, `5.`) and exponents (`1e3`,
  `2.5E-2`). `inf` and `nan` stay parse failures. **Replaces ticket 1 §6** (scientific notation not required).
- Integer input accepts a leading `+` and `_` between digits (`1_000`).
- Booleans also accept `yes`/`no`, `on`/`off`, `1`/`0`, in any case. **Replaces any earlier rejection of these.**
- `min` / `max` on floats compare numerically; choices compare the new string representation.

## R19 (NF) Schema format 2

- Root keys starting with `$` are reserved and are never parameters. `"$format": 2` selects format 2; absent or `1`
  is format 1 (everything so far); any other value is a schema error.
- Format 2 declaration: `type`; `sources` (object holding `default`, `env`, `file`, `primary-store`,
  `secondary-store`, `arg`); `constraints` (object holding `choices`, `min`, `max`); `required`, `priority`,
  `deprecated` stay at the top. A source or constraint key at the top level of a format-2 declaration, or an unknown
  key inside `sources` / `constraints`, is a schema error naming the path and the key.
- Groups work as before; a group is an object without a string `type`.
- Global flag `--migrate-schema`: validate the schema, print the equivalent format-2 document on stdout (one JSON
  document, parameters and groups in schema order, `"$format": 2` first) and exit `0` without resolving anything or
  contacting a store. A format-2 input is printed unchanged in content.
- Resolving the migrated schema gives the same output as the original.

## R20 (F) `--env-prefix` and `--env-file`

- `--env-prefix <P>`: every declared env name `N` is looked up as `P` + `N`.
- `--env-file <path>` (repeatable): lines `NAME=value`; blank lines and lines starting with `#` ignored; optional
  leading `export `; one pair of matching surrounding quotes (single or double) removed from the value; no escapes,
  no expansion. A line without `=`, or with an empty or invalid name (`[A-Za-z_][A-Za-z0-9_]*`): setup error naming
  the file and the 1-based line number. Missing file: setup error.
- Lookup order for an env name: process environment, then env files, last file first. The prefix applies to both.
- `--explain` reports `env` in both cases.

## R21 (INC) Deleted secondary keys

Production report: after a key was deleted from the secondary store, watch mode kept reporting the old value.

- In watch mode, when a monitored secondary key that had a successful observation is reported `missing`, the
  parameter falls back to the value it has without the secondary store: the latest value from the other sources
  as known at that moment (seed-time values, updated by primary-store runtime updates).
- If that fallback value's string representation differs from the current one, a change event is emitted. If no
  other source provides a value: an optional parameter emits an event with `current` `""` and is considered left
  out; a required parameter keeps its last value and emits nothing.
- A later successful observation makes the secondary value current again (event when it differs).
- An `error` status is not a deletion (ticket 6 rules unchanged).
- While the secondary value is absent, primary-store runtime updates for that parameter emit events again.
- Dependents (R14) follow.

## R22 (CR) List and map parsing

- `list`: segments are trimmed of surrounding ASCII whitespace and empty segments are dropped.
  **Replaces ticket 5 §2** (no trimming).
- `map`: keys and values are trimmed; segments empty after trimming are skipped; an empty key is a parse failure.
  **Replaces ticket 5 §2.**
- JSON forms: a raw value whose first non-space character is `[` (list) or `{` (map) is parsed as JSON; it must be
  an array of strings / an object with string values, else parse failure. Elements are kept as given (commas
  allowed inside).
- For `list` parameters, `choices` now applies to each element (the error names the offending element).
  **Replaces R8** (whole-value comparison for lists).
- String representations are built from the trimmed elements, as before otherwise.

## R23 (F) `--check`

- Global flag: validate the schema only. No resolution, no environment or file reading, no store contact.
- stdout: one JSON object: `valid` (boolean), `parameters` (number of parameter declarations found), `errors`
  (array, in schema document order, **every** schema error): each with `path` (composed path, `""` for the root),
  `code` and `message`.
- Codes: `INVALID_ROOT`, `INVALID_ENTRY` (non-object entry), `INVALID_GROUP` (group carrying a type or an
  annotation), `UNKNOWN_TYPE`, `INVALID_FIELD` (wrong JSON type for a field, unknown format-2 key),
  `INVALID_CONSTRAINT`, `INVALID_PRIORITY`, `INVALID_REFERENCE`, `REFERENCE_CYCLE`, `INVALID_FORMAT`.
- Exit `0` when valid, `3` otherwise; a missing or non-JSON schema file is reported the usual way (stderr, exit 3).
- Without `--check`, behaviour is unchanged: the first schema error is fatal.

## R24 (NF) Store traffic

- Seed time, secondary store: when several keys are needed they are read with `POST /v1/secondary/batch-read`, at
  most 100 keys per request, instead of one `GET` per key. Item statuses: `ok` gives the value, `missing` falls
  through, `error` is a fatal store failure naming the key.
- Watch-mode polls also send at most 100 keys per request, in schema order.
- `--store-timeout <duration>` (duration syntax of ticket 5, strictly positive): timeout of each store request,
  default `5s`.
- `--store-retries <n>` (integer ≥ 0, default 0): a seed-time request that fails with a connector failure is retried
  up to `n` times before the failure is fatal. A `404` / missing key is not a failure.
- A schema of 2,000 parameters with 1,000 secondary keys resolves correctly with at most 10 secondary requests.

---

## Decisions taken while writing (binding for later tickets)

The specifications already written are the source of truth; read them before writing a later ticket. Points that
later contracts must respect:

- **Setup error** (checkpoint 7): non-zero exit, empty stdout, no source read, no store contacted. A repeated global
  flag takes its last occurrence; a flag without its value is a setup error.
- **Flags added beyond the contracts**: `--env-export` (7), `--legacy-priority` and `--print-priority` (9, added to
  bring the change request into the size band). `--print-priority` is a "print and exit" mode like the later
  `--explain`, `--migrate-schema` and `--check`: any two of these modes together are a setup error, and R12 gives
  such errors exit code 2.
- **Empty groups**: specifications 1–9 never say whether a group with no entry is valid; R10 must state that a group
  whose parameters are all left out appears as `{}` in `json`, without relying on empty groups in the schema.
- **Constraints** (8): checked in the order `choices`, `min`, `max`; float bounds compare the six-decimal
  representation today, so R18 must state that bounds compare numerically on the parsed value.
- **Priority** (9): every declared source is still consulted under any order (a failure in a low-ranked source stays
  fatal); monitoring ignores the order.
- **Flags added at 10–12**: `--optional <path>` / `--require <path>` (path selectors: the parameter with that
  composed path and every parameter under it), `--prune-empty-groups` (10); `--explain-path <path>` and the entry
  members `type`, `values`, `keys` in `--explain` (11); an unknown `--flag` before the schema path is a `USAGE`
  error (12).
- **Error contract** (12): codes and their exact members are fixed there (`SCHEMA` errors carry no `path`;
  `STORE` carries `source` only; `CONSTRAINT` carries `constraint`). Later tickets that add error situations must
  say which code and exit status they use: interpolation reference and cycle errors are `SCHEMA` (exit 3); a
  reference to a left-out parameter is `UNRESOLVED` (exit 4) with both paths in `paths`; dotenv and other flag
  problems are `USAGE` (exit 2). R23's `--check` codes are separate from these.
- **Seed-event order** is not stated by the upstream specifications: tests compare seed events without order.
  R14 must state the order of the events it adds (trigger first, dependents in schema order).

---

## R12b (CR) Complete error reports  — placed right after R15

Decided by the product owner on 2026-11-25: an error must carry everything needed to understand it. Checkpoint 12
fixed exact members per code and left schema and store errors without a path.

- With `--error-format json`, every error carries all the members that identify it.
  **Replaces checkpoint 12's "members per code are exact" rule.**
  - `SCHEMA`: `path` (composed path of the entry or group at fault; `""` when the document itself is at fault:
    missing file, invalid JSON, invalid root), `field` when one declaration field is at fault (`type`, a source
    name, `choices`, `min`, `max`, `priority`, `required`, `deprecated`), `value` when one offending value is
    named (unknown type, bad choice, unknown source name in an order), and for errors involving two entries
    (`--format env` key collision, interpolation cycle) `paths` with all of them, in schema order.
  - `STORE`: `source`, `key` (the key as sent to the store, after prefix composition), `paths` (every parameter
    declaring that key, schema order), and `status` when the store answered with an HTTP status.
  - `USAGE`: `flag` when one flag is at fault (the flag as typed, e.g. `--priority`), `value` when its value is.
  - `PARSE` and `CONSTRAINT`: additionally `value` (the rejected raw value; never for `redacted`) and `type`.
  - `UNRESOLVED`: unchanged (`paths`).
- Text errors (`--error-format text`) must contain the same information as tokens: the path(s), the field, the
  key, the flag.
- Exit statuses are unchanged.
- Extension if under the band: `--error-format json` also applies to watch-mode runtime notes, written as
  `{"warning": ..., "path": ..., "source": ...}`.

## Decisions taken while writing (continued)

- **Interpolation** (13–14): a default with placeholders is expanded only when `default` wins (otherwise it is not
  parsed or checked); expansion happens after all parameters are resolved from their sources. From 14 on, an
  optional dependent of a left-out parameter is itself left out. Key, line and event order is never affected by
  references. A skipped recomputation in watch mode writes one warning line.
- **Shared keys** (15): "same key" means the key actually sent to the store. In watch mode, all lines caused by one
  parameter (its event, then its dependents') come before the next parameter's.
- **Tests that loop over many cases** in one function are retired as a whole when one case becomes obsolete; avoid
  them in new tickets: one case per test or `pytest.mark.parametrize`, so a later change request retires only what
  it contradicts.
- **Open point for R21**: a parameter's primary version is seeded as 0 when the primary store is not its winning
  source. R21 (which falls back to "the latest value from the other sources") must state which primary value and
  version are remembered for a parameter whose secondary value is current.
- **Error reports** (16): checkpoint 16 gives, per error situation, the members a report carries; every later
  ticket that adds an error must say its code, exit status and members in the same terms. Text errors contain every
  string member value.
- **Types** (17): `size`, `url`, `hostport`, and the constraint field `schemes` (url only) exist. `min` / `max` are
  schema errors on `url` and `hostport`.
- **Args** (18): `--strict-args` and the declaration field `arg-aliases` exist; undeclared names are ignored and
  consume nothing; the boolean literal accepted after a switch is `true` / `false` in any case, so R18 must say
  that the wider boolean forms are accepted there too.
- **Format 2** (R19) must place `schemes` under `constraints` and `arg-aliases` under `sources`, and R23's
  `--check` must cover the schema errors of every field added since the contracts were written.
- **Literals** (19): floats print in shortest form unless `--float-precision <n>` or the declaration field
  `precision` (floats only) is given; booleans have eight literals, also after a switch.
- **Format 2** (20): `$format` 1 or 2; root keys starting with `$` are ignored; `precision`, `required`,
  `priority`, `deprecated` stay at the top level of a declaration; `--migrate-schema` is a print-and-exit mode.
- **Environment** (21): `--env-prefix`, `--env-file`, `--env NAME=value`, `--ignore-environment`,
  `--env-fallback`; line errors carry an integer `line` member.
- **Known deviations of the reference solutions** (no hidden test depends on them; do not "fix" them inside a
  ticket, they would distort its size): an error raised while scanning flags before a later `--error-format json`
  is printed as text (checkpoint 12 §3 says the flag applies wherever it stands); a group containing an entry
  named `type` whose value is an object is rejected.
- **Deleted secondary keys** (22): a secondary value is current from the moment the secondary store wins at seed
  time, or a runtime observation is applied, until the key is reported `missing`. The parameter then falls back to
  its base value: the last applied primary update, else the seed-time value of the highest other source, else none.
  Primary updates arriving meanwhile are applied silently to the base value. A required parameter with no base
  value keeps its value and writes one warning line; an optional one is left out, with its optional dependents.
  Retires the upstream test `test_checkpoint_4.py::test_secondary_missing_no_event`.
- **Lists and maps** (23): whitespace is space, tab, CR, LF; a value that is one JSON array (list) or object (map)
  is read as JSON; list `choices` apply per element and the error carries `element`; repeated `arg` occurrences are
  parsed one by one, then concatenated or merged; `--legacy-lists` restores the earlier parsing.
- **`--check`** (24): the report has one error object per faulty field, with exactly `path`, `code`, `field`,
  `message`, ordered by entry in document order; an invalid schema exits 3 with the report on stdout and an empty
  stderr. The reference's cycle detection changed to reachability; which cycle a normal run reports stays free.
- **Store traffic** (25): two or more distinct secondary keys are fetched in batch requests of 100 keys, in order
  of first declaration; one key keeps the single lookup. `--store-timeout` (h/m/s units) and `--store-retries`
  (seed-time requests only). The primary watch request timeout follows `--store-timeout` (default 5 s, it was an
  internal 1 s). Test helpers `ScriptedStore`, `scripted_store`, `batch_items` are in `tests/utils_long.py`.
- **Known deviations, continued** (untested, left alone): a declaration with an object-valued field (e.g.
  `"choices": {}`) is reported as a group defining `type`; an entry whose `type` is not a string is reported on the
  entry with `field` `type`. Element representations of JSON-form lists are lossy when an element contains a comma.
- **Coverage gaps accepted**: after checkpoint 19 retired them, the `list` case of `--explain` (11) and the
  non-float values of `--format flat` (7) are no longer asserted by any test.
