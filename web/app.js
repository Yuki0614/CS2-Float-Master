const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const esc = (value = "") => String(value).replace(/[&<>'"]/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[char]));
const numberText = value => Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 15});

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {"Content-Type": "application/json", ...(options.headers || {})}
  });
  let payload;
  try { payload = await response.json(); } catch { payload = {error: "服务器返回了无法识别的响应"}; }
  if (!response.ok) throw new Error(payload.error || `请求失败 (${response.status})`);
  return payload;
}

function image(url, alt, className = "") {
  if (!url) return `<span class="image-fallback">F</span>`;
  return `<img class="${className}" src="${esc(url)}" alt="${esc(alt)}" loading="lazy" onerror="this.style.visibility='hidden'">`;
}

async function loadMeta() {
  try {
    const meta = await api("/api/meta");
    const status = $("#db-status");
    if (status) status.textContent = `${numberText(meta.skin_count)} 款皮肤 · 已就绪`;
    const catalogMeta = $("#catalog-meta");
    if (catalogMeta) catalogMeta.textContent = `${meta.collection_count} 个收藏品 · ${meta.case_count} 个武器箱 · ${numberText(meta.skin_count)} 款皮肤`;
    return meta;
  } catch (error) {
    const status = $("#db-status");
    if (status) status.textContent = error.message;
  }
}

function debounce(fn, delay = 180) {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), delay); };
}

function bindSkinSearch(input, menu, onSelect, options = {}) {
  let activeRequest = 0;
  const search = debounce(async () => {
    const request = ++activeRequest;
    const query = input.value.trim();
    try {
      const data = await api(`/api/skins?q=${encodeURIComponent(query)}&limit=${options.limit || 16}`);
      if (request !== activeRequest) return;
      const items = (data.items || []).filter(skin => !options.filter || options.filter(skin));
      menu.innerHTML = "";
      if (!items.length) {
        menu.innerHTML = `<div class="loading">没有匹配的皮肤</div>`;
      } else {
        for (const skin of items) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "suggestion";
          button.style.setProperty("--rarity", skin.rarity.color);
          button.innerHTML = `${image(skin.image, skin.name)}<span><b>${esc(skin.name)}</b><small>${esc(skin.rarity.name)} · ${skin.min}–${skin.max}</small></span><i></i>`;
          button.addEventListener("mousedown", event => {
            event.preventDefault();
            input.value = skin.name;
            input.dataset.skinId = skin.id;
            menu.classList.remove("open");
            onSelect?.(skin);
          });
          menu.append(button);
        }
      }
      menu.classList.add("open");
    } catch (error) {
      menu.innerHTML = `<div class="loading">${esc(error.message)}</div>`;
      menu.classList.add("open");
    }
  });
  input.addEventListener("input", () => { delete input.dataset.skinId; search(); });
  input.addEventListener("focus", search);
  input.addEventListener("blur", () => setTimeout(() => menu.classList.remove("open"), 130));
}

function setBusy(button, busy, idleText) {
  button.disabled = busy;
  const label = $("span", button);
  if (label) label.textContent = busy ? "计算中…" : idleText;
}

function showError(zone, error) {
  zone.classList.remove("hidden", "loading-card");
  zone.classList.add("error-card");
  zone.innerHTML = `<h2>无法完成计算</h2><p>${esc(error.message || error)}</p>`;
  zone.scrollIntoView({behavior: "smooth", block: "nearest"});
}

function outcomeCards(outcomes, limit = Infinity) {
  return (outcomes || []).slice(0, limit).map(item => {
    const skin = item.skin;
    return `<article class="outcome-card" style="--rarity:${esc(skin.rarity.color)}">
      ${image(skin.image, skin.name)}
      <h3>${esc(skin.name)}</h3><span class="rarity-name">${esc(skin.rarity.name)}</span>
      <div class="outcome-stats"><div><small>概率</small><b>${Number(item.percent).toFixed(2)}%</b></div><div><small>结果磨损</small><b>${esc(item.wear_text)}</b></div><div><small>外观</small><b>${esc(item.exterior)}</b></div></div>
    </article>`;
  }).join("");
}

const SPECIAL_STATE_KEY = "float-lab:special-synthesis:v1";

function initSpecial() {
  const form = $("#special-form");
  if (!form) return;
  const inventory = $("#inventory");
  const excludeNames = $("#exclude-names");
  const count = $("#inventory-count");
  const targetInput = $("#target-skin");
  const suggestions = $("#target-suggestions");
  const minInput = $("#output-min");
  const maxInput = $("#output-max");
  const selected = $("#selected-target");
  const result = $("#special-result");
  const targetFloat = $("#target-float");
  const precision = $("#precision");
  let selectedTarget = null;
  let lastResult = null;

  function updateInventoryCount() {
    let lines = inventory.value.split(/\r?\n/).filter(line => line.trim());
    if (lines[0]?.split("\t").map(x => x.trim()).join("|") === "名称|磨损") lines = lines.slice(1);
    count.textContent = `${lines.length} 件`;
  }
  function renderTarget(skin) {
    selectedTarget = skin;
    targetInput.value = skin.name;
    targetInput.dataset.skinId = skin.id;
    minInput.value = skin.min; maxInput.value = skin.max;
    minInput.disabled = true; maxInput.disabled = true;
    selected.innerHTML = `<div class="selected-skin-card">${image(skin.image, skin.name)}<div><b>${esc(skin.name)}</b><span><i style="color:${esc(skin.rarity.color)}">● ${esc(skin.rarity.name)}</i><i>${skin.min}–${skin.max}</i></span></div></div>`;
  }
  function clearTarget(clearText = true, clearRange = true) {
    selectedTarget = null;
    if (clearText) targetInput.value = "";
    delete targetInput.dataset.skinId;
    minInput.disabled = false; maxInput.disabled = false;
    if (clearRange) { minInput.value = ""; maxInput.value = ""; }
    selected.innerHTML = `<div class="skin-placeholder">选择皮肤后自动载入品质与磨损范围</div>`;
  }
  function renderResult(data) {
    result.classList.remove("hidden", "error-card", "loading-card");
    const groupCards = data.groups.map(group => `<section class="special-group">
      <div class="result-header group-header"><div><h2>第 ${group.group_number} 组</h2><p>该组 10 件皮肤已从后续搜索中排除</p></div><span class="success-pill">合同校验通过</span></div>
      <div class="metric-grid"><div class="metric"><small>计算结果</small><b>${numberText(group.result_float)}</b></div><div class="metric"><small>与目标差值</small><b>${Number(group.difference).toExponential(3)}</b></div><div class="metric"><small>可能产物</small><b>${group.possible_outcomes.length} 种</b></div></div>
      <div class="chosen-list">${group.items.map(item => `<div class="chosen-item" title="当前剩余库存编号 #${item.position}${item.original_position && item.original_position !== item.position ? ` · 原始输入 #${item.original_position}` : ""}"><span>#${String(item.position).padStart(3, "0")}</span><b>${esc(item.name)}</b><code>${esc(item.wear)}</code></div>`).join("")}</div>
      <div class="divider"></div><div class="result-header"><div><h3>本合同的全部可能产物</h3><p>目标皮肤之外，混合收藏品仍可能产生以下结果</p></div></div><div class="outcome-grid">${outcomeCards(group.possible_outcomes)}</div>
    </section>`).join("");
    result.innerHTML = `<div class="result-header"><div><h2>已找到 ${data.group_count} 组有效合成组合</h2><p>${data.target_skin ? `目标：${esc(data.target_skin.name)}` : "使用手动目标范围"} · 输入时剔除 ${data.excluded_count || 0} 件 · ${esc(data.stop_reason)}</p></div><span class="success-pill">搜索完成</span></div>
      <div class="metric-grid"><div class="metric"><small>有效组合</small><b>${data.group_count} 组</b></div><div class="metric"><small>已排除皮肤</small><b>${data.group_count * 10} 件</b></div><div class="metric"><small>剩余库存</small><b>${data.remaining_count} 件</b></div><div class="metric"><small>候选检查</small><b>${numberText(data.candidates_checked)}</b></div></div>${groupCards}`;
  }
  function persist() {
    try {
      localStorage.setItem(SPECIAL_STATE_KEY, JSON.stringify({
        inventory: inventory.value,
        excludeNames: excludeNames.value,
        targetName: targetInput.value,
        targetSkin: selectedTarget,
        outputMin: minInput.value,
        outputMax: maxInput.value,
        targetFloat: targetFloat.value,
        precision: precision.value,
        result: lastResult
      }));
    } catch (error) {
      console.warn("无法保存特殊磨损页面状态", error);
    }
  }
  bindSkinSearch(targetInput, suggestions, skin => {
    renderTarget(skin);
    persist();
  }, {filter: skin => skin.rarity.rank > 0 && skin.collection_ids.length});
  $("#clear-target").addEventListener("click", () => { clearTarget(); persist(); });
  targetInput.addEventListener("input", () => {
    if (!targetInput.dataset.skinId) clearTarget(false);
    persist();
  });
  inventory.addEventListener("input", () => {
    updateInventoryCount();
    persist();
  });
  [excludeNames, minInput, maxInput, targetFloat, precision].forEach(input => input.addEventListener("input", persist));
  $("#clear-special").addEventListener("click", () => {
    inventory.value = "";
    excludeNames.value = "";
    clearTarget();
    targetFloat.value = "";
    precision.value = "0.00000001";
    lastResult = null;
    result.className = "result-zone hidden";
    result.innerHTML = "";
    updateInventoryCount();
    try { localStorage.removeItem(SPECIAL_STATE_KEY); } catch (_) { /* 浏览器禁用存储时无需处理 */ }
  });

  try {
    const saved = JSON.parse(localStorage.getItem(SPECIAL_STATE_KEY) || "null");
    if (saved) {
      inventory.value = saved.inventory || "";
      excludeNames.value = saved.excludeNames || "";
      targetFloat.value = saved.targetFloat || "";
      precision.value = saved.precision || "0.00000001";
      if (saved.targetSkin?.id) renderTarget(saved.targetSkin);
      else {
        targetInput.value = saved.targetName || "";
        minInput.value = saved.outputMin || "";
        maxInput.value = saved.outputMax || "";
      }
      // Earlier builds kept original line numbers after removing a group.
      // Keep the user's form data, but do not revive a result with stale numbering.
      lastResult = saved.result?.position_scheme === "remaining_inventory" ? saved.result : null;
      if (lastResult) renderResult(lastResult);
      updateInventoryCount();
    }
  } catch (error) {
    console.warn("无法恢复特殊磨损页面状态", error);
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("button[type=submit]", form);
    lastResult = null;
    result.className = "result-zone loading-card";
    result.innerHTML = `<div class="calculation-loading" role="status" aria-live="polite">
      <span class="loading-spinner" aria-hidden="true"></span>
      <div><h2>正在搜索有效组合</h2><p>正在校验磨损、品质与收藏品关系，请稍候…</p></div>
    </div>`;
    persist();
    result.scrollIntoView({behavior: "smooth", block: "nearest"});
    setBusy(button, true, "开始计算");
    try {
      const payload = {
        inventory: inventory.value,
        exclude_names: excludeNames.value,
        target_skin: targetInput.value.trim() || null,
        output_min: minInput.value,
        output_max: maxInput.value,
        target_float: targetFloat.value,
        precision: precision.value
      };
      const data = await api("/api/special", {method: "POST", body: JSON.stringify(payload)});
      lastResult = data;
      renderResult(data);
      persist();
      result.scrollIntoView({behavior: "smooth", block: "start"});
    } catch (error) { showError(result, error); }
    finally { setBusy(button, false, "开始计算"); }
  });
}

function initContract() {
  const form = $("#contract-form");
  if (!form) return;
  const rows = $("#contract-rows");
  for (let index = 0; index < 10; index++) {
    const row = document.createElement("div");
    row.className = "contract-row";
    row.innerHTML = `<span class="row-number">${String(index + 1).padStart(2, "0")}</span><div class="row-search"><input class="skin-entry" autocomplete="off" placeholder="搜索皮肤名称"><div class="suggestions"></div></div><input class="wear-entry" type="number" min="0" max="1" step="any" placeholder="0.000000000">`;
    rows.append(row);
    bindSkinSearch($(".skin-entry", row), $(".suggestions", row), () => $(".wear-entry", row).focus());
  }
  $("#clear-ten").addEventListener("click", () => $$("input", rows).forEach(input => input.value = ""));
  $("#paste-ten").addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      let lines = text.split(/\r?\n/).filter(line => line.trim());
      if (lines[0]?.split("\t").map(x => x.trim()).join("|") === "名称|磨损") lines = lines.slice(1);
      lines.slice(0, 10).forEach((line, index) => {
        const fields = line.split("\t");
        if (fields.length >= 2) {
          $$(".skin-entry", rows)[index].value = fields.slice(0, -1).join("\t").trim();
          $$(".wear-entry", rows)[index].value = fields.at(-1).trim();
        }
      });
    } catch { alert("浏览器无法读取剪贴板，请逐项输入或允许剪贴板权限。"); }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("button[type=submit]", form);
    const result = $("#contract-result");
    const names = $$(".skin-entry", rows);
    const wears = $$(".wear-entry", rows);
    setBusy(button, true, "计算所有结果");
    result.classList.remove("error-card");
    try {
      const data = await api("/api/contract", {method: "POST", body: JSON.stringify({items: names.map((input, index) => ({name: input.value, wear: wears[index].value}))})});
      result.classList.remove("hidden");
      result.innerHTML = `<div class="result-header"><div><h2>${data.outcomes.length} 种可能产物</h2><p>${esc(data.variant)} · ${esc(data.input_rarity)} → ${esc(data.output_rarity)}</p></div><span class="success-pill">总概率 ${(data.probability_total * 100).toFixed(2)}%</span></div><div class="outcome-grid">${outcomeCards(data.outcomes)}</div>`;
      result.scrollIntoView({behavior: "smooth", block: "start"});
    } catch (error) { showError(result, error); }
    finally { setBusy(button, false, "计算所有结果"); }
  });
}

function initDatabase() {
  const list = $("#catalog-list");
  if (!list) return;
  const detail = $("#catalog-detail");
  const searchInput = $("#catalog-search");
  let kind = "collections";
  let selectedId = null;

  async function loadGroups(autoSelect = false) {
    list.innerHTML = `<div class="loading">正在读取…</div>`;
    try {
      const data = await api(`/api/catalog/groups?kind=${kind}&q=${encodeURIComponent(searchInput.value)}`);
      list.innerHTML = data.items.map(item => `<button class="catalog-entry ${item.id === selectedId ? "active" : ""}" data-id="${esc(item.id)}">${image(item.image, item.name)}<span><b>${esc(item.name)}</b><small>${esc(item.date || "日期未知")}</small></span><span>${item.skin_count}</span></button>`).join("") || `<div class="loading">没有匹配结果</div>`;
      $$(".catalog-entry", list).forEach(button => button.addEventListener("click", () => loadDetail(button.dataset.id)));
      if ((autoSelect || !selectedId) && data.items.length) loadDetail(data.items[0].id);
    } catch (error) { list.innerHTML = `<div class="loading">${esc(error.message)}</div>`; }
  }

  async function loadDetail(id) {
    selectedId = id;
    $$(".catalog-entry", list).forEach(entry => entry.classList.toggle("active", entry.dataset.id === id));
    detail.innerHTML = `<div class="loading">正在读取皮肤…</div>`;
    try {
      const data = await api(`/api/catalog/group?kind=${kind}&id=${encodeURIComponent(id)}`);
      const group = data.group;
      const rarityGroups = new Map();
      for (const skin of data.skins) {
        const key = skin.rarity.id;
        if (!rarityGroups.has(key)) rarityGroups.set(key, {rarity: skin.rarity, skins: []});
        rarityGroups.get(key).skins.push(skin);
      }
      const sections = [...rarityGroups.values()].sort((a, b) => (b.rarity.rank ?? -1) - (a.rarity.rank ?? -1)).map(({rarity, skins}) => `<section class="rarity-section" style="--rarity:${esc(rarity.color)}"><div class="rarity-heading"><i></i><h2>${esc(rarity.name)}</h2><span>${skins.length} 款</span></div><div class="skin-table">${skins.map(skin => `<article class="skin-record">${image(skin.image, skin.name)}<div><h3>${esc(skin.name)}</h3><p>${esc(skin.weapon)} · ${esc(skin.category)}</p></div><div><span class="record-label">完整磨损范围</span><div class="wear-range">${skin.min} — ${skin.max}</div></div><div><span class="record-label">范围可视化</span><div class="wear-track" style="--min:${skin.min};--max:${skin.max}"></div></div></article>`).join("")}</div></section>`).join("");
      detail.innerHTML = `<div class="detail-hero"><div><p class="eyebrow">${kind === "collections" ? "COLLECTION" : "WEAPON CASE"}</p><h1>${esc(group.name)}</h1><p>${data.skins.length} 款皮肤 · ${esc(group.release_date || group.first_sale_date || "日期未知")}</p></div>${image(group.image, group.name)}</div>${sections}`;
    } catch (error) { detail.innerHTML = `<div class="error-card result-zone"><h2>读取失败</h2><p>${esc(error.message)}</p></div>`; }
  }

  $$(".segment-control button").forEach(button => button.addEventListener("click", () => {
    kind = button.dataset.kind; selectedId = null;
    $$(".segment-control button").forEach(value => value.classList.toggle("active", value === button));
    searchInput.value = ""; searchInput.placeholder = kind === "collections" ? "搜索收藏品" : "搜索武器箱";
    loadGroups(true);
  }));
  searchInput.addEventListener("input", debounce(() => loadGroups(true), 180));
  loadGroups(true);
}

loadMeta();
const page = document.body.dataset.page;
if (page === "special") initSpecial();
if (page === "contract") initContract();
if (page === "database") initDatabase();
