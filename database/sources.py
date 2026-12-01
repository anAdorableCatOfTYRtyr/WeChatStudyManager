import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize

from archive_backlog import SUPPORTED
from core.automatic_archive import configured_directory, existing_directory
from core.subcategory import safe_folder
from database.groups import load_groups


LOCAL_ORIGIN = "本地来源"
MODES = {"manual": "手动导入", "review": "进入待确认", "auto": "按规则自动归档"}


def overlaps(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


@dataclass(frozen=True)
class Source:
    name: str
    root: Path
    group: str = ""
    mode: str = "review"
    extensions: tuple = ()
    keywords: tuple = ()
    recursive: bool = False
    keep_tree: bool = False
    enabled: bool = True
    target: str = ""

    def target_folder(self, destination):
        return safe_folder(destination, "" if self.target == "." else self.target)

    def accepts(self, path):
        filename = normalize("NFKC", path.name).casefold()
        return path.suffix.lower() in (self.extensions or SUPPORTED) and (
            not self.keywords or any(normalize("NFKC", word).casefold() in filename for word in self.keywords)
        )


class SourceStore:
    def __init__(self, database):
        self.database = database

    def list(self):
        if not self.database.is_file():
            return []
        with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_sources'").fetchone():
                return []
            return [self.decode(row) for row in db.execute(
                "SELECT name, root, settings FROM local_sources ORDER BY name COLLATE NOCASE",
            )]

    @staticmethod
    def decode(row):
        name, root, raw = row
        settings = json.loads(raw)
        if not isinstance(settings, dict):
            raise ValueError(f"资料来源设置格式无效 · {name}")
        settings["extensions"] = tuple(settings.get("extensions", ()))
        settings["keywords"] = tuple(settings.get("keywords", ()))
        return Source(name, Path(root), **settings)

    def get(self, name):
        for source in self.list():
            if source.name.casefold() == name.casefold():
                return source
        raise ValueError(f"找不到资料来源 · {name}")

    def set_enabled(self, name, enabled):
        source = self.get(name)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""UPDATE local_sources SET settings=json_set(settings,'$.enabled',json(?))
                           WHERE name=?""", ("true" if enabled else "false", source.name))

    def save(self, source, destination):
        from dataclasses import asdict

        name = source.name.strip()
        root = existing_directory(source.root.expanduser())
        if not name or "\n" in name or source.mode not in MODES:
            raise ValueError("请填写来源名称并选择有效的处理方式。")
        if overlaps(root, destination):
            raise ValueError("来源目录与资料库不能重叠。")
        try:
            wechat = configured_directory("watch-source.txt")
        except (OSError, ValueError):
            wechat = None
        if wechat is not None and overlaps(root, wechat):
            raise ValueError("该来源与已配置的微信下载目录重叠。")
        group = source.group.strip()
        target = source.target.strip()
        words = tuple(dict.fromkeys(word.strip() for word in source.keywords if word.strip()))
        if group and target:
            raise ValueError("请在预设课程和指定归档目录中选择一种去向。")
        if group:
            folder = load_groups().get(group)
            if not folder or not folder.is_dir() or folder.resolve() == destination or not folder.resolve().is_relative_to(destination):
                raise ValueError("请选择资料库下已登记的课程目录。")
        elif target:
            folder = safe_folder(destination, "" if target == "." else target)
            target = folder.relative_to(destination).as_posix()
        elif source.keep_tree or source.mode == "auto" and not words:
            raise ValueError("保留目录结构需要指定归档目录或课程。自动归档也可使用文件名筛选词匹配课程。")
        types = tuple(dict.fromkeys("." + value.strip().lstrip(".").lower() for value in source.extensions if value.strip()))
        if set(types) - SUPPORTED:
            raise ValueError("文件类型不受支持 · " + "、".join(sorted(set(types) - SUPPORTED)))
        data = asdict(source)
        del data["name"], data["root"]
        data.update(group=group, target=target, extensions=types, keywords=words,
                    recursive=source.recursive or source.keep_tree)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS local_sources (
                name TEXT PRIMARY KEY COLLATE NOCASE, root TEXT NOT NULL, settings TEXT NOT NULL)""")
            db.execute("BEGIN IMMEDIATE")
            for other_name, other_root in db.execute("SELECT name,root FROM local_sources"):
                if other_name.casefold() != name.casefold() and overlaps(root, Path(other_root)):
                    raise ValueError(f"目录与已有来源「{other_name}」重叠。")
            db.execute("""INSERT INTO local_sources VALUES (?,?,?)
                ON CONFLICT(name) DO UPDATE SET root=excluded.root, settings=excluded.settings""",
                       (name, str(root), json.dumps(data, ensure_ascii=False)))
        return Source(name, root, **data)
