from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from config.settings import PROJECT_ROOT
from core.collector import scan_files
from core.file_format import detect_format, expected_format


IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})
BODY_EXTENSIONS = frozenset({".pdf", ".docx", ".pptx", ".xlsx", ".txt"}) | IMAGE_EXTENSIONS
MAX_OFFICE_EXPANDED = 160 * 1024 * 1024
INDEX_TEXT_LIMIT = 1_000_000


def join_text(parts, separator, limit=None):
    if limit is None:
        return separator.join(parts)
    result = []
    for text in parts:
        if result:
            result.append(separator[:limit])
            limit -= len(result[-1])
        result.append(text[:limit])
        limit -= len(result[-1])
        if not limit:
            break
    return "".join(result)


def ocr_executable():
    configured = os.environ.get("WSM_TESSERACT", "").strip()
    if configured:
        path = Path(configured).expanduser()
        return str(path) if path.is_absolute() and path.is_file() else None
    return shutil.which("tesseract")


def ocr_languages():
    return os.environ.get("WSM_OCR_LANG", "").strip() or "chi_sim+eng"


def image_text(path, languages):
    executable = ocr_executable()
    if executable is None:
        raise RuntimeError("未找到支持传统识别模式的本地 Tesseract。")
    from PIL import Image

    with Image.open(path) as photo:
        if photo.width * photo.height > 20_000_000:
            raise ValueError("图片像素超过 OCR 上限。")
    result = subprocess.run(
        [executable, str(path), "stdout", "--oem", "0", "-l", languages],
        capture_output=True, timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip() or "本地 OCR 失败。")
    return result.stdout.decode("utf-8", errors="replace")


def scanned_pdf_text(path, languages):
    from pypdf import PdfReader

    snippets = []
    with path.open("rb") as source:
        for page in islice(PdfReader(source).pages, 3):
            image = next(iter(page.images), None)
            if image is None or len(image.data) > 16 * 1024 * 1024:
                continue
            with NamedTemporaryFile(suffix=".png", delete=False) as temporary:
                output = Path(temporary.name)
            try:
                if image.image.width * image.image.height > 20_000_000:
                    continue
                image.image.save(output, format="PNG")
                snippets.append(image_text(output, languages))
            finally:
                output.unlink(missing_ok=True)
    return "\n\n".join(snippets)


def extract_text(path: Path, kind: str, languages: str, *, sample: bool = False, for_index=False) -> str:
    text_limit = INDEX_TEXT_LIMIT if for_index else 60_000 if sample else None
    if kind == "TXT":
        data = path.read_bytes()
        for encoding in ("utf-32", "utf-16", "utf-8-sig", "gb18030"):
            if encoding == "utf-32" and not data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
                continue
            if encoding == "utf-16" and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            try:
                return data.decode(encoding)[:text_limit]
            except UnicodeError:
                continue
        raise ValueError("无法解码文本")
    if kind == "PDF":
        from pypdf import PdfReader

        page_limit = 200 if for_index else 8 if sample else None
        with path.open("rb") as file:
            pages = PdfReader(file).pages
            text = join_text((page.extract_text() or "" for page in islice(pages, page_limit)), "\n\n", text_limit)
        return text if text.strip() or not ocr_executable() else scanned_pdf_text(path, languages)
    if kind == "DOCX":
        from docx import Document

        document = Document(path)
        def lines():
            for paragraph in islice(document.paragraphs, 240 if sample else None):
                yield paragraph.text
            for table in islice(document.tables, 8 if sample else None):
                for row in islice(table.rows, 40 if sample else None):
                    yield "\t".join(cell.text for cell in row.cells)

        return join_text(lines(), "\n", text_limit)
    if kind == "PPTX":
        from pptx import Presentation

        def shape_text(shapes):
            for shape in shapes:
                if hasattr(shape, "shapes"):
                    yield from shape_text(shape.shapes)
                elif shape.has_text_frame:
                    yield shape.text
                elif shape.has_table:
                    for row in shape.table.rows:
                        yield "\t".join(cell.text for cell in row.cells)

        slides = Presentation(path).slides
        slide_limit = 240 if for_index else 16 if sample else None
        return join_text(("\n".join(shape_text(slide.shapes)) for slide in islice(slides, slide_limit)),
                         "\n\n", text_limit)
    if kind == "XLSX":
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            def lines():
                for sheet in islice(workbook.worksheets, 32 if for_index else 4 if sample else None):
                    yield sheet.title
                    max_row = 10000 if for_index else 120 if sample else None
                    max_col = 128 if for_index else 40 if sample else None
                    if sheet.max_row is not None and max_row is not None:
                        max_row = min(sheet.max_row, max_row)
                    if sheet.max_column is not None and max_col is not None:
                        max_col = min(sheet.max_column, max_col)
                    for row in sheet.iter_rows(values_only=True, max_row=max_row, max_col=max_col):
                        if any(value is not None for value in row):
                            yield "\t".join("" if value is None else str(value) for value in row)

            return join_text(lines(), "\n", text_limit)
        finally:
            workbook.close()

    if kind in {"PNG", "JPEG"}:
        return image_text(path, languages)
    raise ValueError("不支持此格式的正文提取。")


def extract_body_sample(path: Path, *, for_index=False) -> str:
    """Read a limited sample locally for classification, without exporting text."""
    suffix = path.suffix.lower()
    if suffix not in BODY_EXTENSIONS:
        raise ValueError("正文匹配支持 PDF、DOCX、PPTX、XLSX、TXT 和已配置 OCR 的图片。")
    size = path.stat().st_size
    if size > 32 * 1024 * 1024:
        raise ValueError("文件超过正文预读上限（32 MB）。")
    if suffix == ".txt" and size == 0:
        return ""
    kind = detect_format(path)
    if kind != expected_format(suffix):
        raise ValueError("文件特征与扩展名不一致或无法识别。")
    if suffix in {".docx", ".pptx", ".xlsx"}:
        with ZipFile(path) as archive:
            parts = archive.infolist()
            if len(parts) > 10_000 or sum(part.file_size for part in parts) > MAX_OFFICE_EXPANDED:
                raise ValueError("Office 文件的展开体积或内部文件数超过预读上限。")
    limit = INDEX_TEXT_LIMIT if for_index else 60_000
    return extract_text(path, kind, ocr_languages(), sample=not for_index, for_index=for_index)[:limit]


def main() -> int:
    parser = argparse.ArgumentParser(description="本地提取资料正文，保存为 UTF-8 JSONL。")
    parser.add_argument("directory", type=Path, help="待解析目录")
    parser.add_argument("--ocr-lang", default=ocr_languages(), help="Tesseract 传统识别模式使用的语言")
    args = parser.parse_args()
    root = args.directory.expanduser().absolute()
    if not root.is_dir():
        parser.error("待解析目录不存在或不是文件夹。")
    destination = PROJECT_ROOT / "data" / "extracted"
    destination.mkdir(parents=True, exist_ok=True)
    counts = {"ok": 0, "empty": 0, "error": 0}
    scan_errors = []

    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=destination, prefix="texts_", suffix=".jsonl", delete=False,
    ) as output:
        for path in scan_files(root, on_error=scan_errors.append):
            record = {"source": str(path), "format": None, "text": ""}
            try:
                kind = detect_format(path)
                record["format"] = kind
                if kind != expected_format(path.suffix.lower()):
                    raise ValueError("文件特征与扩展名不一致或无法识别")
                record["text"] = extract_text(path, kind, args.ocr_lang)
                status = "ok" if record["text"].strip() else "empty"
            except Exception as error:
                # A malformed document or missing backend must not stop the batch.
                status = "error"
                record["error"] = f"{type(error).__name__}: {error}"
            record["status"] = status
            counts[status] += 1
            output.write(json.dumps(record, ensure_ascii=False).encode("utf-8", errors="replace").decode("utf-8") + "\n")
    for error in scan_errors:
        print(f"扫描错误：{error}", file=sys.stderr)
    print(f"提取成功 {counts['ok']}，正文为空 {counts['empty']}，失败 {counts['error']}。")
    print(f"本地文本清单：{output.name}")
    return int(bool(counts["error"] or scan_errors))


if __name__ == "__main__":
    sys.exit(main())

