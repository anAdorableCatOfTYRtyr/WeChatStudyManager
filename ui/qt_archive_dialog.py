from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QInputDialog, QLabel, QLineEdit, QMessageBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from core.archive_routes import available_folders, preview
from core.subcategory import PENDING, safe_folder, search_key


class StopReview(Exception):
    pass


def request_new_folder(parent, destination, base):
    name, accepted = QInputDialog.getText(parent, "新建子文件夹", f"在以下位置新建子文件夹\n{base}\n\n请输入文件夹名称")
    if not accepted:
        return None
    name = name.strip()
    try:
        if not name or name in {".", ".."} or "/" in name or "\\" in name:
            raise ValueError("请输入一个子文件夹名称。")
        relative = (base / name).relative_to(destination).as_posix()
        folder = safe_folder(destination, relative)
        if folder.exists():
            raise ValueError("该位置已有同名文件夹，可直接选择它。")
    except (OSError, ValueError, RuntimeError) as error:
        QMessageBox.warning(parent, "无法使用此文件夹名称", str(error))
        return None
    return folder


def confirm_archive(
    path, relative, destination, suggested, candidate, category, reason,
    *, allow_stop=False, require_choice=False, folder_uncertain=False, skip_label="跳过",
    title="归档微信下载的文件", preview_only=False,
):
    folders = available_folders(destination)
    if suggested not in folders and suggested.is_relative_to(destination):
        folders.append(suggested)
    dialog = QDialog()
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(580)
    layout = QVBoxLayout(dialog)
    filename = QLabel(str(relative))
    filename.setTextFormat(Qt.TextFormat.PlainText)
    filename.setWordWrap(True)
    layout.addWidget(filename)
    if reason:
        note = QLabel(reason)
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        layout.addWidget(note)
    if require_choice or folder_uncertain:
        prompt = QLabel("没有确定的归档目录。是否在学习资料库中新建子文件夹？")
        prompt.setWordWrap(True)
        layout.addWidget(prompt)
    search = QLineEdit()
    search.setPlaceholderText("按名称搜索归档文件夹")
    layout.addWidget(search)
    chooser = QTreeWidget()
    chooser.setHeaderLabels(["归档目录"])
    chooser.setMinimumHeight(200)
    layout.addWidget(chooser)

    buttons = QDialogButtonBox()
    confirm = buttons.addButton("采用此目录" if preview_only else "确认复制", QDialogButtonBox.ButtonRole.AcceptRole)
    new_folder = buttons.addButton("新建子文件夹…", QDialogButtonBox.ButtonRole.ActionRole)
    skip = buttons.addButton(skip_label, QDialogButtonBox.ButtonRole.ActionRole)
    if path.suffix.lower() == ".pdf":
        pdf = buttons.addButton("预览 PDF", QDialogButtonBox.ButtonRole.ActionRole)
        pdf.clicked.connect(lambda: preview(path))
    if allow_stop:
        stop = buttons.addButton("结束本轮", QDialogButtonBox.ButtonRole.RejectRole)
        stop.clicked.connect(dialog.reject)
    layout.addWidget(buttons)

    def selected():
        item = chooser.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def refresh(query="", initial=False, preferred=None):
        previous = str(preferred) if preferred is not None else selected()
        if initial:
            previous = None if require_choice else str(suggested)
        chooser.clear()
        items = {}
        matches = []
        for folder in folders:
            label = "目标顶层" if folder == destination else folder.relative_to(destination).as_posix()
            if search_key(query) in search_key(label):
                matches.append(folder)
        visible = {destination}
        for folder in matches:
            visible.add(folder)
            visible.update(parent for parent in folder.parents if parent.is_relative_to(destination))
        for folder in sorted(visible, key=lambda item: (len(item.parts), str(item).casefold())):
            label = "目标顶层" if folder == destination else folder.name
            item = QTreeWidgetItem([label + ("（将创建）" if not folder.is_dir() else "")])
            if folder in matches:
                item.setData(0, Qt.ItemDataRole.UserRole, str(folder))
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            if folder == destination:
                chooser.addTopLevelItem(item)
            else:
                items[folder.parent].addChild(item)
            items[folder] = item
        choice = next((folder for folder in matches if str(folder) == previous), None)
        if choice is None and query and len(matches) == 1:
            choice = matches[0]
        chooser.expandAll()
        chooser.setCurrentItem(items.get(choice))
        confirm.setEnabled(selected() is not None)

    def choose_new_folder():
        current = selected()
        base = Path(current) if current else destination
        if base.name == PENDING:
            base = base.parent
        if not base.is_dir():
            base = destination
        folder = request_new_folder(dialog, destination, base)
        if folder is not None:
            if folder not in folders:
                folders.append(folder)
            search.clear()
            refresh(preferred=folder)

    new_folder.clicked.connect(choose_new_folder)
    chooser.currentItemChanged.connect(lambda *_: confirm.setEnabled(selected() is not None))
    chooser.itemDoubleClicked.connect(lambda *_: dialog.accept() if selected() else None)
    search.textChanged.connect(refresh)
    refresh(initial=True)
    buttons.accepted.connect(dialog.accept)
    skip.clicked.connect(lambda: dialog.done(2))
    skip.setDefault(True)
    skip.setFocus()
    result = dialog.exec()
    if result == QDialog.DialogCode.Accepted:
        folder = next((folder for folder in folders if str(folder) == selected()), None)
        if folder is not None:
            relative = folder.relative_to(destination).as_posix() if folder != destination else ""
            return safe_folder(destination, relative, create=not preview_only) / path.name
    if result == QDialog.DialogCode.Rejected and allow_stop:
        raise StopReview
    return None


def show_move_error(error):
    QMessageBox.warning(None, "复制未完成", str(error))


def retry_locked_file(filename):
    dialog = QMessageBox()
    dialog.setIcon(QMessageBox.Icon.Warning)
    dialog.setWindowTitle("文件正在使用")
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText(
        f"「{filename}」仍被其他程序占用。请关闭该文件的微信预览或阅读器窗口，再点击重试。"
    )
    retry = dialog.addButton("重试", QMessageBox.ButtonRole.AcceptRole)
    skip = dialog.addButton("跳过", QMessageBox.ButtonRole.RejectRole)
    dialog.setDefaultButton(skip)
    dialog.setEscapeButton(skip)
    dialog.exec()
    return dialog.clickedButton() == retry






