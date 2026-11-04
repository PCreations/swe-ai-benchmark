import { BOOL_TYPE } from './bool-type.mjs';
import { INT_TYPE } from './int-type.mjs';
import { STRING_TYPE } from './string-type.mjs';
import { ENUM_TYPE } from './enum-type.mjs';
import { STRING_LIST_TYPE } from './string-list-type.mjs';

/**
 * Registry of the setting types (§3.2, §3.3). Each descriptor knows how to
 * normalise its constraints, confront a raw value to the type and check a
 * normalised value against normalised constraints.
 *
 * @typedef {object} ValueTypeDescriptor
 * @property {string} name
 * @property {(raw: unknown) => object|undefined} normalizeConstraints
 * @property {(raw: unknown) => unknown} normalizeValue `undefined` when the type does not match
 * @property {(value: any, constraints: any) => boolean} satisfies
 */

const DESCRIPTORS = Object.freeze([BOOL_TYPE, INT_TYPE, STRING_TYPE, ENUM_TYPE, STRING_LIST_TYPE]);

/** Names of the types, in documentation order. */
export const TYPE_NAMES = Object.freeze(DESCRIPTORS.map((descriptor) => descriptor.name));

const DESCRIPTOR_BY_NAME = Object.freeze(
  new Map(DESCRIPTORS.map((descriptor) => [descriptor.name, descriptor])),
);

/**
 * Returns the descriptor of a type name, or throws for an unknown name
 * (which validation makes impossible).
 * @param {string} name
 * @returns {ValueTypeDescriptor}
 */
export function valueTypeNamed(name) {
  const descriptor = DESCRIPTOR_BY_NAME.get(name);
  if (descriptor === undefined) throw new TypeError(`unknown setting type ${name}`);
  return descriptor;
}
