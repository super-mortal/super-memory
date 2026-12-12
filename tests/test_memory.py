"""memory.py 的行为回归：初始化幂等、写入去重、改判、撤销、忽略规则、topic 格式校验。

只依赖标准库；每个用例在独立临时目录里跑真实命令行。
"""

import datetime
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "memory.py"


def run(*args, cwd, stdin=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        input=stdin,
    )


class MemoryScriptTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sm-test-"))
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        self.assertEqual(run("init", "--root", str(self.root), cwd=self.root).returncode, 0)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def index(self):
        return (self.root / ".super-memory" / "MEMORY.md").read_text(encoding="utf-8")

    def agents(self):
        return (self.root / "AGENTS.md").read_text(encoding="utf-8")

    def test_init_is_idempotent(self):
        before = self.agents()
        again = run("init", "--root", str(self.root), cwd=self.root)
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertEqual(self.agents(), before)
        self.assertEqual(before.count("## 项目记忆"), 1)

    def test_init_keeps_original_document(self):
        root = Path(tempfile.mkdtemp(prefix="sm-test-doc-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "AGENTS.md").write_text("# 项目\n\n原有说明。\n", encoding="utf-8")
        self.assertEqual(run("init", "--root", str(root), cwd=root).returncode, 0)
        text = (root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# 项目\n"), text)
        self.assertIn("原有说明。", text)
        self.assertIn("## 项目记忆", text)

    def test_add_is_idempotent_regardless_of_date(self):
        run("add", "--root", str(self.root), "--fact", "对外接口时间统一 UTC", cwd=self.root)
        first = self.index()
        run("add", "--root", str(self.root), "--fact", "对外接口时间统一 UTC", cwd=self.root)
        self.assertEqual(self.index(), first)
        self.assertEqual(self.index().count("对外接口时间统一 UTC"), 1)

    def test_replace_updates_date_and_keeps_one_line(self):
        run("add", "--root", str(self.root), "--fact", "测试环境用 8081 端口", cwd=self.root)
        result = run(
            "replace", "--root", str(self.root),
            "--old", "8081", "--new", "测试环境用 8082 端口",
            cwd=self.root,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        body = self.index()
        self.assertIn("8082", body)
        self.assertNotIn("8081", body)
        self.assertEqual(body.count("测试环境用"), 1)
        self.assertEqual(len([line for line in body.splitlines() if line.startswith("- ")]), 1)

    def test_replace_keep_date_keeps_original_stamp(self):
        run("add", "--root", str(self.root), "--fact", "旧的写法是 foo", cwd=self.root)
        stamp = [line for line in self.index().splitlines() if line.startswith("- ")][0].split()[1]
        run("replace", "--root", str(self.root), "--old", "foo", "--new", "新的写法是 bar",
            "--keep-date", cwd=self.root)
        line = [item for item in self.index().splitlines() if item.startswith("- ")][0]
        self.assertEqual(line.split()[1], stamp)
        self.assertIn("bar", line)

    def test_forget_refuses_ambiguous_and_all_removes_both(self):
        run("add", "--root", str(self.root), "--fact", "A 方案用 8080", cwd=self.root)
        run("add", "--root", str(self.root), "--fact", "B 方案也用 8080", cwd=self.root)
        before = self.index()
        refused = run("forget", "--root", str(self.root), "--fact", "8080", cwd=self.root)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.index(), before)
        removed = run("forget", "--root", str(self.root), "--fact", "8080", "--all", cwd=self.root)
        self.assertEqual(removed.returncode, 0, removed.stdout)
        self.assertNotIn("8080", self.index())

    def test_forget_missing_fact_changes_nothing(self):
        run("add", "--root", str(self.root), "--fact", "保留这一条", cwd=self.root)
        before = self.index()
        result = run("forget", "--root", str(self.root), "--fact", "不存在的词", cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.index(), before)

    def test_git_mode_ignores_only_env(self):
        self.assertEqual(run("init", "--root", str(self.root), "--git", cwd=self.root).returncode, 0)
        ignored = (self.root / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".super-memory/ENV.md", ignored)
        self.assertNotIn("\n.super-memory/\n", ignored)

    def test_default_mode_ignores_whole_directory(self):
        ignored = (self.root / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".super-memory/", ignored)
        self.assertNotIn("ENV.md", ignored)

    def test_check_reports_conclusion_out_of_place(self):
        topic = self.root / ".super-memory" / "topic" / "auth.md"
        topic.write_text(
            "# 认证\n\n## 背景\n\n结论：用 JWT。最后确认 2026-12-10。\n",
            encoding="utf-8",
        )
        with open(self.root / ".super-memory" / "MEMORY.md", "a", encoding="utf-8") as handle:
            handle.write("- 2026-12-09 详情见 topic/auth.md\n")
        result = run("check", "--root", str(self.root), cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("正文最前面", result.stdout)

    def test_check_accepts_well_formed_topic(self):
        topic = self.root / ".super-memory" / "topic" / "auth.md"
        topic.write_text(
            "# 认证\n\n结论：用 JWT。最后确认 2026-12-10。\n\n## 背景\n\n无所谓。\n",
            encoding="utf-8",
        )
        with open(self.root / ".super-memory" / "MEMORY.md", "a", encoding="utf-8") as handle:
            handle.write("- 2026-12-09 详情见 topic/auth.md\n")
        result = run("check", "--root", str(self.root), cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_add_refuses_overlong_line_unless_forced(self):
        fact = "部署必须先摘流量再滚动重启，否则健康检查窗口会打出 502" * 4
        refused = run("add", "--root", str(self.root), "--fact", fact, cwd=self.root)
        self.assertNotEqual(refused.returncode, 0)
        self.assertNotIn("502", self.index())
        forced = run("add", "--root", str(self.root), "--fact", fact, "--force", cwd=self.root)
        self.assertEqual(forced.returncode, 0, forced.stdout)
        self.assertIn("502", self.index())

    def test_search_reports_missing_index(self):
        (self.root / ".super-memory" / "MEMORY.md").unlink()
        result = run("search", "--root", str(self.root), "--query", "部署", cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("索引", result.stdout + result.stderr)

    def test_search_skips_undecodable_file_and_still_hits(self):
        run("add", "--root", str(self.root), "--fact", "部署走 deploy.sh", cwd=self.root)
        (self.root / ".super-memory" / "topic").mkdir(exist_ok=True)
        (self.root / ".super-memory" / "topic" / "legacy.md").write_bytes(
            "# 旧笔记\n\n部署相关的手写记录\n".encode("gbk")
        )
        result = run("search", "--root", str(self.root), "--query", "部署", cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("deploy.sh", result.stdout)
        self.assertIn("跳过", result.stdout)

    def test_check_reports_undecodable_instead_of_crashing(self):
        (self.root / ".super-memory" / "topic").mkdir(exist_ok=True)
        (self.root / ".super-memory" / "topic" / "legacy.md").write_bytes("旧笔记\n".encode("gbk"))
        result = run("check", "--root", str(self.root), cwd=self.root)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("不是 UTF-8", result.stdout)

    def test_check_does_not_match_prefix_topic_names(self):
        (self.root / ".super-memory" / "topic" / "auth.md").write_text(
            "# 认证\n\n结论：用 JWT。最后确认 2026-12-10。\n", encoding="utf-8"
        )
        (self.root / ".super-memory" / "topic" / "au.md").write_text(
            "# 小工具\n\n结论：保留。最后确认 2026-12-10。\n", encoding="utf-8"
        )
        with open(self.root / ".super-memory" / "MEMORY.md", "a", encoding="utf-8") as handle:
            handle.write("- 2026-12-09 详情见 topic/auth.md\n")
        result = run("check", "--root", str(self.root), cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("topic/au.md 没有被索引引用", result.stdout)

    def test_dry_run_writes_nothing(self):
        root = Path(tempfile.mkdtemp(prefix="sm-test-dry-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".git").mkdir()
        (root / "AGENTS.md").write_text("# 项目\n\n原文。\n", encoding="utf-8")
        result = run("init", "--root", str(root), "--dry-run", cwd=root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("将创建", result.stdout)
        self.assertFalse((root / ".super-memory").exists())
        self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), "# 项目\n\n原文。\n")
        self.assertFalse((root / ".gitignore").exists())

    def test_init_at_parent_warns_but_proceeds(self):
        parent = Path(tempfile.mkdtemp(prefix="sm-test-parent-"))
        self.addCleanup(shutil.rmtree, parent, True)
        (parent / ".git").mkdir()
        child = parent / "pkg"
        child.mkdir()
        self.assertEqual(run("init", "--root", str(child), cwd=child).returncode, 0)
        result = run("init", "--root", str(parent), cwd=parent)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("提示", result.stdout)
        self.assertTrue((parent / ".super-memory" / "MEMORY.md").exists())
        self.assertTrue((child / ".super-memory" / "MEMORY.md").exists())

    def test_add_reads_fact_from_stdin(self):
        fact = "部署走 deploy.sh（含括号、“引号”与感叹号！）"
        result = run("add", "--root", str(self.root), "--fact", "-", cwd=self.root, stdin=fact)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(fact, self.index())

    def test_add_from_stdin_rejects_multiline(self):
        before = self.index()
        result = run("add", "--root", str(self.root), "--fact", "-", cwd=self.root,
                     stdin="第一行\n第二行\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.index(), before)

    def test_add_refuses_secret_like_text(self):
        result = run("add", "--root", str(self.root), "--fact", "临时用 sk-abcdefgh12345678 调接口",
                     cwd=self.root)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("sk-abcdefgh", self.index())
        forced = run("add", "--root", str(self.root), "--fact", "临时用 sk-abcdefgh12345678 调接口",
                     "--force", cwd=self.root)
        self.assertEqual(forced.returncode, 0, forced.stdout)
        self.assertIn("sk-abcdefgh", self.index())

    def test_add_does_not_warn_on_ordinary_words(self):
        result = run("add", "--root", str(self.root),
                     "--fact", "设计上避免 risk-driven-design 这种命名", cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("疑似凭据", result.stdout)

    def test_replace_prints_line_it_overwrites(self):
        run("add", "--root", str(self.root), "--fact", "部署走 deploy.sh，不用 Compose，上次端口冲突",
            cwd=self.root)
        result = run("replace", "--root", str(self.root), "--old", "deploy.sh",
                     "--new", "部署走 scripts/release.sh", cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("即将覆盖", result.stdout)
        self.assertIn("端口冲突", result.stdout)
        self.assertIn("## 历史", result.stdout)

    def test_replace_missing_returns_nonzero(self):
        result = run("replace", "--root", str(self.root), "--old", "不存在", "--new", "新的",
                     cwd=self.root)
        self.assertNotEqual(result.returncode, 0)

    def test_init_refuses_when_index_missing(self):
        (self.root / ".super-memory" / "MEMORY.md").unlink()
        before = sorted((self.root / ".super-memory").rglob("*"))
        refused = run("init", "--root", str(self.root), cwd=self.root)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("拒绝初始化", refused.stdout + refused.stderr)
        self.assertFalse((self.root / ".super-memory" / "MEMORY.md").exists())
        forced = run("init", "--root", str(self.root), "--rebuild-index", cwd=self.root)
        self.assertEqual(forced.returncode, 0, forced.stdout)
        self.assertTrue((self.root / ".super-memory" / "MEMORY.md").exists())

    def test_prepend_does_not_leave_stray_cr(self):
        root = Path(tempfile.mkdtemp(prefix="sm-test-crlf-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "AGENTS.md").write_bytes("# 项目\r\n\r\n原文。\r\n".encode("utf-8"))
        self.assertEqual(run("init", "--root", str(root), cwd=root).returncode, 0)
        raw = (root / "AGENTS.md").read_bytes().decode("utf-8")
        self.assertTrue(raw.startswith("# 项目\r\n\r\n## 项目记忆"), raw[:40])
        self.assertNotIn("\r\r", raw)
        self.assertIn("原文。", raw)

    def test_replace_refuses_overlong_conclusion(self):
        run("add", "--root", str(self.root), "--fact", "旧结论", cwd=self.root)
        before = self.index()
        long_new = "部署必须先摘流量再滚动重启，否则健康检查窗口会打出 502" * 4
        refused = run("replace", "--root", str(self.root), "--old", "旧结论", "--new", long_new,
                      cwd=self.root)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.index(), before)

    def test_journal_entries_share_month_file_and_pass_check(self):
        run("add", "--root", str(self.root), "--journal", "接入支付回调", cwd=self.root)
        run("add", "--root", str(self.root), "--journal", "定位网关 30 秒超时", cwd=self.root)
        journals = sorted((self.root / ".super-memory" / "journal").glob("*.md"))
        self.assertEqual(len(journals), 1)
        body = journals[0].read_text(encoding="utf-8")
        self.assertEqual(body.count("\n- "), 2)
        self.assertTrue(body.index("定位网关 30 秒超时") < body.index("接入支付回调"))
        result = run("check", "--root", str(self.root), cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_journal_new_entry_sorts_above_older_date(self):
        today = datetime.date.today()
        month = today.strftime("%Y-%m")
        older = "%s-01" % today.strftime("%m")
        journal = self.root / ".super-memory" / "journal" / ("%s.md" % month)
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text("# %s\n\n- %s 旧条目\n" % (month, older), encoding="utf-8")

        result = run("add", "--root", str(self.root), "--journal", "新条目在上", cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stdout)
        body = journal.read_text(encoding="utf-8")
        lines = body.splitlines()
        self.assertEqual(lines[0], "# %s" % month)
        self.assertEqual(lines[1], "")  # 标题后恰好一个空行
        self.assertTrue(lines[2].endswith("新条目在上"), body)
        self.assertTrue(lines[3].endswith("旧条目"), body)
        self.assertEqual(len(lines), 4)  # 条目连续，没有多余空行

    def test_check_survives_undecodable_agents_md(self):
        (self.root / "AGENTS.md").write_bytes("项目说明\n".encode("gbk"))
        result = run("check", "--root", str(self.root), cwd=self.root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("AGENTS.md 不是 UTF-8", result.stdout)

    def test_check_reports_undecodable_topic_once(self):
        (self.root / ".super-memory" / "topic").mkdir(exist_ok=True)
        (self.root / ".super-memory" / "topic" / "legacy.md").write_bytes("旧笔记\n".encode("gbk"))
        result = run("check", "--root", str(self.root), cwd=self.root)
        self.assertEqual(result.stdout.count("不是 UTF-8/UTF-16 编码，读不了"), 1, result.stdout)


if __name__ == "__main__":
    unittest.main()
