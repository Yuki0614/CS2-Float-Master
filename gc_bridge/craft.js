'use strict';

const protobuf = require('protobufjs');

// Current CS2 schema: Protobufs/base_gcmessages.proto in
// https://github.com/SteamTracking/GameTracking-CS2
// GCCraft (1002) now carries this protobuf instead of the legacy binary body.
const CraftItemsRequest = protobuf.parse(`
  syntax = "proto2";
  message CMsgCraftItemsRequest {
    optional uint32 recipe_def = 1;
    repeated uint64 craft_items = 2;
  }
`, {keepCase: true}).root.lookupType('CMsgCraftItemsRequest');

function sendCraft(steam, ids, recipe) {
  if (!Array.isArray(ids) || ids.length !== 10 || new Set(ids).size !== 10 ||
      ids.some(id => typeof id !== 'string' || !/^[1-9]\d*$/.test(id) || BigInt(id) > 0xffffffffffffffffn)) {
    throw new Error('合成请求必须包含十个不同的有效饰品 ID');
  }
  if (!Number.isInteger(recipe) || ![0, 1, 2, 3, 4, 10, 11, 12, 13, 14].includes(recipe)) {
    throw new Error('不支持该汰换配方');
  }
  const request = CraftItemsRequest.fromObject({recipe_def: recipe, craft_items: ids});
  steam.sendToGC(730, 1002, {}, CraftItemsRequest.encode(request).finish());
}

module.exports = {sendCraft};
