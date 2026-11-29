"""数据健康运维入口：新鲜度面板、夜间完整性校验与日线缓存备份。

用法（项目根目录）::

    python -m tools.data_health panel
    python -m tools.data_health check --probe
    python -m tools.data_health check --backup --keep 3
    python -m tools.data_health backup

``panel`` 只读本地状态；``check --probe`` 才会实际调用 Tushare 抽查公告/研报
接口。退出码：0 正常/仅告警，1 校验失败，2 参数或环境错误。告警同时写入
``cache/tushare_alerts.jsonl``，便于调度器采集。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import pandas as pd

from astock import data
from astock.tushare_client import install_file_alert_sink


def _print_panel(*, as_json: bool) -> int:
    panel = data.data_freshness_panel()
    if as_json:
        print(json.dumps(panel.to_dict(orient="records"), ensure_ascii=False, indent=2))
    else:
        with pd.option_context("display.max_colwidth", 80, "display.width", 240):
            print(panel.to_string(index=False))
    return 0


def _print_issues(result: dict[str, Any]) -> None:
    for issue in result.get("issues") or []:
        print(
            f"[{issue.get('severity', 'info')}] {issue.get('section', '-')}: "
            f"{issue.get('message', '')}"
        )


def _check(*, probe: bool, backup: bool, keep: int, as_json: bool) -> int:
    result = data.nightly_integrity_check(
        probe=probe,
        backup=backup,
        backup_keep=keep,
    )
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        print(
            f"状态={result['status']} errors={result['errors']} "
            f"warnings={result['warnings']} expected={result['expected_latest']}"
        )
        _print_issues(result)
    return 1 if result["status"] == "fail" else 0


def _backup(*, keep: int, as_json: bool) -> int:
    result = data.backup_daily_cache(keep=keep)
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        if result.get("created"):
            print(
                f"备份完成：{result['path']} files={result.get('files')} "
                f"bytes={result.get('bytes')} removed={len(result.get('removed') or [])}"
            )
        else:
            print(f"备份未完成：{result.get('reason')}", file=sys.stderr)
    return 0 if result.get("created") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AStockAgent 数据健康检查")
    sub = parser.add_subparsers(dest="command", required=True)

    panel = sub.add_parser("panel", help="打印数据新鲜度面板（只读本地，不联网）")
    panel.add_argument("--json", action="store_true", help="输出 JSON")

    check = sub.add_parser("check", help="夜间完整性校验")
    check.add_argument("--probe", action="store_true", help="实际抽查公告/研报接口")
    check.add_argument("--backup", action="store_true", help="同时备份日线缓存")
    check.add_argument("--keep", type=int, default=3, help="备份保留份数")
    check.add_argument("--json", action="store_true", help="输出 JSON")

    backup = sub.add_parser("backup", help="备份日线缓存（不含 _dataset）")
    backup.add_argument("--keep", type=int, default=3, help="备份保留份数")
    backup.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    install_file_alert_sink()
    if args.command == "panel":
        return _print_panel(as_json=args.json)
    if args.command == "check":
        return _check(
            probe=args.probe,
            backup=args.backup,
            keep=args.keep,
            as_json=args.json,
        )
    return _backup(keep=args.keep, as_json=args.json)


if __name__ == "__main__":
    raise SystemExit(main())
