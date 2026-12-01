import argparse
import json
import sqlite3
import sys
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from zipfile import BadZipFile

from archive_backlog import RegisteredArchiveMatcher
from config.keyword_library import KEYWORD_PACKS
from config.settings import APP_VERSION, GROUP_DATABASE, PROJECT_ROOT
from core.archive_routes import group_folder_template
from core.automatic_archive import configured_directory, save_watch_destination, save_watch_source, watch_paths
from core.download_archive import archive_groups, commit_download, prepare_download, recover_imports
from core.keyword_learning import collect_review
from core.keywords import clean_keywords
from core.library_reclassify import ArchiveIndex, safe_file, target_name
from core.library_setup import create_library
from core.local_sources import SourceMatcher, folder_source, prepare_pending, source_paths
from core.maintenance import backup_profile, check_profile, restore_profile
from core.subcategory import safe_folder
from database.group_settings import load_keywords, register_intake, save_keywords
from database.groups import GROUP_STATES, load_group_states, load_groups, set_group_state
from database.keyword_learning import KeywordStore
from database.library_keywords import load_library_keywords
from database.library_search import LibrarySearch
from database.sources import LOCAL_ORIGIN, MODES, Source, SourceStore
from database.subcategory import RouteStore


ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, BadZipFile)
LOCATION_NAMES = {"archive": "watch-destination.txt", "wechat": "watch-source.txt"}
ORIGINS = {"downloads": "下载文件夹", "wechat": "微信下载目录"}
RECORD_FIELDS = ("id", "time", "group", "source", "target", "sha256", "status", "details")


def emit(args, payload, lines):
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for line in lines:
            print(line)


def location(kind):
    return configured_directory(LOCATION_NAMES[kind])


def archive_root():
    root = location("archive")
    if root is None:
        raise ValueError("请先用 paths set-archive 配置资料库。")
    return root


def paths(args):
    if args.action == "archive-keywords":
        pack = load_library_keywords(archive_root(), GROUP_DATABASE)
        emit(args, asdict(pack) if pack else None, [
            f"{pack.course}",
            "文件名关键词 · " + "、".join(pack.filename),
            "正文关键词 · " + "、".join(pack.body),
        ] if pack else ["当前资料库未添加词库。"])
        return 0
    if args.action == "create-archive":
        path = args.directory.expanduser().absolute()
        folder, pack = create_library(path.parent, path.name, "" if args.no_default_keywords else args.keyword_pack)
        try:
            save_watch_destination(folder)
        except ERRORS as error:
            raise ValueError(f"资料库已创建，可重新选择此目录 · {folder} · {error}") from error
        lines = [f"已创建并启用资料库 · {folder}"]
        if pack is not None:
            lines.append(f"已添加「{pack.course}」全部关键词 · 文件名 {len(pack.filename)} 个 · 正文 {len(pack.body)} 个")
        emit(args, {"directory": str(folder), "keywords": asdict(pack) if pack else None}, lines)
        return 0
    if args.action != "show":
        save = save_watch_destination if args.action == "set-archive" else save_watch_source
        saved = args.directory.expanduser().resolve(strict=True)
        save(saved)
        emit(args, {"directory": str(saved)}, [f"已保存目录 · {saved}"])
        return 0
    payload = {"data": str(PROJECT_ROOT)}
    for key in LOCATION_NAMES:
        try:
            path = location(key)
            payload[key] = str(path) if path else None
        except ERRORS as error:
            payload[key] = None
            payload[f"{key}_error"] = str(error)
    emit(args, payload, [
        f"资料库 · {payload['archive'] or payload.get('archive_error') or '尚未配置'}",
        f"微信下载 · {payload['wechat'] or payload.get('wechat_error') or '尚未配置'}",
        f"应用数据 · {PROJECT_ROOT}",
    ])
    return 0


def groups(args):
    if args.action == "list":
        if args.all:
            rows = load_group_states()
            emit(args, {name: {"folder": str(path), "state": state} for name, (path, state) in rows.items()},
                 [f"{name} · {path} · {GROUP_STATES[state]}" for name, (path, state) in rows.items()]
                 or ["尚未登记学习群。"])
            return 0
        registered = load_groups()
        payload = {name: str(path) for name, path in registered.items()}
        emit(args, payload, [f"{name} · {path}" for name, path in payload.items()] or ["尚未登记学习群。"])
        return 0
    if args.action in {"pause", "resume", "remove"}:
        state = {"pause": "paused", "resume": "active", "remove": "removed"}[args.action]
        name = args.group.strip()
        set_group_state(name, state)
        emit(args, {"group": name, "state": state}, [f"{name} · {GROUP_STATES[state]}"])
        return 0
    root = archive_root()
    name = args.group.strip()
    folder_name, children = group_folder_template(name)
    directory = args.folder.expanduser().absolute() if args.folder else root / folder_name
    if directory == root or not directory.is_relative_to(root):
        raise ValueError("请选择资料库内的独立子目录。")
    directory = safe_folder(root, directory.relative_to(root).as_posix())
    new_group = args.action == "add"
    saved = register_intake(
        name, directory, new_group=new_group, children=children if new_group and args.template else (),
        keyword_course="" if new_group and args.no_default_keywords else None,
    )
    emit(args, {"group": name, "folder": str(saved)}, [f"已登记接收目录 · {name} · {saved}"])
    return 0


def keywords(args):
    if args.group not in load_groups():
        raise ValueError("请先登记学习群。")
    if args.action == "set":
        terms = clean_keywords("\n".join(args.terms))
        if not terms:
            raise ValueError("请输入至少一个有效关键词。")
        save_keywords(args.group, terms, field=args.field)
    else:
        terms = load_keywords(args.group, args.field)
    emit(args, {"group": args.group, "field": args.field, "terms": terms},
         [f"{args.group} · {args.field}", *terms] if terms else ["暂无关键词。"])
    return 0


def candidates(args):
    store = KeywordStore()
    if args.action == "list":
        pending = store.pending() if store.database.is_file() else []
        emit(args, [asdict(item) for item in pending], [
            f"#{item.id} · {item.group or '待选群'} · {item.relative}"
            + "".join(f"\n  {field} · {'、'.join(words)}" for field, words in item.candidates.items() if words)
            for item in pending
        ] or ["暂无待选关键词。"])
        return 0
    pending = store.pending(args.id) if store.database.is_file() else []
    if not pending:
        raise ValueError("该候选记录不存在或已处理。")
    item = pending[0]
    if item.group and args.group and args.group != item.group:
        raise ValueError("该候选记录已关联其他学习群。")
    selected = {"filename": args.filename, "body": args.body}
    if not any(selected.values()):
        raise ValueError("请用 --filename 或 --body 指定要加入的候选词。")
    if any(set(words) - set(item.candidates.get(field, ())) for field, words in selected.items()):
        raise ValueError("所选词须来自该记录，请先用 candidates list 查看。")
    count = store.finish(item, selected, selected_group=args.group)
    emit(args, {"id": item.id, "added": count}, [f"已加入本群新增词库 · {count} 个"])
    return 0


def search(args):
    root = archive_root()
    index = LibrarySearch(GROUP_DATABASE.with_name("library-index.sqlite3"))
    if args.command == "index":
        index.refresh(root, lambda: False)
        when, count, unavailable = index.status(root)
        emit(args, {"updated": when, "files": count, "unreadable": unavailable},
             [f"已更新索引 · {count} 份 · {unavailable} 份正文不可读"])
        return 0
    if not (args.query.strip() or args.source or args.group or args.file_type or args.since or args.until):
        raise ValueError("请输入搜索词或设置筛选条件。")
    if index.status(root) is None:
        raise ValueError("请先运行 index 更新资料库索引。")
    hits = index.find(root, args.query, names_only=args.names_only, limit=args.limit, offset=args.offset,
                      source=args.source, group=args.group, file_type=args.file_type,
                      since=args.since, until=args.until)
    emit(args, [asdict(hit) for hit in hits], [
        hit.relative + (f"\n  {hit.excerpt}" if hit.excerpt else "") for hit in hits
    ] or ["没有匹配资料。"])
    return 0


def history(args):
    rows = RouteStore().history(args.group or "", args.limit, search=args.keyword, pending=args.pending,
                                origin_kind=LOCAL_ORIGIN if args.origin == "local" else ORIGINS.get(args.origin),
                                offset=args.offset, source_name=args.source)
    emit(args, [dict(zip(RECORD_FIELDS, row)) for row in rows], [
        f"#{id_} · {when} · {state} · {group or '未分组'} · {source}"
        + (f" → {target}" if target else "")
        for id_, when, group, source, target, _, state, _ in rows
    ] or ["没有匹配记录。"])
    return 0


def sources(args):
    store = SourceStore(GROUP_DATABASE)
    if args.action == "list":
        rows = store.list()
        emit(args, [{**asdict(row), "root": str(row.root)} for row in rows], [
            f"{row.name} · {row.root} · {row.target or row.group or '自动匹配'} · {MODES[row.mode]}"
            + ("" if row.enabled else " · 已暂停") for row in rows
        ] or ["尚未登记本地来源。"])
        return 0
    if args.action in {"pause", "resume"}:
        enabled = args.action == "resume"
        store.set_enabled(args.name, enabled)
        emit(args, {"name": args.name, "enabled": enabled}, [f"{args.name} · {'已启用' if enabled else '已暂停'}"])
        return 0
    root = archive_root()
    if args.action == "add":
        saved = store.save(Source(args.name, args.directory, args.group or "", args.mode,
                                  tuple(args.types), tuple(args.keyword), args.recursive or args.keep_tree,
                                  args.keep_tree, target=args.target or ""), root)
        emit(args, {**asdict(saved), "root": str(saved.root)}, [f"已保存来源 · {saved.name} · {saved.root}"])
        return 0
    config = (store.get(args.name) if args.action == "import" else
              folder_source(args.directory, group=args.group or "", target=args.target or "",
                            keep_tree=bool(args.keep_tree)))
    if args.keep_tree is not None:
        config = replace(config, keep_tree=args.keep_tree, recursive=config.recursive or args.keep_tree)
    if config.keep_tree and args.to is not None:
        config = replace(config, group="", target=args.to)
        args.to = None
    if config.keep_tree and not (config.group or config.target):
        raise ValueError("保留目录结构需要指定归档目录或课程。")
    args.files = source_paths(config, root)
    args.command = "archive"
    args.origin = "downloads"
    return archive(args, source_config=config)


def maintenance(args):
    if args.action == "check":
        result = check_profile()
        state = "可用" if result["fts5"] else "不可用"
        lines = [f"SQLite {result['sqlite']} · 全文索引 {state}"]
        lines.extend(f"{key} · {path or '尚未设置'}" for key, path in result["directories"].items())
        emit(args, result, lines + (result["issues"] or ["未发现配置或数据库问题。"]))
        return int(bool(result["issues"]))
    if args.action == "recover":
        result = recover_imports(archive_root(), RouteStore())
        emit(args, result, [f"补登记录 {result['recovered']} 条 · 未发布任务 {result['unpublished']} 条", *result["issues"]])
        return int(bool(result["issues"]))
    files = (backup_profile(args.package) if args.action == "backup"
             else restore_profile(args.package, args.directory))
    output = args.package if args.action == "backup" else args.directory
    emit(args, {"path": str(output.absolute()), "files": files}, [f"已保存 · {output.absolute()}"])
    return 0


def archive(args, source_config=None):
    destination = archive_root()
    store = RouteStore()
    pending_id = args.id if args.command == "resolve" else None
    pending_row = None
    if source_config is None and getattr(args, "source", None):
        source_config = SourceStore(GROUP_DATABASE).get(args.source)
    if pending_id is not None:
        rows = store.history(pending=True, record_id=pending_id, limit=1)
        if not rows or rows[0][4]:
            raise ValueError("该记录没有待复制的源文件，请先用 history --pending 查看。")
        pending_row = rows[0]
        args.files = [Path(pending_row[3])]
        args.origin = "wechat" if pending_row[7].get("origin_kind") != LOCAL_ORIGIN else "downloads"
    source_root = source_config.root if source_config else (watch_paths()[0] if args.origin == "wechat" else None)
    folder = safe_folder(destination, "" if args.to == "." else args.to) if args.to is not None else None
    registered = archive_groups(load_groups(), destination)
    matcher = None
    if pending_row is None:
        matcher = (SourceMatcher(source_config, registered, destination, store) if source_config else
                   RegisteredArchiveMatcher(registered, destination, store=store,
                                            use_library_keywords=args.origin == "downloads"))
    index = ArchiveIndex(destination)
    records, jobs, occupied, planned_copies = [], [], set(), {}
    for path in dict.fromkeys(args.files):
        item = {"source": str(path), "target": None}
        records.append(item)
        try:
            if source_config and not source_config.accepts(path):
                raise ValueError("文件不符合来源设置的类型或筛选词。")
            if pending_row is not None:
                plan = prepare_pending(pending_row, destination, index, source_root)
            else:
                plan = prepare_download(path.expanduser(), destination, matcher, index, source_root=source_root)
            target = folder / plan.source.name if folder is not None else plan.target
            item.update(source=str(plan.source), reason=plan.suggestion.reason)
            if target is None:
                item["status"] = "待选目录"
                continue
            safe_file(destination, target)
            duplicate = plan.duplicate or planned_copies.get(plan.sha256)
            if duplicate:
                item.update(target=str(duplicate), status="预计复用")
            else:
                predicted = target_name(target.parent, target.name, plan.sha256, occupied=occupied)
                item.update(target=str(safe_file(destination, predicted)), status="预计复制")
                occupied.add(predicted)
                planned_copies[plan.sha256] = predicted
            jobs.append((plan, target, item))
        except ERRORS as error:
            item.update(status="失败", error=str(error))
    if args.apply and jobs:
        index = ArchiveIndex(destination)
        for plan, target, item in jobs:
            try:
                result, group, root = commit_download(
                    plan, target, destination, registered, store, index, create_parents=True,
                    origin_kind=LOCAL_ORIGIN if source_config else ORIGINS[args.origin],
                    origin=source_root, pending_id=pending_id, source_name=source_config.name if source_config else "",
                    source_group=source_config.group if source_config else "",
                    reuse_only=folder is None and plan.suggestion.folder_uncertain,
                )
            except ERRORS as error:
                item.update(status="失败", error=str(error))
                continue
            item.update(target=str(result.path), status="已复制" if result.created else "已复用")
            if result.created and root is not None:
                try:
                    info = result.path.stat()
                    collect_review(KeywordStore(), group, root, result.path, (info.st_size, info.st_mtime_ns), explicit=True)
                except ERRORS as error:
                    item["keyword_warning"] = str(error)
    emit(args, {"applied": args.apply, "files": records}, [
        *([] if args.apply else ["归档预演 · 使用 --apply 执行"]),
        *(f"{row['status']} · {row['source']}"
          + (f" → {row['target']}" if row["target"] else "")
          + (f" · {row['error']}" if row.get("error") else "")
          + (" · 请用 --to 指定资料库内的相对目录" if row["status"] == "待选目录" else "")
          + (f"\n  {row['reason'].replace(chr(10), chr(10) + '  ')}" if not args.apply and row.get("reason") else "")
          + (f" · 候选词生成失败，{row['keyword_warning']}" if row.get("keyword_warning") else "")
          for row in records),
    ])
    return int(any(row["status"] == "失败" or (args.apply and row["status"] == "待选目录") for row in records))


def nonnegative(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("请输入非负整数。")
    return value


def positive(text):
    value = nonnegative(text)
    if not value:
        raise argparse.ArgumentTypeError("请输入正整数。")
    return value


def parser():
    root = argparse.ArgumentParser(prog="WeChatStudyManager-CLI", description="在本机配置、搜索和归档学习资料。")
    root.add_argument("--version", action="version", version=APP_VERSION)
    root.add_argument("--json", action="store_true", help="输出 JSON，须放在子命令前。")
    commands = root.add_subparsers(dest="command", required=True)

    path = commands.add_parser("paths", help="查看、创建或设置资料库和微信下载目录。")
    options = path.add_subparsers(dest="action", required=True)
    options.add_parser("show")
    for name in ("set-archive", "set-wechat"):
        options.add_parser(name).add_argument("directory", type=Path)
    create = options.add_parser("create-archive", help="新建资料库并添加对应课程的全部关键词。")
    create.add_argument("directory", type=Path)
    initial_keywords = create.add_mutually_exclusive_group()
    initial_keywords.add_argument("--keyword-pack", choices=sorted(KEYWORD_PACKS), metavar="词库名称")
    initial_keywords.add_argument("--no-default-keywords", action="store_true")
    options.add_parser("archive-keywords", help="查看当前资料库的文件名与正文关键词。")
    path.set_defaults(handler=paths)

    group = commands.add_parser("groups", help="查看、登记或更改学习群接收目录。")
    options = group.add_subparsers(dest="action", required=True)
    options.add_parser("list").add_argument("--all", action="store_true", help="同时列出暂停和移除的学习群。")
    add = options.add_parser("add")
    add.add_argument("group")
    add.add_argument("--folder", type=Path)
    add.add_argument("--template", action="store_true", help="一并生成课程模板的子目录。")
    add.add_argument("--no-default-keywords", action="store_true")
    change = options.add_parser("set-folder")
    change.add_argument("group")
    change.add_argument("folder", type=Path)
    for action in ("pause", "resume", "remove"):
        options.add_parser(action).add_argument("group")
    group.set_defaults(handler=groups)

    keyword = commands.add_parser("keywords", help="查看或替换学习群的识别关键词。")
    options = keyword.add_subparsers(dest="action", required=True)
    for name in ("list", "set"):
        sub = options.add_parser(name)
        sub.add_argument("group")
        sub.add_argument("--field", choices=("filename", "body"), default="filename")
        if name == "set":
            sub.add_argument("terms", nargs="+")
    keyword.set_defaults(handler=keywords)

    candidate = commands.add_parser("candidates", help="查看候选词或选择词加入群词库。")
    options = candidate.add_subparsers(dest="action", required=True)
    options.add_parser("list")
    accept = options.add_parser("accept")
    accept.add_argument("id", type=positive)
    accept.add_argument("--filename", action="append", default=[])
    accept.add_argument("--body", action="append", default=[])
    accept.add_argument("--group")
    candidate.set_defaults(handler=candidates)

    commands.add_parser("index", help="更新本地资料搜索索引。").set_defaults(handler=search)
    query = commands.add_parser("search", help="在索引中搜索文件名、目录或正文。")
    query.add_argument("query", nargs="?", default="")
    query.add_argument("--names-only", action="store_true")
    query.add_argument("--source")
    query.add_argument("--group")
    query.add_argument("--file-type")
    query.add_argument("--since", type=iso_date, metavar="YYYY-MM-DD", help="文件修改日期下限，包含当天。")
    query.add_argument("--until", type=iso_date, metavar="YYYY-MM-DD", help="文件修改日期上限，包含当天。")
    query.set_defaults(handler=search)
    log = commands.add_parser("history", help="查看分类历史或待处理记录。")
    log.add_argument("--group")
    log.add_argument("--keyword", default="")
    log.add_argument("--pending", action="store_true")
    log.add_argument("--origin", choices=(*ORIGINS, "local"))
    log.add_argument("--source")
    log.set_defaults(handler=history)
    for sub in (query, log):
        sub.add_argument("--limit", type=positive, default=30)
        sub.add_argument("--offset", type=nonnegative, default=0)

    copy = commands.add_parser("archive", help="预演选中文件的归档，使用 --apply 后复制。")
    copy.add_argument("files", nargs="+", type=Path)
    copy.add_argument("--origin", choices=ORIGINS, default="downloads")
    copy.add_argument("--source", help="使用登记的本地来源设置。")
    review = commands.add_parser("resolve", help="为一项待复制记录指定去向并预演。")
    review.add_argument("id", type=positive)
    for sub in (copy, review):
        sub.add_argument("--to", required=sub is review, help="资料库下的相对目录，点号代表资料库根目录。")
        sub.add_argument("--apply", action="store_true", help="按当前预演计算实际复制。")
        sub.set_defaults(handler=archive)
    source = commands.add_parser("sources", help="管理本地资料来源和批量导入。")
    actions = source.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    register = actions.add_parser("add", help="新增或更新命名来源。")
    register.add_argument("name")
    register.add_argument("directory", type=Path)
    routing = register.add_mutually_exclusive_group()
    routing.add_argument("--group", help="使用已登记课程的分类规则。")
    routing.add_argument("--target", help="直接指定资料库相对目录，点号表示资料库根目录。")
    register.add_argument("--mode", choices=MODES, default="review")
    register.add_argument("--types", nargs="+", default=[])
    register.add_argument("--keyword", action="append", default=[])
    register.add_argument("--recursive", action="store_true")
    register.add_argument("--keep-tree", action="store_true")
    for command in ("pause", "resume"):
        actions.add_parser(command).add_argument("name")
    import_named = actions.add_parser("import", help="预演或导入来源目录中的已有资料。")
    import_named.add_argument("name")
    import_folder = actions.add_parser("import-folder", help="预演或导入任意文件夹。")
    import_folder.add_argument("directory", type=Path)
    routing = import_folder.add_mutually_exclusive_group()
    routing.add_argument("--group", help="使用已登记课程的分类规则。")
    routing.add_argument("--target", help="直接指定资料库相对目录，点号表示资料库根目录。")
    for sub in (import_named, import_folder):
        sub.add_argument("--to")
        sub.add_argument("--keep-tree", action=argparse.BooleanOptionalAction)
        sub.add_argument("--apply", action="store_true")
    source.set_defaults(handler=sources)
    admin = commands.add_parser("maintenance", help="检查、备份、恢复配置与归档记录。")
    actions = admin.add_subparsers(dest="action", required=True)
    actions.add_parser("check")
    actions.add_parser("recover")
    actions.add_parser("backup").add_argument("package", type=Path)
    restore = actions.add_parser("restore")
    restore.add_argument("package", type=Path)
    restore.add_argument("directory", type=Path)
    admin.set_defaults(handler=maintenance)
    return root


def iso_date(value):
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("请输入有效日期 YYYY-MM-DD。") from error


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    try:
        return args.handler(args)
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    except ERRORS as error:
        print(f"操作未完成 · {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
