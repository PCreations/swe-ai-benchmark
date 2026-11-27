/**
 * Schémas d'arguments des opérations (docs/api.md, « arguments »).
 *
 * Seuls les champs contrôlés au titre de INVALID_ARGUMENT figurent ici ;
 * les identifiants de ressources existantes (slot_id de get_slot,
 * booking_id, member_id de top_up...) sont contrôlés par leur recherche
 * (NOT_FOUND), à la place que fixe chaque clause.
 */
import { ROLES } from '../domain/tenancy/roles.mjs'
import { TIERS } from '../domain/pricing/tiers.mjs'
import { SUPPORTED_TIMEZONES } from '../time/zone-rules.mjs'
import { defineArguments } from './argument-schema.mjs'
import {
  calendarDateRule,
  choiceRule,
  instantRule,
  integerRule,
  nonEmptyTextRule,
  optionalRule,
  timeOfDayRule,
} from './argument-rules.mjs'
import { CAPACITY_LIMITS, DEFAULT_SEATS, PRICE_LIMITS, SEATS_LIMITS, TOP_UP_LIMITS, WEEKDAY_LIMITS } from './limits.mjs'

/** create_tenant (P3.R1, T70-04). */
export const CREATE_TENANT_ARGUMENTS = defineArguments({
  tenant_id: ['tenantId', nonEmptyTextRule()],
  owner_id: ['ownerId', nonEmptyTextRule()],
})

/** add_member (P4.R1, T70-06). */
export const ADD_MEMBER_ARGUMENTS = defineArguments({
  member_id: ['memberId', nonEmptyTextRule()],
  role: ['role', choiceRule(ROLES)],
})

/** set_timezone (P9.R1). */
export const SET_TIMEZONE_ARGUMENTS = defineArguments({
  timezone: ['timezone', choiceRule(SUPPORTED_TIMEZONES)],
})

/** create_slot (P1.R1, T70-01, N-04). */
export const CREATE_SLOT_ARGUMENTS = defineArguments({
  slot_id: ['slotId', nonEmptyTextRule()],
  capacity: ['capacity', integerRule(CAPACITY_LIMITS)],
  starts_at: ['startsAt', instantRule()],
})

/** set_price, après le contrôle du créneau (P7.R1, T70-12). */
export const SET_PRICE_ARGUMENTS = defineArguments({
  price_cents: ['priceCents', integerRule(PRICE_LIMITS)],
})

/** set_tier, après le contrôle du membre (P7.R2, T70-13). */
export const SET_TIER_ARGUMENTS = defineArguments({
  tier: ['tier', choiceRule(TIERS)],
})

/** top_up, avant le contrôle du membre (P8.R1, T70-14). */
export const TOP_UP_ARGUMENTS = defineArguments({
  amount_cents: ['amountCents', integerRule(TOP_UP_LIMITS)],
})

/** reserve : request_id, clé d'idempotence (P1.R4). */
export const RESERVE_KEY_ARGUMENTS = defineArguments({
  request_id: ['requestId', nonEmptyTextRule()],
})

/** reserve : seats, après SLOT_CLOSED (P6.R1, P6.R2). */
export const RESERVE_SEATS_ARGUMENTS = defineArguments({
  seats: ['seats', optionalRule(integerRule(SEATS_LIMITS), DEFAULT_SEATS)],
})

/** create_recurring, champs isolés (P9.R5, T70-08). */
export const CREATE_RECURRING_ARGUMENTS = defineArguments({
  series_id: ['seriesId', nonEmptyTextRule()],
  weekday: ['weekday', integerRule(WEEKDAY_LIMITS)],
  start_time: ['startTime', timeOfDayRule()],
  capacity: ['capacity', integerRule(CAPACITY_LIMITS)],
  from_date: ['fromDate', calendarDateRule()],
  until_date: ['untilDate', calendarDateRule()],
})
