/**
 * Argument schemas of the ticket operations (§8.1 to §8.8).
 */

import { AUTHOR_KINDS, DEFAULT_PRIORITY, PRIORITIES, STATUSES, VISIBILITIES } from '../tickets/ticket-vocabulary.mjs';
import { enumParser, parseIdentifierValue } from './field-parsers.mjs';
import { optionalField, requiredField, requiredNullableField } from './field-specs.mjs';
import { normalizeCommentBody, normalizeLineText, normalizeTagList } from './text-normalization.mjs';

const TICKET_ORG_FIELD = requiredField(parseIdentifierValue);
const TICKET_FIELD = requiredField(parseIdentifierValue);
const TICKET_KEY_FIELDS = Object.freeze({ org: TICKET_ORG_FIELD, ticket_id: TICKET_FIELD });

/**
 * Parser of a 1–200 code point single line.
 * @param {unknown} value
 * @returns {string}
 */
function parseShortLine(value) {
  return normalizeLineText(value, 1, 200);
}

/** `support.open_ticket` */
export const OPEN_TICKET_SCHEMA = Object.freeze({
  fields: {
    ...TICKET_KEY_FIELDS,
    title: requiredField(parseShortLine),
    requester: requiredField(parseIdentifierValue),
    priority: optionalField(enumParser(PRIORITIES), DEFAULT_PRIORITY),
    tags: optionalField(normalizeTagList, []),
  },
});

/** `support.get_ticket` */
export const GET_TICKET_SCHEMA = Object.freeze({ fields: { ...TICKET_KEY_FIELDS } });

/** `support.assign` */
export const ASSIGN_SCHEMA = Object.freeze({
  fields: { ...TICKET_KEY_FIELDS, assignee: requiredNullableField(parseIdentifierValue) },
});

/** `support.transition` */
export const TRANSITION_SCHEMA = Object.freeze({
  fields: { ...TICKET_KEY_FIELDS, to: requiredField(enumParser(STATUSES)) },
});

/** `support.set_priority` */
export const SET_PRIORITY_SCHEMA = Object.freeze({
  fields: { ...TICKET_KEY_FIELDS, priority: requiredField(enumParser(PRIORITIES)) },
});

/** `support.comment` */
export const COMMENT_SCHEMA = Object.freeze({
  fields: {
    ...TICKET_KEY_FIELDS,
    author: requiredField(parseIdentifierValue),
    author_kind: requiredField(enumParser(AUTHOR_KINDS)),
    visibility: optionalField(enumParser(VISIBILITIES), 'public'),
    body: requiredField(normalizeCommentBody),
  },
  crossChecks: [(values) => !(values.author_kind === 'requester' && values.visibility === 'internal')],
});

/** `support.list_comments` */
export const LIST_COMMENTS_SCHEMA = Object.freeze({
  fields: { ...TICKET_KEY_FIELDS, visibility: optionalField(enumParser(VISIBILITIES)) },
});

/** `support.escalate` */
export const ESCALATE_SCHEMA = Object.freeze({
  fields: { ...TICKET_KEY_FIELDS, reason: requiredField(parseShortLine) },
});
