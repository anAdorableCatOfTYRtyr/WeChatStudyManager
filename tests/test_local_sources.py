import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core.automatic_archive import DownloadMonitor, ImportHistory
from core.download_archive import commit_download, prepare_download
from core.library_reclassify import ArchiveIndex
from core.local_sources import SourceMatcher, prepare_pending, source_paths
from core.subcategory import RoutePolicy, RouteRule
from database.groups import save_group
from database.library_search import LibrarySearch
from database.sources import LOCAL_ORIGIN, Source, SourceStore
from database.subcategory import RouteStore


def wait_for(predicate, seconds=10):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(.1)
    raise AssertionError("等待多来源归档结果超时")


def run_cli(test, *args):
    project = Path(__file__).resolve().parents[1]
    env = {**os.environ, "WSM_DATA_HOME": str(test.profile), "PYTHONIOENCODING": "utf-8"}
    run = subprocess.run([sys.executable, "-B", str(project / "main.py"), "--cli", "--json", *map(str, args)],
                         cwd=test.root, env=env, capture_output=True, encoding="utf-8", timeout=30)
    test.assertEqual(run.returncode, 0, run.stderr + run.stdout)
    return json.loads(run.stdout)


class LocalSourcesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.destination = self.root / "资料库"
        self.group = self.destination / "大学英语"
        self.group.mkdir(parents=True)
        self.profile = self.root / "数据"
        self.database = self.profile / "data" / "groups.sqlite3"
        self.store = RouteStore(self.database)
        self.sources = SourceStore(self.database)
        self.groups = {"大学英语": self.group}
        group_patch = patch("database.groups.GROUP_DATABASE", self.database)
        group_patch.start()
        self.addCleanup(group_patch.stop)
        save_group("大学英语", self.group)

    def folder(self, name):
        folder = self.root / name
        folder.mkdir()
        return folder

    def test_browser_course_export_and_personal_inbox(self):
        downloads = self.folder("浏览器下载")
        export = self.folder("课程导出")
        inbox = self.folder("个人收件箱")
        self.store.save("大学英语", RoutePolicy(rules=(
            RouteRule.make({"path": "真题", "aliases": ["四级真题"], "weight": 115, "field": "filename"}),
        )))
        browser = self.sources.save(Source("浏览器", downloads, group="大学英语", keywords=("四级",)), self.destination)
        course = self.sources.save(Source("课程导出", export, group="大学英语", mode="auto"), self.destination)
        personal = self.sources.save(Source("个人收件箱", inbox), self.destination)
        (downloads / "早期四级真题.txt").write_text("旧文件", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "重叠"):
            self.sources.save(Source("冲突", inbox), self.destination)
        history = ImportHistory(self.database)
        for source in (browser, course, personal):
            updates = []
            monitor = DownloadMonitor(history, updates.append, settle_seconds=.1, scan_seconds=.2)
            monitor.configure((source.root, self.destination, source))
            monitor.thread.start()
            self.addCleanup(lambda runner=monitor: (runner.stop(), runner.thread.join(6)))
            wait_for(lambda: bool(updates))
        (downloads / "无关账单.txt").write_text("private", encoding="utf-8")
        first = downloads / "浏览器四级真题.txt"
        first.write_text("browser sample", encoding="utf-8")
        assigned = export / "课程四级真题.txt"
        assigned.write_text("course sample", encoding="utf-8")
        (inbox / "学习笔记.txt").write_text("inbox sample", encoding="utf-8")
        wait_for(lambda: len(self.store.history(pending=True)) == 2 and len(self.store.history(source_name=course.name)) == 1)
        self.assertEqual({row[7]["source_name"] for row in self.store.history(pending=True)}, {browser.name, personal.name})
        self.assertEqual((self.group / "真题" / assigned.name).read_bytes(), assigned.read_bytes())
        self.assertTrue(first.is_file())
        self.sources.set_enabled(browser.name, False)
        self.assertFalse(self.sources.get(browser.name).enabled)

    def test_keep_tree_deduplicate_provenance_and_search(self):
        archive_index = ArchiveIndex(self.destination)
        for label in ("U盘", "课程文件夹"):
            root = self.folder(label)
            source = self.sources.save(Source(label, root, group="大学英语", mode="manual",
                                              recursive=True, keep_tree=True), self.destination)
            child = root / "四级" / "真题"
            child.mkdir(parents=True)
            path = child / f"{label}英语练习.txt"
            path.write_text("英语四级 Cloze 练习", encoding="utf-8")
            self.assertEqual(source_paths(source, self.destination), [path])
            matcher = SourceMatcher(source, self.groups, self.destination, self.store)
            plan = prepare_download(path, self.destination, matcher, archive_index, source_root=root)
            result, _, _ = commit_download(plan, plan.target, self.destination, self.groups, self.store, archive_index,
                                           create_parents=True, origin_kind=LOCAL_ORIGIN, origin=root, source_name=label)
            self.assertEqual(result.path.parent, self.group / "四级" / "真题")
            self.assertEqual(result.created, label == "U盘")
            self.assertTrue(path.is_file())
        self.assertEqual(len(self.store.same_content_sources(result.sha256)), 2)
        index = LibrarySearch(self.database.with_name("library-index.sqlite3"))
        with patch("database.library_search.document_sample", return_value=("英语四级 \ud800 Cloze", "已读取正文")):
            index.refresh(self.destination, lambda: False)
        self.assertEqual(len(index.find(self.destination, "Cloze", source="课程文件夹", group="大学英语",
                                        file_type="txt")), 1)
        self.assertFalse(index.find(self.destination, "Cloze", source="课程文件夹", file_type="pdf"))

    def test_named_cli_preview_import_and_local_pending(self):
        def cli(*args):
            return run_cli(self, *args)

        root = self.folder("本地导入")
        path = root / "四级样卷.txt"
        path.write_text("大学英语练习", encoding="utf-8")
        cli("paths", "set-archive", self.destination)
        cli("sources", "add", "练习目录", root, "--group", "大学英语", "--keep-tree")
        self.assertEqual(cli("sources", "import", "练习目录")["files"][0]["status"], "预计复制")
        self.assertFalse(list(self.group.iterdir()))
        self.assertEqual(cli("sources", "import", "练习目录", "--apply")["files"][0]["status"], "已复制")
        cli("sources", "pause", "练习目录")
        self.assertFalse(cli("sources", "list")[0]["enabled"])

        pending = root / "其他四级练习.txt"
        pending.write_text("需手选", encoding="utf-8")
        self.store.record("大学英语", pending, None, None, "待确认", origin=str(root),
                          origin_kind=LOCAL_ORIGIN, source_name="练习目录")
        row, = cli("history", "--pending", "--source", "练习目录")
        cli("resolve", row["id"], "--to", "大学英语/练习", "--apply")
        self.assertTrue((self.group / "练习" / pending.name).is_file())
        self.assertEqual(cli("history", "--pending"), [])


class IndependentLocalSourcesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.destination = self.root / "资料库"
        self.inbox = self.root / "本地下载"
        self.destination.mkdir()
        self.inbox.mkdir()
        self.profile = self.root / "配置"
        self.database = self.profile / "data" / "groups.sqlite3"
        self.store = RouteStore(self.database)
        self.sources = SourceStore(self.database)
        for active in (patch("database.groups.GROUP_DATABASE", self.database),
                       patch("database.sources.configured_directory", return_value=None)):
            active.start()
            self.addCleanup(active.stop)

    def monitor(self, source):
        updates = []
        monitor = DownloadMonitor(ImportHistory(self.database), updates.append, settle_seconds=.1, scan_seconds=.2)
        monitor.configure((source.root, self.destination, source))
        monitor.thread.start()
        self.addCleanup(lambda: (monitor.stop(), monitor.thread.join(6)))
        wait_for(lambda: bool(updates))

    def test_automatic_source_routes_without_course(self):
        with self.assertRaises(ValueError):
            self.sources.save(Source("本地下载", self.inbox, mode="auto", target="../库外"), self.destination)
        source = self.sources.save(Source("本地下载", self.inbox, mode="auto", keywords=("CET-4",),
                                          target="备考/英语四级", keep_tree=True), self.destination)
        self.assertEqual(self.sources.get(source.name), source)
        self.assertTrue(source.recursive)
        self.assertEqual(list(self.destination.iterdir()), [])
        self.monitor(source)
        nested = self.inbox / "阅读"
        nested.mkdir()
        sample = nested / "CET-4 模拟练习.txt"
        sample.write_text("例题", encoding="utf-8")
        ignored = nested / "账单.txt"
        ignored.write_text("非学习资料", encoding="utf-8")
        destination = self.destination / "备考" / "英语四级" / "阅读"
        wait_for(lambda: len(self.store.history(source_name=source.name)) == 1)
        row, = self.store.history(source_name=source.name)
        self.assertEqual(row[2], "")
        self.assertEqual(row[7]["origin_kind"], LOCAL_ORIGIN)
        self.assertEqual(Path(row[4]), destination / sample.name)
        self.assertEqual((destination / sample.name).read_bytes(), sample.read_bytes())
        self.assertFalse((destination / ignored.name).exists())

    def test_cli_previews_then_preserves_tree_without_wechat(self):
        def cli(*args):
            return run_cli(self, *args)

        nested = self.inbox / "听力"
        nested.mkdir()
        sample = nested / "四级笔记.txt"
        sample.write_text("大学英语听力笔记", encoding="utf-8")
        cli("paths", "set-archive", self.destination)
        self.assertIsNone(cli("paths", "show")["wechat"])
        self.assertEqual(cli("groups", "list"), {})
        cli("sources", "add", "下载资料", self.inbox, "--target", ".", "--mode", "auto", "--keep-tree")
        self.assertEqual(cli("sources", "list")[0]["target"], ".")
        preview, = cli("sources", "import", "下载资料")["files"]
        self.assertEqual(Path(preview["target"]), self.destination / "听力" / sample.name)
        self.assertEqual(list(self.destination.iterdir()), [])
        copied, = cli("sources", "import-folder", self.inbox, "--target", "大学英语",
                      "--keep-tree", "--apply")["files"]
        target = self.destination / "大学英语" / "听力" / sample.name
        self.assertEqual(Path(copied["target"]), target)
        self.assertEqual(sample.read_bytes(), target.read_bytes())

    def test_gui_saves_source_and_confirms_suggested_local_directory(self):
        from PySide6.QtWidgets import QApplication, QMessageBox
        from ui.local_sources import PendingDialog, SourceEditor

        app = QApplication.instance() or QApplication([])
        editor = SourceEditor(None, self.sources, self.destination, {})
        editor.name.setText("本地课件")
        editor.root.setText(str(self.inbox))
        editor.route.choice.setCurrentIndex(editor.route.choice.findData(True))
        editor.route.path.setText("大学英语/课件")
        with patch.object(QMessageBox, "warning", side_effect=AssertionError("来源保存失败")):
            editor.save()
        self.assertEqual(editor.result(), editor.DialogCode.Accepted)
        source = self.sources.get("本地课件")
        self.monitor(source)
        sample = self.inbox / "第一单元.txt"
        sample.write_text("Unit One", encoding="utf-8")
        wait_for(lambda: len(self.store.history(pending=True)) == 1)
        destination = self.destination / "大学英语" / "课件"
        self.assertFalse(destination.exists())
        dialog = PendingDialog(None, self.destination, {}, self.store, None, None)
        with patch("ui.local_sources.confirm_archive", return_value=destination / sample.name) as confirm:
            with patch.object(QMessageBox, "warning", side_effect=AssertionError("待确认处理失败")):
                dialog.resolve()
        self.assertEqual(confirm.call_args.args[3], destination)
        self.assertFalse(confirm.call_args.kwargs["require_choice"])
        self.assertEqual((destination / sample.name).read_bytes(), sample.read_bytes())
        self.assertEqual(self.store.history(pending=True), [])
        dialog.close()
        app.processEvents()
