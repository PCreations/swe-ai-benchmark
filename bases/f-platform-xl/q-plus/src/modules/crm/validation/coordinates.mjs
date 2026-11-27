/**
 * Validation helpers for coordinates given as arguments: e-mails, phones and company domains.
 * An invalid value is an INVALID_ARGUMENT; `null` (or absence) means "no value".
 */
import { ensureValidArgument } from '../shared/errors.mjs';
import { normalizeCompanyDomain } from '../normalization/domain.mjs';
import { normEmail } from '../normalization/email.mjs';
import { normPhone } from '../normalization/phone.mjs';

/**
 * Normalises an optional e-mail argument.
 * @param {string | null | undefined} raw
 * @returns {string | null} the normalised address, or `null` for no address
 */
export function emailArgValue(raw) {
  if (raw === undefined || raw === null) {
    return null;
  }
  const outcome = normEmail(raw);
  ensureValidArgument(outcome.valid);
  return outcome.value;
}

/**
 * Normalises an optional phone argument with the country used for national numbers.
 * @param {string | null | undefined} raw
 * @param {string} country
 * @returns {string | null} the E.164 number, or `null` for no number
 */
export function phoneArgValue(raw, country) {
  if (raw === undefined || raw === null) {
    return null;
  }
  const outcome = normPhone(raw, country);
  ensureValidArgument(outcome.valid);
  return outcome.value;
}

/**
 * Normalises an optional company-domain argument (doc §4.3).
 * @param {string | null | undefined} raw
 * @returns {string | null} the normalised domain, or `null` for no domain
 */
export function companyDomainArgValue(raw) {
  if (raw === undefined || raw === null) {
    return null;
  }
  const domain = normalizeCompanyDomain(raw);
  ensureValidArgument(domain !== null);
  return domain;
}

/** The domain part of a normalised address (used by automatic company attachment). */
export function domainOfEmail(emailValue) {
  return emailValue.slice(emailValue.indexOf('@') + 1);
}
