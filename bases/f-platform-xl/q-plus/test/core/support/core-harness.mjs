// Banc d'essai du cœur : instancie createCore et envoie des requêtes avec
// une enveloppe par défaut (locataire, acteur, instant).
import { createCore } from '../../../src/core/index.mjs'

export const STUDIO = 'ex-studio'
export const OWNER = 'ex-olga'
export const STAFF = 'ex-paul'
export const LEA = 'ex-lea'
export const INES = 'ex-ines'
export const MAX = 'ex-max'

/**
 * Banc d'essai : `send(op, args, envelope)` rend la réponse.
 * @param {{ initialState?: unknown }} [options]
 */
export function createHarness({ initialState } = {}) {
  let dirtyCount = 0
  const core = createCore({ initialState, markDirty: () => { dirtyCount += 1 } })
  let clock = '2047-01-02T09:00:00Z'
  const defaults = { tenant: STUDIO, actor: OWNER }
  return {
    core,
    get dirtyCount() { return dirtyCount },
    setClock(at) { clock = at },
    useActor(actor) { defaults.actor = actor },
    useTenant(tenant) { defaults.tenant = tenant },
    send(op, args = {}, envelope = {}) {
      return core.handle({ op, args, at: clock, ...defaults, ...envelope })
    },
    raw(request) {
      return core.handle(request)
    },
  }
}

/**
 * Locataire ex-studio : propriétaire admin, ex-paul staff, membres ex-lea,
 * ex-ines, ex-max.
 */
export function createStudio(options) {
  const harness = createHarness(options)
  harness.raw({ op: 'create_tenant', at: '2047-01-02T09:00:00Z', args: { tenant_id: STUDIO, owner_id: OWNER } })
  harness.send('add_member', { member_id: STAFF, role: 'staff' })
  for (const member of [LEA, INES, MAX]) harness.send('add_member', { member_id: member, role: 'member' })
  return harness
}

/**
 * Créneau du studio (acteur admin), avec un prix optionnel.
 */
export function addSlot(harness, slotId, { capacity = 2, startsAt = '2047-01-20T17:00:00Z', price } = {}) {
  harness.send('create_slot', { slot_id: slotId, capacity, starts_at: startsAt }, { actor: OWNER })
  if (price !== undefined) harness.send('set_price', { slot_id: slotId, price_cents: price }, { actor: OWNER })
}

/**
 * Réservation faite par le staff.
 */
export function book(harness, requestId, memberId, slotId, seats) {
  const args = { request_id: requestId, member_id: memberId, slot_id: slotId }
  if (seats !== undefined) args.seats = seats
  return harness.send('reserve', args, { actor: STAFF })
}
