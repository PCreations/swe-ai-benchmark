import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { detectSeparator } from '../../../src/modules/imports/csv/delimiter-detection.mjs';
import { tokenizeCsv } from '../../../src/modules/imports/csv/csv-tokenizer.mjs';
import { readCsvDocument } from '../../../src/modules/imports/csv/csv-document.mjs';
import { formatCsvField, formatErrorEntriesCsv } from '../../../src/modules/imports/csv/csv-writer.mjs';
import { analyzeHeader } from '../../../src/modules/imports/csv/header-analysis.mjs';
import { markApplied } from '../../../src/modules/imports/domain/import-lifecycle.mjs';

describe('separator detection (doc §5.1)', () => {
  it('counts separators outside quotes on the first logical line', () => {
    assert.equal(detectSeparator('a;b,c;d'), ';');
    assert.equal(detectSeparator('"a;b;c",d'), ',');
    assert.equal(detectSeparator('\r\n\na\tb'), '\t');
    assert.equal(detectSeparator('a;b,c\n;;;;'), ',');
    assert.equal(detectSeparator('abc'), ',');
    assert.equal(detectSeparator('"x\n;;;";a,b'), ',');
  });
});

describe('tokenizer (doc §5.2)', () => {
  it('splits records, skips empty lines and counts physical lines', () => {
    const { records, error } = tokenizeCsv('a,b\r\n\r\n"x\r\ny",z\rlast,\n', ',');
    assert.equal(error, null);
    assert.deepEqual(records, [
      { line: 1, fields: ['a', 'b'] },
      { line: 3, fields: ['x\r\ny', 'z'] },
      { line: 5, fields: ['last', ''] },
    ]);
  });

  it('keeps separators and doubled quotes inside quoted fields', () => {
    assert.deepEqual(tokenizeCsv('"a,""b"""', ',').records, [{ line: 1, fields: ['a,"b"'] }]);
    assert.deepEqual(tokenizeCsv('a,"",', ',').records, [{ line: 1, fields: ['a', '', ''] }]);
  });

  it('reports quote errors with their lines', () => {
    assert.deepEqual(tokenizeCsv('a\n "b"', ',').error, { reason: 'invalid_quote', line: 2 });
    assert.deepEqual(tokenizeCsv('a\n"b\n\nc', ',').error, { reason: 'unterminated_quote', line: 2 });
    assert.deepEqual(tokenizeCsv('"a\nb"c', ',').error, { reason: 'invalid_quote', line: 2 });
  });
});

describe('document reading (doc §5.3)', () => {
  it('reads header, width and numbered data records', () => {
    const document = readCsvDocument('﻿ A ;b\n1;2;3\n', { delimiter: 'auto', hasHeader: true });
    assert.deepEqual(document.columns, ['A', 'b']);
    assert.equal(document.width, 2);
    assert.deepEqual(document.records, [{ record: 1, line: 2, fields: ['1', '2', '3'] }]);
  });

  it('analyses headers: empty before duplicate', () => {
    assert.deepEqual(analyzeHeader(['a', 'A', '']), { ok: false, reason: 'empty_header' });
    assert.deepEqual(analyzeHeader(['é', 'é']), { ok: false, reason: 'duplicate_header' });
    assert.deepEqual(analyzeHeader(['É', 'é']), { ok: true, columns: ['É', 'é'] });
  });
});

describe('error CSV writer (doc §8.11)', () => {
  it('quotes only fields that need it', () => {
    assert.equal(formatCsvField(null), '');
    assert.equal(formatCsvField(12), '12');
    assert.equal(formatCsvField('a,b'), '"a,b"');
    assert.equal(formatCsvField('say "hi"'), '"say ""hi"""');
    assert.equal(formatCsvField('l1\nl2'), '"l1\nl2"');
    assert.equal(formatErrorEntriesCsv([]), 'record,line,column,field,code,value\r\n');
  });
});

describe('import lifecycle', () => {
  it('refuses an illegal transition', () => {
    assert.throws(() => markApplied({ status: 'uploaded' }, {}), /illegal import transition/);
  });
});
