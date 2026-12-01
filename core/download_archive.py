import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

from archive_backlog import SUPPORTED, ArchiveSuggestion
from core.library_reclassify import archive_reviewed, hash_file, safe_file
from watch_downloads import is_unchanged


@dataclass
class DownloadPlan:
    source: Path
    signature: tuple[int, int]
    sha256: str
    suggestion: ArchiveSuggestion
    target: Path | None = None
    duplicate: Path | None = None


def archive_groups(groups, destination):
    return {
        name: root.resolve() for name, root in groups.items()
        if root.is_dir() and root.resolve().is_relative_to(destination)
    }


def prepare_download(path, destination, matcher, archive_index, *, source_root=None):
    original = path.resolve(strict=True)
    info = path.lstat()
    signature = (info.st_size, info.st_mtime_ns)
    if path.suffix.lower() not in SUPPORTED or not is_unchanged(path, signature):
        raise ValueError("请选择受支持的普通学习资料文件。")
    if source_root is not None and not original.is_relative_to(source_root):
        raise ValueError("文件不在登记的来源目录内。")
    if original.is_relative_to(destination):
        raise ValueError("该文件已位于资料库内，可通过分类中心调整归属。")

    sha = hash_file(original)
    suggestion = matcher.suggest(original) if matcher is not None else (
        ArchiveSuggestion((), None, "手动选择目标目录", False)
    )
    if not is_unchanged(path, signature):
        raise OSError("文件已变更，请重新选择。")
    duplicate = archive_index.find(signature[0], sha) if archive_index is not None else None
    target = suggestion.target if not suggestion.folder_uncertain else (
        duplicate.parent / original.name if duplicate else None
    )
    return DownloadPlan(original, signature, sha, suggestion, target, duplicate)


@contextmanager
def archive_write_lock(store):
    store.database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(store.database.with_name("archive-write.sqlite3"), timeout=10)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def record_download(store, entry, *, job_id=None, recovered=False):
    source, result = Path(entry["source"]), Path(entry["target"])
    pending = entry["pending_id"]
    with store.write() as connection:
        waiting = store.history(pending=True, record_id=pending, limit=1) if pending is not None else []
        if waiting and not waiting[0][4]:
            store.resolve(pending, group=entry["group"], target=result, sha=entry["sha256"],
                          status=entry["status"], pending_only=True, connection=connection)
        elif not (recovered and pending is not None and any(
            Path(row[3]) == source and row[4] == str(result)
            for row in store.history(record_id=pending, limit=1)
        )):
            store.record(
                entry["group"], source, result, entry["sha256"], entry["status"], entry["decision"],
                origin=entry["origin"], origin_kind=entry["origin_kind"], source_name=entry["source_name"],
                source_group=entry.get("source_group", ""), connection=connection,
            )
        if job_id is not None:
            store.finish_import(job_id, connection=connection)


def recover_imports(destination, store, *, locked=False):
    if not store.incomplete_imports(destination):
        return {"recovered": 0, "unpublished": 0, "issues": []}
    if not locked:
        with archive_write_lock(store):
            return recover_imports(destination, store, locked=True)
    report = {"recovered": 0, "unpublished": 0, "issues": []}
    for id_, entry in store.incomplete_imports(destination):
        try:
            target = safe_file(destination, Path(entry["target"]))
            temporary = Path(entry["temporary"]) if entry.get("temporary") else None
            if temporary is not None:
                if (temporary.parent != target.parent or not temporary.name.startswith(".wechat-copy-")
                        or temporary.suffix != ".tmp"):
                    raise ValueError("临时文件位置与归档任务不一致")
                safe_file(destination, temporary)
            published = target.exists()
            if published and (not target.is_file() or hash_file(target) != entry["sha256"]):
                raise ValueError("目标内容与日志中的哈希不一致")
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if published:
                record_download(store, entry, job_id=id_, recovered=True)
                report["recovered"] += 1
            else:
                store.finish_import(id_)
                report["unpublished"] += 1
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            report["issues"].append(f"归档任务 {id_} · {error}")
    return report


def commit_download(plan, target, destination, groups, store, index, *,
                    create_parents=False, origin_kind="下载文件夹", origin=None, pending_id=None, reuse_only=False,
                    source_name="", source_group="", record_as="人工整理", active=lambda: True):
    owners = [(name, root) for name, root in groups.items() if target.is_relative_to(root)]
    group, root = owners[0] if len(owners) == 1 else ("", None)
    suggestion = plan.suggestion
    decision = suggestion.decision if suggestion.groups == (group,) else None
    entry = {
        "group": group, "source": str(plan.source), "target": str(target), "sha256": plan.sha256,
        "status": record_as, "decision": asdict(decision) if decision is not None else None,
        "origin": str(origin or plan.source.parent), "origin_kind": origin_kind,
        "source_name": source_name, "source_group": source_group, "pending_id": pending_id,
    }
    job_id = None

    def prepare(actual):
        nonlocal job_id
        temporary = actual.with_name(f".wechat-copy-{uuid4().hex}.tmp")
        entry.update(target=str(actual), temporary=str(temporary))
        job_id = store.start_import(destination, entry)
        return temporary

    with archive_write_lock(store):
        recover_imports(destination, store, locked=True)
        if pending_id is not None:
            rows = store.history(pending=True, record_id=pending_id, limit=1)
            if not rows or rows[0][4] or (rows[0][5] and rows[0][5] != plan.sha256):
                raise ValueError("待确认记录已处理或变更，请刷新后再试。")
        for _, _, _, previous, _ in store.same_content_sources(plan.sha256):
            path = Path(previous) if previous else None
            if path is not None and path.is_relative_to(destination) and path.is_file():
                try:
                    index.add(path, plan.sha256)
                except FileNotFoundError:
                    continue
        if not active():
            raise InterruptedError("归档已取消，原文件已保留。")
        result = archive_reviewed(
            plan.source, target, plan.signature, destination, plan.sha256,
            archive_index=index, create_parents=create_parents, reuse_only=reuse_only,
            before_publish=prepare, active=active,
        )
        entry.update(target=str(result.path), status=record_as if result.created else "已有副本")
        record_download(store, entry, job_id=job_id)
    return result, group, root
