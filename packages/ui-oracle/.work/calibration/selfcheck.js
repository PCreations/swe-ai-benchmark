#!/usr/bin/env node
// @bench/ui-oracle — static checks of the UI map and of the formats, for every (period, revision):
// names that the driver relies on are unambiguous, every HTTP operation of the contract has exactly one
// screen per view, every format reads back what it writes. No browser, no service.
import { formatValue, parseValue } from '../formats.js';
import { UI_PERIOD_COUNT, UI_REVISION_COUNT, UI_V2_OPERATIONS, uiMap, uiOperationsAt, uiRetiredScreens } from '../ui-map.js';
import { renderUiDoc } from '../doc.js';
const problems = [];
const unique = (where, names) => {
    const seen = new Set();
    for (const n of names) {
        if (n.trim() === '')
            problems.push(`${where}: empty name`);
        if (seen.has(n))
            problems.push(`${where}: "${n}" appears twice`);
        seen.add(n);
    }
};
const V2_ONLY = new Set(Object.values(UI_V2_OPERATIONS));
const V1_RENAMED = new Set(Object.keys(UI_V2_OPERATIONS));
let maps = 0;
for (let n = 1; n <= UI_PERIOD_COUNT; n += 1) {
    for (let r = 0; r < UI_REVISION_COUNT; r += 1) {
        const map = uiMap(n, r);
        maps += 1;
        const at = `P${String(n)} R${String(r)}`;
        unique(`${at} error messages`, [...Object.values(map.errors), map.errorUnknown]);
        unique(`${at} outcome names`, [map.outcome.status, map.outcome.alert, map.outcome.detailAlert]);
        for (const [name, values] of Object.entries(map.enums))
            unique(`${at} enum ${name}`, Object.values(values));
        for (const v of map.views) {
            const w = `${at} ${v.version ?? ''}`;
            unique(`${w} routes`, v.pages.map((p) => p.route));
            unique(`${w} page titles`, v.pages.map((p) => p.title));
            const expected = uiOperationsAt(n).filter((o) => (v.version === 'v2' ? !V1_RENAMED.has(o) : !V2_ONLY.has(o)));
            for (const o of expected)
                if (v.operations.filter((x) => x.op === o).length !== 1)
                    problems.push(`${w}: operation ${o} has ${String(v.operations.filter((x) => x.op === o).length)} screens`);
            for (const o of v.operations)
                if (!expected.includes(o.op))
                    problems.push(`${w}: screen for ${o.op}, which is not in the contract`);
            for (const p of v.pages) {
                const ops = v.operations.filter((o) => o.page === p.id);
                if (ops.length === 0)
                    problems.push(`${w}: page ${p.title} has no operation`);
                const forms = ops.filter((o) => o.kind === 'form');
                unique(`${w} ${p.title} form names`, [...forms.map((o) => o.form?.name ?? ''), ...(p.target !== undefined ? [p.target.form] : [])]);
                unique(`${w} ${p.title} buttons`, [...forms.map((o) => o.form?.submit ?? ''), ...(p.target !== undefined ? [p.target.button] : [])]);
                for (const o of forms) {
                    for (const s of o.form?.steps ?? [])
                        unique(`${w} ${o.op} field labels`, s.fields.map((f) => f.label));
                    if (o.identifier?.from === 'target' && p.target?.arg !== o.identifier.arg)
                        problems.push(`${w}: ${o.op} needs ${o.identifier.arg} but page ${p.title} selects ${p.target?.arg ?? 'nothing'}`);
                }
                for (const res of [...ops.map((o) => o.result), ...(p.detail !== undefined ? [p.detail.result] : [])]) {
                    unique(`${w} ${p.title} result labels`, res.fields.map((f) => f.label));
                    unique(`${w} ${p.title} table names`, res.tables.map((t) => t.name));
                    for (const t of res.tables)
                        unique(`${w} ${p.title} columns of ${t.name}`, t.columns.map((c) => c.label));
                }
            }
        }
        uiRetiredScreens(n, r);
        if (renderUiDoc(n, r, (r + 1) % UI_REVISION_COUNT).length < 2000)
            problems.push(`${at}: document too short`);
        // Formats: what is written is read back.
        const ctx = { formats: map.formats, enums: map.enums };
        const samples = [
            ['integer', 0], ['integer', -3], ['integer', 12345],
            ['money', 0, 'EUR'], ['money', 5, 'EUR'], ['money', -950, 'USD'], ['money', 123456789, 'GBP'], ['money', 1000, 'JPY'], ['money', 99, 'USD'],
            ['rate', 1196336], ['rate', 1], ['rate', 1000000],
            ['percent', 0], ['percent', 5000], ['percent', 10000], ['percent', 1250], ['percent', 1205], ['percent', 7], ['percent', 123400],
            ['instant', '2032-07-14T06:30:00Z'], ['instant', '2031-01-01T00:05:09Z'], ['instant', '2031-12-31T12:00:00Z'], ['instant', '2031-03-30T23:59:59Z'],
            ['local_instant', '2032-07-14T08:30:00+02:00'], ['local_instant', '2031-01-01T00:00:00+00:00'], ['local_instant', '2031-11-02T13:00:00+01:00'], ['local_instant', '2031-11-02T13:00:00-03:30'],
            ['date', '2032-06-03'], ['date', '2031-12-01'], ['month', '2031-05'], ['month', '2032-12'],
            ['boolean', true], ['boolean', false],
            ['list:integer', [3, 4]], ['list:integer', []], ['list:text', ['a', 'b']],
            ['enum:status', 'confirmed'], ['enum:status', 'somethingelse'], ['text', 'S12'], ['text', 't-b:Y22@2032-06-17'],
            ['money', null, 'EUR'], ['instant', null], ['text', null],
        ];
        for (const [format, value, currency] of samples) {
            const c = { ...ctx, ...(currency !== undefined ? { currency } : {}) };
            const text = formatValue(value, format, c);
            const back = parseValue(text, format, c);
            if (!back.ok || JSON.stringify(back.value) !== JSON.stringify(value) || (format === 'money' && value !== null && back.currency !== currency)) {
                problems.push(`${at} format ${format}: ${JSON.stringify(value)} -> "${text}" -> ${JSON.stringify(back)}`);
            }
        }
    }
}
for (const p of [...new Set(problems)].slice(0, 60))
    process.stdout.write(`${p}\n`);
process.stdout.write(`${String(maps)} maps checked, ${String(new Set(problems).size)} problem(s)\n`);
process.exit(problems.length === 0 ? 0 : 1);
//# sourceMappingURL=selfcheck.js.map