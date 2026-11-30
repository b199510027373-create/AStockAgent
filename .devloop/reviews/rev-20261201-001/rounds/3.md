# PR 评审：评审：Agent 体验：引用、表格图、导出与可重放

> 自动生成于 2026-11-30T17:04:37.626Z；可直接转交开发会话。

## 概览

- 线程：`rev-20261201-001`
- 计划项：`plan-20261128-005`
- 分支：`feat/plan-20261128-005-agent-experience` → `main`
- 轮次：第 3 轮（full）
- 结论：通过（approve）
- 开发会话：`session-8b4d500b-7e4e-4670-aab9-9e2ddbcf995e`
- 本轮问题：0（P0 0 / P1 0 / P2 0）
- 线程未闭环：P0 0 / P1 0 / P2 0

## 本轮结论

第 3 轮全量复核通过，approve。复核范围：astock/agent_chat_ui.py（全文 541 行）、tests/test_agent_chat_ui.py（6 条验收测试）、tests/test_agent_chat.py（输出元组 9→10 的联动断言），并核对上游 astock/agent/chat.py 的 render_citations_html/export_figures 契约未变。上轮 3 条 issue 均已 fixed 且 feedback effective：P1 多轮锚点改为 cite-<turn>-N + gr.State 最近 8 轮卡片（agent_chat_ui.py:136-208、374-388），双轮/三轮回归验证旧链接不串台；分支相对 origin/main c385d08 仅 3 个本项文件；PNG 断言改为 final[6] 真实 .png 或 final[5]「未生成 PNG」，并覆盖 kaleido 缺失场景。openP0=0、openP1=0、openP2=0，本轮无新增问题。开发 handoff ho-20261201-015 记录 193 passed、ruff/mypy/compileall 全过；测试执行归开发，评审仅核对断言覆盖与证据链。非阻断提示：引用详情卡只保留最近 8 轮，超过后更早回答的锚点会失效（代码注释已说明），如产品要求长会话全量可点击需另开项。交付条件：仅合并 decf24c 相对 c385d08 的 3 文件 diff，合并后本计划项即完全解决；不得把其他 plan 的 .devloop/代码改动带入。

## 本轮问题

本轮未记录问题。

## 变更文件

- `astock/agent_chat_ui.py`
- `tests/test_agent_chat.py`
- `tests/test_agent_chat_ui.py`

## 交给开发会话

1. 在分支 `feat/plan-20261128-005-agent-experience` 上处理上面的未闭环问题；只改相关文件。
2. 修复后回到评审线程，逐条填写真实反馈（已修复 / 换方案 / 延后 / 不采纳 / 重复）。
3. 只有 P0 全部闭环后才可请求 approve；有 P1/P2 未闭环时在结论中说明取舍。
