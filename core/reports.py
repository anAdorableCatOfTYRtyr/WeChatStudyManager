import csv
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from unicodedata import normalize

from config.settings import REPORTS_DIR


@dataclass(frozen=True)
class ReportRow:
    group: str
    directory: Path
    relative_path: Path
    size_bytes: int
    modified_at: float
    detected_format: str | None = None
    format_status: str = ""


def spreadsheet_text(value: str) -> str:
    """Keep cells that resemble spreadsheet formulas as text."""
    normalized = normalize("NFKC", value)
    if normalized.startswith(("\t", "\r", "\n")) or normalized.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_report(rows: Iterable[ReportRow], *, include_formats: bool = False) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output = NamedTemporaryFile(
        mode="w", encoding="utf-8-sig", newline="", dir=REPORTS_DIR,
        prefix=f"扫描清单_{timestamp}_", suffix=".csv", delete=False,
    )
    path = Path(output.name)
    try:
        with output:
            writer = csv.writer(output)
            header = ("微信群", "扫描目录", "相对路径", "文件类型", "大小（字节）", "修改时间（本地）")
            if include_formats:
                header += ("识别格式", "核验结果")
            writer.writerow(header)
            for row in rows:
                try:
                    modified_at = datetime.fromtimestamp(row.modified_at).isoformat(sep=" ", timespec="seconds")
                except (OSError, OverflowError, ValueError):
                    modified_at = ""
                cells = (
                    spreadsheet_text(row.group),
                    spreadsheet_text(str(row.directory)),
                    spreadsheet_text(str(row.relative_path)),
                    row.relative_path.suffix.lower(),
                    row.size_bytes,
                    modified_at,
                )
                if include_formats:
                    cells += (row.detected_format or "", row.format_status)
                writer.writerow(cells)
    except BaseException:
        with suppress(OSError):
            path.unlink(missing_ok=True)
        raise
    return path
