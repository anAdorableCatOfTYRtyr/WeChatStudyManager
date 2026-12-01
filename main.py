import argparse
import os
import sys
from pathlib import Path

from config.settings import DEFAULT_INTAKE_DIR, SUPPORTED_EXTENSIONS
from core.collector import FileFilter
from ui.terminal import (
    check_group_directories,
    modified_since,
    print_groups,
    read_groups,
    register_group,
    run_menu,
    scan_selection,
)


def main() -> int:
    if sys.argv[1:2] == ["--cli"]:
        from cli_entry import main as command_main

        return command_main(sys.argv[2:])
    if sys.argv[1:] == ["--gui"]:
        try:
            from ui.desktop import main as desktop_main
        except ModuleNotFoundError as error:
            if error.name != "PySide6":
                raise
            print("请用 Python 3.11 或 3.12 安装 requirements-gui.txt 中的界面依赖。", file=sys.stderr)
            return 1
        return desktop_main()

    parser = argparse.ArgumentParser(description="只读扫描微信学习资料目录。")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--intake",
        type=Path,
        metavar="目录",
        help="待整理目录。也可设置 WECHAT_STUDY_INTAKE 环境变量。",
    )
    selection.add_argument("--group", metavar="群名", help="扫描指定微信群对应的目录。")
    selection.add_argument(
        "--set-group", nargs=2, metavar=("群名", "目录"),
        help="新增或更新微信群与本地目录的对应关系。",
    )
    selection.add_argument("--list-groups", action="store_true", help="查看已保存的群名和目录。")
    selection.add_argument("--check-groups", action="store_true", help="检查已配置的群目录是否可用或重叠。")
    selection.add_argument("--all-groups", action="store_true", help="逐个扫描所有已配置的微信群目录。")
    selection.add_argument("--menu", action="store_true", help="打开交互菜单。")
    parser.add_argument("--find", metavar="关键词", help="按文件名搜索，可与目录或群扫描选项一起用。")
    parser.add_argument(
        "--type", metavar="扩展名", nargs="+",
        help="只显示指定类型，可输入多个扩展名，例如 --type pdf docx。",
    )
    parser.add_argument(
        "--since", type=modified_since, metavar="YYYY-MM-DD",
        help="只显示从指定日期起修改过的文件，包含当天。",
    )
    parser.add_argument("--export-csv", action="store_true", help="将扫描结果另存为 CSV 清单。")
    parser.add_argument("--summary", action="store_true", help="按一级子文件夹汇总，省略逐个文件名。")
    parser.add_argument("--same-name", action="store_true", help="列出扫描目录内各处出现的同名文件。")
    parser.add_argument("--verify-formats", action="store_true", help="只读核对文件签名或文档包结构。")
    args = parser.parse_args()

    if (args.find is not None or args.type or args.since is not None or args.export_csv or args.summary or args.same_name or args.verify_formats) and (
        args.menu or args.set_group or args.list_groups or args.check_groups
    ):
        parser.error("--find、--type、--since、--export-csv、--summary、--same-name 和 --verify-formats 适用于扫描操作。")
    extensions = SUPPORTED_EXTENSIONS
    if args.type:
        extensions = frozenset("." + value.lower().removeprefix(".") for value in args.type)
        unsupported = extensions - SUPPORTED_EXTENSIONS
        if unsupported:
            parser.error("不支持的文件类型：" + "、".join(sorted(unsupported)))
    keyword = args.find.strip() if args.find is not None else ""
    if args.find is not None and not keyword:
        parser.error("搜索关键词不能为空。")
    filters = FileFilter(keyword=keyword, extensions=extensions, modified_since=args.since)

    if args.menu:
        return run_menu()
    if args.set_group:
        return register_group(*args.set_group)
    if args.group is None and not (args.all_groups or args.list_groups or args.check_groups):
        intake = args.intake or Path(os.environ.get("WECHAT_STUDY_INTAKE") or DEFAULT_INTAKE_DIR)
        return scan_selection(
            ((None, intake),), filters=filters, export_csv=args.export_csv,
            summary=args.summary, same_name=args.same_name, verify_formats=args.verify_formats,
        )

    groups = read_groups()
    if groups is None:
        return 1
    if args.list_groups:
        print_groups(groups)
        return 0
    if args.check_groups:
        return check_group_directories(groups)
    if args.all_groups:
        return scan_selection(
            groups.items(), batch=True, filters=filters, export_csv=args.export_csv,
            summary=args.summary, same_name=args.same_name, verify_formats=args.verify_formats,
        )

    name = args.group.strip()
    if name not in groups:
        print(f"群名未配置：{name}。请使用 --list-groups 查看或 --set-group 添加。", file=sys.stderr)
        return 2
    return scan_selection(
        ((name, groups[name]),), filters=filters, export_csv=args.export_csv,
        summary=args.summary, same_name=args.same_name, verify_formats=args.verify_formats,
    )


if __name__ == "__main__":
    sys.exit(main())

