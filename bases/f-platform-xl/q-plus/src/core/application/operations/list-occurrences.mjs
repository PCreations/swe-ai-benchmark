/**
 * list_occurrences {series_id} (P5.R3, T70-10) — tous les rôles.
 *
 * Occurrences courantes (exceptions exclues), ordre chronologique.
 * series_id inconnu -> NOT_FOUND.
 */
import { currentOccurrences } from '../../domain/catalog/series.mjs'
import { requireSeries } from '../../domain/catalog/series-directory.mjs'
import { presentSeriesOccurrences } from '../presenters/catalog-presenter.mjs'

/**
 * Exécute list_occurrences.
 * @param {import('../operation-context.mjs').OperationContext} context
 */
export function runListOccurrences({ tenant, args }) {
  const series = requireSeries(tenant, args.series_id)
  return presentSeriesOccurrences(series.seriesId, currentOccurrences(series))
}
