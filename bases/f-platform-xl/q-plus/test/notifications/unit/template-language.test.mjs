import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseTemplateText, tryParseTemplateText } from '../../../src/modules/notifications/template-language/template-parser.mjs';
import { scanPlaceholders } from '../../../src/modules/notifications/template-language/placeholder-scanner.mjs';
import { referencedVariables } from '../../../src/modules/notifications/template-language/template-nodes.mjs';
import { renderNodes } from '../../../src/modules/notifications/rendering/text-renderer.mjs';
import { truncateText, trimAsciiSpaces, firstLineOf, compareByCodePoint, codePointLength } from '../../../src/modules/notifications/shared/text-units.mjs';

test('scanner cuts literals and specifications', () => {
  assert.deepEqual(scanPlaceholders('a {{ x }} b}} {c'), [
    { kind: 'literal', text: 'a ' }, { kind: 'spec', spec: 'x' }, { kind: 'literal', text: ' b}} {c' },
  ]);
  assert.deepEqual(scanPlaceholders(''), []);
  assert.deepEqual(scanPlaceholders('{{a}}{{b}}').map((p) => p.spec), ['a', 'b']);
});

test('only U+0020 is trimmed', () => {
  assert.equal(trimAsciiSpaces('  a b  '), 'a b');
  assert.equal(trimAsciiSpaces('\ta\t'), '\ta\t');
  assert.equal(tryParseTemplateText('{{\tname}}'), undefined);
});

test('parser builds filters and plural forms', () => {
  const nodes = parseTemplateText('{{ n | plural: one = # item ; other=# items=|x}} {{d|date}}');
  assert.deepEqual(nodes[0].filter, { kind: 'plural', forms: { one: ' # item ', other: '# items=|x' } });
  assert.equal(nodes[2].filter.kind, 'date');
  assert.deepEqual(referencedVariables(nodes), ['n', 'd']);
  assert.equal(tryParseTemplateText('{{n|plural:one=a;other=b;many}}'), undefined);
});

test('renderer applies filters and plural #', () => {
  const nodes = parseTemplateText('{{s|upper}} {{s|lower}} {{s}} {{n}} {{n|number}} {{n|plural:one=# x;other=# xs}}');
  assert.equal(renderNodes(nodes, 'en', { s: 'Straße i', n: -1234 }), 'STRASSE I straße i Straße i -1234 -1,234 -1,234 xs');
  const nfc = parseTemplateText('{{s}}');
  assert.equal(renderNodes(nfc, 'fr', { s: 'é' }), 'é');
});

test('renderer reports the first error', () => {
  const nodes = parseTemplateText('{{a|number}}{{b}}');
  assert.throws(() => renderNodes(nodes, 'en', { a: 'x' }), (error) => error.code === 'FAILED_PRECONDITION');
  assert.throws(() => renderNodes(nodes, 'en', { a: 1 }), (error) => error.code === 'FAILED_PRECONDITION');
});

test('truncation, first line, code point order', () => {
  assert.equal(truncateText('abc', 3), 'abc');
  assert.equal(truncateText('abcd', 3), 'ab…');
  assert.equal(truncateText('\u{1F600}\u{1F600}\u{1F600}', 2), '\u{1F600}…');
  assert.equal(firstLineOf('a\nb'), 'a');
  assert.equal(firstLineOf('ab'), 'ab');
  assert.ok(compareByCodePoint('Z', 'a') < 0);
  assert.ok(compareByCodePoint('\u{1F600}', '￿') > 0);
  assert.equal(compareByCodePoint('a', 'a'), 0);
  assert.ok(compareByCodePoint('ab', 'a') > 0);
  assert.equal(codePointLength('\u{1F600}'), 1);
});
