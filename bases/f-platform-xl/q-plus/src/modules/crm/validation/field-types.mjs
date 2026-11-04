/**
 * Field types of the shape check (doc §2.2).
 *
 * A field type is an object `{ parse(value) }` returning either `{ ok: true, value }` with the
 * normalised value, or {@link FIELD_REJECTED}. Types are composable (`nullableField`,
 * `listField`) and carry no state.
 */
import { isValidDate, isValidInstant } from '../shared/calendar.mjs';
import { isIdentifier } from '../shared/identifiers.mjs';
import { codePointLength } from '../shared/ordering.mjs';
import { normText } from '../shared/text.mjs';

/** The result of a rejected value. */
export const FIELD_REJECTED = Object.freeze({ ok: false });

/** Largest amount in cents (doc §2.3). */
export const MAX_AMOUNT_CENTS = 10_000_000_000;

/**
 * @typedef {{ ok: true, value: any } | { ok: false }} FieldResult
 * @typedef {{ parse: (value: unknown) => FieldResult }} FieldType
 */

/** Wraps an accepted value. */
export function fieldAccepted(value) {
  return { ok: true, value };
}

/** Builds a field type from a predicate; the value is kept unchanged. */
export function predicateField(predicate) {
  return { parse: (value) => (predicate(value) ? fieldAccepted(value) : FIELD_REJECTED) };
}

/** @returns {FieldType} an identifier (doc §2.3) */
export function identifierField() {
  return predicateField(isIdentifier);
}

/** @returns {FieldType} any JSON string */
export function stringField() {
  return predicateField((value) => typeof value === 'string');
}

/** @returns {FieldType} `true` or `false` */
export function booleanField() {
  return predicateField((value) => typeof value === 'boolean');
}

/** @returns {FieldType} an instant `'AAAA-MM-JJTHH:MM:SSZ'` */
export function instantField() {
  return predicateField(isValidInstant);
}

/** @returns {FieldType} a date `'AAAA-MM-JJ'` */
export function dateField() {
  return predicateField(isValidDate);
}

/** An integer JSON number within bounds (`3.0` is the integer 3). */
export function integerField(min, max) {
  return predicateField((value) => Number.isInteger(value) && value >= min && value <= max);
}

/** @returns {FieldType} an amount in cents, 0 to 10 000 000 000 */
export function amountField() {
  return integerField(0, MAX_AMOUNT_CENTS);
}

/** One of a closed list of strings. */
export function enumField(allowed) {
  return predicateField((value) => typeof value === 'string' && allowed.includes(value));
}

/**
 * A free text (doc §2.4): normalised, then its length in code points checked.
 * @param {number} min
 * @param {number} max
 * @returns {FieldType}
 */
export function textField(min, max) {
  return {
    parse(value) {
      if (typeof value !== 'string') {
        return FIELD_REJECTED;
      }
      const text = normText(value);
      const length = codePointLength(text);
      return length >= min && length <= max ? fieldAccepted(text) : FIELD_REJECTED;
    },
  };
}

/** Accepts `null` in addition to the values of another type. */
export function nullableField(inner) {
  return { parse: (value) => (value === null ? fieldAccepted(null) : inner.parse(value)) };
}

/**
 * A JSON array of `min` to `max` items, each parsed by `item`.
 * @param {FieldType} item
 * @param {number} min
 * @param {number} max
 * @returns {FieldType}
 */
export function listField(item, min, max) {
  return {
    parse(value) {
      if (!Array.isArray(value) || value.length < min || value.length > max) {
        return FIELD_REJECTED;
      }
      const parsed = value.map((element) => item.parse(element));
      return parsed.every((result) => result.ok) ? fieldAccepted(parsed.map((result) => result.value)) : FIELD_REJECTED;
    },
  };
}

/**
 * Chains a post-processing step after another type; the step returns the final value or
 * `null` to reject.
 * @param {FieldType} inner
 * @param {(value: any) => any} refine
 * @returns {FieldType}
 */
export function refinedField(inner, refine) {
  return {
    parse(value) {
      const first = inner.parse(value);
      if (!first.ok) {
        return FIELD_REJECTED;
      }
      const refined = refine(first.value);
      return refined === null ? FIELD_REJECTED : fieldAccepted(refined);
    },
  };
}
