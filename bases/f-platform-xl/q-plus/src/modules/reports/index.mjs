import { buildReportHandlers } from './application/report-handlers.mjs';
import { buildDefinitionHandlers } from './definitions/definition-handlers.mjs';
import { ReportsRepository } from './definitions/reports-repository.mjs';
import { createDataSources } from './sources/data-sources.mjs';

/**
 * Module `reports`: aggregated management reports read from `inventory`,
 * `support`, `staff` and `ledger`, saved definitions, schedules and the
 * history of executions.
 *
 * @param {{ initialState?: object, markDirty: () => void, resolveModule: (id: string) => object }} context
 * @returns {{ id: string, handlers: Record<string, Function>, snapshot: () => object, api: object }}
 */
export function createModule(context) {
  const repository = new ReportsRepository(context.initialState);
  const openSources = () => createDataSources(context.resolveModule);
  const markDirty = () => context.markDirty();
  return {
    id: 'reports',
    handlers: {
      ...buildReportHandlers(openSources),
      ...buildDefinitionHandlers(repository, openSources, markDirty),
    },
    snapshot: () => repository.snapshot(),
    api: {},
  };
}
