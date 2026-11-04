import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fnv1a32, rolloutBucket } from '../../../src/modules/settings/domain/flags/fnv1a.mjs';

const VECTORS = [
  ['', 2166136261, 6261],
  ['a', 3826002220, 2220],
  ['foobar', 3214735720, 5720],
  ['new_checkout:u1', 2502164302, 4302],
  ['new_checkout:u4', 2586052397, 2397],
  ['new_checkout:u5', 2569274778, 4778],
  ['dark_mode:alice', 398786063, 6063],
  ['dark_mode:Bob', 2329195948, 5948],
];

test('fnv1a32 matches the control vectors of §5.2', () => {
  for (const [text, hash, bucket] of VECTORS) {
    assert.equal(fnv1a32(text), hash, text);
    assert.equal(hash % 10000, bucket, text);
  }
});

test('rolloutBucket joins salt and subject with a colon', () => {
  assert.equal(rolloutBucket('new_checkout', 'u1'), 4302);
  assert.equal(rolloutBucket('dark_mode', 'Bob'), 5948);
});

test('fnv1a32 hashes the UTF-8 bytes', () => {
  assert.notEqual(fnv1a32('é'), fnv1a32('é'.normalize('NFD')));
  assert.ok(fnv1a32('\u{1F600}') >= 0);
});
