export const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
export const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
export const CURRENCY_SYMBOLS = { EUR: '€', USD: '$', GBP: '£' };
const NBSP = ' ';
const p2 = (n) => String(n).padStart(2, '0');
/** Any whitespace collapsed to one plain space, edges trimmed. */
export function normalizeText(s) {
    return s.replace(/[\s   ]+/gu, ' ').trim();
}
const RE_UTC = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/u;
const RE_LOCAL = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})([+-])(\d{2}):(\d{2})$/u;
const ZONE = 'UTC(?:[+-]\\d{1,2}(?::\\d{2})?)?';
function zoneLabel(sign, hh, mm) {
    if (hh === '00' && mm === '00')
        return 'UTC';
    return `UTC${sign}${String(Number(hh))}${mm === '00' ? '' : `:${mm}`}`;
}
function wallOf(v, local) {
    const m = (local ? RE_LOCAL : RE_UTC).exec(v);
    if (m === null)
        return null;
    const n = (i) => Number(m[i]);
    if (n(2) < 1 || n(2) > 12 || n(4) > 23)
        return null;
    return { y: n(1), mo: n(2), d: n(3), h: n(4), mi: n(5), s: n(6), zone: local ? zoneLabel(m[7], m[8], m[9]) : 'UTC' };
}
const weekday = (y, mo, d) => WEEKDAYS[new Date(Date.UTC(y, mo - 1, d)).getUTCDay()];
/** 12-hour clock, en-US: 0:05:09 -> "12:05:09 AM", 13:00:00 -> "1:00:00 PM". */
function clock12(h, mi, s) {
    return `${String(h % 12 === 0 ? 12 : h % 12)}:${p2(mi)}:${p2(s)} ${h < 12 ? 'AM' : 'PM'}`;
}
function parseClock12(h, mi, s, ap) {
    const hh = Number(h);
    if (hh < 1 || hh > 12)
        return null;
    const h24 = ap === 'AM' ? (hh === 12 ? 0 : hh) : hh === 12 ? 12 : hh + 12;
    return `${p2(h24)}:${mi}:${s}`;
}
function formatInstant(v, local, f) {
    const w = wallOf(v, local);
    if (w === null)
        return v;
    if (f.instant === 'long')
        return `${weekday(w.y, w.mo, w.d)}, ${MONTHS[w.mo - 1]} ${String(w.d)}, ${String(w.y)} at ${clock12(w.h, w.mi, w.s)} ${w.zone}`;
    if (f.instant === 'short')
        return `${p2(w.mo)}/${p2(w.d)}/${String(w.y)}, ${clock12(w.h, w.mi, w.s)} ${w.zone}`;
    return `${String(w.y)}-${p2(w.mo)}-${p2(w.d)} ${p2(w.h)}:${p2(w.mi)}:${p2(w.s)} ${w.zone}`;
}
function zoneBack(z) {
    if (z === 'UTC')
        return '+00:00';
    const m = /^UTC([+-])(\d{1,2})(?::(\d{2}))?$/u.exec(z);
    if (m === null)
        return null;
    return `${m[1]}${p2(Number(m[2]))}:${m[3] ?? '00'}`;
}
function parseInstant(t, local, f) {
    let y, mo, d, time, zone;
    if (f.instant === 'long') {
        const m = new RegExp(`^(\\p{L}+), (\\p{L}+) (\\d{1,2}), (\\d{4}) at (\\d{1,2}):(\\d{2}):(\\d{2}) (AM|PM) (${ZONE})$`, 'u').exec(t);
        if (m === null)
            return null;
        mo = MONTHS.indexOf(m[2]) + 1;
        if (mo === 0)
            return null;
        d = Number(m[3]);
        y = Number(m[4]);
        if (weekday(y, mo, d) !== m[1])
            return null;
        time = parseClock12(m[5], m[6], m[7], m[8]);
        zone = m[9];
    }
    else if (f.instant === 'short') {
        const m = new RegExp(`^(\\d{2})/(\\d{2})/(\\d{4}), (\\d{1,2}):(\\d{2}):(\\d{2}) (AM|PM) (${ZONE})$`, 'u').exec(t);
        if (m === null)
            return null;
        mo = Number(m[1]);
        d = Number(m[2]);
        y = Number(m[3]);
        time = parseClock12(m[4], m[5], m[6], m[7]);
        zone = m[8];
    }
    else {
        const m = new RegExp(`^(\\d{4})-(\\d{2})-(\\d{2}) (\\d{2}:\\d{2}:\\d{2}) (${ZONE})$`, 'u').exec(t);
        if (m === null)
            return null;
        y = Number(m[1]);
        mo = Number(m[2]);
        d = Number(m[3]);
        time = m[4];
        zone = m[5];
    }
    if (time === null)
        return null;
    const base = `${String(y).padStart(4, '0')}-${p2(mo)}-${p2(d)}T${time}`;
    if (!local)
        return zone === 'UTC' ? `${base}Z` : null;
    const z = zoneBack(zone);
    return z === null ? null : `${base}${z}`;
}
function formatDate(v, f) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/u.exec(v);
    if (m === null)
        return v;
    const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
    if (mo < 1 || mo > 12)
        return v;
    if (f.instant === 'long')
        return `${MONTHS[mo - 1]} ${String(d)}, ${String(y)}`;
    if (f.instant === 'short')
        return `${p2(mo)}/${p2(d)}/${String(y)}`;
    return v;
}
function parseDate(t, f) {
    if (f.instant === 'long') {
        const m = /^(\p{L}+) (\d{1,2}), (\d{4})$/u.exec(t);
        if (m === null)
            return null;
        const mo = MONTHS.indexOf(m[1]) + 1;
        return mo === 0 ? null : `${m[3]}-${p2(mo)}-${p2(Number(m[2]))}`;
    }
    if (f.instant === 'short') {
        const m = /^(\d{2})\/(\d{2})\/(\d{4})$/u.exec(t);
        return m === null ? null : `${m[3]}-${m[1]}-${m[2]}`;
    }
    return /^\d{4}-\d{2}-\d{2}$/u.test(t) ? t : null;
}
function formatMonth(v, f) {
    const m = /^(\d{4})-(\d{2})$/u.exec(v);
    if (m === null)
        return v;
    const mo = Number(m[2]);
    if (mo < 1 || mo > 12)
        return v;
    if (f.instant === 'long')
        return `${MONTHS[mo - 1]} ${m[1]}`;
    if (f.instant === 'short')
        return `${m[2]}/${m[1]}`;
    return v;
}
function parseMonth(t, f) {
    if (f.instant === 'long') {
        const m = /^(\p{L}+) (\d{4})$/u.exec(t);
        if (m === null)
            return null;
        const mo = MONTHS.indexOf(m[1]) + 1;
        return mo === 0 ? null : `${m[2]}-${p2(mo)}`;
    }
    if (f.instant === 'short') {
        const m = /^(\d{2})\/(\d{4})$/u.exec(t);
        return m === null ? null : `${m[2]}-${m[1]}`;
    }
    return /^\d{4}-\d{2}$/u.test(t) ? t : null;
}
/** en-US decimal writing of an integer divided by 10^dec: groups of three with commas, dot. */
export function decimalEn(n, dec, group) {
    const abs = Math.abs(n);
    const scale = 10 ** dec;
    let int = String(Math.floor(abs / scale));
    if (group)
        int = int.replace(/\B(?=(\d{3})+(?!\d))/gu, ',');
    return `${n < 0 ? '-' : ''}${int}${dec > 0 ? `.${String(abs % scale).padStart(dec, '0')}` : ''}`;
}
function parseDecimalEn(t, dec) {
    const m = new RegExp(`^(-)?(\\d{1,3}(?:,\\d{3})*|\\d+)${dec > 0 ? `\\.(\\d{${String(dec)}})` : ''}$`, 'u').exec(t);
    if (m === null)
        return null;
    const v = Number(m[2].replace(/,/gu, '')) * 10 ** dec + (dec > 0 ? Number(m[3]) : 0);
    return m[1] === '-' ? -v : v;
}
/** `symbol`: "-€1,234.56" ("JPY 1,234.56" for a currency without a symbol); `code`: "-1,234.56 EUR". */
export function formatMoney(cents, currency, f) {
    const number = decimalEn(Math.abs(cents), 2, true);
    const sign = cents < 0 ? '-' : '';
    if (f.money === 'code')
        return `${sign}${number}${NBSP}${currency}`;
    const symbol = CURRENCY_SYMBOLS[currency];
    return symbol !== undefined ? `${sign}${symbol}${number}` : `${sign}${currency}${NBSP}${number}`;
}
function parseMoney(t, f) {
    if (f.money === 'code') {
        const m = /^(-?[\d,]+\.\d{2}) ([A-Z]{3})$/u.exec(t);
        if (m === null)
            return null;
        const cents = parseDecimalEn(m[1], 2);
        return cents === null ? null : { cents, currency: m[2] };
    }
    const m = /^(-)?(?:([€$£])|([A-Z]{3}) )([\d,]+\.\d{2})$/u.exec(t);
    if (m === null)
        return null;
    const abs = parseDecimalEn(m[4], 2);
    if (abs === null)
        return null;
    let currency = m[3];
    if (m[2] !== undefined)
        currency = Object.entries(CURRENCY_SYMBOLS).find(([, s]) => s === m[2])?.[0];
    else if (currency !== undefined && CURRENCY_SYMBOLS[currency] !== undefined)
        return null;
    return currency === undefined ? null : { cents: m[1] === '-' ? -abs : abs, currency };
}
function formatPercent(bp, f) {
    if (f.percent === 'fixed')
        return `${decimalEn(bp, 2, true)}%`;
    const frac = String(Math.abs(bp) % 100).padStart(2, '0').replace(/0+$/u, '');
    return `${bp < 0 ? '-' : ''}${decimalEn(Math.trunc(Math.abs(bp) / 100), 0, true)}${frac === '' ? '' : `.${frac}`}%`;
}
function parsePercent(t, f) {
    if (!t.endsWith('%'))
        return null;
    const n = t.slice(0, -1);
    if (f.percent === 'fixed')
        return parseDecimalEn(n, 2);
    const m = /^(-?[\d,]+)(?:\.(\d{1,2}))?$/u.exec(n);
    if (m === null || (m[2] !== undefined && m[2].endsWith('0')))
        return null;
    return parseDecimalEn(`${m[1]}.${(m[2] ?? '').padEnd(2, '0')}`, 2);
}
/** The text the UI shows for a response value. */
export function formatValue(v, format, ctx) {
    const f = ctx.formats;
    if (v === null)
        return f.nullText;
    if (format.startsWith('list:')) {
        if (!Array.isArray(v))
            return String(v);
        return v.length === 0 ? f.emptyList : v.map((x) => String(x)).join(', ');
    }
    if (format.startsWith('enum:')) {
        const t = ctx.enums[format.slice(5)] ?? {};
        return typeof v === 'string' ? (t[v] ?? v) : String(v);
    }
    const int = typeof v === 'number' && Number.isInteger(v);
    switch (format) {
        case 'boolean':
            return v === true ? f.boolean[0] : v === false ? f.boolean[1] : String(v);
        case 'money':
            return int ? formatMoney(v, ctx.currency ?? 'EUR', f) : String(v);
        case 'rate':
            return int ? decimalEn(v, 6, false) : String(v);
        case 'percent':
            return int ? formatPercent(v, f) : String(v);
        case 'instant':
            return typeof v === 'string' ? formatInstant(v, false, f) : String(v);
        case 'local_instant':
            return typeof v === 'string' ? formatInstant(v, true, f) : String(v);
        case 'date':
            return typeof v === 'string' ? formatDate(v, f) : String(v);
        case 'month':
            return typeof v === 'string' ? formatMonth(v, f) : String(v);
        default:
            return String(v);
    }
}
/** The response value a displayed text stands for; `ok: false` when the text does not have the format's shape. */
export function parseValue(text, format, ctx) {
    const f = ctx.formats;
    const t = normalizeText(text);
    if (t === normalizeText(f.nullText))
        return { ok: true, value: null };
    if (format.startsWith('list:')) {
        if (t === normalizeText(f.emptyList))
            return { ok: true, value: [] };
        const parts = t.split(', ');
        if (format === 'list:integer')
            return parts.every((x) => /^-?\d+$/u.test(x)) ? { ok: true, value: parts.map(Number) } : { ok: false };
        return { ok: true, value: parts };
    }
    if (format.startsWith('enum:')) {
        const table = ctx.enums[format.slice(5)] ?? {};
        const hit = Object.entries(table).find(([, l]) => normalizeText(l) === t);
        return { ok: true, value: hit !== undefined ? hit[0] : t };
    }
    const str = (s) => (s === null ? { ok: false } : { ok: true, value: s });
    const num = (n) => (n === null ? { ok: false } : { ok: true, value: n });
    switch (format) {
        case 'integer':
            return /^-?\d+$/u.test(t) ? { ok: true, value: Number(t) } : { ok: false };
        case 'boolean':
            return t === f.boolean[0] ? { ok: true, value: true } : t === f.boolean[1] ? { ok: true, value: false } : { ok: false };
        case 'money': {
            const m = parseMoney(t, f);
            return m === null ? { ok: false } : { ok: true, value: m.cents, currency: m.currency };
        }
        case 'rate':
            return num(parseDecimalEn(t, 6));
        case 'percent':
            return num(parsePercent(t, f));
        case 'instant':
            return str(parseInstant(t, false, f));
        case 'local_instant':
            return str(parseInstant(t, true, f));
        case 'date':
            return str(parseDate(t, f));
        case 'month':
            return str(parseMonth(t, f));
        default:
            return { ok: true, value: t };
    }
}
/** What the user types in a form field for an argument value; null when the UI cannot enter this value. */
export function inputText(v, type) {
    if (v === undefined)
        return '';
    const int = typeof v === 'number' && Number.isInteger(v);
    switch (type) {
        case 'text':
        case 'choice':
            return typeof v === 'string' ? v : null;
        case 'integer':
            return int ? String(v) : null;
        case 'money':
            return int ? decimalEn(v, 2, false) : null;
        case 'rate':
            return int ? decimalEn(v, 6, false) : null;
    }
}
//# sourceMappingURL=formats.js.map