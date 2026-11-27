/**
 * Lexical rules and bounds of the common argument types (§2.2).
 */

/** `ID`: 1 to 64 ASCII characters. */
export const IDENTIFIER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

/** `HH:MM`, 00:00 to 23:59. */
export const CLOCK_PATTERN = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;

/** Decimal `seq` cursor of `list_notifications`. */
export const SEQUENCE_CURSOR_PATTERN = /^[0-9]{1,9}$/;

/** Variable name of `vars` keys (`VAR`). */
export const VAR_PATTERN = /^[a-z][a-z0-9_]{0,31}$/;

/** Bounds shared by several operations. */
export const LIMITS = Object.freeze({
  maxVersion: 1_000_000_000,
  pageMin: 1,
  pageMax: 100,
  pageDefault: 20,
  maxVars: 50,
  maxVarText: 500,
  maxVarInteger: 1_000_000_000_000_000,
  maxSubject: 200,
  minBody: 1,
  maxBody: 2000,
  minTranslations: 1,
  maxTranslations: 6,
  minOffset: -720,
  maxOffset: 840,
  offsetStep: 15,
  maxDigestHour: 23,
  maxCategoryEntries: 5,
  maxChannels: 4,
});
