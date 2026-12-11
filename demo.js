(() => {
  'use strict';

  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const fmt = (n) => '¥' + Math.round(n).toLocaleString('zh-CN');
  const fmtPct = (n) => n.toFixed(2) + '%';

  const HOLDINGS = [
    { code: '600519.SH', name: '贵州茅台', cls: '权益', account: '核心人民币', mv: 900000, target: 15.0, color: '#8a6a3b' },
    { code: '510300.SH', name: '沪深300ETF', cls: '权益', account: '核心人民币', mv: 1200000, target: 20.0, color: '#b08b52' },
    { code: '159915.SZ', name: '创业板ETF', cls: '权益', account: '核心人民币', mv: 510000, target: 9.0, color: '#c9a468' },
    { code: '511010.SH', name: '国债ETF', cls: '固收', account: '核心人民币', mv: 1480000, target: 26.0, color: '#5c5850' },
    { code: 'AAPL.US', name: '苹果', cls: '权益', account: '美元成长', mv: 711500, target: 12.0, color: '#7d8f83' },
    { code: '00700.HK', name: '腾讯控股', cls: '权益', account: '港币流动性', mv: 300000, target: 5.0, color: '#7a6f62' },
  ];
  const CASH = 587500;
  const NET = HOLDINGS.reduce((s, h) => s + h.mv, 0) + CASH;
  const GOAL = [
    { name: '家庭流动性', pct: 20.47, need: 2000000, have: 409500 },
    { name: '退休储备', pct: 4.26, need: 20000000, have: 852000 },
    { name: '子女教育', pct: 147.58, need: 3000000, have: 4427500 },
  ];
  const STOCKS = {
    '600519.SH': { name: '贵州茅台', price: 1486.20, chg: 1.24, tag: '消费 / 白酒', series: [1420, 1435, 1428, 1450, 1442, 1460, 1455, 1470, 1468, 1480, 1472, 1486] },
    '510300.SH': { name: '沪深300ETF', price: 4.182, chg: -0.31, tag: '宽基 / 大盘', series: [4.12, 4.16, 4.14, 4.20, 4.18, 4.22, 4.19, 4.21, 4.17, 4.16, 4.19, 4.18] },
    '159915.SZ': { name: '创业板ETF', price: 2.241, chg: 0.85, tag: '宽基 / 成长', series: [2.12, 2.16, 2.15, 2.20, 2.18, 2.22, 2.21, 2.25, 2.23, 2.24, 2.22, 2.24] },
    'AAPL.US': { name: '苹果', price: 255.78, chg: -2.27, tag: '美股 / 科技', series: [265, 262, 264, 260, 258, 261, 256, 259, 255, 257, 254, 256] },
    '00700.HK': { name: '腾讯控股', price: 306.20, chg: -1.08, tag: '港股 / 互联网', series: [318, 315, 316, 310, 312, 308, 306, 309, 305, 307, 304, 306] },
  };
  const OPTIONS = [
    { id: 'A', kicker: '方案 A / 推荐复核', title: '减仓 600519 至 15%', sub: '卖出约 4.5 万元，买回国债 ETF；把单票风险拉回 IPS 上限内。', cost: '交易成本约 90 元 · 预计波动 -0.2pp', tone: 'gold' },
    { id: 'B', kicker: '方案 B / 什么都不做', title: '保持现状，记录偏离', sub: '不改仓；把 15.8% 作为一次 deliberate deviation 写入记忆，下一季复核。', cost: '无交易成本 · 单票风险继续高于上限', tone: 'muted' },
    { id: 'C', kicker: '方案 C / 进击', title: '用现金加黄金 ETF', sub: '把 10% 现金降到 5%，加 511010；降低权益集中度，但拉长久期。', cost: '交易成本约 120 元 · 利率敏感度上升', tone: 'green' },
  ];
  const SEED = [
    { id: 'seed-1', date: '2026-11-18', title: '维持组合，暂不加仓', choice: '保持现状', note: '等待 Q4 目标复核；当时单票 14.9%，未越界。', status: '待复盘' },
  ];

  const state = {
    view: 'today',
    selected: null,
    tab: 'overview',
    ticker: '600519.SH',
    theme: localStorage.getItem('ad-demo-theme') || 'light',
    decisions: loadDecisions(),
    watch: JSON.parse(localStorage.getItem('ad-demo-watch') || '[]'),
  };

  function loadDecisions() {
    try { return [...SEED, ...JSON.parse(localStorage.getItem('ad-demo-decisions') || '[]')]; }
    catch { return [...SEED]; }
  }
  function saveDecisions() {
    localStorage.setItem('ad-demo-decisions', JSON.stringify(state.decisions.filter(d => d.id !== 'seed-1')));
  }
  function toast(msg) {
    const t = $('#toast'); t.textContent = msg; t.classList.add('show');
    clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove('show'), 2200);
  }
  function setTheme(theme) {
    state.theme = theme; document.documentElement.dataset.theme = theme;
    localStorage.setItem('ad-demo-theme', theme);
    $('#themeBtn').textContent = theme === 'dark' ? '暗 / 明' : '明 / 暗';
  }

  function showView(id, push = true) {
    if (!$('#view-' + id)) return;
    state.view = id;
    $$('.view').forEach(v => v.hidden = v.id !== 'view-' + id);
    $$('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.go === id));
    const names = { today: '今日 / 驾驶舱', portfolio: '组合 / 配置与风险', research: '研究 / 证据', decision: '决策 / 选择', memory: '记忆 / 决策日志', reports: '报告 / 家族简报' };
    $('#crumb').textContent = names[id] || id;
    if (push) history.replaceState(null, '', '#' + id);
    window.scrollTo({ top: 0, behavior: 'smooth' });
    if (id === 'memory') renderMemory();
    if (id === 'reports') renderReport();
  }

  function renderToday() {
    $('#t-net').textContent = fmt(NET);
    const sec = HOLDINGS.reduce((s, h) => s + h.mv, 0);
    $('#t-sec').textContent = fmt(sec);
    $('#t-sec-note').textContent = HOLDINGS.length + ' 只证券 · 占净资产 ' + fmtPct(sec / NET * 100);
    $('#t-cash').textContent = fmt(CASH);
    $('#t-goal').textContent = (GOAL.reduce((s, g) => s + g.have, 0) / GOAL.reduce((s, g) => s + g.need, 0) * 100).toFixed(2) + '%';
    $('#today-holdings').innerHTML = HOLDINGS.map(h => {
      const w = h.mv / NET * 100;
      return `<tr data-asset="${h.code}"><td><b>${h.code}</b><br><span class="muted">${h.name}</span></td><td>${h.account}</td><td class="r">${fmt(h.mv)}</td><td class="r">${fmtPct(w)}</td><td><span class="tag">${w > 15 ? '待复核' : '正常'}</span></td></tr>`;
    }).join('');
    $$('#today-holdings tr').forEach(tr => tr.addEventListener('click', () => openAsset(tr.dataset.asset)));
  }

  function renderPortfolio() {
    const sec = HOLDINGS.reduce((s, h) => s + h.mv, 0);
    const classes = {};
    HOLDINGS.forEach(h => classes[h.cls] = (classes[h.cls] || 0) + h.mv);
    classes['现金'] = CASH;
    $('#alloc').innerHTML = Object.entries(classes).map(([k, v]) => {
      const pct = v / NET * 100;
      return `<div class="alloc-row"><span>${k}</span><div class="bar"><i style="width:${pct}%;background:var(--gold)"></i></div><b>${pct.toFixed(1)}%</b></div>`;
    }).join('');
    $('#portfolio-rows').innerHTML = HOLDINGS.map(h => {
      const w = h.mv / NET * 100, d = w - h.target;
      return `<tr data-asset="${h.code}"><td><b>${h.code}</b><br><span class="muted">${h.name}</span></td><td>${h.cls}</td><td class="r">${fmt(h.mv)}</td><td class="r">${fmtPct(w)}</td><td class="r">${h.target.toFixed(1)}%</td><td class="${d > 0 ? 'down' : 'up'}">${d > 0 ? '+' : ''}${d.toFixed(1)}pp</td></tr>`;
    }).join('');
    $$('#portfolio-rows tr').forEach(tr => tr.addEventListener('click', () => openAsset(tr.dataset.asset)));
  }

  function renderResearch() {
    const s = STOCKS[state.ticker] || STOCKS['600519.SH'];
    $('#r-name').textContent = `${s.name} · ${state.ticker}`;
    $('#r-meta').textContent = `${s.tag} · 数据时点 2026-12-10`;
    $('#r-price').textContent = '¥' + s.price.toFixed(2);
    $('#r-chg').textContent = (s.chg > 0 ? '+' : '') + s.chg.toFixed(2) + '%';
    $('#r-chg').className = s.chg >= 0 ? 'up' : 'down';
    $('#watchBtn').textContent = state.watch.includes(state.ticker) ? '已在观察' : '加入观察';
    const min = Math.min(...s.series), max = Math.max(...s.series);
    const pts = s.series.map((v, i) => [24 + i * (672 / (s.series.length - 1)), 190 - (v - min) / (max - min || 1) * 150]);
    const line = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    const area = line + ` L ${pts[pts.length - 1][0].toFixed(1)} 200 L 24 200 Z`;
    $('#chart').innerHTML = `<line x1="24" y1="40" x2="696" y2="40"/><line x1="24" y1="100" x2="696" y2="100"/><line x1="24" y1="160" x2="696" y2="160"/><path class="area" d="${area}"/><path class="line" d="${line}"/>`;
    renderResearchPanel();
    $('#chips').innerHTML = Object.entries(STOCKS).map(([code, v]) => `<button data-ticker="${code}" class="${code === state.ticker ? 'active' : ''}">${v.name}</button>`).join('');
  }

  function renderResearchPanel() {
    const s = STOCKS[state.ticker] || STOCKS['600519.SH'];
    const panels = {
      overview: `<dl class="kvs"><div><dt>近 20 日涨跌</dt><dd>${s.chg > 0 ? '+' : ''}${(s.chg * 2.4).toFixed(2)}%</dd></div><div><dt>成交额</dt><dd>¥ 4.82 亿</dd></div><div><dt>PE-TTM</dt><dd>24.6×</dd></div><div><dt>PIT 可交易</dt><dd>是 · T+1</dd></div><div><dt>数据来源</dt><dd>Tushare</dd></div><div><dt>复权口径</dt><dd>qfq · 基准 1.0</dd></div></dl>`,
      factors: `<dl class="kvs"><div><dt>动量 20D</dt><dd>+3.1%</dd></div><div><dt>波动 60D</dt><dd>18.4%</dd></div><div><dt>换手 20D</dt><dd>1.8%</dd></div><div><dt>估值分位</dt><dd>62%</dd></div><div><dt>股息率</dt><dd>2.6%</dd></div><div><dt>行业相对强弱</dt><dd>+1.2pp</dd></div></dl>`,
      backtest: `<dl class="kvs"><div><dt>年化收益</dt><dd>8.6%</dd></div><div><dt>最大回撤</dt><dd>-12.4%</dd></div><div><dt>夏普</dt><dd>0.71</dd></div><div><dt>胜率</dt><dd>54%</dd></div><div><dt>样本外</dt><dd>2024-01 起</dd></div><div><dt>成本假设</dt><dd>佣金+印花税+滑点</dd></div></dl>`,
      bear: `<ul class="evidence"><li><b>估值：</b>PE 分位 62%，不是“便宜”的强证据。</li><li><b>集中度：</b>单票 15.8% 已越 IPS 上限，研究结论不能绕过约束。</li><li><b>数据：</b>负向事件与基金持仓披露有滞后，不能当作实时。</li></ul>`,
    };
    $('#r-panel').innerHTML = panels[state.tab] || panels.overview;
    $$('#r-tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === state.tab));
  }

  function renderDecision() {
    $('#decision-options').innerHTML = OPTIONS.map(o => `<button class="decision-card ${state.selected === o.id ? 'active' : ''}" data-option="${o.id}"><em>${o.kicker}</em><h3>${o.title}</h3><p>${o.sub}</p><small>${o.cost}</small></button>`).join('');
    $$('#decision-options .decision-card').forEach(b => b.addEventListener('click', () => {
      state.selected = b.dataset.option; renderDecision();
    }));
    const o = OPTIONS.find(x => x.id === state.selected);
    $('#decision-hint').textContent = o ? `已选：${o.title} · 确认后写入记忆` : '先选一个方案';
    $('#confirmBtn').disabled = !o;
    const ev = {
      A: ['集中度回到 IPS 上限内，风险预算更可控。', '减仓会放弃部分上行；若判断错误，机会成本可量化。', '执行成本低，适合先做一次小步修正。'],
      B: ['不交易，避免一次性择时错误。', '保留 15.8% 的偏离，需明确记录为 deliberate deviation。', '下一季必须复核，否则“暂不处理”会变成默认。'],
      C: ['降低权益集中度，增加黄金/利率暴露。', '现金下降，流动性覆盖率从 1.18× 降到约 1.06×。', '若利率上行，长久期资产会放大回撤。'],
    }[state.selected || 'A'];
    $('#evidence').innerHTML = ev.map(x => `<li>${x}</li>`).join('');
  }

  function renderMemory() {
    $('#mem-count').textContent = state.decisions.length + ' 条';
    if (!state.decisions.length) {
      $('#memory-list').innerHTML = '<div class="empty">还没有记录。去“决策”页确认一次，这里就会出现可复盘的决策。</div>';
      return;
    }
    $('#memory-list').innerHTML = state.decisions.slice().reverse().map(d => `<article class="memory-item"><time>${d.date}</time><div><h3>${d.title}</h3><p>${d.choice} · ${d.note}</p></div><button data-memory="${d.id}">查看 →</button></article>`).join('');
    $$('[data-memory]').forEach(b => b.addEventListener('click', () => {
      const d = state.decisions.find(x => x.id === b.dataset.memory);
      if (!d) return;
      openModal(`<p class="eyebrow">DECISION RECORD</p><h2>${d.title}</h2><p>${d.note}</p><dl class="kvs"><div><dt>日期</dt><dd>${d.date}</dd></div><div><dt>选择</dt><dd>${d.choice}</dd></div><div><dt>状态</dt><dd>${d.status}</dd></div><div><dt>决策权</dt><dd>用户确认 · 不自动下单</dd></div></dl><p class="muted">复盘问题：如果结果相反，哪条证据先失效？</p>`);
    }));
  }

  function renderReport() {
    $('#rep-decisions').textContent = state.decisions.length + ' 条';
    $('#rep-memory').innerHTML = state.decisions.slice().reverse().map(d => `<p><b>${d.date}</b> · ${d.title} — ${d.choice}。${d.note}</p>`).join('') || '<p>暂无决策记录。</p>';
  }

  function openAsset(code) {
    const h = HOLDINGS.find(x => x.code === code);
    if (!h) return;
    const w = h.mv / NET * 100;
    openModal(`<p class="eyebrow">HOLDING / ${h.code}</p><h2>${h.name}</h2><p>${h.account} · ${h.cls} · 市值 ${fmt(h.mv)} · 权重 ${fmtPct(w)}</p><dl class="kvs"><div><dt>数据时点</dt><dd>2026-12-04 · 本地缓存</dd></div><div><dt>复权口径</dt><dd>qfq · 基准 1.0</dd></div><div><dt>目标权重</dt><dd>${h.target.toFixed(1)}%</dd></div><div><dt>当前偏离</dt><dd>${(w - h.target).toFixed(1)}pp</dd></div><div><dt>证据</dt><dd>3 条 · 1 条反证</dd></div></dl><p class="muted">这是演示数据。真实持仓需在“组合”中录入并经过 IPS 校验。</p><div class="modal-actions"><button type="button" class="ghost" data-modal-close>关闭</button></div>`);
  }

  function openModal(html) {
    const modal = $('#modal');
    $('#modalBody').innerHTML = html;
    $$('[data-modal-close]', modal).forEach(b => b.addEventListener('click', () => modal.close()));
    if (!modal.open) modal.showModal();
  }

  function openGuide() {
    openModal(`<p class="eyebrow">DEMO SCRIPT / 15 MIN</p><h2>怎么演示这份工作台</h2><p>先讲“为什么不是仪表盘”，再走一条决策链，最后落到“客户能复核”。</p><ol class="evidence"><li><b>1 分钟 · 封面：</b>“这不是另一个行情软件，是一张可审计的案卷。”</li><li><b>2 分钟 · 今日：</b>点 600519 行，讲单票 15.8% 越界，数据时点/证据/反证都在。</li><li><b>2 分钟 · 研究：</b>切“因子/回测/反证”，说“结论先不写成建议”。</li><li><b>2 分钟 · 决策：</b>选 A/B/C，确认一次，去记忆看记录。</li><li><b>1 分钟 · 报告：</b>打印/存 PDF，讲“事实、推断、决策分离”。</li></ol><p class="muted">不要承诺收益；不要说是实盘；不要点“自动交易”（没有这个按钮）。</p><div class="modal-actions"><button type="button" class="primary" data-modal-close>开始演示</button></div>`);
  }

  function openAI() {
    openModal(`<p class="eyebrow">AI / EVIDENCE CHAIN</p><h2>AI 对话演示</h2>
      <div class="ai-video-wrap">
        <video id="aiVideo" controls autoplay muted playsinline preload="auto" poster="assets/ai-chat-demo-poster.jpg">
          <source src="assets/ai-chat-demo.mp4" type="video/mp4">
        </video>
      </div>
      <p class="muted">AI 不替你拍板：它先查权重/IPS/公告，再给证据、反证和边界。视频为演示录制。</p>
      <div class="modal-actions"><button type="button" class="ghost" data-modal-close>关闭</button></div>`);
    const video = $('#aiVideo');
    if (video) {
      video.currentTime = 0;
      const started = video.play();
      if (started && typeof started.catch === 'function') started.catch(() => {});
    }
  }

  function openRebalance() {
    openModal(`<p class="eyebrow">REBALANCE / DEMO</p><h2>再平衡建议</h2><p>只做一次小步修正：把 600519 从 15.8% 降到 15.0%，差额转入国债 ETF。</p><dl class="kvs"><div><dt>卖出 600519.SH</dt><dd>约 ¥45,000</dd></div><div><dt>买入 511010.SH</dt><dd>约 ¥45,000</dd></div><div><dt>预计交易成本</dt><dd>约 ¥90</dd></div><div><dt>执行后单票</dt><dd>15.0%</dd></div></dl><p class="muted">演示不会下真单；确认后只写入一条“再平衡”记忆。</p><div class="modal-actions"><button type="button" class="ghost" data-modal-close>取消</button><button type="button" class="primary" id="rebalanceConfirm">确认（演示）</button></div>`);
    $('#rebalanceConfirm').addEventListener('click', () => {
      addDecision({ title: '再平衡：600519 降至 15%', choice: '执行小步再平衡', note: '卖出约 4.5 万元，转入国债 ETF；交易成本约 90 元。' });
      $('#modal').close(); toast('已写入演示记忆');
    });
  }

  function addDecision(d) {
    const now = new Date();
    const date = `2026-12-${String(now.getDate()).padStart(2, '0')}`;
    state.decisions.push({ id: 'd-' + Date.now(), date, status: '待复盘', ...d });
    saveDecisions(); renderMemory(); renderReport();
  }

  function confirmDecision() {
    const o = OPTIONS.find(x => x.id === state.selected);
    if (!o) return;
    openModal(`<p class="eyebrow">CONFIRM / ${o.id}</p><h2>${o.title}</h2><p>${o.sub}</p><label class="check"><input type="checkbox" id="c1"> 我知道这不是实盘，不会自动下单。</label><label class="check"><input type="checkbox" id="c2"> 我接受这个选择的机会成本。</label><label class="check"><input type="checkbox" id="c3"> 我会在下一季复盘，而不是只看结果。</label><div class="modal-actions"><button type="button" class="ghost" data-modal-close>取消</button><button type="button" class="primary" id="decisionConfirm" disabled>写入记忆</button></div>`);
    const btn = $('#decisionConfirm');
    const checks = ['#c1', '#c2', '#c3'].map(s => $(s));
    checks.forEach(c => c.addEventListener('change', () => btn.disabled = !checks.every(x => x.checked)));
    btn.addEventListener('click', () => {
      addDecision({ title: o.title, choice: o.kicker, note: o.sub });
      $('#modal').close(); showView('memory'); toast('决策已写入记忆');
    });
  }

  function bind() {
    document.addEventListener('click', (e) => {
      const go = e.target.closest('[data-go]');
      if (go) { showView(go.dataset.go); return; }
      const asset = e.target.closest('[data-asset]');
      if (asset) { openAsset(asset.dataset.asset); return; }
      const ticker = e.target.closest('[data-ticker]');
      if (ticker) { state.ticker = ticker.dataset.ticker; state.tab = 'overview'; renderResearch(); return; }
      const open = e.target.closest('[data-open="guide"]');
      if (open) { openGuide(); return; }
      const ai = e.target.closest('[data-open="ai"]');
      if (ai) { openAI(); return; }
    });
    $('#themeBtn').addEventListener('click', () => setTheme(state.theme === 'dark' ? 'light' : 'dark'));
    $('#resetBtn').addEventListener('click', () => {
      localStorage.removeItem('ad-demo-decisions'); localStorage.removeItem('ad-demo-watch');
      state.watch = []; state.decisions = [...SEED]; state.selected = null;
      renderMemory(); renderReport(); renderDecision(); toast('演示记录已重置');
    });
    $('#rebalanceBtn').addEventListener('click', openRebalance);
    $('#confirmBtn').addEventListener('click', confirmDecision);
    $('#printBtn').addEventListener('click', () => window.print());
    $('#watchBtn').addEventListener('click', () => {
      if (state.watch.includes(state.ticker)) state.watch = state.watch.filter(x => x !== state.ticker);
      else state.watch.push(state.ticker);
      localStorage.setItem('ad-demo-watch', JSON.stringify(state.watch));
      renderResearch(); toast(state.watch.includes(state.ticker) ? '已加入观察' : '已移出观察');
    });
    $('#ticker').addEventListener('change', (e) => {
      const v = e.target.value.trim().toUpperCase();
      if (STOCKS[v]) { state.ticker = v; renderResearch(); }
      else toast('演示只内置 5 个标的');
      e.target.value = state.ticker;
    });
    $('#r-tabs').addEventListener('click', (e) => {
      const b = e.target.closest('[data-tab]'); if (!b) return;
      state.tab = b.dataset.tab; renderResearchPanel();
    });
    $('#modal').addEventListener('click', (e) => {
      if (e.target === $('#modal')) $('#modal').close();
    });
    window.addEventListener('hashchange', () => showView(location.hash.slice(1) || 'today', false));
  }

  setTheme(state.theme);
  bind();
  renderToday(); renderPortfolio(); renderResearch(); renderDecision(); renderMemory(); renderReport();
  showView(location.hash.slice(1) || 'today', false);
})();
