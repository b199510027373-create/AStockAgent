"""公开发布门禁工具（扫描 / 路径脱敏 / 历史清理）的行为测试。

对应 plan-20261201-002：仓库无 key/API/token/个人绝对路径、历史清理脚本可复现、
LICENSE 与 README 许可证章节齐全，CI 每次 push 都会跑发布扫描。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import check_public_release as scanner
from tools import clean_git_history as history
from tools import sanitize_local_paths as sanitizer

ROOT = Path(__file__).resolve().parents[1]

# 规则样例按片段拼装：用例要覆盖真实密钥/个人路径的形态，但仓库自身的发布扫描
# 会把明文密钥与个人绝对路径记成 error。拼装后本文件不命中任何规则，CI 门禁才
# 不会因为测试数据而变红（见 manifest 里「Public release scan」步骤）。
FAKE_SK_LINE = "key = " + "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
FAKE_PEM_LINE = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
FAKE_TUSHARE_LINE = "TUSHARE_TOKEN=" + "0123456789abcdef" * 3
FAKE_ASSIGN_LINE = 'api_key = "' + "abcdEFGH" + "12345678" + '"'
FAKE_WIN_REPO_LINE = "cd " + "C:" + "\\Users\\alice\\Documents\\AStockAgent" + " && ls"
FAKE_POSIX_HOME_LINE = "cat " + "/home/" + "alice/project/app.py"


class ScanRulesTests(unittest.TestCase):
    """规则本身：能识别真实密钥/个人路径，且不误伤占位符。"""

    def test_detects_each_rule(self):
        cases = [
            (FAKE_SK_LINE, "secret.deepseek-key"),
            ("token ghp_" + "A" * 30, "secret.github-token"),
            (FAKE_PEM_LINE, "secret.private-key"),
            (FAKE_TUSHARE_LINE, "secret.tushare-token"),
            (FAKE_ASSIGN_LINE, "secret.assignment"),
            (FAKE_WIN_REPO_LINE, "path.windows-profile"),
            (FAKE_POSIX_HOME_LINE, "path.posix-home"),
        ]
        for line, rule_id in cases:
            with self.subTest(rule=rule_id):
                ids = {finding.rule_id for finding in scanner.scan_text("demo.py", line)}
                self.assertIn(rule_id, ids)

    def test_placeholders_are_ignored(self):
        lines = [
            'api_key = "your_api_key_here"',
            "TUSHARE_TOKEN=<token>",
            'password = "changeme"',
            "sk-your_key_here_1234567890",
            "C:\\Users\\<user>\\Documents\\AStockAgent\\app.py",
            "C:\\Users\\Public\\Documents\\AStockAgent",
            "/home/you/project/app.py",
            "cd /Users/runner/work/repo",
        ]
        for line in lines:
            with self.subTest(line=line):
                self.assertEqual(scanner.scan_text("demo.py", line), [])

    def test_journal_paths_downgrade_but_secrets_do_not(self):
        path_line = "cd " + "C:" + "\\Users\\alice\\Documents\\AStockAgent"
        secret_line = FAKE_SK_LINE
        journal_path = scanner.scan_text(".devloop/handoffs/ho-20261101-001.md", path_line)
        journal_secret = scanner.scan_text(".devloop/handoffs/ho-20261101-001.json", secret_line)
        repo_path = scanner.scan_text("docs/ops.md", path_line)
        self.assertEqual([f.severity for f in journal_path], ["warning"])
        self.assertEqual([f.severity for f in journal_secret], ["error"])
        self.assertEqual([f.severity for f in repo_path], ["error"])

    def test_secret_snippet_is_redacted(self):
        findings = scanner.scan_text("demo.py", FAKE_SK_LINE)
        self.assertTrue(findings)
        snippet = findings[0].snippet
        self.assertIn("sk-a***", snippet)
        self.assertNotIn("a1B2c3D4e5F6g7H8i9J0k1L2", snippet)

    def test_line_numbers_are_one_based(self):
        findings = scanner.scan_text("demo.py", "ok\nok\ncd " + "C:" + "\\Users\\alice\\x\n")
        self.assertEqual([finding.line for finding in findings], [3])

    def test_rule_ids_are_unique(self):
        ids = [rule.id for rule in scanner.RULES]
        self.assertEqual(len(ids), len(set(ids)))


class ScanRepositoryTests(unittest.TestCase):
    """在临时 git 仓库上跑端到端扫描。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._git("init", "-q")
        self._git("config", "user.email", "dev@example.com")
        self._git("config", "user.name", "dev")
        self._git("config", "core.autocrlf", "false")

    def tearDown(self):
        self.tmp.cleanup()

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            check=True,
            capture_output=True,
            text=True,
        )

    def _write(self, rel_path: str, text: str) -> Path:
        path = self.root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_scan_repository_reports_errors_and_filters(self):
        self._write("app.py", "TOKEN = '" + FAKE_TUSHARE_LINE + "'\n")
        self._write("docs/ok.md", "hello\n")
        self._write("docs/bad.md", "cd " + "C:" + "\\Users\\alice\\Documents\\AStockAgent" + "\n")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "init")

        result = scanner.scan_repository(self.root)
        self.assertFalse(result.ok)
        self.assertEqual({f.path for f in result.errors}, {"app.py", "docs/bad.md"})

        only_docs = scanner.scan_repository(self.root, includes=("docs/*",))
        self.assertEqual({f.path for f in only_docs.errors}, {"docs/bad.md"})

        excluded = scanner.scan_repository(self.root, excludes=("docs/*",))
        self.assertEqual({f.path for f in excluded.errors}, {"app.py"})

    def test_report_is_json_serializable(self):
        self._write("app.py", FAKE_SK_LINE + "\n")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "init")
        report = scanner.result_to_dict(scanner.scan_repository(self.root))
        payload = json.loads(json.dumps(report, ensure_ascii=False))
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["errors"], 1)
        self.assertEqual(payload["findings"][0]["rule"], "secret.deepseek-key")


class SanitizeTests(unittest.TestCase):
    def test_replacements(self):
        raw = (
            "根目录 " + "C:" + "\\Users\\alice\\Documents\\AStockAgent" + "，"
            "家目录 C:/Users/" + "alice，"
            "私有目录 D:" + "\\毕业论文\\data"
        )
        text, count = sanitizer.sanitize_text(raw)
        self.assertEqual(count, 3)
        self.assertIn("<repo>", text)
        self.assertIn("<home>", text)
        self.assertIn("<private>", text)
        self.assertNotIn("alice", text)

    def test_json_escaped_paths_become_valid_json(self):
        raw = '{"path": "' + "C:" + r"\\Users\\alice\\Documents\\AStockAgent" + '"}'
        text, _ = sanitizer.sanitize_text(raw)
        self.assertEqual(json.loads(text)["path"], "<repo>")

    def test_idempotent(self):
        text, count = sanitizer.sanitize_text("<repo>/app.py 与 <home> 与 <private>")
        self.assertEqual(count, 0)
        self.assertEqual(text, "<repo>/app.py 与 <home> 与 <private>")

    def test_devloop_project_json_is_protected(self):
        self.assertTrue(sanitizer._is_skipped(".devloop/project.json"))
        self.assertFalse(sanitizer._is_skipped(".devloop/plan/items/x.json"))

    def test_validate_reports_broken_json(self):
        change = sanitizer.FileChange(path="x.json", replacements=1, before="{}", after="{bad")
        self.assertEqual(len(sanitizer.validate([change])), 1)

    def test_placeholder_usernames_are_left_alone(self):
        # 文档与夹具里的占位符不是泄漏，改写它们只会让 --check 反复报红。
        for raw in (
            "C:" + "\\Users\\<user>\\Documents\\AStockAgent\\app.py",
            "C:" + "\\Users\\<name>\\Notes.md",
            "C:" + "\\Users\\Public\\Documents\\AStockAgent",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(sanitizer.sanitize_text(raw), (raw, 0))

    def test_apply_and_recheck_on_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            target = root / "docs" / "ops.md"
            target.write_text("cd " + "C:" + "\\Users\\alice\\Documents\\AStockAgent" + "\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
            subprocess.run(
                ["git", "-c", "user.email=d@e.com", "-c", "user.name=d", "add", "-A"],
                cwd=str(root),
                check=True,
            )
            self.assertEqual(sanitizer.main(["--root", str(root), "--check"]), 1)
            self.assertEqual(sanitizer.main(["--root", str(root), "--apply"]), 0)
            self.assertIn("<repo>", target.read_text(encoding="utf-8"))
            self.assertEqual(sanitizer.main(["--root", str(root), "--check"]), 0)


class HistoryCleanerTests(unittest.TestCase):
    def test_is_sensitive(self):
        self.assertTrue(history.is_sensitive(".screenshot-profile/Default/Login Data"))
        self.assertTrue(history.is_sensitive(".screenshot-profile2/History"))
        self.assertTrue(history.is_sensitive(".thesis_compose_out/report.pdf"))
        self.assertTrue(history.is_sensitive("cache/run.log"))
        self.assertTrue(history.is_sensitive(".tmp_audit.py"))
        self.assertTrue(history.is_sensitive("env.env"))
        self.assertFalse(history.is_sensitive("astock/app.py"))
        self.assertFalse(history.is_sensitive("deliverables/screenshots/01_home.png"))
        self.assertFalse(history.is_sensitive(".env.example"))

    def test_verify_apply_and_recheck(self):
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {
                "GIT_AUTHOR_NAME": "dev",
                "GIT_AUTHOR_EMAIL": "dev@example.com",
                "GIT_COMMITTER_NAME": "dev",
                "GIT_COMMITTER_EMAIL": "dev@example.com",
            }

            def git(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["git", *args],
                    cwd=str(root),
                    check=True,
                    capture_output=True,
                    text=True,
                    env={**os.environ, **env},
                )

            git("init", "-q")
            git("config", "core.autocrlf", "false")
            (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "safe")
            profile = root / ".screenshot-profile" / "Default"
            profile.mkdir(parents=True)
            (profile / "Login Data").write_text("cookies\n", encoding="utf-8")
            (root / "run.log").write_text("trace\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "sensitive")

            report = history.verify_history(root)
            self.assertFalse(report.ok)
            self.assertIn(".screenshot-profile/Default/Login Data", report.sensitive)
            self.assertIn("run.log", report.sensitive)

            self.assertEqual(history.apply_cleanup(root, dry_run=True), 0)
            self.assertFalse(history.verify_history(root).ok)

            bundle = history.create_backup(root)
            self.assertTrue(bundle.exists())
            self.assertEqual(history.apply_cleanup(root, dry_run=False), 0)

            after = history.verify_history(root)
            self.assertTrue(after.ok, after.sensitive)
            self.assertNotIn(".screenshot-profile/Default/Login Data", history.list_history_paths(root))
            self.assertIn("app.py", history.list_history_paths(root))
            self.assertTrue((root / "app.py").exists())

    def test_dirty_worktree_blocks_apply(self):
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
            (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
            subprocess.run(
                ["git", "-c", "user.email=d@e.com", "-c", "user.name=d", "commit", "-q", "-m", "init"],
                cwd=str(root),
                check=True,
            )
            (root / "app.py").write_text("print('changed')\n", encoding="utf-8")
            self.assertEqual(history.main(["--root", str(root), "--apply"]), 1)


class ReleaseArtifactTests(unittest.TestCase):
    """发布材料齐全性：LICENSE、README 章节、CI 门禁、清单文档。"""

    def test_license_exists_and_is_mit(self):
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("MIT License"))
        self.assertIn("Permission is hereby granted", text)

    def test_readme_has_license_and_security_sections(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("## 许可证", readme)
        self.assertIn("[MIT](LICENSE)", readme)
        self.assertIn("## 安全与密钥", readme)
        self.assertIn("tools/check_public_release.py", readme)
        self.assertIn("tools/sanitize_local_paths.py", readme)

    def test_ci_runs_release_scanner(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("tools/check_public_release.py", workflow)

    def test_checklist_document_exists(self):
        doc = ROOT / "docs" / "AStockAgent_public_release_checklist.md"
        self.assertTrue(doc.exists())
        text = doc.read_text(encoding="utf-8")
        for keyword in ("check_public_release", "clean_git_history", "force-push", "不回写"):
            self.assertIn(keyword, text)


if __name__ == "__main__":
    unittest.main()
