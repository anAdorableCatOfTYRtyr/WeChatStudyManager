import os
import unittest
from datetime import date, datetime
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core.parser import extract_body_sample
from database.library_search import LibrarySearch


def write_pdf(path, text):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for number in range(9):
        page = writer.add_blank_page(200, 100)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        contents = DecodedStreamObject()
        value = text if number == 8 else f"Page {number + 1}"
        contents.set_data(f"BT /F1 12 Tf 16 35 Td ({value}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = contents
    with path.open("wb") as output:
        writer.write(output)


class DocumentFormatsTests(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name).resolve()
        self.archive = self.root / "大学英语"
        self.archive.mkdir()
        self.index = LibrarySearch(self.root / "索引.sqlite3")

    def test_five_formats_and_text_beyond_classification_sample_are_searchable(self):
        from docx import Document
        from openpyxl import Workbook
        from pptx import Presentation
        from pptx.util import Inches

        marker = "CET4 Passage Marker"
        write_pdf(self.archive / "打印资料.pdf", marker)
        word = Document()
        for _ in range(250):
            word.add_paragraph("正文")
        word.add_paragraph(marker)
        word.save(self.archive / "课程笔记.docx")
        slides = Presentation()
        for number in range(17):
            slide = slides.slides.add_slide(slides.slide_layouts[6])
            slide.shapes.add_textbox(Inches(0), Inches(0), Inches(4), Inches(1)).text = (
                marker if number == 16 else "听力"
            )
        slides.save(self.archive / "课程课件.pptx")
        excel = Workbook()
        excel.active["A130"] = marker
        excel.save(self.archive / "词汇.xlsx")
        excel.close()
        (self.archive / "笔记.txt").write_text(marker, encoding="utf-16")
        (self.archive / "损坏.pdf").write_bytes(b"%PDF-broken")

        for path in self.archive.iterdir():
            if path.suffix != ".txt" and path.name != "损坏.pdf":
                self.assertNotIn(marker, extract_body_sample(path))
        self.index.refresh(self.archive, lambda: False)
        hits = self.index.find(self.archive, marker)
        self.assertEqual({Path(hit.relative).suffix for hit in hits}, {".pdf", ".docx", ".pptx", ".xlsx", ".txt"})
        self.assertEqual(self.index.find(self.archive, "损坏", names_only=True)[0].relative, "损坏.pdf")

    def test_search_date_range_includes_end_day(self):
        first = self.archive / "上月四级.txt"
        second = self.archive / "本月四级.txt"
        for path, day in ((first, datetime(2026, 10, 31, 23, 59)), (second, datetime(2026, 11, 1, 23, 59))):
            path.write_text("四级模拟", encoding="utf-8")
            os.utime(path, (day.timestamp(), day.timestamp()))
        self.index.refresh(self.archive, lambda: False)
        self.assertEqual([hit.relative for hit in self.index.find(
            self.archive, "四级", since=date(2026, 11, 1), until=date(2026, 11, 1)
        )], [second.name])

    def test_ocr_adapter_connects_image_and_scanned_pdf_to_search(self):
        from PIL import Image

        image = Image.new("RGB", (320, 120), "white")
        image.save(self.archive / "截图.png")
        image.save(self.archive / "扫描件.pdf")
        with patch("core.parser.ocr_executable", return_value=None):
            self.index.refresh(self.archive, lambda: False)
            self.assertEqual(self.index.find(self.archive, "传统识别验收"), [])
        result = CompletedProcess([], 0, "传统识别验收".encode(), b"")
        with (
            patch("core.parser.ocr_executable", return_value="C:/test/tesseract.exe"),
            patch("database.library_search.ocr_executable", return_value="C:/test/tesseract.exe"),
            patch("core.parser.subprocess.run", return_value=result) as ocr,
        ):
            self.index.refresh(self.archive, lambda: False)
        self.assertEqual({hit.relative for hit in self.index.find(self.archive, "传统识别验收")}, {"截图.png", "扫描件.pdf"})
        self.assertEqual(ocr.call_count, 2)
        for call in ocr.call_args_list:
            self.assertIn("--oem", call.args[0])
            self.assertEqual(call.args[0][call.args[0].index("--oem") + 1], "0")
            self.assertEqual(call.kwargs["timeout"], 20)
