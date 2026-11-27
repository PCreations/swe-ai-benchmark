import { test } from 'node:test';
import assert from 'node:assert/strict';
import { normEmail } from '../../../src/modules/crm/normalization/email.mjs';
import { deriveEmailKey, emailKeyOfValue, stripSubAddress } from '../../../src/modules/crm/normalization/email-key.mjs';
import { normPhone } from '../../../src/modules/crm/normalization/phone.mjs';
import { isValidDomainName, normalizeCompanyDomain, stripWwwPrefix } from '../../../src/modules/crm/normalization/domain.mjs';
import { normalizeTag, normalizeTagList, unionTagLists } from '../../../src/modules/crm/normalization/tags.mjs';

test('normEmail: table of the doc §4.1', () => {
  assert.deepEqual(normEmail(' Helene.Durand+crm@Durand-Ind.fr '), { valid: true, value: 'helene.durand+crm@durand-ind.fr', key: 'helene.durand@durand-ind.fr', reason: null });
  assert.deepEqual(normEmail('J.Doe+News@GoogleMail.com'), { valid: true, value: 'j.doe+news@googlemail.com', key: 'jdoe@gmail.com', reason: null });
  assert.deepEqual(normEmail('+promo@exemple.org'), { valid: true, value: '+promo@exemple.org', key: '+promo@exemple.org', reason: null });
  assert.equal(normEmail('a..b@x.fr').reason, 'local_part');
  assert.equal(normEmail('a@b@c.fr').reason, 'at_sign');
  assert.equal(normEmail('x@exemple.c0m').reason, 'domain');
});

test('normEmail: every rejection reason, in rule order', () => {
  assert.equal(normEmail(' \t\r\n').reason, 'empty');
  assert.equal(normEmail(`${'a'.repeat(250)}@b.fr`).reason, 'length');
  assert.equal(normEmail('plain').reason, 'at_sign');
  assert.equal(normEmail('@x.fr').reason, 'local_part');
  assert.equal(normEmail('.a@x.fr').reason, 'local_part');
  assert.equal(normEmail('a.@x.fr').reason, 'local_part');
  assert.equal(normEmail('é@x.fr').reason, 'local_part');
  assert.equal(normEmail(`${'a'.repeat(65)}@x.fr`).reason, 'local_part');
  assert.equal(normEmail('a@').reason, 'domain');
  assert.equal(normEmail('a@-x.fr').reason, 'domain');
  assert.equal(normEmail('a@www.fr').value, 'a@www.fr');
  assert.equal(normEmail(' a@x.fr').reason, 'local_part');
});

test('email key: Gmail dots, sub-address only when + is not first', () => {
  assert.equal(deriveEmailKey('j.d+x', 'googlemail.com'), 'jd@gmail.com');
  assert.equal(deriveEmailKey('j.d+x', 'other.com'), 'j.d@other.com');
  assert.equal(stripSubAddress('+a'), '+a');
  assert.equal(stripSubAddress('+a+b'), '');
  assert.equal(stripSubAddress('ab'), 'ab');
  assert.equal(emailKeyOfValue('a+b@gmail.com'), 'a@gmail.com');
});

test('normPhone: table of the doc §4.2', () => {
  const cases = [
    ['06 12 34 56 78', 'FR', '+33612345678'],
    ['+33 6 12 34 56 78', 'US', '+33612345678'],
    ['0033612345678', 'DE', '+33612345678'],
    ['0470 12 34 56', 'BE', '+32470123456'],
    ['(212) 555-0100', 'US', '+12125550100'],
    ['+352 621 123 456', 'FR', '+352621123456'],
    ['+7 912 345 67 89', 'FR', '+79123456789'],
  ];
  for (const [input, country, value] of cases) {
    assert.deepEqual(normPhone(input, country), { valid: true, value, reason: null }, input);
  }
  assert.equal(normPhone('+33 06 12 34 56 78', 'FR').reason, 'length');
  assert.equal(normPhone('0041 (0)79 123 45 67', 'FR').reason, 'length');
  assert.equal(normPhone('06-12-AB', 'FR').reason, 'characters');
});

test('normPhone: every rejection reason', () => {
  assert.equal(normPhone('  ', 'FR').reason, 'empty');
  assert.equal(normPhone('06+12', 'FR').reason, 'characters');
  assert.equal(normPhone('06\t12', 'FR').reason, 'characters');
  assert.equal(normPhone('+1234567', 'FR').reason, 'length');
  assert.equal(normPhone('+1234567890123456', 'FR').reason, 'length');
  assert.equal(normPhone('+0123456789', 'FR').reason, 'leading_zero');
  assert.equal(normPhone('+33012345678', 'FR').reason, 'leading_zero');
  assert.equal(normPhone('0012345678', 'FR').reason, 'length');
  assert.equal(normPhone('612345678', 'FR').value, '+33612345678');
  assert.equal(normPhone('00612345678', 'FR').value, '+612345678');
  assert.equal(normPhone('0612', 'FR').reason, 'length');
  assert.equal(normPhone('0 0612345678', 'ES').value, '+612345678');
  assert.equal(normPhone('61234567', 'ES').reason, 'length');
  assert.equal(normPhone('012345678', 'ES').reason, 'leading_zero');
  assert.equal(normPhone('1 212 555 0100', 'US').value, '+12125550100');
  assert.equal(normPhone('621123', 'LU').value, '+352621123');
  assert.equal(normPhone('(0)612345678', 'FR').value, '+33612345678');
});

test('domain rule and company domain preparation (§4.3)', () => {
  assert.equal(isValidDomainName('a.fr'), true);
  assert.equal(isValidDomainName('fr'), false);
  assert.equal(isValidDomainName('a..fr'), false);
  assert.equal(isValidDomainName('a.f'), false);
  assert.equal(isValidDomainName('a.f1'), false);
  assert.equal(isValidDomainName('a-.fr'), false);
  assert.equal(isValidDomainName(`${'a'.repeat(64)}.fr`), false);
  assert.equal(isValidDomainName(`${'a.'.repeat(126)}fr`), false);
  assert.equal(stripWwwPrefix('www.fr'), 'www.fr');
  assert.equal(stripWwwPrefix('www.a.fr'), 'a.fr');
  assert.equal(normalizeCompanyDomain('WWW.Durand-Ind.FR'), 'durand-ind.fr');
  assert.equal(normalizeCompanyDomain(' www.fr\n'), 'www.fr');
  assert.equal(normalizeCompanyDomain('ÉCOLE.fr'), null);
});

test('tags (§4.4)', () => {
  assert.deepEqual(normalizeTagList(['VIP', 'prospect', 'vip']), ['prospect', 'vip']);
  assert.equal(normalizeTagList(['ok', '']), null);
  assert.equal(normalizeTag(' A-1 '), 'a-1');
  assert.equal(normalizeTag('x'.repeat(33)), null);
  assert.equal(normalizeTag(3), null);
  assert.deepEqual(unionTagLists(['b', 'a'], ['c', 'a']), ['a', 'b', 'c']);
});
