import { LOCALES, CATEGORIES, CHANNELS, DIGEST_MODES, STATUSES } from '../catalog/vocabulary.mjs';
import { mandatory, optional } from './argument-shape.mjs';
import { LIMITS } from './lexical-rules.mjs';
import {
  integerInRange, isFlag, isIdentifierText, isSequenceCursor,
} from './value-checks.mjs';
import { isVariables } from './vars-check.mjs';

/**
 * Ready-made argument rules shared by the operation schemas.
 */
export const ARG = Object.freeze({
  id: mandatory(isIdentifierText),
  optionalId: optional(isIdentifierText),
  locale: mandatory(LOCALES.has),
  optionalLocale: optional(LOCALES.has),
  category: mandatory(CATEGORIES.has),
  optionalCategory: optional(CATEGORIES.has),
  optionalChannel: optional(CHANNELS.has),
  optionalStatus: optional(STATUSES.has),
  digest: mandatory(DIGEST_MODES.has),
  vars: mandatory(isVariables),
  optionalVersion: optional(integerInRange(1, LIMITS.maxVersion)),
  optionalExpectedVersion: optional(integerInRange(0, LIMITS.maxVersion)),
  optionalLimit: optional(integerInRange(LIMITS.pageMin, LIMITS.pageMax)),
  optionalBoolean: optional(isFlag),
  optionalSequenceCursor: optional(isSequenceCursor),
});
