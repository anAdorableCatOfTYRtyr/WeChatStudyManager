import errno
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from core.download_archive import commit_download, prepare_download, recover_imports
from core.library_reclassify import ArchiveIndex
from core.maintenance import backup_profile, check_profile, restore_profile
from database.subcategory import RouteStore


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name).resolve()
        self.archive = self.root / "课程资料库"
        self.archive.mkdir()
        self.profile = self.root / "配置"
        self.db = self.profile / "data" / "groups.sqlite3"
        self.store = RouteStore(self.db)
        self.original = self.root / "原始笔记.txt"
        self.original.write_text("验收测试原件", encoding="utf-8")
        self.target = self.archive / self.original.name

    def test_record_is_recovered_once_after_copy_and_database_failure(self):
        index = ArchiveIndex(self.archive)
        plan = prepare_download(self.original, self.archive, None, index)
        with patch.object(self.store, "record", side_effect=sqlite3.OperationalError("模拟数据库写入中断")):
            with self.assertRaises(sqlite3.OperationalError):
                commit_download(plan, self.target, self.archive, {}, self.store, index, source_name="测试收件箱")
        self.assertEqual(self.original.read_bytes(), self.target.read_bytes())
        self.assertEqual(len(self.store.incomplete_imports(self.archive)), 1)
        self.assertEqual(self.store.history(), [])
        self.assertEqual(recover_imports(self.archive, self.store), {"recovered": 1, "unpublished": 0, "issues": []})
        self.assertEqual(recover_imports(self.archive, self.store)["recovered"], 0)
        row, = self.store.history()
        self.assertEqual((row[4], row[5], row[7]["source_name"]), (str(self.target), plan.sha256, "测试收件箱"))

    def test_unpublished_copy_can_retry_after_disk_full(self):
        index = ArchiveIndex(self.archive)
        plan = prepare_download(self.original, self.archive, None, index)
        def interrupted(*_args, temporary_path):
            temporary_path.write_bytes(b"partial")
            raise OSError(errno.ENOSPC, "disk full")

        with patch("core.automatic_archive.copy_verified", side_effect=interrupted):
            with self.assertRaises(OSError):
                commit_download(plan, self.target, self.archive, {}, self.store, index)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.original.is_file())
        self.assertEqual(len(list(self.archive.glob(".wechat-copy-*.tmp"))), 1)
        self.assertEqual(recover_imports(self.archive, self.store)["unpublished"], 1)
        self.assertEqual(list(self.archive.glob(".wechat-copy-*.tmp")), [])
        self.assertTrue(commit_download(plan, self.target, self.archive, {}, self.store, index)[0].created)

    def test_recovery_does_not_accept_a_replaced_target(self):
        index = ArchiveIndex(self.archive)
        plan = prepare_download(self.original, self.archive, None, index)
        with patch.object(self.store, "record", side_effect=sqlite3.OperationalError("database unavailable")):
            with self.assertRaises(sqlite3.OperationalError):
                commit_download(plan, self.target, self.archive, {}, self.store, index)
        self.target.write_text("人工放入的另一份资料", encoding="utf-8")
        report = recover_imports(self.archive, self.store)
        self.assertEqual(report["recovered"], 0)
        self.assertIn("哈希", report["issues"][0])
        self.assertEqual(self.store.history(), [])
        self.assertIn("另一份", self.target.read_text(encoding="utf-8"))

    def test_history_and_job_are_committed_together(self):
        index = ArchiveIndex(self.archive)
        plan = prepare_download(self.original, self.archive, None, index)
        with patch.object(self.store, "finish_import", side_effect=sqlite3.OperationalError("模拟任务收尾失败")):
            with self.assertRaises(sqlite3.OperationalError):
                commit_download(plan, self.target, self.archive, {}, self.store, index)
        self.assertEqual(self.original.read_bytes(), self.target.read_bytes())
        self.assertEqual(len(self.store.incomplete_imports(self.archive)), 1)
        self.assertEqual(self.store.history(), [])
        self.assertEqual(recover_imports(self.archive, self.store)["recovered"], 1)
        self.assertEqual(recover_imports(self.archive, self.store)["recovered"], 0)
        self.assertEqual(len(self.store.history()), 1)

    def test_pending_approval_remains_pending_if_job_completion_fails(self):
        index = ArchiveIndex(self.archive)
        plan = prepare_download(self.original, self.archive, None, index)
        self.store.record("", self.original, None, plan.sha256, "待确认")
        row, = self.store.history(pending=True)
        with patch.object(self.store, "finish_import", side_effect=sqlite3.OperationalError("模拟任务收尾失败")):
            with self.assertRaises(sqlite3.OperationalError):
                commit_download(plan, self.target, self.archive, {}, self.store, index, pending_id=row[0])
        self.assertEqual(self.store.history(pending=True), [row])
        self.assertEqual(self.original.read_bytes(), self.target.read_bytes())
        self.assertEqual(recover_imports(self.archive, self.store)["recovered"], 1)
        self.assertEqual(self.store.history(pending=True), [])
        recovered, = self.store.history()
        self.assertEqual((recovered[0], recovered[4]), (row[0], str(self.target)))

    def test_backup_contains_committed_wal_data_and_restore_is_separate(self):
        self.db.parent.mkdir(parents=True)
        (self.profile / "watch-destination.txt").write_text(str(self.archive), encoding="utf-16")
        package = self.root / "配置备份.zip"
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE groups(name TEXT PRIMARY KEY, folder TEXT)")
            connection.execute("INSERT INTO groups VALUES (?,?)", ("英语课", str(self.archive)))
            connection.commit()
            self.assertTrue(self.db.with_suffix(".sqlite3-wal").is_file())
            self.assertIn("data/groups.sqlite3", backup_profile(package, self.profile))
        with self.assertRaises(ValueError):
            backup_profile(package, self.profile, self.db)
        restored = self.root / "恢复测试"
        restore_profile(package, restored)
        report = check_profile(restored)
        self.assertTrue(report["fts5"])
        self.assertFalse(report["issues"])
        self.assertIn("英语课", report["groups"])
        self.assertFalse((restored / self.original.name).exists())
        self.assertTrue(self.original.is_file())
        with self.assertRaises(ValueError):
            restore_profile(package, restored)

    def test_restore_rejects_path_escape_and_wrong_digest(self):
        package = self.root / "异常备份.zip"
        with ZipFile(package, "w") as output:
            output.writestr("manifest.json", "{}")
            output.writestr("../escaped.txt", "测试")
        with self.assertRaises(ValueError):
            restore_profile(package, self.root / "恢复")
        self.assertFalse((self.root / "escaped.txt").exists())
        with ZipFile(package, "w") as output:
            output.writestr("manifest.json", json.dumps({"version": 1, "sha256": {"watch-destination.txt": "bad"}}))
            output.writestr("watch-destination.txt", "tampered")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            restore_profile(package, self.root / "恢复")
        self.assertFalse((self.root / "恢复").exists())

    def test_check_reports_corrupt_database_without_changing_it(self):
        self.db.parent.mkdir(parents=True)
        original = b"This is not a SQLite database"
        self.db.write_bytes(original)

        report = check_profile(self.profile)

        self.assertTrue(report["fts5"])
        self.assertEqual(report["groups"], {})
        self.assertEqual(report["sources"], {})
        self.assertTrue(any(issue.startswith("数据库检查") for issue in report["issues"]))
        self.assertEqual(self.db.read_bytes(), original)

    def test_check_reports_invalid_source_settings(self):
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as database, database:
            database.execute("CREATE TABLE local_sources(name TEXT, root TEXT, settings TEXT)")
            database.execute("INSERT INTO local_sources VALUES (?, ?, ?)", ("测试来源", str(self.root), "[]"))

        report = check_profile(self.profile)

        self.assertEqual(report["sources"], {})
        self.assertTrue(any(issue.startswith("资料来源设置无法读取") for issue in report["issues"]))

    def test_restore_rejects_manifest_only(self):
        package = self.root / "空备份.zip"
        with ZipFile(package, "w") as output:
            output.writestr("manifest.json", json.dumps({"version": 1, "sha256": {}}))
        target = self.root / "恢复"

        with self.assertRaisesRegex(ValueError, "校验清单"):
            restore_profile(package, target)

        self.assertFalse(target.exists())

    def test_backup_size_limit_counts_data_not_the_manifest(self):
        self.profile.mkdir()
        original = b"fixture\n" * 8
        (self.profile / "watch-source.txt").write_bytes(original)
        package = self.root / "边界备份.zip"
        target = self.root / "恢复"

        with patch("core.maintenance.MAX_PROFILE_BYTES", len(original)):
            backup_profile(package, self.profile)
            restore_profile(package, target)

        self.assertEqual((target / "watch-source.txt").read_bytes(), original)
