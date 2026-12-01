from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PureWindowsPath
from unicodedata import normalize
from uuid import uuid4

from core.archive_routes import XIGAI_COURSE, XIGAI_TOPICS, course_names, group_folder_template, windows_reserved_name

PENDING = "00_待细分"
BUILTIN_VERSION = "内置-1"
MODES = {"auto", "confirm", "course"}
LAYOUTS = {"existing", "type", "chapter", "topic", "week"}
FIELDS = {"filename", "title", "body", "any"}
PURPOSES = {"route", "chapter", "type", "course", "tag"}
TYPES = {
    "真题解析": ("真题解析", "试卷解析", "试题解析"),
    "作业答案": ("作业答案", "习题答案", "习题解答", "参考答案"),
    "实验报告": ("实验报告",),
    "实验代码": ("实验代码", "源程序", "源代码"),
    "课件": ("课件", "幻灯片", "讲义", "slides", "lecture"),
    "笔记": ("课堂笔记", "手写", "笔记", "notes"),
    "教材": ("参考书", "教材", "textbook"),
    "考试复习": ("期中", "期末", "补测", "模拟卷", "真题", "试题", "试卷", "综合复习"),
    "课后作业": ("课后作业", "作业", "homework"),
    "课堂习题": ("课堂习题", "习题课", "习题", "练习题"),
}
BRANCHES = {
    "课件": ("01_课件", "01_讲义与课件"),
    "笔记": ("03_笔记", "02_笔记"),
    "教材": ("03_教材与参考书", "04_教材与参考书"),
    "实验报告": ("03_实验与代码", "实验报告"),
    "实验代码": ("03_实验与代码", "实验代码"),
    **dict.fromkeys(("考试复习", "真题解析", "作业答案", "课后作业", "课堂习题"), ("02_习题课与作业",)),
}
SUBTYPES = {"考试复习", "真题解析", "作业答案", "课后作业", "课堂习题", "实验报告", "实验代码"}
TYPE_NAMES = {
    "课件": {"讲义与课件", "讲义", "幻灯片", "课件"}, "笔记": {"笔记", "课堂笔记", "手写笔记"},
    "教材": {"教材与参考书", "教材", "参考书"},
    "实验报告": {"实验与代码", "实验报告"}, "实验代码": {"实验与代码", "实验代码", "实验", "代码"},
    "作业答案": {"习题课与作业", "作业答案", "习题解答"},
    "课后作业": {"习题课与作业", "课后作业", "作业"},
    "课堂习题": {"习题课与作业", "课堂习题", "习题", "习题课"},
    "考试复习": {"习题课与作业", "考试复习", "试卷", "复习"},
    "真题解析": {"习题课与作业", "考试复习", "真题解析"},
}
MATH_CHAPTERS = {
    1: ("函数与极限", ("函数极限", "数列极限")), 2: ("导数与微分", ("导数定义", "微分法")),
    3: ("微分中值定理与导数应用", ("微分中值定理", "洛必达法则", "泰勒公式")),
    4: ("不定积分", ("不定积分", "原函数")), 5: ("定积分", ("定积分", "积分上限函数")),
}
XIGAI_SHORT_TITLES = {
    1: "导论", 2: "中国特色社会主义", 3: "中国式现代化", 4: "党的领导与全面从严治党",
    5: "深化改革开放", 6: "高质量发展", 7: "人民民主与依法治国", 8: "文化强国", 9: "民生与社会建设",
}
NUMERALS = "零一二三四五六七八九"
NUMBER = r"[0-9零〇一二两三四五六七八九十百]{1,4}"
STRUCTURE = {
    "chapter": re.compile(rf"第\s*({NUMBER})\s*章|(?<![a-z0-9])ch(?:apter)?[ ._-]*(\d{{1,3}})(?!\d)", re.I),
    "topic": re.compile(rf"专题\s*({NUMBER})(?![0-9零〇一二两三四五六七八九十百])"),
    "week": re.compile(rf"第\s*({NUMBER})\s*周|(?<![a-z0-9])week[ ._-]*(\d{{1,3}})(?!\d)", re.I),
}


def norm(value: str) -> str:
    return normalize("NFKC", value).casefold()


def compact(value: str) -> str:
    return re.sub(r"[\s_.·—\-]+", "", norm(value))


def number(value: str) -> int:
    if value.isascii() and value.isdigit():
        return int(value)
    value = value.replace("〇", "零").replace("两", "二")
    if any(char not in NUMERALS + "十百" for char in value):
        return 0
    if all(char in NUMERALS for char in value):
        return int("".join(str(NUMERALS.index(char)) for char in value))
    result = digit = 0
    for char in value:
        if char in "十百":
            result += (digit or 1) * (10 if char == "十" else 100)
            digit = 0
        else:
            digit = NUMERALS.index(char)
    return result + digit


def occurrences(text: str, family: str) -> tuple[int, ...]:
    values = [number(match[1] or (match[2] if match.lastindex == 2 else "")) for match in STRUCTURE[family].finditer(text)]
    return tuple(dict.fromkeys(value for value in values if 0 < value <= 999))


def search_key(value: str) -> str:
    text = norm(value)
    for family, pattern in STRUCTURE.items():
        def canonical(match):
            index = number(match[1] or (match[2] if match.lastindex == 2 else ""))
            return {"chapter": f"第{index:02d}章", "topic": f"专题{index:02d}", "week": f"第{index:02d}周"}[family]

        text = pattern.sub(canonical, text)
    return compact(text)


def clean_path(value: str, *, max_parts=6) -> str:
    path = PureWindowsPath(value)
    if not path.parts or path.anchor or (max_parts is not None and len(path.parts) > max_parts) or any(
        part in {".", ".."} or part.endswith((" ", ".")) or len(part) > 100
        or re.search(r'[<>:"|?*\x00-\x1f]', part) or windows_reserved_name(part)
        for part in path.parts
    ):
        raise ValueError(f"无效子目录 · {value}")
    return path.as_posix()


def safe_folder(root: Path, relative: str, *, create=False) -> Path:
    if not root.is_absolute() or not root.is_dir() or root.resolve(strict=True) != root:
        raise OSError("课程目录不存在或已重定向。")
    current = root
    if relative:
        for part in clean_path(relative, max_parts=None).split("/"):
            current /= part
            if current.is_symlink() or (current.exists() and not current.is_dir()) or current.resolve() != current:
                raise OSError(f"子目录不可用或已重定向 · {current}")
            if create:
                current.mkdir(exist_ok=True)
    return current


def split_words(value):
    if not isinstance(value, (tuple, list)) or any(not isinstance(word, str) for word in value):
        raise ValueError("词与标签必须是字符串列表。")
    return tuple(dict.fromkeys(word.strip() for word in value if word.strip()))


@dataclass(frozen=True)
class RouteRule:
    id: str
    path: str
    aliases: tuple[str, ...] = ()
    pattern: str = ""
    excludes: tuple[str, ...] = ()
    field: str = "any"
    weight: int = 82
    enabled: bool = True
    tags: tuple[str, ...] = ()
    order: int = 0
    purpose: str = "route"

    @classmethod
    def make(cls, data):
        if not isinstance(data, dict):
            raise ValueError("每条规则须为对象。")
        values = dict(data)
        values["id"] = str(values.get("id") or uuid4().hex)
        path = values.get("path", "")
        values["path"] = clean_path(path) if path or values.get("purpose") not in {"course", "tag"} else ""
        for name in ("aliases", "excludes", "tags"):
            values[name] = split_words(values.get(name, ()))
        try:
            rule = cls(**values)
        except TypeError as error:
            raise ValueError("存在未知规则字段。") from error
        if rule.field not in FIELDS or rule.purpose not in PURPOSES or type(rule.weight) is not int or not 1 <= rule.weight <= 150:
            raise ValueError(f"匹配范围或分值无效 · {rule.path}")
        if type(rule.order) is not int or type(rule.enabled) is not bool:
            raise ValueError("顺序须为数字，启停须为布尔值。")
        if not isinstance(rule.pattern, str) or len(rule.pattern) > 240 or re.search(r"\([^)]*[*+{][^)]*\)[*+{]", rule.pattern):
            raise ValueError("正则过长或包含嵌套重复。")
        try:
            re.compile(rule.pattern)
        except re.error as error:
            raise ValueError(f"正则无法解析 · {rule.path} · {error}") from error
        return rule


@dataclass(frozen=True)
class RoutePolicy:
    layout: str = "existing"
    mode: str = "auto"
    threshold: int = 75
    margin: int = 15
    depth: int = 2
    create_templates: bool = True
    preview_body: bool = True
    rules: tuple[RouteRule, ...] = ()
    chapter_names: dict = field(default_factory=dict)
    version: str = BUILTIN_VERSION

    def document(self):
        data = asdict(self)
        data.pop("version")
        return data

    @classmethod
    def load(cls, data, version=BUILTIN_VERSION):
        if not isinstance(data, dict):
            raise ValueError("模板须为 JSON 对象。")
        values = dict(data)
        values.pop("version", None)
        values["rules"] = tuple(RouteRule.make(rule) for rule in values.get("rules", ()))
        try:
            policy = cls(**values, version=version)
        except TypeError as error:
            raise ValueError("存在未知模板字段。") from error
        if policy.layout not in LAYOUTS or policy.mode not in MODES:
            raise ValueError("分类结构或自动化模式无效。")
        for value, lo, hi in ((policy.threshold, 1, 150), (policy.margin, 1, 50), (policy.depth, 1, 6)):
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError("分值、分差或最大深度超出范围。")
        if any(type(getattr(policy, name)) is not bool for name in ("create_templates", "preview_body")):
            raise ValueError("创建目录和正文设置须为布尔值。")
        if len(policy.rules) > 1000 or len({rule.id for rule in policy.rules}) != len(policy.rules):
            raise ValueError("目录规则过多或标识重复。")
        if not isinstance(policy.chapter_names, dict) or any(
            not str(key).isdigit() or int(key) < 1 or int(key) > 999 or not isinstance(name, str)
            or not name.strip() or "/" in clean_path(name)
            for key, name in policy.chapter_names.items()
        ):
            raise ValueError("章节名称须使用合法的编号与文件夹名。")
        return policy


@dataclass(frozen=True)
class Candidate:
    path: str
    score: int
    evidence: tuple[str, ...]
    tags: tuple[str, ...] = ()
    order: int = 0


@dataclass(frozen=True)
class Decision:
    relative: str
    status: str
    reason: str
    candidates: tuple[Candidate, ...]
    tags: tuple[str, ...]
    categories: dict
    version: str
    may_create: bool = False
    levels: tuple[Candidate, ...] = ()

    def describe(self):
        leaders = "\n".join(
            f"{option.path} · {option.score} 分 · {'、'.join(option.evidence)}" for option in self.candidates[:3]
        )
        line = f"{self.status} · {self.relative or '课程根目录'} · {self.reason}"
        if self.levels:
            trail = " → ".join(f"{option.path.rsplit('/', 1)[-1]}（{'、'.join(option.evidence)}）" for option in self.levels)
            line += f"\n命中层级 · {trail}"
        return f"{line}\n{leaders}" if leaders else line


def detected_types(text: str) -> tuple[str, ...]:
    matches, phrases = [], []
    for label, aliases in TYPES.items():
        hits = [alias for alias in aliases if alias in text and not any(alias in previous for previous in phrases)]
        if hits:
            matches.append(label)
            phrases.extend(hits)
    if "真题解析" in matches and "考试复习" in matches:
        matches.remove("考试复习")
    return tuple(matches)


def score_text(needle, texts):
    word = compact(needle)
    if not word:
        return (0, "")
    for label, weight, text in texts:
        value = compact(text)
        if norm(needle).isascii() and norm(needle).isalnum():
            hit = re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", norm(text))
        else:
            hit = word in value
        if hit:
            return (weight, f"{label}命中「{needle}」")
    return (0, "")


def available_paths(root, depth):
    paths = set()
    frontier = [(root, ())]
    while frontier:
        parent, parts = frontier.pop()
        if len(parts) >= depth or not parent.is_dir():
            continue
        for child in parent.iterdir():
            if (
                child.name in {PENDING, ".wechat-recovery"} or child.is_symlink()
                or not child.is_dir() or child.resolve() != child
            ):
                continue
            current = (*parts, child.name)
            paths.add("/".join(current))
            frontier.append((child, current))
    return paths


def classify(path: Path, group: str, root: Path, policy: RoutePolicy, sample="", *,
             body_state="未读取", type_hint="") -> Decision:
    filename = norm(path.stem)[:512]
    lines = [norm(line.strip())[:200] for line in sample.splitlines() if line.strip()][:160]
    title_lines = [
        line for index, line in enumerate(lines[:16])
        if len(line) <= 85 and not line.startswith(("回顾", "复习上", "参见", "参考", "复习第"))
        and (index < 4 or any(pattern.search(line) for pattern in STRUCTURE.values()))
    ]
    title = "\n".join(title_lines)
    text = norm(sample[:20000])
    course = (course_names(group) or course_names(root.name) or [root.name])[0]
    facts = {}
    for family in STRUCTURE:
        name_ids = occurrences(filename, family)
        title_ids = occurrences(title, family)
        primary = name_ids or title_ids
        if name_ids and title_ids and not set(name_ids).intersection(title_ids):
            primary = tuple(dict.fromkeys((*name_ids, *title_ids)))
        facts[family] = primary
    section = re.search(r"^\s*(\d{1,2})[._．]\d{1,2}\s*[\u3400-\u9fffA-Za-z]", filename)
    if section and int(section[1]) > 0 and not occurrences(filename, "chapter"):
        facts["chapter"] = (int(section[1]),)
    types = detected_types(filename) or ((type_hint,) if type_hint else ()) or detected_types(title)
    if not types and sum(word in text for word in ("实验目的", "实验步骤", "实验结果")) >= 2:
        types = ("实验报告",)
    if not types and sum(word in text for word in ("选择题", "填空题", "解答题")) >= 2:
        types = ("考试复习",)
    if not types and path.suffix.lower() in {".c", ".cpp", ".hpp"} and course in {"C++", "2025年课件（C部分）"}:
        types = ("实验代码",)
    if not types and course == "高等数学" and path.suffix.lower() in {".ppt", ".pptx", ".pdf"} and (
        "微分中值定理" in filename
        or (section and re.search(r"函数|极限|连续|导数|微分|积分|级数|向量|曲线|曲面|方程", filename))
    ):
        types = ("课件",)
    configured = {int(key): value for key, value in policy.chapter_names.items()}

    tags = [*types, *(f"第{x:02d}章" for x in facts["chapter"]), *(f"专题{x:02d}" for x in facts["topic"]),
            *(f"第{x:02d}周" for x in facts["week"])]
    tags.extend(word for word in ("期中", "期末", "补测", "模拟卷", "修订版", "更新版", "终版", "综合复习") if word in filename)
    tags.extend(re.findall(r"(?<![a-z0-9])v\d+(?:\.\d+)*", filename))
    if course == XIGAI_COURSE:
        tags.extend(XIGAI_TOPICS[str(index)] for index in facts["topic"] if str(index) in XIGAI_TOPICS)
    date = re.search(r"(?<!\d)(20\d{2})[-_.年](\d{1,2})[-_.月](\d{1,2})(?!\d)", filename)
    semester = re.search(r"(20\d{2})\s*(?:年)?\s*(春|秋)(?:季|学期)?", filename)
    teacher = re.search(r"([\u3400-\u9fff]{1,3}老师)", filename)
    categories = {
        "course": course, "group": group, "chapters": facts["chapter"], "topics": facts["topic"],
        "weeks": facts["week"], "types": types, "body": body_state,
        "date": "-".join(date.groups()) if date else "", "teacher": teacher[1] if teacher else "",
        "semester": "".join(semester.groups()) if semester else "",
    }

    existing = available_paths(root, policy.depth)
    candidates = {}
    disabled = {
        rule.path.casefold() for rule in policy.rules if rule.path and (not rule.enabled
        or any(norm(word) in f"{filename}\n{title}" for word in rule.excludes))
    }
    allowed = lambda relative: all(
        relative.casefold() != value and not relative.casefold().startswith(value + "/") for value in disabled
    )

    def add(relative, score, evidence, *, labels=(), order=0, virtual=False):
        if not relative or not allowed(relative) or len(relative.split("/")) > policy.depth:
            return
        if not (relative in existing or (virtual and policy.create_templates)):
            return
        old = candidates.get(relative)
        if old and old.score > score:
            return
        if old and old.score == score:
            evidence = (*old.evidence, *evidence)
            labels = (*old.tags, *labels)
        candidates[relative] = Candidate(
            relative, score, tuple(dict.fromkeys(evidence)), tuple(dict.fromkeys(labels)), order,
        )

    texts = (("文件名", 90, filename), ("正文标题", 84, title), ("正文", 53, text))
    for relative in existing:
        leaf = relative.rsplit("/", 1)[-1]
        label = re.sub(r"^\d+[._、\s-]+", "", leaf)
        evidence = score_text(label, texts)
        if evidence[0]:
            add(relative, evidence[0], (evidence[1],))
        for family, kind in (("chapter", "章节"), ("topic", "专题"), ("week", "周次")):
            ids = occurrences(label, family)
            if ids and len(facts[family]) == 1 and facts[family][0] in ids:
                add(relative, 98, (f"{kind}编号 {ids[0]} 一致",))
        if "英语" in course and label in {"四级", "六级", "上课"}:
            signals = {
                "四级": r"四级|(?<![a-z0-9])cet[ _-]?4(?!\d)",
                "六级": r"六级|(?<![a-z0-9])cet[ _-]?6(?!\d)",
                "上课": r"课内|上课|大学英语课文|课程作业",
            }
            if re.search(signals[label], f"{filename}\n{title}"):
                add(relative, 103, (f"英语分类「{label}」",), labels=(label,))
        if label == "专题资料" and facts["topic"]:
            add(relative, 96, ("识别到专题编号",))
        for kind in types:
            if label in TYPE_NAMES[kind]:
                add(relative, 89, (f"资料类型「{kind}」",))
        if not types and path.suffix.lower() in {".ppt", ".pptx"} and label in TYPE_NAMES["课件"]:
            add(relative, 22, ("扩展名提供课件线索",))

    def branch(kind):
        choices = BRANCHES[kind]
        level_one = [name for name in choices if name in existing and allowed(name)]
        if not level_one:
            level_one = sorted(
                name for name in existing if "/" not in name and allowed(name)
                and re.sub(r"^\d+[._、\s-]+", "", name) in TYPE_NAMES[kind]
            )
        if level_one:
            return level_one[0]
        planned = group_folder_template(course)[1]
        return next((name for name in choices if Path(name) in planned), choices[0])

    chapter = facts["chapter"][0] if len(facts["chapter"]) == 1 else None
    chapter_label = ""
    if chapter:
        name = configured.get(chapter, "")
        if not name and course == "高等数学" and chapter in MATH_CHAPTERS:
            proposed, aliases = MATH_CHAPTERS[chapter]
            if any(alias in filename or alias in title for alias in aliases):
                name = proposed
        chapter_label = f"第{chapter:02d}章" + (f"_{name}" if name else "")
    elif len(facts["chapter"]) > 1:
        chapter_label = "跨章节综合"

    def existing_segment(family, identity, parent=""):
        prefix = f"{parent}/" if parent else ""
        options = sorted(
            value[len(prefix):] for value in existing if value.startswith(prefix)
            and "/" not in value[len(prefix):] and identity in occurrences(value[len(prefix):], family)
        )
        return options[0] if len(options) == 1 else ""

    if policy.layout == "chapter" and chapter_label:
        base = existing_segment("chapter", chapter) or chapter_label
        add(base, 120, ("章节优先模板",), virtual=True)
        for kind in types:
            add(f"{base}/{kind}", 92, (f"资料类型「{kind}」",), virtual=True)
    elif (policy.layout == "topic" or course == XIGAI_COURSE) and len(facts["topic"]) > 1:
        relative = "01_专题资料/跨专题综合" if course == XIGAI_COURSE else "跨专题综合"
        add(relative, 120, ("文件涉及多个专题",), virtual=True)
    elif (policy.layout == "topic" or course == XIGAI_COURSE) and len(facts["topic"]) == 1:
        identity = facts["topic"][0]
        base = "01_专题资料" if course == XIGAI_COURSE else ""
        label = existing_segment("topic", identity, base) or (
            f"专题{identity:02d}" + (f"_{XIGAI_SHORT_TITLES[identity]}" if course == XIGAI_COURSE and identity in XIGAI_SHORT_TITLES else "")
        )
        relative = f"{base}/{label}" if base else label
        add(relative, 120, ("专题编号与模板一致",), virtual=True)
        for kind in types:
            if policy.layout == "topic":
                add(f"{relative}/{kind}", 92, (f"资料类型「{kind}」",), virtual=True)
    elif policy.layout == "week" and len(facts["week"]) == 1:
        identity = facts["week"][0]
        base = existing_segment("week", identity) or f"第{identity:02d}周"
        add(base, 120, ("教学周次一致",), virtual=True)
        for kind in types:
            add(f"{base}/{kind}", 92, (f"资料类型「{kind}」",), virtual=True)
    elif course in {"高等数学", "高等代数", "C++", "2025年课件（C部分）"} or policy.layout == "type":
        for kind in types:
            base = branch(kind)
            add(base, 91, (f"资料类型「{kind}」",), virtual=True)
            if len(types) == 1 and chapter_label:
                label = existing_segment("chapter", chapter, base) or chapter_label
                add(f"{base}/{label}", 97, ("章节及资料类型一致",), virtual=True)
            elif kind in SUBTYPES and policy.layout == "type" and base != kind:
                add(f"{base}/{kind}", 87, (f"复合资料类型「{kind}」",), virtual=True)
    if re.search(r"课程大纲|教学进度|全册教材|全课程资料", filename):
        add("全课程资料", 115, ("全课程资料标识",), virtual=True)

    fields = {"filename": filename, "title": title, "body": text}
    for rule in policy.rules:
        if rule.purpose == "course" or not rule.enabled or any(norm(word) in f"{filename}\n{title}" for word in rule.excludes):
            if rule.excludes:
                candidates.pop(rule.path, None)
            continue
        scopes = texts if rule.field == "any" else tuple(
            item for key, item in zip(fields, texts) if key == rule.field
        )
        proof = [hint for _, hint in (score_text(word, scopes) for word in rule.aliases) if hint]
        if rule.pattern and any(re.search(rule.pattern, value[:600], re.I) for _, _, value in scopes):
            proof.append(f"正则「{rule.pattern}」")
        if proof and rule.purpose == "tag":
            tags.extend(rule.tags or rule.aliases)
        elif proof:
            add(rule.path, rule.weight + min(len(proof) - 1, 3) * 4, tuple(proof),
                labels=rule.tags, order=rule.order, virtual=True)

    for relative, option in sorted(candidates.items(), key=lambda item: -item[0].count("/")):
        if "/" in relative and option.score >= policy.threshold:
            add(relative.rsplit("/", 1)[0], option.score - 3, option.evidence, virtual=True, order=option.order)

    chosen = ""
    ranked = ()
    levels = []
    reason = "缺少子目录证据"
    while len(chosen.split("/")) < policy.depth or not chosen:
        options = tuple(sorted(
            (item for item in candidates.values() if item.path.rpartition("/")[0] == chosen),
            key=lambda item: (-item.score, item.order, item.path),
        ))
        children = any(value.rpartition("/")[0] == chosen and allowed(value) for value in existing)
        if not options:
            if chosen and not children:
                reason = "已确定最深匹配目录"
                break
            reason = "章节或资料类型证据不足" if chosen else "缺少子目录证据"
            break
        ranked = options[:3]
        if options[0].score < policy.threshold:
            reason = "子目录得分未达门槛"
            break
        if len(options) > 1 and options[0].score - options[1].score < policy.margin:
            reason = "多个子目录证据接近"
            break
        chosen = options[0].path
        levels.append(options[0])
        tags.extend(options[0].tags)
    else:
        reason = "已到模板允许的最深层"

    confirmed = reason in {"已确定最深匹配目录", "已到模板允许的最深层"}
    family = {"chapter": "章节", "topic": "专题", "week": "周次"}.get(policy.layout)
    if family and not facts[policy.layout] and not any(rule.path == chosen for rule in policy.rules):
        chosen, confirmed, reason = "", False, f"缺少{family}证据"
    if policy.mode == "course":
        chosen, confirmed, reason = "", False, "本课程设为仅归到课程级"
    elif policy.mode == "confirm":
        confirmed, reason = False, "本课程要求人工确认"
    if policy.mode == "confirm":
        relative, status = chosen, "待确认"
    elif confirmed:
        relative, status = chosen, "已细分"
    elif not existing and not policy.rules and policy.layout == "existing" and course == root.name and not course_names(root.name):
        relative, status = "", "待细分"
    else:
        relative, status = f"{chosen}/{PENDING}" if chosen else PENDING, "待细分"
    if not policy.create_templates and relative and relative not in existing:
        relative = chosen
        reason += " · 未启用按需创建"
    ordered = tuple(dict.fromkeys(tags))
    return Decision(relative, status, reason, ranked, ordered, categories, policy.version,
                    bool(relative and relative not in existing and policy.create_templates), tuple(levels))


def remap_policy(policy, source, target, *, retire=False):
    source, target = clean_path(source), clean_path(target)
    if PureWindowsPath(target).is_relative_to(PureWindowsPath(source)):
        raise ValueError("目标不可在原目录的内部。")
    output = []
    for rule in policy.rules:
        path = PureWindowsPath(rule.path)
        origin = PureWindowsPath(source)
        if rule.path and path.is_relative_to(origin):
            suffix = path.relative_to(origin)
            changed = (PureWindowsPath(target) / suffix).as_posix()
            output.append(replace(rule, path=changed, enabled=rule.enabled and not retire))
        else:
            output.append(rule)
    if not any(rule.path.casefold() == target.casefold() and rule.enabled for rule in output):
        alias = re.sub(r"^\d+[._、\s-]+", "", PureWindowsPath(source).name)
        output.append(RouteRule.make({"path": target, "aliases": [alias]}))
    if not any(rule.path.casefold() == source.casefold() and not rule.enabled for rule in output):
        output.append(RouteRule.make({"path": source, "enabled": False}))
    return replace(policy, rules=tuple(output))






