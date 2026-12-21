"""ADR-019 Advisor Shell：6 个工作区 + Context Bar / Tree / Evidence Rail / Tray / 命令面板。

本模块只做「装配与导航」：工作区内容、证据与命令都是纯函数产出的 HTML 或
Gradio 组件，不计算指标、不读行情、不写台账（ARCH-01）。

旧 13 Tab 路由全部保留：标签仍挂在「研究」工作区，``LEGACY_TABS`` /
``resolve_legacy_tab`` 提供兼容查询；未知路由回落到「今日」，不会 404/白屏。
"""

from __future__ import annotations

import datetime
import html
import json
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any

from astock.advisor.decision import (
    BriefValidationError,
    DecisionBrief,
    DecisionError,
    confirm_decision,
)
from astock.advisor.memory import memory_markdown

# ---------------------------------------------------------------------------
# 工作区与模式（ADR-019 §2.2）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Workspace:
    id: str
    title: str
    subtitle: str
    mode: str
    mark: str


WORKSPACES: tuple[Workspace, ...] = (
    Workspace("today", "今日", "组合状态、目标差与今日待办", "观察", "今"),
    Workspace("portfolio", "组合", "配置、风险 X 光、归因与再平衡", "分析", "组"),
    Workspace("research", "研究", "行情、筛选、因子、策略与回测", "分析", "研"),
    Workspace("decision", "决策", "方案、反证、成本与确认", "决策", "决"),
    Workspace("memory", "记忆", "决策日志、结果复盘与经验", "复盘", "忆"),
    Workspace("reports", "报告", "季报/月报、事实清单与导出", "复盘", "报"),
)

WORKSPACE_IDS: tuple[str, ...] = tuple(ws.id for ws in WORKSPACES)
WORKSPACE_BY_ID: dict[str, Workspace] = {ws.id: ws for ws in WORKSPACES}

#: 回退模式专用工作区：不进入 6 个常驻工作区，只在 ASTOCK_LEGACY_REDIRECT=0 时挂载。
LEGACY_WORKSPACE = "legacy"
_LEGACY_WORKSPACE = Workspace(
    LEGACY_WORKSPACE,
    "兼容视图",
    "兼容模式：保留旧版入口",
    "分析",
    "兼",
)

MODES: tuple[str, ...] = ("观察", "分析", "决策", "复盘")
MODE_HINTS: dict[str, str] = {
    "观察": "只看状态与变化，不急着下结论",
    "分析": "拆假设、找证据与反证",
    "决策": "3–5 个方案 + 什么都不做，等用户确认",
    "复盘": "结果对预测，更新经验与权重",
}

DEFAULT_WORKSPACE = "today"
DEFAULT_OBJECT = "我的证券组合"

#: 旧 13 Tab：标签保持原样（含 emoji），只改变承载位置。
LEGACY_TABS: tuple[tuple[str, str], ...] = (
    ("🔍 单股", "single"),
    ("📊 组合", "portfolio"),
    ("📰 简报", "brief"),
    ("🎯 选股", "screener"),
    ("📋 自选", "watchlist"),
    ("💬 AI对话", "agent_chat"),
    ("📈 多周期", "multiperiod"),
    ("📰 每日推荐", "recommend"),
    ("📈 推荐跟踪", "track"),
    ("🧪 回测", "backtest"),
    ("🧪 参数优化", "optimize"),
    ("📊 因子 IC", "factor_ic"),
    ("🧪 策略实验室", "strategy_lab"),
)
LEGACY_TAB_LABELS: tuple[str, ...] = tuple(label for label, _ in LEGACY_TABS)
LEGACY_TOOL_BY_LABEL: dict[str, str] = dict(LEGACY_TABS)
LEGACY_TOOL_BY_KEY: dict[str, str] = {key: label for label, key in LEGACY_TABS}
#: 旧路由别名（英文 key / 无 emoji 标签）都指向研究区。
LEGACY_ROUTES: dict[str, str] = {
    **dict.fromkeys(LEGACY_TAB_LABELS, "research"),
    **{label.replace("🔍 ", "").replace("📊 ", "").replace("📰 ", "").replace("🎯 ", "").replace("📋 ", "").replace("💬 ", "").replace("📈 ", "").replace("🧪 ", ""): "research" for label in LEGACY_TAB_LABELS},
    **{key: "research" for _, key in LEGACY_TABS},
    "组合(研究)": "research",
    "组合（研究）": "research",
    "旧版": "research",
    "legacy": "research",
}


def _legacy_tab_aliases() -> dict[str, tuple[str, str]]:
    """旧 Tab 的单一别名表：标签、去 emoji、key、无空格写法。"""
    aliases: dict[str, tuple[str, str]] = {}
    for legacy_label, key in LEGACY_TABS:
        clean_label = legacy_label.split(" ", 1)[1]
        for candidate in (
            legacy_label,
            clean_label,
            key,
            legacy_label.replace(" ", ""),
            clean_label.replace(" ", ""),
        ):
            alias = candidate.strip().casefold()
            if alias:
                aliases[alias] = (legacy_label, key)
    # 「组合」同时是 Portfolio 工作区标题；用显式后缀保留旧 Tab 入口（评审 iss-mxg9o244）。
    aliases["组合(研究)"] = ("📊 组合", "portfolio")
    aliases["组合（研究）"] = ("📊 组合", "portfolio")
    return aliases


_LEGACY_TAB_ALIASES = _legacy_tab_aliases()


def get_workspace(workspace_id: str) -> Workspace:
    """按 id 取工作区；未知 id 回落到「今日」。"""
    if workspace_id == LEGACY_WORKSPACE:
        return _LEGACY_WORKSPACE
    return WORKSPACE_BY_ID.get(workspace_id, WORKSPACE_BY_ID[DEFAULT_WORKSPACE])


def normalize_workspace(value: str | None) -> str:
    """把 id / 中文名 / 旧 Tab 标签统一成工作区 id。

    旧路由由 ``astock.advisor.research.resolve_route`` 统一解析；默认深链到
    Research，``ASTOCK_LEGACY_REDIRECT=0`` 时返回 ``legacy`` 回退工作区。
    """
    if not value:
        return DEFAULT_WORKSPACE
    from astock.advisor.research import resolve_route

    return resolve_route(value).workspace


def resolve_legacy_tab(value: str) -> tuple[str, str] | None:
    """旧 Tab 标签/去 emoji 名称/英文 key →（标签, 工具 key）；未知返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    return _LEGACY_TAB_ALIASES.get(text.casefold())


def workspace_visibility(active: str) -> dict[str, bool]:
    """同一时刻只有一个工作区可见；含回退工作区的 visible 映射。"""
    active_id = normalize_workspace(active)
    visibility = {ws.id: ws.id == active_id for ws in WORKSPACES}
    visibility[LEGACY_WORKSPACE] = active_id == LEGACY_WORKSPACE
    return visibility


# ---------------------------------------------------------------------------
# 上下文状态
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ContextState:
    """顶栏 Context Bar 的状态：对象、时间窗、数据时点、模式。"""

    workspace: str = DEFAULT_WORKSPACE
    mode: str = "观察"
    obj: str = DEFAULT_OBJECT
    obj_kind: str = "组合"
    window: str = "近 20 个交易日"
    caliber: str = "qfq · 收盘"
    data_as_of: str = "—"
    view_time: str = "—"
    source: str = "Tushare（唯一数据源）"

    @property
    def title(self) -> str:
        return get_workspace(self.workspace).title


def _now_label() -> str:
    """回调内取当前时刻：常驻进程不能复用构建期 view_time（评审 iss-mxf558st）。"""
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def state_for_workspace(
    value: str | None,
    *,
    obj: str = DEFAULT_OBJECT,
    obj_kind: str = "组合",
    window: str = "近 20 个交易日",
    caliber: str = "qfq · 收盘",
    data_as_of: str = "—",
    view_time: str = "—",
    source: str = "Tushare（唯一数据源）",
) -> ContextState:
    """切换工作区时生成新状态；模式跟随工作区默认值。"""
    ws = get_workspace(normalize_workspace(value))
    return ContextState(
        workspace=ws.id,
        mode=ws.mode,
        obj=obj,
        obj_kind=obj_kind,
        window=window,
        caliber=caliber,
        data_as_of=data_as_of,
        view_time=view_time,
        source=source,
    )


def workspace_plate(workspace_id: str) -> str:
    """版号：PLATE 0N/06；兼容视图不带编号。"""
    if workspace_id not in WORKSPACE_IDS:
        return "PLATE —/06"
    return f"PLATE {WORKSPACE_IDS.index(workspace_id) + 1:02d}/06"


def context_bar_fields(state: ContextState) -> list[tuple[str, str, bool]]:
    """（标签, 值, 是否等宽）——对象护照的公开字段，测试与 HTML 共用。"""
    trust = "本地缓存 · alpha 未证明" if state.data_as_of not in {"", "—"} else "未同步 · alpha 未证明"
    return [
        ("对象", f"{state.obj_kind} · {state.obj}", False),
        ("口径", state.caliber, False),
        ("数据时点", state.data_as_of, True),
        ("视图时点", state.view_time, True),
        ("信任状态", trust, False),
        ("模式", state.mode, False),
    ]


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def render_context_bar_html(state: ContextState) -> str:
    """对象护照：对象、口径、数据时点、信任状态、模式 + 命令入口。"""
    fields = "".join(
        f'<div class="ad-bar-field"><span class="ad-kicker">{_e(label)}</span>'
        f'<span class="ad-bar-value{" ad-mono" if mono else ""}">{_e(value)}</span></div>'
        for label, value, mono in context_bar_fields(state)
    )
    return (
        f'<div class="ad-bar-meta" data-workspace="{_e(state.workspace)}" '
        f'data-plate="{_e(workspace_plate(state.workspace))}">{fields}</div>'
    )


def render_brand_html() -> str:
    return (
        '<div class="ad-brand">'
        '<span class="ad-brand-mark">A</span>'
        '<span><span class="ad-brand-name">AStockAgent</span>'
        '<span class="ad-brand-sub">校准台 · CALIBRATION DESK</span></span>'
        "</div>"
    )


def render_mobile_nav_html(active: str, *, legacy: bool = False) -> str:
    """移动/平板可见的案卷索引：当前工作区 + 可展开的六项抽屉。

    390px 没有左栏空间；可见树在 ≤720px 隐藏后，必须有真实可达的入口。
    抽屉按钮与隐藏 radio 使用同一状态，避免出现第二套导航真相。
    """
    active_id = normalize_workspace(active)
    items: list[tuple[str, str, str]] = [
        (ws.id, ws.title, f"{WORKSPACE_IDS.index(ws.id) + 1:02d}") for ws in WORKSPACES
    ]
    if legacy:
        items.append((LEGACY_WORKSPACE, "兼容视图", "—"))
    active_title = next((title for wid, title, _ in items if wid == active_id), "今日")
    rows = ""
    for wid, title, no in items:
        current = ' aria-current="page"' if wid == active_id else ""
        rows += (
            f'<li><button type="button" data-ad-mobile-jump="{_e(wid)}"{current}>'
            f'<span class="ad-mono">{_e(no)}</span><span>{_e(title)}</span></button></li>'
        )
    return (
        '<div class="ad-mobile-shell" data-active="' + _e(active_id) + '">'
        '<nav class="ad-mobile-nav" aria-label="案卷索引">'
        '<button type="button" class="ad-mobile-current" id="ad-mobile-current"'
        ' aria-expanded="false" aria-controls="ad-mobile-drawer">'
        '<span class="ad-kicker">当前案卷</span>'
        f'<span class="ad-mobile-current-title">{_e(active_title)}</span></button>'
        '<button type="button" class="ad-mobile-index" data-ad-mobile-open'
        ' aria-controls="ad-mobile-drawer">案卷索引 <span aria-hidden="true">↗</span></button>'
        "</nav>"
        '<div class="ad-mobile-drawer" id="ad-mobile-drawer" hidden>'
        '<div class="ad-mobile-drawer-head"><span>案卷索引 · CASE SPINE</span>'
        '<button type="button" data-ad-mobile-close>关闭</button></div>'
        f'<ul role="list">{rows}</ul></div>'
        "</div>"
    )


# ---------------------------------------------------------------------------
# 工作区画布（静态骨架；数据接入由后续计划项填充）
# ---------------------------------------------------------------------------


def _section(no: str, title: str, body: str) -> str:
    """账簿式章节：编号 + 标题 + 正文，靠发丝线分节，不做卡片。"""
    return (
        '<section class="ad-section">'
        f'<div class="ad-section-head"><span class="ad-section-no ad-mono">{_e(no)}</span>'
        f'<span class="ad-section-title">{_e(title)}</span></div>'
        f"{body}</section>"
    )


def render_research_shelf_html() -> str:
    """研究区工具架：4 组行，替代 13 张能力卡（spec v2.0 §5.4）。"""
    groups = (
        (
            "01",
            "标的",
            "单股 · 多周期 · 自选",
            "一个对象一张版；名称 + 一句用途 + 最近运行时间/状态。",
        ),
        (
            "02",
            "组合",
            "组合 · 简报",
            "多标的的组合与相关性；组合研究不自动写 Decision。",
        ),
        (
            "03",
            "信号",
            "选股 · 每日推荐 · 推荐跟踪",
            "条件筛选、每日候选与推荐后表现；每条结论都带数据时点。",
        ),
        (
            "04",
            "验证",
            "回测 · 参数优化 · 因子 IC · 策略实验室 · AI 对话",
            "成本、滑点、限价与幸存者偏差必须写进结果；样本外才算验证。",
        ),
    )
    rows = "".join(
        '<div class="ad-shelf-row">'
        f'<span class="ad-shelf-no ad-mono">{_e(no)}</span>'
        f'<span class="ad-shelf-name">{_e(name)}</span>'
        f'<span class="ad-shelf-tools">{_e(tools)}</span>'
        f'<span class="ad-shelf-note">{_e(note)}</span>'
        "</div>"
        for no, name, tools, note in groups
    )
    return (
        '<div class="ad-shelf ad-mt">'
        '<div class="ad-shelf-head"><span>工具架 / TOOL SHELF</span>'
        '<span>4 组 · 13 项能力</span></div>'
        f"{rows}</div>"
    )


def render_decision_phases_html() -> str:
    """决策三拍：Frame → Contest → Red Team → Sign；不伪造进度。"""
    phases = (
        ("01", "Frame", "把问题写成可证伪的 Brief：时点、期限、选项、认错条件。"),
        ("02", "Contest", "方案对照：证据、概率、成本、最坏情况；含「什么都不做」。"),
        ("03", "Red Team", "最强反方论点与证伪条件；反证与正证同权重。"),
        ("04", "Sign", "你显式确认；只写 Ledger 与记忆，不自动下单。"),
    )
    rows = "".join(
        '<div class="ad-phase">'
        f'<span class="ad-phase-no ad-mono">{_e(no)}</span>'
        f'<span class="ad-phase-name">{_e(name)}</span>'
        f'<span class="ad-phase-note">{_e(note)}</span>'
        "</div>"
        for no, name, note in phases
    )
    return f'<div class="ad-phases">{rows}</div>'


def _metric(label: str, caption: str) -> str:
    """Folio KPI 行：标签/数字/口径放在同一条 hairline 账目里，不是卡片。"""
    return (
        '<div class="ad-kpi">'
        f'<span class="ad-kpi-label">{_e(label)}</span>'
        '<span class="ad-kpi-value">—</span>'
        '<span class="ad-kpi-meta">口径</span>'
        f'<span class="ad-kpi-note">{_e(caption)}</span>'
        "</div>"
    )


def _card(title: str, body: str) -> str:
    return (
        '<div class="ad-card">'
        f'<div class="ad-card-title">{_e(title)}</div>'
        f"{body}</div>"
    )


def _empty(text: str) -> str:
    return f'<div class="ad-empty">{_e(text)}</div>'


def _page_head(title: str, subtitle: str, tag: str, workspace_id: str | None = None) -> str:
    plate_id = workspace_id or next(
        (ws.id for ws in WORKSPACES if ws.title == title), None
    )
    plate = workspace_plate(plate_id) if plate_id else ""
    plate_html = (
        f'<div class="ad-plate-no">{_e(plate)} · {_e(title)}</div>' if plate else ""
    )
    return (
        '<div class="ad-page-head"><div>'
        f"{plate_html}"
        f'<div class="ad-page-title">{_e(title)}</div>'
        f'<div class="ad-page-sub">{_e(subtitle)}</div>'
        f'</div><span class="ad-tag ad-tag-accent">{_e(tag)}</span></div>'
    )


_TODAY_HTML = (
    _page_head("今日", "今天我的证券资产怎么样、目标差多少、风险在哪、今天要决策什么。", "观察")
    + '<h2 class="ad-section-title">01 一屏概览</h2>'
    + '<div class="ad-kpi-row">'
    + _metric("组合净值", "口径：Tushare 日线 · 前复权信号")
    + _metric("今日盈亏", "含已实现与未实现；导入账本后自动计算")
    + _metric("目标缺口", "对照 IPS 目标配置，非收益承诺")
    + "</div>"
    + _section(
        "02",
        "今日待决策",
        _empty("暂无待确认决策。研究结论进入决策区后，会在这里等待你确认。"),
    )
    + _section(
        "03",
        "风险与反证",
        '<ul class="ad-list">'
        "<li>alpha 尚未被证明；没有结论时，界面会直接说「无 alpha」。</li>"
        "<li>数据只来自 Tushare，可能延迟；所有数字都带数据时点。</li>"
        "<li>反证未加载时，不显示方向性措辞；本工作台不自动下单、不托管资金。</li>"
        "</ul>",
    )
)

_PORTFOLIO_HTML = (
    _page_head("组合", "配置、风险 X 光、压力测试、归因与再平衡。", "分析")
    + '<h2 class="ad-section-title">01 一屏概览</h2>'
    + '<div class="ad-kpi-row">'
    + _metric("证券市值", "仅证券资产：A 股/ETF/指数/公募基金")
    + _metric("最大回撤", "历史回撤，不代表未来")
    + _metric("跟踪误差", "相对 IPS 基准")
    + "</div>"
    + _section(
        "02",
        "配置与偏离",
        '<table><thead><tr><th>资产</th><th class="ad-num">当前</th><th class="ad-num">目标</th>'
        '<th class="ad-num">偏离</th></tr></thead><tbody>'
        '<tr><td>A 股</td><td class="ad-num">—</td><td class="ad-num">—</td><td class="ad-num">—</td></tr>'
        '<tr><td>ETF / 指数</td><td class="ad-num">—</td><td class="ad-num">—</td><td class="ad-num">—</td></tr>'
        '<tr><td>公募基金</td><td class="ad-num">—</td><td class="ad-num">—</td><td class="ad-num">—</td></tr>'
        "</tbody></table>",
    )
    + _section(
        "03",
        "风险 X 光",
        '<ul class="ad-list">'
        "<li>导入持仓后，集中度、行业暴露、风格暴露会自动计算。</li>"
        "<li>压力测试只做情景假设，不预测市场。</li>"
        "<li>非证券资产（房产/私募/保险/信托）不在范围内。</li>"
        "</ul>",
    )
)

_RESEARCH_INTRO_HTML = _page_head(
    "研究",
    "从标的、组合与信号到验证；研究结论在这里形成，进入决策前补齐证据与反证。",
    "分析",
)

_LEGACY_HTML = (
    _page_head("兼容视图", "兼容模式：保留旧版入口，不经过研究工作台。", "分析")
    + _card(
        "兼容模式",
        '<p class="ad-card-note">当前为兼容模式，旧版入口完整保留；关闭兼容开关并重启后，'
        "回到研究工作台。日常研究、决策与报告不受影响。</p>",
    )
    + '<div class="ad-mt"></div>'
)

_DECISION_HTML = (
    _page_head("决策", "3–5 个方案（含「什么都不做」）、证据/概率/成本、Red Team，最后由你确认。", "决策")
    + render_decision_phases_html()
    + _section(
        "01",
        "方案对比",
        '<table><thead><tr><th>方案</th><th>证据</th><th class="ad-num">概率</th>'
        '<th class="ad-num">成本</th><th>IPS 适配</th></tr></thead><tbody>'
        '<tr><td>方案 A · 待研究结论</td><td>—</td><td class="ad-num">—</td><td class="ad-num">—</td><td>—</td></tr>'
        '<tr><td>方案 B · 待研究结论</td><td>—</td><td class="ad-num">—</td><td class="ad-num">—</td><td>—</td></tr>'
        '<tr><td>方案 C · 待研究结论</td><td>—</td><td class="ad-num">—</td><td class="ad-num">—</td><td>—</td></tr>'
        '<tr><td>什么都不做</td><td>保持现状，等待更好证据</td><td class="ad-num">—</td>'
        '<td class="ad-num">0</td><td>始终可选</td></tr>'
        "</tbody></table>",
    )
    + _section(
        "02",
        "Red Team",
        _empty("接入研究结论后，这里列出最强反方论点与证伪条件；反证与正证同权重。"),
    )
    + _section(
        "03",
        "确认与认错条件",
        '<ul class="ad-list">'
        "<li>确认前必须写清「什么证据会让我认错」。</li>"
        "<li>确认动作只写 ledger；不自动下单、不托管资金。</li>"
        "<li>唯一 orchestrated moment：封印并写入 Ledger，任何组合动作都必须由你显式确认。</li>"
        "</ul>",
    )
)

_MEMORY_HTML = (
    _page_head("记忆", "决策日志、结果复盘、预测台账与经验教训；历史不可篡改。", "复盘")
    + _card(
        "决策日志",
        '<table><thead><tr><th>日期</th><th>对象</th><th>决策</th><th>结果</th><th>复盘</th></tr></thead>'
        f'<tbody><tr><td colspan="5">{_empty("暂无决策记录。用户在决策区确认后，记录会出现在这里。")}</td></tr>'
        "</tbody></table>",
    )
    + '<div class="ad-grid-2 ad-mt">'
    + _card("预测台账", _empty("尚未登记预测。"))
    + _card("经验教训", _empty("复盘后沉淀的经验会累积在这里。"))
    + "</div>"
)

def decision_sample_json(
    decision_id: str | None = None,
    as_of: date | None = None,
) -> str:
    """返回一份可直接载入决策区的合法 Brief 示例（只读模板，不写 ledger）。"""
    day = as_of or date.today()
    due = day + timedelta(days=90)
    decision_id = decision_id or f"dec-ui-{day:%Y%m%d}-{uuid.uuid4().hex[:6]}"

    def evidence(evidence_id: str, title: str, kind: str) -> dict[str, Any]:
        return {
            "evidence_id": evidence_id,
            "title": title,
            "kind": kind,
            "source": "本地研究台示例数据",
            "as_of": day.isoformat(),
            "url": "",
            "note": "示例：确认前请替换为真实证据",
        }

    def option(
        option_id: str,
        title: str,
        action: str,
        summary: str,
        *,
        opportunity_bps: float = 0.0,
        fee_bps: float = 0.0,
    ) -> dict[str, Any]:
        return {
            "option_id": option_id,
            "title": title,
            "action": action,
            "summary": summary,
            "evidence": [evidence(f"ev-{option_id}", f"{title} 的依据", "fact")],
            "scenarios": [
                {
                    "scenario_id": f"sc-{option_id}",
                    "name": "基准情景",
                    "probability": 1.0,
                    "description": "按当前信息推演，不构成收益承诺",
                    "expected_return": 0.02 if action != "do_nothing" else 0.0,
                }
            ],
            "cost": {
                "fee_bps": fee_bps,
                "tax_bps": 0.0,
                "slippage_bps": 4.0 if action != "do_nothing" else 0.0,
                "impact_bps": 2.0 if action != "do_nothing" else 0.0,
                "opportunity_bps": opportunity_bps,
                "absolute_amount": 0.0,
                "currency": "CNY",
                "note": "示例成本，确认前按真实规模重算",
            },
            "ips_fit": {
                "status": "pass",
                "summary": "示例：未触发 IPS 限制",
                "checks": ["配置区间", "单一标的集中度", "成本纪律"],
            },
            "pros": ["保留决策权", "可复核"],
            "cons": ["示例数据不代表真实结论"],
        }

    payload = {
        "schema_version": 1,
        "decision_id": decision_id,
        "title": "示例：是否调整核心仓位",
        "question": "在数据截止日前，是否把核心仓位降低 5 个百分点？",
        "as_of": day.isoformat(),
        "data_as_of": day.isoformat(),
        "horizon": "未来 3 个月",
        "options": [
            option("hold", "什么都不做", "do_nothing", "保持现状，等待更好的证据。", opportunity_bps=15.0),
            option("trim", "减仓 5%", "sell", "降低集中度，保留现金。", fee_bps=8.0),
            option("add", "加仓 5%", "buy", "在估值回落时提高暴露。", fee_bps=8.0),
        ],
        "recommendation_id": "hold",
        "recommendation_rationale": "示例建议：证据不足时先不行动，等待可证伪的信号。",
        "disconfirming_conditions": [
            "若下季度盈利增速低于预期 10%，则本建议失效。",
            "若政策出现超预期收紧，则重新评估。",
        ],
        "red_team": {
            "strongest_objection": "等待可能错过估值修复。",
            "failure_modes": ["证据更新滞后", "机会成本累积"],
            "hidden_assumptions": ["当前仓位风险可控", "流动性充足"],
            "contrary_evidence": [
                evidence("ev-counter", "反方证据示例", "counter"),
            ],
        },
        "forecasts": [
            {
                "forecast_id": "fc-1",
                "statement": "未来 90 天核心仓位波动率不高于 20%。",
                "probability": 0.6,
                "due_date": due.isoformat(),
                "resolution_criteria": "以本地日线计算 90 日年化波动率。",
            }
        ],
        "status": "draft",
        "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "created_by": "advisor-shell",
        "source_refs": ["demo:decision-room"],
        "no_auto_trade": True,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def parse_decision_brief(text: str) -> DecisionBrief:
    """把决策区 JSON 解析成 Brief；结构非法时抛 DecisionError。"""
    try:
        payload = json.loads(text or "")
    except json.JSONDecodeError as exc:
        raise BriefValidationError(f"Decision Brief 不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise BriefValidationError("Decision Brief 顶层必须是 JSON 对象")
    try:
        return DecisionBrief.from_dict(payload)
    except KeyError as exc:
        raise BriefValidationError(f"Decision Brief 缺少字段：{exc}") from exc


def preview_decision_brief(text: str) -> str:
    """预览 Brief；只读，不写 ledger。"""
    try:
        return parse_decision_brief(text).to_markdown()
    except (DecisionError, TypeError, ValueError) as exc:
        return f"**无法预览**：{exc}"


def confirm_brief_text(text: str, confirmed_by: str) -> tuple[str, str]:
    """用户显式确认后写 ledger，并返回 Memory 的最新 Markdown。"""
    try:
        brief = parse_decision_brief(text)
        record = confirm_decision(brief, confirmed_by=confirmed_by, confirm=True)
    except (DecisionError, TypeError, ValueError) as exc:
        return f"**确认失败**：{exc}", memory_markdown()
    status = (
        f"**已确认并写入 ledger**：`{record.decision_id}`；"
        f"确认人 {record.confirmed_by}；executed={record.executed}。"
        "系统只记录决策，不自动下单。"
    )
    return status, memory_markdown()


_REPORTS_HTML = (
    _page_head("报告", "季报/月报、事实清单、归因与决策记录；可导出 PDF/HTML/PNG。", "复盘")
    + _card(
        "报告清单",
        '<table><thead><tr><th>报告</th><th>周期</th><th>数据时点</th><th>状态</th></tr></thead><tbody>'
        '<tr><td>季度报告</td><td>2026 Q4</td><td>—</td><td><span class="ad-tag">待生成</span></td></tr>'
        '<tr><td>月度报告</td><td>2026-11</td><td>—</td><td><span class="ad-tag">待生成</span></td></tr>'
        '<tr><td>决策记录</td><td>累计</td><td>—</td><td><span class="ad-tag">待生成</span></td></tr>'
        "</tbody></table>",
    )
    + '<div class="ad-grid-2 ad-mt">'
    + _card(
        "导出格式",
        '<p class="ad-card-note">PDF / HTML / PNG；打印与 PDF 固定使用 Light 主题，'
        "每个数字带 data_as_of 与 source。</p>",
    )
    + _card(
        "必须出现的声明",
        '<p class="ad-card-note">非投资建议 · 历史不代表未来 · 数据可能延迟 · alpha 未证明。</p>',
    )
    + "</div>"
)

_WORKSPACE_HTML: dict[str, str] = {
    "today": _TODAY_HTML,
    "portfolio": _PORTFOLIO_HTML,
    "research": _RESEARCH_INTRO_HTML,
    "decision": _DECISION_HTML,
    "memory": _MEMORY_HTML,
    "reports": _REPORTS_HTML,
}


def workspace_html(workspace_id: str) -> str:
    """工作区画布骨架（研究区只留说明，真正的 13 Tab 由 Gradio 组件挂入）。"""
    if workspace_id == LEGACY_WORKSPACE:
        return _LEGACY_HTML
    normalized = normalize_workspace(workspace_id)
    if normalized == LEGACY_WORKSPACE:
        return _LEGACY_HTML
    return _WORKSPACE_HTML[normalized]


# ---------------------------------------------------------------------------
# 右栏证据 + 底部作品栏
# ---------------------------------------------------------------------------


def evidence_items(workspace_id: str, state: ContextState | None = None) -> list[tuple[str, str, str]]:
    """（标签, 值, 语气）：来源/口径/反证/置信度，一屏可扫。"""
    state = state or ContextState(workspace=normalize_workspace(workspace_id))
    base = [
        ("数据来源", state.source, "neutral"),
        ("数据时点", state.data_as_of, "mono"),
        ("口径", "信号 qfq · 成交原始价 · ST 5%", "neutral"),
    ]
    extra: dict[str, list[tuple[str, str, str]]] = {
        "today": [("反证", "尚未加载反证；无结论时不显示方向性措辞", "muted")],
        "portfolio": [("风险", "导入持仓后显示集中度与行业/风格暴露", "muted")],
        "research": [("证据要求", "证据/反证/参数/代码版本缺一不可", "muted")],
        "decision": [
            ("置信度", "—", "mono"),
            ("反证", "最强反方论点尚未生成", "muted"),
            ("红队", "未生成", "muted"),
        ],
        "memory": [("历史", "只追加，不篡改", "neutral")],
        "reports": [("归因", "事实与推断分列", "muted")],
    }
    return base + extra.get(normalize_workspace(workspace_id), [])


def _rail_item(label: str, value: str, tone: str) -> str:
    css = "ad-mono" if tone == "mono" else ""
    return (
        '<div class="ad-rail-item">'
        f'<div class="ad-rail-label">{_e(label)}</div>'
        f'<div class="ad-rail-value {css}">{_e(value)}</div>'
        "</div>"
    )


def render_evidence_html(workspace_id: str, state: ContextState | None = None) -> str:
    items = "".join(_rail_item(label, value, tone) for label, value, tone in evidence_items(workspace_id, state))
    return (
        '<div class="ad-rail-title">证据栏</div>'
        '<div class="ad-rail-label">来源 · 时点 · 口径 · 反证</div>'
        f"{items}"
    )


_ARTIFACT_GROUPS: tuple[tuple[str, str], ...] = (
    ("图表", "K 线、净值、回撤"),
    ("表格", "推荐、跟踪、因子"),
    ("导出", "PDF / HTML / PNG"),
    ("历史版本", "只追加，可回看"),
    ("引用", "文件名 + 页码"),
)


def render_colophon_html(state: ContextState | None = None) -> str:
    """版权页：数据源 / 版本 / 同步 / alpha 未证明 / 不构成建议 / 不自动下单。"""
    state = state or ContextState()
    return (
        '<footer class="ad-colophon" aria-label="版权页">'
        "<span>AStockAgent · 校准台</span>"
        f'<span class="ad-colophon-source">数据源 {_e(state.source)}</span>'
        "<span>研究版本 r-2026.12</span>"
        f"<span>同步 {_e(state.view_time)}</span>"
        '<span class="ad-colophon-alpha">alpha 未证明</span>'
        "<span>不构成投资建议</span>"
        "<span>不自动下单、不托管资金</span>"
        "</footer>"
    )


def render_artifact_tray_html() -> str:
    items = "".join(
        f'<div class="ad-tray-item"><div class="ad-kicker">{_e(name)}</div>'
        f'<div class="ad-card-note">{_e(note)}</div>'
        '<div class="ad-card-note">暂无产物</div></div>'
        for name, note in _ARTIFACT_GROUPS
    )
    return f'<div class="ad-tray-grid">{items}</div>'


DISCLAIMER = "非投资建议 · 历史不代表未来 · 数据可能延迟 · alpha 未证明 · 不自动下单、不托管资金"


# ---------------------------------------------------------------------------
# 命令面板
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Command:
    id: str
    label: str
    kind: str  # workspace / object / decision / action
    workspace: str
    target: str
    hint: str = ""
    keywords: tuple[str, ...] = ()


COMMAND_KIND_LABELS: dict[str, str] = {
    "workspace": "工作区",
    "object": "对象",
    "decision": "决策",
    "action": "动作",
}


def build_command_catalog(
    objects: Iterable[tuple[str, str]] = (),
    decisions: Iterable[tuple[str, str]] = (),
    *,
    legacy_mode: bool = False,
) -> tuple[Command, ...]:
    """工作区 + 对象 + 最近决策的统一命令表。

    ``legacy_mode`` 为真时对象命令落到旧版 Tab 工作区，避免回退模式跳到只有
    提示的 Research 列（评审 iss-mxgbhtuj）。
    """
    commands: list[Command] = []
    for ws in WORKSPACES:
        commands.append(
            Command(
                id=f"ws:{ws.id}",
                label=ws.title,
                kind="workspace",
                workspace=ws.id,
                target=ws.id,
                hint=ws.subtitle,
                keywords=(ws.id, ws.subtitle, ws.mode),
            )
        )
    for code, name in objects:
        text = f"{code} {name}".strip()
        commands.append(
            Command(
                id=f"obj:{code}",
                label=text or code,
                kind="object",
                workspace=LEGACY_WORKSPACE if legacy_mode else "research",
                target=code,
                hint="在兼容视图打开该对象" if legacy_mode else "在研究工作台打开该对象",
                keywords=(code, name),
            )
        )
    for title, detail in decisions:
        commands.append(
            Command(
                id=f"decision:{title}",
                label=title,
                kind="decision",
                workspace="memory",
                target=title,
                hint=detail,
                keywords=(detail, "决策", "复盘"),
            )
        )
    commands.append(
        Command(
            id="decision:recent",
            label="最近决策",
            kind="decision",
            workspace="memory",
            target="recent",
            hint="跳到记忆区查看决策日志与复盘",
            keywords=("决策", "日志", "复盘", "recent"),
        )
    )
    return tuple(commands)


DEFAULT_CATALOG: tuple[Command, ...] = build_command_catalog()


def _normalize_query(value: str | None) -> str:
    return "".join((value or "").split()).casefold()


def _subsequence(needle: str, haystack: str) -> bool:
    iterator = iter(haystack)
    return all(char in iterator for char in needle)


def _score(command: Command, query: str) -> int:
    label = _normalize_query(command.label)
    target = _normalize_query(command.target)
    keywords = [_normalize_query(item) for item in command.keywords]
    if query in (label, target) or query in keywords:
        return 100
    if label.startswith(query) or target.startswith(query):
        return 85
    if query in label or query in target:
        return 70
    for word in keywords:
        if query and query in word:
            return 60
    if _subsequence(query, label):
        return 35
    return 0


def search_commands(
    query: str | None,
    catalog: Sequence[Command] = DEFAULT_CATALOG,
    limit: int = 8,
) -> list[Command]:
    """空查询返回默认入口；否则按匹配度排序，稳定且可预测。"""
    if not _normalize_query(query):
        return list(catalog[:limit])
    normalized = _normalize_query(query)
    scored = [(_score(command, normalized), index, command) for index, command in enumerate(catalog)]
    hits = [(score, index, command) for score, index, command in scored if score > 0]
    hits.sort(key=lambda item: (-item[0], item[1]))
    return [command for _, _, command in hits[:limit]]


def _legacy_command_route(text: str):
    """命令面板优先识别旧 13 Tab：默认回 Research，开关关闭时回 legacy 工作区。"""
    from astock.advisor.research import resolve_route

    decision = resolve_route(text)
    return decision if decision.legacy else None


def handle_command(
    query: str | None,
    catalog: Sequence[Command] = DEFAULT_CATALOG,
) -> tuple[str | None, str | None, str]:
    """命令面板：返回（要跳转的工作区 id 或 None, 对象 target 或 None, 结果 HTML）。

    ``target`` 只在命中 ``kind="object"`` 时返回具体代码，供 app.py 预填单股输入框；
    工作区/决策命令只跳转，不返回 target。旧 13 Tab 名称先走统一路由解析。
    """
    text = (query or "").strip()
    if not text:
        return None, None, (
            '<div class="ad-command-result">输入对象代码、工作区名（今日/组合/研究/决策/记忆/报告）'
            "或「最近决策」；回车跳转。</div>"
        )
    legacy = _legacy_command_route(text)
    if legacy is not None:
        kind = "兼容入口" if legacy.workspace == LEGACY_WORKSPACE else "旧入口"
        return legacy.workspace, None, (
            '<div class="ad-command-result"><div class="ad-command-hit">'
            f"<span>{_e(legacy.reason)}</span>"
            f'<span class="ad-command-kind">{kind}</span>'
            "</div></div>"
        )
    hits = search_commands(text, catalog)
    if not hits:
        return None, None, (
            '<div class="ad-command-result">未找到匹配项。试试工作区名、股票代码，或「最近决策」。</div>'
        )
    rows = "".join(
        '<div class="ad-command-hit">'
        f'<span>{_e(command.label)}{" · " + _e(command.hint) if command.hint else ""}</span>'
        f'<span class="ad-command-kind">{_e(COMMAND_KIND_LABELS.get(command.kind, command.kind))}</span>'
        "</div>"
        for command in hits
    )
    hit = hits[0]
    target = hit.target if hit.kind == "object" else None
    return hit.workspace, target, f'<div class="ad-command-result">{rows}</div>'


def resolve_object_target(
    query: str | None,
    catalog: Sequence[Command] = DEFAULT_CATALOG,
) -> str | None:
    """命令面板 → 对象代码：只有命中 object 命令时才返回 target。"""
    _workspace, target, _hint = handle_command(query, catalog)
    return target


# ---------------------------------------------------------------------------
# Gradio 装配
# ---------------------------------------------------------------------------


@dataclass
class AdvisorShell:
    """构建结果，便于 app.py 与测试拿到组件引用。"""

    workspace_switch: Any
    mode_switch: Any
    command_box: Any
    command_hint: Any
    context_html: Any
    evidence_html: Any
    artifact_html: Any
    workspace_columns: dict[str, Any]
    research_banner: Any
    catalog: tuple[Command, ...]
    base_state: ContextState
    decision_brief: Any = None
    decision_status: Any = None
    memory_output: Any = None
    workspace_markdown: dict[str, Any] | None = None


_TREE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("资产", ("today", "portfolio")),
    ("投研", ("research",)),
    ("决策流", ("decision", "memory")),
    ("交付", ("reports",)),
)


def build_advisor_shell(
    research_builder: Callable[[], Any],
    *,
    objects: Sequence[tuple[str, str]] = (),
    decisions: Sequence[tuple[str, str]] = (),
    obj: str = DEFAULT_OBJECT,
    obj_kind: str = "组合",
    window: str = "近 20 个交易日",
    data_as_of: str = "—",
    view_time: str = "—",
    source: str = "Tushare（唯一数据源）",
    workspace_markdown: Mapping[str, str] | None = None,
) -> AdvisorShell:
    """在调用方的 ``gr.Blocks`` 上下文里装配整个 Advisor Shell。

    只允许在读档/展示层调用；``research_builder`` 负责挂旧 13 Tab。
    ``workspace_markdown`` 用于把 Today/Portfolio 的真实计算结果（含数据时点与
    证据索引）渲染进对应工作区；缺省时保留静态骨架。
    """
    import gradio as gr

    markdown_by_workspace = dict(workspace_markdown or {})

    from astock.advisor.research import legacy_redirect_enabled

    legacy_mode = not legacy_redirect_enabled()
    catalog = build_command_catalog(objects, decisions, legacy_mode=legacy_mode)
    base = ContextState(
        workspace=DEFAULT_WORKSPACE,
        mode=get_workspace(DEFAULT_WORKSPACE).mode,
        obj=obj,
        obj_kind=obj_kind,
        window=window,
        data_as_of=data_as_of,
        view_time=view_time,
        source=source,
    )

    with gr.Column(elem_id="advisor-shell"):
        workspace_state = gr.State(base.workspace)
        with gr.Row(elem_classes=["ad-context-bar"]):
            gr.HTML(render_brand_html(), scale=2, min_width=210)
            context_html = gr.HTML(
                render_context_bar_html(base), elem_id="ad-context-meta", scale=8, min_width=620
            )
            workspace_choices = [(ws.title, ws.id) for ws in WORKSPACES]
            if legacy_mode:
                workspace_choices.append(("兼容视图", LEGACY_WORKSPACE))
            workspace_switch = gr.Radio(
                choices=workspace_choices,
                value=base.workspace,
                show_label=False,
                container=False,
                scale=6,
                min_width=360,
                elem_id="ad-workspaces",
            )
            mode_switch = gr.Radio(
                choices=list(MODES),
                value=base.mode,
                show_label=False,
                container=False,
                scale=3,
                min_width=200,
                elem_id="ad-modes",
            )
            command_box = gr.Textbox(
                show_label=False,
                placeholder="命令面板：对象 / 工作区 / 最近决策",
                container=False,
                scale=4,
                min_width=240,
                elem_id="ad-command-input",
            )
        command_hint = gr.HTML("", elem_classes=["ad-command-hint"])
        gr.HTML(
            render_mobile_nav_html(base.workspace, legacy=legacy_mode),
            elem_classes=["ad-mobile-shell-block"],
        )

        with gr.Row(elem_classes=["ad-body"]):
            with gr.Column(scale=2, min_width=190, elem_classes=["ad-tree"]):
                gr.HTML('<div class="ad-rail-title">案卷 / CASE SPINE</div>')
                tree_buttons: list[Any] = []
                for group, ids in _TREE_GROUPS:
                    gr.HTML(f'<div class="ad-group-title">{_e(group)}</div>')
                    for workspace_id in ids:
                        workspace = get_workspace(workspace_id)
                        plate_no = WORKSPACE_IDS.index(workspace.id) + 1
                        button = gr.Button(
                            f"{plate_no:02d}  {workspace.title}",
                            size="sm",
                            elem_classes=["ad-tree-link"],
                            elem_id=f"ad-tree-{workspace.id}",
                        )
                        tree_buttons.append((workspace.id, button))
                if legacy_mode:
                    gr.HTML('<div class="ad-group-title">兼容</div>')
                    legacy_button = gr.Button(
                        "兼容视图",
                        size="sm",
                        elem_classes=["ad-tree-link"],
                        elem_id=f"ad-tree-{LEGACY_WORKSPACE}",
                    )
                    tree_buttons.append((LEGACY_WORKSPACE, legacy_button))
                gr.HTML(
                    '<div class="ad-tree-foot">'
                    '<div class="ad-kicker">当前对象 · 信任状态</div>'
                    f'<div class="ad-tree-foot-name">{_e(obj)}</div>'
                    f'<div class="ad-tree-foot-meta">{_e(data_as_of)} · demo · alpha 未证明</div>'
                    f'<div class="ad-tree-foot-plate ad-mono">{_e(workspace_plate(base.workspace))}</div>'
                    "</div>"
                )

            with gr.Column(scale=8, elem_classes=["ad-canvas"]):
                columns: dict[str, Any] = {}
                markdown_components: dict[str, Any] = {}
                research_banner: Any = None
                decision_brief_box: Any = None
                decision_confirmed_by: Any = None
                decision_status: Any = None
                decision_confirm_button: Any = None
                decision_load_button: Any = None
                decision_preview_button: Any = None
                memory_output: Any = None
                memory_refresh_button: Any = None
                for workspace in WORKSPACES:
                    active = "ad-workspace-on" if workspace.id == base.workspace else ""
                    with gr.Column(
                        elem_id=f"ad-workspace-{workspace.id}",
                        elem_classes=["ad-workspace", active] if active else ["ad-workspace"],
                    ) as column:
                        markdown = markdown_by_workspace.get(workspace.id)
                        if workspace.id == "decision":
                            gr.HTML(
                                _page_head(
                                    "决策",
                                    "3–5 个方案（含「什么都不做」）、证据/概率/成本、"
                                    "Red Team，最后由你确认。",
                                    "决策",
                                    "decision",
                                )
                                + render_decision_phases_html()
                            )
                            gr.Markdown(
                                "#### Decision Room · Frame → Contest → Red Team → Sign\n"
                                "编辑下面的 Brief JSON，先预览，再显式确认。"
                                "确认只写 ledger 与记忆，**不会自动下单**。",
                                elem_classes=["ad-workspace-md"],
                            )
                            decision_brief_box = gr.Textbox(
                                label="Decision Brief JSON",
                                value=decision_sample_json(),
                                lines=18,
                                max_lines=30,
                                elem_id="ad-decision-brief",
                            )
                            with gr.Row():
                                decision_load_button = gr.Button("加载示例", size="sm")
                                decision_preview_button = gr.Button("预览 Brief", size="sm")
                                decision_confirm_button = gr.Button(
                                    "确认并写入 Ledger",
                                    variant="primary",
                                    size="sm",
                                    elem_id="ad-decision-confirm",
                                )
                            decision_confirmed_by = gr.Textbox(
                                label="确认人（必填）",
                                placeholder="例如：用户本人",
                                elem_id="ad-decision-confirmed-by",
                            )
                            decision_status = gr.Markdown(
                                "尚未确认。确认前请核对证据、概率、成本与认错条件。",
                                elem_id="ad-decision-status",
                            )
                        elif workspace.id == "memory":
                            gr.HTML(
                                _page_head(
                                    "记忆",
                                    "决策日志、结果复盘、预测台账与经验教训；历史不可篡改。",
                                    "复盘",
                                    "memory",
                                )
                            )
                            memory_output = gr.Markdown(
                                memory_markdown(),
                                elem_classes=["ad-workspace-md"],
                                elem_id="ad-memory-md",
                            )
                            memory_refresh_button = gr.Button(
                                "刷新记忆", size="sm", elem_id="ad-memory-refresh"
                            )
                        elif markdown:
                            gr.HTML(
                                f'<div class="ad-plate-no">{_e(workspace_plate(workspace.id))}'
                                f" · {_e(workspace.title)}</div>"
                            )
                            markdown_components[workspace.id] = gr.Markdown(
                                markdown,
                                elem_classes=["ad-workspace-md"],
                                elem_id=f"ad-workspace-md-{workspace.id}",
                            )
                        elif workspace.id == "research" and not legacy_mode:
                            # 研究区由 research_builder() 提供完整首屏；再渲染静态骨架
                            # 会出现重复标题（评审 iss-mxhgsvk6）。
                            pass
                        else:
                            gr.HTML(workspace_html(workspace.id))
                        if workspace.id == "research":
                            if legacy_mode:
                                gr.HTML(
                                    '<div class="ad-card ad-mt"><p class="ad-card-note">'
                                    "兼容模式已开启：旧版入口保留在「兼容视图」；"
                                    "关闭兼容开关并重启后，回到研究工作台。"
                                    "</p></div>"
                                )
                            else:
                                gr.HTML(
                                    _page_head(
                                        "研究",
                                        "从标的、组合与信号到验证；研究结论在这里形成，进入决策前补齐证据与反证。",
                                        "分析",
                                        "research",
                                    )
                                )
                                research_banner = research_builder()
                        columns[workspace.id] = column

                if legacy_mode:
                    with gr.Column(
                        elem_id=f"ad-workspace-{LEGACY_WORKSPACE}",
                        elem_classes=["ad-workspace"],
                    ) as legacy_column:
                        gr.HTML(workspace_html(LEGACY_WORKSPACE))
                        research_banner = research_builder()
                    columns[LEGACY_WORKSPACE] = legacy_column

            with gr.Column(scale=2, min_width=220, elem_classes=["ad-rail"]):
                evidence_html = gr.HTML(render_evidence_html(base.workspace, base), elem_id="ad-evidence")

        with gr.Accordion("作品与引用", open=False, elem_id="ad-artifact-tray"):
            artifact_html = gr.HTML(render_artifact_tray_html(), elem_id="ad-artifacts")

        gr.HTML(render_colophon_html(base))
        gr.HTML(f'<div class="ad-disclaimer">{_e(DISCLAIMER)}</div>')

    def _on_workspace(value: str | None):
        state = state_for_workspace(
            value,
            obj=obj,
            obj_kind=obj_kind,
            window=window,
            caliber=base.caliber,
            data_as_of=data_as_of,
            view_time=_now_label(),
            source=source,
        )
        return [
            render_context_bar_html(state),
            render_evidence_html(state.workspace, state),
            gr.update(value=state.mode),
            gr.update(value=state.workspace),
        ]

    def _on_mode(mode: str | None, workspace_id: str | None):
        state = replace(
            base,
            workspace=normalize_workspace(workspace_id or workspace_switch.value),
            mode=mode or base.mode,
            view_time=_now_label(),
        )
        return render_context_bar_html(state)

    def _jump(workspace_id: str):
        return workspace_id

    def _on_command_submit(query: str | None):
        workspace_id, _target, hint = handle_command(query, catalog)
        if not workspace_id:
            # 失败/空查询：按 command_outputs 数量返回 no-op，最后一项才是提示 HTML。
            return [gr.update()] * (len(command_outputs) - 1) + [hint]
        state = state_for_workspace(
            workspace_id,
            obj=obj,
            obj_kind=obj_kind,
            window=window,
            caliber=base.caliber,
            data_as_of=data_as_of,
            view_time=_now_label(),
            source=source,
        )
        return [
            gr.update(value=state.workspace),
            render_context_bar_html(state),
            render_evidence_html(state.workspace, state),
            gr.update(value=state.mode),
            gr.update(value=state.workspace),
            hint,
        ]

    def _on_command_hint(query: str | None) -> str:
        _workspace_id, _target, hint = handle_command(query, catalog)
        return hint

    workspace_outputs = [context_html, evidence_html, mode_switch, workspace_state]
    command_outputs = [workspace_switch, *workspace_outputs, command_hint]
    workspace_switch.change(_on_workspace, workspace_switch, workspace_outputs)
    mode_switch.change(_on_mode, [mode_switch, workspace_state], context_html)
    for workspace_id, button in tree_buttons:
        button.click(lambda value=workspace_id: gr.update(value=value), None, workspace_switch)
    command_box.submit(_on_command_submit, command_box, command_outputs)
    command_box.input(_on_command_hint, command_box, [command_hint])

    if (
        decision_brief_box is not None
        and decision_confirmed_by is not None
        and decision_status is not None
        and decision_confirm_button is not None
        and decision_load_button is not None
        and decision_preview_button is not None
        and memory_output is not None
        and memory_refresh_button is not None
    ):
        decision_load_button.click(
            lambda: decision_sample_json(), None, decision_brief_box
        )
        decision_preview_button.click(
            preview_decision_brief, decision_brief_box, decision_status
        )
        decision_confirm_button.click(
            confirm_brief_text,
            [decision_brief_box, decision_confirmed_by],
            [decision_status, memory_output],
        )
        memory_refresh_button.click(lambda: memory_markdown(), None, memory_output)

    return AdvisorShell(
        workspace_switch=workspace_switch,
        mode_switch=mode_switch,
        command_box=command_box,
        command_hint=command_hint,
        context_html=context_html,
        evidence_html=evidence_html,
        artifact_html=artifact_html,
        workspace_columns=columns,
        research_banner=research_banner,
        catalog=catalog,
        base_state=base,
        decision_brief=decision_brief_box,
        decision_status=decision_status,
        memory_output=memory_output,
        workspace_markdown=markdown_components,
    )


def advisor_js() -> str:
    """挂到 ``launch(head=...)`` 的前端脚本。

    四件事：Ctrl+K / ⌘K 聚焦命令面板；按顶栏工作区单选的当前值切换画布可见性
    （六块画布常驻挂载，只切 ``ad-workspace-on`` 类，避免 Gradio 的
    ``visible`` 更新在首次挂载研究区时偶发不生效）；把 Gradio 当前的
    ``.dark`` 主题同步到隐藏输入 ``#ad-theme-probe``，供研究区图表回调
    选择 Light/Dark token（ADR-020 数据色对比度）；主题变化时给已渲染图表
    加 ``.ad-chart-stale`` 提示，只有对应图表真的重跑后才清除（体检/命令面板
    → 单股图，统计图表 → 组合三图；切工作区不重绘，不清提示，评审
    iss-mxgcl3ep / iss-mxgeivm7）。

    可见性同步完全事件驱动，不再有定时器兜底：

    - 用户点击顶栏：捕获阶段 ``change``/``click``（Gradio 改的是 ``checked``
      property，不会冒泡出可观察的 attribute 变更）；
    - 树按钮/命令面板跳转：Gradio 回填 ``workspace_switch`` 并重渲染 Context
      Bar，``MutationObserver`` 以 ``#ad-workspaces`` 与 ``#ad-context-meta``
      的 DOM 更新作为「回调已落地」的稳定信号；
    - 首屏：Gradio 在 ``load`` 之后才挂载，观察根节点直到关键节点出现。

    同步本身按帧合并（``requestAnimationFrame``），即使观察目标密集更新也只
    重算一次类名，不引入轮询延迟。主题探针只在 ``<html>``/``<body>`` 的
    ``class`` 变化时同步，数据回调读取探针即可，不需要额外轮询。
    """
    return """
<script>
(() => {
  // Gradio 的 100vh 容器会在应用 CSS 之后再注入自己的高度/overflow；静态 @media
  // 在真实移动端会被它压住，导致确认区不可达。这里在 head 末尾补一张同规则的
  // 移动端样式表，并等 load 后再补一次，保证容器链回到文档流。
  const ensureMobileFlow = () => {
    if (document.getElementById('ad-mobile-flow')) return;
    const style = document.createElement('style');
    style.id = 'ad-mobile-flow';
    style.textContent = '@media (max-width: 760px) {'
      + 'html body:has(#advisor-shell),'
      + 'html body:has(#advisor-shell) .gradio-container,'
      + 'html body:has(#advisor-shell) .gradio-container .main {'
      + 'height: auto !important; min-height: 100vh !important;'
      + 'overflow: visible !important; }'
      + 'html body:has(#advisor-shell) #advisor-shell { min-height: 100vh !important; }'
      + '}';
    document.head.appendChild(style);
  };
  ensureMobileFlow();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ensureMobileFlow, {once: true});
  }
  window.addEventListener('load', ensureMobileFlow, {once: true});
  let scheduled = false;
  const closeMobileDrawer = () => {
    const drawer = document.querySelector('#ad-mobile-drawer');
    const trigger = document.querySelector('#ad-mobile-current');
    const restoreFocus = !!(
      drawer && !drawer.hidden && drawer.contains(document.activeElement)
    );
    if (drawer) drawer.hidden = true;
    if (trigger) trigger.setAttribute('aria-expanded', 'false');
    if (restoreFocus && trigger) {
      // 关闭抽屉时把焦点还给触发器，键盘用户不会掉回 body。
      try { trigger.focus({preventScroll: true}); } catch (_) { trigger.focus(); }
    }
  };
  const setRadioA11y = () => {
    // 隐藏 radio 只是状态代理，不能进入 Tab 序或读屏树。
    ['#ad-workspaces', '#ad-modes'].forEach((selector) => {
      const box = document.querySelector(selector);
      if (!box) return;
      box.setAttribute('aria-hidden', 'true');
      box.querySelectorAll('input').forEach((input) => input.setAttribute('tabindex', '-1'));
    });
  };
  const syncMobileNav = (activeId) => {
    const shell = document.querySelector('.ad-mobile-shell');
    if (!shell) return;
    shell.dataset.active = activeId;
    const buttons = [...document.querySelectorAll('[data-ad-mobile-jump]')];
    buttons.forEach((button) => {
      if (button.dataset.adMobileJump === activeId) {
        button.setAttribute('aria-current', 'page');
      } else {
        button.removeAttribute('aria-current');
      }
    });
    const current = buttons.find((b) => b.dataset.adMobileJump === activeId);
    const title = document.querySelector('.ad-mobile-current-title');
    if (current && title) {
      const label = current.querySelector('span:last-child');
      if (label) title.textContent = label.textContent;
    }
  };
  const mountMobileNav = () => {
    // 索引条始终留在文内（顶栏下方）：固定底栏在长页截图与软键盘下会遮挡
    // 确认表单，且 Gradio 的作用域样式会随 body 挂载失效。文内入口同样满足
    // 390px 可见性，并保留 1–6 快捷键。
    const shell = document.querySelector('.ad-mobile-shell');
    const host = document.querySelector('.ad-mobile-shell-block');
    if (!shell || !host) return;
    if (shell.parentElement !== host) host.appendChild(shell);
  };
  const syncWorkspaces = () => {
    mountMobileNav();
    const box = document.querySelector('#ad-workspaces');
    if (!box) return;
    const checked = box.querySelector('input:checked');
    if (!checked) return;
    const activeId = 'ad-workspace-' + checked.value;
    document.querySelectorAll('.ad-workspace').forEach((column) => {
      const want = column.id === activeId;
      if (column.classList.contains('ad-workspace-on') !== want) {
        column.classList.toggle('ad-workspace-on', want);
      }
    });
    // 目录是唯一可见的一级导航；同步高亮，避免「点了但不知道在哪」。
    const activeTree = document.getElementById('ad-tree-' + checked.value);
    document.querySelectorAll('[id^="ad-tree-"]').forEach((node) => {
      const on = node === activeTree;
      node.classList.toggle('is-active', on);
      if (on) node.setAttribute('aria-current', 'page');
      else node.removeAttribute('aria-current');
    });
    syncMobileNav(checked.value);
    setRadioA11y();
    flattenChrome();
  };
  // 一帧内最多同步一次：首屏/流式输出时 MutationObserver 会密集回调。
  const scheduleSync = () => {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => { scheduled = false; syncWorkspaces(); });
  };
  const inWorkspaceSwitch = (event) => {
    const target = event.target;
    return !!(target && target.closest && target.closest('#ad-workspaces'));
  };
  const isDark = () => document.documentElement.classList.contains('dark')
    || document.body.classList.contains('dark');
  const markChartsStale = () => {
    document.querySelectorAll('.ad-chart').forEach((box) => {
      if (box.querySelector('.js-plotly-plot')) box.classList.add('ad-chart-stale');
    });
  };
  // 只清「确实被重绘」的图表：切主题后没重跑的图表必须保留提示（评审
  // iss-mxgeivm7）。scope 是图表容器的额外类名（.ad-chart-single/.ad-chart-stats）。
  const clearChartsStale = (scope) => {
    if (!scope) return;
    document.querySelectorAll(scope + '.ad-chart-stale').forEach((box) => {
      box.classList.remove('ad-chart-stale');
    });
  };
  const syncTheme = () => {
    const ta = document.querySelector('#ad-theme-probe textarea');
    if (!ta) return;
    const want = isDark() ? 'dark' : 'light';
    if (ta.value === want) return;
    const setter = Object.getOwnPropertyDescriptor(
      window.HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, want);
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    // 切主题后已渲染图表不会自动重绘：先加 .ad-chart-stale 提示「请重新运行图表」，
    // 只有对应图表真的重跑后才清除（服务端按新探针重绘）；切工作区不重绘，不清提示。
    markChartsStale();
  };
  // 清除路径与重绘范围一一对应：体检/命令面板跳转 → 单股图；统计图表 → 组合三图。
  // 这些选择器对应 app.py 中真实存在的 elem_id / elem_classes（评审 iss-mxgcl3ep）。
  const staleClearTargets = [
    { trigger: '#ad-run-single', chart: '.ad-chart-single' },
    { trigger: '#ad-run-stats', chart: '.ad-chart-stats' },
  ];
  const isTyping = (target) => !!(target && target.closest
    && target.closest('input, textarea, select, [contenteditable="true"]'));
  const workspaceOrder = () => {
    const ids = [...document.querySelectorAll('[data-ad-mobile-jump]')]
      .map((button) => button.dataset.adMobileJump);
    return ids.length ? ids : ['today', 'portfolio', 'research', 'decision', 'memory', 'reports'];
  };
  const jumpToWorkspace = (workspaceId) => {
    const radio = document.querySelector(
      `#ad-workspaces input[value="${workspaceId}"]`);
    if (!radio) return false;
    radio.click();
    requestAnimationFrame(() => {
      const column = document.getElementById('ad-workspace-' + workspaceId);
      const heading = column && column.querySelector('h1');
      if (heading) {
        heading.setAttribute('tabindex', '-1');
        heading.focus({preventScroll: true});
      }
    });
    return true;
  };
  document.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      const root = document.querySelector('#ad-command-input');
      const input = root && (root.querySelector('textarea') || root.querySelector('input'));
      if (input) { event.preventDefault(); input.focus(); }
    }
    if (event.key === 'Escape') closeMobileDrawer();
    // 1–6 直达：只在非输入态生效，避免在文本框里按数字误跳。
    const match = /^(?:Digit|Numpad)([1-6])$/.exec(event.code || '');
    if (match && !event.ctrlKey && !event.metaKey && !event.altKey && !isTyping(event.target)) {
      const ids = workspaceOrder();
      const workspaceId = ids[Number(match[1]) - 1];
      if (workspaceId && jumpToWorkspace(workspaceId)) {
        event.preventDefault();
        closeMobileDrawer();
      }
    }
    // 命令面板回车跳转对象会重绘单股图：Enter 提交时只清单股提示。
    if (event.key === 'Enter' && event.target && event.target.closest
        && event.target.closest('#ad-command-input')) {
      clearChartsStale('.ad-chart-single');
    }
  });
  document.addEventListener('change', (event) => {
    if (inWorkspaceSwitch(event)) scheduleSync();
  }, true);
  document.addEventListener('click', (event) => {
    if (inWorkspaceSwitch(event)) scheduleSync();
    const target = event.target;
    if (!target || !target.closest) return;
    const mobileJump = target.closest('[data-ad-mobile-jump]');
    if (mobileJump && jumpToWorkspace(mobileJump.dataset.adMobileJump)) {
      event.preventDefault();
      closeMobileDrawer();
      return;
    }
    if (target.closest('#ad-mobile-current, [data-ad-mobile-open]')) {
      const drawer = document.querySelector('#ad-mobile-drawer');
      const trigger = document.querySelector('#ad-mobile-current');
      if (drawer) {
        const open = drawer.hidden;
        drawer.hidden = !open;
        if (trigger) trigger.setAttribute('aria-expanded', String(open));
      }
      return;
    }
    if (target.closest('[data-ad-mobile-close]')) {
      closeMobileDrawer();
      return;
    }
    // 左栏案卷目录是唯一可见的一级导航；Gradio Button 的队列回调若被遮罩
    // 吞掉，直接同步隐藏 radio，保证「点了就一定切」。
    const tree = target.closest('[id^="ad-tree-"]');
    if (tree && tree.id) {
      const workspaceId = tree.id.slice('ad-tree-'.length);
      const radio = document.querySelector(
        `#ad-workspaces input[value="${workspaceId}"]`);
      if (radio && !radio.checked) radio.click();
    }
    for (const { trigger, chart } of staleClearTargets) {
      if (target.closest(trigger)) { clearChartsStale(chart); break; }
    }
  }, true);

  // Gradio 组件信号：顶栏单选与 Context Bar 都是回填工作区时必更新的节点。
  // 注意：input.checked 是 property，程序化回填不会产生 attribute mutation，
  // 所以 attributeFilter 只保留 class（Gradio 切换 on/off 会改它）。
  // 程序化切换（命令面板/树按钮）的唯一有效信号是 #ad-context-meta 重渲染：
  // 新增只 gr.update(value=...) 单选、不重渲染 Context Bar 的回调会静默失效，
  // 必须同时更新 Context Bar（现有两条回填路径都走 render_context_bar_html）。
  const observer = new MutationObserver(scheduleSync);
  const observeGradio = () => {
    const radios = document.querySelector('#ad-workspaces');
    const context = document.querySelector('#ad-context-meta');
    if (radios) {
      observer.observe(radios, {
        childList: true, subtree: true, attributes: true,
        attributeFilter: ['class'],
      });
    }
    if (context) observer.observe(context, { childList: true, subtree: true, characterData: true });
    return !!(radios && context);
  };
  if (!observeGradio()) {
    const mountObserver = new MutationObserver(() => {
      if (observeGradio()) {
        mountObserver.disconnect();
        syncWorkspaces();
      }
      syncTheme();
    });
    mountObserver.observe(document.documentElement, { childList: true, subtree: true });
  }
  // 主题切换只改 <html>/<body> 的 class：单独观察，避免和画布挂载信号混在一起。
  const themeObserver = new MutationObserver(syncTheme);
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
  themeObserver.observe(document.body, { attributes: true, attributeFilter: ['class'] });
  const flattenChrome = () => {
    // Gradio 的 block/container 会在不同版本把白底挂在 topbar 的祖父层；
    // 逐层清掉，避免“顶部一张白纸”破坏 Folio 的连续纸面。
    // 到 #advisor-shell 就停：壳层必须保留自己的 canvas token，否则 Dark 会
    // 透到 Gradio 写死的 light body 背景上（2026-12-10 截图走查）。
    let node = document.querySelector('.ad-context-bar');
    for (let i = 0; node && node.id !== 'advisor-shell' && i < 24; i += 1) {
      node.style.setProperty('background', 'transparent', 'important');
      node.style.setProperty('background-color', 'transparent', 'important');
      node.style.setProperty('box-shadow', 'none', 'important');
      node.style.setProperty('border-radius', '0', 'important');
      node = node.parentElement;
    }
    const topbar = document.querySelector('.ad-context-bar');
    if (topbar) {
      topbar.style.setProperty('border-bottom', '1px solid var(--ad-border-hairline)', 'important');
    }
    const landing = document.querySelector('#research-landing');
    if (landing) {
      landing.style.setProperty('background', 'transparent', 'important');
      landing.style.setProperty('box-shadow', 'none', 'important');
    }
  };
  document.addEventListener('DOMContentLoaded', () => { syncWorkspaces(); syncTheme(); flattenChrome(); });
  window.addEventListener('load', () => { observeGradio(); syncWorkspaces(); syncTheme(); flattenChrome(); });
  window.addEventListener('resize', mountMobileNav);
  // 决策 Brief 是长表单：浏览器在 focus 时会把整张画布滚到输入框，
  // 导致从其他工作区切进来时页题被顶出视口。focus 前后锁住画布滚动位置。
  document.addEventListener('focusin', (event) => {
    const target = event.target;
    if (!target || !target.closest || !target.closest('#ad-decision-brief, #ad-decision-confirmed-by')) return;
    const canvas = target.closest('.ad-canvas');
    if (!canvas) return;
    const top = canvas.scrollTop;
    requestAnimationFrame(() => { canvas.scrollTop = top; });
  });
})();
</script>
<script>
/* 2026-12-10：Bento 分组 + 视口内滚动 + 滚动进度/轻微视差。
   只重组 .ad-workspace-md 的排版，不改业务字段；重复渲染用 data 标记防抖。 */
(() => {
  let queued = false;
  const spanFor = (section) => {
    const text = (section.textContent || '').replace(/\\s+/g, '');
    const table = section.querySelector('table');
    const heading = (section.querySelector('h2,h3')?.textContent || '');
    if (section.querySelector('h1')) return '12';
    if (table || text.length > 220 || /证据|归因|持仓|风险|报告|参数/.test(heading)) return '12';
    return '6';
  };
  const wrapOne = (box) => {
    if (!box) return;
    const root = box.querySelector(':scope > .prose') || box.querySelector(':scope > .md') || box;
    if (root.dataset.adBento === '1' && root.querySelector('.ad-bento-card')) return;
    const kids = Array.from(root.children || []);
    if (!kids.some((node) => node.matches && node.matches('h2,h3'))) return;
    root.dataset.adBento = '1';
    box.dataset.adBento = '1';
    box.classList.remove('ad-bento');
    root.classList.add('ad-bento');
    let section = null;
    for (const node of kids) {
      if (node.matches && node.matches('h2,h3')) {
        section = document.createElement('section');
        section.className = 'ad-bento-card';
        root.insertBefore(section, node);
        section.appendChild(node);
        continue;
      }
      if (!section) {
        section = document.createElement('section');
        section.className = 'ad-bento-card';
        root.insertBefore(section, node);
      }
      section.appendChild(node);
    }
    root.querySelectorAll(':scope > .ad-bento-card').forEach((card) => {
      card.dataset.span = spanFor(card);
      if (card.querySelector('table')) card.dataset.span = '12';
      if (card.dataset.span === '12') card.classList.add('ad-bento-card--wide');
      if (card.dataset.span === '4') card.classList.add('ad-bento-card--narrow');
    });
  };
  const attachCanvas = () => {
    const canvas = document.querySelector('.ad-canvas');
    if (!canvas || canvas.dataset.adScroll === '1') return;
    canvas.dataset.adScroll = '1';
    const bar = document.createElement('div');
    bar.className = 'ad-scroll-progress';
    const fill = document.createElement('i');
    bar.appendChild(fill);
    canvas.prepend(bar);
    let timer = 0;
    const paint = () => {
      const max = Math.max(1, canvas.scrollHeight - canvas.clientHeight);
      const ratio = Math.min(1, Math.max(0, canvas.scrollTop / max));
      fill.style.width = (ratio * 100).toFixed(2) + '%';
      canvas.style.setProperty('--ad-parallax', (-canvas.scrollTop * 0.035).toFixed(1) + 'px');
      canvas.classList.add('is-scrolling');
      window.clearTimeout(timer);
      timer = window.setTimeout(() => canvas.classList.remove('is-scrolling'), 420);
    };
    canvas.addEventListener('scroll', paint, { passive: true });
    paint();
  };
  const markNumbers = () => {
    // 账本里的纯数字右对齐、等宽、不拆行；中文/日期保持自然换行。
    document.querySelectorAll('.ad-workspace-md tbody td').forEach((td) => {
      if (td.classList.contains('ad-num')) return;
      const text = (td.textContent || '').trim();
      if (/^[¥￥+\\-−]?[\\d,.]+(%|万|亿)?$/.test(text)) td.classList.add('ad-num');
      else if (/^\\d{4}-\\d{2}-\\d{2}$/.test(text)) td.classList.add('ad-date');
    });
  };
  const decorate = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      document.querySelectorAll('.ad-workspace-md').forEach(wrapOne);
      markNumbers();
      attachCanvas();
    });
  };
  const observer = new MutationObserver(decorate);
  observer.observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener('DOMContentLoaded', decorate);
  window.addEventListener('load', decorate);
})();
</script>
"""


__all__ = [
    "COMMAND_KIND_LABELS",
    "DEFAULT_CATALOG",
    "DEFAULT_OBJECT",
    "DEFAULT_WORKSPACE",
    "DISCLAIMER",
    "LEGACY_ROUTES",
    "LEGACY_TABS",
    "LEGACY_TAB_LABELS",
    "LEGACY_WORKSPACE",
    "MODES",
    "MODE_HINTS",
    "WORKSPACES",
    "WORKSPACE_IDS",
    "AdvisorShell",
    "Command",
    "ContextState",
    "Workspace",
    "advisor_js",
    "build_advisor_shell",
    "build_command_catalog",
    "context_bar_fields",
    "evidence_items",
    "get_workspace",
    "handle_command",
    "normalize_workspace",
    "render_artifact_tray_html",
    "render_brand_html",
    "render_context_bar_html",
    "render_evidence_html",
    "resolve_legacy_tab",
    "resolve_object_target",
    "search_commands",
    "state_for_workspace",
    "workspace_html",
    "workspace_visibility",
]
