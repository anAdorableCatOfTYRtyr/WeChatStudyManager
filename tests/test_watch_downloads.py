import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import watch_downloads as watcher


class WatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.log = root / "logs" / "archive.jsonl"
        log_patch = patch.object(watcher, "ARCHIVE_LOG", self.log)
        log_patch.start()
        self.addCleanup(log_patch.stop)
        db_patch = patch("database.groups.GROUP_DATABASE", root / "data" / "groups.sqlite3")
        db_patch.start()
        self.addCleanup(db_patch.stop)
        self.source = root / "source"
        self.target = root / "target"
        self.source.mkdir()
        self.target.mkdir()

    def exercise(self, answer):
        (self.source / "existing.pdf").touch()
        (self.source / "partial.tmp").touch()
        new = self.source / "new.pdf"
        ticks = iter(range(5))

        def sleep(_):
            tick = next(ticks)
            if tick == 0:
                new.write_bytes(b"initial")
            if tick == 1:
                new.write_bytes(b"complete")
            if tick == 4:
                raise KeyboardInterrupt

        with patch.object(watcher.time, "sleep", side_effect=sleep), patch("builtins.input", return_value=answer) as prompt:
            with self.assertRaises(KeyboardInterrupt):
                watcher.watch(self.source, self.target)
        self.assertEqual(prompt.call_count, 1)
        self.assertTrue((self.source / "existing.pdf").exists())
        self.assertTrue((self.source / "partial.tmp").exists())
        return new

    def test_confirm_copies_only_new_file(self):
        new = self.exercise("y")
        self.assertEqual(new.read_bytes(), b"complete")
        self.assertEqual((self.target / new.name).read_bytes(), b"complete")
        entry = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(entry["status"], "copied")
        self.assertEqual(entry["source"], str(new))
        self.assertEqual(entry["destination"], str(self.target / new.name))

    def test_enter_keeps_new_file(self):
        new = self.exercise("")
        self.assertTrue(new.exists())
        self.assertFalse((self.target / new.name).exists())
        self.assertFalse(self.log.exists())

    def test_collision_preserves_both_files(self):
        target = self.target / "new.pdf"
        target.write_bytes(b"existing destination")
        new = self.exercise("y")
        self.assertEqual(new.read_bytes(), b"complete")
        self.assertEqual(target.read_bytes(), b"existing destination")
        entry = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(entry["status"], "copied")
        copied = Path(entry["destination"])
        self.assertNotEqual(copied, target)
        self.assertEqual(copied.read_bytes(), new.read_bytes())


    def test_popup_asks_for_folder_before_copying_ambiguous_zip(self):
        new = self.source / "专题二.zip"
        folder = self.target / "习近平新时代中国特色社会主义思想概论"
        folder.mkdir()
        ticks = iter(range(4))

        def sleep(_):
            tick = next(ticks)
            if tick == 0:
                with ZipFile(new, "w") as archive:
                    archive.writestr("lesson.txt", "example")
            if tick == 3:
                raise KeyboardInterrupt

        def confirm(path, *_args, require_choice):
            self.assertEqual(path, new)
            self.assertTrue(require_choice)
            self.assertTrue(new.exists())
            self.assertFalse((folder / new.name).exists())
            return folder / new.name

        with (
            patch.object(watcher.time, "sleep", side_effect=sleep),
            patch("ui.archive_dialog.confirm_archive", side_effect=confirm) as prompt,
            patch("ui.archive_dialog.show_move_error", side_effect=AssertionError),
        ):
            with self.assertRaises(KeyboardInterrupt):
                watcher.watch(self.source, self.target, popup=True)
        prompt.assert_called_once()
        self.assertTrue(new.exists())
        with ZipFile(folder / new.name) as archive:
            self.assertEqual(archive.read("lesson.txt"), b"example")

    def test_copy_retries_busy_download_and_rechecks_signature(self):
        new = self.source / "slides.pptx"
        new.write_bytes(b"example")
        info = new.stat()
        signature = (info.st_size, info.st_mtime_ns)
        target = self.target / new.name
        busy = OSError("sharing violation")
        busy.winerror = 32

        def change(_):
            new.write_bytes(b"changed while waiting")

        with patch("core.download_archive.commit_download", side_effect=busy) as copy:
            with patch.object(watcher.time, "sleep", side_effect=change):
                with self.assertRaisesRegex(OSError, "文件已变化"):
                    watcher.copy_confirmed(new, target, signature, self.target)
        copy.assert_called_once()
        self.assertEqual(copy.call_args.args[0].source, new)
        self.assertEqual(copy.call_args.args[1], target)
        self.assertFalse(target.exists())

    def test_algebra_routes_only_after_confirmation(self):
        for category, folder in (("1", "01_讲义与课件"), ("2", "02_笔记")):
            (self.target / "高等代数" / folder).mkdir(parents=True)
            for confirm in ("", "y"):
                with self.subTest(category=category, confirm=confirm):
                    new = self.source / f"note{category}.pdf"
                    target = self.target / "高等代数" / folder / new.name
                    ticks = iter(range(4))

                    def sleep(_):
                        tick = next(ticks)
                        if tick == 0:
                            new.write_bytes(f"sample {category}".encode())
                        elif tick == 3:
                            raise KeyboardInterrupt

                    with (
                        patch.object(watcher.time, "sleep", side_effect=sleep),
                        patch.object(watcher, "assess", return_value=(True, category, "建议")),
                        patch("builtins.input", side_effect=[category, confirm]) as prompt,
                    ):
                        with self.assertRaises(KeyboardInterrupt):
                            watcher.watch(self.source, self.target)
                    self.assertEqual(prompt.call_count, 2)
                    self.assertIn(str(target), prompt.call_args.args[0])
                    if confirm:
                        self.assertTrue(new.exists())
                        self.assertEqual(target.read_bytes(), f"sample {category}".encode())
                    else:
                        self.assertTrue(new.exists())
                        self.assertFalse(target.exists())
                        new.unlink()

    def test_legacy_batch_apply_copies_and_preserves_original(self):
        from archive_backlog import run

        original = self.source / "高数课件.txt"
        original.write_text("课件正文", encoding="utf-8")
        folder = self.target / "高等数学" / "01_课件"
        folder.mkdir(parents=True)
        self.assertEqual(run(self.source, self.target, True), 0)
        self.assertEqual((folder / original.name).read_bytes(), original.read_bytes())
        self.assertEqual(run(self.source, self.target, True), 0)
        self.assertEqual(len(list(folder.iterdir())), 1)


    def test_general_routes_and_manual_override(self):
        for name in ("高等数学/01_课件", "高等数学/02_习题课与作业", "高等数学/03_教材与参考书",
                     "高等代数", "C++", "2025年课件（C部分）"):
            (self.target / name).mkdir(parents=True, exist_ok=True)
        cases = {
            "高数课件.pdf": "高等数学/01_课件",
            "4.1 微分中值定理.pptx": "高等数学/01_课件",
            "4_1微分中值定理.pdf": "高等数学/01_课件",
            "高等数学期末试卷.pdf": "高等数学/02_习题课与作业",
            "4.1.pptx": ".",
            "高数补测.pdf": "高等数学/02_习题课与作业",
            "高数参考书.pdf": "高等数学/03_教材与参考书",
            "高等代数.docx": "高等代数",
            "example.cpp": "C++",
            "2025年课件（C部分）.zip": "2025年课件（C部分）",
            "高等数学高等代数.docx": ".",
            "未知.xlsx": ".",
        }
        for name, folder in cases.items():
            with self.subTest(name=name):
                self.assertEqual(watcher.suggest_target(Path(name), self.target).parent, self.target / folder)
        name = Path("未知.xlsx")
        with patch("builtins.input", side_effect=["m", "2", "y"]) as prompt:
            result = watcher.confirm_target(name, name, self.target / name, self.target)
        self.assertEqual(result, self.target / "2025年课件（C部分）" / name)
        self.assertIn(str(result), prompt.call_args.args[0])


    def test_xigai_course_routes_by_full_name_or_abbreviation(self):
        folder = self.target / "习近平新时代中国特色社会主义思想概论"
        folder.mkdir()
        for name in (
            "习近平新时代中国特色社会主义思想概论第一章.pdf",
            "习概课堂笔记.docx",
            "（26秋周一11-13节）习概22班1405.zip",
        ):
            with self.subTest(name=name):
                self.assertEqual(watcher.suggest_target(Path(name), self.target), folder / name)
        self.assertEqual(watcher.suggest_target(Path("第一章课件.pdf"), self.target).parent, self.target)


    def test_xigai_topic_requires_matching_number_and_title(self):
        folder = self.target / "习近平新时代中国特色社会主义思想概论"
        folder.mkdir()
        for name in (
            "专题8：建设社会主义文化强国.zip",
            "专题 ９：以保障和改善民生为重点加强社会建设.PDF",
            "专题3：以中国式现代化全面推进中华民族伟大复兴(1).zip",
        ):
            self.assertEqual(watcher.suggest_target(Path(name), self.target).parent, folder)
        for name in ("专题8：复习.zip", "专题7：建设社会主义文化强国.zip"):
            self.assertEqual(watcher.suggest_target(Path(name), self.target).parent, self.target)
