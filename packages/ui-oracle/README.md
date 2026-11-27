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

RESULTS
