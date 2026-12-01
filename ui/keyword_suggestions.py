import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QVBoxLayout,
)

from core.keyword_learning import collect_review
from core.keywords import normalized
from database.group_settings import load_keywords
from database.groups import load_groups
from database.keyword_learning import KeywordStore


ERRORS = (OSError, RuntimeError, ValueError, sqlite3.Error)
FIELDS = {"filename": "来自文件名", "body": "来自正文"}


def plain_label(text):
    result = QLabel()
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setText(text)
    result.setWordWrap(True)
    return result


def review_keywords(store, review, parent=None):
    dialog = QDialog(parent)
    dialog.setWindowTitle("资料候选关键词")
    dialog.setMinimumWidth(500)
    layout = QVBoxLayout(dialog)
    destination = f"「{review.group}」" if review.group else "所选学习群"
    layout.addWidget(plain_label(
        f"从「{Path(review.relative).name}」提取的候选词。勾选后可保存到{destination}的本群新增词库。"
    ))
    group_picker = None
    if not review.group:
        group_picker = QComboBox()
        group_picker.setAccessibleName("候选关键词所属学习群")
        group_picker.addItem("请选择学习群", "")
        for group in load_groups():
            group_picker.addItem(group, group)
        layout.addWidget(group_picker)
    choices = {}
    for field, title in FIELDS.items():
        existing = {
            normalized(word) for word in [*store.words(review.group, field), *load_keywords(review.group, field)]
        } if review.group else set()
        terms = [term for term in review.candidates.get(field, ()) if normalized(term) not in existing]
        if terms:
            layout.addWidget(plain_label(title))
            choices[field] = [QCheckBox(term) for term in terms]
            for choice in choices[field]:
                layout.addWidget(choice)
    if not choices:
        store.finish(review, {}, skip=True)
        return False

    buttons = QDialogButtonBox()
    add = buttons.addButton("加入本群词库", QDialogButtonBox.ButtonRole.AcceptRole)
    skip = buttons.addButton("跳过此文件", QDialogButtonBox.ButtonRole.DestructiveRole)
    later = buttons.addButton("稍后", QDialogButtonBox.ButtonRole.RejectRole)
    later.setDefault(True)
    add.setEnabled(False)
    boxes = [box for items in choices.values() for box in items]

    def refresh_add():
        has_group = group_picker is None or bool(group_picker.currentData())
        add.setEnabled(has_group and any(item.isChecked() for item in boxes))

    for box in boxes:
        box.toggled.connect(refresh_add)
    if group_picker is not None:
        group_picker.currentIndexChanged.connect(refresh_add)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    skip.clicked.connect(lambda: dialog.done(2))
    layout.addWidget(buttons)
    decision = dialog.exec()
    if decision == 2:
        store.finish(review, {}, skip=True)
    elif decision == QDialog.DialogCode.Accepted:
        selected = {field: [box.text() for box in items if box.isChecked()] for field, items in choices.items()}
        if any(selected.values()):
            group = group_picker.currentData() if group_picker is not None else None
            return bool(store.finish(review, selected, selected_group=group))
    return False


def offer_archive_keywords(target, parent=None):
    try:
        target = target.resolve(strict=True)
        owners = [
            (name, folder.resolve()) for name, folder in load_groups().items()
            if target.parent.is_relative_to(folder.resolve())
        ]
        if len(owners) != 1:
            return False
        group, folder = owners[0]
        info = target.stat()
        store = KeywordStore()
        review_id = collect_review(store, group, folder, target, (info.st_size, info.st_mtime_ns), explicit=True)
        if review_id is not None:
            pending = store.pending(review_id)
            if pending:
                return review_keywords(store, pending[0], parent)
    except ERRORS as error:
        QMessageBox.warning(parent, "无法准备候选关键词", str(error))
    return False


def show_keyword_inbox(store, parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle("待选关键词")
    dialog.resize(650, 420)
    layout = QVBoxLayout(dialog)
    status = plain_label("")
    layout.addWidget(status)
    files = QListWidget()
    files.setAccessibleName("含候选关键词的资料")
    layout.addWidget(files)
    buttons = QDialogButtonBox()
    inspect = buttons.addButton("查看候选词", QDialogButtonBox.ButtonRole.ActionRole)
    buttons.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)

    def refresh():
        files.clear()
        for review in store.pending():
            group = review.group or "待选择学习群"
            item = QListWidgetItem(f"{Path(review.relative).name}  ·  {group}", files)
            item.setData(Qt.ItemDataRole.UserRole, review.id)
            item.setToolTip(review.relative)
        status.setText("选择新资料，核对从文件名和可读正文中提取的候选词。" if files.count() else "暂无待选关键词。")
        files.setCurrentRow(0)
        inspect.setEnabled(files.currentItem() is not None)

    def inspect_selected():
        item = files.currentItem()
        if item is not None:
            try:
                pending = store.pending(item.data(Qt.ItemDataRole.UserRole))
                if pending:
                    review_keywords(store, pending[0], dialog)
                refresh()
            except ERRORS as error:
                QMessageBox.warning(dialog, "无法处理候选关键词", str(error))

    inspect.clicked.connect(inspect_selected)
    files.itemDoubleClicked.connect(lambda _: inspect_selected())
    files.currentItemChanged.connect(lambda item, _: inspect.setEnabled(item is not None))
    refresh()
    dialog.exec()


