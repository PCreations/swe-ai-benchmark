import { isValidMethodLife, categoryPolicyWithDefaults } from '../domain/depreciation-policy.mjs';
import { DEPRECIATION_METHODS, ITEM_STATUSES, InventoryLimits } from '../domain/vocabulary.mjs';
import { optional, optionalNullable, required } from './argument-schema.mjs';
import {
  dateField,
  enumField,
  identifierField,
  integerField,
  locationField,
  serialField,
  textField,
} from './field-types.mjs';

/**
 * Argument schemas of the category and item operations (doc §5.1 to §5.6).
 */

const usefulLifeField = integerField(InventoryLimits.MIN_USEFUL_LIFE, InventoryLimits.MAX_USEFUL_LIFE);
const amountField = integerField(0, InventoryLimits.MAX_COST_CENTS);

/** `inventory.create_category` */
export const createCategorySchema = Object.freeze({
  fields: {
    org: required(identifierField),
    category_id: required(identifierField),
    name: required(textField(InventoryLimits.CATEGORY_NAME_LENGTH)),
    parent_id: optional(identifierField),
    method: optional(enumField(DEPRECIATION_METHODS)),
    useful_life_months: optional(usefulLifeField),
  },
  refine: [
    (values) => {
      const policy = categoryPolicyWithDefaults(values);
      return isValidMethodLife(policy.method, policy.usefulLifeMonths);
    },
  ],
});

/** `inventory.list_categories` */
export const listCategoriesSchema = Object.freeze({
  fields: { org: required(identifierField) },
});

/** `inventory.create_item` */
export const createItemSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
    name: required(textField(InventoryLimits.ITEM_NAME_LENGTH)),
    category_id: required(identifierField),
    cost_cents: required(amountField),
    salvage_cents: optional(amountField),
    in_service_date: required(dateField),
    method: optional(enumField(DEPRECIATION_METHODS)),
    useful_life_months: optional(usefulLifeField),
    quantity: optional(integerField(0, InventoryLimits.MAX_QUANTITY)),
    location: required(locationField),
    serial: optional(serialField),
  },
  refine: [
    (values) => (values.salvage_cents ?? 0) <= values.cost_cents,
    (values) =>
      values.method === undefined ||
      values.useful_life_months === undefined ||
      isValidMethodLife(values.method, values.useful_life_months),
  ],
});

/** `inventory.get_item` */
export const getItemSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
    as_of: optional(dateField),
  },
});

/** `inventory.update_item` */
export const updateItemSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    item_id: required(identifierField),
    name: optional(textField(InventoryLimits.ITEM_NAME_LENGTH)),
    category_id: optional(identifierField),
    serial: optionalNullable(serialField),
  },
  refine: [
    (values) => values.name !== undefined || values.category_id !== undefined || values.serial !== undefined,
  ],
});

/** `inventory.list_items` */
export const listItemsSchema = Object.freeze({
  fields: {
    org: required(identifierField),
    category_id: optional(identifierField),
    status: optional(enumField(ITEM_STATUSES)),
    location: optional(locationField),
    limit: optional(integerField(1, InventoryLimits.MAX_ITEM_PAGE)),
    cursor: optional(identifierField),
  },
});
