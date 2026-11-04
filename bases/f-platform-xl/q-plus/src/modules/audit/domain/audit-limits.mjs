/**
 * Quantitative limits of the audit module.
 */

/** Most retained events per organisation (§3.2). */
export const MAX_RETAINED_EVENTS = 10_000;

/** Most legal holds per organisation (§3.2). */
export const MAX_HOLDS = 20;

/** Most events selected by one export (§6.6). */
export const MAX_EXPORTED_EVENTS = 500;

/** Seconds in one retention day (§6.10). */
export const SECONDS_PER_DAY = 86_400;
