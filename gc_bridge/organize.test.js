'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const {organizingSnapshot, organizeInventory} = require('./organize');
const notifications = {CasketAdded: 1013, CasketTooFull: 1011};

function fixture({count = 0, mode = 'success', unitName = '2018核子危机-消费级'} = {}) {
  const game = new EventEmitter();
  const unit = {id: '900', def_index: 1201, custom_name: unitName, casket_contained_item_count: count};
  game.inventory = [unit, {id: '1', def_index: 7, paint_index: 44},
    {id: '2', def_index: 7, paint_index: 44}, {id: '3', def_index: 7, paint_index: 44, casket_id: '800'},
    {id: '4', def_index: 7, paint_index: 44, attribute: [{def_index: 312}]},
    {id: '5', def_index: 7, paint_index: 45}];
  const calls = [];
  game.addToCasket = (casketId, itemId) => {
    calls.push([casketId, itemId]);
    if (mode === 'timeout') return;
    if (mode === 'full' || (mode === 'partial' && itemId === '2')) {
      game.emit('itemCustomizationNotification', [casketId], 1011); return;
    }
    const item = game.inventory.find(item => item.id === itemId);
    game.inventory = game.inventory.filter(value => value !== item);
    unit.casket_contained_item_count++;
    if (mode === 'reverse') game.emit('itemCustomizationNotification', [casketId], 1013);
    game.emit('itemRemoved', item);
    if (mode !== 'reverse') game.emit('itemCustomizationNotification', [casketId], 1013);
  };
  const payload = {casket_id: '900', casket_name: unit.custom_name, skin_keys: [[7, 44]]};
  return {game, unit, calls, payload};
}

test('snapshot only exposes ordinary skins and component metadata', () => {
  const h = fixture();
  const snapshot = organizingSnapshot(h.game.inventory, [h.unit]);
  assert.deepEqual(snapshot.ordinary_items.map(item => item.id), ['1', '2', '4', '5']);
  assert.equal(snapshot.ordinary_items.find(item => item.id === '4').trade_protected, true);
  assert.equal(snapshot.storage_units[0].name, h.unit.custom_name);
});

test('moves only matching ordinary items, confirms both event orders, skips protected/stored/unrelated', async () => {
  for (const mode of ['success', 'reverse']) {
    const h = fixture({mode});
    const result = await organizeInventory(h.game, h.payload, () => {}, {notifications});
    assert.deepEqual(h.calls, [['900', '1'], ['900', '2']]);
    assert.deepEqual(result.moved_item_ids, ['1', '2']);
    assert.equal(result.excluded_trade_protected, 1);
    assert.equal(result.error, '');
  }
});

test('insufficient capacity, renamed unit and invalid rule keys never move items', async () => {
  for (const mode of ['capacity', 'name', 'keys']) {
    const h = fixture({count: mode === 'capacity' ? 999 : 0});
    if (mode === 'name') h.payload.casket_name = 'changed';
    if (mode === 'keys') h.payload.skin_keys = [];
    await assert.rejects(organizeInventory(h.game, h.payload, () => {}, {notifications}));
    assert.equal(h.calls.length, 0);
  }
});

test('reports partial success and stops immediately when GC rejects a deposit', async () => {
  const h = fixture({mode: 'partial'});
  const result = await organizeInventory(h.game, h.payload, () => {}, {notifications});
  assert.deepEqual(result.moved_item_ids, ['1']);
  assert.match(result.error, /已满/);
  assert.equal(result.pending_item_id, '2');
  assert.equal(h.calls.length, 2);
});

test('batch mode fills available space and leaves remaining items for the next matching unit', async () => {
  const h = fixture({count: 999});
  h.payload.fill_available = true;
  const first = await organizeInventory(h.game, h.payload, () => {}, {notifications});
  assert.deepEqual(first.moved_item_ids, ['1']);
  assert.equal(first.capacity_skipped, 1);
  const full = await organizeInventory(h.game, h.payload, () => {}, {notifications});
  assert.deepEqual(full.moved_item_ids, []);
  assert.equal(full.capacity_skipped, 1);
  h.game.inventory.push({id: '901', def_index: 1201, custom_name: h.unit.custom_name, casket_contained_item_count: 0});
  const second = await organizeInventory(h.game, {...h.payload, casket_id: '901'}, () => {}, {notifications});
  assert.deepEqual(second.moved_item_ids, ['2']);
  assert.deepEqual(h.calls, [['900', '1'], ['901', '2']]);
});

test('missing notifications refresh once and never resend an uncertain deposit', async () => {
  for (const stored of [true, false]) {
    const h = fixture({mode: 'timeout'});
    let refreshes = 0;
    const result = await organizeInventory(h.game, h.payload, () => {}, {notifications, timeoutMs: 5,
      reconcile: async () => {
        refreshes++;
        if (stored) h.game.inventory.find(item => item.id === h.calls.at(-1)[1]).casket_id = '900';
      }});
    assert.equal(refreshes, stored ? 2 : 1);
    assert.equal(h.calls.length, stored ? 2 : 1);
    assert.equal(result.moved_item_ids.length, stored ? 2 : 0);
    if (!stored) assert.match(result.error, /仍在普通库存/);
  }
});

test('wrong session and changed item state stop before any deposit', async () => {
  const h = fixture();
  await assert.rejects(organizeInventory(h.game, h.payload, () => { throw new Error('wrong account'); }, {notifications}));
  assert.equal(h.calls.length, 0);
});

test('component addition notification alone cannot confirm the item was moved', async () => {
  const h = fixture({mode: 'timeout'});
  h.game.addToCasket = (casket, item) => { h.calls.push([casket, item]); h.game.emit('itemCustomizationNotification', [casket], 1013); };
  const result = await organizeInventory(h.game, h.payload, () => {}, {notifications, timeoutMs: 5});
  assert.equal(result.moved_item_ids.length, 0);
  assert.equal(h.calls.length, 1);
});

test('batch mode can use an unnamed storage unit', async () => {
  const h = fixture({unitName: ''});
  h.payload.casket_name = '';
  h.payload.batch_mode = true;
  h.payload.fill_available = true;
  const result = await organizeInventory(h.game, h.payload, () => {}, {notifications});
  assert.deepEqual(result.moved_item_ids, ['1', '2']);
  assert.equal(result.casket_name, '');
});
