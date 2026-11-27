/**
 * Argument schemas of the read-only discovery operations: normalisation, duplicate detection
 * and contact search (doc §5.6, §5.8, §5.9, §5.17).
 */
import { DEFAULT_STATUS_FILTER, STATUS_FILTERS } from '../domain/contact-filters.mjs';
import { CONTACT_SORTS, DEFAULT_CONTACT_SORT } from '../domain/listing-orders.mjs';
import { DEFAULT_COUNTRY } from '../normalization/phone-countries.mjs';
import { argSchema, defaultedArg, optionalArg, requiredArg } from './arg-schema.mjs';
import { booleanField, enumField, identifierField, integerField, stringField } from './field-types.mjs';
import { COUNTRY_FIELD, ORG_FIELD, QUERY_FIELD, SINGLE_TAG_FIELD } from './crm-fields.mjs';

/** `crm.normalize`. */
export const NORMALIZE_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  email: optionalArg(stringField()),
  phone: optionalArg(stringField()),
  country: defaultedArg(COUNTRY_FIELD, DEFAULT_COUNTRY),
});

/** Fields of which `crm.normalize` needs at least one. */
export const NORMALIZABLE_FIELDS = Object.freeze(['email', 'phone']);

/** `crm.find_duplicates`. */
export const FIND_DUPLICATES_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  contact_id: requiredArg(identifierField()),
  min_score: defaultedArg(integerField(1, 100), 50),
  limit: defaultedArg(integerField(1, 50), 10),
});

/** `crm.scan_duplicates`. */
export const SCAN_DUPLICATES_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  min_score: defaultedArg(integerField(1, 100), 50),
  limit: defaultedArg(integerField(1, 100), 20),
  cursor: optionalArg(stringField()),
});

/** `crm.search_contacts`. */
export const SEARCH_CONTACTS_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  query: optionalArg(QUERY_FIELD),
  company_id: optionalArg(identifierField()),
  tag: optionalArg(SINGLE_TAG_FIELD),
  status: defaultedArg(enumField(STATUS_FILTERS), DEFAULT_STATUS_FILTER),
  has_email: optionalArg(booleanField()),
  has_phone: optionalArg(booleanField()),
  sort: defaultedArg(enumField(CONTACT_SORTS), DEFAULT_CONTACT_SORT),
  limit: defaultedArg(integerField(1, 100), 20),
  cursor: optionalArg(identifierField()),
});
