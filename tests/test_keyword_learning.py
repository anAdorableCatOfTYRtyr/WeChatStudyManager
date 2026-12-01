import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core.keyword_learning import LibraryKeywordMonitor, collect_review, suggestions
from database.group_settings import load_keywords, save_keywords
from database.groups import save_group
from database.keyword_learning import KeywordStore


class KeywordLearningTests(unittest.TestCase):
    def test_filename_and_body_produce_separate_reusable_phrases(self):
        proposed = suggestions(
            "高等数学_第3章_幂级数收敛与一致收敛_课件(2)",
            "定义：逐项积分\n等距映射是指保持距离的映射。\n3.1 幂级数展开",
            None, {"filename": ["高等数学"], "body": ["逐项积分"]},
        )
        self.assertEqual(proposed["filename"], ["幂级数收敛", "一致收敛"])
        self.assertEqual(proposed["body"], ["等距映射", "幂级数展开"])

    def test_first_scan_ignores_old_files_and_learns_only_approved_words(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / "实验课程"
            folder.mkdir()
            db = root / "groups.sqlite3"
            store = KeywordStore(db)
            with patch("database.groups.GROUP_DATABASE", db):
                save_group("甲组", folder)
                save_keywords("甲组", ["实验课"])
                (folder / "既有讲义.txt").write_text("定义：既有概念", encoding="utf-8")

                monitor = LibraryKeywordMonitor(store, lambda _: None, settle=0)
                monitor.scan()
                self.assertEqual(store.pending(), [])

                new = folder / "实验课_薄膜干涉_课件.txt"
                new.write_text("定义：相位反转\n定义：光程差", encoding="utf-8")
                monitor.scan()
                review, = store.pending()
                self.assertEqual(review.candidates["filename"], ["薄膜干涉"])
                self.assertEqual(review.candidates["body"], ["相位反转", "光程差"])
                self.assertEqual(store.words("甲组", "filename"), [])
                self.assertEqual(store.words("甲组", "body"), [])
                self.assertEqual(load_keywords("甲组"), ["实验课"])

                selected = {"filename": ["薄膜干涉"], "body": ["相位反转", "未提供的词"]}
                self.assertEqual(store.finish(review, selected), 2)
                self.assertEqual(store.words("甲组", "filename"), ["薄膜干涉"])
                self.assertEqual(store.words("甲组", "body"), ["相位反转"])
                self.assertEqual(load_keywords("甲组", "body"), [])
                self.assertEqual(store.pending(), [])

                later = folder / "实验课_反射定律.txt"
                later.write_text("定义：折射定律", encoding="utf-8")
                reopened = KeywordStore(db)
                second_monitor = LibraryKeywordMonitor(reopened, lambda _: None, settle=0)
                second_monitor.scan()
                pending, = reopened.pending()
                self.assertEqual(Path(pending.relative).name, later.name)
                stat = later.stat()
                key = (stat.st_size, stat.st_mtime_ns)
                self.assertEqual(collect_review(reopened, "甲组", folder, later, key, explicit=True), pending.id)
                reopened.finish(pending, {}, skip=True)
                self.assertIsNone(collect_review(reopened, "甲组", folder, later, key, explicit=True))
                self.assertEqual(reopened.pending(), [])


    def test_unassigned_document_waits_for_a_group_selection(self):
        with TemporaryDirectory() as directory:
            archive = Path(directory).resolve()
            group = archive / "已登记课程"
            group.mkdir()
            db = archive / "groups.sqlite3"
            store = KeywordStore(db)
            with patch("database.groups.GROUP_DATABASE", db):
                save_group("量子实验组", group)
                monitor = LibraryKeywordMonitor(store, lambda _: None, archive_root=lambda: archive, settle=0)
                monitor.scan()
                direct = archive / "实验资料_迈克耳孙干涉.txt"
                direct.write_text("定义：相干长度", encoding="utf-8")
                monitor.scan()

                self.assertEqual(store.count(), 1)
                review, = store.pending()
                self.assertEqual(review.group, "")
                with self.assertRaises(ValueError):
                    store.finish(review, {"body": ["相干长度"]})
                self.assertEqual(store.count(), 1)
                self.assertEqual(store.finish(review, {"body": ["相干长度"]}, selected_group="量子实验组"), 1)
                self.assertEqual(store.words("量子实验组", "body"), ["相干长度"])
                self.assertEqual(store.count(), 0)

