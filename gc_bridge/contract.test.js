'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const {verifyItems} = require('./contract');

const planned = Array.from({length: 10}, (_, index) => ({asset_id: String(1000 + index), wear: '0.12345679'}));
const inventory = planned.map(item => ({id: item.asset_id, paint_wear: Math.fround(Number(item.wear))}));

test('accepts ten unique matching live inventory items', () => {
  assert.deepEqual(verifyItems(planned, 2, inventory), planned.map(item => item.asset_id));
});

test('rejects a stale ID or changed wear before crafting', () => {
  assert.throws(() => verifyItems(planned, 2, inventory.slice(1)), /不在当前/);
  const changed = inventory.map(item => ({...item}));
  changed[0].paint_wear = 0.2;
  assert.throws(() => verifyItems(planned, 2, changed), /找不到/);
});

test('rejects duplicate IDs and mismatched StatTrak recipe', () => {
  const duplicate = planned.map(item => ({...item}));
  duplicate[9].asset_id = duplicate[0].asset_id;
  assert.throws(() => verifyItems(duplicate, 2, inventory), /重复/);
  assert.throws(() => verifyItems(planned, 12, inventory), /找不到/);
});

test('resolves missing IDs from live inventory and preserves planned order', () => {
  const wanted = Array.from({length: 10}, (_, index) => ({
    asset_id: '', wear: String(0.101 + index / 1000), def_index: 7,
    paint_index: 100 + index, variant: '普通',
  }));
  const live = wanted.map((item, index) => ({
    id: String(3000 + index), def_index: item.def_index,
    paint_index: item.paint_index, paint_wear: Math.fround(Number(item.wear)), quality: 4,
  })).reverse();
  assert.deepEqual(verifyItems(wanted, 2, live), wanted.map((_, index) => String(3000 + index)));
});

test('takes distinct matching items and reserves an explicitly selected ID', () => {
  const wanted = Array.from({length: 10}, () => ({
    asset_id: '', wear: '0.12345678', def_index: 7, paint_index: 100, variant: '普通',
  }));
  wanted[9].asset_id = '4000';
  const live = wanted.map((_, index) => ({
    id: String(4000 + index), def_index: 7, paint_index: 100,
    paint_wear: Math.fround(0.12345678), quality: 4,
  }));
  const ids = verifyItems(wanted, 2, live);
  assert.equal(ids[9], '4000');
  assert.equal(new Set(ids).size, 10);
});

test('rejects a different paint, missing inventory item, and souvenir mismatch', () => {
  const wanted = Array.from({length: 10}, () => ({
    asset_id: '', wear: '0.12345678', def_index: 7, paint_index: 100, variant: '普通',
  }));
  const live = wanted.map((_, index) => ({
    id: String(5000 + index), def_index: 7, paint_index: 100,
    paint_wear: Math.fround(0.12345678), quality: 4,
  }));
  assert.throws(() => verifyItems(wanted, 2, live.slice(1)), /第 10 件/);
  const wrongPaint = live.map(item => ({...item, paint_index: 101}));
  assert.throws(() => verifyItems(wanted, 2, wrongPaint), /第 1 件/);
  wanted[0].variant = '纪念品';
  assert.throws(() => verifyItems(wanted, 2, live), /第 1 件/);
});
