'use strict';

function isTradeProtected(item) {
  return Array.isArray(item.attribute) && item.attribute.some(attribute => Number(attribute.def_index) === 312);
}

function casketIdOf(item) {
  const id = String(item?.casket_id || '');
  return /^0*$/.test(id) ? '' : id;
}

function verifyItems(items, recipe, inventory, {allowStored = false} = {}) {
  if (!Array.isArray(items) || items.length !== 10) throw new Error('必须恰好提供 10 件饰品');
  if (!Number.isInteger(recipe) || !([...Array(5).keys(), 10, 11, 12, 13, 14].includes(recipe))) {
    throw new Error('不支持该汰换配方');
  }
  if (!Array.isArray(inventory)) throw new Error('实时 CS2 库存不可用');
  const live = new Map(inventory.map(item => [String(item.id), item]));
  const reserved = new Set(items.map(item => String(item.asset_id || '')).filter(Boolean));
  const used = new Set();
  const ids = [];
  for (let index = 0; index < items.length; index++) {
    const wanted = items[index];
    const explicitId = String(wanted.asset_id || '');
    if (explicitId && !/^\d+$/.test(explicitId)) throw new Error(`第 ${index + 1} 件物品 ID 格式不正确`);
    if (explicitId && used.has(explicitId)) throw new Error('物品 ID 重复');
    const expectedWear = Number(wanted.wear);
    if (!Number.isFinite(expectedWear) || expectedWear < 0 || expectedWear > 1) {
      throw new Error(`第 ${index + 1} 件磨损不正确`);
    }
    if (!explicitId && (!Number.isInteger(wanted.def_index) || !Number.isInteger(wanted.paint_index))) {
      throw new Error(`第 ${index + 1} 件缺少自动匹配所需的武器或涂装编号`);
    }
    const candidates = explicitId ? [live.get(explicitId)] : inventory;
    let matched = null;
    for (const actual of candidates) {
      if (!actual || used.has(String(actual.id))) continue;
      // Stored items must have an explicit ID and the component selected at calculation time.
      if (casketIdOf(actual) && (!allowStored || !explicitId ||
          casketIdOf(actual) !== String(wanted.casket_id || ''))) continue;
      if (!explicitId && reserved.has(String(actual.id))) continue;
      if (wanted.def_index != null && Number(actual.def_index) !== wanted.def_index) continue;
      if (wanted.paint_index != null && Number(actual.paint_index) !== wanted.paint_index) continue;
      if (!Number.isFinite(Number(actual.paint_wear)) ||
          Math.abs(Number(actual.paint_wear) - expectedWear) > 1e-7) continue;
      const stattrak = actual.kill_eater_value !== undefined;
      if (stattrak !== (recipe >= 10)) continue;
      if (wanted.variant === '纪念品' && Number(actual.quality) !== 12) continue;
      if (wanted.variant === '普通' && Number(actual.quality) === 12) continue;
      matched = actual;
      break;
    }
    if (!matched) {
      if (explicitId && !live.has(explicitId)) throw new Error(`物品 ${explicitId} 不在当前 CS2 库存中`);
      throw new Error(`第 ${index + 1} 件在当前账号库存中找不到名称、磨损及类型均匹配的饰品`);
    }
    if (isTradeProtected(matched)) {
      throw new Error(`第 ${index + 1} 件物品 ${matched.id} 仍在 Steam 交易保护期，不能用于汰换`);
    }
    const id = String(matched.id);
    used.add(id);
    ids.push(id);
  }
  return ids;
}

module.exports = {verifyItems, isTradeProtected, casketIdOf};
