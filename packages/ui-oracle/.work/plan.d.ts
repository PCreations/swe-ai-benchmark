import { type UiField, type UiMap, type UiOperation, type UiPage, type UiView } from './ui-map.js';
export interface UiStep {
    readonly op: string;
    readonly args: Readonly<Record<string, unknown>>;
    readonly at: string;
    readonly tenant?: string;
    readonly actor?: string;
    readonly version?: string;
    readonly expect: {
        readonly clause?: string;
        readonly response: Readonly<Record<string, unknown>>;
    };
}
export interface UiSequence {
    readonly clause: string;
    readonly steps: readonly UiStep[];
    /** The service is restarted (input.restart) after this many steps. */
    readonly restartAfter?: number;
}
export type UnplayableReason = 'topic' | 'no-screen' | 'version' | 'argument' | 'identifier';
export type StepPlan = {
    readonly kind: 'play';
    readonly view: UiView;
    readonly page: UiPage;
    readonly operation: UiOperation;
    /** Resource to select on the page (operations that act on the page's resource, and detail reads). */
    readonly target: string | null;
    /** Text typed in each form field (arg -> text; '' leaves the field empty). */
    readonly inputs: ReadonlyMap<string, string>;
    /** A required field is empty: the submit button must be disabled and nothing is sent. */
    readonly blocked: UiField | null;
} | {
    readonly kind: 'unplayable';
    readonly reason: UnplayableReason;
    readonly detail: string;
};
export declare function planStep(map: UiMap, step: Pick<UiStep, 'op' | 'args' | 'version'>): StepPlan;
//# sourceMappingURL=plan.d.ts.map