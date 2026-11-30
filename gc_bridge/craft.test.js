'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {Reader} = require('protobufjs');
const {sendCraft} = require('./craft');

test('GCCraft uses the current protobuf header and exact wire fields, including recipe zero', () => {
  const calls = [];
  sendCraft({sendToGC: (...args) => calls.push(args)}, Array.from({length: 10}, (_, i) => String(i + 1)), 0);
  assert.equal(calls.length, 1);
  const [appid, type, header, payload] = calls[0];
  assert.equal(appid, 730);
  assert.equal(type, 1002);
  assert.deepEqual(header, {});
  assert.equal(payload.toString('hex'), '0800100110021003100410051006100710081009100a');
});

test('protobuf craft IDs preserve integers beyond JavaScript number precision', () => {
  const ids = Array.from({length: 10}, (_, i) => (9007199254740993n + BigInt(i)).toString());
  ids[9] = '18446744073709551615';
  sendCraft({sendToGC: (_appid, _type, _header, payload) => {
    const reader = Reader.create(payload);
    assert.equal(reader.uint32(), 8);
    assert.equal(reader.uint32(), 14);
    const decoded = [];
    while (reader.pos < reader.len) {
      assert.equal(reader.uint32(), 16);
      decoded.push(reader.uint64().toString());
    }
    assert.deepEqual(decoded, ids);
  }}, ids, 14);
});

test('invalid materials or recipe never reach Steam', () => {
  const ids = Array.from({length: 10}, (_, i) => String(i + 1));
  const steam = {sendToGC: () => assert.fail('invalid craft was sent')};
  for (const invalid of [[], ids.slice(1), [...ids.slice(1), '2'], [...ids.slice(1), '0'],
    [...ids.slice(1), '18446744073709551616'], [...ids.slice(1), 123]]) {
    assert.throws(() => sendCraft(steam, invalid, 0));
  }
  for (const recipe of [-1, 5, 15, 0.5, '0']) assert.throws(() => sendCraft(steam, ids, recipe));
});
