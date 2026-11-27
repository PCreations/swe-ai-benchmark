import type { Browser } from 'playwright';
import { type UiSequence, type UiStep } from './plan.js';
type Json = Record<string, unknown>;
export interface UiVerdict {
    /** Pn.Rk */
    clause: string;
    passed: boolean;
    failedStep?: number;
    /** English sentence from the user's point of view: screen, action, expected, observed — no selector. */
    symptom?: string;
    kind?: 'action' | 'result' | 'detail' | 'navigation' | 'crash';
    /** Rank of the sequence in the input. */
    sequence?: number;
    /** Steps played through the screens / steps the screens could not play (refusals, skipped). */
    played?: number;
    skipped?: number;
    /**
     * The sequence could not be played to its end through the screens: the steps
     * before `at` passed, the rest was not verified. `passed` then only vouches
     * for the steps played.
     */
    incomplete?: {
        at: number;
        reason: string;
    };
    /** The LAST step (the one that discriminates the clause) was not verified through a screen. */
    lastStepUnverified?: boolean;
}
export interface UiTimeouts {
    /** Application shell after the first load. */
    shellMs: number;
    /** One user action (fill, click). */
    actionMs: number;
    /** Result or error after an action; detail view after a selection or a mutation. */
    resultMs: number;
    /** One whole sequence: `sequenceBaseMs + steps x sequencePerStepMs`. */
    sequenceBaseMs: number;
    sequencePerStepMs: number;
}
export declare const UI_DEFAULT_TIMEOUTS: UiTimeouts;
export interface PlayUiSequencesInput {
    /** The candidate's service, already started. */
    baseUrl: string;
    periodIndex: number;
    /** UI revision 0..3 (0 when absent). */
    revision?: number;
    /** F-PLATFORM steps + the model's expected response. */
    sequences: readonly UiSequence[];
    /** Restarts the service between two steps (called at `restartAfter` of a sequence). */
    restart?: () => Promise<void>;
    /**
     * Empties the service's state. Every sequence starts from an empty state:
     * with several sequences, either give `reset` (called before each one) or
     * call `playUiSequences` once per sequence and reset in between.
     */
    reset?: () => Promise<void>;
    /**
     * Sends a topic operation (no screen) and returns the model-shaped response.
     * Without it, a sequence stops at its first topic step (`incomplete`).
     */
    sendTopicCommand?: (step: UiStep) => Promise<Json>;
    /** An already launched browser (otherwise Chromium is launched and closed here). */
    browser?: Browser;
    timeouts?: Partial<UiTimeouts>;
    /** Check that operations absent from the period's contract have no screen (default true). */
    checkRetiredScreens?: boolean;
    onProgress?: (done: number, total: number, verdict: UiVerdict) => void;
}
/** Time spent per kind of browser exchange (UI_ORACLE_PROFILE=1), for tuning. */
export declare const UI_PROFILE: Record<string, {
    ms: number;
    n: number;
}>;
/**
 * Operations that are not in the period's contract must have no screen: their
 * page shows "page not found" or, when the page exists for other operations,
 * does not offer the action. Returns a symptom, or null.
 */
export declare function checkRetiredScreens(input: {
    baseUrl: string;
    periodIndex: number;
    revision?: number;
    browser: Browser;
    timeouts?: Partial<UiTimeouts>;
}): Promise<string | null>;
/** Replays through the UI sequences produced by the reference model. One verdict per sequence, in order. */
export declare function playUiSequences(input: PlayUiSequencesInput): Promise<UiVerdict[]>;
export {};
//# sourceMappingURL=driver.d.ts.map