import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from core.keywords import normalized
from database import groups


SCHEMA = """
CREATE TABLE IF NOT EXISTS groups (name TEXT PRIMARY KEY, folder TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS keyword_watch_roots (
    group_name TEXT NOT NULL, root TEXT NOT NULL,
    PRIMARY KEY (group_name, root)
);
CREATE TABLE IF NOT EXISTS keyword_reviews (
    id INTEGER PRIMARY KEY, group_name TEXT NOT NULL, root TEXT NOT NULL, relative TEXT NOT NULL,
    size INTEGER NOT NULL, modified_ns INTEGER NOT NULL, candidates TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL,
    UNIQUE (group_name, root, relative, size, modified_ns)
);
CREATE INDEX IF NOT EXISTS keyword_reviews_state ON keyword_reviews(state, id);
CREATE TABLE IF NOT EXISTS learned_keywords (
    group_name TEXT NOT NULL REFERENCES groups(name), field TEXT NOT NULL,
    normalized TEXT NOT NULL, term TEXT NOT NULL,
    PRIMARY KEY (group_name, field, normalized)
);
"""


@dataclass(frozen=True)
class KeywordReview:
    id: int
    group: str
    relative: str
    candidates: dict[str, list[str]]


class KeywordStore:
    def __init__(self, database: Path | None = None):
        self.database = groups.GROUP_DATABASE if database is None else database
        self.lock = Lock()
        self.initialized = False

    def connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            with self.lock:
                if not self.initialized:
                    connection.executescript(SCHEMA)
                    self.initialized = True
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def watch(self, group, folder, baseline):
        with closing(self.connect()) as connection, connection:
            result = connection.execute(
                "INSERT OR IGNORE INTO keyword_watch_roots VALUES (?, ?)", (group, str(folder)),
            )
            if result.rowcount:
                connection.executemany(
                    """INSERT OR IGNORE INTO keyword_reviews
                    (group_name, root, relative, size, modified_ns, state) VALUES (?, ?, ?, ?, ?, 'baseline')""",
                    ((group, str(folder), *key) for key in baseline),
                )
                return set(baseline)
            return set(connection.execute(
                """SELECT relative, size, modified_ns FROM keyword_reviews
                WHERE group_name=? AND root=?""", (group, str(folder)),
            ))

    def existing(self, group, folder, key):
        with closing(self.connect()) as connection:
            row = connection.execute(
                """SELECT id, state FROM keyword_reviews
                WHERE group_name=? AND root=? AND relative=? AND size=? AND modified_ns=?""",
                (group, str(folder), *key),
            ).fetchone()
        return row

    def record(self, group, folder, key, candidates):
        state = "pending" if any(candidates.values()) else "empty"
        with closing(self.connect()) as connection, connection:
            connection.execute(
                """INSERT INTO keyword_reviews
                (group_name, root, relative, size, modified_ns, candidates, state)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (group_name, root, relative, size, modified_ns) DO UPDATE SET
                candidates=excluded.candidates, state=excluded.state
                WHERE keyword_reviews.state='baseline'""",
                (group, str(folder), *key, json.dumps(candidates, ensure_ascii=False), state),
            )
        row = self.existing(group, folder, key)
        return row[0] if row[1] == "pending" else None

    def words(self, group, field):
        with closing(self.connect()) as connection:
            return [term for (term,) in connection.execute(
                "SELECT term FROM learned_keywords WHERE group_name=? AND field=? ORDER BY term",
                (group, field),
            )]

    def pending(self, review_id=None):
        sql = """SELECT r.id, r.group_name, r.relative, r.candidates FROM keyword_reviews r
            LEFT JOIN groups g ON g.name=r.group_name WHERE r.state='pending' AND (r.group_name='' OR g.name IS NOT NULL)"""
        args = ()
        if review_id is not None:
            sql += " AND r.id=?"
            args = (review_id,)
        with closing(self.connect()) as connection:
            rows = connection.execute(sql + " ORDER BY r.id DESC", args).fetchall()
        return [KeywordReview(id_, group, path, json.loads(terms)) for id_, group, path, terms in rows]

    def count(self):
        with closing(self.connect()) as connection:
            return connection.execute(
                """SELECT COUNT(*) FROM keyword_reviews r LEFT JOIN groups g ON g.name=r.group_name
                WHERE r.state='pending' AND (r.group_name='' OR g.name IS NOT NULL)""",
            ).fetchone()[0]

    def finish(self, review, selected, *, skip=False, selected_group=None):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            item = connection.execute(
                "SELECT group_name, candidates FROM keyword_reviews WHERE id=? AND state='pending'",
                (review.id,),
            ).fetchone()
            if item is None:
                return 0
            group, payload = item
            candidates = json.loads(payload)
            saved = 0
            if not skip:
                group = group or selected_group
                if not group or connection.execute("SELECT 1 FROM groups WHERE name=?", (group,)).fetchone() is None:
                    raise ValueError("请选择已登记的学习群。")
                for field, terms in candidates.items():
                    choices = set(selected.get(field, ()))
                    for term in terms:
                        if term in choices:
                            result = connection.execute(
                                "INSERT OR IGNORE INTO learned_keywords VALUES (?, ?, ?, ?)",
                                (group, field, normalized(term), term),
                            )
                            saved += result.rowcount
            connection.execute(
                "UPDATE keyword_reviews SET state=? WHERE id=?", ("skipped" if skip else "saved", review.id),
            )
            return saved




