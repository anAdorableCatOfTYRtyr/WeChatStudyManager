from dataclasses import dataclass
from os import stat_result
from pathlib import Path


@dataclass(frozen=True)
class StudyFile:
    path: Path
    size_bytes: int
    modified_at: float

    @property
    def extension(self) -> str:
        return self.path.suffix.lower()

    @classmethod
    def from_stat(cls, path: Path, info: stat_result) -> "StudyFile":
        return cls(path, info.st_size, info.st_mtime)
