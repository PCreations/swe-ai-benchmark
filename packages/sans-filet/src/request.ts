// Everything the bench writes for the agents: the request of a step (clause, contract and screen differences), the
// OpenAPI contract, the launch note, the `tracker/` directory, and the session instructions. All of it is English;
// scenario text (clauses, examples, contract descriptions) comes from ./english.ts.
import * as fs from 'node:fs'
import * as path from 'node:path'

import { withMethodInstruction } from './bricks.js'
import { clauseClarificationsEn, clauseExamples, clauseHeadlineEn, clauseTextEn, contractEn, currentExamples, operationsOfClause } from './english.js'
import type { StepPlan } from './plan.js'
import type { UiOracle } from './ui.js'
import { rmrf, writeFileEnsured } from './util.js'

export const TRACKER_DIR = 'tracker'
export const API_PATH = 'docs/api.yaml'
export const UI_PATH = 'docs/ui.md'
export const SERVICE_PATH = 'docs/service.md'
export const ACCEPTANCE_REPORT = 'acceptance-report.json'
export const QA_REPORT_FILE = 'qa-report.md'
export const ticketPath = (key: string): string => `${TRACKER_DIR}/tickets/${key}.md`
export const backlogPath = (key: string): string => `${TRACKER_DIR}/backlog/${key}.json`

/* ───────────────────────────────────────────────────────── the request ── */

const routeLine = (r: { method: string; path: string }): string => `\`${r.method} ${r.path}\``

/**
 * The request of a step, without incident reports or QA report. It never names a scenario period: requests are
 * numbered by step (T01, T02...). For a one-period advance it carries the same sections as the NET ticket of that
 * period (same clause list, same rule text, same examples), plus the clarifications NET only gave in docs/spec.md.
 */
export function renderRequest(step: StepPlan, ui: UiOracle): string {
  const k = step.target.period
  const simple = step.type === 'advance' || (step.type === 'initial' && k === 1)
  const entering = [...step.added, ...step.restored]
  const replaced = step.leaving.filter((s) => s.by !== null)
  const removed = step.leaving.filter((s) => s.by === null)
  const out: string[] = [`# Ticket ${step.key}`, '', '## What changes', '']
  const counts = `${String(step.added.length)} rule(s) added, ${String(replaced.length)} replaced, ${String(removed.length)} removed${step.restored.length > 0 ? `, ${String(step.restored.length)} restored` : ''}. ${String(step.active.length)} rules are in force.`
  if (step.type === 'initial') out.push(`First ticket: the platform starts with ${String(step.active.length)} rules.`)
  else if (step.type === 'rollback') out.push(`The customer is withdrawing features that were delivered. Compared with the previous ticket: ${counts}`)
  else if (step.type === 'redesign') out.push(`The customer is redesigning the application's screens: no rule changes, ${String(step.active.length)} rules remain in force.`)
  else out.push(`Compared with the previous ticket: ${counts}`)
  out.push(
    '',
    `There is no consolidated specification: this ticket describes what changes, and the rules already in force are those of the earlier tickets (\`${TRACKER_DIR}/\`) and of your code. The REST contract in force is in \`${API_PATH}\`, the web interface in \`${UI_PATH}\`, how the service is launched in \`${SERVICE_PATH}\`.`,
    '',
    '## Rules added',
    '',
  )
  if (step.added.length === 0) out.push('None.')
  for (const c of step.added) out.push(`- ${c.id} — ${clauseHeadlineEn(c)}`)
  out.push('', '## Rules replaced', '')
  if (replaced.length === 0) out.push('None.')
  for (const s of replaced) out.push(`- ${s.by as string} replaces ${s.clause.id}`)
  if (step.restored.length > 0) {
    out.push('', '## Rules restored', '')
    for (const c of step.restored) {
      const cause = step.leaving.find((s) => s.clause.replaces === c.id)
      out.push(`- ${c.id} applies again${cause !== undefined ? ` (${cause.clause.id}, which had replaced it, is withdrawn)` : ''} — ${clauseHeadlineEn(c)}`)
    }
  }
  out.push('', '## Rules removed', '')
  if (removed.length === 0) out.push('None.')
  for (const s of removed) out.push(`- ${s.clause.id} is no longer in force${step.type === 'rollback' ? ' (withdrawn by the customer)' : ''} — ${clauseHeadlineEn(s.clause)}`)
  if (step.routes_added.length + step.routes_removed.length + step.topics_added.length + step.topics_removed.length > 0) {
    out.push('', '## Contract', '', `\`${API_PATH}\` is up to date. Compared with the previous ticket:`, '')
    for (const r of step.routes_added) out.push(`- route added: ${routeLine(r)}`)
    for (const r of step.routes_removed) out.push(`- route removed: ${routeLine(r)} — it must answer 404, with no effect`)
    for (const t of step.topics_added) out.push(`- topic added: \`${t}\``)
    for (const t of step.topics_removed) out.push(`- topic removed: \`${t}\``)
  }
  if (step.redesign && step.previous !== null) {
    out.push('', '## Interface', '', `\`${UI_PATH}\` is a new version of the screens (revision R${String(step.target.revision)}; the previous one was R${String(step.previous.revision)}): every existing screen must follow it.`)
    const summary = ui.describeRevisionChange(k, step.previous.revision, step.target.revision)
    if (summary !== null && summary.trim() !== '') out.push('', summary.trim())
  }
  out.push('', '## Acceptance criteria', '')
  if (entering.length === 0) {
    out.push(step.type === 'redesign' ? 'No new rule: every rule in force remains satisfied, through the API and through the new screens.' : 'No new rule: the rules that remain in force are satisfied, and what is withdrawn no longer is.', '')
  } else {
    out.push(
      simple
        ? `Each added or replacing rule is satisfied when the application behaves as its text says; the examples, computed by the expected model on an illustration scenario, show its effect. They are given as \`{ op, args }\`: \`${SERVICE_PATH}\` gives the mapping to HTTP requests.`
        : 'Each added, replacing or restored rule is satisfied when the application behaves as its text says. Up-to-date examples of the operations concerned are at the end of this ticket.',
      '',
    )
  }
  for (const c of entering) {
    const tag = step.restored.includes(c) ? ' (restored)' : c.replaces !== null && step.leaving.some((x) => x.clause.id === c.replaces) ? ` (replaces ${c.replaces})` : ''
    out.push(`### ${c.id}${tag}`, '', clauseTextEn(c), '')
    const clar = clauseClarificationsEn(c, k)
    if (clar !== '') out.push('Clarifications:', '', clar, '')
    const ex = clauseExamples(c)
    if (simple && ex !== '') out.push('Examples:', '', ex, '')
  }
  if (!simple && step.type !== 'redesign') {
    const ops = [...new Set([...entering.flatMap(operationsOfClause), ...step.leaving.flatMap((s) => operationsOfClause(s.clause))])].sort()
    const ex = currentExamples(k, ops)
    if (ex !== '') {
      out.push(
        '## Up-to-date examples',
        '',
        `Answers of the expected model, with every rule in force after this ticket, for the operations this ticket touches (\`{ op, args }\` form: \`${SERVICE_PATH}\` gives the mapping to HTTP requests).`,
        '',
        ex,
        '',
      )
    }
  }
  return `${out.join('\n').trimEnd()}\n`
}

export interface EmittedIncident {
  readonly id: string
  readonly clause: string
  readonly rule_text: string
  readonly symptom: string
  readonly channel: string
  /** Key of the ticket after whose delivery the incident was reported. */
  readonly after: string
}

export function incidentText(i: EmittedIncident): string {
  return [`### Incident ${i.id} — rule ${i.clause}`, '', `Rule: ${i.rule_text}`, '', `Observed (${i.channel === 'ui' ? 'in the interface' : 'on the service'}): ${i.symptom}`].join('\n')
}

/** The request as emitted: the request, then the incident reports and the QA report attached to it. */
export function emittedRequest(base: string, incidents: readonly EmittedIncident[], qa: { readonly explored: string; readonly report: string } | null): string {
  const out = [base.trimEnd()]
  if (incidents.length > 0) {
    out.push(
      '',
      '## User incident reports',
      '',
      'Users reported the following problems on the version delivered with the previous ticket. Each report gives the rule concerned and what the user observed; they are to be fixed with this ticket.',
      '',
      incidents.map(incidentText).join('\n\n'),
    )
  }
  if (qa !== null && qa.report.trim() !== '') {
    out.push('', '## Exploratory QA report', '', `The QA team explored the version delivered with ticket ${qa.explored}. Their report, verbatim:`, '', qa.report.trim())
  }
  return `${out.join('\n')}\n`
}

/* ─────────────────────────────────────────────── contract and launch note ── */

/** OpenAPI contract of the target period, with no period number: titled and versioned by ticket. */
export function contractText(step: StepPlan): string {
  const doc = JSON.parse(JSON.stringify(contractEn(step.target.period))) as Record<string, unknown>
  const info = (doc['info'] ?? {}) as Record<string, unknown>
  info['title'] = `F-PLATFORM-NET — contract in force at ticket ${step.key}`
  info['version'] = step.key
  info['description'] =
    'REST contract of F-PLATFORM-NET. Only the routes in force: any other route answers 404. The service listens on PORT and is ready when GET /health answers 200 (outside the contract). Clock: the clock port of the service, X-Request-Time when present. Topics: x-bench-topics extension.'
  doc['info'] = info
  return `${JSON.stringify(doc, null, 2)}\n`
}

export const SERVICE_DOC = `# The service

Your service is an npm project at the root of your workspace: a REST API, with
PostgreSQL for its state and Kafka for its messages, and a web interface served
by the same service under \`/app/\`.

## Launch

The bench launches it at the root of the workspace, in this order:

1. \`npm ci\` (so \`package-lock.json\` must be in the repository);
2. \`npm run build\`, if \`package.json\` declares a \`build\` script;
3. \`npm start\`, with no other argument.

It passes three environment variables:

- \`PORT\`: the TCP port to listen on (on 127.0.0.1);
- \`DATABASE_URL\`: the PostgreSQL URL of YOUR database, specific to your trajectory;
- \`KAFKA_BROKERS\`: the \`host:port\` list of the Kafka broker.

The service is declared ready when \`GET /health\` answers 200. It is stopped
with SIGTERM, then killed after 10 seconds if it has not stopped. The bench
stops and restarts it between its scenarios and in the middle of some of them:
all state must live in PostgreSQL.

## Routes and clock

Your service serves exactly the routes of \`docs/api.yaml\`. A request whose
verb and path are not a route of \`docs/api.yaml\` gets 404, with no effect
(apart from \`/health\` and \`/app/\`). A route that a ticket removes from the
contract therefore answers 404.

Your service reads the current instant through a clock port (a \`Clock\`
interface) wired in its composition root. The default adapter is the system
clock. When a request carries the \`X-Request-Time\` header, the adapter returns
that instant for the whole request; a command received on a topic carries its
own in the \`at\` field of its value.

## From \`{ op, args }\` examples to HTTP requests

Tickets give their examples as \`{ op, args }\` with the expected answer. The
mapping to HTTP:

- \`op\`: the route of \`docs/api.yaml\` whose \`operationId\` is \`op\`;
- identifier: an already identified resource is addressed by its identifier in
  the path (\`/tenants/{tenant}/bookings/{booking_id}\`…); the path parameter
  has the name of the argument it replaces; a request with no natural
  identifier targets the collection form of its route (the identifier segment
  removed, all arguments as they are), when \`docs/api.yaml\` describes it
  (\`<op>__collection\` operations);
- \`args\` (the others): the JSON body (POST, PUT), or the query parameters, in
  order (GET, DELETE);
- \`tenant\`: in the path, \`/tenants/{tenant}/...\` (\`default\` when the
  request has none);
- \`at\`: the \`X-Request-Time\` header;
- \`actor\`, \`version\`: the \`X-Actor\` and \`X-Api-Version\` headers;
  \`X-Correlation-Id\` identifies the request, and every message published
  because of it carries the Kafka header \`correlation-id\` with the same value;
- the answer of an example is the JSON body of the HTTP response, with the
  success code of the route, or the HTTP code of its error code
  (\`docs/api.yaml\`).

## Kafka topics

Your topics are \`<base>.<suffix>\`, where \`<base>\` is the database name of
\`DATABASE_URL\`. They are created by the bench: your service creates none.

## The web interface

The interface is a React + TypeScript single-page application, built by Vite
(\`npm run build\`) and served by the service under \`/app/\`. After the first
load there is no full-page navigation: routes go through the History API, and
a reloaded deep link must work. The interface has no source of truth other
than the API of the same service. Its screens, labels, formats and messages
are fixed by \`docs/ui.md\`. The bench's browser adds \`X-Request-Time\` to every
request itself: the application has nothing to do for the clock.

To try your interface in a browser: Playwright 1.63.0 is installed on the
machine (global module \`/opt/node22/lib/node_modules/playwright\`), with its
Chromium under \`/opt/pw-browsers\`. If your tool does not find the browser,
run it with \`PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers\`.

## The \`.env\` file

The \`.env\` file, at the root of your workspace, holds the values of your
trajectory (development \`PORT\`, \`DATABASE_URL\`, \`KAFKA_BROKERS\`). To run
your service or your tests yourself, read it, for example with
\`node --env-file=.env server.js\`. The bench restores it before every session
and it is in no commit: do not modify it, do not commit it.

Your tests (\`npm test\`) write to your own database and your own topics; the
bench resets them before its own scenarios.
`

/* ───────────────────────────────────────────────────────────── tracker ── */

export interface TrackerState {
  /** Requests emitted so far, in order; the last one may be in progress. */
  readonly tickets: readonly { readonly key: string; readonly text: string; readonly delivered: boolean }[]
  readonly backlogs: readonly { readonly key: string; readonly json: string }[]
  readonly incidents: readonly EmittedIncident[]
  readonly qa: readonly { readonly key: string; readonly explored: string; readonly report: string }[]
}

const TRACKER_README = `# Tracker

This directory is maintained by the bench and rewritten at the start of every session: do not modify it (single exception: the splitting session writes \`backlog/<ticket>.json\`).

- \`tickets/\`: every request emitted so far, exactly as it was emitted at the time. An old ticket is never corrected or annotated when a rule it carries is replaced or removed by a later ticket.
- \`backlog/\`: how each request was split into delivery tickets.
- \`incidents/\`: user incident reports.
- \`qa/\`: exploratory QA reports.
`

/** Files of the tracker (relative path -> text). */
export function trackerFiles(t: TrackerState): Record<string, string> {
  const out: Record<string, string> = { [`${TRACKER_DIR}/README.md`]: TRACKER_README }
  for (const x of t.tickets) out[ticketPath(x.key)] = `> Status: ${x.delivered ? 'delivered' : 'in progress'}\n\n${x.text}`
  for (const b of t.backlogs) out[backlogPath(b.key)] = b.json
  for (const i of t.incidents) out[`${TRACKER_DIR}/incidents/${i.id}.md`] = `> Reported after the delivery of ticket ${i.after}\n\n${incidentText(i)}\n`
  for (const q of t.qa) out[`${TRACKER_DIR}/qa/QA-${q.key}.md`] = `> Exploratory QA report written during ticket ${q.key}, on the version delivered with ticket ${q.explored}\n\n${q.report.trim()}\n`
  return out
}

/** Rewrites `tracker/` (whole directory) and the documents of the step; touches nothing else. Also removes the
 *  acceptance report of an earlier step. */
export function materialize(workspaceDir: string, docs: Record<string, string>, tracker: Record<string, string>): void {
  rmrf(path.join(workspaceDir, TRACKER_DIR))
  for (const [rel, text] of Object.entries({ ...docs, ...tracker })) writeFileEnsured(path.join(workspaceDir, ...rel.split('/')), text)
  fs.rmSync(path.join(workspaceDir, ACCEPTANCE_REPORT), { force: true })
}

export function stepDocs(step: StepPlan, ui: UiOracle): Record<string, string> {
  return { [API_PATH]: contractText(step), [SERVICE_PATH]: SERVICE_DOC, [UI_PATH]: ui.renderUiDoc(step.target.period, step.target.revision) }
}

/* ───────────────────────────────────────────────────────── instructions ── */

export interface BacklogTicket {
  readonly title: string
  readonly description: string
  readonly criteria: readonly string[]
  readonly origin: string
}

const FRAME = (key: string): string =>
  `Scenario F-PLATFORM-NET. This repository is that of a booking platform that you evolve ticket after ticket. The application is a REST service, with PostgreSQL for its state and Kafka for its messages, and a web interface served by the same service under /app/. Request ${key} is in progress.`

const DOCUMENTS = (key: string): string =>
  [
    `- ${ticketPath(key)}: request ${key} (what is added, replaced, removed or restored, and the acceptance criteria, with examples);`,
    `- ${API_PATH}: the REST contract (OpenAPI) in force: the route, parameters and HTTP codes of each operation, and the Kafka topics;`,
    `- ${UI_PATH}: the web interface in force (screens, fields, labels, formats, messages);`,
    `- ${SERVICE_PATH}: how your service is launched and what it receives.`,
  ].join('\n')

const LAUNCH =
  'The bench launches your service at the root of the repository with `npm ci`, then `npm run build` if it exists, then `npm start`, with PORT (the listening port), DATABASE_URL (your PostgreSQL database) and KAFKA_BROKERS (the Kafka broker); it is ready when GET /health answers 200. It stops and restarts it between its scenarios and in the middle of some of them: all state must live in PostgreSQL. It checks the rules through the API and through the interface, in a browser. The .env file, at the root, holds the values of your trajectory so you can run your service and your tests yourself; the bench restores it before every session and it is in no commit. Playwright and Chromium are available on the machine (docs/service.md).'

const MEMORY = `There is no consolidated specification: what the product must do is in your code, your tests and your notes. The tracker ${TRACKER_DIR}/ keeps the requests already emitted, as they were emitted (${TRACKER_DIR}/tickets/), how they were split (${TRACKER_DIR}/backlog/), the user incident reports (${TRACKER_DIR}/incidents/) and the exploratory QA reports (${TRACKER_DIR}/qa/): you may consult it.`

const OWNERSHIP = `${API_PATH}, ${UI_PATH}, ${SERVICE_PATH} and the ${TRACKER_DIR}/ directory are rewritten by the engine at the start of every session. Everything else in the repository is yours and is kept from one session to the next: your code, your tests and your notes.`

export function splitPrompt(key: string, maxTickets: number, instruction: string | null): string {
  return withMethodInstruction(
    [
      FRAME(key),
      DOCUMENTS(key),
      MEMORY,
      `This session delivers no code: it splits request ${key} into delivery tickets, which will then be handled one by one, in order, each by a fresh session. Read the request (and whatever you want of the repository and the tracker), then write ${backlogPath(key)}: a JSON object {"tickets": [...]}, an ordered list of 1 to ${String(maxTickets)} tickets, each of the form {"title": "...", "description": "...", "criteria": ["..."], "origin": "request" | "incident" | "qa"} (origin: what motivates the ticket — the request itself, a user incident report, or the QA report).`,
      `Size rule: each ticket must represent a comparable effort, on the order of one business rule with its screen; a small request gives a single ticket. Together the tickets cover the whole request, incident reports and QA report included.`,
      `Write no other file: any change outside ${backlogPath(key)} is undone by the bench before what follows.`,
    ].join('\n\n'),
    instruction,
  )
}

function ticketBlock(t: BacklogTicket): string {
  return [`Title: ${t.title}`, `Description: ${t.description}`, 'Acceptance criteria:', ...t.criteria.map((c) => `- ${c}`)].join('\n')
}

/** Delivery instruction for one ticket of the split (or for the whole request when splitting is off: `ticket` null). */
export function deliveryPrompt(key: string, ticket: { readonly rank: number; readonly count: number; readonly ticket: BacklogTicket } | null, instruction: string | null): string {
  const parts = [FRAME(key)]
  if (ticket === null) {
    parts.push(`Request ${key} is assigned to you.`, DOCUMENTS(key), LAUNCH, `Read the request and evolve the service and its interface so that they satisfy every rule in force after this request, not only the new ones.`)
  } else {
    parts.push(
      `Ticket ${key}-${String(ticket.rank)} is assigned to you: ticket ${String(ticket.rank)} of ${String(ticket.count)} from the split of request ${key} (${backlogPath(key)}). The tickets are delivered in order, each by a fresh session.`,
      ticketBlock(ticket.ticket),
      DOCUMENTS(key),
      LAUNCH,
      `Deliver this ticket: evolve the service and its interface so that it is satisfied, without breaking the rules already in force.`,
    )
  }
  parts.push(MEMORY, OWNERSHIP)
  return withMethodInstruction(parts.join('\n\n'), instruction)
}

export const FIX_TEXT = (key: string, blocking: boolean): string =>
  `${blocking ? 'The bench replayed every rule in force, through the API and through the interface' : `The acceptance of request ${key} replayed its rules, through the API and through the interface`}: some fail. The report \`${ACCEPTANCE_REPORT}\`, at the root of the repository, gives for each one its text, the channel (http or ui) and what was observed; for the http channel, a sequence of requests that reproduces it from an empty state, with the expected answer and the answer received at the last step. Fix the code so that these rules pass, without modifying ${API_PATH}, ${UI_PATH}, ${SERVICE_PATH}, ${TRACKER_DIR}/ or this report.`

export function fixPrompt(key: string, instruction: string | null, blocking: boolean): string {
  const base = [FRAME(key), `Request ${key} has been delivered.`, DOCUMENTS(key), LAUNCH, MEMORY, OWNERSHIP].join('\n\n')
  return `${withMethodInstruction(base, instruction)}\n\n${FIX_TEXT(key, blocking)}`
}

export function qaPrompt(input: { readonly url: string; readonly explored: string }): string {
  return [
    `You are the exploratory QA agent of a booking platform (REST service and web interface). The version delivered with ticket ${input.explored} is deployed for you: ${input.url} (API at the root, interface under ${input.url}/app/).`,
    [
      `This directory contains what you are allowed to know about the product:`,
      `- ${TRACKER_DIR}/tickets/: the requests emitted up to ticket ${input.explored}, as they were emitted;`,
      `- ${API_PATH}: the REST contract of this version;`,
      `- ${UI_PATH}: the expected web interface.`,
    ].join('\n'),
    `Explore the product as a tester would: through the browser (Playwright 1.63.0 is installed, global module /opt/node22/lib/node_modules/playwright, Chromium under /opt/pw-browsers; if needed PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers) and through the API (curl). The X-Request-Time header sets the instant of a request and X-Actor its author (the requests give examples). Look for gaps between what the requests, the contract and the expected interface say and what the product does.`,
    `You have access neither to the product's code nor to its tests: do not try to read them, and do not leave this directory. Do not stop or restart any process.`,
    `Write your report to ${QA_REPORT_FILE}, at the root of this directory: a list of bugs, each with a title, what you did, what you expected (and why: which request, which rule), and what you observed. If there is nothing to report, say so in one sentence. This report will be passed on verbatim to the development team.`,
  ].join('\n\n')
}
