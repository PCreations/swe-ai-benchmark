// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — how one F-PLATFORM step is played through the screens.
//
// Pure (no browser): given the UI map and a step, says which screen serves it
// and what the user types, or why the screens cannot play it. The driver
// executes the plan; the calibration and the README use it to count what the
// UI oracle cannot verify.
// ─────────────────────────────────────────────────────────────────────────────
import { inputText } from './formats.js'
import { uiTopicOperations, uiViewFor, type UiField, type UiMap, type UiOperation, type UiPage, type UiView } from './ui-map.js'

export interface UiStep {
  readonly op: string
  readonly args: Readonly<Record<string, unknown>>
  readonly at: string
  readonly tenant?: string
  readonly actor?: string
  readonly version?: string
  readonly expect: { readonly clause?: string; readonly response: Readonly<Record<string, unknown>> }
}

export interface UiSequence {
  readonly clause: string
  readonly steps: readonly UiStep[]
  /** The service is restarted (input.restart) after this many steps. */
  readonly restartAfter?: number
}

export type UnplayableReason =
  | 'topic' // the operation goes through a Kafka topic: it has no screen
  | 'no-screen' // unknown operation, operation of the other contract version, or not in the period's contract
  | 'version' // a contract version the screens cannot select
  | 'argument' // an argument the form cannot carry (unknown name, wrong type, value outside a choice list)
  | 'identifier' // no usable resource identifier

export type StepPlan =
  | {
      readonly kind: 'play'
      readonly view: UiView
      readonly page: UiPage
      readonly operation: UiOperation
      /** Resource to select on the page (operations that act on the page's resource, and detail reads). */
      readonly target: string | null
      /** Text typed in each form field (arg -> text; '' leaves the field empty). */
      readonly inputs: ReadonlyMap<string, string>
      /** A required field is empty: the submit button must be disabled and nothing is sent. */
      readonly blocked: UiField | null
    }
  | { readonly kind: 'unplayable'; readonly reason: UnplayableReason; readonly detail: string }

const TOPICS = new Set(uiTopicOperations())

export function planStep(map: UiMap, step: Pick<UiStep, 'op' | 'args' | 'version'>): StepPlan {
  if (TOPICS.has(step.op)) return { kind: 'unplayable', reason: 'topic', detail: `${step.op} is sent on a topic` }
  if (map.views.length > 1 && step.version !== undefined && step.version !== 'v1' && step.version !== 'v2') {
    return { kind: 'unplayable', reason: 'version', detail: `contract version ${JSON.stringify(step.version)}` }
  }
  const view = uiViewFor(map, step.version)
  const operation = view.operations.find((o) => o.op === step.op)
  if (operation === undefined) return { kind: 'unplayable', reason: 'no-screen', detail: `no screen for ${step.op}` }
  const page = view.pages.find((p) => p.id === operation.page) as UiPage
  const args = { ...step.args }
  let target: string | null = null
  if (operation.identifier?.from === 'target') {
    const id = args[operation.identifier.arg]
    if (typeof id !== 'string' || id === '' || id !== id.trim()) return { kind: 'unplayable', reason: 'identifier', detail: `no usable ${operation.identifier.arg}` }
    target = id
    delete args[operation.identifier.arg]
  }
  const fields = (operation.form?.steps ?? []).flatMap((s) => s.fields)
  const inputs = new Map<string, string>()
  let blocked: UiField | null = null
  for (const f of fields) {
    const v = args[f.arg]
    delete args[f.arg]
    const text = inputText(v, f.type)
    if (text === null) return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} = ${JSON.stringify(v)} cannot be typed in a ${f.type} field` }
    if (f.type === 'choice' && text !== '' && !(f.options ?? []).some((o) => o.value === text)) {
      return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} = ${JSON.stringify(v)} is not offered` }
    }
    if (f.type === 'text' && (text !== text.trim() || /[\r\n]/u.test(text))) return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} has outer spaces or line breaks` }
    if (text === '' && v !== undefined && f.type === 'text' && !f.required) return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} is an empty string` }
    if (text === '' && f.required && blocked === null) blocked = f
    inputs.set(f.arg, text)
  }
  const extra = Object.keys(args)
  if (extra.length > 0) return { kind: 'unplayable', reason: 'argument', detail: `no field for ${extra.join(', ')}` }
  return { kind: 'play', view, page, operation, target, inputs, blocked }
}
