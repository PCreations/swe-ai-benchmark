/**
 * Lexical rules of the common argument types (§2.2).
 */

/** Identifier of an organisation, site, user, actor, subject or salt. */
export const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

/** Setting key or flag name: 1 to 4 dot separated segments. */
export const KEY_PATTERN = /^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31}){0,3}$/;

/** Maximum length of a key, in characters (all ASCII). */
export const KEY_MAX_LENGTH = 64;

/** One allowed value of an `enum` setting. */
export const ENUM_VALUE_PATTERN = /^[a-z0-9][a-z0-9_-]{0,31}$/;

/** Decimal cursor of the history pagination. */
export const DECIMAL_CURSOR_PATTERN = /^[0-9]{1,9}$/;
