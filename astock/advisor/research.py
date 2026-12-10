"""Research 工作区的纯模型层：能力注册、统一入口、研究卡片与旧路由回退。

本模块只做“研究区”的结构与证据约束，不计算行情指标，也不写 Decision 账本。
旧 13 Tab 的真实构建函数仍由 ``app.py`` 持有，这里通过 ``module:attr`` 建立
可达性索引，避免把研究区做成第二套功能实现。
"""

from __future__ import annotations

import ast
import html
import json
import os
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from astock import __version__
from astock.advisor.shell import LEGACY_TABS, WORKSPACES
from astock.advisor.shell import resolve_legacy_tab as _shell_resolve_legacy_tab

RESEARCH_ONLY_NOTICE = "研究结论仅用于研究，不构成投资建议，也不会自动写入 Decision。"
CODE_VERSION_ENV = "ASTOCK_CODE_VERSION"
LEGACY_REDIRECT_ENV = "ASTOCK_LEGACY_REDIRECT"

FALLBACK_WORKSPACE = "today"
LEGACY_WORKSPACE = "legacy"

_PLACEHOLDERS = {"", "—", "-", "未知", "n/a", "na", "none", "null"}


def _e(value: object) -> str:
    """HTML 转义，所有拼接到页面的文本都必须经过这里。"""
    return html.escape(str(value), quote=True)


def _required(value: object, label: str) -> str:
    """校验必填文本，占位符不算证据。"""
    text = str(value).strip() if value is not None else ""
    if text.casefold() in _PLACEHOLDERS:
        raise ValueError(f"缺少{label}")
    return text


def _string_tuple(values: Iterable[object], label: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError(f"{label}必须是列表，不能是单个字符串")
    items = tuple(_required(value, label) for value in values)
    if not items:
        raise ValueError(f"至少需要一条{label}")
    return items


def _params(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("研究参数必须是键值映射")
    cleaned = {str(key).strip(): item for key, item in value.items() if str(key).strip()}
    if not cleaned:
        raise ValueError("研究参数不能为空")
    return cleaned


def _now_label() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


_CODE_VERSION_CACHE: str | None = None


def _git_code_version() -> str | None:
    """取当前仓库短 commit；非 git 部署/命令不可用时返回 None。"""
    root = Path(__file__).resolve().parents[2]
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


def current_code_version(environ: Mapping[str, str] | None = None) -> str:
    """返回研究结论需要标注的代码版本：环境变量 > git commit > 包版本。

    git 版本在进程内缓存，避免每张研究卡片都 fork 一次 git。
    """
    source = os.environ if environ is None else environ
    value = str(source.get(CODE_VERSION_ENV, "")).strip()
    if value:
        return value
    global _CODE_VERSION_CACHE
    if _CODE_VERSION_CACHE is None:
        _CODE_VERSION_CACHE = _git_code_version() or f"astock-{__version__}"
    return _CODE_VERSION_CACHE


CAPABILITY_GROUPS: tuple[tuple[str, str], ...] = (
    ("instrument", "标的"),
    ("discovery", "发现"),
    ("signals", "信号"),
    ("validation", "验证"),
    ("assistant", "助手"),
)
CAPABILITY_GROUP_TITLES = dict(CAPABILITY_GROUPS)


@dataclass(frozen=True)
class Capability:
    """一个旧 Tab 在 Research 工作区里的能力声明。"""

    key: str
    label: str
    group: str
    summary: str
    entry: str
    legacy_label: str
    accepts_instrument: bool = False

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.label.strip():
            raise ValueError("能力 key/label 不能为空")
        if self.group not in CAPABILITY_GROUP_TITLES:
            raise ValueError(f"未知能力分组: {self.group}")
        module, _, attr = self.entry.partition(":")
        if not module or not attr:
            raise ValueError(f"能力入口必须写成 module:attr: {self.entry}")


CAPABILITIES: tuple[Capability, ...] = (
    Capability(
        key="single",
        label="单股",
        group="instrument",
        summary="标的快照、关键价位与价格结构",
        entry="app:single",
        legacy_label="🔍 单股",
        accepts_instrument=True,
    ),
    Capability(
        key="portfolio",
        label="组合",
        group="instrument",
        summary="多标的组合与相关性",
        entry="app:portfolio",
        legacy_label="📊 组合",
    ),
    Capability(
        key="brief",
        label="简报",
        group="discovery",
        summary="自选股每日简报与异动摘要",
        entry="app:daily_report",
        legacy_label="📰 简报",
    ),
    Capability(
        key="screener",
        label="选股",
        group="discovery",
        summary="按策略条件筛选候选池",
        entry="app:strategy",
        legacy_label="🎯 选股",
    ),
    Capability(
        key="watchlist",
        label="自选",
        group="discovery",
        summary="自选池增删与批量维护",
        entry="app:add_stock",
        legacy_label="📋 自选",
    ),
    Capability(
        key="agent_chat",
        label="AI对话",
        group="assistant",
        summary="围绕标的与策略的研究对话",
        entry="astock.agent_chat_ui:build_agent_chat_tab",
        legacy_label="💬 AI对话",
        accepts_instrument=True,
    ),
    Capability(
        key="multiperiod",
        label="多周期",
        group="instrument",
        summary="日/周/月线与多周期共振",
        entry="astock.ui:build_multiperiod_tab",
        legacy_label="📈 多周期",
        accepts_instrument=True,
    ),
    Capability(
        key="recommend",
        label="每日推荐",
        group="signals",
        summary="每日候选、事件分与推荐理由",
        entry="astock.recommend_ui:build_recommend_tab",
        legacy_label="📰 每日推荐",
    ),
    Capability(
        key="track",
        label="推荐跟踪",
        group="signals",
        summary="推荐后表现、命中与回撤跟踪",
        entry="astock.track_ui:build_track_tab",
        legacy_label="📈 推荐跟踪",
    ),
    Capability(
        key="backtest",
        label="回测",
        group="validation",
        summary="A 股规则、成本与限价回测",
        entry="astock.backtest_ui:build_backtest_tab",
        legacy_label="🧪 回测",
    ),
    Capability(
        key="optimize",
        label="参数优化",
        group="validation",
        summary="参数搜索与 walk-forward 验证",
        entry="astock.optimize_ui:build_optimize_tab",
        legacy_label="🧪 参数优化",
    ),
    Capability(
        key="factor_ic",
        label="因子 IC",
        group="validation",
        summary="Rank IC、分层收益与显著性",
        entry="astock.factor_ui:build_factor_tab",
        legacy_label="📊 因子 IC",
    ),
    Capability(
        key="strategy_lab",
        label="策略实验室",
        group="validation",
        summary="策略组合、权重与实验记录",
        entry="astock.strategy_ui:build_strategy_lab_tab",
        legacy_label="🧪 策略实验室",
    ),
)


def _build_capability_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for capability in CAPABILITIES:
        candidates = (
            capability.key,
            capability.label,
            capability.legacy_label,
            capability.label.replace(" ", ""),
            capability.legacy_label.replace(" ", ""),
        )
        for candidate in candidates:
            alias = candidate.strip().casefold()
            if alias and alias in aliases and aliases[alias] != capability.key:
                raise RuntimeError(f"能力别名冲突: {candidate!r}")
            if alias:
                aliases[alias] = capability.key
    return aliases


def _validate_registry() -> None:
    if len(CAPABILITIES) != len(LEGACY_TABS):
        raise RuntimeError("Research 能力数量必须与旧 13 Tab 一致")
    for capability, (legacy_label, key) in zip(CAPABILITIES, LEGACY_TABS):
        if capability.key != key or capability.legacy_label != legacy_label:
            raise RuntimeError(f"能力注册顺序/标签与 shell 不一致: {capability.key}")
        if capability.label != legacy_label.split(" ", 1)[1]:
            raise RuntimeError(f"能力展示名与旧 Tab 名称不一致: {capability.label}")


_validate_registry()
CAPABILITY_BY_KEY: dict[str, Capability] = {item.key: item for item in CAPABILITIES}
_CAPABILITY_ALIASES = _build_capability_aliases()


def resolve_capability(value: str) -> Capability:
    """按 key、展示名或旧 Tab 名解析能力。"""
    alias = str(value).strip().casefold()
    key = _CAPABILITY_ALIASES.get(alias)
    if key is None:
        raise ValueError(f"未知研究能力: {value!r}")
    return CAPABILITY_BY_KEY[key]


def grouped_capabilities() -> tuple[tuple[str, str, tuple[Capability, ...]], ...]:
    """按研究流程分组返回能力，供导航与审计共用。"""
    groups: list[tuple[str, str, tuple[Capability, ...]]] = []
    for group_key, group_title in CAPABILITY_GROUPS:
        members = tuple(item for item in CAPABILITIES if item.group == group_key)
        if members:
            groups.append((group_key, group_title, members))
    return tuple(groups)


def _entry_source(entry: str) -> tuple[Path, str]:
    module, _, attr = entry.partition(":")
    root = Path(__file__).resolve().parents[2]
    return root.joinpath(*module.split(".")).with_suffix(".py"), attr


def capability_entry_exists(capability: Capability) -> bool:
    """用 AST 检查入口函数是否存在，不导入 Gradio，也不执行构建函数。"""
    source, attr = _entry_source(capability.entry)
    if not source.is_file():
        return False
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    except (OSError, SyntaxError):
        return False
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == attr
        for node in tree.body
    )


def missing_capability_entries() -> tuple[Capability, ...]:
    """返回入口缺失的能力，正常情况下应为空。"""
    return tuple(item for item in CAPABILITIES if not capability_entry_exists(item))


@dataclass(frozen=True)
class ResearchLens:
    """因子 / 回测 / 策略 / IC / 事件五类研究视角的统一入口。"""

    key: str
    title: str
    capability: str
    summary: str
    default_params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.title.strip():
            raise ValueError("研究视角 key/title 不能为空")
        if self.capability not in CAPABILITY_BY_KEY:
            raise ValueError(f"研究视角指向未知能力: {self.capability}")
        defaults = _params(self.default_params) if self.default_params else {}
        object.__setattr__(self, "default_params", defaults)


RESEARCH_LENSES: tuple[ResearchLens, ...] = (
    ResearchLens(
        key="factor",
        title="因子研究",
        capability="factor_ic",
        summary="因子暴露、分层收益与多空组合",
        default_params={"lens": "factor"},
    ),
    ResearchLens(
        key="ic",
        title="IC / 显著性",
        capability="factor_ic",
        summary="Rank IC、Newey-West 与 BH 校正",
        default_params={"lens": "ic"},
    ),
    ResearchLens(
        key="backtest",
        title="回测",
        capability="backtest",
        summary="A 股规则、成本、限价与滑点",
        default_params={"lens": "backtest"},
    ),
    ResearchLens(
        key="strategy",
        title="策略实验室",
        capability="strategy_lab",
        summary="策略组合、权重与实验对比",
        default_params={"lens": "strategy"},
    ),
    ResearchLens(
        key="events",
        title="事件研究",
        capability="recommend",
        summary="公告 / 新闻事件分与推荐批次",
        default_params={"lens": "events"},
    ),
)


def _build_lens_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for lens in RESEARCH_LENSES:
        for candidate in (lens.key, lens.title, lens.title.replace(" ", "")):
            alias = candidate.strip().casefold()
            if alias:
                aliases[alias] = lens.key
    return aliases


_LENS_BY_KEY = {lens.key: lens for lens in RESEARCH_LENSES}
_LENS_ALIASES = _build_lens_aliases()


def resolve_lens(value: str) -> ResearchLens:
    alias = str(value).strip().casefold()
    key = _LENS_ALIASES.get(alias)
    if key is None:
        raise ValueError(f"未知研究视角: {value!r}")
    return _LENS_BY_KEY[key]


@dataclass(frozen=True)
class InstrumentDrawer:
    """标的抽屉：一个标的进入全部研究能力的统一入口。"""

    code: str
    name: str = ""
    kind: str = "股票"
    data_as_of: str = "—"
    capabilities: tuple[str, ...] = tuple(item.key for item in CAPABILITIES)

    def __post_init__(self) -> None:
        object.__setattr__(self, "code", _required(self.code, "标的代码"))
        object.__setattr__(self, "name", str(self.name).strip())
        object.__setattr__(self, "kind", str(self.kind).strip() or "股票")
        object.__setattr__(self, "data_as_of", str(self.data_as_of).strip() or "—")
        capabilities = tuple(dict.fromkeys(resolve_capability(item).key for item in self.capabilities))
        if not capabilities:
            raise ValueError("标的抽屉至少需要一个研究能力")
        object.__setattr__(self, "capabilities", capabilities)

    @property
    def title(self) -> str:
        return f"{self.name} {self.code}".strip()

    @property
    def has_data(self) -> bool:
        return self.data_as_of.casefold() not in _PLACEHOLDERS


@dataclass(frozen=True)
class ResearchEntry:
    """一次研究跳转：能力、标的、视角与参数。"""

    capability: Capability
    lens: ResearchLens | None = None
    instrument: InstrumentDrawer | None = None
    params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "params", dict(self.params))

    @property
    def target(self) -> str:
        return self.capability.entry

    @property
    def tab_key(self) -> str:
        return self.capability.key

    def as_dict(self) -> dict[str, Any]:
        return {
            "tool": self.capability.key,
            "label": self.capability.label,
            "group": self.capability.group,
            "target": self.target,
            "lens": self.lens.key if self.lens else None,
            "instrument": self.instrument.code if self.instrument else None,
            "params": dict(self.params),
        }


def _make_entry(
    capability: Capability,
    lens: ResearchLens | None,
    instrument: InstrumentDrawer | None,
    params: Mapping[str, Any] | None,
) -> ResearchEntry:
    merged: dict[str, Any] = {}
    if lens is not None:
        merged.update(lens.default_params)
    if instrument is not None:
        merged["instrument"] = instrument.code
        if instrument.name:
            merged["instrument_name"] = instrument.name
        if capability.accepts_instrument:
            merged["code"] = instrument.code
    if params:
        merged.update(params)
    return ResearchEntry(
        capability=capability,
        lens=lens,
        instrument=instrument,
        params=merged,
    )


def build_research_entry(
    tool: str,
    *,
    instrument: InstrumentDrawer | None = None,
    params: Mapping[str, Any] | None = None,
) -> ResearchEntry:
    """把能力名 / 旧 Tab 名解析为统一研究入口。"""
    return _make_entry(resolve_capability(tool), None, instrument, params)


def open_lens(
    lens: str,
    *,
    instrument: InstrumentDrawer | None = None,
    params: Mapping[str, Any] | None = None,
) -> ResearchEntry:
    """从五类研究视角之一打开能力，并带上视角默认参数。"""
    resolved = resolve_lens(lens)
    return _make_entry(
        CAPABILITY_BY_KEY[resolved.capability],
        resolved,
        instrument,
        params,
    )


def drawer_entries(
    drawer: InstrumentDrawer,
    *,
    params: Mapping[str, Any] | None = None,
) -> tuple[ResearchEntry, ...]:
    """标的抽屉里的全部能力入口，参数自动带上标的上下文。"""
    return tuple(_make_entry(CAPABILITY_BY_KEY[key], None, drawer, params) for key in drawer.capabilities)


def render_instrument_drawer_html(drawer: InstrumentDrawer) -> str:
    """渲染标的抽屉；所有动态文本均转义。"""
    entries = drawer_entries(drawer)
    data_label = drawer.data_as_of if drawer.has_data else "待取数"
    actions = "".join(
        (
            f'<a class="ad-drawer-action" data-research-tool="{_e(entry.capability.key)}" '
            f'data-research-target="{_e(entry.target)}" '
            f'href="#research-{_e(entry.capability.key)}">'
            f'<span class="ad-drawer-action-label">{_e(entry.capability.label)}</span>'
            f'<span class="ad-drawer-action-hint">{_e(entry.capability.summary)}</span>'
            "</a>"
        )
        for entry in entries
    )
    return (
        f'<aside class="ad-instrument-drawer" data-instrument-code="{_e(drawer.code)}" '
        f'data-instrument-kind="{_e(drawer.kind)}" '
        f'data-instrument-name="{_e(drawer.name)}">'
        '<header class="ad-drawer-head">'
        f'<span class="ad-drawer-title">{_e(drawer.title)}</span>'
        f'<span class="ad-drawer-code">{_e(drawer.code)}</span>'
        "</header>"
        f'<p class="ad-drawer-meta">数据时点 {_e(data_label)} · '
        f"{len(entries)} 个研究入口</p>"
        f'<nav class="ad-drawer-actions" aria-label="研究能力">{actions}</nav>'
        f'<p class="ad-drawer-note">{_e(RESEARCH_ONLY_NOTICE)}</p>'
        "</aside>"
    )


def render_research_nav_html() -> str:
    """按研究流程分组的 13 项能力导航。"""
    sections: list[str] = []
    for group_key, group_title, capabilities in grouped_capabilities():
        links = "".join(
            (
                f'<a class="ad-research-link" data-research-tool="{_e(item.key)}" '
                f'href="#research-{_e(item.key)}">'
                f'<span class="ad-research-link-label">{_e(item.label)}</span>'
                f'<small class="ad-research-link-hint">{_e(item.summary)}</small>'
                "</a>"
            )
            for item in capabilities
        )
        sections.append(
            f'<section class="ad-research-group" data-group="{_e(group_key)}">'
            f"<h3>{_e(group_title)}</h3>"
            f'<div class="ad-research-links">{links}</div>'
            "</section>"
        )
    return '<nav class="ad-research-nav" aria-label="研究能力">' + "".join(sections) + "</nav>"


def _param_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)) or value is None:
        return str(value)
    return json.dumps(value, ensure_ascii=False, default=str)


@dataclass(frozen=True)
class ResearchCard:
    """带证据、反证、数据时点、参数与代码版本的研究结论卡片。

    构造即校验：缺任何一项来源信息都不能成为研究结论。卡片只产出
    “待用户确认”的候选载荷，不写 Decision 账本。
    """

    title: str
    conclusion: str
    instrument: str = ""
    data_as_of: str = ""
    params: Mapping[str, Any] = field(default_factory=dict)
    evidence: tuple[str, ...] = ()
    counter_evidence: tuple[str, ...] = ()
    code_version: str = ""
    created_at: str = field(default_factory=_now_label)

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", _required(self.title, "研究标题"))
        object.__setattr__(self, "conclusion", _required(self.conclusion, "研究结论"))
        object.__setattr__(self, "instrument", str(self.instrument).strip())
        object.__setattr__(self, "data_as_of", _required(self.data_as_of, "数据时点"))
        object.__setattr__(self, "params", _params(self.params))
        object.__setattr__(self, "evidence", _string_tuple(self.evidence, "证据"))
        object.__setattr__(self, "counter_evidence", _string_tuple(self.counter_evidence, "反证"))
        object.__setattr__(self, "code_version", _required(self.code_version, "代码版本"))
        object.__setattr__(self, "created_at", _required(self.created_at, "生成时间"))

    @property
    def decision_status(self) -> str:
        return "research_only"

    def decision_candidate_payload(self) -> dict[str, Any]:
        """给 Decision 工作区的候选载荷，必须由用户再次确认。"""
        return {
            "kind": "research_candidate",
            "title": self.title,
            "instrument": self.instrument,
            "conclusion": self.conclusion,
            "evidence": list(self.evidence),
            "counter_evidence": list(self.counter_evidence),
            "data_as_of": self.data_as_of,
            "params": dict(self.params),
            "code_version": self.code_version,
            "created_at": self.created_at,
            "research_only": True,
            "requires_user_confirmation": True,
            "writes_ledger": False,
            "notice": RESEARCH_ONLY_NOTICE,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "conclusion": self.conclusion,
            "instrument": self.instrument,
            "data_as_of": self.data_as_of,
            "params": dict(self.params),
            "evidence": list(self.evidence),
            "counter_evidence": list(self.counter_evidence),
            "code_version": self.code_version,
            "created_at": self.created_at,
            "decision_status": self.decision_status,
        }

    def render_html(self) -> str:
        evidence = "".join(f"<li>{_e(item)}</li>" for item in self.evidence)
        counter = "".join(f"<li>{_e(item)}</li>" for item in self.counter_evidence)
        params = "".join(
            f"<div><dt>{_e(key)}</dt><dd>{_e(_param_text(value))}</dd></div>" for key, value in self.params.items()
        )
        instrument = self.instrument or "全市场"
        return (
            f'<article class="ad-research-card" data-research-only="true" '
            f'data-instrument="{_e(self.instrument)}">'
            '<header class="ad-research-card-head">'
            '<span class="ad-tag ad-tag-research">研究结论</span>'
            f"<h3>{_e(self.title)}</h3>"
            f'<p class="ad-research-card-meta">标的 {_e(instrument)} · '
            f"数据时点 {_e(self.data_as_of)} · 代码版本 {_e(self.code_version)} · "
            f"生成 {_e(self.created_at)}</p>"
            "</header>"
            f'<section class="ad-research-conclusion"><h4>结论</h4><p>{_e(self.conclusion)}</p></section>'
            f'<section class="ad-research-evidence"><h4>证据</h4><ul>{evidence}</ul></section>'
            f'<section class="ad-research-counter"><h4>反证</h4><ul>{counter}</ul></section>'
            f'<section class="ad-research-params-wrap"><h4>参数</h4>'
            f'<dl class="ad-research-params">{params}</dl></section>'
            f'<footer class="ad-research-card-foot">{_e(RESEARCH_ONLY_NOTICE)}</footer>'
            "</article>"
        )


@dataclass(frozen=True)
class ResearchBoard:
    """研究卡片集合，最新在前；只读聚合，不触达 Decision。"""

    cards: tuple[ResearchCard, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "cards", tuple(self.cards))

    def add(self, card: ResearchCard) -> ResearchBoard:
        cards = sorted((card, *self.cards), key=lambda item: item.created_at, reverse=True)
        return replace(self, cards=tuple(cards))

    def for_instrument(self, code: str) -> tuple[ResearchCard, ...]:
        target = str(code).strip().casefold()
        return tuple(card for card in self.cards if card.instrument.strip().casefold() == target)

    def latest(self) -> ResearchCard | None:
        return self.cards[0] if self.cards else None

    def render_html(self, *, title: str = "研究卡片") -> str:
        if not self.cards:
            return (
                '<section class="ad-research-board">'
                f"<h2>{_e(title)}</h2>"
                '<p class="ad-empty">暂无研究卡片。</p>'
                "</section>"
            )
        cards = "".join(card.render_html() for card in self.cards)
        return (
            f'<section class="ad-research-board"><h2>{_e(title)}</h2>'
            f'<div class="ad-research-cards">{cards}</div></section>'
        )


def render_research_landing_html(
    *,
    drawer: InstrumentDrawer | None = None,
    cards: Iterable[ResearchCard] = (),
    title: str = "Research 工作区",
) -> str:
    """研究区首屏：标的抽屉 + 13 能力导航 + 研究卡片。"""
    drawer_html = render_instrument_drawer_html(drawer) if drawer else ""
    cards_html = "".join(card.render_html() for card in cards)
    cards_section = f'<section class="ad-research-cards">{cards_html}</section>' if cards_html else ""
    # 抽屉已带一条同样的边界声明；再渲染 landing 页脚会出现相邻重复。
    boundary = "" if drawer else f'<p class="ad-research-boundary">{_e(RESEARCH_ONLY_NOTICE)}</p>'
    return (
        '<section class="ad-research-landing">'
        '<header class="ad-research-landing-head">'
        '<p class="ad-kicker">Research</p>'
        f"<h2>{_e(title)}</h2>"
        "<p>13 项研究能力统一入口；研究结论只停留在研究区。</p>"
        "</header>"
        f"{drawer_html}"
        f"{render_research_nav_html()}"
        f"{cards_section}"
        f"{boundary}"
        "</section>"
    )


@dataclass(frozen=True)
class RouteDecision:
    """旧 13 Tab 路由的解析结果，可重定向也可回退。"""

    workspace: str
    tab: str | None = None
    legacy: bool = False
    redirected: bool = False
    fallback: bool = False
    reason: str = ""

    @property
    def workspace_title(self) -> str:
        if self.workspace == LEGACY_WORKSPACE:
            return "旧版 Tab"
        for workspace in WORKSPACES:
            if workspace.id == self.workspace:
                return workspace.title
        return self.workspace

    def as_dict(self) -> dict[str, Any]:
        return {
            "workspace": self.workspace,
            "workspace_title": self.workspace_title,
            "tab": self.tab,
            "legacy": self.legacy,
            "redirected": self.redirected,
            "fallback": self.fallback,
            "reason": self.reason,
        }


def legacy_redirect_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """默认重定向；设置 ASTOCK_LEGACY_REDIRECT=0/false/off/no 可回退旧 Tab。"""
    source = os.environ if environ is None else environ
    value = str(source.get(LEGACY_REDIRECT_ENV, "1")).strip().casefold()
    return value not in {"0", "false", "off", "no"}


def _workspace_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for workspace in WORKSPACES:
        aliases[workspace.id.strip().casefold()] = workspace.id
        aliases[workspace.title.strip().casefold()] = workspace.id
    return aliases


_WORKSPACE_ALIASES = _workspace_aliases()


def resolve_legacy_tab(value: str) -> tuple[str, str] | None:
    """解析旧 Tab 名称 / 去 emoji 名称 / 英文 key，返回 (旧标签, key)。

    别名表只保留在 ``shell.py``，避免两处解析规则漂移（评审 iss-mxg9ntdv）。
    """
    return _shell_resolve_legacy_tab(str(value or ""))


def _legacy_decision(tab: tuple[str, str], redirect: bool) -> RouteDecision:
    legacy_label, key = tab
    if redirect:
        return RouteDecision(
            "research",
            tab=key,
            legacy=True,
            redirected=True,
            reason=f"旧入口 {legacy_label} → Research / {key}",
        )
    return RouteDecision(
        LEGACY_WORKSPACE,
        tab=key,
        legacy=True,
        reason=f"回退模式：保留旧入口 {legacy_label}",
    )


def resolve_legacy_route(
    value: str,
    *,
    redirect_legacy: bool | None = None,
    environ: Mapping[str, str] | None = None,
) -> RouteDecision:
    """显式按旧 Tab 解析，避免 ``portfolio`` 等 key 与工作区 id 冲突。"""
    raw = str(value or "").strip()
    redirect = legacy_redirect_enabled(environ) if redirect_legacy is None else redirect_legacy
    tab = resolve_legacy_tab(raw)
    if tab is None:
        return RouteDecision(
            FALLBACK_WORKSPACE,
            fallback=True,
            reason=f"未知旧 Tab {raw!r}，回退 Today",
        )
    return _legacy_decision(tab, redirect)


def resolve_route(
    value: str,
    *,
    redirect_legacy: bool | None = None,
    environ: Mapping[str, str] | None = None,
) -> RouteDecision:
    """解析工作区/旧路由：默认深链到 Research，开关关闭时回退旧版。

    新工作区 id / 中文名优先于同名旧 Tab key（例如 ``portfolio`` 与「组合」）；
    旧 Tab 的显式入口可写成 ``tab:portfolio``，或直接调用
    :func:`resolve_legacy_route`。
    """
    raw = str(value or "").strip()
    redirect = legacy_redirect_enabled(environ) if redirect_legacy is None else redirect_legacy
    if not raw:
        return RouteDecision(
            FALLBACK_WORKSPACE,
            fallback=True,
            reason="空路由，回退 Today",
        )
    if raw.casefold().startswith("tab:"):
        explicit = raw.split(":", 1)[1]
        return resolve_legacy_route(
            explicit,
            redirect_legacy=redirect,
            environ=environ,
        )
    workspace = _WORKSPACE_ALIASES.get(raw.casefold())
    if workspace is not None:
        return RouteDecision(workspace, reason=f"工作区 {workspace}")
    tab = resolve_legacy_tab(raw)
    if tab is not None:
        return _legacy_decision(tab, redirect)
    if raw.casefold() in {"旧版", "legacy", "legacy-mode"}:
        if redirect:
            return RouteDecision(
                "research",
                legacy=True,
                redirected=True,
                reason="旧版入口 → Research",
            )
        return RouteDecision(
            LEGACY_WORKSPACE,
            legacy=True,
            reason="回退模式：保留旧版入口",
        )
    return RouteDecision(
        FALLBACK_WORKSPACE,
        fallback=True,
        reason=f"未知路由 {raw!r}，回退 Today",
    )


__all__ = [
    "CAPABILITIES",
    "CAPABILITY_BY_KEY",
    "CAPABILITY_GROUPS",
    "CODE_VERSION_ENV",
    "FALLBACK_WORKSPACE",
    "LEGACY_REDIRECT_ENV",
    "LEGACY_WORKSPACE",
    "RESEARCH_LENSES",
    "RESEARCH_ONLY_NOTICE",
    "Capability",
    "InstrumentDrawer",
    "ResearchBoard",
    "ResearchCard",
    "ResearchEntry",
    "ResearchLens",
    "RouteDecision",
    "build_research_entry",
    "capability_entry_exists",
    "current_code_version",
    "drawer_entries",
    "grouped_capabilities",
    "legacy_redirect_enabled",
    "missing_capability_entries",
    "open_lens",
    "render_instrument_drawer_html",
    "render_research_landing_html",
    "render_research_nav_html",
    "resolve_capability",
    "resolve_legacy_route",
    "resolve_legacy_tab",
    "resolve_lens",
    "resolve_route",
]
