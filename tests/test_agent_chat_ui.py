"""plan-20261128-005 的 UI 验收证据：引用可点击、真实表格图、导出/重放、失败明说。

与 ``tests/test_agent_chat.py`` 的分工：那边覆盖 ``chat.py`` 的单元行为与
Gradio 装配冒烟；这里从「自然语言提问 → 组件输出」走一遍，固定在验收
标准 ①–④ 上，避免收口时只凭源码字符串断言。

- 验收 1：回答正文里的「《文件名》页码/工作表」是 ``#cite-N`` 链接，详情卡
  使用同一锚点；答案里没有该标签时不得凭 metadata 造出假链接。
- 验收 2：真实 ``table_chart`` 工具（不是桩）经运行时返回 figure，组件里
  必须出现可渲染的 iframe，而不是把图降级成一段文字。
- 验收 3：同一轮回答的 HTML 导出落盘，并且 ``replay_last`` 能按审计记录
  重放出 ``.replay.html``。
- 验收 4：表格图失败时，降级面板给出原因与缺失参数，回答仍正常结束。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest import mock

import gradio as gr
from openpyxl import Workbook

from astock.agent import (
    AgentRuntime,
    AgentSession,
    FakeModel,
    StopReason,
    ToolCall,
    ToolResult,
)
from astock.agent import files as F
from astock.agent.chat import AgentChatController, ChatEvent
from astock.agent.tools.file_tools import build_file_registry
from astock.agent.types import AgentRunResult, StepRecord
from astock.agent_chat_ui import build_agent_chat_tab

UPLOADED_AT = "2026-11-30T00:00:00+08:00"


def _step(
    *,
    index: int = 0,
    tool: str,
    result: ToolResult,
    arguments: dict[str, Any] | None = None,
) -> StepRecord:
    return StepRecord(
        index=index,
        plan=f"调用 {tool}",
        tool=tool,
        arguments=dict(arguments or {}),
        result=result,
        observation=result.text,
        reflection="",
        tokens=0,
        elapsed=0.0,
    )


class _ScriptedController:
    """最小控制器：只回放固定步骤与回答，用来隔离 UI 接线本身。"""

    db_path = None

    def __init__(self, steps: list[StepRecord], answer: str) -> None:
        self._steps = steps
        self._answer = answer

    def model_banner(self) -> str:
        return "离线桩"

    def ask(self, text: str, attachments: Any = (), files: Any = ()):
        for step in self._steps:
            yield ChatEvent(kind="step", step=step, text="")
        yield ChatEvent(kind="answer", text=self._answer)
        yield ChatEvent(
            kind="done",
            text="已完成。",
            result=AgentRunResult(
                answer=self._answer,
                stop_reason=StopReason.COMPLETED,
                steps=list(self._steps),
                tokens_used=1,
                elapsed_seconds=0.1,
                session_id="s",
            ),
        )

    def interrupt(self) -> str:
        return ""

    def new_session(self) -> None:
        return None


def _make_xlsx(path: Path) -> Path:
    book = Workbook()
    book.remove(book.active)
    sheet = book.create_sheet(title="月度销售")
    for row in (
        ["月份", "销售额"],
        ["2026-01", 210000],
        ["2026-02", 240000],
        ["2026-03", 560000],
    ):
        sheet.append(row)
    book.save(path)
    return path


def test_answer_citation_is_clickable_and_links_to_detail_card() -> None:
    """验收 1：回答中的《文件》页码是 #cite-N 链接，详情卡同锚点。"""
    label = "《年报.pdf》第 2 页"
    answer = "根据《年报.pdf》第 2 页，营业收入同比增长 12%。"
    step = _step(
        tool="file_search",
        arguments={"query": "营业收入"},
        result=ToolResult(
            text="营业收入同比增长 12%",
            source="file:年报.pdf",
            metadata={"citations": [label]},
        ),
    )
    with gr.Blocks():
        components = build_agent_chat_tab(controller=_ScriptedController([step], answer))
    final = list(components["respond"]("营收增速如何？", [], [], []))[-1]

    shown = final[0][-1]["content"]
    assert f"[{label}](#cite-1)" in shown
    assert "营业收入同比增长 12%" in shown
    assert 'id="cite-1"' in final[4]
    assert 'href="#cite-1"' in final[4]


def test_answer_without_citation_text_gets_no_phantom_link() -> None:
    """引用只在工具 metadata 里、正文没写标签时，不得改写回答制造假链接。"""
    answer = "已根据文件内容整理，详见右侧引用。"
    step = _step(
        tool="file_search",
        arguments={"query": "营收"},
        result=ToolResult(
            text="命中",
            source="file:年报.pdf",
            metadata={"citations": ["《年报.pdf》第 2 页"]},
        ),
    )
    with gr.Blocks():
        components = build_agent_chat_tab(controller=_ScriptedController([step], answer))
    final = list(components["respond"]("总结一下", [], [], []))[-1]

    assert final[0][-1]["content"] == answer
    assert "cite-1" in final[4]  # 详情卡仍可点，但回答正文没有被篡改


def test_real_table_chart_returns_figure_export_and_replay(tmp_path: Path) -> None:
    """验收 2/3：真实 table_chart → 可渲染 figure → HTML 导出 → 按记录重放。"""
    store = tmp_path / "store"
    index_db = tmp_path / "index.db"
    audit_db = tmp_path / "audit.db"
    artifacts = tmp_path / "artifacts"
    source = _make_xlsx(tmp_path / "月度销售.xlsx")
    ingested = F.ingest_file(
        source, root=store, db_path=index_db, uploaded_at=UPLOADED_AT, index=True
    )
    assert ingested.status == F.STATUS_OK, ingested.warnings
    citation = "《月度销售.xlsx》工作表「月度销售」A1:B4"
    model = FakeModel(
        [
            ToolCall(
                name="table_chart",
                arguments={
                    "file_id": ingested.meta["file_id"],
                    "sheet": "月度销售",
                    "columns": ["月份", "销售额"],
                    "group_by": "月份",
                    "metric": "销售额",
                    "agg": "sum",
                    "chart_type": "bar",
                    "title": "2026 年各月销售额",
                },
            ),
            f"已按月份汇总销售额，见图。{citation}",
        ]
    )
    registry = build_file_registry(
        root=store, audit_db_path=audit_db, artifact_root=artifacts
    )
    runtime = AgentRuntime(model, registry=registry, session=AgentSession(), auto_save=False)
    controller = AgentChatController(
        model_factory=lambda: model,
        runtime_factory=lambda _model: runtime,
        root=store,
        db_path=audit_db,
        chunk_chars=200,
    )
    export_root = tmp_path / "exports"
    with mock.patch.dict(os.environ, {"ASTOCK_AGENT_EXPORT_DIR": str(export_root)}):
        with gr.Blocks():
            components = build_agent_chat_tab(controller=controller, artifact_root=artifacts)
        frames = list(
            components["respond"]("把月度销售按月份汇总，画成柱状图", [], [], [])
        )
        final = frames[-1]
        replay_html, replay_files, replay_status, replay_figures = components[
            "replay_last"
        ](final[8], final[6])

    # 验收 2：不是「建议画图」的文字，而是真实 figure。
    assert "table_chart" in final[2]
    assert "<iframe" in final[3]
    assert "plotly" in final[3].lower()
    assert len(final[8]) == 1
    assert final[8][0].artifact_id
    assert final[8][0].artifact_version >= 1
    # 引用链接与导出文件都到 UI。
    assert f"[{citation}](#cite-1)" in final[0][-1]["content"]
    assert 'id="cite-1"' in final[4]
    html_files = [Path(item) for item in final[6] if str(item).endswith(".html")]
    assert html_files and html_files[0].is_file()
    assert not final[7] or "PNG 未导出" in final[7]

    # 验收 3：一次重放按审计记录还原，不改写原记录。
    assert "已按记录重放" in replay_status
    assert "<iframe" in replay_html
    assert any(str(item).endswith(".replay.html") for item in replay_files)
    assert replay_figures[-1].artifact_id == final[8][0].artifact_id
    assert replay_figures[-1].artifact_version == final[8][0].artifact_version


def test_table_chart_failure_explains_reason_and_missing_inputs() -> None:
    """验收 4：失败时降级面板写明原因与缺少的输入，不静默当成功。"""
    step = _step(
        tool="table_chart",
        arguments={"sheet": "月度销售"},
        result=ToolResult(
            error="找不到文件 file_id：请先 file_list 选择文件",
            metadata={"file": "月度销售.xlsx"},
        ),
    )
    with gr.Blocks():
        components = build_agent_chat_tab(
            controller=_ScriptedController([step], "这轮没有生成图表。")
        )
    final = list(components["respond"]("把月度销售画成柱状图", [], [], []))[-1]

    issues = final[7]
    assert "图表没有按预期生成" in issues
    assert "找不到文件 file_id" in issues
    assert "缺失输入/条件" in issues
    for key in ("file_id", "columns", "group_by", "metric"):
        assert key in issues
    # 回答本身仍然完整收尾，不因图表失败而白屏。
    assert final[0][-1]["content"].startswith("这轮没有生成图表")
    assert "已完成" in final[5]
