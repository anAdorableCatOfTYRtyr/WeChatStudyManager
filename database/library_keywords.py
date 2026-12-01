import json
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass

from config.keyword_library import KEYWORD_PACKS


@dataclass(frozen=True)
class LibraryKeywords:
    course: str
    filename: tuple[str, ...]
    body: tuple[str, ...]

    @classmethod
    def from_course(cls, course):
        if course not in KEYWORD_PACKS:
            raise ValueError(f"找不到对应的关键词词库 · {course}")
        pack = KEYWORD_PACKS[course]
        return cls(course, pack.get("filename", ()), pack.get("body", ()))


def load_library_keywords(destination, database):
    if not database.is_file():
        return None
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_keyword_packs'",
        ).fetchone():
            return None
        row = connection.execute(
            "SELECT document FROM library_keyword_packs WHERE root=?",
            (os.path.normcase(str(destination)),),
        ).fetchone()
    if row is None:
        return None
    data = json.loads(row[0])
    return LibraryKeywords(data["course"], tuple(data["filename"]), tuple(data["body"]))


def save_library_keywords(destination, database, keywords):
    if keywords is None and not database.is_file():
        return
    database.parent.mkdir(parents=True, exist_ok=True)
    root = os.path.normcase(str(destination))
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS library_keyword_packs (root TEXT PRIMARY KEY, document TEXT NOT NULL)",
        )
        if keywords is None:
            connection.execute("DELETE FROM library_keyword_packs WHERE root=?", (root,))
        else:
            connection.execute(
                "INSERT INTO library_keyword_packs VALUES (?, ?) ON CONFLICT(root) DO UPDATE SET document=excluded.document",
                (root, json.dumps(asdict(keywords), ensure_ascii=False)),
            )
