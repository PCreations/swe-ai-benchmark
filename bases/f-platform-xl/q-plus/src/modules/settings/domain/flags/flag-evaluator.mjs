import { rolloutBucket } from './fnv1a.mjs';

/**
 * Evaluation of a flag for a subject (§5.3). Rules apply in order, the
 * first one that matches decides. The bucket is always computed.
 *
 * @typedef {{ enabled: boolean, reason: string, bucket: number }} FlagDecision
 */

/** Reasons reported by the evaluator. */
export const FLAG_REASONS = Object.freeze({
  DISABLED: 'disabled',
  DENY_LIST: 'deny_list',
  ALLOW_LIST: 'allow_list',
  SITE_EXCLUDED: 'site_excluded',
  ROLLOUT: 'rollout',
});

/**
 * @param {Flag} flag
 * @param {string} subject
 * @param {string|undefined} site
 * @returns {FlagDecision}
 */
export function evaluateFlagRules(flag, subject, site) {
  const bucket = rolloutBucket(flag.salt, subject);
  const decided = firstMatchingRule(flag, subject, site);
  if (decided !== undefined) return { ...decided, bucket };
  return { enabled: bucket < flag.rollout_bp, reason: FLAG_REASONS.ROLLOUT, bucket };
}

/**
 * Rules 1 to 4; `undefined` when the rollout rule decides.
 * @param {Flag} flag
 * @param {string} subject
 * @param {string|undefined} site
 * @returns {{ enabled: boolean, reason: string }|undefined}
 */
function firstMatchingRule(flag, subject, site) {
  if (!flag.enabled) return { enabled: false, reason: FLAG_REASONS.DISABLED };
  if (flag.deny.includes(subject)) return { enabled: false, reason: FLAG_REASONS.DENY_LIST };
  if (flag.allow.includes(subject)) return { enabled: true, reason: FLAG_REASONS.ALLOW_LIST };
  if (isSiteExcluded(flag, site)) return { enabled: false, reason: FLAG_REASONS.SITE_EXCLUDED };
  return undefined;
}

/**
 * @param {Flag} flag
 * @param {string|undefined} site
 * @returns {boolean}
 */
function isSiteExcluded(flag, site) {
  if (flag.sites.length === 0) return false;
  return site === undefined || !flag.sites.includes(site);
}
