"""公开发布门禁工具（扫描 / 路径脱敏 / 历史清理）的行为测试。

对应 plan-20261201-002：仓库无 key/API/token/个人绝对路径、历史清理脚本可复现、
LICENSE 与 README 许可证章节齐全，CI 每次 push 都会跑发布扫描。
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tools import audit_stash_credentials as audit
from tools import check_public_release as scanner
from tools import clean_git_history as history
from tools import sanitize_local_paths as sanitizer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deliverables"))
from check_doc_consistency import FACTS_PATH  # noqa: E402
from collect_facts import default_output, latest_facts_path  # noqa: E402

# 规则样例按片段拼装：用例要覆盖真实密钥/个人路径的形态，但仓库自身的发布扫描
# 会把明文密钥与个人绝对路径记成 error。拼装后本文件不命中任何规则，CI 门禁才
# 不会因为测试数据而变红（见 manifest 里「Public release scan」步骤）。
FAKE_SK_LINE = "key = " + "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
FAKE_PEM_LINE = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
FAKE_TUSHARE_LINE = "TUSHARE_TOKEN=" + "0123456789abcdef" * 3
FAKE_ASSIGN_LINE = 'api_key = "' + "abcdEFGH" + "12345678" + '"'
FAKE_UNQUOTED_LINE = "password=" + "supersecret123"
FAKE_WIN_REPO_LINE = "cd " + "C:" + "\\Users\\alice\\Documents\\AStockAgent" + " && ls"
FAKE_POSIX_HOME_LINE = "cat " + "/home/" + "alice/project/app.py"
FAKE_POSIX_BARE_HOME = "cd " + "/Users/" + "alice"


class ScanRulesTests(unittest.TestCase):
    """规则本身：能识别真实密钥/个人路径，且不误伤占位符。"""

    def test_detects_each_rule(self):
        cases = [
            (FAKE_SK_LINE, "secret.deepseek-key"),
            ("token ghp_" + "A" * 30, "secret.github-token"),
            (FAKE_PEM_LINE, "secret.private-key"),
            (FAKE_TUSHARE_LINE, "secret.tushare-token"),
            (FAKE_ASSIGN_LINE, "secret.assignment"),
            (FAKE_UNQUOTED_LINE, "secret.assignment-unquoted"),
            (FAKE_WIN_REPO_LINE, "path.windows-profile"),
            (FAKE_POSIX_HOME_LINE, "path.posix-home"),
            (FAKE_POSIX_BARE_HOME, "path.posix-home"),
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
            "password=changeme",
            "token = get_token()",
            "password = os.environ[\"ASTOCK_PASSWORD\"]",
            "TOKEN = TUSHARE_TOKEN",
            "api_key=DEEPSEEK_API_KEY",
            "http://127.0.0.1:1234/tree?token=codex-local",
            "sk-your_key_here_1234567890",
            "C:\\Users\\<user>\\Documents\\AStockAgent\\app.py",
            "C:\\Users\\Public\\Documents\\AStockAgent",
            "/home/you/project/app.py",
            "cd /Users/runner/work/repo",
        ]
        for line in lines:
            with self.subTest(line=line):
                self.assertEqual(scanner.scan_text("demo.py", line), [])

    def test_quoted_env_like_value_is_an_error(self):
        # 评审 P2：带引号的取值是字面量，不能套用「全大写=环境变量名」的豁免。
        findings = scanner.scan_text("docs/ops.md", 'api_key = "' + "ABCDEFGH" + "12345678" + '"')
        self.assertEqual([f.rule_id for f in findings], ["secret.assignment"])
        # 真正读取环境变量（os.environ["X"] / getenv("X")）不是明文密钥。
        self.assertEqual(scanner.scan_text("demo.py", 'password = os.environ["ASTOCK_PASSWORD"]'), [])

    def test_all_caps_literal_without_env_suffix_is_an_error(self):
        # 评审 P2：不能只看「全大写」就当成环境变量名。`api_key=<全大写串>` 全大写
        # 但不是 *_API_KEY/*_TOKEN 这类名字，必须照报。
        findings = scanner.scan_text("docs/ops.md", "api_key=" + "ABCDEFGH" + "12345678")
        self.assertEqual([f.rule_id for f in findings], ["secret.assignment-unquoted"])
        # 真正的环境变量名（后缀白名单）仍豁免。
        self.assertEqual(scanner.scan_text("docs/ops.md", "API_KEY=DEEPSEEK_API_KEY"), [])

    def test_devloop_paths_are_errors_too(self):
        # 评审 P2：已跟踪的 .devloop 文件会被 clone/打包带走，不能因「只是日志」降级。
        path_line = "cd " + "C:" + "\\Users\\alice\\Documents\\AStockAgent"
        secret_line = FAKE_SK_LINE
        journal_path = scanner.scan_text(".devloop/handoffs/ho-20261101-001.md", path_line)
        journal_secret = scanner.scan_text(".devloop/handoffs/ho-20261101-001.json", secret_line)
        posix = scanner.scan_text(".devloop/calendar.md", "cd " + "/home/" + "alice")
        repo_path = scanner.scan_text("docs/ops.md", path_line)
        self.assertEqual([f.severity for f in journal_path], ["error"])
        self.assertEqual([f.severity for f in journal_secret], ["error"])
        self.assertEqual([f.severity for f in posix], ["error"])
        self.assertEqual([f.severity for f in repo_path], ["error"])

    def test_sanitize_check_fails_on_journal_path(self):
        # sanitize --check 曾只看 error，.devloop 里的 POSIX 家目录可以带病通过；
        # 现在路径命中一律 error，门禁必须退出 1。
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".devloop").mkdir()
            target = root / ".devloop" / "calendar.md"
            target.write_text("cd " + "/home/" + "alice/project\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
            subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(sanitizer.main(["--root", str(root), "--check"]), 1)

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

    def test_pdf_files_are_listed_for_manual_review(self):
        self._write("README.md", "hello\n")
        pdf = self.root / "docs" / "report.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n\x00\xff binary\n")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "init")

        result = scanner.scan_repository(self.root)
        self.assertTrue(result.ok)
        self.assertTrue(any("PDF 未做文本提取" in note for note in result.notes), result.notes)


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

    def test_devloop_project_json_is_sanitized(self):
        # project.json 现在由 .gitignore 排除、本机重建；若历史上已被跟踪，脱敏脚本
        # 必须照常改写它，而不是以「保护」名义放行（评审 P1：原实现直接跳过）。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".devloop").mkdir()
            project = root / ".devloop" / "project.json"
            project.write_text(
                json.dumps({"root": "C:" + "\\Users\\alice\\Documents\\AStockAgent"}, ensure_ascii=False),
                encoding="utf-8",
            )
            subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
            subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)

            changes = sanitizer.collect_changes(root)
            self.assertEqual([change.path for change in changes], [".devloop/project.json"])
            self.assertEqual(sanitizer.apply_changes(root, changes), [])
            self.assertIn("<repo>", project.read_text(encoding="utf-8"))
            self.assertNotIn("alice", project.read_text(encoding="utf-8"))

    def test_validate_reports_broken_json(self):
        change = sanitizer.FileChange(path="x.json", replacements=1, before="{}", after="{bad")
        self.assertEqual(len(sanitizer.validate([change])), 1)

    def test_broken_json_is_not_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            bad = root / "docs" / "bad.json"
            original = '{"path": C:' + "\\Users\\alice\\Documents\\AStockAgent}\n"
            bad.write_text(original, encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
            subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)

            self.assertEqual(sanitizer.main(["--root", str(root), "--apply"]), 1)
            self.assertEqual(bad.read_text(encoding="utf-8"), original)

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

    def test_apply_fails_when_paths_remain(self):
        # 规则覆盖不到的个人路径（这里是 POSIX 家目录）改写后仍残留，--apply 必须以
        # 退出码 1 结束，而不是只打 warning（评审 P1：原实现残留仍返回 0）。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            rewritten = root / "docs" / "windows.md"
            rewritten.write_text("cd " + "C:" + "\\Users\\alice\\Documents\\AStockAgent" + "\n", encoding="utf-8")
            leftover = root / "docs" / "posix.md"
            leftover.write_text("cd " + "/home/" + "alice/project\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
            subprocess.run(["git", "add", "-A"], cwd=str(root), check=True)

            self.assertEqual(sanitizer.main(["--root", str(root), "--apply"]), 1)
            self.assertIn("<repo>", rewritten.read_text(encoding="utf-8"))
            self.assertEqual(sanitizer.main(["--root", str(root), "--check"]), 1)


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
            # 嵌套在子目录里的日志：过滤命令若把 *.log 交给 shell 展开，只会命中根目录，
            # 这里必须一起清掉（评审 P2：pathspec 被 sh 展开后漏掉嵌套文件）。
            (root / "cache").mkdir()
            (root / "cache" / "run.log").write_text("nested\n", encoding="utf-8")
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
            git("bundle", "verify", str(bundle))
            self.assertEqual(history.apply_cleanup(root, dry_run=False), 0)

            after = history.verify_history(root)
            self.assertTrue(after.ok, after.sensitive)
            self.assertNotIn(".screenshot-profile/Default/Login Data", history.list_history_paths(root))
            self.assertNotIn("cache/run.log", history.list_history_paths(root))
            self.assertIn("app.py", history.list_history_paths(root))
            self.assertTrue((root / "app.py").exists())

    def test_rewrite_only_local_branches_and_force_push_works(self):
        # filter-branch 若用 --all 会改写 refs/remotes/origin/*，随后的
        # --force-with-lease 会因 lease 基准过期被远端拒绝。这里用真实 bare 远端复现：
        # 重写后本地 refs/remotes 应保持旧值，push --force-with-lease 成功。
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            origin = tmp_path / "origin.git"
            root = tmp_path / "repo"
            subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
            subprocess.run(["git", "init", "-q", "--initial-branch=main", str(root)], check=True)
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

            git("config", "core.autocrlf", "false")
            (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "safe")
            git("remote", "add", "origin", str(origin))
            git("push", "-q", "-u", "origin", "main")

            (root / "run.log").write_text("trace\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "sensitive")
            git("push", "-q", "origin", "main")
            old_remote = git("rev-parse", "refs/remotes/origin/main").stdout.strip()

            # 第二个远端分支同样带敏感文件：远端核对必须覆盖它，不能只看 main。
            git("checkout", "-q", "-b", "feature-leak")
            profile = root / ".screenshot-profile" / "Default"
            profile.mkdir(parents=True)
            (profile / "Login Data").write_text("cookies\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "leak")
            git("push", "-q", "-u", "origin", "feature-leak")
            git("checkout", "-q", "main")
            self.assertIn(
                ".screenshot-profile/Default/Login Data",
                history.verify_history(root).remote_sensitive,
            )

            self.assertEqual(history.apply_cleanup(root, dry_run=False), 0)
            self.assertEqual(git("rev-parse", "refs/remotes/origin/main").stdout.strip(), old_remote)
            git("push", "-q", "--force-with-lease", "origin", "--all")

            remote_after = history.verify_history(root)
            self.assertTrue(remote_after.remote_checked, remote_after.remote_error)
            self.assertEqual(remote_after.remote_sensitive, ())
            self.assertTrue(remote_after.ok, remote_after)

            clone = tmp_path / "clone"
            subprocess.run(["git", "clone", "-q", "--branch", "main", str(origin), str(clone)], check=True)
            self.assertTrue(history.verify_history(clone).ok)

    def test_backup_and_project_file_are_gitignored(self):
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        for path in (".git-history-backup/repo.bundle", ".devloop/project.json"):
            with self.subTest(path=path):
                completed = subprocess.run(
                    ["git", "check-ignore", "-q", path],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(completed.returncode, 0, f"{path} 未被 .gitignore 忽略")

    def test_stash_sensitive_blocks_completion(self):
        # 评审 P1：stash 里 314 条 Edge 登录态/VPN token 是已泄露凭据；脚本不能先打印
        # 全局 OK。stash 非空时 verify 必须退 1 并给出阻断性措辞，apply 默认拒绝。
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

            def git(*args: str) -> None:
                subprocess.run(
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
            git("commit", "-q", "-m", "init")
            (root / "run.log").write_text("trace\n", encoding="utf-8")
            git("add", "-A")
            git("stash", "push", "-q", "-m", "wip")

            report = history.verify_history(root, check_remote=False)
            self.assertFalse(report.ok)
            self.assertEqual(report.stash_sensitive, ("run.log",))

            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(history.main(["--root", str(root), "--verify"]), 1)
            self.assertIn("不能视为完成", out.getvalue())

            # apply 默认拒绝；显式 --allow-stash 才继续（本地历史本身没有敏感路径）。
            self.assertEqual(history.apply_cleanup(root, dry_run=False), 1)
            self.assertEqual(history.apply_cleanup(root, dry_run=False, allow_stash=True), 0)

    def test_remote_scan_covers_pull_refs(self):
        # 评审 P1：PR ref 不在 --mirror 的默认分支里；只核对 heads/tags 会漏掉
        # 只在 refs/pull/*/head 上存在的敏感提交。
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            origin = tmp_path / "origin.git"
            root = tmp_path / "repo"
            subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
            subprocess.run(["git", "init", "-q", "--initial-branch=main", str(root)], check=True)

            def git(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["git", *args],
                    cwd=str(root),
                    check=True,
                    capture_output=True,
                    text=True,
                )

            git("config", "user.email", "dev@example.com")
            git("config", "user.name", "dev")
            git("config", "core.autocrlf", "false")
            (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "safe")
            git("remote", "add", "origin", str(origin))
            git("push", "-q", "-u", "origin", "main")

            # 只推到 refs/pull/7/head 的提交：main 与任何分支都不可达。
            git("checkout", "-q", "-b", "pr-head")
            profile = root / ".screenshot-profile"
            profile.mkdir()
            (profile / "Cookies").write_text("cookie\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "pr leak")
            git("push", "-q", "origin", "HEAD:refs/pull/7/head")
            git("checkout", "-q", "main")
            git("branch", "-q", "-D", "pr-head")

            self.assertNotIn(".screenshot-profile/Cookies", history.list_history_paths(root))
            report = history.verify_history(root)
            self.assertTrue(report.remote_checked, report.remote_error)
            self.assertIn(".screenshot-profile/Cookies", report.remote_sensitive)
            self.assertFalse(report.ok)

    def test_remote_fetch_failure_is_not_reported_as_clean(self):
        # 评审 P1：确认服务端有 PR ref 却 fetch 失败时，不能静默当成「已核对 0 条」。
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            origin = tmp_path / "origin.git"
            root = tmp_path / "repo"
            subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
            subprocess.run(["git", "init", "-q", "--initial-branch=main", str(root)], check=True)
            subprocess.run(
                ["git", "-c", "user.email=dev@example.com", "-c", "user.name=dev", "commit", "-q",
                 "--allow-empty", "-m", "init"],
                cwd=str(root),
                check=True,
            )
            subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=str(root), check=True)

            with mock.patch.object(history, "_fetch_pull_refs", return_value="模拟 fetch 失败"):
                report = history.verify_history(root)
                self.assertFalse(report.remote_checked)
                self.assertIn("模拟 fetch 失败", report.remote_error)
                self.assertFalse(report.ok)

                err = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(err):
                    self.assertEqual(history.main(["--root", str(root), "--verify"]), 1)
                self.assertIn("未能核对", err.getvalue())

    def test_allow_stash_with_local_sensitive_is_a_clean_accept(self):
        # 评审 P2：--allow-stash 的语义是「接受保留 stash，只要求本地 branches/tags
        # 干净」。本地有敏感历史 + stash 时它应返回 0 且不再打印 BLOCK；verify 仍退 1。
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

            def git(*args: str) -> None:
                subprocess.run(
                    ["git", *args],
                    cwd=str(root),
                    check=True,
                    capture_output=True,
                    text=True,
                    env={**os.environ, **env},
                )

            git("init", "-q", "--initial-branch=main")
            git("config", "core.autocrlf", "false")
            (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "init")
            git("checkout", "-q", "-b", "leak")
            profile = root / ".screenshot-profile" / "Default"
            profile.mkdir(parents=True)
            (profile / "Login Data").write_text("cookies\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "leak")
            git("checkout", "-q", "main")
            (root / "run.log").write_text("trace\n", encoding="utf-8")
            git("add", "-A")
            git("stash", "push", "-q", "-m", "wip")

            report = history.verify_history(root, check_remote=False)
            self.assertTrue(report.sensitive)
            self.assertTrue(report.stash_sensitive)

            # 未显式接受时绝不重写。
            self.assertEqual(history.apply_cleanup(root, dry_run=False), 1)

            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(
                    history.apply_cleanup(root, dry_run=False, allow_stash=True), 0
                )
            text = out.getvalue()
            self.assertNotIn("BLOCK", text)
            self.assertIn("NOTE: stash 保留", text)
            self.assertIn("OK: 本地 branches/tags 历史已清理", text)

            after = history.verify_history(root, check_remote=False)
            self.assertEqual(after.sensitive, ())
            self.assertFalse(after.ok)  # stash 仍在，verify 必须继续退 1

    def test_verify_detects_sensitive_remote_branch(self):
        # 评审 P1：只核对本地 main 不能证明 GitHub 上约 40 个分支/PR ref 干净。
        # bare origin 除 main 外再放一个含 .screenshot-profile/Login Data 的分支，
        # 脚本必须从远端镜像里报出它，并以退出码 1 结束。
        if shutil.which("git") is None:  # pragma: no cover
            self.skipTest("git 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            origin = tmp_path / "origin.git"
            root = tmp_path / "repo"
            subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
            subprocess.run(["git", "init", "-q", "--initial-branch=main", str(root)], check=True)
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

            git("config", "core.autocrlf", "false")
            (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "safe")
            git("remote", "add", "origin", str(origin))
            git("push", "-q", "-u", "origin", "main")

            git("checkout", "-q", "-b", "feature-leak")
            profile = root / ".screenshot-profile" / "Default"
            profile.mkdir(parents=True)
            (profile / "Login Data").write_text("cookies\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "leak")
            git("push", "-q", "-u", "origin", "feature-leak")
            git("checkout", "-q", "main")

            report = history.verify_history(root)
            self.assertTrue(report.remote_checked, report.remote_error)
            self.assertIn(".screenshot-profile/Default/Login Data", report.remote_sensitive)
            self.assertFalse(report.ok)

            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(history.main(["--root", str(root), "--verify"]), 1)
            self.assertIn("远端 origin", out.getvalue())
            self.assertIn(".screenshot-profile", out.getvalue())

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

    def test_checklist_reflects_current_facts(self):
        text = (ROOT / "docs" / "AStockAgent_public_release_checklist.md").read_text(encoding="utf-8")
        self.assertIn("314 条", text)
        self.assertIn("26 张", text)
        self.assertIn("#78", text)
        self.assertIn("0 条", text)
        self.assertIn("stash", text)
        # 旧版曾在这里写「没有 token」，与 314 条含浏览器 Cookie/登录数据的扫描结果矛盾。
        self.assertNotIn("没有 token", text)
        # 2026-12-09 审计：stash 中的 Edge 凭据文件均为空，§0 不得再写“待 owner 轮换”。
        self.assertIn("审计为空", text)
        self.assertIn("0 条登录", text)
        self.assertIn("tools/audit_stash_credentials.py", text)
        self.assertIn("credential_audit_20261209", text)
        self.assertNotIn("浏览器凭据轮换 | **待 owner 执行**", text)

    def test_readme_links_every_screenshot(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        linked = set(re.findall(r"deliverables/screenshots/([A-Za-z0-9_.\-]+\.png)", readme))
        files = {
            path.name
            for path in (ROOT / "deliverables" / "screenshots").glob("*.png")
            if not path.name.startswith("_figure_")
        }
        self.assertEqual(linked, files)

    def test_facts_source_is_the_latest_file(self):
        self.assertEqual(FACTS_PATH.resolve(), latest_facts_path(ROOT).resolve())
        self.assertRegex(default_output(ROOT).name, r"^product_facts_\d{8}\.json$")

    def test_ci_runs_sanitizer_too(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("tools/sanitize_local_paths.py --check", workflow)


class CredentialAuditTests(unittest.TestCase):
    """stash 凭据审计：区分「缺失」与「空文件」，覆盖两个 profile 与 EdgePush 全目录。"""

    @staticmethod
    def _sqlite_bytes(tables):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "x.sqlite"
            con = sqlite3.connect(str(db))
            try:
                for table, rows in tables.items():
                    con.execute('create table "' + table + '" (v text)')
                    con.executemany('insert into "' + table + '" values (?)', rows)
                con.commit()
            finally:
                con.close()
            return db.read_bytes()

    def _repo_with_profiles(self, logins_rows=(), cookies_rows=None, push_payload=b""):
        td = tempfile.TemporaryDirectory()
        repo = Path(td.name)
        def run(*args):
            subprocess.run(
                ["git", "-C", str(repo), *args], check=True, capture_output=True
            )
        run("init", "-q")
        run("config", "user.email", "t@example.com")
        run("config", "user.name", "t")

        def write(rel, data):
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

        write(
            ".screenshot-profile/Default/Login Data",
            self._sqlite_bytes({"logins": [(r,) for r in logins_rows], "stats": []}),
        )
        write(
            ".screenshot-profile/Default/Vpn Tokens",
            self._sqlite_bytes({"vpn_token_config": [], "vpn_metrics_config": []}),
        )
        if cookies_rows is not None:
            write(
                ".screenshot-profile/Default/Network/Cookies",
                self._sqlite_bytes({"cookies": list(cookies_rows)}),
            )
        write(
            ".screenshot-profile/Default/EdgePushStorageWithConnectTokenAndKey/LOG",
            push_payload,
        )
        write(
            ".screenshot-profile2/Default/Login Data For Account",
            self._sqlite_bytes(
                {"logins": [], "insecure_credentials": [], "password_notes": [], "breached": []}
            ),
        )
        write(".screenshot-profile2/Default/EdgePushStorageWithConnectTokenAndKey/LOCK", b"")
        run("add", "-A")
        run("commit", "-q", "-m", "profiles")
        self.addCleanup(td.cleanup)
        return repo

    def test_audit_reports_rows_missing_and_push_files(self):
        repo = self._repo_with_profiles()
        report = audit.collect(repo, "HEAD")
        self.assertEqual(report["path_count"], 5)
        self.assertTrue(all(len(p["sha256"]) == 64 for p in report["paths"]))

        checks = report["credential_checks"]
        login = next(c for c in checks if c["path"].endswith("/Default/Login Data"))
        self.assertTrue(login["exists"])
        self.assertEqual(login["rows"]["logins"], 0)
        self.assertEqual(login["rows"]["stats"], 0)

        vpn2 = next(c for c in checks if c["path"].endswith("profile2/Default/Vpn Tokens"))
        self.assertFalse(vpn2["exists"])  # 缺失与 0 字节必须是两种结论

        cookies = [c for c in checks if c["path"].endswith("Cookies")]
        self.assertEqual(len(cookies), 4)
        self.assertFalse(any(c["exists"] for c in cookies))

        push = [c for c in checks if "EdgePush" in c["path"]]
        self.assertEqual(len(push), 2)
        for check in push:
            self.assertTrue(check["exists"])
            self.assertEqual(len(check["files"]), 1)
            self.assertEqual(check["files"][0]["size"], 0)

        with tempfile.TemporaryDirectory() as td:
            out_json = Path(td) / "audit.json"
            out_md = Path(td) / "audit.md"
            with redirect_stdout(io.StringIO()):
                code = audit.main(
                    ["--ref", "HEAD", "--root", str(repo), "--json", str(out_json),
                     "--md", str(out_md)]
                )
            self.assertEqual(code, 0)
            self.assertIn("不存在", out_md.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(out_json.read_text(encoding="utf-8"))["path_count"], 5)

    def test_audit_detects_non_empty_login_rows(self):
        repo = self._repo_with_profiles(logins_rows=("alice",))
        with redirect_stdout(io.StringIO()):
            code = audit.main(["--ref", "HEAD", "--root", str(repo)])
        self.assertEqual(code, 1)

    def test_audit_detects_non_empty_push_token_file(self):
        # EdgePush 目录里的 LOG 非 0 字节时，即使 sqlite rows 全 0 也必须报 LEAK。
        payload = b"chrome-extension://token=abc"
        repo = self._repo_with_profiles(push_payload=payload)
        report = audit.collect(repo, "HEAD")
        push = next(
            c for c in report["credential_checks"]
            if c["path"].endswith(".screenshot-profile/Default/" + audit.PUSH_DIR)
        )
        self.assertEqual(push["files"][0]["size"], len(payload))
        self.assertTrue(audit.leak_reasons(push))
        with redirect_stdout(io.StringIO()):
            code = audit.main(["--ref", "HEAD", "--root", str(repo)])
        self.assertEqual(code, 1)

    def test_audit_detects_existing_cookies(self):
        # Cookies 文件只要存在就可能有持久会话；存在且能读出 cookie 行时一并记录行数。
        repo = self._repo_with_profiles(cookies_rows=[("example.com",)])
        report = audit.collect(repo, "HEAD")
        cookies = next(
            c for c in report["credential_checks"]
            if c["path"].endswith(".screenshot-profile/Default/Network/Cookies")
        )
        self.assertTrue(cookies["exists"])
        self.assertEqual(cookies["rows"]["cookies"], 1)
        self.assertIn("rows=", " ".join(audit.leak_reasons(cookies)))
        with redirect_stdout(io.StringIO()):
            code = audit.main(["--ref", "HEAD", "--root", str(repo)])
        self.assertEqual(code, 1)

    def test_committed_audit_report_covers_both_profiles(self):
        data = json.loads(
            (ROOT / "docs" / "AStockAgent_credential_audit_20261209.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(data["path_count"], 285)
        self.assertEqual(set(data["profiles"]), {".screenshot-profile", ".screenshot-profile2"})
        self.assertEqual(len(data["paths"]), 285)
        self.assertTrue(all(len(p["sha256"]) == 64 for p in data["paths"]))
        self.assertEqual(len(data["credential_checks"]), 12)

        cookies = [c for c in data["credential_checks"] if c["path"].endswith("Cookies")]
        self.assertEqual(len(cookies), 4)
        self.assertFalse(any(c["exists"] for c in cookies))

        push = [c for c in data["credential_checks"] if "EdgePush" in c["path"]]
        self.assertEqual(len(push), 2)
        for check in push:
            self.assertTrue(check["exists"])
            self.assertTrue(check["files"])
            self.assertTrue(all(f["size"] == 0 for f in check["files"]))

        md = (ROOT / "docs" / "AStockAgent_credential_audit_20261209.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("285", md)
        self.assertIn("screenshot-profile2", md)


if __name__ == "__main__":
    unittest.main()
