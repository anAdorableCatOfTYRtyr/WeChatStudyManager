import sqlite3
from contextlib import closing
from pathlib import Path

from config.keyword_library import KEYWORD_PACKS
from core.course_search import initial_keyword_course
from core.keywords import normalized
from database import groups

KEYWORD_TABLE = """
CREATE TABLE IF NOT EXISTS group_keywords (
    group_name TEXT NOT NULL REFERENCES groups(name),
    field TEXT NOT NULL CHECK (field IN ('filename', 'body')),
    position INTEGER NOT NULL,
    keyword TEXT NOT NULL,
    PRIMARY KEY (group_name, field, position)
)
"""


def register_intake(
    name: str, directory: Path, *, new_group: bool, children: tuple[Path, ...] = (),
    keyword_course: str | None = None,
) -> Path:
    name = name.strip()
    if not name or not directory.is_absolute():
        raise ValueError("请输入群名并选择绝对路径。")
    resolved = directory.resolve()
    if children and resolved != directory:
        raise ValueError("自动生成目录须位于所选上级目录内。")
    directory = resolved
    if directory == Path(directory.anchor):
        raise ValueError("请为学习群选择独立子文件夹。")
    defaults = {}
    if new_group:
        course = initial_keyword_course(name, directory.name) if keyword_course is None else keyword_course
        if course:
            defaults = KEYWORD_PACKS[course]
    groups.GROUP_DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(groups.GROUP_DATABASE)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS groups (name TEXT PRIMARY KEY, folder TEXT NOT NULL)"
        )
        existing = dict(connection.execute("SELECT name, folder FROM groups"))
        if new_group and name in existing:
            raise ValueError("这个群已登记，请从左侧列表选择。")
        if not new_group and name not in existing:
            raise ValueError("这个群已被移除，请重新打开界面后再试。")
        for other, folder in existing.items():
            if other == name:
                continue
            path = Path(folder).resolve()
            if directory.is_relative_to(path) or path.is_relative_to(directory):
                raise ValueError(f"该目录与「{other}」的接收目录重叠。")
        planned = set()
        for child in children:
            if not child.parts or child.anchor or ".." in child.parts:
                raise ValueError("无效的子文件夹路径。")
            planned.add(directory / child)
            planned.update(directory / parent for parent in child.parents if parent.parts)
        for folder in (directory, *planned):
            if folder.resolve() != folder or (folder.exists() and not folder.is_dir()):
                raise ValueError(f"无法创建目录，已有文件或重定向路径：{folder}")

        directory.mkdir(exist_ok=True)
        for folder in sorted(planned, key=lambda folder: (len(folder.parts), str(folder))):
            folder.mkdir(exist_ok=True)
        connection.execute(
            "INSERT INTO groups (name, folder) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET folder = excluded.folder",
            (name, str(directory)),
        )
        if defaults:
            connection.execute(KEYWORD_TABLE)
            connection.executemany(
                "INSERT INTO group_keywords VALUES (?, ?, ?, ?)",
                ((name, field, index, term)
                 for field, terms in defaults.items() for index, term in enumerate(terms)),
            )
    return directory


def load_keywords(group: str, field: str = "filename") -> list[str]:
    with closing(sqlite3.connect(f"{groups.GROUP_DATABASE.as_uri()}?mode=ro", uri=True)) as connection:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'group_keywords'"
        ).fetchone()
        if exists is None:
            return []
        return [term for (term,) in connection.execute(
            "SELECT keyword FROM group_keywords WHERE group_name = ? AND field = ? ORDER BY position",
            (group, field),
        )]


def save_keywords(group: str, terms: list[str], field: str = "filename") -> None:
    with closing(sqlite3.connect(groups.GROUP_DATABASE)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM groups WHERE name = ?", (group,)).fetchone() is None:
            raise ValueError("请先登记学习群。")
        connection.execute(KEYWORD_TABLE)
        connection.execute("DELETE FROM group_keywords WHERE group_name = ? AND field = ?", (group, field))
        connection.executemany(
            "INSERT INTO group_keywords VALUES (?, ?, ?, ?)",
            ((group, field, position, term) for position, term in enumerate(terms)),
        )



def append_filename_keywords(group: str, terms: list[str]) -> None:
    with closing(sqlite3.connect(groups.GROUP_DATABASE)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(KEYWORD_TABLE)
        rows = connection.execute(
            "SELECT position, keyword FROM group_keywords WHERE group_name = ? AND field = 'filename'",
            (group,),
        ).fetchall()
        seen = {normalized(word) for _, word in rows}
        position = max((index for index, _ in rows), default=-1) + 1
        for term in terms:
            key = normalized(term)
            if key in seen:
                continue
            connection.execute("INSERT INTO group_keywords VALUES (?, 'filename', ?, ?)", (group, position, term))
            seen.add(key)
            position += 1
