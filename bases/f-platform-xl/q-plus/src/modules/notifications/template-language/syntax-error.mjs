/**
 * Internal error raised by the template parser. It never leaves the module:
 * validation turns it into `INVALID_ARGUMENT`.
 */
export class TemplateSyntaxError extends Error {
  /**
   * @param {string} reason
   */
  constructor(reason) {
    super(`invalid template: ${reason}`);
    this.name = 'TemplateSyntaxError';
  }
}
