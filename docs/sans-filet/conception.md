# "No-net" experiment — design and interfaces

Working reference for the build. The protocol is `PROTOCOLE.md` at the root.
This file fixes what the work packages share; each documents the rest in its
own directory. Directory names (`sans-filet`) will be renamed at the end.

## Rules for everyone

- Everything is in English: code, comments, READMEs, and every text an agent
  reads (requests, tickets, screen specification, reports, prompts).
- This experiment is added to the F-PLATFORM-NET bench without modifying it.
  Do not touch `acceptance/reference*`, `packages/oracle`, `packages/scenario`
  or the clauses: their calibration fingerprint must stay valid. English text
  for the scenario comes from the overlay package `packages/scenario-en`.
- The governance of the original bench (`bench resume`,
  `verification/tasks.json`, `acceptance/T*.spec.ts`, two-key rule, `-ledger`
  branches) does not apply to this work.
- No real model call during the build. Trials use the fake executable
  `acceptance/fixtures/claude-cli/bin/claude` and the reference service.
- TypeScript ESM, same versions as the repository, no new dependency except
  `playwright` (installed globally, 1.63.0, Chromium under `/opt/pw-browsers`)
  and, for the reference interface, React and Vite.

## What the candidate must build

The F-PLATFORM-NET service (REST API, PostgreSQL, Kafka), plus a web interface
served by the same service under `/app/`.

- Required: a React + TypeScript single-page application built by Vite. After
  the first load there is no full-page navigation; routes use the History API;
  a reloaded deep link must work.
- Launch by the bench, in this order: `npm ci`, `npm run build` if present,
  `npm start`. Ready when `GET /health` answers 200.
- The interface has no source of truth other than the same service's API.
- The clock remains the `X-Request-Time` header; the bench's browser adds it
  to every request.
- Session context: a tenant and actor selector, kept across reloads, which
  sets the tenant in paths and the `X-Actor` header.

## The interface map (`ui-map`)

One piece of data, a function of (period, revision), from which three things
derive: the `docs/ui.md` document given to the candidate, the oracle's
Playwright driver, and the reference interface.

For each HTTP operation of the period's contract (the two topic operations
have no screen):

- the resource page that carries it (route under `/app/`) and how to reach it;
- the form fields: accessible label, operation argument, type, required or not;
- the accessible name of the submit button; whether there is a confirmation
  dialog (`role=dialog`), its title and buttons;
- the result shown on success: a `role=status` region and the fields shown
  (label, path in the response, format);
- the resource's detail view, which must update without a reload after an
  action that changes it.

Common rules:

- a service error is shown in a `role=alert` region with a message fixed per
  error code;
- the submit button is disabled while a required field is empty;
- display formats are fixed and invertible: `en-US` amounts with currency,
  instants in the site's time zone, lists as tables (`role=table`) with fixed
  headers;
- elements are designated by role and accessible name, never by an imposed
  technical identifier.

Revisions R0 to R3 are redesigns: renamed labels, restructured navigation,
actions moved, forms split or merged, formats changed. Any (period, revision)
pair must work, because trajectories follow a non-linear path.

The interface must require real frontend work: state shared between views,
refresh after mutation, dialogs, validation, formats. A set of server-rendered
forms must not be able to pass the oracle.

## Interfaces between work packages

### A — foundation and timings (`tools/sans-filet`)

Scripts that bring up PostgreSQL and Kafka in this container and prove the
existing NET gate runs here against the reference service, with measured
durations.

### B — interface oracle (`packages/ui-oracle`)

```ts
playUiSequences(input: {
  baseUrl: string            // candidate service, already started
  periodIndex: number
  revision: number           // 0..3
  sequences: UiSequence[]    // F-PLATFORM steps + the model's expected response
  restart?: () => Promise<void>
}): Promise<UiVerdict[]>

interface UiVerdict {
  clause: string             // Pn.Rk
  passed: boolean
  failedStep?: number
  symptom?: string           // English sentence from the user's point of view:
                             // screen, action, expected, observed; no selector
  kind?: 'action' | 'result' | 'detail' | 'navigation' | 'crash'
}

renderUiDoc(periodIndex: number, revision: number, previous?: {
  periodIndex: number, revision: number }): string   // content of docs/ui.md
```

Also delivers `acceptance/reference-ui/`: the reference interface in front of
`servePlatformNet`, and the calibration evidence.

### C — conductor (`packages/sans-filet`)

The trajectory loop of `PROTOCOLE.md` §4: path of steps, request per step,
splitting session, one delivery session per ticket, tracker, acceptance,
hidden full measurement, incident draws, parallel exploratory QA, snapshots
and debt probes. Persistence, exact resume, parallel trajectories, backups to
a `sans-filet-data` branch.

### D — English overlay (`packages/scenario-en`)

English text of every clause by id, English rendering of a request from a
clause and contract difference, English OpenAPI contract per period, English
launch note, with a fidelity check against the French sources.
