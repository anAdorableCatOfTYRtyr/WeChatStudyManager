import sqlite3
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from PySide6.QtWidgets import QApplication

from ui.desktop import configure_application, main


def review_recent(source, destination, report):
    from archive_backlog import review

    with Path(report).open("w", encoding="utf-8") as output, redirect_stdout(output), redirect_stderr(output):
        try:
            source = Path(source).resolve(strict=True)
            destination = Path(destination).resolve(strict=True)
            if not source.is_dir() or not destination.is_dir():
                raise ValueError("微信下载目录和资料库目录应为现有文件夹。")
            if source.is_relative_to(destination) or destination.is_relative_to(source):
                raise ValueError("微信下载目录和资料库目录不能重叠。")
            app = QApplication.instance()
            if app is None:
                app = QApplication([])
                configure_application(app)
            return review(source, destination, recent_days=7, qt=True, registered_only=True, include_unmatched=True)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            print(f"整理未完成 · {error}")
            return 1


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 4 and args[0] == "--review-recent":
        raise SystemExit(review_recent(*args[1:]))
    raise SystemExit(main())
