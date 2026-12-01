import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core.automatic_archive import (
    ArchiveBatch, DownloadMonitor, ImportHistory, save_watch_destination, save_watch_source, watch_paths,
)
from database.group_settings import save_keywords
from database.groups import save_group


def wait_for(predicate, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("自动添加未在预期时间内完成")


class AutoArchiveTests(unittest.TestCase):
    def test_watch_path_updates_and_rejects_overlap(self):
        with TemporaryDirectory() as directory:
            project = Path(directory)
            source = project / "微信下载"
            archive = project / "资料库"
            source.mkdir()
            archive.mkdir()
            save_watch_destination(archive, project)
            self.assertFalse((project / "watch-source.txt").exists())
            save_watch_source(source, project)
            self.assertEqual(watch_paths(project), (source.resolve(), archive.resolve()))
            with self.assertRaises(ValueError):
                save_watch_source(archive, project)
            with self.assertRaises(ValueError):
                save_watch_destination(source, project)
            self.assertEqual(watch_paths(project), (source.resolve(), archive.resolve()))

    def test_archive_rechecks_cached_duplicate_after_external_rewrite(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, destination, db = root / "原件", root / "资料库", root / "groups.sqlite3"
            source.mkdir()
            group = destination / "实验室"
            group.mkdir(parents=True)
            peer = group / "已有资料.txt"
            first = source / "量子探测一.txt"
            second = source / "量子探测二.txt"
            for path in (peer, first, second):
                path.write_bytes(b"first")
            history = ImportHistory(db)
            history.start(source)

            def key(path):
                info = path.stat()
                return (path.name, info.st_size, info.st_mtime_ns, getattr(info, "st_birthtime_ns", info.st_ctime_ns))

            with patch("database.groups.GROUP_DATABASE", db):
                save_group("实验室", group)
                save_keywords("实验室", ["量子探测"])
                batch = ArchiveBatch(source, destination, history, lambda: True)
                self.assertTrue(batch.process(first, key(first)))
                self.assertEqual(history.recent()[0][2], "已有副本")
                info = peer.stat()
                peer.write_bytes(b"other")
                os.utime(peer, ns=(info.st_atime_ns, info.st_mtime_ns))
                self.assertTrue(batch.process(second, key(second)))
            self.assertEqual(history.recent()[0][2], "已复制")
            self.assertEqual((group / second.name).read_bytes(), second.read_bytes())
            self.assertEqual(peer.read_bytes(), b"other")

    def test_downloads_copy_deduplicate_and_resume(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, archive, database = root / "微信下载", root / "资料库", root / "groups.sqlite3"
            source.mkdir()
            group_folder = archive / "实验室资料"
            group_folder.mkdir(parents=True)
            downloads = source / "2026-11"
            downloads.mkdir()
            history = ImportHistory(database)

            with patch("database.groups.GROUP_DATABASE", database):
                save_group("实验室资料群", group_folder)
                second = archive / "其他课程"
                second.mkdir()
                save_group("其他课程群", second)
                save_keywords("实验室资料群", ["量子探测", "通用资料"])
                save_keywords("实验室资料群", ["干涉测量专用"], field="body")
                save_keywords("其他课程群", ["通用资料"])

                (downloads / "量子探测_既有.txt").write_text("旧文件", encoding="utf-8")
                history.start(source)

                def start_monitor():
                    notices = []
                    monitor = DownloadMonitor(history, notices.append, settle_seconds=0.1, scan_seconds=2)
                    monitor.configure((source, archive))
                    monitor.thread.start()

                    def stop():
                        monitor.stop()
                        monitor.thread.join(timeout=10)
                        self.assertFalse(monitor.thread.is_alive())

                    self.addCleanup(stop)
                    wait_for(lambda: notices and notices[-1].startswith("自动添加已开启"))
                    return monitor, stop

                monitor, stop = start_monitor()
                original = downloads / "量子探测_讲义.txt"
                copied = group_folder / original.name
                with original.open("wb") as file:
                    file.write(b"part")
                    file.flush()
                    if os.name == "nt":
                        # A file whose size has stopped changing can still have a live writer.
                        time.sleep(1.4)
                        self.assertFalse(copied.exists())
                    file.write(b" content")
                wait_for(copied.is_file)
                self.assertEqual(copied.read_bytes(), b"part content")
                self.assertEqual(original.read_bytes(), copied.read_bytes())

                repeated = downloads / "量子探测_重复下载.txt"
                repeated.write_bytes(original.read_bytes())
                unknown = downloads / "无关文件.txt"
                unknown.write_text("无关联内容", encoding="utf-8")
                ambiguous = downloads / "通用资料.txt"
                ambiguous.write_text("两个群都匹配 01", encoding="utf-8")
                body_only = downloads / "课后附件.txt"
                body_only.write_text("本节包含干涉测量专用内容。", encoding="utf-8")
                wait_for(lambda: len(history.recent()) == 5)

                states = {Path(row[1]).name: row[2] for row in history.recent()}
                self.assertEqual(states, {
                    original.name: "已复制",
                    repeated.name: "已有副本",
                    unknown.name: "待核对",
                    ambiguous.name: "待核对",
                    body_only.name: "已复制",
                })
                self.assertTrue(original.is_file())
                self.assertTrue(repeated.is_file())
                self.assertTrue(unknown.is_file())
                self.assertTrue(ambiguous.is_file())
                self.assertFalse((group_folder / "量子探测_既有.txt").exists())
                self.assertFalse((group_folder / repeated.name).exists())
                self.assertTrue((group_folder / body_only.name).is_file())

                stop()
                next_download = downloads / "量子探测_关闭期间.txt"
                next_download.write_text("重启后补查", encoding="utf-8")
                start_monitor()
                wait_for(lambda: len(history.recent()) == 6)
                self.assertTrue((group_folder / next_download.name).is_file())

                # A second download with the same name but new bytes must not overwrite the first copy.
                original.write_bytes(b"replacement example")
                wait_for(lambda: len(history.recent()) == 7)
                self.assertEqual(copied.read_bytes(), b"part content")
                self.assertEqual(len(list(group_folder.glob("量子探测_讲义 *.txt"))), 1)


if __name__ == "__main__":
    unittest.main()

