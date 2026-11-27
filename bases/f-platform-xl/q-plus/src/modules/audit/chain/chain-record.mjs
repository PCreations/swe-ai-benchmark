/**
 * Records supplied to `verify_chain` (§6.8). A record has exactly the eleven fields of an event
 * view; once its shape is checked it is mapped to the event structure used by the digest, with the
 * `data` payload taken as received (no NFC normalisation).
 */

/**
 * @typedef {AuditEvent} ChainRecord
 */

/**
 * Maps one parsed record to the event structure (explicit copy, documented field order).
 * @param {Record<string, any>} parsed
 * @returns {ChainRecord}
 */
export function toChainRecord(parsed) {
  return {
    seq: parsed.seq,
    at: parsed.at,
    actor: parsed.actor,
    action: parsed.action,
    severity: parsed.severity,
    target_type: parsed.target_type,
    target_id: parsed.target_id,
    event_id: parsed.event_id,
    data: parsed.data,
    prev_hash: parsed.prev_hash,
    hash: parsed.hash,
  };
}

/**
 * Maps every parsed record, order preserved.
 * @param {Array<Record<string, any>>} parsedRecords
 * @returns {ChainRecord[]}
 */
export function toChainRecords(parsedRecords) {
  return parsedRecords.map((parsed) => toChainRecord(parsed));
}
