import { roundedAverageOrNull } from '../../shared/rounding.mjs';

/**
 * Average resolution time of a group of tickets (doc §5.3): over the `n`
 * tickets whose `resolved_at` is not null, `arrondi(Σ elapsed_minutes / n)`,
 * null when n = 0.
 */

/** @returns {{ resolvedCount: number, elapsedSum: number }} */
export function emptyResolutionAverage() {
  return { resolvedCount: 0, elapsedSum: 0 };
}

/**
 * Accounts one ticket in the average (ignored when not resolved).
 * @param {{ resolvedCount: number, elapsedSum: number }} average
 * @param {{ resolved_at: string | null, elapsed_minutes: number }} ticket
 */
export function addToResolutionAverage(average, ticket) {
  if (ticket.resolved_at === null) return;
  average.resolvedCount += 1;
  average.elapsedSum += ticket.elapsed_minutes;
}

/** @param {{ resolvedCount: number, elapsedSum: number }} average */
export function resolutionAverageValue(average) {
  return roundedAverageOrNull(average.elapsedSum, average.resolvedCount);
}
