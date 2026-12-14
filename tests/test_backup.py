"""备份/校验/回滚（astock.backup）的单元测试与一次真实演练。"""

from __future__ import annotations

import json
import zipfile

import pytest

from astock import backup as mod
from astock.backup import BackupError


def _make_dataset(root):
    (root / "data").mkdir(parents=True)
    (root / "data" / "astock.db").write_bytes(b"sqlite-bytes")
    (root / "data" / "agent").mkdir()
    (root / "data" / "agent" / "conversation.jsonl").write_text(
        '{"role": "user"}\n', encoding="utf-8"
    )
    (root / "data" / "__pycache__").mkdir()
    (root / "data" / "__pycache__" / "x.pyc").write_bytes(b"cache")
    return root / "data"


def test_backup_creates_manifest_and_checksum(tmp_path):
    data = _make_dataset(tmp_path)
    out = tmp_path / "backups"
    result = mod.backup([data], out_dir=out, root=tmp_path, stamp="20261214-090000")
    assert result.archive.exists()
    assert result.archive.name == "astock-backup-20261214-090000.zip"
    assert result.files == 2  # __pycache__ 被跳过
    assert result.checksum_file.read_text(encoding="utf-8").split()[0] == mod.sha256_file(
        result.archive
    )
    with zipfile.ZipFile(result.archive) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert set(manifest["files"]) == {
            "data/astock.db",
            "data/agent/conversation.jsonl",
        }
        assert manifest["files"]["data/astock.db"]["sha256"] == mod.sha256_file(
            data / "astock.db"
        )
        assert not any("__pycache__" in name for name in zf.namelist())


def test_backup_missing_source_raises(tmp_path):
    with pytest.raises(BackupError):
        mod.backup([tmp_path / "nope"], out_dir=tmp_path / "out")


def test_backup_empty_dir_raises(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(BackupError):
        mod.backup([empty], out_dir=tmp_path / "out")


def test_restore_dry_run_verifies_without_writing(tmp_path):
    data = _make_dataset(tmp_path)
    result = mod.backup([data], out_dir=tmp_path / "backups", root=tmp_path)
    target = tmp_path / "restore"
    preview = mod.restore(result.archive, target=target)
    assert preview.ok is True
    assert preview.dry_run is True
    assert set(preview.restored) == {"data/astock.db", "data/agent/conversation.jsonl"}
    assert not target.exists()


def test_restore_apply_writes_files(tmp_path):
    data = _make_dataset(tmp_path)
    result = mod.backup([data], out_dir=tmp_path / "backups", root=tmp_path)
    target = tmp_path / "restore"
    applied = mod.restore(result.archive, target=target, dry_run=False)
    assert applied.ok is True
    assert (target / "data/astock.db").read_bytes() == b"sqlite-bytes"
    assert (target / "data/agent/conversation.jsonl").exists()


def test_restore_skips_existing_when_no_overwrite(tmp_path):
    data = _make_dataset(tmp_path)
    result = mod.backup([data], out_dir=tmp_path / "backups", root=tmp_path)
    target = tmp_path / "restore"
    (target / "data").mkdir(parents=True)
    (target / "data/astock.db").write_bytes(b"keep-me")
    applied = mod.restore(
        result.archive, target=target, dry_run=False, overwrite=False
    )
    assert applied.ok is False
    assert any("不允许覆盖" in error for error in applied.errors)
    assert (target / "data/astock.db").read_bytes() == b"keep-me"


def _tamper_member(archive, name, data=b"evil"):
    rebuilt = archive.with_name("tampered.zip")
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(rebuilt, "w") as dst:
        for info in src.infolist():
            payload = data if info.filename == name else src.read(info.filename)
            dst.writestr(info.filename, payload)
    rebuilt.replace(archive)


def test_restore_detects_hash_mismatch(tmp_path):
    data = _make_dataset(tmp_path)
    result = mod.backup([data], out_dir=tmp_path / "backups", root=tmp_path)
    _tamper_member(result.archive, "data/astock.db")
    outcome = mod.restore(result.archive, target=tmp_path / "restore", dry_run=False)
    assert outcome.ok is False
    assert any("哈希不符" in error for error in outcome.errors)
    assert not (tmp_path / "restore" / "data/astock.db").exists()


def test_restore_rejects_path_traversal(tmp_path):
    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps({"files": {"../escape.txt": {"sha256": "x", "size": 1}}}),
        )
        zf.writestr("../escape.txt", "boom")
    outcome = mod.restore(archive, target=tmp_path / "restore", dry_run=False)
    assert outcome.ok is False
    assert any("非法路径" in error for error in outcome.errors)
    assert not (tmp_path / "escape.txt").exists()


def test_restore_missing_archive_raises(tmp_path):
    with pytest.raises(BackupError):
        mod.restore(tmp_path / "nope.zip")


def test_restore_bad_zip_raises(tmp_path):
    bad = tmp_path / "bad.zip"
    bad.write_text("not a zip", encoding="utf-8")
    with pytest.raises(BackupError):
        mod.restore(bad)


def test_list_and_prune_backups(tmp_path):
    data = _make_dataset(tmp_path)
    out = tmp_path / "backups"
    for stamp in ("20260101-000000", "20260102-000000", "20260103-000000"):
        mod.backup([data], out_dir=out, root=tmp_path, stamp=stamp)
    assert [p.name for p in mod.list_backups(out)] == [
        "astock-backup-20260103-000000.zip",
        "astock-backup-20260102-000000.zip",
        "astock-backup-20260101-000000.zip",
    ]
    removed = mod.prune_backups(out, keep=2)
    assert len(removed) == 2  # zip + .sha256
    assert len(mod.list_backups(out)) == 2
    assert not (out / "astock-backup-20260101-000000.zip").exists()
    with pytest.raises(ValueError):
        mod.prune_backups(out, keep=0)


def test_backup_keep_prunes_automatically(tmp_path):
    data = _make_dataset(tmp_path)
    out = tmp_path / "backups"
    for stamp in ("20260101-000000", "20260102-000000"):
        mod.backup([data], out_dir=out, root=tmp_path, stamp=stamp, keep=1)
    assert len(mod.list_backups(out)) == 1


def test_cli_backup_list_restore(tmp_path, capsys):
    data = _make_dataset(tmp_path)
    out = tmp_path / "backups"
    code = mod.main(["backup", str(data), "--out", str(out), "--root", str(tmp_path)])
    assert code == 0
    assert "备份完成" in capsys.readouterr().out
    archive = mod.list_backups(out)[0]

    code = mod.main(["list", "--out", str(out)])
    assert code == 0
    assert archive.name in capsys.readouterr().out

    code = mod.main(["restore", str(archive), "--target", str(tmp_path / "restore")])
    assert code == 0
    assert "预演" in capsys.readouterr().out
    assert not (tmp_path / "restore").exists()


def test_cli_backup_missing_source_returns_2(tmp_path, capsys):
    code = mod.main(
        ["backup", str(tmp_path / "nope"), "--out", str(tmp_path / "backups")]
    )
    assert code == 2
    assert "备份失败" in capsys.readouterr().err


def test_cli_restore_tampered_returns_1(tmp_path, capsys):
    data = _make_dataset(tmp_path)
    result = mod.backup([data], out_dir=tmp_path / "backups", root=tmp_path)
    _tamper_member(result.archive, "data/astock.db")
    code = mod.main(
        ["restore", str(result.archive), "--target", str(tmp_path / "restore")]
    )
    assert code == 1
    assert "哈希不符" in capsys.readouterr().err


def test_end_to_end_backup_then_restore_rehearsal(tmp_path):
    """演练：改坏数据 → 备份 → 破坏 → 恢复 → 校验内容。"""
    data = _make_dataset(tmp_path)
    result = mod.backup([data], out_dir=tmp_path / "backups", root=tmp_path)
    (data / "astock.db").write_bytes(b"corrupted")
    applied = mod.restore(result.archive, target=tmp_path, dry_run=False)
    assert applied.ok is True
    assert (data / "astock.db").read_bytes() == b"sqlite-bytes"
