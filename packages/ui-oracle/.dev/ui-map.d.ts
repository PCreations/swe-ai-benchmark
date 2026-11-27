export declare const UI_MAP_SCHEMA = "bench.sans-filet.ui-map/1";
export declare const UI_PERIOD_COUNT = 24;
export declare const UI_REVISION_COUNT = 4;
export declare const UI_V2_PERIOD = 24;
export type UiFormat = 'text' | 'integer' | 'money' | 'rate' | 'percent' | 'instant' | 'local_instant' | 'date' | 'month' | 'boolean' | `enum:${string}` | `list:${'text' | 'integer'}`;
export type UiInputType = 'text' | 'integer' | 'choice' | 'money' | 'rate';
export interface UiField {
    readonly label: string;
    /** Name of the operation argument (under the name of the view's version). */
    readonly arg: string;
    readonly type: UiInputType;
    readonly required: boolean;
    /** `choice`: values sent and labels shown. */
    readonly options?: ReadonlyArray<{
        readonly value: string;
        readonly label: string;
    }>;
    /** The argument is the path identifier of the route (it is not in the body). */
    readonly inPath?: boolean;
    /** Input hint (expected format), shown under the field. */
    readonly hint?: string;
}
export interface UiResultField {
    readonly label: string;
    /** Path in the response (or in the row, for a column), dot separated. */
    readonly path: string;
    readonly format: UiFormat;
    /** `money`: fixed currency, or path (sibling in the same object) that gives it. */
    readonly currency?: string;
    readonly currencyFrom?: string;
}
export interface UiResultTable {
    /** Accessible name of the table. Child table: `{key}` is replaced by the value of `parent.key`. */
    readonly name: string;
    /** Path of the array in the response (or in the parent row). */
    readonly path: string;
    /** List of scalars: a single column whose `path` is ''. */
    readonly scalar: boolean;
    readonly columns: readonly UiResultField[];
    /** Child table: one table per element of `parent.path`, named by its key. */
    readonly parent?: {
        readonly path: string;
        readonly key: string;
    };
}
export interface UiResult {
    readonly fields: readonly UiResultField[];
    readonly tables: readonly UiResultTable[];
}
export interface UiAccessStep {
    readonly role: 'link' | 'tab';
    readonly name: string;
}
export interface UiPage {
    readonly id: string;
    /** Page title (`role=heading`, level 1). */
    readonly title: string;
    /** Page route, under /app/. */
    readonly route: string;
    /** Clicks from the home page, in order. */
    readonly access: readonly UiAccessStep[];
    /** Selection of the page's resource: field, button, route of the resource. */
    readonly target?: {
        readonly arg: string;
        readonly label: string;
        readonly button: string;
        readonly form: string;
        readonly route: string;
    };
    /** Detail view of the selected resource. */
    readonly detail?: {
        readonly op: string;
        readonly region: string;
        readonly result: UiResult;
    };
}
export interface UiFormStep {
    readonly fields: readonly UiField[];
    /** Button that leads to the next step (absent on the last one). */
    readonly next?: string;
}
export interface UiOperation {
    readonly op: string;
    readonly page: string;
    /** `detail`: the operation IS the detail view of the page (read by selection); `form`: a form. */
    readonly kind: 'detail' | 'form';
    readonly http: {
        readonly method: string;
        readonly path: string;
        readonly success: number;
    };
    /** Path identifier: taken from the selected resource (`target`) or from a form field (`field`). */
    readonly identifier?: {
        readonly arg: string;
        readonly param: string;
        readonly from: 'target' | 'field';
    };
    readonly form?: {
        readonly name: string;
        readonly steps: readonly UiFormStep[];
        readonly submit: string;
    };
    readonly confirm?: {
        readonly title: string;
        readonly confirm: string;
        readonly cancel: string;
    };
    /** Title of the result on success (`role=heading` inside the result region). */
    readonly success?: string;
    readonly result: UiResult;
    /** After a success, the detail view of the page must be up to date without a reload. */
    readonly refreshesDetail: boolean;
}
export interface UiView {
    /** Contract version of the view: null before P24 (no X-Api-Version header). */
    readonly version: 'v1' | 'v2' | null;
    readonly pages: readonly UiPage[];
    readonly operations: readonly UiOperation[];
}
export interface UiFormats {
    readonly instant: 'long' | 'short' | 'iso';
    readonly money: 'symbol' | 'code';
    readonly percent: 'fixed' | 'short';
    readonly boolean: readonly [string, string];
    readonly nullText: string;
    readonly emptyList: string;
}
export interface UiMap {
    readonly schema: typeof UI_MAP_SCHEMA;
    readonly period: number;
    readonly revision: number;
    readonly base: '/app/';
    readonly home: {
        readonly title: string;
    };
    readonly notFound: {
        readonly title: string;
    };
    readonly navigation: {
        readonly name: string;
        readonly tabs: string | null;
    };
    readonly context: {
        readonly name: string;
        readonly tenant?: {
            readonly label: string;
        };
        readonly actor?: {
            readonly label: string;
        };
        readonly version?: {
            readonly label: string;
            readonly options: readonly string[];
        };
    };
    readonly outcome: {
        readonly status: string;
        readonly alert: string;
        readonly detailAlert: string;
    };
    readonly formats: UiFormats;
    readonly enums: Readonly<Record<string, Readonly<Record<string, string>>>>;
    readonly errors: Readonly<Record<string, string>>;
    readonly errorUnknown: string;
    readonly views: readonly UiView[];
}
/** HTTP operations of the period's contract (those that have a screen). */
export declare function uiOperationsAt(period: number): string[];
/** Topic operations: none has a screen. */
export declare function uiTopicOperations(): string[];
export declare const UI_V2_OPERATIONS: Readonly<Record<string, string>>;
export declare const UI_V2_KEYS: Readonly<Record<string, string>>;
/** The resolved UI map of (period, revision). */
export declare function uiMap(period: number, revision?: number): UiMap;
/** The view that serves a step: v2 when the period has versions and the step says 'v2'. */
export declare function uiViewFor(map: UiMap, version: string | undefined): UiView;
/**
 * The screens a period does NOT have: for each HTTP operation that is not in
 * the period's contract, the page (route) where it appears at its entry period
 * in the same revision, and what would offer it: the submit button of its
 * form, or the region of its detail view.
 */
export interface UiRetiredScreen {
    readonly op: string;
    readonly version: 'v1' | 'v2' | null;
    readonly route: string;
    readonly pageTitle: string;
    readonly button: string | null;
    readonly region: string | null;
}
export declare function uiRetiredScreens(period: number, revision?: number): UiRetiredScreen[];
//# sourceMappingURL=ui-map.d.ts.map