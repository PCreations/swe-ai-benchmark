# Long-horizon roadmaps (draft for product-owner review, 2026-11-25)

Six SCBench problems, each extended to about 24 tickets (see `long-horizon-design.md`). The first tickets are the
upstream checkpoints, unchanged. This file lists the **new** tickets: 113 in all. cfgpipe is fully written
(specifications, hidden tests, reference solutions; 25 tickets); the other five are roadmaps only.

Ticket types: **F** feature, **CR** change request (rewrites an earlier behaviour; the hidden tests of the old
behaviour are retired), **INC** incident (edge case crossing several earlier features), **NF** non-functional
(deprecation with alias, format migration, scale).

| problem | new tickets | F | CR | INC | NF |
|---|---|---|---|---|---|
| cfgpipe | 7–25 (19) | 9 | 5 | 2 | 3 |
| execution_server | 7–24 (18) | 9 | 4 | 2 | 3 |
| mvvault | 7–24 (18) | 9 | 4 | 2 | 3 |
| log_query | 6–24 (19) | 10 | 4 | 2 | 3 |
| etl_pipeline | 6–24 (19) | 10 | 4 | 2 | 3 |
| file_backup | 5–24 (20) | 11 | 4 | 2 | 3 |
| **total** | **113** | **58 (51 %)** | **25 (22 %)** | **12 (11 %)** | **18 (16 %)** |

Rules applied to every roadmap:

- Each ticket changes 70–150 lines of the reference solution (non-blank, non-comment; target about 100). A ticket
  that turns out larger at authoring time is split; a smaller one receives related capabilities, never padding (the
  roadmap is then updated before the freeze). See `long/authoring-guide.md`.
- Types are interleaved; the first change request comes within three tickets of the upstream ones, and no two
  change requests are adjacent.
- Every behaviour is checked through the program's public interface, deterministically. Scale tickets use input
  size with generous time limits, never tight timing.
- A change request names the earlier ticket it rewrites ("rewrites"); those hidden tests are retired from that
  ticket on.

---

## 1. cfgpipe — configuration resolver CLI (upstream tickets 1–6)

Today: JSON schema of typed parameters resolved from default / env / file / primary store / secondary store / arg,
nested groups, watch mode with change events, extended types, store prefixes.

| # | type | ticket | summary |
|---|---|---|---|
| 7 | F | Output formats | `--format env\|flat` prints sorted `KEY=value` / `path=value` lines; `--output <file>`, `--env-export`. |
| 8 | F | Constraints | `choices`, `min`, `max`: a resolved value outside them is a fatal error naming the path, the source and the value. |
| 9 | CR | Environment beats file | Priority becomes `default`, `file`, `env`, stores, `arg`; `--priority`, a per-parameter `priority`, `--legacy-priority`, `--print-priority`. *Rewrites 1.* |
| 10 | F | Optional parameters | `"required": false`, `--allow-unresolved`, `--optional` / `--require`, `--prune-empty-groups`, `deprecated`. |
| 11 | F | `--explain` | Per parameter: which source won, which were consulted, type, constraint data; `--explain-path`. |
| 12 | NF | Structured errors and exit codes | `--error-format json` writes one JSON error line on stderr; exit codes 2 (usage), 3 (schema), 4 (resolution), 5 (store). |
| 13 | F | Value interpolation | A default may reference other parameters as `${group.name}`; cycle and unknown-reference errors. |
| 14 | INC | Stale derived values in watch mode | A parameter derived from another must be recomputed, and its event written, when the referenced value changes. *Rewrites 13.* |
| 15 | CR | Shared store keys | Several parameters may declare the same store key (it was a schema error); a watch update fans out in schema order. *Rewrites 2, 3, 4.* |
| 16 | CR | Complete error reports | Every error carries all the members that identify it (path, field, key, flag, value). Added on the product owner's request. *Rewrites 12.* |
| 17 | F | Types `size`, `url`, `hostport` | New types with normalisation, and a `schemes` constraint for `url`. *Rewrites 3.* |
| 18 | F | Richer arg matching | `--name value`, `--name` / `--no-name` for booleans, dotted paths, `--strict-args`, `arg-aliases`. *Rewrites 1.* |
| 19 | CR | Number and boolean literals | Floats print in shortest form (no longer six decimals), eight boolean literals; `--float-precision`, `precision`. *Rewrites 1, 4, 5, 18.* |
| 20 | NF | Schema format 2 | Sources move under `sources`, constraints under `constraints`; format 1 is still read; `--migrate-schema`. |
| 21 | F | Environment sources | `--env-prefix`, `--env-file`, `--env NAME=value`, `--ignore-environment`, `--env-fallback`. |
| 22 | INC | Deleted secondary keys | A secondary key reported `missing` no longer keeps its last value: the parameter falls back to its base value. *Rewrites 4, 14.* |
| 23 | CR | List and map parsing | Segments are trimmed, a JSON form is accepted, list `choices` apply per element; `--legacy-lists`. *Rewrites 5, 8, 18.* |
| 24 | F | `--check` | Validate a schema without resolving it and report every schema error as a JSON report. |
| 25 | NF | Store traffic | Secondary keys are fetched in batches of 100; `--store-timeout`, `--store-retries`. *Rewrites 4, 15.* |

As written (2026-11-25): 19 tickets instead of 18. Three roadmap tickets were replaced because they had no reference
change or could not occur (redaction leak → stale derived values; prefix collisions → deleted secondary keys; large
schemas → store traffic), and "Complete error reports" was added. Tickets below the size band received related
capabilities. Contracts and decisions: `docs/long/cfgpipe-contracts.md`.

## 2. execution_server — HTTP job execution service (upstream tickets 1–6)

Today: `POST /v1/execute` with files, stdin, timeouts, tracked output files, structured input files, command chains,
result cache, persistent environments with concurrency modes; `GET /v1/stats/execution`.

| # | type | ticket | summary |
|---|---|---|---|
| 7 | F | Environment management | `GET /v1/environment` (list), `GET /v1/environment/{name}`, `DELETE` (409 while in use). |
| 8 | CR | `environment` optional again | A run without `environment` executes in a throwaway directory, as before ticket 6 (it was a 400). *Rewrites 6.* |
| 9 | F | Output limits | `max_output_bytes` truncates stdout and stderr, with `stdout_truncated` / `stderr_truncated` flags, per command in chains. |
| 10 | F | Per-command `env` and `cwd` | A chain command may add environment variables and run in a sub-directory of the working directory. |
| 11 | NF | `when` replaces `required` | Commands take `when: on_success | on_failure | always`; `required: true` stays accepted as an alias of `always`, reported in a `warnings` array. |
| 12 | F | Execution history | `GET /v1/executions/{id}` and a paginated `GET /v1/executions`, filterable by environment and exit status. |
| 13 | INC | Paths escaping the working directory | `../`, absolute paths and escaping globs in `files`, `track` and environment files must be rejected with a 400 on every endpoint. |
| 14 | F | Cache management | `--cache-size` (least-recently-used eviction), `GET /v1/cache` (entries, sizes), `DELETE /v1/cache`. |
| 15 | CR | Timeout exit code | A timed-out command reports exit code 124, the shell convention (it was −1); chains and stats follow. *Rewrites 1, 4.* |
| 16 | F | Environment files API | `PATCH /v1/environment/{name}` (add, replace, delete files) and `GET /v1/environment/{name}/files?glob=`. |
| 17 | INC | Stale cache hits on environments | A cached result must not be returned when the environment's state has changed since; cache key and commit rules per concurrency mode. |
| 18 | CR | CSV/TSV column order | Structured CSV/TSV files keep first-seen column order (columns were sorted lexicographically). *Rewrites 3.* |
| 19 | F | Asynchronous executions | `"async": true` returns 202 with an id; `GET /v1/executions/{id}` gives the state and the result; `DELETE` cancels. |
| 20 | CR | Stats count cached runs | `ran` now counts every 201 response and a new `executed` counts real runs (cached runs were excluded). *Rewrites 5.* |
| 21 | F | Bearer-token authentication | `--auth-token`: every endpoint except `GET /healthz` requires the token (401 otherwise). |
| 22 | NF | `--state-dir` persistence | Environments, history and stats survive a server restart; state written by the previous layout is still loaded. |
| 23 | F | Binary tracked files | Tracked files that are not valid UTF-8 are returned base64-encoded with an `encoding` marker; `track_max_bytes` per file. |
| 24 | NF | Request limits and scale | `--max-body-bytes` (413); a run with 10,000 input files and 2,000 tracked files completes correctly. |

## 3. mvvault — versioned media-metadata archive (upstream tickets 1–6)

Today: `init`, `sync` (history of tracked fields, removals, downloads), three catalog versions with `migrate`,
`digest`, a browser viewer (`serve`) with detail pages, charts and annotations.

| # | type | ticket | summary |
|---|---|---|---|
| 7 | F | `export` | `export <name> --format json|csv`: current value of every field per entry, for any catalog version. |
| 8 | F | `digest --since` and `--json` | Restrict the digest to changes after a timestamp; machine-readable output. |
| 9 | CR | Timestamped backups | Each write saves the previous catalog to `backups/catalog-<timestamp>.json` and keeps the last 5; `catalog.bak` is no longer written. *Rewrites 1, 2, 6.* |
| 10 | F | `restore` | `restore <name> [--backup <file>]`: put a backup back as the catalog (the current one is backed up first); `backups` lists them. |
| 11 | F | Annotations from the CLI | `annotate add|list|rm` with the viewer's timecode grammar and auto-migration rules. |
| 12 | INC | Entry ids that contain each other | With ids `ep1` and `ep10`, "filename contains the id" picks the wrong media or preview: downloads, listing, detail page and static routes must match the exact id. |
| 13 | CR | `likes: null` means unknown | A source `null` after the first observation no longer creates a history entry (it was an ordinary value). *Rewrites 1.* |
| 14 | F | JSON API | `/api/catalog/<name>`, `/<category>`, `/<category>/<id>`: the viewer's data as JSON, version-aware. |
| 15 | NF | Catalog version 4 | Adds a `shorts` category and a root `settings` object; v1–v3 are still read; `migrate` and auto-migration go to v4. |
| 16 | F | `sync --dry-run` | Report what a sync would add, remove, update and download, without writing anything. |
| 17 | CR | New platform URL for v1 vaults | The v1 source derivation becomes `https://archive.example.org/c/<source_id>`, everywhere it is used (sync, digest, detail links, migration). *Rewrites 2, 3, 5.* |
| 18 | F | `verify` | Check that catalog, media and previews agree (orphan files, missing downloads, malformed entries); exit code; `--fix` removes orphans. |
| 19 | F | Search | `search <name> <text> [--field] [--category]` on current titles and descriptions, and `?q=` in the viewer listing. |
| 20 | INC | `published` values with time zones | Source values such as `…+02:00` or `…Z` are mis-ordered: normalize to UTC for ordering, storage, the digest and charts. |
| 21 | CR | Removed entries hidden by default | Category listings (viewer and API) hide removed entries unless `?removed=1` (they were listed with an indicator). *Rewrites 4.* |
| 22 | F | Tags | User tags on entries (`tag add|rm`), stored in the catalog, shown and filterable in listings, exported. |
| 23 | NF | `sync --only` | `--only=metadata|downloads` replaces `--skip-download` / `--skip-metadata`, which stay as aliases with a warning on stderr. |
| 24 | NF | Large vaults | A 20,000-entry vault syncs, digests and lists correctly; viewer listings are paginated (`?page=`). |

## 4. log_query — query language over NDJSON logs (upstream tickets 1–5)

Today: `SELECT … FROM … WHERE`, `GROUP BY` with aggregates, joins (`CONFLATE … UPON`), canonical labels (`GLOSS`),
nested and correlated subqueries (`POCKET`, `BEHOLDS`, `AMONGST`, `UPTREE`).

| # | type | ticket | summary |
|---|---|---|---|
| 6 | F | `ORDER BY` | Several keys, `ASC`/`DESC`, defined ordering across types and nulls, stable. |
| 7 | F | `LIMIT` / `OFFSET` | Applied after ordering, also inside subqueries. |
| 8 | CR | Grouped output order | Groups are emitted sorted by their keys unless `ORDER BY` says otherwise (it was first-encountered order). *Rewrites 2.* |
| 9 | F | `HAVING` | Filter groups on aggregates and group keys. |
| 10 | F | Scalar functions | `LOWER`, `UPPER`, `LENGTH`, `COALESCE` in `SELECT`, `WHERE` and `UPON`. |
| 11 | F | Arithmetic expressions | `+ - * /` with parentheses in `SELECT` items and predicates; null propagation; default output keys. |
| 12 | INC | Number semantics | `1` vs `1.0`, integers above 2^53 and `-0` must behave consistently in comparisons, group keys, `UNIQUE`, joins and `AMONGST`. |
| 13 | F | `IN`, `BETWEEN`, `IS [NOT] NULL` | Literal lists and ranges; `IS NULL` covers missing fields. |
| 14 | CR | Default aggregate names | Without `AS`, an aggregate's key becomes snake case (`sum_bytes`, `count`) instead of the canonical call (`SUM(bytes)`). *Rewrites 2, 3.* |
| 15 | F | `LIKE` and `MATCHES` | SQL wildcards and regular expressions on strings; invalid patterns are `E_SEMANTIC`. |
| 16 | F | `DISTINCT` | `SELECT DISTINCT` and `COUNT(DISTINCT x)`, with deep equality. |
| 17 | NF | Error positions | `E_PARSE` and `E_SEMANTIC` errors carry `position` (line, column) and the offending token. |
| 18 | CR | `SELECT *` with joins | A bare `*` with `CONFLATE` now expands every alias (it was `E_SEMANTIC`). *Rewrites 3.* |
| 19 | F | Output formats | `--format json|ndjson|csv` (CSV with a deterministic header and quoting). |
| 20 | CR | Nulls do not join | In `UPON`, `null = null` no longer matches (it did, unlike SQL); `PRESERVING` flavours keep such rows as unmatched. *Rewrites 3, 4.* |
| 21 | INC | Field names that are keywords | Fields or aliases named `from`, `select`, `CANON`, `UPTREE`… must be usable through back-quoted identifiers, in every clause. |
| 22 | F | Query parameters | `--param name=value` and `:name` placeholders, typed as JSON literals. |
| 23 | NF | Compressed and piped inputs | A `.gz` source is read transparently and `-` reads standard input; I/O errors keep the `E_IO` contract. |
| 24 | NF | Large inputs | 300,000 rows: aggregation in one pass and joins without a quadratic scan. |

## 5. etl_pipeline — pipeline DSL (upstream tickets 1–5)

Today: normalize or execute a JSON pipeline (`select`, `filter`, `map`, `rename`, `limit`), an expression language,
`branch`, reusable `defs` with `call`, a namespaced `library` with `compose`.

| # | type | ticket | summary |
|---|---|---|---|
| 6 | F | `sort` | Several keys, ascending or descending, nulls last, stable. |
| 7 | F | `drop` and `dedupe` | Remove columns; remove duplicate rows on given keys (first occurrence kept). |
| 8 | CR | Division by zero is an error | It raises `EXECUTION_FAILED` with the step path (it returned `null`). *Rewrites 2.* |
| 9 | F | `aggregate` | `group_by` with `sum`, `count`, `min`, `max`, `avg`; groups in first-seen order. |
| 10 | F | String functions | `lower`, `upper`, `len`, `concat`, `contains` in expressions. |
| 11 | INC | Parameter scoping | An inner `call` must see only its own `params`; `params` inside a `branch` condition and in inline `compose` steps must resolve as specified. |
| 12 | F | Declared parameters | A definition may declare its `params` with defaults and required names; a missing one is `MISSING_PARAM`. |
| 13 | CR | Unmatched rows pass through | In a `branch` with no `otherwise`, unmatched rows are kept unchanged (they were dropped); `"unmatched": "drop"` restores the old behaviour. *Rewrites 3.* |
| 14 | F | `join` | Join with a named dataset from a top-level `datasets` object (inner or left, on equal keys). |
| 15 | NF | Per-step metrics | `metrics.steps[]` gives rows in and out for each step, including nested ones, with their paths. |
| 16 | F | `cast` and `fill` | Convert a column to a type (failures are `EXECUTION_FAILED`); replace nulls by a value. |
| 17 | CR | Rename collisions are errors | Renaming onto an existing column, or two sources onto one target, is `MALFORMED_STEP` (the later one silently won). *Rewrites 2.* |
| 18 | F | `assert` | A row-level condition; the first failing row gives `ASSERTION_FAILED` with the step path and the row index. |
| 19 | F | `--explain` | Print the fully expanded step tree (calls and library references resolved, parameters bound) without executing. |
| 20 | CR | Branches keep row order | The default merge strategy becomes `interleave` (original row order); `concat` stays available. *Rewrites 3.* |
| 21 | INC | Error paths in nested pipelines | Paths must be exact through `compose`, `library`, `defs` and branches, and the reported error deterministic when several rows fail. |
| 22 | F | Constants | A top-level `vars` object, read as `vars.name` in expressions; `vars` becomes reserved like `params`. |
| 23 | NF | Request format 2 | `version: 2`: top-level `steps`, and `defs` as the `local` library namespace; format 1 is still accepted; `--upgrade` prints the request in format 2. |
| 24 | NF | Large datasets | 200,000 rows through 50 steps: expressions parsed once, no per-row re-validation. |

## 6. file_backup — backup scheduler CLI (upstream tickets 1–4)

Today: a YAML schedule (daily, weekly, once) simulated over a time window, exclusion globs, strategies `full`,
`pack` (tar archives) and `verify`, destinations with incremental backups for files and packs, JSON Lines events.

| # | type | ticket | summary |
|---|---|---|---|
| 5 | F | `include` patterns | An allow-list evaluated before `exclude`; files outside it emit `FILE_EXCLUDED` with the reason. |
| 6 | F | `monthly` and `interval` schedules | `monthly` on a day of the month (short months handled) and `interval` (`every: 6h`) from an anchor time. |
| 7 | CR | Gitignore-style exclusion | The **last** matching rule decides and `!pattern` re-includes (the first match used to win). *Rewrites 1.* |
| 8 | F | Run selection and summary | `--job <id>` and `--tags` filters; a final `RUN_COMPLETED` event with totals. |
| 9 | F | Mirror mode | `mirror: true` removes from the destination the files that left the source (`FILE_REMOVED`), for `full`. |
| 10 | INC | Daylight-saving time | Local times that do not exist or occur twice must trigger exactly once, with the right offset in `now_local`, for every schedule kind. |
| 11 | F | `--dry-run` | Emit the events a run would produce, without writing to the destination, for every strategy. |
| 12 | CR | `verify` compares with the destination | `FILE_VERIFIED` only when the backup matches; otherwise `FILE_VERIFY_FAILED` (missing or mismatch), and the job reports the failures (it used to hash the source only). *Rewrites 2, 3.* |
| 13 | F | Manifest | Each job writes `manifest.json` (path, size, checksum, time); incremental runs use it instead of re-hashing the destination. |
| 14 | NF | Destination layout 2 | Files move under `<job>/data/` next to the manifest; a layout-1 destination is migrated on first use (`DEST_MIGRATED`). |
| 15 | F | Restore | `--restore <job> --target <dir>` rebuilds a job's files from a `full` or `pack` destination, with events and checksum checks. |
| 16 | F | Compressed packs | `compression: gzip` writes deterministic `pack-N.tar.gz`; incremental loading reads both forms. |
| 17 | CR | Stable packs | Unchanged packs are left alone and changed or new files go to new packs; emptied packs are deleted (packs used to be rebuilt from scratch). *Rewrites 4.* |
| 18 | F | Size filters | `min_file_size` / `max_file_size` with units; excluded files report the rule. |
| 19 | INC | Symbolic links and odd files | Link loops, links leaving the mount and unreadable files must give deterministic events, never a crash or a copy from outside the mount. |
| 20 | F | Job dependencies and failures | `after: [job]` orders jobs; a failed job emits `JOB_FAILED`, and its dependents `JOB_SKIPPED`. |
| 21 | CR | Event schema 2 | Every event carries `ts`; the `hash` field of the "unchanged" events is renamed `checksum`, like everywhere else. *Rewrites 3, 4.* |
| 22 | F | Run state | `--state <file>` remembers what ran, so `once` and `interval` jobs are not run again (`JOB_ALREADY_RAN`). |
| 23 | NF | Human-readable sizes | `max_pack_size: "1MiB"` replaces `max_pack_bytes`, which stays accepted and emits a `DEPRECATION` event. |
| 24 | NF | Large trees | 50,000 files and 2,000 packs: streaming checksums, one pass over the destination. |

---

## Points to decide during the review

1. **Change requests are 22 % of the new tickets**, a little under the 25 % of the design. Raising it means turning
   one feature per problem into a change request.
2. **Tickets likely to be split or merged** when their reference change is written: cfgpipe 13 and 19,
   execution_server 19 and 22, mvvault 15, log_query 11, etl_pipeline 14, file_backup 13–14 and 17. The size band
   (70–150 lines) is checked on the reference solution; the roadmap is corrected before the freeze.
3. **Tickets that need care to stay deterministic**: execution_server 19 (asynchronous runs, polled) and 22 (server
   restart inside a test), cfgpipe 15 and 21 (watch mode against mock stores), file_backup 10 (time zones). Each is
   feasible with the upstream test fixtures, but they are the first to drop if calibration shows flakiness.
4. **Retired tests**: each change request retires the hidden tests of the old behaviour only. If a change request
   would retire most of an earlier ticket's tests, it is narrowed (this ruled out "execute by default" for
   etl_pipeline, which would have retired all of ticket 1).
