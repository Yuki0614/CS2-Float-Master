// ==UserScript==
// @name         BUFF 采集名称和磨损
// @namespace    local.float.tools
// @version      1.1.0
// @description  刷新库存、返回第一页，快速逐页采集饰品名称和磨损并复制。
// @match        https://buff.163.com/market/steam_inventory*
// @include      https://buff.163.com/market/steam_inventory*
// @run-at       document-idle
// @grant        GM_setClipboard
// @noframes
// ==/UserScript==

(function () {
    'use strict';

    const CONFIG = {
        pageTimeoutMs: 30000,
        pageDelayMs: 300,
    };

    const state = {
        running: false,
        worker: null,
        finished: false,
        phase: 'idle',
        items: new Map(),
    };

    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

    function currentPage() {
        const match = location.hash.match(/(?:^|[#&])page_num=(\d+)/);
        if (match) {
            return Number.parseInt(match[1], 10);
        }

        const current = document.querySelector('.pager .current');
        const page = Number.parseInt(current?.textContent?.trim() || '', 10);
        return Number.isFinite(page) ? page : 1;
    }

    function isVisible(element) {
        if (!element?.isConnected) {
            return false;
        }
        const style = getComputedStyle(element);
        return style.display !== 'none'
            && style.visibility !== 'hidden'
            && element.getClientRects().length > 0;
    }

    function findPageButton(pageNumber) {
        const links = document.querySelectorAll(
            '.pager a.page-link[href*="page_num="]'
        );
        return Array.from(links).find((link) => {
            if (!isVisible(link)) {
                return false;
            }
            const match = (link.getAttribute('href') || '')
                .match(/page_num=(\d+)/);
            return match
                && Number.parseInt(match[1], 10) === pageNumber;
        }) || null;
    }

    function findNextPageButton() {
        const expectedPage = currentPage() + 1;
        const links = document.querySelectorAll(
            '.pager a.page-link.next[href*="page_num="]'
        );
        return Array.from(links).find((link) => {
            if (!isVisible(link)) {
                return false;
            }
            const match = (link.getAttribute('href') || '')
                .match(/page_num=(\d+)/);
            return match
                && Number.parseInt(match[1], 10) === expectedPage;
        }) || null;
    }

    function normalizeText(value) {
        return String(value || '').replace(/\s+/g, ' ').trim();
    }

    function containsNameSeparator(value) {
        return /[|丨]/u.test(value);
    }

    function parseNameCandidate(value) {
        let text = normalizeText(value);
        if (!containsNameSeparator(text)) {
            return '';
        }

        text = text
            .replace(
                /^.*?磨损\s*[:：]?\s*(?:0|1)(?:\.\d+)?\s*/u,
                ''
            )
            .replace(/\s*[¥￥]\s*\d+(?:\.\d+)?[\s\S]*$/u, '')
            .replace(/^(?:备注|检视|图片解析)\s*/u, '')
            .trim();

        return containsNameSeparator(text) ? text : '';
    }

    function extractName(card) {
        for (const element of card.querySelectorAll('[title]')) {
            const title = parseNameCandidate(element.getAttribute('title'));
            if (title) {
                return title;
            }
        }

        for (const element of card.querySelectorAll(
            'h3, h4, .name, .item-name, .market_hash_name, p'
        )) {
            const text = parseNameCandidate(element.textContent);
            if (text) {
                return text;
            }
        }

        const lineName = String(card.innerText || '')
            .split(/\r?\n/)
            .map(parseNameCandidate)
            .find(Boolean);
        if (lineName) {
            return lineName;
        }

        return parseNameCandidate(card.innerText || card.textContent);
    }

    function extractWear(card) {
        const text = normalizeText(card.innerText || card.textContent);
        const match = text.match(
            /磨损\s*[:：]?\s*((?:0|1)(?:\.\d+)?)/u
        );
        return match ? match[1] : '';
    }

    function extractRow(card, index) {
        const assetId = card.getAttribute('data-assetid')
            || card.querySelector('[data-assetid]')
                ?.getAttribute('data-assetid')
            || '';
        const name = extractName(card);
        if (!name) {
            return null;
        }
        return {
            key: assetId || `${currentPage()}-${index}-${name}`,
            name,
            wear: extractWear(card),
        };
    }

    function getInventoryCards() {
        const root = document.querySelector('#j_list_card');
        if (!root) {
            return [];
        }

        const selectors = [
            ':scope > ul > li',
            ':scope > li',
            ':scope ul > li',
            'li',
        ];
        const cards = [];
        const seen = new Set();

        for (const selector of selectors) {
            for (const element of root.querySelectorAll(selector)) {
                if (seen.has(element)) {
                    continue;
                }
                const text = normalizeText(
                    element.innerText || element.textContent
                );
                if (
                    text.includes('磨损')
                    || containsNameSeparator(text)
                    || element.querySelector('[data-assetid]')
                ) {
                    seen.add(element);
                    cards.push(element);
                }
            }
            if (cards.length) {
                break;
            }
        }

        return cards;
    }

    function extractRowsFromPageText() {
        const root = document.querySelector('#j_list_card');
        if (!root) {
            return [];
        }

        const rawText = String(root.innerText || root.textContent || '');
        const lines = rawText
            .split(/\r?\n/)
            .map(normalizeText)
            .filter(Boolean);
        const names = lines
            .map(parseNameCandidate)
            .filter(Boolean);
        const wears = Array.from(
            rawText.matchAll(/磨损\s*[:：]?\s*((?:0|1)(?:\.\d+)?)/gu),
            (match) => match[1]
        );

        return names.map((name, index) => ({
            key: `fallback-${currentPage()}-${index}-${name}`,
            name,
            wear: wears[index] || '',
        }));
    }

    function collectCurrentPage() {
        let rows = getInventoryCards()
            .map(extractRow)
            .filter(Boolean);

        if (!rows.length) {
            rows = extractRowsFromPageText();
        }

        for (const row of rows) {
            const oldRow = state.items.get(row.key);
            if (!oldRow || row.wear || !oldRow.wear) {
                state.items.set(row.key, row);
            }
        }
        refreshPanel();
        return rows;
    }

    function rowsToTsv(rows) {
        const clean = (value) => String(value || '')
            .replace(/[\t\r\n]+/g, ' ')
            .trim();
        return [
            '名称\t磨损',
            ...rows.map((row) => `${clean(row.name)}\t${clean(row.wear)}`),
        ].join('\n');
    }

    function copyRows(rows, label) {
        if (!rows.length) {
            setStatus(`${label}没有识别到数据。`, 'warning');
            return;
        }
        GM_setClipboard(rowsToTsv(rows), 'text');
        const missing = rows.filter((row) => !row.wear).length;
        setStatus(
            `已复制${label} ${rows.length} 条` +
            (missing ? `，${missing} 条尚无磨损。` : '。'),
            missing ? 'warning' : 'success'
        );
    }

    async function waitUntil(predicate, timeoutMs) {
        const deadline = Date.now() + timeoutMs;
        while (state.running && Date.now() < deadline) {
            if (predicate()) {
                return true;
            }
            await sleep(150);
        }
        return false;
    }

    function setStatus(message, tone = 'normal') {
        const status = document.querySelector('#buff-collector-status');
        if (!status) {
            return;
        }
        const colors = {
            normal: '#d7e3ff',
            success: '#8ee39b',
            warning: '#ffd166',
            error: '#ff8f8f',
        };
        status.style.color = colors[tone] || colors.normal;
        status.textContent = message;
    }

    function refreshPanel() {
        const toggle = document.querySelector('#buff-collector-toggle');
        const stats = document.querySelector('#buff-collector-stats');
        if (!toggle || !stats) {
            return;
        }
        const labels = {
            idle: '待机',
            refreshing: '刷新',
            collecting: '采集',
            finished: '完成',
        };
        toggle.textContent = state.running
            ? '暂停'
            : (state.finished ? '重新采集' : '刷新并采集全部');
        stats.textContent =
            `${labels[state.phase] || state.phase}` +
            `｜页码 ${currentPage()}｜已采集 ${state.items.size}`;
    }

    async function refreshAndGoToFirstPage() {
        state.phase = 'refreshing';
        state.items.clear();
        refreshPanel();

        const refreshButton = document.querySelector('#refresh');
        if (!isVisible(refreshButton)) {
            state.running = false;
            setStatus('找不到 BUFF 的“刷新”按钮。', 'error');
            refreshPanel();
            return false;
        }

        const oldList = document.querySelector('#j_list_card > ul');
        setStatus('正在刷新库存以读取最新磨损……');
        refreshButton.click();

        const refreshed = await waitUntil(() => {
            const list = document.querySelector('#j_list_card > ul');
            return list && list !== oldList;
        }, CONFIG.pageTimeoutMs);

        if (!state.running) {
            return false;
        }
        if (!refreshed) {
            state.running = false;
            setStatus('刷新等待超时。', 'error');
            refreshPanel();
            return false;
        }

        if (currentPage() !== 1) {
            const pageOne = findPageButton(1);
            if (!pageOne) {
                state.running = false;
                setStatus('找不到第 1 页按钮。', 'error');
                refreshPanel();
                return false;
            }

            const refreshedList = document.querySelector('#j_list_card > ul');
            setStatus('刷新完成，正在返回第 1 页……');
            pageOne.click();

            const returned = await waitUntil(() => {
                const list = document.querySelector('#j_list_card > ul');
                return currentPage() === 1
                    && list
                    && list !== refreshedList;
            }, CONFIG.pageTimeoutMs);

            if (!state.running) {
                return false;
            }
            if (!returned) {
                state.running = false;
                setStatus('返回第 1 页超时。', 'error');
                refreshPanel();
                return false;
            }
        }

        await sleep(CONFIG.pageDelayMs);
        return true;
    }

    async function goToNextPage(nextButton) {
        const oldPage = currentPage();
        const oldList = document.querySelector('#j_list_card > ul');
        nextButton.click();

        const changed = await waitUntil(() => {
            const list = document.querySelector('#j_list_card > ul');
            return currentPage() !== oldPage
                && list
                && list !== oldList;
        }, CONFIG.pageTimeoutMs);

        if (!state.running) {
            return false;
        }
        if (!changed) {
            state.running = false;
            setStatus('采集翻页超时。', 'error');
            refreshPanel();
            return false;
        }

        await sleep(CONFIG.pageDelayMs);
        return true;
    }

    async function collectAllPages() {
        state.phase = 'collecting';
        refreshPanel();

        while (state.running) {
            const rows = collectCurrentPage();
            const withWear = rows.filter((row) => row.wear).length;
            setStatus(
                `第 ${currentPage()} 页：采集 ${rows.length} 条，` +
                `${withWear} 条已有磨损。`
            );

            const nextButton = findNextPageButton();
            if (!nextButton) {
                state.running = false;
                state.finished = true;
                state.phase = 'finished';
                copyRows(Array.from(state.items.values()), '全部库存');
                refreshPanel();
                return;
            }

            if (!await goToNextPage(nextButton)) {
                return;
            }
        }

        setStatus('已暂停；再次点击可继续。', 'warning');
        refreshPanel();
    }

    async function run() {
        if (state.phase === 'collecting') {
            await collectAllPages();
            return;
        }

        const ready = await refreshAndGoToFirstPage();
        if (ready) {
            await collectAllPages();
        }
    }

    function reset() {
        state.finished = false;
        state.phase = 'idle';
        state.items.clear();
    }

    function ensureWorker() {
        if (state.worker) {
            return;
        }
        state.worker = run()
            .catch((error) => {
                console.error('[BUFF 名称磨损采集]', error);
                state.running = false;
                setStatus(`脚本异常：${error.message}`, 'error');
                refreshPanel();
            })
            .finally(() => {
                state.worker = null;
            });
    }

    function createPanel() {
        if (
            document.querySelector('#buff-collector-panel')
            || !document.head
            || !document.body
        ) {
            return;
        }

        const panel = document.createElement('section');
        panel.id = 'buff-collector-panel';
        panel.innerHTML = `
            <div class="buff-tool-title">BUFF 名称磨损采集</div>
            <div id="buff-collector-status">
                图片解析完成后，点击下方按钮。
            </div>
            <div id="buff-collector-stats">待机｜页码 1｜已采集 0</div>
            <button id="buff-collector-toggle" type="button">
                刷新并采集全部
            </button>
            <div class="buff-copy-row">
                <button id="buff-copy-current" type="button">复制当前页</button>
                <button id="buff-copy-all" type="button">复制已采集</button>
            </div>
        `;

        const style = document.createElement('style');
        style.textContent = `
            #buff-collector-panel {
                position: fixed;
                right: 326px;
                bottom: 18px;
                z-index: 2147483647;
                box-sizing: border-box;
                width: 290px;
                padding: 14px;
                border: 1px solid rgba(255, 255, 255, .18);
                border-radius: 10px;
                background: rgba(24, 29, 38, .96);
                box-shadow: 0 8px 30px rgba(0, 0, 0, .35);
                color: #fff;
                font: 13px/1.5 -apple-system, BlinkMacSystemFont,
                    "Segoe UI", "Microsoft YaHei", sans-serif;
            }
            #buff-collector-panel .buff-tool-title {
                margin-bottom: 7px;
                font-size: 15px;
                font-weight: 700;
            }
            #buff-collector-status {
                min-height: 40px;
                color: #d7e3ff;
                word-break: break-word;
            }
            #buff-collector-stats {
                margin: 8px 0 10px;
                color: #b7c0cf;
            }
            #buff-collector-toggle {
                width: 100%;
                padding: 8px 12px;
                border: 0;
                border-radius: 6px;
                background: #67c587;
                color: #122018;
                cursor: pointer;
                font-weight: 700;
            }
            #buff-collector-panel .buff-copy-row {
                display: flex;
                gap: 8px;
                margin-top: 8px;
            }
            #buff-collector-panel .buff-copy-row button {
                flex: 1;
                padding: 7px 6px;
                border: 1px solid rgba(255, 255, 255, .2);
                border-radius: 6px;
                background: #3b4658;
                color: #fff;
                cursor: pointer;
                font-weight: 600;
            }
        `;

        document.head.appendChild(style);
        document.body.appendChild(panel);

        document
            .querySelector('#buff-collector-toggle')
            .addEventListener('click', () => {
                if (state.running) {
                    state.running = false;
                    refreshPanel();
                    return;
                }
                if (state.finished) {
                    reset();
                }
                state.running = true;
                refreshPanel();
                ensureWorker();
            });

        document
            .querySelector('#buff-copy-current')
            .addEventListener('click', () => {
                copyRows(collectCurrentPage(), '当前页');
            });

        document
            .querySelector('#buff-copy-all')
            .addEventListener('click', () => {
                collectCurrentPage();
                copyRows(Array.from(state.items.values()), '已采集数据');
            });

        refreshPanel();
    }

    function initialize() {
        if (location.pathname !== '/market/steam_inventory') {
            return;
        }

        createPanel();
        const observer = new MutationObserver(createPanel);
        observer.observe(document.documentElement, {
            childList: true,
            subtree: true,
        });
        console.info('[BUFF 名称磨损采集] v1.1.0 已加载。');
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initialize, {
            once: true,
        });
    } else {
        initialize();
    }
})();
