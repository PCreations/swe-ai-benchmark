/**
 * Quantitative limits of the ledger module.
 */

/** Most accounts per organisation, archived ones included (§3.1). */
export const MAX_ACCOUNTS_PER_ORG = 500;

/** Most exported lines in one journal export (§4.15). */
export const MAX_EXPORT_LINES = 5000;

/** A trial balance spanning this many months or more is refused (§4.13). */
export const TRIAL_BALANCE_MONTH_LIMIT = 24;

/** First number given by the validation numbering (§3.3). */
export const FIRST_ENTRY_NUMBER = 1;

/** Prefix of the default reversal memo (§4.8). */
export const REVERSAL_MEMO_PREFIX = 'Extourne de ';
