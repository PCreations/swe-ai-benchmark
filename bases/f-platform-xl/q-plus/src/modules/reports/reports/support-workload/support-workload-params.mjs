import { optionalField } from '../../validation/field-schema.mjs';
import { enumType } from '../../validation/scalar-types.mjs';
import { DATE_TYPE } from '../../validation/temporal-types.mjs';
import { requireOptionalBoundsOrder } from '../common/range-checks.mjs';

/** Parameters and checks of `reports.support_workload` (doc §5.4). */

export const WORKLOAD_SORTS = Object.freeze(['assignee', 'active', 'breached']);

export const SUPPORT_WORKLOAD_PARAM_SPECS = Object.freeze([
  optionalField('created_from', DATE_TYPE),
  optionalField('created_to', DATE_TYPE),
  optionalField('sort', enumType(WORKLOAD_SORTS), 'assignee'),
]);

/** Step 3: both bounds given and `created_from > created_to`. */
export function checkSupportWorkloadRange(params) {
  requireOptionalBoundsOrder(params.created_from, params.created_to);
}

/** True when the creation date lies within the optional inclusive bounds. */
export function isWithinCreationBounds(createdDate, params) {
  if (params.created_from !== null && createdDate < params.created_from) return false;
  return params.created_to === null || createdDate <= params.created_to;
}
