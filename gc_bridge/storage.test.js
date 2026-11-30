'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const {verifyItems} = require('./contract');
const {loadStorageContents, inventorySnapshot, prepareCraftInventory} = require('./storage');
const notifications = {CasketInvFull: 1015, CasketRemoved: 1014};

function fixture() {
  const game = new EventEmitter();
  game.inventory = Array.from({length: 10}, (_, index) => ({
    id: String(1000 + index), def_index: 7, paint_index: 44, paint_wear: 0.15,
    quality: 4, ...(index < 3 ? {casket_id: index === 2 ? '901' : '900'} : {}),
  }));
  const items = game.inventory.map(item => ({asset_id: item.id, def_index: 7, paint_index: 44,
    wear: '0.15', variant: '普通', casket_id: item.casket_id || ''}));
  game.calls = [];
  game.removeFromCasket = (casket, id) => {
    game.calls.push([casket, id]);
    const old = game.inventory.find(item => item.id === id);
    const next = {...old};
    delete next.casket_id;
    game.inventory[game.inventory.indexOf(old)] = next;
    game.emit('itemChanged', old, next);
  };
  return {game, items};
}

test('loads multiple components, deduplicates GC cache and includes source names', async () => {
  const {game} = fixture();
  const contents = game.inventory.filter(item => item.casket_id);
  game.inventory.push({id: '900', def_index: 1201, casket_contained_item_count: 2, custom_name: '材料箱'},
    {id: '901', def_index: 1201, casket_contained_item_count: 1},
    {id: '902', def_index: 1201, casket_contained_item_count: 0});
  const reads = [];
  game.getCasketContents = (id, callback) => { reads.push(id); callback(null, contents.filter(item => item.casket_id === id)); };
  const loaded = await loadStorageContents(game, () => {});
  const snapshot = inventorySnapshot(loaded.inventory, loaded.units);
  assert.deepEqual(reads, ['900', '901', '902']);
  assert.equal(snapshot.items.length, 10);
  assert.equal(snapshot.stored_item_count, 3);
  assert.equal(snapshot.storage_unit_count, 3);
  assert.equal(snapshot.items.find(item => item.id === '1000').casket_name, '材料箱');
  assert.equal(snapshot.items.find(item => item.id === '1002').casket_id, '901');
  assert.equal(game.calls.length, 0);
});

test('fails calculation when component loading is incomplete or fails', async () => {
  const {game} = fixture();
  game.inventory.push({id: '900', def_index: 1201, casket_contained_item_count: 2});
  game.getCasketContents = (_id, callback) => callback(null, []);
  await assert.rejects(loadStorageContents(game, () => {}), /内容不完整/);
  game.getCasketContents = (_id, callback) => callback(new Error('GC timeout'));
  await assert.rejects(loadStorageContents(game, () => {}), /读取库存组件.*GC timeout/);
});

test('ordinary and component items in trade protection are both excluded', () => {
  const {game} = fixture();
  game.inventory[0].attribute = [{def_index: 312}];
  game.inventory[5].attribute = [{def_index: 312}];
  const snapshot = inventorySnapshot(game.inventory, []);
  assert.equal(snapshot.excluded_trade_protected, 2);
  assert.equal(snapshot.items.length, 8);
  assert.equal(snapshot.stored_item_count, 2);
});

test('diagnosis includes protected and time-locked items with location and cooldown metadata', () => {
  const {game} = fixture();
  game.inventory[0].attribute = [{def_index: 312}];
  game.inventory[5].attribute = [{def_index: 312}];
  game.inventory[6].tradable_after = new Date('2100-01-01T00:00:00Z');
  const snapshot = inventorySnapshot(game.inventory, [], {includeProtected: true});
  assert.equal(snapshot.items.length, 10);
  assert.equal(snapshot.excluded_trade_protected, 0);
  assert.equal(snapshot.stored_item_count, 3);
  assert.equal(snapshot.items.filter(item => item.trade_protected).length, 2);
  assert.equal(snapshot.items[0].casket_id, '900');
  assert.equal(snapshot.items[6].tradable_after, 4102444800);
  assert.equal(inventorySnapshot(game.inventory, []).items.length, 8);
});

test('preflight permits only explicitly selected component items without extracting', () => {
  const {game, items} = fixture();
  const ids = verifyItems(items, 2, game.inventory, {allowStored: true});
  assert.equal(ids.length, 10);
  assert.throws(() => verifyItems(items, 2, game.inventory), /找不到/);
  const changed = items.map(item => ({...item}));
  changed[0].casket_id = 'other';
  assert.throws(() => verifyItems(changed, 2, game.inventory, {allowStored: true}), /找不到/);
  changed[0] = {...items[0], asset_id: ''};
  assert.throws(() => verifyItems(changed, 2, game.inventory, {allowStored: true}), /找不到/);
  assert.equal(game.calls.length, 0);
});

test('extracts only selected items from multiple components before final verification', async () => {
  const {game, items} = fixture();
  game.inventory.push({id: '9999', def_index: 7, paint_index: 44, paint_wear: 0.15, casket_id: '900'});
  const prepared = await prepareCraftInventory(game, items, 2, () => {}, {notifications});
  assert.deepEqual(game.calls, [['900', '1000'], ['900', '1001'], ['901', '1002']]);
  assert.deepEqual(prepared.ids, items.map(item => item.asset_id));
  assert.deepEqual(prepared.withdrawn_item_ids, ['1000', '1001', '1002']);
  assert.equal(game.inventory.find(item => item.id === '9999').casket_id, '900');
  assert.equal(game.listenerCount('itemChanged'), 0);
});

test('waits for ordinary inventory confirmation rather than a casket notification', async () => {
  const {game, items} = fixture();
  game.removeFromCasket = (casket, id) => {
    game.calls.push([casket, id]);
    game.emit('itemCustomizationNotification', [casket], notifications.CasketRemoved);
    game.emit('itemAcquired', game.inventory.find(item => item.id === id));
  };
  await assert.rejects(prepareCraftInventory(game, items, 2, () => {}, {notifications, timeoutMs: 10}), /超时.*未发送汰换/);
  assert.equal(game.calls.length, 1);
  assert.equal(game.listenerCount('itemAcquired'), 0);
  assert.equal(game.listenerCount('itemCustomizationNotification'), 0);
});

test('stops on full ordinary inventory, reports partial extraction and cleans listeners', async () => {
  const {game, items} = fixture();
  const remove = game.removeFromCasket;
  game.removeFromCasket = (casket, id) => {
    if (id === '1000') remove(casket, id);
    else game.emit('itemCustomizationNotification', [casket], notifications.CasketInvFull);
  };
  await assert.rejects(prepareCraftInventory(game, items, 2, () => {}, {notifications}), /普通库存已满.*未发送汰换.*已确认取出 1 件/);
  assert.equal(game.calls.length, 1);
  assert.equal(game.listenerCount('itemChanged'), 0);
});

test('changed wear or protected items stop extraction before crafting', async () => {
  const {game, items} = fixture();
  const remove = game.removeFromCasket;
  game.removeFromCasket = (casket, id) => { game.inventory[0].paint_wear = 0.2; remove(casket, id); };
  await assert.rejects(prepareCraftInventory(game, items, 2, () => {}, {notifications}), /找不到.*未发送汰换/);
  assert.equal(game.calls.length, 1);
  const other = fixture();
  other.game.inventory[0].attribute = [{def_index: 312}];
  await assert.rejects(prepareCraftInventory(other.game, other.items, 2, () => {}), /交易保护/);
  assert.equal(other.game.calls.length, 0);
});

test('account or GC disconnection prevents extraction and stops pending withdrawal', async () => {
  const {game, items} = fixture();
  await assert.rejects(prepareCraftInventory(game, items, 2, () => { throw new Error('账号不一致'); }), /账号不一致/);
  assert.equal(game.calls.length, 0);
  game.removeFromCasket = () => game.emit('disconnectedFromGC');
  await assert.rejects(prepareCraftInventory(game, items, 2, () => {}, {notifications}), /连接中断.*未发送汰换/);
});

test('items already withdrawn are reused by exact ID without another extraction', async () => {
  const {game, items} = fixture();
  for (const item of game.inventory) delete item.casket_id;
  const result = await prepareCraftInventory(game, items, 2, () => {});
  assert.equal(result.ids.length, 10);
  assert.deepEqual(result.withdrawn_item_ids, []);
  assert.equal(game.calls.length, 0);
});

test('zeroed GC component attributes mean ordinary inventory, using the real library parser', async () => {
  const {game, items} = fixture();
  const GlobalOffensive = require('globaloffensive');
  for (const item of game.inventory) {
    item.inventory = 1;
    item.attribute = [{def_index: 272, value_bytes: Buffer.alloc(4)}, {def_index: 273, value_bytes: Buffer.alloc(4)}];
    GlobalOffensive.prototype._processSOEconItem(item);
    assert.equal(item.casket_id, '0');
  }
  const prepared = await prepareCraftInventory(game, items, 2, () => {});
  assert.equal(prepared.ids.length, 10);
  assert.equal(inventorySnapshot(game.inventory, []).stored_item_count, 0);
  assert.equal(game.calls.length, 0);
});

test('timeout refresh confirms a completed extraction without sending the request twice', async () => {
  const {game, items} = fixture();
  const remove = game.removeFromCasket;
  game.removeFromCasket = (casket, id) => {
    if (id === '1000') game.calls.push([casket, id]);
    else remove(casket, id);
  };
  let refreshed = 0;
  const events = [];
  const prepared = await prepareCraftInventory(game, items, 2, () => {}, {
    timeoutMs: 5, trace: entry => events.push(entry),
    reconcile: async () => { refreshed++; delete game.inventory[0].casket_id; return true; },
  });
  assert.equal(refreshed, 1);
  assert.deepEqual(game.calls.map(call => call[1]), ['1000', '1001', '1002']);
  assert.deepEqual(prepared.withdrawn_item_ids, ['1000', '1001', '1002']);
  assert.ok(events.some(entry => entry.event === 'timeout'));
  assert.ok(events.some(entry => entry.event === 'confirmed' && entry.item_id === '1000'));
});

test('fresh GC still showing the item inside storage reports failure and never retries extraction', async () => {
  const {game, items} = fixture();
  game.removeFromCasket = (casket, id) => game.calls.push([casket, id]);
  await assert.rejects(prepareCraftInventory(game, items, 2, () => {}, {
    timeoutMs: 5, reconcile: async () => true,
  }), /GC 刷新确认.*仍在库存组件.*未发送汰换/);
  assert.equal(game.calls.length, 1);
});

test('inventory-full notification referring to the item instead of the component is recognized', async () => {
  const {game, items} = fixture();
  game.removeFromCasket = (_casket, id) => game.emit('itemCustomizationNotification', [id], notifications.CasketInvFull);
  await assert.rejects(prepareCraftInventory(game, items, 2, () => {}, {notifications}), /普通库存已满.*未发送汰换/);
});
