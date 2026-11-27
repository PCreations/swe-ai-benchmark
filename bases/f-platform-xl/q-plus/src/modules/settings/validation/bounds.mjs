/**
 * Numeric and size bounds of the argument types (§2.2, §3, §5).
 */

/** Largest number of code points of a string value. */
export const MAX_STRING_VALUE_LENGTH = 4096;

/** Largest number of items of a `string_list` raw value. */
export const MAX_RAW_LIST_ITEMS = 100;

/** Largest number of code points of a description, after NFC. */
export const MAX_DESCRIPTION_LENGTH = 200;

/** Largest number of code points of a listing prefix. */
export const MAX_PREFIX_LENGTH = 64;

/** Upper bound of `expected_revision` and `expected_version`. */
export const MAX_EXPECTED_REVISION = 1_000_000_000;

/** Bounds of the `limit` argument of paginated listings. */
export const PAGE_LIMIT_BOUNDS = Object.freeze({ min: 1, max: 100, fallback: 20 });

/** Bounds of the flag rollout share, in basis points. */
export const ROLLOUT_BOUNDS = Object.freeze({ min: 0, max: 10_000 });

/** Largest number of identifiers in a flag list (`allow`, `deny`, `sites`). */
export const MAX_FLAG_LIST_ITEMS = 100;
