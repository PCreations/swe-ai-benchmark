/**
 * Argument schemas of the deal and pipeline operations (doc §5.11 to §5.14).
 */
import { DEFAULT_STAGE } from '../domain/stages.mjs';
import { argSchema, defaultedArg, optionalArg, requiredArg } from './arg-schema.mjs';
import { amountField, dateField, identifierField, nullableField } from './field-types.mjs';
import { LONG_LABEL_FIELD, LOST_REASON_FIELD, OPEN_STAGE_FIELD, ORG_FIELD, STAGE_FIELD } from './crm-fields.mjs';

/** `crm.create_deal`. */
export const CREATE_DEAL_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  deal_id: requiredArg(identifierField()),
  contact_id: requiredArg(identifierField()),
  title: requiredArg(LONG_LABEL_FIELD),
  amount_cents: requiredArg(amountField()),
  stage: defaultedArg(OPEN_STAGE_FIELD, DEFAULT_STAGE),
  expected_close: defaultedArg(nullableField(dateField()), null),
});

/** `crm.move_deal`. */
export const MOVE_DEAL_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  deal_id: requiredArg(identifierField()),
  stage: requiredArg(STAGE_FIELD),
  amount_cents: optionalArg(amountField()),
  reason: optionalArg(LOST_REASON_FIELD),
});

/** `crm.get_deal`. */
export const GET_DEAL_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  deal_id: requiredArg(identifierField()),
});

/** `crm.pipeline_summary`. */
export const PIPELINE_SUMMARY_SCHEMA = argSchema({
  org: requiredArg(ORG_FIELD),
  company_id: optionalArg(identifierField()),
  contact_id: optionalArg(identifierField()),
});
