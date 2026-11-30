import {$, api, busy, confirmAction, message, options, safe} from "./common.js";

const labels = {
  disconnected: "未连接", connecting: "正在登录", guard: "等待 Steam Guard",
  gc_connecting: "正在连接 GC", ready: "已连接", playing_blocked: "游戏会话被占用", error: "连接失败",
};
let state = {};
let pending = false;
const selection = $("#special-account");

export function selectedAccount() {
  return availableAccounts().find(account => account.key === selection.value);
}

function availableAccounts() {
  const saved = state.accounts ?? [];
  if (!state.ready || !state.active_key || saved.some(account => account.key === state.active_key)) return saved;
  return [...saved, {key: state.active_key, label: state.account_name, steam_id: state.steam_id}];
}

function render(next) {
  state = next;
  const phase = next.ready ? "ready" : next.phase;
  const status = labels[phase] ?? "检查中";
  const connection = $(".connection");
  connection.dataset.phase = phase ?? "";
  $("#connection-text").textContent = `Steam GC · ${status}`;
  const accounts = availableAccounts().map(account => ({
    id: account.key, label: account.label + (account.key === state.active_key && state.ready ? " · 已连接" : ""),
  }));
  const selected = selection.value || (next.ready ? next.active_key : accounts.length === 1 ? accounts[0].id : "");
  options(selection, accounts, selected, accounts.length ? "选择仓库账号" : "先在 Steam GC 登录");
  options($("#steam-switch select"), (next.accounts ?? []).map(account => ({
    id: account.key, label: account.label + (account.steam_id ? ` · ${account.steam_id}` : ""),
  })), $("#steam-switch select").value || next.active_key, "选择已保存账号");
  $("#steam-guard").hidden = phase !== "guard";
  $("#steam-logout").disabled = !next.active_key || pending;
  $("#steam-state").innerHTML = `<div class="state-line" data-phase="${safe(phase)}"><span class="dot"></span><strong>${safe(status)}</strong></div>
    ${next.account_name ? `<p><strong>${safe(next.account_name)}</strong> <span class="number">${safe(next.steam_id)}</span></p>` : ""}
    ${next.message ? `<p class="hint">${safe(next.message)}</p>` : ""}`;
}

export async function refreshGC(showError = false) {
  if (pending) return state;
  try {
    const next = await api("/api/gc/status");
    if (!pending) render(next);
    return next;
  } catch (error) {
    if (!pending) render({...state, phase: "error", ready: false, message: error.message});
    if (showError) message($("#steam-message"), error.message, "error");
    return state;
  }
}

export async function connectAccount(account) {
  if (!account) throw new Error("请选择仓库账号。");
  let current = state;
  if (pending) throw new Error("Steam GC 正在处理账号操作。");
  pending = true;
  try {
    current = await api("/api/gc/status");
    if (current.active_key !== account.key || ["disconnected", "error"].includes(current.phase)) {
      if (!(current.accounts ?? []).some(saved => saved.key === account.key)) throw new Error("请在 Steam GC 重新登录该仓库账号。");
      current = await api("/api/gc/switch", {key: account.key});
    }
    for (let i = 0; i <= 30; i++) {
      render(current);
      if (current.active_key !== account.key) throw new Error("仓库账号连接已变更，请重试。");
      if (current.ready && current.steam_id) return current;
      if (["guard", "playing_blocked", "error", "disconnected"].includes(current.phase)) {
        throw new Error(current.message || "请在 Steam GC 完成该仓库账号的登录。");
      }
      if (i < 30) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        current = await api("/api/gc/status");
      }
    }
    throw new Error("Steam GC 等待超时，请检查仓库连接。");
  } finally {
    pending = false;
    render(current);
  }
}

export function initSteam() {
  render(state);
  async function action(path, payload, control) {
    if (pending) return;
    pending = true;
    busy(control, true);
    const notice = $("#steam-message");
    message(notice, "正在处理 Steam GC 请求…");
    try {
      render(await api(path, payload));
      message(notice);
    } catch (error) {
      message(notice, error.message, "error");
    } finally {
      pending = false;
      busy(control, false);
      render(state);
    }
  }
  $("#steam-login").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    form.elements.password.value = "";
    void action("/api/gc/login", {account_name: values.get("account_name"), password: values.get("password"),
      remember: values.has("remember")}, event.submitter);
  });
  $("#steam-guard").addEventListener("submit", event => {
    event.preventDefault();
    const input = event.currentTarget.elements.code;
    const code = input.value.trim();
    input.value = "";
    void action("/api/gc/guard", {code}, event.submitter);
  });
  $("#steam-switch").addEventListener("submit", event => {
    event.preventDefault();
    void action("/api/gc/switch", {key: event.currentTarget.elements.key.value}, event.submitter);
  });
  $("#steam-logout").addEventListener("click", async event => {
    const button = event.currentTarget;
    if (await confirmAction("退出 Steam GC", "<p>当前仓库将断开连接，保存的登录令牌会被删除。</p>", "退出并忘记")) {
      await action("/api/gc/logout", {}, button);
    }
  });
  $("#steam-refresh").addEventListener("click", async event => {
    const button = event.currentTarget;
    busy(button, true);
    message($("#steam-message"));
    await refreshGC(true);
    busy(button, false);
  });
}
