export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const entities = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
export const safe = (value) => String(value ?? "").replace(/[&<>"']/g, char => entities[char]);
export const money = cents => new Intl.NumberFormat("zh-CN", {style: "currency", currency: "CNY"}).format(Number(cents) / 100);
export const percent = value => `${Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 4})}%`;
function decimalText(significand, exponent) {
  const dotIndex = significand.includes(".") ? significand.indexOf(".") : significand.length;
  const raw = significand.replace(".", "");
  const trimmedLead = raw.replace(/^0+/, "");
  if (!trimmedLead) return "0";
  const digits = trimmedLead.replace(/0+$/, "");
  const dot = dotIndex - (raw.length - trimmedLead.length) + exponent;
  if (dot <= 0) return `0.${"0".repeat(-dot)}${digits}`;
  return dot >= digits.length ? `${digits}${"0".repeat(dot - digits.length)}` : `${digits.slice(0, dot)}.${digits.slice(dot)}`;
}

export function wear(value) {
  if (value == null) return "待同步";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return String(value);
    if (value === 0) return "0";
    const [sig, exp = "0"] = Math.abs(value).toPrecision(15).split(/e/i);
    return (value < 0 ? "-" : "") + decimalText(sig, Number(exp));
  }
  const text = String(value);
  const match = text.trim().match(/^([+-]?)(\d+(?:\.\d+)?|\.\d+)e([+-]?\d+)$/i);
  if (!match) return text;
  const normalized = match[2].startsWith(".") ? `0${match[2]}` : match[2];
  const rendered = decimalText(normalized, Number(match[3]));
  return rendered === "0" ? "0" : (match[1] === "-" ? "-" : "") + rendered;
}
export const date = seconds => new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "short", timeZone: "Asia/Shanghai"}).format(new Date(seconds * 1000));

export async function api(path, payload) {
  let response;
  try {
    response = await fetch(path, {
      method: payload === undefined ? "GET" : "POST",
      headers: {"Content-Type": "application/json", "X-Float-Master": "1"},
      body: payload === undefined ? undefined : JSON.stringify(payload),
    });
  } catch {
    throw new Error("无法连接本地服务，请检查启动窗口。");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || `请求失败（${response.status}）`);
    error.code = data.code;
    throw error;
  }
  return data;
}

export function https(value, hostname) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && (!hostname || url.hostname === hostname) ? safe(url.href) : "";
  } catch {
    return "";
  }
}

export function skinImage(value, eager = false) {
  const url = https(value);
  return url ? `<img class="skin-image" src="${url}" alt="" loading="${eager ? "eager" : "lazy"}" decoding="async">` : "";
}

export function message(element, text = "", kind = "info") {
  element.textContent = text;
  element.dataset.kind = kind;
  element.hidden = !text;
}

export function empty(title, detail = "", icon = "results") {
  return `<div class="empty-state"><span class="empty-icon empty-${icon}" aria-hidden="true"></span><div><strong>${safe(title)}</strong>${detail ? `<p>${safe(detail)}</p>` : ""}</div></div>`;
}

export function options(select, values, selected, placeholder) {
  const target = selected ?? select.value;
  select.replaceChildren(new Option(placeholder, ""), ...values.map(value => new Option(value.label, value.id)));
  select.value = values.some(value => value.id === target) ? target : "";
}

export function debounce(callback, delay = 180) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => callback(...args), delay);
  };
}

export function bindSearch(input, path, {name = item => item.name, hint = () => "", choose = () => {}} = {}) {
  const menu = document.createElement("div");
  menu.id = `${input.id}-choices`;
  menu.className = "suggestions";
  menu.setAttribute("role", "listbox");
  menu.setAttribute("aria-label", "皮肤搜索结果");
  input.after(menu);
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", menu.id);
  input.setAttribute("autocomplete", "off");
  input.setAttribute("spellcheck", "false");

  let found = [], index = -1, request = 0;
  function close() {
    request++;
    found = [];
    index = -1;
    menu.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function show(items, note = "") {
    found = items;
    index = -1;
    input.removeAttribute("aria-activedescendant");
    menu.hidden = false;
    input.setAttribute("aria-expanded", "true");
    const options = items.map((item, i) =>
      `<div role="option" aria-selected="false" id="${menu.id}-${i}" data-option="${i}"><strong>${safe(name(item))}</strong><small>${safe(hint(item))}</small></div>`
    ).join("");
    const explanation = note || (items.length ? "" : "未找到匹配皮肤");
    menu.innerHTML = options + (explanation ?
      `<div class="suggestion-empty" role="option" aria-disabled="true">${safe(explanation)}</div>` : "");
    menu.scrollTop = 0;
  }
  const load = debounce(async (value, version) => {
    if (version !== request) return;
    try {
      const result = await api(`${path}?q=${encodeURIComponent(value)}`);
      if (version === request && document.activeElement === input) show(result.items, result.hint);
    } catch (error) {
      if (version === request && document.activeElement === input) show([], error.message || "搜索失败，请重试");
    }
  });
  function update() {
    close();
    if (input.value.trim()) load(input.value.trim(), request);
  }
  function select(i) {
    const item = found[i];
    if (!item) return;
    input.value = name(item);
    choose(item);
    close();
  }
  input.addEventListener("input", update);
  input.addEventListener("focus", update);
  input.addEventListener("blur", close);
  menu.addEventListener("pointerdown", event => event.preventDefault());
  menu.addEventListener("click", event => {
    const option = event.target.closest("[data-option]");
    if (option) select(Number(option.dataset.option));
  });
  input.addEventListener("keydown", event => {
    if (event.key === "Escape" && !menu.hidden) {
      event.preventDefault();
      close();
    }
    if (!found.length) return;
    if (event.key === "Enter" && index >= 0) {
      event.preventDefault();
      select(index);
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    index = index === -1 ? (event.key === "ArrowDown" ? 0 : found.length - 1) :
      (index + found.length + (event.key === "ArrowDown" ? 1 : -1)) % found.length;
    const rows = $$("[data-option]", menu);
    rows.forEach((option, i) => option.setAttribute("aria-selected", String(i === index)));
    input.setAttribute("aria-activedescendant", rows[index].id);
    rows[index].scrollIntoView({block: "nearest"});
  });
  close();
  return close;
}

export function outcomeTable(outcomes, targetId) {
  if (!outcomes?.length) return empty("暂无产物");
  return `<div class="table-wrap"><table><thead><tr><th scope="col">可能产物</th><th scope="col">磨损</th><th scope="col">出货概率</th></tr></thead><tbody>
    ${outcomes.map(item => `<tr><td><div class="item-cell">${skinImage(item.skin?.image)}<span><strong>${safe(item.skin?.name ?? item.name)}</strong>${item.skin?.id === targetId && targetId ? '<small class="target-tag">目标产物</small>' : item.exterior ? `<small>${safe(item.exterior)}</small>` : ""}</span></div></td><td class="number">${safe(item.wear_text ?? wear(item.wear))}</td><td class="number">${percent(item.percent)}</td></tr>`).join("")}
  </tbody></table></div>`;
}

export function materialTable(items, mode = "steam") {
  const market = mode !== "steam";
  const header = market ? "状态" : "库存来源";
  return `<div class="table-wrap"><table><thead><tr><th scope="col">材料</th><th scope="col">磨损</th><th scope="col">${header}</th>${market ? '<th scope="col">价格</th>' : ""}</tr></thead><tbody>
    ${items.map(item => {
      const url = mode === "buff" ? https(item.url, "buff.163.com") : "";
      const label = safe(!market && item.variant === "StatTrak™" ? "StatTrak™ " + item.name : item.name);
      const location = market ? (item.paid ? "已购买" : "在售") :
        safe(item.casket_name || (item.casket_id ? `库存组件 ${item.casket_id}` : "普通库存"));
      return `<tr><td><strong>${url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>` : label}</strong>${item.asset_id && !market ? `<small class="number subline">ID ${safe(item.asset_id)}</small>` : ""}</td>
        <td class="number">${safe(wear(item.wear))}</td><td>${location}</td>${market ? `<td class="number">${money(item.price_cents)}</td>` : ""}</tr>`;
    }).join("")}</tbody></table></div>`;
}

export function resultText(result) {
  const items = result.gained_items?.map(item => `${item.name} · ${wear(item.wear)} · ID ${item.id}`);
  return items?.length ? `汰换完成，获得 ${items.join("、")}` :
    `汰换完成${result.gained_item_ids?.length ? `，新物品 ID ${result.gained_item_ids.join("、")}` : ""}`;
}

export function confirmAction(title, content, label) {
  const dialog = $("#review-dialog");
  if (dialog.open) return Promise.resolve(false);
  $("#dialog-title").textContent = title;
  $("#dialog-content").innerHTML = content;
  $("#dialog-confirm").textContent = label;
  dialog.returnValue = "cancel";
  return new Promise(resolve => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "confirm"), {once: true});
    dialog.showModal();
  });
}

export function busy(element, value) {
  element.setAttribute("aria-busy", String(value));
  if (element instanceof HTMLButtonElement) element.disabled = value;
}
