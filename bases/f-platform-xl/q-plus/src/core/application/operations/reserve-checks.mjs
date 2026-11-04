/**
 * Contrôles de reserve après l'idempotence (P1.R2, P4.R4, P6.R1, P6.R2,
 * P10.R3), dans l'ordre exact :
 * slot inconnu -> NOT_FOUND ; member_id non membre -> NOT_FOUND ;
 * at < suspended_until -> SUSPENDED ; at >= starts_at -> SLOT_CLOSED ;
 * seats invalide -> INVALID_ARGUMENT ; seats > capacity -> GROUP_TOO_LARGE ;
 * réservation ACTIVE du membre sur le créneau -> ALREADY_BOOKED.
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'
import { parseArguments } from '../../contract/argument-schema.mjs'
import { RESERVE_SEATS_ARGUMENTS } from '../../contract/operation-arguments.mjs'
import { requireSlot } from '../../domain/catalog/slot-directory.mjs'
import { hasActiveBookingOnSlot } from '../../domain/catalog/slot-occupancy.mjs'
import { hasSlotStarted } from '../../domain/catalog/slot.mjs'
import { requireMember } from '../../domain/tenancy/membership.mjs'
import { isSuspendedAt } from '../../domain/attendance/suspension.mjs'

/**
 * @typedef {object} ReservationDemand
 * @property {import('../../domain/catalog/slot.mjs').SlotRecord} slot
 * @property {import('../../domain/tenancy/member.mjs').MemberRecord} member
 * @property {number} seats
 */

/**
 * Créneau et membre de la demande (NOT_FOUND, SUSPENDED, SLOT_CLOSED).
 * @param {import('../operation-context.mjs').OperationContext} context
 */
function requireOpenSlotAndMember({ tenant, args, atSeconds }) {
  const slot = requireSlot(tenant, args.slot_id)
  const member = requireMember(tenant, args.member_id)
  refuseWhen(isSuspendedAt(member, atSeconds), ERROR_CODES.SUSPENDED)
  refuseWhen(hasSlotStarted(slot, atSeconds), ERROR_CODES.SLOT_CLOSED)
  return { slot, member }
}

/**
 * Exécute les contrôles et rend la demande validée.
 * @param {import('../operation-context.mjs').OperationContext} context
 * @returns {ReservationDemand}
 */
export function checkReservation(context) {
  const { slot, member } = requireOpenSlotAndMember(context)
  const { seats } = parseArguments(context.args, RESERVE_SEATS_ARGUMENTS)
  refuseWhen(seats > slot.capacity, ERROR_CODES.GROUP_TOO_LARGE)
  refuseWhen(hasActiveBookingOnSlot(context.tenant, slot, member.memberId), ERROR_CODES.ALREADY_BOOKED)
  return { slot, member, seats }
}
