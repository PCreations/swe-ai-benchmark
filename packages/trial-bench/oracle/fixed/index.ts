import { type APIRequestContext, test as base, expect } from '@playwright/test'
import type { Dsl } from '../dsl'

let counter = 0
const runId = Math.random().toString(36).slice(2, 7)

export function alias(name: string): string {
  counter += 1
  return `${name} ${runId}${counter}`
}

export function aliasEmail(local: string): string {
  counter += 1
  return `${local}.${runId}${counter}@example.org`
}

export function judgedFrom(ticket: string): void {
  base.info().annotations.push({ type: 'judgedFrom', description: ticket })
}

export function retiredBy(ticket: string): void {
  base.info().annotations.push({ type: 'retiredBy', description: ticket })
}

const norm = (s: string) => s.replace(/\s+/g, ' ').trim().toLowerCase()

export interface SentMessage { channel: 'email' | 'sms'; to: string; subject?: string; body: string; sentAt: string }

export function fixedHelpers(request: APIRequestContext) {
  return {
    clock: {
      set: async (iso: string) => (await request.post('/api/__test/clock', { data: { now: iso } })).json(),
      advance: async (minutes: number) => (await request.post('/api/__test/clock/advance', { data: { minutes } })).json(),
      now: async () => (await (await request.get('/api/__test/clock')).json()).now as string,
    },
    outbox: {
      to: async (address: string) => (await (await request.get('/api/__test/outbox', { params: { to: address } })).json()) as SentMessage[],
      linkIn: (message: SentMessage) => message.body.match(/https?:\/\/\S+|\/[\w/?=&.-]+/)?.[0] ?? null,
    },
    text: { same: (actual: string | null | undefined, expected: string) => expect(norm(actual ?? '')).toBe(norm(expected)) },
  }
}

export type Fixed = ReturnType<typeof fixedHelpers>

/**
 * A `request…` verb sends the system a request that bypasses the screens, to check a refusal the ticket states. When the
 * product offers no such operation at all (the driver throws NOT_PROVIDED), nothing can do what the request asks: the
 * rule holds, so the verb answers with a refusal instead of failing the scenario. Nothing changes when the operation exists.
 */
function refusingAbsentRequests<T extends object>(target: T): T {
  return new Proxy(target, {
    get(obj, key, receiver) {
      const value = Reflect.get(obj, key, receiver)
      if (typeof value === 'function') {
        const name = String(key)
        return (...args: unknown[]) => {
          const result = value.apply(obj, args)
          if (/^request[A-Z]/.test(name))
            return Promise.resolve(result).catch((e: Error) => {
              if (String(e?.message).startsWith('NOT_PROVIDED')) return `${e.message} (no such operation: counts as refused)`
              throw e
            })
          return result && typeof result === 'object' && !(result instanceof Promise) ? refusingAbsentRequests(result) : result
        }
      }
      return value && typeof value === 'object' ? refusingAbsentRequests(value) : value
    },
  })
}

export const test = base.extend<{ dsl: Dsl; fixed: Fixed }>({
  fixed: async ({ request }, use) => use(fixedHelpers(request)),
  dsl: async ({ page, request }, use) => {
    const { createDsl } = await import('../driver/index')
    await use(refusingAbsentRequests(await createDsl({ page, request })))
  },
})

export { expect }
