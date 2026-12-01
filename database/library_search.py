import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unicodedata import normalize

from archive_backlog import SUPPORTED
from core.automatic_archive import stable_reader
from core.library_reclassify import document_sample, safe_file
from core.parser import BODY_EXTENSIONS, IMAGE_EXTENSIONS, ocr_executable, ocr_languages
from database.groups import load_groups
from database.subcategory import RouteStore
from watch_downloads import is_unchanged, snapshot


SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    relative TEXT UNIQUE NOT NULL,
    size INTEGER NOT NULL,
    modified_ns INTEGER NOT NULL,
    readable INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS scan (
    id INTEGER PRIMARY KEY CHECK(id=1),
    root TEXT NOT NULL,
    finished TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS search_text
USING fts5(location, body, tokenize='trigram');
CREATE TABLE IF NOT EXISTS index_profile (
    id INTEGER PRIMARY KEY CHECK(id=1), parser TEXT NOT NULL
);
"""


class IndexCancelled(Exception):
    pass


@dataclass(frozen=True)
class SearchHit:
    relative: str
    excerpt: str


def search_form(text):
    # PDF text extraction can return isolated UTF-16 surrogate code points.
    safe = text.encode("utf-8", errors="replace").decode("utf-8").replace("\x00", " ")
    return " ".join(normalize("NFKC", safe).casefold().split())


class LibrarySearch:
    def __init__(self, database):
        self.database = Path(database)

    def read(self):
        return closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True))

    def status(self, root):
        if not self.database.is_file():
            return None
        with self.read() as connection:
            row = connection.execute(
                """SELECT finished, (SELECT count(*) FROM files),
                          (SELECT count(*) FROM files WHERE readable<=0)
                   FROM scan WHERE id=1 AND root=?""", (str(root),),
            ).fetchone()
        return row

    def refresh(self, root, cancelled, progress=lambda done, total: None):
        if root.resolve(strict=True) != root:
            raise OSError("资料库目录已重定向，请重新选择。")
        paths = {path: sig for path, sig in snapshot(root).items() if path.suffix.lower() in SUPPORTED}
        if not root.is_dir():
            raise OSError("资料库目录不可用。")
        if cancelled():
            raise IndexCancelled
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute("SELECT root FROM scan WHERE id=1").fetchone()
            engine = ocr_executable()
            profile = f"3|{engine}|{ocr_languages() if engine else ''}"
            preference = connection.execute("SELECT parser FROM index_profile WHERE id=1").fetchone()
            if previous != (str(root),) or preference != (profile,):
                connection.execute("DELETE FROM search_text")
                connection.execute("DELETE FROM files")
            known = {
                relative: (id_, size, modified_ns, readable)
                for id_, relative, size, modified_ns, readable in connection.execute(
                    "SELECT id,relative,size,modified_ns,readable FROM files"
                )
            }
            for count, (path, signature) in enumerate(paths.items(), 1):
                if cancelled():
                    raise IndexCancelled
                relative = path.relative_to(root).as_posix()
                old = known.pop(relative, None)
                if old is None or old[1:3] != signature or not old[3]:
                    self.remove(connection, old)
                    self.index_file(connection, root, path, relative, signature)
                if count % 20 == 0 or count == len(paths):
                    progress(count, len(paths))
            for old in known.values():
                self.remove(connection, old)
            if cancelled():
                raise IndexCancelled
            connection.execute(
                "INSERT OR REPLACE INTO scan VALUES (1,?,datetime('now','localtime'))", (str(root),),
            )
            connection.execute("INSERT OR REPLACE INTO index_profile VALUES (1,?)", (profile,))

    @staticmethod
    def remove(connection, row):
        if row is not None:
            connection.execute("DELETE FROM search_text WHERE rowid=?", (row[0],))
            connection.execute("DELETE FROM files WHERE id=?", (row[0],))

    @staticmethod
    def index_file(connection, root, path, relative, signature):
        body, readable = "", True
        try:
            safe_file(root, path)
            if not is_unchanged(path, signature):
                return
            suffix = path.suffix.lower()
            if suffix in BODY_EXTENSIONS and (suffix not in IMAGE_EXTENSIONS or ocr_executable()):
                with stable_reader(path):
                    body, state = document_sample(path, for_index=True)
                    if not body:
                        readable = 0 if state == "正文无法读取" else -1
                if not is_unchanged(path, signature):
                    return
        except FileNotFoundError:
            return
        except (OSError, ValueError, RuntimeError):
            # A busy or unsupported body still has a searchable file name.
            body, readable = "", False
        row = connection.execute(
            "INSERT INTO files(relative,size,modified_ns,readable) VALUES (?,?,?,?)",
            (relative, *signature, readable),
        )
        connection.execute(
            "INSERT INTO search_text(rowid,location,body) VALUES (?,?,?)",
            (row.lastrowid, search_form(relative), search_form(body)),
        )

    def find(self, root, query, *, names_only=False, limit=100, offset=0, source="", group="", file_type="",
             since=None, until=None):
        term = search_form(query)
        if since is not None and until is not None and since > until:
            raise ValueError("开始日期不能晚于结束日期。")
        if not (term or source or group or file_type or since or until) or not self.database.is_file():
            return []
        if not term:
            clause, arguments = "1", ()
        elif len(term) >= 3:
            clause = "search_text MATCH ?"
            phrase = '"' + term.replace('"', '""') + '"'
            arguments = (f"location : {phrase}" if names_only else phrase,)
        elif names_only:
            clause, arguments = "instr(location,?)>0", (term,)
        else:
            clause, arguments = "(instr(location,?)>0 OR instr(body,?)>0)", (term, term)
        with self.read() as connection:
            criteria = ""
            if since is not None:
                criteria += " AND files.modified_ns>=?"
                arguments += (self.midnight_ns(since),)
            if until is not None and until < date.max:
                criteria += " AND files.modified_ns<?"
                arguments += (self.midnight_ns(until + timedelta(days=1)),)
            if file_type:
                extension = "." + file_type.lower().lstrip(".")
                criteria += " AND substr(lower(files.relative),-length(?))=?"
                arguments += (extension, extension)
            if source or group:
                relative = set()
                for path in map(Path, RouteStore().archive_targets(group, source)):
                    if path.is_relative_to(root):
                        relative.add(path.relative_to(root).as_posix())
                connection.execute("CREATE TEMP TABLE wanted_paths(relative TEXT PRIMARY KEY)")
                connection.executemany("INSERT INTO wanted_paths VALUES (?)", ((path,) for path in relative))
                criteria += " AND (files.relative IN (SELECT relative FROM wanted_paths)"
                folder = load_groups(include_inactive=True).get(group) if group and not source else None
                if folder is not None and folder.resolve().is_relative_to(root):
                    if folder.resolve() == root:
                        criteria += " OR 1"
                    else:
                        prefix = folder.resolve().relative_to(root).as_posix() + "/"
                        criteria += " OR substr(files.relative,1,length(?))=?"
                        arguments += (prefix, prefix)
                criteria += ")"
            rows = connection.execute(
                f"""SELECT files.relative, substr(search_text.body,
                             max(1,instr(search_text.body,?)-30), 96),
                           instr(search_text.body,?)
                    FROM search_text JOIN files ON id=search_text.rowid
                    WHERE EXISTS (SELECT 1 FROM scan WHERE id=1 AND root=?) AND {clause} {criteria}
                    ORDER BY files.id DESC LIMIT ? OFFSET ?""",
                (term, term, str(root), *arguments, limit, offset),
            )
            return [
                SearchHit(path, text if match and not names_only else "")
                for path, text, match in rows
            ]

    @staticmethod
    def midnight_ns(day):
        try:
            nanos = int(datetime.combine(day, time.min).timestamp()) * 1_000_000_000
        except (OSError, ValueError, OverflowError) as error:
            raise ValueError("该日期超出系统支持的范围。") from error
        return min(max(nanos, -(2**63)), 2**63 - 1)
