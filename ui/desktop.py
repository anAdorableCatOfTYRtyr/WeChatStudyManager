import hashlib
import sqlite3
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile, QProcess, QSettings, QSignalBlocker, QStandardPaths, QTemporaryDir, Signal, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QMainWindow,
    QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QStyle, QSystemTrayIcon, QTextEdit, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from archive_backlog import SUPPORTED, RegisteredArchiveMatcher, backlog_target
from watch_downloads import is_unchanged
from config.keyword_library import KEYWORD_PACKS
from config.settings import APP_VERSION, GROUP_DATABASE, PROJECT_ROOT, SOURCE_ROOT
from core.archive_routes import XIGAI_COURSE, course_names, group_folder_template, windows_reserved_name
from core.automatic_archive import (
    DownloadMonitor, ImportHistory, configured_directory, save_watch_destination, save_watch_source, watch_paths,
)
from core.course_search import initial_keyword_course
from core.desktop_shortcut import create_desktop_shortcut
from core.download_archive import archive_groups, commit_download, prepare_download
from core.keywords import clean_keywords, matching_body_keywords, matching_keywords
from core.keyword_learning import LibraryKeywordMonitor
from core.library_reclassify import ArchiveIndex
from core.library_setup import create_library
from core.local_sources import folder_source, source_paths
from core.subcategory import RoutePolicy
from core.parser import extract_body_sample
from database.group_settings import load_keywords, register_intake, save_keywords
from database.groups import GROUP_STATES, load_group_states, load_groups, set_group_state
from database.keyword_learning import KeywordStore
from database.library_keywords import load_library_keywords
from database.sources import SourceStore, overlaps
from database.subcategory import RouteStore
from ui.keyword_library import choose_library_keywords
from ui.keyword_suggestions import show_keyword_inbox
from ui.library_setup import LibrarySetupDialog, keyword_summary, show_library_keywords
from ui.single_instance import WINDOW_TITLE, acquire_or_activate, activation_listener


ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error)
SHORTCUT_PROMPT_KEY = "desktop/shortcut_prompt_seen"
APP_ICON = SOURCE_ROOT / "assets" / "app.ico"


def label(text="", role=""):
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    widget.setWordWrap(True)
    widget.setProperty("role", role)
    return widget


class IntakeDialog(QDialog):
    def __init__(self, parent, name="", path=None):
        super().__init__(parent)
        self.setWindowTitle("更改接收目录" if name else "登记学习群")
        self.setMinimumWidth(580)
        self.new_group = not name
        self.result_name = None
        self.result_path = None
        self.generated = None
        self.default_base = self.configured_archive()
        self.auto_base = self.default_base if self.new_group and path is None else None
        self.name = QLineEdit(name)
        self.name.setReadOnly(not self.new_group)
        self.name.setPlaceholderText("例如 高等数学学习群")
        self.path = QLineEdit(str(path) if path else "")
        self.path.setPlaceholderText("选择已有文件夹，或输入要创建的完整路径")
        browse = QPushButton("选已有目录…")
        browse.clicked.connect(self.browse)
        row = QHBoxLayout()
        row.addWidget(self.path, 1)
        row.addWidget(browse)
        create = QPushButton("选上级目录后新建…")
        create.clicked.connect(self.choose_parent)
        form = QFormLayout()
        form.addRow("微信群名", self.name)
        form.addRow("接收目录", row)
        generate = QPushButton("按群名生成各级目录…")
        generate.clicked.connect(self.generate_folders)
        creation_actions = QHBoxLayout()
        creation_actions.addWidget(create)
        creation_actions.addWidget(generate)
        creation_actions.addStretch()
        form.addRow("", creation_actions)
        self.on_demand = QCheckBox("只建立课程目录，后续按需创建子目录")
        self.on_demand.setVisible(self.new_group)
        form.addRow("", self.on_demand)
        self.plan = label("", "muted")
        self.plan.hide()
        self.name.textChanged.connect(self.update_generated)
        self.path.textChanged.connect(self.clear_generated)
        layout = QVBoxLayout(self)
        if self.new_group:
            hint = (
                "输入微信群名即可预览各级目录，也可以改选已有目录。"
                if self.default_base else
                "输入微信群名后，点击「按群名生成各级目录」选择上级文件夹。"
            )
            layout.addWidget(label(hint))
        layout.addLayout(form)
        if self.new_group:
            self.keyword_course = QComboBox()
            self.keyword_course.addItem("按群名自动添加", None)
            self.keyword_course.addItem("暂不添加", "")
            for course in KEYWORD_PACKS:
                if course != "通用文件名":
                    self.keyword_course.addItem(course, course)
            form.addRow("初始关键词", self.keyword_course)
            self.keyword_preview = label("", "muted")
            layout.addWidget(self.keyword_preview)
            self.name.textChanged.connect(self.update_keyword_preview)
            self.path.textChanged.connect(self.update_keyword_preview)
            self.keyword_course.currentIndexChanged.connect(self.update_keyword_preview)
            self.update_keyword_preview()
        layout.addWidget(self.plan)
        layout.addWidget(label("文件夹尚未存在时，保存会在已有的上级目录下创建它。", "muted"))
        buttons = QDialogButtonBox()
        save = buttons.addButton("保存目录", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        save.setProperty("primary", True)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def browse(self):
        current = Path(self.path.text()) if self.path.text() else Path.home()
        start = current if current.is_dir() else current.parent
        selected = QFileDialog.getExistingDirectory(self, "选择接收文件夹", str(start))
        if selected:
            self.path.setText(str(Path(selected)))

    def choose_parent(self):
        name = self.name.text().strip()
        if not name:
            QMessageBox.information(self, "请输入群名", "应用将使用群名创建子文件夹。")
            self.name.setFocus()
            return
        if (
            name in {".", ".."} or name.endswith(".") or windows_reserved_name(name)
            or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)
        ):
            QMessageBox.information(self, "群名不能用作文件夹名", "请在接收目录中填写自定义路径，或选择已有目录。")
            return
        selected = QFileDialog.getExistingDirectory(self, "选择上级目录", str(Path.home()))
        if selected:
            self.path.setText(str(Path(selected) / name))

    @staticmethod
    def configured_archive():
        try:
            return configured_directory("watch-destination.txt")
        except ERRORS:
            return None

    def clear_generated(self):
        self.auto_base = None
        self.generated = None
        self.plan.hide()

    def update_generated(self):
        if self.auto_base is None:
            return
        name = self.name.text().strip()
        if not name:
            with QSignalBlocker(self.path):
                self.path.clear()
            self.generated = None
            self.plan.hide()
            return
        folder, children = group_folder_template(name)
        target = self.auto_base / folder
        occupied = getattr(self.parent(), "groups", {})
        others = {path for group, path in occupied.items() if group != name}
        number = 2
        while target in others:
            target = self.auto_base / f"{folder}（{number}）"
            number += 1
        with QSignalBlocker(self.path):
            self.path.setText(str(target))
        self.generated = children
        preview = "\n".join(str(child) for child in children)
        self.plan.setText("保存后将创建或复用以下子文件夹\n" + preview)
        self.plan.show()
        if self.new_group:
            self.update_keyword_preview()

    def generate_folders(self):
        if not self.name.text().strip():
            QMessageBox.information(self, "请输入群名", "填写群名后即可生成各级目录。")
            self.name.setFocus()
            return
        current = self.path.text().strip()
        start = self.default_base or (Path(current).parent if current else Path.home())
        selected = QFileDialog.getExistingDirectory(self, "选择生成目录的上级文件夹", str(start))
        if not selected:
            return
        try:
            self.auto_base = Path(selected).resolve(strict=True)
        except ERRORS as error:
            QMessageBox.warning(self, "无法读取上级目录", str(error))
            return
        self.update_generated()

    def update_keyword_preview(self):
        selected = self.keyword_course.currentData()
        if selected is None:
            selected = initial_keyword_course(self.name.text(), Path(self.path.text()).name)
            if not selected:
                self.keyword_preview.setText("群名无法确定唯一课程时，可在「初始关键词」中手选。")
                return
        if not selected:
            self.keyword_preview.setText("保存时不添加关键词。")
            return
        pack = KEYWORD_PACKS[selected]
        self.keyword_preview.setText(
            f"保存时添加「{selected}」全部关键词"
            f"（文件名 {len(pack.get('filename', ()))} 个，正文 {len(pack.get('body', ()))} 个）。"
        )

    def save(self):
        name = self.name.text().strip()
        try:
            path = register_intake(
                name, Path(self.path.text().strip()), new_group=self.new_group,
                children=() if self.on_demand.isChecked() else self.generated or (),
                keyword_course=self.keyword_course.currentData() if self.new_group else None,
            )
        except ERRORS as error:
            QMessageBox.warning(self, "无法保存目录", str(error))
            return
        if self.new_group and self.on_demand.isChecked():
            layout = "topic" if XIGAI_COURSE in course_names(name) else "type"
            try:
                RouteStore(GROUP_DATABASE).save(name, RoutePolicy(layout=layout))
            except ERRORS as error:
                QMessageBox.warning(self, "课程已登记，模板未保存", str(error))
        self.result_name, self.result_path = name, path
        self.accept()


class StudyManager(QMainWindow):
    auto_update = Signal(str)
    keyword_update = Signal(object)
    local_update = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.setAcceptDrops(True)
        self.resize(1040, 730)
        self.setMinimumSize(740, 565)
        icon = QIcon(str(APP_ICON))
        self.setWindowIcon(icon if not icon.isNull() else self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon))
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self.windowIcon(), self)
            self.tray.setToolTip("微信学习资料管理器")
            menu = QMenu(self)
            menu.addAction("打开主窗口", self.show_from_tray)
            menu.addAction("整理近七天资料", self.review_from_tray)
            menu.addAction("整理下载资料…", self.open_downloads)
            menu.addAction("搜索资料库…", self.show_library_search)
            menu.addAction("自动添加记录", self.show_automatic_imports)
            menu.addAction("待选关键词", self.show_keyword_reviews)
            menu.addAction("子目录分类中心", self.show_classification)
            menu.addSeparator()
            menu.addAction("退出程序", self.quit_from_tray)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self.tray_activated)
            self.tray.messageClicked.connect(self.show_keyword_reviews)
            self.tray.show()
        self.groups = load_groups()
        self.preferences = QSettings(
            str(GROUP_DATABASE.with_name("desktop.ini")), QSettings.Format.IniFormat,
        )
        self.saved = ""
        container = QWidget()
        self.setCentralWidget(container)
        root = QVBoxLayout(container)
        root.setContentsMargins(28, 24, 28, 16)
        root.setSpacing(12)
        library_menu = self.menuBar().addMenu("资料库")
        library_menu.addAction("搜索资料库…", self.show_library_search, QKeySequence.StandardKey.Find)
        library_menu.addAction("整理下载资料…", self.open_downloads, QKeySequence.StandardKey.Open)
        library_menu.addAction("导入本地文件夹或移动设备…", self.choose_import_folder)
        library_menu.addAction("在资源管理器中打开资料库", self.open_archive_folder)
        library_menu.addSeparator()
        library_menu.addAction("退出", self.quit_from_tray, QKeySequence("Ctrl+Q"))
        records_menu = self.menuBar().addMenu("整理")
        records_menu.addAction("打开微信文件…", self.open_wechat_file)
        self.recent_button = records_menu.addAction("整理近七天资料", self.review_recent)
        records_menu.addAction("自动添加记录", self.show_automatic_imports)
        records_menu.addAction("分类中心", self.show_classification)
        records_menu.addAction("待选关键词", self.show_keyword_reviews)
        records_menu.addAction("统一待确认…", self.show_pending)
        settings_menu = self.menuBar().addMenu("设置")
        settings_menu.addAction("目录设置…", self.show_directory_settings)
        settings_menu.addAction("资料来源管理…", self.show_sources)
        settings_menu.addAction("管理学习群…", self.manage_groups)
        settings_menu.addAction("创建桌面快捷方式…", self.confirm_desktop_shortcut)
        settings_menu.addAction("打开本机应用数据目录", self.open_app_data)
        settings_menu.addAction("关于", self.show_about)
        self.recent_process = QProcess(self)
        self.recent_result = None
        self.recent_process.finished.connect(self.recent_finished)
        self.recent_process.errorOccurred.connect(self.recent_error)
        root.addWidget(label("微信学习资料智能归档管理器", "title"))
        workspace = QFrame()
        workspace.setProperty("panel", True)
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(15, 10, 15, 10)
        location_row = QHBoxLayout()
        self.archive_summary = label("", "muted")
        self.archive_summary.setAccessibleName("当前资料库目录")
        self.archive_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        location_row.addWidget(self.archive_summary, 1)
        folders = QPushButton("目录设置…")
        folders.clicked.connect(self.show_directory_settings)
        location_row.addWidget(folders)
        sources = QPushButton("资料来源…")
        sources.clicked.connect(self.show_sources)
        location_row.addWidget(sources)
        workspace_layout.addLayout(location_row)
        actions = QHBoxLayout()
        search = QPushButton("搜索资料库…")
        search.setProperty("primary", True)
        search.clicked.connect(self.show_library_search)
        actions.addWidget(search)
        downloads = QPushButton("整理下载资料…")
        downloads.clicked.connect(self.open_downloads)
        actions.addWidget(downloads)
        self.auto_checkbox = QCheckBox("自动添加微信下载")
        try:
            watch_paths()
            configured = True
        except ERRORS:
            configured = False
        self.auto_checkbox.setChecked(self.preferences.value("downloads/automatic", configured, type=bool))
        self.auto_checkbox.toggled.connect(self.toggle_auto)
        self.keyword_pending_count = 0
        self.keyword_review_button = QPushButton("待选关键词")
        self.keyword_review_button.clicked.connect(self.show_keyword_reviews)
        actions.addWidget(self.keyword_review_button)
        actions.addStretch()
        workspace_layout.addLayout(actions)
        self.auto_status = label("", "muted")
        classification_row = QHBoxLayout()
        classification_row.addWidget(self.auto_checkbox)
        classification_row.addWidget(self.auto_status, 1)
        self.classify_button = QPushButton("分类中心")
        self.classify_button.clicked.connect(self.show_classification)
        classification_row.addWidget(self.classify_button)
        self.pending_button = QPushButton("统一待确认")
        self.pending_button.clicked.connect(self.show_pending)
        classification_row.addWidget(self.pending_button)
        workspace_layout.addLayout(classification_row)
        root.addWidget(workspace)
        self.route_store = RouteStore(GROUP_DATABASE)
        self.source_store = SourceStore(GROUP_DATABASE)
        self.local_monitors = {}
        self.local_status = {}
        self.local_update.connect(self.update_local_status)
        self.classification_timer = QTimer(self)
        self.classification_timer.setInterval(10000)
        self.classification_timer.timeout.connect(self.refresh_classification_count)
        self.classification_timer.timeout.connect(self.refresh_group_states)
        self.classification_timer.timeout.connect(self.refresh_local_sources)
        self.auto_history = ImportHistory(GROUP_DATABASE)

        self.auto_update.connect(self.show_auto_status)
        self.keyword_store = KeywordStore(GROUP_DATABASE)
        self.keyword_monitor = LibraryKeywordMonitor(
            self.keyword_store, self.keyword_update.emit, archive_root=IntakeDialog.configured_archive,
        )
        self.keyword_update.connect(self.update_keyword_reviews)
        self.download_monitor = DownloadMonitor(
            self.auto_history, self.auto_update.emit, on_archived=self.keyword_monitor.enqueue_archive,
        )

        columns = QHBoxLayout()
        columns.setSpacing(16)
        root.addLayout(columns, 1)
        left = self.panel(columns, 1)
        left.addWidget(label("学习群", "heading"))
        self.group_filter = QLineEdit()
        self.group_filter.setAccessibleName("搜索学习群")
        self.group_filter.setPlaceholderText("搜索学习群")
        self.group_filter.setClearButtonEnabled(True)
        left.addWidget(self.group_filter)
        self.group_list = QListWidget()
        self.group_list.setAccessibleName("已登记的学习群")
        self.group_list.setMinimumWidth(175)
        left.addWidget(self.group_list, 1)
        add = QPushButton("登记学习群")
        add.setProperty("primary", True)
        add.clicked.connect(self.add_group)
        left.addWidget(add)

        right = self.panel(columns, 3)
        self.selected_title = label("", "heading")
        right.addWidget(self.selected_title)
        self.details = QWidget()
        self.details.setObjectName("groupDetails")
        details = QVBoxLayout(self.details)
        details.setContentsMargins(0, 0, 5, 0)
        details.setSpacing(7)
        self.details_scroll = QScrollArea()
        self.details_scroll.setObjectName("groupDetailsScroll")
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.details_scroll.setWidget(self.details)
        right.addWidget(self.details_scroll, 1)
        self.directory = label("", "muted")
        self.directory.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        details.addWidget(self.directory)
        directory_actions = QHBoxLayout()
        edit = QPushButton("更改或创建目录")
        edit.clicked.connect(self.edit_group)
        open_folder = QPushButton("打开目录")
        open_folder.clicked.connect(self.open_folder)
        directory_actions.addWidget(edit)
        directory_actions.addWidget(open_folder)
        directory_actions.addStretch()
        details.addLayout(directory_actions)
        details.addSpacing(8)
        details.addWidget(label("文件名识别关键词", "heading"))
        instructions = label("每行输入一个关键词，例如「导数」或「期末复习」。", "muted")
        details.addWidget(instructions)
        self.keywords = QTextEdit()
        self.keywords.setAccessibleName("文件名识别关键词")
        self.keywords.setAcceptRichText(False)
        self.keywords.setMinimumHeight(105)
        self.keywords.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        details.addWidget(self.keywords, 1)
        self.save_button = QPushButton("保存关键词")
        self.save_button.setProperty("primary", True)
        self.save_button.clicked.connect(self.save_rules)
        keyword_actions = QHBoxLayout()
        keyword_actions.addWidget(self.save_button)
        self.library_button = QPushButton("关键词库…")
        self.library_button.clicked.connect(lambda: self.add_library_keywords(self.keywords, "filename", self))
        keyword_actions.addWidget(self.library_button)
        self.body_button = QPushButton("正文关键词…")
        self.body_button.clicked.connect(self.edit_body_keywords)
        keyword_actions.addWidget(self.body_button)
        keyword_actions.addStretch()
        details.addLayout(keyword_actions)
        details.addSpacing(6)
        preview = label("试匹配文件名")
        details.addWidget(preview)
        self.sample = QLineEdit()
        self.sample.setAccessibleName("试匹配文件名")
        self.sample.setPlaceholderText("例如 第三章导数练习.pdf")
        details.addWidget(self.sample)
        self.preview_result = label("", "muted")
        details.addWidget(self.preview_result)

        self.empty = label("设置资料库后，可整理下载资料，或通过「资料来源」指定本地文件夹和归档去向。", "muted")
        right.addWidget(self.empty)
        self.status = label("", "muted")
        root.addWidget(self.status)
        self.current = ""
        self.group_list.currentTextChanged.connect(self.select_group)
        self.group_filter.textChanged.connect(self.filter_groups)
        self.sample.textChanged.connect(self.update_preview)
        self.keywords.textChanged.connect(self.update_preview)
        self.populate()
        self.update_archive_summary()


    def start_auto_monitor(self):
        self.keyword_monitor.thread.start()
        self.refresh_classification_count()
        self.classification_timer.start()
        self.download_monitor.thread.start()
        self.refresh_auto_monitor()
        self.refresh_local_sources()

    def refresh_local_sources(self):
        destination = IntakeDialog.configured_archive()
        try:
            registered = self.source_store.list() if destination else []
        except ERRORS:
            registered = []
        try:
            wechat = configured_directory("watch-source.txt")
        except ERRORS:
            wechat = None
        active = {
            source.name: source for source in registered if source.enabled and source.mode != "manual"
            and (wechat is None or not overlaps(source.root, wechat))
            and (not source.group or source.group in self.groups)
        }
        for name in self.local_monitors.keys() - active.keys():
            self.local_monitors.pop(name).stop()
            self.local_status.pop(name, None)
        for name, source in active.items():
            monitor = self.local_monitors.get(name)
            if monitor is None:
                monitor = DownloadMonitor(self.auto_history, lambda status, key=name: self.local_update.emit(key, status),
                                          on_archived=self.keyword_monitor.enqueue_archive)
                self.local_monitors[name] = monitor
                monitor.thread.start()
            paths = (source.root, destination, source)
            if monitor.paths != paths:
                monitor.configure(paths)

    def update_local_status(self, name, status):
        if name in self.local_monitors:
            self.local_status[name] = status.partition(" · ")[0]

    def stop_local_sources(self):
        for monitor in self.local_monitors.values():
            monitor.stop()

    def show_sources(self):
        from ui.local_sources import SourcesDialog

        destination = self.require_archive()
        if destination is None:
            return
        dialog = SourcesDialog(self, self.source_store, destination, self.groups,
                               lambda source: self.preview_source(source, dialog), self.refresh_local_sources,
                               self.local_status)
        dialog.exec()
        self.refresh_classification_count()

    def show_pending(self):
        from ui.local_sources import PendingDialog

        destination = self.require_archive()
        if destination is None:
            return
        try:
            wechat = configured_directory("watch-source.txt")
        except ERRORS:
            wechat = None
        try:
            PendingDialog(self, destination, self.groups, self.route_store, wechat,
                          self.keyword_monitor.enqueue_archive).exec()
            self.refresh_classification_count()
        except ERRORS as error:
            QMessageBox.warning(self, "无法查看待确认资料", str(error))

    def preview_source(self, source, parent):
        from ui.download_archive import review_downloads

        destination = self.require_archive()
        if destination is None:
            return
        paths = source_paths(source, destination)
        if not paths:
            QMessageBox.information(parent, "暂无可导入资料", "该目录没有符合条件的学习资料。")
            return
        review_downloads(parent, paths, destination, self.groups, self.route_store, source=source,
                         on_archived=self.keyword_monitor.enqueue_archive, batch_preview=True)

    def choose_import_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择资料文件夹或移动设备中的目录")
        if folder:
            self.import_folder(Path(folder))

    def import_folder(self, folder):
        from ui.local_sources import folder_import_choice

        destination = self.require_archive()
        if destination is None:
            return
        try:
            choice = folder_import_choice(self, destination, self.groups)
            if choice is not None:
                group, target, keep_tree = choice
                self.preview_source(folder_source(folder, group=group, target=target, keep_tree=keep_tree), self)
        except ERRORS as error:
            QMessageBox.warning(self, "无法导入文件夹", str(error))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        from ui.download_archive import review_downloads

        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if not paths:
            return super().dropEvent(event)
        event.acceptProposedAction()
        destination = self.require_archive()
        if destination is None:
            return
        files = [path for path in paths if not path.is_dir()]
        if files:
            review_downloads(self, files, destination, self.groups, self.route_store, batch_preview=True,
                             on_archived=self.keyword_monitor.enqueue_archive, origin_kind="拖入文件")
        for path in paths:
            if path.is_dir():
                self.import_folder(path)

    def refresh_classification_count(self):
        try:
            pending = self.route_store.pending_count()
            unarchived = self.route_store.pending_count(unarchived_only=True)
        except ERRORS:
            return
        self.classify_button.setText(f"分类中心（待处理 {pending}）" if pending else "分类中心")
        self.pending_button.setText(f"统一待确认（{unarchived}）" if unarchived else "统一待确认")
        self.classify_button.setToolTip("待处理的资料可以选择已有目录或新建子文件夹。" if pending else "")
        if self.tray is not None:
            self.tray.setToolTip(f"微信学习资料管理器 · 分类待处理 {pending} · 待选关键词 {self.keyword_pending_count}")

    def show_classification(self):
        from ui.classification_center import ClassificationCenter

        if not self.isVisible():
            self.show_from_tray()
        destination = self.require_archive()
        if destination is None:
            return
        try:
            source, _ = watch_paths()
        except ERRORS:
            source = None
        try:
            dialog = ClassificationCenter(self, self.groups, destination, source, self.current, GROUP_DATABASE)
            dialog.exec()
            self.refresh_classification_count()
        except ERRORS as error:
            QMessageBox.warning(self, "无法打开分类中心", str(error))

    def update_keyword_reviews(self, count):
        if isinstance(count, str):
            self.keyword_review_button.setToolTip(f"暂时无法检查新增资料：{count}")
            return
        added = count > self.keyword_pending_count
        self.keyword_pending_count = count
        self.keyword_review_button.setText(f"待选关键词（{count}）" if count else "待选关键词")
        if added and self.tray is not None and not self.isVisible():
            self.tray.showMessage("待选关键词", f"有 {count} 份学习资料的候选词待确认。")
        self.keyword_review_button.setToolTip("查看从新增学习资料中提取的候选词。")

    def show_keyword_reviews(self):
        if not self.isVisible():
            self.show_from_tray()
        try:
            show_keyword_inbox(self.keyword_store, self)
            self.update_keyword_reviews(self.keyword_store.count())
        except ERRORS as error:
            QMessageBox.warning(self, "无法打开待选关键词", str(error))

    def toggle_auto(self, enabled):
        self.preferences.setValue("downloads/automatic", enabled)
        self.refresh_auto_monitor()

    def refresh_auto_monitor(self):
        if not self.auto_checkbox.isChecked():
            self.download_monitor.configure(None)
            self.auto_status.setText("自动添加已暂停")
            return
        try:
            paths = watch_paths()
        except ERRORS as error:
            self.download_monitor.configure(None)
            self.auto_status.setText("请在目录设置中检查微信下载目录")
            self.auto_status.setToolTip(str(error))
        else:
            self.download_monitor.configure(paths)
            self.auto_status.setText("正在检查微信下载目录…")
            self.auto_status.setToolTip(str(paths[0]))

    def show_directory_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("目录设置")
        dialog.resize(680, 230)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        archive = label()
        source = label()
        for title, value, change in (
            ("资料库", archive, self.configure_archive_folder),
            ("微信下载", source, self.configure_download_source),
        ):
            row = QHBoxLayout()
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(value, 1)
            button = QPushButton("选择目录…")
            button.setAccessibleName(f"选择{title}目录")
            button.clicked.connect(lambda _, apply=change: (apply(), refresh()))
            row.addWidget(button)
            form.addRow(title, row)
        keyword_status = label("", "muted")
        actions = QHBoxLayout()
        actions.addWidget(keyword_status, 1)
        view_keywords = QPushButton("查看关键词…")
        view_keywords.clicked.connect(lambda: show_library_keywords(dialog, pack) if pack is not None else None)
        actions.addWidget(view_keywords)
        new_archive = QPushButton("新建资料库…")
        new_archive.clicked.connect(lambda: (self.create_archive_folder(dialog), refresh()))
        actions.addWidget(new_archive)
        form.insertRow(1, "", actions)
        layout.addLayout(form)
        layout.addWidget(label(
            "资料库用于保存归档副本。使用自动添加微信下载时，再设置微信下载目录。",
            "muted",
        ))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        pack = None

        def refresh():
            nonlocal pack
            destination = IntakeDialog.configured_archive()
            archive.setText(str(destination or "尚未选择"))
            pack = None
            try:
                if destination is not None:
                    pack = load_library_keywords(destination, self.route_store.database)
                keyword_status.setText(keyword_summary(pack) if pack is not None else "未添加资料库词库")
            except ERRORS as error:
                keyword_status.setText(f"无法读取资料库词库 · {error}")
            view_keywords.setEnabled(pack is not None)
            try:
                configured = configured_directory("watch-source.txt")
            except ERRORS:
                configured = "原目录不可用，请重新选择"
            source.setText(str(configured or "尚未选择"))

        refresh()
        dialog.exec()

    def update_archive_summary(self):
        destination = IntakeDialog.configured_archive()
        self.archive_summary.setText(f"资料库  {destination}" if destination else "尚未设置资料库目录")

    def configure_archive_folder(self):
        previous = IntakeDialog.configured_archive()
        start = previous or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        selected = QFileDialog.getExistingDirectory(self, "选择资料库目录", str(start))
        if not selected:
            return
        try:
            picked = Path(selected).resolve(strict=True)
            if self.confirm_archive_folder(previous, picked):
                self.activate_archive_folder(picked)
        except ERRORS as error:
            QMessageBox.warning(self, "无法设置资料库", str(error))

    def confirm_archive_folder(self, previous, picked):
        if previous is None or previous == picked or not (self.groups or self.source_store.list()):
            return True
        choice = QMessageBox.question(
            self, "更改资料库目录",
            "切换后，已登记学习群仍指向原接收目录。使用相对路径的本地来源将改用新资料库。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        return choice == QMessageBox.StandardButton.Yes

    def create_archive_folder(self, parent):
        previous = IntakeDialog.configured_archive()
        start = previous.parent if previous else QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation,
        )
        dialog = LibrarySetupDialog(parent, start)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        picked, course = dialog.selection
        try:
            if not self.confirm_archive_folder(previous, picked):
                return
            folder, _ = create_library(picked.parent, picked.name, course, database=self.route_store.database)
        except ERRORS as error:
            QMessageBox.warning(parent, "无法新建资料库", str(error))
            return
        try:
            self.activate_archive_folder(folder)
        except ERRORS as error:
            QMessageBox.warning(parent, "资料库已创建", f"未能切换至 {folder}。可重新选择此目录。\n{error}")

    def activate_archive_folder(self, picked):
        save_watch_destination(picked)
        self.update_archive_summary()
        self.refresh_auto_monitor()
        self.refresh_local_sources()

    def require_archive(self):
        destination = IntakeDialog.configured_archive()
        if destination is None:
            self.show_directory_settings()
            destination = IntakeDialog.configured_archive()
        return destination

    def open_archive_folder(self):
        destination = self.require_archive()
        if destination is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(destination))):
            QMessageBox.warning(self, "无法打开资料库", str(destination))

    def open_app_data(self):
        try:
            GROUP_DATABASE.parent.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(GROUP_DATABASE.parent))):
                raise OSError("Windows 无法打开应用数据目录。")
        except ERRORS as error:
            QMessageBox.warning(self, "无法打开应用数据目录", str(error))

    def show_about(self):
        QMessageBox.information(
            self, "关于微信学习资料智能归档管理器",
            f"WeChatStudyManager  {APP_VERSION}\n\n"
            "资料和索引保存在本机。应用独立运行，与微信客户端的来源信息不互通。",
        )

    def show_library_search(self):
        from database.library_search import LibrarySearch
        from ui.library_search import LibrarySearchDialog

        if not self.isVisible():
            self.show_from_tray()
        destination = self.require_archive()
        if destination is not None:
            index = LibrarySearch(GROUP_DATABASE.with_name("library-index.sqlite3"))
            LibrarySearchDialog(self, destination, index).exec()

    def configure_download_source(self):
        if IntakeDialog.configured_archive() is None:
            QMessageBox.information(self, "请选择资料库", "请先在上方选择存放归档副本的资料库目录。")
            return
        try:
            current = configured_directory("watch-source.txt") or Path.home()
        except ERRORS:
            current = Path.home()
        selected = QFileDialog.getExistingDirectory(self, "选择微信文件下载目录", str(current))
        if not selected:
            return
        try:
            save_watch_source(Path(selected))
        except ERRORS as error:
            QMessageBox.warning(self, "无法设置微信下载目录", str(error))
            return
        self.refresh_auto_monitor()

    def show_automatic_imports(self):
        try:
            rows = self.auto_history.recent()
        except ERRORS as error:
            QMessageBox.warning(self, "无法读取自动添加记录", str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("自动添加记录")
        dialog.resize(820, 360)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(
            "归属来自本机规则。待核对的文件仍在微信下载目录，可从「打开微信文件」继续处理。",
            "muted",
        ))
        tree = QTreeWidget()
        tree.setHeaderLabels(["处理时间", "文件", "结果", "匹配的学习群", "目标路径"])
        tree.setRootIsDecorated(False)
        for when, relative, state, group, root, target, detail in rows:
            item = QTreeWidgetItem([when, Path(relative).name, state, group or "", target or ""])
            location = Path(target) if target else Path(root) / relative
            item.setData(0, Qt.ItemDataRole.UserRole, str(location.parent))
            item.setToolTip(1, f"{Path(root) / relative}\n{detail}" if detail else str(location))
            tree.addTopLevelItem(item)
        for column in (0, 2):
            tree.resizeColumnToContents(column)
        tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        tree.setAccessibleName("最近自动添加的资料")
        layout.addWidget(tree)
        if not rows:
            layout.addWidget(label("暂无自动添加记录。", "muted"))
        buttons = QDialogButtonBox()
        folder = buttons.addButton("打开所在目录", QDialogButtonBox.ButtonRole.ActionRole)
        folder.setEnabled(False)
        tree.itemSelectionChanged.connect(lambda: folder.setEnabled(tree.currentItem() is not None))
        folder.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(tree.currentItem().data(0, Qt.ItemDataRole.UserRole))
        ))
        buttons.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()


    def show_auto_status(self, update):
        if self.auto_checkbox.isChecked():
            self.auto_status.setText(update.partition(" · ")[0])
            self.auto_status.setToolTip(update)

    def open_downloads(self):
        from ui.download_archive import review_downloads

        if not self.isVisible():
            self.show_from_tray()
        destination = self.require_archive()
        if destination is None:
            return
        default = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        recent = self.preferences.value("local_downloads/last_folder", default, type=str)
        start = recent if recent and Path(recent).is_dir() else default
        patterns = " ".join(f"*{extension}" for extension in sorted(SUPPORTED))
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择要整理的下载资料", start, f"学习资料 ({patterns})",
        )
        if not files:
            return
        self.preferences.setValue("local_downloads/last_folder", str(Path(files[0]).parent))
        try:
            review_downloads(
                self, files, destination, self.groups, self.route_store,
                on_archived=self.keyword_monitor.enqueue_archive, batch_preview=len(files) > 1,
            )
        except ERRORS as error:
            QMessageBox.warning(self, "无法整理下载资料", str(error))

    def open_wechat_file(self):
        from ui.qt_archive_dialog import confirm_archive

        try:
            source, destination = watch_paths()
        except (OSError, UnicodeError, ValueError) as error:
            QMessageBox.warning(self, "无法打开微信文件", str(error))
            return

        patterns = " ".join(f"*{ext}" for ext in sorted(SUPPORTED))
        selected, _ = QFileDialog.getOpenFileName(self, "选择微信学习文件", str(source), f"学习文件 ({patterns})")
        if not selected:
            return
        path = Path(selected)
        try:
            relative = path.relative_to(source)
            if not path.resolve(strict=True).is_relative_to(source) or path.suffix.lower() not in SUPPORTED:
                raise ValueError("请选择微信下载目录内受支持的学习资料。")
            info = path.lstat()
            signature = (info.st_size, info.st_mtime_ns)
            if not is_unchanged(path, signature):
                raise ValueError("请选择普通文件。")
            birth = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
            key = hashlib.sha256(f"{path.resolve()}|{birth}|{signature}".encode()).hexdigest()
            setting = f"opened/{key}"
            if not self.preferences.value(setting, False, type=bool):
                groups = archive_groups(self.groups, destination)
                index = ArchiveIndex(destination)
                matcher = RegisteredArchiveMatcher(groups, destination, store=self.route_store)
                plan = prepare_download(path, destination, matcher, index, source_root=source)
                suggestion = plan.suggestion
                proposed = suggestion.target if suggestion.groups else backlog_target(path, destination)
                reason = "首次打开此文件。你可以先归档，也可以直接打开。"
                if suggestion.groups:
                    reason += "\n" + suggestion.reason
                suggested_folder = proposed.parent if proposed else destination
                target = confirm_archive(
                    path, relative, destination, suggested_folder,
                    False, None, reason, require_choice=proposed is None,
                    folder_uncertain=suggestion.folder_uncertain, skip_label="直接打开", preview_only=True,
                )
                if target is not None:
                    result, _, _ = commit_download(
                        plan, target, destination, groups, self.route_store, index,
                        create_parents=True, origin=source, origin_kind="微信下载目录",
                    )
                    path = result.path
                    from ui.keyword_suggestions import offer_archive_keywords

                    if result.created:
                        offer_archive_keywords(path, self)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise OSError("Windows 无法打开该文件，请检查默认打开方式。")
            self.preferences.setValue(setting, True)
            self.preferences.sync()
        except ERRORS as error:
            QMessageBox.warning(self, "操作未完成", str(error))

    def review_recent(self):
        try:
            source, destination = map(str, watch_paths())
        except ERRORS as error:
            QMessageBox.warning(
                self, "无法读取整理路径", str(error),
            )
            return
        self.recent_result = QTemporaryDir()
        if not self.recent_result.isValid():
            QMessageBox.warning(self, "无法启动整理", "无法创建临时结果文件。")
            self.recent_result = None
            return
        self.recent_button.setEnabled(False)
        runner = [] if getattr(sys, "frozen", False) else ["-B", str(SOURCE_ROOT / "desktop_entry.py")]
        self.recent_process.start(sys.executable, [
            *runner, "--review-recent", source, destination, self.recent_result.filePath("result.txt"),
        ])

    def recent_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.recent_button.setEnabled(True)
            self.recent_result = None
            QMessageBox.warning(self, "无法启动整理", self.recent_process.errorString())

    def recent_finished(self, code, status):
        self.recent_button.setEnabled(True)
        try:
            output = (
                Path(self.recent_result.filePath("result.txt")).read_text(encoding="utf-8").strip()
                if self.recent_result is not None else ""
            )
        except OSError:
            output = ""
        self.recent_result = None
        if code or status != QProcess.ExitStatus.NormalExit:
            QMessageBox.warning(self, "整理未完整结束", output or "请检查本地整理配置。")
        else:
            QMessageBox.information(self, "近七天整理结果", output or "本轮核对已结束。")

    @staticmethod
    def panel(columns, stretch):
        frame = QFrame()
        frame.setProperty("panel", True)
        columns.addWidget(frame, stretch)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(9)
        return layout

    def populate(self, selected=""):
        self.group_list.blockSignals(True)
        self.group_list.clear()
        names = sorted(self.groups)
        self.group_list.addItems(names)
        if names:
            self.group_list.setCurrentRow(names.index(selected) if selected in names else 0)
        self.group_list.blockSignals(False)
        item = self.group_list.currentItem()
        self.select_group(item.text() if item else "")
        self.filter_groups(self.group_filter.text())

    def filter_groups(self, text):
        term = text.strip().casefold()
        for row in range(self.group_list.count()):
            item = self.group_list.item(row)
            item.setHidden(term not in item.text().casefold())

    def confirm_edit(self):
        if not self.current or self.keywords.toPlainText() == self.saved:
            return True
        choice = QMessageBox.question(
            self, "关键词尚未保存", "是否保存当前群的关键词？",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if choice == QMessageBox.StandardButton.Save:
            return self.save_rules()
        return choice == QMessageBox.StandardButton.Discard

    def select_group(self, name):
        if name != self.current and not self.confirm_edit():
            items = self.group_list.findItems(self.current, Qt.MatchFlag.MatchExactly)
            if items:
                with QSignalBlocker(self.group_list):
                    self.group_list.setCurrentItem(items[0])
            return
        self.current = name
        self.details_scroll.setVisible(bool(name))
        self.empty.setVisible(not name)
        self.selected_title.setText(name or "尚未登记学习群")
        if not name:
            return
        path = self.groups[name]
        self.directory.setText(f"接收目录  {path}")
        self.status.clear()
        self.saved = ""
        self.save_button.setEnabled(False)
        try:
            self.saved = "\n".join(load_keywords(name))
        except ERRORS as error:
            self.status.setText(f"无法读取关键词  {error}")
        else:
            self.save_button.setEnabled(True)
        self.keywords.setReadOnly(not self.save_button.isEnabled())
        self.library_button.setEnabled(self.save_button.isEnabled())
        self.keywords.setPlainText(self.saved)
        self.sample.clear()
        self.update_preview()

    def add_group(self):
        if self.confirm_edit():
            self.show_intake_dialog()

    def edit_group(self):
        if self.confirm_edit():
            self.show_intake_dialog(self.current, self.groups[self.current])

    def refresh_group_states(self):
        try:
            groups = load_groups()
        except ERRORS as error:
            self.status.setText(f"无法刷新学习群 · {error}")
            return
        if groups != self.groups and (not self.current or self.keywords.toPlainText() == self.saved):
            self.groups = groups
            self.populate(self.current)

    def manage_groups(self):
        if not self.confirm_edit():
            return
        self.saved = self.keywords.toPlainText()
        dialog = QDialog(self)
        dialog.setWindowTitle("管理学习群")
        dialog.setMinimumWidth(520)
        form = QFormLayout(dialog)
        picker = QComboBox()
        folder = label()
        form.addRow("学习群", picker)
        form.addRow("接收目录", folder)
        form.addRow(label("暂停或移除后，历史和目录仍可查看。可在此恢复启用。", "muted"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        actions = {
            state: buttons.addButton(text, QDialogButtonBox.ButtonRole.ActionRole)
            for state, text in (("active", "恢复启用"), ("paused", "暂停"), ("removed", "移除"))
        }
        form.addRow(buttons)
        states = {}

        def update():
            current = states.get(picker.currentData())
            folder.setText(str(current[0]) if current else "")
            for state, button in actions.items():
                button.setEnabled(current is not None and state != current[1] and
                                  (state != "paused" or current[1] == "active"))

        def reload():
            nonlocal states
            current = picker.currentData() or self.current
            states = load_group_states()
            with QSignalBlocker(picker):
                picker.clear()
                for name, (_, state) in states.items():
                    picker.addItem(f"{name} · {GROUP_STATES[state]}", name)
                picker.setCurrentIndex(max(picker.findData(current), 0))
            update()

        def change(state):
            try:
                set_group_state(picker.currentData(), state)
                self.refresh_group_states()
                reload()
            except ERRORS as error:
                QMessageBox.warning(dialog, "无法更改学习群状态", str(error))

        picker.currentIndexChanged.connect(update)
        for state, button in actions.items():
            button.clicked.connect(lambda _, selected=state: change(selected))
        try:
            reload()
            dialog.exec()
        except ERRORS as error:
            QMessageBox.warning(self, "无法读取学习群", str(error))

    def show_intake_dialog(self, name="", path=None):
        dialog = IntakeDialog(self, name, path)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.groups[dialog.result_name] = dialog.result_path
            self.saved = self.keywords.toPlainText()
            self.group_filter.clear()
            self.populate(dialog.result_name)
            self.status.setText("接收目录已保存。")


    def offer_desktop_shortcut(self):
        if not self.preferences.contains(SHORTCUT_PROMPT_KEY):
            self.confirm_desktop_shortcut()

    def confirm_desktop_shortcut(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle("创建桌面快捷方式")
        dialog.setText("要为微信学习资料智能归档管理器创建桌面快捷方式吗？")
        create = dialog.addButton("创建快捷方式", QMessageBox.ButtonRole.AcceptRole)
        skip = dialog.addButton("暂不创建", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(skip)
        dialog.setEscapeButton(skip)
        dialog.exec()

        if not self.preferences.contains(SHORTCUT_PROMPT_KEY):
            self.preferences.setValue(SHORTCUT_PROMPT_KEY, True)
            self.preferences.sync()
            if self.preferences.status() != QSettings.Status.NoError:
                QMessageBox.warning(self, "无法保存选择", "无法记录本次选择，下次启动可能再次询问。")
        if dialog.clickedButton() != create:
            return

        target = Path(sys.executable) if getattr(sys, "frozen", False) else (
            SOURCE_ROOT / "Start-WeChatStudyManager-GUI.cmd"
        )
        try:
            _, created = create_desktop_shortcut(target, icon=APP_ICON if target.suffix == ".cmd" else None)
        except ERRORS as error:
            QMessageBox.warning(self, "无法创建桌面快捷方式", str(error))
            return
        self.status.setText("已创建桌面快捷方式。" if created else "桌面已存在同名快捷方式。")

    def open_folder(self):
        path = self.groups[self.current]
        if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "无法打开目录", "请检查目录是否可用，或点击「更改或创建目录」。")

    def save_rules(self):
        terms = clean_keywords(self.keywords.toPlainText())
        try:
            save_keywords(self.current, terms)
        except ERRORS as error:
            QMessageBox.warning(self, "无法保存关键词", str(error))
            return False
        self.saved = "\n".join(terms)
        self.keywords.setPlainText(self.saved)
        self.status.setText(f"已为「{self.current}」保存 {len(terms)} 个关键词。")
        return True

    def add_library_keywords(self, editor, field, parent):
        current = editor.toPlainText()
        try:
            terms = choose_library_keywords(parent, self.current, field, current)
        except ERRORS as error:
            QMessageBox.warning(parent, "无法打开关键词库", str(error))
            return
        if terms:
            editor.setPlainText("\n".join(clean_keywords("\n".join([current, *terms]))))

    def edit_body_keywords(self):
        group = self.current
        try:
            rules = load_keywords(group, field="body")
        except ERRORS as error:
            QMessageBox.warning(self, "无法读取正文关键词", str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"正文关键词 · {group}")
        dialog.setMinimumWidth(500)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("每行填写一个课程专用词。文件名未命中时，整理程序会在正文样本中匹配这些词。"))
        editor = QTextEdit()
        editor.setAcceptRichText(False)
        editor.setAccessibleName("正文识别关键词")
        editor.setPlainText("\n".join(rules))
        layout.addWidget(editor)
        test = QPushButton("选择文件试匹配…")
        library = QPushButton("正文关键词库…")
        library.clicked.connect(lambda: self.add_library_keywords(editor, "body", dialog))
        tools = QHBoxLayout()
        tools.addWidget(test)
        tools.addWidget(library)
        tools.addStretch()
        layout.addLayout(tools)
        result = label("", "muted")
        layout.addWidget(result)

        def test_file():
            selected, _ = QFileDialog.getOpenFileName(
                dialog, "选择资料试匹配正文", str(self.groups[group]),
                "正文识别文件 (*.pdf *.docx *.pptx *.xlsx *.txt)",
            )
            if not selected:
                return
            try:
                text = extract_body_sample(Path(selected))
            except Exception as error:
                result.setText(f"无法读取正文：{error}")
                return
            hits = matching_body_keywords(text, clean_keywords(editor.toPlainText()))
            if not text.strip():
                result.setText("未读到文字。图片和扫描件暂不参与正文匹配。")
            elif hits:
                result.setText("命中正文关键词：" + "、".join(hits))
            else:
                result.setText("已读取正文，未命中当前关键词。")

        def save():
            try:
                save_keywords(group, clean_keywords(editor.toPlainText()), field="body")
            except ERRORS as error:
                QMessageBox.warning(dialog, "无法保存正文关键词", str(error))
                return
            dialog.accept()

        test.clicked.connect(test_file)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def update_preview(self):
        sample = self.sample.text().strip()
        terms = clean_keywords(self.keywords.toPlainText())
        matches = matching_keywords(sample, terms)
        self.preview_result.setText(
            ("命中  " + "、".join(matches) if matches else "未命中关键词") if sample else "输入文件名后显示命中结果"
        )

    def show_from_tray(self):
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        modal = QApplication.activeModalWidget()
        active = modal or self
        active.raise_()
        active.activateWindow()

    def tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.show_from_tray()

    def review_from_tray(self):
        self.show_from_tray()
        if self.recent_button.isEnabled():
            self.review_recent()

    def quit_from_tray(self):
        modal = QApplication.activeModalWidget()
        if modal is not None:
            modal.raise_()
            modal.activateWindow()
            return
        self.show_from_tray()
        if self.recent_process.state() != QProcess.ProcessState.NotRunning:
            QMessageBox.information(self, "整理仍在进行", "请先在整理窗口结束本轮，再退出程序。")
            return
        if self.confirm_edit():
            if self.tray is not None:
                self.tray.hide()
            QApplication.quit()

    def closeEvent(self, event):
        if not self.confirm_edit():
            event.ignore()
        elif self.tray is not None:
            event.ignore()
            self.hide()
        else:
            event.accept()


STYLE = """
QMainWindow { background: #edf3f5; }
QWidget { color: #18283b; font-size: 14px; }
QLabel[role="title"] { font-size: 27px; font-weight: bold; color: #152a41; }
QLabel[role="heading"] { font-size: 17px; font-weight: bold; }
QLabel[role="muted"] { color: #475d73; }
QFrame[panel="true"] { background: white; border: 1px solid #d4e0e6; border-radius: 10px; }
QScrollArea#groupDetailsScroll, QWidget#groupDetails { background: white; }
QMenuBar { background: #f8fbfc; border-bottom: 1px solid #d4e0e6; }
QMenuBar::item { padding: 5px 13px; }
QMenuBar::item:selected, QMenu::item:selected { background: #ddedef; color: #122e34; }
QListWidget, QLineEdit, QTextEdit {
    background: white; border: 1px solid #becddd; border-radius: 5px; padding: 6px;
    selection-background-color: #d6eaff; selection-color: #142a48;
}
QListWidget::item { padding: 7px; }
QPushButton {
    background: #f5f8fb; border: 1px solid #becddd; border-radius: 5px; padding: 6px 12px;
}
QPushButton[primary="true"] { background: #15565b; color: white; border-color: #15565b; }
QPushButton[primary="true"]:hover { background: #1b656b; }
QPushButton:hover { border-color: #3973ad; }
QPushButton:disabled { color: #6a7887; background: #e6ecf3; }
QLineEdit:focus, QTextEdit:focus, QListWidget:focus, QPushButton:focus { border-color: #2866a4; }
QHeaderView::section { background: #edf3f5; padding: 6px; border: 0; border-bottom: 1px solid #d4e0e6; }
"""


def configure_application(app):
    app.setApplicationName("WeChatStudyManager")
    app.setApplicationVersion(APP_VERSION)
    app.setStyle("Fusion")
    family = "Microsoft YaHei UI"
    if not QFontDatabase.hasFamily(family):
        font_id = QFontDatabase.addApplicationFont(str(SOURCE_ROOT / "assets" / "NotoSansCJKsc-Regular.otf"))
        families = QFontDatabase.applicationFontFamilies(font_id)
        family = families[0] if families else app.font().family()
    font = app.font()
    font.setFamily(family)
    app.setFont(font)
    app.setStyleSheet(STYLE)


def main():
    app = QApplication(sys.argv)
    try:
        GROUP_DATABASE.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(GROUP_DATABASE.with_name("desktop.lock")))
        lock.setStaleLockTime(0)
        request = GROUP_DATABASE.with_name("desktop.activate")
        if not acquire_or_activate(lock, request):
            return 0
        configure_application(app)
        window = StudyManager()
    except ERRORS as error:
        QMessageBox.critical(None, "无法打开主窗口", str(error))
        return 1
    listener = activation_listener(request, window.show_from_tray, app)
    window.show()
    QTimer.singleShot(0, window.offer_desktop_shortcut)
    app.aboutToQuit.connect(window.download_monitor.stop)
    app.aboutToQuit.connect(window.keyword_monitor.stop)
    app.aboutToQuit.connect(window.stop_local_sources)
    QTimer.singleShot(0, window.start_auto_monitor)
    result = app.exec()
    listener.stop()
    if window.download_monitor.thread.is_alive():
        window.download_monitor.thread.join(timeout=2)
    if window.keyword_monitor.thread.is_alive():
        window.keyword_monitor.thread.join(timeout=2)
    for monitor in window.local_monitors.values():
        if monitor.thread.is_alive():
            monitor.thread.join(timeout=2)
    lock.unlock()
    return result



















