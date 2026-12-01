from pathlib import Path

from archive_backlog import ArchiveSuggestion, RegisteredArchiveMatcher
from core.automatic_archive import stable_reader
from core.download_archive import archive_groups, commit_download, prepare_download
from core.library_reclassify import ArchiveIndex, trial
from core.subcategory import Decision, safe_folder
from database.groups import load_groups
from database.sources import LOCAL_ORIGIN, Source, overlaps
from database.subcategory import RouteStore
from watch_downloads import snapshot


def source_paths(source, destination):
    root = source.root.resolve(strict=True)
    if root != source.root or not root.is_dir() or overlaps(root, destination):
        raise ValueError("来源目录不可用、已重定向或与资料库重叠。")
    return sorted(path for path in snapshot(root, recursive=source.recursive) if source.accepts(path))


def pending_root(details, wechat=None):
    if details.get("origin_kind") == LOCAL_ORIGIN:
        origin = Path(details.get("origin", ""))
        if not origin.is_absolute() or origin.resolve(strict=True) != origin or not origin.is_dir():
            raise ValueError("原始来源目录不可用，请检查该目录或重新接入设备。")
        return origin
    if wechat is None:
        raise ValueError("请先设置原记录对应的微信下载目录。")
    return wechat


def prepare_pending(row, destination, index, wechat=None):
    details = row[7]
    plan = prepare_download(Path(row[3]), destination, None, index,
                            source_root=pending_root(details, wechat))
    if row[5] and row[5] != plan.sha256:
        raise ValueError("原文件已变更，请刷新待确认记录或重新导入。")
    return plan


class SourceMatcher:
    def __init__(self, source, groups, destination, store):
        self.source = source
        self.destination = destination
        if source.target:
            if source.group:
                raise ValueError("请在预设课程和指定归档目录中选择一种去向。")
            self.target = source.target_folder(destination)
        elif source.group:
            self.group = groups.get(source.group)
            if self.group is None or self.group == destination:
                raise ValueError(f"来源预设课程的目录已不可用 · {source.group}")
            self.policy = store.policy(source.group)
        else:
            self.matcher = RegisteredArchiveMatcher(groups, destination, store=store, use_library_keywords=True)

    def suggest(self, path):
        source = self.source
        if source.target:
            folder = self.target
            if source.keep_tree:
                relative = (folder / path.relative_to(source.root).parent).relative_to(self.destination).as_posix()
                folder = safe_folder(self.destination, "" if relative == "." else relative)
            return ArchiveSuggestion((), folder / path.name, f"按来源设置归档至 {folder.relative_to(self.destination)}", False)
        if not source.group:
            return self.matcher.suggest(path)
        if source.keep_tree:
            relative = path.relative_to(source.root).parent.as_posix()
            folder = safe_folder(self.group, "" if relative == "." else relative)
            return ArchiveSuggestion((source.group,), folder / path.name, "保留来源目录结构", False)
        decision = trial(path, source.group, self.group, self.policy)
        return ArchiveSuggestion((source.group,), self.group / decision.relative / path.name,
                                 decision.describe(), False, decision)


class LocalSourceBatch:
    def __init__(self, source, destination, history, active, on_archived):
        self.source, self.destination = source, destination
        self.history, self.active, self.on_archived = history, active, on_archived
        self.routes = RouteStore(history.database)
        self.groups = archive_groups(load_groups(), destination)
        self.matcher = SourceMatcher(source, self.groups, destination, self.routes)
        self.index = None

    def process(self, path, key):
        source = self.source
        if not self.active():
            return False
        if self.index is None and source.mode == "auto":
            self.index = ArchiveIndex(self.destination)
        with stable_reader(path):
            plan = prepare_download(path, self.destination, self.matcher, self.index, source_root=source.root)
            if plan.signature != key[1:3] or not self.active():
                return False
            suggestion = plan.suggestion
            group = suggestion.groups[0] if len(suggestion.groups) == 1 else ""
            decision = suggestion.decision
            if source.mode == "review" or plan.target is None or suggestion.folder_uncertain:
                if decision is None:
                    categories = {}
                    if plan.target is not None and not suggestion.groups and not suggestion.folder_uncertain:
                        categories["library_target"] = plan.target.parent.relative_to(self.destination).as_posix()
                    decision = Decision("", "待确认", suggestion.reason, (), (), categories, "来源-1")
                self.routes.record(group, path, None, plan.sha256, "待确认", decision,
                                   origin=str(source.root), origin_kind=LOCAL_ORIGIN,
                                   source_name=source.name, source_group=source.group)
                result_target, state = None, "待核对"
            else:
                result, group, folder = commit_download(
                    plan, plan.target, self.destination, self.groups, self.routes, self.index,
                    create_parents=True, origin_kind=LOCAL_ORIGIN, origin=source.root,
                    source_name=source.name, source_group=source.group, record_as="已细分", active=self.active,
                )
                if result.created and folder is not None and self.on_archived is not None:
                    self.on_archived(group, folder, result.path)
                result_target, state = result.path, "已复制" if result.created else "已有副本"
            self.history.record(source.root, key, suggestion, result_target, plan.sha256, state, suggestion.reason)
            return True


def folder_source(root, *, group="", target="", keep_tree=False):
    path = Path(root).resolve(strict=True)
    return Source(path.name or path.anchor, path, group=group, target=target,
                  mode="manual", recursive=True, keep_tree=keep_tree)
