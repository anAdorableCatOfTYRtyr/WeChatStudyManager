import argparse
import os
import sqlite3
import stat
import sys
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, time
from pathlib import Path
from unicodedata import normalize

from config.settings import SUPPORTED_EXTENSIONS
from core.collector import FileFilter, scan_file_info
from core.file_format import detect_format, expected_format
from core.reports import ReportRow, write_report
from database.groups import load_groups, save_group


def modified_since(value: str) -> float:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        cutoff = datetime.combine(day, time.min).timestamp()
        datetime.fromtimestamp(cutoff)
        return cutoff
    except (OSError, OverflowError, ValueError):
        raise argparse.ArgumentTypeError("请输入可用日期，格式为 YYYY-MM-DD。") from None


def read_groups() -> dict[str, Path] | None:
    try:
        return load_groups()
    except (sqlite3.Error, OSError) as error:
        print(f"无法读取微信群配置：{error}", file=sys.stderr)
        return None


def print_groups(groups: dict[str, Path], *, numbered: bool = False) -> None:
    if not groups:
        print("还没有保存微信群目录。")
    for number, (name, directory) in enumerate(groups.items(), start=1):
        prefix = f"{number}. " if numbered else ""
        print(f"{prefix}{name} → {directory}")


def register_group(name: str, folder: str) -> int:
    name = name.strip()
    if not name or not folder.strip():
        print("群名和目录不能为空。", file=sys.stderr)
        return 2
    intake = validate_directory(Path(folder))
    if intake is None:
        return 2
    try:
        save_group(name, intake)
    except (sqlite3.Error, OSError) as error:
        print(f"无法保存微信群配置：{error}", file=sys.stderr)
        return 1
    print(f"已保存：{name} → {intake}")
    return 0


def run_menu() -> int:
    try:
        while True:
            print(
                "\n微信学习资料管理器\n"
                "1. 保存或更新群目录\n"
                "2. 查看已保存的群目录\n"
                "3. 扫描指定群\n"
                "4. 扫描全部已配置群\n"
                "5. 在全部群中按文件名搜索\n"
                "6. 导出全部群的 CSV 清单\n"
                "7. 检查已保存的群目录\n"
                "8. 按文件修改日期筛选全部群\n"
                "9. 临时扫描一个文件夹\n"
                "10. 按子文件夹汇总一个目录\n"
                "11. 导出指定文件夹的 CSV 清单\n"
                "12. 检查一个文件夹中的同名文件\n"
                "13. 核验一个文件夹中的文件格式\n"
                "14. 核验文件格式并导出 CSV 清单\n"
                "0. 退出"
            )
            choice = input("请选择操作：").strip()
            if choice == "0":
                return 0
            if choice == "1":
                name = input("微信群名：")
                register_group(name, prompt_for_folder())
            elif choice in {"9", "10", "11", "12", "13", "14"}:
                folder = prompt_for_folder()
                if folder:
                    scan_selection(
                        ((None, Path(folder)),),
                        summary=choice in {"10", "11", "14"},
                        export_csv=choice in {"11", "14"},
                        same_name=choice == "12",
                        verify_formats=choice in {"13", "14"},
                    )
            elif choice in {"2", "3", "4", "5", "6", "7", "8"}:
                groups = read_groups()
                if groups is None:
                    continue
                if choice == "2":
                    print_groups(groups)
                elif choice == "3":
                    select_group(groups)
                elif choice == "7":
                    check_group_directories(groups)
                elif choice == "5" and groups:
                    keyword = input("请输入文件名关键词，或直接按回车返回：").strip()
                    if keyword:
                        scan_selection(groups.items(), batch=True, filters=FileFilter(keyword=keyword))
                elif choice == "8" and groups:
                    day = input("从哪天开始（YYYY-MM-DD），或直接按回车返回：").strip()
                    if day:
                        try:
                            cutoff = modified_since(day)
                        except argparse.ArgumentTypeError as error:
                            print(error, file=sys.stderr)
                        else:
                            scan_selection(
                                groups.items(), batch=True, filters=FileFilter(modified_since=cutoff),
                            )
                else:
                    scan_selection(groups.items(), batch=True, export_csv=choice == "6")
            else:
                print("请输入 0 到 13。")
    except (EOFError, KeyboardInterrupt):
        print("\n已退出菜单。")
        return 0


def prompt_for_folder() -> str:
    text = input("文件夹路径（可粘贴从资源管理器复制的路径）：").strip()
    if text.startswith('"') and text.endswith('"'):
        return text[1:-1]
    return text


def select_group(groups: dict[str, Path]) -> None:
    print_groups(groups, numbered=True)
    if not groups:
        return
    names = {str(number): name for number, name in enumerate(groups, start=1)}
    while True:
        choice = input("请输入群编号，或直接按回车返回：").strip()
        if not choice:
            return
        if choice in names:
            name = names[choice]
            scan_selection(((name, groups[name]),))
            return
        print(f"请输入 1 到 {len(names)} 之间的群编号。")


def validate_directory(directory: Path) -> Path | None:
    try:
        directory = directory.expanduser().absolute()
        if stat.S_ISDIR(directory.stat().st_mode):
            return directory
    except (FileNotFoundError, NotADirectoryError):
        pass
    except (OSError, RuntimeError, ValueError) as error:
        print(f"无法访问待整理目录：{error}", file=sys.stderr)
        return None
    print(f"待整理目录不存在或不是文件夹：{directory}", file=sys.stderr)
    return None


def check_group_directories(groups: dict[str, Path]) -> int:
    if not groups:
        print("还没有保存微信群目录。")
        return 0

    valid: dict[str, Path] = {}
    for name, directory in groups.items():
        print(f"{name} → {directory}", flush=True)
        intake = validate_directory(directory)
        if intake is None:
            continue
        try:
            resolved = intake.resolve(strict=True)
            with os.scandir(resolved):
                pass
        except (OSError, RuntimeError, ValueError) as error:
            print(f"  无法打开目录：{error}", file=sys.stderr)
        else:
            valid[name] = resolved
            print("  目录可用")

    pairs = 0
    items = list(valid.items())
    for position, (name, directory) in enumerate(items):
        for other_name, other_directory in items[position + 1:]:
            if directory.is_relative_to(other_directory) or other_directory.is_relative_to(directory):
                pairs += 1
                print(f"目录重叠：{name} 与 {other_name}。批量扫描时，部分文件可能同时出现在两个群的结果里。")
    invalid = len(groups) - len(valid)
    print(f"检查完毕：{len(valid)} 个可用，{invalid} 个不可用，{pairs} 对目录重叠。")
    return 1 if invalid else 0


def scan_selection(
    directories: Iterable[tuple[str | None, Path]],
    *,
    filters: FileFilter = FileFilter(),
    batch: bool = False,
    export_csv: bool = False,
    summary: bool = False,
    same_name: bool = False,
    verify_formats: bool = False,
) -> int:
    rows: list[ReportRow] | None = [] if export_csv else None
    succeeded = failed = status = 0
    for name, directory in directories:
        if batch:
            print()
        if name is not None:
            print(f"微信群：{name}", flush=True)
        status = scan_directory(
            directory, group_name=name, filters=filters, rows=rows,
            summary=summary, same_name=same_name, verify_formats=verify_formats,
        )
        if status:
            failed += 1
        else:
            succeeded += 1

    if not (succeeded or failed):
        print("还没有保存微信群目录。请使用 --set-group 添加。", file=sys.stderr)
        return 2
    if batch:
        print(f"\n群扫描汇总：成功 {succeeded} 个，失败 {failed} 个。")
        status = 1 if failed else 0
    if rows is not None:
        if status:
            print("扫描未完成，未生成 CSV 清单。", file=sys.stderr)
        else:
            try:
                report = write_report(rows, include_formats=verify_formats)
            except (OSError, UnicodeError) as error:
                print(f"无法保存 CSV 清单：{error}", file=sys.stderr)
                return 1
            print(f"CSV 清单已保存：{report}")

    return status


def scan_directory(
    directory: Path, *, group_name: str | None, filters: FileFilter,
    rows: list[ReportRow] | None, summary: bool, same_name: bool, verify_formats: bool,
) -> int:
    intake = validate_directory(directory)
    if intake is None:
        return 2
    print(f"扫描目录：{intake}", flush=True)
    if filters.keyword:
        print(f"文件名关键词：{filters.keyword}")
    if filters.extensions != SUPPORTED_EXTENSIONS:
        print("文件类型筛选：" + "、".join(sorted(filters.extensions)))
    if filters.modified_since is not None:
        day = datetime.fromtimestamp(filters.modified_since).date()
        print(f"修改日期从 {day} 起")
    errors = 0

    def report_error(error: OSError) -> None:
        nonlocal errors
        errors += 1
        print(f"无法读取，已跳过：{error}", file=sys.stderr)

    counts: Counter[str] = Counter()
    folders: Counter[str] = Counter()
    names: dict[str, list[Path]] = {}
    verified = mismatched = unidentified = unreadable = 0
    for file in scan_file_info(intake, on_error=report_error, filters=filters):
        relative = file.path.relative_to(intake)
        counts[file.extension] += 1
        detected = None
        format_status = ""
        if verify_formats:
            try:
                detected = detect_format(file.path)
            except OSError as error:
                unreadable += 1
                format_status = "无法读取"
                report_error(error)
            else:
                expected = expected_format(file.extension)
                if detected == expected:
                    verified += 1
                    format_status = "一致"
                elif detected is None:
                    unidentified += 1
                    format_status = "无法识别"
                    print(f"  无法识别格式：{relative}（扩展名为 {file.extension}）")
                else:
                    mismatched += 1
                    format_status = "不符"
                    print(f"  格式不符：{relative}（扩展名对应 {expected}，识别为 {detected}）")
        if summary:
            folders[relative.parts[0] if len(relative.parts) > 1 else "."] += 1
        elif not (same_name or verify_formats):
            print(f"  {relative}")
        if same_name:
            key = normalize("NFC", relative.name).casefold()
            names.setdefault(key, []).append(relative)
        if rows is not None:
            rows.append(ReportRow(
                group_name or "", intake, relative, file.size_bytes, file.modified_at,
                detected_format=detected, format_status=format_status,
            ))

    total = sum(counts.values())
    if filters != FileFilter():
        print(f"共找到 {total} 个符合条件的文件。")
    else:
        print(f"共找到 {total} 个支持的文件。")
    if counts:
        print("按类型统计：" + "，".join(
            f"{extension} {counts[extension]}" for extension in sorted(counts)
        ))
    if verify_formats:
        print(f"格式核验：{verified} 份一致，{mismatched} 份不符，{unidentified} 份无法识别，{unreadable} 份无法读取。")
    if folders:
        print("按一级子文件夹统计：")
        for folder, count in folders.most_common():
            label = "扫描目录本身" if folder == "." else folder
            print(f"  {label}  {count}")
    if same_name:
        matches = [paths for paths in names.values() if len(paths) > 1]
        print(f"发现 {len(matches)} 组同名文件。")
        for paths in matches:
            print(f"  {paths[0].name}（{len(paths)} 份）")
            for path in paths:
                print(f"    {path}")
    if errors:
        print(f"扫描未完整结束，共有 {errors} 处读取错误。", file=sys.stderr)
        return 1
    return 0
