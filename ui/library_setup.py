from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout,
)

from config.keyword_library import KEYWORD_PACKS
from core.library_setup import initial_library_keywords, new_library_path


def keyword_summary(pack):
    return f"「{pack.course}」词库 · 文件名 {len(pack.filename)} 个 · 正文 {len(pack.body)} 个"


class LibrarySetupDialog(QDialog):
    def __init__(self, parent, start):
        super().__init__(parent)
        self.setWindowTitle("新建资料库")
        self.setMinimumWidth(560)
        self.selection = None
        form = QFormLayout(self)
        self.parent_path = QLineEdit(str(start))
        browse = QPushButton("选择上级目录…")
        browse.clicked.connect(self.browse)
        row = QHBoxLayout()
        row.addWidget(self.parent_path)
        row.addWidget(browse)
        form.addRow("保存位置", row)
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如 大学英语四级")
        form.addRow("资料库名称", self.name)
        self.course = QComboBox()
        self.course.addItem("按资料库名称自动添加", None)
        self.course.addItem("暂不添加", "")
        for name in KEYWORD_PACKS:
            self.course.addItem(name, name)
        form.addRow("初始关键词", self.course)
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        form.addRow(self.preview)
        self.name.textChanged.connect(self.update_preview)
        self.course.currentIndexChanged.connect(self.update_preview)
        self.update_preview()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("创建并启用", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def browse(self):
        selected = QFileDialog.getExistingDirectory(self, "选择资料库的上级目录", self.parent_path.text())
        if selected:
            self.parent_path.setText(selected)

    def update_preview(self):
        course = self.course.currentData()
        pack = initial_library_keywords(self.name.text().strip(), course)
        if pack is not None:
            message = "创建时添加全部关键词\n" + keyword_summary(pack)
        elif course == "":
            message = "创建时不添加关键词。"
        else:
            message = "无法识别出唯一课程时，可在「初始关键词」中指定词库。"
        self.preview.setText(message)

    def save(self):
        try:
            parent = self.parent_path.text().strip()
            if not parent:
                raise ValueError("请选择资料库的上级目录。")
            path = new_library_path(Path(parent), self.name.text().strip())
        except (OSError, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "无法新建资料库", str(error))
            return
        self.selection = path, self.course.currentData()
        self.accept()


def show_library_keywords(parent, pack):
    dialog = QDialog(parent)
    dialog.setWindowTitle("资料库关键词")
    dialog.resize(540, 430)
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel(keyword_summary(pack)))
    tabs = QTabWidget()
    for title, words in (("文件名关键词", pack.filename), ("正文关键词", pack.body)):
        terms = QPlainTextEdit("\n".join(words))
        terms.setReadOnly(True)
        tabs.addTab(terms, title)
    layout.addWidget(tabs)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()
