'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const fs = require('node:fs');
const vm = require('node:vm');

function harness({full = false, failLoad = false, pauseLoad = false, populateContents = true, unitName = '材料箱', craftFailure = '', playingBlocked = false} = {}) {
  let handler, game, steam;
  const state = {withdrawals: [], deposits: [], crafts: [], diagnostics: [], release: null};
  const inventory = Array.from({length: 10}, (_, index) => ({id: String(1000 + index),
    def_index: 7, paint_index: 44, paint_wear: 0.15, quality: 4,
    ...(index < 2 ? {casket_id: '900'} : {})}));
  const units = [{id: '900', def_index: 1201, custom_name: unitName, casket_contained_item_count: 2}];
  const items = inventory.map(item => ({asset_id: item.id, def_index: 7, paint_index: 44,
    wear: '0.15', variant: '普通', casket_id: item.casket_id || ''}));
  class Steam extends EventEmitter {
    constructor() {
      super();
      steam = this;
      this.steamID = '76561198000000001';
      this.playingState = {blocked: playingBlocked, appid: 730};
      this.webLogOns = 0;
    }
    logOn() { this.emit('loggedOn'); }
    logOff() {}
    webLogOn() { this.webLogOns++; }
    sendToGC(appid, type, header, payload) {
      assert.equal(appid, 730);
      assert.equal(type, 1002);
      assert.ok(header, 'GCCraft must use a protobuf header');
      const reader = require('protobufjs').Reader.create(payload);
      assert.equal(reader.uint32(), 8);
      const recipe = reader.uint32();
      const ids = [];
      while (reader.pos < reader.len) {
        assert.equal(reader.uint32(), 16);
        ids.push(reader.uint64().toString());
      }
      game.craft(ids, recipe);
    }
    gamesPlayed(ids) {
      if (!ids.length) { game.haveGCSession = false; return; }
      game.inventory = [...inventory.filter(item => !item.casket_id), ...units];
      game.haveGCSession = true;
      game.emit('connectedToGC');
    }
  }
  class Game extends EventEmitter {
    static ItemCustomizationNotification = {CasketInvFull: 1015, CasketRemoved: 1014, CasketAdded: 1013, CasketTooFull: 1011};
    constructor() { super(); game = this; this.haveGCSession = false; this.inventory = []; }
    getCasketContents(id, callback) {
      const reply = () => {
      const stored = inventory.filter(item => item.casket_id === id);
      if (populateContents) this.inventory.push(...stored);
        callback(failLoad ? new Error('load failed') : null, stored);
      };
      if (pauseLoad) state.release = reply;
      else reply();
    }
    removeFromCasket(casket, id) {
      state.withdrawals.push(id);
      if (full) { this.emit('itemCustomizationNotification', [casket], 1015); return; }
      const item = inventory.find(item => item.id === id);
      delete item.casket_id;
      this.emit('itemAcquired', item);
    }
    addToCasket(casket, id) {
      state.deposits.push(id);
      const item = inventory.find(item => item.id === id);
      item.casket_id = casket;
      units[0].casket_contained_item_count++;
      this.inventory = this.inventory.filter(value => String(value.id) !== id);
      this.emit('itemRemoved', item);
      this.emit('itemCustomizationNotification', [casket], 1013);
    }
    craft(ids, recipe) {
      assert.ok(ids.every(id => this.inventory.some(item => item.id === id && !item.casket_id)));
      state.crafts.push(ids);
      if (craftFailure === 'throw') throw new Error('send failed');
      this.emit('debug', 'Sending GC message Craft');
      steam.emit('debug', 'Sending 730 GC message 1002');
      steam.emit('debug-traffic-outgoing', Buffer.alloc(102), 5452);
      if (craftFailure === 'timeout') {
        this.haveGCSession = false;
        this.emit('disconnectedFromGC', 1);
        return;
      }
      if (craftFailure === 'reject') { this.emit('craftingComplete', -1, []); return; }
      steam.emit('debug-traffic-incoming', Buffer.alloc(34), 5453);
      this.inventory.push({id: '5000', def_index: 7, paint_index: 55, paint_wear: 0.2, quality: 4});
      this.emit('craftingComplete', recipe, ['5000']);
    }
  }
  const server = {listen: (_port, _host, callback) => callback(), address: () => ({port: 1234})};
  const context = vm.createContext({
    require: name => name === 'node:http' ? {createServer: fn => { handler = fn; return server; }} :
      name === 'node:fs' ? {mkdirSync() {}, existsSync: () => false,
        appendFileSync: (_filename, line) => state.diagnostics.push(JSON.parse(line))} :
      name === 'steam-user' ? Steam : name === 'globaloffensive' ? Game :
      name === './network' ? {steamNetworkOptions: () => ({}), steamErrorMessage: e => e.message} : require(name),
    process: {env: {FLOAT_GC_SECRET: 'test-secret'}, stdout: {write() {}}, on() {}},
    __dirname, Buffer, setTimeout: (fn, ms) => setTimeout(fn, ms === 500 ? 0 : ms === 60000 ? 10 : ms), clearTimeout, setInterval, clearInterval,
  });
  vm.runInContext(fs.readFileSync(require.resolve('./bridge'), 'utf8'), context);
  const request = (path, payload) => new Promise(resolve => {
    const req = new EventEmitter();
    req.method = payload ? 'POST' : 'GET'; req.url = path;
    req.headers = {'x-float-gc-secret': 'test-secret'};
    const response = {writeHead(code) { this.code = code; }, end(body) { resolve({code: this.code, body: JSON.parse(body)}); }};
    handler(req, response);
    if (payload) req.emit('data', JSON.stringify(payload));
    req.emit('end');
  });
  return {request, items, state, game: () => game, steam: () => steam, account: '76561198000000001'};
}

test('logs into the warehouse and reads the GC inventory without a Steam Community web session', async () => {
  const h = harness();
  const login = await h.request('/login', {account_name: 'test', password: 'test'});
  assert.equal(login.code, 200);
  assert.equal(login.body.ready, true);
  assert.equal(h.steam().webLogOns, 0);
  assert.equal(h.steam().listenerCount('webSession'), 0);
  const inventory = await h.request('/inventory', {expected_steam_id: h.account});
  assert.equal(inventory.code, 200);
  assert.equal(inventory.body.items.length, 10);
});

test('a blocked Steam playing session is not ready and cannot withdraw or craft', async () => {
  const h = harness({playingBlocked: true});
  await h.request('/login', {account_name: 'test', password: 'test'});
  const status = await h.request('/status');
  assert.equal(status.body.ready, false);
  assert.equal(status.body.phase, 'playing_blocked');
  for (const route of ['/verify', '/execute']) {
    const result = await h.request(route, {items: h.items, recipe: 2, expected_steam_id: h.account});
    assert.equal(result.code, 400);
    assert.match(result.body.error, /游戏会话被其他登录占用/);
  }
  assert.equal(h.state.withdrawals.length, 0);
  assert.equal(h.state.crafts.length, 0);
  h.steam().playingState = {blocked: false, appid: 730};
  assert.equal((await h.request('/status')).body.ready, true);
});

test('diagnosis route reads ordinary and stored protected items without moving them', async () => {
  const h = harness();
  await h.request('/login', {account_name: 'test', password: 'test'});
  // The same objects are used for fresh GC inventory and component callbacks.
  const before = await h.request('/inventory', {expected_steam_id: h.account});
  assert.equal(before.body.items.length, 10);
  h.game().inventory.find(item => item.id === '1000').attribute = [{def_index: 312}];
  h.game().inventory.find(item => item.id === '1005').attribute = [{def_index: 312}];
  const snapshot = await h.request('/inventory-diagnosis', {expected_steam_id: h.account});
  assert.equal(snapshot.code, 200);
  assert.equal(snapshot.body.items.length, 10);
  assert.equal(snapshot.body.items.filter(item => item.trade_protected).length, 2);
  assert.equal(snapshot.body.stored_item_count, 2);
  assert.equal(h.state.withdrawals.length, 0);
  assert.equal(h.state.deposits.length, 0);
  assert.equal(h.state.crafts.length, 0);
  const filtered = await h.request('/inventory', {expected_steam_id: h.account});
  assert.equal(filtered.body.items.length, 8);
  const wrong = await h.request('/inventory-diagnosis', {expected_steam_id: '76561198000000002'});
  assert.equal(wrong.code, 400);
  assert.match(wrong.body.error, /账号/);
});

test('craft diagnostics distinguish timeout, server rejection and local send error without retrying', async () => {
  for (const craftFailure of ['timeout', 'reject', 'throw', '']) {
    const h = harness({craftFailure});
    await h.request('/login', {account_name: 'test', password: 'test'});
    const before = Object.fromEntries(['debug', 'disconnectedFromGC', 'itemRemoved', 'itemAcquired', 'craftingComplete']
      .map(event => [event, h.game().listenerCount(event)]));
    const steamBefore = Object.fromEntries(['debug', 'debug-traffic-outgoing', 'debug-traffic-incoming', 'playingState']
      .map(event => [event, h.steam().listenerCount(event)]));
    const result = await h.request('/execute', {items: h.items, recipe: 2, expected_steam_id: h.account});
    assert.equal(result.code, craftFailure ? 400 : 200);
    assert.equal(h.state.crafts.length, 1);
    const entries = h.state.diagnostics;
    assert.equal(new Set(entries.map(entry => entry.attempt_id)).size, 1);
    const prepared = entries.find(entry => entry.event === 'craft_prepared');
    assert.deepEqual(prepared.withdrawn_item_ids, ['1000', '1001']);
    assert.ok(prepared.materials.every(item => item.location === 'ordinary'));
    if (craftFailure === 'timeout') {
      const timeout = entries.find(entry => entry.event === 'craft_timeout');
      assert.equal(timeout.gc_connected, false);
      assert.equal(timeout.materials_from_local_cache.length, 10);
      assert.ok(entries.some(entry => entry.event === 'craft_gc_disconnected'));
      assert.ok(entries.some(entry => entry.event === 'craft_gc_message' && entry.detail === 'Sending GC message Craft'));
      assert.ok(entries.some(entry => entry.event === 'craft_steam_message' && entry.detail === 'Sending 730 GC message 1002'));
      assert.ok(entries.some(entry => entry.event === 'craft_steam_packet_outgoing' && entry.bytes === 102));
      assert.match(result.body.error, /结果未知.*已确认从组件取出 2 件/);
    } else if (craftFailure === 'throw') {
      assert.equal(entries.find(entry => entry.event === 'craft_send_error').message, 'send failed');
    } else {
      assert.equal(entries.find(entry => entry.event === 'craft_response').recipe, craftFailure ? -1 : 2);
    }
    for (const [event, count] of Object.entries(before)) assert.equal(h.game().listenerCount(event), count);
    for (const [event, count] of Object.entries(steamBefore)) assert.equal(h.steam().listenerCount(event), count);
  }
});

test('HTTP inventory and verify include storage without extracting; execute extracts then crafts', async () => {
  const h = harness();
  await h.request('/login', {account_name: 'test', password: 'test'});
  const inventory = await h.request('/inventory', {expected_steam_id: h.account});
  assert.equal(inventory.body.items.length, 10);
  assert.equal(inventory.body.stored_item_count, 2);
  const lookup = await h.request('/lookup', {expected_steam_id: h.account, item_ids: ['1000', '1002', '5555']});
  assert.deepEqual(lookup.body.items.map(item => item.location), ['storage', 'ordinary', 'not_found']);
  assert.equal(lookup.body.ordinary_inventory_count, 9);
  const verified = await h.request('/verify', {items: h.items, recipe: 2, expected_steam_id: h.account});
  assert.equal(verified.code, 200);
  assert.equal(verified.body.stored_items.length, 2);
  assert.equal(verified.body.stored_items[0].casket_name, '材料箱');
  assert.equal(h.state.withdrawals.length, 0);
  const executed = await h.request('/execute', {items: h.items, recipe: 2, expected_steam_id: h.account});
  assert.equal(executed.code, 200);
  assert.deepEqual(h.state.withdrawals, ['1000', '1001']);
  assert.equal(h.state.crafts.length, 1);
  assert.deepEqual(executed.body.gained_item_ids, ['5000']);
});

test('verification uses component contents even when GC callback does not mutate game inventory', async () => {
  const h = harness({populateContents: false});
  await h.request('/login', {account_name: 'test', password: 'test'});
  const verified = await h.request('/verify', {items: h.items, recipe: 2, expected_steam_id: h.account});
  assert.equal(verified.code, 200);
  assert.equal(verified.body.stored_items.length, 2);
});

test('HTTP full inventory, failed component loading and wrong account never send craft', async () => {
  for (const options of [{full: true}, {failLoad: true}, {}]) {
    const h = harness(options);
    await h.request('/login', {account_name: 'test', password: 'test'});
    const result = await h.request('/execute', {items: h.items, recipe: 2,
      expected_steam_id: options.full || options.failLoad ? h.account : 'other'});
    assert.equal(result.code, 400);
    assert.equal(h.state.crafts.length, 0);
    if (!options.full) assert.equal(h.state.withdrawals.length, 0);
  }
});

test('HTTP inventory operations block concurrent refresh, account switch and logout', async () => {
  const h = harness({pauseLoad: true});
  await h.request('/login', {account_name: 'test', password: 'test'});
  const loading = h.request('/inventory', {expected_steam_id: h.account});
  while (!h.state.release) await new Promise(resolve => setImmediate(resolve));
  for (const [path, payload] of [['/inventory', {expected_steam_id: h.account}],
    ['/login', {account_name: 'other', password: 'test'}], ['/logout', {}],
    ['/execute', {items: h.items, recipe: 2, expected_steam_id: h.account}]]) {
    assert.equal((await h.request(path, payload)).code, 400);
  }
  h.state.release();
  assert.equal((await loading).code, 200);
  assert.equal((await h.request('/logout', {})).code, 200);
});

test('HTTP organize preview is read-only; execution checks the account and unchanged unit name', async () => {
  const h = harness({unitName: '2018核子危机-消费级'});
  await h.request('/login', {account_name: 'test', password: 'test'});
  const preview = await h.request('/organize-preview', {expected_steam_id: h.account});
  assert.equal(preview.code, 200);
  assert.equal(preview.body.storage_units[0].name, '2018核子危机-消费级');
  assert.equal(preview.body.ordinary_items.length, 8);
  assert.equal(h.state.deposits.length, 0);
  const payload = {expected_steam_id: h.account, casket_id: '900', casket_name: '2018核子危机-消费级', skin_keys: [[7, 44]]};
  for (const change of [{expected_steam_id: 'other'}, {expected_steam_id: '76561198000000002'}, {casket_name: 'changed'}]) {
    assert.equal((await h.request('/organize', {...payload, ...change})).code, 400);
    assert.equal(h.state.deposits.length, 0);
  }
  const result = await h.request('/organize', payload);
  assert.equal(result.code, 200);
  assert.equal(result.body.moved_item_ids.length, 8);
  assert.equal(h.state.crafts.length, 0);
  assert.equal(h.state.withdrawals.length, 0);
  const refreshed = await h.request('/organize-preview', {expected_steam_id: h.account});
  assert.equal(refreshed.body.ordinary_items.length, 0);
  assert.equal(refreshed.body.storage_units[0].count, 10);
});
