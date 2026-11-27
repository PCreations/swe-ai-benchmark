/**
 * Domain names (doc §4.3): the validation rule shared by e-mail domains and company domains,
 * and the extra preparation applied to company domains.
 */
import { lowerAscii, trimFormatSpaces } from '../shared/whitespace.mjs';

/** A label: 1 to 63 characters in `[a-z0-9-]`. */
const DOMAIN_LABEL_SHAPE = /^[a-z0-9-]{1,63}$/;

/** The last label: 2 to 63 letters `[a-z]`. */
const TOP_LEVEL_LABEL_SHAPE = /^[a-z]{2,63}$/;

/** Maximum total length of a domain. */
const DOMAIN_MAX_LENGTH = 253;

/** Prefix removed from company domains of at least three labels. */
const WWW_PREFIX = 'www.';

/** Validates one label: allowed characters, and no hyphen at either end. */
function isValidDomainLabel(label) {
  return DOMAIN_LABEL_SHAPE.test(label) && !label.startsWith('-') && !label.endsWith('-');
}

/**
 * The domain rule, applied to an already ASCII-lowercased domain: total length 1 to 253, at
 * least two labels, every label valid, last label made of 2 to 63 letters.
 * @param {string} domain
 * @returns {boolean}
 */
export function isValidDomainName(domain) {
  if (domain.length < 1 || domain.length > DOMAIN_MAX_LENGTH) {
    return false;
  }
  const labels = domain.split('.');
  if (labels.length < 2 || !labels.every(isValidDomainLabel)) {
    return false;
  }
  return TOP_LEVEL_LABEL_SHAPE.test(labels[labels.length - 1]);
}

/**
 * Drops a leading `www.` when the domain has at least three labels (`www.fr` is kept).
 * @param {string} domain
 * @returns {string}
 */
export function stripWwwPrefix(domain) {
  const hasPrefix = domain.startsWith(WWW_PREFIX);
  return hasPrefix && domain.split('.').length >= 3 ? domain.slice(WWW_PREFIX.length) : domain;
}

/**
 * Normalises a company domain: NFC, edge spaces trimmed, ASCII lowercased, `www.` dropped, then
 * validated.
 * @param {string} raw
 * @returns {string | null} the normalised domain, or `null` when it is invalid
 */
export function normalizeCompanyDomain(raw) {
  const prepared = lowerAscii(trimFormatSpaces(raw.normalize('NFC')));
  const candidate = stripWwwPrefix(prepared);
  return isValidDomainName(candidate) ? candidate : null;
}
