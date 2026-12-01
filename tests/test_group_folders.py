import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from archive_backlog import backlog_target
from config.keyword_library import KEYWORD_PACKS
from core.archive_routes import group_folder_template
from database.group_settings import load_keywords, register_intake, save_keywords
from database.groups import load_groups


class GroupFolderTests(unittest.TestCase):
    def test_save_creates_topic_tree_and_reuses_existing_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            group = "（26秋周一11-13节）习概22班1405"
            name, children = group_folder_template(group)
            archive = root / "archive"
            course = archive / name
            archive.mkdir()
            with patch("database.groups.GROUP_DATABASE", root / "groups.sqlite3"):
                self.assertFalse(course.exists())
                register_intake(group, course, new_group=True, children=children)
                self.assertTrue(all((course / child).is_dir() for child in children))
                saved = course / children[1] / "已归档.pdf"
                saved.write_bytes(b"original")
                register_intake(group, course, new_group=False, children=children)
                self.assertEqual(saved.read_bytes(), b"original")
                self.assertEqual(load_groups(), {group: course})

            topic = Path("0-0-2-专题二：新时代坚持和发展中国特色社会主义.pptx")
            self.assertEqual(backlog_target(topic, archive), course / children[1] / topic.name)

    def test_existing_file_blocks_generation_before_creating_other_folders(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            name, children = group_folder_template("2026高数班级群")
            course = root / name
            course.mkdir()
            blocking = course / children[-1]
            blocking.write_bytes(b"keep me")
            with patch("database.groups.GROUP_DATABASE", root / "groups.sqlite3"):
                with self.assertRaises(ValueError):
                    register_intake("2026高数班级群", course, new_group=True, children=children)
                self.assertEqual(blocking.read_bytes(), b"keep me")
                self.assertFalse((course / children[0]).exists())

    def test_generic_group_name_is_safe_for_windows(self):
        name, children = group_folder_template("课程：计算机/网络?")
        self.assertEqual(name, "课程：计算机_网络_")
        self.assertIn(Path("03_笔记"), children)
        reserved, _ = group_folder_template("CON")
        self.assertEqual(reserved, "学习群_CON")


    def test_new_group_defaults_and_existing_edits(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            with patch("database.groups.GROUP_DATABASE", root / "groups.sqlite3"):
                group = "人大数据库系统概论学习群"
                register_intake(group, root / "数据库", new_group=True)
                for field in ("filename", "body"):
                    self.assertEqual(load_keywords(group, field), list(KEYWORD_PACKS["数据库系统"][field]))

                save_keywords(group, ["自定义"], "body")
                register_intake(group, root / "现有资料", new_group=False)
                self.assertEqual(load_keywords(group, "body"), ["自定义"])

                register_intake("操作系统群", root / "操作系统", new_group=True, keyword_course="")
                self.assertEqual(load_keywords("操作系统群"), [])
                register_intake("新课程", root / "新课程", new_group=True)
                self.assertEqual(load_keywords("新课程"), [])
