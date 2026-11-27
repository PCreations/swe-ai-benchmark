/**
 * Context shared by the use cases.
 *
 * @typedef {{ repository: NotificationRepository, markDirty: () => void }} ServiceContext
 */

/**
 * @param {NotificationRepository} repository
 * @param {(() => void)|undefined} markDirty
 * @returns {ServiceContext}
 */
export function createServiceContext(repository, markDirty) {
  return Object.freeze({ repository, markDirty: markDirty ?? (() => {}) });
}

/**
 * Attaches an organisation after a successful write and notifies the host.
 * @param {ServiceContext} context
 * @param {string} org
 * @param {OrgNotifications} state
 */
export function persistOrg(context, org, state) {
  context.repository.store(org, state);
  context.markDirty();
}
