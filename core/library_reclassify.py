from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from core.algebra_review import assess
from core.archive_routes import course_names
from core.parser import BODY_EXTENSIONS, extract_body_sample
from core.subcategory import RoutePolicy, available_paths, classify, safe_folder
from watch_downloads import is_unchanged, snapshot


@dataclass(frozen=True)
class Change:
    source: Path
    target: Path
    sha256: str
    reason: str = ""


def hash_file(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def document_sample(path, enabled=True, *, for_index=False):
    if not enabled:
        return "", "正文分析已关闭"
    if path.suffix.lower() not in BODY_EXTENSIONS:
        return "", "当前格式无正文提取"
    if not path.is_file():
        return "", "仅文件名"
    try:
        text = extract_body_sample(path, for_index=for_index)
    except Exception:
        return "", "正文无法读取"
    return (text, "已读取正文") if text.strip() else ("", "正文无可读取文字")


def type_hint(path, group, root, enabled=True):
    if not enabled or path.suffix.lower() != ".pdf" or not path.is_file() or "高等代数" not in (
        course_names(group) or course_names(root.name)
    ) or not re.fullmatch(r"note[\s_-]*\d+(?:\s*\(\d+\))?", path.stem, re.I):
        return ""
    _, category, _ = assess(path)
    return {"1": "课件", "2": "笔记"}.get(category, "")


def trial(path, group, root, policy, *, name=None):
    analyzed = Path(name) if name else path
    first = classify(analyzed, group, root, policy, body_state="仅文件名")
    if first.status == "已细分" or not policy.preview_body:
        return first
    text, state = document_sample(path)
    return classify(analyzed, group, root, policy, text, body_state=state, type_hint=type_hint(path, group, root, policy.preview_body))


def safe_file(root, path, *, create=False):
    root, path = Path(root), Path(path)
    if not path.is_absolute() or not path.is_relative_to(root) or path == root or path.is_symlink():
        raise OSError(f"路径不在资料库或指向重定向文件 · {path}")
    inside = path.relative_to(root)
    safe_folder(root, inside.parent.as_posix() if len(inside.parts) > 1 else "", create=create)
    if path.resolve() != path:
        raise OSError(f"重定向文件不可整理 · {path}")
    return path


def target_name(folder, name, fingerprint, *, occupied=()):
    candidate = folder / name
    if candidate not in occupied and not candidate.exists() and not candidate.is_symlink():
        return candidate
    original = Path(name)
    return folder / f"{original.stem[:72]} [{fingerprint}]{original.suffix}"


class ArchiveIndex:
    """Size buckets and lazy hashes for one reviewed batch."""

    def __init__(self, root):
        self.root = root
        self.files = {}
        self.hashes = {}
        for path, signature in snapshot(root).items():
            self.files.setdefault(signature[0], {})[path] = signature

    def find(self, size, fingerprint, *, verify=False):
        for path, signature in self.files.get(size, {}).items():
            try:
                safe_file(self.root, path)
                if not is_unchanged(path, signature):
                    continue
                if path not in self.hashes:
                    self.hashes[path] = hash_file(path)
                if self.hashes[path] == fingerprint:
                    if not verify or hash_file(path) == fingerprint:
                        return path
                    self.hashes.pop(path, None)
            except (OSError, ValueError, RuntimeError):
                continue
        return None

    def add(self, path, fingerprint):
        info = path.stat()
        self.files.setdefault(info.st_size, {})[path] = (info.st_size, info.st_mtime_ns)
        self.hashes[path] = fingerprint


@dataclass(frozen=True)
class ReviewedCopy:
    path: Path
    sha256: str
    created: bool


def copy_reviewed(source, target, signature, root, expected=None, *, deduplicate=False):
    result = archive_reviewed(source, target, signature, root, expected, deduplicate=deduplicate)
    return result.path, result.sha256


def archive_reviewed(
    source, target, signature, root, expected=None, *, deduplicate=False, archive_index=None, create_parents=False,
    reuse_only=False, before_publish=None, active=lambda: True,
):
    from core.automatic_archive import copy_verified, stable_reader

    safe_file(root, target)
    with stable_reader(source) as file:
        if not is_unchanged(source, signature):
            raise OSError("文件已变更，请重新确认。")
        fingerprint = hashlib.file_digest(file, "sha256").hexdigest()
        if expected is not None and expected != fingerprint:
            raise OSError("文件内容与预览时不同。")
        if archive_index is not None:
            candidate = archive_index.find(signature[0], fingerprint, verify=True)
            if candidate is not None:
                return ReviewedCopy(candidate, fingerprint, False)
        elif deduplicate:
            for candidate, (size, _) in snapshot(root).items():
                if size == signature[0] and hash_file(candidate) == fingerprint:
                    return ReviewedCopy(candidate, fingerprint, False)
        if reuse_only:
            raise ValueError("预演中的同内容副本已变更或消失。请重新预演，或明确指定目标目录。")
        if target.is_file() and hash_file(target) == fingerprint:
            return ReviewedCopy(target, fingerprint, False)
        actual = safe_file(root, target_name(target.parent, target.name, fingerprint))
        if actual.is_file() and hash_file(actual) == fingerprint:
            return ReviewedCopy(actual, fingerprint, False)
        safe_file(root, actual, create=create_parents)
        temporary = before_publish(actual) if before_publish is not None else None
        if not copy_verified(file, source, signature, actual, bytes.fromhex(fingerprint), active, temporary_path=temporary):
            raise InterruptedError("归档已取消，原文件已保留。")
        if archive_index is not None:
            archive_index.add(actual, fingerprint)
        return ReviewedCopy(actual, fingerprint, True)


def plan_group(group, root, policy, paths, *, names=None, chosen=None, supported=None):
    items = []
    occupied = set()
    names = {} if names is None else names
    for source in sorted(set(paths)):
        if supported is not None and source.suffix.lower() not in supported:
            continue
        safe_file(root, source)
        if chosen is None:
            decision = trial(source, group, root, policy, name=names.get(source))
            if decision.status != "已细分":
                continue
            relative, reason = decision.relative, decision.describe()
        else:
            relative, reason = chosen, "人工选择目录"
        folder = safe_folder(root, relative)
        if folder == source.parent:
            continue
        fingerprint = hash_file(source)
        target = target_name(folder, source.name, fingerprint)
        if target in occupied or target.exists():
            target = folder / f"{source.stem[:63]} [{fingerprint[:16]}-{len(items)+1}]{source.suffix}"
        if target.exists() or target in occupied:
            raise FileExistsError(str(target))
        occupied.add(target)
        items.append(Change(source, target, fingerprint, reason))
    return items


def plan_folder_move(root, old, new):
    source, target = safe_folder(root, old), safe_folder(root, new)
    if source == target or target.is_relative_to(source) or not source.is_dir():
        raise ValueError("请选择不同目录，目标不能位于原目录内部。")
    changes = []
    for path in sorted(snapshot(source)):
        fingerprint = hash_file(path)
        folder = target / path.relative_to(source).parent
        new_path = target_name(folder, path.name, fingerprint)
        changes.append(Change(path, new_path, fingerprint, "目录改名或合并"))
    return changes


def move_verified(root, source, target, sha256):
    source, target = safe_file(root, source), safe_file(root, target)
    if not source.exists() and target.is_file() and hash_file(target) == sha256:
        return  # Recover a move published just before interruption.
    if not source.is_file():
        raise OSError(f"文件已变更或不存在 · {source.name}")
    info = source.stat()
    if hash_file(source) != sha256 or not is_unchanged(source, (info.st_size, info.st_mtime_ns)):
        raise OSError(f"文件已变更或不存在 · {source.name}")
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"目标已有文件 · {target}")
    safe_file(root, target, create=True)
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target)
        try:
            source.unlink()
        except OSError:
            target.unlink()
            raise


def apply_batch(store, root, label, changes, *, policy_group=None, old_policy=None, new_policy=None, folders=None, history_group=None):
    folder_change = None
    if folders is not None:
        old, new = folders
        origin = safe_folder(root, old)
        safe_folder(root, new)
        entries = [old, *(f"{old}/{path}" for path in sorted(available_paths(origin, 6)))]
        for relative in entries:
            safe_folder(root, relative)
        folder_change = (old, new, entries)
    batch = store.start_batch(
        root, label, changes, policy_group=policy_group, old_policy=old_policy, new_policy=new_policy,
        folder_change=folder_change,
    )
    count, errors = 0, []
    reasons = {item.source: item.reason for item in changes}
    for id_, raw_source, raw_target, sha256, _ in store.operations(batch):
        source, target = Path(raw_source), Path(raw_target)
        try:
            move_verified(root, source, target, sha256)
        except (OSError, ValueError) as error:
            store.mark_move(id_, "failed", str(error))
            errors.append(str(error))
        else:
            store.mark_move(id_, "moved", origin=source, target=target, fingerprint=sha256)
            if history_group is not None:
                from core.subcategory import Decision

                relative = target.parent.relative_to(root).as_posix()
                details = Decision("" if relative == "." else relative, "人工整理", reasons[source],
                                   (), (), {"group": history_group}, store.policy(history_group).version)
                store.record(history_group, source, target, sha256, "人工整理", details, origin=str(root))
            count += 1
    if folder_change is not None and not errors:
        old, new, entries = folder_change
        for relative in entries:
            suffix = relative[len(old):].lstrip("/")
            target = f"{new}/{suffix}" if suffix else new
            safe_folder(root, target, create=True)
        for relative in sorted(entries, key=lambda part: part.count("/"), reverse=True):
            folder = safe_folder(root, relative)
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
    if new_policy is not None and not errors:
        version = store.save(policy_group, new_policy, expected=old_policy.version)
        store.save_batch_policy(batch, version)
    return batch, count, errors


def undo_latest(store, root):
    row = store.latest_batch(root)
    if row is None:
        return 0, []
    batch, _, group, raw, _, version = row
    if version is not None and store.policy(group).version != version:
        raise ValueError("分类模板已更新，请先核对规则变更再撤销。")
    count, errors = 0, []
    for id_, raw_old, raw_new, sha256, state in store.operations(batch, reverse=True):
        old, new = Path(raw_old), Path(raw_new)
        try:
            if state == "ready":
                if old.is_file() and not new.exists():
                    store.mark_move(id_, "cancelled")
                    continue
                if old.exists() or not new.is_file():
                    raise OSError(f"中断的操作需要核对 · {old.name}")
            elif state != "moved":
                continue
            move_verified(root, new, old, sha256)
        except (OSError, ValueError) as error:
            errors.append(str(error))
        else:
            store.mark_move(id_, "undone", origin=new, target=old, fingerprint=sha256)
            count += 1
    folder_change = store.folder_change(batch)
    if folder_change and not errors:
        _, _, entries = folder_change
        for relative in entries:
            safe_folder(root, relative, create=True)
    if version is not None and not errors:
        store.save(group, RoutePolicy.load(json.loads(raw)), expected=version)
        store.save_batch_policy(batch, None)
    return count, errors


def evaluate(store, group, root, policy):
    rows = []
    for raw, expected in store.checks(group):
        path = Path(raw)
        decision = trial(path, group, root, policy)
        actual = decision.relative
        rows.append((path.name, expected, actual, decision.status, actual.casefold() == expected.casefold()))
    return rows







