/**
 * Séries d'un locataire (P9.R5, P5.R3).
 */
import { ERROR_CODES, refuseWhen } from '../../shared/errors.mjs'

/**
 * Série du locataire, ou undefined.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {unknown} seriesId
 * @returns {import('./series.mjs').SeriesRecord | undefined}
 */
export function findSeries(tenant, seriesId) {
  if (typeof seriesId !== 'string') return undefined
  return Object.hasOwn(tenant.series, seriesId) ? tenant.series[seriesId] : undefined
}

/**
 * Série du locataire ; NOT_FOUND sinon.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {unknown} seriesId
 * @returns {import('./series.mjs').SeriesRecord}
 */
export function requireSeries(tenant, seriesId) {
  const series = findSeries(tenant, seriesId)
  refuseWhen(series === undefined, ERROR_CODES.NOT_FOUND)
  return /** @type {import('./series.mjs').SeriesRecord} */ (series)
}

/**
 * Enregistre une série.
 * @param {import('../tenancy/tenant.mjs').TenantRecord} tenant
 * @param {import('./series.mjs').SeriesRecord} series
 */
export function addSeries(tenant, series) {
  tenant.series[series.seriesId] = series
}
