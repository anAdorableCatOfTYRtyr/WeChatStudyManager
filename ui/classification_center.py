from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
    QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from archive_backlog import SUPPORTED, RegisteredArchiveMatcher
from core.download_archive import archive_groups, commit_download
from core.library_reclassify import ArchiveIndex, apply_batch, evaluate, plan_folder_move, plan_group, trial, undo_latest
from core.local_sources import prepare_pending
from core.keywords import filename_suggestions
from core.subcategory import RoutePolicy, RouteRule, clean_path, remap_policy, safe_folder, search_key
from database.keyword_learning import KeywordStore
from database.sources import LOCAL_ORIGIN
from database.subcategory import RouteStore
from watch_downloads import snapshot

ERRORS = (OSError, RuntimeError, ValueError, TypeError, sqlite3.Error)
LAYOUT_LABELS = {"existing": "沿用现有目录", "type": "类型优先", "chapter": "章节优先", "topic": "专题优先", "week": "周次优先"}
MODE_LABELS = {"auto": "自动细分", "confirm": "人工确认", "course": "仅归到课程级"}
RULE_COLUMNS = ("相对路径", "别名", "正则", "排除词", "范围", "分值", "启用", "标签", "顺序", "用途")


def text_label(text):
    label = QLabel()
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    return label


def buttons(layout, actions):
    row = QHBoxLayout()
    for text, callback in actions:
        button = QPushButton(text)
        button.clicked.connect(callback)
        row.addWidget(button)
    row.addStretch()
    layout.addLayout(row)


def table(headers, stretch=1, editable=False):
    grid = QTableWidget(0, len(headers))
    grid.setHorizontalHeaderLabels(headers)
    grid.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    grid.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
    if not editable:
        grid.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    grid.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    return grid


def fill(grid, rows):
    grid.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            text = str(value)
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            grid.setItem(row, column, item)


def dropdown(labels):
    combo = QComboBox()
    for value, text in labels.items():
        combo.addItem(text, value)
    return combo


def select_value(combo, key):
    combo.setCurrentIndex(combo.findData(key))


def values(text):
    return [word.strip() for word in text.replace("、", ",").replace("，", ",").split(",") if word.strip()]


class ClassificationCenter(QDialog):
    def __init__(self, parent, groups, destination, source, selected="", database=None):
        super().__init__(parent)
        self.setWindowTitle("子目录分类中心")
        self.resize(1040, 690)
        self.groups = {name: folder.resolve() for name, folder in groups.items() if folder.is_dir()}
        self.destination, self.source = destination, source
        self.store = RouteStore(database)
        self.words = KeywordStore(database)
        self.active_policy = RoutePolicy()
        self.history_rows = []
        self.history_page = 0
        self.changes = []
        self.policy_change = None
        self.last_folder = None
        layout = QVBoxLayout(self)
        self.group = QComboBox()
        self.group.addItems(sorted(self.groups))
        if selected in self.groups:
            self.group.setCurrentText(selected)
        top = QHBoxLayout()
        top.addWidget(text_label("学习群"))
        top.addWidget(self.group, 1)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        top.addWidget(close)
        layout.addLayout(top)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.make_trial()
        self.make_rules()
        self.make_history()
        self.make_batch()
        self.group.currentTextChanged.connect(self.load_group)
        if self.groups:
            self.load_group()
        else:
            for index in (0, 1, 3):
                self.tabs.setTabEnabled(index, False)
            self.tabs.setCurrentIndex(2)
            self.reset_history()
            layout.addWidget(text_label("可以查看归档历史和处理待确认资料。使用课程规则前可登记对应目录。"))

    def group_name(self):
        return self.group.currentText()

    def root(self):
        folder = self.groups[self.group_name()]
        if folder == self.destination or not folder.is_relative_to(self.destination):
            raise OSError("该群目录不在当前资料库内。")
        return folder

    def attempt(self, operation):
        try:
            return operation()
        except ERRORS as error:
            QMessageBox.warning(self, "操作未完成", str(error))
            return None

    def tab(self, name):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        self.tabs.addTab(widget, name)
        return layout

    def make_trial(self):
        layout = self.tab("试分类与验收")
        self.sample = QLineEdit()
        self.sample.setPlaceholderText("输入文件名，或选择本地文件读取正文")
        layout.addWidget(self.sample)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview, 1)
        buttons(layout, [
            ("选择文件…", self.pick_sample),
            ("试分类", lambda: self.attempt(self.preview_sample)),
            ("登记预期目录…", lambda: self.attempt(self.add_check)),
            ("自动验证本群样本", lambda: self.attempt(self.run_checks)),
        ])
        self.checks = table(("样本", "预期目录", "实际目录", "决策", "课程匹配", "子目录匹配"))
        layout.addWidget(self.checks, 1)
        self.check_summary = text_label("先登记预期路径，再运行自动验证。")
        layout.addWidget(self.check_summary)
        self.sample.returnPressed.connect(lambda: self.attempt(self.preview_sample))

    def pick_sample(self):
        chosen, _ = QFileDialog.getOpenFileName(self, "选择试分类资料", str(self.root()))
        if chosen:
            self.sample.setText(chosen)
            self.attempt(self.preview_sample)

    def preview_sample(self):
        value = self.sample.text().strip()
        if not value:
            raise ValueError("请输入文件名或选择本地文件。")
        path = Path(value)
        result = trial(path, self.group_name(), self.root(), self.draft())
        course = RegisteredArchiveMatcher(self.groups, self.destination, store=self.store).suggest(path)
        candidates = "、".join(course.groups) or "缺少独立的课程证据"
        tags = "、".join(result.tags) or "无"
        self.preview.setPlainText(
            f"试用模板 · {self.group_name()}\n课程匹配 · {candidates}\n"
            f"预计动作 · {result.status}\n拟定路径 · {self.root() / result.relative / path.name}\n"
            f"标签 · {tags}\n正文 · {result.categories['body']}\n\n{result.describe()}"
        )
        return result

    def add_check(self):
        file = self.sample.text().strip()
        if not file:
            raise ValueError("请选择验收样本。")
        proposal = self.preview_sample()
        relative, ok = QInputDialog.getText(self, "登记预期目录", "相对课程路径（留空表示根目录）", text=proposal.relative)
        if ok:
            self.store.set_expected(Path(file), self.group_name(), clean_path(relative) if relative.strip() else "")

    def run_checks(self):
        group, policy = self.group_name(), self.draft()
        matcher = RegisteredArchiveMatcher(self.groups, self.destination, store=self.store)
        rows = evaluate(self.store, group, self.root(), policy)
        scheduled = self.store.checks(group)
        courses = [matcher.suggest(Path(path)).groups == (group,) for path, _ in scheduled]
        fill(self.checks, [
            (name, expected or "课程根", actual or "课程根", status, "通过" if course else "待核对", "通过" if ok else "不一致")
            for (name, expected, actual, status, ok), course in zip(rows, courses)
        ])
        total = len(rows)
        precise = sum(row[-1] for row in rows)
        auto = sum(row[3] == "已细分" for row in rows)
        self.check_summary.setText(
            f"样本 {total} · 课程正确 {sum(courses)}/{total} · 子目录正确 {precise}/{total} · 可自动细分 {auto}/{total} · 待确认或细分 {total-auto}"
        )

    def make_rules(self):
        layout = self.tab("模板与规则")
        form = QFormLayout()
        self.layout_choice = dropdown(LAYOUT_LABELS)
        self.mode = dropdown(MODE_LABELS)
        form.addRow("目录结构", self.layout_choice)
        form.addRow("自动化程度", self.mode)
        self.threshold = QSpinBox()
        self.margin = QSpinBox()
        self.depth = QSpinBox()
        self.threshold.setRange(1, 150)
        self.margin.setRange(1, 50)
        self.depth.setRange(1, 6)
        scores = QHBoxLayout()
        for caption, widget in (("分数门槛", self.threshold), ("领先分差", self.margin), ("最大层数", self.depth)):
            scores.addWidget(text_label(caption))
            scores.addWidget(widget)
        scores.addStretch()
        form.addRow(scores)
        self.create = QCheckBox("按需创建模板目录")
        self.body = QCheckBox("证据不足时读取正文")
        toggles = QHBoxLayout()
        toggles.addWidget(self.create)
        toggles.addWidget(self.body)
        form.addRow(toggles)
        self.chapter_names = QLineEdit()
        self.chapter_names.setPlaceholderText("4=中值定理与导数应用,5=不定积分")
        form.addRow("自定义章节名称", self.chapter_names)
        layout.addLayout(form)
        layout.addWidget(text_label("范围可填 filename、title、body 或 any。用途可填 route、chapter、type、course 或 tag。词与标签用逗号分隔。启停填 1 或 0。"))
        self.rules = table(RULE_COLUMNS, stretch=0, editable=True)
        layout.addWidget(self.rules, 1)
        buttons(layout, [
            ("新增规则", self.add_rule),
            ("移除选中", self.remove_rules),
            ("读取现有目录", lambda: self.attempt(self.load_folders_as_rules)),
            ("绑定词库关键词…", lambda: self.attempt(self.bind_keyword)),
            ("复制其他课程模板…", lambda: self.attempt(self.copy_template)),
        ])
        buttons(layout, [
            ("导入模板…", lambda: self.attempt(self.import_template)),
            ("导出模板…", lambda: self.attempt(self.export_template)),
            ("查看规则影响", lambda: self.attempt(self.preview_changes)),
            ("保存模板", lambda: self.attempt(self.save_rules)),
        ])
        self.rule_status = text_label("")
        layout.addWidget(self.rule_status)

    def load_group(self):
        self.active_policy = self.store.policy(self.group_name())
        self.show_policy(self.active_policy)
        self.rule_status.setText(f"当前已保存 · {self.active_policy.version}")
        self.changes = []
        self.policy_change = None
        fill(self.plan, [])
        self.reset_history()

    def show_policy(self, policy):
        select_value(self.layout_choice, policy.layout)
        select_value(self.mode, policy.mode)
        self.threshold.setValue(policy.threshold)
        self.margin.setValue(policy.margin)
        self.depth.setValue(policy.depth)
        self.create.setChecked(policy.create_templates)
        self.body.setChecked(policy.preview_body)
        self.chapter_names.setText(",".join(f"{key}={name}" for key, name in policy.chapter_names.items()))
        fill(self.rules, [])
        for rule in policy.rules:
            self.append_rule(rule)

    def append_rule(self, rule):
        row = self.rules.rowCount()
        fields = (rule.path, ",".join(rule.aliases), rule.pattern, ",".join(rule.excludes), rule.field,
                  rule.weight, int(rule.enabled), ",".join(rule.tags), rule.order, rule.purpose)
        self.rules.insertRow(row)
        for column, value in enumerate(fields):
            self.rules.setItem(row, column, QTableWidgetItem(str(value)))
        self.rules.item(row, 0).setData(Qt.ItemDataRole.UserRole, rule.id)

    def add_rule(self):
        path, ok = QInputDialog.getText(self, "新增目录规则", "相对课程路径")
        if ok:
            self.attempt(lambda: self.append_rule(RouteRule.make({"path": path.strip()})))

    def remove_rules(self):
        rows = {index.row() for index in self.rules.selectedIndexes()}
        for row in sorted(rows, reverse=True):
            self.rules.removeRow(row)

    def draft(self):
        chapters = {}
        for entry in values(self.chapter_names.text()):
            key, separator, name = entry.partition("=")
            if not separator:
                raise ValueError("自定义章节请使用「编号=名称」。")
            chapters[key.strip()] = name.strip()
        rules = []
        for row in range(self.rules.rowCount()):
            path, names, pattern, excludes, field, weight, enabled, tags, order, purpose = (
                self.rules.item(row, col).text() for col in range(len(RULE_COLUMNS))
            )
            if enabled not in {"0", "1"}:
                raise ValueError("规则启停只能填写 0 或 1。")
            rules.append({
                "id": self.rules.item(row, 0).data(Qt.ItemDataRole.UserRole), "path": path,
                "aliases": values(names), "pattern": pattern, "excludes": values(excludes),
                "field": field, "weight": int(weight), "enabled": enabled == "1",
                "tags": values(tags), "order": int(order), "purpose": purpose,
            })
        return RoutePolicy.load({
            "layout": self.layout_choice.currentData(), "mode": self.mode.currentData(),
            "threshold": self.threshold.value(), "margin": self.margin.value(), "depth": self.depth.value(),
            "create_templates": self.create.isChecked(), "preview_body": self.body.isChecked(),
            "rules": rules, "chapter_names": chapters,
        }, self.active_policy.version)

    def save_rules(self):
        draft = self.draft()
        broad = {"资料", "复习", "文件", "学习", "讲义", "课件"}
        risky = sorted({
            term for rule in draft.rules if rule.enabled and rule.purpose != "tag" and len(rule.aliases) == 1
            and not rule.pattern and not rule.excludes for term in rule.aliases if term in broad
        })
        if risky and QMessageBox.question(
            self, "确认范围较宽的规则", f"「{'、'.join(risky)}」可能命中很多资料。仍然保存？",
        ) != QMessageBox.StandardButton.Yes:
            return
        version = self.store.save(self.group_name(), draft, expected=self.active_policy.version)
        self.active_policy = self.store.policy(self.group_name())
        self.rule_status.setText(f"模板已保存 · {version}")

    def load_folders_as_rules(self):
        from core.subcategory import available_paths

        selected = {self.rules.item(row, 0).text() for row in range(self.rules.rowCount())}
        for path in sorted(available_paths(self.root(), self.depth.value()) - selected):
            self.append_rule(RouteRule.make({"path": path}))

    def bind_keyword(self, *, path=""):
        field, accepted = QInputDialog.getItem(self, "选择词的来源", "关键词类型", ["filename", "body"], editable=False)
        if not accepted:
            return
        options = self.words.words(self.group_name(), field)
        if not options:
            raise ValueError("请先在「待选关键词」里确认本群候选词。")
        word, accepted = QInputDialog.getItem(self, "选择关键词", "词库中的已确认词", options, editable=False)
        if not accepted:
            return
        labels = {"目录别名": "route", "章节词": "chapter", "资料类型词": "type", "课程线索": "course", "搜索标签": "tag"}
        purpose, accepted = QInputDialog.getItem(self, "选择关键词用途", "用途", list(labels), editable=False)
        if not accepted:
            return
        role = labels[purpose]
        relative = ""
        if role not in {"tag", "course"}:
            relative, accepted = QInputDialog.getText(self, "绑定子目录", "相对课程路径", text=path)
        if accepted:
            self.append_rule(RouteRule.make({
                "path": relative.strip(), "aliases": [word], "field": field,
                "purpose": role, "weight": 110, "tags": [word] if role == "tag" else [],
            }))
            self.rule_status.setText("绑定已加入草稿，可先查看规则影响再保存。")

    def copy_template(self):
        choices = [name for name in self.groups if name != self.group_name()]
        if not choices:
            raise ValueError("当前只有一个学习群。")
        name, accepted = QInputDialog.getItem(self, "复制课程模板", "来源课程", choices, editable=False)
        if accepted:
            self.show_policy(self.store.policy(name))
            self.rule_status.setText("模板已复制到当前课程草稿。")

    def import_template(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入本地模板", filter="JSON (*.json)")
        if path:
            if Path(path).stat().st_size > 1024 * 1024:
                raise ValueError("模板文件过大。")
            policy = RoutePolicy.load(json.loads(Path(path).read_text(encoding="utf-8-sig")))
            self.show_policy(policy)
            self.rule_status.setText("模板已导入草稿。")

    def export_template(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出本地模板", "分类模板.json", "JSON (*.json)")
        if path:
            Path(path).write_text(json.dumps(self.draft().document(), ensure_ascii=False, indent=2), encoding="utf-8")
            self.rule_status.setText("草稿已导出。")

    def make_history(self):
        layout = self.tab("待细分与历史")
        row = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("筛选文件、日期、标签、原因或目录")
        self.state = dropdown({"": "全部状态", "待细分": "待细分", "待确认": "待确认",
                               "已细分": "已细分", "人工整理": "人工整理", "已有副本": "已有副本"})
        row.addWidget(self.filter, 1)
        row.addWidget(self.state)
        self.origin_filter = dropdown({
            None: "全部来源", "微信下载目录": "微信下载目录", "下载文件夹": "下载文件夹",
            LOCAL_ORIGIN: LOCAL_ORIGIN, "拖入文件": "拖入文件", "": "未标注来源",
        })
        row.addWidget(self.origin_filter)
        self.all_courses = QCheckBox("所有课程")
        self.all_courses.setChecked(not self.groups)
        self.all_courses.setEnabled(bool(self.groups))
        self.all_courses.toggled.connect(self.reset_history)
        row.addWidget(self.all_courses)
        layout.addLayout(row)
        self.history_grid = table(("时间", "文件", "来源", "状态", "目标路径", "标签与理由"), stretch=4)
        self.history_grid.itemDoubleClicked.connect(lambda _: self.attempt(self.show_evidence))
        layout.addWidget(self.history_grid, 1)
        self.folder_hint = text_label("没有确定的归档目录时，可在学习资料库中新建子文件夹。")
        self.folder_hint.hide()
        layout.addWidget(self.folder_hint)
        self.history_grid.itemSelectionChanged.connect(self.update_folder_hint)
        buttons(layout, [
            ("刷新", self.refresh_history),
            ("查看证据", lambda: self.attempt(self.show_evidence)),
            ("同内容来源…", lambda: self.attempt(self.show_same_content)),
            ("批量选目录…", lambda: self.attempt(self.reassign)),
            ("新建子文件夹…", lambda: self.attempt(lambda: self.reassign(new_folder=True))),
            ("沿用上次目录", lambda: self.attempt(lambda: self.reassign(reuse=True))),
            ("跳过所选", lambda: self.attempt(self.dismiss)),
            ("提取更正规则…", lambda: self.attempt(self.rule_from_correction)),
        ])
        pagination = QHBoxLayout()
        self.history_previous = QPushButton("上一页")
        self.history_previous.clicked.connect(lambda: self.change_history_page(-1))
        self.history_next = QPushButton("下一页")
        self.history_next.clicked.connect(lambda: self.change_history_page(1))
        pagination.addWidget(self.history_previous)
        pagination.addWidget(self.history_next)
        self.counts = text_label("")
        pagination.addWidget(self.counts, 1)
        layout.addLayout(pagination)
        self.filter.textChanged.connect(self.reset_history)
        self.state.currentIndexChanged.connect(self.reset_history)
        self.origin_filter.currentIndexChanged.connect(self.reset_history)
        for sequence, action in (("Ctrl+Return", self.reassign), ("Ctrl+Delete", self.dismiss)):
            shortcut = QShortcut(QKeySequence(sequence), self.history_grid)
            shortcut.activated.connect(lambda handler=action: self.attempt(handler))
        for key, step in (("Alt+Left", -1), ("Alt+Right", 1)):
            shortcut = QShortcut(QKeySequence(key), self.history_grid)
            shortcut.activated.connect(lambda offset=step: self.history_grid.selectRow(
                max(0, min(self.history_grid.rowCount() - 1, self.history_grid.currentRow() + offset))
            ))

    def reset_history(self):
        self.history_page = 0
        self.refresh_history()

    def change_history_page(self, offset):
        self.history_page = max(0, self.history_page + offset)
        self.refresh_history()

    def refresh_history(self):
        group = "" if self.all_courses.isChecked() else self.group_name()
        size = 100
        rows = self.store.history(
            group, size + 1, include_unassigned=True, status=self.state.currentData(),
            origin_kind=self.origin_filter.currentData(), search=self.filter.text().strip(),
            offset=self.history_page * size,
        )
        self.history_previous.setEnabled(self.history_page > 0)
        self.history_next.setEnabled(len(rows) > size)
        rows = rows[:size]
        self.history_rows = rows
        fill(self.history_grid, [
            (when, Path(source).name, data.get("source_name") or data.get("origin_kind", ""), status, target or "尚未归档",
             " · ".join([*data.get("tags", []), data.get("reason", "")]))
            for _, when, _, source, target, _, status, data in rows
        ])
        summary = self.store.counts(group)
        corrections, pending, automatic = (summary.get(key, 0) for key in ("人工整理", "待细分", "已细分"))
        total = max(automatic + pending + corrections + summary.get("待确认", 0), 1)
        self.counts.setText(
            f"已细分 {automatic}（{automatic / total:.0%}） · 待细分 {pending} · "
            f"人工整理 {corrections} · 第 {self.history_page + 1} 页 · 本页 {len(rows)} 条"
        )

    def update_folder_hint(self):
        self.folder_hint.setVisible(any(row[6] in {"待确认", "待细分"} for row in self.selected_history()))

    def selected_history(self):
        indexes = self.history_grid.selectionModel().selectedRows()
        return [self.history_rows[row] for row in sorted(index.row() for index in indexes)
                if 0 <= row < len(self.history_rows)]

    def show_same_content(self):
        selected = self.selected_history()
        if not selected:
            return
        rows = self.store.same_content_sources(selected[0][5])
        if not rows:
            QMessageBox.information(self, "同内容来源", "这条记录暂无可核对的内容指纹。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("同内容来源")
        dialog.resize(900, 400)
        layout = QVBoxLayout(dialog)
        layout.addWidget(text_label(f"共找到 {len(rows)} 条来源，内容指纹一致。"))
        listing = table(("原始文件", "来源", "归属", "归档副本", "状态"), stretch=0)
        fill(listing, [(source, kind, group, target or "", status)
                       for source, kind, group, target, status in rows])
        layout.addWidget(listing)
        buttons(layout, [("关闭", dialog.reject)])
        dialog.exec()

    def show_evidence(self):
        selected = self.selected_history()
        if not selected:
            return
        _, _, group, source, target, _, status, data = selected[0]
        lines = [
            f"文件 · {source}", f"归属 · {group or self.group_name()}", f"目标 · {target or '待归档'}",
            f"状态 · {status}", f"模板 · {data.get('version', '—')}", data.get("reason", ""),
        ]
        if data.get("origin_kind"):
            lines.insert(1, "来源 · " + (data.get("source_name") or data["origin_kind"]))
        if data.get("source_group"):
            lines.insert(2, "用户登记来源群 · " + data["source_group"])
        for level in data.get("levels", []):
            lines.append(f"命中层级 · {level['path']} · {'、'.join(level['evidence'])}")
        for option in data.get("candidates", []):
            lines.append(f"{option['path']} · {option['score']} 分 · {'、'.join(option['evidence'])}")
        for key, value in data.get("categories", {}).items():
            if value:
                label = {"course":"课程","group":"学习群","chapters":"章节","topics":"专题","weeks":"周次",
                         "types":"资料类型","body":"正文状态","date":"日期","teacher":"教师","semester":"学期","candidate_groups":"候选学习群"}.get(key, key)
                lines.append(f"{label} · {value}")
        dialog = QMessageBox(self)
        dialog.setWindowTitle("分类证据")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText("\n".join(lines))
        dialog.exec()

    def folder_choice(self, root):
        from core.subcategory import available_paths

        paths = ["（当前根目录）", *sorted(available_paths(root, 6))]
        text, accepted = QInputDialog.getItem(self, "选择目标子目录", "输入或搜索相对根目录路径", paths, editable=True)
        if not accepted:
            return None
        if text in paths:
            relative = "" if text == paths[0] else text
        else:
            matched = [path for path in paths[1:] if search_key(text) in search_key(path)]
            if len(matched) > 1:
                raise ValueError("有多个相符目录，请选择完整路径。")
            relative = matched[0] if matched else clean_path(text.strip())
        return safe_folder(root, relative)

    def reassign(self, *, reuse=False, new_folder=False):
        selected = self.selected_history()
        if not selected:
            return

        active_group = self.group_name()
        course = self.root() if active_group else self.destination
        paths = {Path(row[4]) for row in selected if active_group and row[4] and Path(row[4]).is_relative_to(course)}
        pending = [row for row in selected if not row[4] and row[6] in {"待确认", "待细分"}]
        if not paths and not pending:
            return
        unassigned = not paths and all(not row[2] for row in pending)

        if new_folder:
            from ui.qt_archive_dialog import request_new_folder

            base = self.destination if unassigned else course
            folder = request_new_folder(self, self.destination, base)
        else:
            folder = self.last_folder if reuse else self.folder_choice(course)
        if folder is None:
            return
        if not folder.is_relative_to(course) and not unassigned:
            raise ValueError("请选择当前课程下的目录。")

        root = course if folder.is_relative_to(course) else self.destination
        relative = "" if folder == root else folder.relative_to(root).as_posix()
        folder = safe_folder(root, relative)
        changes = plan_group(self.group_name(), course, self.draft(), paths, chosen=relative) if paths else []
        if pending:
            action = "将创建新目录并复制" if not folder.is_dir() else "将复制"
            answer = QMessageBox.question(
                self, "确认复制资料", f"{action} {len(pending)} 份待确认资料到\n{folder}\n原件会保留。",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            index = ArchiveIndex(self.destination)
            groups = archive_groups(self.groups, self.destination)
            for row in pending:
                plan = prepare_pending(row, self.destination, index, self.source)
                commit_download(plan, folder / plan.source.name, self.destination, groups, self.store, index,
                                create_parents=True, pending_id=row[0])

        self.last_folder = folder
        self.set_plan(changes)
        self.refresh_history()
        if changes:
            self.tabs.setCurrentWidget(self.plan.parentWidget())

    def rule_from_correction(self):
        if not self.group_name():
            raise ValueError("请选择一个已启用的学习群再提取规则。")
        choice = next((row for row in self.selected_history() if row[6] == "人工整理" and row[4]), None)
        if choice is None:
            raise ValueError("请先选择一条已人工整理的记录。")
        target = Path(choice[4]).parent
        if target == self.root() or not target.is_relative_to(self.root()):
            raise ValueError("请选择有明确子目录的更正记录。")
        terms = filename_suggestions(Path(choice[3]).stem, [])
        if not terms:
            terms = [Path(choice[3]).stem]
        word, accepted = QInputDialog.getItem(self, "确认规则用词", "请选择或编辑文件名关键词", terms, editable=True)
        if accepted and word.strip():
            self.append_rule(RouteRule.make({
                "path": target.relative_to(self.root()).as_posix(), "aliases": [word.strip()],
                "field": "filename", "weight": 110,
            }))
            self.tabs.setCurrentWidget(self.rules.parentWidget())
            self.rule_status.setText("更正规则已加入草稿。")

    def dismiss(self):
        for row in self.selected_history():
            if row[6] in {"待细分", "待确认"}:
                self.store.resolve(row[0], status="已跳过")
        self.refresh_history()

    def make_batch(self):
        layout = self.tab("批量整理与撤销")
        self.plan = table(("原文件", "拟定路径", "原因"), stretch=1)
        layout.addWidget(self.plan, 1)
        buttons(layout, [
            ("预演重分类", lambda: self.attempt(self.preview_changes)),
            ("改名或合并…", lambda: self.attempt(self.preview_rename)),
            ("应用选中项", lambda: self.attempt(self.apply_plan)),
            ("撤销最近一批", lambda: self.attempt(self.undo_plan)),
            ("打开课程目录", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root())))),
        ])
        self.plan_status = text_label("先预演，再选择要执行的项目。")
        layout.addWidget(self.plan_status)

    def set_plan(self, changes, policy_change=None):
        self.changes, self.policy_change = changes, policy_change
        fill(self.plan, [
            (str(item.source.relative_to(self.root())), str(item.target.relative_to(self.root())), item.reason)
            for item in changes
        ])
        self.plan.selectAll()
        self.plan_status.setText(f"预计整理 {len(changes)} 份归档副本。")
        if policy_change:
            self.plan_status.setText(self.plan_status.text() + " 目录操作时同时移交原目录规则。")

    def preview_changes(self):
        root = self.root()
        names = {
            Path(target): Path(source).name
            for _, _, _, source, target, _, _, _ in reversed(self.store.history(self.group_name())) if target
        }
        paths = snapshot(root)
        draft = self.draft()
        changes = plan_group(self.group_name(), root, draft, paths, names=names, supported=SUPPORTED)
        self.set_plan(changes)
        differing = 0
        if draft.document() != self.active_policy.document():
            for path in paths:
                if path.suffix.lower() in SUPPORTED:
                    current = trial(path, self.group_name(), root, self.active_policy, name=names.get(path))
                    future = trial(path, self.group_name(), root, draft, name=names.get(path))
                    differing += (current.relative, current.status) != (future.relative, future.status)
            self.plan_status.setText(self.plan_status.text() + f" 草稿相对现有规则改变 {differing} 项判定。")
        self.tabs.setCurrentWidget(self.plan.parentWidget())

    def preview_rename(self):
        previous = self.folder_choice()
        if previous is None or previous == self.root():
            return
        old = previous.relative_to(self.root()).as_posix()
        target, ok = QInputDialog.getText(self, "改名或合并目录", "新的相对课程路径")
        if not ok:
            return
        target = clean_path(target.strip())
        proposed = remap_policy(self.active_policy, old, target)
        changes = plan_folder_move(self.root(), old, target)
        self.set_plan(changes, (self.active_policy, proposed, old, target))
        self.plan_status.setText(self.plan_status.text() + f" {old} → {target}")

    def apply_plan(self):
        chosen = {row.row() for row in self.plan.selectionModel().selectedRows()}
        if not chosen and not (self.policy_change and not self.changes):
            raise ValueError("请先预演并选中要执行的资料。")
        if self.policy_change and len(chosen) != len(self.changes):
            raise ValueError("目录改名和合并需要确认整批，普通重分类支持只应用选中项。")
        if QMessageBox.question(self, "确认本批整理", f"预计应用 {len(chosen)} 项。") != QMessageBox.StandardButton.Yes:
            return
        changes = [self.changes[row] for row in sorted(chosen)]
        kwargs = {"history_group": self.group_name()}
        if self.policy_change:
            old, new, old_path, new_path = self.policy_change
            kwargs.update({"policy_group": self.group_name(), "old_policy": old, "new_policy": new,
                      "folders": (old_path, new_path)})
        _, count, errors = apply_batch(self.store, self.root(), "目录整理", changes, **kwargs)
        self.load_group()
        self.plan_status.setText(f"完成 {count} 项。" + ("\n" + "\n".join(errors[:8]) if errors else ""))

    def undo_plan(self):
        if self.store.latest_batch(self.root()) is None:
            self.plan_status.setText("没有可撤销的批次。")
            return
        if QMessageBox.question(self, "撤销最近一批", "核对文件内容后恢复原路径。") != QMessageBox.StandardButton.Yes:
            return
        count, errors = undo_latest(self.store, self.root())
        self.load_group()
        self.plan_status.setText(f"已撤销 {count} 项。" + ("\n" + "\n".join(errors[:8]) if errors else ""))










