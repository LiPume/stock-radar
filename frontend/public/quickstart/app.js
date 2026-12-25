(function () {
  const root = document.documentElement;
  const THEME_KEY = 'stock-radar-quickstart-theme';

  function applyTheme(theme) {
    root.setAttribute('data-theme', theme);
    const btn = document.getElementById('themeToggle');
    if (btn) {
      btn.setAttribute('aria-label', theme === 'dark' ? '切换浅色模式' : '切换深色模式');
      btn.textContent = theme === 'dark' ? '☀' : '☾';
    }
  }

  let savedTheme = null;
  try {
    savedTheme = localStorage.getItem(THEME_KEY);
  } catch {
    // Ignore restricted WebView storage
  }
  const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  applyTheme(savedTheme || (prefersDark ? 'dark' : 'light'));

  const themeBtn = document.getElementById('themeToggle');
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      try {
        localStorage.setItem(THEME_KEY, next);
      } catch {
        // Ignore restricted WebView storage
      }
      applyTheme(next);
    });
  }

  // Toast helper
  let toastTimer = null;
  function showToast(msg) {
    const el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2200);
  }

  async function copyText(text, successMsg) {
    try {
      await navigator.clipboard.writeText(text);
      showToast(successMsg);
    } catch {
      const input = document.createElement('input');
      input.value = text;
      document.body.appendChild(input);
      input.select();
      document.execCommand('copy');
      input.remove();
      showToast(successMsg);
    }
  }

  // Detect whether opened from inside the app / PWA standalone mode → show clean "退出" action
  const isStandalone =
    (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
    Boolean(window.navigator && window.navigator.standalone);
  const fromAppParam = new URLSearchParams(window.location.search).get('from') === 'app';
  const fromSameOriginApp = Boolean(
    document.referrer && document.referrer.includes('/stock-radar/') && !document.referrer.includes('/quickstart')
  );
  const isFromApp = isStandalone || fromAppParam || fromSameOriginApp;

  if (isFromApp) {
    const topExit = document.getElementById('topExitBtn');
    const heroExit = document.getElementById('heroExitBtn');
    const bottomExit = document.getElementById('bottomExitBtn');
    if (topExit) topExit.textContent = '退出';
    if (heroExit) heroExit.textContent = '返回基金工作台';
    if (bottomExit) bottomExit.textContent = '退出指南';
  }

  // Copy quickstart link buttons
  document.querySelectorAll('[data-copy-url]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const url = window.location.origin + window.location.pathname;
      void copyText(url, '已复制快速上手链接，可直接发给朋友');
    });
  });

  // Safe WeChat Official Account article sheet on mobile / PWA (prevents getting trapped on mp.weixin.qq.com)
  const WX_URL = 'https://mp.weixin.qq.com/s/mcfi9xgSnFiNWkOdX1p0jQ';
  const wxModal = document.getElementById('wxModal');
  const wxModalClose = document.getElementById('wxModalClose');
  function closeWxModal() {
    if (wxModal) wxModal.classList.remove('open');
  }
  document.querySelectorAll('[data-wx-article]').forEach((link) => {
    link.addEventListener('click', (e) => {
      if (isStandalone || window.innerWidth <= 900) {
        e.preventDefault();
        if (wxModal) wxModal.classList.add('open');
      }
    });
  });
  document.querySelectorAll('[data-copy-wx-url]').forEach((btn) => {
    btn.addEventListener('click', () => {
      void copyText(WX_URL, '已复制原文链接，请粘贴到微信打开');
      closeWxModal();
    });
  });
  document.querySelectorAll('[data-copy-wx-name]').forEach((btn) => {
    btn.addEventListener('click', () => {
      void copyText('Oops77', '已复制公众号名 Oops77');
      closeWxModal();
    });
  });
  if (wxModal) {
    wxModal.addEventListener('click', (e) => {
      if (e.target === wxModal) closeWxModal();
    });
  }
  if (wxModalClose) wxModalClose.addEventListener('click', closeWxModal);

  // Copy code snippets
  document.querySelectorAll('[data-copy-code]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const id = btn.getAttribute('data-copy-code');
      const target = document.getElementById(id);
      if (!target) return;
      try {
        await navigator.clipboard.writeText(target.textContent.trim());
        btn.textContent = '已复制';
        setTimeout(() => (btn.textContent = '复制命令'), 1600);
      } catch {
        showToast('请手动选中复制');
      }
    });
  });

  // Interactive 10-layer discipline simulator
  const SCENARIOS = {
    dip: {
      filled: 3,
      target: 4,
      layerText: '当前 2.65 / 10 层 · 日常区',
      marketText: '14:35 盘中估值 -3.13%',
      tone: 'tone-down',
      head: '🟢 触发大跌补仓：建议 15:00 前加 0.5~1 层（¥200~400）',
      desc: '当日跌幅达 -3% 档位且仓位未到 8 层上限，微信日报自动算出对应补仓金额；若仓位已达 8 层则自动提示暂停加仓。',
    },
    calm: {
      filled: 4,
      target: null,
      layerText: '当前 4.20 / 10 层 · 日常区',
      marketText: '14:35 盘中估值 -0.43%',
      tone: '',
      head: '⚪️ 平时震荡：安心睡觉，不频繁折腾',
      desc: '未触发大跌补仓线或大涨止盈线时，日报只给出一眼看懂的盈亏与持仓概览，克制手痒。',
    },
    rally: {
      filled: 5,
      target: 4,
      layerText: '当前 5.10 / 10 层 · 日常区（含满 7 天份额）',
      marketText: '14:35 盘中估值 +4.65%',
      tone: 'tone-up',
      head: '🔴 触发大涨止盈：建议减仓 1/4（仅卖已满 7 天部分）',
      desc: '自动排除未满 7 天会被收 1.5% 惩罚费的批次；若当前仓位 ≤ 2 层安全仓，无论涨多少都硬保护不减仓。',
    },
    lock: {
      filled: 6,
      target: 1,
      layerText: '当前 6.00 / 10 层 · 累计收益达预算 25%',
      marketText: '触发保收益线（目标 ¥1000）',
      tone: 'tone-amber',
      head: '🟡 触发 25% 保收益线：一键清到 1 层底仓（留 ¥400）',
      desc: '落袋为安优先于常规涨跌规则，先把赚到的收益锁进口袋，后续等市场回调再按纪律接回。',
    },
  };

  const simRuler = document.getElementById('simRuler');
  const simLayer = document.getElementById('simLayerLabel');
  const simMarket = document.getElementById('simMarketLabel');
  const simResult = document.getElementById('simResult');
  const simResHead = document.getElementById('simResHead');
  const simResDesc = document.getElementById('simResDesc');

  function zoneOf(layer) {
    if (layer <= 2) return 'z-safe';
    if (layer <= 5) return 'z-daily';
    if (layer <= 8) return 'z-rebound';
    return 'z-cap';
  }

  function renderScenario(key) {
    const sc = SCENARIOS[key];
    if (!sc || !simRuler) return;
    simRuler.innerHTML = '';
    for (let i = 1; i <= 10; i++) {
      const cell = document.createElement('div');
      cell.className = 'rCell ' + zoneOf(i) + (i <= sc.filled ? ' filled' : '') + (sc.target === i ? ' target' : '');
      cell.textContent = String(i);
      simRuler.appendChild(cell);
    }
    simLayer.innerHTML = '<strong>' + sc.layerText + '</strong>';
    simMarket.textContent = sc.marketText;
    simResult.className = 'simResult ' + sc.tone;
    simResHead.textContent = sc.head;
    simResDesc.textContent = sc.desc;

    document.querySelectorAll('[data-scenario]').forEach((b) => {
      b.classList.toggle('active', b.getAttribute('data-scenario') === key);
    });
  }

  document.querySelectorAll('[data-scenario]').forEach((btn) => {
    btn.addEventListener('click', () => renderScenario(btn.getAttribute('data-scenario')));
  });
  renderScenario('dip');

  // Mini OS tabs (iOS / Android)
  document.querySelectorAll('[data-tab-group]').forEach((group) => {
    const buttons = group.querySelectorAll('[data-tab-btn]');
    const panels = group.querySelectorAll('[data-tab-panel]');
    buttons.forEach((btn) => {
      btn.addEventListener('click', () => {
        const val = btn.getAttribute('data-tab-btn');
        buttons.forEach((b) => b.classList.toggle('active', b === btn));
        panels.forEach((p) => {
          p.hidden = p.getAttribute('data-tab-panel') !== val;
        });
      });
    });
  });

  // Phone frame image switchers
  document.querySelectorAll('[data-phone-switcher]').forEach((wrap) => {
    const img = wrap.querySelector('.phoneFrame img');
    const cap = wrap.querySelector('.phoneCaption');
    const tabs = wrap.querySelectorAll('.phoneTab');
    tabs.forEach((tab) => {
      tab.addEventListener('click', () => {
        tabs.forEach((t) => t.classList.toggle('active', t === tab));
        if (img) {
          img.src = tab.getAttribute('data-src');
          img.alt = tab.getAttribute('data-alt') || '';
        }
        if (cap) cap.textContent = tab.getAttribute('data-cap') || '';
      });
    });
  });

  // Image lightbox
  const lightbox = document.getElementById('lightbox');
  const lightboxImg = document.getElementById('lightboxImg');
  const lightboxCap = document.getElementById('lightboxCap');
  const lightboxClose = document.getElementById('lightboxClose');

  function closeLightbox() {
    if (lightbox) lightbox.classList.remove('open');
  }

  document.querySelectorAll('.phoneFrame').forEach((frame) => {
    frame.addEventListener('click', () => {
      const img = frame.querySelector('img');
      if (!img || !lightbox || !lightboxImg) return;
      lightboxImg.src = img.src;
      lightboxImg.alt = img.alt;
      const cap = frame.parentElement?.querySelector('.phoneCaption')?.textContent || img.alt;
      if (lightboxCap) lightboxCap.textContent = cap;
      lightbox.classList.add('open');
    });
  });

  if (lightbox) {
    lightbox.addEventListener('click', (e) => {
      if (e.target === lightbox) closeLightbox();
    });
  }
  if (lightboxClose) lightboxClose.addEventListener('click', closeLightbox);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeLightbox();
      closeWxModal();
    }
  });

  // Desktop-only scroll spy for left sidebar & right TOC.
  // Intentionally disabled on mobile (<= 900px) so touch scrolling stays 100% native with zero JS hooks.
  const sections = Array.from(document.querySelectorAll('section[id]'));
  const navLinks = Array.from(document.querySelectorAll('.sidenav a[href^="#"], .toc a[href^="#"]'));
  let lastActiveId = '';

  if (window.innerWidth > 900 && 'IntersectionObserver' in window && sections.length) {
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (!visible.length) return;
        const activeId = '#' + visible[0].target.id;
        if (activeId === lastActiveId) return;
        lastActiveId = activeId;
        navLinks.forEach((a) => {
          a.classList.toggle('active', a.getAttribute('href') === activeId);
        });
      },
      { rootMargin: '-18% 0px -68% 0px', threshold: 0 }
    );
    sections.forEach((sec) => observer.observe(sec));
  }
})();
