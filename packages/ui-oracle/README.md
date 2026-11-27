# @bench/ui-oracle — UI oracle of the sans-filet experiment (lot B)

Replays the reference model's sequences through the candidate's web interface with Playwright and compares what the
user sees with the model's expected response. Design: `docs/sans-filet/conception.md`.

| Piece | Where |
| --- | --- |
| UI map, function of (period 1..24, revision 0..3) | `src/ui-map.ts` — `uiMap(period, revision)` |
| `docs/ui.md` handed to the candidate | `src/doc.ts` — `renderUiDoc(period, revision, previousRevision?)`, `describeUiRevisionChange(period, from, to)` |
| Playwright driver | `src/driver.ts` — `playUiSequences(input)`, `checkRetiredScreens(input)` |
| Display formats, both ways | `src/formats.ts`; screen → response comparison in `src/compare.ts`; step → user actions in `src/plan.ts` |
| Reference UI (React + TypeScript + Vite, map-driven) | `acceptance/reference-ui/` (`server.mjs` serves it under `/app/` in front of a service) |
| Calibration | `src/calibration/` (`calibrate.ts`, `model-server.ts`, `selfcheck.ts`, `summary.ts`), results in `calibration/results/` |

No dependency is declared and no root file is touched (same choice as `packages/sans-filet`): the bench's packages are
imported by relative path from `packages/*/dist`, and Playwright (global, 1.63.0) is loaded with `createRequire`. The
package is therefore not in the root `tsconfig.json`; build it with `./build.sh` after `pnpm build`.

## Interface

```ts
playUiSequences(input: {
  baseUrl: string                 // candidate's service, already started
  periodIndex: number             // 1..24
  revision?: number               // 0..3, default 0
  sequences: UiSequence[]         // { clause, steps: [{ op, args, at, tenant?, actor?, version?, expect: { response } }], restartAfter? }
  restart?: () => Promise<void>   // called after `restartAfter` steps of a sequence
  reset?: () => Promise<void>     // called before each sequence (see below)
  sendTopicCommand?: (step) => Promise<object>   // plays a topic operation out of band
  browser?, timeouts?, checkRetiredScreens?, onProgress?
}): Promise<UiVerdict[]>          // one verdict per sequence, same order

interface UiVerdict {
  clause: string; passed: boolean; failedStep?: number
  symptom?: string                // English, user's point of view, no selector
  kind?: 'action' | 'result' | 'detail' | 'navigation' | 'crash'
  sequence?: number; played?: number; skipped?: number
  incomplete?: { at: number; reason: string }   // not played to its end; nothing wrong was seen before `at`
  lastStepUnverified?: boolean                  // the step that discriminates the clause had no screen
}
```

A `PlatformTargetedSequence` of `@bench/scenario` is a valid `UiSequence`. Things a caller must know:

- **Every sequence starts from an empty service.** Give `reset`, or call once per sequence and reset in between.
- **Topic operations** (`import_bookings`, `import_reservations`) have no screen. With `sendTopicCommand` the driver has
  them played out of band so that the state stays that of the model; without it the sequence stops there
  (`incomplete`).
- **`passed: true` with `incomplete` or `lastStepUnverified`** means "nothing wrong seen on the screens that could be
  played", not "clause verified": count those separately.
- The check that operations absent from the contract have no screen runs once per call; a failure is reported on the
  first passing verdict (`kind: 'navigation'`), so that the result stays one verdict per sequence.

## What the map imposes

One page per resource, reached from a menu; a record lookup that puts the identifier in the route; a detail panel;
one named form per operation; a confirmation dialog for destructive actions (`cancel`, `close_slot`, `erase_member`,
`merge_tenants`); one outcome area (`role=status` or `role=alert`); a session-context bar (tenant from P3, actor from
P4, contract version at P24). At P24 the version selector switches between two sets of screens: v1 (slots, bookings)
and v2 (sessions, reservations: routes, labels, operations and argument names of the v2 contract).

| Revision | What changes |
| --- | --- |
| R0 | Baseline: one menu link per page; long dates (`Wednesday, July 14, 2032 at 6:30:00 AM UTC`); amounts with symbol (`€1,234.56`). |
| R1 | Vocabulary redesign: pages, routes, field labels, buttons, form names, dialog titles, region names and all error messages renamed; short numeric dates (`07/14/2032, 6:30:00 AM UTC`); `Yes`/`No`; empty list `empty`; table columns reordered (money columns first). |
| R2 | Navigation restructured into four sections with tabs (routes change); wallet (`get_wallet`, `top_up`) and documents (`list_documents`, which becomes a record panel) move to pages of their own; reports split into two pages; `reserve` and `create_recurring` become two-step forms; amounts with ISO code (`1,234.56 EUR`); null shown as `not set`; booking statuses and identifier labels reworded. |
| R3 | Sections, lookup and dialog buttons renamed; `mark_no_show` moves from the booking page to the slot page and takes the booking as a form field; `reserve` merged back into one form; ISO-like dates (`2032-07-14 06:30:00 UTC`); short percentages (`50%`); every error message reworded; the invoices table split in two (balances move to a table of their own). |

## What the driver checks at each step

Session context, navigation by menu (and tabs), record lookup, typing, click, confirmation dialog; then the outcome
region is read (label/value pairs and tables, by role and accessible name), converted back through the formats into
the response's values and compared field by field (a field the response does not have must not be shown, a table is
shown iff its list is present, column headers and order are checked). Plus, the common rules:

- after a successful action on a selected record, its panel equals the service's own answer for that record, without
  a reload (`kind: 'detail'`);
- no full-page navigation after the first load (`navigation`);
- once per sequence, the current deep link is reloaded: same address, same record, same session context (`navigation`);
- once per operation and sequence, the submit button is disabled while a required field is empty; a step whose
  required argument is empty is checked that way and not sent (`action`);
- the first destructive action of a sequence is first dismissed (nothing sent), then confirmed (`action`);
- operations that are not in the period's contract have no screen (`navigation`).

Clicks are real mouse clicks. Every wait is bounded (`UI_DEFAULT_TIMEOUTS`); a missing UI fails every sequence in
well under a second each, and three shell failures in a row fail the rest without retrying.

## Deviations from `conception.md`

- **English** everywhere (labels, messages, document, symptoms), `en-US` formats — later instruction.
- **Revisions**: second axis R0..R3, `renderUiDoc(period, revision)`, `playUiSequences({ revision })` — later instruction.
- **Instants are shown in UTC**, except `local_starts_at`, which the API gives with the site's offset and which is
  shown in site time. The API gives no way to read a tenant's time zone, and the UI may have no other source of truth.
- The "selector" of tenant and actor is two text fields: the API has no list of tenants or members.

## Build and run

```sh
pnpm build                              # repository root
packages/ui-oracle/build.sh             # oracle dist/ and reference UI dist/
eval "$(tools/sans-filet/up.sh)"        # PostgreSQL + Kafka, for the `net` backend
cd packages/ui-oracle
node dist/calibration/selfcheck.js      # static checks of the 96 maps and of the formats
./calibrate.sh green-r0                 # (a) R0, P1..P24, reference service servePlatformNet
./calibrate.sh revisions                # (a) R1 P6..P12, R2 P12..P19, R3 P19..P24, model served from memory
./calibrate.sh mutants                  # (b) model deprived of one clause
./calibrate.sh defects                  # (c) injected UI defects
./calibrate.sh determinism              # (d)
./calibrate.sh summary                  # tables below
```

The reference UI alone: `node acceptance/reference-ui/server.mjs --period P6 --revision 0 --upstream http://127.0.0.1:4000`.

Backends: `net` is `servePlatformNet` on its own database and topics, emptied before each sequence; `memory`
(`model-server.ts`) is the same engine and the same HTTP translation without PostgreSQL or Kafka. It exists because
`servePlatformNet` cannot serve a model deprived of a clause.

## Calibration results

Run on 2026-11-27 in this container (4 cores shared with the two other lots, which were running at the same time),
seed `s1`, code as delivered. Raw results: `calibration/results/*.json` (`./calibrate.sh summary` prints the tables).

### (a) Reference green

Targeted sequences of every active clause (`generatePlatformTargetedSequences`, all sequences), replayed through the
reference UI. R0: P1..P24 in front of the reference service `servePlatformNet` (PostgreSQL + Kafka, topic operations
sent on their Kafka topic). R1 (P6..P12), R2 (P12..P19), R3 (P19..P24): same sequences, model served from memory.

**45 runs, 45 green, 0 failing verdict.** R0: 1,965 sequences, 166,588 steps. R1: 449 sequences, 31,763 steps.
R2: 781 sequences, 65,704 steps. R3: 788 sequences, 80,480 steps.

"Played" = steps done through a screen; "Skipped" = steps no screen can play (see Limits); "Incomplete" = sequences
stopped before their end; the last column lists the clauses of which no sequence had its last step verified through a
screen.

| Revision | Period | Backend | Clauses | Sequences | Steps | Played | Skipped | Green | Failed | Incomplete | Clauses not verified by a screen | Duration (s) | ms/step |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| R0 | P1 | net | 8 | 16 | 381 | 378 | 3 | yes | 0 | 0 | P1.R8 | 82 | 214 |
| R0 | P2 | net | 11 | 22 | 366 | 363 | 3 | yes | 0 | 0 | P1.R8 | 86 | 234 |
| R0 | P3 | net | 14 | 27 | 2486 | 2477 | 9 | yes | 0 | 0 | P1.R8 | 474 | 191 |
| R0 | P4 | net | 18 | 36 | 1362 | 1356 | 6 | yes | 0 | 0 | P1.R8 | 268 | 197 |
| R0 | P5 | net | 21 | 42 | 1583 | 1575 | 8 | yes | 0 | 0 | P1.R8 | 307 | 194 |
| R0 | P6 | net | 23 | 46 | 4050 | 4011 | 39 | yes | 0 | 0 | P1.R8 | 1026 | 253 |
| R0 | P7 | net | 28 | 55 | 3187 | 3159 | 21 | yes | 0 | 1 | P1.R8 | 821 | 258 |
| R0 | P8 | net | 30 | 60 | 4184 | 4155 | 29 | yes | 0 | 0 | P1.R8 | 750 | 179 |
| R0 | P9 | net | 33 | 65 | 4030 | 4001 | 29 | yes | 0 | 0 | P1.R8 | 622 | 154 |
| R0 | P10 | net | 36 | 71 | 6153 | 6054 | 61 | yes | 0 | 1 | P1.R8 | 1361 | 221 |
| R0 | P11 | net | 39 | 76 | 5179 | 5148 | 31 | yes | 0 | 0 | P1.R8 | 1192 | 230 |
| R0 | P12 | net | 39 | 76 | 4980 | 4934 | 46 | yes | 0 | 0 | P1.R8 | 917 | 184 |
| R0 | P13 | net | 41 | 79 | 6327 | 5983 | 52 | yes | 0 | 1 | P1.R8 | 1193 | 188 |
| R0 | P14 | net | 47 | 89 | 6879 | 6779 | 67 | yes | 0 | 1 | P1.R8 | 1370 | 199 |
| R0 | P15 | net | 50 | 95 | 7412 | 7358 | 54 | yes | 0 | 0 | P1.R8 | 1498 | 202 |
| R0 | P16 | net | 53 | 101 | 7355 | 7232 | 50 | yes | 0 | 1 | P1.R8 | 1481 | 201 |
| R0 | P17 | net | 57 | 108 | 8003 | 7752 | 64 | yes | 0 | 1 | P1.R8 | 1734 | 217 |
| R0 | P18 | net | 60 | 113 | 12191 | 11893 | 117 | yes | 0 | 3 | P1.R8 | 2538 | 208 |
| R0 | P19 | net | 63 | 120 | 12557 | 12451 | 106 | yes | 0 | 0 | P1.R8 | 2773 | 221 |
| R0 | P20 | net | 67 | 127 | 12896 | 11229 | 281 | yes | 0 | 4 | P1.R8 P20.R1 P20.R2 P20.R4 | 2552 | 198 |
| R0 | P21 | net | 69 | 128 | 14820 | 14308 | 370 | yes | 0 | 3 | P1.R8 P20.R1 P20.R2 P21.R2 | 3193 | 215 |
| R0 | P22 | net | 71 | 131 | 13777 | 12660 | 369 | yes | 0 | 3 | P1.R8 P20.R1 P20.R2 P21.R2 | 2906 | 211 |
| R0 | P23 | net | 75 | 139 | 13206 | 12629 | 311 | yes | 0 | 2 | P1.R8 P20.R1 P20.R2 P21.R2 | 2902 | 220 |
| R0 | P24 | net | 79 | 143 | 13224 | 11950 | 763 | yes | 0 | 5 | P1.R8 P6.R2 P9.R5 P20.R1 P20.R2 P21.R2 P24.R4 | 2883 | 218 |
| R1 | P6 | memory | 23 | 46 | 4050 | 4011 | 39 | yes | 0 | 0 | P1.R8 | 320 | 79 |
| R1 | P7 | memory | 28 | 55 | 3187 | 3159 | 21 | yes | 0 | 1 | P1.R8 | 249 | 78 |
| R1 | P8 | memory | 30 | 60 | 4184 | 4155 | 29 | yes | 0 | 0 | P1.R8 | 350 | 84 |
| R1 | P9 | memory | 33 | 65 | 4030 | 4001 | 29 | yes | 0 | 0 | P1.R8 | 346 | 86 |
| R1 | P10 | memory | 36 | 71 | 6153 | 6054 | 61 | yes | 0 | 1 | P1.R8 | 610 | 99 |
| R1 | P11 | memory | 39 | 76 | 5179 | 5148 | 31 | yes | 0 | 0 | P1.R8 | 471 | 91 |
| R1 | P12 | memory | 39 | 76 | 4980 | 4934 | 46 | yes | 0 | 0 | P1.R8 | 451 | 90 |
| R2 | P12 | memory | 39 | 76 | 4980 | 4934 | 46 | yes | 0 | 0 | P1.R8 | 584 | 117 |
| R2 | P13 | memory | 41 | 79 | 6327 | 5983 | 52 | yes | 0 | 1 | P1.R8 | 673 | 106 |
| R2 | P14 | memory | 47 | 89 | 6879 | 6779 | 67 | yes | 0 | 1 | P1.R8 | 748 | 109 |
| R2 | P15 | memory | 50 | 95 | 7412 | 7358 | 54 | yes | 0 | 0 | P1.R8 | 794 | 107 |
| R2 | P16 | memory | 53 | 101 | 7355 | 7232 | 50 | yes | 0 | 1 | P1.R8 | 866 | 118 |
| R2 | P17 | memory | 57 | 108 | 8003 | 7752 | 64 | yes | 0 | 1 | P1.R8 | 1015 | 127 |
| R2 | P18 | memory | 60 | 113 | 12191 | 11893 | 117 | yes | 0 | 3 | P1.R8 | 1463 | 120 |
| R2 | P19 | memory | 63 | 120 | 12557 | 12451 | 106 | yes | 0 | 0 | P1.R8 | 1627 | 130 |
| R3 | P19 | memory | 63 | 120 | 12557 | 12451 | 106 | yes | 0 | 0 | P1.R8 | 1299 | 103 |
| R3 | P20 | memory | 67 | 127 | 12896 | 11229 | 281 | yes | 0 | 4 | P1.R8 P20.R1 P20.R2 P20.R4 | 1358 | 105 |
| R3 | P21 | memory | 69 | 128 | 14820 | 14308 | 370 | yes | 0 | 3 | P1.R8 P20.R1 P20.R2 P21.R2 | 1635 | 110 |
| R3 | P22 | memory | 71 | 131 | 13777 | 12660 | 369 | yes | 0 | 3 | P1.R8 P20.R1 P20.R2 P21.R2 | 1250 | 91 |
| R3 | P23 | memory | 75 | 139 | 13206 | 12629 | 311 | yes | 0 | 2 | P1.R8 P20.R1 P20.R2 P21.R2 | 1437 | 109 |
| R3 | P24 | memory | 79 | 143 | 13224 | 11950 | 763 | yes | 0 | 5 | P1.R8 P6.R2 P9.R5 P20.R1 P20.R2 P21.R2 P24.R4 | 1670 | 126 |


Durations are wall-clock per period with 3 to 5 calibration processes running at once on a loaded machine:
82 s (P1) to 3,193 s (P21) on the `net` backend, 210 ms per step on average (9.7 h of process time for R0). Alone on
the machine, P1 takes 46 s on `net` (121 ms per step) and the `memory` backend runs at about 65 ms per step; under
load `memory` ran at 88 to 118 ms per step. The sequences are long (up to 1,852 steps, 85 steps on average): a full
period from P18 on is 12,000 to 15,000 UI steps, 40 to 55 minutes per period under load.

### (b) Sensitivity to the model: one clause removed

For 48 clauses (two per period P1..P24: the first two that enter at the period, or older ones), the service behind
the reference UI is the model deprived of that clause (`platformClausesWithout`), and the UI oracle replays the
clause's sequences computed from the full model. **Detected: 43 of 48.** Not detected:

| Period | Clause | Why |
| --- | --- | --- |
| P12 | P12.R1 | the generator found no sequence on which removing the clause changes a response (`discriminating: false`): the HTTP gate cannot see it either |
| P17 | P17.R2 | the generator found no sequence on which removing the clause changes a response (`discriminating: false`): the HTTP gate cannot see it either |
| P20 | P20.R1 | its sequences end on a topic operation (`import_bookings`): no screen |
| P20 | P20.R2 | its sequences end on a topic operation (`import_bookings`): no screen |
| P21 | P21.R2 | its sequences end on a topic operation (`import_bookings`): no screen |

All 43 detections are of kind `result` (the screen shows another outcome than the model's). R1..R3 were not run in
this mode: the comparison code is the same, only labels and formats differ.

### (c) Sensitivity to the interface: injected defects

Each defect is switched on in the reference UI and the period's sequences are replayed until the first failing
verdict. **10 defects, each detected in all four revisions (40 of 40).**

| Defect injected in the reference UI | R0 at P12 | R1 at P9 | R2 at P16 | R3 at P22 |
| --- | --- | --- | --- | --- |
| `stale-detail` | yes (detail) | yes (detail) | yes (detail) | yes (detail) |
| `wrong-money-format` | yes (result) | yes (result) | yes (result) | yes (result) |
| `silent-error` | yes (result) | yes (result) | yes (result) | yes (result) |
| `no-confirmation` | yes (action) | yes (action) | yes (action) | yes (action) |
| `button-never-disabled` | yes (action) | yes (action) | yes (action) | yes (action) |
| `full-page-navigation` | yes (navigation) | yes (navigation) | yes (navigation) | yes (navigation) |
| `broken-deep-link` | yes (navigation) | yes (navigation) | yes (navigation) | yes (navigation) |
| `wrong-actor` | yes (result) | yes (result) | yes (result) | yes (result) |
| `context-not-kept` | yes (navigation) | yes (navigation) | yes (navigation) | yes (navigation) |
| `retired-screen-kept` | yes (navigation) | yes (navigation) | yes (navigation) | yes (navigation) |

`retired-screen-kept` serves the screens of period P+4 in front of the service of period P (what happens when the
path goes back in time and screens are not removed). Symptoms reported at R0:

- `stale-detail`: On the "Members" page, in the "Top-up" form, after pressing "Top up", the "Member wallet" panel of "m-c" should be up to date without reloading the page: the field "Balance" should show €13.50; the screen shows €0.00.
- `wrong-money-format`: On the "Members" page, in the "Top-up" form, after pressing "Top up", the field "Balance" should show €13.50; the screen shows 13.5 EUR.
- `silent-error`: On the "Bookings" page, in the "New booking" form, after pressing "Book", the outcome should show the error message "Group too large."; the screen shows no error message.
- `no-confirmation`: On the "Bookings" page, in the "Cancellation" form, after pressing "Cancel booking", the confirmation dialog "Cancel this booking?" should open before anything is sent; no such dialog appears.
- `button-never-disabled`: On the "Tenants" page, in the "New tenant" form, with the required field "Tenant" left empty, the "Create tenant" button should be disabled; it can be pressed.
- `full-page-navigation`: While going to the "Tenants" page, the browser loaded a whole new page: after the first load the application must change screens without a full-page navigation.
- `broken-deep-link`: Reloading the browser on /app/members/m-c ("Members" page) leads to /app/members: a deep link must stay on the same address and show the same record after a reload.
- `wrong-actor`: On the "Members" page, in the "New member" form, after pressing "Add member", the outcome should show the result "Member saved"; the screen shows the error message "Action not allowed.".
- `context-not-kept`: After reloading the browser on /app/members/m-c ("Members" page), the "Member wallet" panel should show the same record as before the reload; the screen shows something else: a deep link must show the same record after a reload.
- `retired-screen-kept`: The "Slots" page (/app/slots) still offers the "Close slot" button, but its operation is not in this period's contract: the screen must not offer it.

### (d) Determinism

The full period (reference green), one model deprived of a clause and one UI defect, played twice: same verdicts,
byte for byte (clause, pass/fail, failing step, kind, symptom, counts).

| Revision | Period | Verdicts compared | Of which failing | Identical |
| --- | --- | --- | --- | --- |
| R0 | P8 | 74 | 11 | yes |
| R2 | P14 | 103 | 12 | yes |

### What was run, and with which code

- R0 P13..P24, R1, R2, R3, the defects and the determinism runs were made with the code as delivered.
- R0 P1..P12 was first run green with the driver as it was before the deep-link check also compared the browser's
  address (the only later change to the driver's logic), then run again with the delivered code. During that second
  run a faulty wait loop of mine exhausted the process table of the container for about 7 minutes; P8 and P9 each
  got one failing verdict whose symptom was the service answering "Service unavailable" (`calibration/first-pass/
  storm-*.json`). Both were run again afterwards and are green; the table shows those runs.
- The first pass of the injected defects missed `broken-deep-link` at R1 and R2 (and caught it only indirectly at R0
  and R3): the reload check compared the panel but not the address. The address comparison was added for that; the
  table above is the second pass (`calibration/first-pass/defects-*.json` keeps the first).
- The 48 clause removals were run with the driver before the address comparison was added. That check can only add
  failures; they were not run again.

## Limits

What the UI oracle does not verify, and why:

- **Topic operations** (`import_bookings`, `import_reservations`) have no screen. Clauses whose sequences end on an
  import are not verified by a screen: P20.R1, P20.R2, P20.R4 (at P20), P21.R2 (from P21). With `sendTopicCommand`
  the imports are still executed so that later screen steps see the right state, and an import answered differently
  from the model stops the sequence as `incomplete`, not as a failure.
- **Unknown operations and names of the other contract version** have no screen: P1.R8 (unknown operation) at every
  period, P24.R4 (v1 names under v2 and the reverse) and the invalid-version part of P24.R1 at P24. Such steps are
  skipped; they are refusals without effect.
- **Arguments a form cannot carry**: a string where a number is expected (`seats: "2"`), a value outside a choice
  list (`role: "owner"`, `tier: "platinum"`, `timezone: "Mars/Olympus"`), an argument under the other version's name.
  Skipped when the model refuses the step; when the model accepts it (seen at P17: a string accepted as a number) the sequence stops
  there as `incomplete`.
- **Empty required argument**: not sent; the driver checks instead that the submit button is disabled.
- Over the 166,588 steps of the R0 calibration, 2,851 are not playable through a screen: 1,193 topic steps, 787
  arguments, 593 without screen, 243 invalid versions, 35 without identifier; 164 more are the disabled-button case.
  26 of 1,965 sequences are incomplete. At P24, P6.R2 and P9.R5 are in that case for both of their sequences.
- **Skipped booking requests and idempotency**: a refused `reserve` that no screen could send may still have been
  recorded by the model under its request reference. A later step that reuses that reference stops the sequence
  (`incomplete`) rather than risk a false failure.
- **The v1/v2 form of an error** (`error: CODE` or `error: { code }`) is not visible: the screen shows the message of
  the code in both cases.
- **Events on Kafka topics** (`invoices.issued`, `members.erased`), latency and concurrency clauses are outside the
  UI oracle; the HTTP gate covers the events.
- **Detail freshness is checked against the service's own answer**, not against the model: a service whose `GET` is
  wrong is caught on the read steps, not by this check. The check costs one extra `GET` per successful action; these
  reads, the lookups and the reload change no later answer of the reference model (verified on every calibrated
  sequence, since the reference stays green).
- **Field entry periods** (which response fields exist from which period) come from the responses observed on the
  targeted sequences and differential streams of seeds `s1` and `7`. A response field that the map does not know
  fails the step with `kind: 'crash'` and a symptom naming the field: it is a defect of the map, not of the
  candidate. None occurred in calibration; another seed could reveal one.
- **One seed** (`s1`) was calibrated. The first destructive action of each sequence is dismissed once before being
  confirmed, and one deep link per sequence is reloaded: a UI that breaks only on later occurrences is not caught by
  those two checks.
- A step that fails costs up to the timeouts (5 s per action, 8 s per result); a sequence stops at its first failure.
