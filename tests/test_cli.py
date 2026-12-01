import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from config.keyword_library import KEYWORD_PACKS
from core.library_reclassify import ArchiveIndex, archive_reviewed, hash_file
from database.subcategory import RouteStore


PROJECT = Path(__file__).resolve().parents[1]


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.profile = self.root / "命令行测试"
        self.archive = self.root / "学习 资料"
        self.downloads = self.root / "微信 下载"
        self.archive.mkdir()
        self.downloads.mkdir()
        self.env = {**os.environ, "WSM_DATA_HOME": str(self.profile), "PYTHONIOENCODING": "utf-8"}
        exe = os.environ.get("WSM_TEST_CLI_EXE")
        self.entry = [exe] if exe else [sys.executable, "-B", str(PROJECT / "main.py"), "--cli"]
        if exe:
            for key in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
                self.env.pop(key, None)
            windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
            self.env["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))

    def cli(self, *args, expected=0):
        result = subprocess.run(
            [*self.entry, "--json", *map(str, args)],
            cwd=self.root, env=self.env, capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def test_corrupt_database_check_returns_json_and_failure_status(self):
        database = self.profile / "data" / "groups.sqlite3"
        database.parent.mkdir(parents=True)
        original = b"This is not a SQLite database"
        database.write_bytes(original)

        report = self.cli("maintenance", "check", expected=1)

        self.assertTrue(any(issue.startswith("数据库检查") for issue in report["issues"]))
        self.assertEqual(database.read_bytes(), original)

    def test_configuration_group_keywords_copy_and_body_search(self):
        self.assertIsNone(self.cli("paths", "show")["archive"])
        self.cli("paths", "set-archive", self.archive)
        self.cli("paths", "set-wechat", self.downloads)
        self.cli("paths", "set-wechat", self.archive, expected=1)
        self.assertEqual(self.cli("paths", "show")["wechat"], str(self.downloads))
        name = "实验室学习群"
        group = self.archive / name
        self.cli("groups", "add", name, "--no-default-keywords")
        self.assertEqual(self.cli("groups", "list"), {name: str(group)})
        self.cli("keywords", "set", name, "流程分析", "放大器", "--field", "filename")
        self.assertEqual(self.cli("keywords", "list", name)["terms"], ["流程分析", "放大器"])

        source = self.downloads / "进程调度课件.txt"
        source.write_text("定义：优先级调度\n正文检索标记", encoding="utf-8")
        unmatched = self.cli("archive", source)["files"][0]
        self.assertEqual(unmatched["status"], "待选目录")
        self.assertEqual(self.cli("archive", source, "--apply", expected=1)["files"][0]["status"], "待选目录")
        subfolder = group / "调度笔记"
        preview = self.cli("archive", source, "--to", f"{name}/调度笔记")
        self.assertFalse(preview["applied"])
        self.assertFalse(subfolder.exists())
        self.assertFalse(self.cli("history"))

        applied = self.cli("archive", source, "--to", f"{name}/调度笔记", "--apply", "--origin", "wechat")
        self.assertEqual(applied["files"][0]["status"], "已复制")
        self.assertEqual((subfolder / source.name).read_bytes(), source.read_bytes())
        duplicate = self.downloads / "另外一份.txt"
        duplicate.write_bytes(source.read_bytes())
        self.assertEqual(self.cli("archive", duplicate, "--apply")["files"][0]["status"], "已复用")
        self.assertEqual(len(self.cli("history", "--origin", "wechat")), 1)
        self.assertEqual(len(self.cli("history")), 2)

        item = self.cli("candidates", "list")[0]
        term = item["candidates"]["filename"][0]
        self.assertEqual(self.cli("candidates", "accept", item["id"], "--filename", term)["added"], 1)
        self.assertEqual(self.cli("candidates", "list"), [])
        self.assertEqual(self.cli("index")["files"], 1)
        self.assertIn(source.name, self.cli("search", "正文检索标记")[0]["relative"])
        self.assertEqual(self.cli("search", "正文检索标记", "--names-only"), [])

    def test_resolve_pending_and_reject_escape_target(self):
        self.cli("paths", "set-archive", self.archive)
        self.cli("paths", "set-wechat", self.downloads)
        source = self.downloads / "尚未分类.txt"
        source.write_text("待归档正文", encoding="utf-8")
        store = RouteStore(self.profile / "data" / "groups.sqlite3")
        store.record("", source, None, None, "待确认", origin=str(self.downloads), origin_kind="微信下载目录")
        pending = self.cli("history", "--pending")[0]
        self.cli("resolve", pending["id"], "--to", "../外部", "--apply", expected=1)
        self.assertFalse((self.root / "外部").exists())
        self.cli("resolve", pending["id"], "--to", "新专题")
        self.assertFalse((self.archive / "新专题").exists())
        self.cli("resolve", pending["id"], "--to", "新专题", "--apply")
        self.assertEqual(self.cli("history", "--pending"), [])
        self.assertTrue((self.archive / "新专题" / source.name).is_file())
        self.assertTrue(source.is_file())

    def test_new_archive_loads_full_keyword_pack_without_wechat(self):
        archive = self.root / "CET-4 资料库"
        created = self.cli("paths", "create-archive", archive)
        expected = {field: list(words) for field, words in KEYWORD_PACKS["大学英语"].items()}
        self.assertEqual(created["keywords"], {"course": "大学英语", **expected})
        self.assertEqual(self.cli("paths", "archive-keywords"), created["keywords"])

        self.assertEqual(self.cli("groups", "list"), {})
        self.assertIsNone(self.cli("paths", "show")["wechat"])
        filename_hit = self.downloads / "四级真题 练习.txt"
        filename_hit.write_text("Sample", encoding="utf-8")
        body_hit = self.downloads / "随堂练习.txt"
        body_hit.write_text("本练习包含选词填空。", encoding="utf-8")
        unrelated = self.downloads / "收据.txt"
        unrelated.write_text("收据正文", encoding="utf-8")
        plan = self.cli("archive", filename_hit, body_hit, unrelated)["files"]
        self.assertEqual([row["status"] for row in plan], ["预计复制", "预计复制", "待选目录"])
        self.assertIn("选词填空", plan[1]["reason"])
        self.assertEqual(list(archive.iterdir()), [])
        copied = self.cli("archive", body_hit, "--apply")["files"][0]
        self.assertEqual(Path(copied["target"]).read_bytes(), body_hit.read_bytes())

        second = self.root / "实验资料"
        self.cli("paths", "create-archive", second, "--keyword-pack", "高等数学")
        self.assertEqual(self.cli("paths", "archive-keywords")["course"], "高等数学")
        self.cli("paths", "create-archive", archive, "--no-default-keywords", expected=1)
        self.assertEqual(self.cli("paths", "show")["archive"], str(second))
        self.cli("paths", "set-archive", archive)
        self.assertEqual(self.cli("paths", "archive-keywords"), created["keywords"])

    def test_group_pause_remove_and_restore_preserve_history(self):
        self.cli("paths", "set-archive", self.archive)
        name = "高等数学"
        self.cli("groups", "add", name)
        path = self.downloads / "高数笔记.txt"
        path.write_text("复习资料 附件", encoding="utf-8")
        self.cli("archive", path, "--to", name, "--apply")
        self.cli("groups", "pause", name)
        self.assertEqual(self.cli("groups", "list"), {})
        self.assertEqual(self.cli("groups", "list", "--all")[name]["state"], "paused")
        new = self.downloads / "高数课件.txt"
        new.write_text("导数复习", encoding="utf-8")
        self.assertEqual(self.cli("archive", new)["files"][0]["status"], "待选目录")
        self.cli("groups", "remove", name)
        self.assertEqual(self.cli("groups", "list", "--all")[name]["state"], "removed")
        self.assertTrue((self.archive / name / path.name).is_file())
        self.assertEqual(len(self.cli("history", "--group", name)), 1)
        self.cli("groups", "resume", name)
        self.assertIn("高数", self.cli("keywords", "list", name)["terms"])

    def test_maintenance_commands_backup_and_restore_profile(self):
        self.cli("paths", "set-archive", self.archive)
        self.assertTrue(self.cli("maintenance", "check")["fts5"])
        package = self.root / "离线备份.zip"
        self.cli("maintenance", "backup", package)
        output = self.root / "待核对配置"
        self.cli("maintenance", "restore", package, output)
        self.assertTrue((output / "watch-destination.txt").is_file())
        self.assertEqual(self.cli("maintenance", "recover")["recovered"], 0)

    def test_duplicate_only_execution_never_creates_a_new_copy(self):
        source = self.downloads / "文件.txt"
        source.write_bytes(b"source")
        index = ArchiveIndex(self.archive)
        info = source.stat()
        target = self.archive / "新目录" / source.name
        with self.assertRaisesRegex(ValueError, "同内容副本"):
            archive_reviewed(source, target, (info.st_size, info.st_mtime_ns), self.archive, hash_file(source),
                             archive_index=index, create_parents=True, reuse_only=True)
        self.assertFalse(target.parent.exists())
