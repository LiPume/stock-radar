(function () {
  const THEME_KEY = 'stock-radar-quickstart-theme';
  const PROD_API = 'https://8.217.211.34/api/v1';
  const API_BASE =
    window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost'
      ? '/api/v1'
      : PROD_API;

  const root = document.documentElement;
  let lastResult = null;
  function applyTheme(t) {
    root.setAttribute('data-theme', t);
    const b = document.getElementById('themeToggle');
    if (b) b.textContent = t === 'dark' ? '☀' : '☾';
    if (lastResult) drawCharts();
  }
  let savedTheme = null;
  try { savedTheme = localStorage.getItem(THEME_KEY); } catch {}
  applyTheme(savedTheme || (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
  document.getElementById('themeToggle')?.addEventListener('click', () => {
    const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem(THEME_KEY, next); } catch {}
    applyTheme(next);
  });

  // Smart Exit vs Enter button
  const isStandalone =
    (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
    Boolean(window.navigator && window.navigator.standalone);
  const fromApp =
    isStandalone ||
    new URLSearchParams(window.location.search).get('from') === 'app' ||
    Boolean(document.referrer && document.referrer.includes('/stock-radar/') && !document.referrer.includes('/backtest'));
  if (fromApp) {
    const btn = document.getElementById('topExitBtn');
    if (btn) btn.textContent = '退出';
  }

  // Preset rule definitions matching backend RULE_PRESETS + empirical variants
  const STRATEGY_PRESETS = {
    '77': {
      buy_tiers: [
        { drop_gte: 8.0, add_min: 2.0, add_max: 2.0 },
        { drop_gte: 6.0, add_min: 1.5, add_max: 2.0 },
        { drop_gte: 4.0, add_min: 1.0, add_max: 1.0 },
        { drop_gte: 3.0, add_min: 0.5, add_max: 1.0 },
      ],
      sell_tiers: [
        { rise_gte: 8.0, mode: 'FRACTION', value: 0.5, label: '减仓 1/2' },
        { rise_gte: 5.0, mode: 'FRACTION', value: 0.3333, label: '减仓 1/3' },
        { rise_gte: 4.0, mode: 'FRACTION', value: 0.25, label: '减仓 1/4' },
        { rise_gte: 2.0, mode: 'LAYER', value: 1.0, label: '手动减仓 1 层' },
      ],
      mild_dip_layers: 0.25,
    },
    '77_let_run': {
      buy_tiers: [
        { drop_gte: 8.0, add_min: 2.0, add_max: 2.0 },
        { drop_gte: 6.0, add_min: 1.5, add_max: 2.0 },
        { drop_gte: 4.0, add_min: 1.0, add_max: 1.0 },
        { drop_gte: 3.0, add_min: 0.5, add_max: 1.0 },
      ],
      sell_tiers: [
        { rise_gte: 8.0, mode: 'FRACTION', value: 0.5, label: '减仓 1/2' },
        { rise_gte: 5.0, mode: 'FRACTION', value: 0.3333, label: '减仓 1/3' },
        { rise_gte: 4.0, mode: 'FRACTION', value: 0.25, label: '减仓 1/4' },
      ],
      mild_dip_layers: 0.25,
    },
    deep_swing_25: {
      buy_tiers: [
        { drop_gte: 8.0, add_min: 2.0, add_max: 2.0 },
        { drop_gte: 6.0, add_min: 1.5, add_max: 2.0 },
        { drop_gte: 4.0, add_min: 1.0, add_max: 1.0 },
      ],
      sell_tiers: [],
      mild_dip_layers: 0.0,
    },
    trailing_8: {
      buy_tiers: [
        { drop_gte: 8.0, add_min: 2.0, add_max: 2.0 },
        { drop_gte: 6.0, add_min: 1.5, add_max: 2.0 },
        { drop_gte: 4.0, add_min: 1.0, add_max: 1.0 },
        { drop_gte: 3.0, add_min: 0.5, add_max: 1.0 },
      ],
      sell_tiers: [
        { rise_gte: 8.0, mode: 'FRACTION', value: 0.5, label: '减仓 1/2' },
        { rise_gte: 5.0, mode: 'FRACTION', value: 0.3333, label: '减仓 1/3' },
        { rise_gte: 4.0, mode: 'FRACTION', value: 0.25, label: '减仓 1/4' },
      ],
      mild_dip_layers: 0.25,
    },
    '77_sym2': {
      buy_tiers: [
        { drop_gte: 8.0, add_min: 2.0, add_max: 2.0 },
        { drop_gte: 6.0, add_min: 1.5, add_max: 2.0 },
        { drop_gte: 4.0, add_min: 1.0, add_max: 1.0 },
        { drop_gte: 3.0, add_min: 0.5, add_max: 1.0 },
        { drop_gte: 2.0, add_min: 0.5, add_max: 0.5 },
      ],
      sell_tiers: [
        { rise_gte: 8.0, mode: 'FRACTION', value: 0.5, label: '减仓 1/2' },
        { rise_gte: 5.0, mode: 'FRACTION', value: 0.3333, label: '减仓 1/3' },
        { rise_gte: 4.0, mode: 'FRACTION', value: 0.25, label: '减仓 1/4' },
        { rise_gte: 2.0, mode: 'LAYER', value: 1.0, label: '手动减仓 1 层' },
      ],
      mild_dip_layers: 0.25,
    },
    grid: {
      buy_tiers: [
        { drop_gte: 6.0, add_min: 2.0, add_max: 2.0 },
        { drop_gte: 4.0, add_min: 1.5, add_max: 1.5 },
        { drop_gte: 2.0, add_min: 1.0, add_max: 1.0 },
      ],
      sell_tiers: [
        { rise_gte: 6.0, mode: 'LAYER', value: 2.0, label: '减仓 2 层' },
        { rise_gte: 4.0, mode: 'LAYER', value: 1.5, label: '减仓 1.5 层' },
        { rise_gte: 2.0, mode: 'LAYER', value: 1.0, label: '减仓 1 层' },
      ],
      mild_dip_layers: 0.0,
    },
    conservative: {
      buy_tiers: [
        { drop_gte: 7.0, add_min: 1.5, add_max: 1.5 },
        { drop_gte: 5.0, add_min: 1.0, add_max: 1.0 },
        { drop_gte: 3.5, add_min: 0.5, add_max: 0.5 },
      ],
      sell_tiers: [
        { rise_gte: 6.0, mode: 'FRACTION', value: 0.5, label: '减仓 1/2' },
        { rise_gte: 3.5, mode: 'FRACTION', value: 0.3333, label: '减仓 1/3' },
        { rise_gte: 1.8, mode: 'LAYER', value: 1.0, label: '减仓 1 层' },
      ],
      mild_dip_layers: 0.0,
    },
  };

  function defaultPools() {
    return [
      { name: '机器人(易方达C)', code: '020973', asset_type: 'OFF_FUND', share_class: 'C', lock_mode: 'auto', budget: 4000 },
      { name: '恒生科技(华夏C)', code: '013403', asset_type: 'OFF_FUND', share_class: 'C', lock_mode: 'auto', budget: 2000 },
      { name: '软件服务(嘉实C)', code: '012620', asset_type: 'OFF_FUND', share_class: 'C', lock_mode: 'auto', budget: 2000 },
    ];
  }

  let pools = defaultPools();
  let currentPreset = '77';
  let buyTiers = JSON.parse(JSON.stringify(STRATEGY_PRESETS['77'].buy_tiers));
  let sellTiers = JSON.parse(JSON.stringify(STRATEGY_PRESETS['77'].sell_tiers));
  let activePoolIdx = -1; // -1 = portfolio view; >=0 = specific pool index
  const visibleSeries = { equity: true, bh_full: true, dca: true, bh_same: true };

  // Formatters
  function fmtMoney(v, signed = false) {
    const n = Number(v || 0);
    const s = Math.abs(n).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (signed) return (n > 0 ? '+¥' : n < 0 ? '-¥' : '¥') + s;
    return (n < 0 ? '-¥' : '¥') + s;
  }
  function fmtPct(v, signed = true) {
    const n = Number(v || 0);
    const prefix = signed && n > 0 ? '+' : '';
    return prefix + n.toFixed(2) + '%';
  }
  function pnlCls(v) {
    return v > 0.005 ? 'up' : v < -0.005 ? 'down' : '';
  }

  function todayStr() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  // Initialize endDate to today (works cleanly across system/real dates)
  const endEl = document.getElementById('endDate');
  const startEl = document.getElementById('startDate');
  if (endEl) endEl.value = todayStr();

  // Date quick presets
  document.querySelectorAll('#datePresets .chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#datePresets .chip').forEach((b) => b.classList.toggle('active', b === btn));
      const r = btn.getAttribute('data-range');
      const now = new Date();
      const tStr = todayStr();
      if (r === '2025-now') {
        startEl.value = '2025-01-01';
        endEl.value = tStr;
      } else if (r === '2025') {
        startEl.value = '2025-01-01';
        endEl.value = '2025-12-31';
      } else if (r === '2026') {
        startEl.value = '2026-01-01';
        endEl.value = tStr;
      } else if (r === '1y') {
        const prev = new Date(now.getTime() - 365 * 86400000);
        startEl.value = prev.toISOString().slice(0, 10);
        endEl.value = tStr;
      } else if (r === '3y') {
        const prev = new Date(now.getTime() - 3 * 365 * 86400000);
        startEl.value = prev.toISOString().slice(0, 10);
        endEl.value = tStr;
      }
      void runBacktest();
    });
  });

  // Render editable pool list
  function renderPoolEditor() {
    const wrap = document.getElementById('poolList');
    const total = pools.reduce((acc, p) => acc + (Number(p.budget) || 0), 0);
    document.getElementById('totalBudgetLabel').textContent = '¥' + Math.round(total).toLocaleString('zh-CN');
    wrap.innerHTML = '';
    pools.forEach((p, idx) => {
      const card = document.createElement('div');
      card.className = 'poolRowCard';
      card.innerHTML = `
        <div class="poolRowTop">
          <div class="poolRowName" title="${p.name}">${p.name}<span class="poolRowCode">${p.code}</span></div>
          <button type="button" class="delBtn" data-del="${idx}" title="移除该标的">移除</button>
        </div>
        <div class="poolRowInputs">
          <label class="fieldLabel">预算(元)<input type="number" min="100" step="100" value="${p.budget}" data-budget="${idx}" /></label>
          <label class="fieldLabel">类型
            <select data-atype="${idx}">
              <option value="OFF_FUND" ${p.asset_type === 'OFF_FUND' ? 'selected' : ''}>场外基金</option>
              <option value="ETF" ${p.asset_type === 'ETF' ? 'selected' : ''}>场内ETF</option>
              <option value="A_STOCK" ${p.asset_type === 'A_STOCK' ? 'selected' : ''}>A股</option>
              <option value="HK_STOCK" ${p.asset_type === 'HK_STOCK' ? 'selected' : ''}>港股</option>
            </select>
          </label>
          <label class="fieldLabel">锁定期
            <select data-lock="${idx}">
              <option value="auto" ${(p.lock_mode || 'auto') === 'auto' ? 'selected' : ''}>自动0费</option>
              <option value="7" ${p.lock_mode === '7' ? 'selected' : ''}>强制7天</option>
              <option value="30" ${p.lock_mode === '30' ? 'selected' : ''}>强制30天</option>
              <option value="0" ${p.lock_mode === '0' ? 'selected' : ''}>无锁0天</option>
            </select>
          </label>
        </div>
      `;
      wrap.appendChild(card);
    });

    wrap.querySelectorAll('[data-del]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (pools.length <= 1) return showError('至少需要保留 1 个基金或标的');
        pools.splice(Number(btn.getAttribute('data-del')), 1);
        renderPoolEditor();
      });
    });
    wrap.querySelectorAll('[data-budget]').forEach((inp) => {
      inp.addEventListener('input', () => {
        const i = Number(inp.getAttribute('data-budget'));
        pools[i].budget = Math.max(100, Number(inp.value) || 0);
        const totalNow = pools.reduce((acc, p) => acc + (Number(p.budget) || 0), 0);
        document.getElementById('totalBudgetLabel').textContent = '¥' + Math.round(totalNow).toLocaleString('zh-CN');
      });
    });
    wrap.querySelectorAll('[data-atype]').forEach((sel) => {
      sel.addEventListener('change', () => {
        const i = Number(sel.getAttribute('data-atype'));
        pools[i].asset_type = sel.value;
        if (sel.value !== 'OFF_FUND') {
          pools[i].share_class = 'ETF';
          pools[i].lock_mode = '0';
        } else {
          pools[i].lock_mode = 'auto';
        }
        renderPoolEditor();
      });
    });
    wrap.querySelectorAll('[data-lock]').forEach((sel) => {
      sel.addEventListener('change', () => {
        pools[Number(sel.getAttribute('data-lock'))].lock_mode = sel.value;
      });
    });
  }

  document.getElementById('resetDefaultBtn')?.addEventListener('click', () => {
    pools = defaultPools();
    renderPoolEditor();
    void runBacktest();
  });

  // Asset Lookup
  const searchInput = document.getElementById('assetQuery');
  const searchBtn = document.getElementById('searchBtn');
  const searchBox = document.getElementById('searchResults');

  async function doSearch() {
    const q = (searchInput.value || '').trim();
    if (!q) return;
    searchBtn.disabled = true;
    searchBtn.textContent = '查中…';
    showError('');
    try {
      const resp = await fetch(`${API_BASE}/funds/backtest/lookup?q=${encodeURIComponent(q)}`);
      const json = await resp.json();
      if (!resp.ok || json.error) throw new Error(json.error?.message || '搜索失败');
      const items = json.data?.items || [];
      if (!items.length) {
        // Allow direct 6-digit code fallback
        if (/^\d{6}$/.test(q)) {
          addPoolFromHit({ name: `基金 ${q}`, fund_code: q, asset_type: 'OFF_FUND', share_class: 'C' });
          searchBox.hidden = true;
          searchInput.value = '';
          return;
        }
        searchBox.innerHTML = '<div style="padding:8px 10px;font-size:12px;color:var(--muted)">未搜到匹配标的，可直接输 6 位基金代码</div>';
        searchBox.hidden = false;
        return;
      }
      searchBox.innerHTML = '';
      items.slice(0, 6).forEach((it) => {
        const code = it.asset_type === 'OFF_FUND' ? it.fund_code || it.proxy_etf_code : it.proxy_etf_code || it.fund_code;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'searchItem';
        btn.innerHTML = `
          <div><strong>${it.name}</strong><span class="mono">${code}</span></div>
          <span class="searchBadge">${it.badge || it.asset_type}</span>
        `;
        btn.addEventListener('click', () => {
          addPoolFromHit(it);
          searchBox.hidden = true;
          searchInput.value = '';
        });
        searchBox.appendChild(btn);
      });
      searchBox.hidden = false;
    } catch (err) {
      showError(err.message || '搜索失败');
    } finally {
      searchBtn.disabled = false;
      searchBtn.textContent = '搜代码';
    }
  }

  function addPoolFromHit(it) {
    if (pools.length >= 8) return showError('最多支持同时回测 8 个方向');
    const atype = it.asset_type || 'OFF_FUND';
    const code = atype === 'OFF_FUND' ? it.fund_code || it.proxy_etf_code : it.proxy_etf_code || it.fund_code;
    const shareClass = atype !== 'OFF_FUND' ? 'ETF' : it.share_class || (/A$/i.test(it.name || '') ? 'A' : 'C');
    pools.push({
      name: (it.name || code).replace(/ETF联接|发起式联接|人民币/g, '').slice(0, 14),
      code: String(code).trim(),
      asset_type: atype,
      share_class: shareClass,
      lock_mode: atype === 'OFF_FUND' ? 'auto' : '0',
      budget: 2000,
    });
    renderPoolEditor();
  }

  searchBtn?.addEventListener('click', () => void doSearch());
  searchInput?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      void doSearch();
    }
  });

  // Strategy Presets & Tier Editor
  function renderTierEditors() {
    const bWrap = document.getElementById('buyTierRows');
    const sWrap = document.getElementById('sellTierRows');
    bWrap.innerHTML = '';
    buyTiers.forEach((t, i) => {
      const row = document.createElement('div');
      row.className = 'tierRow';
      row.innerHTML = `
        <input type="number" step="0.5" min="0.5" value="${t.drop_gte}" title="跌幅 ≥ %" data-bd="${i}" />
        <input type="number" step="0.25" min="0.25" value="${t.add_max}" title="补仓层数" data-ba="${i}" />
        <button type="button" class="delBtn" data-bdel="${i}">×</button>
      `;
      bWrap.appendChild(row);
    });
    bWrap.querySelectorAll('[data-bd]').forEach((el) => el.addEventListener('change', () => { buyTiers[Number(el.dataset.bd)].drop_gte = Number(el.value) || 3; }));
    bWrap.querySelectorAll('[data-ba]').forEach((el) => el.addEventListener('change', () => {
      const v = Number(el.value) || 0.5;
      buyTiers[Number(el.dataset.ba)].add_min = v;
      buyTiers[Number(el.dataset.ba)].add_max = v;
    }));
    bWrap.querySelectorAll('[data-bdel]').forEach((el) => el.addEventListener('click', () => { buyTiers.splice(Number(el.dataset.bdel), 1); renderTierEditors(); }));

    sWrap.innerHTML = '';
    if (!sellTiers.length) {
      sWrap.innerHTML = '<div class="secHint" style="padding:4px 0">当前关闭日常大涨小卖，仅靠保收益线一键清到底仓</div>';
    }
    sellTiers.forEach((t, i) => {
      const valDisp = t.mode === 'LAYER' ? `${t.value}层` : `${Math.round(t.value * 100)}%`;
      const row = document.createElement('div');
      row.className = 'tierRow';
      row.innerHTML = `
        <input type="number" step="0.5" min="0.5" value="${t.rise_gte}" title="涨幅 ≥ %" data-sr="${i}" />
        <input type="text" value="${valDisp}" readonly title="${t.label}" style="background:var(--surface-soft);color:var(--muted)" />
        <button type="button" class="delBtn" data-sdel="${i}">×</button>
      `;
      sWrap.appendChild(row);
    });
    sWrap.querySelectorAll('[data-sr]').forEach((el) => el.addEventListener('change', () => { sellTiers[Number(el.dataset.sr)].rise_gte = Number(el.value) || 2; }));
    sWrap.querySelectorAll('[data-sdel]').forEach((el) => el.addEventListener('click', () => { sellTiers.splice(Number(el.dataset.sdel), 1); renderTierEditors(); }));
  }

  document.querySelectorAll('#strategyPresets .chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#strategyPresets .chip').forEach((b) => b.classList.toggle('active', b === btn));
      currentPreset = btn.getAttribute('data-preset');
      const def = STRATEGY_PRESETS[currentPreset];
      if (def) {
        buyTiers = JSON.parse(JSON.stringify(def.buy_tiers));
        sellTiers = JSON.parse(JSON.stringify(def.sell_tiers));
        renderTierEditors();
      }
      if (currentPreset === 'deep_swing_25' || currentPreset === '77_let_run' || currentPreset === 'trailing_8') {
        document.getElementById('initialLayers').value = '5';
      } else if (currentPreset === '77') {
        document.getElementById('initialLayers').value = '3';
      }
      const mildEl = document.getElementById('optMildDip');
      if (mildEl && currentPreset === 'deep_swing_25') mildEl.checked = false;
      const trailEl = document.getElementById('optTrailingStop');
      if (trailEl) trailEl.checked = currentPreset === 'trailing_8';
      void runBacktest();
    });
  });

  function showError(msg) {
    const el = document.getElementById('errBox');
    if (!el) return;
    el.textContent = msg;
    el.hidden = !msg;
  }

  // Run Backtest API call
  async function runBacktest() {
    showError('');
    const runBtn = document.getElementById('runBtn');
    const banner = document.getElementById('loadingBanner');
    runBtn.disabled = true;
    runBtn.textContent = '回测计算中…';
    if (!lastResult) banner.hidden = false;

    const takePct = Math.max(5, Number(document.getElementById('optTakePct').value) || 25) / 100.0;
    const maxLayers = Math.max(2, Math.min(10, Number(document.getElementById('optMaxLayers').value) || 8));
    const trailingOn = Boolean(document.getElementById('optTrailingStop')?.checked);
    const trailingVal = trailingOn ? Math.max(2, Math.min(30, Number(document.getElementById('optTrailingPct')?.value) || 8)) : 0.0;
    const sharedRules = {
      preset: 'custom',
      only_sell_eligible: document.getElementById('optOnlyEligible').checked,
      safe_guard_enabled: document.getElementById('optSafeGuard').checked,
      profit_take_enabled: document.getElementById('optProfitTake').checked,
      mild_dip_layers: 0.25,
      buy_tiers: buyTiers,
      sell_tiers: sellTiers,
    };

    const payload = {
      start_date: startEl.value,
      end_date: endEl.value,
      initial_layers: Number(document.getElementById('initialLayers').value),
      buy_sizing: document.getElementById('buySizing').value,
      mild_dip_buy: document.getElementById('optMildDip').checked,
      rebound_recycle: document.getElementById('optRecycle').checked,
      cash_yield_annual_pct: document.getElementById('optCashYield').checked ? 1.5 : 0.0,
      include_fees: true,
      trailing_stop_pct: trailingVal,
      preset: 'custom',
      shared_rules: sharedRules,
      pools: pools.map((p) => {
        const lm = p.lock_mode || 'auto';
        const minHoldDays = lm === 'auto' ? null : Number(lm);
        return {
          name: p.name,
          code: p.code,
          asset_type: p.asset_type,
          share_class: p.share_class,
          min_hold_days: minHoldDays,
          budget: Number(p.budget) || 2000,
          total_layers: 10,
          max_buy_layers: maxLayers,
          safe_min_layers: 2,
          safe_max_layers: 3,
          daily_target_layers: 5,
          profit_take_ratio: takePct,
          base_layers: 1,
        };
      }),
    };

    try {
      const resp = await fetch(`${API_BASE}/funds/backtest/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const json = await resp.json();
      if (!resp.ok || json.error) {
        throw new Error(json.error?.message || json.detail || `回测请求失败 (HTTP ${resp.status})`);
      }
      lastResult = json.data;
      if (activePoolIdx >= lastResult.pools.length) activePoolIdx = -1;
      banner.hidden = true;
      document.getElementById('resultsWrap').hidden = false;
      renderAll();
    } catch (err) {
      showError(err.message || '回测请求失败，请检查网络或代码是否正确');
      if (!lastResult) banner.textContent = '回测未完成：' + (err.message || '请求异常');
    } finally {
      runBtn.disabled = false;
      runBtn.textContent = '▶ 运行真实历史回测';
    }
  }

  document.getElementById('runBtn')?.addEventListener('click', () => void runBacktest());
  document.getElementById('showPortfolioBtn')?.addEventListener('click', () => {
    activePoolIdx = -1;
    renderPoolCards();
    drawCharts();
  });

  // Render full analytics stage
  function renderAll() {
    if (!lastResult) return;
    const port = lastResult.portfolio;
    const m = port.metrics;
    const st = m.stats;
    const bh = port.benchmarks.buy_hold_full;
    const bhs = port.benchmarks.buy_hold_same_init;
    const dca = port.benchmarks.weekly_dca;
    const mmf = port.benchmarks.money_market;

    document.getElementById('kpiSpan').textContent = `${port.start_date} ~ ${port.end_date}`;
    const kpiP = document.getElementById('kpiProfit');
    kpiP.textContent = fmtMoney(m.profit, true);
    kpiP.className = 'kpiValue ' + pnlCls(m.profit);
    document.getElementById('kpiRetSub').textContent = `总预算收益率 ${fmtPct(m.return_pct)} · 年化 ${fmtPct(m.annualized_pct)}`;

    document.getElementById('kpiDd').textContent = `-${m.max_drawdown_pct.toFixed(2)}%`;
    document.getElementById('kpiDd').className = 'kpiValue down';
    const saved = bh.max_drawdown_pct - m.max_drawdown_pct;
    document.getElementById('kpiDdSub').textContent = `满仓死拿 -${bh.max_drawdown_pct.toFixed(2)}%（少回撤 ${saved >= 0 ? saved.toFixed(2) : '0.00'}%）`;

    document.getElementById('kpiUtil').textContent = `${m.avg_utilization_pct.toFixed(1)}%`;
    document.getElementById('kpiUtilSub').textContent = `占资回报 ${fmtPct(m.roi_on_used_capital_pct)} · 闲钱息 ${fmtMoney(st.cash_interest)}`;

    document.getElementById('kpiTrades').textContent = `买${st.buy_count} / 卖${st.sell_count}`;
    document.getElementById('kpiTradesSub').textContent = `止盈清仓 ${st.take_profit_25_count} 次 · 0费锁拦 ${st.blocked_7d_count} · 实扣费 ${fmtMoney(m.total_fees)}`;

    // Benchmarks table
    const rows = [
      { name: '★ 铁律纪律策略（当前参数）', data: m, hl: true },
      { name: '基准 A：期初满仓死拿（100% 投入）', data: bh },
      { name: `基准 B：同初始 ${lastResult.options.initial_layers} 层不动（剥离 T 收益）`, data: bhs },
      { name: '基准 C：机械每周定投（等额分批）', data: dca },
      ...(mmf ? [{ name: '基准 D：100% 余额宝（1.5% 无风险货基）', data: mmf }] : []),
    ];
    document.getElementById('benchBody').innerHTML = rows
      .map(
        (r) => `
      <tr class="${r.hl ? 'highlightRow' : ''}">
        <td>${r.name}</td>
        <td class="mono">${fmtMoney(r.data.final_equity)}</td>
        <td class="mono ${pnlCls(r.data.profit)}">${fmtMoney(r.data.profit, true)}</td>
        <td class="mono ${pnlCls(r.data.return_pct)}">${fmtPct(r.data.return_pct)}</td>
        <td class="mono ${pnlCls(r.data.annualized_pct)}">${fmtPct(r.data.annualized_pct)}</td>
        <td class="mono down">-${r.data.max_drawdown_pct.toFixed(2)}%</td>
        <td class="mono">${r.data.sharpe.toFixed(2)}</td>
      </tr>`
      )
      .join('');

    renderPoolCards();

    // Insights
    document.getElementById('insightList').innerHTML = (lastResult.insights || []).map((txt) => `<li>${txt}</li>`).join('');

    // Trade filter options
    const fp = document.getElementById('filterPool');
    const prevPool = fp.value;
    fp.innerHTML = '<option value="">全部方向</option>' + lastResult.pools.map((p) => `<option value="${p.pool.name}">${p.pool.name}</option>`).join('');
    fp.value = prevPool;
    renderTrades();

    drawCharts();
  }

  function renderPoolCards() {
    if (!lastResult) return;
    const grid = document.getElementById('poolResultGrid');
    grid.innerHTML = '';
    lastResult.pools.forEach((pr, idx) => {
      const pp = pr.pool;
      const pm = pr.metrics;
      const b = pr.benchmarks.buy_hold_full;
      const card = document.createElement('div');
      card.className = 'poolResCard' + (activePoolIdx === idx ? ' active' : '');
      const isLongLock = pp.asset_type === 'OFF_FUND' && Number(pp.free_hold_days || 7) > 7;
      const feeText = pp.fee_label || (pp.min_hold_days ? `满${pp.min_hold_days}天0费` : '无锁');
      card.innerHTML = `
        <div class="poolResHead">
          <strong>${pp.name} <span class="mono" style="font-size:11.5px;color:var(--muted)">${pp.code}</span></strong>
          <span class="mono ${pnlCls(pm.profit)}" style="font-weight:800">${fmtMoney(pm.profit, true)}</span>
        </div>
        <div class="poolFeeRow">
          <span class="feePill ${isLongLock ? 'warn' : ''}">${feeText}</span>
          <span class="mono" style="font-size:11px;color:var(--muted)">执行锁 ${pp.min_hold_days}天 · 费用 ${fmtMoney(pm.total_fees)}</span>
        </div>
        <div class="poolResMeta">
          <span>策略收益：<b class="mono ${pnlCls(pm.return_pct)}">${fmtPct(pm.return_pct)}</b></span>
          <span>满仓死拿：<b class="mono ${pnlCls(b.return_pct)}">${fmtPct(b.return_pct)}</b></span>
          <span>策略回撤：<b class="mono down">-${pm.max_drawdown_pct.toFixed(1)}%</b></span>
          <span>死拿回撤：<b class="mono down">-${b.max_drawdown_pct.toFixed(1)}%</b></span>
          <span>平均仓位：<b class="mono">${pm.avg_layers.toFixed(1)} / 10 层</b></span>
          <span>占资回报：<b class="mono ${pnlCls(pm.roi_on_used_capital_pct)}">${fmtPct(pm.roi_on_used_capital_pct)}</b></span>
        </div>
      `;
      card.addEventListener('click', () => {
        activePoolIdx = activePoolIdx === idx ? -1 : idx;
        renderPoolCards();
        drawCharts();
      });
      grid.appendChild(card);
    });
  }

  const ACT_LABELS = {
    INIT_BUY: '期初建仓',
    BUY_DIP: '大跌补仓',
    SELL_RALLY: '大涨止盈',
    TAKE_PROFIT_25: '25%清底仓',
    REBOUND_RECYCLE: '反弹回收',
  };

  function renderTrades() {
    if (!lastResult) return;
    const poolF = document.getElementById('filterPool').value;
    const sideF = document.getElementById('filterSide').value;
    const rows = (lastResult.trades || []).filter((t) => (!poolF || t.pool === poolF) && (!sideF || t.side === sideF));
    document.getElementById('tradeCountLabel').textContent = String(rows.length);
    document.getElementById('tradeBody').innerHTML = rows
      .slice(0, 300)
      .map(
        (t) => `
      <tr>
        <td class="mono">${t.date}</td>
        <td>${t.pool}</td>
        <td><span class="actTag ${t.action}">${ACT_LABELS[t.action] || t.action}</span></td>
        <td class="mono ${pnlCls(t.pct_chg)}">${fmtPct(t.pct_chg)}</td>
        <td class="mono">${fmtMoney(t.amount)}</td>
        <td class="mono">${t.layers_before.toFixed(1)} → ${t.layers_after.toFixed(1)}层</td>
        <td style="white-space:normal;min-width:190px;text-align:left;color:var(--ink-2)">${t.note}</td>
      </tr>`
      )
      .join('');
  }
  document.getElementById('filterPool')?.addEventListener('change', renderTrades);
  document.getElementById('filterSide')?.addEventListener('change', renderTrades);

  // Legend toggle
  document.querySelectorAll('#chartLegend .legendItem').forEach((el) => {
    el.addEventListener('click', () => {
      const k = el.getAttribute('data-series');
      visibleSeries[k] = !visibleSeries[k];
      el.classList.toggle('off', !visibleSeries[k]);
      drawCharts();
    });
  });

  // ── Zero-Dependency High-DPI Canvas Charts + Crosshair Tooltip ──
  let chartMeta = null;

  function activeDataSlice() {
    if (!lastResult) return null;
    if (activePoolIdx >= 0 && lastResult.pools[activePoolIdx]) {
      const p = lastResult.pools[activePoolIdx];
      document.getElementById('chartTitle').textContent = `${p.pool.name} (${p.pool.code}) 净值对比 · 预算 ¥${p.pool.budget}`;
      document.getElementById('utilTitle').textContent = `${p.pool.name} 仓位层数走势（0 ~ 10 层）`;
      return {
        daily: p.daily,
        isPool: true,
        budget: p.pool.budget,
      };
    }
    document.getElementById('chartTitle').textContent = `总资产净值曲线对比（总本金 ¥${lastResult.portfolio.total_budget}）`;
    document.getElementById('utilTitle').textContent = '组合总仓位利用率走势（持仓市值 ÷ 总预算 %）';
    return {
      daily: lastResult.portfolio.daily,
      isPool: false,
      budget: lastResult.portfolio.total_budget,
    };
  }

  function setupCanvas(canvas) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(260, Math.round(rect.width));
    const h = Math.max(80, Math.round(rect.height));
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function drawCharts(hoverIdx = -1) {
    const slice = activeDataSlice();
    if (!slice || !slice.daily.length) return;
    const data = slice.daily;
    const isDark = root.getAttribute('data-theme') === 'dark';
    const gridCol = isDark ? 'rgba(148,163,184,0.14)' : 'rgba(15,31,51,0.08)';
    const textCol = isDark ? '#8ea5bf' : '#5c7088';

    // 1. Equity Canvas
    const eqCanvas = document.getElementById('equityCanvas');
    const { ctx, w, h } = setupCanvas(eqCanvas);
    const pad = { top: 16, right: 20, bottom: 26, left: 60 };
    const cw = w - pad.left - pad.right;
    const ch = h - pad.top - pad.bottom;

    let minV = Infinity;
    let maxV = -Infinity;
    const activeKeys = Object.keys(visibleSeries).filter((k) => visibleSeries[k]);
    if (!activeKeys.length) activeKeys.push('equity');
    data.forEach((d) => {
      activeKeys.forEach((k) => {
        if (d[k] < minV) minV = d[k];
        if (d[k] > maxV) maxV = d[k];
      });
    });
    const span = Math.max(10, maxV - minV);
    minV -= span * 0.08;
    maxV += span * 0.08;

    const xOf = (i) => pad.left + (data.length > 1 ? (i / (data.length - 1)) * cw : cw / 2);
    const yOf = (v) => pad.top + (1 - (v - minV) / (maxV - minV)) * ch;

    // Grid & Y labels
    ctx.strokeStyle = gridCol;
    ctx.fillStyle = textCol;
    ctx.font = '11px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    for (let g = 0; g <= 4; g++) {
      const val = minV + ((maxV - minV) * g) / 4;
      const y = yOf(val);
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(w - pad.right, y);
      ctx.stroke();
      ctx.fillText('¥' + Math.round(val), pad.left - 7, y);
    }

    // Budget baseline
    if (slice.budget >= minV && slice.budget <= maxV) {
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = isDark ? 'rgba(226,232,240,0.28)' : 'rgba(15,31,51,0.22)';
      ctx.beginPath();
      ctx.moveTo(pad.left, yOf(slice.budget));
      ctx.lineTo(w - pad.right, yOf(slice.budget));
      ctx.stroke();
      ctx.restore();
    }

    // X date labels
    ctx.textBaseline = 'top';
    const tickCount = Math.min(5, data.length);
    for (let t = 0; t < tickCount; t++) {
      const idx = Math.round((t * (data.length - 1)) / Math.max(1, tickCount - 1));
      ctx.textAlign = t === 0 ? 'left' : t === tickCount - 1 ? 'right' : 'center';
      ctx.fillText(data[idx].date.slice(2), xOf(idx), h - 18);
    }

    function strokeLine(key, color, width, dash = [], fill = false) {
      if (!visibleSeries[key]) return;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.setLineDash(dash);
      ctx.beginPath();
      data.forEach((d, i) => {
        const x = xOf(i);
        const y = yOf(d[key]);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      if (fill) {
        ctx.setLineDash([]);
        ctx.lineTo(xOf(data.length - 1), pad.top + ch);
        ctx.lineTo(xOf(0), pad.top + ch);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + ch);
        grad.addColorStop(0, isDark ? 'rgba(90,163,255,0.22)' : 'rgba(29,91,191,0.14)');
        grad.addColorStop(1, 'rgba(29,91,191,0.0)');
        ctx.fillStyle = grad;
        ctx.fill();
      }
      ctx.restore();
    }

    strokeLine('bh_same', '#94a3b8', 1.3, [3, 3]);
    strokeLine('dca', isDark ? '#a78bfa' : '#7c3aed', 1.6, [5, 3]);
    strokeLine('bh_full', isDark ? '#fbbf24' : '#d97706', 1.8, [6, 3]);
    strokeLine('equity', isDark ? '#60a5fa' : '#1d5bbf', 2.4, [], true);

    // Trade dots on single-pool view
    if (slice.isPool && visibleSeries.equity) {
      data.forEach((d, i) => {
        if (d.action === 'BUY_DIP' || d.action === 'SELL_RALLY' || d.action === 'TAKE_PROFIT_25') {
          ctx.beginPath();
          ctx.arc(xOf(i), yOf(d.equity), d.action === 'TAKE_PROFIT_25' ? 4.5 : 3, 0, Math.PI * 2);
          ctx.fillStyle = d.action === 'BUY_DIP' ? '#13855c' : d.action === 'TAKE_PROFIT_25' ? '#f59e0b' : '#c83232';
          ctx.fill();
        }
      });
    }

    // Hover crosshair
    if (hoverIdx >= 0 && hoverIdx < data.length) {
      const hx = xOf(hoverIdx);
      ctx.save();
      ctx.strokeStyle = isDark ? 'rgba(226,232,240,0.45)' : 'rgba(15,31,51,0.35)';
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, pad.top);
      ctx.lineTo(hx, pad.top + ch);
      ctx.stroke();
      ctx.restore();

      const hd = data[hoverIdx];
      if (visibleSeries.equity) {
        ctx.beginPath();
        ctx.arc(hx, yOf(hd.equity), 4.5, 0, Math.PI * 2);
        ctx.fillStyle = isDark ? '#60a5fa' : '#1d5bbf';
        ctx.fill();
        ctx.strokeStyle = '#fff';
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }
    }

    // 2. Utilization / Layers Sub-Canvas
    const uCanvas = document.getElementById('utilCanvas');
    const u = setupCanvas(uCanvas);
    const upad = { top: 8, right: 14, bottom: 20, left: 60 };
    const ucw = u.w - upad.left - upad.right;
    const uch = u.h - upad.top - upad.bottom;
    const maxU = slice.isPool ? 10 : 100;
    const uxOf = (i) => upad.left + (data.length > 1 ? (i / (data.length - 1)) * ucw : ucw / 2);
    const uyOf = (v) => upad.top + (1 - Math.min(maxU, Math.max(0, v)) / maxU) * uch;

    u.ctx.strokeStyle = gridCol;
    u.ctx.fillStyle = textCol;
    u.ctx.font = '10.5px ui-monospace, SFMono-Regular, Menlo, monospace';
    u.ctx.textAlign = 'right';
    u.ctx.textBaseline = 'middle';
    [0, maxU * 0.5, maxU].forEach((val) => {
      const y = uyOf(val);
      u.ctx.beginPath();
      u.ctx.moveTo(upad.left, y);
      u.ctx.lineTo(u.w - upad.right, y);
      u.ctx.stroke();
      u.ctx.fillText(slice.isPool ? `${val}层` : `${val}%`, upad.left - 7, y);
    });

    u.ctx.beginPath();
    data.forEach((d, i) => {
      const v = slice.isPool ? d.layers : d.utilization_pct;
      const x = uxOf(i);
      const y = uyOf(v);
      if (i === 0) u.ctx.moveTo(x, y);
      else u.ctx.lineTo(x, y);
    });
    u.ctx.strokeStyle = isDark ? '#34d399' : '#13855c';
    u.ctx.lineWidth = 1.7;
    u.ctx.stroke();
    u.ctx.lineTo(uxOf(data.length - 1), upad.top + uch);
    u.ctx.lineTo(uxOf(0), upad.top + uch);
    u.ctx.closePath();
    u.ctx.fillStyle = isDark ? 'rgba(52,211,153,0.14)' : 'rgba(19,133,92,0.12)';
    u.ctx.fill();

    if (hoverIdx >= 0 && hoverIdx < data.length) {
      const hx = uxOf(hoverIdx);
      u.ctx.strokeStyle = isDark ? 'rgba(226,232,240,0.4)' : 'rgba(15,31,51,0.3)';
      u.ctx.beginPath();
      u.ctx.moveTo(hx, upad.top);
      u.ctx.lineTo(hx, upad.top + uch);
      u.ctx.stroke();
    }

    chartMeta = { data, slice, pad, cw, w };
  }

  function handlePointer(clientX) {
    if (!chartMeta) return;
    const box = document.getElementById('equityBox');
    const tip = document.getElementById('chartTooltip');
    const rect = box.getBoundingClientRect();
    const relX = clientX - rect.left;
    const ratio = Math.max(0, Math.min(1, (relX - chartMeta.pad.left) / Math.max(1, chartMeta.cw)));
    const idx = Math.round(ratio * (chartMeta.data.length - 1));
    const d = chartMeta.data[idx];
    if (!d) return;

    drawCharts(idx);
    const posStr = chartMeta.slice.isPool
      ? `仓位：${d.layers.toFixed(2)} 层（当日 ${fmtPct(d.pct_chg)}）`
      : `仓位利用率：${d.utilization_pct.toFixed(1)}%`;
    const actLine =
      chartMeta.slice.isPool && d.action && d.action !== 'HOLD' && d.action !== 'INIT'
        ? `<div style="color:#fbbf24;margin-top:2px">动作：${ACT_LABELS[d.action] || d.action} ${fmtMoney(Math.abs(d.trade_amount))}</div>`
        : '';
    tip.innerHTML = `
      <div class="mono" style="font-weight:700;margin-bottom:3px">${d.date}</div>
      <div>🔵 铁律纪律：<b class="mono">${fmtMoney(d.equity)}</b></div>
      <div>🟠 满仓死拿：<b class="mono">${fmtMoney(d.bh_full)}</b></div>
      <div>🟣 每周定投：<b class="mono">${fmtMoney(d.dca)}</b></div>
      <div style="color:#94a3b8;margin-top:2px">${posStr}</div>
      ${actLine}
    `;
    tip.style.display = 'block';
    const leftPx = relX > rect.width * 0.56 ? Math.max(8, relX - tip.offsetWidth - 14) : Math.min(rect.width - tip.offsetWidth - 8, relX + 14);
    tip.style.left = leftPx + 'px';
    tip.style.top = '14px';
  }

  const eqBox = document.getElementById('equityBox');
  const tipEl = document.getElementById('chartTooltip');
  eqBox?.addEventListener('mousemove', (e) => handlePointer(e.clientX));
  eqBox?.addEventListener('touchmove', (e) => {
    if (e.touches && e.touches[0]) handlePointer(e.touches[0].clientX);
  }, { passive: true });
  eqBox?.addEventListener('mouseleave', () => {
    if (tipEl) tipEl.style.display = 'none';
    drawCharts(-1);
  });
  window.addEventListener('resize', () => {
    if (lastResult) drawCharts(-1);
  });

  // Boot
  renderPoolEditor();
  renderTierEditors();
  void runBacktest();
})();
