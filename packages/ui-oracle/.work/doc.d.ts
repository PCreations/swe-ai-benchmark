/**
 * What a redesign changes at a period, as a short design note: navigation,
 * moved actions, forms split or merged, formats, tables, vocabulary. Computed
 * from the two maps; the full document remains the reference.
 */
export declare function describeUiRevisionChange(periodIndex: number, from: number, to: number): string;
/**
 * The content of `docs/ui.md` for (period, revision). With `previousRevision`,
 * a short note on what the redesign changes is put at the top.
 */
export declare function renderUiDoc(periodIndex: number, revision?: number, previousRevision?: number): string;
//# sourceMappingURL=doc.d.ts.map