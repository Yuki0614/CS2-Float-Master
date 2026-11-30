'use strict';

const {casketIdOf, isTradeProtected} = require('./contract');

function organizingSnapshot(inventory, units) {
  return {
    storage_units: units.map(unit => ({id: String(unit.id), name: unit.custom_name || '',
      count: Number(unit.casket_contained_item_count || 0)})),
    ordinary_items: inventory.filter(item => !casketIdOf(item) && item.paint_index != null).map(item => ({
      id: String(item.id), def_index: Number(item.def_index), paint_index: Number(item.paint_index),
      wear: item.paint_wear == null ? null : Number(item.paint_wear),
      trade_protected: isTradeProtected(item), quality: Number(item.quality),
      stattrak: item.kill_eater_value !== undefined,
    })),
  };
}

function depositItem(game, casketId, itemId, assertActive, {notifications, timeoutMs = 15000, reconcile} = {}) {
  return new Promise((resolve, reject) => {
    let finished = false, removed = false, added = false;
    const cleanup = () => {
      clearTimeout(timer);
      game.off('itemRemoved', onRemoved);
      game.off('itemCustomizationNotification', onNotification);
      game.off('disconnectedFromGC', onDisconnected);
    };
    const finish = error => {
      if (finished) return;
      finished = true;
      cleanup();
      error ? reject(error) : resolve();
    };
    const check = () => {
      try { assertActive(); } catch (error) { finish(error); return; }
      if (removed && added && !game.inventory.some(item => String(item.id) === itemId && !casketIdOf(item))) finish();
    };
    const onRemoved = item => { if (String(item.id) === itemId) { removed = true; check(); } };
    const onNotification = (ids, type) => {
      if (!ids.map(String).some(id => id === casketId || id === itemId)) return;
      if (type === notifications.CasketTooFull) finish(new Error('库存组件已满'));
      if (type === notifications.CasketAdded) { added = true; check(); }
    };
    const onDisconnected = () => finish(new Error(`GC 连接中断，饰品 ${itemId} 的存入结果未确认`));
    const timer = setTimeout(async () => {
      cleanup();
      try {
        assertActive();
        // Re-read once, never repeat a request whose result is unknown.
        if (reconcile) await reconcile();
        assertActive();
        const actual = game.inventory.find(item => String(item.id) === itemId);
        if (actual && casketIdOf(actual) === casketId) finish();
        else finish(new Error(`饰品 ${itemId} 存入超时，${actual && !casketIdOf(actual) ? '刷新确认仍在普通库存' : '存入结果未确认，请刷新查看库存'}`));
      } catch (error) { finish(new Error(`饰品 ${itemId} 存入结果未确认：${error.message}`)); }
    }, timeoutMs);
    game.on('itemRemoved', onRemoved);
    game.on('itemCustomizationNotification', onNotification);
    game.on('disconnectedFromGC', onDisconnected);
    try { assertActive(); game.addToCasket(casketId, itemId); }
    catch (error) { finish(error); }
  });
}

async function organizeInventory(game, payload, assertActive, options = {}) {
  assertActive();
  const casketId = String(payload.casket_id || '');
  const unit = game.inventory.find(item => String(item.id) === casketId && !casketIdOf(item) && Number(item.def_index) === 1201);
  const casketName = String(payload.casket_name || '');
  if (!unit || (!payload.batch_mode && !casketName) || String(unit.custom_name || '') !== casketName) {
    throw new Error('库存组件已变更，请刷新组件列表');
  }
  const specs = payload.skin_keys;
  if (!Array.isArray(specs) || !specs.length || specs.length > 2000 || specs.some(key => !Array.isArray(key) || key.length !== 2 || key.some(n => !Number.isInteger(n) || n < 0))) {
    throw new Error('没有可识别的匹配饰品类型，请更新数据库');
  }
  const keys = new Set(specs.map(key => key.join(':')));
  const matches = item => keys.has(`${Number(item.def_index)}:${Number(item.paint_index)}`);
  const ordinary = game.inventory.filter(item => !casketIdOf(item) && matches(item));
  let candidates = [...new Map(ordinary.filter(item => !isTradeProtected(item)).map(item => [String(item.id), item])).values()];
  const available = Math.max(0, 1000 - Number(unit.casket_contained_item_count || 0));
  const matchingCount = candidates.length;
  if (payload.fill_available === true) candidates = candidates.slice(0, available);
  else if (candidates.length > available) throw new Error(`库存组件剩余空间不足：匹配 ${candidates.length} 件，剩余 ${available} 个位置；未发送存入请求`);
  const result = {casket_id: casketId, casket_name: casketName, matching_count: candidates.length,
    capacity_skipped: matchingCount - candidates.length,
    moved_item_ids: [], excluded_trade_protected: ordinary.filter(isTradeProtected).length, error: '', pending_item_id: ''};
  const deadline = Date.now() + (options.budgetMs ?? 300000);
  for (const candidate of candidates) {
    const id = String(candidate.id);
    try {
      assertActive();
      const liveUnit = game.inventory.find(item => String(item.id) === casketId);
      if (!liveUnit || String(liveUnit.custom_name || '') !== casketName) throw new Error('库存组件已变更，整理停止');
      const actual = game.inventory.find(item => String(item.id) === id && !casketIdOf(item));
      if (!actual || !matches(actual) || isTradeProtected(actual)) throw new Error(`饰品 ${id} 状态已变更，请刷新后重新整理`);
      const remaining = deadline - Date.now();
      if (remaining <= 0) throw new Error('本轮整理达到五分钟，请刷新后继续整理剩余饰品');
      result.pending_item_id = id;
      await depositItem(game, casketId, id, assertActive, {...options, timeoutMs: Math.min(options.timeoutMs ?? 15000, remaining)});
      result.moved_item_ids.push(id);
      result.pending_item_id = '';
    } catch (error) { result.error = error.message; break; }
  }
  return result;
}

module.exports = {organizingSnapshot, organizeInventory};
