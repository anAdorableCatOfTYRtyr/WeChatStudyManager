from pathlib import Path

from config.settings import PROJECT_ROOT


def ask_directory(label: str, config_file: Path) -> Path:
    current = config_file.read_text(encoding="utf-16").strip() if config_file.exists() else ""
    hint = f"（回车保留 {current}）" if current else ""
    raw = input(f"{label}{hint}：").strip().strip('"') or current
    if not raw:
        raise ValueError(f"请输入{label}。")
    directory = Path(raw).expanduser().resolve(strict=True)
    if not directory.is_dir():
        raise ValueError(f"请选择文件夹：{directory}")
    return directory


def main() -> int:
    source_config = PROJECT_ROOT / "watch-source.txt"
    destination_config = PROJECT_ROOT / "watch-destination.txt"
    try:
        source = ask_directory("微信下载目录", source_config)
        destination = ask_directory("整理目标目录", destination_config)
        if source.is_relative_to(destination) or destination.is_relative_to(source):
            raise ValueError("来源和目标目录不能重叠。")
        source_config.write_text(str(source) + "\n", encoding="utf-16")
        destination_config.write_text(str(destination) + "\n", encoding="utf-16")
    except (OSError, UnicodeError, ValueError) as error:
        print(f"配置失败：{error}")
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\n已取消配置。")
        return 1
    print("路径配置已保存。现在可以运行 Start-WeChatWatch.cmd。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
