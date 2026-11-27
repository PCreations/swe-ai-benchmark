// Binding to the UI oracle of lot B (packages/ui-oracle), with a stub until it is delivered. Interface:
// docs/sans-filet/conception.md, extended with the UI revision (integer 0..3).
import * as fs from 'node:fs'
import * as http from 'node:http'
import { createRequire } from 'node:module'
import * as path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

import type { PlatformTargetedSequence } from './bricks.js'
import { contractOf, type Manifest } from './plan.js'
import { isObj } from './util.js'

export interface UiVerdict {
  readonly clause: string
  readonly passed: boolean
  readonly failedStep?: number
  readonly symptom?: string
  readonly kind?: 'action' | 'result' | 'detail' | 'navigation' | 'crash'
  /** Rank of the sequence in the input (one verdict per sequence, in order). */
  readonly sequence?: number
  /** The sequence could not be played to its end through the screens: `passed` only vouches for the steps played. */
  readonly incomplete?: { readonly at: number; readonly reason: string }
  /** The last step (the one that discriminates the clause) was not verified through a screen. */
  readonly lastStepUnverified?: boolean
}

export interface UiPlayInput {
  readonly baseUrl: string
  readonly periodIndex: number
  readonly revision: number
  readonly sequences: readonly PlatformTargetedSequence[]
  readonly restart?: () => Promise<void>
  /** Empties the service's state; the oracle calls it before every sequence. */
  readonly reset?: () => Promise<void>
  /** Sends an operation that goes through a topic (no screen) and returns the model-shaped response. */
  readonly sendTopicCommand?: (step: { op: string; args: Record<string, unknown>; at: string; tenant?: string; actor?: string; version?: string }) => Promise<Record<string, unknown>>
}

export interface UiContext {
  readonly step: number
  readonly arm: string
}

export interface UiOracle {
  /** 'stub' or the path of the lot B module: persisted with every control. */
  readonly impl: string
  renderUiDoc(periodIndex: number, revision: number): string
  describeRevisionChange(periodIndex: number, from: number, to: number): string | null
  playUiSequences(input: UiPlayInput, ctx: UiContext): Promise<UiVerdict[]>
  /** Operations absent from the contract must have no screen (after a withdrawal). A symptom, or null. Asked apart
   *  from the sequences so that the finding is not pinned on an arbitrary clause. */
  checkRetiredScreens(baseUrl: string, periodIndex: number, revision: number): Promise<string | null>
}

function health(baseUrl: string): Promise<number> {
  return new Promise((resolve) => {
    const req = http.get(`${baseUrl}/health`, { timeout: 5000 }, (res) => {
      res.resume()
      resolve(res.statusCode ?? 0)
    })
    req.on('error', () => resolve(0))
    req.on('timeout', () => {
      req.destroy()
      resolve(0)
    })
  })
}

/** The stub: no browser. Every clause passes, except those declared failing in the manifest (`ui.stub_failures`)
 *  and when the service does not answer. */
export function stubOracle(m: Manifest): UiOracle {
  return {
    impl: 'stub',
    renderUiDoc(k, r) {
      const paths = contractOf(k)['paths']
      const ops: string[] = []
      if (isObj(paths)) for (const o of Object.values(paths)) if (isObj(o)) for (const d of Object.values(o)) if (isObj(d) && typeof d['operationId'] === 'string') ops.push(d['operationId'])
      return [
        `# Web interface — revision R${String(r)}`,
        '',
        '(Placeholder document: stub of the conductor, until the UI map of the UI-oracle package is delivered.)',
        '',
        'The single-page application is served under `/app/` by the service. Each operation of the contract has a screen:',
        '',
        ...ops.sort().map((o) => `- \`${o}\`: screen "${o}" (revision R${String(r)})`),
        '',
      ].join('\n')
    },
    describeRevisionChange(_k, from, to) {
      return `The screens move from revision R${String(from)} to revision R${String(to)}: labels, navigation, placement of actions and formats change; \`docs/ui.md\` describes the new version.`
    },
    checkRetiredScreens: () => Promise.resolve(null),
    async playUiSequences(input, ctx) {
      const up = (await health(input.baseUrl)) === 200
      return input.sequences.map((s, sequence): UiVerdict => {
        if (!up) return { clause: s.clause, passed: false, failedStep: 0, kind: 'crash', symptom: 'The application does not respond: the home page does not load.' }
        const f = m.ui.stub_failures.find((e) => e.clause === s.clause && e.steps.includes(ctx.step) && (e.arm === undefined || e.arm === ctx.arm))
        if (f === undefined) return { clause: s.clause, passed: true, sequence }
        return {
          clause: s.clause,
          passed: false,
          failedStep: s.steps.length - 1,
          kind: 'result',
          symptom: `(stub) Screen of operation "${s.steps[s.steps.length - 1]?.op ?? '?'}": after the form is submitted, the result shown is not what the rule requires.`,
        }
      })
    },
  }
}

/** Loads the oracle: `auto` takes packages/ui-oracle/dist/index.js if it exists, otherwise the stub. */
export async function loadUiOracle(m: Manifest): Promise<UiOracle> {
  const here = path.dirname(fileURLToPath(import.meta.url))
  const lotB = path.resolve(here, '..', '..', 'ui-oracle', 'dist', 'index.js')
  const choice = m.ui.oracle
  if (choice === 'stub' || (choice === 'auto' && !fs.existsSync(lotB))) return stubOracle(m)
  const file = choice === 'auto' ? lotB : path.resolve(choice)
  const mod = (await import(pathToFileURL(file).href)) as Record<string, unknown>
  const play = mod['playUiSequences']
  const render = mod['renderUiDoc']
  if (typeof play !== 'function' || typeof render !== 'function') throw new Error(`UI oracle ${file}: playUiSequences or renderUiDoc missing`)
  const describe = mod['describeUiRevisionChange']
  return {
    impl: file,
    renderUiDoc: (k, r) => String((render as (k: number, r: number) => unknown)(k, r)),
    describeRevisionChange: (k, from, to) => (typeof describe === 'function' ? String((describe as (k: number, a: number, b: number) => unknown)(k, from, to)) : null),
    // The retired-screens check is asked separately (below): inside the call it would be reported on the first
    // passing sequence, i.e. on an arbitrary clause.
    playUiSequences: (input) => (play as (i: UiPlayInput & { checkRetiredScreens: boolean }) => Promise<UiVerdict[]>)({ ...input, checkRetiredScreens: false }),
    async checkRetiredScreens(baseUrl, periodIndex, revision) {
      const check = mod['checkRetiredScreens']
      if (typeof check !== 'function') return null
      // Same Playwright as the oracle: resolved from its module (global install), not from this package.
      const pw = createRequire(file)('playwright') as { chromium: { launch(): Promise<{ close(): Promise<void> }> } }
      const browser = await pw.chromium.launch()
      try {
        return await (check as (i: { baseUrl: string; periodIndex: number; revision: number; browser: unknown }) => Promise<string | null>)({ baseUrl, periodIndex, revision, browser })
      } finally {
        await browser.close().catch(() => undefined)
      }
    },
  }
}
