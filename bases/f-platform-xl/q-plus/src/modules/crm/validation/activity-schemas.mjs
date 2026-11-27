/**
 * Argument schemas of the activity operations (doc §5.15, §5.16).
 */
import { argSchema, defaultedArg, optionalArg, requiredArg } from './arg-schema.mjs';
import { identifierField, instantField, integerField } from './field-types.mjs';
import { ANY_KIND_FIELD, LOGGABLE_KIND_FIELD, ORG_FIELD, SUBJECT_FIELD } from './crm-fields.mjs';

/** Default page size of `crm.list_activities`. */
const ACTIVITY_PAGE_DEFAULT = 20;

/** `crm.log_activity`; `occurred_at` defaults to the request instant, resolved by the service. */
export const LOG_ACTIVITY_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  contact_id: requiredArg(identifierField()),
  kind: requiredArg(LOGGABLE_KIND_FIELD),
  subject: requiredArg(SUBJECT_FIELD),
  deal_id: optionalArg(identifierField()),
  occurred_at: optionalArg(instantField()),
});

/** `crm.list_activities`. */
export const LIST_ACTIVITIES_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  contact_id: requiredArg(identifierField()),
  kind: optionalArg(ANY_KIND_FIELD),
  deal_id: optionalArg(identifierField()),
  limit: defaultedArg(integerField(1, 100), ACTIVITY_PAGE_DEFAULT),
  cursor: optionalArg(identifierField()),
});
