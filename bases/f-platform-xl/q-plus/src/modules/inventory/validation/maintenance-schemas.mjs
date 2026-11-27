import { InventoryLimits } from '../domain/vocabulary.mjs';
import { optional, required } from './argument-schema.mjs';
import { dateField, identifierField, integerField, textField } from './field-types.mjs';

/**
 * Argument schemas of the maintenance operations (doc §5.9 to §5.12).
 */

/** `inventory.schedule_maintenance` */
export const scheduleMaintenanceSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    plan_id: required(identifierField),
    item_id: required(identifierField),
    label: required(textField(InventoryLimits.PLAN_LABEL_LENGTH)),
    interval_days: required(integerField(1, InventoryLimits.MAX_INTERVAL_DAYS)),
    first_due: optional(dateField),
  },
});

/** `inventory.start_maintenance` */
export const startMaintenanceSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
    plan_id: optional(identifierField),
  },
});

/** `inventory.complete_maintenance` */
export const completeMaintenanceSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
    cost_cents: required(integerField(0, InventoryLimits.MAX_MAINTENANCE_COST_CENTS)),
    done_date: optional(dateField),
  },
});

/** `inventory.list_due_maintenance` */
export const listDueMaintenanceSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    as_of: optional(dateField),
    horizon_days: optional(integerField(0, InventoryLimits.MAX_HORIZON_DAYS)),
    item_id: optional(identifierField),
  },
});
