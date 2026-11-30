# Support kit

The helpers the DSL factories and the bindings call, in full. Copy them into the shared
specification package (`src/spec/` and `src/support/`). They depend on nothing but the
TypeScript standard library (the token generator uses the global `crypto`, available in Node 19+
and every browser), and compile under `strict`, `noUncheckedIndexedAccess` and
`exactOptionalPropertyTypes`.

Export from the package only what a binding needs: `createDslContext`, `DslContext`,
`DslFactory`, `UniqueScope`, `AcceptanceSuite`, `Scenario`, `ScenarioNames` and
`scenarioByName`. `withDefaults`, `lendVerbs` and `reportInScenarioWords` stay internal to the
DSL factories.

Test the kit itself with the package's own specs (the only place in the package that imports a
test runner).

## Contents

- [`spec/acceptance-suite.ts`](#specacceptance-suitets)
- [`support/dsl-context.ts`](#supportdsl-contextts)
- [`support/unique-scope.ts`](#supportunique-scopets)
- [`support/alias-registry.ts`](#supportalias-registryts)
- [`support/with-defaults.ts`](#supportwith-defaultsts)
- [`support/lend-verbs.ts`](#supportlend-verbsts)
- [`support/report-in-scenario-words.ts`](#supportreport-in-scenario-wordsts)

## `spec/acceptance-suite.ts`

The suite and scenario types. `scenarioByName` plays one scenario of a suite by its name, which a binding playing only some scenarios needs.

```ts
export type Scenario<Dsl, Name extends string = string> = {
  readonly name: Name
  readonly run: (dsl: Dsl) => Promise<void>
}

export type AcceptanceSuite<Dsl, Names extends string = string> = {
  readonly feature: string
  readonly scenarios: readonly Scenario<Dsl, Names>[]
}

export type ScenarioName<Suite extends AcceptanceSuite<never>> =
  Suite['scenarios'][number]['name']

export type ScenarioNames<Suite extends AcceptanceSuite<never>> =
  readonly ScenarioName<Suite>[]

export function scenarioByName<Suite extends AcceptanceSuite<never>>(
  suite: Suite,
  name: ScenarioName<Suite>,
): Suite['scenarios'][number] {
  const scenario = suite.scenarios.find((candidate) => candidate.name === name)
  if (!scenario) {
    const available = suite.scenarios
      .map((candidate) => candidate.name)
      .join('\n  - ')
    throw new Error(
      `No scenario named "${name}" in suite "${suite.feature}". Available:\n  - ${available}`,
    )
  }
  return scenario
}
```

## `support/dsl-context.ts`

The scenario context: an alias registry plus a sequence. `createDslContext({ scope })` accepts a custom `UniqueScope` for a shared, persistent system.

```ts
import { createAliasRegistry } from './alias-registry.js'
import { createTokenScope } from './unique-scope.js'

import type { AliasRegistry } from './alias-registry.js'
import type { UniqueScope } from './unique-scope.js'

export type Sequence = {
  nextNumber(): number
}

export type DslContext = AliasRegistry & Sequence

export type DslFactory<Driver, Dsl> = (
  driver: Driver,
  context: DslContext,
) => Dsl

// Long enough that two scenarios, in this run or another, never share a token.
const SCENARIO_TOKEN_LENGTH = 12
const TOKEN_ALPHABET = 'abcdefghijklmnopqrstuvwxyz'

export function createDslContext(
  props: { scope?: UniqueScope } = {},
): DslContext {
  const scope = props.scope ?? createTokenScope(generateScenarioToken())
  return { ...createAliasRegistry(scope), ...createSequence() }
}

function createSequence(): Sequence {
  let last = 0
  return {
    nextNumber: () => {
      last += 1
      return last
    },
  }
}

// Letters only, so a number or a date a scenario searches for never matches
// inside a token.
function generateScenarioToken(): string {
  const random = crypto.getRandomValues(new Uint8Array(SCENARIO_TOKEN_LENGTH))
  return Array.from(
    random,
    (value) => TOKEN_ALPHABET[value % TOKEN_ALPHABET.length],
  ).join('')
}
```

## `support/unique-scope.ts`

The default uniquifying strategy: a random per-scenario token leading every aliased value.

```ts
const SEGMENT_SEPARATOR = '_'
const EMAIL_LOCAL_PART_MAX_LENGTH = 64

// A strategy leads the value with its scope, so every value one scenario (or one
// run) creates shares a recognisable prefix: it never collides with another
// scenario's, and a clean-up job can find it.
export type UniqueScope = {
  alias(value: string): string
  aliasEmail(email: string): string
}

export function createTokenScope(token: string): UniqueScope {
  const scoped = (value: string): string =>
    `${token}${SEGMENT_SEPARATOR}${value}`

  return {
    alias: scoped,
    aliasEmail(email: string): string {
      const domainAt = email.lastIndexOf('@')
      if (domainAt <= 0 || domainAt === email.length - 1) {
        throw new Error(
          `"${email}" is not an email address, so it cannot be made unique to the scenario.`,
        )
      }
      const aliased = scoped(email)
      const localPartLength = aliased.lastIndexOf('@')
      if (localPartLength > EMAIL_LOCAL_PART_MAX_LENGTH) {
        throw new Error(
          `Making "${email}" unique to the scenario gives a ${localPartLength}-character local part, ` +
            `over the ${EMAIL_LOCAL_PART_MAX_LENGTH} an address allows. Shorten the address the scenario uses.`,
        )
      }
      return aliased
    },
  }
}
```

## `support/alias-registry.ts`

Aliases identities on the way in and reads them back with `unalias`. A number keeps its written form; only its last digits are shifted.

```ts
import type { UniqueScope } from './unique-scope.js'

export type AliasRegistry = {
  alias(name: string): string
  aliasEmail(email: string): string
  aliasNumber(written: string): string
  unalias(text: string): string
}

type Translation = { aliased: string; isNumber: boolean; name: string }

const NUMBER_BLOCK_LENGTH = 4
const FNV_OFFSET_BASIS = 0x811c9dc5
const FNV_PRIME = 0x01000193

export function createAliasRegistry(scope: UniqueScope): AliasRegistry {
  const translations = new Map<string, Translation>()
  const numbersByPrefix = new Map<string, string>()
  const numberShift = deriveNumberShift(scope)

  const remember = (props: Translation): string => {
    translations.set(props.aliased, props)
    return props.aliased
  }

  return {
    alias: (name) =>
      remember({ aliased: scope.alias(name), name, isNumber: false }),
    aliasEmail: (email) =>
      remember({
        aliased: scope.aliasEmail(email),
        name: email,
        isNumber: false,
      }),
    aliasNumber: (written) => {
      const digits = extractDigits(written)
      if (digits === '') {
        throw new Error(
          `"${written}" has no digit, so the scenario cannot make it unique as a number.`,
        )
      }
      const blockLength = Math.min(NUMBER_BLOCK_LENGTH, digits.length)
      const prefix = `${digits.length}:${digits.slice(0, -blockLength)}`
      const known = numbersByPrefix.get(prefix)
      if (known !== undefined && extractDigits(known) !== digits) {
        throw new Error(
          `"${written}" and "${known}" differ only in their last ${blockLength} digits, ` +
            'which the scenario shifts to stay unique, so their order would not hold. ' +
            'Make the numbers differ earlier.',
        )
      }
      numbersByPrefix.set(prefix, known ?? written)
      const block = shiftDigits({
        digits: digits.slice(-blockLength),
        shift: numberShift,
      })
      return remember({
        aliased: replaceLastDigits({ written, block }),
        name: written,
        isNumber: true,
      })
    },
    unalias: (text) =>
      [...translations.values()]
        .sort((first, second) => second.aliased.length - first.aliased.length)
        .reduce(
          (translated, translation) =>
            readBack({ text: translated, translation }),
          text,
        ),
  }
}

// A number is read back only where it stands whole: a shorter number's alias can
// sit inside a longer one's digits.
function readBack(props: { text: string; translation: Translation }): string {
  const { aliased, name, isNumber } = props.translation
  if (!isNumber) return props.text.split(aliased).join(name)
  return props.text.replaceAll(
    new RegExp(`(?<!\\d)${escapeRegExp(aliased)}(?!\\d)`, 'g'),
    () => name,
  )
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function deriveNumberShift(scope: UniqueScope): number {
  return [...scope.alias('')].reduce(
    (current, character) =>
      Math.imul(current ^ (character.codePointAt(0) ?? 0), FNV_PRIME) >>> 0,
    FNV_OFFSET_BASIS,
  )
}

// Shifting rather than replacing keeps two distinct numbers distinct, and every
// writing of one number ends on the same shifted digits.
function shiftDigits(props: { digits: string; shift: number }): string {
  const modulus = 10 ** props.digits.length
  return String(
    (Number(props.digits) + (props.shift % modulus)) % modulus,
  ).padStart(props.digits.length, '0')
}

function replaceLastDigits(props: { block: string; written: string }): string {
  return [...props.written].reduceRight(
    ({ text, block }, character) =>
      /\d/.test(character) && block !== ''
        ? { text: `${block.slice(-1)}${text}`, block: block.slice(0, -1) }
        : { text: `${character}${text}`, block },
    { text: '', block: props.block },
  ).text
}

function extractDigits(written: string): string {
  return written.replaceAll(/\D/g, '')
}
```

## `support/with-defaults.ts`

Fills the fields a scenario did not state. Its return type makes the defaulted fields required, as the driver contract demands.

```ts
type Shared<T> = T extends readonly (infer E)[] ? readonly E[] : T

type Filled<P, K> = K extends keyof P ? Shared<Exclude<P[K], undefined>> : never

export type WithDefaults<P, D> = Omit<P, keyof D> & {
  [K in keyof D]-?: Filled<P, K>
}

export function withDefaults<
  P extends object,
  D extends { [K in keyof D]-?: Filled<P, K> },
>(props: { defaults: D; stated: P }): WithDefaults<P, D> {
  const filled: Record<string, unknown> = { ...props.defaults }
  for (const [key, value] of Object.entries(props.stated)) {
    if (value !== undefined) filled[key] = value
  }
  // Safe cast: every key `WithDefaults` makes required is filled from
  // `defaults`, and a stated value only replaces it with one of the same field.
  return filled as WithDefaults<P, D>
}
```

## `support/lend-verbs.ts`

Borrows some verbs of another area's DSL from their owner's factory, and fails at run time when a lent verb reaches a driver step it was not lent.

```ts
import type { DslFactory } from './dsl-context.js'

export function lendVerbs<
  Driver extends object,
  Dsl extends object,
  Verb extends keyof Dsl & string,
>(props: {
  factory: DslFactory<Driver, Dsl>
  verbs: readonly Verb[]
}): DslFactory<Pick<Driver, Extract<Verb, keyof Driver>>, Pick<Dsl, Verb>> {
  const lent = new Set<PropertyKey>(props.verbs)
  return (driver, context) => {
    const lentDriver = new Proxy(driver, {
      get(target, property) {
        if (typeof property === 'string' && !lent.has(property)) {
          throw new Error(
            `The DSL that owns the lent verbs reaches "${property}" on the driver, a verb it was not lent. Lend it too.`,
          )
        }
        const step: unknown = Reflect.get(target, property)
        return typeof step === 'function' ? step.bind(target) : step
      },
    })
    // Safe cast: the proxy refuses every verb outside the lent ones at runtime.
    const dsl = props.factory(lentDriver as Driver, context)
    const picked: Partial<Pick<Dsl, Verb>> = {}
    for (const verb of props.verbs) picked[verb] = dsl[verb]
    // Safe cast: every lent verb was copied from the owner's DSL just above.
    return picked as Pick<Dsl, Verb>
  }
}
```

## `support/report-in-scenario-words.ts`

Wraps a driver so a failing step is reported in the scenario's words: its message, stack and compared `actual` / `expected` are read back through `unalias`.

```ts
import type { AliasRegistry } from './alias-registry.js'

type Translator = Pick<AliasRegistry, 'unalias'>

const COMPARED_VALUES = ['actual', 'expected'] as const

export function reportInScenarioWords<Driver extends object>(
  driver: Driver,
  context: Translator,
): Driver {
  const reportFailure = (failure: unknown): never => {
    throw translateFailure({ context, failure })
  }
  return new Proxy(driver, {
    get(target, property) {
      const step: unknown = Reflect.get(target, property)
      if (typeof step !== 'function') return step
      return (...args: unknown[]): unknown => {
        try {
          const outcome: unknown = Reflect.apply(step, target, args)
          return outcome instanceof Promise
            ? outcome.catch(reportFailure)
            : outcome
        } catch (failure: unknown) {
          return reportFailure(failure)
        }
      }
    },
  })
}

// The failure is rewritten in place rather than replaced, so its class and the
// values a test runner diffs survive; a frozen one is reported as it was raised.
function translateFailure(props: {
  context: Translator
  failure: unknown
}): unknown {
  const { context, failure } = props
  if (!(failure instanceof Error) || !Object.isExtensible(failure)) {
    return failure
  }
  const message = failure.message
  const translated = context.unalias(message)
  rewrite({ failure, key: 'message', value: translated })
  if (typeof failure.stack === 'string') {
    rewrite({
      failure,
      key: 'stack',
      value: failure.stack.replace(message, () => translated),
    })
  }
  for (const key of COMPARED_VALUES) {
    if (key in failure) {
      rewrite({
        failure,
        key,
        value: translateValue({ context, value: Reflect.get(failure, key) }),
      })
    }
  }
  return failure
}

function rewrite(props: { failure: Error; key: string; value: unknown }): void {
  Object.defineProperty(props.failure, props.key, {
    configurable: true,
    enumerable: Object.prototype.propertyIsEnumerable.call(
      props.failure,
      props.key,
    ),
    value: props.value,
    writable: true,
  })
}

function translateValue(props: {
  context: Translator
  value: unknown
}): unknown {
  const { context, value } = props
  if (typeof value === 'string') return context.unalias(value)
  if (Array.isArray(value)) {
    return value.map((item: unknown) =>
      translateValue({ context, value: item }),
    )
  }
  if (isPlainObject(value)) {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [
        key,
        translateValue({ context, value: item }),
      ]),
    )
  }
  return value
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null) return false
  const prototype: unknown = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}
```
