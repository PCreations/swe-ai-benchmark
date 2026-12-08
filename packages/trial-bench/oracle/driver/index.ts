import type { APIRequestContext, Page } from '@playwright/test'
import type { Dsl } from '../dsl'

// Placeholder: each chain gets its own driver, written by the neutral binder session.
export async function createDsl(_ctx: { page: Page; request: APIRequestContext }): Promise<Dsl> {
  throw new Error('NOT_BOUND: no driver for this chain yet')
}
