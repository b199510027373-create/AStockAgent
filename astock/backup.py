"""数据备份 / 校验 / 回滚（plan-20261214-001 验收 4）。

单用户版本的“回滚”分两层：

- **数据**：本模块把 ``data/`` 等目录打成 zip，附带逐文件 SHA-256 清单；
  ``restore`` 先校验清单再落盘，路径穿越、哈希不符都会拒绝；
- **代码/配置**：走 Git（打 tag、``git revert``），步骤写在
  ``docs/AStockAgent_private_deploy_runbook.md``。

设计取舍：备份必须可离线校验，所以清单内嵌在 zip 的 ``manifest.json``，
同时写一个 ``<zip>.sha256`` 旁车文件，方便用系统工具核对整包。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

__all__ = [
    "BackupResult",
    "RestoreResult",
    "backup",
    "list_backups",
    "prune_backups",
    "restore",
    "sha256_file",
]

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = BASE_DIR / "data"
DEFAULT_BACKUP_DIR = BASE_DIR / "backups"
MANIFEST_NAME = "manifest.json"
_ARCHIVE_PREFIX = "astock-backup-"


class BackupError(RuntimeError):
    """备份包缺失、损坏或校验不通过。"""


def _utc_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def sha256_file(path: Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class BackupResult:
    archive: Path
    checksum_file: Path
    files: int
    bytes: int
    created_at: str = ""
    manifest: dict[str, dict[str, object]] = field(default_factory=dict)


@dataclass(frozen=True)
class RestoreResult:
    ok: bool
    dry_run: bool
    restored: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        verb = "将恢复" if self.dry_run else "已恢复"
        text = f"{verb} {len(self.restored)} 个文件"
        if self.errors:
            text += f"，{len(self.errors)} 个错误"
        return text


def _iter_files(source: Path, skip: Iterable[Path] = ()) -> list[Path]:
    skipped = {item.resolve() for item in skip}
    if source.is_file():
        return [source]
    files: list[Path] = []
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        if any(
            part in {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
            for part in path.parts
        ):
            continue
        resolved = path.resolve()
        if any(resolved == item or item in resolved.parents for item in skipped):
            continue
        files.append(path)
    return files


def backup(
    sources: Sequence[str | Path],
    *,
    out_dir: str | Path,
    root: str | Path | None = None,
    keep: int | None = None,
    stamp: str | None = None,
) -> BackupResult:
    """把 ``sources`` 打包成带清单的 zip；``root`` 决定包内相对路径。

    ``sources`` 里的目录会递归收录（跳过缓存目录）；``out_dir`` 内的文件
    不会被打进包里，避免自我嵌套。
    """
    base = Path(root) if root is not None else Path.cwd()
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    files: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for item in sources:
        path = Path(item)
        if not path.exists():
            raise BackupError(f"备份源不存在：{path}")
        for file_path in _iter_files(path, skip=(destination,)):
            try:
                arcname = file_path.resolve().relative_to(base.resolve()).as_posix()
            except ValueError:
                arcname = file_path.name
            if arcname in seen:
                continue
            seen.add(arcname)
            files.append((file_path, arcname))
    if not files:
        raise BackupError("没有可备份的文件")

    manifest: dict[str, dict[str, object]] = {}
    total = 0
    for file_path, arcname in files:
        size = file_path.stat().st_size
        total += size
        manifest[arcname] = {
            "sha256": sha256_file(file_path),
            "size": size,
        }
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    archive = destination / f"{_ARCHIVE_PREFIX}{stamp or _utc_stamp()}.zip"
    temp = archive.with_name(archive.name + ".tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            MANIFEST_NAME,
            json.dumps(
                {"created_at": created_at, "files": manifest},
                ensure_ascii=False,
                indent=2,
            ),
        )
        for file_path, arcname in files:
            zf.write(file_path, arcname)
    os.replace(temp, archive)
    checksum = archive.with_name(archive.name + ".sha256")
    checksum.write_text(f"{sha256_file(archive)}  {archive.name}\n", encoding="utf-8")
    resolved = BackupResult(
        archive=archive,
        checksum_file=checksum,
        files=len(files),
        bytes=total,
        created_at=created_at,
        manifest=manifest,
    )
    if keep is not None:
        prune_backups(destination, keep)
    return resolved


def _safe_member(name: str) -> PurePosixPath:
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise BackupError(f"备份包含非法路径：{name!r}")
    return path


def _read_manifest(zf: zipfile.ZipFile) -> dict[str, dict[str, object]]:
    try:
        payload = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise BackupError("备份包缺少可解析的 manifest.json") from exc
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, dict) or not files:
        raise BackupError("manifest.json 没有文件清单")
    return files


def restore(
    archive: str | Path,
    *,
    target: str | Path | None = None,
    dry_run: bool = True,
    overwrite: bool = True,
) -> RestoreResult:
    """校验并恢复备份包；默认干跑，只有 ``dry_run=False`` 才写盘。"""
    source = Path(archive)
    if not source.is_file():
        raise BackupError(f"备份包不存在：{source}")
    dest = Path(target) if target is not None else BASE_DIR
    errors: list[str] = []
    restored: list[str] = []
    try:
        zf = zipfile.ZipFile(source)
    except zipfile.BadZipFile as exc:
        raise BackupError(f"不是合法的 zip：{source.name}") from exc
    with zf:
        try:
            manifest = _read_manifest(zf)
        except BackupError as exc:
            return RestoreResult(ok=False, dry_run=dry_run, errors=[str(exc)])
        names = {info.filename for info in zf.infolist() if not info.is_dir()}
        for name, meta in manifest.items():
            try:
                _safe_member(name)
            except BackupError as exc:
                errors.append(str(exc))
                continue
            if name not in names:
                errors.append(f"缺少文件：{name}")
                continue
            data = zf.read(name)
            expected = str(meta.get("sha256", "")) if isinstance(meta, dict) else ""
            actual = hashlib.sha256(data).hexdigest()
            if expected and actual != expected:
                errors.append(f"哈希不符：{name}")
                continue
            restored.append(name)
            if dry_run:
                continue
            destination = dest / PurePosixPath(name)
            if destination.exists() and not overwrite:
                errors.append(f"已存在且不允许覆盖：{name}")
                continue
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    dir=destination.parent, delete=False, suffix=".restore"
                ) as handle:
                    handle.write(data)
                try:
                    os.replace(handle.name, destination)
                finally:
                    if os.path.exists(handle.name):
                        os.unlink(handle.name)
            except OSError as exc:
                errors.append(f"写入失败：{name}: {exc}")
    return RestoreResult(
        ok=not errors, dry_run=dry_run, restored=restored, errors=errors
    )


def list_backups(out_dir: str | Path | None = None) -> list[Path]:
    folder = Path(out_dir) if out_dir is not None else DEFAULT_BACKUP_DIR
    if not folder.is_dir():
        return []
    return sorted(
        (path for path in folder.glob(f"{_ARCHIVE_PREFIX}*.zip") if path.is_file()),
        key=lambda item: item.name,
        reverse=True,
    )


def prune_backups(out_dir: str | Path, keep: int) -> list[Path]:
    """只保留最新 ``keep`` 个备份，返回被删除的包（含旁车校验文件）。"""
    if keep < 1:
        raise ValueError("keep 必须大于等于 1")
    removed: list[Path] = []
    for archive in list_backups(out_dir)[keep:]:
        for path in (archive, archive.with_name(archive.name + ".sha256")):
            try:
                path.unlink()
                removed.append(path)
            except FileNotFoundError:
                continue
    return removed


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}GB"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m astock.backup",
        description="AStockAgent 数据备份 / 校验 / 回滚（单用户私密版）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("backup", help="创建带清单的备份包")
    create.add_argument(
        "sources", nargs="*", default=None, help="要备份的路径，默认 data"
    )
    create.add_argument("--out", default=str(DEFAULT_BACKUP_DIR), help="备份目录")
    create.add_argument("--root", default=None, help="包内相对路径的根（默认仓库根）")
    create.add_argument("--keep", type=int, default=None, help="只保留最新 N 个备份")

    restore_cmd = sub.add_parser("restore", help="校验并恢复备份包（默认干跑）")
    restore_cmd.add_argument("archive")
    restore_cmd.add_argument("--target", default=None, help="恢复目标目录（默认仓库根）")
    restore_cmd.add_argument(
        "--apply", action="store_true", help="真的写盘（缺省只做校验和预演）"
    )
    restore_cmd.add_argument(
        "--no-overwrite", action="store_true", help="目标文件已存在时跳过"
    )

    listing = sub.add_parser("list", help="列出备份包")
    listing.add_argument("--out", default=str(DEFAULT_BACKUP_DIR))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "backup":
        sources = args.sources or [str(DEFAULT_DATA_DIR)]
        try:
            created = backup(
                sources,
                out_dir=args.out,
                root=args.root or BASE_DIR,
                keep=args.keep,
            )
        except BackupError as exc:
            print(f"备份失败：{exc}", file=sys.stderr)
            return 2
        print(
            f"备份完成：{created.archive}（{created.files} 个文件，"
            f"{_human_size(created.bytes)}）"
        )
        print(f"校验文件：{created.checksum_file}")
        return 0
    if args.command == "restore":
        try:
            outcome = restore(
                args.archive,
                target=args.target,
                dry_run=not args.apply,
                overwrite=not args.no_overwrite,
            )
        except BackupError as exc:
            print(f"恢复失败：{exc}", file=sys.stderr)
            return 2
        print(outcome.summary)
        for error in outcome.errors:
            print(f"  - {error}", file=sys.stderr)
        if outcome.dry_run:
            print("这是预演；确认无误后加 --apply 真正写盘。")
        return 0 if outcome.ok else 1
    backups = list_backups(args.out)
    if not backups:
        print(f"没有备份：{args.out}")
        return 0
    for path in backups:
        size = path.stat().st_size
        print(f"{path.name}  {_human_size(size)}  {path}")
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    raise SystemExit(main())
