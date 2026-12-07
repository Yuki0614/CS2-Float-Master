import {$, $$, api, bindSearch, busy, confirmAction, date, empty, materialTable, message, money, options, outcomeTable, resultText, safe} from "./common.js";
import {refreshGC} from "./steam.js";

const sessionNames = {saved: "会话待验证", missing: "未绑定", expired: "会话已失效", active: "已绑定"};

export function initBuff() {
  const form = $("#buff-form");
  const area = $("#buff-results");
  const notice = $("#buff-message");
  const sessionNotice = $("#buff-session-message");
  const receiver = $("#buff-receiver");
  const target = $("#buff-target");
  const stop = $("#buff-stop");
  const repair = $("#buff-repair");
  const recheck = $("#buff-recheck");
  let session = {}, recipe = null, operation = "", sessionAction = false, initialized = false;
  let checkoutLinks = [];
  area.innerHTML = empty("暂无配料结果", "绑定 BUFF 账号后，可查询在售材料。");
  bindSearch(target, "/api/buff/targets", {name: item => item});

  function renderSession(next) {
    session = next;
    $("#buff-status").textContent = sessionNames[session.session] ?? "检查中";
    $("#buff-status").dataset.phase = session.session;
    $("#buff-delete-cookie").hidden = !session.session || session.session === "missing";
    const accounts = (session.accounts ?? []).map(account => ({id: account.steam_id, label: `${account.label} · ${account.steam_id}`}));
    options(receiver, accounts, session.receiver, accounts.length ? "选择收货 Steam 账号" : "请绑定 BUFF 账号");
    repair.hidden = !session.last?.orders?.length || session.last.orders.length >= 10 || Boolean(session.last.uncertain);
    renderPayments();
  }

  function renderPayments() {
    const pending = session.last?.pending ?? [];
    const billIds = new Set(pending.map(row => row.bill_id));
    checkoutLinks = checkoutLinks.filter(row => billIds.has(row.bill_id));
    const checkoutById = new Map(checkoutLinks.map(row => [row.bill_id, row]));
    $("#buff-payments").hidden = !pending.length;
    $("#buff-payment-items").innerHTML = pending.map(row => {
      const checkout = checkoutById.get(row.bill_id);
      let payment = "";
      if (checkout?.qr && /^[A-Za-z0-9+/]+={0,2}$/.test(checkout.qr)) {
        payment = `<img src="data:image/png;base64,${checkout.qr}" alt="微信付款二维码">`;
      } else if (checkout?.url?.startsWith("https://")) {
        payment = `<a class="button secondary" href="${safe(checkout.url)}" target="_blank" rel="noopener noreferrer">打开付款页面</a>`;
      }
      const label = [row.name, row.payment_method, money(row.price_cents), row.bill_id].filter(Boolean).map(safe).join(" · ");
      const summary = `<strong>${label}</strong>`;
      return payment
        ? `<details class="panel-body"${pending.length === 1 ? " open" : ""}><summary>${summary}</summary><div class="details-body">${payment}</div></details>`
        : `<p class="panel-body">${summary}</p>`;
    }).join("");
    recheck.disabled = Boolean(operation || !pending.some(row => row.bill_id));
  }

  async function sessionWork(path, payload, control, label, success) {
    if (sessionAction || operation) return;
    sessionAction = true;
    busy(control, true);
    message(sessionNotice, label);
    try {
      const data = await api(path, payload);
      if (data.session) renderSession(data);
      else if (path.endsWith("/delete")) {
        renderSession(await api("/api/buff/session"));
        clearRecipe();
      }
      message(sessionNotice, success, "success");
    } catch (error) {
      message(sessionNotice, error.message, "error");
    } finally {
      sessionAction = false;
      busy(control, false);
    }
  }

  async function activate() {
    if (sessionAction || operation) return;
    try {
      if (!initialized) {
        renderSession(await api("/api/buff/session/refresh", {}));
        initialized = true;
      } else {
        renderSession(await api("/api/buff/session"));
      }
    } catch (error) {
      message(sessionNotice, error.message, "error");
    }
  }
  function bindSessionButton(id, path, pending, success, payload = {}) {
    $(id).addEventListener("click", event => void sessionWork(path, payload, event.currentTarget, pending, success));
  }
  bindSessionButton("#buff-edge", "/api/buff/session/edge", "请在专用 Edge 窗口登录 BUFF…", "BUFF 登录已核对。");
  bindSessionButton("#buff-refresh", "/api/buff/session/refresh", "正在检查会话和绑定账号…", "检查完成。", {force: true});
  bindSessionButton("#buff-verification", "/api/buff/session/verification", "正在打开专用 Edge 窗口…", "请在 Edge 完成 BUFF 短信验证。");

  $("#buff-cookie").addEventListener("submit", event => {
    event.preventDefault();
    const input = event.currentTarget.elements.cookie;
    const cookie = input.value.trim();
    input.value = "";
    void sessionWork("/api/buff/session/cookie", {cookie}, event.submitter, "正在验证 BUFF 会话…", "BUFF 会话已保存。");
  });
  $("#buff-delete-cookie").addEventListener("click", async event => {
    const button = event.currentTarget;
    if (sessionAction || operation) return;
    if (await confirmAction("删除 BUFF 会话", "<p>再次查询配料时，需要重新登录 BUFF。</p>", "删除会话")) {
      await sessionWork("/api/buff/session/delete", {}, button, "正在删除 BUFF 会话…", "BUFF 会话已删除。");
    }
  });
  receiver.addEventListener("change", async () => {
    if (!receiver.value) return;
    try {
      renderSession(await api("/api/buff/receiver", {receiver: receiver.value}));
    } catch (error) {
      message(notice, error.message, "error");
    }
  });
  [target, $("#buff-wear"), $("#buff-precision")].forEach(field => field.addEventListener("input", () => {
    if (recipe) clearRecipe();
  }));
  function clearRecipe(title = "暂无配料结果", detail = "") {
    recipe = null;
    $("#buff-scope").textContent = "";
    area.innerHTML = empty(title, detail);
  }
  function showRecipe(data) {
    $("#buff-scope").textContent = `${data.request_count} 页挂单 · ${data.candidate_count} 件候选`;
    if (!data.items.length) {
      area.innerHTML = empty("未找到命中组合", "可调整期望磨损或精度后再搜索。");
      return;
    }
    recipe = data;
    area.innerHTML = `<div class="recipe-summary"><div><strong>${safe(data.target)}</strong><small class="subline">目标产物磨损 <span class="number">${safe(data.wear)}</span></small></div>
      <div><small class="subline">${data.optimal ? "已查挂单最低价" : "目前找到的最低价"}</small><strong class="number price">${money(data.price_cents)}</strong></div>
      <button type="button" class="primary" id="buff-prepare">核对并购买</button></div>
      ${materialTable(data.items, "buff")}<details class="outcome-details"><summary>查看可能产物</summary>${outcomeTable(data.outcomes)}</details>`;
  }
  function setupOperation(phase) {
    operation = phase;
    busy(form, Boolean(phase));
    $$("input, select, button[type=submit]", form).forEach(control => { control.disabled = Boolean(phase); });
    repair.disabled = Boolean(phase);
    recheck.disabled = Boolean(phase || !session.last?.pending?.some(row => row.bill_id));
    stop.hidden = !["search", "purchase"].includes(phase);
    stop.disabled = false;
    const prepare = $("#buff-prepare");
    if (prepare) busy(prepare, Boolean(phase));
  }
  async function search(repairing) {
    if (operation || sessionAction) return;
    if (session.session !== "active") {
      message(notice, "请先绑定 BUFF 账号并验证会话。", "error");
      return;
    }
    if (repairing && session.last) {
      target.value = session.last.name;
      $("#buff-wear").value = session.last.target_wear;
      $("#buff-precision").value = session.last.precision;
    }
    const payload = {name: target.value.trim(), wear: $("#buff-wear").value.trim(), precision: $("#buff-precision").value.trim(), repair: repairing};
    clearRecipe("正在搜索配料", "正在读取 BUFF 在售挂单。");
    setupOperation("search");
    message(notice, "正在查询在售材料…");
    let poll;
    try {
      poll = setInterval(async () => {
        try {
          const status = await api("/api/buff/session");
          if (operation === "search" && status.search_progress && !stop.disabled) message(notice, status.search_progress);
        } catch {
          // The main search response reports connectivity errors.
        }
      }, 1500);
      const data = await api("/api/buff/search", payload);
      showRecipe(data);
      if (data.receiver && data.receiver !== receiver.value) {
        renderSession(await api("/api/buff/receiver", {receiver: data.receiver}));
      }
      message(notice, data.notice || (data.items.length ? "找到一组符合条件的材料。" : ""), data.items.length ? "success" : "info");
    } catch (error) {
      clearRecipe();
      message(notice, error.message, "error");
      const next = await api("/api/buff/session").catch(() => null);
      if (next) renderSession(next);
    } finally {
      clearInterval(poll);
      setupOperation("");
    }
  }
  form.addEventListener("submit", event => { event.preventDefault(); void search(false); });
  repair.addEventListener("click", () => void search(true));
  recheck.addEventListener("click", async () => {
    if (operation || sessionAction) return;
    setupOperation("recheck");
    message(notice, "正在核对 BUFF 付款状态…");
    try {
      const record = await api("/api/buff/payment/recheck", {});
      renderSession({...session, last: record});
      message(notice, record.message, record.uncertain ? "info" : "success");
    } catch (error) {
      message(notice, error.message, "error");
    } finally {
      setupOperation("");
    }
  });
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    try {
      const data = await api("/api/buff/stop", {});
      if (operation && data.stopped) message(notice, "正在停止，等待当前 BUFF 请求返回…");
      if (!data.stopped) stop.disabled = false;
    } catch (error) {
      stop.disabled = false;
      message(notice, error.message, "error");
    }
  });
  area.addEventListener("click", async event => {
    if (!event.target.closest("#buff-prepare") || !recipe || operation || sessionAction) return;
    if (!receiver.value) {
      message(notice, "请选择收货 Steam 账号。", "error");
      receiver.focus();
      return;
    }
    let sent = false;
    setupOperation("prepare");
    try {
      message(notice, "正在核对挂单、收货账号和应付金额…");
      const review = await api("/api/buff/prepare", {id: recipe.id, receiver: receiver.value});
      const confirmation = confirmAction("确认 BUFF 购买",
        `<p>收货账号 <strong>${safe(review.label)}</strong> <span class="number">${safe(review.receiver)}</span></p>
        <div class="table-wrap"><table>
          <thead><tr><th scope="col">材料</th><th scope="col">磨损</th><th scope="col">支付方式</th></tr></thead>
          <tbody>${review.items.map(item => `<tr><td>${safe(item.name)}</td><td class="number">${safe(item.wear)}</td>
          <td><select data-buff-payment aria-label="${safe(item.name)} ${safe(item.wear)} 的支付方式">${item.methods.map(method =>
            `<option value="${safe(method.code)}">${safe(method.name)} · ${money(method.price_cents)}</option>`).join("")}</select></td>
          </tr>`).join("")}</tbody></table></div>
        <p>购买 <strong>${review.count} 件</strong>，共付 <strong class="number" id="buff-pay-total" role="status">${money(review.price_cents)}</strong>（含手续费）。</p>
        <p>确认后将提交订单并发起所选支付。需要扫码或跳转时，按提示完成付款。</p>`, "确认下单");
      const choices = $$("[data-buff-payment]", $("#review-dialog"));
      const updateTotal = () => {
        const total = choices.reduce((sum, choice, index) => sum + review.items[index].methods[choice.selectedIndex].price_cents, 0);
        $("#buff-pay-total").textContent = money(total);
      };
      choices.forEach(choice => choice.addEventListener("change", updateTotal));
      if (!await confirmation) {
        message(notice, "已取消购买确认。");
        return;
      }
      sent = true;
      setupOperation("purchase");
      message(notice, "已确认，正在提交 BUFF 订单…");
      const data = await api("/api/buff/purchase", {token: review.token, pay_methods: choices.map(choice => Number(choice.value))});
      clearRecipe("购买请求结束", "在购买记录中查看已确认付款的材料。");
      checkoutLinks = data.checkouts ?? [];
      renderSession({...session, last: data});
      message(notice, data.message || "购买请求结束。", data.uncertain ? "info" : "success");
    } catch (error) {
      if (sent) clearRecipe("请核对购买记录");
      message(notice, error.message, "error");
    } finally {
      setupOperation("");
    }
  });

  return activate;
}

function recordStatus(record) {
  if (record.craft_state === "completed") return "已合成";
  if (record.craft_state === "submitted" || record.craft_state === "uncertain") return "待核对合成结果";
  if (record.uncertain) return "有订单待核对";
  return record.orders.length === 10 ? "可执行" : "材料未齐";
}

export function initRecords() {
  const list = $("#records-list");
  const detail = $("#record-detail");
  const notice = $("#records-message");
  let records = [], active = "", loading = false, working = false;

  function showDetail() {
    const record = records.find(item => item.id === active);
    detail.hidden = !record;
    if (!record) return;
    detail.innerHTML = `<div class="panel-heading"><h2>${safe(record.name)}</h2><span class="muted">${recordStatus(record)}</span></div>
      <div class="result-meta"><span>收货 SteamID <strong class="number">${safe(record.receiver)}</strong></span><span>期望磨损 <strong class="number">${safe(record.target_wear)}</strong></span><span>精度 <strong class="number">${safe(record.precision)}</strong></span></div>
      ${materialTable(record.orders, "record")}
      <p id="record-action-message" class="feedback" role="status" hidden></p>
      <div class="panel-footer actions">${recordStatus(record) === "可执行" ? '<button class="primary" id="record-execute" type="button">执行记录</button>' : ""}
      <button class="danger-quiet" id="record-delete" type="button" ${record.craft_state === "submitted" ? "disabled" : ""}>删除记录</button></div>`;
    if (record.craft_state === "completed") message($("#record-action-message"), resultText(record.craft_result ?? {}), "success");
    else if (record.craft_result?.error) message($("#record-action-message"), record.craft_result.error, "error");
  }

  function showList() {
    $("#records-count").textContent = `${records.length} 条记录`;
    if (!records.some(record => record.id === active)) active = records[0]?.id ?? "";
    list.innerHTML = records.length ? `<div class="table-wrap"><table>
      <thead><tr><th scope="col">目标皮肤</th><th scope="col">购买时间</th><th scope="col">已购材料</th><th scope="col">总价</th><th scope="col">状态</th></tr></thead>
      <tbody>${records.map(record => `<tr data-selected="${record.id === active}"><td><button type="button" class="text-button" data-record="${safe(record.id)}" aria-pressed="${record.id === active}">${safe(record.name)}</button></td>
      <td>${safe(date(record.created_at))}</td><td class="number">${record.orders.length}/10</td><td class="number">${money(record.orders.reduce((sum, order) => sum + order.price_cents, 0))}</td><td>${recordStatus(record)}</td></tr>`).join("")}</tbody></table></div>` :
      empty("暂无购买记录", "确认付款的配料组合会出现在这里。");
    showDetail();
  }

  async function load() {
    if (loading || working) return;
    loading = true;
    busy($("#records-refresh"), true);
    if (!records.length) list.innerHTML = empty("正在读取购买记录");
    try {
      records = (await api("/api/buff/records")).items;
      showList();
    } catch (error) {
      if (!records.length) list.innerHTML = empty("无法加载记录");
      message(notice, error.message, "error");
    } finally {
      loading = false;
      busy($("#records-refresh"), false);
    }
  }
  $("#records-refresh").addEventListener("click", () => { message(notice); void load(); });
  list.addEventListener("click", event => {
    const button = event.target.closest("[data-record]");
    if (!button || working) return;
    active = button.dataset.record;
    $$("[data-record]", list).forEach(control => {
      const selected = control.dataset.record === active;
      control.setAttribute("aria-pressed", String(selected));
      control.closest("tr").dataset.selected = String(selected);
    });
    message(notice);
    showDetail();
  });
  detail.addEventListener("click", async event => {
    const button = event.target.closest("#record-execute, #record-delete");
    const record = records.find(item => item.id === active);
    if (!button || !record || working || loading) return;
    working = true;
    busy(button, true);
    const status = $("#record-action-message");
    let reload = false;
    let finalMessage = "";
    let finalKind = "info";
    try {
      if (button.id === "record-delete") {
        if (!await confirmAction("删除本地购买记录", `<p>删除 <strong>${safe(record.name)}</strong> 的这条本地购买记录？</p>`, "删除记录")) return;
        await api("/api/buff/records/delete", {id: record.id});
        finalMessage = "已删除购买记录。";
        finalKind = "success";
        reload = true;
      } else {
        message(status, "正在连接收货仓库并核对 10 件材料…");
        const review = await api("/api/buff/records/prepare", {id: record.id});
        const accepted = await confirmAction("确认执行购买记录", `<p>收货账号 <strong>${safe(review.account)}</strong> <span class="number">${safe(review.receiver)}</span></p>
          <p>此操作会消耗以下 10 件饰品。</p>${materialTable(review.items)}`, "确认消耗 10 件");
        if (!accepted) { message(status); return; }
        reload = true;
        message(status, "已确认，正在提交 GC 汰换…");
        const data = await api("/api/buff/records/execute", {token: review.token});
        finalMessage = resultText(data);
        finalKind = "success";
      }
    } catch (error) {
      if (reload) { finalMessage = error.message; finalKind = "error"; }
      else message(status, error.message, "error");
    } finally {
      working = false;
      busy(button, false);
      if (reload) {
        await load();
        message(notice, finalMessage, finalKind);
      }
      if (button.id === "record-execute") void refreshGC();
    }
  });
  return load;
}
