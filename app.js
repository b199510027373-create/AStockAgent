const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const ACTS = [
  {
    kicker: "01 / 06 · 今日",
    notesKicker: "一屏概览",
    title: "今天，先看什么",
    dek: "先看资产与目标，再看风险，最后才看今天要做什么。",
    points: [
      ["资产", "净资产、证券市值与现金，各自带数据时点。"],
      ["目标", "家庭流动性、退休储备、子女教育，差多少一眼看到。"],
      ["行动", "只列今天真正需要确认的三件事。"],
    ],
    img: "./assets/shots/today.webp",
    alt: "AStockAgent 今日驾驶舱：净资产、目标与风险",
  },
  {
    kicker: "02 / 06 · 组合",
    notesKicker: "组合",
    title: "组合不是一张饼图",
    dek: "配置、集中度、回撤与再平衡，放在同一张表上。",
    points: [
      ["配置", "股、债、现金与另类的真实权重，不用估算。"],
      ["风险", "前十大集中度、beta、近一年最大回撤。"],
      ["动作", "偏离 IPS 的缺口，直接给出再平衡方向。"],
    ],
    img: "./assets/shots/portfolio.webp",
    alt: "AStockAgent 组合页：配置、风险与再平衡",
  },
  {
    kicker: "03 / 06 · 研究",
    notesKicker: "研究",
    title: "研究从标的开始，不从指标开始",
    dek: "标的、因子、回测、策略实验室，都是同一张研究卡的不同侧面。",
    points: [
      ["标的", "单股快照、关键价位、行业与风格暴露。"],
      ["验证", "因子 IC、分层收益、参数优化与 Walk-forward。"],
      ["边界", "研究结论只用于研究，不自动写入决策。"],
    ],
    img: "./assets/shots/research.webp",
    alt: "AStockAgent 研究页：标的、因子与回测入口",
  },
  {
    kicker: "04 / 06 · 决策",
    notesKicker: "决策",
    title: "决策不是结论，是一份备忘录",
    dek: "三个方案、证据、反证与认错条件，最后才是一句建议。",
    points: [
      ["选项", "加仓、再平衡、什么都不做，都要被认真比较。"],
      ["证据", "每个数字带数据时点、口径与来源。"],
      ["边界", "决策权归用户；系统不自动下单。"],
    ],
    img: "./assets/shots/decision.webp",
    alt: "AStockAgent 决策页：方案、证据与备忘录",
  },
  {
    kicker: "05 / 06 · 记忆",
    notesKicker: "记忆",
    title: "记住为什么，而不只是记住结果",
    dek: "当时的判断、置信度与反证，三个月后还能翻出来复核。",
    points: [
      ["决策日志", "每次确认的建议、选项与理由。"],
      ["结果复盘", "赚了还是亏了，是否因为原来的理由。"],
      ["预测台账", "把预测变成可评分的记录，而不是故事。"],
    ],
    img: "./assets/shots/memory.webp",
    alt: "AStockAgent 记忆页：决策日志与结果复盘",
  },
  {
    kicker: "06 / 06 · 报告",
    notesKicker: "报告",
    title: "把一季度的判断，写成可复核的报告",
    dek: "净值、归因、决策、风险与目标进度，事实与推断分开写。",
    points: [
      ["季报", "一页看懂这个季度发生了什么。"],
      ["归因", "收益来自配置、选择还是运气。"],
      ["导出", "PDF / HTML / PNG，带数据时点与限制。"],
    ],
    img: "./assets/shots/reports.webp",
    alt: "AStockAgent 报告页：季报、归因与导出",
  },
];

const WALK = [
  {
    kicker: "01 / 问题",
    title: "现金 31%，要不要加仓？",
    dek: "示例家族在 2026-12-04 的真实问题：现金比例高于 IPS 上限，但组合集中度也在高位。先不急着给答案。",
    body: `
      <dl class="memo">
        <div><dt>现状</dt><dd>现金 ¥587,500，占总资产 10.3%；加上货币基金后 31%。</dd></div>
        <div><dt>约束</dt><dd>IPS 规定现金+货基不超过 25%；前十大不超过 55%。</dd></div>
        <div><dt>问题</dt><dd>如果加仓，集中度会更高；如果不加，现金继续拖累目标进度。</dd></div>
      </dl>`,
  },
  {
    kicker: "02 / 证据",
    title: "先把证据摊开",
    dek: "四个数字，来自同一张案卷；不是从四个页面拼出来的。",
    body: `
      <div class="evidence">
        <div><span>现金 + 货基</span><strong>31%</strong><small>高于 IPS 上限 25%</small></div>
        <div><span>前十大集中度</span><strong>58%</strong><small>高于 IPS 上限 55%</small></div>
        <div><span>近一年最大回撤</span><strong>-12.4%</strong><small>仍在风险预算内</small></div>
        <div><span>流动性覆盖</span><strong>1.6×</strong><small>12 个月支出覆盖</small></div>
      </div>`,
  },
  {
    kicker: "03 / 选项",
    title: "三个选项，没有标准答案",
    dek: "先选一个方向；下一步才写建议与反证。",
    body: `
      <div class="options" role="group" aria-label="三个方案">
        <button type="button" class="option" data-opt="add"><b>A</b><span>加仓权益，把现金降到 25%</span><em>提高目标进度；集中度上升</em></button>
        <button type="button" class="option is-selected" data-opt="rebalance"><b>B</b><span>再平衡：卖出部分集中持仓，补债券与现金</span><em>降低集中度；牺牲部分收益</em></button>
        <button type="button" class="option" data-opt="nothing"><b>C</b><span>什么都不做，等下一次季报</span><em>避免频繁交易；缺口继续</em></button>
      </div>
      <p class="small" style="margin-top:14px;color:#7F7B72">选择只用于演示，不会写入账户，也不会产生交易。</p>`,
  },
  {
    kicker: "04 / 备忘录",
    title: "写下来，才算决策",
    dek: "建议、反证、认错条件，缺一不可。",
    body: `
      <dl class="memo">
        <div><dt>建议</dt><dd>选 B：再平衡。卖出 6% 的单一持仓，补 4% 债券与 2% 现金，把现金降到 25% 以内。</dd></div>
        <div><dt>反证</dt><dd>如果卖出后该标的继续上涨，组合会跑输；如果债券在加息中回撤，再平衡的防御性会失效。</dd></div>
        <div><dt>认错条件</dt><dd>再平衡后 3 个月，若组合回撤超过 8%，或现金再次高于 30%，重新评估 IPS 与执行节奏。</dd></div>
        <div><dt>执行</dt><dd class="warn">等待用户确认；系统不自动下单。</dd></div>
      </dl>`,
  },
];

let current = 0;
let autoTimer = null;
let autoOn = false;
let lastFocus = null;
let activePanel = null;
let walkIndex = 0;

const body = document.body;
const siteHead = $("#siteHead");
const cover = $("#cover");
const desk = $("#desk");
const shot = $("#shot");
const plate = $("#plate");
const stage = $(".stage");
const actKicker = $("#actKicker");
const notesKicker = $("#notesKicker");
const actTitle = $("#actTitle");
const actDek = $("#actDek");
const actPoints = $("#actPoints");
const counter = $("#counter");
const hint = $("#hint");
const autoBtn = $("#autoBtn");
const live = $("#live");

function renderAct(index, announce = false) {
  current = (index + ACTS.length) % ACTS.length;
  const act = ACTS[current];
  actKicker.textContent = act.kicker;
  notesKicker.textContent = act.notesKicker;
  actTitle.textContent = act.title;
  actDek.textContent = act.dek;
  actPoints.innerHTML = act.points
    .map(([k, v]) => `<li><strong>${k}</strong><span>${v}</span></li>`)
    .join("");
  counter.textContent = `${String(current + 1).padStart(2, "0")} / 06`;
  shot.alt = act.alt;
  if (shot.getAttribute("src") !== act.img) {
    stage.classList.add("is-changing");
    window.setTimeout(() => {
      shot.src = act.img;
      stage.classList.remove("is-changing");
    }, 120);
  }
  $$("[data-act]").forEach((btn) => {
    const active = Number(btn.dataset.act) === current;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-current", active ? "true" : "false");
  });
  if (announce) live.textContent = `第 ${current + 1} 幕：${act.title}`;
  if (autoOn) resetAuto();
}

function enterDesk(startTour = false) {
  cover.hidden = true;
  siteHead.hidden = false;
  desk.hidden = false;
  body.classList.add("is-desk");
  renderAct(0, true);
  setAuto(startTour);
  $(".index button")?.focus({ preventScroll: true });
}

function showCover() {
  closePanels();
  desk.hidden = true;
  siteHead.hidden = true;
  cover.hidden = false;
  body.classList.remove("is-desk");
  setAuto(false);
  $("[data-enter]")?.focus({ preventScroll: true });
}

function setAuto(on) {
  autoOn = Boolean(on);
  autoBtn.setAttribute("aria-pressed", String(autoOn));
  autoBtn.textContent = autoOn ? "暂停导览" : "自动导览";
  hint.textContent = autoOn ? "自动导览中 · 8 秒 / 幕" : "按 → 翻页 · 空格暂停自动导览";
  if (autoOn) resetAuto();
  else if (autoTimer) {
    window.clearInterval(autoTimer);
    autoTimer = null;
  }
}

function resetAuto() {
  if (autoTimer) window.clearInterval(autoTimer);
  if (!autoOn) return;
  autoTimer = window.setInterval(() => renderAct(current + 1, true), 8000);
}

function openPanel(name) {
  closePanels();
  const panel = document.getElementById(name);
  if (!panel) return;
  lastFocus = document.activeElement;
  activePanel = panel;
  panel.hidden = false;
  body.style.overflow = "hidden";
  if (name === "walk") renderWalk(0);
  panel.querySelector(".close, button")?.focus({ preventScroll: true });
  live.textContent = name === "walk" ? "打开决策走读" : name === "about" ? "打开关于" : "结束导览";
}

function closePanels() {
  $$(".panel").forEach((p) => { p.hidden = true; });
  $("#lightbox").hidden = true;
  activePanel = null;
  body.style.overflow = "";
  if (lastFocus && document.contains(lastFocus)) {
    lastFocus.focus({ preventScroll: true });
  }
  lastFocus = null;
}

function renderWalk(index) {
  walkIndex = (index + WALK.length) % WALK.length;
  const step = WALK[walkIndex];
  $("#walkKicker").textContent = step.kicker;
  $("#walkTitle").textContent = step.title;
  $("#walkDek").textContent = step.dek;
  $("#walkContent").innerHTML = step.body;
  $("#walkCounter").textContent = `${String(walkIndex + 1).padStart(2, "0")} / 04`;
  $$(".walk-steps [data-step]").forEach((btn) => {
    btn.classList.toggle("is-active", Number(btn.dataset.step) === walkIndex);
  });
  $("#walkBody").focus({ preventScroll: true });
}

function openLightbox() {
  const lb = $("#lightbox");
  $("#lightboxImg").src = shot.src;
  $("#lightboxImg").alt = shot.alt;
  lastFocus = document.activeElement;
  lb.hidden = false;
  lb.querySelector(".close")?.focus();
  activePanel = lb;
}

document.addEventListener("click", (event) => {
  const enter = event.target.closest("[data-enter]");
  if (enter) return enterDesk(false);
  const tour = event.target.closest("[data-tour]");
  if (tour) return enterDesk(true);
  const act = event.target.closest("[data-act]");
  if (act) return renderAct(Number(act.dataset.act), true);
  const open = event.target.closest("[data-open]");
  if (open) return openPanel(open.dataset.open);
  const close = event.target.closest("[data-close]");
  if (close) return closePanels();
  const coverBtn = event.target.closest("[data-cover]");
  if (coverBtn) return showCover();
  const step = event.target.closest("[data-step]");
  if (step) return renderWalk(Number(step.dataset.step));
  const opt = event.target.closest("[data-opt]");
  if (opt) {
    $$(".option").forEach((el) => el.classList.remove("is-selected"));
    opt.classList.add("is-selected");
    return;
  }
  if (event.target === $("#lightbox")) return closePanels();
});

$("#prevBtn").addEventListener("click", () => renderAct(current - 1, true));
$("#nextBtn").addEventListener("click", () => renderAct(current + 1, true));
$("#autoBtn").addEventListener("click", () => setAuto(!autoOn));
$("#zoomBtn").addEventListener("click", openLightbox);
$("#plate").addEventListener("click", (event) => {
  if (event.target.closest("button")) return;
  openLightbox();
});
$("#walkPrev").addEventListener("click", () => renderWalk(walkIndex - 1));
$("#walkNext").addEventListener("click", () => renderWalk(walkIndex + 1));

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (activePanel) return closePanels();
    return;
  }
  if (activePanel) {
    if (event.key !== "Tab") return;
    const focusables = $$(
      'button:not([disabled]), [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
      activePanel
    ).filter((el) => el.offsetParent !== null);
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault(); first.focus();
    }
    return;
  }
  if (desk.hidden) return;
  if (event.key === "ArrowRight") { event.preventDefault(); renderAct(current + 1, true); }
  if (event.key === "ArrowLeft") { event.preventDefault(); renderAct(current - 1, true); }
  if (event.key === " " && event.target === document.body) {
    event.preventDefault(); setAuto(!autoOn);
  }
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (autoTimer) window.clearInterval(autoTimer);
    autoTimer = null;
  } else if (autoOn) resetAuto();
});

window.addEventListener("hashchange", () => {
  if (location.hash === "#desk") enterDesk(false);
});

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("./sw.js").catch(() => {});
  });
}

/* ---------- theme toggle (static showcase) ---------- */
(() => {
  const root = document.documentElement;
  const key = "astock-showcase-theme";
  const saved = localStorage.getItem(key);
  if (saved === "light" || saved === "dark") root.dataset.theme = saved;
  const sync = () => document.querySelectorAll("[data-theme-toggle]").forEach((el) => {
    el.setAttribute("aria-pressed", root.dataset.theme === "dark" ? "true" : "false");
    el.textContent = root.dataset.theme === "dark" ? "暗 / 明" : "明 / 暗";
  });
  sync();
  document.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-theme-toggle]");
    if (!btn) return;
    root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
    localStorage.setItem(key, root.dataset.theme);
    sync();
  });
})();
