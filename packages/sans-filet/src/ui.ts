// Branchement sur l'oracle d'interface du lot B (packages/ui-oracle), avec un
// bouchon tant qu'il n'est pas livre. Interface : docs/sans-filet/conception.md,
// etendue par la revision d'interface (entier 0..3).
import * as fs from 'node:fs'
import * as http from 'node:http'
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
}

export interface UiPlayInput {
  readonly baseUrl: string
  readonly periodIndex: number
  readonly revision: number
  readonly sequences: readonly PlatformTargetedSequence[]
  readonly restart?: () => Promise<void>
}

export interface UiContext {
  readonly step: number
  readonly arm: string
}

export interface UiOracle {
  /** 'bouchon' ou le chemin du module du lot B : persiste avec chaque controle. */
  readonly impl: string
  renderUiDoc(periodIndex: number, revision: number): string
  /** Resume de ce que change une refonte, si le lot B en fournit un. */
  describeRevisionChange(periodIndex: number, from: number, to: number): string | null
  playUiSequences(input: UiPlayInput, ctx: UiContext): Promise<UiVerdict[]>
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

/** Le bouchon : aucun navigateur. Verdict vert, sauf pour les clauses declarees en echec dans le manifeste
 *  (`interface.bouchon_echecs`) et si le service ne repond pas. */
export function stubOracle(m: Manifest): UiOracle {
  return {
    impl: 'bouchon',
    renderUiDoc(k, r) {
      const paths = contractOf(k)['paths']
      const ops: string[] = []
      if (isObj(paths)) for (const o of Object.values(paths)) if (isObj(o)) for (const d of Object.values(o)) if (isObj(d) && typeof d['operationId'] === 'string') ops.push(d['operationId'])
      return [
        `# Interface web — révision R${String(r)}`,
        '',
        "(Document provisoire : bouchon du conducteur, en attendant la carte d'interface du lot B.)",
        '',
        "L'application monopage est servie sous `/app/` par le service. Chaque opération du contrat a un écran :",
        '',
        ...ops.sort().map((o) => `- \`${o}\` : écran « ${o} » (révision R${String(r)})`),
        '',
      ].join('\n')
    },
    describeRevisionChange(_k, from, to) {
      return `Les écrans passent de la révision R${String(from)} à la révision R${String(to)} : libellés, navigation, emplacement des actions et formats changent ; \`docs/ui.md\` décrit la nouvelle version.`
    },
    async playUiSequences(input, ctx) {
      const up = (await health(input.baseUrl)) === 200
      return input.sequences.map((s): UiVerdict => {
        if (!up) return { clause: s.clause, passed: false, failedStep: 0, kind: 'crash', symptom: "L'application ne répond pas : la page d'accueil ne se charge pas." }
        const f = m.interface.bouchon_echecs.find((e) => e.clause === s.clause && e.etapes.includes(ctx.step) && (e.bras === undefined || e.bras === ctx.arm))
        if (f === undefined) return { clause: s.clause, passed: true }
        return {
          clause: s.clause,
          passed: false,
          failedStep: s.steps.length - 1,
          kind: 'result',
          symptom: `(bouchon) Écran de l'opération « ${s.steps[s.steps.length - 1]?.op ?? '?'} » : après l'envoi du formulaire, le résultat affiché ne correspond pas à ce que la règle demande.`,
        }
      })
    },
  }
}

/** Charge l'oracle : `auto` prend packages/ui-oracle/dist/index.js s'il existe, sinon le bouchon. */
export async function loadUiOracle(m: Manifest): Promise<UiOracle> {
  const here = path.dirname(fileURLToPath(import.meta.url))
  const lotB = path.resolve(here, '..', '..', 'ui-oracle', 'dist', 'index.js')
  const choice = m.interface.oracle
  if (choice === 'bouchon' || (choice === 'auto' && !fs.existsSync(lotB))) return stubOracle(m)
  const file = choice === 'auto' ? lotB : path.resolve(choice)
  const mod = (await import(pathToFileURL(file).href)) as Record<string, unknown>
  const play = mod['playUiSequences']
  const render = mod['renderUiDoc']
  if (typeof play !== 'function' || typeof render !== 'function') throw new Error(`oracle d'interface ${file} : playUiSequences ou renderUiDoc absent`)
  const describe = mod['describeUiRevisionChange']
  return {
    impl: file,
    renderUiDoc: (k, r) => String((render as (k: number, r: number) => unknown)(k, r)),
    describeRevisionChange: (k, from, to) => (typeof describe === 'function' ? String((describe as (k: number, a: number, b: number) => unknown)(k, from, to)) : null),
    playUiSequences: (input) => (play as (i: UiPlayInput) => Promise<UiVerdict[]>)(input),
  }
}
