"""CLI 包装：校验产品×论文事实源（panel_monthly_v2 / 因子方向表 / 论文侧计划 links）。

用法::

    python tools/check_thesis_sync.py --check
    python tools/check_thesis_sync.py --check --json
    python tools/check_thesis_sync.py --data-root "<private>\\论文需要\\data"
    python tools/check_thesis_sync.py --data-root "<private>\\论文需要\\data" --thesis-root "<private>"

``--thesis-root`` 是**校验**而不是预演：计划项缺失、links 冲突、或 links 尚未写全都返回 1。

``--json`` 输出单个 JSON 对象：顶层固定为 ``status`` / ``ok`` / ``errors`` / ``warnings`` / ``facts``；
给了 ``--thesis-root`` 时再附加一个 ``plan_links: {dry_run, error, patches}`` 键（不给就没有这个键）。
stdout 可被 ``json.loads`` / ``jq`` 直接解析。

退出码（条件式）：
- ``0`` = 数据一致；**同时给了** ``--thesis-root`` 时还要求论文侧 links 已齐全。
  只跑 ``--data-root`` 时根本不核对 links，所以单独一个 ``0`` 不代表 links 状态。
- ``1`` = manifest / 数据不一致；或 ``--thesis-root`` 下计划项缺失、links 冲突、links 未写全。
- ``2`` = 论文数据未挂载（仅当没给 ``--data-root`` 且 manifest 指向的面板也不存在，属环境事实，不算失败）。

manifest 缺 ``thesis_link_patch`` 时退出码为 1：文本模式在 stderr 打一行 ``ERROR: ...``；
``--json`` 模式把错误放进 ``plan_links.error``（stdout 仍是单个合法 JSON），两种情况都不抛 traceback。
真正的校验逻辑在 ``astock/thesis_sync.py``，本脚本只负责把仓库根放进 ``sys.path``。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from astock.thesis_sync import main  # noqa: E402 - 必须先补 sys.path 再导入

if __name__ == "__main__":
    raise SystemExit(main())
