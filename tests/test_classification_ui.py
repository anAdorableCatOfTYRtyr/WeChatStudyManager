import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox

from core.library_reclassify import hash_file
from core.subcategory import RouteRule
from database.groups import save_group
from database.group_settings import save_keywords
from ui.classification_center import ClassificationCenter


class ClassificationUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _dispose_widget(widget):
        widget.close()
        # Finish Qt widget teardown while the application object is still alive.
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)

    def test_history_remains_available_without_an_active_group(self):
        from database.subcategory import RouteStore

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            db = root / "data" / "groups.sqlite3"
            store = RouteStore(db)
            old = root / "旧课程"
            old.mkdir()
            original = root / "本地笔记.txt"
            store.record("已暂停课程", original, old / original.name, "sample-sha", "已细分",
                         origin_kind="本地来源", source_name="课程收件箱")
            dialog = ClassificationCenter(None, {}, root, None, database=db)
            self.addCleanup(self._dispose_widget, dialog)
            self.assertEqual(dialog.tabs.currentIndex(), 2)
            self.assertTrue(dialog.tabs.isTabEnabled(2))
            self.assertEqual(dialog.history_grid.item(0, 1).text(), original.name)
            self.assertEqual(dialog.history_grid.item(0, 2).text(), "课程收件箱")

    def test_template_preview_sample_batch_and_undo(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive, downloads = root / "学习资料", root / "微信下载"
            course = archive / "高等数学"
            (course / "01_课件").mkdir(parents=True)
            downloads.mkdir()
            db = root / "groups.sqlite3"
            name = "高等数学学习群"
            file = course / "高数_第三章_课件.txt"
            file.write_text("验证原文", encoding="utf-8")
            expected = "01_课件/第03章"
            with patch("database.groups.GROUP_DATABASE", db):
                save_group(name, course)
                save_keywords(name, ["高数"])
                dialog = ClassificationCenter(None, {name: course}, archive, downloads, name, db)
                self.addCleanup(self._dispose_widget, dialog)
                dialog.show()
                self.app.processEvents()
                self.assertEqual(dialog.tabs.count(), 4)
                dialog.sample.setText(str(file))
                self.assertEqual(dialog.preview_sample().relative, expected)
                with patch.object(QInputDialog, "getText", return_value=(expected, True)):
                    dialog.add_check()
                dialog.run_checks()
                self.assertIn("课程正确 1/1", dialog.check_summary.text())
                self.assertIn("子目录正确 1/1", dialog.check_summary.text())
                rule = RouteRule.make({"purpose": "tag", "aliases": ["高数"], "tags": ["考试准备"]})
                dialog.append_rule(rule)
                self.assertIn("考试准备", dialog.preview_sample().tags)
                dialog.save_rules()
                self.assertEqual(dialog.active_policy.version, "v1")
                dialog.preview_changes()
                self.assertEqual(dialog.plan.rowCount(), 1)
                self.assertTrue(file.exists())
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    dialog.apply_plan()
                    self.assertFalse(file.exists())
                    self.assertTrue((course / expected / file.name).is_file())
                    dialog.undo_plan()
                self.assertTrue(file.exists())

    def test_pending_review_and_group_confirmation_from_main_window(self):
        import ui.desktop as desktop

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "微信下载"
            source.mkdir()
            archive = root / "学习资料"
            group = archive / "高等数学"
            folder = group / "01_课件"
            folder.mkdir(parents=True)
            db = root / "groups.sqlite3"
            name = "高等数学学习群"
            sample = source / "待确认文件.txt"
            sample.write_text("复制验证", encoding="utf-8")
            with (
                patch("database.groups.GROUP_DATABASE", db),
                patch.object(desktop, "GROUP_DATABASE", db),
                patch.object(desktop, "watch_paths", return_value=(source, archive)),
                patch.object(desktop.IntakeDialog, "configured_archive", return_value=archive),
            ):
                save_group(name, group)
                save_keywords(name, ["高数"])
                window = desktop.StudyManager()
                self.addCleanup(self._dispose_widget, window)
                window.route_store.record("", sample, None, None, "待确认", origin=str(source))
                window.refresh_classification_count()
                self.assertIn("待处理 1", window.classify_button.text())
                self.assertFalse((folder / sample.name).exists())

                def operate(dialog):
                    self.assertIsInstance(dialog, ClassificationCenter)
                    dialog.tabs.setCurrentIndex(2)
                    dialog.history_grid.selectRow(0)
                    with (
                        patch.object(QInputDialog, "getItem", return_value=("01_课件", True)),
                        patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes),
                    ):
                        dialog.reassign()
                    return QDialog.DialogCode.Accepted

                with patch.object(QDialog, "exec", operate):
                    window.show_classification()
                self.assertEqual(hash_file(sample), hash_file(folder / sample.name))
                self.assertEqual(window.route_store.pending_count(), 0)
                self.assertEqual(window.classify_button.text(), "分类中心")


    def test_manual_tree_search_accepts_planned_directory(self):
        from PySide6.QtWidgets import QLineEdit, QTreeWidget
        from ui.qt_archive_dialog import confirm_archive

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "学习资料"
            live = archive / "高等数学" / "01_课件" / "第03章"
            live.mkdir(parents=True)
            proposed = live.parent / "第04章"
            source = root / "高数课件.txt"
            source.write_text("试分类", encoding="utf-8")

            def select(dialog):
                tree = dialog.findChild(QTreeWidget)
                self.assertGreater(tree.topLevelItemCount(), 0)
                dialog.findChild(QLineEdit).setText("第四章")
                current = tree.currentItem()
                self.assertTrue(current.text(0).startswith("第04章"))
                self.assertIn("将创建", current.text(0))
                self.assertFalse(proposed.is_dir())
                dialog.accept()
                return dialog.result()

            with patch.object(QDialog, "exec", select):
                target = confirm_archive(source, source.name, archive, proposed, False, None, "试分类")
            self.assertEqual(target, proposed / source.name)
            self.assertTrue(proposed.is_dir())
            self.assertTrue(source.exists())

