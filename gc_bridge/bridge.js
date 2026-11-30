'use strict';

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const {randomUUID} = require('node:crypto');
const SteamUser = require('steam-user');
const GlobalOffensive = require('globaloffensive');
const {verifyItems, casketIdOf} = require('./contract');
const {loadStorageContents, inventorySnapshot, prepareCraftInventory} = require('./storage');
const {organizingSnapshot, organizeInventory} = require('./organize');
const {steamNetworkOptions, steamErrorMessage} = require('./network');
const {sendCraft} = require('./craft');

const secret = process.env.FLOAT_GC_SECRET;
if (!secret) process.exit(2);

let user = null;
let game = null;
let phase = 'disconnected';
let message = '';
let guardCallback = null;
let steamId = '';
let crafting = false;
let inventoryBusy = false;
let rememberLogin = false;
let latestRefreshToken = '';
let authMode = '';
let activeAccountName = '';

function dispose() {
  guardCallback = null;
  if (user) {
    try { user.logOff(); } catch (_) { /* already offline */ }
  }
  user = null;
  game = null;
  steamId = '';
  phase = 'disconnected';
  message = '';
  latestRefreshToken = '';
  authMode = '';
  activeAccountName = '';
}

function status() {
  const blocked = !!user?.playingState?.blocked;
  return {phase: blocked ? 'playing_blocked' : phase,
    message: blocked ? 'Steam 游戏会话被其他登录占用，请先退出该账号正在运行的游戏，再重新连接 GC' : message,
    steam_id: steamId, account_name: activeAccountName,
    ready: !blocked && phase === 'ready' && !!(user?.steamID && game?.haveGCSession),
    playing_state: user?.playingState || null, auth_mode: authMode};
}

function login(accountName, password, refreshToken = '', remember = false) {
  if (!refreshToken && (!accountName || !password)) throw new Error('请输入 Steam 账号和密码');
  if (crafting || inventoryBusy) throw new Error('库存读取或汰换进行中，无法切换账号');
  const networkOptions = steamNetworkOptions();
  dispose();
  rememberLogin = !!remember;
  authMode = refreshToken ? 'resume' : 'password';
  activeAccountName = String(accountName || '').trim();
  phase = 'connecting';
  message = '正在连接 Steam';
  const nextUser = new SteamUser({autoRelogin: false, dataDirectory: null, ...networkOptions});
  const nextGame = new GlobalOffensive(nextUser);
  user = nextUser;
  game = nextGame;
  nextUser.on('refreshToken', token => {
    if (user === nextUser && rememberLogin) latestRefreshToken = String(token);
  });
  nextUser.on('steamGuard', (_domain, callback, lastCodeWrong) => {
    if (user !== nextUser) return;
    guardCallback = callback;
    phase = 'guard';
    message = lastCodeWrong ? '验证码错误，请重新输入' : '请输入 Steam Guard 验证码';
  });
  nextUser.on('loggedOn', () => {
    if (user !== nextUser) return;
    steamId = String(nextUser.steamID || '');
    phase = 'gc_connecting';
    message = 'Steam 登录成功，正在连接 CS2 GC';
    nextUser.gamesPlayed([730]);
  });
  nextUser.on('error', error => {
    if (user !== nextUser) return;
    phase = 'error';
    message = steamErrorMessage(error);
  });
  nextUser.on('disconnected', () => {
    if (user !== nextUser || phase === 'error') return;
    phase = 'disconnected';
    message = 'Steam 连接已断开';
  });
  nextGame.on('connectedToGC', () => {
    if (game !== nextGame) return;
    phase = 'ready';
    message = 'GC 已连接';
  });
  nextGame.on('disconnectedFromGC', () => {
    if (game !== nextGame) return;
    phase = 'gc_connecting';
    message = 'GC 连接中断，正在重连';
  });
  nextGame.on('error', error => {
    if (game !== nextGame) return;
    phase = 'error';
    message = error.message || 'GC 连接失败';
  });
  nextUser.logOn(refreshToken ? {refreshToken} : {accountName, password});
  return status();
}

function provideGuard(code) {
  if (!guardCallback) throw new Error('当前没有待输入的 Steam Guard 验证码');
  if (!code) throw new Error('验证码不能为空');
  const callback = guardCallback;
  guardCallback = null;
  phase = 'connecting';
  message = '正在验证 Steam Guard';
  callback(code);
  return status();
}

function inventoryMap() {
  if (!game || !game.haveGCSession || !Array.isArray(game.inventory)) {
    throw new Error('CS2 GC 尚未连接');
  }
  return new Map(game.inventory.map(item => [String(item.id), item]));
}

function assertSession(activeGame, expectedSteamId) {
  if (game !== activeGame || !user || !activeGame.haveGCSession) throw new Error('GC 连接已变更或断开，请重新计算');
  if (expectedSteamId && steamId !== expectedSteamId) throw new Error('当前 Steam 账号与所选仓库不一致');
  if (user.playingState?.blocked) throw new Error(status().message);
}

async function inventoryOperation(action, isCraft = false) {
  if (inventoryBusy || crafting) throw new Error('已有库存读取或汰换正在进行，请等待完成');
  inventoryBusy = true;
  crafting = isCraft;
  try { return await action(); }
  finally { inventoryBusy = false; crafting = false; }
}

async function freshInventory(expectedSteamId, forOrganizing = false, includeProtected = false) {
  if (!game || !game.haveGCSession || !user) throw new Error('CS2 GC 尚未连接');
  if (expectedSteamId && steamId !== expectedSteamId) throw new Error('当前 Steam 账号与所选仓库不一致');
  assertSession(game, expectedSteamId);
  const activeGame = game;
  const activeUser = user;
  const expected = expectedSteamId || steamId;
  // A new GC welcome contains a fresh subscribed inventory cache.
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => { cleanup(); reject(new Error('刷新 GC 库存超时，请稍后重试')); }, 25000);
    const connected = () => { cleanup(); resolve(); };
    const restart = setTimeout(() => { if (game === activeGame && user === activeUser) activeUser.gamesPlayed([730]); }, 500);
    const cleanup = () => { clearTimeout(timer); clearTimeout(restart); activeGame.removeListener('connectedToGC', connected); };
    activeGame.on('connectedToGC', connected);
    activeUser.gamesPlayed([]);
  });
  const assertActive = () => assertSession(activeGame, expected);
  assertActive();
  const {inventory, units} = await loadStorageContents(activeGame, assertActive);
  // `loadStorageContents` can receive component contents through the callback
  // without GlobalOffensive adding those items to `game.inventory`.  Keep the
  // live object in sync so the verification immediately following a refresh
  // checks the same ordinary + component inventory shown to the user.
  activeGame.inventory = inventory;
  return {steam_id: steamId, account_name: activeAccountName,
    ...(forOrganizing ? organizingSnapshot(inventory, units) : inventorySnapshot(inventory, units, {includeProtected}))};
}

function verify(items, recipe, allowStored = false) {
  return verifyItems(items, recipe, [...inventoryMap().values()], {allowStored});
}

async function gainedDetails(activeGame, ids) {
  const wanted = new Set(ids);
  const found = new Map();
  const collect = item => {
    if (item && wanted.has(String(item.id))) found.set(String(item.id), item);
  };
  for (const item of activeGame.inventory || []) collect(item);
  if (found.size < wanted.size) {
    await new Promise(resolve => {
      const finish = () => {
        clearTimeout(timer);
        activeGame.removeListener('itemAcquired', acquired);
        activeGame.removeListener('itemChanged', changed);
        resolve();
      };
      const acquired = item => { collect(item); if (found.size === wanted.size) finish(); };
      const changed = (_oldItem, item) => { collect(item); if (found.size === wanted.size) finish(); };
      const timer = setTimeout(finish, 10000);
      activeGame.on('itemAcquired', acquired);
      activeGame.on('itemChanged', changed);
      for (const item of activeGame.inventory || []) collect(item);
      if (found.size === wanted.size) finish();
    });
  }
  return ids.map(id => {
    const item = found.get(id);
    return item ? {id, def_index: Number(item.def_index), paint_index: Number(item.paint_index),
      wear: item.paint_wear == null ? null : Number(item.paint_wear),
      quality: Number(item.quality), stattrak: item.kill_eater_value !== undefined} : {id};
  });
}

async function execute(items, recipe, expectedSteamId = '') {
  if (expectedSteamId && steamId !== expectedSteamId) throw new Error('当前 Steam 账号与确认时不一致，请重新核对');
  const activeGame = game;
  const assertActive = () => assertSession(activeGame, expectedSteamId);
  const activeUser = user;
  let reconciled = false;
  const attemptId = randomUUID();
  const trace = entry => {
    try {
      const directory = path.join(__dirname, '..', 'data', 'private');
      const filename = path.join(directory, 'gc_storage_diagnostics.jsonl');
      fs.mkdirSync(directory, {recursive: true});
      if (fs.existsSync(filename) && fs.statSync(filename).size > 1024 * 1024) fs.writeFileSync(filename, '');
      fs.appendFileSync(filename, JSON.stringify({time: new Date().toISOString(), attempt_id: attemptId, ...entry}) + '\n');
    } catch (_) { /* diagnostics must not interrupt crafting */ }
  };
  trace({event: 'craft_prepare_started', recipe, item_ids: items.map(item => String(item.asset_id || ''))});
  const {ids, withdrawn_item_ids} = await prepareCraftInventory(activeGame, items, recipe, assertActive, {
    notifications: GlobalOffensive.ItemCustomizationNotification,
    trace,
    reconcile: async () => {
      if (reconciled) return false;
      reconciled = true;
      await freshInventory(expectedSteamId);
      return true;
    },
  });
  const materialState = () => ids.map(id => {
    const item = (activeGame.inventory || []).find(value => String(value.id) === id);
    return {id, location: !item ? 'not_in_local_cache' : casketIdOf(item) ? 'storage' : 'ordinary',
      ...(item ? {def_index: item.def_index, paint_index: item.paint_index, quality: item.quality,
        stattrak: item.kill_eater_value !== undefined,
        attribute_ids: (Array.isArray(item.attribute) ? item.attribute : []).map(attribute => Number(attribute.def_index))} : {})};
  });
  trace({event: 'craft_prepared', recipe, withdrawn_item_ids, materials: materialState()});
  const result = await new Promise((resolve, reject) => {
    const steamListeners = [
      ['debug', detail => {
        if (/^(Sending|Received) 730 GC message \d+$/.test(detail) ||
            /^Dropping outgoing message 5452 /.test(detail)) {
          trace({event: 'craft_steam_message', detail});
        }
      }],
      ['debug-traffic-outgoing', (buffer, emsg) => {
        if (emsg === 5452) trace({event: 'craft_steam_packet_outgoing', bytes: buffer.length});
      }],
      ['debug-traffic-incoming', (buffer, emsg) => {
        if (emsg === 5453) trace({event: 'craft_steam_packet_incoming', bytes: buffer.length});
      }],
      ['playingState', (blocked, appid) => trace({event: 'craft_playing_state', blocked, appid})],
    ];
    const listeners = [
      ['debug', detail => {
        if (/^(Sending GC message|Got (handled|unhandled) GC message) /.test(detail)) {
          trace({event: 'craft_gc_message', detail});
        }
      }],
      ['disconnectedFromGC', reason => trace({event: 'craft_gc_disconnected', reason})],
      ['itemRemoved', item => trace({event: 'craft_item_removed', item_id: String(item.id)})],
      ['itemAcquired', item => trace({event: 'craft_item_acquired', item_id: String(item.id)})],
    ];
    const cleanup = () => {
      clearTimeout(timer);
      activeGame.removeListener('craftingComplete', completed);
      for (const [event, listener] of listeners) activeGame.removeListener(event, listener);
      for (const [event, listener] of steamListeners) activeUser.removeListener(event, listener);
    };
    const timer = setTimeout(() => {
      trace({event: 'craft_timeout', recipe, gc_connected: !!activeGame.haveGCSession,
        phase, playing_state: activeUser.playingState || null,
        withdrawn_item_ids, materials_from_local_cache: materialState()});
      cleanup();
      reject(new Error(`GC 响应超时；结果未知，请先检查游戏库存，切勿重复执行${withdrawn_item_ids.length ? `；本次已确认从组件取出 ${withdrawn_item_ids.length} 件饰品` : ''}`));
    }, 60000);
    const completed = (resultRecipe, gained) => {
      trace({event: 'craft_response', recipe: resultRecipe, gained_item_ids: Array.isArray(gained) ? gained.map(String) : null});
      cleanup();
      if (resultRecipe === -1) reject(new Error('GC 拒绝了汰换请求；物品可能有 GC 未公开的限制。请先在游戏中检查这十件物品，重新计算后再尝试'));
      else if (resultRecipe !== recipe || !Array.isArray(gained) || gained.length < 1) {
        reject(new Error('GC 返回的配方或产物异常；结果未知，请先检查游戏库存，切勿重复执行'));
      } else resolve({recipe: resultRecipe, gained_item_ids: gained.map(String)});
    };
    for (const [event, listener] of listeners) activeGame.on(event, listener);
    for (const [event, listener] of steamListeners) activeUser.on(event, listener);
    activeGame.on('craftingComplete', completed);
    try {
      assertActive();
      trace({event: 'craft_submitting', recipe, item_ids: ids, gc_connected: !!activeGame.haveGCSession,
        playing_state: activeUser.playingState || null});
      sendCraft(activeUser, ids, recipe);
    }
    catch (error) {
      trace({event: 'craft_send_error', message: error.message});
      cleanup();
      reject(error);
    }
  });
  return {...result, withdrawn_item_ids, gained_items: await gainedDetails(activeGame, result.gained_item_ids)};
}

function send(response, code, data) {
  const body = Buffer.from(JSON.stringify(data));
  response.writeHead(code, {'Content-Type': 'application/json; charset=utf-8', 'Content-Length': body.length, 'Cache-Control': 'no-store'});
  response.end(body);
}

const server = http.createServer((request, response) => {
  if (request.headers['x-float-gc-secret'] !== secret) return send(response, 403, {error: 'Forbidden'});
  let body = '';
  request.on('data', chunk => {
    body += chunk;
    if (body.length > 65536) request.destroy();
  });
  request.on('end', async () => {
    try {
      const payload = body ? JSON.parse(body) : {};
      let result;
      if (request.method === 'GET' && request.url === '/status') result = status();
      else if (request.method === 'POST' && request.url === '/login') result = login(String(payload.account_name || '').trim(), String(payload.password || ''), '', !!payload.remember);
      else if (request.method === 'POST' && request.url === '/resume') result = login(String(payload.account_name || ''), '', String(payload.refresh_token || ''), true);
      else if (request.method === 'GET' && request.url === '/session-token') result = {refresh_token: latestRefreshToken};
      else if (request.method === 'POST' && request.url === '/inventory') result = await inventoryOperation(() => freshInventory(String(payload.expected_steam_id || '')));
      else if (request.method === 'POST' && request.url === '/inventory-diagnosis') result = await inventoryOperation(() => freshInventory(String(payload.expected_steam_id || ''), false, true));
      else if (request.method === 'POST' && ['/organize-preview', '/organize'].includes(request.url)) {
        const expected = String(payload.expected_steam_id || '');
        if (!/^\d+$/.test(expected)) throw new Error('请选择已连接的 Steam 仓库账号');
        result = await inventoryOperation(async () => {
          const snapshot = await freshInventory(expected, true);
          if (request.url === '/organize-preview') return snapshot;
          const activeGame = game;
          return organizeInventory(activeGame, payload, () => assertSession(activeGame, expected), {
            notifications: GlobalOffensive.ItemCustomizationNotification,
            reconcile: () => freshInventory(expected, true),
          });
        });
      }
      else if (request.method === 'POST' && request.url === '/lookup') {
        const ids = payload.item_ids;
        if (!Array.isArray(ids) || ids.length < 1 || ids.length > 10 || ids.some(id => !/^\d+$/.test(String(id)))) {
          throw new Error('请提供 1 至 10 个有效的饰品 ID');
        }
        result = await inventoryOperation(async () => {
          await freshInventory(String(payload.expected_steam_id || ''));
          const live = inventoryMap();
          return {...status(),
            ordinary_inventory_count: [...live.values()].filter(item => !casketIdOf(item)).length,
            storage_unit_count: [...live.values()].filter(item => Number(item.def_index) === 1201).length,
            stored_inventory_count: [...live.values()].filter(item => casketIdOf(item)).length,
            items: ids.map(id => {
              const item = live.get(String(id));
              if (!item) return {id: String(id), location: 'not_found'};
              const casketId = casketIdOf(item);
              return {id: String(id), location: casketId ? 'storage' : 'ordinary', casket_id: casketId,
                casket_name: casketId ? live.get(casketId)?.custom_name || `库存组件 ${casketId}` : '',
                def_index: item.def_index, paint_index: item.paint_index, wear: item.paint_wear,
                flags: item.flags ?? null, origin: item.origin ?? null, tradable_after: item.tradable_after ?? null,
                attribute_ids: (Array.isArray(item.attribute) ? item.attribute : []).map(attribute => Number(attribute.def_index)),
                quality: item.quality, trade_protected: Array.isArray(item.attribute) && item.attribute.some(a => Number(a.def_index) === 312)};
            })};
        });
      }
      else if (request.method === 'POST' && request.url === '/guard') result = provideGuard(String(payload.code || '').trim());
      else if (request.method === 'POST' && request.url === '/logout') {
        if (crafting || inventoryBusy) throw new Error('库存读取或汰换进行中，暂不能断开连接');
        dispose(); result = status();
      }
      else if (request.method === 'POST' && request.url === '/verify') {
        result = await inventoryOperation(async () => {
          await freshInventory(String(payload.expected_steam_id || ''));
          const matchedItemIds = verify(payload.items, payload.recipe, true);
          const live = inventoryMap();
          const storedItems = matchedItemIds.map(id => live.get(id)).filter(item => casketIdOf(item));
          return {verified: true, matched_item_ids: matchedItemIds,
            stored_items: storedItems.map(item => ({id: String(item.id), casket_id: String(item.casket_id),
              casket_name: live.get(String(item.casket_id))?.custom_name || `库存组件 ${item.casket_id}`})), ...status()};
        });
      }
      else if (request.method === 'POST' && request.url === '/execute') {
        result = await inventoryOperation(async () => {
          const expected = String(payload.expected_steam_id || '') || steamId;
          await freshInventory(expected);
          return execute(payload.items, payload.recipe, expected);
        }, true);
      }
      else return send(response, 404, {error: 'Not found'});
      send(response, 200, result);
    } catch (error) {
      send(response, 400, {error: error.message || String(error)});
    }
  });
});

server.listen(0, '127.0.0.1', () => process.stdout.write(`READY ${server.address().port}\n`));
process.on('SIGTERM', () => { dispose(); server.close(); });
