"""Advisor 层：Shell / 视觉 token（ADR-019 / ADR-020）与资产模型 / IPS（plan-20261207-002）。

- :mod:`astock.advisor.shell`：6 工作区壳、Context Bar/Tree、证据栏、作品栏、命令面板。
- :mod:`astock.advisor.design`：Light/Dark token、组件基线 CSS、Plotly 主题。
- :mod:`astock.advisor.model` / :mod:`astock.advisor.ips`：高净值证券资产模型与 IPS。
"""

from astock.advisor.design import (
    TOKENS,
    advisor_css,
    advisor_theme,
    contrast_ratio,
    plotly_colorway,
    plotly_layout,
)
from astock.advisor.shell import (
    DISCLAIMER,
    LEGACY_TABS,
    MODES,
    WORKSPACE_IDS,
    WORKSPACES,
    AdvisorShell,
    ContextState,
    advisor_js,
    build_advisor_shell,
    build_command_catalog,
    handle_command,
    normalize_workspace,
    render_artifact_tray_html,
    render_context_bar_html,
    render_evidence_html,
    render_research_shelf_html,
    resolve_object_target,
    search_commands,
    state_for_workspace,
    workspace_html,
    workspace_visibility,
)

__all__ = [
    "DISCLAIMER",
    "LEGACY_TABS",
    "MODES",
    "TOKENS",
    "WORKSPACES",
    "WORKSPACE_IDS",
    "AdvisorShell",
    "ContextState",
    "advisor_css",
    "advisor_js",
    "advisor_theme",
    "build_advisor_shell",
    "build_command_catalog",
    "contrast_ratio",
    "handle_command",
    "normalize_workspace",
    "plotly_colorway",
    "plotly_layout",
    "render_artifact_tray_html",
    "render_context_bar_html",
    "render_evidence_html",
    "render_research_shelf_html",
    "resolve_object_target",
    "search_commands",
    "state_for_workspace",
    "workspace_html",
    "workspace_visibility",
]
