// ==UserScript==
// @name         BUFF 批量图片解析
// @namespace    local.float.tools
// @version      2.0.1
// @description  逐页快速点击 Steam 库存中的“图片解析”，到最后一页自动停止。
// @match        https://buff.163.com/market/steam_inventory*
// @include      https://buff.163.com/market/steam_inventory*
// @run-at       document-idle
// @grant        none
// @noframes
// ==/UserScript==

(function () {
    'use strict';

    const CONFIG = {
        clickDelayMinMs: 250,
        clickDelayMaxMs: 450,
        requestTimeoutMs: 30000,
        pageTimeoutMs: 30000,
        pageDelayMs: 2000,
    };

    const state = {
        running: false,
        worker: null,
        finished: false,
        clickedAssetIds: new Set(),
        clicked: 0,
        timedOut: 0,
    };

    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

    function randomDelay(min, max) {
        return Math.floor(min + Math.random() * (max - min + 1));
    }

    function currentPage() {
        const match = location.hash.match(/(?:^|[#&])page_num=(\d+)/);
        if (match) {
            return Number.parseInt(match[1], 10);
        }

        const current = document.querySelector('.pager .current');
        const page = Number.parseInt(current?.textContent?.trim() || '', 10);
        return Number.isFinite(page) ? page : 1;
    }

    function pageSignature() {
        return Array.from(document.querySelectorAll('#j_list_card > ul > li'))
            .map((card, index) => {
                const assetId = card.getAttribute('data-assetid')
                    || card.querySelector('[data-assetid]')
                        ?.getAttribute('data-assetid');
                return assetId || `item-${index}-${card.textContent?.slice(0, 40)}`;
            })
            .slice(0, 20)
            .join('|');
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

    function findNextParseButton() {
        const buttons = document.querySelectorAll(
            '#j_list_card .csgo-inspect[data-assetid]:not(.csgo-inspect-retry)'
        );

        return Array.from(buttons).find((button) => {
            const assetId = button.getAttribute('data-assetid');
            return assetId
                && !state.clickedAssetIds.has(assetId)
                && isVisible(button);
        }) || null;
    }

    function findNextPageButton() {
        const expectedPage = currentPage() + 1;
        const candidates = document.querySelectorAll(
            '.pager a.page-link.next[href*="page_num="]'
        );

        return Array.from(candidates).find((link) => {
            if (!isVisible(link)) {
                return false;
            }
            const match = (link.getAttribute('href') || '')
                .match(/page_num=(\d+)/);
            return match
                && Number.parseInt(match[1], 10) === expectedPage;
        }) || null;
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
        const status = document.querySelector('#buff-parser-status');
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
        const toggle = document.querySelector('#buff-parser-toggle');
        const stats = document.querySelector('#buff-parser-stats');
        if (!toggle || !stats) {
            return;
        }

        toggle.textContent = state.running
            ? '暂停'
            : (state.finished ? '重新解析' : '开始解析');
        stats.textContent =
            `页码 ${currentPage()}｜已点击 ${state.clicked}` +
            `｜超时 ${state.timedOut}`;
    }

    async function clickOne(button) {
        const assetId = button.getAttribute('data-assetid');
        state.clickedAssetIds.add(assetId);
        state.clicked += 1;

        setStatus(`正在解析：${assetId}`);
        refreshPanel();
        button.click();

        const finished = await waitUntil(
            () => !button.isConnected
                || !button.classList.contains('insepect_loading'),
            CONFIG.requestTimeoutMs
        );

        if (!state.running) {
            return;
        }

        if (!finished) {
            state.timedOut += 1;
            setStatus(`物品 ${assetId} 超时，跳过并继续。`, 'warning');
            refreshPanel();
            await sleep(1000);
            return;
        }

        await sleep(
            randomDelay(CONFIG.clickDelayMinMs, CONFIG.clickDelayMaxMs)
        );
    }

    async function goToNextPage(nextButton) {
        const oldPage = currentPage();
        const oldSignature = pageSignature();
        setStatus(`第 ${oldPage} 页完成，正在翻页……`);
        nextButton.click();

        const changed = await waitUntil(
            () => currentPage() !== oldPage
                && pageSignature() !== oldSignature,
            CONFIG.pageTimeoutMs
        );

        if (!state.running) {
            return false;
        }

        if (!changed) {
            state.running = false;
            setStatus('翻页超时，已暂停。', 'error');
            refreshPanel();
            return false;
        }

        refreshPanel();
        await sleep(CONFIG.pageDelayMs);
        return true;
    }

    async function run() {
        setStatus(`从第 ${currentPage()} 页开始快速解析。`);
        refreshPanel();

        while (state.running) {
            const button = findNextParseButton();
            if (button) {
                await clickOne(button);
                continue;
            }

            const nextButton = findNextPageButton();
            if (!nextButton) {
                state.running = false;
                state.finished = true;
                setStatus(
                    `解析完成，共点击 ${state.clicked} 个。` +
                    '请刷新页面后使用“名称磨损采集”脚本。',
                    'success'
                );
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

    function reset() {
        state.finished = false;
        state.clickedAssetIds.clear();
        state.clicked = 0;
        state.timedOut = 0;
    }

    function ensureWorker() {
        if (state.worker) {
            return;
        }
        state.worker = run()
            .catch((error) => {
                console.error('[BUFF 批量图片解析]', error);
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
            document.querySelector('#buff-parser-panel')
            || !document.head
            || !document.body
        ) {
            return;
        }

        const panel = document.createElement('section');
        panel.id = 'buff-parser-panel';
        panel.innerHTML = `
            <div class="buff-tool-title">BUFF 图片解析</div>
            <div id="buff-parser-status">请从第 1 页开始。</div>
            <div id="buff-parser-stats">页码 1｜已点击 0｜超时 0</div>
            <button id="buff-parser-toggle" type="button">开始解析</button>
        `;

        const style = document.createElement('style');
        style.textContent = `
            #buff-parser-panel {
                position: fixed;
                right: 18px;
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
            #buff-parser-panel .buff-tool-title {
                margin-bottom: 7px;
                font-size: 15px;
                font-weight: 700;
            }
            #buff-parser-status {
                min-height: 40px;
                color: #d7e3ff;
                word-break: break-word;
            }
            #buff-parser-stats {
                margin: 8px 0 10px;
                color: #b7c0cf;
            }
            #buff-parser-toggle {
                width: 100%;
                padding: 8px 12px;
                border: 0;
                border-radius: 6px;
                background: #e7b850;
                color: #171717;
                cursor: pointer;
                font-weight: 700;
            }
        `;

        document.head.appendChild(style);
        document.body.appendChild(panel);

        document
            .querySelector('#buff-parser-toggle')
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
        console.info('[BUFF 批量图片解析] v2.0.1 已加载。');
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initialize, {
            once: true,
        });
    } else {
        initialize();
    }
})();
