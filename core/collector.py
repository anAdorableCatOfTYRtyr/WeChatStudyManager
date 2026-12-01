import os
import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize

from config.settings import SUPPORTED_EXTENSIONS
from core.file_info import StudyFile


@dataclass(frozen=True)
class FileFilter:
    keyword: str = ""
    extensions: frozenset[str] = SUPPORTED_EXTENSIONS
    modified_since: float | None = None


def scan_files(
    intake_dir: Path, *, on_error: Callable[[OSError], None], filters: FileFilter = FileFilter()
) -> Iterator[Path]:
    """Yield supported regular files recursively without opening their contents."""
    for file in scan_file_info(intake_dir, on_error=on_error, filters=filters):
        yield file.path


def scan_file_info(
    intake_dir: Path, *, on_error: Callable[[OSError], None], filters: FileFilter = FileFilter()
) -> Iterator[StudyFile]:
    """Yield paths and metadata from the directory scan."""
    keyword = normalize("NFC", filters.keyword).casefold()
    extensions = SUPPORTED_EXTENSIONS & filters.extensions
    pending = [intake_dir]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                children = sorted(entries, key=lambda entry: entry.name.casefold())
        except OSError as error:
            on_error(error)
            continue

        subdirectories = []
        for entry in children:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as error:
                on_error(error)
                continue

            # Skip symlinks and Windows junctions and other reparse points.
            if stat.S_ISLNK(info.st_mode) or (
                getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                continue

            path = Path(entry.path)
            if stat.S_ISDIR(info.st_mode):
                subdirectories.append(path)
            elif (
                stat.S_ISREG(info.st_mode)
                and path.suffix.lower() in extensions
                and (not keyword or keyword in normalize("NFC", path.name).casefold())
                and (filters.modified_since is None or info.st_mtime >= filters.modified_since)
            ):
                yield StudyFile.from_stat(path, info)
        pending.extend(reversed(subdirectories))
