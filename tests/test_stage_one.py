import contextlib
import csv
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import main
from core import reports
from core.collector import FileFilter, scan_file_info
from core.file_format import detect_format, expected_format
from database import groups


class StageOneTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_signatures_and_text(self):
        for name, data, kind in (
            ("renamed.docx", b"%PDF-1.7\n", "PDF"),
            ("image.png", b"\x89PNG\r\n\x1a\n", "PNG"),
            ("image.jpg", b"\xff\xd8\xff\xe0", "JPEG"),
            ("utf8.txt", "高数\n".encode(), "TXT"),
            ("gb.txt", "高数\n".encode("gb18030"), "TXT"),
            ("utf16.txt", "高数\n".encode("utf-16"), "TXT"),
            ("boundary.txt", b"a" * 4095 + "课".encode(), "TXT"),
            ("binary.txt", b"\x00\x01\x02", None),
            ("broken.xlsx", b"PK\x03\x04broken", None),
            ("empty.txt", b"", None),
        ):
            with self.subTest(name=name):
                path = self.root / name
                path.write_bytes(data)
                self.assertEqual(detect_format(path), kind)
                self.assertEqual(path.read_bytes(), data)
        self.assertEqual(expected_format(".jpg"), expected_format(".jpeg"))

    def test_office_structure(self):
        for extension, part, mime, kind in (
            ("docx", "word/document.xml", "openxmlformats-officedocument.wordprocessingml.document.main+xml", "DOCX"),
            ("pptx", "ppt/presentation.xml", "openxmlformats-officedocument.presentationml.presentation.main+xml", "PPTX"),
            ("xlsx", "xl/workbook.xml", "openxmlformats-officedocument.spreadsheetml.sheet.main+xml", "XLSX"),
            ("zip", "other.xml", "xml", "ZIP"),
            ("docm", "word/document.xml", "ms-word.document.macroEnabled.main+xml", "ZIP"),
            ("dotx", "word/document.xml", "openxmlformats-officedocument.wordprocessingml.template.main+xml", "ZIP"),
        ):
            with self.subTest(extension=extension):
                path = self.root / f"sample.{extension}"
                with ZipFile(path, "w") as archive:
                    archive.writestr("[Content_Types].xml", (
                        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                        f'<Override PartName="/{part}" ContentType="application/vnd.{mime}"/>'
                        '</Types>'
                    ))
                    for name in ("_rels/.rels", part):
                        archive.writestr(name, "<sample />")
                self.assertEqual(detect_format(path), kind)

    def test_corrupt_office_manifest_is_unidentified(self):
        path = self.root / "corrupt.docx"
        manifest_name = "[Content_Types].xml"
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr(manifest_name, "<Types />")
            archive.writestr("_rels/.rels", "<Relationships />")
            archive.writestr("word/document.xml", "<document />")
        data = bytearray(path.read_bytes())
        # The first entry has a 30-byte local header, filename and no extra data.
        data[30 + len(manifest_name)] = 0xFF
        path.write_bytes(data)
        self.assertIsNone(detect_format(path))

    def test_scan_metadata_filter_and_read_error(self):
        nested = self.root / "资料"
        nested.mkdir()
        path = nested / "课程.PDF"
        path.write_bytes(b"%PDF-1.7")
        (nested / "其他.zip").touch()
        errors = []
        file, = scan_file_info(self.root, on_error=errors.append, filters=FileFilter(keyword="课程"))
        self.assertEqual((file.path, file.size_bytes, file.modified_at, file.extension),
                         (path, 8, path.stat().st_mtime, ".pdf"))
        with patch("core.collector.os.scandir", side_effect=PermissionError("denied")):
            self.assertEqual(list(scan_file_info(nested, on_error=errors.append)), [])
        self.assertIsInstance(errors[0], PermissionError)

    def test_group_scan_reports_mismatch_and_continues(self):
        (self.root / "正常.PDF").write_bytes(b"%PDF-1.7")
        (self.root / "改名.docx").write_bytes(b"%PDF-1.7")
        (self.root / "空白.txt").touch()
        (self.root / "不可读.pdf").touch()
        from ui import terminal
        original = terminal.detect_format

        def detect(path):
            if path.name == "不可读.pdf":
                raise PermissionError(path)
            return original(path)

        output, errors = io.StringIO(), io.StringIO()
        with patch.object(groups, "GROUP_DATABASE", self.root / "index.sqlite3"):
            groups.save_group("学习群", self.root)
            with patch.object(sys, "argv", ["main.py", "--group", "学习群", "--verify-formats"]):
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    with patch.object(terminal, "detect_format", side_effect=detect):
                        self.assertEqual(main.main(), 1)
        self.assertIn("格式不符：改名.docx", output.getvalue())
        self.assertIn("1 份一致，1 份不符，1 份无法识别，1 份无法读取", output.getvalue())
        self.assertIn("不可读.pdf", errors.getvalue())

    def test_verified_report_preserves_results_and_plain_report_columns(self):
        (self.root / "正常.pdf").write_bytes(b"%PDF-1.7")
        (self.root / "改名.docx").write_bytes(b"%PDF-1.7")
        (self.root / "空白.txt").touch()
        output_folder = self.root / "reports"
        for flags in ([], ["--verify-formats"]):
            with self.subTest(flags=flags):
                previous = set(output_folder.glob("*.csv"))
                argv = ["main.py", "--intake", str(self.root), "--export-csv", *flags]
                with patch.object(reports, "REPORTS_DIR", output_folder), patch.object(sys, "argv", argv):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(main.main(), 0)
                report, = set(output_folder.glob("*.csv")) - previous
                with report.open(encoding="utf-8-sig", newline="") as file:
                    rows = {row["相对路径"]: row for row in csv.DictReader(file)}
                self.assertEqual(set(rows), {"正常.pdf", "改名.docx", "空白.txt"})
                if flags:
                    self.assertEqual(rows["正常.pdf"]["核验结果"], "一致")
                    self.assertEqual(rows["改名.docx"]["识别格式"], "PDF")
                    self.assertEqual(rows["改名.docx"]["核验结果"], "不符")
                    self.assertEqual(rows["空白.txt"]["核验结果"], "无法识别")
                else:
                    self.assertEqual(len(rows["正常.pdf"]), 6)

    def test_batch_scan_continues_past_missing_group(self):
        (self.root / "正常.pdf").write_bytes(b"%PDF-1.7")
        output_folder = self.root / "reports"
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(groups, "GROUP_DATABASE", self.root / "index.sqlite3"):
            groups.save_group("A群", self.root / "已失效")
            groups.save_group("B群", self.root)
            with patch.object(reports, "REPORTS_DIR", output_folder):
                with patch.object(sys, "argv", ["main.py", "--all-groups", "--export-csv"]):
                    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                        self.assertEqual(main.main(), 1)
        self.assertIn("正常.pdf", output.getvalue())
        self.assertIn("成功 1 个，失败 1 个", output.getvalue())
        self.assertIn("已失效", errors.getvalue())
        self.assertFalse(output_folder.exists())
