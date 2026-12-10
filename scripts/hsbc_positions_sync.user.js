// ==UserScript==
// @name         HSBC HK 美股持仓一键同步到看盘工具
// @namespace    http://127.0.0.1:8000/
// @version      1.0.0
// @description  仅在用户主动点击悬浮按钮时，读取当前已打开的汇丰香港网银美股持仓表格文本，单向推送至本地 US_stock_screener 后端（不碰账号密码、不自动下单）。
// @author       US_stock_screener
// @match        https://*.hsbc.com.hk/*
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @connect      localhost
// @run-at       document-idle
// ==/UserScript==

(function () {
  'use strict';

  // 避免在嵌套 iframe 中重复挂载按钮。
  if (window.top !== window.self) return;

  const API_BASE = 'http://127.0.0.1:8000/api';
  const BTN_ID = 'us-screener-hsbc-sync-btn';
  const TOAST_ID = 'us-screener-hsbc-sync-toast';

  function showToast(text, isError) {
    let el = document.getElementById(TOAST_ID);
    if (!el) {
      el = document.createElement('div');
      el.id = TOAST_ID;
      Object.assign(el.style, {
        position: 'fixed',
        right: '20px',
        bottom: '70px',
        zIndex: '2147483647',
        maxWidth: '340px',
        padding: '10px 14px',
        borderRadius: '10px',
        fontSize: '12px',
        lineHeight: '1.5',
        color: '#f8fafc',
        boxShadow: '0 8px 24px rgba(0,0,0,0.35)',
        fontFamily: 'system-ui, -apple-system, sans-serif',
        transition: 'opacity 0.2s ease',
      });
      document.body.appendChild(el);
    }
    el.style.background = isError ? 'rgba(185, 28, 28, 0.94)' : 'rgba(15, 23, 42, 0.94)';
    el.style.border = isError ? '1px solid rgba(252,165,165,0.45)' : '1px solid rgba(56,189,248,0.45)';
    el.textContent = text;
    el.style.opacity = '1';
    clearTimeout(el._hideTimer);
    el._hideTimer = setTimeout(() => {
      el.style.opacity = '0';
    }, 4500);
  }

  function postJson(path, body) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: 'POST',
        url: `${API_BASE}${path}`,
        headers: { 'Content-Type': 'application/json' },
        data: JSON.stringify(body),
        timeout: 8000,
        onload: (res) => {
          try {
            const data = JSON.parse(res.responseText || '{}');
            if (res.status >= 200 && res.status < 300) {
              resolve(data);
            } else {
              reject(new Error(data.detail || `本地服务返回错误 (${res.status})`));
            }
          } catch {
            reject(new Error(`无法解析本地服务响应 (${res.status})`));
          }
        },
        onerror: () => reject(new Error('连接失败：请确认本地看盘后端 (127.0.0.1:8000) 已启动')),
        ontimeout: () => reject(new Error('连接本地看盘服务超时')),
      });
    });
  }

  /**
   * 优先提取包含持仓表头关键词的表格区域文本；若汇丰改版为 div 列表则回退读取页面正文文本。
   */
  function extractHoldingsText() {
    const keywords = ['未變現賺/蝕', '未变现赚/蚀', '股票編號', '股票编号', 'Unrealised', 'Quantity'];
    const tables = Array.from(document.querySelectorAll('table, [role="table"]'));
    for (const table of tables) {
      const text = (table.innerText || '').trim();
      if (text && keywords.some((kw) => text.includes(kw))) {
        return text;
      }
    }
    return (document.body?.innerText || '').trim();
  }

  async function syncNow(button) {
    const rawText = extractHoldingsText();
    if (!rawText) {
      showToast('当前页面未读取到文本，请先打开汇丰美股持仓页。', true);
      return;
    }

    const oldLabel = button.textContent;
    button.disabled = true;
    button.textContent = '同步中…';
    try {
      const parsed = await postJson('/positions/parse-hsbc', { raw_text: rawText });
      const items = Array.isArray(parsed.items) ? parsed.items : [];
      if (!items.length) {
        showToast('未识别到美股持仓，请确认当前处于汇丰「持仓」列表页。', true);
        return;
      }

      const payload = {
        positions: items.map((item) => ({
          symbol: item.symbol,
          shares: item.shares,
          available_shares: item.available_shares,
          avg_cost: item.avg_cost,
          source: 'hsbc_sync',
          note: '',
        })),
        replace_all: true,
        auto_watch: true,
      };
      const synced = await postJson('/positions/sync', payload);
      const codes = (synced.positions || []).map((p) => p.symbol).join(', ');
      showToast(`已同步 ${synced.synced} 只持仓：${codes}`, false);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '同步失败，请检查本地看盘服务', true);
    } finally {
      button.disabled = false;
      button.textContent = oldLabel;
    }
  }

  function mountButton() {
    if (document.getElementById(BTN_ID) || !document.body) return;
    const btn = document.createElement('button');
    btn.id = BTN_ID;
    btn.type = 'button';
    btn.textContent = '同步持仓到看盘';
    Object.assign(btn.style, {
      position: 'fixed',
      right: '20px',
      bottom: '20px',
      zIndex: '2147483647',
      padding: '10px 16px',
      borderRadius: '999px',
      border: '1px solid rgba(56, 189, 248, 0.55)',
      background: 'linear-gradient(135deg, #0f172a, #1e293b)',
      color: '#e0f2fe',
      fontSize: '12px',
      fontWeight: '600',
      cursor: 'pointer',
      boxShadow: '0 6px 20px rgba(0, 0, 0, 0.35)',
      fontFamily: 'system-ui, -apple-system, sans-serif',
    });
    btn.addEventListener('click', () => {
      void syncNow(btn);
    });
    document.body.appendChild(btn);
  }

  mountButton();
  // 汇丰为单页应用，监听 DOM 重绘确保按钮不会丢失。
  const observer = new MutationObserver(() => mountButton());
  observer.observe(document.documentElement, { childList: true, subtree: true });
})();
