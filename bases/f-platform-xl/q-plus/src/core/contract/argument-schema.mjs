/**
 * Schémas d'arguments : liste ordonnée de champs JSON, chacun avec sa
 * règle et le nom de propriété sous lequel l'opération le reçoit.
 *
 * `parseArguments` lève INVALID_ARGUMENT si un champ est refusé, sans
 * effet : c'est le contrôle « arguments » des clauses.
 */
import { ERROR_CODES, refuseWhen } from '../shared/errors.mjs'

/**
 * @typedef {object} ArgumentField
 * @property {string} name nom du champ JSON (snake_case du contrat)
 * @property {string} property nom de la propriété normalisée
 * @property {import('./argument-rules.mjs').ArgumentRule} rule
 */

/**
 * Définit un schéma : `{ champ_json: [propriete, regle], ... }`.
 * @param {Record<string, [string, import('./argument-rules.mjs').ArgumentRule]>} fields
 * @returns {readonly ArgumentField[]}
 */
export function defineArguments(fields) {
  return Object.freeze(Object.entries(fields).map(([name, [property, rule]]) => Object.freeze({ name, property, rule })))
}

/**
 * Premier champ refusé par le schéma, ou undefined.
 * @param {Record<string, unknown>} args
 * @param {readonly ArgumentField[]} schema
 */
export function firstRejectedField(args, schema) {
  return schema.find((field) => !field.rule.accepts(args[field.name]))
}

/**
 * Indique si tous les champs sont acceptés.
 * @param {Record<string, unknown>} args
 * @param {readonly ArgumentField[]} schema
 */
export function acceptsArguments(args, schema) {
  return firstRejectedField(args, schema) === undefined
}

/**
 * Arguments normalisés ; INVALID_ARGUMENT si un champ est refusé.
 * @param {Record<string, unknown>} args
 * @param {readonly ArgumentField[]} schema
 * @returns {Record<string, any>}
 */
export function parseArguments(args, schema) {
  refuseWhen(!acceptsArguments(args, schema), ERROR_CODES.INVALID_ARGUMENT)
  return Object.fromEntries(schema.map((field) => [field.property, field.rule.normalize(args[field.name])]))
}
