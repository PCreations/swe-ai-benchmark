// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — the PLAYWRIGHT DRIVER (docs/sans-filet/conception.md).
//
// `playUiSequences` replays, through the web UI of an already running service,
// sequences produced by the reference model. For every step it does what a
// user would do (session context, navigation, resource selection, typing,
// click, confirmation), reads what the screen shows, converts it back into the
// shape of the model's response and compares. It also checks the common rules:
// detail view up to date without a reload, no full-page navigation, submit
// button disabled while a required field is empty, confirmation dialogs, a
// reloaded deep link, screens of operations that are not in the contract.
//
// Elements are found by role and accessible name only. X-Request-Time is set
// for every step through the `extraHTTPHeaders` of the browser context, so
// that every request the application sends carries the step's instant.
//
// Robustness: every wait is bounded; a broken or missing UI yields failing
// verdicts, never an exception and never a hang.
// ─────────────────────────────────────────────────────────────────────────────
import { createRequire } from 'node:module'

import type { Browser, BrowserContext, Locator, Page } from 'playwright'

import { compareResult, errorMessage, type Difference, type RegionSnapshot } from './compare.js'
import { normalizeText } from './formats.js'
import { planStep, type StepPlan, type UiSequence, type UiStep, type UnplayableReason } from './plan.js'
import { uiMap, uiRetiredScreens, type UiMap, type UiOperation, type UiPage, type UiView } from './ui-map.js'

type Json = Record<string, unknown>

export interface UiVerdict {
  /** Pn.Rk */
  clause: string
  passed: boolean
  failedStep?: number
  /** English sentence from the user's point of view: screen, action, expected, observed — no selector. */
  symptom?: string
  kind?: 'action' | 'result' | 'detail' | 'navigation' | 'crash'
  /** Rank of the sequence in the input. */
  sequence?: number
  /** Steps played through the screens / steps the screens could not play (refusals, skipped). */
  played?: number
  skipped?: number
  /**
   * The sequence could not be played to its end through the screens: the steps
   * before `at` passed, the rest was not verified. `passed` then only vouches
   * for the steps played.
   */
  incomplete?: { at: number; reason: string }
  /** The LAST step (the one that discriminates the clause) was not verified through a screen. */
  lastStepUnverified?: boolean
}

export interface UiTimeouts {
  /** Application shell after the first load. */
  shellMs: number
  /** One user action (fill, click). */
  actionMs: number
  /** Result or error after an action; detail view after a selection or a mutation. */
  resultMs: number
  /** One whole sequence: `sequenceBaseMs + steps x sequencePerStepMs`. */
  sequenceBaseMs: number
  sequencePerStepMs: number
}

export const UI_DEFAULT_TIMEOUTS: UiTimeouts = { shellMs: 15_000, actionMs: 5_000, resultMs: 8_000, sequenceBaseMs: 60_000, sequencePerStepMs: 2_000 }

export interface PlayUiSequencesInput {
  /** The candidate's service, already started. */
  baseUrl: string
  periodIndex: number
  /** UI revision 0..3 (0 when absent). */
  revision?: number
  /** F-PLATFORM steps + the model's expected response. */
  sequences: readonly UiSequence[]
  /** Restarts the service between two steps (called at `restartAfter` of a sequence). */
  restart?: () => Promise<void>
  /**
   * Empties the service's state. Every sequence starts from an empty state:
   * with several sequences, either give `reset` (called before each one) or
   * call `playUiSequences` once per sequence and reset in between.
   */
  reset?: () => Promise<void>
  /**
   * Sends a topic operation (no screen) and returns the model-shaped response.
   * Without it, a sequence stops at its first topic step (`incomplete`).
   */
  sendTopicCommand?: (step: UiStep) => Promise<Json>
  /** An already launched browser (otherwise Chromium is launched and closed here). */
  browser?: Browser
  timeouts?: Partial<UiTimeouts>
  /** Check that operations absent from the period's contract have no screen (default true). */
  checkRetiredScreens?: boolean
  onProgress?: (done: number, total: number, verdict: UiVerdict) => void
}

/* ═══════════════════════════════════════════════════════════ failures */

class StepFailure extends Error {
  constructor(
    readonly kind: NonNullable<UiVerdict['kind']>,
    readonly symptom: string,
  ) {
    super(symptom)
  }
}
/** The sequence cannot go on through the screens; nothing wrong was seen. */
class Incomplete extends Error {
  constructor(readonly reason: string) {
    super(reason)
  }
}

/** Time given to a plain click to show its effect before the patient click. */
const QUICK_MS = 400
const q = (s: string): string => `"${s}"`

function canonicalJson(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonicalJson).join(',')}]`
  if (v !== null && typeof v === 'object') {
    const o = v as Json
    return `{${Object.keys(o)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonicalJson(o[k])}`)
      .join(',')}}`
  }
  return JSON.stringify(v) ?? 'null'
}

function bounded<T>(p: Promise<T>, ms: number, what: string): Promise<T> {
  let timer: NodeJS.Timeout | undefined
  const limit = new Promise<never>((_, ko) => {
    timer = setTimeout(() => ko(new Error(`timeout: ${what}`)), ms)
  })
  return Promise.race([p, limit]).finally(() => clearTimeout(timer))
}

/* ═══════════════════════════════════════════════ reading the page */

interface PageSnapshot {
  readonly status: RegionSnapshot | null
  readonly alert: string | null
  readonly detail: RegionSnapshot | null
  readonly detailAlert: string | null
  readonly dialog: string | null
  readonly heading: string | null
}

interface SnapshotNames {
  status: string
  alert: string
  detailAlert: string
  detail: string | null
}

/**
 * Runs in the page. Finds regions by ROLE and ACCESSIBLE NAME (explicit `role`
 * attribute, or the native element's role; name from aria-label,
 * aria-labelledby or a table caption) and returns their label/value pairs
 * (term/definition) and tables (columnheader/row/cell), as visible text.
 */
function snapshotInPage(names: SnapshotNames): PageSnapshot {
  const NATIVE: Record<string, string> = {
    DT: 'term',
    DD: 'definition',
    TABLE: 'table',
    TR: 'row',
    TD: 'cell',
    H1: 'heading',
    H2: 'heading',
    H3: 'heading',
    H4: 'heading',
    H5: 'heading',
    H6: 'heading',
    DIALOG: 'dialog',
    OUTPUT: 'status',
    SECTION: 'region',
  }
  const text = (el: Element | null): string => (el?.textContent ?? '').replace(/[\s   ]+/g, ' ').trim()
  const roleOf = (el: Element): string => {
    const explicit = el.getAttribute('role')
    if (explicit !== null && explicit !== '') return explicit
    if (el.tagName === 'TH') return el.getAttribute('scope') === 'row' ? 'rowheader' : 'columnheader'
    return NATIVE[el.tagName] ?? ''
  }
  const nameOf = (el: Element): string => {
    const label = el.getAttribute('aria-label')
    if (label !== null && label.trim() !== '') return label.replace(/\s+/g, ' ').trim()
    const by = el.getAttribute('aria-labelledby')
    if (by !== null) {
      return by
        .split(/\s+/)
        .map((id) => text(document.getElementById(id)))
        .join(' ')
        .trim()
    }
    if (el.tagName === 'TABLE') return text(el.querySelector('caption'))
    return ''
  }
  const visible = (el: Element): boolean => el.getClientRects().length > 0
  const all = (root: ParentNode, role: string): Element[] => Array.from(root.querySelectorAll('*')).filter((el) => roleOf(el) === role && visible(el))
  const named = (root: ParentNode, role: string, name: string): Element | null => all(root, role).find((el) => nameOf(el) === name) ?? null
  const region = (root: Element): RegionSnapshot => {
    const tables = all(root, 'table')
    const inTable = (el: Element): boolean => tables.some((t) => t.contains(el))
    const pairs: Array<[string, string]> = []
    let term: string | null = null
    for (const el of Array.from(root.querySelectorAll('*'))) {
      if (!visible(el) || inTable(el)) continue
      const role = roleOf(el)
      if (role === 'term') term = text(el)
      else if (role === 'definition' && term !== null) {
        pairs.push([term, text(el)])
        term = null
      }
    }
    const heading = all(root, 'heading').find((h) => !inTable(h)) ?? null
    return {
      heading: heading === null ? null : text(heading),
      pairs,
      tables: tables.map((t) => ({
        name: nameOf(t),
        headers: all(t, 'columnheader').map(text),
        rows: all(t, 'row')
          .filter((r) => all(r, 'columnheader').length === 0)
          .map((r) => all(r, 'cell').map(text)),
      })),
    }
  }
  const status = named(document, 'status', names.status)
  const alert = named(document, 'alert', names.alert)
  const detail = names.detail === null ? null : named(document, 'region', names.detail)
  const detailAlert = detail === null ? null : named(detail, 'alert', names.detailAlert)
  const dialog = all(document, 'dialog')[0] ?? null
  const h1 = all(document, 'heading').find((h) => h.tagName === 'H1' || h.getAttribute('aria-level') === '1') ?? null
  return {
    status: status === null ? null : region(status),
    alert: alert === null ? null : text(alert),
    detail: detail === null ? null : region(detail),
    detailAlert: detailAlert === null ? null : text(detailAlert),
    dialog: dialog === null ? null : nameOf(dialog),
    heading: h1 === null ? null : text(h1),
  }
}

/** Time spent per kind of browser exchange (UI_ORACLE_PROFILE=1), for tuning. */
export const UI_PROFILE: Record<string, { ms: number; n: number }> = {}
const PROFILING = process.env['UI_ORACLE_PROFILE'] === '1'
async function timed<T>(tag: string, f: () => Promise<T>): Promise<T> {
  if (!PROFILING) return f()
  const t = performance.now()
  try {
    return await f()
  } finally {
    const e = (UI_PROFILE[tag] ??= { ms: 0, n: 0 })
    e.ms += performance.now() - t
    e.n += 1
  }
}

/* ═══════════════════════════════════════════════════════ one sequence */

interface Tracked {
  tenant: string
  actor: string
  version: string
  /** Page the browser is on (id in the current view), null on the home page. */
  page: string | null
  /** Selected resource per page id. */
  target: Map<string, string>
  documents: number
  deepLinkChecked: boolean
  cancelTried: boolean
  disabledChecked: Set<string>
  /** request_id (per tenant) of a booking request the screens could not send. */
  tainted: Set<string>
}

class SequencePlayer {
  private readonly t: Tracked = {
    tenant: '',
    actor: '',
    version: 'v1',
    page: null,
    target: new Map(),
    documents: 0,
    deepLinkChecked: false,
    cancelTried: false,
    disabledChecked: new Set(),
    tainted: new Set(),
  }
  private apiCalls = 0
  private apiStarted = 0
  private waiters: Array<() => void> = []
  private pageErrors: string[] = []
  played = 0
  skipped = 0
  lastStepUnverified = false

  constructor(
    private readonly map: UiMap,
    private readonly baseUrl: string,
    private readonly context: BrowserContext,
    private readonly page: Page,
    private readonly to: UiTimeouts,
    private readonly input: PlayUiSequencesInput,
  ) {
    const isApi = (url: string, type: string): boolean => {
      if (type !== 'fetch' && type !== 'xhr') return false
      try {
        const path = new URL(url).pathname
        return !(path === '/app' || path.startsWith('/app/'))
      } catch {
        return false
      }
    }
    page.on('request', (r) => {
      if (r.isNavigationRequest() && r.frame() === page.mainFrame()) this.t.documents += 1
      if (isApi(r.url(), r.resourceType())) {
        this.apiStarted += 1
        for (const w of this.waiters.splice(0)) w()
      }
    })
    const done = (url: string, type: string): void => {
      if (!isApi(url, type)) return
      this.apiCalls += 1
      for (const w of this.waiters.splice(0)) w()
    }
    page.on('requestfinished', (r) => done(r.url(), r.resourceType()))
    page.on('requestfailed', (r) => done(r.url(), r.resourceType()))
    page.on('pageerror', (e) => this.pageErrors.push(String(e.message).slice(0, 200)))
  }

  /* ── small helpers ── */

  private async act<T>(what: string, f: () => Promise<T>): Promise<T> {
    try {
      return await f()
    } catch (e) {
      if (e instanceof StepFailure || e instanceof Incomplete) throw e
      throw new StepFailure('action', what)
    }
  }

  /** Waits (bounded) until `reached` holds; re-evaluated each time the application starts or finishes an API call. */
  private async waitFor(reached: () => boolean, ms: number): Promise<boolean> {
    const end = Date.now() + ms
    while (!reached()) {
      const left = end - Date.now()
      if (left <= 0) return false
      let wake: () => void = () => undefined
      const woken = new Promise<void>((ok) => {
        wake = ok
      })
      this.waiters.push(wake)
      let timer: NodeJS.Timeout | undefined
      const late = new Promise<void>((ok) => {
        timer = setTimeout(ok, left)
      })
      await Promise.race([woken, late])
      clearTimeout(timer)
    }
    return true
  }

  /** Waits until the application has finished at least one API call since `mark`. */
  private apiCallSince(mark: number, ms: number): Promise<boolean> {
    return this.waitFor(() => this.apiCalls > mark, ms)
  }

  /**
   * Presses a button, link or tab with the mouse. First a plain click at once (no wait for the element to
   * settle); if `happened` does not see its effect shortly after, a second, patient click that waits for the
   * element to be visible, still and enabled. A press that has no effect at all is the caller's finding.
   */
  private async press(target: Locator, happened: (ms: number) => Promise<boolean>, failure: string): Promise<void> {
    try {
      await target.click({ force: true, timeout: this.to.actionMs })
      if (await happened(QUICK_MS)) return
    } catch {
      /* the patient click below says what is wrong */
    }
    await this.act(failure, () => target.click({ timeout: this.to.actionMs }))
  }

  private shows(target: Locator): (ms: number) => Promise<boolean> {
    return (ms) =>
      target.waitFor({ state: 'visible', timeout: ms }).then(
        () => true,
        () => false,
      )
  }

  private snapshot(page: UiPage | null): Promise<PageSnapshot> {
    const names: SnapshotNames = { status: this.map.outcome.status, alert: this.map.outcome.alert, detailAlert: this.map.outcome.detailAlert, detail: page?.detail?.region ?? null }
    return timed('snapshot', () => bounded(this.page.evaluate(snapshotInPage, names), this.to.actionMs, 'reading the page'))
  }

  /** Reads the page until `check` finds nothing to say, or until the time is up (then returns its last finding). */
  private async until(page: UiPage | null, ms: number, check: (s: PageSnapshot) => Difference | null): Promise<Difference | null> {
    const end = Date.now() + ms
    let last: Difference | null = null
    for (let wait = 10; ; wait = Math.min(wait * 2, 200)) {
      try {
        last = check(await this.snapshot(page))
      } catch {
        last = { what: 'the page', expected: 'a readable screen', shown: 'a page that does not respond' }
      }
      if (last === null || last.oracle === true || Date.now() >= end) return last
      await new Promise((ok) => setTimeout(ok, wait))
    }
  }

  private form(name: string): Locator {
    return this.page.getByRole('form', { name, exact: true })
  }

  /* ── start ── */

  async open(): Promise<void> {
    try {
      const r = await this.page.goto(`${this.baseUrl}/app/`, { timeout: this.to.shellMs, waitUntil: 'load' })
      if (r === null || !r.ok()) throw new Error('status')
      await this.page.getByRole('navigation', { name: this.map.navigation.name, exact: true }).waitFor({ state: 'visible', timeout: this.to.shellMs })
    } catch {
      throw new StepFailure('crash', `Opening the application at /app/ does not show its main menu (${q(this.map.navigation.name)}): the page stays empty or does not load.`)
    }
    this.t.documents = 1
  }

  /* ── context, navigation, selection ── */

  private async setContext(step: UiStep, view: UiView): Promise<void> {
    const c = this.map.context
    const ctx = this.form(c.name)
    if (c.version !== undefined) {
      const wanted = view.version ?? 'v1'
      if (wanted !== this.t.version) {
        const label = c.version.label
        await this.act(`In the ${q(c.name)} bar, the ${q(label)} selector cannot be set to ${q(wanted)}.`, () => ctx.getByLabel(label, { exact: true }).selectOption(wanted, { timeout: this.to.actionMs }))
        this.t.version = wanted
        this.t.page = null
        this.t.target.clear()
      }
    }
    if (c.tenant !== undefined) {
      const wanted = step.tenant === undefined || step.tenant === 'default' ? '' : step.tenant
      if (wanted !== this.t.tenant) {
        const label = c.tenant.label
        await this.act(`In the ${q(c.name)} bar, the ${q(label)} field cannot be filled.`, () => ctx.getByLabel(label, { exact: true }).fill(wanted, { timeout: this.to.actionMs }))
        this.t.tenant = wanted
      }
    }
    if (c.actor !== undefined) {
      const wanted = step.actor ?? ''
      if (wanted !== this.t.actor) {
        const label = c.actor.label
        await this.act(`In the ${q(c.name)} bar, the ${q(label)} field cannot be filled.`, () => ctx.getByLabel(label, { exact: true }).fill(wanted, { timeout: this.to.actionMs }))
        this.t.actor = wanted
      }
    }
  }

  private async goTo(page: UiPage): Promise<void> {
    if (this.t.page === page.id) return
    const path = page.access.map((a) => q(a.name)).join(' then ')
    const heading = this.page.getByRole('heading', { name: page.title, exact: true, level: 1 })
    for (let k = 0; k < page.access.length; k += 1) {
      const a = page.access[k] as (typeof page.access)[number]
      const scope = a.role === 'link' ? this.page.getByRole('navigation', { name: this.map.navigation.name, exact: true }) : this.page
      const next = page.access[k + 1]
      const effect = next === undefined ? heading : this.page.getByRole(next.role, { name: next.name, exact: true })
      await this.press(scope.getByRole(a.role, { name: a.name, exact: true }), this.shows(effect), `From the menu, the ${a.role} ${q(a.name)} (path to the ${q(page.title)} page: ${path}) cannot be clicked.`)
    }
    await this.act(`After clicking ${path}, the page titled ${q(page.title)} does not appear.`, () => heading.waitFor({ state: 'visible', timeout: this.to.actionMs }))
    this.t.page = page.id
    this.t.target.delete(page.id)
  }

  /** Selects the page's resource: types its identifier and presses the lookup button. */
  private async select(page: UiPage, id: string): Promise<boolean> {
    const target = page.target
    if (target === undefined) throw new StepFailure('action', `The ${q(page.title)} page has no way to select a record.`)
    const form = this.form(target.form)
    await this.act(`On the ${q(page.title)} page, the ${q(target.label)} field of ${q(target.form)} cannot be filled.`, () =>
      form.getByLabel(target.label, { exact: true }).fill(id, { timeout: this.to.actionMs }),
    )
    const mark = this.apiCalls
    const started = this.apiStarted
    const route = target.route.replace(`{${target.arg}}`, encodeURIComponent(id))
    const selected = (ms: number): Promise<boolean> =>
      page.detail !== undefined
        ? this.waitFor(() => this.apiStarted > started, ms)
        : this.page.waitForURL((u) => u.pathname === route, { timeout: ms }).then(
            () => true,
            () => false,
          )
    await this.press(form.getByRole('button', { name: target.button, exact: true }), selected, `On the ${q(page.title)} page, the ${q(target.button)} button of ${q(target.form)} cannot be pressed after typing ${q(id)}.`)
    this.t.target.set(page.id, id)
    return page.detail !== undefined ? this.apiCallSince(mark, this.to.resultMs) : true
  }

  /* ── comparisons ── */

  private outcomeDifference(op: UiOperation, s: PageSnapshot, expected: Json): Difference | null {
    if (expected['ok'] === true) {
      if (s.alert !== null) return { what: 'the outcome', expected: `the result ${q(op.success ?? '')}`, shown: `the error message ${q(s.alert)}` }
      if (s.status === null) return { what: 'the outcome', expected: `the result ${q(op.success ?? '')}`, shown: 'no result' }
      if (normalizeText(s.status.heading ?? '') !== normalizeText(op.success ?? '')) return { what: 'the title of the result', expected: op.success ?? '', shown: s.status.heading ?? 'no title' }
      return compareResult(this.map, op.result, s.status, expected)
    }
    const message = errorMessage(this.map, expected)
    if (s.status !== null) return { what: 'the outcome', expected: `the error message ${q(message)}`, shown: `the result ${q(s.status.heading ?? '')}` }
    if (s.alert === null) return { what: 'the outcome', expected: `the error message ${q(message)}`, shown: 'no error message' }
    return normalizeText(s.alert) === normalizeText(message) ? null : { what: 'the error message', expected: message, shown: s.alert }
  }

  private detailDifference(page: UiPage, s: PageSnapshot, expected: Json): Difference | null {
    const detail = page.detail
    if (detail === undefined) return null
    const name = detail.region
    if (s.detail === null) return { what: `the ${q(name)} panel`, expected: 'visible', shown: 'missing' }
    if (expected['ok'] === true) {
      if (s.detailAlert !== null) return { what: `the ${q(name)} panel`, expected: 'the record', shown: `the message ${q(s.detailAlert)}` }
      if (s.detail.pairs.length === 0 && s.detail.tables.length === 0) return { what: `the ${q(name)} panel`, expected: 'the record', shown: 'an empty panel' }
      return compareResult(this.map, detail.result, s.detail, expected)
    }
    const message = errorMessage(this.map, expected)
    if (s.detailAlert === null) return { what: `the ${q(name)} panel`, expected: `the message ${q(message)}`, shown: s.detail.pairs.length > 0 ? 'a record' : 'no message' }
    return normalizeText(s.detailAlert) === normalizeText(message) ? null : { what: `the message of the ${q(name)} panel`, expected: message, shown: s.detailAlert }
  }

  private say(d: Difference): string {
    return `${d.what} should show ${d.expected}; the screen shows ${d.shown}`
  }

  /* ── the common rules ── */

  private checkNoFullNavigation(doing: string): void {
    if (this.t.documents > 1) {
      this.t.documents = 1
      throw new StepFailure('navigation', `${doing}, the browser loaded a whole new page: after the first load the application must change screens without a full-page navigation.`)
    }
  }

  /** Reloads the current deep link: same page, same record, same session context. */
  private async checkDeepLink(page: UiPage, before: PageSnapshot): Promise<void> {
    this.t.deepLinkChecked = true
    const url = new URL(this.page.url()).pathname
    try {
      await this.page.reload({ timeout: this.to.shellMs, waitUntil: 'load' })
      await this.page.getByRole('heading', { name: page.title, exact: true, level: 1 }).waitFor({ state: 'visible', timeout: this.to.shellMs })
    } catch {
      throw new StepFailure('navigation', `Reloading the browser on ${url} does not bring back the ${q(page.title)} page: a deep link must work after a reload.`)
    }
    this.t.documents = 1
    const now = new URL(this.page.url()).pathname
    if (now !== url) throw new StepFailure('navigation', `Reloading the browser on ${url} (${q(page.title)} page) leads to ${now}: a deep link must stay on the same address and show the same record after a reload.`)
    const d = await this.until(page, this.to.resultMs, (s) => {
      if (before.detail === null) return null
      if (s.detail === null) return { what: `the ${q(page.detail?.region ?? '')} panel`, expected: 'the same record as before the reload', shown: 'no panel' }
      return JSON.stringify(s.detail) === JSON.stringify(before.detail) && s.detailAlert === before.detailAlert
        ? null
        : { what: `the ${q(page.detail?.region ?? '')} panel`, expected: 'the same record as before the reload', shown: s.detail.pairs.length === 0 && s.detailAlert === null ? 'an empty panel' : 'something else' }
    })
    if (d !== null) throw new StepFailure('navigation', `After reloading the browser on ${url} (${q(page.title)} page), ${this.say(d)}: a deep link must show the same record after a reload.`)
    const c = this.map.context
    const ctx = this.form(c.name)
    for (const [field, wanted] of [
      [c.tenant?.label, this.t.tenant],
      [c.actor?.label, this.t.actor],
      [c.version?.label, this.t.version],
    ] as const) {
      if (field === undefined) continue
      let shown = ''
      try {
        shown = await ctx.getByLabel(field, { exact: true }).inputValue({ timeout: this.to.actionMs })
      } catch {
        shown = '(field missing)'
      }
      if (shown !== wanted) {
        throw new StepFailure('navigation', `After reloading the browser, the ${q(field)} field of the ${q(c.name)} bar should still be ${q(wanted)}; the screen shows ${q(shown)}: the session context must be kept across reloads.`)
      }
    }
  }

  /** The service's own answer for the detail view, asked with the same headers as the application. */
  private async detailTruth(view: UiView, page: UiPage, id: string, step: UiStep): Promise<Json | null> {
    const op = view.operations.find((o) => o.kind === 'detail' && o.page === page.id)
    if (op === undefined) return null
    const tenant = this.t.tenant === '' ? 'default' : this.t.tenant
    const path = op.http.path.replace('{tenant}', encodeURIComponent(tenant)).replace(`{${op.identifier?.param ?? ''}}`, encodeURIComponent(id))
    const headers: Record<string, string> = { 'X-Request-Time': step.at }
    if (this.map.context.actor !== undefined && this.t.actor !== '') headers['X-Actor'] = this.t.actor
    if (view.version !== null) headers['X-Api-Version'] = view.version
    try {
      const r = await this.context.request.get(`${this.baseUrl}${path}`, { headers, timeout: this.to.resultMs })
      const body = (await r.json()) as unknown
      return body !== null && typeof body === 'object' ? (body as Json) : null
    } catch {
      return null
    }
  }

  /* ── one step ── */

  async step(index: number, step: UiStep, isLast: boolean): Promise<void> {
    await timed('clock', () => bounded(this.context.setExtraHTTPHeaders({ 'X-Request-Time': step.at }), this.to.actionMs, 'setting the clock'))
    const plan = planStep(this.map, step)
    const expected = step.expect.response as Json
    const requestId = typeof step.args['request_id'] === 'string' ? `${step.tenant ?? ''}|${step.args['request_id']}` : null

    if (plan.kind === 'unplayable') {
      if (plan.reason === 'topic' && this.input.sendTopicCommand !== undefined) {
        const got = await bounded(this.input.sendTopicCommand(step), 60_000, 'topic command').catch(() => null)
        if (got === null) throw new Incomplete(`step ${String(index + 1)} (${step.op}) goes through a topic and its command got no answer`)
        if (canonicalJson(got) !== canonicalJson(expected)) throw new Incomplete(`step ${String(index + 1)} (${step.op}) goes through a topic, has no screen, and was answered differently from the model`)
        if (isLast) this.lastStepUnverified = true
        this.skipped += 1
        return
      }
      this.skipOrStop(index, step, plan.reason, plan.detail, isLast, requestId)
      return
    }
    if (requestId !== null && this.t.tainted.has(requestId)) {
      throw new Incomplete(`step ${String(index + 1)} reuses a request reference that an earlier step, which no screen could send, may have recorded`)
    }

    const { view, page, operation } = plan
    await timed('context', () => this.setContext(step, view))
    await timed('goto', () => this.goTo(page))
    this.checkNoFullNavigation(`While going to the ${q(page.title)} page`)

    if (operation.kind === 'detail') {
      const id = plan.target as string
      const asked = await timed('select', () => this.select(page, id))
      if (!asked) throw new StepFailure('action', `On the ${q(page.title)} page, after typing ${q(id)} in ${q(page.target?.label ?? '')} and pressing ${q(page.target?.button ?? '')}, nothing happens: the ${q(page.detail?.region ?? '')} panel is not loaded.`)
      const d = await this.until(page, this.to.resultMs, (s) => this.detailDifference(page, s, expected))
      this.checkNoFullNavigation(`After pressing ${q(page.target?.button ?? '')} on the ${q(page.title)} page`)
      if (d !== null) {
        throw new StepFailure(d.oracle === true ? 'crash' : 'result', `On the ${q(page.title)} page, after typing ${q(id)} in ${q(page.target?.label ?? '')} and pressing ${q(page.target?.button ?? '')}, ${this.say(d)}.`)
      }
      this.played += 1
      if (!this.t.deepLinkChecked && expected['ok'] === true) await this.checkDeepLink(page, await this.snapshot(page))
      return
    }

    const form = operation.form as NonNullable<UiOperation['form']>
    const where = `On the ${q(page.title)} page, in the ${q(form.name)} form`
    if (plan.target !== null && this.t.target.get(page.id) !== plan.target) await timed('select', () => this.select(page, plan.target as string))
    const locator = this.form(form.name)

    // Fill the form, step by step.
    for (let k = 0; k < form.steps.length; k += 1) {
      const fs = form.steps[k] as (typeof form.steps)[number]
      const button = fs.next ?? form.submit
      const blockedHere = plan.blocked !== null && fs.fields.some((f) => f.arg === plan.blocked?.arg)
      const firstRequired = fs.fields.find((f) => f.required)
      // Once per operation and sequence: with a required field emptied, the button must be disabled.
      const checkKey = `${view.version ?? ''}/${operation.op}/${String(k)}`
      if (firstRequired !== undefined && !blockedHere && !this.t.disabledChecked.has(checkKey)) {
        this.t.disabledChecked.add(checkKey)
        for (const f of fs.fields) await this.fill(locator, f, f.arg === firstRequired.arg ? '' : (plan.inputs.get(f.arg) ?? ''), where)
        await this.expectDisabled(locator, button, `${where}, with the required field ${q(firstRequired.label)} left empty`)
      }
      for (const f of fs.fields) await this.fill(locator, f, plan.inputs.get(f.arg) ?? '', where)
      if (blockedHere) {
        await this.expectDisabled(locator, button, `${where}, with the required field ${q(plan.blocked?.label ?? '')} left empty`)
        // Nothing was sent. Leave the page so that a multi-step form starts again from its first step.
        if (form.steps.length > 1) await this.leave()
        this.skipOrStop(index, step, 'argument', 'a required field is empty: the form cannot be sent', isLast, requestId)
        return
      }
      if (fs.next !== undefined) {
        const next = fs.next
        await this.act(`${where}, the ${q(next)} button cannot be pressed once the fields of the step are filled.`, () => locator.getByRole('button', { name: next, exact: true }).click({ timeout: this.to.actionMs }))
      }
    }

    // Submit, through the confirmation dialog when there is one.
    const submit = locator.getByRole('button', { name: form.submit, exact: true })
    let mark = this.apiCalls
    const started = this.apiStarted
    const confirmDialog = operation.confirm !== undefined ? this.page.getByRole('dialog', { name: operation.confirm.title, exact: true }) : null
    await timed('submit', () =>
      this.press(submit, confirmDialog !== null ? this.shows(confirmDialog) : (ms) => this.waitFor(() => this.apiStarted > started, ms), `${where}, the ${q(form.submit)} button cannot be pressed once the form is filled.`),
    )
    if (operation.confirm !== undefined) {
      const c = operation.confirm
      const dialog = this.page.getByRole('dialog', { name: c.title, exact: true })
      const opens = `${where}, after pressing ${q(form.submit)}, the confirmation dialog ${q(c.title)} should open before anything is sent; `
      try {
        await dialog.waitFor({ state: 'visible', timeout: this.to.actionMs })
      } catch {
        throw new StepFailure('action', `${opens}no such dialog appears.`)
      }
      if (this.apiCalls > mark) throw new StepFailure('action', `${opens}the request was sent without waiting for the confirmation.`)
      if (!this.t.cancelTried) {
        this.t.cancelTried = true
        await this.act(`In the ${q(c.title)} dialog, the ${q(c.cancel)} button cannot be pressed.`, () => dialog.getByRole('button', { name: c.cancel, exact: true }).click({ timeout: this.to.actionMs }))
        try {
          await dialog.waitFor({ state: 'hidden', timeout: this.to.actionMs })
        } catch {
          throw new StepFailure('action', `In the ${q(c.title)} dialog, pressing ${q(c.cancel)} should close the dialog; it stays open.`)
        }
        if (this.apiCalls > mark) throw new StepFailure('action', `In the ${q(c.title)} dialog, pressing ${q(c.cancel)} should send nothing; the action was sent anyway.`)
        await this.act(`${where}, the ${q(form.submit)} button cannot be pressed again after closing the dialog with ${q(c.cancel)}.`, () => submit.click({ timeout: this.to.actionMs }))
        try {
          await dialog.waitFor({ state: 'visible', timeout: this.to.actionMs })
        } catch {
          throw new StepFailure('action', `${opens}it does not open the second time.`)
        }
      }
      mark = this.apiCalls
      const before = this.apiStarted
      await this.press(dialog.getByRole('button', { name: c.confirm, exact: true }), (ms) => this.waitFor(() => this.apiStarted > before, ms), `In the ${q(c.title)} dialog, the ${q(c.confirm)} button cannot be pressed.`)
    }
    const sent = await timed('wait-api', () => this.apiCallSince(mark, this.to.resultMs))
    const after = `${where}, after pressing ${q(form.submit)}${operation.confirm !== undefined ? ` and ${q(operation.confirm.confirm)}` : ''}`
    if (!sent) {
      const s = await this.snapshot(page).catch(() => null)
      if (s !== null && s.dialog !== null && operation.confirm === undefined) throw new StepFailure('action', `${after}, a dialog ${q(s.dialog)} opens although this action has no confirmation.`)
      throw new StepFailure('action', `${after}, nothing happens: no result and no error message appear.`)
    }
    const d = await this.until(page, this.to.resultMs, (s) => this.outcomeDifference(operation, s, expected))
    this.checkNoFullNavigation(after)
    if (d !== null) throw new StepFailure(d.oracle === true ? 'crash' : 'result', `${after}, ${this.say(d)}.`)
    this.played += 1

    // The detail view of the selected record must now be up to date, without a reload.
    if (expected['ok'] === true && operation.refreshesDetail && plan.target !== null && page.detail !== undefined) {
      const truth = await timed('truth', () => this.detailTruth(view, page, plan.target as string, step))
      if (truth !== null) {
        const dd = await this.until(page, this.to.resultMs, (s) => this.detailDifference(page, s, truth))
        this.checkNoFullNavigation(after)
        if (dd !== null) {
          throw new StepFailure(dd.oracle === true ? 'crash' : 'detail', `${after}, the ${q(page.detail.region)} panel of ${q(plan.target)} should be up to date without reloading the page: ${this.say(dd)}.`)
        }
        if (!this.t.deepLinkChecked && truth['ok'] === true) await this.checkDeepLink(page, await this.snapshot(page))
      }
    }
  }

  private async fill(form: Locator, f: { label: string; type: string }, text: string, where: string): Promise<void> {
    const field = form.getByLabel(f.label, { exact: true })
    await this.act(`${where}, the ${q(f.label)} field cannot be ${text === '' ? 'emptied' : `set to ${q(text)}`}.`, () =>
      timed('fill', () => (f.type === 'choice' ? field.selectOption(text, { timeout: this.to.actionMs }).then(() => undefined) : field.fill(text, { timeout: this.to.actionMs }))),
    )
  }

  private async expectDisabled(form: Locator, button: string, when: string): Promise<void> {
    let disabled = false
    try {
      disabled = await form.getByRole('button', { name: button, exact: true }).isDisabled({ timeout: this.to.actionMs })
    } catch {
      throw new StepFailure('action', `${when}, the ${q(button)} button cannot be found.`)
    }
    if (!disabled) throw new StepFailure('action', `${when}, the ${q(button)} button should be disabled; it can be pressed.`)
  }

  /** Back to the home page through the menu (forms are reset when their page is left). */
  private async leave(): Promise<void> {
    const nav = this.page.getByRole('navigation', { name: this.map.navigation.name, exact: true })
    await this.act(`From the menu, the link ${q(this.map.home.title)} cannot be clicked.`, () => nav.getByRole('link', { name: this.map.home.title, exact: true }).click({ timeout: this.to.actionMs }))
    this.t.page = null
    this.t.target.clear()
  }

  /** A step no screen can play: skipped when the model refuses it (no effect), otherwise the sequence stops there. */
  private skipOrStop(index: number, step: UiStep, reason: UnplayableReason, detail: string, isLast: boolean, requestId: string | null): void {
    if (step.expect.response['ok'] === true) throw new Incomplete(`step ${String(index + 1)} (${step.op}) cannot be played through a screen (${reason}: ${detail}) and the model accepts it`)
    if (reason === 'topic') throw new Incomplete(`step ${String(index + 1)} (${step.op}) goes through a topic and no sendTopicCommand was given`)
    if (requestId !== null) this.t.tainted.add(requestId)
    if (isLast) this.lastStepUnverified = true
    this.skipped += 1
  }

  crashNote(): string {
    return this.pageErrors.length > 0 ? ` (the page reported an error: ${this.pageErrors[0] ?? ''})` : ''
  }
}

/* ═══════════════════════════════════════════════════ retired screens */

/**
 * Operations that are not in the period's contract must have no screen: their
 * page shows "page not found" or, when the page exists for other operations,
 * does not offer the action. Returns a symptom, or null.
 */
export async function checkRetiredScreens(input: { baseUrl: string; periodIndex: number; revision?: number; browser: Browser; timeouts?: Partial<UiTimeouts> }): Promise<string | null> {
  const to = { ...UI_DEFAULT_TIMEOUTS, ...(input.timeouts ?? {}) }
  const map = uiMap(input.periodIndex, input.revision ?? 0)
  const retired = uiRetiredScreens(input.periodIndex, input.revision ?? 0)
  if (retired.length === 0) return null
  const routes = new Map<string, string>()
  for (const v of map.views) for (const p of v.pages) routes.set(p.route, p.title)
  let context: BrowserContext | null = null
  try {
    context = await input.browser.newContext()
    const page = await context.newPage()
    const byRoute = new Map<string, typeof retired>()
    for (const r of retired) byRoute.set(r.route, [...(byRoute.get(r.route) ?? []), r])
    for (const [route, screens] of byRoute) {
      const title = routes.get(route) ?? map.notFound.title
      try {
        await page.goto(`${input.baseUrl}${route}`, { timeout: to.shellMs, waitUntil: 'load' })
        await page.getByRole('navigation', { name: map.navigation.name, exact: true }).waitFor({ state: 'visible', timeout: to.shellMs })
      } catch {
        return `Opening ${route} directly does not show the application's menu (${q(map.navigation.name)}).`
      }
      const heading = page.getByRole('heading', { level: 1 }).first()
      let shown = ''
      try {
        await heading.waitFor({ state: 'visible', timeout: to.actionMs })
        shown = normalizeText(await heading.innerText({ timeout: to.actionMs }))
      } catch {
        shown = ''
      }
      if (!routes.has(route) && shown !== map.notFound.title) {
        return `Opening ${route} directly should show ${q(map.notFound.title)}: no operation of this period's contract has a screen there; the screen shows ${shown === '' ? 'no title' : q(shown)}.`
      }
      for (const s of screens) {
        if (s.version === 'v2' && map.views.length < 2) continue
        const n = s.button !== null ? await page.getByRole('button', { name: s.button, exact: true }).count() : s.region !== null ? await page.getByRole('region', { name: s.region, exact: true }).count() : 0
        if (n > 0) {
          return s.button !== null
            ? `The ${q(title)} page (${route}) still offers the ${q(s.button)} button, but its operation is not in this period's contract: the screen must not offer it.`
            : `The ${q(title)} page (${route}) still shows the ${q(s.region ?? '')} panel, but its operation is not in this period's contract: the screen must not show it.`
        }
      }
    }
    return null
  } catch {
    return 'The application stopped responding while its pages were being opened one by one.'
  } finally {
    await context?.close().catch(() => undefined)
  }
}

/* ═══════════════════════════════════════════════════════ entry point */

function loadChromium(): { launch(options?: Record<string, unknown>): Promise<Browser> } {
  const require = createRequire(import.meta.url)
  return (require('playwright') as { chromium: { launch(options?: Record<string, unknown>): Promise<Browser> } }).chromium
}

/** Replays through the UI sequences produced by the reference model. One verdict per sequence, in order. */
export async function playUiSequences(input: PlayUiSequencesInput): Promise<UiVerdict[]> {
  const to: UiTimeouts = { ...UI_DEFAULT_TIMEOUTS, ...(input.timeouts ?? {}) }
  const verdicts: UiVerdict[] = []
  const failAll = (symptom: string): UiVerdict[] => input.sequences.map((s, i) => ({ clause: s.clause, passed: false, failedStep: 0, kind: 'crash' as const, symptom, sequence: i }))
  let map: UiMap
  try {
    map = uiMap(input.periodIndex, input.revision ?? 0)
  } catch (e) {
    return failAll(`The UI oracle has no screen map for this period and revision (${e instanceof Error ? e.message : String(e)}).`)
  }
  let browser: Browser
  let own = false
  try {
    browser = input.browser ?? (await bounded(loadChromium().launch(), 60_000, 'browser launch'))
    own = input.browser === undefined
  } catch (e) {
    return failAll(`The test browser could not be started (${e instanceof Error ? e.message.split('\n')[0] : String(e)}).`)
  }
  const baseUrl = input.baseUrl.replace(/\/+$/u, '')
  let shellDown = 0
  try {
    for (let i = 0; i < input.sequences.length; i += 1) {
      const seq = input.sequences[i] as UiSequence
      const verdict: UiVerdict = { clause: seq.clause, passed: true, sequence: i }
      if (shellDown >= 3) {
        Object.assign(verdict, { passed: false, failedStep: 0, kind: 'crash', symptom: verdicts[verdicts.length - 1]?.symptom ?? 'The application does not load.' })
        verdicts.push(verdict)
        input.onProgress?.(i + 1, input.sequences.length, verdict)
        continue
      }
      let context: BrowserContext | null = null
      let player: SequencePlayer | null = null
      let at = 0
      const run = async (): Promise<void> => {
        if (input.reset !== undefined) await input.reset()
        context = await browser.newContext()
        const page = await context.newPage()
        player = new SequencePlayer(map, baseUrl, context, page, to, input)
        await player.open()
        for (at = 0; at < seq.steps.length; at += 1) {
          await player.step(at, seq.steps[at] as UiStep, at === seq.steps.length - 1)
          if (seq.restartAfter === at + 1 && input.restart !== undefined && at + 1 < seq.steps.length) await input.restart()
        }
      }
      try {
        await bounded(run(), to.sequenceBaseMs + seq.steps.length * to.sequencePerStepMs, 'sequence')
        shellDown = 0
      } catch (e) {
        const p = player as SequencePlayer | null
        if (e instanceof Incomplete) {
          verdict.incomplete = { at, reason: e.reason }
          verdict.lastStepUnverified = true
        } else if (e instanceof StepFailure) {
          Object.assign(verdict, { passed: false, failedStep: at, kind: e.kind, symptom: e.symptom })
          if (e.kind === 'crash' && at === 0 && (p === null || p.played === 0)) shellDown += 1
        } else {
          const message = e instanceof Error ? e.message.split('\n')[0] : String(e)
          Object.assign(verdict, {
            passed: false,
            failedStep: at,
            kind: 'crash',
            symptom: message?.startsWith('timeout: sequence')
              ? `The application became too slow to follow: step ${String(at + 1)} of the scenario was still not finished when the time allowed for the whole scenario ran out.`
              : `The application stopped responding at step ${String(at + 1)} of the scenario${p?.crashNote() ?? ''}.`,
          })
        }
      }
      const p = player as SequencePlayer | null
      if (p !== null) {
        verdict.played = p.played
        verdict.skipped = p.skipped
        if (p.lastStepUnverified && verdict.passed) verdict.lastStepUnverified = true
      }
      await (context as BrowserContext | null)?.close().catch(() => undefined)
      verdicts.push(verdict)
      input.onProgress?.(i + 1, input.sequences.length, verdict)
    }
    // Screens of operations that are not in the contract: one check per call, reported on the first passing verdict.
    if (input.checkRetiredScreens !== false && shellDown < 3 && verdicts.length > 0) {
      const symptom = await bounded(checkRetiredScreens({ baseUrl, periodIndex: input.periodIndex, revision: input.revision ?? 0, browser, timeouts: to }), 120_000, 'retired screens').catch(() => null)
      const first = verdicts.find((v) => v.passed)
      if (symptom !== null && first !== undefined) Object.assign(first, { passed: false, failedStep: 0, kind: 'navigation', symptom })
    }
  } finally {
    if (own) await browser.close().catch(() => undefined)
  }
  return verdicts
}
