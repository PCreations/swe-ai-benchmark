import { NotificationRepository } from './infrastructure/notification-repository.mjs';
import { encodeNotificationsState, decodeNotificationsState } from './infrastructure/state-codec.mjs';
import { createServiceContext } from './application/service-context.mjs';
import { buildNotificationHandlers } from './application/handler-registry.mjs';
import { buildNotificationsApi } from './application/notifications-api.mjs';

/**
 * Entry point of the `notifications` module: versioned multilingual
 * templates, recipient preferences and the delivery journal. The module
 * depends on no other module and sends nothing outside.
 *
 * @param {{ initialState?: unknown, markDirty?: () => void,
 *   resolveModule?: (id: string) => unknown }} context
 * @returns {{ id: string, handlers: Record<string, Function>, snapshot: () => unknown, api: object }}
 */
export function createModule(context) {
  const repository = new NotificationRepository(decodeNotificationsState(context?.initialState));
  const handlers = buildNotificationHandlers(createServiceContext(repository, context?.markDirty));
  return {
    id: 'notifications',
    handlers,
    snapshot: () => encodeNotificationsState(repository.entries()),
    api: buildNotificationsApi(handlers),
  };
}
