import io
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import archive_backlog
from core.automatic_archive import ArchiveBatch, ImportHistory
from core.library_reclassify import Change, apply_batch, copy_reviewed, evaluate, hash_file, plan_folder_move, plan_group, trial, undo_latest
from core.subcategory import PENDING, RoutePolicy, RouteRule, classify, clean_path, occurrences, remap_policy, safe_folder
from database.group_settings import save_keywords
from database.groups import save_group
from database.subcategory import RouteStore


class SubcategoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.destination = self.base / "学习资料"
        self.course = self.destination / "高等数学"
        self.source = self.base / "微信下载"
        self.source.mkdir()
        self.names = ("01_课件", "02_习题课与作业", "03_教材与参考书")
        for name in self.names:
            (self.course / name).mkdir(parents=True)
        self.group = "高等数学学习群"
        self.database = self.base / "groups.sqlite3"
        database_patch = patch("database.groups.GROUP_DATABASE", self.database)
        database_patch.start()
        self.addCleanup(database_patch.stop)
        save_group(self.group, self.course)
        save_keywords(self.group, ["高数", "高等数学"])
        self.store = RouteStore(self.database)

    def detect(self, title, policy=None, sample=""):
        return classify(Path(title), self.group, self.course, policy or RoutePolicy(), sample)

    def test_number_variants_subtypes_and_reusable_sections(self):
        self.assertEqual(occurrences("第三章 第03章 ch03 专题1 专题10", "chapter"), (3,))
        self.assertEqual(occurrences("专题1 专题10 专题一 专题十二", "topic"), (1, 10, 12))
        policy = replace(RoutePolicy(), chapter_names={"4": "中值定理与导数应用"})
        result = self.detect("高数_第04章_微分中值定理_作业答案.pdf", policy)
        self.assertEqual(result.status, "已细分")
        self.assertEqual(result.relative, "02_习题课与作业/第04章_中值定理与导数应用")
        self.assertEqual(result.categories["types"], ("作业答案",))
        self.assertIn("第04章", result.tags)
        self.assertFalse((self.course / result.relative).exists())
        self.assertEqual(len(result.levels), 2)
        chapter = self.detect("4.1 微分中值定理.pptx", policy)
        self.assertEqual(chapter.categories["chapters"], (4,))
        dates = self.detect("2026-11-28_高数_甲老师_课件.pptx")
        self.assertEqual(dates.categories["chapters"], ())
        self.assertEqual(dates.categories["date"], "2026-11-28")
        self.assertIn("老师", dates.categories["teacher"])

    def test_unknown_and_conflicts_fall_back_to_most_specific_safe_parent(self):
        section = self.course / self.names[0] / "第02章"
        section.mkdir()
        result = self.detect("高数_课件.txt")
        self.assertEqual(result.relative, f"{self.names[0]}/{PENDING}")
        self.assertEqual(result.status, "待细分")
        clash = self.detect("高数_课件_作业.txt")
        self.assertEqual(clash.relative, PENDING)
        self.assertIn("多个", clash.reason)
        self.assertGreaterEqual(len(clash.candidates), 2)
        shallow = self.detect("高数.pdf", replace(RoutePolicy(), create_templates=False))
        self.assertEqual(shallow.relative, "")
        self.assertFalse(shallow.may_create)
        all_course = self.detect("高数_课程大纲_复习.pdf")
        self.assertEqual(all_course.relative, "全课程资料")

    def test_layouts_body_fallback_modes_and_tags(self):
        named = self.source / "高数_未命名.txt"
        named.write_text("第六章 变限积分\n课堂课件\n回顾第二章", encoding="utf-8")
        policy = replace(RoutePolicy(), layout="chapter")
        suggestion = trial(named, self.group, self.course, policy)
        self.assertEqual(suggestion.relative, "第06章/课件")
        self.assertEqual(suggestion.categories["body"], "已读取正文")
        match = self.detect("高数_第十周_作业.txt", replace(policy, layout="week"))
        self.assertEqual(match.relative, "第10周/课后作业")
        match = self.detect("高数_专题十_课件.txt", replace(policy, layout="topic"))
        self.assertEqual(match.relative, "专题10/课件")
        confirm = self.detect("高数_课件.txt", replace(policy, mode="confirm"))
        self.assertEqual(confirm.status, "待确认")
        course = self.detect("高数_课件.txt", replace(policy, mode="course"))
        self.assertEqual(course.relative, PENDING)
        crossing = self.detect("高数_第2章和第3章_习题.txt")
        self.assertIn("跨章节综合", crossing.relative)
        self.assertIn("第02章", crossing.tags)
        self.assertIn("第03章", crossing.tags)

    def test_rules_bind_rename_disable_and_validate(self):
        rules = (
            RouteRule.make({"path": "实验附录/光谱", "aliases": ["Gradient Descent"], "tags": ["专题"]}),
            RouteRule.make({"path": "实验附录/备选", "pattern": "第[一二]实验", "excludes": ["模板"], "weight": 92}),
        )
        policy = replace(RoutePolicy(), rules=rules, depth=3)
        result = self.detect("Gradient Descent.pdf", policy)
        self.assertEqual(result.relative, "实验附录/光谱")
        self.assertIn("专题", result.tags)
        self.assertEqual(self.detect("第一个实验模板.txt", policy).status, "待细分")
        self.assertEqual(self.detect("第一实验.txt", policy).relative, "实验附录/备选")
        remapped = remap_policy(policy, "实验附录/光谱", "实验附录/光谱研讨")
        remapped_rule = next(item for item in remapped.rules if item.id == policy.rules[0].id)
        self.assertEqual(remapped_rule.path, "实验附录/光谱研讨")
        self.assertTrue(any(r.path == "实验附录/光谱" and not r.enabled for r in remapped.rules))
        with self.assertRaises(ValueError):
            clean_path("../越界")
        for name in ("C:/外部", "CON", "末尾.", "资料/COM1"):
            with self.assertRaises(ValueError):
                clean_path(name)
        with self.assertRaises(ValueError):
            RouteRule.make({"path": "试验", "pattern": "(a+)+"})

    def test_automatic_copy_record_version_and_retains_duplicate_origins(self):
        policy = replace(RoutePolicy(), layout="chapter")
        version = self.store.save(self.group, policy, expected=policy.version)
        self.assertEqual(version, "v1")
        source = self.source / "高数_讲义.txt"
        source.write_text("第四章\n课堂课件", encoding="utf-8")
        history = ImportHistory(self.database)
        history.start(self.source)
        batch = ArchiveBatch(self.source, self.destination, history, lambda: True)
        def add(path):
            info = path.stat()
            self.assertTrue(batch.process(path, (path.name, info.st_size, info.st_mtime_ns, getattr(info, "st_birthtime_ns", info.st_ctime_ns))))
        add(source)
        copied = self.course / "第04章/课件" / source.name
        self.assertTrue(copied.is_file(), self.store.history(self.group))
        self.assertEqual(copied.read_bytes(), source.read_bytes())
        other = self.source / "高数_附件.txt"
        other.write_bytes(source.read_bytes())
        add(other)
        records = self.store.history(self.group)
        self.assertEqual([row[6] for row in records], ["已有副本", "已细分"])
        self.assertEqual(records[0][4], records[1][4])
        self.assertEqual(records[1][7]["version"], "v1")
        self.assertTrue(other.exists())

    def test_manual_copy_and_batch_undo_protect_hash_and_collisions(self):
        path = self.source / "高数_第2章_课件.txt"
        path.write_text("sample", encoding="utf-8")
        local = self.course / path.name
        info = path.stat()
        actual, sha = copy_reviewed(path, local, (info.st_size, info.st_mtime_ns), self.destination)
        self.assertEqual(actual, local)
        self.assertTrue(path.is_file())
        items = plan_group(self.group, self.course, RoutePolicy(), [local])
        self.assertEqual(len(items), 1)
        target = items[0].target
        _, count, issues = apply_batch(self.store, self.course, "重分类", items)
        self.assertEqual((count, issues), (1, []))
        self.assertTrue(target.is_file())
        self.assertFalse(local.exists())
        target.write_text("edited", encoding="utf-8")
        count, issues = undo_latest(self.store, self.course)
        self.assertEqual(count, 0)
        self.assertTrue(issues)
        self.assertFalse(local.exists())
        target.write_text("sample", encoding="utf-8")
        self.assertEqual(undo_latest(self.store, self.course), (1, []))
        self.assertEqual(hash_file(local), sha)
        self.assertTrue(path.exists())

    def test_rename_merge_plan_and_rule_undo(self):
        source = self.course / self.names[0] / "同名.txt"
        source.write_text("archive data")
        empty = source.parent / "空目录"
        empty.mkdir()
        dest = self.course / "汇总"
        dest.mkdir()
        (dest / source.name).write_text("keep")
        base_policy = replace(RoutePolicy(), rules=(RouteRule.make({"path": self.names[0], "aliases": ["讲义"]}),))
        self.store.save(self.group, base_policy)
        base_policy = self.store.policy(self.group)
        updated = remap_policy(base_policy, self.names[0], dest.name)
        moves = plan_folder_move(self.course, self.names[0], dest.name)
        self.assertNotEqual(moves[0].target.name, source.name)
        _, count, errors = apply_batch(
            self.store, self.course, "合并", moves, policy_group=self.group, old_policy=base_policy, new_policy=updated,
            folders=(self.names[0], dest.name),
        )
        self.assertEqual((count, errors), (1, []))
        self.assertEqual(self.store.policy(self.group).rules[0].id, base_policy.rules[0].id)
        self.assertFalse(source.parent.exists())
        self.assertTrue((dest / "空目录").is_dir())
        self.assertEqual(undo_latest(self.store, self.course), (1, []))
        self.assertTrue(source.exists())
        self.assertTrue(empty.is_dir())
        self.assertEqual((dest / source.name).read_text(), "keep")
        self.assertEqual(self.store.policy(self.group).document(), base_policy.document())

    def test_sample_evaluation_and_interrupted_batch_recovery(self):
        file = self.course / "高数_第2章_课件.txt"
        file.write_text("classification")
        expected = "01_课件/第02章"
        self.store.set_expected(file, self.group, expected)
        results = evaluate(self.store, self.group, self.course, RoutePolicy())
        self.assertTrue(results[0][-1])
        folder = safe_folder(self.course, expected, create=True)
        target = folder / file.name
        self.store.start_batch(self.course, "模拟中断", [Change(file, target, hash_file(file))])
        file.rename(target)
        self.assertEqual(undo_latest(self.store, self.course), (1, []))
        self.assertTrue(file.is_file())

    def test_manual_review_uses_common_rules_and_stores_copy(self):
        file = self.source / "高数_课件.txt"
        file.write_text("manual unique")
        target = self.course / self.names[0] / file.name
        with patch("ui.archive_dialog.confirm_archive", return_value=target) as prompt, redirect_stdout(io.StringIO()):
            result = archive_backlog.review(self.source, self.destination, registered_only=True)
        self.assertEqual(result, 0)
        self.assertEqual(prompt.call_args.args[3], target.parent)
        self.assertTrue(target.exists())
        self.assertTrue(file.exists())
        self.assertEqual(self.store.history(self.group)[0][6], "人工整理")



