/**
 * Flag view (§7): `{ flag, description, enabled, rollout_bp, allow, deny,
 * sites, salt, version, created_at, updated_at }`.
 */

/**
 * @param {Flag} flag
 * @returns {Record<string, unknown>}
 */
export function toFlagView(flag) {
  return {
    flag: flag.flag,
    description: flag.description,
    enabled: flag.enabled,
    rollout_bp: flag.rollout_bp,
    allow: [...flag.allow],
    deny: [...flag.deny],
    sites: [...flag.sites],
    salt: flag.salt,
    version: flag.version,
    created_at: flag.created_at,
    updated_at: flag.updated_at,
  };
}

/**
 * Flag evaluation response body (§7.15).
 * @param {Flag} flag
 * @param {string} subject
 * @param {{ enabled: boolean, reason: string, bucket: number }} decision
 * @returns {Record<string, unknown>}
 */
export function toFlagEvaluationView(flag, subject, decision) {
  return {
    flag: flag.flag,
    subject,
    enabled: decision.enabled,
    reason: decision.reason,
    bucket: decision.bucket,
    version: flag.version,
  };
}
