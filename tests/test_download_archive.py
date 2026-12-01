import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QTreeWidget

from core.library_reclassify import hash_file
from database.group_settings import save_keywords
from database.groups import save_group
from database.subcategory import RouteStore
from ui.classification_center import ClassificationCenter
from ui.download_archive import review_downloads
from ui.qt_archive_dialog import StopReview


class DownloadArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        for widget in self.app.topLevelWidgets():
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_main_button_review_copies_only_selected_files_and_labels_source(self):
        import ui.desktop as desktop

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            downloads, archive = root / "下载", root / "学习资料"
            downloads.mkdir()
            course = archive / "高等数学"
            folder = course / "01_课件"
            folder.mkdir(parents=True)
            db = root / "groups.sqlite3"
            group = "高等数学学习群"
            selected = downloads / "高数_第三章_课件.txt"
            selected.write_text("归档测试资料", encoding="utf-8")
            duplicate = downloads / "复印件.txt"
            duplicate.write_bytes(selected.read_bytes())
            untouched = downloads / "未选资料.txt"
            untouched.write_text("保留", encoding="utf-8")
            proposed = folder / "第03章"
            archived = proposed / selected.name

            with (
                patch("database.groups.GROUP_DATABASE", db),
                patch.object(desktop, "GROUP_DATABASE", db),
                patch.object(desktop.IntakeDialog, "configured_archive", return_value=archive),
                patch.object(desktop.QStandardPaths, "writableLocation", return_value=str(downloads)),
            ):
                save_group(group, course)
                save_keywords(group, ["高数"])
                window = desktop.StudyManager()

                def approve(dialog):
                    if dialog.windowTitle() == "批量归档预演":
                        from PySide6.QtWidgets import QDialogButtonBox

                        self.assertFalse(proposed.exists())
                        button = next(b for b in dialog.findChild(QDialogButtonBox).buttons() if b.text() == "逐份确认")
                        button.click()
                        return dialog.result()
                    tree = dialog.findChild(QTreeWidget)
                    self.assertIsNotNone(tree)
                    if dialog.windowTitle().endswith("（1/2）"):
                        self.assertEqual(tree.currentItem().data(0, Qt.ItemDataRole.UserRole), str(proposed))
                        self.assertFalse(proposed.exists())
                    else:
                        self.assertIsNone(tree.currentItem())
                        item = tree.topLevelItem(0).child(0).child(0)
                        self.assertEqual(item.data(0, Qt.ItemDataRole.UserRole), str(folder))
                        tree.setCurrentItem(item)
                    dialog.accept()
                    return dialog.result()

                with (
                    patch.object(QFileDialog, "getOpenFileNames", return_value=([str(selected), str(duplicate)], "")) as pick,
                    patch.object(QDialog, "exec", approve),
                    patch.object(QMessageBox, "information") as info,
                    patch.object(window.keyword_monitor, "enqueue_archive") as enqueue,
                ):
                    window.open_downloads()
                    self.assertEqual(pick.call_args.args[2], str(downloads))
                    self.assertIn("已复制 1 份，复用已有副本 1 份", info.call_args.args[2])
                    enqueue.assert_called_once_with(group, course, archived)
                try:
                    self.assertEqual(hash_file(archived), hash_file(selected))
                    self.assertTrue(duplicate.is_file())
                    self.assertTrue(untouched.is_file())
                    self.assertEqual(list(archive.rglob("*.txt")), [archived])
                    records = window.route_store.history(group)
                    self.assertEqual([row[6] for row in records], ["已有副本", "人工整理"])
                    self.assertTrue(all(row[7]["origin_kind"] == "下载文件夹" for row in records))
                    center = ClassificationCenter(window, {group: course}, archive, None, group, db)
                    self.assertEqual(center.history_grid.item(0, 2).text(), "下载文件夹")
                    center.close()
                finally:
                    window.close()

    def test_review_stops_and_does_not_copy_changed_or_skipped_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            download = root / "下载"
            archive = root / "学习资料"
            download.mkdir()
            archive.mkdir()
            files = [download / f"{index}.txt" for index in range(4)]
            for file in files:
                file.write_text("最初内容", encoding="utf-8")

            def changed(path, *_args, **_kwargs):
                path.write_text("确认时文件已改变", encoding="utf-8")
                return archive / path.name

            with (
                patch("ui.download_archive.confirm_archive", side_effect=[
                    None, StopReview(), archive / files[-1].name,
                ]) as confirm,
                patch.object(QMessageBox, "information") as info,
            ):
                review_downloads(None, files, archive, {}, RouteStore(root / "groups.sqlite3"))
                self.assertEqual(confirm.call_count, 2)
                self.assertIn("跳过 4 份，失败 0 份", info.call_args.args[2])

            with (
                patch("ui.download_archive.confirm_archive", side_effect=changed),
                patch.object(QMessageBox, "warning") as warning,
            ):
                review_downloads(None, files[:1], archive, {}, RouteStore(root / "groups.sqlite3"))
                self.assertIn("失败 1 份", warning.call_args.args[2])
            self.assertEqual(list(archive.iterdir()), [])
            self.assertTrue(all(file.is_file() for file in files))



    def test_unmatched_download_offers_new_folder_and_copies_after_confirm(self):
        from PySide6.QtWidgets import QDialogButtonBox, QInputDialog, QLabel

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "学习资料"
            archive.mkdir()
            source = root / "分布式系统论文.txt"
            source.write_text("需要单独整理", encoding="utf-8")
            proposed = archive / "论文阅读"
            store = RouteStore(root / "groups.sqlite3")

            def approve(dialog):
                self.assertTrue(any("是否在学习资料库中新建" in label.text()
                                    for label in dialog.findChildren(QLabel)))
                box = dialog.findChild(QDialogButtonBox)
                create = next(button for button in box.buttons() if button.text() == "新建子文件夹…")
                tree = dialog.findChild(QTreeWidget)
                self.assertIsNone(tree.currentItem())
                create.click()  # Directory traversal must fail, leaving the tree untouched.
                self.assertIsNone(tree.currentItem())
                create.click()
                self.assertEqual(tree.currentItem().data(0, Qt.ItemDataRole.UserRole), str(proposed))
                self.assertFalse(proposed.exists())
                confirm = next(button for button in box.buttons() if button.text() == "确认复制")
                confirm.click()
                return dialog.result()

            with (
                patch.object(QDialog, "exec", approve),
                patch.object(QInputDialog, "getText", side_effect=[("../越界", True), (proposed.name, True)]),
                patch.object(QMessageBox, "warning") as warning,
                patch.object(QMessageBox, "information"),
            ):
                review_downloads(None, [source], archive, {}, store)
                self.assertEqual(warning.call_args.args[1], "无法使用此文件夹名称")
            self.assertEqual(hash_file(source), hash_file(proposed / source.name))
            self.assertFalse((root / "越界").exists())
            self.assertEqual(store.history()[0][4], str(proposed / source.name))

    def test_cancel_new_folder_and_skip_keeps_disk_unchanged(self):
        from PySide6.QtWidgets import QDialogButtonBox, QInputDialog
        from ui.qt_archive_dialog import confirm_archive

        with TemporaryDirectory() as directory:
            archive = Path(directory).resolve()
            existing = archive / "现有课程"
            existing.mkdir()
            new = existing / "论文"

            def skip(dialog):
                tree = dialog.findChild(QTreeWidget)
                tree.setCurrentItem(tree.topLevelItem(0).child(0))
                box = dialog.findChild(QDialogButtonBox)
                create = next(button for button in box.buttons() if button.text() == "新建子文件夹…")
                create.click()
                self.assertEqual(tree.currentItem().data(0, Qt.ItemDataRole.UserRole), str(existing))
                create.click()
                self.assertEqual(tree.currentItem().data(0, Qt.ItemDataRole.UserRole), str(new))
                self.assertFalse(new.is_dir())
                next(button for button in box.buttons() if button.text() == "跳过").click()
                return dialog.result()

            with (
                patch.object(QDialog, "exec", skip),
                patch.object(QInputDialog, "getText", side_effect=[("", False), (new.name, True)]),
            ):
                result = confirm_archive(Path("资料.txt"), "资料.txt", archive, archive, False, None, "",
                                         require_choice=True)
            self.assertIsNone(result)
            self.assertFalse(new.exists())

    def test_pending_wechat_file_can_create_folder_at_archive_root(self):
        from PySide6.QtWidgets import QInputDialog

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "学习资料"
            course = archive / "现有课程"
            download = root / "微信下载"
            course.mkdir(parents=True)
            download.mkdir()
            file = download / "课程外资料.txt"
            file.write_text("其他主题", encoding="utf-8")
            db = root / "groups.sqlite3"
            store = RouteStore(db)
            store.record("", file, None, None, "待确认", origin=str(download))
            folder = archive / "独立专题"
            center = ClassificationCenter(None, {"现有课程": course}, archive, download, "现有课程", db)
            center.tabs.setCurrentIndex(2)
            center.history_grid.selectRow(0)
            self.assertFalse(center.folder_hint.isHidden())
            with (
                patch.object(QInputDialog, "getText", return_value=(folder.name, True)),
                patch.object(QMessageBox, "question", side_effect=[QMessageBox.StandardButton.No,
                                                                  QMessageBox.StandardButton.Yes]),
            ):
                center.reassign(new_folder=True)
                self.assertFalse(folder.exists())
                center.reassign(new_folder=True)
                self.assertEqual(hash_file(file), hash_file(folder / file.name))
            history, = store.history()
            self.assertEqual(history[2], "")
            self.assertEqual(history[6], "人工整理")
            self.assertEqual(store.pending_count(), 0)
            center.close()



    def test_batch_preview_creates_only_approved_folders_and_detects_changed_content(self):
        import os
        from PySide6.QtWidgets import QDialogButtonBox, QInputDialog, QTableWidget

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "学习资料"
            archive.mkdir()
            download = root / "Downloads"
            download.mkdir()
            saved = download / "论文.txt"
            changed = download / "改动.txt"
            unchecked = download / "跳过.txt"
            duplicate = download / "同内容.txt"
            saved.write_bytes(b"saved")
            changed.write_bytes(b"first")
            unchecked.write_bytes(b"unchecked")
            duplicate.write_bytes(saved.read_bytes())
            new_folder = archive / "论文阅读"
            invalidated = archive / "作废后不应建目录"
            unused = archive / "取消勾选后不应建目录"
            duplicate_folder = archive / "同内容不应建目录"
            store = RouteStore(root / "groups.sqlite3")
            folders = iter([new_folder.name, invalidated.name, unused.name, duplicate_folder.name])

            def click(dialog, name):
                next(button for button in dialog.findChild(QDialogButtonBox).buttons()
                     if button.text() == name).click()

            def act(dialog):
                if dialog.windowTitle() == "批量归档预演":
                    self.assertEqual(list(archive.iterdir()), [])
                    table = dialog.findChild(QTableWidget)
                    self.assertEqual(table.item(0, 2).text(), "待选目录")
                    for row, folder in enumerate((new_folder, invalidated, unused, duplicate_folder)):
                        table.selectRow(row)
                        click(dialog, "选目录…")
                        expected = "复用本批副本" if row == 3 else "新建目录后复制"
                        self.assertEqual(table.item(row, 2).text(), expected)
                        self.assertFalse(folder.exists())
                    table.item(2, 0).setCheckState(Qt.CheckState.Unchecked)
                    info = changed.stat()
                    changed.write_bytes(b"other")
                    os.utime(changed, ns=(info.st_atime_ns, info.st_mtime_ns))
                    click(dialog, "处理已勾选")
                else:
                    self.assertEqual(dialog.windowTitle(), "选择预演目标目录")
                    click(dialog, "新建子文件夹…")
                    click(dialog, "采用此目录")
                return dialog.result()

            with (
                patch.object(QDialog, "exec", act),
                patch.object(QInputDialog, "getText", side_effect=lambda *_: (next(folders), True)),
                patch.object(QMessageBox, "warning") as summary,
            ):
                review_downloads(None, [saved, changed, unchecked, duplicate], archive, {}, store, batch_preview=True)
                self.assertIn("已复制 1 份", summary.call_args.args[2])
                self.assertIn("复用已有副本 1 份", summary.call_args.args[2])
                self.assertIn("跳过 1 份", summary.call_args.args[2])
                self.assertIn("失败 1 份", summary.call_args.args[2])
                self.assertIn("预览时不同", summary.call_args.args[2])
            self.assertEqual(hash_file(saved), hash_file(new_folder / saved.name))
            self.assertFalse(invalidated.exists())
            self.assertFalse(unused.exists())
            self.assertFalse(duplicate_folder.exists())
            self.assertTrue(changed.exists())

    def test_history_queries_apply_filters_before_paging_and_show_all_content_sources(self):
        from PySide6.QtWidgets import QTableWidget

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "学习资料"
            course = archive / "实验课"
            course.mkdir(parents=True)
            db = root / "groups.sqlite3"
            store = RouteStore(db)
            group = "实验课学习群"
            first = root / "Älteste_论文.txt"
            other = root / "另一来源.txt"
            target = course / "归档副本.txt"
            store.record(group, first, target, "shared", "人工整理", origin_kind="下载文件夹")
            store.record(group, other, target, "shared", "已有副本", origin_kind="微信下载目录")
            with store.write() as connection:
                connection.executemany(
                    """INSERT INTO subcategory_history(group_name,input,target,sha256,status,document)
                    VALUES (?,? ,?,?,'人工整理','{}')""",
                    ((group, str(root / f"新资料{index}.txt"), str(target), str(index)) for index in range(520)),
                )
            self.assertEqual(len(store.history(group)), 500)
            self.assertEqual(store.history(group, origin_kind="下载文件夹", search="älteste")[0][3], str(first))
            self.assertEqual({row[0] for row in store.same_content_sources("shared")}, {str(first), str(other)})
            center = ClassificationCenter(None, {group: course}, archive, None, group, db)
            self.assertEqual(center.history_grid.rowCount(), 100)
            center.change_history_page(1)
            self.assertEqual(center.history_page, 1)
            center.filter.setText("älteste")
            self.assertEqual(center.history_page, 0)
            self.assertEqual(center.history_grid.rowCount(), 1)
            center.history_grid.selectRow(0)

            def inspect(dialog):
                self.assertEqual(dialog.windowTitle(), "同内容来源")
                self.assertEqual(dialog.findChild(QTableWidget).rowCount(), 2)
                return QDialog.DialogCode.Rejected

            with patch.object(QDialog, "exec", inspect):
                center.show_same_content()
            center.close()

