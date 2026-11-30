import {$, $$} from "./common.js";
import {initSteam, refreshGC} from "./steam.js";
import {initContract, initSpecial} from "./tradeup.js";
import {initBuff, initRecords} from "./buff.js";
import {initDatabase} from "./database.js";

const pages = {
  "/": ["special", "合成", "特殊磨损合成"],
  "/special": ["special", "合成", "特殊磨损合成"],
  "/contract": ["contract", "合成", "指定 10 合 1"],
  "/steam": ["steam", "仓库与市场", "Steam GC"],
  "/buff": ["buff", "仓库与市场", "BUFF 配料"],
  "/buff/records": ["records", "仓库与市场", "购买记录"],
  "/database": ["database", "仓库与市场", "数据库"],
};


document.addEventListener("load", event => {
  if (event.target.matches?.(".target-visual .skin-image")) event.target.classList.add("loaded");
}, {capture: true});
document.addEventListener("error", event => {
  if (event.target.matches?.(".skin-image")) event.target.hidden = true;
}, {capture: true});

initSteam();
initSpecial();
initContract();
const activate = {buff: initBuff(), records: initRecords(), database: initDatabase(), steam: () => refreshGC()};

function showPage(path, focus = false) {
  const [page, parent, title] = pages[path] ?? pages["/"];
  for (const section of $$("[data-page]")) section.hidden = section.dataset.page !== page;
  for (const link of $$("[data-page-link]")) {
    if (link.dataset.pageLink === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  $("#breadcrumb").textContent = `${parent} / ${title}`;
  document.title = `${title} · CS2 Float Master`;
  if (focus) {
    const heading = $("[data-page]:not([hidden]) h1");
    heading.tabIndex = -1;
    heading.focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
  void activate[page]?.();
}

document.addEventListener("click", event => {
  const link = event.target.closest("a[href]");
  if (!link || link.target || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const target = new URL(link.href);
  if (target.origin !== location.origin || target.hash || !Object.hasOwn(pages, target.pathname)) return;
  event.preventDefault();
  if (target.pathname !== location.pathname) {
    history.pushState({}, "", target.pathname);
    showPage(target.pathname, true);
  }
});

window.addEventListener("popstate", () => showPage(location.pathname, true));
showPage(location.pathname);
if (location.pathname !== "/steam") void refreshGC();
setInterval(() => { if (!document.hidden) void refreshGC(); }, 4000);
