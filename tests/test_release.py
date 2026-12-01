import os
import subprocess
import sys
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton, QTabWidget

from core import automatic_archive
from core.desktop_shortcut import create_desktop_shortcut
from database.groups import save_group
from database.library_keywords import load_library_keywords
from database.library_search import IndexCancelled, LibrarySearch
from desktop_entry import review_recent
from ui import desktop
from ui.library_search import LibrarySearchDialog


@unittest.skipUnless(sys.platform == "win32", "Windows desktop shortcuts require Windows")
class DesktopShortcutTests(unittest.TestCase):
    def test_source_shortcut_uses_project_icon(self):
        with TemporaryDirectory() as workspace:
            root = Path(workspace).resolve()
            launcher = root / "start.cmd"
            launcher.write_text("@echo off\n", encoding="ascii")
            link, created = create_desktop_shortcut(launcher, desktop=root, icon=desktop.APP_ICON)
            self.assertTrue(created)

            powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
                "System32/WindowsPowerShell/v1.0/powershell.exe"
            )
            read_icon = (
                "[Console]::OutputEncoding = [Text.UTF8Encoding]::new(); "
                "$shell = New-Object -ComObject WScript.Shell; "
                "$shell.CreateShortcut($env:WSM_TEST_SHORTCUT).IconLocation"
            )
            result = subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-Command", read_icon],
                env={**os.environ, "WSM_TEST_SHORTCUT": str(link)},
                capture_output=True, check=True, encoding="utf-8", timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            icon_path, index = result.stdout.strip().rsplit(",", 1)
            self.assertEqual(Path(icon_path), desktop.APP_ICON.resolve())
            self.assertEqual(index, "0")

            original = link.read_bytes()
            self.assertEqual(create_desktop_shortcut(launcher, desktop=root), (link, False))
            self.assertEqual(link.read_bytes(), original)


class LibraryIndexTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.archive = self.root / "资料库"
        self.archive.mkdir()
        self.index = LibrarySearch(self.root / "index.sqlite3")

    def test_search_indexes_supported_documents_with_literal_chinese_queries(self):
        from docx import Document
        from openpyxl import Workbook
        from pptx import Presentation
        from pptx.util import Inches
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        doc = Document()
        doc.add_paragraph("数据库事务隔离（本文样本）")
        doc.save(self.archive / "讲义.docx")
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text = "进程调度策略"
        deck.save(self.archive / "演示.pptx")
        sheet = Workbook()
        sheet.active["A1"] = '期末题型 "矩阵"'
        sheet.save(self.archive / "作业.xlsx")
        sheet.close()
        pdf = PdfWriter()
        page = pdf.add_blank_page(width=200, height=200)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        contents = DecodedStreamObject()
        contents.set_data(b"BT /F1 10 Tf 15 30 Td (Proof by induction) Tj ET")
        page.replace_contents(contents)
        pdf.write(self.archive / "试卷.pdf")
        (self.archive / "笔记.txt").write_text("正交向量与 ＡＢＣ", encoding="utf-8")
        (self.archive / "扫描图.png").write_bytes(b"opaque image fixture")
        (self.archive / "损坏.pdf").write_bytes(b"invalid PDF")

        self.index.refresh(self.archive, lambda: False)
        cases = {
            "事务隔离": "讲义.docx", "调度": "演示.pptx", '"矩阵"': "作业.xlsx",
            "by induction": "试卷.pdf", "abc": "笔记.txt", "扫描图": "扫描图.png", "损坏": "损坏.pdf",
        }
        for term, filename in cases.items():
            with self.subTest(term=term):
                self.assertEqual([hit.relative for hit in self.index.find(self.archive, term)], [filename])
        self.assertEqual(self.index.status(self.archive)[1:], (7, 1))
        self.assertEqual(self.index.find(self.archive, "事务隔离", names_only=True), [])
        self.assertIn("进程调度", self.index.find(self.archive, "调度")[0].excerpt)
        self.assertEqual(self.index.find(self.root, "讲义"), [])

    def test_cancel_preserves_previous_snapshot_and_refresh_removes_stale_files(self):
        first, second = self.archive / "原文.txt", self.archive / "旧文.txt"
        first.write_text("被替换", encoding="utf-8")
        second.write_text("已撤下", encoding="utf-8")
        self.index.refresh(self.archive, lambda: False)
        before = self.index.status(self.archive)

        first.write_text("新的正文片段", encoding="utf-8")
        second.unlink()
        with self.assertRaises(IndexCancelled):
            self.index.refresh(self.archive, iter((False, False, True)).__next__)
        self.assertEqual(self.index.status(self.archive), before)
        self.assertTrue(self.index.find(self.archive, "被替换"))
        self.assertTrue(self.index.find(self.archive, "已撤下"))

        self.index.refresh(self.archive, lambda: False)
        self.assertTrue(self.index.find(self.archive, "新的正文"))
        self.assertEqual(self.index.find(self.archive, "撤下"), [])


class ReleaseUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        for widget in self.app.topLevelWidgets():
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_new_profile_can_choose_archive_then_search_without_wechat(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "资料库"
            archive.mkdir()
            db = root / "data" / "groups.sqlite3"
            with (
                patch.object(desktop, "GROUP_DATABASE", db),
                patch("database.groups.GROUP_DATABASE", db),
                patch.object(desktop, "configured_directory",
                             partial(automatic_archive.configured_directory, project=root)),
                patch.object(desktop, "save_watch_destination",
                             partial(automatic_archive.save_watch_destination, project=root)),
                patch.object(QFileDialog, "getExistingDirectory", return_value=str(archive)),
            ):
                window = desktop.StudyManager()
                self.assertFalse(window.auto_checkbox.isChecked())
                self.assertIn("尚未设置", window.archive_summary.text())
                window.configure_archive_folder()
                self.assertIn(str(archive), window.archive_summary.text())
                self.assertFalse((root / "watch-source.txt").exists())
                save_group("高等数学", archive)
                save_group("程序设计", archive)
                window.groups = desktop.load_groups()
                window.populate()
                window.show()
                window.resize(window.minimumSize())
                self.app.processEvents()
                self.assertGreaterEqual(window.keywords.height(), 105)
                self.assertGreaterEqual(window.save_button.height(), window.save_button.minimumSizeHint().height())
                window.group_filter.setText("程序")
                self.assertTrue(window.group_list.findItems("高等数学", Qt.MatchFlag.MatchExactly)[0].isHidden())
                self.assertFalse(window.group_list.findItems("程序设计", Qt.MatchFlag.MatchExactly)[0].isHidden())
                (archive / "样例.txt").write_text("导数应用专题", encoding="utf-8")
                index = LibrarySearch(root / "index.sqlite3")
                index.refresh(archive, lambda: False)
                dialog = LibrarySearchDialog(window, archive, index)
                dialog.query.setText("导数")
                dialog.restart_query()
                self.assertEqual(dialog.grid.item(0, 0).text(), "样例.txt")
                dialog.scope.setCurrentIndex(1)
                self.assertEqual(dialog.grid.rowCount(), 0)

    def test_directory_settings_create_local_library_and_show_initial_keywords(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archive = root / "英语四级"
            db = root / "data" / "groups.sqlite3"
            errors = []
            visited = []

            def operate():
                dialog = self.app.activeModalWidget()
                if dialog is None:
                    return
                try:
                    if isinstance(dialog, desktop.LibrarySetupDialog):
                        dialog.parent_path.setText(str(root))
                        dialog.name.setText(archive.name)
                        self.assertIn("大学英语", dialog.preview.text())
                        self.assertFalse(archive.exists())
                        visited.append("create")
                        dialog.save()
                    elif dialog.windowTitle() == "目录设置" and not visited:
                        button = next(button for button in dialog.findChildren(QPushButton)
                                      if button.text() == "新建资料库…")
                        QTimer.singleShot(0, button.click)
                    elif dialog.windowTitle() == "资料库关键词":
                        tabs = dialog.findChild(QTabWidget)
                        self.assertIn("四级真题", tabs.widget(0).toPlainText().splitlines())
                        self.assertIn("选词填空", tabs.widget(1).toPlainText().splitlines())
                        visited.append("view")
                        dialog.reject()
                    elif dialog.windowTitle() == "目录设置":
                        view = next(button for button in dialog.findChildren(QPushButton)
                                    if button.text() == "查看关键词…")
                        self.assertTrue(view.isEnabled())
                        if "view" in visited:
                            dialog.reject()
                        else:
                            QTimer.singleShot(0, view.click)
                    else:
                        raise AssertionError(dialog.text() if isinstance(dialog, QMessageBox) else dialog.windowTitle())
                except Exception as error:
                    errors.append(error)
                    dialog.reject()

            with (
                patch.object(desktop, "GROUP_DATABASE", db),
                patch("database.groups.GROUP_DATABASE", db),
                patch.object(desktop, "configured_directory",
                             partial(automatic_archive.configured_directory, project=root)),
                patch.object(desktop, "save_watch_destination",
                             partial(automatic_archive.save_watch_destination, project=root)),
                patch.object(desktop, "create_library", wraps=partial(desktop.create_library, project=root)),
            ):
                window = desktop.StudyManager()
                timer = QTimer()
                timer.timeout.connect(operate)
                timer.start(30)
                window.show_directory_settings()
                timer.stop()
                self.assertFalse(errors, errors)
                self.assertEqual(visited, ["create", "view"])
                self.assertEqual(window.groups, {})
                self.assertFalse((root / "watch-source.txt").exists())
                self.assertTrue(archive.is_dir())
                self.assertIn("四级真题", load_library_keywords(archive, db).filename)
                self.assertIn(str(archive), window.archive_summary.text())

    def test_recent_child_writes_result_to_file_without_console(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, archive = root / "微信文件", root / "学习资料"
            source.mkdir()
            archive.mkdir()
            report = root / "结果.txt"
            with patch("archive_backlog.load_groups", return_value={}):
                self.assertEqual(review_recent(source, archive, report), 0)
            self.assertIn("待确认 0 个", report.read_text(encoding="utf-8"))
            self.assertEqual(review_recent(source, source, report), 1)
            self.assertIn("不能重叠", report.read_text(encoding="utf-8"))
