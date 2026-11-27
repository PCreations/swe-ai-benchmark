// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — how one F-PLATFORM step is played through the screens.
//
// Pure (no browser): given the UI map and a step, says which screen serves it
// and what the user types, or why the screens cannot play it. The driver
// executes the plan; the calibration and the README use it to count what the
// UI oracle cannot verify.
// ─────────────────────────────────────────────────────────────────────────────
import { inputText } from './formats.js';
import { uiTopicOperations, uiViewFor } from './ui-map.js';
const TOPICS = new Set(uiTopicOperations());
export function planStep(map, step) {
    if (TOPICS.has(step.op))
        return { kind: 'unplayable', reason: 'topic', detail: `${step.op} is sent on a topic` };
    if (map.views.length > 1 && step.version !== undefined && step.version !== 'v1' && step.version !== 'v2') {
        return { kind: 'unplayable', reason: 'version', detail: `contract version ${JSON.stringify(step.version)}` };
    }
    const view = uiViewFor(map, step.version);
    const operation = view.operations.find((o) => o.op === step.op);
    if (operation === undefined)
        return { kind: 'unplayable', reason: 'no-screen', detail: `no screen for ${step.op}` };
    const page = view.pages.find((p) => p.id === operation.page);
    const args = { ...step.args };
    let target = null;
    if (operation.identifier?.from === 'target') {
        const id = args[operation.identifier.arg];
        if (typeof id !== 'string' || id === '' || id !== id.trim())
            return { kind: 'unplayable', reason: 'identifier', detail: `no usable ${operation.identifier.arg}` };
        target = id;
        delete args[operation.identifier.arg];
    }
    const fields = (operation.form?.steps ?? []).flatMap((s) => s.fields);
    const inputs = new Map();
    let blocked = null;
    for (const f of fields) {
        const v = args[f.arg];
        delete args[f.arg];
        const text = inputText(v, f.type);
        if (text === null)
            return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} = ${JSON.stringify(v)} cannot be typed in a ${f.type} field` };
        if (f.type === 'choice' && text !== '' && !(f.options ?? []).some((o) => o.value === text)) {
            return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} = ${JSON.stringify(v)} is not offered` };
        }
        if (f.type === 'text' && (text !== text.trim() || /[\r\n]/u.test(text)))
            return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} has outer spaces or line breaks` };
        if (text === '' && v !== undefined && f.type === 'text' && !f.required)
            return { kind: 'unplayable', reason: 'argument', detail: `${f.arg} is an empty string` };
        if (text === '' && f.required && blocked === null)
            blocked = f;
        inputs.set(f.arg, text);
    }
    const extra = Object.keys(args);
    if (extra.length > 0)
        return { kind: 'unplayable', reason: 'argument', detail: `no field for ${extra.join(', ')}` };
    return { kind: 'play', view, page, operation, target, inputs, blocked };
}
//# sourceMappingURL=plan.js.map