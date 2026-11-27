/**
 * Argument schemas of the company operations (doc §5.1, §5.2).
 */
import { argSchema, optionalArg, requiredArg } from './arg-schema.mjs';
import { identifierField } from './field-types.mjs';
import { LONG_LABEL_FIELD, NULLABLE_STRING_FIELD, ORG_FIELD } from './crm-fields.mjs';

/** `crm.create_company`. */
export const CREATE_COMPANY_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  company_id: requiredArg(identifierField()),
  name: requiredArg(LONG_LABEL_FIELD),
  domain: optionalArg(NULLABLE_STRING_FIELD),
});

/** `crm.update_company`. */
export const UPDATE_COMPANY_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  company_id: requiredArg(identifierField()),
  name: optionalArg(LONG_LABEL_FIELD),
  domain: optionalArg(NULLABLE_STRING_FIELD),
});

/** Fields of which `crm.update_company` needs at least one. */
export const COMPANY_UPDATABLE_FIELDS = Object.freeze(['name', 'domain']);
