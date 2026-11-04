/**
 * Contrat déclaré de chaque opération à P12 (docs/api.md, « Opérations ») :
 * les codes d'erreur que l'opération peut rendre, dans l'ordre de ses
 * contrôles (contrôles d'enveloppe compris). Sert de référence aux tests
 * d'acceptation et à la revue des opérations.
 */
import { ERROR_CODES } from '../shared/errors.mjs'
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
} from './operation-names.mjs'

const {
  ALREADY_BOOKED,
  ALREADY_CANCELLED,
  ALREADY_EXISTS,
  FORBIDDEN,
  GROUP_TOO_LARGE,
  INVALID_ARGUMENT,
  NOT_FOUND,
  SLOT_CLOSED,
  SUSPENDED,
} = ERROR_CODES

/** Codes des contrôles d'enveloppe d'une opération de locataire (P3.R2, P4.R2). */
export const ENVELOPE_ERRORS = Object.freeze([NOT_FOUND, FORBIDDEN])

/** Codes d'erreur propres à chaque opération, dans l'ordre des contrôles. */
export const OPERATION_ERRORS = Object.freeze({
  [OP_CREATE_TENANT]: Object.freeze([INVALID_ARGUMENT, ALREADY_EXISTS]),
  [OP_ADD_MEMBER]: Object.freeze([INVALID_ARGUMENT]),
  [OP_SET_TIMEZONE]: Object.freeze([INVALID_ARGUMENT]),
  [OP_CREATE_SLOT]: Object.freeze([INVALID_ARGUMENT, ALREADY_EXISTS]),
  [OP_GET_SLOT]: Object.freeze([NOT_FOUND]),
  [OP_SET_PRICE]: Object.freeze([NOT_FOUND, INVALID_ARGUMENT]),
  [OP_SET_TIER]: Object.freeze([NOT_FOUND, INVALID_ARGUMENT]),
  [OP_TOP_UP]: Object.freeze([INVALID_ARGUMENT, NOT_FOUND]),
  [OP_GET_WALLET]: Object.freeze([FORBIDDEN, NOT_FOUND]),
  [OP_RESERVE]: Object.freeze([
    FORBIDDEN,
    INVALID_ARGUMENT,
    NOT_FOUND,
    SUSPENDED,
    SLOT_CLOSED,
    GROUP_TOO_LARGE,
    ALREADY_BOOKED,
  ]),
  [OP_GET_BOOKING]: Object.freeze([NOT_FOUND, FORBIDDEN]),
  [OP_CANCEL]: Object.freeze([NOT_FOUND, FORBIDDEN, ALREADY_CANCELLED, INVALID_ARGUMENT]),
  [OP_CREATE_RECURRING]: Object.freeze([INVALID_ARGUMENT, ALREADY_EXISTS]),
  [OP_LIST_OCCURRENCES]: Object.freeze([NOT_FOUND]),
  [OP_ADD_EXCEPTION]: Object.freeze([NOT_FOUND]),
  [OP_MARK_NO_SHOW]: Object.freeze([NOT_FOUND, INVALID_ARGUMENT, ALREADY_EXISTS]),
  [OP_NUMBER_SEATS]: Object.freeze([NOT_FOUND, ALREADY_EXISTS, SLOT_CLOSED, INVALID_ARGUMENT]),
})

/**
 * Codes d'erreur qu'une opération peut rendre, enveloppe comprise
 * (INVALID_ARGUMENT d'un instant invalide compris).
 * @param {string} operation
 * @returns {string[]}
 */
export function declaredErrors(operation) {
  const own = OPERATION_ERRORS[operation] ?? []
  const envelope = operation === OP_CREATE_TENANT ? [] : ENVELOPE_ERRORS
  return [...new Set([INVALID_ARGUMENT, ...envelope, ...own])]
}
