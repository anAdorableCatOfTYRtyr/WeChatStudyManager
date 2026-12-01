import argparse
import json
import os
import sqlite3
import stat
import sys
import time
from datetime import datetime
from pathlib import Path

from config.settings import PROJECT_ROOT
from core.algebra_review import assess, choose_target
from core.archive_routes import pick_folder, preview, suggest_folder


ARCHIVE_LOG = PROJECT_ROOT / "logs" / "archive.jsonl"


def snapshot(root: Path, *, recursive=True) -> dict[Path, tuple[int, int]]:
    files = {}
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(info.st_mode) or (
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    continue
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    if recursive:
                        pending.append(path)
                elif stat.S_ISREG(info.st_mode) and not entry.name.startswith("~$") and path.suffix.lower() not in {
                    ".tmp", ".part", ".download", ".crdownload",
                }:
                    files[path] = (info.st_size, info.st_mtime_ns)
    return files


def log_archive(source: Path, target: Path, *, status: str, error=None) -> None:
    entry = {
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": str(source),
        "destination": str(target),
        "status": status,
    }
    if error is not None:
        entry["error"] = str(error)
    try:
        ARCHIVE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with ARCHIVE_LOG.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except (OSError, UnicodeError) as log_error:
        print(f"无法写入归档日志：{log_error}", file=sys.stderr, flush=True)


def copy_confirmed(source: Path, target: Path, signature: tuple[int, int], destination: Path, *,
                   expected=None, source_root=None):
    from archive_backlog import ArchiveSuggestion
    from core.download_archive import DownloadPlan, archive_groups, commit_download
    from core.library_reclassify import ArchiveIndex, hash_file
    from database.groups import load_groups
    from database.subcategory import RouteStore

    attempts = 6
    try:
        for attempt in range(attempts):
            if not is_unchanged(source, signature):
                raise OSError("文件已变化，请等下载完成后重新确认。")
            try:
                plan = DownloadPlan(source, signature, expected or hash_file(source),
                                    ArchiveSuggestion((), target, "人工确认", False))
                result, _, _ = commit_download(plan, target, destination, archive_groups(load_groups(), destination),
                                               RouteStore(), ArchiveIndex(destination),
                                               origin=source_root, origin_kind="微信下载目录")
                break
            except OSError as error:
                if getattr(error, "winerror", None) not in {32, 33} or attempt + 1 == attempts:
                    raise
                time.sleep(2)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        log_archive(source, target, status="failed", error=error)
        raise
    log_archive(source, result.path, status="copied" if result.created else "reused")
    return result


def is_unchanged(path: Path, signature: tuple[int, int]) -> bool:
    info = path.lstat()
    return (
        stat.S_ISREG(info.st_mode)
        and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        and (info.st_size, info.st_mtime_ns) == signature
    )


def suggest_target(path: Path, destination: Path) -> Path:
    return suggest_folder(path, destination) / path.name


def confirm_target(path: Path, relative: Path, target: Path, destination: Path) -> Path | None:
    while True:
        answer = input(
            f"将 {relative} 复制到 {target}？[y 确认 / m 改目录 / p 预览 PDF / 回车跳过] "
        ).strip().lower()
        if answer == "m":
            folder = pick_folder(destination)
            if folder is not None:
                target = folder / path.name
        elif answer == "p":
            if path.suffix.lower() == ".pdf":
                preview(path)
            else:
                print("请在资源管理器中查看此类型的文件。")
        else:
            return target if answer == "y" else None


def watch(source: Path, destination: Path, *, popup: bool = False) -> None:
    previous = snapshot(source)
    seen = set(previous)
    stable = {}
    print(f"正在监看：{source}\n目标目录：{destination}\n按 Ctrl+C 停止。", flush=True)
    while True:
        time.sleep(2)
        try:
            current = snapshot(source)
        except OSError as error:
            print(f"暂时无法扫描：{error}", flush=True)
            stable.clear()
            continue
        seen.intersection_update(current)
        stable = {
            path: stable.get(path, 0) + 1 if previous.get(path) == signature else 0
            for path, signature in current.items() if path not in seen
        }
        previous = current
        for path, intervals in stable.items():
            if intervals < 2:
                continue
            relative = path.relative_to(source)
            target = suggest_target(path, destination)
            candidate, suggestion, reason = assess(path)
            if popup:
                from ui.archive_dialog import confirm_archive

                target = confirm_archive(
                    path, relative, destination, target.parent, candidate, suggestion, reason,
                    require_choice=target.parent == destination and suggestion is None,
                )
            else:
                if candidate:
                    target = choose_target(path, destination, suggestion, reason)
                if target is not None:
                    target = confirm_target(path, relative, target, destination)
            if target is None:
                seen.add(path)
                continue
            try:
                # The download may have changed while the prompt was open.
                if not is_unchanged(path, current[path]):
                    stable[path] = 0
                    continue
                if not path.resolve(strict=True).is_relative_to(source):
                    raise OSError("来源路径已离开监看目录。")
                if not target.parent.resolve(strict=True).is_relative_to(destination):
                    raise OSError("目标路径已离开归档目录。")
                result = copy_confirmed(path, target, current[path], destination, source_root=source)
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                print(f"复制未完成：{relative}（{error}）")
                if popup:
                    from ui.archive_dialog import show_move_error

                    show_move_error(error)
            else:
                print(f"{'已复制' if result.created else '复用副本'}：{result.path}")
            seen.add(path)


def archive_existing_zip(source: Path, destination: Path) -> None:
    from ui.archive_dialog import choose_zip, confirm_archive, show_move_error

    path = choose_zip(source)
    if path is None:
        return
    try:
        if path.suffix.lower() != ".zip" or not path.resolve(strict=True).is_relative_to(source):
            raise OSError("请选择微信监看目录内的 ZIP 文件。")
        info = path.lstat()
        signature = (info.st_size, info.st_mtime_ns)
        suggested = suggest_folder(path, destination)
        target = confirm_archive(
            path, path.relative_to(source), destination, suggested, False, None, "",
            require_choice=suggested == destination,
        )
        if target is None:
            return
        if not path.resolve(strict=True).is_relative_to(source):
            raise OSError("来源路径已离开监看目录。")
        if not target.parent.resolve(strict=True).is_relative_to(destination):
            raise OSError("目标路径已离开归档目录。")
        result = copy_confirmed(path, target, signature, destination, source_root=source)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        show_move_error(error)
    else:
        print(f"{'已复制' if result.created else '复用副本'}：{result.path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="监看微信下载目录，询问后复制新增文件。")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--check", action="store_true", help="检查路径并退出。")
    parser.add_argument("--popup", action="store_true", help="用图形窗口确认归档。")
    parser.add_argument("--archive-zip", action="store_true", help="选择并整理已下载的 ZIP。")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("此入口适用于 Windows。")
    try:
        source = args.source.resolve(strict=True)
        destination = args.destination.resolve(strict=True)
        if not source.is_dir() or not destination.is_dir():
            parser.error("来源和目标都必须是已存在的文件夹。")
        if destination.is_relative_to(source) or source.is_relative_to(destination):
            parser.error("来源和目标目录不能重叠。")
        if args.check:
            print(f"来源目录：{source}\n目标目录：{destination}")
            return
        if args.archive_zip:
            archive_existing_zip(source, destination)
            return
        watch(source, destination, popup=args.popup)
    except (KeyboardInterrupt, EOFError):
        print("\n已停止监看。")
    except OSError as error:
        parser.exit(1, f"无法启动监看：{error}\n")


if __name__ == "__main__":
    main()
