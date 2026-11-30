import {$, $$, api, bindSearch, busy, confirmAction, empty, materialTable, message, outcomeTable, percent, resultText, safe, skinImage, wear} from "./common.js";
import {connectAccount, selectedAccount} from "./steam.js";

export function initSpecial() {
  const form = $("#special-form");
  const targetInput = $("#special-target");
  const preview = $("#target-summary");
  const resultArea = $("#special-results");
  const notice = $("#special-message");
  const stop = $("#special-stop");
  let target = null, result = null, searchId = "", submitted = new Set(), reviewing = false;

  function showTarget() {
    preview.innerHTML = target ? `<div class="target-visual"><span class="skin-outline" aria-hidden="true"></span>${skinImage(target.image, true)}</div><div class="target-properties">
      <strong>${safe(target.name)}</strong><span class="muted">${safe(target.rarity.name)}</span>
      <div class="wear-scale" aria-hidden="true"><span class="wear-scale-active"></span><span class="wear-scale-marker" hidden></span></div>
      <dl class="target-range"><div><dt>最低磨损</dt><dd class="number">${safe(target.min)}</dd></div><div><dt>最高磨损</dt><dd class="number">${safe(target.max)}</dd></div></dl></div>` :
      `<div class="target-placeholder"><span class="skin-outline" aria-hidden="true"></span><p>选择目标皮肤后查看磨损范围</p></div>`;

    if (target) {
      const scale = $(".wear-scale", preview);
      scale.style.setProperty("--range-start", `${target.min * 100}%`);
      scale.style.setProperty("--range-end", `${target.max * 100}%`);
      showWearMarker();
    }
  }

  function showWearMarker() {
    const marker = $(".wear-scale-marker", preview);
    if (!marker) return;
    const input = $("#special-wear").value.trim();
    const value = Number(input);
    marker.hidden = !input || !Number.isFinite(value) || value < 0 || value > 1;
    marker.style.setProperty("--marker-position", `${value * 100}%`);
  }

  $("#special-wear").addEventListener("input", showWearMarker);
  bindSearch(targetInput, "/api/special/targets", {
    hint: skin => `${skin.rarity.name} · ${skin.min} – ${skin.max}`,
    choose: skin => { target = skin; showTarget(); },
  });
  targetInput.addEventListener("input", () => { target = null; showTarget(); });
  showTarget();
  resultArea.innerHTML = empty("暂无组合", "选择仓库和目标皮肤后开始计算。");

  function showResults(data) {
    $("#special-count").textContent = `${data.group_count} 组组合`;
    resultArea.innerHTML = `<div class="result-meta"><span><strong>${safe(data.target_skin.name)}</strong></span><span>${data.included_count} 件可用材料</span><span>${data.remaining_count} 件未使用</span></div>
      <div class="result-rows">${data.groups.map(group => {
        const targetOutput = group.possible_outcomes.find(item => item.skin.id === data.target_skin.id);
        return `<article class="result-row" data-group="${group.group_number}">
          <div class="group-line"><div><strong>组合 ${group.group_number}</strong><small class="subline">10 件材料${group.stored_item_count ? ` · ${group.stored_item_count} 件在库存组件` : ""}</small></div>
          <div><span class="muted subline">目标产物磨损</span><strong class="number">${safe(wear(group.result_float))}</strong></div>
          <div><span class="muted subline">出货概率</span><strong class="number">${percent(targetOutput?.percent ?? 0)}</strong></div>
          <div class="actions group-actions"><button type="button" class="quiet" data-view="materials" aria-expanded="false">查看材料</button><button type="button" class="secondary" data-view="outcomes" aria-expanded="false">查看可能产物</button><button type="button" class="primary" data-view="execute">执行 GC 汰换</button></div></div>
          <div class="group-detail" hidden></div><p class="feedback group-message" role="status" hidden></p></article>`;
      }).join("")}</div>`;
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (searchId || reviewing) return;
    if (!target || target.name !== targetInput.value) {
      message(notice, "请从搜索结果中选择目标皮肤。", "error");
      targetInput.focus();
      return;
    }
    const account = selectedAccount();
    if (!account) {
      message(notice, "请先选择 Steam 仓库账号。", "error");
      $("#special-account").focus();
      return;
    }
    const payload = {
      target_skin: target.id, target_float: $("#special-wear").value.trim(),
      precision: $("#special-precision").value.trim(), search_id: crypto.randomUUID(),
    };
    const onlyOne = event.submitter?.value === "one";
    searchId = payload.search_id;
    result = null;
    submitted = new Set();
    $("#special-count").textContent = "";
    resultArea.innerHTML = empty("正在计算", "请等待仓库读取和磨损匹配完成。");
    const controls = $$("button[type=submit], input, select", form);
    controls.forEach(control => { control.disabled = true; });
    busy(form, true);
    message(notice, "正在连接所选仓库…");
    try {
      const state = await connectAccount(account);
      stop.hidden = false;
      stop.disabled = false;
      message(notice, "正在读取库存与库存组件并搜索组合…");
      const data = await api(onlyOne ? "/api/special-one" : "/api/special", {...payload, steam_id: state.steam_id});
      if (data.cancelled) {
        resultArea.innerHTML = empty("搜索已停止");
        message(notice);
      } else {
        result = data;
        showResults(data);
        message(notice, onlyOne ? "已找到首组命中组合。" : "每组最多抽样 5 轮，材料在各组间不重复。", "success");
      }
    } catch (error) {
      resultArea.innerHTML = empty("暂无组合");
      message(notice, error.message, "error");
    } finally {
      searchId = "";
      stop.hidden = true;
      busy(form, false);
      controls.forEach(control => { control.disabled = false; });
    }
  });
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    try {
      const response = await api("/api/special/stop", {search_id: searchId});
      if (searchId && response.stopped) message(notice, "正在停止搜索…");
      if (!response.stopped) stop.disabled = false;
    } catch (error) {
      stop.disabled = false;
      message(notice, error.message, "error");
    }
  });

  resultArea.addEventListener("click", async event => {
    const button = event.target.closest("[data-view]");
    if (!button || !result) return;
    const row = button.closest("[data-group]");
    const group = result.groups.find(group => group.group_number === Number(row.dataset.group));
    const mode = button.dataset.view;
    if (mode !== "execute") {
      const detail = $(".group-detail", row);
      const open = detail.hidden || detail.dataset.mode !== mode;
      detail.hidden = !open;
      detail.dataset.mode = mode;
      $$("[aria-expanded]", row).forEach(control => control.setAttribute("aria-expanded", String(open && control === button)));
      if (open) detail.innerHTML = mode === "materials" ? materialTable(group.items) : outcomeTable(group.possible_outcomes, result.target_skin.id);
      return;
    }
    if (reviewing || submitted.has(group.group_number)) return;
    reviewing = true;
    busy(button, true);
    const status = $(".group-message", row);
    const token = group.gc_plan_token;
    const account = result.account_name ?? result.steam_id;
    let sent = false;
    try {
      message(status, "正在核对账号与库存材料…");
      const review = await api("/api/gc/verify", {token});
      if (!review.verified || review.steam_id !== result.steam_id) throw new Error("当前仓库与计算时使用的仓库不一致。");
      const accepted = await confirmAction("确认 GC 汰换", `<p>仓库账号 <strong>${safe(account)}</strong> <span class="number">${safe(result.steam_id)}</span></p><p>此操作会消耗以下 10 件饰品。</p>${materialTable(group.items)}`, "确认消耗 10 件");
      if (!accepted) {
        message(status);
        return;
      }
      sent = true;
      message(status, "已确认，正在提交 GC 汰换…");
      const data = await api("/api/gc/execute", {token, expected_steam_id: result.steam_id, matched_item_ids: review.matched_item_ids});
      submitted.add(group.group_number);
      button.textContent = "已完成";
      message(status, resultText(data), "success");
    } catch (error) {
      if (sent) {
        submitted.add(group.group_number);
        button.textContent = "待核对";
      }
      message(status, sent ? `${error.message}。请核对实际库存后重新计算。` : error.message, "error");
    } finally {
      reviewing = false;
      busy(button, false);
      button.disabled = submitted.has(group.group_number);
    }
  });
}

export function initContract() {
  const form = $("#contract-form");
  const notice = $("#contract-message");
  const target = $("#contract-results");
  const rows = $("#contract-rows");
  rows.innerHTML = Array.from({length: 10}, (_, i) => `<div class="contract-row"><span class="number" aria-hidden="true">${i + 1}</span>
    <div class="autocomplete"><input id="contract-name-${i}" name="skin" aria-label="第 ${i + 1} 件皮肤名称" placeholder="搜索或输入皮肤名称" required></div>
    <input name="wear" class="number" aria-label="第 ${i + 1} 件磨损" placeholder="0.000000" inputmode="decimal" required></div>`).join("");
  const fields = $$("input[name=skin]", rows);
  const wears = $$("input[name=wear]", rows);
  fields.forEach(field => bindSearch(field, "/api/skins", {
    hint: skin => `${skin.rarity.name} · ${skin.min} – ${skin.max}`,
    name: skin => {
      const prefix = field.value.trim().match(/^(StatTrak(?:™)?|纪念品)\s*/i);
      return prefix ? `${/^StatTrak/i.test(prefix[1]) ? "StatTrak™" : "纪念品"} ${skin.name}` : skin.name;
    },
  }));
  form.addEventListener("input", () => { target.hidden = true; message(notice); });
  $("#contract-clear").addEventListener("click", () => {
    form.reset();
    target.hidden = true;
    message(notice);
    fields[0].focus();
  });
  $("#contract-paste").addEventListener("click", async () => {
    try {
      const raw = await navigator.clipboard.readText();
      const lines = raw.trim().split(/\r?\n/).filter(line => line.trim());
      const pairs = lines.map(line => line.trim().match(/^(.+?)[\s,，]+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)$/i));
      if (lines.length !== 10 || pairs.some(pair => !pair)) throw new Error("请粘贴十行数据，每行包含皮肤名称和磨损。");
      pairs.forEach((pair, i) => { fields[i].value = pair[1].trim(); wears[i].value = pair[2]; });
      target.hidden = true;
      message(notice, "已填入 10 件材料。", "success");
    } catch (error) {
      message(notice, error.name === "NotAllowedError" ? "浏览器未允许读取剪贴板。" : error.message, "error");
    }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = event.submitter ?? $("button[type=submit]", form);
    busy(button, true);
    const items = fields.map((input, index) => ({name: input.value.trim(), wear: wears[index].value.trim()}));
    [...fields, ...wears, $("#contract-clear"), $("#contract-paste")].forEach(control => { control.disabled = true; });
    target.hidden = true;
    message(notice, "正在计算可能产物…");
    try {
      const data = await api("/api/contract", {items});
      $("#contract-summary").textContent = `${data.input_rarity} → ${data.output_rarity} · ${data.variant}`;
      $("#contract-outcomes").innerHTML = outcomeTable(data.outcomes);
      target.hidden = false;
      message(notice);
    } catch (error) {
      message(notice, error.message, "error");
    } finally {
      [...fields, ...wears, $("#contract-clear"), $("#contract-paste")].forEach(control => { control.disabled = false; });
      busy(button, false);
    }
  });
}
