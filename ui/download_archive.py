import sqlite3
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHeaderView, QLabel, QMessageBox, QProgressDialog, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from archive_backlog import RegisteredArchiveMatcher
from core.download_archive import archive_groups, commit_download, prepare_download
from core.library_reclassify import ArchiveIndex, target_name
from core.local_sources import SourceMatcher
from database.sources import LOCAL_ORIGIN
from ui.qt_archive_dialog import StopReview, confirm_archive


ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error)
REVIEW_ONE_BY_ONE = 2


def choose_folder(row, destination, *, title, preview_only=False):
    suggestion = row.suggestion
    proposed = row.target if preview_only and row.target else suggestion.target
    return confirm_archive(
        row.source, row.source, destination, proposed.parent if proposed else destination,
        False, None, suggestion.reason,
        allow_stop=not preview_only, require_choice=proposed is None,
        folder_uncertain=suggestion.folder_uncertain, title=title, preview_only=preview_only,
    )


def show_download_plan(parent, plans, destination, failures):
    dialog = QDialog(parent)
    dialog.setWindowTitle("批量归档预演")
    dialog.resize(880, 460)
    layout = QVBoxLayout(dialog)
    instruction = QLabel("核对计划后勾选要归档的资料。目录待选的资料可先指定目录。")
    instruction.setWordWrap(True)
    layout.addWidget(instruction)

    table = QTableWidget(len(plans), 4)
    table.setHorizontalHeaderLabels(["复制", "文件", "预计处理", "目标路径"])
    table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    for index, plan in enumerate(plans):
        source = QTableWidgetItem(plan.source.name)
        source.setToolTip(str(plan.source))
        table.setItem(index, 1, source)
    table.resizeColumnToContents(1)
    layout.addWidget(table)

    if failures:
        details = QLabel(f"{len(failures)} 份无法预演，将在整理结果中列出。")
        layout.addWidget(details)
    buttons = QDialogButtonBox()
    select_folder = buttons.addButton("选目录…", QDialogButtonBox.ButtonRole.ActionRole)
    sequential = buttons.addButton("逐份确认", QDialogButtonBox.ButtonRole.ActionRole)
    apply = buttons.addButton("处理已勾选", QDialogButtonBox.ButtonRole.AcceptRole)
    cancel = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
    cancel.setDefault(True)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    sequential.clicked.connect(lambda: dialog.done(REVIEW_ONE_BY_ONE))
    layout.addWidget(buttons)

    def refresh_check(index):
        mark = QTableWidgetItem()
        if plans[index].target is not None:
            mark.setFlags(mark.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            mark.setCheckState(Qt.CheckState.Checked)
        else:
            mark.setFlags(mark.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        table.setItem(index, 0, mark)

    def refresh_predictions():
        occupied = set()
        planned_copies = {}
        with QSignalBlocker(table):
            for index, plan in enumerate(plans):
                if plan.duplicate:
                    status, target = "复用已有副本", plan.duplicate
                elif plan.target is None:
                    status, target = "待选目录", None
                elif plan.sha256 in planned_copies:
                    status, target = "复用本批副本", planned_copies[plan.sha256]
                else:
                    folder = plan.target.parent
                    status = "复制" if folder.is_dir() else "新建目录后复制"
                    target = target_name(folder, plan.target.name, plan.sha256, occupied=occupied)
                    if table.item(index, 0).checkState() == Qt.CheckState.Checked:
                        occupied.add(target)
                        planned_copies[plan.sha256] = target
                decision = QTableWidgetItem(status)
                decision.setToolTip(plan.suggestion.reason)
                table.setItem(index, 2, decision)
                path = QTableWidgetItem(str(target) if target else "")
                path.setToolTip(path.text())
                table.setItem(index, 3, path)
        apply.setEnabled(bool(checked_rows()))

    def checked_rows():
        return [
            plan for index, plan in enumerate(plans)
            if plan.target is not None and table.item(index, 0).checkState() == Qt.CheckState.Checked
        ]

    def select_current():
        index = table.currentRow()
        if index < 0:
            return
        try:
            chosen = choose_folder(plans[index], destination, title="选择预演目标目录", preview_only=True)
        except ERRORS as error:
            QMessageBox.warning(dialog, "无法选择目录", str(error))
            return
        if chosen is not None:
            plans[index].target = chosen
            refresh_check(index)

    for index in range(len(plans)):
        refresh_check(index)
    table.itemChanged.connect(lambda _: refresh_predictions())
    select_folder.clicked.connect(select_current)
    table.itemDoubleClicked.connect(lambda item: select_current() if item.column() else None)
    refresh_predictions()
    table.selectRow(0)
    result = dialog.exec()
    if result == QDialog.DialogCode.Accepted:
        return checked_rows(), False
    if result == REVIEW_ONE_BY_ONE:
        return plans, True
    return None


def batch_progress(parent, count, text):
    progress = QProgressDialog(text, "取消", 0, count, parent)
    progress.setWindowModality(Qt.WindowModality.WindowModal)
    progress.setMinimumDuration(350)
    return progress


def review_downloads(parent, filenames, destination, groups, store, *, on_archived=None, batch_preview=False,
                     source=None, origin_kind="下载文件夹"):
    """Review selected files and copy only explicitly approved targets."""
    groups = archive_groups(groups, destination)
    matcher = SourceMatcher(source, groups, destination, store) if source is not None else (
        RegisteredArchiveMatcher(groups, destination, store=store, use_library_keywords=True)
    )
    paths = list(dict.fromkeys(Path(filename) for filename in filenames))
    progress = batch_progress(parent, len(paths), "正在分析资料…") if batch_preview else None
    index = ArchiveIndex(destination)
    plans, failures = [], []
    try:
        for position, path in enumerate(paths):
            if progress is not None:
                progress.setLabelText(f"正在分析 {path.name}")
                progress.setValue(position)
                if progress.wasCanceled():
                    return
            try:
                plans.append(prepare_download(path, destination, matcher, index, source_root=source.root if source else None))
            except ERRORS as error:
                failures.append(f"{path.name} · {error}")
    finally:
        if progress is not None:
            progress.close()
            progress.deleteLater()

    sequential = True
    if batch_preview and plans:
        chosen = show_download_plan(parent, plans, destination, failures)
        if chosen is None:
            return
        plans, sequential = chosen
        index = ArchiveIndex(destination)

    copied = reused = 0
    progress = batch_progress(parent, len(plans), "正在归档资料…") if not sequential else None
    try:
        for position, plan in enumerate(plans, 1):
            if progress is not None:
                progress.setLabelText(f"正在归档 {plan.source.name}")
                progress.setValue(position - 1)
                if progress.wasCanceled():
                    break
            try:
                target = choose_folder(plan, destination, title=f"整理下载资料（{position}/{len(plans)}）") if sequential else plan.target
                if target is None:
                    continue
                result, group, root = commit_download(
                    plan, target, destination, groups, store, index, create_parents=not sequential,
                    origin_kind=LOCAL_ORIGIN if source else origin_kind,
                    origin=source.root if source else None, source_name=source.name if source else "",
                    source_group=source.group if source else "",
                )
                if result.created:
                    copied += 1
                    if root is not None and on_archived is not None:
                        on_archived(group, root, result.path)
                else:
                    reused += 1
            except StopReview:
                break
            except ERRORS as error:
                failures.append(f"{plan.source.name} · {error}")
    finally:
        if progress is not None:
            progress.close()
            progress.deleteLater()

    skipped = len(paths) - copied - reused - len(failures)
    summary = f"已复制 {copied} 份，复用已有副本 {reused} 份，跳过 {skipped} 份，失败 {len(failures)} 份。"
    if failures:
        QMessageBox.warning(parent, "下载资料整理结果", summary + "\n\n" + "\n".join(failures[:8]))
    else:
        QMessageBox.information(parent, "下载资料整理结果", summary)



