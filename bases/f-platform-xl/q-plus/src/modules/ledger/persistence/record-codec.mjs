/**
 * Mappers between stored records and their JSON form. Every field is copied explicitly, so the
 * snapshot never shares objects with the live state.
 */

/**
 * @param {AccountRecord} account
 * @returns {object}
 */
export function encodeAccount(account) {
  return {
    code: account.code,
    name: account.name,
    type: account.type,
    status: account.status,
    created_at: account.created_at,
    updated_at: account.updated_at,
  };
}

/**
 * @param {any} json
 * @returns {AccountRecord}
 */
export function decodeAccount(json) {
  return encodeAccount(json);
}

/**
 * @param {LineRecord} line
 * @returns {object}
 */
export function encodeLine(line) {
  return { account: line.account, side: line.side, amount: line.amount, label: line.label };
}

/**
 * @param {EntryRecord} entry
 * @returns {object}
 */
export function encodeEntry(entry) {
  return {
    entry_id: entry.entry_id,
    status: entry.status,
    number: entry.number,
    date: entry.date,
    memo: entry.memo,
    lines: entry.lines.map((line) => encodeLine(line)),
    created_at: entry.created_at,
    updated_at: entry.updated_at,
    posted_at: entry.posted_at,
    reverses: entry.reverses,
    reversed_by: entry.reversed_by,
  };
}

/**
 * @param {any} json
 * @returns {EntryRecord}
 */
export function decodeEntry(json) {
  return encodeEntry(json);
}
