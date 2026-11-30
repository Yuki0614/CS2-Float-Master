import {$, $$, api, busy, debounce, empty, message, safe, skinImage} from "./common.js";

const labels = {skins: "皮肤", collections: "收藏品", cases: "武器箱"};

function skinDetails(skin) {
  return `<div class="catalog-profile"><div class="catalog-image">${skinImage(skin.image)}</div><div><h2>${safe(skin.name)}</h2>
    <p class="muted">${safe([skin.weapon, skin.rarity.name].filter(Boolean).join(" · "))}</p>
    <dl class="target-range"><div><dt>最低磨损</dt><dd class="number">${safe(skin.min)}</dd></div><div><dt>最高磨损</dt><dd class="number">${safe(skin.max)}</dd></div></dl>
    </div></div>`;
}

export function initDatabase() {
  const list = $("#catalog-list");
  const detail = $("#catalog-detail");
  const query = $("#catalog-query");
  let kind = "collections", items = [], selected = "", revision = 0, detailRevision = 0;

  function showMeta(meta) {
    $("#database-meta").textContent = `${meta.skin_count.toLocaleString("zh-CN")} 款皮肤`;
    const date = meta.updated_utc ? new Date(meta.updated_utc) : null;
    $("#database-meta").title = date && !Number.isNaN(date.getTime()) ? `更新于 ${date.toLocaleString("zh-CN", {timeZone: "Asia/Shanghai"})}` :
      `${meta.collection_count} 个收藏品 · ${meta.case_count} 个武器箱`;
  }
  function renderList() {
    list.innerHTML = items.length ? items.map(item => `<button class="catalog-option" type="button" data-entry="${safe(item.id)}" aria-pressed="${item.id === selected}">
      ${skinImage(item.image)}<span><strong>${safe(item.name)}</strong><small>${kind === "skins" ? `${safe(item.rarity.name)} · ${safe(item.min)} – ${safe(item.max)}` : `${item.skin_count} 款皮肤`}</small></span></button>`).join("") :
      empty(`没有匹配的${labels[kind]}`);
  }

  async function show(id, button) {
    const version = ++detailRevision;
    const mode = kind;
    selected = id;
    $$("[data-entry]", list).forEach(row => row.setAttribute("aria-pressed", String(row.dataset.entry === id)));
    if (mode === "skins") {
      const skin = items.find(item => item.id === id);
      if (skin) detail.innerHTML = skinDetails(skin);
      return;
    }
    if (button) busy(button, true);
    detail.innerHTML = empty(`正在读取${labels[mode]}`);
    try {
      const {group, skins} = await api(`/api/catalog/group?kind=${mode}&id=${encodeURIComponent(id)}`);
      if (version !== detailRevision) return;
      const when = group.release_date || group.first_sale_date;
      detail.innerHTML = `<header class="catalog-profile group-profile"><div class="catalog-image">${skinImage(group.image)}</div><div><h2>${safe(group.name)}</h2>
        <p class="muted">${skins.length} 款皮肤${when ? ` · ${safe(when)}` : ""}</p></div></header>
        <div class="table-wrap"><table><thead><tr><th scope="col">皮肤</th><th scope="col">品质</th><th scope="col">磨损范围</th></tr></thead><tbody>
        ${skins.map(skin => `<tr><td><div class="item-cell">${skinImage(skin.image)}<strong>${safe(skin.name)}</strong></div></td><td>${safe(skin.rarity.name)}</td><td class="number">${safe(skin.min)} – ${safe(skin.max)}</td></tr>`).join("")}
        </tbody></table></div>`;
    } catch (error) {
      if (version === detailRevision) detail.innerHTML = empty("无法加载详情", error.message);
    } finally {
      if (button) busy(button, false);
    }
  }
  async function load() {
    const version = ++revision;
    detailRevision++;
    const mode = kind;
    const term = encodeURIComponent(query.value.trim());
    busy(list, true);
    list.innerHTML = empty("正在加载目录");
    detail.innerHTML = empty(`选择${labels[kind]}`, "在目录中选择条目查看详细资料。", "catalog");
    try {
      const path = mode === "skins" ? `/api/skins?limit=100&q=${term}` : `/api/catalog/groups?kind=${mode}&q=${term}`;
      const response = await api(path);
      if (version !== revision) return;
      items = response.items;
      renderList();
      if (items.some(item => item.id === selected)) void show(selected);
      else if (items.length === 1) void show(items[0].id);
    } catch (error) {
      if (version === revision) list.innerHTML = empty("无法加载目录", error.message);
    } finally {
      if (version === revision) busy(list, false);
    }
  }

  $("#catalog-modes").addEventListener("click", event => {
    const button = event.target.closest("[data-kind]");
    if (!button || button.dataset.kind === kind) return;
    kind = button.dataset.kind;
    selected = "";
    $$("#catalog-modes button").forEach(item => item.setAttribute("aria-pressed", String(item === button)));
    query.value = "";
    query.placeholder = `搜索${labels[kind]}`;
    $("#catalog-query-label").textContent = query.placeholder;
    void load();
  });
  query.addEventListener("input", debounce(() => void load()));
  list.addEventListener("click", event => {
    const button = event.target.closest("[data-entry]");
    if (button) void show(button.dataset.entry, button);
  });

  $("#database-update").addEventListener("click", async event => {
    const button = event.currentTarget;
    const status = $("#database-message");
    busy(button, true);
    message(status, "正在下载并更新皮肤目录…");
    try {
      showMeta(await api("/api/database/update", {}));
      await load();
      message(status, "数据库已更新。", "success");
    } catch (error) {
      message(status, error.message, "error");
    } finally {
      busy(button, false);
    }
  });

  let initialized = false;
  return async () => {
    if (initialized) return;
    initialized = true;
    try {
      const meta = await api("/api/meta");
      showMeta(meta);
    } catch (error) {
      message($("#database-message"), error.message, "error");
      initialized = false;
    }
    await load();
  };
}
