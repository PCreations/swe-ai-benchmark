/**
 * Catalogue des opérations du contrat en vigueur à P12 (P1.R8).
 *
 * Chaque entrée : `run` (exécution), `scope` ('global' pour create_tenant,
 * sans locataire ni acteur ; 'tenant' sinon) et `writes` (l'opération peut
 * modifier l'état).
 */
import { runAddException } from './operations/add-exception.mjs'
import { runAddMember } from './operations/add-member.mjs'
import { runCancel } from './operations/cancel.mjs'
import { runCreateRecurring } from './operations/create-recurring.mjs'
import { runCreateSlot } from './operations/create-slot.mjs'
import { runCreateTenant } from './operations/create-tenant.mjs'
import { runGetBooking } from './operations/get-booking.mjs'
import { runGetSlot } from './operations/get-slot.mjs'
import { runGetWallet } from './operations/get-wallet.mjs'
import { runListOccurrences } from './operations/list-occurrences.mjs'
import { runMarkNoShow } from './operations/mark-no-show.mjs'
import { runNumberSeats } from './operations/number-seats.mjs'
import { runReserve } from './operations/reserve.mjs'
import { runSetPrice } from './operations/set-price.mjs'
import { runSetTier } from './operations/set-tier.mjs'
import { runSetTimezone } from './operations/set-timezone.mjs'
import { runTopUp } from './operations/top-up.mjs'
import {
  OP_ADD_EXCEPTION,
  OP_ADD_MEMBER,
  OP_CANCEL,
  OP_CREATE_RECURRING,
  OP_CREATE_SLOT,
  OP_CREATE_TENANT,
  OP_GET_BOOKING,
  OP_GET_SLOT,
  OP_GET_WALLET,
  OP_LIST_OCCURRENCES,
  OP_MARK_NO_SHOW,
  OP_NUMBER_SEATS,
  OP_RESERVE,
  OP_SET_PRICE,
  OP_SET_TIER,
  OP_SET_TIMEZONE,
  OP_TOP_UP,
} from '../contract/operation-names.mjs'

/**
 * @typedef {object} OperationDescriptor
 * @property {(context: any) => object} run
 * @property {'global' | 'tenant'} scope
 * @property {boolean} writes
 */

/**
 * Opération d'un locataire.
 * @param {(context: any) => object} run
 * @param {boolean} writes
 * @returns {OperationDescriptor}
 */
function tenantOperation(run, writes) {
  return Object.freeze({ run, scope: 'tenant', writes })
}

/** Opérations du contrat, par nom. */
export const OPERATIONS = Object.freeze({
  [OP_CREATE_TENANT]: Object.freeze({ run: runCreateTenant, scope: 'global', writes: true }),
  [OP_ADD_MEMBER]: tenantOperation(runAddMember, true),
  [OP_SET_TIMEZONE]: tenantOperation(runSetTimezone, true),
  [OP_CREATE_SLOT]: tenantOperation(runCreateSlot, true),
  [OP_GET_SLOT]: tenantOperation(runGetSlot, false),
  [OP_SET_PRICE]: tenantOperation(runSetPrice, true),
  [OP_SET_TIER]: tenantOperation(runSetTier, true),
  [OP_TOP_UP]: tenantOperation(runTopUp, true),
  [OP_GET_WALLET]: tenantOperation(runGetWallet, false),
  [OP_RESERVE]: tenantOperation(runReserve, true),
  [OP_GET_BOOKING]: tenantOperation(runGetBooking, false),
  [OP_CANCEL]: tenantOperation(runCancel, true),
  [OP_CREATE_RECURRING]: tenantOperation(runCreateRecurring, true),
  [OP_LIST_OCCURRENCES]: tenantOperation(runListOccurrences, false),
  [OP_ADD_EXCEPTION]: tenantOperation(runAddException, true),
  [OP_MARK_NO_SHOW]: tenantOperation(runMarkNoShow, true),
  [OP_NUMBER_SEATS]: tenantOperation(runNumberSeats, true),
})

/** Noms des opérations du contrat. */
export const OPERATION_NAMES = Object.freeze(Object.keys(OPERATIONS))

/**
 * Descripteur de l'opération, ou undefined si le nom n'appartient pas au
 * contrat en vigueur.
 * @param {unknown} name
 * @returns {OperationDescriptor | undefined}
 */
export function findOperation(name) {
  if (typeof name !== 'string' || !Object.hasOwn(OPERATIONS, name)) return undefined
  return OPERATIONS[name]
}
