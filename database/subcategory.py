from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from dataclasses import asdict
from pathlib import Path

from core.subcategory import RoutePolicy
from database import groups

SCHEMA = """
CREATE TABLE IF NOT EXISTS subcategory_policies (
    group_name TEXT NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL,
    saved_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (group_name, revision)
);
CREATE TABLE IF NOT EXISTS subcategory_history (
    id INTEGER PRIMARY KEY, group_name TEXT NOT NULL, input TEXT NOT NULL,
    target TEXT, sha256 TEXT, status TEXT NOT NULL, document TEXT NOT NULL,
    saved_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (group_name, input, target, sha256, status)
);
CREATE INDEX IF NOT EXISTS subcategory_status ON subcategory_history(status, id);
CREATE INDEX IF NOT EXISTS subcategory_sha ON subcategory_history(sha256, id);
CREATE TABLE IF NOT EXISTS subcategory_batches (
    id INTEGER PRIMARY KEY, root TEXT NOT NULL, label TEXT NOT NULL,
    policy_group TEXT, old_policy TEXT, new_policy TEXT, applied_version TEXT,
    saved_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS subcategory_moves (
    id INTEGER PRIMARY KEY, batch INTEGER NOT NULL REFERENCES subcategory_batches(id),
    old_path TEXT NOT NULL, new_path TEXT NOT NULL, sha256 TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready',
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS subcategory_folder_changes (
    batch INTEGER PRIMARY KEY REFERENCES subcategory_batches(id),
    source TEXT NOT NULL, target TEXT NOT NULL, folders TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS subcategory_checks (
    path TEXT NOT NULL, group_name TEXT NOT NULL, expected TEXT NOT NULL,
    PRIMARY KEY(path, group_name)
);
CREATE TABLE IF NOT EXISTS archive_import_jobs (
    id INTEGER PRIMARY KEY, root TEXT NOT NULL, document TEXT NOT NULL
);
"""


def dump(document) -> str:
    return json.dumps(document, ensure_ascii=False)


class RouteStore:
    def __init__(self, database: Path | None = None):
        self.database = groups.GROUP_DATABASE if database is None else database

    @contextmanager
    def write(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database, timeout=8)) as connection:
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            with connection:
                yield connection

    def read(self, table, statement, parameters=()):
        if not self.database.is_file():
            return []
        with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as connection:
            ready = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
            ).fetchone()
            connection.create_function("fold_text", 1, str.casefold, deterministic=True)
            return connection.execute(statement, parameters).fetchall() if ready else []

    def policy(self, group):
        rows = self.read(
            "subcategory_policies",
            "SELECT revision,document FROM subcategory_policies WHERE group_name=? ORDER BY revision DESC LIMIT 1",
            (group,),
        )
        if not rows:
            return RoutePolicy()
        revision, raw = rows[0]
        return RoutePolicy.load(json.loads(raw), f"v{revision}")

    def start_import(self, root, document):
        with self.write() as connection:
            return connection.execute(
                "INSERT INTO archive_import_jobs(root,document) VALUES (?,?)",
                (str(root), dump(document)),
            ).lastrowid

    def incomplete_imports(self, root):
        return [(id_, json.loads(raw)) for id_, raw in self.read(
            "archive_import_jobs", "SELECT id,document FROM archive_import_jobs WHERE root=? ORDER BY id",
            (str(root),),
        )]

    def finish_import(self, id_, *, connection=None):
        with (self.write() if connection is None else nullcontext(connection)) as connection:
            connection.execute("DELETE FROM archive_import_jobs WHERE id=?", (id_,))

    def save(self, group, policy, *, expected=None):
        policy = RoutePolicy.load(policy.document())
        with self.write() as connection:
            revision, = connection.execute(
                "SELECT COALESCE(MAX(revision),0) FROM subcategory_policies WHERE group_name=?", (group,),
            ).fetchone()
            current = f"v{revision}" if revision else RoutePolicy().version
            if expected is not None and current != expected:
                raise ValueError("分类模板已被更新，请重新载入后再保存。")
            connection.execute(
                "INSERT INTO subcategory_policies (group_name,revision,document) VALUES (?,?,?)",
                (group, revision + 1, dump(policy.document())),
            )
        return f"v{revision+1}"

    def record(self, group, source, target, sha256, status, decision=None, *,
               origin="", origin_kind="", source_name="", source_group="", connection=None):
        document = dict(decision) if isinstance(decision, dict) else asdict(decision) if decision is not None else {}
        document["origin"] = origin
        if origin_kind:
            document["origin_kind"] = origin_kind
        if source_name:
            document["source_name"] = source_name
        if source_group:
            document["source_group"] = source_group
        with (self.write() if connection is None else nullcontext(connection)) as connection:
            if target is None:
                previous = connection.execute(
                    """SELECT id FROM subcategory_history WHERE group_name=? AND input=?
                       AND target IS NULL AND status=? AND COALESCE(json_extract(document,'$.source_name'),'')=?""",
                    (group, str(source), status, source_name),
                ).fetchone()
                if previous:
                    connection.execute("UPDATE subcategory_history SET sha256=?,document=? WHERE id=?",
                                       (sha256, dump(document), previous[0]))
                    return
            connection.execute(
                """INSERT INTO subcategory_history
                (group_name,input,target,sha256,status,document) VALUES (?,?,?,?,?,?)
                ON CONFLICT(group_name,input,target,sha256,status) DO UPDATE SET document=excluded.document""",
                (group, str(source), str(target) if target else None, sha256, status, dump(document)),
            )

    def history(self, group="", limit=500, *, include_unassigned=False, status="", origin_kind=None,
                search="", offset=0, pending=False, record_id=None, source_name=None):
        rows = self.read(
            "subcategory_history",
            """SELECT id,saved_at,group_name,input,target,sha256,status,document
            FROM subcategory_history
            WHERE (?='' OR group_name=? OR (? AND group_name=''))
              AND (?='' OR status=?)
              AND (NOT ? OR status IN ('待细分','待确认'))
              AND (? IS NULL OR id=?)
              AND (? IS NULL OR COALESCE(json_extract(document,'$.origin_kind'),'')=?)
              AND (? IS NULL OR json_extract(document,'$.source_name')=?)
              AND (?='' OR instr(fold_text(saved_at || ' ' || group_name || ' ' || input || ' '
                   || COALESCE(target,'') || ' ' || status || ' ' || document),?)>0)
            ORDER BY id DESC LIMIT ? OFFSET ?""",
            (group, group, include_unassigned, status, status, pending, record_id, record_id, origin_kind, origin_kind,
             source_name, source_name,
             search, search.casefold(), limit, offset),
        )
        return [
            (id_, when, group, source, target, sha, status, json.loads(raw))
            for id_, when, group, source, target, sha, status, raw in rows
        ]

    def same_content_sources(self, sha256):
        if not sha256:
            return []
        rows = self.read(
            "subcategory_history",
            """SELECT input,target,group_name,status,document
            FROM subcategory_history WHERE sha256=? ORDER BY id DESC""", (sha256,),
        )
        origins = {}
        for source, target, group, status, raw in rows:
            data = json.loads(raw)
            kind = data.get("source_name") or data.get("origin_kind", "")
            origins.setdefault((source, group, kind), (source, kind, group, target, status))
        return list(origins.values())

    def source_labels(self):
        return [row[0] for row in self.read(
            "subcategory_history",
            """SELECT DISTINCT COALESCE(json_extract(document,'$.source_name'),
                                        json_extract(document,'$.origin_kind')) AS label
               FROM subcategory_history WHERE label != '' ORDER BY label""",
        )]

    def archive_targets(self, group="", source=""):
        return [row[0] for row in self.read(
            "subcategory_history",
            """SELECT DISTINCT target FROM subcategory_history WHERE target IS NOT NULL
               AND (?='' OR group_name=?)
               AND (?='' OR COALESCE(json_extract(document,'$.source_name'),
                                     json_extract(document,'$.origin_kind'))=?)""",
            (group, group, source, source),
        )]

    def resolve(self, id_, *, status, group=None, target=None, sha=None, pending_only=False, connection=None):
        with (self.write() if connection is None else nullcontext(connection)) as connection:
            if pending_only and connection.execute(
                "SELECT 1 FROM subcategory_history WHERE id=? AND target IS NULL AND status IN ('待细分','待确认')",
                (id_,),
            ).fetchone() is None:
                raise ValueError("待复制记录已被处理。")
            if group is None:
                connection.execute("UPDATE subcategory_history SET status=? WHERE id=?", (status, id_))
            else:
                existing = connection.execute(
                    """SELECT id FROM subcategory_history
                       WHERE group_name=? AND input=(SELECT input FROM subcategory_history WHERE id=?)
                       AND target=? AND sha256=? AND status=? AND id<>?""",
                    (group, id_, str(target), sha, status, id_),
                ).fetchone()
                if existing:
                    connection.execute("UPDATE subcategory_history SET status='历史记录' WHERE id=?", (id_,))
                else:
                    connection.execute(
                        """UPDATE subcategory_history SET group_name=?,target=?,sha256=?,status=? WHERE id=?""",
                        (group, str(target), sha, status, id_),
                    )

    def pending_count(self, *, unarchived_only=False):
        rows = self.read(
            "subcategory_history",
            """SELECT COUNT(*) FROM subcategory_history
               WHERE status IN ('待细分','待确认') AND (NOT ? OR target IS NULL)""",
            (unarchived_only,),
        )
        return rows[0][0] if rows else 0

    def counts(self, group):
        return dict(self.read(
            "subcategory_history",
            "SELECT status,COUNT(*) FROM subcategory_history WHERE (?='' OR group_name=?) GROUP BY status",
            (group, group),
        ))

    def start_batch(self, root, label, items, *, policy_group=None, old_policy=None, new_policy=None, folder_change=None):
        with self.write() as connection:
            cursor = connection.execute(
                "INSERT INTO subcategory_batches(root,label,policy_group,old_policy,new_policy) VALUES (?,?,?,?,?)",
                (str(root), label, policy_group, dump(old_policy.document()) if old_policy else None,
                 dump(new_policy.document()) if new_policy else None),
            )
            batch = cursor.lastrowid
            if folder_change is not None:
                source, target, folders = folder_change
                connection.execute(
                    "INSERT INTO subcategory_folder_changes VALUES (?,?,?,?)",
                    (batch, source, target, dump(folders)),
                )
            connection.executemany(
                "INSERT INTO subcategory_moves(batch,old_path,new_path,sha256) VALUES (?,?,?,?)",
                ((batch, str(item.source), str(item.target), item.sha256) for item in items),
            )
        return batch

    def operations(self, batch, reverse=False):
        order = "DESC" if reverse else "ASC"
        return self.read(
            "subcategory_moves",
            f"SELECT id,old_path,new_path,sha256,state FROM subcategory_moves WHERE batch=? ORDER BY id {order}", (batch,),
        )

    def mark_move(self, id_, state, detail="", *, origin=None, target=None, fingerprint=None):
        with self.write() as connection:
            connection.execute("UPDATE subcategory_moves SET state=?, detail=? WHERE id=?", (state, detail, id_))
            if origin is not None:
                connection.execute(
                    """UPDATE OR IGNORE subcategory_history SET target=?,status=?
                       WHERE target=? AND sha256=? AND status<>'历史记录'""",
                    (str(target), "人工整理" if state == "moved" else "已撤销", str(origin), fingerprint),
                )

    def latest_batch(self, root):
        rows = self.read(
            "subcategory_batches",
            """SELECT id,label,policy_group,old_policy,new_policy,applied_version
            FROM subcategory_batches b WHERE root=? AND (
                applied_version IS NOT NULL OR EXISTS(
                    SELECT 1 FROM subcategory_moves m WHERE m.batch=b.id AND m.state IN ('ready','moved')
                )
            ) ORDER BY id DESC LIMIT 1""",
            (str(root),),
        )
        return rows[0] if rows else None

    def folder_change(self, batch):
        rows = self.read(
            "subcategory_folder_changes",
            "SELECT source,target,folders FROM subcategory_folder_changes WHERE batch=?", (batch,),
        )
        if rows:
            source, target, folders = rows[0]
            return source, target, json.loads(folders)
        return None

    def save_batch_policy(self, batch, version):
        with self.write() as connection:
            connection.execute("UPDATE subcategory_batches SET applied_version=? WHERE id=?", (version, batch))

    def set_expected(self, path, group, expected):
        with self.write() as connection:
            connection.execute("INSERT OR REPLACE INTO subcategory_checks VALUES (?,?,?)", (str(path), group, expected))

    def checks(self, group):
        return self.read(
            "subcategory_checks", "SELECT path,expected FROM subcategory_checks WHERE group_name=? ORDER BY path", (group,),
        )





