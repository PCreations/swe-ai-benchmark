/**
 * Noms des opérations du contrat en vigueur à P12 (docs/api.md,
 * « Opérations »). Tout autre nom sans point est une opération inconnue
 * (P1.R8) ; avant P24, les noms du contrat v2 (create_reservation, ...)
 * en font partie.
 */

export const OP_CREATE_TENANT = 'create_tenant'
export const OP_ADD_MEMBER = 'add_member'
export const OP_SET_TIMEZONE = 'set_timezone'
export const OP_CREATE_SLOT = 'create_slot'
export const OP_GET_SLOT = 'get_slot'
export const OP_SET_PRICE = 'set_price'
export const OP_SET_TIER = 'set_tier'
export const OP_TOP_UP = 'top_up'
export const OP_GET_WALLET = 'get_wallet'
export const OP_RESERVE = 'reserve'
export const OP_GET_BOOKING = 'get_booking'
export const OP_CANCEL = 'cancel'
export const OP_CREATE_RECURRING = 'create_recurring'
export const OP_LIST_OCCURRENCES = 'list_occurrences'
export const OP_ADD_EXCEPTION = 'add_exception'
export const OP_MARK_NO_SHOW = 'mark_no_show'
export const OP_NUMBER_SEATS = 'number_seats'
