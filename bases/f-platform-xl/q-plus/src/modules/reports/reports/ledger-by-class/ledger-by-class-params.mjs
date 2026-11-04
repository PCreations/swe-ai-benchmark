import { optionalField, requiredField } from '../../validation/field-schema.mjs';
import { BOOLEAN_TYPE, integerType } from '../../validation/scalar-types.mjs';
import { MONTH_TYPE } from '../../validation/temporal-types.mjs';
import { requireMonthInterval } from '../common/range-checks.mjs';

/** Parameters and checks of `reports.ledger_by_class` (doc §5.7). */

/** Longest accepted interval, in periods (months). */
export const LEDGER_BY_CLASS_MAX_PERIODS = 24;

export const LEDGER_BY_CLASS_PARAM_SPECS = Object.freeze([
  requiredField('from_period', MONTH_TYPE),
  requiredField('to_period', MONTH_TYPE),
  optionalField('class', integerType(1, 9)),
  optionalField('include_zero', BOOLEAN_TYPE, false),
]);

/** Fixed labels of the account classes. */
export const CLASS_LABELS = Object.freeze({
  1: 'Capitaux',
  2: 'Immobilisations',
  3: 'Stocks',
  4: 'Tiers',
  5: 'Financier',
  6: 'Charges',
  7: 'Produits',
  8: 'Comptes spéciaux',
  9: 'Analytique',
});

/** Step 3: inverted bounds or more than 24 periods. */
export function checkLedgerByClassRange(params) {
  requireMonthInterval(params.from_period, params.to_period, LEDGER_BY_CLASS_MAX_PERIODS);
}
