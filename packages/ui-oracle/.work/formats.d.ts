import type { UiFormat, UiFormats, UiInputType, UiMap } from './ui-map.js';
export declare const WEEKDAYS: readonly ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
export declare const MONTHS: readonly ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
export declare const CURRENCY_SYMBOLS: Readonly<Record<string, string>>;
/** Any whitespace collapsed to one plain space, edges trimmed. */
export declare function normalizeText(s: string): string;
/** en-US decimal writing of an integer divided by 10^dec: groups of three with commas, dot. */
export declare function decimalEn(n: number, dec: number, group: boolean): string;
/** `symbol`: "-€1,234.56" ("JPY 1,234.56" for a currency without a symbol); `code`: "-1,234.56 EUR". */
export declare function formatMoney(cents: number, currency: string, f: UiFormats): string;
export interface FormatContext {
    readonly formats: UiFormats;
    readonly enums: UiMap['enums'];
    /** `money`: the currency to display. */
    readonly currency?: string;
}
/** The text the UI shows for a response value. */
export declare function formatValue(v: unknown, format: UiFormat, ctx: FormatContext): string;
export type Parsed = {
    readonly ok: true;
    readonly value: unknown;
    readonly currency?: string;
} | {
    readonly ok: false;
};
/** The response value a displayed text stands for; `ok: false` when the text does not have the format's shape. */
export declare function parseValue(text: string, format: UiFormat, ctx: FormatContext): Parsed;
/** What the user types in a form field for an argument value; null when the UI cannot enter this value. */
export declare function inputText(v: unknown, type: UiInputType): string | null;
//# sourceMappingURL=formats.d.ts.map