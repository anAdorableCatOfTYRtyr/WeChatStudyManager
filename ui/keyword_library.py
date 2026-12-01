from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from config.cs_curriculum import COURSES
from config.keyword_library import KEYWORD_PACKS
from config.ruc_curriculum import RUC_COURSES, RUC_EXTRA_COURSES
from core.archive_routes import course_names
from core.course_search import compare_course_text
from core.keywords import clean_keywords, matching_body_keywords, normalized, normalized_body
from database.keyword_learning import KeywordStore


def choose_library_keywords(parent, group: str, field: str, existing: str) -> list[str]:
    dialog = QDialog(parent)
    title = "正文" if field == "body" else "文件名"
    dialog.setWindowTitle(f"关键词库 · {title}")
    dialog.resize(620, 540)
    layout = QVBoxLayout(dialog)
    help_text = QLabel("默认勾选当前课程的全部可添加词。可取消个别词，再加入编辑区保存。")
    help_text.setWordWrap(True)
    layout.addWidget(help_text)

    search = QLineEdit()
    search.setAccessibleName("搜索课程词库")
    search.setPlaceholderText("搜索课程、课号或知识点，例如 中国人民大学 或 进程调度")
    text_mode = QPushButton("文本比对")
    text_mode.setCheckable(True)
    search_row = QHBoxLayout()
    search_row.addWidget(search, 1)
    search_row.addWidget(text_mode)
    layout.addLayout(search_row)
    sample = QPlainTextEdit()
    sample.setAccessibleName("待比对文本")
    sample.setPlaceholderText("粘贴标题、课纲或正文片段，再点击「比对文本」。")
    sample.setMaximumHeight(100)
    sample.hide()
    layout.addWidget(sample)
    compare = QPushButton("比对文本")
    compare.hide()
    layout.addWidget(compare, alignment=Qt.AlignmentFlag.AlignLeft)
    course = QComboBox()
    course.setAccessibleName("课程词库")
    local_name = "本群新增词库"
    learned = KeywordStore().words(group, field)
    packs = {local_name: learned} if learned else {}
    packs.update({name: rules[field] for name, rules in KEYWORD_PACKS.items() if rules.get(field)})
    layout.addWidget(course)
    summary = QLabel()
    summary.setWordWrap(True)
    layout.addWidget(summary)
    catalog = QListWidget()
    catalog.setAccessibleName(f"{title}候选关键词")
    layout.addWidget(catalog)
    selection_actions = QHBoxLayout()
    select_all = QPushButton("全选当前词库")
    clear_selection = QPushButton("取消当前词库勾选")
    selection_actions.addWidget(select_all)
    selection_actions.addWidget(clear_selection)
    selection_actions.addStretch()
    layout.addLayout(selection_actions)
    info = QLabel()
    info.setWordWrap(True)
    layout.addWidget(info)

    buttons = QDialogButtonBox()
    add = buttons.addButton("加入所选词", QDialogButtonBox.ButtonRole.AcceptRole)
    buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
    layout.addWidget(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)

    saved = {normalized(term) for term in clean_keywords(existing)}
    checked_by_pack = {}
    text_hits = {}
    compared = False

    courses = {**COURSES, **RUC_EXTRA_COURSES}
    searchable = {}
    for name in packs:
        entry = courses.get(name)
        description = (entry.area, entry.summary) if entry else ()
        vocabulary = KEYWORD_PACKS.get(name, {field: learned})
        searchable[name] = normalized(" ".join((
            name, *description, *vocabulary.get("filename", ()), *vocabulary.get("body", ()),
            "中国人民大学 人大 RUC" if name in RUC_COURSES else "",
        )))

    def available_words(name):
        return {key: word for word in packs.get(name, ()) if (key := normalized(word)) not in saved}

    def current_words(name):
        if name in checked_by_pack:
            return checked_by_pack[name]
        return available_words(name)

    def selected_words():
        selected = {key: word for pack in checked_by_pack.values() for key, word in pack.items()}
        selected.update(current_words(course.currentText()))
        return selected

    def refresh_selection():
        name = course.currentText()
        current = current_words(name)
        selected = selected_words()
        add.setEnabled(bool(selected))
        select_all.setEnabled(bool(available_words(name).keys() - current.keys()))
        clear_selection.setEnabled(bool(current))
        if not name:
            message = (
                "未在文本中找到词库里的课名、课号或知识点。"
                if compared else "请输入要比对的文本。" if text_mode.isChecked() else "没有匹配的课程。"
            )
            info.setText(message)
        else:
            info.setText(f"已勾选 {len(selected)} 个词。" if selected else "")

    def show_pack():
        name = course.currentText()
        entry = courses.get(name)
        current = current_words(name)
        summary.setText(
            f"{entry.area} · {entry.summary}" if entry else (
                "这些词可跨课程使用，归档时可能需要手选目录。" if name == "通用文件名" else ""
            )
        )
        if name in RUC_COURSES:
            labels = "、".join(f"{title}（{code}）" for title, code in RUC_COURSES[name])
            summary.setText(f"{summary.text()}\n中国人民大学 2021 级公开方案：{labels}")
        hits = text_hits.get(name, ())
        if hits:
            summary.setText(f"{summary.text()}\n文本命中：" + "、".join(hits[:10]))
        hit_keys = {normalized_body(term) for term in hits}
        summary.setVisible(bool(summary.text()))
        with QSignalBlocker(catalog):
            catalog.clear()
            words = sorted(packs.get(name, ()), key=lambda word: normalized_body(word) not in hit_keys)
            for word in words:
                key = normalized(word)
                tag = "（文本命中）" if normalized_body(word) in hit_keys else ""
                item = QListWidgetItem(word + tag, catalog)
                item.setData(Qt.ItemDataRole.UserRole, word)
                if key in saved:
                    item.setText(f"{word}（已在编辑区）")
                    item.setCheckState(Qt.CheckState.Checked)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                else:
                    item.setCheckState(Qt.CheckState.Checked if key in current else Qt.CheckState.Unchecked)
        refresh_selection()

    def show_courses(names, current=""):
        with QSignalBlocker(course):
            course.clear()
            course.addItems(names)
            if current in names:
                course.setCurrentText(current)
        course.setEnabled(bool(names))
        show_pack()

    def filter_courses(query="", preferred=""):
        tokens = normalized(query).split()
        names = [name for name, text in searchable.items() if all(token in text for token in tokens)]
        show_courses(names, preferred or course.currentText())

    def change_search_mode(enabled):
        nonlocal compared
        search.setEnabled(not enabled)
        sample.setVisible(enabled)
        compare.setVisible(enabled)
        text_hits.clear()
        compared = False
        if enabled:
            show_courses([])
            sample.setFocus()
        else:
            filter_courses(search.text())
            search.setFocus()

    def compare_text():
        nonlocal compared
        text = sample.toPlainText().strip()
        text_hits.clear()
        if (local_hits := matching_body_keywords(text, learned)):
            text_hits[local_name] = local_hits
        text_hits.update(compare_course_text(text))
        compared = bool(text)
        show_courses([name for name in text_hits if name in packs])

    def update_selection(item):
        word = item.data(Qt.ItemDataRole.UserRole)
        key = normalized(word)
        name = course.currentText()
        if name not in checked_by_pack:
            checked_by_pack[name] = available_words(name)
        current = checked_by_pack[name]
        if item.checkState() == Qt.CheckState.Checked:
            current[key] = word
        else:
            current.pop(key, None)
        refresh_selection()

    def set_current_selection(enabled):
        name = course.currentText()
        checked_by_pack[name] = available_words(name) if enabled else {}
        show_pack()

    select_all.clicked.connect(lambda: set_current_selection(True))
    clear_selection.clicked.connect(lambda: set_current_selection(False))
    catalog.itemChanged.connect(update_selection)
    course.currentTextChanged.connect(show_pack)
    search.textChanged.connect(filter_courses)
    text_mode.toggled.connect(change_search_mode)
    compare.clicked.connect(compare_text)
    hints = course_names(group)
    names = [name for name in packs if normalized(name) in normalized(group)]
    preferred = hints[0] if len(hints) == 1 else max(names, key=len, default="")
    filter_courses(preferred=local_name if learned else preferred)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return list(selected_words().values())
    return []

