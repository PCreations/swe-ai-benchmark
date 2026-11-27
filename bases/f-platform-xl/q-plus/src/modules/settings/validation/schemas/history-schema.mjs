import { FIELD, optionalField, oneOf } from '../field-rules.mjs';
import { HISTORY_KINDS } from '../../domain/history/history-vocabulary.mjs';

/**
 * Argument schema of `settings.history` (§7.10).
 */
export const HISTORY_SCHEMA = Object.freeze({
  org: FIELD.org,
  kind: optionalField(oneOf(Object.values(HISTORY_KINDS))),
  key: FIELD.optionalKey,
  scope: FIELD.optionalScope,
  scope_id: FIELD.optionalIdentifier,
  actor: FIELD.optionalIdentifier,
  cursor: FIELD.optionalDecimalCursor,
  limit: FIELD.optionalLimit,
});
