/**
 * Argument schemas of the contact operations (doc §5.3 to §5.5, §5.10).
 */
import { DEFAULT_COUNTRY } from '../normalization/phone-countries.mjs';
import { argSchema, defaultedArg, optionalArg, requiredArg } from './arg-schema.mjs';
import { identifierField } from './field-types.mjs';
import {
  COUNTRY_FIELD,
  NULLABLE_IDENTIFIER_FIELD,
  NULLABLE_STRING_FIELD,
  ORG_FIELD,
  PERSON_NAME_FIELD,
  PREFER_LIST_FIELD,
  TAG_LIST_FIELD,
} from './crm-fields.mjs';

/** `crm.create_contact`. */
export const CREATE_CONTACT_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  contact_id: requiredArg(identifierField()),
  first_name: requiredArg(PERSON_NAME_FIELD),
  last_name: requiredArg(PERSON_NAME_FIELD),
  email: defaultedArg(NULLABLE_STRING_FIELD, null),
  phone: defaultedArg(NULLABLE_STRING_FIELD, null),
  country: defaultedArg(COUNTRY_FIELD, DEFAULT_COUNTRY),
  company_id: defaultedArg(NULLABLE_IDENTIFIER_FIELD, null),
  tags: defaultedArg(TAG_LIST_FIELD, []),
});

/** `crm.update_contact`. */
export const UPDATE_CONTACT_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  contact_id: requiredArg(identifierField()),
  first_name: optionalArg(PERSON_NAME_FIELD),
  last_name: optionalArg(PERSON_NAME_FIELD),
  email: optionalArg(NULLABLE_STRING_FIELD),
  phone: optionalArg(NULLABLE_STRING_FIELD),
  country: optionalArg(COUNTRY_FIELD),
  company_id: optionalArg(NULLABLE_IDENTIFIER_FIELD),
  tags: optionalArg(TAG_LIST_FIELD),
});

/** Optional fields of `crm.update_contact`; at least one must be present. */
export const CONTACT_UPDATABLE_FIELDS = Object.freeze([
  'first_name',
  'last_name',
  'email',
  'phone',
  'country',
  'company_id',
  'tags',
]);

/** `crm.get_contact`. */
export const GET_CONTACT_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  contact_id: requiredArg(identifierField()),
});

/** `crm.merge_contacts`. */
export const MERGE_CONTACTS_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  primary_id: requiredArg(identifierField()),
  secondary_id: requiredArg(identifierField()),
  prefer: defaultedArg(PREFER_LIST_FIELD, []),
});
