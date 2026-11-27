import { requireArgument } from '../shared/reports-error.mjs';
import { reportDescriptorNamed } from '../reports/report-registry.mjs';
import { DEFAULT_REPORT_LIMIT, requireCsvWithoutPaging, validateReportParams } from '../validation/report-call.mjs';

/**
 * The « appel composé » of a definition (doc §6.3): its stored params plus
 * `org`, `format` and the optional paging arguments.
 */

/**
 * Step 3 of run_saved: the composed call must be well formed for the report.
 * @param {{ paginated: boolean }} descriptor
 * @param {{ format: string, hasPaging: boolean }} request
 */
export function requireComposableCall(descriptor, request) {
  requireCsvWithoutPaging(request.format, request.hasPaging);
  requireArgument(descriptor.paginated || !request.hasPaging);
}

/**
 * Builds the report call of a definition.
 * @param {{ org: string, format: string, limit: number | null, cursor: string | null }} request
 * @returns {{ descriptor: object, call: ReportCall }}
 */
export function composeDefinitionCall(definition, request) {
  const descriptor = reportDescriptorNamed(definition.report);
  return {
    descriptor,
    call: {
      org: request.org,
      paramValues: validateReportParams(descriptor, definition.params),
      format: request.format,
      limit: request.limit ?? DEFAULT_REPORT_LIMIT,
      cursor: request.cursor,
    },
  };
}
