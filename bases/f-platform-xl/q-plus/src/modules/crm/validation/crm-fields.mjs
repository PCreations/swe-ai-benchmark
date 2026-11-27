/**
 * Field types specific to the crm vocabulary (countries, tags, stages, kinds…). Field types are
 * stateless, so they are shared as frozen-by-convention constants.
 */
import { ACTIVITY_KINDS, LOGGABLE_ACTIVITY_KINDS } from '../domain/activity-record.mjs';
import { LOST_REASONS, OPEN_STAGE_NAMES, STAGE_NAMES } from '../domain/stages.mjs';
import { MERGE_PREFERABLE_FIELDS } from '../domain/merge-policy.mjs';
import { COUNTRY_CODES } from '../normalization/phone-countries.mjs';
import { normalizeTag, normalizeTagList } from '../normalization/tags.mjs';
import { enumField, identifierField, listField, nullableField, refinedField, stringField, textField } from './field-types.mjs';

/** Maximum number of tags given in one call. */
const MAX_TAGS_PER_CALL = 10;

/** Maximum number of `prefer` entries. */
const MAX_PREFER_ENTRIES = 5;

/** Field type: the `org` argument. */
export const ORG_FIELD = identifierField();

/** Field type: a country of the phone table. */
export const COUNTRY_FIELD = enumField(COUNTRY_CODES);

/** Field type: a list of 0 to 10 tags, normalised (doc §4.4). */
export const TAG_LIST_FIELD = refinedField(listField(stringField(), 0, MAX_TAGS_PER_CALL), normalizeTagList);

/** Field type: one tag, normalised. */
export const SINGLE_TAG_FIELD = refinedField(stringField(), normalizeTag);

/** Field type: a company name or a deal title (text 1–120). */
export const LONG_LABEL_FIELD = textField(1, 120);

/** Field type: an activity subject (text 1–200). */
export const SUBJECT_FIELD = textField(1, 200);

/** Field type: a search query (text 1–100). */
export const QUERY_FIELD = textField(1, 100);

/** Field type: a first or last name (1–80). */
export const PERSON_NAME_FIELD = textField(1, 80);

/** Field type: a string or `null`. */
export const NULLABLE_STRING_FIELD = nullableField(stringField());

/** Field type: an identifier or `null`. */
export const NULLABLE_IDENTIFIER_FIELD = nullableField(identifierField());

/** Field type: any of the six stages. */
export const STAGE_FIELD = enumField(STAGE_NAMES);

/** Field type: one of the four open stages. */
export const OPEN_STAGE_FIELD = enumField(OPEN_STAGE_NAMES);

/** Field type: a reason for losing a deal. */
export const LOST_REASON_FIELD = enumField(LOST_REASONS);

/** Field type: a kind accepted by `crm.log_activity`. */
export const LOGGABLE_KIND_FIELD = enumField(LOGGABLE_ACTIVITY_KINDS);

/** Field type: any activity kind, `merge` included. */
export const ANY_KIND_FIELD = enumField(ACTIVITY_KINDS);

/** Field type: the `prefer` list of a merge (repeats allowed). */
export const PREFER_LIST_FIELD = listField(enumField(MERGE_PREFERABLE_FIELDS), 0, MAX_PREFER_ENTRIES);
