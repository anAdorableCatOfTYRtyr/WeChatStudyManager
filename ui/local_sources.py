import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.download_archive import archive_groups, commit_download
from core.library_reclassify import ArchiveIndex
from core.local_sources import prepare_pending
from core.subcategory import safe_folder
from database.sources import MODES, Source
from ui.qt_archive_dialog import confirm_archive


ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error)


def make_table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def populate_table(table, rows):
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            item = QTableWidgetItem(value)
            item.setToolTip(value)
            table.setItem(r, c, item)


class ArchiveDestination(QWidget):
    def __init__(self, destination, groups, *, group="", target=""):
        super().__init__()
        self.destination = destination
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.choice = QComboBox()
        self.choice.addItem("自动匹配或手动选择" if groups else "手动选择", "")
        self.choice.addItem("指定资料库目录", True)
        for name in sorted(groups):
            self.choice.addItem(f"课程 · {name}", name)
        layout.addWidget(self.choice)
        self.path_row = QWidget()
        row = QHBoxLayout(self.path_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.path = QLineEdit(target)
        self.path.setPlaceholderText("例如 备考/英语四级，根目录填 .")
        browse = QPushButton("选择目录…")
        browse.clicked.connect(self.browse)
        row.addWidget(self.path)
        row.addWidget(browse)
        layout.addWidget(self.path_row)
        self.choice.setCurrentIndex(max(self.choice.findData(True if target else group), 0))
        self.choice.currentIndexChanged.connect(self.update_path_visibility)
        self.update_path_visibility()

    def update_path_visibility(self):
        self.path_row.setVisible(self.choice.currentData() is True)

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, "选择资料库中的归档目录", str(self.destination))
        if folder:
            try:
                relative = Path(folder).relative_to(self.destination).as_posix()
                safe_folder(self.destination, "" if relative == "." else relative)
            except ERRORS:
                QMessageBox.warning(self, "请选择资料库目录", "归档目录必须位于资料库内，且可以直接访问。")
                return
            self.path.setText(relative)

    def selection(self):
        choice = self.choice.currentData()
        if choice is not True:
            return choice, ""
        relative = self.path.text().strip()
        if not relative:
            raise ValueError("请选择归档目录或输入资料库下的相对路径。")
        folder = safe_folder(self.destination, "" if relative == "." else relative)
        return "", folder.relative_to(self.destination).as_posix()


def folder_import_choice(parent, destination, groups):
    dialog = QDialog(parent)
    dialog.setWindowTitle("导入文件夹")
    dialog.setMinimumWidth(540)
    form = QFormLayout(dialog)
    route = ArchiveDestination(destination, groups)
    tree = QCheckBox("保留来源中的子目录结构")
    tree.setEnabled(False)
    route.choice.currentIndexChanged.connect(lambda: tree.setEnabled(bool(route.choice.currentData())))
    form.addRow("归档去向", route)
    form.addRow(tree)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("预演")
    choice = None

    def accept():
        nonlocal choice
        try:
            group, target = route.selection()
        except ERRORS as error:
            QMessageBox.warning(dialog, "归档目录不可用", str(error))
            return
        choice = group, target, tree.isEnabled() and tree.isChecked()
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    dialog.exec()
    return choice


class SourceEditor(QDialog):
    def __init__(self, parent, store, destination, groups, existing=None):
        super().__init__(parent)
        self.setWindowTitle("编辑资料来源" if existing else "新增资料来源")
        self.resize(560, 330)
        self.store, self.destination, self.existing = store, destination, existing
        form = QFormLayout(self)
        self.name = QLineEdit(existing.name if existing else "")
        self.name.setReadOnly(existing is not None)
        self.root = QLineEdit(str(existing.root) if existing else "")
        browse = QPushButton("选择文件夹…")
        browse.clicked.connect(self.browse)
        self.route = ArchiveDestination(destination, groups, group=existing.group if existing else "",
                                        target=existing.target if existing else "")
        self.mode = QComboBox()
        for key, label in MODES.items():
            self.mode.addItem(label, key)
        self.types = QLineEdit(",".join(existing.extensions) if existing else "")
        self.types.setPlaceholderText("例如 pdf, docx。留空使用全部支持格式")
        self.words = QLineEdit(",".join(existing.keywords) if existing else "")
        self.words.setPlaceholderText("例如 英语四级, CET-4。逗号分隔，匹配任一词")
        self.recursive = QCheckBox("包含子文件夹")
        self.tree = QCheckBox("保留来源中的子目录结构")
        form.addRow("来源名称", self.name)
        form.addRow("文件夹", self.root)
        form.addRow("", browse)
        form.addRow("归档去向", self.route)
        form.addRow("处理方式", self.mode)
        form.addRow("文件类型", self.types)
        form.addRow("文件名筛选词", self.words)
        form.addRow(self.recursive)
        form.addRow(self.tree)
        if existing:
            self.mode.setCurrentIndex(self.mode.findData(existing.mode))
            self.recursive.setChecked(existing.recursive)
            self.tree.setChecked(existing.keep_tree)
        else:
            self.mode.setCurrentIndex(self.mode.findData("review"))
        def update_tree():
            self.tree.setEnabled(bool(self.route.choice.currentData() and self.recursive.isChecked()))
        self.route.choice.currentIndexChanged.connect(update_tree)
        self.recursive.toggled.connect(update_tree)
        update_tree()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, "选择资料来源", self.root.text())
        if folder:
            self.root.setText(folder)

    def save(self):
        if not self.root.text().strip():
            QMessageBox.warning(self, "请设置文件夹", "请选择来源的本地目录。")
            return
        try:
            group, target = self.route.selection()
            source = Source(self.name.text(), Path(self.root.text().strip()), group,
                            self.mode.currentData(), tuple(self.types.text().replace("，", ",").split(",")),
                            tuple(self.words.text().replace("，", ",").split(",")), self.recursive.isChecked(),
                            self.tree.isEnabled() and self.tree.isChecked(),
                            self.existing.enabled if self.existing else True, target=target)
            self.store.save(source, self.destination)
        except ERRORS as error:
            QMessageBox.warning(self, "无法保存资料来源", str(error))
            return
        self.accept()


class SourcesDialog(QDialog):
    def __init__(self, parent, store, destination, groups, preview, changed, statuses):
        super().__init__(parent)
        self.setWindowTitle("资料来源管理")
        self.resize(960, 400)
        self.store, self.destination, self.groups = store, destination, groups
        self.preview, self.changed, self.statuses = preview, changed, statuses
        layout = QVBoxLayout(self)
        info = QLabel("可以直接指定资料库目录整理本地资料。自动监控处理启用后新增的文件，已有资料可单独预演。")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.table = make_table(("来源", "文件夹", "归档去向", "处理方式", "状态"))
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        for title, action in (
            ("新增来源…", lambda: self.edit(None)), ("编辑来源…", lambda: self.with_row(self.edit)),
            ("暂停或启用", lambda: self.with_row(self.toggle)), ("预演已有资料…", lambda: self.with_row(self.preview)),
            ("刷新状态", self.reload),
        ):
            buttons.addButton(title, QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(action)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.reload()

    def reload(self):
        self.sources = self.store.list()
        populate_table(self.table, [
            (source.name, str(source.root),
             ("资料库根目录" if source.target == "." else source.target) or source.group or "自动匹配或手动选择",
             MODES[source.mode],
             "已暂停" if not source.enabled else self.statuses.get(source.name, "已启用"))
            for source in self.sources
        ])
        if self.sources:
            self.table.selectRow(0)

    def with_row(self, action):
        row = self.table.currentRow()
        if 0 <= row < len(self.sources):
            try:
                action(self.sources[row])
            except ERRORS as error:
                QMessageBox.warning(self, "来源操作未完成", str(error))

    def edit(self, source):
        if SourceEditor(self, self.store, self.destination, self.groups, source).exec() == QDialog.DialogCode.Accepted:
            self.changed()
            self.reload()

    def toggle(self, source):
        self.store.set_enabled(source.name, not source.enabled)
        self.changed()
        self.reload()


class PendingDialog(QDialog):
    def __init__(self, parent, destination, groups, store, wechat, on_archived):
        super().__init__(parent)
        self.setWindowTitle("统一待确认")
        self.resize(900, 440)
        self.destination, self.store, self.wechat = destination, store, wechat
        self.groups = archive_groups(groups, destination)
        self.on_archived = on_archived
        layout = QVBoxLayout(self)
        self.table = make_table(("编号", "原文件", "来源", "课程", "待确认原因"))
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.addButton("选择目录并确认…", QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(self.resolve)
        buttons.addButton("跳过所选", QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(self.skip)
        buttons.addButton("刷新", QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(self.reload)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.reload()

    def reload(self):
        self.rows = [row for row in self.store.history(pending=True, limit=-1) if not row[4]]
        populate_table(self.table, [
            (str(id_), path, data.get("source_name") or data.get("origin_kind", "微信下载目录"),
             group or "未分组", data.get("reason", ""))
            for id_, _, group, path, _, _, _, data in self.rows
        ])
        if self.rows:
            self.table.selectRow(0)

    def selected(self):
        index = self.table.currentRow()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def resolve(self):
        row = self.selected()
        if row is None:
            return
        try:
            index = ArchiveIndex(self.destination)
            plan = prepare_pending(row, self.destination, index, self.wechat)
            suggested = self.groups.get(row[2], self.destination)
            reason = row[7].get("reason", "")
            relative = row[7].get("categories", {}).get("library_target")
            require_choice = True
            if relative:
                try:
                    suggested = safe_folder(self.destination, "" if relative == "." else relative)
                    require_choice = False
                except ERRORS:
                    reason += "\n建议目录已不可用，请重新选择归档位置。"
            target = confirm_archive(
                plan.source, plan.source, self.destination, suggested, False, None, reason,
                require_choice=require_choice, folder_uncertain=require_choice,
                title="处理待确认资料", preview_only=True,
            )
            if target is None:
                return
            result, group, root = commit_download(plan, target, self.destination, self.groups, self.store, index,
                                                   create_parents=True, pending_id=row[0])
            if result.created and root is not None:
                self.on_archived(group, root, result.path)
            self.reload()
        except ERRORS as error:
            QMessageBox.warning(self, "待确认资料未处理", str(error))

    def skip(self):
        row = self.selected()
        if row:
            try:
                self.store.resolve(row[0], status="已跳过", pending_only=True)
                self.reload()
            except ERRORS as error:
                QMessageBox.warning(self, "待确认资料未处理", str(error))
