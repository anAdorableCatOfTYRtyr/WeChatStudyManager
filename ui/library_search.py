import sqlite3
from threading import Event

from PySide6.QtCore import QDate, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from archive_backlog import SUPPORTED
from core.library_reclassify import safe_file
from database.groups import load_groups
from database.library_search import IndexCancelled
from database.subcategory import RouteStore


ERRORS = (OSError, RuntimeError, ValueError, sqlite3.Error)
PAGE_SIZE = 80


class IndexWorker(QThread):
    progress = Signal(int, int)

    def __init__(self, index, root, parent):
        super().__init__(parent)
        self.index = index
        self.root = root
        self.cancel = Event()
        self.result = ""

    def run(self):
        try:
            self.index.refresh(self.root, self.cancel.is_set, self.progress.emit)
        except IndexCancelled:
            self.result = "已取消更新，保留上次的索引。"
        except ERRORS as error:
            self.result = f"无法更新索引 · {error}"


class LibrarySearchDialog(QDialog):
    def __init__(self, parent, root, index):
        super().__init__(parent)
        self.root = root
        self.index = index
        self.worker = None
        self.close_after_index = False
        self.page = 0
        self.setWindowTitle("搜索资料库")
        self.resize(860, 550)
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setAccessibleName("资料搜索关键词")
        self.query.setPlaceholderText("输入文件名、目录或正文关键词")
        self.query.setMaxLength(200)
        self.query.setClearButtonEnabled(True)
        self.scope = QComboBox()
        self.scope.setAccessibleName("搜索范围")
        self.scope.addItems(["文件名、目录和正文", "仅文件名和目录"])
        self.refresh_button = QPushButton("更新索引")
        self.refresh_button.clicked.connect(self.refresh_index)
        toolbar.addWidget(self.query, 1)
        toolbar.addWidget(self.scope)
        toolbar.addWidget(self.refresh_button)
        layout.addLayout(toolbar)
        filters = QHBoxLayout()
        self.source = QComboBox()
        self.source.setAccessibleName("资料来源")
        self.source.addItem("全部来源", "")
        for name in RouteStore().source_labels():
            self.source.addItem(name, name)
        self.group = QComboBox()
        self.group.setAccessibleName("资料课程")
        self.group.addItem("全部课程", "")
        for name in sorted(load_groups(include_inactive=True)):
            self.group.addItem(name, name)
        self.file_type = QComboBox()
        self.file_type.setAccessibleName("文件类型")
        self.file_type.addItem("全部类型", "")
        for extension in sorted(SUPPORTED):
            self.file_type.addItem(extension.upper(), extension)
        for field in (self.source, self.group, self.file_type):
            filters.addWidget(field)
            field.currentIndexChanged.connect(self.restart_query)
        self.since, self.first_day = self.date_filter(filters, "修改日期从")
        self.until, self.last_day = self.date_filter(filters, "到")
        filters.addStretch(1)
        layout.addLayout(filters)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)
        self.grid = QTableWidget(0, 2)
        self.grid.setAccessibleName("资料搜索结果")
        self.grid.setHorizontalHeaderLabels(["相对路径", "正文片段"])
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.grid.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.grid.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.grid.verticalHeader().hide()
        self.grid.itemDoubleClicked.connect(lambda _: self.open_selected())
        layout.addWidget(self.grid, 1)
        footer = QHBoxLayout()
        self.previous = QPushButton("上一页")
        self.next = QPushButton("下一页")
        self.previous.clicked.connect(lambda: self.turn_page(-1))
        self.next.clicked.connect(lambda: self.turn_page(1))
        self.result = QLabel()
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        self.open_file = QPushButton("打开资料")
        self.open_folder = QPushButton("打开所在目录")
        self.open_file.clicked.connect(lambda: self.open_selected())
        self.open_folder.clicked.connect(lambda: self.open_selected(folder=True))
        self.grid.itemSelectionChanged.connect(self.update_open_buttons)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        for button in (self.previous, self.next, self.result):
            footer.addWidget(button)
        footer.addStretch()
        for button in (self.open_file, self.open_folder, close):
            footer.addWidget(button)
        layout.addLayout(footer)
        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(220)
        self.filter_timer.timeout.connect(self.restart_query)
        self.query.textChanged.connect(lambda: self.filter_timer.start())
        self.query.returnPressed.connect(self.restart_query)
        self.scope.currentIndexChanged.connect(self.restart_query)
        self.update_status()
        self.restart_query()
        self.query.setFocus()

    def date_filter(self, row, title):
        enabled = QCheckBox(title)
        editor = QDateEdit(QDate.currentDate())
        editor.setAccessibleName(title)
        editor.setDisplayFormat("yyyy-MM-dd")
        editor.setCalendarPopup(True)
        editor.setEnabled(False)
        enabled.toggled.connect(editor.setEnabled)
        enabled.toggled.connect(self.restart_query)
        editor.dateChanged.connect(self.restart_query)
        row.addWidget(enabled)
        row.addWidget(editor)
        return enabled, editor

    def update_status(self):
        try:
            info = self.index.status(self.root)
        except ERRORS as error:
            self.status.setText(f"无法读取索引 · {error}")
            return
        if info is None:
            self.status.setText("首次搜索前请更新索引。索引仅保存在本机。")
        else:
            when, count, unavailable = info
            self.status.setText(
                f"已索引 {count} 份 · 更新于 {when}"
                + (f" · {unavailable} 份正文暂时无法读取" if unavailable else "")
            )
        self.status.setToolTip("正文索引覆盖 PDF、DOCX、PPTX、XLSX、TXT。图片和扫描件配置本地 OCR 后可提取正文。")

    def refresh_index(self):
        if self.worker is not None:
            self.worker.cancel.set()
            self.refresh_button.setEnabled(False)
            self.status.setText("正在取消更新…")
            return
        self.worker = IndexWorker(self.index, self.root, self)
        self.worker.progress.connect(self.index_progress)
        self.worker.finished.connect(self.index_finished)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.refresh_button.setText("取消更新")
        self.status.setText("正在检查资料库并更新正文索引…")
        self.worker.start()

    def index_progress(self, done, total):
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def index_finished(self):
        message = self.worker.result
        self.worker.deleteLater()
        self.worker = None
        if self.close_after_index:
            super().done(QDialog.DialogCode.Rejected)
            return
        self.progress.hide()
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText("更新索引")
        self.update_status()
        if message:
            self.status.setText(message)
        self.restart_query()

    def done(self, code):
        if self.worker is not None:
            self.close_after_index = True
            self.worker.cancel.set()
            self.status.setText("正在取消更新…")
            return
        super().done(code)

    def restart_query(self):
        self.filter_timer.stop()
        self.page = 0
        self.read_page()

    def turn_page(self, amount):
        self.page += amount
        self.read_page()

    def read_page(self):
        error = ""
        try:
            hits = self.index.find(self.root, self.query.text(), names_only=self.scope.currentIndex() == 1,
                                   source=self.source.currentData(), group=self.group.currentData(),
                                   file_type=self.file_type.currentData(),
                                   since=self.first_day.date().toPython() if self.since.isChecked() else None,
                                   until=self.last_day.date().toPython() if self.until.isChecked() else None,
                                   limit=PAGE_SIZE + 1, offset=self.page * PAGE_SIZE)
        except ERRORS as failure:
            hits, error = [], str(failure)
        self.grid.clearContents()
        self.grid.setRowCount(min(len(hits), PAGE_SIZE))
        for row, hit in enumerate(hits[:PAGE_SIZE]):
            for column, text in enumerate((hit.relative, hit.excerpt)):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.grid.setItem(row, column, item)
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(len(hits) > PAGE_SIZE)
        if error:
            self.result.setText(f"查询失败 · {error}")
        elif hits:
            self.result.setText(f"第 {self.page + 1} 页 · {min(len(hits), PAGE_SIZE)} 份")
        else:
            filtered = (self.query.text().strip() or self.source.currentData() or self.group.currentData()
                        or self.file_type.currentData() or self.since.isChecked() or self.until.isChecked())
            self.result.setText("没有匹配资料" if filtered else "输入关键词或设置筛选条件")
        self.update_open_buttons()

    def update_open_buttons(self):
        enabled = bool(self.grid.selectionModel().selectedRows())
        self.open_file.setEnabled(enabled)
        self.open_folder.setEnabled(enabled)

    def open_selected(self, *, folder=False):
        rows = self.grid.selectionModel().selectedRows()
        if not rows:
            return
        item = self.grid.item(rows[0].row(), 0)
        try:
            path = safe_file(self.root, self.root / item.text())
            if not path.is_file():
                raise OSError("资料已移动或删除。请更新索引。")
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent if folder else path))):
                raise OSError("Windows 无法打开此位置。")
        except ERRORS as error:
            QMessageBox.warning(self, "无法打开资料", str(error))
