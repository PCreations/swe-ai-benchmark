/**
 * Duplicate key of an e-mail address (doc §4.1, step 7).
 *
 * The key is never stored: it is derived from the normalised value whenever two contacts are
 * compared, so it always reflects the current address.
 */

/** Domains whose local part ignores dots; both map to `gmail.com`. */
const GMAIL_DOMAINS = Object.freeze(['gmail.com', 'googlemail.com']);

/** The canonical Gmail domain used in keys. */
const CANONICAL_GMAIL_DOMAIN = 'gmail.com';

/**
 * Cuts a local part just before its first `+`, provided some `+` sits at a position other than
 * the first one (sub-address). Read literally, `"+a+b"` is therefore cut to `""`.
 * @param {string} local
 * @returns {string}
 */
export function stripSubAddress(local) {
  const hasInnerPlus = local.indexOf('+', 1) !== -1;
  return hasInnerPlus ? local.slice(0, local.indexOf('+')) : local;
}

/**
 * Derives the duplicate key from a normalised local part and domain.
 * @param {string} local lowercased local part
 * @param {string} domain lowercased, validated domain
 * @returns {string}
 */
export function deriveEmailKey(local, domain) {
  const isGmail = GMAIL_DOMAINS.includes(domain);
  const keyLocal = isGmail ? local.replaceAll('.', '') : local;
  const keyDomain = isGmail ? CANONICAL_GMAIL_DOMAIN : domain;
  return `${stripSubAddress(keyLocal)}@${keyDomain}`;
}

/**
 * Splits a normalised address (exactly one `@`) into its local part and domain.
 * @param {string} value
 * @returns {{ local: string, domain: string }}
 */
export function splitEmailValue(value) {
  const at = value.indexOf('@');
  return { local: value.slice(0, at), domain: value.slice(at + 1) };
}

/**
 * Duplicate key of a stored, already normalised address.
 * @param {string} value
 * @returns {string}
 */
export function emailKeyOfValue(value) {
  const { local, domain } = splitEmailValue(value);
  return deriveEmailKey(local, domain);
}
