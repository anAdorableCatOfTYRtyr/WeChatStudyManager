from pathlib import Path

from PySide6.QtWidgets import QApplication, QFileDialog

from core.algebra_review import FOLDERS
from ui.qt_archive_dialog import StopReview, confirm_archive as confirm_qt, show_move_error as show_qt_error


_legacy_app = None


def ensure_application():
    global _legacy_app
    if QApplication.instance() is None:
        _legacy_app = QApplication([])


def confirm_archive(
    path, relative, destination, suggested, candidate, category, reason,
    *, allow_stop=False, require_choice=False,
):
    ensure_application()
    if candidate and category in FOLDERS:
        proposed = destination / "高等代数" / FOLDERS[category]
        if proposed.is_dir():
            suggested = proposed
    return confirm_qt(path, relative, destination, suggested, candidate, category, reason,
                      allow_stop=allow_stop, require_choice=require_choice)


def choose_zip(source):
    ensure_application()
    value, _ = QFileDialog.getOpenFileName(None, "选择已下载的微信 ZIP", str(source), "ZIP 压缩包 (*.zip)")
    return Path(value) if value else None


def show_move_error(error):
    ensure_application()
    show_qt_error(error)
