/**
 * FNV-1a 32 bit hash (§5.2) and the rollout bucket derived from it.
 *
 * The multiplication must be done modulo 2^32 on unsigned integers:
 * `Math.imul` followed by `>>> 0`. A floating point product would lose bits.
 */

/** FNV offset basis (0x811C9DC5). */
export const FNV_OFFSET_BASIS = 2166136261;

/** FNV 32 bit prime (0x01000193). */
export const FNV_PRIME = 16777619;

/** Number of rollout buckets: one per basis point. */
export const BUCKET_COUNT = 10000;

/**
 * @param {string} text
 * @returns {number} unsigned 32 bit hash
 */
export function fnv1a32(text) {
  const bytes = new TextEncoder().encode(text);
  let hash = FNV_OFFSET_BASIS;
  for (const byte of bytes) {
    hash = Math.imul((hash ^ byte) >>> 0, FNV_PRIME) >>> 0;
  }
  return hash;
}

/**
 * `bucket(flag, subject) = fnv1a32(salt + ":" + subject) mod 10000`.
 * @param {string} salt
 * @param {string} subject
 * @returns {number} 0 to 9 999
 */
export function rolloutBucket(salt, subject) {
  return fnv1a32(`${salt}:${subject}`) % BUCKET_COUNT;
}
