/**
 * Views of digests and of the `flush` report (§7.9, §7.14).
 */

/**
 * Full digest view of `get_digest`.
 * @param {Digest} digest
 * @returns {Record<string, unknown>}
 */
export function toDigestView(digest) {
  return {
    digest_id: digest.digest_id,
    recipient: digest.recipient,
    category: digest.category,
    locale: digest.locale,
    release_at: digest.release_at,
    created_at: digest.created_at,
    count: digest.count,
    notification_ids: [...digest.notification_ids],
    subject: digest.subject,
    body: digest.body,
  };
}

/**
 * Short form of a digest in the `flush` report.
 * @param {Digest} digest
 * @returns {Record<string, unknown>}
 */
export function toFlushedDigest(digest) {
  return { digest_id: digest.digest_id, recipient: digest.recipient, category: digest.category, count: digest.count };
}

/**
 * Entry of `released` in the `flush` report.
 * @param {{ notification: { notification_id: string }, delivery: { channel: string, release_at: string } }} due
 * @returns {Record<string, unknown>}
 */
export function toReleasedEntry(due) {
  return {
    notification_id: due.notification.notification_id,
    channel: due.delivery.channel,
    release_at: due.delivery.release_at,
  };
}
