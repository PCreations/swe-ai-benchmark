import type { UiMap, UiResult, UiResultField } from './ui-map.js';
export interface RegionTable {
    readonly name: string;
    readonly headers: readonly string[];
    readonly rows: ReadonlyArray<readonly string[]>;
}
/** What is visible in one region of the page. */
export interface RegionSnapshot {
    readonly heading: string | null;
    /** Label/value pairs, in document order. */
    readonly pairs: ReadonlyArray<readonly [string, string]>;
    readonly tables: readonly RegionTable[];
}
export interface Difference {
    /** What differs, in screen vocabulary: 'the field "Status"', 'the table "Transfers"'. */
    readonly what: string;
    readonly expected: string;
    readonly shown: string;
    /** The difference comes from the map (a response field it does not know), not from the screen. */
    readonly oracle?: boolean;
}
type Json = Record<string, unknown>;
export declare function readPath(object: unknown, path: string): unknown;
/** The text the screen must show for a value (the reference rendering). */
export declare function expectedText(map: UiMap, field: UiResultField, value: unknown, owner: unknown): string;
/**
 * Compares what a region shows with a successful response. Returns the first
 * difference, or null when the region shows exactly the response.
 */
export declare function compareResult(map: UiMap, result: UiResult, shown: RegionSnapshot, response: Json): Difference | null;
/** The error code of a refusal, in either contract form. */
export declare function errorCode(response: Json): string;
/** The message the screen must show for a refusal. */
export declare function errorMessage(map: UiMap, response: Json): string;
export {};
//# sourceMappingURL=compare.d.ts.map