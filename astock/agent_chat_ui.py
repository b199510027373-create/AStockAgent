"""「AI 对话」Tab 的 Gradio 装配（ADR-013 / ADR-016）。

只做组件与事件连线，业务逻辑都在 :mod:`astock.agent.chat`（契约 ARCH-01：
``*_ui`` 只装配不实现指标/回测/统计）。

交互要点：

- 上传 1–5 个文件，上传即解析并显示状态；超限/扫描件/加密文件按行给出原因；
- 发送后先显示「正在分析」，每个工具步骤完成后时间线增量刷新；
- 最终回答按标点切片增量写入 Chatbot（模型层仍是一次性返回，见 chat.py 说明）；
- 图表以 ``iframe srcdoc`` 内嵌在回答区，附带可展开的 ChartSpec/来源；
- 引用以「《文件名》页码/工作表」列出，点击跳转到带正文摘录的详情卡；
- 中断按钮取消发送事件并调用运行时协作式中断，已产出内容留在页面上。
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import fields, is_dataclass, replace
from pathlib import Path
from typing import Any

import gradio as gr

from astock.access import SessionRegistry
from astock.agent.chat import (
    AgentChatController,
    Attachment,
    ChartIssue,
    Citation,
    Figure,
    attachment_summary,
    collect_chart_issues,
    collect_citations,
    collect_figures,
    export_figures,
    ingest_attachments,
    render_chart_issues_html,
    render_citations_html,
    render_figures_html,
    render_steps_html,
    replay_figure,
)
from astock.agent.types import AgentRunResult, StepRecord

__all__ = [
    "AGENT_EXPORT_DIR",
    "agent_export_allowed_paths",
    "agent_export_dir",
    "build_agent_chat_tab",
    "model_status_banner",
    "session_export_dir",
]

#: Chatbot 初始值（Gradio 6 的 messages 格式；键名固定为 role/content）。
_EMPTY_HISTORY: list[Any] = []

_FILE_TYPES = [".pdf", ".docx", ".xlsx", ".xls", ".csv", ".txt", ".md"]

_EMPTY_FIGURES = render_figures_html([])
_EMPTY_CITATIONS = render_citations_html([])
_EMPTY_ISSUES = render_chart_issues_html([])
#: 图表导出目录：只放本轮可下载的 HTML/PNG；同一 artifact 重绘时覆盖同名文件。
#: 可用 ``ASTOCK_AGENT_EXPORT_DIR`` 覆盖（测试/部署隔离），默认在系统临时目录。
_DEFAULT_EXPORT_DIR = Path(tempfile.gettempdir()) / "astock-agent-exports"
AGENT_EXPORT_DIR = _DEFAULT_EXPORT_DIR


def _redact_display_data(value: Any) -> Any:
    """递归脱敏待渲染/待写入 UI State 的数据，且必须发生在截断之前。"""

    from astock.config import redact

    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        return {
            (_redact_display_data(key) if isinstance(key, str) else key):
            _redact_display_data(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_display_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_display_data(item) for item in value)
    if isinstance(value, set):
        return {_redact_display_data(item) for item in value}
    if is_dataclass(value) and not isinstance(value, type):
        init_fields = {item.name for item in fields(value) if item.init}
        updates: dict[str, Any] = {}
        for item in fields(value):
            if item.name not in init_fields or not hasattr(value, item.name):
                continue
            original = getattr(value, item.name)
            cleaned = _redact_display_data(original)
            if cleaned != original:
                updates[item.name] = cleaned
        return replace(value, **updates) if updates else value
    return value


def agent_export_dir() -> Path:
    """返回当前图表导出目录；环境变量在每次调用时生效，便于测试隔离。"""
    override = os.environ.get("ASTOCK_AGENT_EXPORT_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return _DEFAULT_EXPORT_DIR


def agent_export_allowed_paths() -> list[str]:
    """返回启动 Gradio 时必须加入 ``allowed_paths`` 的导出目录。

    Gradio 的 ``/file=`` 端点只服务上传目录、缓存目录和显式允许的路径；
    不配置时浏览器下载导出文件会得到 403。
    """
    return [str(agent_export_dir())]


def session_export_dir(key: str) -> Path:
    """会话专属导出目录；``default`` 键保持旧的共享目录（app.py 单页模式）。

    目录名是会话键的 SHA-256 前缀，既是稳定路径又不泄露会话哈希/token；
    ``agent_export_dir()`` 在有登录门时作为父目录被整体放行。
    """
    base = agent_export_dir()
    if not key or key == "default":
        return base
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return base / digest


def _default_session_key(request: Any) -> str:
    """按浏览器标签隔离：Gradio 给每个页面会话一个 ``session_hash``。"""
    value = getattr(request, "session_hash", None)
    return str(value) if value else "default"


def _default_model_banner() -> str:
    """多会话模式的初始横幅：只读当前（会话）配置，不建模型、不发网络请求。"""
    try:
        from astock.agent.gateway import GatewaySettings

        settings = GatewaySettings.from_env()
    except Exception:  # noqa: BLE001 - 横幅失败不能让页面开不起来
        return "🧠 每个浏览器会话独立对话与导出；模型状态见首轮回答。"
    if settings.provider != "rule" and not settings.api_key:
        return (
            "⚠️ 模型未就绪：当前会话未配置 DeepSeek key（也未配置 AGENT_API_KEY），"
            "提问会得到降级提示；每个浏览器会话独立对话与导出。"
        )
    return (
        f"🧠 模型：{settings.provider}/{settings.model or '默认'}"
        "（每个浏览器会话独立对话与导出）"
    )


def model_status_banner(session_id: str | None = None) -> str:
    """按会话凭证计算模型横幅（供页面加载与保存/清除 BYOK 后刷新）。"""

    from astock.config import use_session

    with use_session(session_id or None):
        return _default_model_banner()


def _paths(value: Any) -> list[str]:
    """兼容 ``gr.File`` 返回 str 路径 / FileData 对象 / None。"""
    if not value:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    paths: list[str] = []
    for item in items:
        if isinstance(item, (str, Path)):
            paths.append(str(item))
            continue
        path = getattr(item, "name", None) or getattr(item, "path", None)
        if path:
            paths.append(str(path))
    return paths


def _content_text(content: Any) -> str:
    """Gradio 6 回传的 content 可能是 str，也可能是 text block 列表。"""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if text:
                    parts.append(str(text))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content or "")


def _normalise_history(value: Any) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for item in value or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in {"user", "assistant"}:
            continue
        history.append({"role": role, "content": _content_text(item.get("content"))})
    return history


#: 与 ``render_citations_html`` 默认 ``limit=20`` 对齐：只有前 20 条有详情卡锚点。
_CITATION_LINK_LIMIT = 20
#: 引用详情卡保留最近 8 轮；更早的轮次被裁掉后其锚点失效，避免无限增长。
_CITATION_TURNS_KEPT = 8


def _citation_prefix(turn: int | None) -> str:
    """引用锚点前缀：``cite``（单轮）或 ``cite-<轮次>``（多轮隔离）。"""
    return "cite" if turn is None else f"cite-{turn}"


def link_answer_citations(
    answer: str, citations: Sequence[Citation], *, turn: int | None = None
) -> str:
    """把回答正文里的引用标签换成指向详情卡的可点击链接。

    ``render_citations_html`` 按引用顺序生成锚点；这里用同一顺序把
    「《文件名》第 N 页 / 工作表「名」」包成 Markdown 链接，读者在回答里
    直接点引用就能跳到下方详情卡（验收 1：回答带可点击来源）。已经是链接的
    文本不重复包裹；没有精确出现在正文里的引用不改写回答。

    ``turn`` 为当前轮次时锚点带轮次前缀（``cite-2-1``）：多轮对话里每轮都从
    ``cite-1`` 重新编号，不加前缀会让第一轮回答的链接指到第三轮的卡片
    （评审 iss-mx3hm0he）。
    """
    if not answer or not citations:
        return answer
    anchors: dict[str, int] = {}
    for position, citation in enumerate(citations[:_CITATION_LINK_LIMIT], start=1):
        if citation.label:
            anchors.setdefault(citation.label, position)
    if not anchors:
        return answer
    prefix = _citation_prefix(turn)
    labels = sorted(anchors, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(label) for label in labels))

    def _replace(match: re.Match[str]) -> str:
        label = match.group(0)
        start, end = match.span()
        if start > 0 and answer[start - 1] == "[" and answer[end : end + 2] == "](":
            return label
        return f"[{label}](#{prefix}-{anchors[label]})"

    return pattern.sub(_replace, answer)


def _namespaced_citations_html(
    citations: Sequence[Citation],
    *,
    turn: int,
    memo: dict[tuple[Any, ...], Any] | None = None,
) -> str:
    """渲染本轮引用卡，并把 ``cite-N`` 锚点改写成 ``cite-<turn>-N``。"""
    if not citations:
        return ""
    html = render_citations_html(citations, memo=memo)
    prefix = f"cite-{turn}-"
    html = html.replace('href="#cite-', f'href="#{prefix}')
    html = html.replace('id="cite-', f'id="{prefix}')
    return f'<div class="astock-cite-turn" data-turn="{turn}">{html}</div>'


def _normalise_cite_turns(value: Any) -> list[tuple[int, str]]:
    """还原 ``gr.State`` 里保存的历史引用块；坏数据直接丢弃而不是白屏。"""
    if not isinstance(value, (list, tuple)):
        return []
    turns: list[tuple[int, str]] = []
    for item in value:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        try:
            turn = int(item[0])
        except (TypeError, ValueError):
            continue
        html = str(item[1] or "")
        if html:
            turns.append((turn, html))
    return turns[-_CITATION_TURNS_KEPT:]


def build_agent_chat_tab(
    *,
    controller: AgentChatController | None = None,
    context_provider: Callable[[str], str] | None = None,
    db_path: str | Path | None = None,
    artifact_root: str | Path | None = None,
    sessions: SessionRegistry | None = None,
    session_key: Callable[[Any], str] | None = None,
    banner: str | None = None,
    credential_state: Any = None,
) -> dict[str, Any]:
    """装配 AI 对话 Tab，返回关键组件（供 app.py 与其他 Tab 联动/测试）。

    ``db_path`` 透传到 ``AgentChatController``：生产入口必须传
    ``astock.agent.store.DEFAULT_DB_PATH``，否则本轮的 run / 工具步骤不会落
    ``agent_runs`` / ``agent_steps``（AGENT-02 / ADR-017）。

    会话隔离（ADR-0021）：传入 ``sessions``（``astock.access.SessionRegistry``）
    后，每个 ``session_key(request)`` 得到独立控制器——对话上下文、在途运行、
    图表导出目录都按会话分开；``session_key`` 缺省用 Gradio 的
    ``request.session_hash``（浏览器标签级隔离）。不传 ``sessions`` 且不传
    ``controller`` 时同样默认按浏览器标签隔离；显式传 ``controller`` 才保持
    旧的单控制器行为（测试与嵌入场景）。
    """
    if sessions is None and controller is not None:
        sessions = SessionRegistry(lambda _key: controller, max_entries=1)
        session_key = session_key or (lambda _request: "default")
    elif sessions is None:
        sessions = SessionRegistry(
            lambda _key: AgentChatController(
                context_provider=context_provider, db_path=db_path
            ),
            max_entries=8,
        )
        session_key = session_key or _default_session_key
    else:
        session_key = session_key or _default_session_key

    if banner is not None:
        banner_text = banner
    elif controller is not None:
        banner_text = controller.model_banner()
    else:
        banner_text = _default_model_banner()

    with gr.Row():
        with gr.Column(scale=3):
            chatbot = gr.Chatbot(
                value=list(_EMPTY_HISTORY),
                label="对话",
                height=520,
                render_markdown=True,
            )
            chart_issues_html = gr.HTML(value=_EMPTY_ISSUES)
            figures_html = gr.HTML(value=_EMPTY_FIGURES)
            export_files = gr.File(
                label="图表导出（HTML / PNG，可多选下载）",
                file_count="multiple",
                interactive=False,
            )
            replay = gr.Button("🔁 按记录重放最近图表", size="sm")
            with gr.Row():
                message = gr.Textbox(
                    label="问题",
                    placeholder="如：上传的财报里营收增速如何？顺便画一下 600519.SH 的 K 线",
                    scale=4,
                    lines=2,
                )
                send = gr.Button("发送", variant="primary", scale=1)
                stop = gr.Button("⏹ 中断", variant="stop", scale=1)
            status = gr.Markdown(value="就绪。")
            clear = gr.Button("清空对话")

        with gr.Column(scale=2):
            model_status = gr.Markdown(value=banner_text)
            uploader = gr.File(
                label="附件（1–5 个，单文件 ≤ 20 MiB）",
                file_count="multiple",
                file_types=_FILE_TYPES,
                type="filepath",
            )
            upload_status = gr.Markdown(value=attachment_summary([]))
            steps_html = gr.HTML(value=render_steps_html([]))
            citations_html = gr.HTML(value=_EMPTY_CITATIONS)

    attachments_state = gr.State(value=[])
    figures_state = gr.State(value=[])
    #: 已结束轮次的引用块（轮次, HTML）；保留最近 8 轮，旧回答的锚点才不会断。
    cite_turns_state = gr.State(value=[])

    def handle_uploads(files: Any) -> tuple[list[Attachment], str]:
        paths = _paths(files)
        if not paths:
            return [], attachment_summary([])
        attachments = ingest_attachments(paths)
        return attachments, attachment_summary(attachments)

    def _respond_core(
        message: Any,
        history: Any,
        attachments: Sequence[Attachment] | None,
        files: Any,
        cite_turns: Any = None,
        request: gr.Request | None = None,
    ) -> Iterator[tuple[Any, ...]]:
        from astock.config import redact

        key = session_key(request)
        active = sessions.get(key)
        out_dir = session_export_dir(key)
        chat = _redact_display_data(_normalise_history(history))
        text = str(message or "").strip()
        if not text:
            yield (
                chat,
                "",
                gr.skip(),
                gr.skip(),
                gr.skip(),
                "请先输入问题。",
                gr.skip(),
                gr.skip(),
                gr.skip(),
                cite_turns,
            )
            return
        chat.append({"role": "user", "content": redact(text)})
        chat.append({"role": "assistant", "content": ""})
        # 轮次从 1 开始；引用锚点带轮次前缀，旧回答的链接不会指到新卡片。
        turn_no = sum(1 for item in chat if item["role"] == "user")
        turns = _redact_display_data(_normalise_cite_turns(cite_turns))
        steps: list[StepRecord] = []
        figures: list[Figure] = []
        issues: list[ChartIssue] = []
        exports_list: list[str] = []
        citations: list[Citation] = []
        # 引用定位要读盘/扫目录，只在引用集合变化时重算（评审 iss-mwmtt39d）。
        cite_key: tuple[tuple[Any, ...], ...] | None = None
        cite_html = ""
        cite_memo: dict[tuple[Any, ...], Any] = {}

        def current_citations_html() -> str:
            nonlocal cite_key, cite_html
            key = tuple(
                (item.label, item.page, item.sheet, item.file_id) for item in citations
            )
            if key != cite_key:
                cite_key = key
                cite_html = _namespaced_citations_html(
                    citations, turn=turn_no, memo=cite_memo
                )
            return cite_html

        def citations_block() -> str:
            # 当前轮单独渲染；已落进 turns 的旧轮次不再重复。
            blocks = [html for number, html in turns if number != turn_no]
            live = current_citations_html()
            if live:
                blocks.append(live)
            return "".join(blocks) or _EMPTY_CITATIONS

        yield (
            chat,
            "",
            render_steps_html([], pending="正在分析问题…"),
            render_figures_html([]),
            citations_block(),
            "正在分析问题…",
            [],
            _EMPTY_ISSUES,
            [],
            turns,
        )
        try:
            for event in active.ask(
                text, attachments=list(attachments or ()), files=_paths(files)
            ):
                if event.kind == "step" and event.step is not None:
                    # StepRecord 里的 result.text/error、arguments 等都可能来自上游模型；
                    # 先完整脱敏再入库/渲染，避免 render_* 内部 _clip 截断密钥后漏网。
                    steps.append(_redact_display_data(event.step))
                    figures = _redact_display_data(collect_figures(steps))
                    issues = _redact_display_data(collect_chart_issues(steps))
                    citations = _redact_display_data(collect_citations(steps, ""))
                    timeline = render_steps_html(steps, pending="继续分析…")
                    status_text = f"已调用 {redact(event.step.tool)}，继续分析…"
                elif event.kind == "answer":
                    chat[-1]["content"] += redact(event.text)
                    timeline = render_steps_html(steps, pending="正在输出回答…")
                    status_text = "正在输出回答…"
                elif event.kind == "status":
                    timeline = render_steps_html(steps, pending=redact(event.text))
                    status_text = redact(event.text)
                elif event.kind == "done":
                    result: AgentRunResult | None = event.result
                    if result is not None:
                        result_steps = _redact_display_data(result.steps)
                        figures = _redact_display_data(collect_figures(result_steps))
                        issues = _redact_display_data(
                            collect_chart_issues(result_steps)
                        )
                        citations = _redact_display_data(
                            collect_citations(result_steps, redact(result.answer))
                        )
                        if citations:
                            # 把本轮引用卡按轮次存进 State，下一轮重新渲染面板时
                            # 旧回答里的 #cite-<轮次>-N 仍然指向正确卡片。
                            current = current_citations_html()
                            turns = [item for item in turns if item[0] != turn_no]
                            if current:
                                turns.append((turn_no, current))
                            turns = turns[-_CITATION_TURNS_KEPT:]
                        if result.answer and not event.stopped:
                            # 流式阶段点过「停止输出」时，界面保留已产出的片段，
                            # 不用完整回答覆盖，避免与状态栏文案矛盾（iss-mwn7nzfl）。
                            # 引用标签链接到下方详情卡，回答本身即带可点击来源。
                            chat[-1]["content"] = link_answer_citations(
                                redact(result.answer), citations, turn=turn_no
                            )
                    timeline = render_steps_html(steps)
                    status_text = redact(event.text)
                    # 收尾时把本轮图表落成可下载文件；PNG 缺失只记降级说明，
                    # 不让整轮回答失败（接口冻结 v2 §3.5 / ADR-016）。
                    exports_list, export_notes = export_figures(
                        figures, out_dir=out_dir
                    )
                    if export_notes:
                        note = "；".join(export_notes)
                        status_text = (
                            f"{status_text}；{note}" if status_text else note
                        )
                    status_text = redact(status_text)
                else:  # pragma: no cover - 控制器只产出上述四类
                    continue
                yield (
                    chat,
                    "",
                    redact(timeline),
                    render_figures_html(figures),
                    citations_block(),
                    redact(status_text),
                    exports_list,
                    render_chart_issues_html(issues),
                    figures,
                    turns,
                )
        except Exception as exc:  # noqa: BLE001 - 页面不能因为一轮对话而白屏
            safe_steps = _redact_display_data(steps)
            safe_figures = _redact_display_data(figures)
            safe_issues = _redact_display_data(issues)
            safe_turns = _redact_display_data(turns)
            yield (
                _redact_display_data(chat),
                "",
                redact(render_steps_html(safe_steps)),
                redact(render_figures_html(safe_figures)),
                redact(citations_block()),
                f"⚠️ 本轮出错：{type(exc).__name__}: {redact(exc)}",
                exports_list,
                redact(render_chart_issues_html(safe_issues)),
                safe_figures,
                safe_turns,
            )

    def respond(
        message: Any,
        history: Any,
        attachments: Sequence[Attachment] | None,
        files: Any,
        cite_turns: Any = None,
        request: gr.Request | None = None,
        session_id: str = "",
    ) -> Iterator[tuple[Any, ...]]:
        # 每个浏览器页的 BYOK 凭证按 session_state 绑定；模块级 client / 网关缓存
        # 全部按 ambient 凭证取值，绝不跨会话复用（ADR-0021 / 评审 iss-mxwwn70e）。
        from astock.config import use_session

        session = str(session_id or "") or None
        inner = _respond_core(
            message, history, attachments, files, cite_turns, request
        )
        # Gradio 的生成器回调会在不同 worker 线程里继续 next()；ContextVar 的
        # token 只能在创建它的 Context 里 reset。把 use_session 包在每一次
        # next() 周围，而不是跨 yield 持有，既避免 ValueError，也保证模型工厂
        # 和 worker 的 contextvars.copy_context() 每次都能看到本页凭证。
        while True:
            with use_session(session):
                try:
                    item = next(inner)
                except StopIteration:
                    break
            yield item

    outputs = [
        chatbot,
        message,
        steps_html,
        figures_html,
        citations_html,
        status,
        export_files,
        chart_issues_html,
        figures_state,
        cite_turns_state,
    ]

    def replay_last(
        figures: Sequence[Figure] | None,
        exports: Sequence[str] | None,
        request: gr.Request | None = None,
    ) -> tuple[Any, list[str], str, list[Figure]]:
        """按审计库记录重放本轮最后一张图；失败时把原因与缺失输入写进状态栏。"""
        from astock.config import redact

        key = session_key(request)
        active = sessions.get(key)
        current = list(figures or [])
        old_exports = list(exports or [])
        if not current:
            return (
                gr.skip(),
                old_exports,
                "没有可重放的图表：本轮还没有生成图，或表格查询没有返回可绘制数据。",
                current,
            )
        try:
            result = replay_figure(
                current[-1],
                db_path=active.db_path,
                out_dir=session_export_dir(key),
                root=artifact_root,
            )
        except Exception as exc:  # noqa: BLE001 - 重放失败不能把 Gradio 事件变成 traceback
            return (
                gr.skip(),
                old_exports,
                f"⚠️ 重放失败：{type(exc).__name__}: {redact(exc)}",
                current,
            )
        if result.figure is None:
            return gr.skip(), old_exports, f"⚠️ 重放失败：{redact(result.error)}", current
        replayed = [*current[:-1], result.figure]
        merged = list(result.paths) + [p for p in old_exports if p not in result.paths]
        return (
            render_figures_html(replayed),
            merged,
            redact(result.status),
            replayed,
        )

    respond_inputs: list[Any] = [
        message,
        chatbot,
        attachments_state,
        uploader,
        cite_turns_state,
    ]
    if credential_state is not None:
        respond_inputs.append(credential_state)
    send.click(
        respond,
        respond_inputs,
        outputs,
    )
    message.submit(
        respond,
        respond_inputs,
        outputs,
    )
    def stop_run(request: gr.Request | None = None) -> str:
        return sessions.get(session_key(request)).interrupt()

    def clear_session(request: gr.Request | None = None) -> None:
        sessions.get(session_key(request)).new_session()

    stop.click(
        stop_run,
        None,
        [status],
        # 不走 cancels：取消生成器会丢掉「已产出内容保留」的半截回答，
        # 也会让 runtime 的协作式中断来不及回填 partial answer。
        queue=False,
    )
    uploader.change(handle_uploads, [uploader], [attachments_state, upload_status])
    replay.click(
        replay_last,
        [figures_state, export_files],
        [figures_html, export_files, status, figures_state],
        queue=False,
    )
    clear.click(
        lambda: (
            [],
            "",
            render_steps_html([]),
            render_figures_html([]),
            render_citations_html([]),
            "已清空对话与上下文。",
            [],
            _EMPTY_ISSUES,
            [],
            [],
        ),
        None,
        outputs,
        queue=False,
    ).then(clear_session, None, None, queue=False)

    return {
        "controller": controller,
        "sessions": sessions,
        "session_key": session_key,
        "chatbot": chatbot,
        "message": message,
        "send": send,
        "stop": stop,
        "status": status,
        "clear": clear,
        "model_status": model_status,
        "uploader": uploader,
        "upload_status": upload_status,
        "attachments_state": attachments_state,
        "figures_state": figures_state,
        "cite_turns_state": cite_turns_state,
        "steps_html": steps_html,
        "figures_html": figures_html,
        "chart_issues_html": chart_issues_html,
        "citations_html": citations_html,
        "export_files": export_files,
        "replay": replay,
        "respond": respond,
        "replay_last": replay_last,
        "handle_uploads": handle_uploads,
    }
