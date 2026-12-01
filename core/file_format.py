from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE, getincrementaldecoder
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError


SAMPLE_SIZE = 4096
MAX_CONTENT_TYPES_SIZE = 1024 * 1024
CONTENT_TYPES_TAG = "{http://schemas.openxmlformats.org/package/2006/content-types}"
OFFICE_PARTS = {
    "DOCX": ("word/document.xml", "wordprocessingml.document.main+xml"),
    "PPTX": ("ppt/presentation.xml", "presentationml.presentation.main+xml"),
    "XLSX": ("xl/workbook.xml", "spreadsheetml.sheet.main+xml"),
}
OFFICE_TYPE_PREFIX = "application/vnd.openxmlformats-officedocument."


def detect_office_format(archive: ZipFile) -> str:
    names = set(archive.namelist())
    matches = [(kind, part, mime) for kind, (part, mime) in OFFICE_PARTS.items() if part in names]
    if len(matches) != 1 or not {"[Content_Types].xml", "_rels/.rels"} <= names:
        return "ZIP"

    with archive.open("[Content_Types].xml") as manifest:
        data = manifest.read(MAX_CONTENT_TYPES_SIZE + 1)
    if len(data) > MAX_CONTENT_TYPES_SIZE:
        return "ZIP"
    try:
        types = ElementTree.fromstring(data)
    except (ElementTree.ParseError, LookupError, ValueError):
        return "ZIP"
    if types.tag != CONTENT_TYPES_TAG + "Types":
        return "ZIP"

    kind, part, mime = matches[0]
    declarations = [
        node.get("ContentType") for node in types.findall(CONTENT_TYPES_TAG + "Override")
        if node.get("PartName") == "/" + part
    ]
    return kind if declarations == [OFFICE_TYPE_PREFIX + mime] else "ZIP"


def detect_format(path: Path) -> str | None:
    """Recognize a signature, Office package structure, or bounded text sample."""
    with path.open("rb") as file:
        data = file.read(SAMPLE_SIZE + 1)
        if data.startswith(b"%PDF-"):
            return "PDF"
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "PNG"
        if data.startswith(b"\xff\xd8\xff"):
            return "JPEG"
        if data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            try:
                with ZipFile(file) as archive:
                    return detect_office_format(archive)
            except (BadZipFile, DecompressionError, EOFError, RuntimeError, UnicodeError):
                return None

    if data.startswith((BOM_UTF32_BE, BOM_UTF32_LE)):
        encodings = ("utf-32",)
    elif data.startswith((BOM_UTF16_BE, BOM_UTF16_LE)):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            sample = getincrementaldecoder(encoding)().decode(
                data[:SAMPLE_SIZE], final=len(data) <= SAMPLE_SIZE,
            )
        except UnicodeError:
            continue
        if sample and all(char.isprintable() or char in "\t\r\n\f" for char in sample):
            return "TXT"
    return None


def expected_format(extension: str) -> str:
    return "JPEG" if extension in {".jpg", ".jpeg"} else extension.lstrip(".").upper()
