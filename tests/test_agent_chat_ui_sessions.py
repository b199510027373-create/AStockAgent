"""AI 对话 Tab 的会话隔离测试（plan-20261214-001 / ADR-0021）。

只验证装配层：同一浏览器标签复用同一个控制器，不同标签互不串话，
图表导出落到各自的会话目录；不重复测 Agent 业务逻辑。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import gradio as gr
import pytest

from astock.access import SessionRegistry
from astock.agent.chat import ChatEvent
from astock.agent_chat_ui import (
    agent_export_dir,
    build_agent_chat_tab,
    session_export_dir,
)


class _FakeController:
    def __init__(self, key: str) -> None:
        self.key = key
        self.questions: list[str] = []
        self.interrupts = 0
        self.new_sessions = 0
        self.db_path: Path | None = None

    def ask(
        self,
        text: str,
        *,
        attachments: Any = (),
        files: Any = (),
    ):
        self.questions.append(text)
        yield ChatEvent(kind="status", text="正在分析…")
        yield ChatEvent(kind="answer", text=f"来自 {self.key} 的回答")
        yield ChatEvent(kind="done", text="完成")

    def model_banner(self) -> str:
        return "fake"

    def interrupt(self) -> str:
        self.interrupts += 1
        return "已中断"

    def new_session(self) -> None:
        self.new_sessions += 1


@pytest.fixture()
def tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ASTOCK_AGENT_EXPORT_DIR", str(tmp_path / "exports"))
    created: dict[str, _FakeController] = {}

    def factory(key: str) -> _FakeController:
        created[key] = _FakeController(key)
        return created[key]

    registry = SessionRegistry(factory, max_entries=4)
    with gr.Blocks():
        components = build_agent_chat_tab(
            sessions=registry,
            session_key=lambda request: request.session_hash,
            banner="每个标签独立",
        )
    return components, registry, created


def _run(components: dict[str, Any], text: str, session_hash: str) -> tuple[Any, ...]:
    request = SimpleNamespace(session_hash=session_hash)
    frames = list(components["respond"](text, [], [], None, None, request))
    assert frames
    return frames[-1]


def test_two_tabs_get_separate_controllers(tab) -> None:
    components, registry, created = tab
    _run(components, "第一个标签的问题", "tab-a")
    _run(components, "第二个标签的问题", "tab-b")
    _run(components, "第一个标签再问一次", "tab-a")

    assert set(created) == {"tab-a", "tab-b"}
    assert created["tab-a"].questions == ["第一个标签的问题", "第一个标签再问一次"]
    assert created["tab-b"].questions == ["第二个标签的问题"]
    assert len(registry) == 2


def test_exports_are_isolated_per_tab(tab, tmp_path: Path) -> None:
    components, _registry, _created = tab
    final = _run(components, "画个图", "tab-a")
    assert final[5] == "完成"
    export_root = agent_export_dir()
    assert export_root == tmp_path / "exports"
    assert session_export_dir("tab-a").is_dir()
    assert session_export_dir("tab-a").parent == export_root
    assert session_export_dir("tab-b").is_dir() is False


def test_default_key_keeps_shared_export_dir() -> None:
    assert session_export_dir("default") == agent_export_dir()
    assert session_export_dir("") == agent_export_dir()


def test_request_without_session_hash_falls_back_to_default_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASTOCK_AGENT_EXPORT_DIR", str(tmp_path / "exports"))
    created: list[str] = []

    def factory(key: str) -> _FakeController:
        created.append(key)
        return _FakeController(key)

    registry = SessionRegistry(factory)
    with gr.Blocks():
        components = build_agent_chat_tab(sessions=registry, banner="x")
    frames = list(components["respond"]("hi", [], [], None, None, None))
    assert frames[-1][5] == "完成"
    assert created == ["default"]


def test_legacy_single_controller_mode_is_unchanged() -> None:
    controller = _FakeController("legacy")
    with gr.Blocks():
        components = build_agent_chat_tab(controller=controller)
    frames = list(components["respond"]("hi", [], [], None, None))
    assert frames[-1][5] == "完成"
    assert controller.questions == ["hi"]
    assert components["controller"] is controller
    # 旧入口没有 request 时仍解析到同一个控制器。
    assert components["session_key"](None) == "default"
