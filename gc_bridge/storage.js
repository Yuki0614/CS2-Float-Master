'use strict';

const {verifyItems, isTradeProtected, casketIdOf} = require('./contract');

function storageUnits(game) {
  return game.inventory.filter(item => !casketIdOf(item) &&
    (Number(item.def_index) === 1201 || item.casket_contained_item_count != null));
}

async function loadStorageContents(game, assertActive, {budgetMs = 90000} = {}) {
  const deadline = Date.now() + budgetMs;
  const units = storageUnits(game);
  const all = new Map(game.inventory.filter(item => !casketIdOf(item)).map(item => [String(item.id), item]));
  for (const unit of units) {
    assertActive();
    const label = unit.custom_name || String(unit.id);
    if (Date.now() >= deadline) throw new Error('读取库存组件总耗时过长，请稍后重新计算');
    const contents = await new Promise((resolve, reject) => {
      game.getCasketContents(String(unit.id), (error, items) => {
        if (error) reject(new Error(`读取库存组件“${label}”失败：${error.message}`));
        else resolve(items);
      });
    });
    assertActive();
    if (!Array.isArray(contents) || contents.length !== Number(unit.casket_contained_item_count || 0) ||
        contents.some(item => String(item.casket_id) !== String(unit.id)) ||
        new Set(contents.map(item => String(item.id))).size !== contents.length) {
      throw new Error(`库存组件“${label}”内容不完整，请重新计算`);
    }
    for (const item of contents) all.set(String(item.id), item);
  }
  return {inventory: [...all.values()], units};
}

function inventorySnapshot(inventory, units, {includeProtected = false} = {}) {
  const names = new Map(units.map(unit => [String(unit.id), unit.custom_name || `库存组件 ${unit.id}`]));
  const painted = inventory.filter(item => item.paint_wear != null && item.def_index != null && item.paint_index != null);
  const eligible = includeProtected ? painted : painted.filter(item => !isTradeProtected(item));
  return {
    storage_unit_count: units.length,
    stored_item_count: eligible.filter(item => casketIdOf(item)).length,
    excluded_trade_protected: painted.length - eligible.length,
    items: eligible.map(item => ({
      id: String(item.id), def_index: Number(item.def_index), paint_index: Number(item.paint_index),
      wear: Number(item.paint_wear), quality: Number(item.quality), stattrak: item.kill_eater_value !== undefined,
      paint_seed: item.paint_seed ?? null, original_id: String(item.original_id ?? ''),
      trade_protected: isTradeProtected(item),
      tradable_after: item.tradable_after instanceof Date ? item.tradable_after.getTime() / 1000 : item.tradable_after ?? null,
      casket_id: casketIdOf(item),
      casket_name: casketIdOf(item) ? names.get(casketIdOf(item)) || `库存组件 ${item.casket_id}` : '',
    })),
  };
}

function withdrawItem(game, casketId, itemId, assertActive,
  {timeoutMs = 30000, notifications = {}, reconcile, trace = () => {}} = {}) {
  return new Promise((resolve, reject) => {
    let finished = false;
    let removedNotification = false;
    const ordinaryItem = () => [...game.inventory].reverse().find(value => String(value.id) === itemId && !casketIdOf(value));
    const diagnostic = event => {
      const actual = [...game.inventory].reverse().find(value => String(value.id) === itemId);
      trace({event, item_id: itemId, casket_id: casketId,
        observed_casket_id: actual ? casketIdOf(actual) : null,
        ordinary_inventory_count: new Set(game.inventory.filter(value => !casketIdOf(value)).map(value => String(value.id))).size,
        received_removed_notification: removedNotification});
    };
    const cleanup = () => {
      clearTimeout(timer);
      clearInterval(poll);
      game.off('itemAcquired', acquired);
      game.off('itemChanged', changed);
      game.off('itemCustomizationNotification', customized);
      game.off('disconnectedFromGC', disconnected);
    };
    const fail = error => { if (finished) return; finished = true; diagnostic('failed'); cleanup(); reject(error); };
    const succeed = actual => { if (finished) return; finished = true; diagnostic('confirmed'); cleanup(); resolve(actual); };
    const check = item => {
      if (!item || String(item.id) !== itemId) return;
      try { assertActive(); } catch (error) { fail(error); return; }
      // Notifications alone don't prove withdrawal: require the actual live ordinary-inventory entry.
      const actual = ordinaryItem();
      if (actual) succeed(actual);
    };
    const acquired = item => check(item);
    const changed = (_oldItem, item) => check(item);
    const customized = (ids, type) => {
      if (!ids.map(String).some(id => id === casketId || id === itemId)) return;
      if (type === notifications.CasketInvFull) fail(new Error('普通库存已满，无法从库存组件取出饰品'));
      else if (type === notifications.CasketRemoved) {
        removedNotification = true;
        diagnostic('removed_notification');
        check({id: itemId});
      }
    };
    const disconnected = () => fail(new Error('取出饰品时 GC 连接中断，取出结果未确认'));
    const poll = setInterval(() => check({id: itemId}), 250);
    const timer = setTimeout(async () => {
      if (finished) return;
      diagnostic('timeout');
      // Refresh once; never resend an extraction whose result is unknown.
      cleanup();
      try {
        assertActive();
        const cached = ordinaryItem();
        if (cached) { succeed(cached); return; }
        if (reconcile && await reconcile()) {
          assertActive();
          const actual = ordinaryItem();
          if (actual) { succeed(actual); return; }
          const stored = [...game.inventory].reverse().find(value => String(value.id) === itemId);
          if (stored && casketIdOf(stored)) {
            fail(new Error(`GC 刷新确认饰品 ${itemId} 仍在库存组件内，取出未成功；请检查普通库存空间或在游戏内尝试取出`));
            return;
          }
        }
        fail(new Error(`取出饰品 ${itemId} 超时，取出结果未确认；请检查普通库存和库存组件`));
      } catch (error) { fail(new Error(`取出饰品 ${itemId} 后刷新核验失败：${error.message}；取出结果未确认`)); }
    }, timeoutMs);
    game.on('itemAcquired', acquired);
    game.on('itemChanged', changed);
    game.on('itemCustomizationNotification', customized);
    game.on('disconnectedFromGC', disconnected);
    try {
      assertActive();
      diagnostic('requested');
      game.removeFromCasket(casketId, itemId);
      check({id: itemId});
    } catch (error) { fail(error); }
  });
}

async function prepareCraftInventory(game, items, recipe, assertActive, options = {}) {
  assertActive();
  const ids = verifyItems(items, recipe, game.inventory, {allowStored: true});
  const withdrawn = [];
  const deadline = Date.now() + (options.budgetMs ?? 90000);
  try {
    for (const id of ids) {
      assertActive();
      const actual = [...game.inventory].reverse().find(item => String(item.id) === id);
      if (casketIdOf(actual)) {
        const remaining = deadline - Date.now();
        if (remaining <= 0) throw new Error('取出组件饰品总耗时过长，请检查库存后重新计算');
        await withdrawItem(game, casketIdOf(actual), id, assertActive, {
          ...options, timeoutMs: Math.min(options.timeoutMs ?? 30000, remaining),
        });
        withdrawn.push(id);
        assertActive();
        // An item can change while GC requests are in flight. Stop before extracting any more.
        verifyItems(items, recipe, game.inventory, {allowStored: true});
      }
    }
    assertActive();
    return {ids: verifyItems(items, recipe, game.inventory), withdrawn_item_ids: withdrawn};
  } catch (error) {
    throw new Error(`${error.message}；未发送汰换请求${withdrawn.length ? `；已确认取出 ${withdrawn.length} 件饰品，留在普通库存中` : ''}`);
  }
}

module.exports = {loadStorageContents, inventorySnapshot, prepareCraftInventory};
