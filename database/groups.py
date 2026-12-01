import sqlite3
from contextlib import closing
from pathlib import Path

from config.settings import GROUP_DATABASE


GROUP_STATES = {"active": "已启用", "paused": "已暂停", "removed": "已移除"}


def save_group(name: str, directory: Path) -> None:
    GROUP_DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(GROUP_DATABASE)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS groups (name TEXT PRIMARY KEY, folder TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO groups (name, folder) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET folder = excluded.folder",
            (name, str(directory)),
        )


def load_group_states(database=None) -> dict[str, tuple[Path, str]]:
    database = GROUP_DATABASE if database is None else database
    try:
        database.stat()
    except FileNotFoundError:
        return {}

    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        connection.execute("BEGIN")
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'groups'"
        ).fetchone()
        if table is None:
            return {}
        has_states = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='group_states'",
        ).fetchone()
        rows = connection.execute(
            """SELECT groups.name, folder, COALESCE(state,'active') FROM groups
               LEFT JOIN group_states ON groups.name=group_states.name ORDER BY groups.name"""
            if has_states else "SELECT name, folder, 'active' FROM groups ORDER BY name"
        )
        return {name: (Path(folder), state) for name, folder, state in rows}


def load_groups(*, include_inactive=False) -> dict[str, Path]:
    return {name: folder for name, (folder, state) in load_group_states().items()
            if include_inactive or state == "active"}


def set_group_state(name, state):
    if state not in GROUP_STATES or name not in load_group_states():
        raise ValueError(f"找不到登记的学习群或状态无效 · {name}")
    with closing(sqlite3.connect(GROUP_DATABASE)) as connection, connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("""CREATE TABLE IF NOT EXISTS group_states (
            name TEXT PRIMARY KEY REFERENCES groups(name),
            state TEXT NOT NULL CHECK (state IN ('active','paused','removed')))""")
        connection.execute("""INSERT INTO group_states VALUES (?,?)
                            ON CONFLICT(name) DO UPDATE SET state=excluded.state""", (name, state))
