import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import archive_backlog
from core.keywords import matching_body_keywords
from core.parser import extract_body_sample


class BodyRecognitionTests(unittest.TestCase):
    def test_extract_body_matches_words_split_by_pdf_spacing(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "sample.txt"
            path.write_text("标准 正交\n基", encoding="utf-8")
            self.assertEqual(matching_body_keywords(extract_body_sample(path), ["标准正交基", "导数"]), ["标准正交基"])
            path.write_bytes(b"")
            self.assertEqual(extract_body_sample(path), "")

    def test_body_only_match_and_conflict_enter_confirmation_queue(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "source"
            destination = root / "archive"
            groups = {"高等数学": destination / "高等数学", "线性代数": destination / "高等代数"}
            source.mkdir()
            for folder in groups.values():
                folder.mkdir(parents=True)
            (source / "a.txt").write_text("本讲讨论向量空间", encoding="utf-8")
            (source / "b.txt").write_text("向量空间和分部积分法", encoding="utf-8")
            (source / "c.txt").write_text("本文件没有匹配项", encoding="utf-8")
            (source / "d.txt").write_bytes(b"\x00\x01\x02")

            def terms(name, field="filename"):
                if field == "body":
                    return ["分部积分法"] if name == "高等数学" else ["向量空间"]
                return []

            with (
                patch("archive_backlog.load_groups", return_value=groups),
                patch("archive_backlog.load_keywords", side_effect=terms),
                patch("ui.archive_dialog.confirm_archive", return_value=None) as confirm,
                redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(archive_backlog.review(source, destination, registered_only=True, recent_days=7), 0)

            unique, conflict = confirm.call_args_list
            self.assertEqual(unique.args[0].name, "a.txt")
            self.assertEqual(unique.args[3], groups["线性代数"])
            self.assertIn("向量空间", unique.args[6])
            self.assertEqual(conflict.args[0].name, "b.txt")
            self.assertTrue(conflict.kwargs["require_choice"])
            self.assertIn("同时匹配多个群", conflict.args[6])
            self.assertIn("1 份文件无法读取正文", output.getvalue())
            self.assertEqual(len(list(source.iterdir())), 4)


    def test_registered_courses_use_library_without_imported_keywords(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = root / "source"
            destination = root / "archive"
            database = destination / "数据库系统"
            subfolder = database / "01_事务隔离"
            systems = destination / "操作系统"
            source.mkdir()
            subfolder.mkdir(parents=True)
            systems.mkdir()
            (source / "a.txt").write_text("本讲讨论参照完整性与事务隔离", encoding="utf-8")
            (source / "b.txt").write_text("参照完整性、事务隔离、进程调度和虚拟内存", encoding="utf-8")
            (source / "c.txt").write_text("单独出现事务隔离", encoding="utf-8")
            (source / "d.txt").write_text("自然语言处理与命名实体识别", encoding="utf-8")
            (source / "BCSTMS0002S_事务隔离.zip").write_bytes(b"opaque archive")
            groups = {"2026数据库系统概论": database, "2026操作系统": systems}

            with (
                patch("archive_backlog.load_groups", return_value=groups),
                patch("archive_backlog.load_keywords", return_value=[]),
                patch("ui.archive_dialog.confirm_archive", return_value=None) as confirm,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(archive_backlog.review(source, destination, registered_only=True), 0)

            previews = {call.args[0].name: call for call in confirm.call_args_list}
            self.assertEqual(set(previews), {"a.txt", "b.txt", "BCSTMS0002S_事务隔离.zip"})
            for filename in ("a.txt", "BCSTMS0002S_事务隔离.zip"):
                self.assertEqual(previews[filename].args[3], subfolder)
                self.assertIn("课程词库命中", previews[filename].args[6])
            self.assertTrue(previews["b.txt"].kwargs["require_choice"])
            self.assertIn("同时匹配多个群", previews["b.txt"].args[6])
            self.assertEqual(len(list(source.iterdir())), 5)
