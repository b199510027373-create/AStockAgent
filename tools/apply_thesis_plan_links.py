"""把 manifest 的 ``thesis_link_patch`` 合并进**论文侧**计划项（不是本仓库的计划项）。

事实源是 ``docs/thesis_product_fact_source_v1.json`` 的 ``thesis_link_patch``：键是论文
仓库（``<private>``）``.devloop/plan/items`` 下的计划项 id，值是待合并的 ``links``。
被处理的 plan id 由输出第一行显式打印（``计划项: ...``），JSON 模式下每个对象都带
``plan_id``。

用法（论文仓库根目录含 ``.devloop/plan/items``）::

    python tools/apply_thesis_plan_links.py --root <private> --dry-run
    python tools/apply_thesis_plan_links.py --root <private>

只增不改：已有 key 值不同会报冲突并退出 1；计划项文件不存在同样退出 1（提示该计划
已归档或改名，需要先对齐 manifest）；写入前把原文件备份为 ``*.json.bak``。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from astock.thesis_sync import main_plan_links  # noqa: E402 - 需要先补 sys.path

if __name__ == "__main__":
    raise SystemExit(main_plan_links())
