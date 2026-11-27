// ─────────────────────────────────────────────────────────────────────────────
// @bench/ui-oracle — `docs/ui.md`, the screen specification handed to the
// candidate, rendered from the UI map of (period, revision).
//
// It is written the way a designer would hand screens over: pages, how to
// reach them, fields and labels, buttons, dialogs, what is shown and in which
// format, messages. It says nothing about the business rules: those are in the
// period's ticket and contract.
// ─────────────────────────────────────────────────────────────────────────────
import { formatValue } from './formats.js';
import { uiMap } from './ui-map.js';
const q = (s) => `“${s}”`;
const code = (s) => `\`${s}\``;
function table(headers, rows) {
    const esc = (s) => s.replace(/\|/gu, '\\|');
    return [`| ${headers.join(' | ')} |`, `| ${headers.map(() => '---').join(' | ')} |`, ...rows.map((r) => `| ${r.map(esc).join(' | ')} |`), ''];
}
function formatName(f) {
    if (f.format.startsWith('enum:'))
        return `label (${f.format.slice(5)})`;
    if (f.format.startsWith('list:'))
        return 'inline list';
    if (f.format === 'money')
        return f.currencyFrom !== undefined ? `money, in the currency given by ${code(f.currencyFrom)} of the same object (EUR when absent)` : 'money (EUR)';
    return f.format.replace('_', ' ');
}
function resultLines(result, where) {
    const out = [];
    if (result.fields.length > 0) {
        out.push(`${where} shows one label/value pair per field below, in this order, for each field PRESENT in the response:`, '');
        out.push(...table(['Label', 'Response field', 'Format'], result.fields.map((f) => [f.label, code(f.path), formatName(f)])));
    }
    for (const t of result.tables) {
        const origin = t.parent !== undefined ? `one table per element of ${code(t.parent.path)}, for its ${code(t.path)} (${code('{key}')} is the element's ${code(t.parent.key)})` : `rows: ${code(t.path)}`;
        out.push(`Table ${q(t.name)} — ${origin}${t.scalar ? ', one row per value' : ''}. Columns, in this order:`, '');
        out.push(...table(['Column header', t.scalar ? 'Value' : 'Row field', 'Format'], t.columns.map((c) => [c.label, t.scalar ? 'the value itself' : code(c.path), formatName(c)])));
    }
    return out;
}
function fieldRows(fields) {
    return fields.map((f) => [
        f.label,
        code(f.arg) + (f.inPath === true ? ' (path identifier)' : ''),
        f.type === 'choice' ? `choice: ${(f.options ?? []).map((o) => `${q(o.label)} = ${code(o.value)}`).join(', ')}` : f.type === 'integer' ? 'whole number' : f.type === 'money' ? 'amount' : f.type === 'rate' ? 'rate' : 'text',
        f.required ? 'yes' : 'no',
        f.hint ?? '',
    ]);
}
function operationLines(map, page, o) {
    const out = [];
    const form = o.form;
    if (form === undefined)
        return out;
    out.push(`#### Form ${q(form.name)} — operation ${code(o.op)} (${code(`${o.http.method} ${o.http.path}`)})`, '');
    if (o.identifier?.from === 'target')
        out.push(`Acts on the record selected on the page: its identifier is the ${code(o.identifier.param)} of the path. The submit button is disabled while no record is selected.`, '');
    if (form.steps.length > 1) {
        out.push(`The form has ${String(form.steps.length)} steps, shown one at a time; after a submission it comes back to its first step.`, '');
        form.steps.forEach((s, i) => {
            out.push(`Step ${String(i + 1)}${s.next !== undefined ? ` — button ${q(s.next)} goes to the next step` : ` — button ${q(form.submit)} sends the form`}:`, '');
            out.push(...table(['Label', 'Argument', 'Input', 'Required', 'Hint shown under the field'], fieldRows(s.fields)));
        });
    }
    else {
        const fields = form.steps[0]?.fields ?? [];
        if (fields.length > 0)
            out.push(...table(['Label', 'Argument', 'Input', 'Required', 'Hint shown under the field'], fieldRows(fields)));
        else
            out.push('No field.', '');
        out.push(`Submit button: ${q(form.submit)}.`, '');
    }
    if (o.confirm !== undefined) {
        out.push(`Confirmation: pressing ${q(form.submit)} sends nothing; it opens a dialog (${code('role=dialog')}) named ${q(o.confirm.title)} with two buttons, ${q(o.confirm.confirm)} (sends the request and closes the dialog) and ${q(o.confirm.cancel)} (closes the dialog, sends nothing).`, '');
    }
    out.push(`On success, the ${q(map.outcome.status)} region has the heading ${q(o.success ?? '')}.`, '');
    out.push(...resultLines(o.result, 'It'));
    if (o.refreshesDetail && page.detail !== undefined)
        out.push(`After a success, the ${q(page.detail.region)} panel must show the record's current state, without reloading the page.`, '');
    return out;
}
function pageLines(map, view, page) {
    const out = [];
    out.push(`### Page ${q(page.title)} — ${code(page.route)}`, '');
    out.push(`Reached from the home page by: ${page.access.map((a) => `${a.role} ${q(a.name)}`).join(', then ')}. Heading (level 1): ${q(page.title)}.`, '');
    if (page.target !== undefined) {
        const t = page.target;
        out.push(`Record lookup: a form named ${q(t.form)} with the text field ${q(t.label)} and the button ${q(t.button)} (disabled while the field is empty). Pressing it selects the record: the route becomes ${code(t.route)} (identifier URL-encoded)${page.detail !== undefined ? ` and the ${q(page.detail.region)} panel is loaded` : ''}. Opening that route directly selects the same record.`, '');
    }
    if (page.detail !== undefined) {
        const d = page.detail;
        const op = view.operations.find((o) => o.op === d.op);
        out.push(`#### Panel ${q(d.region)} — operation ${code(d.op)}${op !== undefined ? ` (${code(`${op.http.method} ${op.http.path}`)})` : ''}`, '');
        out.push(`A region (${code('role=region')}) named ${q(d.region)}, always present on the page, empty while no record is selected. Pressing ${q(page.target?.button ?? '')} always asks the service again, even for the record already shown, and empties the panel until the answer arrives. A refusal is shown inside the panel as an alert named ${q(map.outcome.detailAlert)} carrying the error message.`, '');
        out.push(...resultLines(d.result, 'The panel'));
    }
    for (const o of view.operations.filter((x) => x.page === page.id && x.kind === 'form'))
        out.push(...operationLines(map, page, o));
    return out;
}
function examples(map) {
    const ctx = { formats: map.formats, enums: map.enums };
    const f = (v, format, currency) => code(formatValue(v, format, { ...ctx, ...(currency !== undefined ? { currency } : {}) }).replace(/ /gu, ' '));
    return [
        ['text', 'as is', `${code('S12')} → ${code('S12')}`],
        ['whole number', 'digits, no grouping', `${code('1250')} → ${f(1250, 'integer')}`],
        [
            'money',
            map.formats.money === 'symbol'
                ? 'integer cents → sign, currency symbol (EUR €, USD $, GBP £; another currency: its code and a non-breaking space), thousands separated by commas, dot, two decimals'
                : 'integer cents → sign, thousands separated by commas, dot, two decimals, a non-breaking space, the ISO currency code',
            `${code('123456')} EUR → ${f(123456, 'money', 'EUR')}; ${code('-950')} USD → ${f(-950, 'money', 'USD')}; ${code('0')} → ${f(0, 'money', 'EUR')}`,
        ],
        ['rate', 'integer millionths → dot, six decimals, no grouping', `${code('1196336')} → ${f(1196336, 'rate')}`],
        [
            'percent',
            map.formats.percent === 'fixed' ? 'integer basis points → percent with two decimals, then %' : 'integer basis points → percent with at most two decimals, trailing zeros removed, then %',
            `${code('5000')} → ${f(5000, 'percent')}; ${code('1250')} → ${f(1250, 'percent')}`,
        ],
        [
            'instant',
            map.formats.instant === 'long'
                ? 'UTC instant → weekday, month, day, year, “at”, 12-hour time with seconds and AM/PM, “UTC”'
                : map.formats.instant === 'short'
                    ? 'UTC instant → MM/DD/YYYY, comma, 12-hour time with seconds and AM/PM, “UTC”'
                    : 'UTC instant → YYYY-MM-DD, 24-hour time with seconds, “UTC”',
            `${code('2032-07-14T06:30:00Z')} → ${f('2032-07-14T06:30:00Z', 'instant')}; ${code('2031-01-01T00:05:09Z')} → ${f('2031-01-01T00:05:09Z', 'instant')}`,
        ],
        [
            'local instant',
            'an instant given with its site offset → the same writing with the site’s wall-clock date and time, and the zone written UTC, UTC+2, UTC-3:30…',
            `${code('2032-07-14T08:30:00+02:00')} → ${f('2032-07-14T08:30:00+02:00', 'local_instant')}`,
        ],
        ['date', map.formats.instant === 'long' ? 'month, day, year' : map.formats.instant === 'short' ? 'MM/DD/YYYY' : 'YYYY-MM-DD', `${code('2032-06-03')} → ${f('2032-06-03', 'date')}`],
        ['month', map.formats.instant === 'long' ? 'month, year' : map.formats.instant === 'short' ? 'MM/YYYY' : 'YYYY-MM', `${code('2031-05')} → ${f('2031-05', 'month')}`],
        ['boolean', 'two fixed words', `${code('true')} → ${f(true, 'boolean')}; ${code('false')} → ${f(false, 'boolean')}`],
        ['label', 'the label of the value in the tables below; a value that is not in its table is shown as is', ''],
        ['inline list', 'values separated by a comma and a space; an empty list is a fixed word', `${code('[3, 4]')} → ${f([3, 4], 'list:integer')}; ${code('[]')} → ${f([], 'list:integer')}`],
    ];
}
/** Operation -> page title, per view, for the change summary. */
function placement(map) {
    const out = new Map();
    for (const v of map.views) {
        for (const o of v.operations) {
            const p = v.pages.find((x) => x.id === o.page);
            out.set(`${v.version ?? ''}/${o.op}`, { page: p.title, route: p.route, steps: o.form?.steps.length ?? 0, submit: o.form?.submit ?? p.target?.button ?? '' });
        }
    }
    return out;
}
/**
 * What a redesign changes at a period, as a short design note: navigation,
 * moved actions, forms split or merged, formats, tables, vocabulary. Computed
 * from the two maps; the full document remains the reference.
 */
export function describeUiRevisionChange(periodIndex, from, to) {
    const a = uiMap(periodIndex, from);
    const b = uiMap(periodIndex, to);
    if (from === to)
        return `No screen change: the interface stays at revision R${String(to)}.`;
    const lines = [`The screens move from revision R${String(from)} to revision R${String(to)}. ${code('docs/ui.md')} describes the new version in full; in short:`, ''];
    const nav = (m) => (m.navigation.tabs === null ? 'one menu link per page' : 'menu links per section, each section showing its pages as tabs');
    if (nav(a) !== nav(b))
        lines.push(`- Navigation is restructured: ${nav(b)} (before: ${nav(a)}). Routes change accordingly.`);
    const pa = placement(a);
    const pb = placement(b);
    const moved = [];
    const staged = [];
    let renamedButtons = 0;
    for (const [k, x] of pb) {
        const y = pa.get(k);
        if (y === undefined)
            continue;
        const op = k.split('/')[1];
        if (x.route !== y.route && !moved.some((m) => m.startsWith(`${code(op)} `))) {
            const samePage = a.views.some((v) => v.pages.some((p) => p.route === y.route && b.views.some((w) => w.pages.some((r) => r.id === p.id && r.route === x.route))));
            if (!samePage)
                moved.push(`${code(op)} moves from the ${q(y.page)} page to the ${q(x.page)} page`);
        }
        if (x.steps !== y.steps && x.steps > 0 && y.steps > 0 && !staged.some((m) => m.startsWith(`${code(op)} `))) {
            staged.push(`${code(op)} ${x.steps > y.steps ? `is split into ${String(x.steps)} steps` : 'is merged back into a single form'}`);
        }
        if (x.submit !== y.submit)
            renamedButtons += 1;
    }
    const pagesA = new Set(a.views.flatMap((v) => v.pages.map((p) => p.id)));
    const pagesB = new Set(b.views.flatMap((v) => v.pages.map((p) => p.id)));
    const added = [...pagesB].filter((p) => !pagesA.has(p));
    const removed = [...pagesA].filter((p) => !pagesB.has(p));
    const title = (m, id) => q(m.views.flatMap((v) => v.pages).find((p) => p.id === id)?.title ?? id);
    if (added.length > 0)
        lines.push(`- New pages: ${added.map((p) => title(b, p)).join(', ')}.`);
    if (removed.length > 0)
        lines.push(`- Pages removed: ${removed.map((p) => title(a, p)).join(', ')}.`);
    const titles = [];
    for (const v of b.views) {
        for (const p of v.pages) {
            const old = a.views.find((w) => w.version === v.version)?.pages.find((x) => x.id === p.id);
            if (old !== undefined && old.title !== p.title && !titles.includes(`${q(old.title)} → ${q(p.title)}`))
                titles.push(`${q(old.title)} → ${q(p.title)}`);
        }
    }
    if (titles.length > 0)
        lines.push(`- Pages renamed: ${titles.join(', ')}.`);
    const sections = [];
    for (const p of b.views[0]?.pages ?? []) {
        const old = a.views[0]?.pages.find((x) => x.id === p.id);
        const [x, y] = [old?.access[0]?.name, p.access[0]?.name];
        if (old !== undefined && old.access.length > 1 && p.access.length > 1 && x !== y && !sections.includes(`${q(x ?? '')} → ${q(y ?? '')}`))
            sections.push(`${q(x ?? '')} → ${q(y ?? '')}`);
    }
    if (sections.length > 0)
        lines.push(`- Menu sections renamed: ${sections.join(', ')}.`);
    if (moved.length > 0)
        lines.push(`- Actions moved: ${moved.join('; ')}.`);
    if (staged.length > 0)
        lines.push(`- Forms: ${staged.join('; ')}.`);
    const fa = a.formats;
    const fb = b.formats;
    const formats = [];
    if (fa.instant !== fb.instant)
        formats.push(`dates and times become ${fb.instant === 'long' ? 'long' : fb.instant === 'short' ? 'short numeric' : 'ISO-like'}`);
    if (fa.money !== fb.money)
        formats.push(`amounts are written with ${fb.money === 'code' ? 'the ISO currency code after the number' : 'the currency symbol'}`);
    if (fa.percent !== fb.percent)
        formats.push(`percentages ${fb.percent === 'short' ? 'drop trailing zeros' : 'always have two decimals'}`);
    if (fa.boolean.join() !== fb.boolean.join())
        formats.push(`yes/no values read ${q(fb.boolean[0])} / ${q(fb.boolean[1])}`);
    if (fa.nullText !== fb.nullText)
        formats.push(`a missing value reads ${q(fb.nullText)}`);
    if (fa.emptyList !== fb.emptyList)
        formats.push(`an empty list reads ${q(fb.emptyList)}`);
    if (formats.length > 0)
        lines.push(`- Display formats: ${formats.join('; ')}.`);
    const errors = Object.keys(b.errors).filter((c) => a.errors[c] !== b.errors[c]).length;
    if (errors > 0)
        lines.push(`- Error messages are reworded (${String(errors)} of ${String(Object.keys(b.errors).length)}).`);
    const columns = (m) => JSON.stringify(m.views.flatMap((v) => v.operations.flatMap((o) => o.result.tables.map((t) => [o.op, t.path, t.columns.map((c) => c.path)]))));
    const tableNames = (m) => m.views.flatMap((v) => v.operations.flatMap((o) => o.result.tables)).length;
    if (columns(a) !== columns(b))
        lines.push(`- Tables: column order changes${tableNames(a) !== tableNames(b) ? ', and some columns move to a table of their own' : ''}.`);
    const labels = (m) => {
        const out = new Map();
        for (const v of m.views) {
            for (const o of v.operations) {
                for (const s of o.form?.steps ?? [])
                    for (const f of s.fields)
                        out.set(`${v.version ?? ''}/${o.op}/in/${f.arg}`, f.label);
                for (const f of o.result.fields)
                    out.set(`${v.version ?? ''}/${o.op}/out/${f.path}`, f.label);
            }
        }
        return out;
    };
    const la = labels(a);
    let renamedLabels = 0;
    for (const [k, l] of labels(b))
        if (la.has(k) && la.get(k) !== l)
            renamedLabels += 1;
    if (renamedLabels + renamedButtons > 0)
        lines.push(`- Vocabulary: ${String(renamedLabels)} field labels and ${String(renamedButtons)} buttons are renamed, along with form names, dialog titles and the names of the result and error regions.`);
    lines.push('');
    return lines.join('\n');
}
/**
 * The content of `docs/ui.md` for (period, revision). With `previousRevision`,
 * a short note on what the redesign changes is put at the top.
 */
export function renderUiDoc(periodIndex, revision = 0, previousRevision) {
    const map = uiMap(periodIndex, revision);
    const c = map.context;
    const out = [];
    out.push(`# Web interface — period P${String(map.period)}, screens revision R${String(map.revision)}`, '');
    if (previousRevision !== undefined && previousRevision !== revision)
        out.push('## What changes in this redesign', '', describeUiRevisionChange(periodIndex, previousRevision, revision));
    out.push('## 1. The application', '', `The service also serves a web interface under ${code('/app/')}: a single-page application written in React and TypeScript and built with Vite. This document specifies its screens. It does not restate what the operations do: that is the ticket's and the contract's (${code('docs/api.yaml')}) business; each screen names the contract operation it calls.`, '', `- After the first load there is NO full-page navigation: screens change through the History API (${code('pushState')}), and the browser's address always matches the screen. Opening or reloading any route under ${code('/app/')} shows the same screen, with the same record selected.`, '- The interface has no source of truth other than the API of the same service (same origin). It keeps no business data of its own.', `- Time: the test bench's browser adds ${code('X-Request-Time')} to every request. The application does nothing about it.`, `- An operation that is not in this period's contract has no screen: no page, no menu entry, no form, no panel for it. A route under ${code('/app/')} that is not described below shows the heading ${q(map.notFound.title)}.`, '', '## 2. How the screens are checked', '', 'The bench drives the application like a user and finds every element by its ARIA role and accessible name, never by an id, a class or a test attribute. The names below are therefore exact, case included. It recognizes native elements and explicit `role` attributes alike:', '', `- pages: one level-1 ${code('heading')} with the page title;`, `- forms: ${code('form')} with an accessible name (${code('aria-label')} or ${code('aria-labelledby')}); fields: a control whose label is exactly the label given (${code('textbox')} for text, amounts and rates, ${code('spinbutton')} for whole numbers, ${code('combobox')} — a ${code('select')} — for choices, whose first option is empty); buttons: ${code('button')} with exactly the name given;`, `  Associate each label with its control by ${code('for')}/${code('id')} (or ${code('aria-label')}): a ${code('select')} wrapped inside its ${code('label')} takes the text of its options into its accessible name, which is then no longer the label;`, `- label/value pairs: ${code('term')} followed by ${code('definition')} (${code('dt')} / ${code('dd')}), the label in the term and the formatted value in the definition;`, `- lists: ${code('table')} with an accessible name (${code('aria-label')}, ${code('aria-labelledby')} or ${code('caption')}), one ${code('columnheader')} per column in the given order, one ${code('row')} of ${code('cell')}s per element. A table is shown whenever its list is present in the response, even empty (headers only), and is not shown when the list is absent. A cell whose field is absent from its row is empty;`, `- dialogs: ${code('dialog')} named by its title.`, '', '## 3. Session context', '');
    const ctxFields = [];
    if (c.tenant !== undefined)
        ctxFields.push(`a text field ${q(c.tenant.label)}: the tenant of every request path (${code('/tenants/{tenant}/…')}); empty means ${code('default')}`);
    if (c.actor !== undefined)
        ctxFields.push(`a text field ${q(c.actor.label)}: sent as the ${code('X-Actor')} header of every request; empty means no header`);
    if (c.version !== undefined) {
        ctxFields.push(`a selector ${q(c.version.label)} with the options ${c.version.options.map(q).join(' and ')}: sent as the ${code('X-Api-Version')} header of every request; it also selects which set of screens is shown (section 8 describes both); changing it goes back to the home page`);
    }
    if (ctxFields.length === 0) {
        out.push(`At this period there is no tenant and no actor to choose: every request path uses the tenant ${code('default')}, and no ${code('X-Actor')} header is sent.`, '');
    }
    else {
        out.push(`Every screen shows, at the top, a form named ${q(c.name)} with:`, '', ...ctxFields.map((f) => `- ${f};`), '');
        out.push('A change applies at once to the next request (there is no button); it does not move the user to another screen and does not reload what is displayed. The values are kept across a browser reload.', '');
        if (c.tenant === undefined)
            out.push(`There is no tenant yet: every request path uses the tenant ${code('default')}.`, '');
    }
    const sample = map.views[0];
    out.push('## 4. Navigation', '');
    if (map.navigation.tabs === null) {
        out.push(`Every screen shows a ${code('navigation')} landmark named ${q(map.navigation.name)} with one ${code('link')} to the home page (${q(map.home.title)}, route ${code('/app/')}, heading ${q(map.home.title)}) and one link per page, named by the page title.`, '');
    }
    else {
        out.push(`Every screen shows a ${code('navigation')} landmark named ${q(map.navigation.name)} with one ${code('link')} to the home page (${q(map.home.title)}, route ${code('/app/')}, heading ${q(map.home.title)}) and one link per SECTION. A section link opens the first page of the section. Inside a section, a ${code('tablist')} named ${q(map.navigation.tabs)} shows one ${code('tab')} per page of the section; the tab of the current page is selected.`, '');
    }
    out.push(...table(['Page', 'Route', 'Path from the home page'], sample.pages.map((p) => [p.title, code(p.route), p.access.map((a) => `${a.role} ${q(a.name)}`).join(' → ')])));
    out.push('## 5. Behaviour common to all pages', '', `- **Sending a form.** Text is sent as typed. A whole number is sent as a JSON number. An amount is typed in units with a dot and two decimals (${code('12.50')}) and sent as an integer number of cents (${code('1250')}); a rate is typed with six decimals (${code('1.196336')}) and sent as an integer number of millionths (${code('1196336')}). An optional field left empty is not sent at all. Arguments go in the JSON body (${code('POST')}, ${code('PUT')}) or in the query string (${code('GET')}, ${code('DELETE')}), except the path identifier.`, '- **Validation.** The submit button of a form (or the button to its next step) is disabled while a required field of the visible step is empty, or while a whole number, an amount or a rate is not written in the expected form. Nothing else is validated on the client: every other refusal comes from the service.', '- **Forms keep what was typed** after a submission; they are emptied when the user leaves the page.', `- **Outcome.** Each page has one outcome area. A success shows a region with ${code('role=status')} named ${q(map.outcome.status)}, containing a heading and the result. A refusal shows an element with ${code('role=alert')} named ${q(map.outcome.alert)}, containing only the error message (section 7). Never both. The previous outcome disappears as soon as a new request is sent (or a record is looked up), and nothing is shown while waiting.`, `- **Record panels.** After a successful action on the selected record, the record's panel shows the record's new state without a page reload.`, '- **Confirmation dialogs** are modal; nothing is sent before the confirming button is pressed.', '', '## 6. Display formats', '', 'Every value shown in a result or a panel is written in a fixed format, chosen so that the value can be read back from the screen:', '', ...table(['Format', 'Writing', 'Examples'], examples(map)), `A ${code('null')} value, whatever its format, reads ${q(map.formats.nullText)}. A value that does not have the shape its format expects is shown as is.`, '', 'Labels of enumerated values:', '');
    const used = new Set();
    for (const v of map.views) {
        for (const o of v.operations) {
            for (const f of [...o.result.fields, ...o.result.tables.flatMap((t) => t.columns)])
                if (f.format.startsWith('enum:'))
                    used.add(f.format.slice(5));
        }
    }
    if (used.size === 0)
        out.push('- (none at this period)');
    for (const [name, values] of Object.entries(map.enums)) {
        if (!used.has(name))
            continue;
        out.push(`- ${name}: ${Object.entries(values).map(([v, l]) => `${code(v)} → ${q(l)}`).join(', ')}`);
    }
    out.push('', '## 7. Error messages', '', 'A refusal of the service is shown by its code (v1 form `error: CODE`, or v2 form `error: { code: CODE }`):', '');
    out.push(...table(['Code', 'Message'], Object.entries(map.errors).map(([k, v]) => [code(k), v])));
    out.push(`Any other failure (unknown code, unreadable answer, network error) reads ${q(map.errorUnknown)}.`, '');
    out.push('## 8. Pages', '');
    for (const v of map.views) {
        if (map.views.length > 1)
            out.push(`## Screens shown when ${q(c.version?.label ?? '')} is ${q(v.version ?? '')}`, '', `Every request carries ${code(`X-Api-Version: ${v.version ?? ''}`)}.`, '');
        for (const p of v.pages)
            out.push(...pageLines(map, v, p));
    }
    return `${out.join('\n').replace(/\n{3,}/gu, '\n\n')}\n`;
}
//# sourceMappingURL=doc.js.map