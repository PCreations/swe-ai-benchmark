/**
 * Links of the hash chain. A link is the pair `(seq, hash)` an event leaves behind: the next event
 * must carry `seq + 1` and `prev_hash = hash`. The genesis link is `(0, 64 × "0")`; after a purge
 * the anchor link `(purged_through, anchor_hash)` takes its place.
 */
import { ZERO_HASH } from './event-hash.mjs';

/**
 * @typedef {{ seq: number, hash: string }} ChainLink
 */

/**
 * Link before the very first event.
 * @returns {ChainLink}
 */
export function genesisLink() {
  return { seq: 0, hash: ZERO_HASH };
}

/**
 * Link left by an event.
 * @param {{seq: number, hash: string}} event
 * @returns {ChainLink}
 */
export function linkOfEvent(event) {
  return { seq: event.seq, hash: event.hash };
}

/**
 * Link preceding the first retained event (the anchor).
 * @param {OrganizationLog} log
 * @returns {ChainLink}
 */
export function anchorLinkOf(log) {
  return { seq: log.purgedThrough, hash: log.anchorHash };
}

/**
 * Link of the last appended event (purged or not): where the next event attaches.
 * @param {OrganizationLog} log
 * @returns {ChainLink}
 */
export function headLinkOf(log) {
  return { seq: log.lastSeq, hash: log.headHash };
}

/**
 * Position of the next event after a link.
 * @param {ChainLink} link
 * @returns {{seq: number, prevHash: string}}
 */
export function nextPositionAfter(link) {
  return { seq: link.seq + 1, prevHash: link.hash };
}
